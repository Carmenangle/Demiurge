"""插件网关自动拉起（2026-12-01 用户要求「号池自动出现在对话模型里」）。

## 为什么这条要单独测

自动同步的第一环是**网关得在线**。如果核心不自动拉起，
前端探测必然失败 → 用户还是得手动点「启动网关」→ "自动"名不副实。

## 边界

- 只拉起**声明了 `command`** 的网关（外部静态网关没有进程可起）；
- 已在跑的不重复起；
- 单个失败不影响其它，也不挡核心启动。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import main as app_main  # noqa: E402
from app import plugin_gateway_host, plugin_runtime  # noqa: E402


def test_只拉起声明了command的网关(monkeypatch):
    """没有 `command` 的网关（纯外部地址）不该被"拉起"。"""
    called: list[str] = []

    monkeypatch.setattr(plugin_runtime, "plugin_providers", lambda: [
        {"id": "with-cmd", "command": "serve.py"},
        {"id": "no-cmd", "command": ""},
        {"id": "blank-cmd", "command": "   "},
    ])
    monkeypatch.setattr(plugin_gateway_host, "ensure_running",
                        lambda pid: called.append(pid) or {"ok": True})

    app_main._autostart_plugin_gateways()
    assert called == ["with-cmd"]


def test_单个失败不影响其它(monkeypatch):
    called: list[str] = []

    def fake_ensure(pid: str) -> dict:
        called.append(pid)
        if pid == "bad":
            raise RuntimeError("起不来")
        return {"ok": True}

    monkeypatch.setattr(plugin_runtime, "plugin_providers", lambda: [
        {"id": "bad", "command": "x.py"},
        {"id": "good", "command": "y.py"},
    ])
    monkeypatch.setattr(plugin_gateway_host, "ensure_running", fake_ensure)

    # 不抛异常，且后面的仍然被尝试。
    app_main._autostart_plugin_gateways()
    assert called == ["bad", "good"]


def test_返回失败也不抛(monkeypatch):
    monkeypatch.setattr(plugin_runtime, "plugin_providers", lambda: [
        {"id": "x", "command": "x.py"},
    ])
    monkeypatch.setattr(plugin_gateway_host, "ensure_running",
                        lambda pid: {"ok": False, "reason": "端口被占"})
    app_main._autostart_plugin_gateways()  # 不抛即可


def test_没有网关时安静返回(monkeypatch):
    monkeypatch.setattr(plugin_runtime, "plugin_providers", lambda: [])
    app_main._autostart_plugin_gateways()
