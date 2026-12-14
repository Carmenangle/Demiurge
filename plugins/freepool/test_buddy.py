"""WorkBuddy / CodeBuddy 登录适配器测试：state 获取 / 轮询 / 账号 / 两档产品。

这个渠道**没有浏览器回调**：先换 state，再轮询 token。所以重点测：
state 拿到没有、轮询到 token 没有、两档产品（国内/国际）有没有混用。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import buddy  # noqa: E402


class _Resp:
    def __init__(self, payload=None, status=200, text=""):
        self._payload = payload
        self.status_code = status
        self.text = text or "{}"

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


# ── 两档产品身份 ──────────────────────────────────────────────────────────

def test_国内版与国际版是两个不同服务():
    """endpoint / platform / UA 任一混用都会拿到错误的凭据或直接失败。"""
    cn, intl = buddy.PRODUCTS["buddy"], buddy.PRODUCTS["workbuddy"]
    assert cn["endpoint"] != intl["endpoint"]
    assert cn["platform"] != intl["platform"]
    assert cn["user_agent"] != intl["user_agent"]


def test_请求头带产品身份与不走鉴权标记():
    product = buddy.PRODUCTS["buddy"]
    headers = buddy._headers(product, no_auth=True)
    assert headers["User-Agent"] == product["user_agent"]
    assert headers["X-Domain"] == product["api_domain"]
    assert headers["X-No-Authorization"] == "true"


def test_可以覆盖domain():
    product = buddy.PRODUCTS["workbuddy"]
    headers = buddy._headers(product, domain="other.example")
    assert headers["X-Domain"] == "other.example"


# ── auth/state ────────────────────────────────────────────────────────────

def test_取回state与authUrl(monkeypatch):
    calls = []

    def fake_post(self, url, headers=None, timeout=None):
        calls.append({"url": url, "headers": headers})
        return _Resp({"data": {"state": "S1", "authUrl": "https://login/x"}})

    monkeypatch.setattr("requests.Session.post", fake_post)

    state, auth_url = buddy.fetch_auth_state("buddy")

    assert (state, auth_url) == ("S1", "https://login/x")
    assert "platform=ide" in calls[0]["url"]
    assert calls[0]["headers"]["X-No-Authorization"] == "true"


def test_国际版用不同的platform(monkeypatch):
    calls = []
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, headers=None, timeout=None:
                        calls.append(url) or _Resp({"data": {"state": "S", "authUrl": "u"}}))
    buddy.fetch_auth_state("workbuddy")
    assert "platform=workbuddy-ai" in calls[0]
    assert "www.workbuddy.ai" in calls[0]


def test_state缺失时如实报错(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, headers=None, timeout=None: _Resp({"data": {}}))
    with pytest.raises(buddy.LoginError) as info:
        buddy.fetch_auth_state("buddy")
    assert "state" in str(info.value)


def test_HTTP错误带上状态码(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, headers=None, timeout=None:
                        _Resp(None, status=503, text="busy"))
    with pytest.raises(buddy.LoginError) as info:
        buddy.fetch_auth_state("buddy")
    assert "503" in str(info.value)


def test_不支持的渠道直接拒绝():
    with pytest.raises(buddy.LoginError):
        buddy.fetch_auth_state("nope")


# ── 账号 ──────────────────────────────────────────────────────────────────

def test_账号请求带token和domain(monkeypatch):
    calls = []

    def fake_get(self, url, headers=None, timeout=None):
        calls.append({"url": url, "headers": headers})
        return _Resp({"data": {"nickname": "小明", "userId": "u1"}})

    monkeypatch.setattr("requests.Session.get", fake_get)

    account = buddy.fetch_account("buddy", "S1", "TOK", "d.example")

    assert account["nickname"] == "小明"
    assert calls[0]["headers"]["Authorization"] == "Bearer TOK"
    assert calls[0]["headers"]["X-Domain"] == "d.example"


def test_账号失败不影响凭据(monkeypatch):
    """账号只是展示名，取不到不该让登录整体失败。"""
    monkeypatch.setattr("requests.Session.get",
                        lambda self, url, headers=None, timeout=None:
                        _Resp(None, status=500))
    assert buddy.fetch_account("buddy", "S", "T") == {}


# ── 轮询与状态机 ──────────────────────────────────────────────────────────

def test_启动失败时返回failed(monkeypatch):
    monkeypatch.setattr(buddy, "fetch_auth_state",
                        lambda ch: (_ for _ in ()).throw(buddy.LoginError("炸了")))
    result = buddy.start_login("buddy")
    assert result["status"] == "failed"
    assert "炸了" in result["error"]


def test_不支持渠道时start_login直接失败():
    result = buddy.start_login("nope")
    assert result["status"] == "failed"


def test_未知会话返回unknown():
    assert buddy.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    buddy._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None, "url": "u"}
    buddy._set("s1", "done", credential={"access_token": "T"})
    assert buddy.login_status("s1")["status"] == "done"
    buddy.drop_session("s1")
    assert buddy.login_status("s1")["status"] == "unknown"
