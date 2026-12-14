"""serve 层入池回归（P0-1 / P0-2 / P0-3）：登录结果必须真的落到 state.json。

## 为什么要做 HTTP 级测试而不是只测纯函数

P0-1 的缺陷链跨了三层：适配器 `done` → `_login_status` 取渠道 → `upsert_pool_account`
写盘。只测 `credentials.build_account_fields` 覆盖不到"渠道没登记"和"写盘失败仍报成功"
这两处，而它们正是当初丢数据的地方。

这里直接起一个真的 `ThreadingHTTPServer`（随机端口）跑 `serve.Handler`，用
`STORE` 指向临时目录，于是"重启后账号还在"这件事是真的读盘验证，不是内存假象。

## 三条纪律

1. **不联网**：适配器被 monkeypatch 掉，登录结果由测试构造。
2. **不落真凭据**：所有 token 都是 `TEST-` 前缀的假值。
3. **每条断言都对应一个"用户会受损"的失败**：掉了就是数据丢失或虚报成功。
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import serve  # noqa: E402


# ── 起服务 ────────────────────────────────────────────────────────────────

class _Client:
    """最小 HTTP 客户端（只走回环，不走系统代理）。"""

    def __init__(self, base: str):
        self.base = base

    def _open(self, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"{self.base}{path}", data=data,
            headers={"Content-Type": "application/json"},
            method="POST" if data is not None else "GET",
        )
        # 回环探测：显式禁用代理，否则 Clash 会把 127.0.0.1 也带走。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        return self._open(path, body)

    def get(self, path: str) -> tuple[int, dict]:
        return self._open(path)


@pytest.fixture()
def server(tmp_path, monkeypatch):
    """临时 state.json + 真 HTTP 服务；退出时关服务、恢复全局。"""
    state_path = tmp_path / "state.json"
    store = serve.Store(state_path)
    # `STORE` 在 serve 里只有类型注解、由 `main()` 赋值，所以这里必须 raising=False
    # 才能把它注进去（并让 monkeypatch 在测试结束时把它删掉，不污染别的测试）。
    monkeypatch.setattr(serve, "STORE", store, raising=False)
    monkeypatch.setattr(serve, "ADMIN_KEY", "test-admin", raising=False)
    serve.LOGIN_CHANNEL.clear()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    client = _Client(f"http://127.0.0.1:{httpd.server_address[1]}")
    try:
        yield client, state_path
    finally:
        httpd.shutdown()
        httpd.server_close()
        serve.LOGIN_CHANNEL.clear()


def _fake_adapter(monkeypatch, *, session: str, credential: dict, status: str = "done"):
    """把某个适配器替换成"一开始就 done 且带着凭据"的假实现。

    真实适配器要开浏览器/轮询上游，这里只关心 serve 拿到 done 之后的入池行为。
    """

    class Fake:
        @staticmethod
        def start_login(channel: str = "") -> dict:
            return {"session": session, "url": "", "status": "pending", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            if session_id != session:
                return {"status": "unknown", "error": "没有这个登录会话"}
            return {"status": status, "error": "", "account": credential, "url": ""}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "qoder", Fake)


# ── P0-1：登录必须真的入池 ────────────────────────────────────────────────

def test_bearer登录结果落盘并可重读(server, monkeypatch):
    """🔴 P0-1 主回归：Qoder（bearer）done 后账号必须在 state.json 里。"""
    client, state_path = server
    credential = {"access_token": "TEST-AT", "refresh_token": "TEST-RT", "user_name": "测试号"}
    _fake_adapter(monkeypatch, session="sess-q", credential=credential)

    status, started = client.post("/admin/login/start", {"channel": "qoder"})
    assert status == 200 and started["ok"] is True
    # 启动时必须登记渠道，否则 done 时不知道该写进哪个池子（P0-1 的根因）。
    assert serve.LOGIN_CHANNEL[started["session"]] == "qoder"

    status, done = client.get(f"/admin/login/status?session={started['session']}")
    assert status == 200
    assert done["status"] == "done"
    assert done["persisted"] is True, "只有真写进 STORE 才允许报 done"

    # 重新读盘：模拟插件重启（这才是"账号真的存下来了"的证据）。
    reopened = serve.Store(state_path)
    saved = [a for a in reopened.snapshot() if a.channel == "qoder"]
    assert len(saved) == 1, f"非 CodeArts 登录结果必须入池，实际号池：{reopened.snapshot()}"
    assert saved[0].api_key == "TEST-AT"
    assert saved[0].credential_kind == "bearer"
    # refresh_token 不能因为只存主 key 就蒸发（过期就废号）。
    assert saved[0].credential_meta["refresh_token"] == "TEST-RT"


def test_done响应不回显凭据(server, monkeypatch):
    client, _ = server
    _fake_adapter(monkeypatch, session="sess-secret", credential={
        "access_token": "TEST-SECRET-AT", "refresh_token": "TEST-SECRET-RT",
        "user_name": "谁",
    })
    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    _, done = client.get(f"/admin/login/status?session={started['session']}")
    blob = json.dumps(done, ensure_ascii=False)
    assert "TEST-SECRET-AT" not in blob
    assert "TEST-SECRET-RT" not in blob


def test_入池成功后面板立刻能看到(server, monkeypatch):
    """用户看到"登录成功"的同时，面板统计也必须已经变了——不能延迟到下次启动。"""
    client, _ = server
    _fake_adapter(monkeypatch, session="sess-p", credential={
        "access_token": "TEST-AT", "user_name": "面板号",
    })
    _, before = client.get("/admin/panel-data")
    assert before["summary"]["accounts"] == 0

    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    client.get(f"/admin/login/status?session={started['session']}")

    _, after = client.get("/admin/panel-data")
    assert after["summary"]["accounts"] == 1


def test_凭据不可用时拒绝报成功(server, monkeypatch):
    """🔴 "登录失败"要好过"假成功"：拿不到可用凭据时必须报 failed。"""
    client, state_path = server
    # 适配器 done 但返回的凭据里没有任何可识别字段。
    _fake_adapter(monkeypatch, session="sess-bad", credential={"weird_field": "x"})

    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    _, done = client.get(f"/admin/login/status?session={started['session']}")

    assert done["ok"] is False
    assert done["status"] == "failed"
    assert "未入池" in done["reason"]
    assert serve.Store(state_path).snapshot() == []


def test_会话没登记渠道时拒绝报成功(server, monkeypatch):
    """渠道登记缺失属于内部错误，宁可报失败也不能"存了但不知道存哪"。"""
    client, state_path = server
    _fake_adapter(monkeypatch, session="sess-orphan", credential={"access_token": "TEST-AT"})
    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    # 模拟登记丢失（进程重启/被清）。
    serve.LOGIN_CHANNEL.pop(started["session"], None)

    _, done = client.get(f"/admin/login/status?session={started['session']}")
    assert done["ok"] is False and done["status"] == "failed"
    assert serve.Store(state_path).snapshot() == []


def test_重复登录同一账号是更新不是堆条目(server, monkeypatch):
    client, state_path = server
    for token in ("TEST-AT-1", "TEST-AT-2"):
        session = f"sess-{token}"
        _fake_adapter(monkeypatch, session=session,
                      credential={"access_token": token, "user_name": "同名号"})
        _, started = client.post("/admin/login/start", {"channel": "qoder"})
        client.get(f"/admin/login/status?session={started['session']}")

    saved = [a for a in serve.Store(state_path).snapshot() if a.channel == "qoder"]
    assert len(saved) == 1, "同渠道同名账号应更新凭据，不该堆成两条"
    assert saved[0].api_key == "TEST-AT-2"


# ── P0-2：Raccoon 两步短信 ────────────────────────────────────────────────

def test_短信两步必须能提交手机号(server, monkeypatch):
    """P0-2：need_phone 时插件必须有承接端点，否则前端只能轮询到超时。"""
    client, _ = server
    calls: list[tuple] = []

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-1", "status": "need_phone",
                    "url": "https://example.invalid", "error": ""}

        @staticmethod
        def submit_phone(session_id: str, phone: str, captcha_param: str = "") -> dict:
            calls.append(("phone", session_id, phone))
            return {"session": session_id, "status": "need_code", "url": "", "error": ""}

        @staticmethod
        def submit_code(session_id: str, sms_code: str) -> dict:
            calls.append(("code", session_id, sms_code))
            return {"session": session_id, "status": "done", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "need_code", "error": "", "account": None,
                    "url": "", "masked_phone": "138****5678"}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)

    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    assert started["status"] == "need_phone"

    status, sent = client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678",
    })
    assert status == 200 and sent["ok"] is True
    assert sent["status"] == "need_code"
    assert calls == [("phone", "sms-1", "13812345678")]
    # 打码手机号要能回给前端显示"已发送至 …"。
    assert sent["masked_phone"] == "138****5678"


def test_短信提交验证码后入池(server, monkeypatch):
    client, state_path = server

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-2", "status": "need_phone", "url": "", "error": ""}

        @staticmethod
        def submit_phone(session_id: str, phone: str, captcha_param: str = "") -> dict:
            return {"session": session_id, "status": "need_code", "url": "", "error": ""}

        @staticmethod
        def submit_code(session_id: str, sms_code: str) -> dict:
            return {"session": session_id, "status": "done", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "done", "error": "", "masked_phone": "",
                    "url": "", "account": {"access_token": "TEST-SMS-AT",
                                           "user_name": "Raccoon 5678"}}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)

    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678"})
    _, done = client.post("/admin/login/step", {
        "session": started["session"], "step": "code", "code": "123456"})

    assert done["ok"] is True and done["status"] == "done"
    saved = [a for a in serve.Store(state_path).snapshot() if a.channel == "raccoon"]
    assert len(saved) == 1 and saved[0].api_key == "TEST-SMS-AT"


def test_短信提交失败原话透出(server, monkeypatch):
    client, state_path = server

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-3", "status": "need_phone", "url": "", "error": ""}

        @staticmethod
        def submit_phone(session_id: str, phone: str, captcha_param: str = "") -> dict:
            return {"session": session_id, "status": "failed", "url": "",
                    "error": "验证码错误"}

        @staticmethod
        def submit_code(session_id: str, sms_code: str) -> dict:
            return {"session": session_id, "status": "failed", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "failed", "error": "验证码错误", "account": None, "url": ""}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)
    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    _, failed = client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678"})

    assert failed["ok"] is False
    assert "验证码错误" in failed["reason"]
    assert serve.Store(state_path).snapshot() == []


def test_非短信渠道拒绝手机号提交(server, monkeypatch):
    """其它渠道给了手机号也没处用，必须直接说清而不是假装受理。"""
    client, _ = server
    _fake_adapter(monkeypatch, session="sess-q", credential={"access_token": "TEST-AT"})
    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    _, rejected = client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678"})
    assert rejected["ok"] is False
    assert "不需要手机号" in rejected["reason"]


def test_短信步骤缺参数报错(server, monkeypatch):
    client, _ = server

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-4", "status": "need_phone", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "need_phone", "error": "", "account": None, "url": ""}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)
    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    _, empty = client.post("/admin/login/step",
                           {"session": started["session"], "step": "phone", "phone": ""})
    assert empty["ok"] is False and "手机号" in empty["reason"]


# ── P0-3：粘贴渠道规格必须随面板下发 ──────────────────────────────────────

def test_面板数据带粘贴渠道规格(server):
    """P0-3：前端弹窗要的 kind/hint/login_page 必须能从面板数据里拿到。"""
    client, _ = server
    _, data = client.get("/admin/panel-data")
    specs = data.get("paste_channels")
    assert isinstance(specs, list) and len(specs) == 9
    by_id = {item["id"]: item for item in specs}
    assert by_id["baizhi"]["kind"] == "apikey"
    assert by_id["accio"]["kind"] == "cookie"
    for item in specs:
        # 弹窗靠这两个字段指引用户，缺了用户只能瞎猜。
        assert item["hint"] and item["login_page"].startswith("https://"), item["id"]
        # 规格本身不能带出任何凭据内容。
        assert "cookie_header" not in json.dumps(item)


def test_粘贴成功后如实说明不可聊天(server):
    """P1-2 口径：保存成功 ≠ 可聊天，响应必须带上 chat_ready=False 与原因。"""
    client, state_path = server
    _, result = client.post("/admin/login/paste", {
        "channel": "accio", "payload": "sid=TEST-SID; uid=1",
    })
    assert result["ok"] is True
    assert result["chat_ready"] is False
    assert result["note"], "不可聊天时必须给出原因"
    saved = [a for a in serve.Store(state_path).snapshot() if a.channel == "accio"]
    assert len(saved) == 1 and saved[0].credential_kind == "cookie"
