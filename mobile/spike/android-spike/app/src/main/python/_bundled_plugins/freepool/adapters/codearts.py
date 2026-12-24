"""CodeArts（华为云）登录适配器：浏览器 OAuth + 本机回调 + ticket 换凭据。

**协议来源**：本项目**没有**逆向，照的是 DSH 的 `dsh-xdpool` 插件
（`vendor/channel-pack/src/login.ts` / `oauth.ts`，本机可读的明文 JS）里已验证可用的流程。
参数与顺序逐项对齐它，改动前请先核对那份实现。

流程（实测无 PKCE、无 DPoP，纯 ticket 轮询）：

```
1. ticketId = uuid4()；secret = 32 字节 hex
2. 本机起回调服务器 http://127.0.0.1:<随机端口>/authentication
3. 拼登录 URL（冒充 JetBrains 插件 snap_jetbrains / 26.3.3）：
     redirect = <CODEARTS_LOGIN_BASE>?IdeaType=jetbrains&auth_callback_url=<回调>…
     loginUrl = <HUAWEI_AUTH_BASE>?service=<redirect>
4. 浏览器登录 → 华为回调 /authentication?secret=…
5. 轮询 <CREDENTIAL_ENDPOINT>?ticket_id=…&secret=… 直到拿到 AK/SK/securityToken
```

⚠️ **这类适配器的本质是"冒充别的客户端"**：`plugin-name: snap_jetbrains` 是它自己的产品标识。
上游随时可能改协议或封禁，所以：
- 失败原因要**原样透给用户**（别翻译成"登录失败"），否则没法排查；
- 本模块**不自动重试登录**，一次失败就让用户重来（自动重试只会让上游更容易封）。
"""
from __future__ import annotations

import secrets as py_secrets
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import requests

# ── 协议常量（照 `dsh-xdpool` 的 login.ts / oauth.ts）────────────────────
CODEARTS_LOGIN_BASE = "https://devcloud.cn-north-4.huaweicloud.com/doer/redirect"
HUAWEI_AUTH_BASE = "https://auth.huaweicloud.com/authui/login.html"
CREDENTIAL_ENDPOINT = "https://snap-access.cn-north-4.myhuaweicloud.com/snap-manager/v1/login/ticket"
PLUGIN_NAME = "snap_jetbrains"
PLUGIN_VERSION = "26.3.3"

#: 回调路径：必须与 `auth_callback_url` 拼进去的一致。
CALLBACK_PATH = "/authentication"
#: 轮询换凭据：最多 120 次、间隔 1s（对齐原实现，总时长约 2 分钟）。
POLL_ATTEMPTS = 120
POLL_INTERVAL = 1.0
#: 等用户点完登录的整体上限。
CALLBACK_TIMEOUT = 180


class LoginError(Exception):
    """登录失败。`message` 直接给用户看（含上游原话）。"""


def _secret() -> str:
    return py_secrets.token_hex(32)


def build_login_url(port: int, ticket_id: str) -> str:
    """拼登录 URL。`auth_callback_url` 必须是本机回环地址，上游按它跳回来。"""
    callback = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
    redirect = (
        f"{CODEARTS_LOGIN_BASE}"
        f"?IdeaType=jetbrains"
        f"&auth_callback_url={requests.utils.quote(callback, safe='')}"
        f"&plugin-name={PLUGIN_NAME}"
        f"&plugin-version={PLUGIN_VERSION}"
        f"&ticket_id={requests.utils.quote(ticket_id, safe='')}"
    )
    return f"{HUAWEI_AUTH_BASE}?service={requests.utils.quote(redirect, safe='')}"


def parse_credential(data: Any) -> dict[str, Any] | None:
    """从换凭据的响应里取 AK/SK/ST。

    上游给过两种形状（`credential.*` 与 `result.*`），**两种都要认**——
    只认一种会让"明明登录成功却报失败"（原实现也正是写了两支）。
    """
    if not isinstance(data, dict):
        return None
    credential = data.get("credential")
    if isinstance(credential, dict):
        access = credential.get("access") or ""
        token = credential.get("securitytoken") or credential.get("securityToken") or ""
        if access and token:
            return {
                "access_key_id": access,
                "secret_access_key": credential.get("secret") or "",
                "security_token": token,
                "expires_at": credential.get("expires_at") or credential.get("expiresAt") or "",
                "domain_id": data.get("domain_id") or "",
                "user_id": data.get("user_id") or "",
                "user_name": data.get("user_name") or "",
            }
    result = data.get("result")
    if isinstance(result, dict):
        ak = result.get("accessKeyId") or ""
        st = result.get("securityToken") or ""
        if ak and st:
            return {
                "access_key_id": ak,
                "secret_access_key": result.get("secretAccessKey") or "",
                "security_token": st,
                "expires_at": result.get("expiration") or result.get("expiresAt") or "",
                "domain_id": data.get("domain_id") or "",
                "user_id": data.get("user_id") or "",
                "user_name": data.get("user_name") or "",
            }
    return None


def poll_credential(ticket_id: str, secret: str) -> dict[str, Any]:
    """轮询换凭据。拿不到就抛 `LoginError`，把最后一次的情况说清。"""
    url = f"{CREDENTIAL_ENDPOINT}?ticket_id={requests.utils.quote(ticket_id, safe='')}" \
          f"&secret={requests.utils.quote(secret, safe='')}"
    headers = {
        "Content-Type": "application/json;charset=UTF-8",
        "plugin-name": PLUGIN_NAME,
        "plugin-version": PLUGIN_VERSION,
    }
    session = requests.Session()
    # 华为云是公网：**保留**系统代理（企业网/代理环境很常见），与本地网关相反。
    session.trust_env = True
    last = ""
    try:
        for attempt in range(POLL_ATTEMPTS):
            if attempt:
                threading.Event().wait(POLL_INTERVAL)
            try:
                response = session.get(url, headers=headers, timeout=15)
            except requests.RequestException as exc:
                last = f"网络错误：{exc}"
                continue
            if response.status_code >= 400:
                last = f"HTTP {response.status_code}：{response.text[:200]}"
                continue
            try:
                data = response.json()
            except ValueError:
                last = f"响应不是 JSON：{response.text[:200]}"
                continue
            parsed = parse_credential(data)
            if parsed:
                return parsed
            last = "响应里没有凭据字段（access/securitytoken）"
    finally:
        session.close()
    raise LoginError(f"换取凭据超时（{POLL_ATTEMPTS} 次轮询）。最后状态：{last or '无响应'}")


class _CallbackHandler(BaseHTTPRequestHandler):
    """接收上游回调。握手成功后把 `secret` 交给主线程。"""

    ticket_id = ""
    secret = ""
    done: threading.Event
    got_secret: str = ""
    error: str = ""

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Requested-With")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(self.path)
        if not parsed.path.startswith(CALLBACK_PATH):
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not found")
            return
        params = parse_qs(parsed.query)
        callback_secret = (params.get("secret") or [""])[0]
        if not callback_secret:
            self.send_response(400)
            self._cors()
            self.end_headers()
            self.wfile.write(b"Missing secret")
            type(self).error = "回调里没有 secret 参数"
            type(self).done.set()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self._cors()
        self.end_headers()
        self.wfile.write("<html><body><h3>登录完成，可以关闭此页面回到 Demiurge。</h3></body></html>"
                         .encode())
        type(self).got_secret = callback_secret
        type(self).done.set()

    def log_message(self, *args) -> None:
        # 回调服务器不该往控制台喷访问日志（含 secret）。
        return


def login(*, open_browser: bool = True) -> dict[str, Any]:
    """走完整登录：起回调 → 开浏览器 → 等回调 → 换凭据。

    返回 `{access_key_id, secret_access_key, security_token, expires_at, ...}`。
    失败抛 `LoginError`（`message` 就是给用户看的原因）。

    **阻塞**：从建回调服务器到拿到凭据，最多约 3 分钟。调用方应放到后台线程/异步任务里，
    别卡住插件主循环。
    """
    ticket_id = str(uuid.uuid4())
    secret = _secret()

    _CallbackHandler.ticket_id = ticket_id
    _CallbackHandler.secret = secret
    _CallbackHandler.done = threading.Event()
    _CallbackHandler.got_secret = ""
    _CallbackHandler.error = ""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    login_url = build_login_url(port, ticket_id)
    try:
        if open_browser:
            try:
                webbrowser.open(login_url)
            except Exception:  # noqa: BLE001 [EXC-留痕] 开浏览器失败不该中断：URL 还会回给用户
                pass
        if not _CallbackHandler.done.wait(CALLBACK_TIMEOUT):
            raise LoginError(f"等待登录超时（{CALLBACK_TIMEOUT} 秒）。请重新发起登录。")
        if _CallbackHandler.error:
            raise LoginError(_CallbackHandler.error)
        return poll_credential(ticket_id, _CallbackHandler.got_secret)
    finally:
        server.shutdown()
        server.server_close()


# ── 两步式登录（v0.8）────────────────────────────────────────────────────

#: 进行中的登录：session_id -> {url, status, account, error, started}
#:
#: 为什么要两步：Demiurge 的插件页是**阻塞 HTTP**。等 3 分钟会卡死界面，
#: 而浏览器又只在用户点击后的短暂窗口里允许 `window.open`（transient activation）。
#: 所以必须"**立刻返回 URL，由前端马上开窗，再轮询结果**"。
_LOGIN_SESSIONS: dict[str, dict[str, Any]] = {}
_LOGIN_LOCK = threading.Lock()


def start_login(*, open_browser: bool = False) -> dict[str, Any]:
    """第一步：起回调服务器、拼好 URL，**立即返回**。

    返回 `{"session": id, "status": "pending", "url": 登录地址}`。
    实际登录在后台线程里等回调；前端拿 `url` 立刻 `window.open`，然后轮询 `login_status`。
    """
    ticket_id = str(uuid.uuid4())
    secret = _secret()

    _CallbackHandler.ticket_id = ticket_id
    _CallbackHandler.secret = secret
    _CallbackHandler.done = threading.Event()
    _CallbackHandler.got_secret = ""
    _CallbackHandler.error = ""

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
    except OSError as exc:
        return {"session": "", "status": "failed",
                "url": "", "error": f"起回调服务器失败：{exc}"}
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    login_url = build_login_url(port, ticket_id)

    session_id = ticket_id  # 复用 ticket 做会话 id：天然唯一，也不用另存映射
    with _LOGIN_LOCK:
        _LOGIN_SESSIONS[session_id] = {
            "url": login_url, "status": "pending", "error": "",
            "account": None, "started": time.time(),
        }

    if open_browser:
        try:
            webbrowser.open(login_url)
        except Exception:  # noqa: BLE001 [EXC-留痕] 开浏览器失败不该中断：URL 已回给前端
            pass

    def _wait() -> None:
        try:
            if not _CallbackHandler.done.wait(CALLBACK_TIMEOUT):
                raise LoginError(f"等待登录超时（{CALLBACK_TIMEOUT} 秒）")
            if _CallbackHandler.error:
                raise LoginError(_CallbackHandler.error)
            account = poll_credential(ticket_id, _CallbackHandler.got_secret)
            with _LOGIN_LOCK:
                entry = _LOGIN_SESSIONS.get(session_id)
                if entry is not None:
                    entry["status"] = "done"
                    entry["account"] = account
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            with _LOGIN_LOCK:
                entry = _LOGIN_SESSIONS.get(session_id)
                if entry is not None:
                    entry["status"] = "failed"
                    entry["error"] = str(exc)[:300]
        finally:
            try:
                server.shutdown()
                server.server_close()
            except Exception:  # noqa: BLE001 [EXC-留痕] 关服务器失败不影响结果
                pass

    threading.Thread(target=_wait, daemon=True).start()
    return {"session": session_id, "status": "pending", "url": login_url, "error": ""}


def login_status(session_id: str) -> dict[str, Any]:
    """第二步：查登录结果。前端每秒轮询一次，拿到 `done`/`failed` 就停。"""
    with _LOGIN_LOCK:
        entry = _LOGIN_SESSIONS.get(session_id)
        if entry is None:
            return {"status": "unknown", "error": "没有这个登录会话（可能已过期）"}
        return {
            "status": entry["status"],
            "error": entry["error"],
            "account": entry["account"],
            "url": entry["url"],
        }


def drop_session(session_id: str) -> None:
    """清理会话（登完/放弃后调，避免内存里越攒越多）。"""
    with _LOGIN_LOCK:
        _LOGIN_SESSIONS.pop(session_id, None)
