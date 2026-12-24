"""源码与**部署副本**一致性守卫（2026-12-04 教训固化）。

## 为什么要有这条测试

用户连续三轮报「改了没生效」。根因不是任何一处代码缺陷，而是：

| 目录 | 谁在用 |
|---|---|
| `plugins/freepool/` | 我改的是这里（源码、pytest 也跑这里） |
| `backend/data/plugins/freepool/` | **插件进程真正加载的**（`plugin_gateway_host` 从 `DATA_DIR/plugins/<id>/` 拉起） |

两边互不相通。我在源码侧改完、测完，全绿，但用户界面从头到尾没变过 ——
所以他看到的还是「续期」「当前版本尚未实现」这些早已删除的旧字符串。

## 这条测试怎么防

对比两边**代码文件**的哈希。不一致就失败，并直接给出同步命令。
🔴 只比代码（`*.py` / `*.json`），**不比 `data/`**：
那是用户数据（号池凭据），两侧本来就该独立演进，
而且部署侧的 `data/` 是运行时写的，比源码新是正常的。

## 什么时候它会失败

- 改了源码忘了部署 → 正常报错，照提示跑 `install_plugin.py install --force`；
- 环境里还没装过这个插件（部署目录不存在）→ **跳过**，不算失败。
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE = REPO_ROOT / "plugins" / "freepool"
DEPLOYED = REPO_ROOT / "backend" / "data" / "plugins" / "freepool"

#: 参与比对的代码文件后缀。`data/`、`__pycache__`、测试文件都不参与。
CODE_SUFFIXES = (".py", ".json", ".wasm", ".md")


def _code_files(root: Path) -> dict[str, str]:
    """`相对路径 → sha256`。跳过用户数据与缓存。"""
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        parts = set(rel.parts)
        if "data" in parts or "__pycache__" in parts:
            continue
        if path.suffix.lower() not in CODE_SUFFIXES:
            continue
        # 测试文件不进部署副本（install_plugin 的 `_ignore_noise` 会跳过）。
        if rel.name.startswith("test_") or rel.name == "conftest.py":
            continue
        out[rel.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


@pytest.mark.parametrize("name", ["serve.py", "quota.py", "checkin.py",
                                  "credential_health.py", "pool.py",
                                  "gateway.py", "buddy_sender.py", "adapters/__init__.py", "plugin.json"])
def test_关键模块源码与部署副本一致(name: str) -> None:
    """🔴 用户界面加载的是部署副本，不是源码目录。

    这几个文件是本轮所有修复的落点，必须逐一确认同步。
    """
    if not DEPLOYED.is_dir():
        pytest.skip("本机没有部署副本（插件未安装），跳过源码/部署一致性检查")
    src = SOURCE / name
    dst = DEPLOYED / name
    assert src.is_file(), f"源码缺 {name}"
    assert dst.is_file(), (
        f"部署副本缺 {name} —— 插件没装好？"
        f"跑 `python scripts/install_plugin.py install plugins/freepool --force`"
    )
    src_hash = hashlib.sha256(src.read_bytes()).hexdigest()
    dst_hash = hashlib.sha256(dst.read_bytes()).hexdigest()
    assert src_hash == dst_hash, (
        f"{name} 源码与部署副本不一致 —— 用户界面跑的是旧的！\n"
        f"  源码：{src}\n  部署：{dst}\n"
        f"  同步：python scripts/install_plugin.py install plugins/freepool --force"
    )


def test_部署副本里没有已删除的旧文案() -> None:
    """「当前版本未实现」这类字串用户报过两次，不该再出现在部署副本里。

    只查**会被执行的字符串**（`return` / `message`），不查注释 ——
    注释里保留历史说明是有价值的（"早先这里是写死的失败"）。
    """
    if not DEPLOYED.is_dir():
        pytest.skip("本机没有部署副本（插件未安装），跳过")
    banned = ("当前版本未实现", "当前版本尚未实现")
    offenders: list[str] = []
    for path in DEPLOYED.rglob("*.py"):
        if "__pycache__" in path.parts or "data" in path.parts:
            continue
        for lineno, line in enumerate(
                path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if not any(word in line for word in banned):
                continue
            # 只在"真的会被返回"的行上报错。
            if "return" in line or "message" in line or "reason" in line:
                offenders.append(f"{path.relative_to(DEPLOYED)}:{lineno}: {stripped[:90]}")
    assert not offenders, "部署副本仍在返回旧文案：\n" + "\n".join(offenders)


def test_部署副本能正常加载并产出面板数据() -> None:
    """代码一致之外，还要确认它**能跑**（语法/导入没坏）。"""
    if not DEPLOYED.is_dir():
        pytest.skip("本机没有部署副本（插件未安装），跳过")
    result = subprocess.run(
        [str(Path(__import__("sys").executable)),
         "-c",
         "import serve, quota, pool; print('ok')"],
        cwd=str(DEPLOYED), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60,
    )
    assert result.returncode == 0, (
        f"部署副本无法导入：\n{result.stderr[-800:]}"
    )
