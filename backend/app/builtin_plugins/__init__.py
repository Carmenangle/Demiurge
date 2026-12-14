"""内置插件清单（v0.3 插件化 M0）：随源码发布、编译期确定的插件集合。

与 01 篇「模块尾 `register_plugin(manifest, registry)`」的差异只在这一处：这里用纯函数
`builtin_manifests()` 返回清单，登记由 `plugin_runtime.load_all()` 执行。理由是可重复
装载（测试隔离、禁停后重建视图都要能重来），且 **import 本包零副作用**——不会因为某处
顺手 import 就把插件登记进运行时。

贡献点只声明、不执行：消费属于 M2+（各域注册表接线）。
"""
from __future__ import annotations

from app import plugin_runtime
from app.builtin_plugins.demo_provider import demo_provider_manifest
from app.builtin_plugins.liquid_glass import liquid_glass_manifest


def builtin_manifests() -> list[plugin_runtime.PluginManifest]:
    """返回全部内置插件清单（每次调用重新构造，避免共享可变状态）。"""
    return [demo_provider_manifest(), liquid_glass_manifest()]