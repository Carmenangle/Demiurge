"""Loomy（讯飞）登录适配器：微信扫码 → 绑定账号 → 取 session（v0.13）。

**协议来源**：照 DSH 的 `dsh-xdpool`（`vendor/channel-pack/pack.js` 的
`loomy-wechat-login.ts` / `loomy-oauth.ts`）里已验证的流程。

## 完整链路（与其他渠道都不同）

```
1. 拉微信授权页 → 正则提取 uuid（回调页实测 404，所以走长轮询，不碰回调）
2. 本机起网页，展示二维码（https://open.weixin.qq.com/connect/qrcode/<uuid>）
3. 长轮询 https://long.open.weixin.qq.com/connect/l/qrconnect?uuid=…&last=…
   从响应文本里正则取 wx_errcode / wx_code
4. POST {accountBase}/login/thirdAccount/bind/auth  {tcode:{code}, type:"wx"}
   → rcode, bind（bind=1 表示不需要补手机号）
5. bind=1 → POST /login/thirdAccount/bind/skip {rcode, expire} → session, userid
   bind=0 → 需要手机号（本适配器**不支持**，如实告诉用户去官方客户端登录）
```

## 账号 API 用的是讯飞 HMAC-SHA1 签名

```
stringToSign = METHOD \n path \n query \n Content-MD5 \n Content-Type \n Date \n Nonce \n \n
Authorization: account <accessKeyId>:<base64(hmac_sha1(secret, stringToSign))>
```

`ua` 字段硬编码成 macOS 是**故意的**：官方 Windows 客户端发的也是这个值，照抄。

## 本适配器不做的

- **手机号绑定**（`bind=0` 的分支）：要收短信验证码，属于需要用户实时交互的额外流程。
  遇到这种情况如实报错，让用户去官方客户端完成一次，再用别的方式导入。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from typing import Any
from urllib.parse import quote

import requests

PRODUCT: dict[str, str] = {
    "account_base": "https://account.xfinfr.com",
    "access_key_id": "2thryby66wxi53sk",
    "access_key_secret": "zsak6eadrbawz683wf5r3m2snrwj868r",
    "app_id": "GM3LOOMY",
    "label": "Loomy",
}

WECHAT_APP_ID = "wx18d60be432287cf8"
WECHAT_REDIRECT_URI = "https://loomy.xunfei.cn/oauth/wechat/callback"
WECHAT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
QR_IMAGE_BASE = "https://open.weixin.qq.com/connect/qrcode"
LONG_POLL_BASE = "https://long.open.weixin.qq.com/connect/l/qrconnect"

BIND_AUTH_PATH = "/login/thirdAccount/bind/auth"
BIND_SKIP_PATH = "/login/thirdAccount/bind/skip"

#: 会话有效期（14 天，与原实现一致）。
SESSION_TTL = 1209600
LOGIN_TIMEOUT = 300
REQUEST_TIMEOUT = 30

_UUID_PATTERN = re.compile(r"^[A-Za-z0-9_\-=+/]+$")


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


# ── 讯飞签名 ──────────────────────────────────────────────────────────────

def escape_rfc3986(value: str) -> str:
    """RFC3986 转义：`encodeURIComponent` 之外再转 `!'()*`。"""
    out = quote(value, safe="")
    for ch, code in (("!", "%21"), ("'", "%27"), ("(", "%28"), (")", "%29"), ("*", "%2A")):
        out = out.replace(ch, code)
    return out


def build_signing_string(*, method: str, path: str, body: str,
                         content_type: str, date: str, nonce: str) -> str:
    """讯飞签名串。空行与字段顺序都固定，错一个就验签失败。"""
    escaped_path = "/" + "/".join(escape_rfc3986(seg) for seg in path.strip("/").split("/"))
    md5 = base64.b64encode(hashlib.md5(body.encode("utf-8")).digest()).decode() if body else ""
    return "\n".join([method.upper(), escaped_path, "", md5, content_type, date, nonce, "", ""])


def auth_headers(body: str, path: str = BIND_AUTH_PATH) -> dict[str, str]:
    """按讯飞规范生成鉴权头。

    🔴 `path` 必须**由调用方显式传入实际要请求的路径**（2026-12-01 交 P1-1）：
    早先这里把 `BIND_AUTH_PATH` 写死，而 `bind_skip()` 请求的是
    `/login/thirdAccount/bind/skip`，于是签名串里签的是 `/bind/auth`、
    请求却打到 `/bind/skip`——上游必然验签失败，报一个与"签名"毫无关系的错。
    """
    date = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())
    nonce = str(uuid.uuid4())
    content_type = "application/json"
    string_to_sign = build_signing_string(
        method="POST", path=path, body=body,
        content_type=content_type, date=date, nonce=nonce,
    )
    signature = base64.b64encode(
        hmac.new(
            PRODUCT["access_key_secret"].encode("utf-8"),
            string_to_sign.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode()
    headers = {
        "Authorization": f"account {PRODUCT['access_key_id']}:{signature}",
        "Date": date,
        "Nonce": nonce,
        "Content-Type": content_type,
    }
    if body:
        headers["Content-MD5"] = base64.b64encode(hashlib.md5(body.encode("utf-8")).digest()).decode()
    return headers


def build_account_body(param: dict[str, Any]) -> dict[str, Any]:
    """账号 API 的统一信封。`ua` 硬编码 macOS 是照官方客户端的值抄的。"""
    return {
        "base": {
            "appid": PRODUCT["app_id"],
            "modelid": "Web",
            "version": "1.0.0",
            "devid": "web",
            "ua": "Loomy|Desktop|Electron|macOS",
            "traceid": uuid.uuid4().hex,
        },
        "param": param,
    }


# ── 微信扫码 ──────────────────────────────────────────────────────────────

def build_wechat_auth_url(state: str) -> str:
    from urllib.parse import urlencode

    query = urlencode({
        "appid": WECHAT_APP_ID,
        "redirect_uri": WECHAT_REDIRECT_URI,
        "response_type": "code",
        "scope": "snsapi_login",
        "state": state,
    })
    return f"https://open.weixin.qq.com/connect/qrconnect?{query}#wechat_redirect"


def extract_uuid(html: str) -> str:
    """从微信授权页 HTML 里抠二维码 uuid。

    回调页实测不可用，所以只能从页面里的图片地址反推 uuid 走长轮询。
    """
    if not isinstance(html, str):
        return ""
    for pattern in (r"/connect/qrcode/([A-Za-z0-9_\-=+/]+)", r"l/qrconnect\?uuid=([A-Za-z0-9_\-=+/]+)"):
        match = re.search(pattern, html)
        if match:
            candidate = match.group(1)
            if _UUID_PATTERN.match(candidate):
                return candidate
    return ""


def fetch_qr_uuid(state: str) -> str:
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            build_wechat_auth_url(state),
            headers={"User-Agent": WECHAT_UA, "Referer": "https://open.weixin.qq.com/"},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LoginError(f"微信授权页拉取失败：{exc}") from exc
    finally:
        session.close()
    if response.status_code >= 400:
        raise LoginError(f"微信授权页返回 HTTP {response.status_code}")
    found = extract_uuid(response.text)
    if not found:
        raise LoginError("微信授权页里没找到二维码 uuid")
    return found


def parse_poll_text(body: str) -> tuple[str, str]:
    """从长轮询响应里取 `(errcode, code)`。

    这是微信特有的**纯文本**协议：`window.wx_errcode=408;window.wx_code='...';`
    """
    errcode = (re.search(r"wx_errcode\s*=\s*(\d+)", body) or [None, ""])[1] if isinstance(body, str) else ""
    code = (re.search(r"wx_code\s*=\s*'([^']*)'", body) or [None, ""])[1] if isinstance(body, str) else ""
    return errcode or "", code or ""


def poll_once(uuid_value: str, last_errcode: str = "") -> tuple[str, str]:
    from urllib.parse import quote

    query = f"uuid={quote(uuid_value, safe='')}"
    if last_errcode:
        query += f"&last={quote(last_errcode, safe='')}"
    query += f"&_={int(time.time() * 1000)}"
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            f"{LONG_POLL_BASE}?{query}",
            headers={"User-Agent": WECHAT_UA, "Referer": build_wechat_auth_url("")},
            timeout=40,
        )
        return parse_poll_text(response.text)
    except requests.RequestException:
        return "", ""
    finally:
        session.close()


# ── 绑定账号 ──────────────────────────────────────────────────────────────

def bind_third_account(code: str) -> dict[str, Any]:
    """用微信 code 换 rcode。"""
    body = json.dumps(build_account_body({"tcode": {"code": code}, "type": "wx"}))
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{PRODUCT['account_base']}{BIND_AUTH_PATH}",
            data=body.encode("utf-8"),
            headers=auth_headers(body, BIND_AUTH_PATH),
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LoginError(f"微信绑定请求失败：{exc}") from exc
    finally:
        session.close()
    if response.status_code >= 400:
        raise LoginError(f"微信绑定失败（HTTP {response.status_code}）：{response.text[:200]}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise LoginError(f"微信绑定响应不是 JSON：{response.text[:200]}") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    record = data if isinstance(data, dict) else {}
    rcode = str(record.get("rcode") or "")
    if not rcode:
        raise LoginError(f"微信授权响应缺少 rcode：{str(payload)[:200]}")
    return {
        "rcode": rcode,
        "bind": 1 if record.get("bind") == 1 else 0,
        "nickname": str(record.get("nickname") or ""),
    }


def bind_skip(rcode: str) -> dict[str, Any]:
    """跳过手机号绑定，直接换 session。"""
    body = json.dumps(build_account_body({"rcode": rcode, "expire": SESSION_TTL}))
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{PRODUCT['account_base']}{BIND_SKIP_PATH}",
            data=body.encode("utf-8"),
            # 🔴 必须传 BIND_SKIP_PATH：这里请求的是 /bind/skip，签名串也得签它。
            # 早先漏传、函数默认签 /bind/auth，上游必然验签失败（P1-1）。
            headers=auth_headers(body, BIND_SKIP_PATH),
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LoginError(f"登录请求失败：{exc}") from exc
    finally:
        session.close()
    if response.status_code >= 400:
        raise LoginError(f"登录失败（HTTP {response.status_code}）：{response.text[:200]}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise LoginError(f"登录响应不是 JSON：{response.text[:200]}") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    record = data if isinstance(data, dict) else {}
    session_token = str(record.get("session") or "")
    user_id = str(record.get("userid") or "")
    if not session_token:
        raise LoginError("登录响应缺少 session")
    if not user_id:
        raise LoginError("登录响应缺少 userid")
    return {"session": session_token, "userid": user_id}


# ── 会话状态机 ────────────────────────────────────────────────────────────

_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _set(session_id: str, status: str, *, credential: dict | None = None,
         error: str = "", qr_url: str = "") -> None:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["status"] = status
            entry["credential"] = credential
            entry["error"] = error
            if qr_url:
                entry["qr_url"] = qr_url


def login_status(session_id: str) -> dict[str, Any]:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is None:
            return {"status": "unknown", "error": "没有这个登录会话（可能已过期）"}
        return {
            "status": entry["status"],
            "error": entry["error"],
            "account": entry["credential"],
            "url": entry["url"],
            "qr_url": entry.get("qr_url", ""),
        }


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)


def start_login(channel: str = "loomy") -> dict[str, Any]:
    """第一步：拿二维码 uuid 立即返回，长轮询在后台跑。"""
    session_id = secrets.token_hex(12)
    state = str(uuid.uuid4())
    with _LOCK:
        _SESSIONS[session_id] = {
            "status": "pending", "error": "", "credential": None, "url": "", "qr_url": "",
        }
    try:
        qr_uuid = fetch_qr_uuid(state)
    except LoginError as exc:
        _set(session_id, "failed", error=str(exc)[:300])
        return {"session": session_id, "status": "failed", "url": "", "error": str(exc)[:300]}

    # 二维码图片地址：用户拿微信扫这个。
    qr_url = f"{QR_IMAGE_BASE}/{quote(qr_uuid, safe='')}"
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["qr_url"] = qr_url
            entry["url"] = qr_url

    def _poll() -> None:
        deadline = time.time() + LOGIN_TIMEOUT
        last = ""
        try:
            while time.time() < deadline:
                errcode, code = poll_once(qr_uuid, last)
                if errcode:
                    last = errcode
                if code:
                    bound = bind_third_account(code)
                    if bound["bind"] != 1:
                        # 需要手机号：本适配器不做短信流程，如实说明。
                        raise LoginError(
                            "该微信账号需要补绑手机号（短信验证）。"
                            "请先在官方客户端完成一次登录，再用「粘贴凭据」方式导入。"
                        )
                    result = bind_skip(bound["rcode"])
                    _set(session_id, "done", credential={
                        "session": result["session"],
                        "userid": result["userid"],
                        "user_name": bound.get("nickname") or f"Loomy {result['userid'][-6:]}",
                    })
                    return
                time.sleep(1.0)
            raise LoginError(f"扫码超时（{LOGIN_TIMEOUT} 秒）")
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            _set(session_id, "failed", error=str(exc)[:300])

    threading.Thread(target=_poll, daemon=True).start()
    return {"session": session_id, "status": "pending", "url": qr_url, "error": ""}
