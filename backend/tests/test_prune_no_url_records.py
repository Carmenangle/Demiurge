"""「无图记录」清理（2026-11-29）。

用户实锤：资产库里**作品甲 / SAVE04** 满屏破图，点「清理裂图」却报「没有发现裂图记录」。
真因不是文件丢失，而是 956 条记录的 `image_url` **是空字符串**——出图失败/中断但记录
已经写进库，文件从未存在过。这类记录此前会走到：

    local_path_of("") -> None
    -> _remote_view_target("") -> None
    -> _probe_external_image("") -> "unreachable"（非 http(s)）
    -> 「判不了⇒保留」

于是**永久裂图、且清理永远报 0 条**。本组用例锁死「维护→清理裂图」必须能清掉它们，
同时锁住既有安全语义不被破坏（在线文件/离线盘/外链照旧保留）。
"""
from __future__ import annotations

import pytest

from app.services import rag_backend, rag_store


class _FakeStore:
    def __init__(self, deleted: list[str]) -> None:
        self._deleted = deleted

    def delete(self, ids):
        self._deleted.extend(ids)


@pytest.fixture()
def wire(monkeypatch):
    """把 _store / _asset_db_delete / 探活都换成可观测桩，返回 (rows, deleted, probe_calls)。"""
    state = {"rows": [], "deleted": [], "probe": []}

    def fake_probe(url, timeout=8):
        state["probe"].append(url)
        return "unreachable"

    monkeypatch.setattr(rag_store, "_store", lambda *_a: _FakeStore(state["deleted"]))
    monkeypatch.setattr(rag_store, "_dump", lambda *_a, **_k: state["rows"])
    monkeypatch.setattr(rag_store, "_asset_db_delete", lambda ids: None)
    monkeypatch.setattr(rag_store, "_probe_external_image", fake_probe)
    return state


def test_空image_url的无图记录会被清理(wire):
    """核心回归：image_url 为空串 ⇒ 清掉（这是「清理裂图没反应」的真根因）。"""
    wire["rows"] = [
        {"id": "no-url-1", "kind": "generation", "image_url": ""},
        {"id": "no-url-2", "kind": "generation", "image_url": "   "},   # 纯空白同样算无图
    ]

    assert rag_store.prune_missing_generations("repo", rag_backend.EmbedConfig()) == 2
    assert sorted(wire["deleted"]) == ["no-url-1", "no-url-2"]


def test_无图记录不会去探活空地址(wire):
    """空地址不指向任何位置 ⇒ 不该走外部探活（避免把空串当 URL 去发请求）。"""
    wire["rows"] = [{"id": "no-url", "kind": "generation", "image_url": ""}]

    rag_store.prune_missing_generations("repo", rag_backend.EmbedConfig())
    assert wire["probe"] == []


def test_无图清理不影响在线文件与离线盘(wire, tmp_path):
    """零回归锁：空地址可清，但「文件还在」「整棵树离线」「外部链接」都照旧保留。"""
    alive = tmp_path / "作品" / "pictures" / "a.png"
    alive.parent.mkdir(parents=True)
    alive.write_bytes(b"png")

    offline = tmp_path / "离线盘" / "作品" / "pictures" / "b.png"   # 父目录不存在
    gone = tmp_path / "作品" / "pictures" / "c.png"                 # 父目录在、文件不在

    def lv(p):
        from app.services import view_urls
        return view_urls.local_view(str(p))

    wire["rows"] = [
        {"id": "no-url", "kind": "generation", "image_url": ""},
        {"id": "alive", "kind": "generation", "image_url": lv(alive)},
        {"id": "offline", "kind": "generation", "image_url": lv(offline)},
        {"id": "gone", "kind": "generation", "image_url": lv(gone)},
        {"id": "remote", "kind": "generation", "image_url": "https://example.com/x.png"},
    ]

    removed = rag_store.prune_missing_generations("repo", rag_backend.EmbedConfig())
    # 只该删：无图 + 真缺失；alive/offline/remote 一个都不许动
    assert removed == 2
    assert sorted(wire["deleted"]) == ["gone", "no-url"]


def test_文档类无图条目不受影响(wire):
    """kind != generation 的条目（系统指令等）即便没有 image_url 也不得被清理。"""
    wire["rows"] = [
        {"id": "sys-doc", "kind": "document", "image_url": ""},
        {"id": "no-url-gen", "kind": "generation", "image_url": ""},
    ]

    assert rag_store.prune_missing_generations("repo", rag_backend.EmbedConfig()) == 1
    assert wire["deleted"] == ["no-url-gen"]
