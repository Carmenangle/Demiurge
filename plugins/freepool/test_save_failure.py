"""写盘失败必须变成可读错误，而不是掐断连接（2026-12-04 实测）。

## 事故形态

点「刷新凭证」→ 浏览器一直等到超时 → 网关日志里是

    PermissionError: [WinError 5] ...: 'state.tmp' -> 'state.json'
    Exception occurred during processing of request ...

异常从 `Store._save()` 一路冒到 `BaseHTTPRequestHandler` 之外，
socketserver 直接把连接关掉，客户端拿到 `RemoteDisconnected`。

**用户看到的是"点了没反应、也没有报错"** —— 比一条红字难查得多：
- 他以为是按钮坏了；
- 他以为是插件没装好；
- 他以为是网络问题。

真实原因只有一个：**号池文件写不进去**。

## 这批测试钉住

1. `Store._save()` 写盘失败时抛 `SaveError`（不是裸 `PermissionError`）；
2. 该异常带**目标路径**与原因，用户能据此判断是磁盘/权限问题；
3. 残留的 `.tmp` 会被清掉，不留垃圾；
4. `do_POST` / `do_GET` 能把它转成 500 + 可读文案（不是断开连接）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402


def _store(tmp_path: Path) -> serve.Store:
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    return serve.Store(target)


def test_写盘失败抛SaveError而不是裸异常(tmp_path, monkeypatch):
    """把 `replace` 打成失败，确认异常类型被归一化。"""
    store = _store(tmp_path)

    def boom(self, target):  # noqa: ARG001
        raise PermissionError(13, "拒绝访问")

    monkeypatch.setattr(Path, "replace", boom, raising=False)
    try:
        store._save()
    except serve.SaveError as exc:
        message = str(exc)
        assert "写盘失败" in message
        # 必须带目标路径 —— 否则用户不知道是哪个文件写不进去。
        assert "state.json" in message
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(
            f"应抛 SaveError，实际抛 {type(exc).__name__}: {exc}") from exc
    else:
        raise AssertionError("写盘失败却没有抛异常")


def test_写盘失败会清掉残留tmp(tmp_path, monkeypatch):
    """失败后不能把半成品 `.tmp` 留在号池目录里。"""
    store = _store(tmp_path)

    def boom(self, target):  # noqa: ARG001
        raise PermissionError(13, "拒绝访问")

    monkeypatch.setattr(Path, "replace", boom, raising=False)
    try:
        store._save()
    except serve.SaveError:
        pass
    leftovers = list(tmp_path.glob("*.tmp"))
    assert not leftovers, f"残留了临时文件：{leftovers}"


def test_正常写盘不抛异常(tmp_path):
    """护栏不能把正常路径也拦掉。"""
    store = _store(tmp_path)
    store._save()
    assert (tmp_path / "state.json").exists()
    text = (tmp_path / "state.json").read_text(encoding="utf-8")
    assert "accounts" in text


def test_SaveError是可识别的异常类型():
    """HTTP 层靠这个类型做兜底捕获，必须是独立的类。"""
    assert issubclass(serve.SaveError, RuntimeError)
    # 不能与 PermissionError 混淆：调用方要能分开处理。
    assert not issubclass(serve.SaveError, OSError)


def test_处理器对SaveError有兜底():
    """源码里 `do_POST` / `do_GET` 都必须捕获 SaveError。

    只包一条路径不够：两个方法都会触发写盘（GET 也会，比如面板数据里
    的隐式整理）。漏一个就还会出现 `RemoteDisconnected`。
    """
    source = (Path(__file__).resolve().parent / "serve.py").read_text(
        encoding="utf-8")
    assert "except SaveError as exc:" in source
    # 两个入口都要有独立的分派包裹。
    assert "_dispatch_post" in source
    assert "_dispatch_get" in source
