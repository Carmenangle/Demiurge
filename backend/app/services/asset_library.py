"""资产库门面：列表/分页/结构化搜索/打标解析/回收站恢复/后台补任务的业务编排。

2026-10-24 审计中期项：自 routers/rag.py 下沉——路由只留 wire 模型与 HTTP 状态映射，
读路径策略（主表↔向量库回退）、分页口径、两段式反推解析规则（前后端唯一真源）、
后台任务循环统一在此。错误语义：AssetMissing→404、TaggerUnavailable→503、
ValueError→400、RuntimeError→500/503（按端点），由路由映射。
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid

from app.services import asset_store, gbc_tagger, rag_store, repo_meta
from app.services.rag_backend import EmbedConfig

_log = logging.getLogger("uvicorn.error")


class AssetMissing(LookupError):
    """资产条目不存在（路由映射 404）。"""


class GroupMissing(LookupError):
    """资产库组不存在（路由映射 404）。2026-11-16。"""


class TaggerUnavailable(RuntimeError):
    """打标模型未安装（路由映射 503，detail 附下载/放置指引）。"""


def asset_db_empty() -> bool:
    """主表尚未回填（0 行）⇒ 读路径回退 Chroma（旧行为）。

    升级瞬间不能让资产列表变空：未跑 scripts/backfill_asset_db.py 时以向量库为准；
    主表异常同样回退（列表绝不 500）。
    """
    try:
        return asset_store.count_assets() == 0
    except Exception:  # noqa: BLE001 [EXC-保留] 主表不可用一律回退（列表绝不 500）
        return True


def export_asset_records() -> list[dict]:
    """资产元数据全量（跨设备导出）：主表非空走 SQLite，否则走 Chroma。

    判定必须复用 `asset_db_empty`——它就是列表页 `list_generations_page` 用的同一口径；
    各写一份会漂移，而本机现状正是「主表 0 行、账本全在 Chroma」（只读主表就导出为空）。
    向量库不可用（chromadb 缺失/目录损坏）⇒ 空账本：导出照常成功，不阻断整包。
    """
    if not asset_db_empty():
        return asset_store.iter_export_rows()
    try:
        return rag_store.iter_export_rows()
    except Exception:  # noqa: BLE001 [EXC-保留] 读不到向量库时导出空资产，不抛给用户
        return []


# 画师标记 `@//画师名/`（ComfyUI「反推动漫」工作流里 DanbooruGallery 的画师串写法）
_ARTIST_MARK = re.compile(r"^@//(.+?)/+$")


def parse_tagged_text(text: str) -> tuple[list[str], str]:
    """两段式反推文本 →（标签列表, 描述段）——与 ComfyUI「反推动漫」工作流同构。

    工作流最终产物（PromptStashPassthrough）＝
        masterpiece, score_9, year 2025, highres, safe, 1girl, liduke, @//liduke/, ...
        <空行>
        A single girl with blonde hair ... against a stark white background.

    解析规则（单一真源，前后端不得各写一份）：
    - 按**空行**切段：第一段是标签行，其余全部拼回＝描述段；
    - 标签按英文逗号/中文逗号/顿号/分号/换行切分，去引号去空白；
    - `@//画师名/` 折成 `画师名`（同一画师裸名已存在则不重复，避免存两份）；
    - 去重保序（大小写不敏感）。
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return [], ""
    parts = re.split(r"\n\s*\n", raw, maxsplit=1)
    head = parts[0]
    description = parts[1].strip() if len(parts) > 1 else ""
    tags: list[str] = []
    seen: set[str] = set()

    def push(value: str) -> None:
        value = value.strip().strip("\"'“”‘’")
        if not value:
            return
        artist = _ARTIST_MARK.match(value)
        if artist:
            value = artist.group(1).strip()
        key = value.lower()
        if key in seen:
            return
        seen.add(key)
        tags.append(value)

    for token in re.split(r"[,，、;；\n]+", head):
        push(token)
    # 护栏：模型没按两段式输出（只给了一整句描述、没有逗号）⇒ 不把整句话塞成标签
    if len(tags) == 1 and len(tags[0].split()) >= 8:
        merged = head if not description else f"{head}\n\n{description}"
        return [], merged.strip()
    return tags, description


def _row_tags(row: dict) -> list[str]:
    """主表 tags_json → 标签列表（兼容裸逗号串/损坏 JSON）。"""
    raw = row.get("tags_json") or "[]"
    try:
        data = json.loads(raw) if isinstance(raw, str) else list(raw)
        if isinstance(data, list):
            return [str(t) for t in data if str(t).strip()]
    except (ValueError, TypeError):
        pass
    return [t.strip() for t in str(raw).split(",") if t.strip()]


def _fallback_search_chroma(repo_ids: list[str], *, cfg: EmbedConfig, q: str,
                            tags: list[str], media_type: str, before_ts: int) -> list[dict]:
    """主表未回填时的结构化搜索兜底（内存过滤；仅升级过渡期用，与 FTS5 同语义）。"""
    merged: list[dict] = []
    for rid in repo_ids:
        merged.extend(rag_store.list_generations(rid, cfg, before_ts=before_ts))
    wanted = [t.strip() for t in tags if t.strip()]
    text = (q or "").strip().lower()
    out: list[dict] = []
    for it in merged:
        if media_type and it.get("mediaType") != media_type:
            continue
        if wanted and not all(t in (it.get("tags") or []) for t in wanted):
            continue
        if text:
            hay = "\n".join([
                it.get("prompt") or "", it.get("description") or "",
                ",".join(it.get("tags") or []),
            ]).lower()
            if text not in hay:
                continue
        out.append(it)
    out.sort(key=lambda d: d.get("created_at", 0), reverse=True)
    return out


def list_generations_page(repo_id: str, repo_ids: list[str], *, cfg: EmbedConfig,
                          limit: int, before_ts: int, offset: int,
                          media_type: str, group_id: str = "",
                          ungrouped: bool = False) -> dict[str, object]:
    """列出生成记录（P1-1 读路径）：主表已回填走 SQLite（repo 范围+分页+媒体类型单查询），
    未回填回退向量库旧行为。limit>0 时分页（created_at 倒序）：响应带 has_more 与
    **total**（keyset=before_ts / offset 两种游标）；total 与 items 同口径（都按
    media_type 过滤后的计数）；向量库路径不计数 ⇒ 0＝未知，前端退回「虚拟下一页」。
    limit=0 时全量返回、has_more=False，行为与改造前一致。

    group_id/ungrouped（2026-11-16）：资产库文件夹/组视图。
    - group_id 非空 ⇒ **不叠仓库范围**（组可跨仓库；仓库删了组里的图也不该消失）；
    - ungrouped ⇒ 仓库文件夹视图，只列未归组的图（与文件夹角标同口径）。
    """
    fetch = limit + 1 if limit > 0 else 0
    media = media_type if media_type in ("image", "video", "audio") else ""
    # 组作用域是独立范围：组视图里 repo_ids 只用于别的维护动作，不参与过滤
    scope: list[str] | None = None if group_id else (repo_ids or [repo_id])
    items: list[dict] | None = None
    total = 0
    if not asset_db_empty():
        if before_ts > 0:
            items = asset_store.list_assets(
                scope, limit=fetch, before_ts=before_ts, media_type=media,
                group_id=group_id, ungrouped=ungrouped)
        else:
            items = asset_store.list_assets(
                scope, limit=fetch, offset=offset, media_type=media,
                group_id=group_id, ungrouped=ungrouped)
        try:
            total = asset_store.count_assets(
                scope, deleted=False, media_type=media, group_id=group_id, ungrouped=ungrouped)
        except Exception:  # noqa: BLE001 [EXC-保留] 计数失败不该让列表 500（total=0 ⇒ 前端退回虚拟页）
            total = 0
    if items is None:
        # 回退（主表尚未回填）：沿用向量库路径，行为与改造前一致。
        # 组数据只存在主表（组成员关系不在 Chroma）⇒ 组视图此时只能空；ungrouped 无组可排，按原样。
        if group_id:
            items = []
        elif repo_ids:
            items = rag_store.list_generations_multi(
                repo_ids, cfg, limit=fetch, before_ts=before_ts)
        else:
            items = rag_store.list_generations(
                repo_id, cfg, limit=fetch, before_ts=before_ts)
        total = 0   # 向量库路径不计数 ⇒ 0＝未知，前端退回「虚拟下一页」
    has_more = limit > 0 and len(items) > limit
    if has_more:
        items = items[:limit]
    asset_store.attach_group_paths(items)
    return {"items": items, "has_more": has_more, "total": total}


def search_assets_page(repo_id: str, repo_ids: list[str], *, cfg: EmbedConfig, q: str,
                       tags: list[str], media_type: str, limit: int,
                       before_ts: int, group_id: str = "",
                       ungrouped: bool = False) -> dict[str, object]:
    """结构化搜索：FTS5 全文 + asset_tags 精确 AND + LIKE 兜底（中文子串）。

    与 Chroma hybrid 语义检索（/search-generations）**并存**，不是二选一：
    标签/chips/关键词走这里，语义开关走那里。主表未回填时走内存兜底。
    group_id/ungrouped：文件夹/组视图内搜索不得漏到视图外（2026-11-16）。
    """
    scope: list[str] | None = None if group_id else (repo_ids or [repo_id])
    fetch = limit + 1 if limit > 0 else 0
    if asset_db_empty():
        items = _fallback_search_chroma(
            scope or [], cfg=cfg, q=q, tags=tags, media_type=media_type, before_ts=before_ts)
        if group_id:
            items = []   # 组只存在主表；主表未回填时组一定为空
    else:
        items = asset_store.search_assets(
            scope, q=q, tags=tags, media_type=media_type,
            limit=fetch, before_ts=before_ts, group_id=group_id, ungrouped=ungrouped,
        )
    has_more = limit > 0 and len(items) > limit
    if has_more:
        items = items[:limit]
    return {"items": items, "has_more": has_more}


def tag_stats(repo_ids: list[str], cfg: EmbedConfig) -> dict[str, object]:
    """聚合仓库集合的标签→图片数量（按量降序），供加标签/搜索的输入补全。

    主表已回填 ⇒ SQLite 聚合（asset_tags 索引）；否则回退 Chroma 全量扫。
    """
    if not asset_db_empty():
        return {"items": asset_store.tag_stats(repo_ids)}
    return {"items": rag_store.tag_stats(repo_ids, cfg)}


def restore_asset(asset_id: str, repo_id: str, cfg: EmbedConfig) -> dict[str, object]:
    """从回收站恢复：**先重建向量、成功后才清 deleted_at**。

    顺序刻意如此：嵌入失败则保持回收站态（可重试），绝不出现「列表有、语义搜不到」
    的半状态。旧版随机 uuid 记录恢复后 id 变为 gen-<sha1>，顺手清掉旧空壳行。
    """
    row = asset_store.get_row(asset_id)
    if row is None:
        raise AssetMissing("回收站里没有这条记录")
    if row.get("deleted_at") is None:
        return {"ok": True, "already": True, "id": asset_id}
    repo = row.get("repo_id") or repo_id
    if not (cfg.base_url or cfg.model_dir):
        # wire 未带嵌入配置（脚本/后端自发调用）⇒ 读运行态真源，避免重建向量报缺协议
        cfg = rag_store.embed_config_from_state()
    derived_raw = row.get("derived_from") or "[]"
    try:
        derived = json.loads(derived_raw) if isinstance(derived_raw, str) else list(derived_raw)
        if not isinstance(derived, list):
            derived = []
    except (ValueError, TypeError):
        derived = []
    try:
        rag_store.index_generation(
            repo, cfg,
            prompt=row.get("prompt") or "",
            tags=",".join(_row_tags(row)),
            image_url=row.get("image_url") or "",
            created_at=int(row.get("created_at") or 0),
            description=row.get("description") or "",
            template_name=row.get("template_name") or "",
            model_name=row.get("model_name") or "",
            lora_names=row.get("lora_names") or "",
            media_type=row.get("media_type") or "image",
            derived_from=derived,
            source=row.get("source") or "",
            source_url=row.get("source_url") or "",
            source_meta=row.get("source_meta") or "",
        )
    except Exception as exc:  # noqa: BLE001 - 重建向量失败：保持回收站态，可重试
        raise RuntimeError(f"恢复失败（重建向量出错）：{exc}") from exc
    new_id = rag_store.generation_doc_id(repo, row.get("image_url") or "")
    if new_id != asset_id:
        asset_store.delete_rows([asset_id])
    asset_store.restore(new_id)
    return {"ok": True, "id": new_id}


def generate_thumbs(repo_id: str, repo_ids: list[str], cfg: EmbedConfig) -> dict[str, object]:
    """为仓库历史资产补生成缩略图（P0-2），登记为后台任务（jobs）显示 X/N 进度。
    只处理本机静态图；远程/裂图跳过。幂等可重跑；读路径有 thumb_url_if_ready 兜底
    发现，无需回写元数据（避免重嵌）。"""
    from app.services import jobs, thumbnail_store

    repo_ids = repo_ids or [repo_id]
    per_repo_items = {rid: rag_store.list_generations(rid, cfg) for rid in repo_ids}
    total = sum(
        1 for items in per_repo_items.values() for it in items
        if thumbnail_store.local_path_of_url(str(it.get("image_url") or "")) is not None
    )
    job = jobs.create("thumbnails", f"补缩略图（{len(repo_ids)} 仓库）", total)
    try:
        generated = skipped = 0
        for items in per_repo_items.values():
            for item in items:
                if jobs.should_cancel(job.id):
                    break
                path = thumbnail_store.local_path_of_url(str(item.get("image_url") or ""))
                if path is None:          # 远程/裂图：不计入 total，也不 tick
                    skipped += 1
                    continue
                if thumbnail_store.ensure_thumb(path) is None:
                    skipped += 1
                else:
                    generated += 1
                jobs.tick(job.id)
        jobs.finish(job.id, "cancelled" if jobs.should_cancel(job.id) else "done")
        return {"ok": True, "generated": generated, "skipped": skipped, "job_id": job.id}
    except Exception as exc:  # noqa: BLE001
        jobs.finish(job.id, "failed", str(exc))
        raise RuntimeError(f"补缩略图失败：{exc}") from exc


def _tag_target(asset_id: str, repo_id: str, cfg: EmbedConfig) -> dict:
    """打标链的目标条目：**主表优先**（2026-11-17），返回 GenLike 形状。

    此前五条链一律 `rag_store.list_generations` 全量 dump 向量库再找 id ⇒ 导入图
    （向量由后台补：可能还没补到、嵌入不可用、旧版重启丢批次）明明在列表里，
    点反推却报「资产不存在」。向量库只是派生索引，不该决定资产存不存在。
    主表没有这条（未回填的旧库）才回退向量库**单条**读。
    """
    row = asset_store.get_row(asset_id)
    if row is not None:
        return asset_store._row_to_item(row)
    item = rag_store.generation_row(asset_id, repo_id, cfg)
    if item is None:
        raise AssetMissing("资产不存在")
    return item


def wd14_tag_asset(asset_id: str, repo_id: str, cfg: EmbedConfig) -> dict[str, object]:
    """对单条资产跑 WD14 反推打标（P0-3），结果合并进 tags（不动原有标签）。

    仅支持本机留存图片（远程图取不到字节）；模型未安装抛 TaggerUnavailable（路由映射
    503 并附下载指引）。
    """
    from app.services import thumbnail_store, wd14_tagger

    if not wd14_tagger.model_available():
        raise TaggerUnavailable(
            "WD14 模型未安装：请将 model.onnx 与 selected_tags.csv 放到 "
            "data/models/wd14-tagger/（HF: SmilingWolf/wd-swinv2-tagger-v3）")
    item = _tag_target(asset_id, repo_id, cfg)
    path = thumbnail_store.local_path_of_url(str(item.get("image_url") or ""))
    if path is None:
        raise ValueError("仅支持本机留存图片（远程图取不到字节）")
    tags = wd14_tagger.reverse_tags(path)
    existing = list(item.get("tags") or [])
    merged = list(dict.fromkeys([*existing, *tags]))[:32]
    rag_store.set_doc_tags(asset_id, repo_id, cfg, merged)
    return {"ok": True, "added": [t for t in tags if t not in existing], "total": len(merged)}


def tag_asset_with(asset_id: str, repo_id: str, model: str,
                   cfg: EmbedConfig, keep_active: bool = False) -> dict[str, object]:
    """按指定打标器对单条资产反推打标（合并进 tags，不动原有）。可插拔，见 tagger_registry。

    `model` 可以是 spec id，也可以是家族名（`wd14` / `pixai`）。
    `keep_active=True` ⇒ 新快照只并存、已有当前版保持生效（批量「新建快照并存」）。
    """
    from app.services import tagger_registry, thumbnail_store

    spec = tagger_registry.resolve(model)
    if not tagger_registry.model_available(spec):
        hint = tagger_registry.install_hint(spec)
        raise TaggerUnavailable(
            f"打标模型未安装：{spec.name}（请放到 {spec.dir}{'；' + hint if hint else ''}）")
    item = _tag_target(asset_id, repo_id, cfg)
    path = thumbnail_store.local_path_of_url(str(item.get("image_url") or ""))
    if path is None:
        raise ValueError("仅支持本机留存图片（远程图取不到字节）")
    tags = [name for name, _score in tagger_registry.predict(spec.id, path)]
    snap = rag_store.add_tag_snapshot(asset_id, repo_id, cfg, tags,
                                      model=spec.id, label=spec.name,
                                      keep_active=keep_active)
    if snap is None:
        raise ValueError("无法写入标签快照（条目被锁定或不存在）")
    return {"ok": True, "model": spec.id, "snapshot_id": snap["id"],
            "tags": snap["tags"], "total": len(snap["tags"])}


def describe_from_tags(asset_id: str, repo_id: str, cfg: EmbedConfig,
                       *, model_dir: str | None = None) -> dict[str, object]:
    """已有标签 → TIPO → 自然语描述（第 130 刀）。

    输入源＝**资产当前标签**（不重新打标、不碰场景图、不花云端钱）。给「已经打好标签的
    资产补一段能直接读的描述」用。与 GBC 失败兜底的区别：这是**用户主动要文段**，
    所以 TIPO 不可用 / 没产出时**明确报错**，不拿机械清单冒充自然语；
    写入会**覆盖**现有 `description`（用户的意图就是重写它）。
    """
    from app.services import tipo_captioner

    item = _tag_target(asset_id, repo_id, cfg)
    tags = [str(tag).strip() for tag in (item.get("tags") or []) if str(tag).strip()]
    if not tags:
        raise ValueError("该资产还没有标签：先用 WD14 / PixAI 打标，再回来生成描述")
    if not tipo_captioner.tipo_model_available(model_dir):
        raise TaggerUnavailable(
            "TIPO 模型未安装：把 KBlueLeaf/TIPO-200M 的七件放到 "
            f"{tipo_captioner.tipo_model_dir()}（依赖见 backend/requirements-tipo.txt）")
    text, source = tipo_captioner.fallback_caption(
        tags, mechanical=gbc_tagger.caption_from_tags(tags), model_dir=model_dir)
    if source != "tipo" or not text.strip():
        raise ValueError("TIPO 未产出可用文段（判违规或推理失败）；原描述未改动")
    if not rag_store.set_generation_description(asset_id, repo_id, cfg, text, model="tipo"):
        raise ValueError("描述写入失败（资产记录不存在或不可写）")
    return {"ok": True, "description": text, "source": source,
            "tags": len(tags), "model": "tipo"}


def _save_fallback_description(asset_id: str, repo_id: str, cfg: EmbedConfig,
                               text: str) -> bool:
    """GBC 没产出时的兜底文段 → 资产 `description`（**仅在为空时写**）。

    第 129 刀：用户定案「GBC 被驳回才换 TIPO，纯凭标签写文段」 ⇒ 文段要落得下来，
    否则用户手里依旧什么都没有。**不覆盖已有描述**（VLM 写过的更贴图）。
    写入失败只留痕、不抛——不能把 502 变成另一种错。
    """
    value = (text or "").strip()
    if not value:
        return False
    try:
        item = _tag_target(asset_id, repo_id, cfg)
        if str(item.get("description") or "").strip():
            return False
        return bool(rag_store.set_generation_description(asset_id, repo_id, cfg, value))
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 兜底文段写失败不阻断原 502
        _log.warning("GBC 兜底文段写入失败 id=%s: %s", asset_id, exc)
        return False


def gbc_tag_asset(asset_id: str, repo_id: str, *,
                  runtime: gbc_tagger.GbcRuntime, vlm_base_url: str, vlm_model: str,
                  vlm_api_key: str, vlm_proxy: str = "", cfg: EmbedConfig,
                  tagger: str | None = None, keep_active: bool = False,
                  reuse_active: bool = False) -> dict[str, object]:
    """GBC 场景图打标：本地打标器标签 → 种子描述 → 实体/关系图 + MOSS 布局 JSON。

    `tagger` 指定出标签的引擎（spec id 或家族名 `wd14` / `pixai`；空＝默认 WD14）。
    两条线并肩：WD14 快（448² 单图 1 s 级），PixAI 慢（1008² 单图十几秒）但词表大、
    画师/角色/版权/风格分桶更全。
    与本地打标同样走「本机留存图片 + 新建标签快照」；图本身落 `asset_gbc` 侧表
    （一次跑几分钟，重开详情不该再跑一遍）。GBC 环境/权重缺失抛 GbcUnavailable。
    `keep_active=True` ⇒ 新快照只并存、已有当前版保持生效（批量「新建快照并存」）。
    `reuse_active=True`（2026-11-18 用户定案「GBC 复用现有标签」）⇒ **不重新打标、不新建
    标签快照**：直接拿资产当前标签（＝上方生效快照）当物体真源，只跑 GBC 构图。省的就是
    「已经 WD14/PixAI 打过一遍、点 GBC 又打一遍」那遍推理；仍按 general 桶过滤（词表类别
    查表，不推理），角色名/作品名/画风不进场景图。无标签时报错提示先打标。
    种子描述的**物体清单只由标签决定**（视觉模型不参与「图里有什么」）：主路径恒为
    `gbc_tagger.caption_from_tags`（机械拼装），TIPO 只在 GBC 没产出时兜一段文段
    （无构图，写 description + 进错误详情），见下面的 fallback 分支。
    """
    from app.services import gbc_store, tagger_registry, thumbnail_store, tipo_captioner

    spec = tagger_registry.resolve(tagger)
    if not reuse_active and not tagger_registry.model_available(spec):
        hint = tagger_registry.install_hint(spec)
        raise TaggerUnavailable(
            f"打标模型未安装：GBC 路线仍需本地打标器出标签"
            f"（{spec.name} → {spec.dir}{'；' + hint if hint else ''}）")
    item = _tag_target(asset_id, repo_id, cfg)
    path = thumbnail_store.local_path_of_url(str(item.get("image_url") or ""))
    if path is None:
        raise ValueError("仅支持本机留存图片（远程图取不到字节）")

    # 只要 general 桶：角色名/作品名/画风不是画面物体。PixAI 的 character(8308)/copyright(2460)/
    # style(4917) 词表又大又准，混进种描述会凭空长出实体与框（WD14 同口径，只是它这几类很少命中）。
    if reuse_active:
        # 复用当前标签（＝上方生效快照），不重新推理。快照只存名字不存分 ⇒ 一律记 1.0
        # （它们本就是打标时过线留下的），门槛照常按家族取，全部过线。general 桶用词表类别
        # 查表过滤（与 predict(categories=(0,)) 同口径，只读 CSV 不上 GPU）；词表读不到就不过滤。
        current = [str(t).strip() for t in (item.get("tags") or []) if str(t).strip()]
        if not current:
            raise ValueError(
                "该资产还没有标签：先用 WD14 / PixAI 打标，再生成场景图"
                "（GBC 复用现有标签，不重新打标）")
        try:
            cats = tagger_registry.engine_of(spec).tag_categories(spec.dir)
        except Exception:  # noqa: BLE001 词表读不到就不过滤（退回老行为，别让复用整条挂）
            cats = {}
        scored = [(name, 1.0) for name in current if cats.get(name, 0) == 0]
    else:
        scored = tagger_registry.predict(spec.id, path, categories=(0,))[:gbc_tagger.MAX_TAGS]
    # 种子描述只写标签里真有的物体（VLM 写描述会添剑/标题、把泳衣写成比基尼，
    # 2026-11-07 实锤）。门槛与 GBC 的 tag_threshold 同源：按打标器家族的 general 阈值
    # （WD14 0.35 / PixAI 0.17），否则一家的标签会被另一家的门槛全挡掉。
    threshold = tagger_registry.seed_threshold(spec)
    object_tags = [name for name, score in scored if score >= threshold]
    tag_scores = {name: score for name, score in scored}
    # POV / 对方身体入画：肢体词是部位词，进不了种子描述也排不进顶层名额 ⇒ 置顶**一条**部位候选。
    # 2026-11-19 起候选不再固定为 hand：体位点明「从后面」时提案对方下腹（belly），
    # 只有 sex/hetero 没点位时不提案（动作由 caption 承载）。只出一条是硬约束：引擎的
    # `register` 只在跨 wave 合并，同一 wave 的两个 region 不去重（2026-11-18 实测 3 个重叠
    # 手部实体）。
    boost = gbc_tagger.boost_candidates(tag_scores)
    mechanical = gbc_tagger.caption_from_tags(object_tags, proxies=boost)
    if not mechanical:
        raise ValueError(
            f"{spec.name} 没有识别出可用于 GBC 的物体标签（只有场景/身体/姿态标签），"
            "无法驱动场景图：" + "、".join(name for name, _score in scored[:12]))
    # 主路径的种子描述**只用标签机械拼装**：GBC 靠名词逐字落成实体，TIPO 会改写词形
    # （实测覆盖率 0.00–0.09）⇒ 不参与这条链（2026-11-16 用户定案）。
    try:
        graph = gbc_tagger.run_one(
            image_path=path, caption=mechanical,
            tags={**tag_scores, **boost},
            rt=runtime,
            vlm_base_url=vlm_base_url, vlm_model=vlm_model,
            vlm_api_key=vlm_api_key, vlm_proxy=vlm_proxy, key=asset_id,
            tag_threshold=threshold,
        )
    except (gbc_tagger.GbcFailed, gbc_tagger.GbcUnavailable) as exc:
        # 第 129 刀：GBC 被驳回 / 没生成 ⇒ 换 TIPO 兜底——**纯凭标签写一段文段，
        # 不做构图分析**（没有实体框，也就不存在落词要求）。文段写进 description
        # （仅当为空，不覆盖用户已有描述）并带进错误详情，前端可直接看到/复制。
        text, source = tipo_captioner.fallback_caption(
            object_tags, mechanical=mechanical)
        _save_fallback_description(asset_id, repo_id, cfg, text)
        # 前端 toast 直接显示 detail ⇒ 只带前 80 字，完整文段在资产描述里
        preview = text if len(text) <= 80 else text[:80].rstrip() + "…"
        raise type(exc)(
            f"{exc}｜已按标签生成兜底文段（无构图，来源 {source}），见资产描述：{preview}"
        ) from exc
    # 空跑不得覆盖好数据（2026-11-18 真机：gemma4 thinking 默认开，引擎默认 512 输出预算
    # 被思考 tokens 烧光 ⇒ 解析不出描述 ⇒ 0 实体"成功" ⇒ 有实体有布局的旧场景图被整行清掉）。
    # 本轮 0 实体而存档里已有实体 ⇒ 判失败（502）、不写任何东西——没有实体的标签快照毫无价值。
    entities = [v for v in graph.get("vertices") or [] if v.get("label") == "entity"]
    prior = gbc_store.get(asset_id)
    prior_entities = [v for v in ((prior or {}).get("graph") or {}).get("vertices") or []
                      if v.get("label") == "entity"]
    if not entities and prior_entities:
        raise gbc_tagger.GbcFailed(
            "本轮 GBC 没有产出实体（常见原因：视觉模型思考 tokens 烧光输出预算，回复解析不出）"
            "——已保留原有场景图与官方布局，本次不写入任何数据；重试或换视觉模型再跑")
    tags = [name for name, _score in scored]
    # 代理词只进「给布局模型看的词表」与 to_moss，不进标签快照：快照是打标器的真实产出，
    # 掺进派生词会污染后续按标签的描述/嵌入与用户可见的标签列表。
    engine_tags = [*tags, *(name for name in boost if name not in tags)]
    moss = gbc_tagger.to_moss(graph, tags=engine_tags)
    moss_draft = gbc_tagger.to_moss(graph, draft=True, tags=engine_tags)
    gbc_store.save(asset_id, repo_id, graph=graph, moss=moss, moss_draft=moss_draft, engine={
        "exe": runtime.exe, "sam3_dir": runtime.sam3_dir, "embed_dir": runtime.embed_dir,
        "device": runtime.device, "max_top_level": runtime.max_top_level,
        "vlm_model": vlm_model, "caption": mechanical.strip(),
        # 主路径种子描述恒为机械拼装（TIPO 只在失败分支兜底，不进这张图）
        "caption_source": "mechanical",
        "tagger": spec.id, "elapsed_s": graph.get("_elapsed_s") or 0,
        "tags": engine_tags,
        # 置顶的手部提案（POV 肢体）：留痕便于审计「哪条不是打标器原分」
        "pov_boost": boost,
        # 中途 VLM 掉线（fault.taken）留痕：图可能有实体但残缺，供审计与告警
        "vlm_faults": graph.get("_faults") or [],
    })
    # 复用模式不新建标签快照（上方生效快照就是真源，再存一版只是重复）；其余照旧。
    snap = None if reuse_active else rag_store.add_tag_snapshot(
        asset_id, repo_id, cfg, tags, model="gbc", label="GBC 场景图",
        keep_active=keep_active)
    faults = graph.get("_faults") or []
    warnings: list[str] = []
    if faults:
        warnings.append(f"{len(faults)} 处视觉调用失败，场景图可能不完整，建议重试"
                        f"（{'；'.join(str(f) for f in faults)}）")
    if not snap and not reuse_active:
        warnings.append("标签快照未写入（条目被锁定）——场景图已保存")
    return {
        "ok": True,
        "model": "gbc",
        "snapshot_id": snap["id"] if snap else "",
        "tags": snap["tags"] if snap else tags,
        "total": len(snap["tags"]) if snap else len(tags),
        "outline": gbc_tagger.outline(graph),
        "elapsed_s": graph.get("_elapsed_s") or 0,
        "warning": "；".join(warnings),
    }


#: 官方布局排队等待上限：批量打标逐张跑时不该被挤掉，但也不能无限等（前端 300s 就放弃）。
_MOSS_QUEUE_WAIT_S = 240.0


def moss_layout_asset(asset_id: str, *, vlm_base_url: str, vlm_model: str,
                      vlm_api_key: str, vlm_proxy: str = "", hint: str = "") -> dict[str, object]:
    """已存 GBC 场景图 → 官方完整布局（style/cast/逐项描述由视觉模型写，几何用 GBC 的）。

    读图走 `assets` 主表（不需要嵌入配置）；布局回存 `asset_gbc.moss_layout_json`，
    详情面板下次打开直接取，不重复跑模型。没有场景图时先让用户跑 GBC（400）。
    """
    import time

    from app.services import (asset_store, gbc_store, layout_audit, moss_layout, scene_brief,
                              thumbnail_store, vlm_queue)

    saved = gbc_store.get(asset_id)
    if saved is None or not (saved.get("graph") or {}).get("vertices"):
        raise ValueError("这张图还没有 GBC 场景图：先跑一次 GBC 打标再生成官方布局")
    if not moss_layout.skeleton(saved["graph"]):
        raise ValueError(
            "这张图的 GBC 场景图没有实体（items 为空）：打标器没有识别出可用物体标签，"
            "换一张主体更清晰的图重跑 GBC，再生成官方布局")
    row = asset_store.get_row(asset_id)
    if row is None:
        raise AssetMissing("资产不存在")
    path = thumbnail_store.local_path_of_url(str(row.get("image_url") or ""))
    if path is None:
        raise ValueError("仅支持本机留存图片（远程图取不到字节）")
    if not (vlm_base_url or "").strip() or not (vlm_model or "").strip():
        raise moss_layout.MossLayoutUnavailable(
            "MOSS 官方布局需要一个视觉大模型：请先在「设置 → 模型」配置 VLM")

    engine_tags = (saved.get("engine") or {}).get("tags")
    tags = engine_tags if isinstance(engine_tags, list) else asset_store.tags_of_row(row)
    started = time.monotonic()
    # 整图观察（2026-11-18）：GBC 是对象优先的链路，「谁碰谁/观者身体从哪入画/哪里被裁」
    # 没有实体可挂 ⇒ 先跑一次全图视觉描述，只作文字依据（不产生实体、不产生坐标）。
    # 失败即降级（返回 None），主链照常走标签提示——它是增强项，不是新单点。
    # 只给图，不给标签：观察必须独立，标签对账在 classify() 里用代码做
    scene = scene_brief.classify(
        scene_brief.describe(path, base_url=vlm_base_url, api_key=vlm_api_key,
                             model=vlm_model, proxy=vlm_proxy), tags)
    # 排队（2026-11-18）：批量打标 / 详情页自动弥补 / 手动重试同时进来时，先来先跑；
    # 并发挤模型只会彼此拖慢并一起超时。等太久就明确报「前面还有几个」，不静默占位。
    try:
        with vlm_queue.moss_gate.slot(wait_s=_MOSS_QUEUE_WAIT_S, what="官方布局生成"):
            written = moss_layout.write(
                saved["graph"], path, base_url=vlm_base_url, api_key=vlm_api_key,
                model=vlm_model, proxy=vlm_proxy, hint=hint, tags=tags, scene=scene,
            )
    except vlm_queue.GateTimeout as exc:
        raise moss_layout.MossLayoutFailed(str(exc)) from exc
    warnings = written.pop("_warnings", []) if isinstance(written, dict) else []
    payload = moss_layout.compose(saved["graph"], written, tags=tags)
    payload["model"] = vlm_model
    payload["elapsed_s"] = round(time.monotonic() - started, 1)
    # 整图观察留痕：`unlisted` 是「标签漏了什么」的探针；`warnings` 是「文字与画面观察冲突」。
    # `fixes`/`checks` 是确定性对账（2026-11-19 S1）：方位词与自己的框相反时**按框改写**
    # （几何是唯一真源，S1b）；归属/身份类没有可判定的正确答案，只记录不改写。
    # `fallbacks` 是 GBC 兜底稿：它们由 layout_gap 判「没写」并触发重生成，既不判方位也不改写，
    # 否则等式判据被破坏（凭空造 gap / 把真 gap 抹掉）。
    fallbacks = moss_layout.fallback_captions(saved["graph"], tags)
    fixes = layout_audit.fix_positions(payload, saved["graph"], fallback_texts=fallbacks)
    payload["scene"] = scene or {}
    payload["audit"] = {
        "warnings": warnings,
        "checks": layout_audit.audit(payload, saved["graph"], tags=tags, scene=scene,
                                     fallback_texts=fallbacks),
        "fixes": fixes,
    }
    # 场景图在生成途中被删/回滚 ⇒ 这一行已经不在，布局写不进去。必须报失败，
    # 不能返回 ok：否则前端把「没保存的布局」当成功显示，用户还以为已经生成好了。
    if not gbc_store.save_layout(asset_id, payload):
        raise moss_layout.MossLayoutFailed(
            "GBC 场景图已被删除或回滚，本次官方布局未保存；请重跑场景图再生成布局")
    _sync_active_gbc_version(asset_id, payload)
    return {"ok": True, **payload}


def _sync_active_gbc_version(asset_id: str, layout: dict) -> None:
    """官方布局生成后同步进**当前版**场景图快照——否则切走版本再切回来，布局会被
    快照里的旧值（重跑建版当时还没有布局）顶掉。语义同 sync_active_snapshot_tags
    （手工改动同步进当前版标签快照）。"""
    state = asset_store.field_state(asset_id, "gbc_scene")
    if state is None or not state.get("snapshots"):
        return
    active = str(state.get("active") or "")
    new_state = {
        "snapshots": [
            {**s, "value": {**(s.get("value") or {}), "moss_layout": layout}}
            if str(s.get("id")) == active and isinstance(s.get("value"), dict) else s
            for s in state["snapshots"]
        ],
        "active": active,
    }
    asset_store.write_field_state(asset_id, "gbc_scene", new_state)


def save_tag_text(asset_id: str, repo_id: str, *, text: str, model: str, label: str,
                  save_description: bool, cfg: EmbedConfig,
                  keep_active: bool = False) -> dict[str, object]:
    """两段式反推落库：标签行 → 新标签快照；描述段 → 资产描述（重建语义索引）。

    视觉推理由前端发起（wire 透传对话模型配置），后端只做**解析 + 落库**，切分规则
    单一真源 = parse_tagged_text；快照/描述写入也只有这一份实现。
    `keep_active=True` ⇒ 新快照只并存、已有当前版保持生效（批量「新建快照并存」）。
    """
    tags, description = parse_tagged_text(text)
    if not tags:
        raise ValueError("没有解析出标签：第一段应为逗号分隔的 tag 行（第二段描述用空行分隔）")
    snap = rag_store.add_tag_snapshot(asset_id, repo_id, cfg, tags, model=model, label=label,
                                      keep_active=keep_active)
    if snap is None:
        raise ValueError("无法写入标签快照（条目被锁定或不存在）")
    saved_description = False
    if save_description and description:
        saved_description = rag_store.set_generation_description(
            asset_id, repo_id, cfg, description, model=model,
        )
    return {
        "ok": True,
        "snapshot_id": snap["id"],
        "tags": snap["tags"],
        "total": len(snap["tags"]),
        "description": description if saved_description else "",
        "saved_description": saved_description,
    }


# ─────────── 字段版本（提示词/视觉描述/GBC 场景图，2026-11-18） ───────────
# 与标签快照（2026-10-17 定案「每次反推存一版可切回」）同构的版本机制：写入钩子在
# set_generation_description / replace_asset / gbc_store.save 里自动建版，这里只做
# 读 bundle 与「切版/删版 + 字段值跟着走」的值副作用。字段值与版本态必须一致：
# description/prompt 与 assets 列同事务（asset_store.write_field_state），
# gbc_scene 由 gbc_store.restore 整行还原。

_FIELD_VERSION_FIELDS = ("prompt", "description", "gbc_scene")


def list_asset_snapshots(asset_id: str, repo_id: str, cfg: EmbedConfig) -> dict[str, object]:
    """详情页版本 bundle：标签 + 提示词/描述/GBC 场景图四个字段的版本状态一次带回。

    打开详情时前端只发这一条请求；没有版本历史的字段给空态。标签复用标签快照
    读路径（真源主表、未回填旧库回退 Chroma 元数据）。
    """
    bundle: dict[str, object] = {
        "tags": rag_store.list_tag_snapshots(asset_id, repo_id, cfg),
    }
    for field in _FIELD_VERSION_FIELDS:
        state = asset_store.field_state(asset_id, field) or {"snapshots": [], "active": ""}
        if field == "gbc_scene":
            # wire 上不带几十 KB 的 graph 原文：换成详情面板同构的视图（graph → outline）
            state = {**state, "snapshots": [
                {**s, "value": _gbc_version_view(s["value"])}
                if isinstance(s.get("value"), dict) else s
                for s in state["snapshots"]]}
        bundle[field] = {"snapshots": state["snapshots"], "active": state["active"]}
    return bundle


def _gbc_version_view(payload: dict) -> dict[str, object]:
    """场景图版本载荷 → 详情面板 SavedGbc 形视图（/gbc-graph 同构：graph 摘掉、换 outline）。"""
    from app.services import gbc_tagger

    return {
        "ok": True,
        "moss_layout": payload.get("moss_layout") or {},
        "engine": payload.get("engine") or {},
        "created_at": int(payload.get("created_at") or 0),
        "outline": gbc_tagger.outline(payload.get("graph") or {}),
    }


def activate_field_snapshot(asset_id: str, repo_id: str, cfg: EmbedConfig,
                            field: str, snapshot_id: str) -> dict[str, object] | None:
    """把某字段切到某一版：版本态与字段值一起走，值副作用按字段分派。

    - description：写列同事务 + 向量重嵌（描述进嵌入文本，投影语义同保存描述）；
    - prompt：写列同事务 + mark_unindexed（交语义索引队列按新值重嵌）；
    - gbc_scene：gbc_store.restore 整行还原（图/MOSS/官方布局/引擎一起回去）。
    返回 `{field, value, snapshots, active}`（gbc_scene 的 value 是 SavedGbc 形视图）；
    资产或版本不存在返回 None（端点 404）。
    """
    from app.services import gbc_store

    state = asset_store.field_state(asset_id, field)
    if state is None:
        return None
    new = asset_store.snapshot_activate(state, snapshot_id)
    if new is None:
        return None
    if field == "gbc_scene":
        payload = asset_store.field_active_value(new)
        if not isinstance(payload, dict):
            return None
        gbc_store.restore(asset_id, repo_id, payload)
        asset_store.write_field_state(asset_id, field, new)
        return {"field": field, "value": _gbc_version_view(payload),
                "snapshots": new["snapshots"], "active": new["active"]}
    text = str(asset_store.field_active_value(new) or "")
    if field == "description":
        stamp = asset_store.write_field_state(asset_id, field, new, description=text)
        if stamp is not None:
            rag_store.project_description(asset_id, repo_id, cfg, text, stamp=stamp)
    else:   # prompt
        stamp = asset_store.write_field_state(asset_id, field, new, prompt=text)
        if stamp is not None:
            # 提示词进嵌入文本；标记待补交语义索引队列按新值重嵌（语义同覆盖导入）
            asset_store.mark_unindexed([asset_id])
    return {"field": field, "value": text,
            "snapshots": new["snapshots"], "active": new["active"]}


def delete_field_snapshot(asset_id: str, repo_id: str, cfg: EmbedConfig,
                          field: str, snapshot_id: str) -> dict[str, object] | None:
    """删某字段的一版快照；删的是当前版 ⇒ 字段值回退到最后一版，全删 ⇒ 清空字段
    （description/prompt 置空、gbc_scene 删 asset_gbc 行），与标签快照同规。

    返回更新后的 `{field, value, snapshots, active}`；资产或版本不存在返回 None。
    """
    from app.services import gbc_store

    state = asset_store.field_state(asset_id, field)
    if state is None:
        return None
    new = asset_store.snapshot_remove(state, snapshot_id)
    if new is None:
        return None
    if field == "gbc_scene":
        payload = asset_store.field_active_value(new)
        if isinstance(payload, dict):
            gbc_store.restore(asset_id, repo_id, payload)
            value: object = _gbc_version_view(payload)
        else:
            gbc_store.drop(asset_id)
            value = None
        asset_store.write_field_state(asset_id, field, new)
        return {"field": field, "value": value,
                "snapshots": new["snapshots"], "active": new["active"]}
    text = str(asset_store.field_active_value(new) or "")
    if field == "description":
        stamp = asset_store.write_field_state(asset_id, field, new, description=text)
        if stamp is not None:
            rag_store.project_description(asset_id, repo_id, cfg, text, stamp=stamp)
    else:   # prompt
        stamp = asset_store.write_field_state(asset_id, field, new, prompt=text)
        if stamp is not None:
            asset_store.mark_unindexed([asset_id])
    return {"field": field, "value": text,
            "snapshots": new["snapshots"], "active": new["active"]}


def index_visual_generations(repo_id: str, repo_ids: list[str],
                             cfg: EmbedConfig, group_id: str = "") -> dict[str, object]:
    """为仓库图片建立独立视觉向量索引。

    登记为**后台任务**（jobs），前端「后台活动」面板轮询 /jobs 显示 X/N 进度条；
    支持 repo_ids 多仓库一次跑（聚合出一个 1/157 的总进度）；分块编码、可协作式取消。
    group_id 非空 ⇒ **组视图作用域**：组内 + 全部子组的图（不叠仓库范围，仓库从
    组成员反查——组可跨仓库，前端仓库注册表里未必有它）。
    """
    from app.services import jobs, visual_asset_index

    group_ids = asset_store.group_subtree_ids(group_id) if group_id else []
    if group_ids:
        repo_ids = asset_store.repo_ids_of_groups(group_ids)
        title = "视觉索引（当前组）"
    else:
        repo_ids = repo_ids or [repo_id]
        title = f"视觉索引（{len(repo_ids)} 仓库）"
    try:
        per_repo_items = {rid: rag_store.list_generations(rid, cfg) for rid in repo_ids}
        if group_ids:
            per_repo_items = {
                rid: [it for it in items
                      if str(it.get("id") or "") in asset_store.asset_ids_in_groups(group_ids, rid)]
                for rid, items in per_repo_items.items()
            }
        total = sum(visual_asset_index.count_indexable(items) for items in per_repo_items.values())
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"视觉索引不可用：{exc}") from exc

    job = jobs.create("visual_index", title, total)
    try:
        indexed = skipped = 0
        for rid, items in per_repo_items.items():
            if jobs.should_cancel(job.id):
                break
            r = visual_asset_index.index_items(
                rid, items, on_progress=lambda n: jobs.tick(job.id, n),
            )
            indexed += int(r.get("indexed") or 0)
            skipped += int(r.get("skipped") or 0)
        jobs.finish(job.id, "cancelled" if jobs.should_cancel(job.id) else "done")
        return {"ok": True, "indexed": indexed, "skipped": skipped, "job_id": job.id}
    except Exception as exc:  # noqa: BLE001
        jobs.finish(job.id, "failed", str(exc))
        raise RuntimeError(f"视觉索引不可用：{exc}") from exc


def describe_missing_assets(repo_ids: list[str], vlm: dict, hint: str, concurrency: int,
                            cfg: EmbedConfig, group_id: str = "") -> dict[str, object]:
    """批量补视觉描述（后台任务，立即返回 job_id）。

    图片从本机磁盘直读（不绕后端代理 URL → dataURI 那一圈）；GET /jobs 轮询可得 X/N，
    「后台活动」面板显示进度条，可取消。线程内异常落 job failed，不静默吞掉。
    group_id 非空 ⇒ 作用区间＝当前组 + 全部子组（用户定案：维护批处理跟着所在组走）。
    """
    from app.services import jobs, vlm_batch

    group_ids = asset_store.group_subtree_ids(group_id) if group_id else []
    try:
        total = len(vlm_batch.missing_description_assets(repo_ids, group_ids or None))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"资产库不可用：{exc}") from exc

    title = "视觉描述（当前组）" if group_ids else f"视觉描述（{len(repo_ids)} 仓库）"
    job = jobs.create("vlm_describe", title, total)

    def _run() -> None:
        try:
            vlm_batch.run_describe_missing(
                job.id, repo_ids, cfg, vlm, hint, concurrency, group_ids=group_ids or None)
        except Exception as exc:  # noqa: BLE001 [EXC-保留] 后台线程兜底：线程内异常不能静默吞掉
            jobs.finish(job.id, "failed", str(exc))

    threading.Thread(target=_run, daemon=True).start()
    return {"ok": True, "job_id": job.id, "total": total}


# ───────────────────── 资产库文件夹 / 组（2026-11-16） ─────────────────────
#
# 资产库的组织形态：默认「仓库 → 小仓库 → 图」（文件夹式导航），另加用户自建「组」。
# 组是虚拟文件夹：只记成员关系，不落盘、不改 image_url、不进仓库注册表；
# 一张图最多一个组 ⇒「转移到组」是移动（图从仓库文件夹里移走），「移出组」回仓库。
# 前端拿到的两份摘要形状一致（count + latest），文件夹卡片与组卡片共用一套渲染。

_GROUP_NAME_MAX = 40


def list_folders(repo_ids: list[str]) -> dict[str, object]:
    """每仓库摘要（未归组张数 + 最新封面）。repo_ids 由前端仓库注册表给（唯一真源）。"""
    return {"items": asset_store.folder_summaries(repo_ids)}


def list_groups() -> dict[str, object]:
    return {"items": asset_store.list_groups()}


def create_group(name: str, parent_id: str = "", repo_id: str = "") -> dict[str, object]:
    """新建组（parent_id 非空＝建在组内，组中组任意层）。

    `repo_id` 是**显示归属**（2026-11-25）：空＝资产库根目录；非空＝挂在该仓库视图下
    （如「anima / 素材」）。只在顶层组生效——子组一律继承父组的归属，避免同一棵子树
    跨两个仓库显示。组成员仍可来自任意仓库（归属不是成员约束）。
    """
    clean = (name or "").strip()
    if not clean:
        raise ValueError("组名不能为空")
    if len(clean) > _GROUP_NAME_MAX:
        raise ValueError(f"组名最多 {_GROUP_NAME_MAX} 个字符")
    parent_id = (parent_id or "").strip()
    home_repo = (repo_id or "").strip()
    if parent_id:
        parent = next((g for g in asset_store.list_groups() if g["id"] == parent_id), None)
        if parent is None:
            raise GroupMissing("父组不存在或已被删除")
        home_repo = str(parent.get("repo_id") or "")
    elif not home_repo:
        # 顶层组未显式指定归属 ⇒ 同名仓库自动融合（2026-12-01 用户定案）：
        # 组名与某个仓库同名时，把显示归属设成该仓库，使前端根视图能把两者合成一张卡；
        # 组本身仍是虚拟分组、不进仓库注册表、不出现在「发送至对话」的仓库选择器。
        # 显式传 repo_id 一律尊重调用方（例如刻意把组挂到别的仓库），不自动改。
        for rec in repo_meta.load_user_state().get("repos") or []:
            if isinstance(rec, dict) and (rec.get("name") or "").strip() == clean:
                home_repo = str(rec.get("id") or "")
                break
    if asset_store.group_name_taken(clean, parent_id=parent_id, repo_id=home_repo):
        raise ValueError(f"已存在同名组「{clean}」")
    group_id = f"grp-{uuid.uuid4().hex[:12]}"
    asset_store.insert_group(group_id, clean, int(time.time() * 1000),
                            parent_id=parent_id, repo_id=home_repo)
    return {"group": {"id": group_id, "name": clean, "parent_id": parent_id,
                      "repo_id": home_repo, "count": 0, "latest": None}}


def rename_group(group_id: str, name: str) -> dict[str, object]:
    clean = (name or "").strip()
    if not clean:
        raise ValueError("组名不能为空")
    if len(clean) > _GROUP_NAME_MAX:
        raise ValueError(f"组名最多 {_GROUP_NAME_MAX} 个字符")
    target = next((g for g in asset_store.list_groups() if g["id"] == group_id), None)
    if target is None:
        raise GroupMissing("组不存在或已被删除")
    if asset_store.group_name_taken(
            clean, parent_id=str(target.get("parent_id") or ""),
            repo_id=str(target.get("repo_id") or ""), exclude_id=group_id):
        raise ValueError(f"已存在同名组「{clean}」")
    if not asset_store.rename_group(group_id, clean):
        raise GroupMissing("组不存在或已被删除")
    return {"ok": True, "group_id": group_id, "name": clean}


def delete_group(group_id: str) -> dict[str, object]:
    """删组只删成员关系：图回到所属仓库文件夹；子组上升到被删组的父级（不删子组）。"""
    if not group_id or not any(g["id"] == group_id for g in asset_store.list_groups()):
        raise GroupMissing("组不存在或已被删除")
    result = asset_store.delete_group(group_id)
    return {"ok": True, "released": result["released"], "reparented": result["reparented"]}


def ensure_group(group_id: str) -> None:
    """目标组必须存在（导入/转移前先验：别把文件导进来才发现组没了）。"""
    if not group_id or not any(g["id"] == group_id for g in asset_store.list_groups()):
        raise GroupMissing("目标组不存在或已被删除")


def move_assets(asset_ids: list[str], group_id: str) -> dict[str, object]:
    """批量转移到组 / 移出组（group_id 空＝移出，回所属仓库文件夹）。"""
    if group_id:
        ensure_group(group_id)
    moved = asset_store.move_assets(asset_ids, group_id)
    return {"ok": True, "moved": moved, "group_id": group_id}
