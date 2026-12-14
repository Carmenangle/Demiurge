"""Cline 登录适配器测试：WorkOS 设备码 / 三步链路 / 注册不能省。

Cline 最容易被忽略的一步是"拿去 Cline 注册"——少了它 WorkOS token 看着成功却调不通。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import cline  # noqa: E402


class _Resp:
    def __init__(self, payload=None, status=200, text="{}"):
        self._payload = payload
        self.status_code = status
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


# ── 设备码解析 ────────────────────────────────────────────────────────────

def test_解析设备码():
    got = cline.parse_device_authorization({
        "device_code": "DC", "user_code": "AB-12",
        "verification_uri": "https://workos/device", "expires_in": 300, "interval": 5,
    })
    assert got["device_code"] == "DC"
    assert got["user_code"] == "AB-12"
    assert got["expires_in"] == 300
    assert got["interval"] == 5.0


def test_interval最小为1秒():
    got = cline.parse_device_authorization({
        "device_code": "D", "user_code": "U", "verification_uri": "https://x",
        "expires_in": 60, "interval": 0,
    })
    assert got["interval"] == cline.MIN_INTERVAL


def test_缺字段报错():
    with pytest.raises(cline.LoginError):
        cline.parse_device_authorization({"device_code": "D"})


# ── WorkOS token ──────────────────────────────────────────────────────────

def test_解析workos_tokens():
    got = cline.parse_workos_tokens({"access_token": "AT", "refresh_token": "RT"})
    assert got == {"access_token": "AT", "refresh_token": "RT"}


def test_没有token返回None():
    assert cline.parse_workos_tokens({}) is None
    assert cline.parse_workos_tokens(None) is None


# ── 注册（第三步，不能省）─────────────────────────────────────────────────

def test_注册带上客户端标识头(monkeypatch):
    calls = []

    def fake_post(self, url, json=None, headers=None, timeout=None, data=None):
        calls.append({"url": url, "json": json, "headers": headers})
        return _Resp({"accessToken": "CAT"})

    monkeypatch.setattr("requests.Session.post", fake_post)

    got = cline.register({"access_token": "WAT", "refresh_token": "WRT"})

    assert got["accessToken"] == "CAT"
    assert calls[0]["url"] == f"{cline.PRODUCT['api_base']}{cline.REGISTER_PATH}"
    assert calls[0]["json"] == {"accessToken": "WAT", "refreshToken": "WRT"}
    assert calls[0]["headers"]["X-Title"] == "Cline"
    assert calls[0]["headers"]["X-CLIENT-TYPE"] == "cline-sdk"


def test_注册失败必须抛错(monkeypatch):
    """注册失败却当成功，用户会拿到一个调不通的凭据。"""
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None, data=None:
                        _Resp(None, status=401, text="unauthorized"))
    with pytest.raises(cline.LoginError) as info:
        cline.register({"access_token": "W", "refresh_token": "R"})
    assert "401" in str(info.value)


def test_注册响应非JSON也抛错(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None, data=None:
                        _Resp(ValueError("bad"), status=200, text="not-json"))
    with pytest.raises(cline.LoginError):
        cline.register({"access_token": "W", "refresh_token": "R"})


# ── 状态机 ────────────────────────────────────────────────────────────────

def test_未知会话返回unknown():
    assert cline.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    cline._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None,
                             "url": "u", "user_code": "C1"}
    assert cline.login_status("s1")["user_code"] == "C1"
    cline._set("s1", "failed", error="炸")
    assert cline.login_status("s1")["error"] == "炸"
    cline.drop_session("s1")
    assert cline.login_status("s1")["status"] == "unknown"


def test_设备码申请失败时返回可读原因(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, data=None, headers=None, timeout=None:
                        _Resp(None, status=500, text="boom"))
    result = cline.start_login()
    assert result["status"] == "failed"
    assert "500" in result["error"]
