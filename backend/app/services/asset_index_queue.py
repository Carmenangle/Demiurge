"""资产语义索引补齐（2026-11-16 立项；2026-11-17 降格为可重建的派生索引）。

导入本身只是「复制文件 + 写资产记录」；向量只服务资产库的**语义搜索**，不该挡在
导入请求里等。旧链路逐张同步嵌入：600 张真机跑 48 分钟（撞 ComfyUI 占满显存时
单次嵌入 50–59s），还把整批导入拖到超时。

🔴 待补状态的真源是主表 `assets.indexed_at`（0＝待补），**不是内存队列**：
旧版把整批待补记录只放在 `queue.Queue` 里，进程一重启就蒸发（真机 961 张导入图
永久没向量 ⇒ 打标链读向量库报「资产不存在」），且一批里某块抛错会把剩下几块一起
丢掉。现在路由写完记录只 `notify()` 唤醒，worker 从主表游标取货：
- 每 64 条一块（本地 Ollama 实测批量比逐条快 ~8 倍），块内失败只影响该块；
- 失败块留 `indexed_at=0`，退避后重试，重启自动续；
- 启动先对账：向量库里已有 doc 的行直接标已索引，不重复嵌入（加列时存量行默认 0）。
进度登记到统一的 `jobs`（后台活动面板可见）。
"""
from __future__ import annotations

import logging
import threading

from app.services import asset_store, jobs, rag_store

_log = logging.getLogger(__name__)

#: 每批多少条文本交给 index_generations（一次嵌入 + 一次 add）
_BATCH = 64
#: 一轮从主表取多少行（取满就接着下一轮，不一次性把全库正文读进内存）
_PASS_ROWS = 512
#: 一轮全失败后的重试间隔（嵌入服务可能还没起；有待补但推不动时才退避轮询）
_RETRY_SECONDS = 30.0
#: 连续全失败轮的指数退避倍率上限（×20 ⇒ 10 分钟）。嵌入服务宕机期间每轮都会
#: 在 jobs 面板留一条失败记录（2026-11-18：失败计数聚合——退避把 120 条/时压到
#: 6 条/时；有进展立即复位 30s）。
_RETRY_BACKOFF_CAP = 20

_WAKE = threading.Event()
_WORKER: threading.Thread | None = None
_LOCK = threading.Lock()
_FAIL_STREAK = 0


def start_worker() -> None:
    """拉起后台补齐线程（幂等）。只在 lifespan 调；测试进程由 conftest 换成 no-op。"""
    global _WORKER
    with _LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(target=_loop, name="asset-index-queue", daemon=True)
        _WORKER.start()


def notify() -> int:
    """唤醒 worker 去看主表游标，返回当前待补条数（不阻塞调用方）。

    不再收待补记录的副本：记录已经在主表里，副本只会与真源劈叉。worker 没起
    （脚本/端点测试不跑 lifespan）时也不丢——待补状态在库里，下次启动自愈会补。
    """
    _WAKE.set()
    return asset_store.count_unindexed()


def _loop() -> None:
    global _FAIL_STREAK
    _bootstrap()
    while True:
        # 先清标志再干活：嵌入一轮要几十秒，期间来的 notify()（导入 / 维护菜单
        # 「补语义索引」）必须留到下一轮，否则清在末尾会把这次唤醒吞掉。
        _WAKE.clear()
        try:
            progressed = _pass()
            pending = asset_store.count_unindexed()
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 单轮异常不杀线程，退避后重试
            _log.warning("语义索引补齐轮异常: %s", exc)
            progressed, pending = 0, 1
        if not pending:
            _FAIL_STREAK = 0
            _WAKE.wait()
        elif not progressed:
            _FAIL_STREAK = min(_FAIL_STREAK + 1, _RETRY_BACKOFF_CAP)
            _WAKE.wait(_RETRY_SECONDS * _FAIL_STREAK)   # 连续全失败指数退避（封顶 10 分钟）
        else:
            _FAIL_STREAK = 0


def _bootstrap() -> None:
    """启动自愈（幂等）：历史标签版本回搬主表 + 向量存在性对账。都不碰嵌入。"""
    try:
        moved = rag_store.migrate_tag_snapshots_to_db()
        if moved:
            _log.info("标签版本存量迁移：%d 条从向量库搬进主表", moved)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 迁移失败不阻断索引补齐
        _log.warning("标签版本存量迁移失败: %s", exc)
    try:
        marked = _reconcile()
        if marked:
            _log.info("语义索引对账：%d 条向量已在库，标记为已索引", marked)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 对账失败最多多嵌一次，不阻断
        _log.warning("语义索引对账失败: %s", exc)


def _reconcile() -> int:
    """待补行里哪些其实已经有向量（加列前的存量行默认 indexed_at=0）⇒ 直接标已索引。

    带取货时戳条件盖：对账窗口内行被覆盖/复活/改描述 ⇒ 戳已抬走盖不上，留 0 重嵌。
    """
    by_repo: dict[str, dict[str, int]] = {}
    for row in asset_store.unindexed_ids():
        by_repo.setdefault(str(row["repo_id"]), {})[str(row["id"])] = \
            int(row["revised_at"] or 0)
    marked = 0
    for repo_id, repo_stamps in by_repo.items():
        ids = sorted(repo_stamps)
        for start in range(0, len(ids), _PASS_ROWS):
            found = rag_store.existing_doc_ids(repo_id, ids[start:start + _PASS_ROWS])
            if found:
                marked += asset_store.mark_indexed(
                    [(i, repo_stamps[i]) for i in sorted(found)])
    return marked


def _pass() -> int:
    """跑一轮：取一页待补行，按仓库分组、按 64 条一块写。返回本轮成功条数。"""
    rows = asset_store.pending_index_rows(_PASS_ROWS)
    if not rows:
        return 0
    by_repo: dict[str, list[dict]] = {}
    for row in rows:
        by_repo.setdefault(str(row["repo_id"]), []).append(row)
    job = jobs.create("semantic_index", f"语义索引（{len(rows)} 条）", len(rows))
    cfg = None
    indexed = failed = 0
    first_error = ""
    for repo_id, group in by_repo.items():
        for start in range(0, len(group), _BATCH):
            chunk = group[start:start + _BATCH]
            try:
                if cfg is None:
                    cfg = rag_store.embed_config_from_state()
                indexed += _index_chunk(repo_id, cfg, chunk)
                jobs.tick(job.id, len(chunk))
            except Exception as exc:  # noqa: BLE001 [EXC-留痕] 块级隔离：其余块照跑，本块下轮重试
                failed += len(chunk)
                first_error = first_error or str(exc)
                _log.warning("语义索引块失败 repo=%s（%d 条留待重试）: %s", repo_id, len(chunk), exc)
    if failed:
        jobs.set_detail(job.id, f"成功 {indexed} / 失败 {failed}（失败条自动重试）")
        jobs.finish(job.id, "failed" if not indexed else "done", first_error)
    else:
        jobs.finish(job.id, "done", f"已补 {indexed} 条语义索引")
    return indexed


def _index_chunk(repo_id: str, cfg, rows: list[dict]) -> int:
    """一块行 → 向量。内容一律以主表为准重建（先删同 id 旧向量：Chroma add 对已存在
    id 静默忽略，覆盖导入/改描述若不先删，检索仍命中旧文本）。"""
    items = [{
        "prompt": str(row.get("prompt") or ""),
        "tags": ",".join(asset_store.tags_of_row(row)),
        "image_url": str(row.get("image_url") or ""),
        "created_at": row.get("created_at"),
        "description": str(row.get("description") or ""),
        "template_name": str(row.get("template_name") or ""),
        "model_name": str(row.get("model_name") or ""),
        "lora_names": str(row.get("lora_names") or ""),
        "media_type": str(row.get("media_type") or "image"),
        "source": str(row.get("source") or ""),
        "source_url": str(row.get("source_url") or ""),
        "source_meta": str(row.get("source_meta") or ""),
        "derived_from": asset_store.derived_of_row(row),
        "replace": True,
    } for row in rows]
    written = rag_store.index_generations(repo_id, cfg, items)
    # 条件盖戳（带 _pass 取货时的 revised_at）：嵌入窗口（真机一批 50s+）内行被覆盖
    # 导入/复活/改描述 ⇒ 戳已抬走、盖不上，indexed_at 保持 0，下一轮按主表新内容重嵌。
    # 整块标已索引：既无正文也无图的行本就无可嵌入内容，留着会让游标永久重试。
    asset_store.mark_indexed(
        [(str(row["id"]), int(row.get("revised_at") or 0)) for row in rows])
    return written


def drain_for_tests() -> None:
    """测试用：在调用线程里同步跑到「推不动」为止（不依赖后台线程、不等待）。"""
    _bootstrap()
    while _pass() > 0:
        pass
