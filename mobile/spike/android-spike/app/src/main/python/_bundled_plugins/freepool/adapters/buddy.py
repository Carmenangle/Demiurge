"""WorkBuddy / CodeBuddy（腾讯）登录适配器：auth/state → 轮询 token → 账号。

**协议来源**：照 DSH 的 `dsh-xdpool`（`vendor/channel-pack/pack.js` 的 `buddy-auth.ts`：
`fetchAuthState` / `loopGetToken` / `getAccount`）里已验证的流程。

与 CodeArts/TRAE 的差别：**没有浏览器回调**。它先用 `auth/state` 换一个 `state` +
`authUrl`，用户在那个页面登完之后，服务端把 token 挂在 `state` 上，客户端**轮询**取走。

```
POST {endpoint}/v2/plugin/auth/state?platform={platform}
  Headers: User-Agent, X-Domain, X-*-No-Authorization: true
  → { state, authUrl }

GET  {endpoint}/v2/plugin/auth/token?state=…      轮询（最长 5 分钟）
  → token

GET  {endpoint}{LOGIN_ACCOUNT_PATH}?state=…       拿账号（X-Domain 回填）
```

**国内版与国际版是两个不同的服务**（endpoint / platform / UA 全不同），不能混用。
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from typing import Any

import requests

#: 两档产品身份。字段与 pack.js 里的 CODEBUDDY / WORKBUDDY 一致。
PRODUCTS: dict[str, dict[str, str]] = {
    "buddy": {
        "endpoint": "https://copilot.tencent.com",
        "api_domain": "copilot.tencent.com",
        "platform": "ide",
        "user_agent": "CodeBuddyIDE/1.106.1",
        "label": "CodeBuddy",
    },
    "workbuddy": {
        "endpoint": "https://www.workbuddy.ai",
        "api_domain": "www.workbuddy.ai",
        "platform": "workbuddy-ai",
        "user_agent": "WorkBuddy/5.5.2 WorkBuddy AI/5.5.2 CLI/5.5.2",
        "label": "WorkBuddy 国际版",
    },
}

AUTH_STATE_PATH = "/v2/plugin/auth/state"
AUTH_TOKEN_PATH = "/v2/plugin/auth/token"
LOGIN_ACCOUNT_PATH = "/v2/plugin/auth/account"

#: 轮询上限与间隔（对齐原实现的 5 分钟 / 1 秒）。
LOGIN_TIMEOUT = 300
POLL_INTERVAL = 1.0
#: 单次请求超时。
REQUEST_TIMEOUT = 30


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


def _headers(product: dict[str, str], *, no_auth: bool = False,
             domain: str = "") -> dict[str, str]:
    """按产品身份拼请求头。

    `X-Domain` 必须与端点一致：服务端用它区分租户/区域，错了会拿不到账号。
    """
    headers = {
        "User-Agent": product["user_agent"],
        "X-Domain": domain or product["api_domain"],
        "Content-Type": "application/json",
    }
    if no_auth:
        # 登录阶段还没有凭据，必须显式声明"不要带 Authorization"。
        headers["X-No-Authorization"] = "true"
        headers["X-No-User-Id"] = "true"
        headers["X-No-Enterprise-Id"] = "true"
        headers["X-No-Department-Info"] = "true"
    return headers


def fetch_auth_state(channel: str) -> tuple[str, str]:
    """第一步：换 `(state, authUrl)`。"""
    product = PRODUCTS.get(channel)
    if product is None:
        raise LoginError(f"不支持的渠道：{channel}")
    url = f"{product['endpoint']}{AUTH_STATE_PATH}?platform={product['platform']}"
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(url, headers=_headers(product, no_auth=True), timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise LoginError(f"auth/state 连接失败：{exc}") from exc
    finally:
        session.close()
    if response.status_code >= 400:
        raise LoginError(f"auth/state 失败（HTTP {response.status_code}）：{response.text[:200]}")
    try:
        data = response.json().get("data") or {}
    except (ValueError, AttributeError) as exc:
        raise LoginError(f"auth/state 响应无法解析：{response.text[:200]}") from exc
    state = str(data.get("state") or "")
    auth_url = str(data.get("authUrl") or "")
    if not state or not auth_url:
        raise LoginError(f"auth/state 响应缺 state/authUrl：{json.dumps(data)[:200]}")
    return state, auth_url


def fetch_account(channel: str, state: str, token: str, domain: str = "") -> dict[str, Any]:
    """第三步：拿账号信息。失败返回空字典（账号只是展示名，缺了不影响凭据可用）。"""
    product = PRODUCTS.get(channel)
    if product is None:
        return {}
    url = f"{product['endpoint']}{LOGIN_ACCOUNT_PATH}?state={requests.utils.quote(state, safe='')}"
    headers = _headers(product, domain=domain)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        if response.status_code >= 400:
            return {}
        payload = response.json()
    except (requests.RequestException, ValueError):
        return {}
    finally:
        session.close()
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, dict) else {}


# ── 两步式登录 ────────────────────────────────────────────────────────────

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


def start_login(channel: str = "buddy") -> dict[str, Any]:
    """第一步：换 state 与 authUrl，**立即返回**（前端马上开窗），轮询在后台跑。"""
    if channel not in PRODUCTS:
        return {"session": "", "status": "failed", "url": "",
                "error": f"不支持的渠道：{channel}"}
    session_id = secrets.token_hex(12)
    with _LOCK:
        _SESSIONS[session_id] = {"status": "pending", "error": "", "credential": None, "url": ""}
    try:
        state, auth_url = fetch_auth_state(channel)
    except LoginError as exc:
        _set(session_id, "failed", error=str(exc)[:300])
        return {"session": session_id, "status": "failed", "url": "", "error": str(exc)[:300]}
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["url"] = auth_url

    def _poll() -> None:
        product = PRODUCTS[channel]
        deadline = time.time() + LOGIN_TIMEOUT
        url = f"{product['endpoint']}{AUTH_TOKEN_PATH}?state={requests.utils.quote(state, safe='')}"
        headers = _headers(product, no_auth=True)
        session = requests.Session()
        session.trust_env = True
        last = ""
        try:
            while time.time() < deadline:
                time.sleep(POLL_INTERVAL)
                try:
                    response = session.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
                except requests.RequestException as exc:
                    last = f"网络错误：{exc}"
                    continue
                if response.status_code >= 400:
                    last = f"HTTP {response.status_code}"
                    continue
                try:
                    payload = response.json()
                except ValueError:
                    last = "响应不是 JSON"
                    continue
                data = payload.get("data") if isinstance(payload, dict) else None
                if not data:
                    continue  # 还没登完，继续等
                token = str(data.get("token") or data.get("accessToken") or "")
                if not token:
                    last = "响应缺 token"
                    continue
                domain = str(data.get("domain") or "")
                account = fetch_account(channel, state, token, domain)
                nickname = str(
                    account.get("nickname") or account.get("name") or account.get("userName") or ""
                )
                _set(session_id, "done", credential={
                    "access_token": token,
                    "refresh_token": str(data.get("refreshToken") or ""),
                    "user_name": nickname or f"{product['label']} 账号",
                    "uid": str(account.get("userId") or account.get("uid") or ""),
                    "domain": domain or product["api_domain"],
                })
                return
            raise LoginError(f"获取 token 超时（{LOGIN_TIMEOUT} 秒）。最后状态：{last or '无响应'}")
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            _set(session_id, "failed", error=str(exc)[:300])
        finally:
            session.close()

    threading.Thread(target=_poll, daemon=True).start()
    return {"session": session_id, "status": "pending", "url": auth_url, "error": ""}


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
        }


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)
