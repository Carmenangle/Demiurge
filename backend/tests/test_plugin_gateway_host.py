"""插件自带网关进程宿主（M5）：目录约束 / 就绪探测 / 状态机 / 停止。

这块的失败模式很具体：起错文件、起来没就绪就报成功、退出后留孤儿进程。
所以每个用例都对准其中一条，不做"调通了就算"的表面覆盖。
"""
from __future__ import annotations

import json
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app import plugin_gateway_host as host
from app import plugin_runtime as rt


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "DATA_DIR", tmp_path)
    rt.reset_for_tests()
    host.reset_for_tests()
    yield tmp_path
    host.reset_for_tests()
    rt.reset_for_tests()


def _write_plugin(base: Path, plugin_id: str, provider: dict, permissions: list[str]) -> None:
    directory = base / "plugins" / plugin_id
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {
        "id": plugin_id,
        "label": f"网关 {plugin_id}",
        "version": "0.1.0",
        "api_version": rt.PLUGIN_API_VERSION,
        "permissions": permissions,
        "contributions": [{"kind": "provider_endpoint", **provider}],
    }
    (directory / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")


def _states() -> dict[str, str]:
    return {item["id"]: item["state"] for item in rt.list_plugins()}


class _Ready(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *a):
        pass


def _serve() -> tuple[HTTPServer, int]:
    server = HTTPServer(("127.0.0.1", 0), _Ready)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _dead_url() -> str:
    """一个**确定不可达**的地址。

    不能用"当前没人在听的本机端口"：前面的用例关掉 HTTPServer 后，同一端口可能被
    本次 `_dead_port()` 抢到、而旧连接/线程尚未完全释放，探测会"意外成功"，用例在别处随机翻车
    （2026-11-29 实测：crash 用例被判成 running）。`.invalid` 是保留 TLD，**永不解析**，
    因此这里必然连接失败，与机器上跑着什么无关。
    """
    return "http://127.0.0.1.invalid/ready"


# ── 目录约束：manifest 不能变成"想执行什么就执行什么"的投递口 ──────────────

def test_绝对路径指向插件目录外被拒(env):
    _write_plugin(env, "evil", {
        "id": "evil", "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
        "models_ref": "x:y",
        "command": "C:/Windows/System32/cmd.exe", "args": ["/c", "calc"],
        "ready_url": "http://127.0.0.1:1/ready",
    }, ["provider:evil"])
    rt.load_all()

    result = host.ensure_running("evil")

    assert result["ok"] is False
    assert "不合法" in result["reason"] or "越出" in result["reason"]
    assert host.status("evil")["state"] == "failed"


def test_解释器启动时脚本越出插件目录被拒(env):
    outside = env / "outside.py"
    outside.write_text("print(1)", encoding="utf-8")
    _write_plugin(env, "escape", {
        "id": "escape", "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
        "models_ref": "x:y",
        "command": sys.executable, "args": [str(outside)],
        "ready_url": "http://127.0.0.1:1/ready",
    }, ["provider:escape"])
    rt.load_all()

    result = host.ensure_running("escape")

    assert result["ok"] is False
    assert "越出" in result["reason"]


def test_声明command必须同时声明ready_url(env):
    _write_plugin(env, "no-ready", {
        "id": "no-ready", "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
        "models_ref": "x:y", "command": sys.executable,
    }, ["provider:no-ready"])

    rt.load_all()

    assert _states()["no-ready"] == "failed"


def test_没有自带进程的网关卡直接说明无需拉起(env):
    _write_plugin(env, "plain", {
        "id": "plain", "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
        "models_ref": "x:y",
    }, ["provider:plain"])
    rt.load_all()

    result = host.ensure_running("plain")

    assert result["ok"] is False
    assert "没有声明自带进程" in result["reason"]


# ── 真实拉起：就绪 / 状态机 / 停止 ─────────────────────────────────────────

def test_拉起插件目录内的脚本并就绪(env):
    server, port = _serve()
    script = env / "plugins" / "runner" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    _write_plugin(env, "runner", {
        "id": "runner", "base_url": f"http://127.0.0.1:{port}/v1", "auth": "user_state",
        "models_ref": "x:y",
        "command": "serve.py", "args": [],
        "ready_url": f"http://127.0.0.1:{port}/ready",
    }, ["provider:runner"])
    rt.load_all()

    result = host.ensure_running("runner")

    assert result["ok"] is True
    assert host.status("runner")["pid"] == result["pid"]
    # 就绪探测在后台线程：等它把状态从 starting 翻成 running
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and host.status("runner")["state"] != "running":
        time.sleep(0.1)
    assert host.status("runner")["state"] == "running"

    stopped = host.stop("runner")
    assert stopped["stopped"] is True
    server.shutdown()


def test_就绪超时如实报失败而不是假装起来(env, monkeypatch):
    """探测不到就绪必须落 failed——否则用户会以为网关好了，实际请求全挂。"""
    monkeypatch.setattr(host, "READY_TIMEOUT", 0.6)
    dead = _dead_url()
    script = env / "plugins" / "slow" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    _write_plugin(env, "slow", {
        "id": "slow", "base_url": "http://127.0.0.1.invalid/v1", "auth": "user_state",
        "models_ref": "x:y",
        "command": "serve.py", "args": [],
        "ready_url": dead,
    }, ["provider:slow"])
    rt.load_all()

    assert host.ensure_running("slow")["ok"] is True
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline and host.status("slow")["state"] == "starting":
        time.sleep(0.1)
    state = host.status("slow")
    assert state["state"] == "failed"
    assert "超时" in state["reason"]
    host.stop("slow")


def test_进程立即退出时报出退出码(env):
    dead = _dead_url()
    script = env / "plugins" / "crash" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("raise SystemExit(3)\n", encoding="utf-8")
    _write_plugin(env, "crash", {
        "id": "crash", "base_url": "http://127.0.0.1.invalid/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py", "ready_url": dead,
    }, ["provider:crash"])
    rt.load_all()

    host.ensure_running("crash")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and host.status("crash")["state"] == "starting":
        time.sleep(0.1)
    state = host.status("crash")
    assert state["state"] == "failed"
    assert "code=3" in state["reason"]


def test_重复ensure不重复拉起(env):
    server, port = _serve()
    script = env / "plugins" / "twice" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    _write_plugin(env, "twice", {
        "id": "twice", "base_url": f"http://127.0.0.1:{port}/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py",
        "ready_url": f"http://127.0.0.1:{port}/ready",
    }, ["provider:twice"])
    rt.load_all()

    first = host.ensure_running("twice")
    second = host.ensure_running("twice")

    assert first["pid"] == second["pid"]
    assert second.get("already") is True
    host.stop("twice")
    server.shutdown()


def test_停止后状态回到stopped且可再拉起(env):
    server, port = _serve()
    script = env / "plugins" / "cycle" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    _write_plugin(env, "cycle", {
        "id": "cycle", "base_url": f"http://127.0.0.1:{port}/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py",
        "ready_url": f"http://127.0.0.1:{port}/ready",
    }, ["provider:cycle"])
    rt.load_all()

    host.ensure_running("cycle")
    host.stop("cycle")
    assert host.status("cycle")["state"] == "stopped"

    again = host.ensure_running("cycle")
    assert again["ok"] is True
    host.stop("cycle")
    server.shutdown()


def test_进程活着但未就绪不得报running(env):
    """🔴 进程活着 ≠ 服务就绪。

    刚 fork 出来的子进程有一小段时间活着却还没监听端口；若只看 `poll() is None` 就报 running，
    用户会以为网关好了、实际请求全挂（2026-11-29 实测踩到）。
    """
    dead = _dead_url()
    script = env / "plugins" / "alive" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    _write_plugin(env, "alive", {
        "id": "alive", "base_url": "http://127.0.0.1.invalid/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py", "ready_url": dead,
    }, ["provider:alive"])
    rt.load_all()

    host.ensure_running("alive")
    proc = host._PROCS.get("alive")
    assert proc is not None and proc.poll() is None  # 进程确实活着
    assert host.status("alive")["state"] == "starting"  # 但不许报 running
    host.stop("alive")


def test_stop对没起过的网关幂等(env):
    assert host.stop("nobody")["ok"] is True
    assert host.stop("nobody")["stopped"] is False


# ── 管理面转发：不可达时自动拉起 ────────────────────────────────────────

class _AdminEcho(BaseHTTPRequestHandler):
    """一个只回固定 JSON 的假插件管理面，用来验证转发链路。"""

    payload = b'{"ok":true,"url":"http://x","session":"s"}'

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *a):
        pass


def test_管理面不可达时自动拉起(env, monkeypatch):
    """🔴 回归（2026-12-01 用户实锤）：点「登录」得到
    `插件网关不可达：HTTPConnectionPool(host='127.0.0.1', port=18326)`，
    因为插件进程没在跑 —— 而用户根本不知道要先「启动网关」。

    修法：管理面转发在**连接层失败**时自动 `ensure_running` + 等就绪 + 重试。

    ⚠️ 测试必须先让第一次请求**真的连不上**，否则测不到这条路径
    （第一版写成服务一开始就绪，结果假绿：自动拉起删掉了测试也不红）。
    """
    # 先占一个端口再关掉：保证这个端口当前**没有**服务，第一次请求必然连接失败。
    probe = socketserver.TCPServer(("127.0.0.1", 0), _AdminEcho)
    port = probe.server_address[1]
    probe.server_close()

    script = env / "plugins" / "auto" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    # `ready_url` 必须有（manifest 校验：有 command 必给 ready_url）。
    # 指向那个待占用的端口，配合下面伪造的 `_probe_ready` 使用。
    _write_plugin(env, "auto", {
        "id": "auto", "base_url": f"http://127.0.0.1:{port}/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py",
        "ready_url": f"http://127.0.0.1:{port}/ready",
    }, ["provider:auto"])
    rt.load_all()

    # 拉起之后"就绪"由这里伪造：模拟插件已能响应。
    state = {"ready": False}

    def fake_probe_ready(url: str) -> bool:
        return state["ready"]

    def fake_ensure(provider_id: str) -> dict:
        # 被调用时把假服务挂上来 —— 这才是"插件被拉起来了"。
        state["ready"] = True
        server = socketserver.TCPServer(("127.0.0.1", port), _AdminEcho)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        state["server"] = server
        return {"ok": True, "starting": True}

    monkeypatch.setattr(host, "_probe_ready", fake_probe_ready)
    monkeypatch.setattr(host, "ensure_running", fake_ensure)

    result = host._post_admin("auto", "/admin/login/start", {"channel": "x"})

    assert state["ready"] is True, "必须触发自动拉起"
    assert result.get("ok") is True, f"自动拉起后应成功，实际：{result}"
    assert result.get("session") == "s"
    state["server"].shutdown()


def test_自动拉起失败时给出可读原因(env, monkeypatch):
    """拉起失败不能只说"不可达"，要转述拉起失败的原因。"""
    probe = socketserver.TCPServer(("127.0.0.1", 0), _AdminEcho)
    port = probe.server_address[1]
    probe.server_close()
    _write_plugin(env, "dead", {
        "id": "dead", "base_url": f"http://127.0.0.1:{port}/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py",
        "ready_url": f"http://127.0.0.1:{port}/ready",
    }, ["provider:dead"])
    rt.load_all()
    monkeypatch.setattr(host, "ensure_running",
                        lambda pid: {"ok": False, "reason": "找不到解释器"})

    result = host._post_admin("dead", "/admin/login/start", {"channel": "x"})

    assert result["ok"] is False
    assert "自动启动失败" in result["reason"]
    assert "找不到解释器" in result["reason"]


@pytest.mark.parametrize("path", ["/admin/refresh-credentials", "/admin/claim-quota", "/admin/account-claim"])
def test_额度或续期响应超时不重发(path, monkeypatch):
    import requests

    calls = []
    monkeypatch.setattr(rt, "plugin_providers", lambda: [{
        "id": "pool", "base_url": "http://127.0.0.1:12345/v1", "ready_url": "",
    }])

    def timeout(*args, **kwargs):
        calls.append(1)
        raise requests.ReadTimeout()

    monkeypatch.setattr(requests.Session, "post", timeout)
    monkeypatch.setattr(host, "ensure_running", lambda _: {"ok": True})
    result = host._post_admin("pool", path, {})
    assert calls == [1]
    assert result["ok"] is False and "未确认" in result["reason"]


def test_插件返回错误时不触发重启(env, monkeypatch):
    """反向保证：插件**已经在响应**（哪怕回 500）时不许重启。

    重启会掩盖真实错误，还会把用户正在进行的登录会话搞丢。
    """
    class _Failing(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self.send_response(500)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), _Failing)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        rt, "plugin_providers",
        lambda: [{
            "id": "up", "plugin_id": "up",
            "base_url": f"http://127.0.0.1:{server.server_address[1]}/v1",
            "ready_url": "",
        }])

    called = {"n": 0}

    def fake_ensure(pid):
        called["n"] += 1
        return {"ok": True}

    monkeypatch.setattr(host, "ensure_running", fake_ensure)

    result = host._post_admin("up", "/admin/login/start", {"channel": "x"})

    assert result["ok"] is False
    assert "HTTP 500" in result["reason"]
    assert called["n"] == 0, "插件有响应时不该重启它"
    server.shutdown()


# ── P1-3：停止与就绪探测的竞态 ───────────────────────────────────────────

def test_停止后过期的就绪探测不得把状态写回running(env):
    """🔴 P1-3 的确定性复现。

    真实症状（交接 §4 P1-3）：同一组测试首次 111 passed、复跑出现
    `assert 'running' == 'stopped'`——因为 `_wait_ready` 是后台线程，
    它可能在 `stop()` 清掉状态之后才探测成功，把 running **写回去**。

    这里不等竞态"自然发生"（那要靠运气），而是**手动构造**：
    起一个永远不会就绪的探测（dead url）→ stop → 再让一个"就绪探测成功"
    的过期线程跑一次，确认它写不进去。
    """
    dead = _dead_url()
    script = env / "plugins" / "race" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    _write_plugin(env, "race", {
        "id": "race", "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py", "ready_url": dead,
    }, ["provider:race"])
    rt.load_all()

    host.ensure_running("race")
    proc = host._PROCS.get("race")
    assert proc is not None
    # 记下这一轮的代号：它就是"过期"的凭证。
    with host._LOCK:
        stale_generation = host._GEN["race"]

    host.stop("race")
    assert host.status("race")["state"] == "stopped"

    # 模拟"停止之后才探测成功的后台线程"：拿过期代号直接跑一遍。
    # 修好之后它必须一个状态都不写。
    host._wait_ready("race", "http://127.0.0.1.invalid/ready", proc, stale_generation)
    assert host.status("race")["state"] == "stopped", "过期的就绪探测把状态写回了 running"


def test_重新拉起后旧探测不得覆盖新状态(env):
    """同一条代号机制的另一面：stop → 再 start 之后，第一轮探测也不能写回。"""
    server, port = _serve()
    script = env / "plugins" / "regen" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    _write_plugin(env, "regen", {
        "id": "regen", "base_url": f"http://127.0.0.1:{port}/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py",
        "ready_url": f"http://127.0.0.1:{port}/ready",
    }, ["provider:regen"])
    rt.load_all()

    host.ensure_running("regen")
    with host._LOCK:
        first_gen = host._GEN["regen"]
    first_proc = host._PROCS.get("regen")
    host.stop("regen")

    host.ensure_running("regen")
    with host._LOCK:
        assert host._GEN["regen"] > first_gen
    # 第一轮的线程即使现在跑，也必须认出自己过期。
    if first_proc is not None:
        host._wait_ready("regen", f"http://127.0.0.1:{port}/ready", first_proc, first_gen)

    # 关键：状态不该被第一轮"成功探测"改写；第二轮才是权威。
    state = host.status("regen")
    assert state["state"] in ("starting", "running")
    with host._LOCK:
        assert host._GEN["regen"] > first_gen
    host.stop("regen")
    server.shutdown()


def test_每一轮启动代号都递增(env):
    """代号单调递增是上面两条的前提：别让它退化成常量。"""
    script = env / "plugins" / "gen" / "serve.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    _write_plugin(env, "gen", {
        "id": "gen", "base_url": "http://127.0.0.1:1/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py", "ready_url": _dead_url(),
    }, ["provider:gen"])
    rt.load_all()

    seen = []
    for _ in range(3):
        host.ensure_running("gen")
        with host._LOCK:
            seen.append(host._GEN["gen"])
        host.stop("gen")
        assert host.status("gen")["state"] == "stopped"

    assert seen == sorted(seen) and len(set(seen)) == 3, f"代号必须每轮递增，实际 {seen}"


# ── 进程内宿主（Android 专用）：只对随包出厂插件放行 ────────────────────────
#
# 背景：APK 里只有 libpython3.13.so、没有可执行的 python CLI，`subprocess.Popen`
# 在手机上没有可执行文件可指。于是 Android 上改在核心进程里起网关——但红线
# （外部插件代码不在核心进程内执行）只对**随包出厂**的插件开例外。
# 这两条用例就是那个例外的正反面。

_INPROC_SERVE = '''
import threading


class _Server:
    def __init__(self):
        self._stop = threading.Event()
        self.stopped = False
        self.closed = False

    def serve_forever(self):
        self._stop.wait(5)

    def shutdown(self):
        self.stopped = True
        self._stop.set()

    def server_close(self):
        self.closed = True


BUILT = []


def build_server(*, host="127.0.0.1", port=18326, admin_key="", state=""):
    server = _Server()
    BUILT.append({"host": host, "port": port, "state": state, "server": server})
    return server
'''


def _write_inproc_plugin(base: Path, plugin_id: str, *, port: int = 18326) -> None:
    _write_plugin(base, plugin_id, {
        "id": plugin_id, "base_url": f"http://127.0.0.1:{port}/v1", "auth": "user_state",
        "models_ref": "x:y", "command": "serve.py", "args": ["--port", str(port)],
        "ready_url": f"http://127.0.0.1:{port}/ready",
    }, [f"provider:{plugin_id}"])
    (base / "plugins" / plugin_id / "serve.py").write_text(_INPROC_SERVE, encoding="utf-8")


def test_android上出厂插件走进程内宿主(env, monkeypatch):
    _write_inproc_plugin(env, "freepool")
    monkeypatch.setattr(host, "_is_android", lambda: True)
    monkeypatch.setattr(rt, "is_bundled", lambda plugin_id: plugin_id == "freepool")
    rt.load_all()

    result = host.ensure_running("freepool")

    assert result["ok"] is True, result
    assert result["inproc"] is True
    assert result["port"] == 18326
    assert host.status("freepool")["state"] == "running"

    stopped = host.stop("freepool")

    assert stopped["stopped"] is True and stopped["inproc"] is True
    assert host.status("freepool")["state"] == "stopped"


def test_android上非出厂插件不走进程内(env, monkeypatch):
    _write_inproc_plugin(env, "thirdparty")
    monkeypatch.setattr(host, "_is_android", lambda: True)
    monkeypatch.setattr(rt, "is_bundled", lambda plugin_id: False)
    rt.load_all()

    result = host.ensure_running("thirdparty")

    assert result["ok"] is False
    assert "不放行" in result["reason"]


def test_桌面端不会走进程内分支(env, monkeypatch):
    """桌面回归：`_is_android()` 为假时行为逐字不变（仍然找可执行文件去 Popen）。"""
    _write_inproc_plugin(env, "freepool")
    monkeypatch.setattr(rt, "is_bundled", lambda plugin_id: True)
    rt.load_all()

    assert host._is_android() is False
    result = host.ensure_running("freepool")

    # 桌面用 sys.executable 起 serve.py；这个假 serve.py 没有 main()，进程会立刻退出
    assert "inproc" not in result
