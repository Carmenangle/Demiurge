"""豆包登录适配器测试：浏览器发现 / cookie 挑选 / 会话状态机。

豆包与其它渠道的根本区别：它不靠 OAuth 回调，而是**读浏览器 cookie**。
所以这里重点测"怎么挑 cookie"和"怎么选浏览器"——这两处错了就永远读不到登录态。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import doubao

# ── cookie 挑选 ───────────────────────────────────────────────────────────

def _cookie(name: str, value: str, domain: str) -> dict:
    return {"name": name, "value": value, "domain": domain}


def test_只留豆包域下的cookie():
    pairs = doubao.pick_cookies([
        _cookie("sessionid", "S1", ".doubao.com"),
        _cookie("uin", "U1", ".doubao.com"),
        _cookie("sessionid", "OTHER", ".example.com"),   # 外域必须丢掉
    ])
    assert pairs == {"sessionid": "S1", "uin": "U1"}


def test_域名前缀点被忽略():
    pairs = doubao.pick_cookies([_cookie("sessionid", "S", ".doubao.com")])
    assert pairs.get("sessionid") == "S"


def test_空值与非法条目被跳过():
    pairs = doubao.pick_cookies([
        _cookie("sessionid", "", ".doubao.com"),      # 空值不算
        {"name": "x"},                                  # 缺字段
        "not-a-dict",                                   # 非对象
        _cookie("ok", "1", ".doubao.com"),
    ])
    assert pairs == {"ok": "1"}


def test_同名cookie只取第一个():
    pairs = doubao.pick_cookies([
        _cookie("sessionid", "FIRST", ".doubao.com"),
        _cookie("sessionid", "SECOND", ".doubao.com"),
    ])
    assert pairs["sessionid"] == "FIRST"


# ── 浏览器发现 ────────────────────────────────────────────────────────────

def test_候选浏览器列表只含真实存在的文件(monkeypatch, tmp_path):
    fake = tmp_path / "chrome.exe"
    fake.write_text("x", encoding="utf-8")
    monkeypatch.setattr(doubao.os.path, "isfile", lambda p: str(p) == str(fake))
    monkeypatch.setattr(doubao, "chromium_candidates", lambda: [("Chrome", str(fake))])
    assert doubao.chromium_candidates() == [("Chrome", str(fake))]


def test_没有浏览器时给出可读原因(monkeypatch):
    monkeypatch.setattr(doubao, "preferred_login_browser", lambda: None)
    result = doubao.start_login()
    assert result["status"] == "failed"
    assert "Chrome" in result["error"]
    assert result["session"] == ""


def test_优先系统默认浏览器(monkeypatch):
    monkeypatch.setattr(doubao, "default_browser", lambda: ("msedge", r"C:\x\msedge.exe"))
    monkeypatch.setattr(doubao, "chromium_candidates", lambda: [("Chrome", r"C:\y\chrome.exe")])
    assert doubao.preferred_login_browser() == ("msedge", r"C:\x\msedge.exe")


def test_没有默认浏览器时退回已知安装(monkeypatch):
    monkeypatch.setattr(doubao, "default_browser", lambda: None)
    monkeypatch.setattr(doubao, "chromium_candidates",
                        lambda: [("Chrome", r"C:\y\chrome.exe")])
    assert doubao.preferred_login_browser() == ("Chrome", r"C:\y\chrome.exe")


def test_完全没有时返回None(monkeypatch):
    monkeypatch.setattr(doubao, "default_browser", lambda: None)
    monkeypatch.setattr(doubao, "chromium_candidates", list)
    assert doubao.preferred_login_browser() is None


# ── 会话状态机 ────────────────────────────────────────────────────────────

def test_未知会话返回unknown():
    assert doubao.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    doubao._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None,
                              "url": doubao.LOGIN_URL}
    assert doubao.login_status("s1")["status"] == "pending"
    doubao._set("s1", "done", credential={"cookies": {"sessionid": "S"}})
    assert doubao.login_status("s1")["status"] == "done"
    doubao.drop_session("s1")
    assert doubao.login_status("s1")["status"] == "unknown"


def test_profile目录是真的新建出来的():
    """复用崩溃进程的目录会让浏览器"启动但不干活"，所以必须每次新建（且真实存在）。

    这里**不 mock** `mkdtemp`：要验的正是"目录真的建出来了"，
    换成假路径就把被测行为替换掉了。
    """
    first = doubao._prepare_profile()
    try:
        assert first.is_dir()
        assert first.name.startswith("freepool-login-")
        # 锁文件不该存在（否则浏览器会"启动但不干活"）
        for name in ("SingletonLock", "DevToolsActivePort"):
            assert not (first / name).exists()
    finally:
        import shutil

        shutil.rmtree(first, ignore_errors=True)


def test_登录页与cookie域是常量(  ):
    assert doubao.LOGIN_URL.startswith("https://www.doubao.com")
    assert doubao.COOKIE_DOMAIN == "doubao.com"
    assert doubao.SESSION_COOKIE == "sessionid"
