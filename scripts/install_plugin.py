"""插件安装/卸载 CLI（v0.3 插件化 M0）：把示例或第三方插件包装进 `DATA_DIR/plugins/`。

用法：
    python scripts/install_plugin.py list                       # 列出已装外部插件与四态
    python scripts/install_plugin.py install <包目录> [--force]  # 校验后复制（坏包不落地）
    python scripts/install_plugin.py remove <插件 id>            # 删目录并清禁用记录

设计口径：
- **先校验后复制**：manifest 不合法直接拒绝，不往 `DATA_DIR` 留半成品目录。
- **不执行插件代码**：只读 `plugin.json`，绝不 import 包里任何模块（M0 边界，与装载器一致）。
- **安装不登记运行时**：装完要让后端重扫（`POST /api/plugins/reload` 或重启）才可见——
  这是刻意的，避免 CLI 与运行中的进程各自维护一份视图。
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import plugin_runtime  # noqa: E402


def _target_dir(plugin_id: str) -> Path:
    return plugin_runtime.plugins_dir() / plugin_id


def _announce_data_dir() -> None:
    """报名实际使用的数据目录（`LAF_DATA_DIR` 或 `backend/data`）。

    2026-11-29 踩过：从源码目录直接跑 CLI 时装进了 `backend/data`，而**运行中的后端**
    （安装版/便携版）用的是 `LAF_DATA_DIR` 指的 userdata ⇒ 界面里怎么重扫都看不到。
    装错地方不能靠猜，所以每次动作都把它印出来。
    """
    print(f"数据目录：{plugin_runtime.plugins_dir()}")


def cmd_list() -> int:
    directory = plugin_runtime.plugins_dir()
    # CLI 先自己装载一次再比对：装载是确定性的（只依赖磁盘 + 禁用清单），
    # 所以在 run 中的进程与这里看到的状态一致。**不能**用「本进程没装载过」冒充
    # 「后端需重扫」——那是两回事，会把用户的排查方向带偏（2026-11-29 踩过）。
    plugin_runtime.load_all()
    loaded = {row["id"]: row for row in plugin_runtime.list_plugins()}
    _announce_data_dir()
    if not directory.is_dir():
        print(f"还没有安装任何外部插件（目录：{directory}）")
        return 0
    found = False
    for child in sorted(directory.iterdir()):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        manifest_file = child / "plugin.json"
        if not manifest_file.is_file():
            continue
        found = True
        row = loaded.get(child.name.lower())
        # 目录名按约定等于 manifest.id；对不上时装载器登记的是 manifest.id，这里如实说明。
        state = row["state"] if row else "manifest id 与目录名不一致（装载器按 manifest.id 登记）"
        reason = f"｜{row['reason']}" if row and row["reason"] else ""
        print(f"{child.name}  {state}{reason}")
    if not found:
        print(f"还没有安装任何外部插件（目录：{directory}）")
    return 0


def cmd_install(source_dir: Path, force: bool) -> int:
    manifest_file = source_dir / "plugin.json"
    if not manifest_file.is_file():
        print(f"包里没有 plugin.json：{source_dir}", file=sys.stderr)
        return 1
    try:
        manifest = plugin_runtime.parse_manifest_file(manifest_file)
    except (OSError, ValueError) as exc:
        print(f"plugin.json 无法解析，拒绝安装：{exc}", file=sys.stderr)
        return 1

    errors = plugin_runtime.validate_manifest(manifest)
    if errors:
        # 权限交叉校验对 user/external 是强制的：装之前就拒，而不是等装载期变 failed。
        for error in errors:
            print(f"校验失败：{error}", file=sys.stderr)
        return 1
    if manifest.source != plugin_runtime.SOURCE_USER:
        print(f"注意：plugin.json 里的 source 会被忽略，外部插件一律按 "
              f"{plugin_runtime.SOURCE_USER} 装载", file=sys.stderr)

    target = _target_dir(manifest.id)
    # 覆盖安装前把 `data/` 挪走：那是**用户数据**（号池、凭据、状态），不该被代码更新冲掉。
    # 不迁走而直接 rmtree，用户每次升级插件都会丢账号（2026-12-01 实际踩到）。
    preserved: Path | None = None
    if target.exists():
        if not force:
            print(f"已存在同名插件目录：{target}（加 --force 覆盖）", file=sys.stderr)
            return 1
        data_dir = target / "data"
        if data_dir.is_dir():
            preserved = Path(tempfile.mkdtemp(prefix="plugin-data-")) / "data"
            shutil.copytree(data_dir, preserved)
            print(f"已暂存插件数据（{len(list(preserved.rglob('*')))} 项），装完会放回")
        shutil.rmtree(target)

    _announce_data_dir()
    shutil.copytree(source_dir, target, ignore=_ignore_noise)
    if preserved is not None:
        dest = target / "data"
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(preserved, dest)
        shutil.rmtree(preserved.parent, ignore_errors=True)
        print("插件数据已恢复（号池不丢）")
    print(f"已安装 {manifest.id} v{manifest.version} → {target}")
    print("下一步：POST /api/plugins/reload（或重启后端）让它出现在设置 → 扩展 → 插件")
    return 0


def _ignore_noise(directory: str, names: list[str]) -> set[str]:
    """装插件时跳过**开发期产物**，别把它们复制进用户数据目录。

    真实踩到（2026-11-29）：`copytree` 无过滤，把插件的 `test_*.py`、`__pycache__`、
    `.pytest_cache` 一起装进了 `DATA_DIR/plugins/`。危害不只是脏：那些测试会 import
    `pytest`（运行时环境未必有），缓存里的路径还是源码树的旧路径。
    """
    skip: set[str] = set()
    for name in names:
        if name in ("__pycache__", ".pytest_cache", ".git", ".mypy_cache", ".ruff_cache"):
            skip.add(name)
        elif name.startswith("test_") and name.endswith(".py"):
            skip.add(name)
        elif name.endswith((".pyc", ".pyo")):
            skip.add(name)
    return skip


def cmd_remove(plugin_id: str) -> int:
    target = _target_dir(plugin_id)
    if not target.is_dir():
        print(f"没有这个插件目录：{target}", file=sys.stderr)
        _announce_data_dir()
        return 1
    shutil.rmtree(target)
    # 禁用清单里可能还留着它的 id；不清会变成一条永远对不上的僵尸记录。
    disabled = plugin_runtime.read_disabled()
    if plugin_id in disabled:
        disabled.discard(plugin_id)
        plugin_runtime.write_disabled(disabled)
    print(f"已移除 {plugin_id}（目录与禁用记录）")
    print("下一步：POST /api/plugins/reload（或重启后端）让视图同步")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="列出已装外部插件")
    install = sub.add_parser("install", help="安装插件包目录")
    install.add_argument("path", type=Path)
    install.add_argument("--force", action="store_true", help="覆盖同名插件")
    remove = sub.add_parser("remove", help="移除插件")
    remove.add_argument("plugin_id")
    args = parser.parse_args()

    if args.command == "list":
        return cmd_list()
    if args.command == "install":
        return cmd_install(args.path, args.force)
    return cmd_remove(args.plugin_id)


if __name__ == "__main__":
    raise SystemExit(main())