"""豆包登录适配器：启动浏览器 → 用户登录 → CDP 读 cookie（v0.10）。

**协议来源**：照 DSH 的 `dsh-xdpool`（`lib/index.js` 的 `doubao-auth.ts`）里已验证的流程。

## 和其它渠道的根本区别

CodeArts / TRAE 是**标准 OAuth 回调**：本机起服务器，等上游跳回来。
豆包**没有可用的 OAuth**——它靠**浏览器 cookie 会话**。所以这里必须：

1. 用 `--remote-debugging-port` 启动**用户自己的浏览器**（新 profile，不干扰日常窗口）
2. 让用户在那个窗口里正常扫码/短信登录
3. 通过 **CDP `Storage.getCookies`** 把 cookie 读出来
4. 存进号池

## 两个关键决策（都有真实理由）

**① 必须用用户自己的浏览器**
同一台机器上开一个"陌生浏览器"去登录，用户在那里面没有密码、没有扩展、没有任何会话，
看起来就像"所有地方都被踢下线了"。所以优先用系统默认浏览器，其次才是已知的 Chromium 安装。

**② 每次用独立 profile 目录**
直接用用户日常 profile 会和正在运行的浏览器抢文件锁（`SingletonLock` 等），
表现为"进程起来了却什么都不做"。所以每次新建目录，并先清掉可能残留的锁文件。

## 边界

- 只做**读取** cookie，不注入脚本、不模拟点击——用户在哪一步登录由他自己决定。
- 读完立即 `taskkill /T` 关掉那个浏览器（连渲染子进程一起），不留后台窗口。
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import requests

#: 登录页（用户在这里扫码/短信）。
LOGIN_URL = "https://www.doubao.com/chat/"
#: cookie 归属域。
COOKIE_DOMAIN = "doubao.com"
#: 出现这个 cookie 就算登录成功。
SESSION_COOKIE = "sessionid"
#: 用户从打开窗口到完成登录的总时长上限。
LOGIN_TIMEOUT = 300
#: CDP 端口探测间隔。
POLL_INTERVAL = 1.5


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


# ── 浏览器发现 ────────────────────────────────────────────────────────────

def chromium_candidates() -> list[tuple[str, str]]:
    """已知的 Chromium 系浏览器（Windows 常见安装位置）。

    为什么这么多国产浏览器：用户装什么用什么。硬编码成"只支持 Chrome"会让大部分
    国内用户直接卡在第一步，而它们全都是 Chromium 内核、都能被 CDP 驱动。
    """
    local = os.environ.get("LOCALAPPDATA") or ""
    pf = os.environ.get("PROGRAMFILES") or ""
    pf86 = os.environ.get("PROGRAMFILES(X86)") or os.environ.get("ProgramFiles(x86)") or ""
    entries = [
        ("Chrome", os.path.join(pf, "Google", "Chrome", "Application", "chrome.exe")),
        ("Chrome", os.path.join(pf86, "Google", "Chrome", "Application", "chrome.exe")),
        ("Chrome", os.path.join(local, "Google", "Chrome", "Application", "chrome.exe")),
        ("Edge", os.path.join(pf86, "Microsoft", "Edge", "Application", "msedge.exe")),
        ("Edge", os.path.join(pf, "Microsoft", "Edge", "Application", "msedge.exe")),
        ("Brave", os.path.join(local, "BraveSoftware", "Brave-Browser", "Application", "brave.exe")),
        ("360 极速浏览器", os.path.join(local, "360Chrome", "Chrome", "Application", "360chrome.exe")),
        ("360 安全浏览器", os.path.join(local, "360se6", "Application", "360se.exe")),
        ("QQ 浏览器", os.path.join(pf, "Tencent", "QQBrowser", "QQBrowser.exe")),
        ("夸克", os.path.join(local, "Quark", "Quark", "Application", "Quark.exe")),
    ]
    return [(name, path) for name, path in entries if path and os.path.isfile(path)]


def default_browser() -> tuple[str, str] | None:
    """系统默认浏览器（若不是 Chromium 系返回 None）。

    优先它，是因为用户在那里有密码与登录态——换个浏览器登录会丢掉这些。
    """
    if os.name != "nt":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
        ) as key:
            prog_id = str(winreg.QueryValueEx(key, "ProgId")[0])
    except (OSError, ImportError):
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command") as key:
            command = str(winreg.QueryValueEx(key, "")[0])
    except OSError:
        return None
    # 命令形如 `"C:\...\msedge.exe" --single-argument %1`
    path = command.split('"')[1] if '"' in command else command.split(" ")[0]
    if os.path.isfile(path):
        return (Path(path).stem, path)
    return None


def preferred_login_browser() -> tuple[str, str] | None:
    """先系统默认浏览器，再已知安装。都没有就 None（调用方给可读的失败原因）。

    优先默认浏览器的理由见模块 docstring：换浏览器登录会丢掉用户的密码与登录态。
    """
    chosen = default_browser()
    if chosen is not None:
        return chosen
    candidates = chromium_candidates()
    return candidates[0] if candidates else None


# ── 端口与 profile ────────────────────────────────────────────────────────

def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _prepare_profile() -> Path:
    """新建 profile 目录并清掉可能的锁文件（复用崩溃进程的目录会让浏览器"启动但不干活"）。"""
    directory = Path(tempfile.mkdtemp(prefix="freepool-login-"))
    for name in ("DevToolsActivePort", "SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            (directory / name).unlink()
        except OSError:
            pass
    return directory


# ── CDP 读 cookie ─────────────────────────────────────────────────────────

def wait_for_devtools(port: int, deadline: float) -> str:
    """等 CDP 端口就绪，返回 websocket 地址。"""
    while time.time() < deadline:
        try:
            response = requests.get(f"http://127.0.0.1:{port}/json/version", timeout=2)
            if response.status_code == 200:
                ws = str(response.json().get("webSocketDebuggerUrl") or "")
                if ws:
                    return ws
        except (requests.RequestException, ValueError):
            pass
        time.sleep(0.4)
    return ""


def read_cookies(ws_url: str, timeout: float = 10.0) -> list[dict[str, Any]]:
    """用 CDP `Storage.getCookies` 读浏览器 cookie。

    依赖 Node 那类 `ws` 库吗？不——这里用**最小 CDP 客户端**：HTTP 升级 + 一帧文本。
    够用即可（只要一个方法、一个响应），引入 websocket 依赖不值得。
    """
    import base64
    import struct
    from urllib.parse import urlparse

    parsed = urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    path = parsed.path or "/"
    key = base64.b64encode(secrets.token_bytes(16)).decode()

    with socket.create_connection((host, port), timeout=timeout) as sock:
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(handshake.encode())
        # 读掉握手响应头
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = sock.recv(4096)
            if not chunk:
                raise LoginError("CDP 握手失败（连接被关闭）")
            buffer += chunk

        def send_text(payload: str) -> None:
            data = payload.encode()
            header = bytearray([0x81])
            length = len(data)
            if length < 126:
                header.append(0x80 | length)
            elif length < 65536:
                header.append(0x80 | 126)
                header += struct.pack(">H", length)
            else:
                header.append(0x80 | 127)
                header += struct.pack(">Q", length)
            mask = secrets.token_bytes(4)
            header += mask
            masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))
            sock.sendall(bytes(header) + masked)

        def recv_text() -> str:
            head = sock.recv(2)
            if len(head) < 2:
                return ""
            length = head[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", sock.recv(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", sock.recv(8))[0]
            payload = b""
            while len(payload) < length:
                chunk = sock.recv(length - len(payload))
                if not chunk:
                    break
                payload += chunk
            return payload.decode("utf-8", "replace")

        send_text(json.dumps({"id": 1, "method": "Storage.getCookies", "params": {}}))
        raw = recv_text()
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise LoginError(f"CDP 响应不是 JSON：{raw[:120]}") from exc

    cookies = data.get("result", {}).get("cookies")
    return cookies if isinstance(cookies, list) else []


def pick_cookies(cookies: list[dict[str, Any]]) -> dict[str, str]:
    """只留豆包域下的 cookie（名前缀去点）。"""
    pairs: dict[str, str] = {}
    for cookie in cookies:
        if not isinstance(cookie, dict):
            # CDP 正常不会给非对象；一条坏数据不该让整次登录失败。
            continue
        name = cookie.get("name")
        value = cookie.get("value")
        domain = cookie.get("domain")
        if not isinstance(name, str) or not isinstance(value, str) or not value:
            continue
        if not isinstance(domain, str) or COOKIE_DOMAIN not in domain.lstrip("."):
            continue
        pairs.setdefault(name, value)
    return pairs


# ── 登录主流程（两步式，与其它渠道同一套交互）────────────────────────────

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


def start_login() -> dict[str, Any]:
    """起浏览器并返回一个"占位 URL"（真正的窗口由子进程打开）。

    与 CodeArts/TRAE 的差别：那两个是"给前端一个 URL 让浏览器打开"；
    豆包这里**浏览器由我们启动**（必须带调试端口），所以回给前端的 `url` 只是登录页地址，
    用于在面板上展示/复制——真正的交互窗口是插件拉起的那个。
    """
    browser = preferred_login_browser()
    if browser is None:
        return {"session": "", "status": "failed", "url": "",
                "error": "这台机器上没找到 Chrome / Edge / Brave 等 Chromium 浏览器，"
                         "豆包登录需要其中之一"}
    name, exe = browser
    port = _free_port()
    profile = _prepare_profile()

    session_id = secrets.token_hex(12)
    with _LOCK:
        _SESSIONS[session_id] = {
            "status": "pending", "error": "", "credential": None, "url": LOGIN_URL,
            "browser": f"{name}（调试端口 {port}）",
        }

    def _run() -> None:
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = subprocess.Popen(
                [
                    exe,
                    f"--remote-debugging-port={port}",
                    f"--user-data-dir={profile}",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-features=Translate",
                    LOGIN_URL,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            deadline = time.time() + LOGIN_TIMEOUT
            ws = wait_for_devtools(port, min(deadline, time.time() + 25))
            if not ws:
                raise LoginError(f"浏览器调试端口 {port} 没起来（可能被占用或被安全软件拦截）")

            while time.time() < deadline:
                try:
                    cookies = read_cookies(ws)
                except (LoginError, OSError):
                    time.sleep(POLL_INTERVAL)
                    continue
                pairs = pick_cookies(cookies)
                if pairs.get(SESSION_COOKIE):
                    uid = pairs.get("uin") or pairs[SESSION_COOKIE][:12]
                    _set(session_id, "done", credential={
                        "user_name": f"豆包 {uid[-6:]}",
                        "uid": uid,
                        "cookies": pairs,
                        "access_token": "",  # 豆包不用 bearer，凭据是 cookie 集
                        "refresh_token": "",
                    })
                    return
                time.sleep(POLL_INTERVAL)
            raise LoginError(f"等待登录超时（{LOGIN_TIMEOUT} 秒）——没有读到 {SESSION_COOKIE}")
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            _set(session_id, "failed", error=str(exc)[:300])
        finally:
            if proc is not None and proc.pid:
                # 连渲染子进程一起关，不留后台窗口。
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True, timeout=10, check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    pass
            shutil.rmtree(profile, ignore_errors=True)

    threading.Thread(target=_run, daemon=True).start()
    return {
        "session": session_id, "status": "pending", "url": LOGIN_URL,
        "error": "", "browser": f"{name}（已打开登录窗口）",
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
        }


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)
