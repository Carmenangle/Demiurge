"""资产主表（SQLite）：元数据真相 + 回收站 + FTS5 结构化搜索（PLAN §P1-1/2/3）。

为什么要它：资产库此前的「元数据真相寄居在向量库」——列表全量 dump、标签统计全扫、
删除硬删无回收站。本模块把**元数据**搬进 SQLite（Chroma 只保留向量职责）：
- 列表 / keyset 分页 / 标签统计 / 结构化搜索（FTS5 + asset_tags 精确 AND）；
- 回收站：软删除（deleted_at）+ 恢复（返回行供重建向量）+ 彻底删除 / 清空。

双写纪律：`rag_store` 写 Chroma 后调 `upsert_from_generation`（失败只 warning，
不阻断入库；`scripts/backfill_asset_db.py` 可补）。读路径以本表为准；
语义向量检索仍走 Chroma hybrid（互不替代，PLAN P1-3「结构化 AND 语义可并存」）。
"""
from __future__ import annotations

import json
import re
import time
import uuid

from app.db import get_connection, write_with_retry
from app.services import thumbnail_store

# 读侧 camelCase 契约与本表字段的映射见 _row_to_item（形状必须与
# rag_store.list_generations 逐键一致，前端 GenLike 解码依赖它）。


# ─────────────────────────── 工具 ───────────────────────────

def _now_ms() -> int:
    return int(time.time() * 1000)


def _json_list(raw) -> list:
    """tags_json / derived_from → list；兼容历史裸逗号串与损坏 JSON。"""
    if isinstance(raw, list):
        return raw
    text = str(raw or "").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x).strip()]
    except (ValueError, TypeError):
        pass
    return [t.strip() for t in text.split(",") if t.strip()]


def tags_of_row(row: dict) -> list[str]:
    """主表行 → 标签列表（tags_json 解析唯一入口，跨模块读标签走这里）。"""
    return [str(tag) for tag in _json_list(row.get("tags_json"))]


def derived_of_row(row: dict) -> list:
    """derived_from JSON → 原样 list（派生链弱引用是 dict，不能像标签那样 stringify）。"""
    raw = row.get("derived_from")
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(str(raw or "[]"))
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _parse_json_dict(raw) -> dict:
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _fresh_thumb_url(stored: str, image_url: str) -> str:
    """缩略图 URL 取用（与 rag_store 同规则）：元数据指向已不存在文件 ⇒ 丢弃，
    回退「只查不生成」的派生发现。"""
    thumb = (stored or "").strip()
    if thumb and thumbnail_store.local_path_of_url(thumb) is None:
        thumb = ""
    return thumb or thumbnail_store.thumb_url_if_ready(image_url)


def _row_to_item(row) -> dict:
    """SQLite 行 → 前端 GenLike（键名/类型与 rag_store.list_generations 逐键一致）。"""
    tags = _json_list(row["tags_json"])
    return {
        "id": row["id"],
        "repo_id": row["repo_id"],
        "prompt": row["prompt"],
        "description": row["description"],
        "image_url": row["image_url"],
        "tags": tags,
        "templateName": row["template_name"],
        "modelName": row["model_name"],
        "loraNames": [s for s in (row["lora_names"] or "").split(",") if s.strip()],
        "mediaType": row["media_type"] or "image",
        "thumbUrl": _fresh_thumb_url(row["thumb_url"], row["image_url"]),
        "derivedFrom": _json_list(row["derived_from"]),
        "source": row["source"] or "",
        "sourceUrl": row["source_url"] or "",
        "sourceMeta": _parse_json_dict(row["source_meta"]),
        "created_at": int(row["created_at"] or 0),
    }


def repair_media_path(asset_id: str, new_url: str, new_thumb_url: str = "") -> str:
    """把一条资产的 `image_url`（及派生 `thumb_url`）就地校正到真实文件路径。

    2026-11-29「错误导入导致历史记录少一层 media 目录 ⇒ 首页全裂图、清理裂图没反应」的
    **治本**写入口：只改路径字段，不动 prompt/tags/created_at/deleted_at，也不删文件。

    id 跟着换：`generation_doc_id` 是 sha1(repo_id|image_url)，URL 变了 id 必须重算，
    否则后续写入/删除/回收站恢复都会定位不到这条记录（连带迁移 `asset_tags` 行）。
    迁移后该行 `indexed_at=0`（待补）：向量库里的旧 doc 由调用方按新 URL 重嵌，
    这里不假装它还新鲜。

    新 id 若已被别的行占用（= 新路径早有记录）⇒ 不动，返回空串：硬改会造成两条记录
    指向同一文件。成功返回新 id。
    """
    if not asset_id or not new_url:
        return ""
    # 延迟导入：rag_store 在模块级 import 本模块，顶层互相导入会成环
    from app.services import rag_store

    conn = get_connection()
    try:
        with conn:
            row = conn.execute(
                "select id, repo_id, image_url from assets where id = ?", (asset_id,)).fetchone()
            if row is None or (row["image_url"] or "") == new_url:
                return ""
            new_id = rag_store.generation_doc_id(row["repo_id"] or "", new_url)
            if new_id != asset_id:
                taken = conn.execute(
                    "select 1 from assets where id = ?", (new_id,)).fetchone()
                if taken is not None:
                    return ""      # 新路径已有记录：不制造重复，交给上层报告 skipped
                conn.execute("update asset_tags set asset_id = ? where asset_id = ?",
                             (new_id, asset_id))
                conn.execute(
                    """
                    update assets set
                        id = ?, image_url = ?,
                        thumb_url = case when ? <> '' then ? else thumb_url end,
                        indexed_at = 0
                    where id = ?
                    """,
                    (new_id, new_url, new_thumb_url, new_thumb_url, asset_id),
                )
            else:
                conn.execute(
                    "update assets set image_url = ?,"
                    " thumb_url = case when ? <> '' then ? else thumb_url end,"
                    " indexed_at = 0 where id = ?",
                    (new_url, new_thumb_url, new_thumb_url, asset_id),
                )
            return new_id
    finally:
        conn.close()


def _placeholders(values) -> str:
    return ",".join("?" for _ in values)


#: SQLite 变量数上限的分片大小（单条 IN 超 ~999 参数会报 too many SQL variables；
#: 回收站全清 / limit=0 全量列表 / 客户端整批预检都可能上万条）。
_CHUNK = 500


def _chunked(values: list, size: int = _CHUNK):
    for i in range(0, len(values), size):
        yield values[i:i + size]


# ─────────────────────────── 写入 ───────────────────────────

def upsert_asset(item: dict) -> None:
    """幂等 upsert（id 冲突覆盖元数据；**不复活已软删行**——deleted_at 保留）。

    ⚠ 2026-10-22 真机事故（资产库「之前生成的图片均无提示词记录」）：本表此前对
    prompt/description/tags 是**无条件覆盖**，而 Chroma 侧 `index_generation` 用的是
    langchain `add_documents`（底层 Chroma `add`），同 id 重复写入是**静默忽略**。
    于是任何「带空内容的重入」——最常见的是资产库「发送至对话框」（前端
    `SendToChatModal` 传 `text: ""` ⇒ prompt=""），其次是仓库同步补录
    （`repo_sync_fix` 传 prompt=""）——都会把主表的提示词清成空串，Chroma 却留着真值，
    列表页（读主表）就显示「（无提示词记录）」。
    ⇒ 修法：**空内容不覆盖已有非空值**（coalesce 语义），与 Chroma 的「忽略重写」
    行为对齐。真要有意清空，走 `sync_tags` / `sync_description` 这类专用入口。
    """
    tags = item.get("tags") or []
    if isinstance(tags, str):
        tags = [t for t in tags.split(",") if t.strip()]
    tags = [str(t).strip() for t in tags if str(t).strip()]
    conn = get_connection()
    try:
        with conn:
            conn.execute(
                """
                insert into assets (
                    id, repo_id, kind, media_type, source, image_url, thumb_url,
                    prompt, description, tags_json, template_name, model_name,
                    lora_names, created_at, deleted_at, source_url, source_meta, derived_from
                ) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                on conflict(id) do update set
                    repo_id=excluded.repo_id, kind=excluded.kind,
                    media_type=excluded.media_type, source=excluded.source,
                    image_url=excluded.image_url, thumb_url=excluded.thumb_url,
                    -- 空内容不覆盖非空真值（见 docstring）：prompt/description/tags
                    prompt=case when excluded.prompt <> '' then excluded.prompt
                                else assets.prompt end,
                    description=case when excluded.description <> '' then excluded.description
                                     else assets.description end,
                    tags_json=case when excluded.tags_json not in ('', '[]') then excluded.tags_json
                                   else assets.tags_json end,
                    template_name=excluded.template_name, model_name=excluded.model_name,
                    lora_names=excluded.lora_names, created_at=excluded.created_at,
                    source_url=excluded.source_url, source_meta=excluded.source_meta,
                    derived_from=excluded.derived_from
                    -- deleted_at 刻意不覆盖：回填/重建索引不得复活回收站里的记录
                """,
                (
                    item["id"], item.get("repo_id") or "", item.get("kind") or "generation",
                    item.get("media_type") or "image", item.get("source") or "",
                    item.get("image_url") or "", item.get("thumb_url") or "",
                    item.get("prompt") or "", item.get("description") or "",
                    json.dumps(tags, ensure_ascii=False),
                    item.get("template_name") or "", item.get("model_name") or "",
                    item.get("lora_names") or "", int(item.get("created_at") or 0),
                    item.get("deleted_at"),
                    item.get("source_url") or "", item.get("source_meta") or "",
                    item.get("derived_from") or "[]",
                ),
            )
            # 标签结构化表只在「本次真的带了标签」时重建：空标签=不更新（与上面
            # tags_json 的 coalesce 保持一致，否则会出现 tags_json 有值、asset_tags
            # 空表的劈叉）。显式清空标签走 sync_tags。
            if tags:
                conn.execute("delete from asset_tags where asset_id = ?", (item["id"],))
                conn.executemany(
                    "insert or ignore into asset_tags (asset_id, tag, repo_id) values (?,?,?)",
                    [(item["id"], t, item.get("repo_id") or "") for t in tags],
                )
    finally:
        conn.close()


def replace_asset(item: dict) -> None:
    """覆盖写：与 upsert_asset 的 coalesce 语义相反，空 prompt/description/tags 也如实落库。

    只给导入链的「同名覆盖」用（2026-11-16 用户定案：覆盖＝完全以这次拖入的文件为准）。
    `deleted_at` 一并清空——用户明确覆盖了这个文件名，记录必须回到可见区，
    否则会出现「盘上是新文件、列表里却在回收站」。其余调用方仍走 upsert_asset。
    提示词版本（2026-11-18）：覆盖改写 prompt ⇒ 旧值在同一事务里播种进版本真源
    （无历史时），新值成为当前版；同值不重复建版。首值（新插入的行）不建版。
    """
    tags = item.get("tags") or []
    if isinstance(tags, str):
        tags = [t for t in tags.split(",") if t.strip()]
    tags = [str(t).strip() for t in tags if str(t).strip()]
    new_prompt = str(item.get("prompt") or "")
    conn = get_connection()
    try:
        with conn:
            old = conn.execute("select prompt from assets where id = ?", (item["id"],)).fetchone()
            old_prompt = str(old["prompt"]) if old is not None else None
            prompt_state = (_read_field_state(conn, item["id"], "prompt")
                            if old is not None else None)
            conn.execute(
                """
                insert into assets (
                    id, repo_id, kind, media_type, source, image_url, thumb_url,
                    prompt, description, tags_json, template_name, model_name,
                    lora_names, created_at, deleted_at, source_url, source_meta, derived_from
                ) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                on conflict(id) do update set
                    repo_id=excluded.repo_id, kind=excluded.kind,
                    media_type=excluded.media_type, source=excluded.source,
                    image_url=excluded.image_url, thumb_url=excluded.thumb_url,
                    prompt=excluded.prompt, description=excluded.description,
                    tags_json=excluded.tags_json,
                    template_name=excluded.template_name, model_name=excluded.model_name,
                    lora_names=excluded.lora_names, created_at=excluded.created_at,
                    deleted_at=null,
                    -- 字节换了 ⇒ 旧向量作废，交语义索引队列按新行重建；
                    -- 抬 revised_at 作废在途嵌入的条件盖戳（否则旧向量被钉成「已索引」）
                    indexed_at=0,
                    revised_at=?,
                    source_url=excluded.source_url, source_meta=excluded.source_meta,
                    derived_from=excluded.derived_from
                """,
                (
                    item["id"], item.get("repo_id") or "", item.get("kind") or "generation",
                    item.get("media_type") or "image", item.get("source") or "",
                    item.get("image_url") or "", item.get("thumb_url") or "",
                    new_prompt, item.get("description") or "",
                    json.dumps(tags, ensure_ascii=False),
                    item.get("template_name") or "", item.get("model_name") or "",
                    item.get("lora_names") or "", int(item.get("created_at") or 0),
                    item.get("deleted_at"),
                    item.get("source_url") or "", item.get("source_meta") or "",
                    item.get("derived_from") or "[]",
                    _now_ms(),
                ),
            )
            conn.execute("delete from asset_tags where asset_id = ?", (item["id"],))
            if tags:
                conn.executemany(
                    "insert or ignore into asset_tags (asset_id, tag, repo_id) values (?,?,?)",
                    [(item["id"], t, item.get("repo_id") or "") for t in tags],
                )
            if prompt_state is not None:
                if old_prompt and not prompt_state["snapshots"]:
                    prompt_state, _ = field_snapshot_append(
                        prompt_state, old_prompt, label="覆盖导入前的原提示词")
                if (new_prompt or prompt_state["snapshots"]) \
                        and field_active_value(prompt_state) != new_prompt:
                    prompt_state, _ = field_snapshot_append(
                        prompt_state, new_prompt,
                        model=str(item.get("model_name") or ""), label="覆盖导入")
                    write_field_state_op(conn, item["id"], "prompt", prompt_state)
    finally:
        conn.close()


def update_prompt(doc_id: str, text: str) -> bool:
    """仅更新提示词（导入链「图同字节、txt 不同」专用，2026-11-20 用户定案）。

    写 prompt 列 + 版本快照 + 标待补索引在**同一事务**：旧值无历史时播种进版本真源、
    新值成为当前版（可切回）；抬 revised_at 作废在途嵌入的条件盖戳（语义同覆盖导入）。
    空文本 / 同值 / 资产不存在 ⇒ 不动，返回 False（幂等：不建版、不重嵌）。
    图文件、缩略图、标签、描述由调用方保证不动。返回是否真的改了。
    """
    new_prompt = str(text or "").strip()
    if not new_prompt:
        return False
    conn = get_connection()
    try:
        with conn:
            old = conn.execute("select prompt from assets where id = ?", (doc_id,)).fetchone()
            if old is None:
                return False
            old_prompt = str(old["prompt"] or "")
            if old_prompt == new_prompt:
                return False
            state = _read_field_state(conn, doc_id, "prompt")
            if state is not None:
                if old_prompt and not state["snapshots"]:
                    state, _ = field_snapshot_append(state, old_prompt, label="重拖更新前的原提示词")
                state, _ = field_snapshot_append(state, new_prompt, label="重拖更新")
                write_field_state_op(conn, doc_id, "prompt", state)
            conn.execute(
                "update assets set prompt = ?, indexed_at = 0, revised_at = ? where id = ?",
                (new_prompt, _now_ms(), doc_id),
            )
            return True
    finally:
        conn.close()


def upsert_from_generation(repo_id: str, metadata: dict, doc_id: str) -> None:
    """Chroma generation metadata → 主表（双写入口；键名沿用 metadata 真源）。"""
    meta = metadata or {}
    upsert_asset({
        "id": doc_id,
        "repo_id": meta.get("repo_id") or repo_id or "",
        "kind": meta.get("kind") or "generation",
        "media_type": meta.get("media_type") or "image",
        "source": meta.get("source") or "",
        "image_url": meta.get("image_url") or "",
        "thumb_url": meta.get("thumb_url") or "",
        "prompt": meta.get("prompt") or "",
        "description": meta.get("description") or "",
        "tags": [t for t in (meta.get("tags") or "").split(",") if t.strip()],
        "template_name": meta.get("template_name") or "",
        "model_name": meta.get("model_name") or "",
        "lora_names": meta.get("lora_names") or "",
        "created_at": int(meta.get("created_at") or 0),
        "source_url": meta.get("source_url") or "",
        "source_meta": meta.get("source_meta") or "",
        "derived_from": meta.get("derived_from") or "[]",
    })


def sync_tags(doc_id: str, tags: list[str]) -> bool:
    """标签改动同步（asset_tags 精确过滤 + FTS 重建由 upsert 触发）。"""
    conn = get_connection()
    try:
        with conn:
            row = conn.execute("select * from assets where id = ?", (doc_id,)).fetchone()
            if row is None:
                return False
            conn.execute(
                "update assets set tags_json = ? where id = ?",
                (json.dumps(tags, ensure_ascii=False), doc_id),
            )
            conn.execute("delete from asset_tags where asset_id = ?", (doc_id,))
            conn.executemany(
                "insert or ignore into asset_tags (asset_id, tag, repo_id) values (?,?,?)",
                [(doc_id, str(t).strip(), row["repo_id"]) for t in tags if str(t).strip()],
            )
        return True
    finally:
        conn.close()


def sync_description(doc_id: str, description: str) -> int | None:
    """写描述到主表并抬版本戳（描述进嵌入文本 ⇒ 必须作废在途嵌入的条件盖戳）。

    返回行当前 revised_at（供描述投影路径带戳条件盖）；行不存在返回 None。
    批量描述后台任务并发写：走 write_with_retry 兜 WAL 竞态。
    """
    stamp = _now_ms()

    def _op(conn):
        try:
            with conn:
                cur = conn.execute(
                    "update assets set description = ?, revised_at = ? where id = ?",
                    (description or "", stamp, doc_id),
                )
            return cur.rowcount > 0
        finally:
            conn.close()
    return stamp if write_with_retry(_op) else None


# ─────────────────── 标签版本（快照真源，2026-11-17） ───────────────────
# 语义（去重保序 / 新版即当前 / 删当前版回退最后一版）只有这一份实现：
# 主表路径与「主表未回填的旧库」Chroma 路径都调这里的纯函数，两侧不许各写一套。

def _snapshot_list(raw) -> list[dict]:
    """snapshots_json → list[dict]；损坏 JSON / 历史裸值一律当空，绝不抛。"""
    if isinstance(raw, list):
        return [s for s in raw if isinstance(s, dict)]
    try:
        parsed = json.loads(str(raw or "[]"))
    except (ValueError, TypeError):
        return []
    return [s for s in parsed if isinstance(s, dict)] if isinstance(parsed, list) else []


def active_tags(state: dict) -> list[str]:
    """当前版标签（没有快照 ⇒ 空表）。tags_json / asset_tags 都由它派生。"""
    active = str(state.get("active") or "")
    snap = next((s for s in state.get("snapshots") or [] if str(s.get("id")) == active), None)
    return [str(t) for t in (snap or {}).get("tags") or [] if str(t).strip()]


def snapshot_append(state: dict, tags: list[str], *, model: str = "",
                    label: str = "", keep_active: bool = False) -> tuple[dict, dict]:
    """追加一版 → (新 state, 新快照)。默认新版即当前；旧版保留可切回。

    `keep_active=True` 且已有当前版 ⇒ 新版只入库**并存**、当前版保持生效（2026-11-18
    批量打标「新建快照并存」：双模型对比期旧标签不被新跑顶掉）；没有可保留的当前版
    （首次打标）时新版照常成为当前——否则 state 的标签会落空。
    """
    clean = list(dict.fromkeys(str(t).strip() for t in tags if str(t).strip()))
    snap = {"id": uuid.uuid4().hex[:12], "tags": clean, "model": model,
            "label": label or "", "at": int(time.time())}
    prior = str(state.get("active") or "")
    active = prior if (keep_active and prior) else snap["id"]
    return {"snapshots": [*(state.get("snapshots") or []), snap], "active": active}, snap


def snapshot_activate(state: dict, snapshot_id: str) -> dict | None:
    """切到某一版；版本不存在返回 None。"""
    target = str(snapshot_id)
    if not any(str(s.get("id")) == target for s in state.get("snapshots") or []):
        return None
    return {"snapshots": list(state.get("snapshots") or []), "active": target}


def snapshot_remove(state: dict, snapshot_id: str) -> dict | None:
    """删一版；删的是当前版则回退到最后一版（全删则当前版为空）。版本不存在返回 None。"""
    target = str(snapshot_id)
    snaps = list(state.get("snapshots") or [])
    remaining = [s for s in snaps if str(s.get("id")) != target]
    if len(remaining) == len(snaps):
        return None
    active = str(state.get("active") or "")
    if active == target:
        active = str(remaining[-1].get("id")) if remaining else ""
    return {"snapshots": remaining, "active": active}


def ids_tagged_with(ids: list[str], model: str) -> list[str]:
    """ids 里已存在「同一 model 快照」的资产 id（同方式打过标，任意版本算数）。

    asset_tag_state 主表是唯一真源；无行/无快照/查询 model 为空 ⇒ 不算——空 model
    无法与历史快照可靠对齐，宁可多打一版也不误跳过。按入参顺序返回。
    """
    want = str(model or "").strip()
    if not ids or not want:
        return []
    clean = list(dict.fromkeys(str(i) for i in ids if str(i)))
    conn = get_connection()
    try:
        rows: list = []
        for chunk in _chunked(clean):   # 分片：整批预检可达上万 id（SQLite IN 参数上限）
            rows.extend(conn.execute(
                f"select asset_id, snapshots_json from asset_tag_state"
                f" where asset_id in ({_placeholders(chunk)})", chunk).fetchall())
    finally:
        conn.close()
    tagged = {
        str(r["asset_id"]) for r in rows
        if any(str(s.get("model") or "") == want for s in _snapshot_list(r["snapshots_json"]))
    }
    return [str(i) for i in ids if str(i) in tagged]


def tag_state(asset_id: str) -> dict | None:
    """取标签版本状态。**资产行不存在返回 None**——调用方据此回退向量库旧路径。"""
    conn = get_connection()
    try:
        row = conn.execute(
            "select s.snapshots_json, s.active from assets a"
            " left join asset_tag_state s on s.asset_id = a.id where a.id = ?",
            (asset_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"snapshots": _snapshot_list(row["snapshots_json"]),
            "active": str(row["active"] or "")}


def write_tag_state(asset_id: str, state: dict) -> bool:
    """写快照列表 + 当前版，并把当前版标签同步进 tags_json / asset_tags（同一事务）。"""
    snaps = list(state.get("snapshots") or [])
    active = str(state.get("active") or "")
    tags = active_tags(state)

    def _op(conn):
        try:
            with conn:
                row = conn.execute("select repo_id from assets where id = ?", (asset_id,)).fetchone()
                if row is None:
                    return False
                conn.execute(
                    "insert into asset_tag_state (asset_id, snapshots_json, active)"
                    " values (?,?,?) on conflict(asset_id) do update set"
                    " snapshots_json=excluded.snapshots_json, active=excluded.active",
                    (asset_id, json.dumps(snaps, ensure_ascii=False), active),
                )
                conn.execute("update assets set tags_json = ? where id = ?",
                             (json.dumps(tags, ensure_ascii=False), asset_id))
                conn.execute("delete from asset_tags where asset_id = ?", (asset_id,))
                conn.executemany(
                    "insert or ignore into asset_tags (asset_id, tag, repo_id) values (?,?,?)",
                    [(asset_id, t, row["repo_id"]) for t in tags],
                )
            return True
        finally:
            conn.close()
    return bool(write_with_retry(_op))


def migrate_tag_state(asset_id: str, snapshots: list[dict], active: str) -> bool:
    """存量迁移：把向量库里的历史快照搬进主表（**只在主表还没有版本行时写**）。

    幂等且不覆盖：主表一旦有版本行就是真源，迁移不得把用户新打的标签盖掉。
    标签不跟着改——当前版标签早已由 `_sync_asset_tags` 同步过。
    """
    if not snapshots:
        return False
    conn = get_connection()
    try:
        with conn:
            row = conn.execute("select 1 from assets where id = ?", (asset_id,)).fetchone()
            if row is None:
                return False
            cur = conn.execute(
                "insert or ignore into asset_tag_state (asset_id, snapshots_json, active)"
                " values (?,?,?)",
                (asset_id, json.dumps(snapshots, ensure_ascii=False), str(active or "")),
            )
        return cur.rowcount > 0
    finally:
        conn.close()


# ─────────────── 字段版本（提示词/视觉描述/GBC 场景图，2026-11-18） ───────────────
# 与标签快照同构的版本真源（asset_field_state 表）。activate/remove 语义与载荷形状
# 无关，直接复用 snapshot_activate / snapshot_remove；只有「建版」因载荷是任意 JSON
# 单独实现。铁律：**字段值必须跟当前版走**——写版本行与写 assets 列在同一事务
# （write_field_state），gbc_scene 的值在 asset_gbc 侧表由 gbc_store.restore 还原。

def field_snapshot_append(state: dict, value, *, model: str = "",
                          label: str = "", keep_active: bool = False) -> tuple[dict, dict]:
    """追加一版字段快照 → (新 state, 新快照)。默认新版即当前；旧版保留可切回。

    value 是任意 JSON 载荷（prompt/description 为字符串，gbc_scene 为 asset_gbc
    整行快照 dict）。keep_active 语义与 snapshot_append 一致：新版只入库并存、
    当前版保持生效；没有可保留的当前版时新版照常成为当前。
    """
    snap = {"id": uuid.uuid4().hex[:12], "value": value, "model": model,
            "label": label or "", "at": int(time.time())}
    prior = str(state.get("active") or "")
    active = prior if (keep_active and prior) else snap["id"]
    return {"snapshots": [*(state.get("snapshots") or []), snap], "active": active}, snap


def field_active_value(state: dict):
    """当前版载荷（没有当前版/版本不存在 ⇒ None）。字段当前值由它派生。"""
    active = str(state.get("active") or "")
    snap = next((s for s in state.get("snapshots") or [] if str(s.get("id")) == active), None)
    return (snap or {}).get("value")


def field_state(asset_id: str, field: str) -> dict | None:
    """取字段版本状态。**资产行不存在返回 None**（与 tag_state 同规）；无版本行是空态。"""
    conn = get_connection()
    try:
        return _read_field_state(conn, asset_id, field)
    finally:
        conn.close()


def _read_field_state(conn, asset_id: str, field: str) -> dict | None:
    """field_state 的事务体（供 replace_asset 等已持事务的写点在同一事务里复用）。"""
    row = conn.execute(
        "select s.snapshots_json, s.active from assets a"
        " left join asset_field_state s on s.asset_id = a.id and s.field = ?"
        " where a.id = ?",
        (field, asset_id),
    ).fetchone()
    if row is None:
        return None
    return {"snapshots": _snapshot_list(row["snapshots_json"]),
            "active": str(row["active"] or "")}


def write_field_state_op(conn, asset_id: str, field: str, state: dict) -> None:
    """版本行 upsert 的事务体（供 replace_asset / gbc_store.save 等已持事务的写点在同一事务里复用）。"""
    conn.execute(
        "insert into asset_field_state (asset_id, field, snapshots_json, active)"
        " values (?,?,?,?) on conflict(asset_id, field) do update set"
        " snapshots_json=excluded.snapshots_json, active=excluded.active",
        (asset_id, field,
         json.dumps(list(state.get("snapshots") or []), ensure_ascii=False),
         str(state.get("active") or "")),
    )


def write_field_state(asset_id: str, field: str, state: dict, *,
                      description: str | None = None,
                      prompt: str | None = None) -> int | None:
    """写字段版本行，并在**同一事务**里让字段值跟当前版走。

    description/prompt 非 None ⇒ 同时写 assets 对应列并抬 revised_at（这两个字段
    进嵌入文本，必须作废在途嵌入的条件盖戳，语义同 sync_description）；返回所用
    版本戳（供投影路径带戳条件盖）。gbc_scene 的值在 asset_gbc 侧表，由调用方
    （gbc_store.restore）自行还原。资产行不存在返回 None。
    """
    stamp = _now_ms()

    def _op(conn):
        try:
            with conn:
                row = conn.execute("select 1 from assets where id = ?", (asset_id,)).fetchone()
                if row is None:
                    return False
                write_field_state_op(conn, asset_id, field, state)
                if description is not None:
                    conn.execute(
                        "update assets set description = ?, revised_at = ? where id = ?",
                        (description, stamp, asset_id),
                    )
                if prompt is not None:
                    conn.execute(
                        "update assets set prompt = ?, revised_at = ? where id = ?",
                        (prompt, stamp, asset_id),
                    )
            return True
        finally:
            conn.close()
    return stamp if write_with_retry(_op) else None


# ─────────────────── 语义索引游标（2026-11-17） ───────────────────
# 向量库是可重建的派生索引：待补状态记在主表，重启/失败都不丢（旧版内存队列丢过 961 张）。

def mark_unindexed(doc_ids: list[str]) -> int:
    """标记待补向量（复活 / 投影失败），同语句抬版本戳作废在途嵌入的盖戳。"""
    ids = [i for i in dict.fromkeys(doc_ids) if i]
    if not ids:
        return 0
    conn = get_connection()
    try:
        with conn:
            cur = conn.execute(
                f"update assets set indexed_at = 0, revised_at = ? "
                f"where id in ({_placeholders(ids)})",
                [_now_ms(), *ids])
        return cur.rowcount
    finally:
        conn.close()


def mark_indexed(stamps: list[tuple[str, int]]) -> int:
    """条件盖戳「向量已就位」：仅当行 revised_at 仍等于取货时戳（嵌入成功 / 对账已有 doc）。

    取货→嵌入完成的窗口内行被覆盖导入/复活/改描述 ⇒ revised_at 已被抬走，本行盖不上、
    indexed_at 保持 0 ⇒ 下一轮按主表新内容重嵌。无条件盖戳会把在途旧向量钉成
    「已索引」且永不再补（2026-11-18 修，回归在 test_asset_truth_source.py）。
    返回实际盖上的行数。
    """
    pairs = [(str(i), int(t or 0)) for i, t in stamps if str(i)]
    if not pairs:
        return 0
    conn = get_connection()
    marked = 0
    try:
        with conn:
            for doc_id, revised_at in pairs:
                marked += conn.execute(
                    "update assets set indexed_at = ? where id = ? and revised_at = ?",
                    (_now_ms(), doc_id, revised_at),
                ).rowcount
        return marked
    finally:
        conn.close()


def index_stamps(doc_ids: list[str]) -> dict[str, int]:
    """行的当前版本戳（无行按 0）。条件盖戳的取货口：先取戳 → 写内容 → 带戳条件盖。"""
    ids = [i for i in dict.fromkeys(doc_ids) if i]
    out = {i: 0 for i in ids}
    if not ids:
        return out
    conn = get_connection()
    try:
        rows = conn.execute(
            f"select id, revised_at from assets where id in ({_placeholders(ids)})", ids
        ).fetchall()
        for row in rows:
            out[str(row["id"])] = int(row["revised_at"] or 0)
        return out
    finally:
        conn.close()


def count_unindexed() -> int:
    """待补索引的存活行数（启动自愈判缺口用）。"""
    conn = get_connection()
    try:
        return int(conn.execute(
            "select count(*) from assets where deleted_at is null and indexed_at = 0"
        ).fetchone()[0])
    finally:
        conn.close()


def pending_index_rows(limit: int) -> list[dict]:
    """取一批待补索引的存活行（新图优先）。回收站行不补——语义检索不该命中它们。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "select * from assets where deleted_at is null and indexed_at = 0"
            " order by created_at desc limit ?", (max(1, int(limit)),)
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def unindexed_ids() -> list[dict]:
    """全部待补索引行的 {id, repo_id, revised_at}（存在性对账用：只取三列，不搬正文）。"""
    conn = get_connection()
    try:
        rows = conn.execute(
            "select id, repo_id, revised_at "
            "from assets where deleted_at is null and indexed_at = 0"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def delete_rows(ids: list[str]) -> int:
    """硬删（prune/dedup 对账用——破损记录不进回收站）。分片删：id 数可上万。"""
    if not ids:
        return 0
    conn = get_connection()
    try:
        with conn:
            for chunk in _chunked([str(i) for i in ids if str(i)]):
                conn.execute(f"delete from assets where id in ({_placeholders(chunk)})", chunk)
                conn.execute(f"delete from asset_tags where asset_id in ({_placeholders(chunk)})", chunk)
                conn.execute(f"delete from asset_gbc where asset_id in ({_placeholders(chunk)})", chunk)
                conn.execute(
                    f"delete from asset_tag_state where asset_id in ({_placeholders(chunk)})", chunk)
                # 组成员随资产一起清：留着悬空 asset_id 会让组角标虚高（2026-11-16）
                conn.execute(
                    f"delete from asset_group_items where asset_id in ({_placeholders(chunk)})", chunk)
        return len(ids)
    finally:
        conn.close()


# ─────────────────────────── 回收站（P1-2） ───────────────────────────

def soft_delete(doc_id: str) -> bool:
    """置 deleted_at（幂等：已软删保留原时间）。"""
    conn = get_connection()
    try:
        with conn:
            cur = conn.execute(
                "update assets set deleted_at = coalesce(deleted_at, ?) where id = ?",
                (_now_ms(), doc_id),
            )
        return cur.rowcount > 0
    finally:
        conn.close()


def restore(doc_id: str) -> dict | None:
    """清 deleted_at 并返回该行（供调用方重建 Chroma 向量）；不存在返回 None。"""
    conn = get_connection()
    try:
        row = conn.execute("select * from assets where id = ?", (doc_id,)).fetchone()
        if row is None:
            return None
        with conn:
            conn.execute("update assets set deleted_at = null where id = ?", (doc_id,))
        return dict(row)
    finally:
        conn.close()


def purge(doc_id: str) -> bool:
    """彻底删除单条（回收站内）。"""
    return delete_rows([doc_id]) > 0


def clear_trash(repo_ids: list[str]) -> int:
    """清空回收站（可按仓库范围；空列表＝全部）。"""
    conn = get_connection()
    try:
        where = "deleted_at is not null"
        args: list = []
        if repo_ids:
            where += f" and repo_id in ({_placeholders(repo_ids)})"
            args = list(repo_ids)
        ids = [r["id"] for r in conn.execute(f"select id from assets where {where}", args)]
        with conn:
            for chunk in _chunked(ids):   # 分片：回收站全清可达上万 id（SQLite IN 参数上限）
                conn.execute(f"delete from assets where id in ({_placeholders(chunk)})", chunk)
                conn.execute(f"delete from asset_tags where asset_id in ({_placeholders(chunk)})", chunk)
                conn.execute(f"delete from asset_gbc where asset_id in ({_placeholders(chunk)})", chunk)
                conn.execute(
                    f"delete from asset_tag_state where asset_id in ({_placeholders(chunk)})", chunk)
                conn.execute(
                    f"delete from asset_group_items where asset_id in ({_placeholders(chunk)})", chunk)
        return len(ids)
    finally:
        conn.close()


# ─────────────────────────── 读取（P1-1 读路径） ───────────────────────────

def _scope_clause(repo_ids: list[str] | None, deleted: bool,
                  alias: str = "") -> tuple[str, list]:
    """作用域条件（存活/回收站 + 仓库范围）。alias 供 JOIN 查询限定列名防歧义。"""
    prefix = f"{alias}." if alias else ""
    state = "is not null" if deleted else "is null"
    clauses = [f"{prefix}deleted_at {state}"]
    args: list = []
    if repo_ids:
        clauses.append(f"{prefix}repo_id in ({_placeholders(repo_ids)})")
        args.extend(repo_ids)
    return " and ".join(clauses), args


def _group_clause(group_id: str = "", ungrouped: bool = False,
                  alias: str = "", group_ids: list[str] | None = None) -> tuple[str, list]:
    """资产组作用域（2026-11-16）：group_id 非空＝只看该组成员；ungrouped＝只看未归组。

    组视图是**独立范围**（组可跨仓库）⇒ 调用方此时不应再叠 repo_id 过滤，
    否则「仓库被删/改名后组里的图消失」。两者同时给时 group_id 优先。
    group_ids（组中组维护作用域）＝属于其中任一组；优先级排在单个 group_id 之后。
    """
    prefix = f"{alias}." if alias else ""
    if group_id:
        return (f"{prefix}id in (select asset_id from asset_group_items where group_id = ?)",
                [group_id])
    ids = [str(g) for g in (group_ids or []) if str(g)]
    if ids:
        return (f"{prefix}id in (select asset_id from asset_group_items "
                f"where group_id in ({_placeholders(ids)}))", ids)
    if ungrouped:
        return f"{prefix}id not in (select asset_id from asset_group_items)", []
    return "", []


def attach_group_paths(items: list[dict]) -> None:
    """就地给资产行附加 `group_id` / `group_path`（根→叶组名数组，如 ["炼丹素材","厚涂精致"]）。

    2026-11-18 首页「最近资产」合同：来源标签与点击落点以**组优先**——用户按组组织素材，
    图片虽落在某仓库/作品文件夹，展示与跳转都该认组（未归组才回落仓库·作品）。
    一资产至多一组（asset_group_items 以 asset_id 为冲突目标）；孤儿组引用（组已删）跳过；
    parent_id 链带深度上限防环。查询按页批量（两组小表），不改变行的既有键。
    """
    ids = [str(it.get("id") or "") for it in items if it.get("id")]
    if not ids:
        return
    conn = get_connection()
    try:
        memberships: dict = {}
        for chunk in _chunked(list(dict.fromkeys(ids))):   # 分片：limit=0 全量路径可上万
            memberships.update(conn.execute(
                f"select asset_id, group_id from asset_group_items"
                f" where asset_id in ({_placeholders(chunk)})", chunk,
            ).fetchall())
        if not memberships:
            return
        groups = {
            row["id"]: {"name": row["name"] or "", "parent_id": row["parent_id"] or ""}
            for row in conn.execute("select id, name, parent_id from asset_groups")
        }
        for it in items:
            gid = memberships.get(it["id"])
            if not gid or gid not in groups:
                continue
            path: list[str] = []
            cur: str | None = gid
            for _ in range(16):  # 深度上限=防环；组树正常远浅于 16
                node = groups.get(cur or "")
                if not node:
                    break
                path.append(node["name"])
                cur = node["parent_id"] or None
            path.reverse()
            it["group_id"] = gid
            it["group_path"] = path
    finally:
        conn.close()


def list_assets(repo_ids: list[str] | None, *, limit: int = 0, before_ts: int = 0,
                media_type: str = "", deleted: bool = False, offset: int = 0,
                group_id: str = "", ungrouped: bool = False,
                group_ids: list[str] | None = None) -> list[dict]:
    """列表（created_at 倒序）。limit=0 ⇒ 全量。

    deleted=True ⇒ 回收站视图（按 deleted_at 倒序）。
    offset>0 ⇒ 按偏移取（2026-10-19：分页条要显示「共 N 页」并直达任意页，
    光有 keyset 游标做不到——前端不知道总页数，也只能顺序翻）。
    group_id/ungrouped/group_ids ⇒ 资产组作用域（2026-11-16，见 `_group_clause`）。
    """
    where, args = _scope_clause(repo_ids, deleted)
    gwhere, gargs = _group_clause(group_id, ungrouped, group_ids=group_ids)
    if gwhere:
        where += " and " + gwhere
        args.extend(gargs)
    if media_type:
        where += " and media_type = ?"
        args.append(media_type)
    if before_ts > 0:
        where += " and created_at < ?"
        args.append(int(before_ts))
    order = "deleted_at desc" if deleted else "created_at desc"
    sql = f"select * from assets where {where} order by {order}"
    if limit > 0:
        sql += " limit ?"
        args.append(int(limit))
        if offset > 0:
            # SQLite 要求 offset 必须跟在 limit 后面（无 limit 的 offset 用 `limit -1`）
            sql += " offset ?"
            args.append(int(offset))
    conn = get_connection()
    try:
        return [_row_to_item(row) for row in conn.execute(sql, args)]
    finally:
        conn.close()


def tag_stats(repo_ids: list[str] | None) -> list[dict]:
    """标签→数量（只统计存活记录），降序。"""
    where, args = _scope_clause(repo_ids, deleted=False, alias="a")
    conn = get_connection()
    try:
        rows = conn.execute(
            f"""
            select t.tag as tag, count(*) as count
            from asset_tags t join assets a on a.id = t.asset_id
            where {where}
            group by t.tag order by count desc, t.tag asc
            """,
            args,
        ).fetchall()
        return [{"tag": r["tag"], "count": r["count"]} for r in rows]
    finally:
        conn.close()


_FTS_TOKEN = re.compile(r"[A-Za-z0-9_\-]+|[\u4e00-\u9fff]+")


def _fts_query(text: str) -> str:
    """把自由文本收拾成安全 FTS5 查询（词项加引号、空格＝AND）；无可用词返回空串。"""
    tokens = _FTS_TOKEN.findall(text or "")
    return " ".join(f'"{t}"' for t in tokens)


def search_assets(repo_ids: list[str] | None, *, q: str = "", tags: tuple[str, ...] | list[str] = (),
                  media_type: str = "", limit: int = 0, before_ts: int = 0,
                  deleted: bool = False, group_id: str = "",
                  ungrouped: bool = False) -> list[dict]:
    """结构化搜索（P1-3）：FTS5 全文 + LIKE 兜底 + asset_tags 精确 AND。

    - tags 多个 = AND（每张图都要带齐这些标签）；
    - q 同时命中的两种渠道：FTS5（英文标签/词，游标级快）OR LIKE（中文子串兜底）；
    - 语义检索不在这里——`/rag/search-generations` 仍走 Chroma hybrid，二者可并存。
    - group_id/ungrouped：组作用域（2026-11-16）——组内搜索不得漏到别处/别组。
    """
    where, args = _scope_clause(repo_ids, deleted)
    gwhere, gargs = _group_clause(group_id, ungrouped, alias="assets")
    if gwhere:
        where += " and " + gwhere
        args.extend(gargs)
    if media_type:
        where += " and media_type = ?"
        args.append(media_type)
    tag_list = [str(t).strip() for t in (tags or []) if str(t).strip()]
    if tag_list:
        where += (
            f" and (select count(*) from asset_tags at"
            f" where at.asset_id = assets.id and at.tag in ({_placeholders(tag_list)})) = ?"
        )
        args.extend(tag_list)
        args.append(len(tag_list))
    text = (q or "").strip()
    if text:
        fts = _fts_query(text)
        like = f"%{text}%"
        if fts:
            where += (
                " and (rowid in (select rowid from assets_fts where assets_fts match ?)"
                " or prompt like ? or description like ? or tags_json like ?)"
            )
            args.extend([fts, like, like, like])
        else:
            where += " and (prompt like ? or description like ? or tags_json like ?)"
            args.extend([like, like, like])
    if before_ts > 0:
        where += " and created_at < ?"
        args.append(int(before_ts))
    order = "deleted_at desc" if deleted else "created_at desc"
    sql = f"select * from assets where {where} order by {order}"
    if limit > 0:
        sql += " limit ?"
        args.append(int(limit))
    conn = get_connection()
    try:
        return [_row_to_item(row) for row in conn.execute(sql, args)]
    finally:
        conn.close()


def get_row(doc_id: str) -> dict | None:
    """取单行（含 deleted_at，供回收站端点判定）；不存在返回 None。"""
    conn = get_connection()
    try:
        row = conn.execute("select * from assets where id = ?", (doc_id,)).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


_EXPORT_COLUMNS = (
    "id", "repo_id", "kind", "media_type", "source", "image_url", "prompt",
    "description", "tags_json", "template_name", "model_name", "lora_names",
    "created_at", "source_url", "source_meta", "derived_from",
)


def iter_export_rows() -> list[dict]:
    """全量存活行的**写入形状**记录（键 == `upsert_asset` 入参），供跨设备导出。

    与 `list_assets` 的 camel 读侧契约刻意不同形：导出目标是「导入端能直接 upsert」，
    两侧同形才不会在往返里丢字段。不带 `thumb_url`（派生层属本机，导入端自己发现）、
    不带 `deleted_at`（回收站不进包，见 `_write_asset_index`）。
    """
    conn = get_connection()
    try:
        rows = conn.execute(
            f"select {', '.join(_EXPORT_COLUMNS)} from assets"
            " where deleted_at is null order by created_at desc"
        ).fetchall()
    finally:
        conn.close()
    out: list[dict] = []
    for row in rows:
        item = dict(row)
        item["tags"] = _json_list(item.pop("tags_json"))
        out.append(item)
    return out


def count_assets(repo_ids: list[str] | None = None, *, deleted: bool | None = None,
                 media_type: str = "", group_id: str = "", ungrouped: bool = False) -> int:
    """计数（deleted=None ⇒ 全部，含回收站）。读路径回退判定用（0 = 未回填）。

    media_type 与 list_assets 同口径（2026-10-19：媒体筛选下推后，分页条的
    「共 N 页」必须按过滤后的数量算，否则会出现「共 10 页但内容只有一页」的假页）。
    group_id/ungrouped：与 list_assets 同口径（组视图的 total 才对得上）。
    """
    clauses: list[str] = []
    args: list = []
    if deleted is not None:
        clauses.append("deleted_at is not null" if deleted else "deleted_at is null")
    if repo_ids:
        clauses.append(f"repo_id in ({_placeholders(repo_ids)})")
        args.extend(repo_ids)
    gwhere, gargs = _group_clause(group_id, ungrouped)
    if gwhere:
        clauses.append(gwhere)
        args.extend(gargs)
    if media_type:
        clauses.append("media_type = ?")
        args.append(media_type)
    where = (" where " + " and ".join(clauses)) if clauses else ""
    conn = get_connection()
    try:
        return int(conn.execute(f"select count(*) from assets{where}", args).fetchone()[0])
    finally:
        conn.close()


# ────────────────── 资产库文件夹摘要（2026-11-16） ──────────────────
#
# 资产库默认按「仓库 → 小仓库 → 图」浏览（像文件夹）。文件夹卡片要两样东西：
# 张数 + 最新一张的封面。逐仓库拉全量列表再数（旧口子，千图库 = 几十次全量请求）
# 撑不住，这里一次 SQL 出全量摘要。
#
# 口径：**只为「未归组」的资产计数/取封面**——组把图从仓库文件夹里「转移」走了，
# 文件夹角标必须等于点进去看到的张数（否则角标 N、里面 M < N）。

def _folder_latest_sql(scope_sql: str) -> str:
    """取每仓库最新一张可作封面的图（窗口函数一次算完，不做 correlated subquery）。

    封面只认「图」或「有缩略图的视频」：音频/无缩略图视频当封面会渲染成破图。
    """
    return f"""
        select * from (
            select a.*, row_number() over (
                partition by a.repo_id order by a.created_at desc
            ) as rn
            from assets a
            where a.deleted_at is null and {scope_sql}
              and (a.media_type = 'image' or a.thumb_url <> '')
              and a.id not in (select asset_id from asset_group_items)
        ) where rn = 1
    """


def folder_summaries(repo_ids: list[str]) -> dict[str, dict]:
    """每个仓库的「未归组资产」张数 + 最新封面（一次查询）。

    `grouped` = 已转移到组的张数：组是移动语义，文件夹里看不到它们；带上这个数
    前端才能在「0 张」的文件夹上说明「图在组里」，避免看起来像数据丢了。
    """
    ids = [str(r) for r in repo_ids if str(r)]
    if not ids:
        return {}
    ph = _placeholders(ids)
    conn = get_connection()
    try:
        counts = {
            row["repo_id"]: int(row["n"])
            for row in conn.execute(
                f"""select a.repo_id as repo_id, count(*) as n from assets a
                    where a.deleted_at is null and a.repo_id in ({ph})
                      and a.id not in (select asset_id from asset_group_items)
                    group by a.repo_id""",
                ids,
            )
        }
        grouped = {
            row["repo_id"]: int(row["n"])
            for row in conn.execute(
                f"""select a.repo_id as repo_id, count(*) as n
                    from asset_group_items i join assets a on a.id = i.asset_id
                    where a.deleted_at is null and a.repo_id in ({ph})
                    group by a.repo_id""",
                ids,
            )
        }
        latest = {
            row["repo_id"]: row
            for row in conn.execute(
                _folder_latest_sql(f"a.repo_id in ({ph})"), ids)
        }
    finally:
        conn.close()
    out: dict[str, dict] = {}
    for repo_id in ids:
        row = latest.get(repo_id)
        out[repo_id] = {
            "count": counts.get(repo_id, 0),
            "grouped": grouped.get(repo_id, 0),
            "latest": ({
                "url": row["image_url"],
                "thumbUrl": _fresh_thumb_url(row["thumb_url"], row["image_url"]),
                "mediaType": row["media_type"] or "image",
                "created_at": int(row["created_at"] or 0),
            } if row is not None else None),
        }
    return out


# ─────────────────────────── 资产组（2026-11-16） ───────────────────────────
#
# 组的真源在本表；不落盘、不改 image_url、不进仓库注册表。
# 一张图最多归一个组（`asset_group_items.asset_id` 主键）⇒「转移到组」是移动，
# 不是多集合打标；「移出组」＝删成员行，图回到所属仓库文件夹。

def list_groups() -> list[dict]:
    """全部组（新建时间倒序）+ 成员数 + 最新封面（口径同文件夹：只认可渲染的封面）。

    `parent_id` 空＝顶层组；非空＝组中组（父组 id）。成员的计数/封面只算直属，
    子树折叠由前端按 parent_id 做（与仓库父子口径一致）。
    `repo_ids`＝直属成员所在仓库（去重、按组内最早成员排序，只算未软删）：
    供导入选组时解析物理存放仓库，优先存回组里已有图所在的仓库。
    """
    conn = get_connection()
    try:
        groups = [dict(row) for row in conn.execute(
            "select id, name, parent_id, repo_id, created_at from asset_groups "
            "order by created_at desc, name asc")]
        counts = {
            row["group_id"]: int(row["n"])
            for row in conn.execute(
                """select i.group_id as group_id, count(*) as n
                   from asset_group_items i join assets a on a.id = i.asset_id
                   where a.deleted_at is null
                   group by i.group_id""")
        }
        latest: dict[str, dict] = {}
        for row in conn.execute(
            """select * from (
                   select i.group_id as gid, a.image_url as image_url, a.thumb_url as thumb_url,
                          a.media_type as media_type, a.created_at as created_at,
                          row_number() over (partition by i.group_id
                                             order by a.created_at desc) as rn
                   from asset_group_items i join assets a on a.id = i.asset_id
                   where a.deleted_at is null and (a.media_type = 'image' or a.thumb_url <> '')
               ) where rn = 1"""
        ):
            latest[row["gid"]] = row
        # 成员所在仓库（去重、按组内最早成员排序）：导入选组时据此解析物理存放仓库，
        # 避免「组的图在 A 仓库、却按最近使用存进 B 仓库」堆出跨仓库重复副本。
        repos_by_group: dict[str, list[str]] = {}
        for row in conn.execute(
            """select i.group_id as group_id, a.repo_id as repo_id
               from asset_group_items i join assets a on a.id = i.asset_id
               where a.deleted_at is null and a.repo_id <> ''
               group by i.group_id, a.repo_id
               order by i.group_id, min(a.created_at)"""
        ):
            repos_by_group.setdefault(row["group_id"], []).append(row["repo_id"])
    finally:
        conn.close()
    out: list[dict] = []
    for group in groups:
        row = latest.get(group["id"])
        out.append({
            "id": group["id"],
            "name": group["name"],
            "parent_id": group["parent_id"] or "",
            "repo_id": group["repo_id"] or "",
            "created_at": int(group["created_at"] or 0),
            "count": counts.get(group["id"], 0),
            "repo_ids": repos_by_group.get(group["id"], []),
            "latest": ({
                "url": row["image_url"],
                "thumbUrl": _fresh_thumb_url(row["thumb_url"], row["image_url"]),
                "mediaType": row["media_type"] or "image",
                "created_at": int(row["created_at"] or 0),
            } if row is not None else None),
        })
    return out


def group_name_taken(name: str, parent_id: str = "", exclude_id: str = "",
                     repo_id: str = "") -> bool:
    """同父级、同归属仓库下同名组判定（大小写不敏感；重命名时排除自身）。

    组中组同名只看兄弟层（与仓库文件夹一致）：A/喜欢 与 B/喜欢 可共存。
    顶层组按归属仓库分区（2026-11-25）：anima/素材 与 作品B/素材 是两组、互不冲突；
    `repo_id` 空＝根目录的全局组，同样只与同为空者比较。
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "select id from asset_groups "
            "where lower(name) = lower(?) and parent_id = ? and repo_id = ? and id <> ?",
            (name, parent_id or "", repo_id or "", exclude_id),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def insert_group(group_id: str, name: str, created_at: int, parent_id: str = "",
                 repo_id: str = "") -> None:
    conn = get_connection()
    try:
        with conn:
            conn.execute(
                "insert into asset_groups (id, name, parent_id, repo_id, created_at) "
                "values (?,?,?,?,?)",
                (group_id, name, parent_id or "", repo_id or "", int(created_at)),
            )
    finally:
        conn.close()


def rename_group(group_id: str, name: str) -> bool:
    conn = get_connection()
    try:
        with conn:
            cur = conn.execute(
                "update asset_groups set name = ? where id = ?", (name, group_id))
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_group(group_id: str) -> dict[str, int]:
    """删组：释放成员关系（返回释放张数），子组上升到被删组的父级（不跟着陪葬）。

    图本身不动（回所属仓库文件夹）；组中组是分层分类，删中间层不该连带删内容。
    """
    conn = get_connection()
    try:
        with conn:
            row = conn.execute(
                "select parent_id from asset_groups where id = ?", (group_id,)).fetchone()
            parent = (row["parent_id"] if row is not None else "") or ""
            count_row = conn.execute(
                "select count(*) from asset_group_items where group_id = ?", (group_id,)).fetchone()
            released = int(count_row[0]) if count_row is not None else 0
            cur = conn.execute(
                "update asset_groups set parent_id = ? where parent_id = ?", (parent, group_id))
            reparented = max(0, cur.rowcount)
            conn.execute("delete from asset_group_items where group_id = ?", (group_id,))
            conn.execute("delete from asset_groups where id = ?", (group_id,))
        return {"released": released, "reparented": reparented}
    finally:
        conn.close()


def group_subtree_ids(group_id: str) -> list[str]:
    """组自身 + 全部后代组 id（组中组；带环防护，坏数据不会死循环）。"""
    if not group_id:
        return []
    conn = get_connection()
    try:
        rows = conn.execute("select id, parent_id from asset_groups").fetchall()
    finally:
        conn.close()
    children: dict[str, list[str]] = {}
    for row in rows:
        children.setdefault(row["parent_id"] or "", []).append(row["id"])
    out: list[str] = []
    seen: set[str] = set()
    queue = [group_id]
    while queue:
        gid = queue.pop(0)
        if not gid or gid in seen:
            continue
        seen.add(gid)
        out.append(gid)
        queue.extend(children.get(gid, []))
    return out


def asset_ids_in_groups(group_ids: list[str], repo_id: str = "") -> set[str]:
    """属于这些组（不含子树展开，调用方先用 `group_subtree_ids`）的资产 id。

    repo_id 非空时顺带按仓库收窄——视觉索引逐仓库取条目，避免一次 IN 上千个 id。
    """
    ids = [str(g) for g in (group_ids or []) if str(g)]
    if not ids:
        return set()
    sql = (f"select asset_id from asset_group_items where group_id in ({_placeholders(ids)})")
    args: list = list(ids)
    if repo_id:
        sql += " and asset_id in (select id from assets where repo_id = ?)"
        args.append(repo_id)
    conn = get_connection()
    try:
        return {row["asset_id"] for row in conn.execute(sql, args)}
    finally:
        conn.close()


def repo_ids_of_groups(group_ids: list[str]) -> list[str]:
    """这些组（含子树请先展开）成员所在仓库（去重；组视图不依赖前端仓库注册表）。"""
    ids = [str(g) for g in (group_ids or []) if str(g)]
    if not ids:
        return []
    conn = get_connection()
    try:
        rows = conn.execute(
            f"""select distinct a.repo_id as repo_id
                from asset_group_items i join assets a on a.id = i.asset_id
                where i.group_id in ({_placeholders(ids)}) and a.repo_id <> ''""",
            ids,
        ).fetchall()
        return [row["repo_id"] for row in rows]
    finally:
        conn.close()


def move_assets(asset_ids: list[str], group_id: str) -> int:
    """把资产移到组（group_id 空＝移出组，回到所属仓库文件夹）。

    - 只认真实存在的资产 id（回收站里的也算：恢复后仍在同一组，符合直觉）；
    - upsert 成员行 ⇒ 从 A 组转 B 组是一步（asset_id 主键冲突即改归属）；
    - 组存在性由调用方（服务层）先校验，这里不重复查。
    """
    ids = [str(a) for a in asset_ids if str(a)]
    if not ids:
        return 0
    conn = get_connection()
    try:
        existing = {row["id"] for row in conn.execute(
            f"select id from assets where id in ({_placeholders(ids)})", ids)}
        ids = [a for a in ids if a in existing]
        if not ids:
            return 0
        with conn:
            if group_id:
                conn.executemany(
                    """insert into asset_group_items (asset_id, group_id, added_at)
                       values (?,?,?)
                       on conflict(asset_id) do update set
                           group_id = excluded.group_id, added_at = excluded.added_at""",
                    [(a, group_id, _now_ms()) for a in ids],
                )
            else:
                conn.execute(
                    f"delete from asset_group_items where asset_id in ({_placeholders(ids)})", ids)
        return len(ids)
    finally:
        conn.close()
