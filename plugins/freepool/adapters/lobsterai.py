"""LobsterAI（有道）登录适配器：本机回调 + authCode 换凭据（v0.11）。

**协议来源**：照 DSH 的 `dsh-xdpool`（`vendor/channel-pack/pack.js` 的 `lobsterai.ts`：
`createLobsteraiLoginSession` / `buildLobsteraiLoginUrl` / `exchangeLobsteraiAuthCode`）。

```
1. session = { uuid: uuid4(), firstKeyfrom: String(Date.now()) }
   state   = uuid4()

2. 本机回 http://127.0.0.1:<port>/auth/callback?code=…&state=…

3. 授权页 {portalBase}/portal#/login
     ?source=electron&redirect_uri=<回调>&state=<state>
   （注意是 **hash 路由** #/login —— 拼成普通 path 会 404）

4. POST {apiBase}/api/auth/exchange
     { authCode, firstKeyfrom, latestKeyfrom, uuid, version }
   → 凭据
```

## 两个必须带对的字段

- `firstKeyfrom` / `latestKeyfrom`：**毫秒时间戳**，服务端拿它们算会话新鲜度。写死或写错单位会被拒。
- `state` 回来必须**逐字匹配**：回调带错 state 说明是别的会话（或被伪造），必须拒。
"""
from __future__ import annotations

import secrets
import threading
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests

PRODUCT: dict[str, str] = {
    # 🔴 域名逐字对照 xdpool 的 `LOBSTERAI_PORTAL_BASE` / `LOBSTERAI_API_BASE`
    # （2026-12-01 复核）。原来写成 `https://lobster.ai` —— 那是**一家卖 .AI 域名的
    # 停放页**（实测 title：`Own the Future with this .AI Domain`），不是有道的产品站；
    # 登录页因此永远打不开正确的授权界面。
    "portal_base": "https://lobsterai.youdao.com",
    "api_base": "https://lobsterai-server.youdao.com",
    "client_version": "2.0.0",
    "label": "LobsterAI",
}

EXCHANGE_PATH = "/api/auth/exchange"
CALLBACK_PATH = "/auth/callback"

REQUEST_TIMEOUT = 30
#: 等用户登完的上限（原实现 10 分钟）。
LOGIN_TIMEOUT = 600


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


def build_login_url(port: int, state: str) -> str:
    """拼授权页 URL。`#/login` 是 hash 路由，不能写成 `/portal/login`。"""
    redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
    query = urlencode({
        "source": "electron",
        "redirect_uri": redirect_uri,
        "state": state,
    })
    return f"{PRODUCT['portal_base']}/portal#/login?{query}"


def parse_callback(raw_path: str, expected_state: str) -> str:
    """从回调里取 authCode；state 不匹配直接拒。"""
    query = parse_qs(urlparse(raw_path).query)
    code = (query.get("code") or [""])[0]
    state = (query.get("state") or [""])[0]
    if not code:
        raise LoginError("回调里没有 code")
    if state != expected_state:
        # state 不匹配说明不是我们发起的那个会话，必须拒（防会话拼接）。
        raise LoginError(f"回调 state 不匹配（期望 {expected_state[:8]}…，收到 {state[:8]}…）")
    return code


def exchange(auth_code: str, session: dict[str, str]) -> dict[str, Any]:
    """第二步：authCode 换凭据。"""
    body = {
        "authCode": auth_code,
        "firstKeyfrom": session["first_keyfrom"],
        "latestKeyfrom": str(int(time.time() * 1000)),
        "uuid": session["uuid"],
        "version": PRODUCT["client_version"],
    }
    session_http = requests.Session()
    session_http.trust_env = True
    try:
        response = session_http.post(
            f"{PRODUCT['api_base']}{EXCHANGE_PATH}",
            json=body,
            headers={"Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LoginError(f"exchange 连接失败：{exc}") from exc
    finally:
        session_http.close()
    if response.status_code >= 400:
        raise LoginError(f"exchange 失败（HTTP {response.status_code}）：{response.text[:200]}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise LoginError(f"exchange 响应不是 JSON：{response.text[:200]}") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    record = data if isinstance(data, dict) else payload
    if not isinstance(record, dict):
        raise LoginError("exchange 响应格式不对")
    token = str(record.get("accessToken") or record.get("access_token") or "")
    if not token:
        raise LoginError(f"exchange 响应缺 accessToken：{str(record)[:200]}")
    return {
        "access_token": token,
        "refresh_token": str(record.get("refreshToken") or record.get("refresh_token") or ""),
        "user_name": str(record.get("nickname") or record.get("userName") or "") or "LobsterAI 账号",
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


def start_login(channel: str = "lobsterai") -> dict[str, Any]:
    """第一步：起回调服务器、拼好 URL 立即返回，等回调在后台跑。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    session_vals = {
        "uuid": str(uuid.uuid4()),
        "first_keyfrom": str(int(time.time() * 1000)),
    }
    state = str(uuid.uuid4())
    session_id = secrets.token_hex(12)
    holder: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
            if not self.path.startswith(CALLBACK_PATH):
                self.send_response(404)
                self.end_headers()
                return
            holder["path"] = self.path
            body = "登录完成，可以关闭此页面。".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            holder["done"] = "1"

        def log_message(self, *args) -> None:
            return  # 回调带 code，不写访问日志

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except OSError as exc:
        return {"session": "", "status": "failed", "url": "", "error": f"起回调服务器失败：{exc}"}
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    login_url = build_login_url(port, state)

    with _LOCK:
        _SESSIONS[session_id] = {
            "status": "pending", "error": "", "credential": None, "url": login_url,
        }

    def _wait() -> None:
        deadline = time.time() + LOGIN_TIMEOUT
        try:
            while time.time() < deadline and "done" not in holder:
                time.sleep(0.3)
            if "done" not in holder:
                raise LoginError(f"等待登录超时（{LOGIN_TIMEOUT} 秒）")
            code = parse_callback(holder["path"], state)
            credential = exchange(code, session_vals)
            _set(session_id, "done", credential=credential)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            _set(session_id, "failed", error=str(exc)[:300])
        finally:
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001 [EXC-留痕] 关服务器失败不影响结果
                pass

    threading.Thread(target=_wait, daemon=True).start()
    return {"session": session_id, "status": "pending", "url": login_url, "error": ""}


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
