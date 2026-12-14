"""生成产出的后台标签与语义索引队列。"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from queue import Queue

from app.services import jobs

_LOG = logging.getLogger("uvicorn.error")
_QUEUE: Queue[tuple[str, Callable[[], bool]]] = Queue()
_LOCK = threading.Lock()
_WORKER: threading.Thread | None = None


def _ensure_worker() -> None:
    global _WORKER
    with _LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(target=_loop, name="generation-index-queue", daemon=True)
        _WORKER.start()


def submit(label: str, task: Callable[[], bool]) -> None:
    _ensure_worker()
    _QUEUE.put((label, task))


def _run(label: str, task: Callable[[], bool]) -> None:
    job = jobs.create("generation_index", label, 1)
    try:
        ok = task()
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 单任务失败不杀后台线程
        _LOG.warning("生成语义索引失败 %s: %s", label, exc)
        jobs.finish(job.id, "failed", str(exc))
    else:
        jobs.tick(job.id)
        jobs.finish(job.id, "done" if ok else "failed", "" if ok else "索引未写入，待主表游标补齐")


def _loop() -> None:
    while True:
        label, task = _QUEUE.get()
        try:
            _run(label, task)
        finally:
            _QUEUE.task_done()
