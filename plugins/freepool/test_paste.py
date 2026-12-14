"""通用粘贴凭据框架测试：解析容错 / 脱敏 / 渠道清单。

用户从 F12 复制出来的东西五花八门（带 `Cookie:` 前缀、被引号包住、值里有 `=`），
这组测试保证"正常操作不会因为格式细节失败"。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import paste  # noqa: E402


# ── 渠道清单 ──────────────────────────────────────────────────────────────

def test_覆盖9个渠道():
    assert len(paste.PASTE_CHANNELS) == 9


def test_每个渠道都有可操作的提示():
    """提示必须具体（说清去哪、复制哪段），否则用户只能瞎猜。"""
    for cid, spec in paste.PASTE_CHANNELS.items():
        assert spec["hint"], cid
        assert len(spec["hint"]) > 20, cid
        assert spec["login_page"].startswith("https://"), cid


def test_国际版与国内版分开():
    assert "autoclaw" in paste.PASTE_CHANNELS
    assert "autoclaw-cn" in paste.PASTE_CHANNELS
    assert paste.PASTE_CHANNELS["autoclaw"]["login_page"] != paste.PASTE_CHANNELS["autoclaw-cn"]["login_page"]


def test_百智云是apikey类型其他是cookie():
    assert paste.PASTE_CHANNELS["baizhi"]["kind"] == "apikey"
    for cid in ("accio", "astudio", "autoclaw", "monkeycode", "magicrew"):
        assert paste.PASTE_CHANNELS[cid]["kind"] == "cookie", cid


# ── 归一化容错 ────────────────────────────────────────────────────────────

def test_剥掉Cookie前缀():
    assert paste.normalize("Cookie: a=b; c=d") == "a=b; c=d"


def test_剥掉引号():
    assert paste.normalize('"a=b"') == "a=b"
    assert paste.normalize("'a=b'") == "a=b"


def test_剥掉bearer前缀():
    assert paste.normalize("Bearer abc123") == "abc123"


def test_空内容报错():
    with pytest.raises(paste.PasteError):
        paste.normalize("   ")


def test_过长内容报错():
    with pytest.raises(paste.PasteError) as info:
        paste.normalize("a" * (paste.MAX_LEN + 1))
    assert "过长" in str(info.value)


# ── cookie 解析 ───────────────────────────────────────────────────────────

def test_解析基本cookie():
    got = paste.parse_cookie("sessionid=abc; uid=42")
    assert got == {"sessionid": "abc", "uid": "42"}


def test_值里含等号也正确():
    """base64 的 cookie 值常以 = 结尾，不能被 split 掉。"""
    got = paste.parse_cookie("token=abc==; x=1")
    assert got["token"] == "abc=="


def test_多余分号与空段被忽略():
    got = paste.parse_cookie("; a=b ;; c=d ;")
    assert got == {"a": "b", "c": "d"}


def test_只有键没有值的段被跳过():
    got = paste.parse_cookie("a=b; lonely; c=d")
    assert got == {"a": "b", "c": "d"}


def test_没有cookie时报错():
    with pytest.raises(paste.PasteError) as info:
        paste.parse_cookie("这不是cookie")
    assert "Cookie" in str(info.value)


def test_贴错成token时给可操作提示():
    """用户常把 token 当 cookie 贴；提示必须告诉他去哪复制对的。"""
    with pytest.raises(paste.PasteError) as info:
        paste.parse_cookie("Authorization: Bearer abc123")
    message = str(info.value)
    assert "token" in message
    assert "F12" in message


def test_空值被跳过():
    got = paste.parse_cookie("a=; b=2")
    assert got == {"b": "2"}


# ── API Key ───────────────────────────────────────────────────────────────

def test_apikey去除空白():
    assert paste.parse_apikey("  sk-abc 123\ndef  ") == "sk-abc123def"


def test_apikey太短报错():
    with pytest.raises(paste.PasteError) as info:
        paste.parse_apikey("short")
    assert "太短" in str(info.value)


# ── 凭据构建 ──────────────────────────────────────────────────────────────

def test_构建cookie凭据():
    got = paste.build_credential("accio", "Cookie: sid=1; uid=2")
    assert got["kind"] == "cookie"
    assert got["cookies"] == {"sid": "1", "uid": "2"}
    assert got["cookie_header"] == "sid=1; uid=2"


def test_构建apikey凭据():
    got = paste.build_credential("baizhi", "sk-abcdefgh123")
    assert got["kind"] == "apikey"
    assert got["api_key"] == "sk-abcdefgh123"


def test_不支持渠道报错():
    with pytest.raises(paste.PasteError):
        paste.build_credential("codearts", "x=1")


# ── 脱敏 ──────────────────────────────────────────────────────────────────

def test_对外视图不泄露内容():
    """🔴 凭据只进 state.json，任何对外响应都不能带出内容。"""
    cred = paste.build_credential("accio", "sid=SECRET; uid=2")
    view = paste.public_credential("accio", cred)
    assert view["configured"] is True
    assert view["field_count"] == 2
    blob = str(view)
    assert "SECRET" not in blob
    assert "sid" not in blob  # 键名也不透露


def test_未配置时如实说没配():
    view = paste.public_credential("accio", None)
    assert view["configured"] is False
    assert view["field_count"] == 0


def test_清单里不含任何凭据():
    blob = str(paste.channel_specs())
    assert "cookie_header" not in blob
    assert "api_key" not in blob
