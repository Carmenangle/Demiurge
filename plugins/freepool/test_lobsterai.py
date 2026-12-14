"""LobsterAI 登录适配器测试：授权 URL / 回调校验 / exchange。

两个最容易错的点：`#/login` 是 hash 路由（写成普通 path 会 404），
以及回调 state 必须逐字匹配（不匹配就是别的会话，必须拒）。
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import lobsterai  # noqa: E402


class _Resp:
    def __init__(self, payload=None, status=200, text="{}"):
        self._payload = payload
        self.status_code = status
        self.text = text

    def json(self):
        return self._payload


# ── 授权 URL ──────────────────────────────────────────────────────────────

def test_域名是有道的lobsterai不是lobster_ai():
    """🔴 回归（2026-12-01）：原来写成 `https://lobster.ai`。

    那是一家**卖 .AI 域名的停放页**（实测页面标题 `Own the Future with this .AI Domain`），
    不是有道的产品站 —— 登录页因此永远打不开正确的授权界面。
    正确值是 xdpool 的 `LOBSTERAI_PORTAL_BASE` / `LOBSTERAI_API_BASE`。
    """
    assert lobsterai.PRODUCT["portal_base"] == "https://lobsterai.youdao.com"
    assert lobsterai.PRODUCT["api_base"] == "https://lobsterai-server.youdao.com"
    # 反向确认：不许再出现那个错误的域名
    url = lobsterai.build_login_url(1234, "ST")
    assert "lobster.ai" not in url, url
    assert "lobsterai.youdao.com" in url, url


def test_授权URL用hash路由():
    """`/portal#/login` 是前端路由；写成 `/portal/login` 会 404。"""
    url = lobsterai.build_login_url(1234, "ST")
    assert "#/login" in url
    assert "/portal#/login?" in url


def test_授权URL参数齐全():
    url = lobsterai.build_login_url(1234, "ST")
    # 🔴 参数在 **fragment** 里（`#/login?…`），用 `.query` 取不到——
    # 这正是 hash 路由的坑，测试也必须按 fragment 解析。
    query = parse_qs(urlparse(url).fragment.split("?", 1)[1])
    assert query["source"] == ["electron"]
    assert query["state"] == ["ST"]
    callback = urlparse(query["redirect_uri"][0])
    assert callback.hostname == "127.0.0.1"
    assert callback.port == 1234
    assert callback.path == lobsterai.CALLBACK_PATH


# ── 回调校验 ──────────────────────────────────────────────────────────────

def test_回调code正确时通过():
    code = lobsterai.parse_callback("/auth/callback?code=C1&state=S1", "S1")
    assert code == "C1"


def test_state不匹配必须拒():
    """state 不匹配说明不是我们发起的会话（可能被拼接/伪造）。"""
    with pytest.raises(lobsterai.LoginError) as info:
        lobsterai.parse_callback("/auth/callback?code=C&state=OTHER", "S1")
    assert "state" in str(info.value)


def test_没有code时报错():
    with pytest.raises(lobsterai.LoginError) as info:
        lobsterai.parse_callback("/auth/callback?state=S1", "S1")
    assert "code" in str(info.value)


# ── exchange ──────────────────────────────────────────────────────────────

def test_exchange请求体字段齐全(monkeypatch):
    calls = []

    def fake_post(self, url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "body": json})
        return _Resp({"data": {"accessToken": "AT", "refreshToken": "RT"}})

    monkeypatch.setattr("requests.Session.post", fake_post)

    session = {"uuid": "U1", "first_keyfrom": "1000"}
    got = lobsterai.exchange("CODE", session)

    assert got["access_token"] == "AT"
    body = calls[0]["body"]
    assert body["authCode"] == "CODE"
    assert body["uuid"] == "U1"
    assert body["firstKeyfrom"] == "1000"
    # latestKeyfrom 是"现在"的毫秒时间戳，必须比 firstKeyfrom 新
    assert int(body["latestKeyfrom"]) >= 1000
    assert body["version"] == lobsterai.PRODUCT["client_version"]


def test_exchange用对的端点(monkeypatch):
    calls = []
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        calls.append(url) or _Resp({"accessToken": "A"}))
    lobsterai.exchange("C", {"uuid": "U", "first_keyfrom": "1"})
    assert calls[0] == f"{lobsterai.PRODUCT['api_base']}{lobsterai.EXCHANGE_PATH}"


def test_exchange失败带上游原话(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        _Resp(None, status=401, text="authCode expired"))
    with pytest.raises(lobsterai.LoginError) as info:
        lobsterai.exchange("C", {"uuid": "U", "first_keyfrom": "1"})
    assert "401" in str(info.value)


def test_exchange缺token时报错(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        _Resp({"data": {}}))
    with pytest.raises(lobsterai.LoginError):
        lobsterai.exchange("C", {"uuid": "U", "first_keyfrom": "1"})


# ── 状态机 ────────────────────────────────────────────────────────────────

def test_未知会话返回unknown():
    assert lobsterai.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    lobsterai._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None, "url": "u"}
    lobsterai._set("s1", "done", credential={"access_token": "T"})
    assert lobsterai.login_status("s1")["status"] == "done"
    lobsterai.drop_session("s1")
    assert lobsterai.login_status("s1")["status"] == "unknown"
