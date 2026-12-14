"""内置插件 `liquid-glass`（2026-12-01 用户定案）。

## 用户原话

> 原本设置主题只有五个，没有深空液态玻璃，也没有拉绳小挂件，
> 打开了插件才能看到深空液态玻璃的主题选项和对应的拉绳，还有其绑定的壁纸功能

所以它必须是一个**真实的内置插件**（能被禁用、禁用后消失），
而不是藏在主题常量里的第 6 项。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.builtin_plugins import builtin_manifests  # noqa: E402
from app.builtin_plugins.liquid_glass import PLUGIN_ID, liquid_glass_manifest  # noqa: E402


def test_插件id与前端一致():
    """前端 `lib/themePlugins.ts` 的 `LIQUID_GLASS_PLUGIN_ID` 必须是这个值，
    否则禁用插件后主题还在。"""
    assert PLUGIN_ID == "liquid-glass"


def test_清单可构造():
    manifest = liquid_glass_manifest()
    assert manifest.id == PLUGIN_ID
    assert manifest.label == "深空液态玻璃"
    assert manifest.version


def test_贡献一个外观界面():
    """它提供的是界面，不提供模型/数据/渲染器。"""
    manifest = liquid_glass_manifest()
    kinds = [getattr(c, "kind", "") for c in manifest.contributions]
    assert "ui_decl" in kinds
    # 不该声明它用不到的东西。
    assert "provider_endpoint" not in kinds
    assert "media_renderer" not in kinds


def test_权限声明外观视图():
    manifest = liquid_glass_manifest()
    assert "view:settings.appearance" in manifest.permissions


def test_出现在内置清单里():
    """没登记就等于没装上 —— 面板里看不到、也禁不了。"""
    ids = [m.id for m in builtin_manifests()]
    assert PLUGIN_ID in ids
    assert "demo-provider" in ids


def test_每次构造是新对象():
    """内置清单每次重建，避免共享可变状态（与 demo-provider 同约定）。"""
    first, second = liquid_glass_manifest(), liquid_glass_manifest()
    assert first is not second
    assert first.id == second.id
