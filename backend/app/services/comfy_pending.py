"""ComfyUI 在途登记、会话级恢复记录和归档终态。查询不访问 ComfyUI。"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable

from app.services import task_progress_store
from app.services.secret_fields import public_projection
from app.services.url_guard import validate_comfyui_url

# 与前端 comfyBackgroundActivity.STALE_MS 一致：超过即视为陈旧，不再展示。
TTL_MS = 30 * 60 * 1000
_RECOVERY_TTL_MS = 6 * 60 * 60 * 1000
# 合理 epoch 秒下界（2001-09-09）：更小的值视为「毫秒/脏数据」，回退到服务端时间。
_EPOCH_FLOOR = 1_000_000_000
_NAMESPACE = "comfy-pending"

_TASKS: dict[str, dict] = task_progress_store.load(_NAMESPACE)
_LOCK = threading.Lock()
_ARCHIVE_LOCKS = [threading.Lock() for _ in range(32)]
_KINDS = frozenset({"image", "video", "audio"})
_MAX_REGENERATION_BYTES = 256_000


def _persist_locked() -> None:
    task_progress_store.save(_NAMESPACE, _TASKS, limit=max(len(_TASKS), 1))


def track(prompt_id: str, thread_id: str, created_at: float = 0.0,
          kind: str = "image", recovery: dict | None = None) -> dict:
    """登记一个在途 prompt（幂等：同 prompt_id 覆盖）。

    `created_at` 只接受「合理的 epoch 秒」：客户端若误传毫秒（1.7e12）或 0，
    统一回退到服务端当前时间——否则 TTL 永远算不出过期，僵尸条目会留在面板上。

    `kind`：媒体类型（image/video/audio）。后台活动面板靠它显示「出图/出视频」，
    不能一律写成出图（2026-11-08 用户实锤：视频任务显示成出图）。
    """
    pid = str(prompt_id or "").strip()
    if not pid:
        raise ValueError("prompt_id 不能为空")
    now = time.time()
    created = float(created_at or 0)
    if not (_EPOCH_FLOOR <= created <= now + 60):
        created = now
    media_kind = str(kind or "").strip().lower()
    entry = {
        "prompt_id": pid,
        "thread_id": str(thread_id or "home"),
        "created_at": created,
        "updated_at": now,
        "kind": media_kind if media_kind in _KINDS else "image",
    }
    if recovery and entry["thread_id"] != "home":
        shared = public_projection(recovery)
        if isinstance(shared, dict):
            shared["comfyuiUrl"] = validate_comfyui_url(str(shared.get("comfyuiUrl") or ""))
            if len(json.dumps(shared.get("regeneration"), ensure_ascii=False).encode("utf-8")) > _MAX_REGENERATION_BYTES:
                shared.pop("regeneration", None)
            entry["recovery"] = shared
    with _LOCK:
        _prune_locked(now)
        previous = _TASKS.get(pid)
        if previous and (previous.get("terminal") or previous.get("recovery")):
            if previous["thread_id"] != entry["thread_id"]:
                raise ValueError("任务已属于其他会话")
            return _public_item(previous)
        _TASKS[pid] = entry
        _persist_locked()
    return _public_item(entry)


def _archive_lock(prompt_id: str) -> threading.Lock:
    return _ARCHIVE_LOCKS[hash(prompt_id) % len(_ARCHIVE_LOCKS)]


def _public_item(entry: dict) -> dict:
    return {key: value for key, value in entry.items() if key not in ("recovery", "terminal")}


def finish(prompt_id: str) -> bool:
    """结束等待，对可恢复记录保留墓碑，防止旧浏览器在终态后重复登记。"""
    pid = str(prompt_id or "").strip()
    with _archive_lock(pid), _LOCK:
        entry = _TASKS.get(pid)
        if not entry or entry.get("terminal"):
            return False
        if entry.get("recovery"):
            _TASKS[pid] = {**_public_item(entry), "terminal": "closed", "updated_at": time.time()}
        else:
            _TASKS.pop(pid)
        _persist_locked()
        return True


def archive(prompt_id: str, thread_id: str, finalize: Callable[[dict | None], dict]) -> dict:
    """串行化同个 prompt 的归档，完整回填后持久记录终态。失败可用原记录重试。"""
    pid = prompt_id.strip()
    with _archive_lock(pid):
        with _LOCK:
            entry = _TASKS.get(pid)
            if entry and entry.get("thread_id") != thread_id:
                raise ValueError("任务已属于其他会话")
            if entry and entry.get("terminal"):
                return {"prompt_id": pid, "durable": True, "complete": entry["terminal"] == "archived",
                        "already_finalized": True, "images": [], "messages": [], "target": None}
        result = finalize(dict(entry["recovery"]) if entry and entry.get("recovery") else None)
        outputs = result.get("images") or []
        if (entry and entry.get("recovery") and result.get("durable")
                and outputs and all(item.get("persisted") and item.get("snapshotted") for item in outputs)):
            with _LOCK:
                _TASKS[pid] = {**_public_item(entry), "terminal": "archived", "updated_at": time.time()}
                _persist_locked()
        return result


def _prune_locked(now: float) -> None:
    stale = [
        pid for pid, item in _TASKS.items()
        if (now - float(item.get("created_at") or 0)) * 1000 > (
            _RECOVERY_TTL_MS if item.get("recovery") or item.get("terminal") else TTL_MS)
    ]
    for pid in stale:
        _TASKS.pop(pid, None)
    if stale:
        _persist_locked()


def snapshot(now: float | None = None) -> list[dict]:
    """在途列表（新的在前），顺手清掉超过 TTL 的僵尸条目。"""
    current = time.time() if now is None else now
    with _LOCK:
        _prune_locked(current)
        items = [_public_item(item) for item in _TASKS.values() if not item.get("terminal")]
    items.sort(key=lambda item: float(item.get("created_at") or 0), reverse=True)
    return items


def recover(thread_id: str) -> list[dict]:
    if not thread_id or thread_id == "home":
        return []
    with _LOCK:
        _prune_locked(time.time())
        return [dict(item) for item in _TASKS.values()
                if item["thread_id"] == thread_id and item.get("recovery") and not item.get("terminal")]




def clear() -> None:
    """测试/排障用：清空全部登记。"""
    with _LOCK:
        _TASKS.clear()
        _persist_locked()
