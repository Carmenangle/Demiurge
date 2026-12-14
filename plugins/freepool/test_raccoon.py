"""Raccoon 登录适配器测试：手机号加密 / 短信两段式 / 手机号校验。

最容易错的是手机号加密：`iv` 必须拼在密文**前面**，且不能用 PKCS padding
（11 位手机号不是 16 的倍数，带 padding 会多出字节，服务端解出多余字符）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import raccoon  # noqa: E402


class _Resp:
    def __init__(self, payload=None, status=200, text="{}"):
        self._payload = payload
        self.status_code = status
        self.text = text

    def json(self):
        return self._payload


# ── 手机号加密 ────────────────────────────────────────────────────────────

def test_加密可逆():
    blob = raccoon.encrypt_phone("13812345678")
    assert raccoon.decrypt_phone(blob) == "13812345678"


def test_密文长度对应11位手机号():
    """带 padding 的话解出来会多于 11 位；这条钉住"无填充"。"""
    blob = raccoon.encrypt_phone("13812345678")
    raw = __import__("base64").b64decode(blob)
    assert len(raw) == 16 + 11   # iv + 手机号长度
    assert len(raccoon.decrypt_phone(blob)) == 11


def test_每次iv不同所以密文不同():
    a = raccoon.encrypt_phone("13812345678")
    b = raccoon.encrypt_phone("13812345678")
    assert a != b
    assert raccoon.decrypt_phone(a) == raccoon.decrypt_phone(b)


def test_固定iv时可复现():
    iv = b"0123456789abcdef"
    a = raccoon.encrypt_phone("13812345678", iv)
    b = raccoon.encrypt_phone("13812345678", iv)
    assert a == b


def test_密钥长16字节():
    assert len(raccoon.PHONE_CIPHER_SECRET) == 16


# ── 手机号校验 ────────────────────────────────────────────────────────────

def test_合法手机号通过():
    assert raccoon.validate_phone("13812345678") == "13812345678"


def test_带空格横线也能清洗():
    assert raccoon.validate_phone("138 1234 5678") == "13812345678"


@pytest.mark.parametrize("bad", ["", "1381234567", "23812345678", "12812345678", "abc"])
def test_非法手机号报错(bad):
    with pytest.raises(raccoon.LoginError):
        raccoon.validate_phone(bad)


# ── 发短信 ────────────────────────────────────────────────────────────────

def test_发短信请求体正确(monkeypatch):
    calls = []

    def fake_post(self, url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "body": json})
        return _Resp({"code": 0})

    monkeypatch.setattr("requests.Session.post", fake_post)
    raccoon.send_sms("13812345678")

    assert calls[0]["url"].endswith("/send_sms")
    body = calls[0]["body"]
    assert body["nation_code"] == "86"
    assert raccoon.decrypt_phone(body["phone"]) == "13812345678"  # 加密后的手机号可还原


def test_发短信失败透出原话(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        _Resp({"code": 500, "msg": "余额不足"}))
    with pytest.raises(raccoon.LoginError) as info:
        raccoon.send_sms("13812345678")
    assert "余额不足" in str(info.value)


def test_滑块验证失败有专门提示(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        _Resp({"code": 100006}))
    with pytest.raises(raccoon.LoginError) as info:
        raccoon.send_sms("13812345678")
    assert "滑块" in str(info.value)


# ── 验证码登录 ────────────────────────────────────────────────────────────

def test_验证码登录成功(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        _Resp({"code": 0, "data": {"access_token": "AT", "refresh_token": "RT"}}))
    got = raccoon.login_with_sms("13812345678", "123456")
    assert got["access_token"] == "AT"
    assert got["refresh_token"] == "RT"


def test_验证码太短报错(monkeypatch):
    with pytest.raises(raccoon.LoginError):
        raccoon.login_with_sms("13812345678", "12")


def test_登录失败透出原话(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        _Resp({"code": 40001, "msg": "验证码错误"}))
    with pytest.raises(raccoon.LoginError) as info:
        raccoon.login_with_sms("13812345678", "123456")
    assert "验证码错误" in str(info.value)


def test_缺access_token时报错(monkeypatch):
    monkeypatch.setattr("requests.Session.post",
                        lambda self, url, json=None, headers=None, timeout=None:
                        _Resp({"code": 0, "data": {}}))
    with pytest.raises(raccoon.LoginError):
        raccoon.login_with_sms("13812345678", "123456")


# ── 两段式会话 ────────────────────────────────────────────────────────────

def test_不带手机号时只创建会话():
    """不能一上来就要求手机号——前端要先渲染输入框。"""
    result = raccoon.start_login()
    assert result["status"] == "need_phone"
    raccoon.drop_session(result["session"])


def test_提交手机号后进入need_code(monkeypatch):
    monkeypatch.setattr(raccoon, "send_sms", lambda p, c="": None)
    started = raccoon.start_login()
    result = raccoon.submit_phone(started["session"], "13812345678")
    assert result["status"] == "need_code"
    assert raccoon.login_status(started["session"])["masked_phone"] == "138****5678"
    raccoon.drop_session(started["session"])


def test_没发码就填码会报错():
    started = raccoon.start_login()
    result = raccoon.submit_code(started["session"], "123456")
    assert result["status"] == "failed"
    assert "手机号" in result["error"]
    raccoon.drop_session(started["session"])


def test_填码成功后done(monkeypatch):
    monkeypatch.setattr(raccoon, "send_sms", lambda p, c="": None)
    monkeypatch.setattr(raccoon, "login_with_sms",
                        lambda p, c: {"access_token": "AT", "refresh_token": "", "user_name": "x"})
    started = raccoon.start_login()
    raccoon.submit_phone(started["session"], "13812345678")
    result = raccoon.submit_code(started["session"], "123456")
    assert result["status"] == "done"
    assert raccoon.login_status(started["session"])["account"]["access_token"] == "AT"
    raccoon.drop_session(started["session"])


def test_手机号打码():
    assert raccoon._mask("13812345678") == "138****5678"
    assert raccoon._mask("123") == ""


def test_未知会话返回unknown():
    assert raccoon.login_status("nope")["status"] == "unknown"
