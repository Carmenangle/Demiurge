"""xdpool 删除传播 + 双数据源（2026-12-01 用户两项要求）。

## 要求一：删除也能同步

> 希望删除也能同步

早先 `merge_rows` 是**纯并集**，本端删掉的号会被对端那份带回来。

修法：**删除墓碑**（`{xdpool_id: 删除时刻 ms}`）。但只在三个条件同时成立
时才真删：

1. 该 id 在墓碑里；
2. 它是从对端同步来的（有 `xdpool_id`）；
3. 对端在删除之后**没有再更新过**（`savedAtMs` 不比墓碑新）。

🔴 第 3 条是关键：删除是「我这一刻不要了」，不是「永远别再出现」。
用户在对端重新登录后，那份应该保留 —— 用时间戳让后到的意图获胜。

## 要求二：CodeArts 在哪

用户问「我没看到 CodeArts 的账号，不是 xdpool 同步了吗」。

查下来 xdpool 有**两份**存储：

| 文件 | 实测 | 内容 |
|---|---|---|
| `.xdpool/accounts.json` | 4 条 | 旧产物，只有 workbuddy/buddy |
| `channel-pack/state.json` | **13 条** | 真身，含 codearts 2 个 |

我们只读了第一份 —— 这就是"看不到 CodeArts"的全部原因。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import xdpool_sync  # noqa: E402


# ── 删除墓碑 ──────────────────────────────────────────────────────────────

def _row(row_id: str, saved_at: int) -> dict:
    return {"id": row_id, "label": row_id, "savedAtMs": saved_at}


def test_墓碑会从合并结果里删掉():
    """🔴 用户要求的直接修复点：本端删了，对端那份也要消失。"""
    merged = xdpool_sync.merge_rows(
        [], [_row("a", 1000), _row("b", 1000)],
        tombstones={"a": 2000},
    )
    ids = [row["id"] for row in merged]
    assert ids == ["b"]


def test_没有墓碑时行为不变():
    """不能因为加了墓碑就把原有的并集语义搞坏。"""
    merged = xdpool_sync.merge_rows([_row("a", 1000)], [_row("a", 500), _row("b", 500)])
    assert {row["id"] for row in merged} == {"a", "b"}


def test_对端在删除后更新过则保留():
    """🔴 关键：删除是"这一刻不要了"，不是"永远别再出现"。

    对端 `savedAtMs` 比墓碑新 → 用户在那边重新登录了 → 保留。
    """
    merged = xdpool_sync.merge_rows(
        [], [_row("a", 3000)],       # 对端 3000，比墓碑新
        tombstones={"a": 2000},
    )
    assert [row["id"] for row in merged] == ["a"]


def test_墓碑比对端旧则删():
    merged = xdpool_sync.merge_rows(
        [], [_row("a", 1000)],       # 对端 1000，比墓碑旧
        tombstones={"a": 2000},
    )
    assert merged == []


def test_墓碑不存在于对端时无副作用():
    merged = xdpool_sync.merge_rows([], [_row("b", 100)], tombstones={"zzz": 999})
    assert [row["id"] for row in merged] == ["b"]


def test_墓碑为空字典等价于不用():
    merged = xdpool_sync.merge_rows([], [_row("a", 1)], tombstones={})
    assert [row["id"] for row in merged] == ["a"]


# ── 双数据源 ──────────────────────────────────────────────────────────────

def test_能读channel_pack(monkeypatch, tmp_path):
    """主存储用 `provider` 字段而不是 `domain`。"""
    pack = tmp_path / "channel-pack"
    pack.mkdir()
    (pack / "state.json").write_text(json.dumps({
        "accounts": [
            {"id": "codearts-1", "provider": "codearts",
             "nickname": "153****0952", "expiresAt": 1796214485000,
             "enabled": True, "refreshable": True},
            {"id": "trae-1", "provider": "trae", "nickname": "x"},
        ]
    }), encoding="utf-8")
    monkeypatch.setattr(xdpool_sync, "dsh_home", lambda: tmp_path)

    result = xdpool_sync.read_channel_pack()
    assert result["_exists"] is True
    assert len(result["accounts"]) == 2
    assert result["accounts"][0]["provider"] == "codearts"


def test_channel_pack缺失时不炸(monkeypatch, tmp_path):
    monkeypatch.setattr(xdpool_sync, "dsh_home", lambda: tmp_path)
    result = xdpool_sync.read_channel_pack()
    assert result["_exists"] is False
    assert result["accounts"] == []


def test_摘要同时报两个源(monkeypatch, tmp_path):
    """🔴 用户疑问的修复点：两份存储都要报，差异才看得见。"""
    xd = tmp_path / ".xdpool"
    xd.mkdir()
    (xd / "accounts.json").write_text(json.dumps({
        "version": 1,
        "accounts": [{"id": "w1", "label": "a#1", "savedAtMs": 1,
                      "credential": {"accessToken": "t", "domain": "www.workbuddy.ai"}}],
    }), encoding="utf-8")
    pack = tmp_path / "channel-pack"
    pack.mkdir()
    (pack / "state.json").write_text(json.dumps({
        "accounts": [
            {"id": "c1", "provider": "codearts"},
            {"id": "c2", "provider": "codearts"},
            {"id": "t1", "provider": "trae"},
        ]
    }), encoding="utf-8")
    monkeypatch.setattr(xdpool_sync, "dsh_home", lambda: tmp_path)

    summary = xdpool_sync.sync_summary()
    assert summary["count"] == 1          # 旧文件
    assert summary["pack_count"] == 3     # 主存储
    assert summary["pack_channels"] == {"codearts": 2, "trae": 1}


def test_不泄漏凭据(monkeypatch, tmp_path):
    """摘要只给计数与标签，绝不含 token。"""
    xd = tmp_path / ".xdpool"
    xd.mkdir()
    (xd / "accounts.json").write_text(json.dumps({
        "version": 1,
        "accounts": [{"id": "w1", "label": "a#1", "savedAtMs": 1,
                      "credential": {"accessToken": "SECRET-TOKEN",
                                     "domain": "www.workbuddy.ai"}}],
    }), encoding="utf-8")
    monkeypatch.setattr(xdpool_sync, "dsh_home", lambda: tmp_path)

    text = json.dumps(xdpool_sync.sync_summary(), ensure_ascii=False)
    assert "SECRET-TOKEN" not in text
