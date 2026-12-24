"""TRAE（字节）登录适配器：浏览器授权 + 本机回调 + ExchangeToken。

**协议来源**：本项目**没有**逆向，照的是 DSH 的 `dsh-xdpool` 插件
（`vendor/channel-pack/pack.js` 的 `buildTraeLoginURL` / `parseTraeCallbackDetailed` /
`exchangeTraeCallback`，本机可读的明文 JS）里已验证可用的流程。参数逐项对齐它。

流程（与 CodeArts 同构：本机回调 + 轮询结果）：

```
1. 为本次新授权生成机器编号和设备编号
2. 本机起回调服务器 http://127.0.0.1:<端口>/authorize
3. 拼授权 URL（consoleHost = https://www.trae.cn）：
     /authorization?login_version=1&auth_from=solo&login_channel=native_ide
       &plugin_version=…&auth_type=local&client_id=en1oxy7wnw8j9n
       &redirect=0&login_trace_id=…&auth_callback_url=<回调>
       &machine_id=…&device_id=…&x_device_id=…&x_machine_id=…
       &x_device_brand=PC&x_device_type=PC&x_os_version=1.0
       &x_app_version=0.1.52&x_app_type=stable
4. 用户授权后 TRAE 跳回 /authorize?userInfo=…&userJwt=… 或 ?authCodeInfo=…
5. 拿 refreshToken 去 ExchangeToken 换 accessToken
     POST https://api.trae.com.cn/cloudide/api/v3/trae/oauth/ExchangeToken
     {ClientID, RefreshToken, ClientSecret: "-", UserID: ""}
```

⚠️ 同 CodeArts：这类适配器的本质是**冒充官方 IDE 客户端**（`x_app_type=stable`、
`x_app_version=0.1.52`）。上游随时可能改协议或封禁，失败原因必须**原样透给用户**。
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests

# ── 协议常量（照 dsh-xdpool 的 TRAE 对象）────────────────────────────────
CONSOLE_HOST = "https://www.trae.cn"
OAUTH_HOST = "https://api.trae.com.cn"
CLIENT_ID = "en1oxy7wnw8j9n"
APP_ID = "6eefa01c-1036-4c7e-9ca5-d891f63bfcd8"
IDE_VERSION = "0.1.52"
PLUGIN_VERSION = "2.3.62834"
USER_AGENT = "Trae/0.1.52"

EXCHANGE_PATH = "/cloudide/api/v3/trae/oauth/ExchangeToken"
USER_INFO_PATH = "/cloudide/api/v3/trae/GetUserInfo"
CALLBACK_PATH = "/authorize"

REQUEST_TIMEOUT = 30


class LoginError(Exception):
    """登录失败。`message` 直接给用户看（含上游原话）。"""


def _machine_id() -> str:
    return secrets.token_hex(32)


def _device_id() -> str:
    return str(10**14 + secrets.randbelow(9 * 10**14))


def _login_trace_id(machine_id: str, device_id: str) -> str:
    return (machine_id + device_id)[-16:].zfill(16)


def build_login_url(callback_url: str, machine_id: str, device_id: str) -> str:
    """拼授权 URL。参数名逐项对齐原实现（`auth_callback_url` 拼错就收不到回调）。"""
    params = {
        "login_version": "1",
        "auth_from": "solo",
        "login_channel": "native_ide",
        "plugin_version": PLUGIN_VERSION,
        "auth_type": "local",
        "client_id": CLIENT_ID,
        "redirect": "0",
        "login_trace_id": _login_trace_id(machine_id, device_id),
        "auth_callback_url": callback_url,
        "machine_id": machine_id,
        "device_id": device_id,
        "x_device_id": device_id,
        "x_machine_id": machine_id,
        "x_device_brand": "PC",
        "x_device_type": "PC",
        "x_os_version": "1.0",
        "x_app_version": IDE_VERSION,
        "x_app_type": "stable",
    }
    return f"{CONSOLE_HOST}/authorization?{urlencode(params)}"


def _parse_json_param(raw: str) -> dict[str, Any]:
    """回调里的 `userInfo`/`userJwt` 可能是 URL 编码过的 JSON，两种都认。"""
    if not raw:
        return {}
    for candidate in (raw, requests.utils.unquote(raw)):
        try:
            parsed = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def parse_callback(raw_url: str) -> dict[str, Any]:
    """解析回调参数。缺关键字段时抛 `LoginError`（别把半截凭据当成功）。"""
    try:
        query = parse_qs(urlparse(raw_url).query)
    except ValueError as exc:
        raise LoginError(f"回调 URL 无法解析：{exc}") from exc

    def first(key: str) -> str:
        values = query.get(key) or [""]
        return values[0]

    user_info = _parse_json_param(first("userInfo"))
    user_jwt = _parse_json_param(first("userJwt"))

    refresh_token = first("refreshToken") or str(user_jwt.get("RefreshToken") or "")
    access_token = str(user_jwt.get("Token") or "")
    # 有的授权页只回一个 authCode（可能要再换一次），这里一并收下。
    auth_code = first("code") or first("authCode")
    auth_code_info = _parse_json_param(first("authCodeInfo"))
    if not auth_code and isinstance(auth_code_info, dict):
        auth_code = str(auth_code_info.get("code") or auth_code_info.get("authCode") or "")

    nickname = str(user_info.get("ScreenName") or "")
    uid = str(user_info.get("UserID") or "")
    tenant = str(user_info.get("TenantID") or "")

    if not (refresh_token or access_token or auth_code):
        raise LoginError("回调里没有可用凭据（refreshToken / accessToken / authCode 都为空）")
    return {
        "refresh_token": refresh_token,
        "access_token": access_token,
        "auth_code": auth_code,
        "uid": uid,
        "nickname": nickname,
        "tenant_id": tenant,
    }


def exchange_token(refresh_token: str) -> dict[str, Any]:
    """用 refreshToken 换 accessToken。

    `ClientSecret: "-"` 是原实现里的固定值——不是笔误，是那个接口的约定。
    """
    url = f"{OAUTH_HOST}{EXCHANGE_PATH}"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    body = {
        "ClientID": CLIENT_ID,
        "RefreshToken": refresh_token,
        "ClientSecret": "-",
        "UserID": "",
    }
    session = requests.Session()
    session.trust_env = True  # TRAE 是公网，保留系统代理
    try:
        response = session.post(url, headers=headers, json=body, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as exc:
        raise LoginError(f"ExchangeToken 连接失败（{type(exc).__name__}）") from exc
    finally:
        session.close()
    if response.status_code >= 400:
        raise LoginError(f"ExchangeToken 失败（HTTP {response.status_code}）")
    try:
        data = response.json()
    except ValueError as exc:
        raise LoginError("ExchangeToken 响应不是 JSON") from exc

    if not isinstance(data, dict):
        raise LoginError("ExchangeToken 响应缺少 Result")
    result = data.get("Result") or data.get("result") or {}
    if not isinstance(result, dict):
        raise LoginError("ExchangeToken 响应缺少 Result")
    token = str(result.get("Token") or result.get("token") or result.get("accessToken") or "")
    if not token:
        raise LoginError("ExchangeToken 响应缺少 Token")
    return {
        "access_token": token,
        "refresh_token": str(result.get("RefreshToken") or result.get("refreshToken") or refresh_token),
        "expires_at": result.get("TokenExpireAt") or 0,
        "uid": str(result.get("UserID") or ""),
        "nickname": str(result.get("ScreenName") or ""),
    }


# ── 两步式登录（与 CodeArts 同一套交互）──────────────────────────────────

_CALLBACK_TIMEOUT = 600  # TRAE 官方给 10 分钟


@dataclass
class _CallbackState:
    done: threading.Event = field(default_factory=threading.Event)
    verified: threading.Event = field(default_factory=threading.Event)
    raw_url: str = ""
    error: str = ""


def start_login(*, open_login_first: bool = False,
                persist_credential: Callable[[dict[str, Any]], bool] | None = None,
                network_ready: Callable[[], bool] | None = None) -> dict[str, Any]:
    """启动回调监听。手机先走网页登录，授权结果在后台等待。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    machine_id = _machine_id()
    device_id = _device_id()
    expected_trace = _login_trace_id(machine_id, device_id).encode("ascii")
    state = _CallbackState()
    callback_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requested_path, _, query = self.path.partition("?")
            if requested_path != CALLBACK_PATH:
                self.send_response(404)
                self.end_headers()
                return
            # TRAE 官网只接收精确 /authorize，并把授权请求的 trace 原样带回。
            try:
                trace = parse_qs(query, max_num_fields=96).get("loginTraceID", [])
                if len(trace) != 1 or not secrets.compare_digest(trace[0].encode("utf-8"), expected_trace):
                    raise LoginError("授权回调与本次登录不匹配，请从 Demiurge 重新打开授权页")
                parsed = parse_callback(self.path)
                if not (parsed["refresh_token"] or parsed["access_token"]):
                    raise LoginError("TRAE 授权回调没有可入池的令牌")
            except (LoginError, ValueError) as exc:
                message = str(exc) if isinstance(exc, LoginError) else "TRAE 授权回调参数无效"
                self._reply(400, message)
                return
            with callback_lock:
                if not state.raw_url:
                    state.raw_url = self.path
                    state.done.set()
            if network_ready is not None:
                status, message = 202, "已收到 TRAE 授权。请返回 Demiurge 完成登录和入池。"
            elif not state.verified.wait(REQUEST_TIMEOUT + 5):
                status, message = 202, "正在验证 TRAE 授权，请返回 Demiurge 查看结果。"
            elif state.error:
                status, message = 502, f"TRAE 授权验证失败：{state.error}"
            elif persist_credential is not None:
                status, message = 200, "TRAE 授权成功，已加入账号池。请返回 Demiurge。"
            else:
                status, message = 200, "TRAE 授权验证成功。请返回 Demiurge 完成入池。"
            self._reply(status, message)

        def _reply(self, status: int, message: str) -> None:
            body = message.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            return  # 回调里带凭据，不写访问日志

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except OSError as exc:
        return {"session": "", "status": "failed", "url": "", "error": f"起回调服务器失败：{exc}"}
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    callback_url = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
    login_url = build_login_url(callback_url, machine_id, device_id)
    if open_login_first:
        # 无 TRAE 会话的手机浏览器可能停在授权页的「网络错误」，直接走官方登录入口。
        login_query = urlencode({"login_platform": "solo", "redirect_url": login_url})
        login_url = f"{CONSOLE_HOST}/login?{login_query}"
    session_id = secrets.token_hex(12)

    def _wait() -> None:
        try:
            deadline = time.monotonic() + _CALLBACK_TIMEOUT
            if not state.done.wait(_CALLBACK_TIMEOUT):
                raise LoginError(f"等待授权超时（{_CALLBACK_TIMEOUT} 秒）")
            # 部分 Android 系统会禁止退到后台的应用联网，收到回调后先让用户返回。
            while network_ready is not None and not network_ready():
                if time.monotonic() >= deadline:
                    raise LoginError("等待返回 Demiurge 超时，请重新发起登录")
                time.sleep(0.25)
            parsed = parse_callback(state.raw_url)
            if parsed["refresh_token"]:
                credential = exchange_token(parsed["refresh_token"])
            elif parsed["access_token"]:
                # 只有 accessToken 时也能加入号池，模型目录靠刷新补齐。
                credential = {
                    "access_token": parsed["access_token"],
                    "refresh_token": "",
                    "expires_at": 0,
                    "uid": parsed["uid"],
                    "nickname": parsed["nickname"],
                }
            else:
                raise LoginError("上游仅返回授权码，未发放可入池的凭据")
            credential["uid"] = credential.get("uid") or parsed["uid"]
            if not credential["uid"]:
                from trae_sender import fetch_trae_userinfo

                user = fetch_trae_userinfo(credential["access_token"])
                if not user.get("ok") or not user.get("uid"):
                    raise LoginError("TRAE 未能确认凭据对应的账号，暂未入池")
                credential["uid"] = user["uid"]
                credential["nickname"] = user.get("phone") or user.get("email") or user.get("screen_name") or ""
            credential["device_id"] = device_id
            credential["machine_id"] = machine_id
            credential["user_name"] = (
                credential.get("nickname") or parsed["nickname"] or credential.get("uid") or ""
            )
            if persist_credential is not None and not persist_credential(credential):
                raise LoginError("TRAE 凭据已验证，账号池写入失败")
            _set_result(session_id, "done", credential=credential, persisted=persist_credential is not None)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            state.error = str(exc) if isinstance(exc, LoginError) else f"授权验证异常（{type(exc).__name__}）"
            _set_result(session_id, "failed", error=state.error)
        finally:
            state.verified.set()
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001 [EXC-留痕] 关服务器失败不影响结果
                pass

    _SESSIONS[session_id] = {"status": "pending", "error": "", "credential": None, "url": login_url}
    threading.Thread(target=_wait, daemon=True).start()
    return {"session": session_id, "status": "pending", "url": login_url, "error": ""}


#: 进行中的登录：session_id → 状态。与 CodeArts 同构。
_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _set_result(session_id: str, status: str, *, credential: dict | None = None,
                error: str = "", persisted: bool = False) -> None:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["status"] = status
            entry["credential"] = credential
            entry["error"] = error
            entry["persisted"] = persisted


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
            "persisted": entry.get("persisted", False),
        }


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)

