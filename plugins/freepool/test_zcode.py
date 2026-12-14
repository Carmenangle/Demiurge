"""ZCode 登录适配器测试：flow 初始化 / 轮询 / 状态码语义。

ZCode 的 `Authorization: Bearer <flowSecret>` 是**会话密钥**不是用户凭据，
两端必须同一个；4xx 代表 flow 已失效，不该继续等。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import zcode  # noqa: E402


def test_flow_secret是64位hex():
    secret = zcode.generate_flow_secret()
    assert len(secret) == 64
    assert all(c in "0123456789abcdef" for c in secret)


def test_请求头带版本与平台():
    headers = zcode._headers("SEC")
    assert headers["Authorization"] == "Bearer SEC"
    assert headers["X-ZCode-App-Version"] == zcode.APP_VERSION
    assert headers["X-Platform"] == "win32"


def test_解析init响应():
    got = zcode.parse_init({"data": {
        "flow_id": "F1", "authorize_url": "https://z/authorize", "poll_interval_sec": 3,
    }})
    assert got["flow_id"] == "F1"
    assert got["authorize_url"] == "https://z/authorize"
    assert got["poll_interval"] == 3.0


def test_init缺flow_id报错():
    with pytest.raises(zcode.LoginError) as info:
        zcode.parse_init({"data": {"authorize_url": "https://z"}})
    assert "flow_id" in str(info.value)


def test_authorize_url必须是https():
    """http 或空串都不可接受——否则用户会被带到不可信地址。"""
    with pytest.raises(zcode.LoginError):
        zcode.parse_init({"data": {"flow_id": "F", "authorize_url": "http://z"}})


def test_interval最小值1秒():
    got = zcode.parse_init({"data": {
        "flow_id": "F", "authorize_url": "https://z", "poll_interval_sec": 0,
    }})
    assert got["poll_interval"] == 1.0


def test_解析轮询凭据():
    assert zcode.parse_poll({"data": {"access_token": "AT"}})["access_token"] == "AT"
    assert zcode.parse_poll({"accessToken": "AT2"})["access_token"] == "AT2"
    assert zcode.parse_poll({"token": "AT3"})["access_token"] == "AT3"


def test_没有凭据返回None():
    assert zcode.parse_poll({}) is None
    assert zcode.parse_poll(None) is None


def test_未知会话返回unknown():
    assert zcode.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    zcode._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None, "url": "u"}
    zcode._set("s1", "done", credential={"access_token": "T"})
    assert zcode.login_status("s1")["status"] == "done"
    zcode.drop_session("s1")
    assert zcode.login_status("s1")["status"] == "unknown"


def test_init失败时返回可读原因(monkeypatch):
    class _R:
        status_code = 500
        text = "boom"

        def json(self):
            return {}

    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, headers=None, json=None, timeout=None: _R())
    result = zcode.start_login()
    assert result["status"] == "failed"
    assert "500" in result["error"]
