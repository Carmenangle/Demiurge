"""内置示例插件 `demo-provider`：M0 架子自检桩。

它存在的唯一目的是把「一个插件能声明哪些东西、装载器会怎么校验」变成可回归的事实：
一个 `provider_endpoint`（外部 OpenAI 兼容网关的落点）+ 一条 `ui_decl` + 一条
`data_pack`，各自都要在 `permissions` 里有对应声明，否则 `plugin_runtime` 拒载。

**它不是产品功能**：`provider_endpoint` 的消费属于 M2（核心把登记表接进 provider 配置），
在此之前这三个函数只会被 `--check` 校验「可导入可调用」，不会被业务调用。
"""
from __future__ import annotations

from typing import Any

from app import plugin_runtime


def on_load() -> None:
    """插件入口（M0 只校验可调用；无副作用是硬要求）。"""


def list_models() -> list[str]:
    """示例：返回该网关的模型 id 列表。M0 返回空表（未接线）。"""
    return []


def health() -> dict[str, Any]:
    """示例：探测网关健康度。M0 如实报告未接线，不假装可用。"""
    return {"ok": False, "reason": "M0 未接线：核心尚未消费 provider_endpoint 贡献点"}


def make_demo_renderer():
    """内置示例渲染器工厂（M4 第一段）：返回一个**不联网**的渲染器。

    只有内置插件会被 `main._install_plugin_renderers()` 真注册；外部插件同样的声明
    只会出现在 `/api/plugins/renderers` 里并标 `executable=false`。

    刻意不产出真图：返回 1×1 透明 PNG 的 data URI，证明「注册 → 可取 → 可调用」这条链通了，
    又不冒充任何真实作品（真出图是 ComfyUI / 云端 renderer 的事）。
    """
    def render(_request: Any) -> str:
        return ("data:image/png;base64,"
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")
    return render


def demo_provider_manifest() -> plugin_runtime.PluginManifest:
    kind = plugin_runtime
    return kind.PluginManifest(
        id="demo-provider",
        label="示例网关接入插件",
        version="0.1.0",
        api_version=kind.PLUGIN_API_VERSION,
        description="内置示例：验证插件装载、贡献点登记与权限交叉校验（不含任何真实网络调用）",
        permissions=(
            "needs_model:chat",
            "provider:demo-provider",
            "view:settings.plugins",
            "data:demo",
            "turn_stage:assemble",
            "media_renderer:image",
        ),
        contributions=(
            kind.parse_contribution({
                "kind": "provider_endpoint",
                "id": "demo-provider",
                "base_url": "http://127.0.0.1:9/v1",
                "auth": "user_state",
                "models_ref": "app.builtin_plugins.demo_provider:list_models",
                "health_ref": "app.builtin_plugins.demo_provider:health",
            }),
            kind.parse_contribution({"kind": "ui_decl", "surface": "settings.plugins"}),
            kind.parse_contribution({"kind": "data_pack", "pack_type": "demo"}),
            kind.parse_contribution({
                "kind": "turn_stage", "phase": "assemble",
                "stage_ref": "app.builtin_plugins.demo_provider:on_load",
            }),
            kind.parse_contribution({
                "kind": "media_renderer", "media": "image", "format": "demo-placeholder",
                "factory_ref": "app.builtin_plugins.demo_provider:make_demo_renderer",
            }),
        ),
        entry="app.builtin_plugins.demo_provider:on_load",
    )