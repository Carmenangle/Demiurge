"""CodeArts 登录适配器测试：URL 拼装 / 凭据解析 / 轮询重试 / 回调服务器。

协议参数是**照 `dsh-xdpool` 实现逐项对齐**的，所以这些断言等于给"抄对了"上锁：
有人改了 plugin-name 或端点，这里会立刻红。
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

# 被测模块在 adapters/ 包里；测试从插件根目录跑，先把根加进 sys.path。
sys.path.insert(0, str(Path(__file__).resolve().parent))
from adapters import codearts

# ── 登录 URL 拼装 ─────────────────────────────────────────────────────────

def test_登录URL的每一层参数都对():
    url = codearts.build_login_url(12345, "ticket-abc")

    outer = urlparse(url)
    assert outer.netloc == "auth.huaweicloud.com"
    assert outer.path == "/authui/login.html"
    service = parse_qs(outer.query)["service"][0]

    inner = urlparse(service)
    assert inner.netloc == "devcloud.cn-north-4.huaweicloud.com"
    assert inner.path == "/doer/redirect"
    params = parse_qs(inner.query)
    assert params["IdeaType"] == ["jetbrains"]
    assert params["plugin-name"] == ["snap_jetbrains"]
    assert params["plugin-version"] == ["26.3.3"]
    assert params["ticket_id"] == ["ticket-abc"]
    assert params["auth_callback_url"] == ["http://127.0.0.1:12345/authentication"]


def test_回调地址必须是本机回环():
    """上游按这个地址跳回来；写成外网地址就收不到回调。"""
    params = parse_qs(urlparse(codearts.build_login_url(8080, "t")).query)
    inner = parse_qs(urlparse(params["service"][0]).query)
    callback = urlparse(inner["auth_callback_url"][0])
    assert callback.hostname == "127.0.0.1"
    assert callback.port == 8080
    assert callback.path == "/authentication"


def test_特殊字符被正确转义():
    url = codearts.build_login_url(1, "a b&c=d")
    inner = parse_qs(urlparse(parse_qs(urlparse(url).query)["service"][0]).query)
    assert inner["ticket_id"] == ["a b&c=d"]


# ── 凭据解析：两种形状都要认 ──────────────────────────────────────────────

def test_解析credential形状():
    got = codearts.parse_credential({
        "credential": {"access": "AK", "secret": "SK", "securitytoken": "ST",
                       "expires_at": "2026-12-01T00:00:00Z"},
        "domain_id": "d1", "user_id": "u1", "user_name": "me",
    })
    assert got["access_key_id"] == "AK"
    assert got["secret_access_key"] == "SK"
    assert got["security_token"] == "ST"
    assert got["user_name"] == "me"


def test_解析result形状():
    """上游另一种大小写风格；只认一种会"登录成功却报失败"。"""
    got = codearts.parse_credential({
        "result": {"accessKeyId": "AK2", "secretAccessKey": "SK2",
                   "securityToken": "ST2", "expiration": "2026-12-01"},
    })
    assert got["access_key_id"] == "AK2"
    assert got["security_token"] == "ST2"


def test_解析securityToken驼峰变体():
    got = codearts.parse_credential({"credential": {"access": "A", "securityToken": "S"}})
    assert got["security_token"] == "S"


def test_缺字段时返回None而不是半个字典():
    assert codearts.parse_credential({"credential": {"access": "A"}}) is None
    assert codearts.parse_credential({}) is None
    assert codearts.parse_credential(None) is None


# ── 轮询换凭据 ────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, payload=None, status=200, text=""):
        self._payload = payload
        self.status_code = status
        self.text = text or json.dumps(payload or {})

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


def test_轮询在第一次就拿到凭据(monkeypatch):
    calls = []

    def fake_get(self, url, headers=None, timeout=None):
        calls.append({"url": url, "headers": headers})
        return _Resp({"credential": {"access": "A", "secret": "S", "securitytoken": "T"}})

    monkeypatch.setattr("requests.Session.get", fake_get)

    got = codearts.poll_credential("tid", "sec")

    assert got["access_key_id"] == "A"
    assert "ticket_id=tid" in calls[0]["url"]
    assert "secret=sec" in calls[0]["url"]
    # 这两个头是冒充标识，少一个上游都可能不认
    assert calls[0]["headers"]["plugin-name"] == "snap_jetbrains"
    assert calls[0]["headers"]["plugin-version"] == "26.3.3"


def test_前几次没凭据会继续轮询直到拿到(monkeypatch):
    seq = [_Resp({}), _Resp({"result": {"accessKeyId": "A", "securityToken": "T"}})]
    calls = []

    def fake_get(self, url, headers=None, timeout=None):
        calls.append(url)
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr("requests.Session.get", fake_get)
    monkeypatch.setattr(codearts, "POLL_INTERVAL", 0.0)  # 测试不等真实间隔

    got = codearts.poll_credential("tid", "sec")

    assert got["access_key_id"] == "A"
    assert len(calls) == 2


def test_轮询HTTP错误不中断会继续(monkeypatch):
    seq = [_Resp(None, status=500), _Resp({"credential": {"access": "A", "securitytoken": "T"}})]

    def fake_get(self, url, headers=None, timeout=None):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr("requests.Session.get", fake_get)
    monkeypatch.setattr(codearts, "POLL_INTERVAL", 0.0)

    assert codearts.poll_credential("t", "s")["access_key_id"] == "A"


def test_轮询用尽后报错并带上最后状态(monkeypatch):
    """失败原因要原样给用户，别翻译成"登录失败"——否则没法排查。"""
    monkeypatch.setattr(codearts, "POLL_ATTEMPTS", 3)
    monkeypatch.setattr(codearts, "POLL_INTERVAL", 0.0)
    monkeypatch.setattr("requests.Session.get",
                        lambda self, url, headers=None, timeout=None: _Resp(None, status=401, text="denied"))

    with pytest.raises(codearts.LoginError) as info:
        codearts.poll_credential("t", "s")

    assert "401" in str(info.value)
    assert "denied" in str(info.value)


# ── 回调服务器 ────────────────────────────────────────────────────────────

def test_回调服务器收到secret后放行():
    import requests

    codearts._CallbackHandler.done = threading.Event()
    codearts._CallbackHandler.got_secret = ""
    codearts._CallbackHandler.error = ""
    server = codearts.ThreadingHTTPServer(("127.0.0.1", 0), codearts._CallbackHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        response = requests.get(f"http://127.0.0.1:{port}/authentication?secret=abc123", timeout=5)
        assert response.status_code == 200
        assert "登录完成" in response.text
        assert codearts._CallbackHandler.done.is_set()
        assert codearts._CallbackHandler.got_secret == "abc123"
    finally:
        server.shutdown()
        server.server_close()


def test_回调缺secret时记错误而不是挂住():
    import requests

    codearts._CallbackHandler.done = threading.Event()
    codearts._CallbackHandler.error = ""
    server = codearts.ThreadingHTTPServer(("127.0.0.1", 0), codearts._CallbackHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        response = requests.get(f"http://127.0.0.1:{port}/authentication", timeout=5)
        assert response.status_code == 400
        assert codearts._CallbackHandler.done.is_set()
        assert "secret" in codearts._CallbackHandler.error
    finally:
        server.shutdown()
        server.server_close()


def test_其他路径返回404不影响回调():
    import requests

    codearts._CallbackHandler.done = threading.Event()
    server = codearts.ThreadingHTTPServer(("127.0.0.1", 0), codearts._CallbackHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        response = requests.get(f"http://127.0.0.1:{port}/favicon.ico", timeout=5)
        assert response.status_code == 404
        assert not codearts._CallbackHandler.done.is_set()
    finally:
        server.shutdown()
        server.server_close()
