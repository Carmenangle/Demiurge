"""MiniMax 登录适配器测试：设备码解析 / 状态机 / PKCE。

状态机是这个适配器最容易错的地方：`slow_down` 必须**退避**，当普通重试会让设备码作废。
"""
from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import minimax  # noqa: E402


# ── PKCE ──────────────────────────────────────────────────────────────────

def test_challenge是verifier的sha256():
    verifier, challenge = minimax.create_pkce()
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).decode().rstrip("=")
    assert challenge == expected


# ── 设备码解析 ────────────────────────────────────────────────────────────

def test_解析设备码响应():
    got = minimax.parse_device_authorization({
        "device_code": "DC", "user_code": "ABC-123",
        "verification_uri": "https://x/device", "expires_in": 600, "interval": 5,
    })
    assert got["device_code"] == "DC"
    assert got["user_code"] == "ABC-123"
    assert got["expires_in"] == 600
    assert got["interval"] == 5


def test_verification_url别名也认():
    got = minimax.parse_device_authorization({
        "device_code": "DC", "user_code": "U",
        "verification_url": "https://y", "expires_in": 60,
    })
    assert got["verification_uri"] == "https://y"


def test_缺字段时报错():
    with pytest.raises(minimax.LoginError):
        minimax.parse_device_authorization({"device_code": "DC"})


def test_非对象输入报错():
    with pytest.raises(minimax.LoginError):
        minimax.parse_device_authorization("not-a-dict")


def test_expires_in非法时报错():
    with pytest.raises(minimax.LoginError):
        minimax.parse_device_authorization({
            "device_code": "D", "user_code": "U", "verification_uri": "https://x",
            "expires_in": "abc",
        })


def test_interval缺省为5且最小为1():
    got = minimax.parse_device_authorization({
        "device_code": "D", "user_code": "U", "verification_uri": "https://x",
        "expires_in": 60, "interval": 0,
    })
    assert got["interval"] == 1
    got2 = minimax.parse_device_authorization({
        "device_code": "D", "user_code": "U", "verification_uri": "https://x",
        "expires_in": 60,
    })
    assert got2["interval"] == 5


# ── token 解析 ────────────────────────────────────────────────────────────

def test_解析token():
    got = minimax.parse_token_grant({"access_token": "AT", "refresh_token": "RT"})
    assert got["access_token"] == "AT"
    assert got["refresh_token"] == "RT"


def test_没有token返回None():
    assert minimax.parse_token_grant({}) is None
    assert minimax.parse_token_grant({"access_token": ""}) is None
    assert minimax.parse_token_grant(None) is None


# ── 状态机 ────────────────────────────────────────────────────────────────

def test_拒绝授权是取消错误():
    assert issubclass(minimax.LoginCancelled, minimax.LoginError)


def test_过期是独立错误():
    """过期和拒绝要给用户不同的提示：一个让他重新来，一个是他自己点的。"""
    assert issubclass(minimax.LoginExpired, minimax.LoginError)
    assert not issubclass(minimax.LoginExpired, minimax.LoginCancelled)


def test_不支持渠道直接失败():
    result = minimax.start_login("nope")
    assert result["status"] == "failed"


def test_未知会话返回unknown():
    assert minimax.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    minimax._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None,
                               "url": "u", "user_code": "C"}
    assert minimax.login_status("s1")["user_code"] == "C"
    minimax._set("s1", "done", credential={"access_token": "T"})
    assert minimax.login_status("s1")["status"] == "done"
    minimax.drop_session("s1")
    assert minimax.login_status("s1")["status"] == "unknown"
