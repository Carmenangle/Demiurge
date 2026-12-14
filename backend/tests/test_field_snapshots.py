"""字段版本快照（2026-11-18）：提示词/视觉描述/GBC 场景图的建版、切版、删版全生命周期。

⚠ 隔离纪律：`app.db.DB_PATH` 指向 tmp（conftest 未隔离它——本模块自己钉），
绝不写真实 app.db。纯函数语义不碰 DB；写钩子/编排走 tmp DB + 桩掉向量投影。
"""
from __future__ import annotations

import pytest

from app import db as app_db
from app.services import asset_library, asset_store, gbc_store, rag_store


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(app_db, "DB_PATH", tmp_path / "app.db")
    app_db.init_db()
    return app_db


def _mk(asset_id: str, repo_id: str = "r1", ts: int = 1000, **over) -> dict:
    item = {
        "id": asset_id, "repo_id": repo_id, "kind": "generation",
        "media_type": "image", "source": "", "image_url": f"image://{asset_id}",
        "thumb_url": "", "prompt": "", "description": "",
        "tags": [], "template_name": "", "model_name": "",
        "lora_names": "", "created_at": ts, "source_url": "", "source_meta": "",
        "derived_from": "[]",
    }
    item.update(over)
    return item


# ===== 纯函数语义（与标签快照同构：新版即当前 / 删当前版回退最后一版） =====

def test_field_snapshot_pure_semantics():
    state = {"snapshots": [], "active": ""}
    state, s1 = asset_store.field_snapshot_append(state, "v1", model="m1")
    state, s2 = asset_store.field_snapshot_append(state, "v2", model="m2")
    assert asset_store.field_active_value(state) == "v2"          # 新版即当前
    assert asset_store.snapshot_activate(state, "nope") is None   # 版本不存在
    back = asset_store.snapshot_activate(state, s1["id"])
    assert back is not None and asset_store.field_active_value(back) == "v1"
    assert len(back["snapshots"]) == 2                            # 两版都在

    after = asset_store.snapshot_remove(back, s1["id"])           # 删当前版 → 回退最后一版
    assert after is not None and asset_store.field_active_value(after) == "v2"
    empty = asset_store.snapshot_remove(after, s2["id"])          # 全删 → 当前版清空
    assert empty is not None and empty["active"] == "" and empty["snapshots"] == []

    keep = {"snapshots": [], "active": ""}
    keep, _k1 = asset_store.field_snapshot_append(keep, "a", keep_active=True)
    keep, _k2 = asset_store.field_snapshot_append(keep, "b", keep_active=True)
    assert asset_store.field_active_value(keep) == "a"            # 并存：当前版保持生效


def test_field_state_requires_asset_row(db):
    assert asset_store.field_state("nope", "prompt") is None
    assert asset_store.write_field_state("nope", "prompt",
                                         {"snapshots": [], "active": ""}, prompt="x") is None


def test_write_field_state_value_follows_active_version(db):
    """版本态与字段值同一事务：写完列值必须等于当前版载荷。"""
    asset_store.upsert_asset(_mk("a1", prompt="p0"))
    state = {"snapshots": [], "active": ""}
    state, s1 = asset_store.field_snapshot_append(state, "d1")
    state, s2 = asset_store.field_snapshot_append(state, "d2")
    stamp = asset_store.write_field_state("a1", "description", state, description="d2")
    assert stamp is not None
    got = asset_store.field_state("a1", "description")
    assert got is not None and asset_store.field_active_value(got) == "d2"
    assert asset_store.get_row("a1")["description"] == "d2"
    back = asset_store.snapshot_activate(got, s1["id"])
    assert back is not None
    assert asset_store.write_field_state("a1", "description", back, description="d1") is not None
    assert asset_store.get_row("a1")["description"] == "d1"       # 切版 → 值跟着走


# ===== 写入钩子：描述（set_generation_description） =====

def test_description_write_versions(db):
    asset_store.upsert_asset(_mk("a1"))
    assert rag_store.set_generation_description("a1", "r1", None, "第一段") is True
    st = asset_store.field_state("a1", "description")
    assert st is not None and len(st["snapshots"]) == 1
    assert asset_store.field_active_value(st) == "第一段"

    # 同值重写不翻版（TIPO 对同一标签集重跑不该把版本列表原地翻倍）
    assert rag_store.set_generation_description("a1", "r1", None, "第一段", model="tipo") is True
    assert len(asset_store.field_state("a1", "description")["snapshots"]) == 1

    # 异值追加且生效；旧版保留
    assert rag_store.set_generation_description("a1", "r1", None, "第二段") is True
    st = asset_store.field_state("a1", "description")
    assert len(st["snapshots"]) == 2
    assert asset_store.field_active_value(st) == "第二段"
    assert st["snapshots"][0]["value"] == "第一段"
    assert asset_store.get_row("a1")["description"] == "第二段"


def test_description_legacy_value_seeded_as_v1(db):
    """功能上线前的存量描述：被新描述覆盖时播种为 v1，不被永久顶掉。"""
    asset_store.upsert_asset(_mk("a1", description="存量描述"))
    assert rag_store.set_generation_description("a1", "r1", None, "新描述") is True
    st = asset_store.field_state("a1", "description")
    assert [s["value"] for s in st["snapshots"]] == ["存量描述", "新描述"]
    assert st["snapshots"][0]["label"] == "既有描述"
    assert asset_store.field_active_value(st) == "新描述"


def test_description_missing_asset_falls_back_false(db, monkeypatch):
    # 资产行不存在 ⇒ 主表路径返回 None，走 Chroma 旧路径；桩掉向量库（本测试无 cfg）
    monkeypatch.setattr(rag_store, "_find_store", lambda *a, **k: (None, None))
    assert rag_store.set_generation_description("nope", "r1", None, "x") is False


# ===== 写入钩子：提示词（replace_asset 覆盖导入） =====

def test_prompt_versions_on_replace(db):
    asset_store.upsert_asset(_mk("a1", prompt="P1"))
    assert asset_store.field_state("a1", "prompt")["snapshots"] == []   # 首值不建版

    asset_store.replace_asset(_mk("a1", prompt="P2", model_name="xl"))
    st = asset_store.field_state("a1", "prompt")
    assert [s["value"] for s in st["snapshots"]] == ["P1", "P2"]
    assert st["snapshots"][0]["label"] == "覆盖导入前的原提示词"
    assert asset_store.field_active_value(st) == "P2"
    assert asset_store.get_row("a1")["prompt"] == "P2"

    # 同值覆盖不翻版
    asset_store.replace_asset(_mk("a1", prompt="P2"))
    assert len(asset_store.field_state("a1", "prompt")["snapshots"]) == 2

    # 有版本历史后再清空也归档（可切回 P2）
    asset_store.replace_asset(_mk("a1", prompt=""))
    st = asset_store.field_state("a1", "prompt")
    assert [s["value"] for s in st["snapshots"]] == ["P1", "P2", ""]
    assert asset_store.field_active_value(st) == ""


def test_prompt_no_versions_on_fresh_replace(db):
    """新插入的行（旧值不存在）没有可回滚的过去，不建版。"""
    asset_store.replace_asset(_mk("fresh", prompt="P"))
    assert asset_store.field_state("fresh", "prompt")["snapshots"] == []


# ===== 写入钩子：GBC 场景图（gbc_store.save） =====

def _graph(tag: str) -> dict:
    """最小可解析场景图：outline/to_moss 只认 label=entity 顶点（vertex_id=名）。"""
    return {"vertices": [{"vertex_id": tag, "label": "entity"}]}


def test_gbc_scene_versions_on_save(db):
    asset_store.upsert_asset(_mk("a1"))   # 版本真源挂在 assets 主表上：先有资产行
    gbc_store.save("a1", "r1", graph=_graph("A"), moss={"m": 1}, moss_draft={}, engine={"v": 1})
    st = asset_store.field_state("a1", "gbc_scene")
    assert st is not None and len(st["snapshots"]) == 1
    assert st["snapshots"][0]["value"]["graph"] == _graph("A")

    # 同图重跑只刷行、不翻版本（引擎重试/布局重算不该翻倍）
    gbc_store.save("a1", "r1", graph=_graph("A"), moss={"m": 2}, moss_draft={}, engine={"v": 2})
    assert len(asset_store.field_state("a1", "gbc_scene")["snapshots"]) == 1

    # 换图重跑：旧行完整载荷（含当时的布局）播种为 v1，新载荷生效
    gbc_store.save("a1", "r1", graph=_graph("B"), moss={}, moss_draft={},
                   engine={"v": 3}, moss_layout={"layout": {"k": 1}})
    st = asset_store.field_state("a1", "gbc_scene")
    assert [s["value"]["graph"] for s in st["snapshots"]] == [_graph("A"), _graph("B")]
    # v1 播种的是**首次建版时**的载荷（同图重跑不翻版，moss={"m": 2} 那次不归档）
    assert st["snapshots"][0]["value"]["moss"] == {"m": 1}
    assert st["snapshots"][0]["value"]["engine"] == {"v": 1}
    assert asset_store.field_active_value(st)["moss_layout"] == {"layout": {"k": 1}}
    row = gbc_store.get("a1")
    assert row["graph"] == _graph("B") and row["moss_layout"] == {"layout": {"k": 1}}


def test_gbc_scene_no_version_without_asset_row(db):
    """资产行不存在（版本真源挂不住）⇒ 只覆盖 asset_gbc 行，不版本化。"""
    gbc_store.save("ghost", "r1", graph=_graph("A"), moss={}, moss_draft={}, engine={})
    assert asset_store.field_state("ghost", "gbc_scene") is None
    assert gbc_store.get("ghost")["graph"] == _graph("A")


def test_gbc_legacy_row_seeded_on_graph_change(db):
    """功能上线前已存的场景图行（无版本历史）：换图重跑时旧行播种为 v1，不被永久顶掉。"""
    asset_store.upsert_asset(_mk("a1"))
    gbc_store.restore("a1", "r1", {"graph": _graph("OLD"), "moss": {"old": 1}, "created_at": 123})
    assert asset_store.field_state("a1", "gbc_scene")["snapshots"] == []   # restore 只还原行
    gbc_store.save("a1", "r1", graph=_graph("NEW"), moss={}, moss_draft={}, engine={})
    st = asset_store.field_state("a1", "gbc_scene")
    assert [s["value"]["graph"] for s in st["snapshots"]] == [_graph("OLD"), _graph("NEW")]
    assert st["snapshots"][0]["label"] == "重跑前的场景图"
    assert st["snapshots"][0]["value"]["moss"] == {"old": 1}


def test_gbc_restore_roundtrip(db):
    asset_store.upsert_asset(_mk("a1"))
    gbc_store.save("a1", "r1", graph=_graph("A"), moss={"m": 1}, moss_draft={}, engine={"v": 1})
    st = asset_store.field_state("a1", "gbc_scene")
    v1_payload = st["snapshots"][0]["value"]
    gbc_store.save("a1", "r1", graph=_graph("B"), moss={}, moss_draft={},
                   engine={}, moss_layout={"layout": {"new": 1}})
    assert gbc_store.get("a1")["graph"] == _graph("B")

    assert gbc_store.restore("a1", "r1", v1_payload) is True
    row = gbc_store.get("a1")
    assert row["graph"] == _graph("A") and row["moss"] == {"m": 1}
    assert row["engine"] == {"v": 1} and row["moss_layout"] == {}


def test_gbc_active_version_syncs_new_layout(db):
    """官方布局生成后同步进当前版——切走再切回布局不被旧载荷顶掉。"""
    asset_store.upsert_asset(_mk("a1"))
    gbc_store.save("a1", "r1", graph=_graph("A"), moss={}, moss_draft={}, engine={})
    asset_library._sync_active_gbc_version("a1", {"layout": {"L": 1}})
    st = asset_store.field_state("a1", "gbc_scene")
    assert asset_store.field_active_value(st)["moss_layout"] == {"layout": {"L": 1}}


# ===== 编排层：切版 / 删版（值副作用按字段分派） =====

def test_activate_and_delete_description_versions(db):
    asset_store.upsert_asset(_mk("a1"))
    assert rag_store.set_generation_description("a1", "r1", None, "第一段") is True
    assert rag_store.set_generation_description("a1", "r1", None, "第二段") is True

    st = asset_store.field_state("a1", "description")
    v1 = st["snapshots"][0]["id"]
    r = asset_library.activate_field_snapshot("a1", "r1", None, "description", v1)
    assert r is not None and r["value"] == "第一段" and r["active"] == v1
    assert asset_store.get_row("a1")["description"] == "第一段"

    # 删当前版 → 回退最后一版且值跟着走
    r = asset_library.delete_field_snapshot("a1", "r1", None, "description", v1)
    assert r is not None and r["active"] == st["snapshots"][1]["id"]
    assert r["value"] == "第二段"
    assert asset_store.get_row("a1")["description"] == "第二段"

    # 全删 → 描述清空
    r = asset_library.delete_field_snapshot("a1", "r1", None, "description",
                                            st["snapshots"][1]["id"])
    assert r is not None and r["value"] == "" and r["snapshots"] == []
    assert asset_store.get_row("a1")["description"] == ""


def test_activate_gbc_scene_returns_detail_view(db):
    asset_store.upsert_asset(_mk("a1"))
    gbc_store.save("a1", "r1", graph=_graph("A"), moss={"m": 1}, moss_draft={}, engine={"v": 1})
    gbc_store.save("a1", "r1", graph=_graph("B"), moss={}, moss_draft={}, engine={})

    st = asset_store.field_state("a1", "gbc_scene")
    v1 = st["snapshots"][0]["id"]
    r = asset_library.activate_field_snapshot("a1", "r1", None, "gbc_scene", v1)
    assert r is not None
    view = r["value"]
    assert view["ok"] is True and view["engine"] == {"v": 1}
    assert view["outline"]["entities"][0]["name"] == "A"          # graph 换成了 outline
    assert "graph" not in view and "moss" not in view             # wire 上不带正文
    assert gbc_store.get("a1")["graph"] == _graph("A")            # 行已整行还原


def test_delete_all_gbc_versions_drops_row(db):
    asset_store.upsert_asset(_mk("a1"))
    gbc_store.save("a1", "r1", graph=_graph("A"), moss={}, moss_draft={}, engine={})
    st = asset_store.field_state("a1", "gbc_scene")
    r = asset_library.delete_field_snapshot("a1", "r1", None, "gbc_scene",
                                            st["snapshots"][0]["id"])
    assert r is not None and r["value"] is None and r["snapshots"] == []
    assert gbc_store.get("a1") is None


def test_activate_unknown_field_version_returns_none(db):
    asset_store.upsert_asset(_mk("a1"))
    assert asset_library.activate_field_snapshot("a1", "r1", None, "prompt", "nope") is None
    assert asset_library.delete_field_snapshot("a1", "r1", None, "description", "nope") is None
    assert asset_library.activate_field_snapshot("nope", "r1", None, "prompt", "x") is None


def test_list_asset_snapshots_bundle(db):
    """bundle 四字段一次带回；gbc_scene 的 wire 载荷是详情视图（不带 graph 原文）。"""
    asset_store.upsert_asset(_mk("a1", prompt="P", description="D"))
    assert rag_store.set_generation_description("a1", "r1", None, "D2") is True
    gbc_store.save("a1", "r1", graph=_graph("A"), moss={}, moss_draft={}, engine={})

    bundle = asset_library.list_asset_snapshots("a1", "r1", None)
    assert set(bundle.keys()) == {"tags", "prompt", "description", "gbc_scene"}
    assert bundle["tags"] == {"snapshots": [], "active": ""}
    assert bundle["prompt"]["snapshots"] == []                    # 首值不建版
    assert [s["value"] for s in bundle["description"]["snapshots"]] == ["D", "D2"]
    gbc_val = bundle["gbc_scene"]["snapshots"][0]["value"]
    assert "graph" not in gbc_val and gbc_val["outline"]["entities"][0]["name"] == "A"
