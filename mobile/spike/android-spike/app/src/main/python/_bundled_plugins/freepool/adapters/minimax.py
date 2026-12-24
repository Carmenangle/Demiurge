"""MiniMax 登录适配器：标准 OpenID device code（PKCE）+ 状态机轮询（v0.11）。

**协议来源**：照 DSH 的 `dsh-xdpool`（`vendor/channel-pack/pack.js` 的 `minimax.ts`：
`startMinimaxDeviceAuthorization` / `pollMinimaxDeviceToken`）里已验证的流程。

这是**最标准的一个**：完全按 OAuth 2.0 Device Authorization Grant 走。

```
1. POST {accountHost}/oauth2/device/code        (form)
     client_id, scope, audience, code_challenge, code_challenge_method=S256
   → { device_code, user_code, verification_uri, expires_in, interval }

2. 让用户在浏览器打开 verification_uri 输入 user_code

3. POST {accountHost}/oauth2/token              (form)
     grant_type=urn:ietf:params:oauth:grant-type:device_code,
     device_code, client_id, code_verifier
   → status=pending / slow_down / denied / expired / 成功
```

## 状态机（照原实现，一个都不能少）

| status | 处理 |
|---|---|
| `pending` | 继续等 |
| `slow_down` | **间隔 +5 秒**（不是重试，是退避） |
| `denied` / `access_denied` | 用户拒绝，终止 |
| `expired` / `expired_token` | 设备码过期，终止 |

把 `slow_down` 当 `pending` 处理会被服务端判定为轮询过快，可能导致设备码直接作废。
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from typing import Any

import requests

#: 国际版/国内版（原实现只有 cn 一档，这里留出扩展位）。
PRODUCTS: dict[str, dict[str, str]] = {
    "minimax": {
        "account_host": "https://account.minimax.cn",
        "client_id": "mcode-public",
        "audience": "agent-backend",
        "scope": "agent.default",
        "label": "MiniMax Code",
    },
}

DEVICE_CODE_PATH = "/oauth2/device/code"
TOKEN_PATH = "/oauth2/token"

REQUEST_TIMEOUT = 30
#: 兜底上限：设备码自带的 expires_in 之外再加一层。
MAX_TIMEOUT = 600


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


class LoginCancelled(LoginError):
    """用户在授权页点了拒绝。"""


class LoginExpired(LoginError):
    """设备码过期。"""


def create_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    return verifier, challenge


def parse_device_authorization(payload: Any) -> dict[str, Any]:
    """解析设备码响应。缺关键字段抛错（别拿半截数据去轮询）。"""
    if not isinstance(payload, dict):
        raise LoginError(f"设备码响应不是对象：{payload!r}"[:200])
    device_code = str(payload.get("device_code") or "")
    user_code = str(payload.get("user_code") or "")
    uri = str(payload.get("verification_uri") or payload.get("verification_url") or "")
    expires_in = payload.get("expires_in")
    if not device_code or not user_code or not uri:
        raise LoginError(f"设备码响应缺字段：{str(payload)[:200]}")
    try:
        expires = int(expires_in)
    except (TypeError, ValueError) as exc:
        raise LoginError(f"设备码 expires_in 非法：{expires_in!r}") from exc
    # ⚠️ 不能写 `payload.get("interval") or 5`：`interval: 0` 是"给了但非法"，
    # 应钳到最小 1；用 `or` 会把 0 当成"没给"而回落到 5，与调用方意图不符。
    raw_interval = payload.get("interval")
    try:
        interval = int(raw_interval) if raw_interval is not None else 5
    except (TypeError, ValueError):
        interval = 5
    return {
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": uri,
        "verification_uri_complete": str(
            payload.get("verification_uri_complete") or uri
        ),
        "expires_in": expires,
        "interval": max(1, interval),
    }


def parse_token_grant(payload: Any) -> dict[str, Any] | None:
    """从轮询响应里取 token。拿不到返回 None。"""
    if not isinstance(payload, dict):
        return None
    token = str(payload.get("access_token") or "")
    if not token:
        return None
    return {
        "access_token": token,
        "refresh_token": str(payload.get("refresh_token") or ""),
        "expires_at": payload.get("expires_at") or "",
        "account_id": str(payload.get("account_id") or ""),
    }


_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _set(session_id: str, status: str, *, credential: dict | None = None,
         error: str = "") -> None:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["status"] = status
            entry["credential"] = credential
            entry["error"] = error


def start_login(channel: str = "minimax") -> dict[str, Any]:
    """第一步：申请设备码，返回用户要打开/输入的地址与验证码。"""
    product = PRODUCTS.get(channel)
    if product is None:
        return {"session": "", "status": "failed", "url": "", "error": f"不支持的渠道：{channel}"}

    verifier, challenge = create_pkce()
    form = {
        "client_id": product["client_id"],
        "scope": product["scope"],
        "audience": product["audience"],
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    session_http = requests.Session()
    session_http.trust_env = True
    try:
        response = session_http.post(
            f"{product['account_host']}{DEVICE_CODE_PATH}",
            data=form,
            headers={"Accept": "application/json",
                     "Content-Type": "application/x-www-form-urlencoded"},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        return {"session": "", "status": "failed", "url": "",
                "error": f"设备码申请失败：{str(exc)[:200]}"}
    finally:
        session_http.close()
    if response.status_code >= 400:
        return {"session": "", "status": "failed", "url": "",
                "error": f"设备码申请失败（HTTP {response.status_code}）：{response.text[:200]}"}
    try:
        auth = parse_device_authorization(response.json())
    except (ValueError, LoginError) as exc:
        return {"session": "", "status": "failed", "url": "", "error": str(exc)[:200]}

    session_id = secrets.token_hex(12)
    login_url = auth["verification_uri_complete"]
    with _LOCK:
        _SESSIONS[session_id] = {
            "status": "pending", "error": "", "credential": None,
            "url": login_url, "user_code": auth["user_code"],
        }

    def _poll() -> None:
        deadline = time.time() + min(auth["expires_in"] + 30, MAX_TIMEOUT)
        interval = float(auth["interval"])
        form_poll = {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": auth["device_code"],
            "client_id": product["client_id"],
            "code_verifier": verifier,
        }
        session = requests.Session()
        session.trust_env = True
        last = ""
        try:
            while time.time() < deadline:
                time.sleep(interval)
                try:
                    response = session.post(
                        f"{product['account_host']}{TOKEN_PATH}",
                        data=form_poll,
                        headers={"Accept": "application/json",
                                 "Content-Type": "application/x-www-form-urlencoded"},
                        timeout=REQUEST_TIMEOUT,
                    )
                except requests.RequestException as exc:
                    last = f"网络错误：{exc}"
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    last = "响应不是 JSON"
                    continue
                status = str(payload.get("status") or "")
                error = str(payload.get("error") or "")

                if status == "pending" or error == "authorization_pending":
                    continue
                if status == "slow_down" or error == "slow_down":
                    # 🔴 必须退避，不能当普通重试用——轮询过快会让设备码作废。
                    interval += 5
                    continue
                if status in ("denied", "access_denied") or error == "access_denied":
                    raise LoginCancelled("用户拒绝了授权")
                if status in ("expired", "expired_token") or error == "expired_token":
                    raise LoginExpired("设备码已过期，请重新发起登录")

                granted = parse_token_grant(payload)
                if granted is not None:
                    granted["user_name"] = f"{product['label']} 账号"
                    _set(session_id, "done", credential=granted)
                    return
                last = f"未知响应：{str(payload)[:120]}"
            raise LoginError(f"等待授权超时。最后状态：{last or '无响应'}")
        except LoginCancelled as exc:
            _set(session_id, "failed", error=str(exc))
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            _set(session_id, "failed", error=str(exc)[:300])
        finally:
            session.close()

    threading.Thread(target=_poll, daemon=True).start()
    return {
        "session": session_id, "status": "pending", "url": login_url,
        "error": "", "user_code": auth["user_code"],
    }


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
            "user_code": entry.get("user_code", ""),
        }


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)
