"""本机视觉模型的并发容量探测（2026-11-18）。

为什么需要：批量打标一直写死 3 并发，但这台机器根本撑不住——8 GB 卡上 gemma4(≈4.6 GB)
和 qwen3vl:8b(≈5.2 GB) 都放不下，两路 VLM 同时进来只会互相挤到共享内存/CPU，
单轮从 42s 涨到 121s，整链错过超时；谁先完成还不确定，用户看到的就是「插队」。

所以并发上限必须按**当前这台机器能不能同时装下 N 份模型**算，而不是写死一个常数：
- 云端端点：按接口侧限流，维持 3；
- 本机 Ollama：`可用显存 // 模型体积`，上限 2（本机同一张卡还要给 GBC/ComfyUI 留余量），
  算不出来/读不到一律保守取 **1**——宁可慢，不许挤。
"""
from __future__ import annotations

import json
import subprocess
import urllib.request
from urllib.parse import urlsplit

from app.services import gbc_tagger

#: 本机最多允许几路（同一张卡上 VLM 之外还有 GBC 的 SAM-3、ComfyUI 的模型）
LOCAL_MAX = 2
#: 云端默认并发（与批量打标的历史口径一致）
CLOUD_MAX = 3

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def _is_local(base_url: str) -> bool:
    return (urlsplit(base_url or "").hostname or "").strip().lower() in _LOOPBACK_HOSTS


def gpu_memory_mb() -> tuple[int, int] | None:
    """(总显存, 空闲显存) MB；nvidia-smi 不可用/无卡返回 None。"""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, creationflags=flags, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    line = (out.stdout or "").strip().splitlines()
    if not line:
        return None
    parts = [part.strip() for part in line[0].split(",")[:2]]
    try:
        total, free = int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return None
    return (total, free) if total > 0 else None


def ollama_model_mb(base_url: str, model: str) -> int | None:
    """目标模型在 Ollama 里的体积（MB）；不是 Ollama / 查不到返回 None。

    只认回环地址：公网中转没有 `/api/tags`，硬查一次只会拖慢批量开始。
    """
    if not (model or "").strip() or not _is_local(base_url):
        return None
    root = gbc_tagger._ollama_root(base_url)  # 同一份 /v1 → 原生根换算，避免第二份实现
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(root + "/api/tags", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - 不是 Ollama / 没在跑：由调用方保守处理
        return None
    rows = data.get("models") if isinstance(data, dict) else None
    for entry in rows if isinstance(rows, list) else []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("model") or "")
        if name != model and name.split(":")[0] != model.split(":")[0]:
            continue
        raw = entry.get("size")
        if isinstance(raw, int) and raw > 0:
            return int(raw // (1024 * 1024))
    return None


def probe(base_url: str, model: str) -> dict[str, object]:
    """→ {local, concurrency, reason, gpu_total_mb, gpu_free_mb, model_mb}。

    这是批量打标并发数的唯一真源；前端不许自己猜。
    """
    if not _is_local(base_url):
        return {"local": False, "concurrency": CLOUD_MAX,
                "reason": "云端视觉模型：并发按接口侧限制，维持 3",
                "gpu_total_mb": None, "gpu_free_mb": None, "model_mb": None}

    try:
        gpu = gpu_memory_mb()
    except Exception:  # noqa: BLE001 - 探测失败一律保守：不许因为读不到就把并发放高
        gpu = None
    try:
        model_mb = ollama_model_mb(base_url, model)
    except Exception:  # noqa: BLE001
        model_mb = None
    base = {"local": True, "gpu_total_mb": gpu[0] if gpu else None,
            "gpu_free_mb": gpu[1] if gpu else None, "model_mb": model_mb}
    if model_mb is None:
        return {**base, "concurrency": 1,
                "reason": f"查不到 {model or '视觉模型'} 的体积（Ollama /api/tags 未列出）"
                          "⇒ 保守按单并发"}
    if gpu is None:
        return {**base, "concurrency": 1,
                "reason": "读不到显存（nvidia-smi 不可用）⇒ 保守按单并发"}
    # 判据是「能不能同时装下**两份权重**」：并发才需要第二份，单路只要一份。
    # 不拿「空闲显存 vs 单份体积」比——模型已驻留时那部分显存正是它自己占的，
    # 那样比会得出「连一份都放不下」的误导结论（真机 135 MB free / 6278 MB 模型）。
    need_two = model_mb * 2
    if gpu[1] < need_two:
        return {**base, "concurrency": 1,
                "reason": f"本机空闲显存 {gpu[1]}/{gpu[0]} MB < 两份模型 {need_two} MB "
                          "⇒ 单并发（并发要同时装下两份权重，还得给 GBC/ComfyUI 留余量）"}
    concurrency = max(1, min(LOCAL_MAX, gpu[1] // max(1, model_mb)))
    reason = f"本机空闲显存 {gpu[1]}/{gpu[0]} MB ≥ 两份模型 {need_two} MB ⇒ 可并发 {concurrency} 路"
    if gpu[1] // max(1, model_mb) > LOCAL_MAX:
        reason += f"（本机上限 {LOCAL_MAX}，要给 GBC/ComfyUI 留余量）"
    return {**base, "concurrency": concurrency, "reason": reason}
