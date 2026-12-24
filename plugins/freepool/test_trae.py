"""TRAE 登录适配器测试：授权 URL / 回调解析 / ExchangeToken。

协议参数是**照 `dsh-xdpool` 实现逐项对齐**的，所以这些断言等于给"抄对了"上锁：
有人改了 client_id、auth_callback_url 或 exchange 体，这里会立刻红。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import trae

# ── 授权 URL ──────────────────────────────────────────────────────────────

def test_授权URL的每个参数都对():
    url = trae.build_login_url("http://127.0.0.1:1234/authorize", "machine1", "device1")

    parsed = urlparse(url)
    assert parsed.netloc == "www.trae.cn"
    assert parsed.path == "/authorization"
    params = parse_qs(parsed.query)

    # 这几个是"少一个就登不上"的硬参数
    assert params["client_id"] == [trae.CLIENT_ID]
    assert params["auth_callback_url"] == ["http://127.0.0.1:1234/authorize"]
    assert params["auth_type"] == ["local"]
    assert params["login_channel"] == ["native_ide"]
    assert params["login_version"] == ["1"]
    assert params["redirect"] == ["0"]


def test_设备与版本参数齐全():
    """TRAE 会校验这些头参数；缺了可能被当成异常客户端。"""
    params = parse_qs(urlparse(
        trae.build_login_url("http://127.0.0.1:1/authorize", "m", "d")
    ).query)
    for key in ("machine_id", "device_id", "x_machine_id", "x_device_id",
                "x_device_brand", "x_device_type", "x_os_version",
                "x_app_version", "x_app_type", "plugin_version"):
        assert key in params, key
    assert params["x_app_version"] == [trae.IDE_VERSION]
    assert params["plugin_version"] == [trae.PLUGIN_VERSION]


def test_回调地址必须是本机回环():
    params = parse_qs(urlparse(
        trae.build_login_url("http://127.0.0.1:9999/authorize", "m", "d")
    ).query)
    callback = urlparse(params["auth_callback_url"][0])
    assert callback.hostname == "127.0.0.1"
    assert callback.path == "/authorize"


# ── 回调解析 ──────────────────────────────────────────────────────────────

def _cb(**params) -> str:
    from urllib.parse import urlencode

    return "/authorize?" + urlencode(params)


def test_解析userJwt里的token():
    user_jwt = json.dumps({"Token": "AT", "RefreshToken": "RT"})
    got = trae.parse_callback(_cb(userJwt=user_jwt))
    assert got["access_token"] == "AT"
    assert got["refresh_token"] == "RT"


def test_解析userInfo里的昵称与uid():
    user_info = json.dumps({"ScreenName": "小T", "UserID": "u1", "TenantID": "t1"})
    got = trae.parse_callback(_cb(userInfo=user_info, userJwt=json.dumps({"Token": "AT"})))
    assert got["nickname"] == "小T"
    assert got["uid"] == "u1"
    assert got["tenant_id"] == "t1"


def test_单独回refreshToken也行():
    got = trae.parse_callback(_cb(refreshToken="RT"))
    assert got["refresh_token"] == "RT"


def test_只回authCode时也收下():
    """有的授权页只给一个 code，这时不该判失败。"""
    got = trae.parse_callback(_cb(authCode="CODE1"))
    assert got["auth_code"] == "CODE1"


def test_authCodeInfo里的code也认():
    info = json.dumps({"code": "C2"})
    assert trae.parse_callback(_cb(authCodeInfo=info))["auth_code"] == "C2"


def test_什么都没有时如实报错():
    with pytest.raises(trae.LoginError) as info:
        trae.parse_callback(_cb(foo="bar"))
    assert "凭据" in str(info.value)


# ── ExchangeToken ─────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, payload=None, status=200, text=""):
        self._payload = payload
        self.status_code = status
        self.text = text or json.dumps(payload or {})

    def json(self):
        return self._payload


def test_换token用对的端点和请求体(monkeypatch):
    calls = []

    def fake_post(self, url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "body": json})
        return _Resp({"Result": {"Token": "AT", "RefreshToken": "RT2"}})

    monkeypatch.setattr("requests.Session.post", fake_post)

    got = trae.exchange_token("RT1")

    assert got["access_token"] == "AT"
    assert got["refresh_token"] == "RT2"
    assert calls[0]["url"] == f"{trae.OAUTH_HOST}{trae.EXCHANGE_PATH}"
    body = calls[0]["body"]
    assert body["ClientID"] == trae.CLIENT_ID
    assert body["RefreshToken"] == "RT1"
    assert body["UserID"] == ""
    # `-` 是那个接口的约定，不是笔误
    assert body["ClientSecret"] == "-"
    assert calls[0]["headers"]["User-Agent"] == trae.USER_AGENT


def test_换token失败保留状态且隐藏响应内容(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, headers=None, json=None, timeout=None:
                        _Resp(None, status=401, text="invalid refresh token"))
    with pytest.raises(trae.LoginError) as info:
        trae.exchange_token("bad")
    assert "401" in str(info.value)
    assert "invalid refresh token" not in str(info.value)


def test_响应缺Token时判失败(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, headers=None, json=None, timeout=None:
                        _Resp({"Result": {}}))
    with pytest.raises(trae.LoginError) as info:
        trae.exchange_token("RT")
    assert "Token" in str(info.value)


def test_小写result也认(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, headers=None, json=None, timeout=None:
                        _Resp({"result": {"accessToken": "AT3"}}))
    assert trae.exchange_token("RT")["access_token"] == "AT3"


# ── 会话状态机 ────────────────────────────────────────────────────────────

def test_未知会话返回unknown():
    assert trae.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    trae._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None, "url": "u"}
    assert trae.login_status("s1")["status"] == "pending"
    trae._set_result("s1", "done", credential={"access_token": "AT"})
    assert trae.login_status("s1")["status"] == "done"
    trae.drop_session("s1")
    assert trae.login_status("s1")["status"] == "unknown"
