"""从插件运行时导出内置插件 manifest（对标 scripts/generate_capability_manifest.py）。

用法：
    python scripts/generate_plugin_manifest.py          # 重新生成 manifest JSON
    python scripts/generate_plugin_manifest.py --check  # 校验 manifest 与内置清单一致

manifest 生成物（backend/app/generated/plugin_manifest.json）随源码发布，必须提交；
终端 Runtime 不运行生成器。--check 进门禁，防清单与内置插件漂移。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import plugin_runtime  # noqa: E402

MANIFEST_OUT = ROOT / "backend" / "app" / "generated" / "plugin_manifest.json"


def render() -> str:
    plugin_runtime.load_builtins()
    return json.dumps(plugin_runtime.build_manifest(), ensure_ascii=False, indent=2) + "\n"


def check() -> int:
    errors = plugin_runtime.validate_handlers()
    if errors:
        for error in errors:
            print(f"贡献点引用校验失败：{error}", file=sys.stderr)
        return 1
    if not MANIFEST_OUT.is_file():
        print(f"manifest 不存在：{MANIFEST_OUT}，请先运行本脚本重新生成", file=sys.stderr)
        return 1
    expected = render()
    if MANIFEST_OUT.read_text(encoding="utf-8") != expected:
        print("manifest 与内置插件清单不一致，请运行本脚本重新生成并提交", file=sys.stderr)
        return 1
    print(f"plugin manifest OK：{len(plugin_runtime.build_manifest()['plugins'])} 个内置插件")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="校验 manifest 与内置清单一致")
    args = parser.parse_args()
    if args.check:
        return check()
    errors = plugin_runtime.validate_handlers()
    if errors:
        for error in errors:
            print(f"贡献点引用校验失败：{error}", file=sys.stderr)
        return 1
    MANIFEST_OUT.write_text(render(), encoding="utf-8")
    print(f"已生成 {MANIFEST_OUT}（{len(plugin_runtime.build_manifest()['plugins'])} 个内置插件）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())