"""Loomy（讯飞）登录适配器测试：签名 / 二维码 uuid / 微信文本协议。

Loomy 有三处极易写错、且错了很难看出来：
1. 讯飞 HMAC-SHA1 签名串的字段顺序与空行
2. 微信二维码 uuid 要从 HTML 里正则抠（回调页实测 404）
3. 微信长轮询返回的是**纯文本** `wx_errcode=408;wx_code='...'`，不是 JSON
"""
from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import loomy  # noqa: E402


# ── 讯飞签名 ──────────────────────────────────────────────────────────────

def test_签名串字段顺序与空行():
    got = loomy.build_signing_string(
        method="POST", path="/login/thirdAccount/bind/auth", body='{"a":1}',
        content_type="application/json", date="D", nonce="N",
    )
    lines = got.split("\n")
    assert lines[0] == "POST"
    assert lines[1] == "/login/thirdAccount/bind/auth"
    assert lines[2] == ""          # query 空
    assert lines[3] != ""          # body 的 MD5
    assert lines[4] == "application/json"
    assert lines[5] == "D"
    assert lines[6] == "N"
    assert lines[7] == "" and lines[8] == ""


def test_body的md5是base64():
    got = loomy.build_signing_string(
        method="POST", path="/x", body="abc", content_type="t", date="d", nonce="n",
    )
    md5 = got.split("\n")[3]
    assert md5 == base64.b64encode(hashlib.md5(b"abc").digest()).decode()


def test_空body的md5为空串():
    got = loomy.build_signing_string(
        method="POST", path="/x", body="", content_type="t", date="d", nonce="n",
    )
    assert got.split("\n")[3] == ""


def test_鉴权头格式():
    headers = loomy.auth_headers('{"a":1}')
    assert headers["Authorization"].startswith(f"account {loomy.PRODUCT['access_key_id']}:")
    assert headers["Content-Type"] == "application/json"
    assert "Nonce" in headers and "Date" in headers
    assert "Content-MD5" in headers


def _verify_signature(headers: dict, body: str, expected_path: str) -> bool:
    """按讯飞规范用签名头反算，验证它签的是 `expected_path`。"""
    string_to_sign = loomy.build_signing_string(
        method="POST", path=expected_path, body=body,
        content_type=headers["Content-Type"], date=headers["Date"],
        nonce=headers["Nonce"],
    )
    expected = base64.b64encode(
        __import__("hmac").new(
            loomy.PRODUCT["access_key_secret"].encode("utf-8"),
            string_to_sign.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode()
    return headers["Authorization"].endswith(f":{expected}")


def test_bind_skip的签名路径必须是skip():
    """🔴 P1-1 回归：请求 /bind/skip 却按 /bind/auth 签名，上游必然验签失败。

    这条断言抓的是"签名串里的路径"——它错了不会报签名错，只会得到一个
    与你操作毫无关系的失败，极难排查。
    """
    body = '{"rcode":"R","expire":100}'
    headers = loomy.auth_headers(body, loomy.BIND_SKIP_PATH)
    assert _verify_signature(headers, body, loomy.BIND_SKIP_PATH)
    # 反向确认：它**不**该是 /bind/auth 的签名（否则等于没修）。
    assert not _verify_signature(headers, body, loomy.BIND_AUTH_PATH)


def test_bind_auth的签名路径是auth():
    body = '{"a":1}'
    headers = loomy.auth_headers(body, loomy.BIND_AUTH_PATH)
    assert _verify_signature(headers, body, loomy.BIND_AUTH_PATH)


def test_auth_headers默认仍是bind_auth():
    """默认值保持 /bind/auth：老的调用点（bind_third_account）行为不能变。"""
    assert loomy.auth_headers.__defaults__ == (loomy.BIND_AUTH_PATH,)


def test_bind_skip实际请求带的签名是skip的(monkeypatch):
    """端到端：真的发请求时，请求头里的签名必须对得上请求路径。"""
    captured = {}

    class _Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"data": {"session": "S", "userid": "U", "nickname": "n"}}

    def fake_post(self, url, data=None, headers=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["body"] = (data or b"").decode("utf-8")
        return _Resp()

    monkeypatch.setattr("requests.Session.post", fake_post)
    loomy.bind_skip("RCODE-1")

    assert captured["url"].endswith(loomy.BIND_SKIP_PATH)
    assert _verify_signature(captured["headers"], captured["body"], loomy.BIND_SKIP_PATH)


def test_空body时没有content_md5():
    headers = loomy.auth_headers("")
    assert "Content-MD5" not in headers


def test_ua硬编码macos():
    """官方 Windows 客户端发的也是 macOS 这个值，照抄不能改。"""
    body = loomy.build_account_body({"x": 1})
    assert body["base"]["ua"] == "Loomy|Desktop|Electron|macOS"
    assert body["base"]["appid"] == loomy.PRODUCT["app_id"]


# ── 微信 uuid ─────────────────────────────────────────────────────────────

def test_从图片地址抠uuid():
    html = '<img src="/connect/qrcode/ABC123xyz_-=">'
    assert loomy.extract_uuid(html) == "ABC123xyz_-="


def test_从轮询地址抠uuid():
    html = 'somejavascript("l/qrconnect?uuid=UUID999")'
    assert loomy.extract_uuid(html) == "UUID999"


def test_没有uuid时返回空串():
    assert loomy.extract_uuid("<html>nothing</html>") == ""
    assert loomy.extract_uuid(None) == ""


# ── 微信文本协议 ──────────────────────────────────────────────────────────

def test_解析微信轮询文本():
    errcode, code = loomy.parse_poll_text("window.wx_errcode=405;window.wx_code='CODE1';")
    assert errcode == "405"
    assert code == "CODE1"


def test_等待中时没有code():
    errcode, code = loomy.parse_poll_text("window.wx_errcode=408;")
    assert errcode == "408"
    assert code == ""


def test_空响应不崩():
    assert loomy.parse_poll_text("") == ("", "")
    assert loomy.parse_poll_text(None) == ("", "")


# ── 绑定与登录 ────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, payload=None, status=200, text="{}"):
        self._payload = payload
        self.status_code = status
        self.text = text

    def json(self):
        return self._payload


def test_绑定返回rcode与bind(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, data=None, headers=None, timeout=None:
                        _Resp({"data": {"rcode": "R1", "bind": 1, "nickname": "小明"}}))
    got = loomy.bind_third_account("CODE")
    assert got == {"rcode": "R1", "bind": 1, "nickname": "小明"}


def test_绑定缺rcode时报错(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, data=None, headers=None, timeout=None:
                        _Resp({"data": {}}))
    with pytest.raises(loomy.LoginError) as info:
        loomy.bind_third_account("CODE")
    assert "rcode" in str(info.value)


def test_需要手机号时bind为0(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, data=None, headers=None, timeout=None:
                        _Resp({"data": {"rcode": "R", "bind": 0}}))
    assert loomy.bind_third_account("C")["bind"] == 0


def test_换session成功(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, data=None, headers=None, timeout=None:
                        _Resp({"data": {"session": "S1", "userid": "U1"}}))
    assert loomy.bind_skip("R") == {"session": "S1", "userid": "U1"}


def test_缺session或userid都报错(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, data=None, headers=None, timeout=None:
                        _Resp({"data": {"userid": "U1"}}))
    with pytest.raises(loomy.LoginError) as info:
        loomy.bind_skip("R")
    assert "session" in str(info.value)


# ── 状态机 ────────────────────────────────────────────────────────────────

def test_未知会话返回unknown():
    assert loomy.login_status("nope")["status"] == "unknown"


def test_会话可携带二维码地址():
    loomy._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None,
                             "url": "", "qr_url": ""}
    loomy._set("s1", "pending", qr_url="https://qr/x")
    assert loomy.login_status("s1")["qr_url"] == "https://qr/x"
    loomy.drop_session("s1")
    assert loomy.login_status("s1")["status"] == "unknown"


def test_拉二维码失败时返回可读原因(monkeypatch):
    monkeypatch.setattr(loomy, "fetch_qr_uuid",
                        lambda st: (_ for _ in ()).throw(loomy.LoginError("拉不到")))
    result = loomy.start_login()
    assert result["status"] == "failed"
    assert "拉不到" in result["error"]
