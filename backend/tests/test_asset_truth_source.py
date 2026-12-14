"""资产真源下沉（2026-11-17）：打标链与向量库解耦 + 标签版本真源 SQLite + 索引自愈。

钉死 2026-11-17 用户实锤的失败形状：导入图（向量由后台补、可能没补上）明明在
列表里，点反推却报「资产不存在」。根因是读取域分叉——列表读 SQLite 主表，打标链
读 Chroma 向量库；旧版待补索引放在内存队列里，重启就蒸发（真机 961 张永久无向量）。

本文件锁四条合同：
1. **向量库不可用（没索引/嵌入掉线/Chroma 损坏）⇒ wd14·pixai·GBC·TIPO·描述全部照跑**，
   且全程不许全量 dump 向量库（`list_generations*` 一进来就炸）；
2. 标签版本的真源在主表 `asset_tag_state`，向量库只是投影——投影失败不丢版本；
3. 存量迁移（Chroma metadata → 主表）幂等、不覆盖主表已有版本；
4. 语义索引自愈：待补状态在 `assets.indexed_at`，块级失败隔离、重启续跑、对账不重嵌。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image

from app.services import (asset_index_queue, asset_library, asset_store, gbc_store,
                          gbc_tagger, jobs, rag_store, tagger_registry,
                          tipo_captioner, wd14_tagger)
from app.services.rag_backend import EmbedConfig

_CFG = EmbedConfig()


def _mark_indexed(ids: list[str]) -> None:
    """测试便捷口：按行当前 revised_at 条件盖「已索引」（模拟 worker 嵌入成功完成）。

    mark_indexed 2026-11-18 起带戳条件写（防在途嵌入盖掉覆盖导入/改描述的待补标记），
    直调需自带取货时戳；用例里「把这行当作已补好」一律走这里。
    """
    asset_store.mark_indexed(
        [(i, int((asset_store.get_row(i) or {}).get("revised_at") or 0)) for i in ids])


# ===== 桩与夹具 =====

def _vec_down(monkeypatch, *, lists_boom: bool = True) -> None:
    """让整个向量库「不可用」：读单条抛 RuntimeError，全量 dump 抛 AssertionError。

    RuntimeError 模拟 Chroma 掉线/损坏（投影层必须吞掉、不影响主表已落库）；
    AssertionError 模拟「谁敢全量 dump 谁当场红」——打标链永远不该全量 dump。
    """
    def _down(*_a, **_k):
        raise RuntimeError("chroma down")

    def _boom(*_a, **_k):
        raise AssertionError("打标链全量 dump 了向量库（禁止：真源在主表）")

    monkeypatch.setattr(rag_store, "_find_store", _down)
    if lists_boom:
        monkeypatch.setattr(rag_store, "list_generations", _boom)
        monkeypatch.setattr(rag_store, "list_generations_multi", _boom)


def _put_asset(tmp_path: Path, asset_id: str = "gen-1", **over) -> Path:
    """主表资产行 + 盘上真实 PNG（local-view?path= 走真实解析，不打桩）。"""
    image = tmp_path / f"{asset_id}.png"
    Image.new("RGB", (64, 96), (10, 20, 30)).save(image, format="PNG")
    item = {"id": asset_id, "repo_id": "r1", "prompt": "p", "description": "",
            "image_url": f"local-view?path={image}", "tags": ["old_tag"],
            "created_at": 1000}
    item.update(over)
    asset_store.upsert_asset(item)
    return image


@pytest.fixture()
def vec_down(monkeypatch):
    _vec_down(monkeypatch)


class FakeStore:
    """主表没有行时 `_find_store` 的回退替身：get + update_document。"""

    def __init__(self, doc_id: str, meta: dict, content: str = "p"):
        self.meta = {doc_id: meta}
        self.docs = {doc_id: content}

    def get(self, ids=None, where=None):  # noqa: ARG002
        doc_id = ids[0]
        return {"ids": [doc_id] if doc_id in self.meta else [],
                "documents": [self.docs[doc_id]] if doc_id in self.meta else [],
                "metadatas": [self.meta[doc_id]] if doc_id in self.meta else []}

    def update_document(self, doc_id: str, doc) -> None:
        self.docs[doc_id] = doc.page_content
        self.meta[doc_id] = dict(doc.metadata)


# ===== 1. 打标链与向量库解耦 =====

def test_主表有行_向量库不可用_打标与描述照跑(vec_down, tmp_path, monkeypatch):
    """反推 404 的原始失败形状：主表有行、Chroma 空 ⇒ 五条链不许报资产不存在。

    全程 `list_generations*` 一进来就炸 ⇒ 同时钉住「不走向量库全量 dump」。
    """
    _put_asset(tmp_path)

    # WD14：合并进既有标签（不动原值）
    monkeypatch.setattr(wd14_tagger, "model_available", lambda: True)
    monkeypatch.setattr(wd14_tagger, "reverse_tags",
                        lambda path, limit=32: ["1girl", "solo", "old_tag"])
    got = asset_library.wd14_tag_asset("gen-1", "r1", _CFG)
    assert got["ok"] and got["added"] == ["1girl", "solo"]
    assert asset_store.tags_of_row(asset_store.get_row("gen-1")) == \
        ["old_tag", "1girl", "solo"]

    # PixAI（家族名解析）：新建快照且版本可读（真源已在主表）
    monkeypatch.setattr(tagger_registry, "model_available", lambda spec: True)
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda tid, path, **k: [("1girl", 0.9), ("solo", 0.8)])
    got = asset_library.tag_asset_with("gen-1", "r1", "pixai", _CFG)
    assert got["ok"] and got["total"] == 2
    snaps = rag_store.list_tag_snapshots("gen-1", "r1", _CFG)
    assert len(snaps["snapshots"]) == 1 and snaps["active"] == got["snapshot_id"]
    assert asset_store.tags_of_row(asset_store.get_row("gen-1")) == ["1girl", "solo"]

    # TIPO：凭已有标签写描述（投影失败 ⇒ 行标回待补，等索引队列补向量）
    monkeypatch.setattr(tipo_captioner, "tipo_model_available", lambda _dir=None: True)
    monkeypatch.setattr(tipo_captioner, "fallback_caption",
                        lambda tags, **k: ("描述文段", "tipo"))
    got = asset_library.describe_from_tags("gen-1", "r1", _CFG)
    assert got["ok"] and got["source"] == "tipo"
    row = asset_store.get_row("gen-1")
    assert row["description"] == "描述文段"
    assert int(row["indexed_at"] or 0) == 0


def test_向量库不可用_GBC主路径照跑且快照落主表(vec_down, tmp_path, monkeypatch):
    _put_asset(tmp_path)
    monkeypatch.setattr(tagger_registry, "model_available", lambda spec: True)
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda tid, path, **k: [("1girl", 0.9), ("solo", 0.8)])
    graph = {"vertices": [{"label": "entity", "vertex_id": "1girl",
                           "bbox": {"left": 0.0, "top": 0.0, "right": 0.5, "bottom": 0.5},
                           "description": "a girl"}],
             "edges": [], "img_size": [100, 100], "detail_caption": "cap",
             "_elapsed_s": 1.0}
    monkeypatch.setattr(gbc_tagger, "run_one", lambda **k: graph)
    rt = gbc_tagger.GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e", device="cpu")

    got = asset_library.gbc_tag_asset("gen-1", "r1", runtime=rt, vlm_base_url="http://v",
                                      vlm_model="vlm", vlm_api_key="", vlm_proxy="",
                                      cfg=_CFG, tagger="wd14")
    assert got["ok"] and got["total"] == 2
    assert got["outline"]["entities"] and got["outline"]["entities"][0]["name"] == "1girl"
    # 场景图与快照都落主表侧，向量库全程没碰
    assert gbc_store.get("gen-1") is not None
    snaps = rag_store.list_tag_snapshots("gen-1", "r1", _CFG)
    assert [s["model"] for s in snaps["snapshots"]] == ["gbc"]


def test_向量库不可用_GBC失败_兜底文段落主表描述(vec_down, tmp_path, monkeypatch):
    _put_asset(tmp_path)
    monkeypatch.setattr(tagger_registry, "model_available", lambda spec: True)
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda tid, path, **k: [("1girl", 0.9)])
    monkeypatch.setattr(gbc_tagger, "run_one",
                        lambda **k: (_ for _ in ()).throw(gbc_tagger.GbcFailed("被驳回")))
    monkeypatch.setattr(tipo_captioner, "fallback_caption",
                        lambda tags, **k: ("兜底描述文本", "tipo"))
    rt = gbc_tagger.GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e", device="cpu")

    with pytest.raises(gbc_tagger.GbcFailed, match="兜底文段"):
        asset_library.gbc_tag_asset("gen-1", "r1", runtime=rt, vlm_base_url="http://v",
                                    vlm_model="vlm", vlm_api_key="", cfg=_CFG,
                                    tagger="wd14")
    # 失败也要给人留东西：文段落进主表描述（不覆盖已有描述的原则不变，此处原为空）
    assert asset_store.get_row("gen-1")["description"] == "兜底描述文本"


def _gbc_graph(vertex: str = "cup") -> dict:
    return {"vertices": [{"label": "entity", "vertex_id": vertex,
                          "bbox": {"left": 0.0, "top": 0.0, "right": 0.5, "bottom": 0.5},
                          "description": f"a {vertex}"}],
            "edges": [], "img_size": [100, 100], "detail_caption": "cap", "_elapsed_s": 1.0}


def test_GBC复用当前标签_不重新打标_不新建快照(vec_down, tmp_path, monkeypatch):
    """2026-11-18 用户定案「GBC 复用现有标签」：拿当前标签当物体真源，只跑构图。

    钉死两条浪费不许再犯：① 不再调打标器推理（predict 一进来就炸）；② 不新建标签快照
    （上方生效快照就是真源）。当前标签原样不动，场景图照落侧表。
    """
    _put_asset(tmp_path, tags=["1girl", "solo", "cup"])
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("复用模式重新打标了")))
    monkeypatch.setattr(tagger_registry, "model_available", lambda spec: True)
    monkeypatch.setattr(wd14_tagger, "tag_categories",
                        lambda _dir=None: {"1girl": 0, "solo": 0, "cup": 0})
    seen: dict = {}

    def _run(**k):
        seen.update(k)
        return _gbc_graph()
    monkeypatch.setattr(gbc_tagger, "run_one", _run)
    rt = gbc_tagger.GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e", device="cpu")

    got = asset_library.gbc_tag_asset("gen-1", "r1", runtime=rt, vlm_base_url="http://v",
                                      vlm_model="vlm", vlm_api_key="", cfg=_CFG,
                                      tagger="wd14", reuse_active=True)
    assert got["ok"] and got["snapshot_id"] == ""
    # 物体真源＝当前标签：cup 进种子描述，run_one 拿到它（快照只存名字 ⇒ 记 1.0 过线）
    assert "cup" in seen["caption"] and seen["tags"].get("cup") == 1.0
    # 不新建标签快照（_put_asset 只写 tags、没建版本），当前标签原样不动
    assert rag_store.list_tag_snapshots("gen-1", "r1", _CFG)["snapshots"] == []
    assert asset_store.tags_of_row(asset_store.get_row("gen-1")) == ["1girl", "solo", "cup"]
    assert gbc_store.get("gen-1") is not None


def test_GBC复用_无标签报错先打标(vec_down, tmp_path, monkeypatch):
    _put_asset(tmp_path, tags=[])
    monkeypatch.setattr(gbc_tagger, "run_one",
                        lambda **k: (_ for _ in ()).throw(AssertionError("无标签不该跑 GBC")))
    rt = gbc_tagger.GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e", device="cpu")
    with pytest.raises(ValueError, match="还没有标签"):
        asset_library.gbc_tag_asset("gen-1", "r1", runtime=rt, vlm_base_url="http://v",
                                    vlm_model="vlm", vlm_api_key="", cfg=_CFG,
                                    tagger="wd14", reuse_active=True)


def test_GBC复用_只取general桶_角色名不进场景图(vec_down, tmp_path, monkeypatch):
    """复用也要守「只要 general 桶」：PixAI 快照里的角色名/作品名/画风不是画面物体，
    用词表类别查表过滤（不推理），不许混进种子描述与 run_one 标签凭空长实体。"""
    _put_asset(tmp_path, tags=["1girl", "hatsune_miku", "cup"])
    monkeypatch.setattr(tagger_registry, "predict",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("复用模式重新打标了")))
    monkeypatch.setattr(wd14_tagger, "tag_categories",
                        lambda _dir=None: {"1girl": 0, "hatsune_miku": 4, "cup": 0})
    seen: dict = {}

    def _run(**k):
        seen.update(k)
        return _gbc_graph()
    monkeypatch.setattr(gbc_tagger, "run_one", _run)
    rt = gbc_tagger.GbcRuntime(exe="gbc.exe", sam3_dir="s", embed_dir="e", device="cpu")

    got = asset_library.gbc_tag_asset("gen-1", "r1", runtime=rt, vlm_base_url="http://v",
                                      vlm_model="vlm", vlm_api_key="", cfg=_CFG,
                                      tagger="wd14", reuse_active=True)
    assert got["ok"]
    assert "hatsune_miku" not in seen["tags"] and "miku" not in seen["caption"]
    assert seen["tags"].get("cup") == 1.0


def test_主表未回填的旧库_单条回退向量库不404(monkeypatch, tmp_path):
    """未跑回填脚本的旧安装（主表 0 行）不能被这一刀打断：回退向量库**单条**读。"""
    image = tmp_path / "old.png"
    Image.new("RGB", (32, 32), (0, 0, 0)).save(image, format="PNG")
    fake = FakeStore("gen-old", {"kind": "generation", "prompt": "p", "tags": "a,b",
                                 "image_url": f"local-view?path={image}"})
    monkeypatch.setattr(rag_store, "_find_store",
                        lambda doc_id, repo_id, cfg: (fake, fake.meta[doc_id])
                        if doc_id in fake.meta else (None, None))
    monkeypatch.setattr(wd14_tagger, "model_available", lambda: True)
    monkeypatch.setattr(wd14_tagger, "reverse_tags", lambda path, limit=32: ["1girl"])

    got = asset_library.wd14_tag_asset("gen-old", "r1", _CFG)
    assert got["ok"] and got["added"] == ["1girl"] and got["total"] == 3
    assert fake.meta["gen-old"]["tags"] == "a,b,1girl"   # 旧路径写回 Chroma metadata


# ===== 2. 标签版本真源 SQLite =====

def test_标签版本主表真源_向量库不可用仍能切回删版(vec_down):
    """快照真源在 `asset_tag_state`：投影炸掉不丢版本、不影响切回/删版。"""
    asset_store.upsert_asset({"id": "gen-1", "repo_id": "r1", "prompt": "p",
                              "image_url": "/v/x.png", "tags": ["old"], "created_at": 1})
    s1 = rag_store.add_tag_snapshot("gen-1", "r1", _CFG, ["a", "b", "a"], model="wd14")
    s2 = rag_store.add_tag_snapshot("gen-1", "r1", _CFG, ["c", "d"], model="pixai")
    assert s1 and s2 and s1["tags"] == ["a", "b"]            # 去重保序

    got = rag_store.list_tag_snapshots("gen-1", "r1", _CFG)
    assert [s["id"] for s in got["snapshots"]] == [s1["id"], s2["id"]]
    assert got["active"] == s2["id"]
    assert asset_store.tags_of_row(asset_store.get_row("gen-1")) == ["c", "d"]

    # 切回 v1：当前版标签跟着换，两版都在
    assert rag_store.set_active_tag_snapshot("gen-1", "r1", _CFG, s1["id"]) is True
    assert asset_store.tags_of_row(asset_store.get_row("gen-1")) == ["a", "b"]
    # 删当前版 → 回退最后一版；删不存在的 → False
    assert rag_store.delete_tag_snapshot("gen-1", "r1", _CFG, s1["id"]) is True
    assert rag_store.list_tag_snapshots("gen-1", "r1", _CFG)["active"] == s2["id"]
    assert asset_store.tags_of_row(asset_store.get_row("gen-1")) == ["c", "d"]
    assert rag_store.delete_tag_snapshot("gen-1", "r1", _CFG, "nope") is False
    # SQLite 里确实有两列真源（snapshots_json / active）
    state = asset_store.tag_state("gen-1")
    assert len(state["snapshots"]) == 1 and state["active"] == s2["id"]


def test_存量快照迁移_幂等且不覆盖主表已有版本(monkeypatch, tmp_path):
    """老图的版本只存在 Chroma metadata ⇒ 启动自愈搬进主表；搬完不再动，用户新打的不被盖。"""
    import chromadb

    from app.config import CHROMA_DIR
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    snaps = [{"id": "v1", "tags": ["a", "b"], "model": "wd14", "label": "WD14", "at": 1},
             {"id": "v2", "tags": ["c"], "model": "pixai", "label": "PixAI", "at": 2}]
    client.create_collection("repo_r1").add(   # 与 rag_store._repo_collection("r1") 同名
        ids=["gen-mig"], embeddings=[[0.0]], documents=["p"],
        metadatas=[{"kind": "generation", "tag_snapshots": json.dumps(snaps),
                    "active_tag_snapshot": "v1"}])
    asset_store.upsert_asset({"id": "gen-mig", "repo_id": "r1", "prompt": "p",
                              "image_url": "/v/m.png", "tags": ["x"], "created_at": 1})

    assert rag_store.migrate_tag_snapshots_to_db() == 1
    state = asset_store.tag_state("gen-mig")
    assert [s["id"] for s in state["snapshots"]] == ["v1", "v2"] and state["active"] == "v1"
    # 迁移只搬版本，不碰标签
    assert asset_store.tags_of_row(asset_store.get_row("gen-mig")) == ["x"]

    assert rag_store.migrate_tag_snapshots_to_db() == 0        # 幂等
    # 主表已是真源：新打一版后重跑迁移不得覆盖
    _vec_down(monkeypatch)
    assert rag_store.add_tag_snapshot("gen-mig", "r1", _CFG, ["e"], model="wd14")
    assert rag_store.migrate_tag_snapshots_to_db() == 0
    assert [s["tags"] for s in asset_store.tag_state("gen-mig")["snapshots"]] == \
        [["a", "b"], ["c"], ["e"]]


# ===== 3. 语义索引自愈 =====

def _fake_index(store: dict, fail_on: set[str] = frozenset()):
    def _index(repo_id, cfg, items):
        if any(str(item.get("prompt")) in fail_on for item in items):
            raise RuntimeError("embed down")
        for item in items:
            store[str(item.get("image_url"))] = str(item.get("prompt"))
        return len(items)
    return _index


def test_失败块隔离_其余块照写_失败块留待补(monkeypatch):
    """一块失败不拖累其余块（旧版整批 raise 一起丢）；失败块留 indexed_at=0 等重试。"""
    store: dict = {}
    monkeypatch.setattr(rag_store, "index_generations",
                        _fake_index(store, fail_on={"p64"}))
    monkeypatch.setattr(rag_store, "embed_config_from_state", lambda: _CFG)
    for i in range(130):
        asset_store.upsert_asset({"id": f"gen-{i}", "repo_id": "r1",
                                  "image_url": f"/v/p{i}.png", "prompt": f"p{i}",
                                  "created_at": 1000 + i})
    asset_index_queue.drain_for_tests()

    assert asset_store.count_unindexed() == 64                  # 只有含 p64 的那块留待补
    assert len(store) == 66                                     # 其余两块照写
    sem = [j for j in jobs.snapshot() if j["kind"] == "semantic_index"]
    assert sem and any("成功 66 / 失败 64" in j["detail"] for j in sem)


def test_失败后重启续跑_无需通知直接补完(monkeypatch):
    """待补状态在主表不在内存：模拟「重启」（新 drain、不 notify）即可把失败块补完。"""
    store: dict = {}
    monkeypatch.setattr(rag_store, "index_generations", _fake_index(store))
    monkeypatch.setattr(rag_store, "embed_config_from_state", lambda: _CFG)
    for i in range(3):
        asset_store.upsert_asset({"id": f"gen-{i}", "repo_id": "r1",
                                  "image_url": f"/v/p{i}.png", "prompt": f"p{i}",
                                  "created_at": 1000 + i})

    monkeypatch.setattr(rag_store, "index_generations",
                        _fake_index(store, fail_on={"p0", "p1", "p2"}))
    asset_index_queue.drain_for_tests()
    assert asset_store.count_unindexed() == 3

    # 「重启」：换回可用的嵌入，不 notify、不 enqueue，直接从主表游标续跑
    monkeypatch.setattr(rag_store, "index_generations", _fake_index(store))
    asset_index_queue.drain_for_tests()
    assert asset_store.count_unindexed() == 0 and len(store) == 3


def test_对账_向量已在库的行直接标已索引不重嵌(monkeypatch):
    """加列前的存量行默认 indexed_at=0，但对账发现向量库里已有 doc ⇒ 直接标已索引。"""
    monkeypatch.setattr(rag_store, "embed_config_from_state", lambda: _CFG)
    for i in range(2):
        asset_store.upsert_asset({"id": f"gen-{i}", "repo_id": "r1",
                                  "image_url": f"/v/p{i}.png", "prompt": f"p{i}",
                                  "created_at": 1000 + i})
    monkeypatch.setattr(rag_store, "existing_doc_ids",
                        lambda repo_id, ids: set(ids))
    monkeypatch.setattr(rag_store, "index_generations",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("对账过的行不该再嵌一次")))
    asset_index_queue.drain_for_tests()
    assert asset_store.count_unindexed() == 0


def test_回收站行不补索引(monkeypatch):
    store: dict = {}
    monkeypatch.setattr(rag_store, "index_generations", _fake_index(store))
    monkeypatch.setattr(rag_store, "embed_config_from_state", lambda: _CFG)
    for i in range(2):
        asset_store.upsert_asset({"id": f"gen-{i}", "repo_id": "r1",
                                  "image_url": f"/v/p{i}.png", "prompt": f"p{i}",
                                  "created_at": 1000 + i})
    asset_store.soft_delete("gen-1")
    asset_index_queue.drain_for_tests()

    assert asset_store.count_unindexed() == 0
    assert len(store) == 1                       # 只补了活着的
    assert int(asset_store.get_row("gen-1")["indexed_at"] or 0) == 0   # 回收站行不动


def test_描述投影_失败标回待补_成功标已索引(monkeypatch, tmp_path):
    """描述进语义文本 ⇒ 投影本该重嵌入；嵌入不可用时只标待补，不把「主表已保存」报成失败。"""
    asset_store.upsert_asset({"id": "gen-1", "repo_id": "r1", "prompt": "p",
                              "image_url": "/v/x.png", "created_at": 1})
    _mark_indexed(["gen-1"])

    # 向量库里还没这条 ⇒ 标回待补，交索引队列补
    monkeypatch.setattr(rag_store, "_find_store", lambda *a, **k: (None, None))
    assert rag_store.set_generation_description("gen-1", "r1", _CFG, "描述") is True
    assert asset_store.get_row("gen-1")["description"] == "描述"
    assert int(asset_store.get_row("gen-1")["indexed_at"] or 0) == 0

    # 向量库里已有这条 ⇒ 原位重嵌（update_document）并标已索引
    _mark_indexed(["gen-1"])
    fake = FakeStore("gen-1", {"kind": "generation", "prompt": "p"})
    monkeypatch.setattr(rag_store, "_find_store",
                        lambda *a, **k: (fake, fake.meta["gen-1"]))
    assert rag_store.set_generation_description("gen-1", "r1", _CFG, "新描述") is True
    assert fake.docs["gen-1"] == "p\n新描述"
    assert int(asset_store.get_row("gen-1")["indexed_at"] or 0) > 0


# ===== 4. 版本戳：在途嵌入不得盖掉内容变更（2026-11-18） =====

def test_盖戳条件写_戳被抬走后旧戳盖不上():
    """mark_indexed 带取货戳条件写：内容变更（抬戳）后的旧戳盖不上、待补标记存活。"""
    asset_store.upsert_asset({"id": "gen-1", "repo_id": "r1", "prompt": "p",
                              "image_url": "/v/x.png", "created_at": 1})
    assert asset_store.index_stamps(["gen-1"])["gen-1"] == 0
    assert asset_store.mark_indexed([("gen-1", 0)]) == 1
    assert int(asset_store.get_row("gen-1")["indexed_at"] or 0) > 0

    # 复活/投影失败路径（mark_unindexed）抬戳：旧戳 0 已作废
    asset_store.mark_unindexed(["gen-1"])
    row = asset_store.get_row("gen-1")
    assert int(row["indexed_at"] or 0) == 0 and int(row["revised_at"] or 0) > 0
    assert asset_store.mark_indexed([("gen-1", 0)]) == 0        # 旧戳盖不上
    assert int(asset_store.get_row("gen-1")["indexed_at"] or 0) == 0
    cur = int(asset_store.get_row("gen-1")["revised_at"] or 0)
    assert asset_store.mark_indexed([("gen-1", cur)]) == 1      # 当前戳盖得上


def test_嵌入期间覆盖导入_盖戳失败留待补_下一轮按新内容重嵌(monkeypatch):
    """P1 竞态回归（2026-11-18）：worker 取货→嵌入（真机一批 50s+）窗口内用户覆盖导入
    同名文件（replace_asset 置 indexed_at=0 并抬 revised_at），嵌入完成后的盖戳必须
    失败 ⇒ 待补标记存活、下一轮按新 prompt 重嵌。旧版无条件盖戳会把旧 prompt 的
    向量钉成「已索引」且永不再补（主表新 prompt + Chroma 旧向量劈叉）。"""
    store: dict = {}
    monkeypatch.setattr(rag_store, "embed_config_from_state", lambda: _CFG)
    asset_store.upsert_asset({"id": "gen-1", "repo_id": "r1", "prompt": "旧提示词",
                              "image_url": "/v/a.png", "created_at": 1})
    calls = {"n": 0}

    def _embed_with_overwrite(repo_id, cfg, items):
        calls["n"] += 1
        if calls["n"] == 1:
            # 嵌入进行中发生覆盖导入（真机窗口同函数内模拟）
            asset_store.replace_asset({"id": "gen-1", "repo_id": "r1",
                                       "image_url": "/v/a.png", "prompt": "新提示词",
                                       "created_at": 2})
        for item in items:
            store[str(item.get("image_url"))] = str(item.get("prompt"))
        return len(items)

    monkeypatch.setattr(rag_store, "index_generations", _embed_with_overwrite)
    asset_index_queue.drain_for_tests()

    # 旧向量被写入过一次，但盖戳失败 ⇒ 行仍待补；下一轮取到的是主表新 prompt
    assert calls["n"] >= 2
    assert store["/v/a.png"] == "新提示词"
    assert asset_store.count_unindexed() == 0
    row = asset_store.get_row("gen-1")
    assert row["prompt"] == "新提示词"
    assert int(row["indexed_at"] or 0) > 0
