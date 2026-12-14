"""Cline 登录适配器：WorkOS 设备授权 → 轮询 → 注册到 Cline（v0.11）。

**协议来源**：照 DSH 的 `dsh-xdpool`（`vendor/channel-pack/pack.js` 的 `cline.ts`：
`requestClineDeviceAuthorization` / `pollClineWorkOsTokens` / `registerClineTokens`）。

Cline 借 WorkOS 做身份，**拿到 token 之后还要再换一次 Cline 自己的凭据**，
一共三步：

```
1. POST https://api.workos.com/user_management/authorize/device   (form: client_id)
   → { device_code, user_code, verification_uri, expires_in, interval }

2. POST https://api.workos.com/user_management/authenticate        (form)
     grant_type=urn:ietf:params:oauth:grant-type:device_code,
     device_code, client_id
   → { access_token, refresh_token }

3. POST https://api.cline.bot/api/v1/auth/register                 (json)
     { accessToken, refreshToken }   + 客户端标识头
   → Cline 凭据
```

⚠️ **第 3 步不能省**：WorkOS 的 token 是身份证明，Cline 自己的 API 不认它。
少了这步会拿到一个"看起来成功但调不通"的凭据。
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any

import requests

PRODUCT: dict[str, Any] = {
    "work_os_base": "https://api.workos.com",
    "work_os_client_id": "client_01K3A541FN8TA3EPPHTD2325AR",
    "api_base": "https://api.cline.bot",
    "label": "Cline",
    # 客户端标识：Cline 用它做来源校验与限流归属。
    "client_headers": {
        "HTTP-Referer": "https://cline.bot",
        "X-Title": "Cline",
        "X-IS-MULTIROOT": "false",
        "X-CLIENT-TYPE": "cline-sdk",
    },
}

DEVICE_AUTHORIZATION_PATH = "/user_management/authorize/device"
DEVICE_AUTHENTICATE_PATH = "/user_management/authenticate"
REGISTER_PATH = "/api/v1/auth/register"

REQUEST_TIMEOUT = 30
#: 设备码默认有效期。
DEFAULT_EXPIRES = 600
#: 轮询间隔下限（1 秒）。
MIN_INTERVAL = 1.0
#: 连续失败多少次就放弃（网络抖动不该让用户重来）。
MAX_FAILURES = 5


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


def parse_device_authorization(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise LoginError(f"设备码响应不是对象：{payload!r}"[:200])
    device_code = str(payload.get("device_code") or "")
    user_code = str(payload.get("user_code") or "")
    uri = str(payload.get("verification_uri") or payload.get("verification_url") or "")
    complete = str(payload.get("verification_uri_complete") or "") or uri
    if not device_code or not user_code or not uri:
        raise LoginError(f"设备码响应缺字段：{str(payload)[:200]}")
    raw_expires = payload.get("expires_in")
    try:
        expires = int(raw_expires) if raw_expires is not None else DEFAULT_EXPIRES
    except (TypeError, ValueError):
        expires = DEFAULT_EXPIRES
    raw_interval = payload.get("interval")
    try:
        interval = float(raw_interval) if raw_interval is not None else 5.0
    except (TypeError, ValueError):
        interval = 5.0
    return {
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": uri,
        "verification_uri_complete": complete,
        "expires_in": expires,
        "interval": max(MIN_INTERVAL, interval),
    }


def parse_workos_tokens(payload: Any) -> dict[str, str] | None:
    if not isinstance(payload, dict):
        return None
    token = str(payload.get("access_token") or "")
    if not token:
        return None
    return {
        "access_token": token,
        "refresh_token": str(payload.get("refresh_token") or ""),
    }


def register(cline_tokens: dict[str, str]) -> dict[str, Any]:
    """第三步：把 WorkOS token 换成 Cline 凭据。失败必须抛（不能当作成功）。"""
    headers = {"Content-Type": "application/json", **PRODUCT["client_headers"]}
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{PRODUCT['api_base']}{REGISTER_PATH}",
            json={"accessToken": cline_tokens["access_token"],
                  "refreshToken": cline_tokens["refresh_token"]},
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LoginError(f"token 注册连接失败：{exc}") from exc
    finally:
        session.close()
    if response.status_code >= 400:
        raise LoginError(f"token 注册失败（HTTP {response.status_code}）：{response.text[:200]}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise LoginError(f"token 注册响应不是 JSON：{response.text[:200]}") from exc
    return payload if isinstance(payload, dict) else {}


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


def start_login(channel: str = "cline") -> dict[str, Any]:
    """第一步：申请 WorkOS 设备码，返回授权地址与用户码。"""
    session_http = requests.Session()
    session_http.trust_env = True
    try:
        response = session_http.post(
            f"{PRODUCT['work_os_base']}{DEVICE_AUTHORIZATION_PATH}",
            data={"client_id": PRODUCT["work_os_client_id"]},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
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
        deadline = time.time() + auth["expires_in"]
        interval = auth["interval"]
        form = {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": auth["device_code"],
            "client_id": PRODUCT["work_os_client_id"],
        }
        session = requests.Session()
        session.trust_env = True
        failures = 0
        last = ""
        try:
            while time.time() < deadline:
                time.sleep(interval)
                try:
                    response = session.post(
                        f"{PRODUCT['work_os_base']}{DEVICE_AUTHENTICATE_PATH}",
                        data=form,
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                        timeout=REQUEST_TIMEOUT,
                    )
                except requests.RequestException as exc:
                    failures += 1
                    last = f"网络错误：{exc}"
                    if failures >= MAX_FAILURES:
                        raise LoginError(last) from exc
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    payload = {}
                status = str(payload.get("status") or "")
                error = str(payload.get("error") or "")
                if status == "pending" or error == "authorization_pending":
                    failures = 0
                    continue
                if status == "slow_down" or error == "slow_down":
                    interval += 5
                    continue
                if status in ("denied", "access_denied") or error == "access_denied":
                    raise LoginError("用户拒绝了授权")
                if status in ("expired", "expired_token") or error == "expired_token":
                    raise LoginError("设备码已过期，请重新发起登录")
                workos = parse_workos_tokens(payload)
                if workos is None:
                    last = f"未知响应：{str(payload)[:120]}"
                    continue
                # 第三步不能省：WorkOS token 换 Cline 自己的凭据。
                registered = register(workos)
                account = registered.get("account") or {}
                nickname = ""
                if isinstance(account, dict):
                    nickname = str(
                        account.get("email") or account.get("name") or account.get("displayName") or ""
                    )
                _set(session_id, "done", credential={
                    "access_token": str(
                        registered.get("accessToken") or workos["access_token"]
                    ),
                    "refresh_token": str(
                        registered.get("refreshToken") or workos["refresh_token"]
                    ),
                    "user_name": nickname or "Cline 账号",
                })
                return
            raise LoginError(f"等待授权超时。最后状态：{last or '无响应'}")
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
