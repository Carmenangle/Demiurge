"""导入资产的语义索引补写队列（2026-11-16）。

导入本身只是「复制文件 + 写资产记录」；向量只服务资产库的**语义搜索**，
不该挡在导入请求里等。旧链路逐张同步嵌入：600 张真机跑 48 分钟（撞 ComfyUI
占满显存时单次嵌入 50–59s），还把整批导入拖到超时。

现在：路由写完记录就把这批的 `index` 字段丢进本队列立即回执；后台串行 worker
按 64 条一批调 `rag_store.index_generations`（一次嵌入 + 一次 add），进度登记到
统一的 `jobs`（后台活动面板可见）。失败只留痕：资产记录与文件都已经落好。
"""
from __future__ import annotations

import logging
import queue
import threading

from app.services import jobs, rag_store

_log = logging.getLogger(__name__)

#: 每批多少条文本交给 index_generations（本地 Ollama 实测 64 条/请求比逐条快 ~8 倍）
_BATCH = 64

_QUEUE: "queue.Queue[tuple[str, list[dict]] | None]" = queue.Queue()
_WORKER: threading.Thread | None = None
_LOCK = threading.Lock()


def enqueue(repo_id: str, records: list[dict]) -> int:
    """把一批待补索引的字段排进队列，返回排队条数（不阻塞调用方）。"""
    records = [r for r in records if isinstance(r, dict)]
    if not repo_id or not records:
        return 0
    with _LOCK:
        global _WORKER
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_loop, name="asset-index-queue", daemon=True)
            _WORKER.start()
    _QUEUE.put((repo_id, records))
    return len(records)


def _loop() -> None:
    while True:
        item = _QUEUE.get()
        try:
            if item is None:
                return
            _run(*item)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 后台补索引失败不影响已入库的资产
            _log.warning("语义索引后台补写失败: %s", exc)
        finally:
            _QUEUE.task_done()


def _run(repo_id: str, records: list[dict]) -> None:
    job = jobs.create("semantic_index", f"语义索引（{len(records)} 条）", len(records))
    try:
        cfg = rag_store.embed_config_from_state()
        indexed = 0
        for start in range(0, len(records), _BATCH):
            chunk = records[start:start + _BATCH]
            indexed += rag_store.index_generations(repo_id, cfg, chunk)
            jobs.tick(job.id, len(chunk))
        jobs.finish(job.id, "done", f"已补 {indexed} 条语义索引")
    except Exception as exc:
        jobs.finish(job.id, "failed", str(exc))
        raise


def drain_for_tests() -> None:
    """测试用：等队列里当前所有批次跑完（daemon worker 本身不阻塞进程退出）。"""
    _QUEUE.join()
