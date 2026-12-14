"""内置插件 `liquid-glass`：深空液态玻璃主题（2026-12-01 用户定案）。

## 定位

用户原话：

> 原本设置主题只有五个，没有深空液态玻璃，也没有拉绳小挂件，
> 打开了插件才能看到深空液态玻璃的主题选项和对应的拉绳，还有其绑定的壁纸功能

所以它是一个**功能插件**，不是主题本身的特例：

| 状态 | 主题列表 | 拉绳挂件 | 壁纸库 |
|---|---|---|---|
| 启用 | 6 个（含深空液态玻璃） | 显示 | 可用 |
| 禁用 | 5 个 | 不渲染 | 入口不出现 |

## 为什么做成插件而不是硬编码开关

液态玻璃带一整套东西（主题、拉绳 dock、壁纸库、场景预设），
即使不用也占着每台机器的一份。做成插件后：

- 不用的人可以卸干净（不再渲染那 1130 行 dock）；
- 用它的人获得一个可开关的显式入口；
- 前端只需读插件状态即可决定「主题在不在」，不必再造一个
  `settings.liquidGlassEnabled` 之类的影子开关（两份真源必然漂移）。

## 贡献点

只声明 `view` —— 它提供的是**界面**，不提供模型/数据/渲染器。
不需要 `needs_model`，因为它不碰模型档位。
"""
from __future__ import annotations

from app import plugin_runtime

#: 插件 id。前端 `lib/themePlugins.ts` 用它判断主题可用性，两处必须一致。
PLUGIN_ID = "liquid-glass"


def liquid_glass_manifest() -> plugin_runtime.PluginManifest:
    """深空液态玻璃主题插件的清单。"""
    kind = plugin_runtime
    return kind.PluginManifest(
        id=PLUGIN_ID,
        label="深空液态玻璃",
        version="1.0.0",
        api_version=kind.PLUGIN_API_VERSION,
        description=(
            "液态玻璃主题：深空背景 + 拉绳小挂件 + 绑定壁纸库与场景预设。"
            "禁用后主题列表回到原生五个。"
        ),
        permissions=(
            # 它要往「设置 · 主题」里加一个选项，所以需要这条视图权限。
            "view:settings.appearance",
        ),
        contributions=(
            kind.parse_contribution({
                "kind": "ui_decl",
                "surface": "settings.appearance",
                # 主题标记由前端读插件状态决定，这里只声明"我提供外观界面"。
                "theme": "liquid-glass",
            }),
        ),
    )


__all__ = ["PLUGIN_ID", "liquid_glass_manifest"]
