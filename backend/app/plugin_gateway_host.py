"""插件自带网关进程的宿主（v0.3 M5）：拉起 / 探活 / 停止。

**为什么需要这一层**：用户要的是一个"装了就等于有了号池"的插件——登录账号、轮换、限流
都在插件自己那套逻辑里。那套逻辑必然要跑代码，而 Demiurge 的红线是**外部插件代码不在核心
进程内执行**（没有沙箱前 importlib 未知模块＝任意代码执行）。

于是落点定成：**插件以自己的进程运行**（跟用户已装的那个 XD Pool 插件同构），核心只做
"拉起它、探它活没活、让它停"这三件事，把它当成一个普通的 OpenAI 兼容网关来用。

三条边界（比"核心内执行"安全一档，但仍须守住）：

1. **不碰登录与令牌**。本模块只处理进程生命周期，从不读插件的数据目录、不代存 cookie。
   `provider_endpoint.auth == "user_state"` 的语义在这里退化为"key 由用户在自己那张
   模型卡上填"，插件拿到了什么凭据是它自己进程里的事。
2. **只拉起插件目录内的脚本**。`command` 必须落在 `DATA_DIR/plugins/<id>/` 之下，
   或是一个已在 PATH 上的解释器（python/node 这类）而 `args[0]` 落在插件目录内。
   拒绝绝对路径指向任意位置——否则 manifest 就成了"想执行什么就执行什么"的投递口。
3. **绝不阻塞核心**。拉起在后台线程里做，就绪探测有超时上限；拉不起来如实登记失败，
   **不影响** Demiurge 启动，也不影响其它插件与网关。

**为什么住在 `app/` 根而不是 `services/`**（与 `data_layout`、`plugin_runtime` 同一理由）：
本模块要读装载器的声明，而 import-linter 合同禁止 `services → plugin_runtime`。落在 `app/` 根
让两条合同都无需豁免。
"""
from __future__ import annotations

import importlib.util
import logging
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import quote
from pathlib import Path
from typing import Any

import requests

from app import plugin_gateway_keys, plugin_runtime

_LOG = logging.getLogger("uvicorn.error")

#: 就绪探测的超时与轮询节奏。插件进程可能要拉依赖/扫码，给到 45s 后如实报超时。
READY_TIMEOUT = 45.0
_POLL_INTERVAL = 0.5
#: 允许的"解释器名"（不带路径时按 PATH 找）。只放行这两类，别的要求给插件目录内的绝对路径。
_INTERPRETERS = ("python", "python3", "python.exe", "node", "node.exe", "bun", "bun.exe")

_LOCK = threading.RLock()
_PROCS: dict[str, subprocess.Popen] = {}
_STATE: dict[str, dict[str, Any]] = {}
#: 每个插件的**启动代号**：每拉起一次 +1，`stop()` 也 +1。
#:
#: 🔴 这是 P1-3 竞态的解法。`_wait_ready` 是后台线程，它可能在 `stop()` 已经把
#: `_STATE` 清掉之后才探测成功，于是把 `{"state": "running"}` **写回**——
#: 用户点"停止"后界面又变回"运行中"，而进程其实已经死了。
#: 有了代号，线程在每次写状态前先确认"我还是当前这一轮吗"，过期就闭嘴退出。
_GEN: dict[str, int] = {}

#: 进程内网关：provider_id → 已在跑的 server 对象（Android 专用，见 `_start_inproc`）。
_INPROC: dict[str, Any] = {}
#: 进程内网关的模块：provider_id → 插件的 `serve` 模块（停止时要 `_STOP_EVENT.set()`）。
_INPROC_MODULES: dict[str, Any] = {}


def _is_android() -> bool:
    """Chaquopy 才有的 API。桌面端恒 False ⇒ 进程内分支在桌面上永远走不到。"""
    return hasattr(sys, "getandroidapilevel")


def _inproc_allowed(plugin_id: str) -> bool:
    """进程内宿主**只对随包出厂的插件**放行（2026-12-06 用户拍板的口径）。

    红线原文是「外部插件代码不在核心进程内执行」——指用户自行安装的第三方包。
    随 APK 出厂、与 App 同一签名的包是另一档信任，由 `plugin_runtime.seed_bundled_plugins`
    写进 `.bundled.json` 登记表；用户自己装一份同名插件拿不到这条登记。
    """
    return _is_android() and plugin_runtime.is_bundled(plugin_id)


def _plugin_dir(plugin_id: str) -> Path:
    return plugin_runtime.plugins_dir() / plugin_id


def _resolve_command(provider: dict[str, Any]) -> tuple[list[str], str]:
    """把声明解析成可执行的 argv，并做**目录约束**校验。

    返回 `(argv, 问题原因)`；原因为空串表示通过。任何越界都返回原因而不是抛异常——
    调用方要能把"为什么起不来"原样报给用户。
    """
    command = str(provider.get("command") or "").strip()
    args = [str(item) for item in (provider.get("args") or [])]
    if not command:
        return [], "没有声明 command"

    plugin_id = str(provider.get("plugin_id") or "")
    root = _plugin_dir(plugin_id).resolve()
    if not root.is_dir():
        return [], f"插件目录不存在：{root}"

    def inside(path: Path) -> bool:
        try:
            path.resolve().relative_to(root)
            return True
        except (ValueError, OSError):
            return False

    # 情况一：command 是插件目录内的路径（含相对写法 "./start.py"）
    candidate = Path(command)
    if not candidate.is_absolute():
        candidate = root / command
    if candidate.is_file():
        target = candidate.resolve()
        if not inside(target):
            return [], f"command 越出插件目录：{target}"
        argv = [str(target), *args]
        # .py 需要解释器：优先用声明里的解释器名（下面情况二会校验），否则用当前解释器。
        if target.suffix.lower() == ".py":
            argv.insert(0, str(_python_exe()))
        return argv, ""

    # 情况二：command 是解释器名，真正脚本在 args[0]（必须在插件目录内）
    base = Path(command).name
    if base in _INTERPRETERS or base.lower() in _INTERPRETERS:
        executable = shutil.which(command)
        if not executable:
            return [], f"找不到解释器：{command}"
        if not args:
            return [], "用解释器启动时必须给出脚本路径（args[0]）"
        script = Path(args[0])
        if not script.is_absolute():
            script = root / script
        if not script.is_file():
            return [], f"脚本不存在：{script}"
        if not inside(script):
            return [], f"脚本越出插件目录：{script.resolve()}"
        return [executable, str(script.resolve()), *args[1:]], ""

    return [], f"command 不合法（须为插件目录内路径或已装的解释器）：{command}"


def _python_exe() -> Path:
    """当前解释器（用来跑插件目录里的 .py）。"""
    import sys

    return Path(sys.executable)


def _probe_ready(url: str) -> bool:
    """就绪探测：任何 <400 的响应都算起来了（不需要业务成功）。"""
    try:
        session = requests.Session()
        # 插件网关是本地进程，系统代理只会把它送去 Clash（与对话链同口径）。
        session.trust_env = False
        try:
            response = session.get(url, timeout=2.0, allow_redirects=False)
            return response.status_code < 400
        finally:
            session.close()
    except requests.RequestException:
        return False


def status(provider_id: str) -> dict[str, Any]:
    """当前状态（只读）：`running / starting / stopped / failed` + 原因。

    🔴 **进程活着 ≠ 服务就绪**：`running` 只由「就绪探测已通过」这一事实给出（`_STATE` 里
    `state=="running"`），**不能**只看 `Popen.poll() is None`。Windows 上刚 fork 出来的子进程
    有一小段时间活着但还没跑起来、更没监听端口；把它报成 running，用户会以为网关好了，
    实际请求全挂（2026-11-29 实测：crash 脚本刚起那瞬被报 running）。

    同理，进程已退出时要**就地**判 failed，不依赖后台线程先改写状态。
    """
    with _LOCK:
        state = dict(_STATE.get(provider_id) or {})
        proc = _PROCS.get(provider_id)
        inproc = _INPROC.get(provider_id)
    if inproc is not None:
        # 进程内网关：server 还挂在本进程里就是运行中（`serve_forever` 只在 shutdown 时退出，
        # 没有"进程已退出"这种中间态可观察）。
        state.setdefault("state", "running")
        state["state"] = "running"
        state["inproc"] = True
        return state
    current = state.get("state")
    if proc is not None:
        code = proc.poll()
        if code is not None:
            if current in ("starting", "running"):
                state["state"] = "failed"
                state.setdefault("reason", f"进程已退出（code={code}）")
        elif current == "running":
            state["state"] = "running"
        elif current == "failed":
            # 进程还在（比如起是起来了但一直没就绪被判超时）⇒ 保持 failed，
            # 不能被"活着"覆盖成 starting，否则用户永远看不到超时这个事实。
            state["state"] = "failed"
        else:
            # 活着但还没探测到就绪：如实停在 starting，不提前报成功。
            state["state"] = "starting"
    else:
        state.setdefault("state", "stopped")
    return state


def _wait_ready(provider_id: str, ready_url: str, proc: subprocess.Popen,
                generation: int) -> None:
    """后台线程：轮询就绪；失败如实登记（**不抛给调用方**）。

    🔴 `generation` 是发起这次拉起时的启动代号。每次写 `_STATE` 前都要确认
    "我还是当前这一轮"，否则 `stop()` / 重新拉起之后，这轮过期的探测会把
    状态**覆盖成上一轮的结果**（P1-3：停止后又变回 running）。
    """

    def still_current() -> bool:
        with _LOCK:
            return _GEN.get(provider_id) == generation

    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        if not still_current():
            # 已被 stop()/重新拉起取代：不写任何状态，安静退出。
            _LOG.info("插件网关 %s 的就绪探测已被取代，停止跟踪", provider_id)
            return
        if proc.poll() is not None:
            with _LOCK:
                if _GEN.get(provider_id) != generation:
                    return
                _STATE[provider_id] = {
                    "state": "failed",
                    "reason": f"进程已退出（code={proc.returncode}）",
                }
            _LOG.warning("插件网关 %s 启动后立即退出，code=%s", provider_id, proc.returncode)
            return
        if _probe_ready(ready_url):
            with _LOCK:
                if _GEN.get(provider_id) != generation:
                    return
                _STATE[provider_id] = {"state": "running", "ready_url": ready_url, "owned": True}
            _LOG.info("插件网关 %s 已就绪：%s", provider_id, ready_url)
            return
        time.sleep(_POLL_INTERVAL)
    with _LOCK:
        if _GEN.get(provider_id) != generation:
            return
        _STATE[provider_id] = {
            "state": "failed",
            "reason": f"等待就绪超时（{int(READY_TIMEOUT)}s）：{ready_url}",
        }


def _load_serve_module(plugin_id: str, script: Path) -> Any:
    """按**文件路径**加载插件的 `serve.py`（不写 import 语句，目录名与包名无需耦合）。

    `serve.py` 自己会把所在目录插进 `sys.path`（它第 30 行就是这么干的），所以
    `import gateway` / `import pool` 这类同目录导入照常工作。
    """
    module_name = f"demiurge_plugin_{plugin_id}_serve"
    spec = importlib.util.spec_from_file_location(module_name, script)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载插件入口：{script}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bind_from_provider(provider: dict[str, Any]) -> tuple[str, int]:
    """从 `ready_url` / `args` 取 host 与 port（两者都没有时退回回环 + 默认端口）。"""
    from urllib.parse import urlsplit

    host, port = "127.0.0.1", 18326
    ready = str(provider.get("ready_url") or "")
    if ready:
        parsed = urlsplit(ready)
        host = parsed.hostname or host
        port = parsed.port or port
    args = [str(item) for item in (provider.get("args") or [])]
    for index, token in enumerate(args):
        if token == "--port" and index + 1 < len(args):
            try:
                port = int(args[index + 1])
            except ValueError:
                pass
        elif token == "--host" and index + 1 < len(args):
            host = args[index + 1]
    return host, port


def _start_inproc(provider_id: str, provider: dict[str, Any]) -> dict[str, Any]:
    """在**本进程**里起插件网关（Android 专用）。

    为什么需要：APK 里只有 `libpython3.13.so`、没有可执行的 python CLI，
    `subprocess.Popen([sys.executable, ...])` 在手机上没有可执行文件可指。
    放行口径见 `_inproc_allowed`：只对随包出厂、经 `.bundled.json` 登记的插件。

    与子进程形态的差异（如实登记，不假装等价）：
    - **没有进程隔离**：插件代码跑在核心进程里，崩了就是核心崩（这是手机端必须付的代价）；
    - 绑定是同步的 ⇒ 返回即就绪，不需要 45s 轮询；
    - `stop()` 用 `shutdown()` 收线程，不杀进程。
    """
    plugin_id = str(provider.get("plugin_id") or "")
    if not _inproc_allowed(plugin_id):
        return {"ok": False,
                "reason": "该插件不是随包出厂的那一份，进程内宿主不放行（仅 Android + 出厂插件）"}
    root = _plugin_dir(plugin_id)
    command = str(provider.get("command") or "")
    script = (root / command).resolve() if command else None
    if script is None or not script.is_file() or root.resolve() not in script.parents:
        return {"ok": False, "reason": f"插件入口不在插件目录内：{command}"}
    try:
        module = _load_serve_module(plugin_id, script)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 插件自身坏掉不能拖垮核心
        return {"ok": False, "reason": f"加载插件入口失败：{exc}"}
    build = getattr(module, "build_server", None)
    if not callable(build):
        return {"ok": False, "reason": "插件没有提供进程内入口 build_server()"}
    host, port = _bind_from_provider(provider)
    admin_key = secrets.token_urlsafe(32) if plugin_id == "freepool" else ""
    try:
        if admin_key:
            server = build(host=host, port=port, admin_key=admin_key)
            try:
                plugin_gateway_keys.register_admin(provider_id, str(provider["base_url"]), admin_key)
            except ValueError:
                server.server_close()
                raise
        else:
            server = build(host=host, port=port)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 端口占用/插件初始化失败都如实报
        return {"ok": False, "reason": f"进程内启动失败：{exc}"}
    threading.Thread(
        target=server.serve_forever,
        name=f"plugin-gateway-inproc-{provider_id}",
        daemon=True,
    ).start()
    with _LOCK:
        _INPROC[provider_id] = server
        _INPROC_MODULES[provider_id] = module
        _GEN[provider_id] = _GEN.get(provider_id, 0) + 1
        _STATE[provider_id] = {
            "state": "running",
            "ready_url": str(provider.get("ready_url") or ""),
            "owned": True,
            "inproc": True,
        }
    _LOG.warning("插件网关 %s 已在核心进程内启动：http://%s:%s", provider_id, host, port)
    return {"ok": True, "reason": "", "inproc": True, "host": host, "port": port}


def ensure_running(provider_id: str) -> dict[str, Any]:
    """确保该插件的网关进程在跑；已在跑就直接返回。**永不抛错**。"""
    provider = next(
        (item for item in plugin_runtime.plugin_providers() if item["id"] == provider_id),
        None,
    )
    if provider is None:
        return {"ok": False, "reason": f"没有这个插件网关：{provider_id}"}
    if not str(provider.get("command") or "").strip():
        return {"ok": False, "reason": "该网关没有声明自带进程（command），无需拉起"}

    # Android：没有可执行的 python CLI，子进程形态在这里必然失败 ⇒ 走进程内宿主。
    # 桌面上 `_is_android()` 恒 False，这条分支永远走不到（行为逐字不变）。
    if _is_android():
        with _LOCK:
            if provider_id in _INPROC:
                return {"ok": True, "reason": "", "already": True, "inproc": True}
        return _start_inproc(provider_id, provider)

    with _LOCK:
        proc = _PROCS.get(provider_id)
        if proc is not None and proc.poll() is None:
            return {"ok": True, "reason": "", "already": True, "pid": proc.pid}

    argv, problem = _resolve_command(provider)
    if problem:
        with _LOCK:
            _STATE[provider_id] = {"state": "failed", "reason": problem}
        return {"ok": False, "reason": problem}

    root = _plugin_dir(str(provider["plugin_id"]))
    process_env = None
    admin_key = secrets.token_urlsafe(32) if provider.get("plugin_id") == "freepool" else ""
    try:
        if admin_key:
            plugin_gateway_keys.register_admin(provider_id, str(provider["base_url"]), admin_key)
            process_env = {**os.environ, "DEMIURGE_FREEPOOL_ADMIN_KEY": admin_key}
        # Windows 下不弹控制台窗口；日志交给 LOG 而不是黑框。
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(  # noqa: S603 [SEC-受控] argv 已过目录约束校验
            argv,
            cwd=str(root),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            env=process_env,
        )
    except (OSError, ValueError) as exc:
        if admin_key:
            plugin_gateway_keys.unregister_admin(provider_id)
        with _LOCK:
            _STATE[provider_id] = {"state": "failed", "reason": f"拉起失败：{exc}"}
        return {"ok": False, "reason": f"拉起失败：{exc}"}

    with _LOCK:
        _PROCS[provider_id] = proc
        _STATE[provider_id] = {"state": "starting", "pid": proc.pid}
        # 新一轮启动：代号 +1，让上一轮还在跑的就绪探测失效（P1-3）。
        generation = _GEN[provider_id] = _GEN.get(provider_id, 0) + 1
    threading.Thread(
        target=_wait_ready,
        args=(provider_id, str(provider["ready_url"]), proc, generation),
        name=f"plugin-gateway-{provider_id}",
        daemon=True,
    ).start()
    return {"ok": True, "reason": "", "pid": proc.pid, "starting": True}


def stop(provider_id: str) -> dict[str, Any]:
    """停止该插件的网关进程（幂等）。只杀自己拉起的那个 pid。

    🔴 先 `_GEN` +1 再清状态（P1-3）：这样即使后台 `_wait_ready` 还在轮询，
    它的写回也会因代号过期被丢弃——否则会出现"点了停止，界面又变回运行中"。
    """
    with _LOCK:
        _GEN[provider_id] = _GEN.get(provider_id, 0) + 1
        plugin_gateway_keys.unregister_admin(provider_id)
        proc = _PROCS.pop(provider_id, None)
        server = _INPROC.pop(provider_id, None)
        module = _INPROC_MODULES.pop(provider_id, None)
        _STATE.pop(provider_id, None)
    if server is not None:
        # 进程内网关：停 serve_forever 循环，不杀进程（杀了就是杀核心）。
        try:
            server.shutdown()
            server.server_close()
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 已停/已坏都不该挡住停止本身
            _LOG.warning("进程内网关 %s 停止时异常：%s", provider_id, exc)
        event = getattr(module, "_STOP_EVENT", None)
        if event is not None:
            event.set()   # 让插件里的每日刷新线程立刻醒来退出
        return {"ok": True, "reason": "", "stopped": True, "inproc": True}
    if proc is None:
        return {"ok": True, "reason": "", "stopped": False}
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    return {"ok": True, "reason": "", "stopped": True}


def refresh_models(provider_id: str, channel: str = "") -> dict[str, Any]:
    """让插件进程去**上游拉全量模型目录**，核心只做转发（v0.6）。

    为什么由插件做：只有它知道自己的上游协议（OpenAI 兼容 / Anthropic / 私有），
    核心去拉等于把各家适配再实现一遍。核心这里只负责"找到插件、把请求递过去、带结果回来"。

    插件没实现该端点时**如实说明**（404），不假装成功——否则用户以为刷了但目录没变。
    """
    import requests

    provider = next(
        (item for item in plugin_runtime.plugin_providers() if item["id"] == provider_id),
        None,
    )
    if provider is None:
        return {"ok": False, "reason": f"没有这个插件网关：{provider_id}"}
    base = str(provider.get("base_url") or "").rstrip("/")
    if not base:
        return {"ok": False, "reason": "该网关没有 base_url"}
    # base_url 形如 http://host:port/v1 —— 管理面在去掉 /v1 的那一层。
    admin = base[:-3] if base.endswith("/v1") else base
    url = f"{admin}/admin/refresh-models"
    session = requests.Session()
    session.trust_env = False  # 插件在本机，不走系统代理
    try:
        response = session.post(url, timeout=180, allow_redirects=False,
                                headers=plugin_gateway_keys.admin_headers(url, provider_id=provider_id),
                                json={"channel": channel} if channel else {})
    except requests.RequestException as exc:
        return {"ok": False, "reason": f"插件网关不可达：{str(exc)[:160]}"}
    finally:
        session.close()
    if response.status_code == 404:
        return {"ok": False, "reason": "该插件没有实现模型刷新接口"}
    if response.status_code >= 400:
        return {"ok": False, "reason": f"插件返回 HTTP {response.status_code}"}
    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "reason": "插件返回的不是 JSON"}
    return data if isinstance(data, dict) else {"ok": False, "reason": "插件返回格式不对"}


def _wait_ready_blocking(ready_url: str, timeout: float | None = None) -> bool:
    """同步等插件就绪（用于"自动拉起后立刻重试"这条路径）。

    为什么不用 `_wait_ready` 那个线程：那条是**拉起时**的后台线程，
    它只是更新状态；这里需要的是"等到能发请求"这个同步事实。
    上限沿用 `READY_TIMEOUT`，避免把用户请求挂太久。
    """
    if not ready_url:
        return False
    deadline = time.monotonic() + (READY_TIMEOUT if timeout is None else timeout)
    while time.monotonic() < deadline:
        if _probe_ready(ready_url):
            return True
        time.sleep(_POLL_INTERVAL)
    return False


_NO_REPLAY_ADMIN = frozenset({
    "/admin/refresh-credentials", "/admin/claim-quota", "/admin/account-claim", "/admin/routing-policy",
})


class _AdminOutcomeUnknown(Exception):
    """The request may already have been processed."""


def _admin_post_once(admin: str, path: str, body: dict[str, Any], *,
                     wait_ready: bool = False, provider_id: str = "") -> Any | None:
    """向插件管理面发一次 POST。**连接层失败返回 None**（调用方据此决定要不要拉起）。

    与"插件返回了错误"严格区分：返回 None 只表示"没连上"，
    后者会带回真实的 Response 让上层报出插件的原话。
    """
    import requests

    session = requests.Session()
    session.trust_env = False  # 插件在本机，不走系统代理
    try:
        timeout = (3, 180) if path in _NO_REPLAY_ADMIN else (30 if not wait_ready else 60)
        url = f"{admin}{path}"
        return session.post(url, timeout=timeout, headers=plugin_gateway_keys.admin_headers(url, provider_id=provider_id),
                            json=body, allow_redirects=False)
    except requests.RequestException as exc:
        if path in _NO_REPLAY_ADMIN:
            # A refused/never-established connection is safe to retry after startup.
            # A read timeout, reset, or disconnect after POST is not.
            cause = exc.args[0] if exc.args else None
            from urllib3.exceptions import NewConnectionError

            if not isinstance(exc, requests.ConnectTimeout) and not isinstance(
                getattr(cause, "reason", None), NewConnectionError
            ):
                raise _AdminOutcomeUnknown from exc
        return None
    finally:
        session.close()


def _post_admin(provider_id: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    """向插件的**管理面**发一个 POST（本机只读/轻量动作，鉴权口径见各插件实现）。

    🔴 **不可达时自动拉起再重试一次**（2026-12-01 用户实锤）：
    用户点「登录」得到
    `插件网关不可达：HTTPConnectionPool(host='127.0.0.1', port=18326) ...`，
    因为插件进程没在跑——而用户在界面上完全没有"先启动网关"的心智负担。

    为什么必须自动：这个端点族（登录/探测/开关模型）都是用户**主动点按**的动作，
    失败一次就得让用户自己去找原因、再去点"启动网关"、再回来点一次，
    这是产品缺陷不是用户操作问题。

    只在**连接层失败**时重试（插件根本没起），不对 4xx/5xx 重试——
    那是插件已经在响应了，重启只会掩盖真实错误。
    """

    provider = next(
        (item for item in plugin_runtime.plugin_providers() if item["id"] == provider_id),
        None,
    )
    if provider is None:
        return {"ok": False, "reason": f"没有这个插件网关：{provider_id}"}
    base = str(provider.get("base_url") or "").rstrip("/")
    admin = base[:-3] if base.endswith("/v1") else base

    try:
        response = _admin_post_once(admin, path, body, provider_id=provider_id)
    except _AdminOutcomeUnknown:
        return {"ok": False, "reason": "未确认操作结果，未自动重试；请先刷新账号状态"}
    if response is None:
        # 连接层失败：尝试拉起，等就绪后再发一次。
        started = ensure_running(provider_id)
        if not started.get("ok"):
            return {"ok": False,
                    "reason": f"插件网关没在运行且自动启动失败：{started.get('reason') or '未知原因'}"}
        # 🔴 **必须等就绪**：`ensure_running` 是异步的（后台线程轮询 ready）。
        # 拉起后立刻发请求 100% 还是连不上——那会让"自动启动"看起来毫无作用。
        ready_url = str(provider.get("ready_url") or "")
        if ready_url and not _wait_ready_blocking(ready_url):
            return {"ok": False,
                    "reason": "插件网关已在启动，但等待就绪超时；请稍后重试或查看设置里的进程状态"}
        try:
            response = _admin_post_once(admin, path, body, wait_ready=True, provider_id=provider_id)
        except _AdminOutcomeUnknown:
            return {"ok": False, "reason": "未确认操作结果，未自动重试；请先刷新账号状态"}
        if response is None:
            return {"ok": False,
                    "reason": "插件网关已在启动中，但还没就绪；请几秒后重试"}
    if response.status_code == 404:
        return {"ok": False, "reason": "该插件没有实现这个接口"}
    if response.status_code >= 400:
        return {"ok": False, "reason": f"插件返回 HTTP {response.status_code}"}
    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "reason": "插件返回的不是 JSON"}
    return data if isinstance(data, dict) else {"ok": False, "reason": "插件返回格式不对"}


def start_login(provider_id: str, channel: str) -> dict[str, Any]:
    """渠道登录第一步（v0.8）：让插件返回登录 URL。核心只转发。

    为什么不等结果：核心不能阻塞住 HTTP 请求 3 分钟（界面会卡死）。
    返回 URL 后由前端开窗、再轮询 `login_status`。
    """
    return _post_admin(provider_id, "/admin/login/start", {"channel": channel})


def has_pending_inproc_login() -> bool:
    """Let the Android shell stay awake during browser/WeChat handoff."""
    with _LOCK:
        modules = list(_INPROC_MODULES.values())
    return any(getattr(module, "has_pending_login", lambda: False)() for module in modules)


def login_status(provider_id: str, session: str) -> dict[str, Any]:
    """渠道登录第二步：查结果。"""
    import requests

    provider = next(
        (item for item in plugin_runtime.plugin_providers() if item["id"] == provider_id),
        None,
    )
    if provider is None:
        return {"ok": False, "status": "unknown", "reason": f"没有这个插件网关：{provider_id}"}
    base = str(provider.get("base_url") or "").rstrip("/")
    admin = base[:-3] if base.endswith("/v1") else base
    session_http = requests.Session()
    session_http.trust_env = False
    try:
        url = f"{admin}/admin/login/status"
        response = session_http.get(
            url, params={"session": session}, headers=plugin_gateway_keys.admin_headers(url, provider_id=provider_id),
            timeout=20, allow_redirects=False,
        )
    except requests.RequestException as exc:
        return {"ok": False, "status": "unavailable", "reason": f"暂时无法查询登录状态（{type(exc).__name__}）"}
    finally:
        session_http.close()
    if response.status_code >= 400:
        return {"ok": False, "status": "unavailable" if response.status_code >= 500 else "unknown",
                "reason": f"插件返回 HTTP {response.status_code}"}
    try:
        data = response.json()
    except ValueError:
        return {"ok": False, "status": "unavailable", "reason": "暂时读不到插件的登录状态"}
    return data if isinstance(data, dict) else {"ok": False, "status": "unknown"}


def check_health(provider_id: str) -> dict[str, Any]:
    """检查所有账号的凭据健康（2026-12-01）。核心只转发。

    **只读本地信息，不发网络请求**——所以可以随时调用、零消耗。
    """
    return _post_admin(provider_id, "/admin/check-health", {})


def refresh_credentials(provider_id: str, account_id: str = "",
                        channel: str = "") -> dict[str, Any]:
    """给账号续期凭据（2026-12-01）。核心只转发。

    🔴 **续期 ≠ 重新登录**。插件会跳过 `invalid` 的账号，
    因为它们的 refresh_token 也已经失效了。

    `channel`（2026-12-01 用户要求「每个渠道的一键刷新凭证」）：
    传了就续期该渠道下**所有未失效**的账号；不传则只处理已过期的。
    """
    payload: dict[str, Any] = {}
    if account_id:
        payload["account_id"] = account_id
    if channel:
        payload["channel"] = channel
    return _post_admin(provider_id, "/admin/refresh-credentials", payload)


def import_credentials(provider_id: str, *, dry_run: bool = False,
                       channels: list[str] | None = None,
                       refs: list[str] | None = None) -> dict[str, Any]:
    """从 DSH 凭据库导入账号（2026-12-01）。核心只转发。

    `dry_run=True` 时只列出**可导入**的账号，不写任何东西 ——
    用户要求「CodeArts 该怎么办」，先让他看见"能导哪些"再决定。

    🔴 回复里**不含任何凭据**，只有计数与账号名。
    """
    payload: dict[str, Any] = {"dry_run": dry_run}
    if channels:
        payload["channels"] = list(channels)
    if refs:
        payload["refs"] = list(refs)
    return _post_admin(provider_id, "/admin/credentials/import", payload)


def sync_xdpool(provider_id: str, direction: str = "both") -> dict[str, Any]:
    """与 XD Pool 互通（2026-12-01）。核心只转发。

    `direction`：`import`（对端→本端）/ `export`（本端→对端）/ `both`。

    🔴 **同步不会删账号**：插件侧 `merge_rows` 是「按 id 取并集」，
    在任一端删掉的号另一端仍会保留 —— 刻意的，避免误删你在别处登录的账号。
    """
    return _post_admin(provider_id, "/admin/xdpool/sync", {"direction": direction})


def refresh_quota(provider_id: str) -> dict[str, Any]:
    """刷新所有账号的额度（2026-12-01）。核心只转发。"""
    return _post_admin(provider_id, "/admin/refresh-quota", {})


def claim_quota(provider_id: str, channel: str = "") -> dict[str, Any]:
    """给某渠道（空 = 全部）领取今日额度（2026-12-01）。核心只转发。

    🔴 支持与否由插件判定：ZCode 的领取强制阿里云 captcha（无头环境算不出），
    插件会如实计入 `skipped`；核心不假装成功。
    """
    return _post_admin(provider_id, "/admin/claim-quota", {"channel": channel})


def bulk_models(provider_id: str, channel: str, enable: bool) -> dict[str, Any]:
    """批量启用/停用某渠道的全部模型（2026-12-01）。核心只转发。"""
    if not channel:
        return {"ok": False, "reason": "缺 channel"}
    path = "/admin/models/enable-all" if enable else "/admin/models/disable-all"
    return _post_admin(provider_id, path, {"channel": channel})


def delete_account(provider_id: str, account_id: str) -> dict[str, Any]:
    """删掉号池里的一个账号（2026-12-01）。

    🔴 **不可逆**：凭据一并移除，恢复只能重新登录，所以前端必须先二次确认。
    核心只转发，删不删由插件决定；插件的删除端点只接受本机来源。
    """
    if not account_id:
        return {"ok": False, "reason": "缺账号 id"}
    return _post_admin(
        provider_id,
        f"/admin/accounts/{quote(str(account_id), safe='')}/delete",
        {},
    )


def toggle_model(provider_id: str, model: str, enabled: bool) -> dict[str, Any]:
    """开关某个模型（v0.7）。核心只转发，影响面由插件决定。"""
    return _post_admin(provider_id, "/admin/toggle-model",
                       {"model": model, "enabled": enabled})


def set_account_priority(provider_id: str, account_id: str) -> dict[str, Any]:
    """把某个账号设为该渠道首选（2026-12-03，对齐 xdpool 的「优先」按钮）。

    核心只转发：「谁该排前面」由插件按自己的路由规则决定
    （号池按 `priority` 升序；别的插件可以有别的语义）。
    """
    if not account_id:
        return {"ok": False, "reason": "缺账号 id"}
    return _post_admin(provider_id, "/admin/account-priority",
                       {"account_id": account_id})


def claim_account(provider_id: str, account_id: str) -> dict[str, Any]:
    """对单个账号领取额度（2026-12-03，对齐 xdpool 的账号行领取）。

    与渠道级 `claim_quota` 分开：批量版"一个号失败不影响别的"，
    单个版要把这个号的结论原样交回（包括 `already` 这种正常状态）。
    """
    if not account_id:
        return {"ok": False, "reason": "缺账号 id"}
    return _post_admin(provider_id, "/admin/account-claim",
                       {"account_id": account_id})


def freepool_routing_policy(body: dict[str, Any]) -> dict[str, Any]:
    return _post_admin("freepool", "/admin/routing-policy", body)


def set_proxy_mode(provider_id: str, mode: str, url: str = "") -> dict[str, Any]:
    """设置上游代理模式（2026-12-06 用户要求「连接代理的下拉式选项」）。

    值域 `direct` / `system` / `proxy`，默认 `direct`（用户定案）。
    核心只转发，具体含义由插件决定（号池写进自己的 `proxy.json`）。
    """
    normalized = (mode or "").strip().lower()
    if normalized not in {"direct", "system", "proxy"}:
        return {"ok": False, "reason": f"不认识的代理模式：{mode}"}
    return _post_admin(provider_id, "/admin/proxy-mode",
                       {"mode": normalized, "url": (url or "").strip()})


def probe_models(provider_id: str, models: list[str] | None = None) -> dict[str, Any]:
    """探测模型**当前**可用性（2026-12-01）：核心只转发，探测由插件真跑。

    为什么由插件做：探测要发一次带**加密签名**的最小请求，只有插件进程里
    那套 WASM 能签。核心转发即可。

    ⚠️ **会消耗额度**：每个模型几个 token。所以只在用户显式点按钮时调用，
    不做后台轮询（那会在用户不知情时烧额度）。
    """
    return _post_admin(provider_id, "/admin/probe-models", {"models": models})


def paste_credential(provider_id: str, channel: str, payload: str) -> dict[str, Any]:
    """粘贴凭据登录（v0.12）：核心只转发，解析与存储由插件负责。

    🔴 这是一次**带凭据内容**的转发：只在回环、只在用户显式操作时发生；
    核心不落盘、不记录、不回显 payload。
    """
    return _post_admin(provider_id, "/admin/login/paste",
                       {"channel": channel, "payload": payload})


def login_step(provider_id: str, session: str, step: str, value: str,
               captcha: str = "") -> dict[str, Any]:
    """两步式登录的中间步（P0-2）：提交手机号或短信验证码。

    为什么要有它：Raccoon 这类渠道不是"开个网页等回调"就完事，中间必须由用户
    提供手机号、再提供验证码。没有这个转发口，前端只能把 `need_phone` 当普通
    pending 一直轮询到超时，用户看到的是"卡住了"。

    🔴 `value`（手机号/验证码）是凭据级内容：只在回环转发，核心不落盘、不记日志。
    验证码尤其不能进任何日志——它有时效，但泄漏了同样能被人抢用。
    """
    body: dict[str, Any] = {"session": session, "step": step}
    if step == "phone":
        body["phone"] = value
        if captcha:
            body["captcha_param"] = captcha
    else:
        body["code"] = value
    return _post_admin(provider_id, "/admin/login/step", body)


def stop_all() -> None:
    """核心退出时调用：把自己拉起的插件网关都关掉，不留孤儿进程（进程内的一并收线程）。"""
    with _LOCK:
        ids = sorted(set(_PROCS) | set(_INPROC))
    for provider_id in ids:
        try:
            stop(provider_id)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 退出路径不允许抛
            _LOG.warning("停止插件网关 %s 失败：%s", provider_id, exc)


def reset_for_tests() -> None:
    with _LOCK:
        for provider_id in set(_PROCS) | set(_INPROC):
            plugin_gateway_keys.unregister_admin(provider_id)
        _PROCS.clear()
        _INPROC.clear()
        _INPROC_MODULES.clear()
        _STATE.clear()
        _GEN.clear()
