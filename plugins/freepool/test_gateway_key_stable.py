"""验证网关 key 稳定：重启不掉、缺了就补并落盘。

## 背景（2026-12-05 用户反复遇到 401）

> Error code: 401 - {'error': {'message': '网关 key 无效', ...}}

排查发现本机历史里出现过 **54 个不同的 `gw_key`** —— 说明它在被反复重新生成。
根因在 `Store._load()`：

- `state.json` 读不了时：生成新 key 但**不写盘** ⇒ 每次重启都变；
- `state.json` 里没有 `gw_key` 字段时：同样生成新 key 但**不写盘**。

而用户模型卡上存的是**上一个** key，于是插件一重启就 401。

## 这批测试钉住

1. 已有 key ⇒ **永远沿用**（重启不变）；
2. 缺 key ⇒ 补生成**并立刻落盘**（下次还是同一个）；
3. 连开两次 Store，key 必须一样（这就是"重启不掉"）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402


def _write_state(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_已有key永远沿用(tmp_path):
    """重启两次必须是同一把 key —— 否则用户卡上的就失效了。"""
    target = tmp_path / "state.json"
    _write_state(target, {"gw_key": "K" * 48, "accounts": []})

    first = serve.Store(target)
    second = serve.Store(target)
    assert first.gw_key == "K" * 48
    assert second.gw_key == "K" * 48
    assert first.gw_key == second.gw_key


def test_缺key时补生成并落盘(tmp_path):
    """🔴 根因之一：早先补生成后不写盘，下次启动又是新的。"""
    target = tmp_path / "state.json"
    _write_state(target, {"accounts": []})   # 有文件但没 gw_key

    first = serve.Store(target)
    key = first.gw_key
    assert key, "没生成 key"

    # 关键断言：**磁盘上**必须已经有这把 key。
    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk.get("gw_key") == key, (
        "补生成的 key 没写回磁盘，下次启动会变成新的（用户就会 401）"
    )

    second = serve.Store(target)
    assert second.gw_key == key, "重启后 key 变了"


def test_state文件损坏时新key也要落盘(tmp_path):
    """state.json 读不了时也不能让 key 每次重启都变。"""
    target = tmp_path / "state.json"
    target.write_text("{ 这不是 JSON", encoding="utf-8")

    first = serve.Store(target)
    key = first.gw_key
    assert key

    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk.get("gw_key") == key, (
        "损坏恢复时生成的新 key 没写盘，下次启动又会变"
    )


def test_首次创建时key落盘(tmp_path):
    """文件不存在 ⇒ 生成 key 并立即建文件。"""
    target = tmp_path / "state.json"
    store = serve.Store(target)
    assert target.is_file(), "首次启动没建 state.json"
    assert json.loads(target.read_text(encoding="utf-8"))["gw_key"] == store.gw_key


def test_key长度稳定48位(tmp_path):
    """token_hex(24) = 48 个十六进制字符；前端按这个长度存，别中途改长度。"""
    target = tmp_path / "state.json"
    _write_state(target, {"accounts": []})
    store = serve.Store(target)
    assert len(store.gw_key) == 48
    assert all(c in "0123456789abcdef" for c in store.gw_key)


if __name__ == "__main__":
    import tempfile

    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            with tempfile.TemporaryDirectory(dir=__import__("os").environ.get("TEMP")) as td:
                try:
                    fn(Path(td))
                    print(f"PASS {name}")
                except AssertionError as exc:
                    failures += 1
                    print(f"FAIL {name}: {exc}")
    print()
    print("全部通过" if not failures else f"{failures} 条失败")
