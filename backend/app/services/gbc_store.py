"""GBC 场景图持久化（app.db 侧表 `asset_gbc`）。

图不塞 Chroma metadata：一张图的 graph + 三份 MOSS JSON 是几十 KB 的正文，
塞进向量库元数据会让列表/检索的读放大；本表只按 asset_id 主键取。

场景图版本（2026-11-18）：重跑 GBC 不再丢旧图——写入前把旧行完整载荷播种进
`asset_field_state`（field=gbc_scene，真源与提示词/描述版本同一张表），新载荷
成为当前版；版本切换由 `restore` 整行还原（含当时的官方布局 moss_layout）。
"""
from __future__ import annotations

import json
import time

from app.db import get_connection, write_with_retry
from app.services import asset_store

# 版本载荷的固定键集（restore 按它还原；created_at 随载荷走，展示「这一版是什么时候生成的」）
_VERSION_KEYS = ("graph", "moss", "moss_draft", "moss_layout", "engine", "created_at")


def _loads(raw: str) -> object:
    try:
        return json.loads(raw) if raw else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _version_payload(row: dict) -> dict:
    return {k: row.get(k) for k in _VERSION_KEYS}


def _upsert_row_op(conn, values: tuple) -> None:
    conn.execute(
        """insert into asset_gbc
           (asset_id, repo_id, graph_json, moss_json, moss_draft_json,
            moss_layout_json, engine_json, created_at)
           values (?,?,?,?,?,?,?,?)
           on conflict(asset_id) do update set
             repo_id = excluded.repo_id,
             graph_json = excluded.graph_json,
             moss_json = excluded.moss_json,
             moss_draft_json = excluded.moss_draft_json,
             moss_layout_json = excluded.moss_layout_json,
             engine_json = excluded.engine_json,
             created_at = excluded.created_at""",
        values,
    )


def save(asset_id: str, repo_id: str, *, graph: dict, moss: dict,
         moss_draft: dict, engine: dict, moss_layout: dict | None = None) -> None:
    """整行覆盖 + 场景图版本化。不传 `moss_layout` 视为「这张图没有官方布局」——
    重跑 GBC 后旧布局必须跟着图一起作废，否则详情面板会拿旧文字配新框。

    版本语义（2026-11-18）：**场景图变了才建版**——旧行完整载荷播种为 v1（无版本
    历史时），新载荷成为当前版；同图重跑（graph 相同）只刷新行、不翻版本，否则
    引擎重试/布局重算会把版本列表原地翻倍。资产行不存在（版本真源挂不住）时不
    版本化，只覆盖行。
    """
    prior = get(asset_id)
    state = asset_store.field_state(asset_id, "gbc_scene")
    if state is not None:
        if not state["snapshots"] and prior is not None \
                and prior.get("graph") != graph:
            state, _ = asset_store.field_snapshot_append(
                state, _version_payload(prior), label="重跑前的场景图")
        active = asset_store.field_active_value(state)
        active_graph = active.get("graph") if isinstance(active, dict) else None
        if active_graph != graph:
            state, _ = asset_store.field_snapshot_append(
                state,
                _version_payload({"graph": graph, "moss": moss, "moss_draft": moss_draft,
                                  "moss_layout": moss_layout or {}, "engine": engine,
                                  "created_at": int(time.time() * 1000)}),
                model="gbc",
            )
    payload = (
        asset_id,
        repo_id or "",
        json.dumps(graph, ensure_ascii=False),
        json.dumps(moss, ensure_ascii=False),
        json.dumps(moss_draft, ensure_ascii=False),
        json.dumps(moss_layout or {}, ensure_ascii=False),
        json.dumps(engine, ensure_ascii=False),
        int(time.time() * 1000),
    )

    def _op(conn):
        try:
            with conn:
                _upsert_row_op(conn, payload)
                if state is not None:
                    asset_store.write_field_state_op(conn, asset_id, "gbc_scene", state)
        finally:
            conn.close()

    write_with_retry(_op)


def restore(asset_id: str, repo_id: str, payload: dict) -> bool:
    """把某版场景图载荷整行还原进 `asset_gbc`（版本切换的值侧副作用）。

    载荷缺键以空补齐；行已被删（drop）则整行重建。repo_id 取当前请求上下文。
    """
    data = payload if isinstance(payload, dict) else {}
    values = (
        asset_id,
        repo_id or "",
        json.dumps(data.get("graph") or {}, ensure_ascii=False),
        json.dumps(data.get("moss") or {}, ensure_ascii=False),
        json.dumps(data.get("moss_draft") or {}, ensure_ascii=False),
        json.dumps(data.get("moss_layout") or {}, ensure_ascii=False),
        json.dumps(data.get("engine") or {}, ensure_ascii=False),
        int(data.get("created_at") or 0) or int(time.time() * 1000),
    )

    def _op(conn):
        try:
            with conn:
                _upsert_row_op(conn, values)
        finally:
            conn.close()

    write_with_retry(_op)
    return True


def save_layout(asset_id: str, payload: dict) -> bool:
    """只更新官方布局（GBC 图不动）。行不存在返回 False（布局依赖已有的图）。"""
    def _op(conn):
        try:
            with conn:
                cur = conn.execute(
                    "update asset_gbc set moss_layout_json = ? where asset_id = ?",
                    (json.dumps(payload, ensure_ascii=False), asset_id),
                )
                changed = cur.rowcount > 0
        finally:
            conn.close()
        return changed

    return bool(write_with_retry(_op))


def get(asset_id: str) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute(
            "select * from asset_gbc where asset_id = ?", (asset_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {
        "asset_id": row["asset_id"],
        "repo_id": row["repo_id"],
        "graph": _loads(row["graph_json"]),
        "moss": _loads(row["moss_json"]),
        "moss_draft": _loads(row["moss_draft_json"]),
        "moss_layout": _loads(row["moss_layout_json"]),
        "engine": _loads(row["engine_json"]),
        "created_at": row["created_at"],
    }


def drop(asset_id: str) -> None:
    def _op(conn):
        try:
            with conn:
                conn.execute("delete from asset_gbc where asset_id = ?", (asset_id,))
        finally:
            conn.close()

    write_with_retry(_op)
