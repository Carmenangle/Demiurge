"""视觉模型并发容量 + 进程级 FIFO 排队闸（2026-11-18）。

真机背景：批量打标写死 3 并发，但 8 GB 卡上 gemma4(≈4.6 GB) 与 qwen3vl:8b(≈5.2 GB) 都放不下，
两路 VLM 同时进来只会互相挤到 CPU ⇒ 单轮 42s → 121s、整链超时，且完成顺序不定＝用户说的「插队」。
所以并发数按「空闲显存 // 模型体积」算，算不出来保守取 1；重调用之间用 FIFO 排队。
"""
from __future__ import annotations

import threading
import time

import pytest

from app.services import vlm_capacity, vlm_queue


def _patch_probe(monkeypatch: pytest.MonkeyPatch, *, gpu: tuple[int, int] | None,
                 model_mb: int | None) -> None:
    monkeypatch.setattr(vlm_capacity, "gpu_memory_mb", lambda: gpu)
    monkeypatch.setattr(vlm_capacity, "ollama_model_mb", lambda _url, _model: model_mb)


def test_cloud_endpoint_keeps_three(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_probe(monkeypatch, gpu=(8188, 8000), model_mb=4600)
    out = vlm_capacity.probe("https://api.example.com/v1", "deepseek-flash")
    assert out["local"] is False
    assert out["concurrency"] == vlm_capacity.CLOUD_MAX == 3


def test_local_single_slot_when_one_model_fills_vram(monkeypatch: pytest.MonkeyPatch) -> None:
    """真机形状：空闲 7933 MB、gemma4 ≈4600 MB ⇒ 只够一份，必须单并发。"""
    _patch_probe(monkeypatch, gpu=(8188, 7933), model_mb=4600)
    out = vlm_capacity.probe("http://127.0.0.1:11434/v1", "gemma4:e4b-it-q4_K_M")
    assert (out["local"], out["concurrency"], out["model_mb"]) == (True, 1, 4600)
    assert "两份模型" in str(out["reason"])


def test_local_caps_at_two_even_when_more_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_probe(monkeypatch, gpu=(24000, 20000), model_mb=1000)
    out = vlm_capacity.probe("http://localhost:11434/v1", "tiny:1b")
    assert out["concurrency"] == vlm_capacity.LOCAL_MAX == 2
    assert "两份模型" in str(out["reason"])


@pytest.mark.parametrize("gpu,model_mb", [
    ((8188, 7933), None),      # 查不到模型体积
    (None, 4600),              # 读不到显存
    ((8188, 1200), 4600),      # 空闲显存比模型还小
])
def test_unmeasurable_or_tight_cases_fall_back_to_one(
        monkeypatch: pytest.MonkeyPatch, gpu: tuple[int, int] | None,
        model_mb: int | None) -> None:
    _patch_probe(monkeypatch, gpu=gpu, model_mb=model_mb)
    out = vlm_capacity.probe("http://127.0.0.1:11434/v1", "gemma4:e4b-it-q4_K_M")
    assert out["concurrency"] == 1


def test_probe_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """探测自己炸了也不许 500、更不许把并发放高（路由直接回这个 dict）。"""
    def boom() -> tuple[int, int] | None:
        raise RuntimeError("nvidia-smi 炸了")

    monkeypatch.setattr(vlm_capacity, "gpu_memory_mb", boom)
    out = vlm_capacity.probe("http://127.0.0.1:11434/v1", "m")
    assert out["concurrency"] == 1
    assert out["gpu_total_mb"] is None


# ─────────────────────────── FIFO 排队闸 ───────────────────────────

def _run_in_thread(fn) -> threading.Thread:
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    return t


def test_gate_serves_in_arrival_order() -> None:
    gate = vlm_queue.FifoGate()
    order: list[str] = []
    held = threading.Event()
    release = threading.Event()

    def first() -> None:
        with gate.slot(wait_s=5, what="a"):
            order.append("a")
            held.set()
            release.wait(3)

    t1 = _run_in_thread(first)
    assert held.wait(3), "第一个没拿到槽位"

    def later(name: str) -> None:
        with gate.slot(wait_s=5, what=name):
            order.append(name)

    t2 = _run_in_thread(lambda: later("b"))
    # 等 b 真正入队后再放 c：线程启动顺序不等于入队顺序，测试要自己钉死
    deadline = time.monotonic() + 3
    while gate.waiting < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    t3 = _run_in_thread(lambda: later("c"))
    while gate.waiting < 2 and time.monotonic() < deadline:
        time.sleep(0.01)

    release.set()
    for t in (t1, t2, t3):
        t.join(3)
    assert order == ["a", "b", "c"]


def test_gate_timeout_names_the_queue() -> None:
    gate = vlm_queue.FifoGate()
    held = threading.Event()
    done = threading.Event()

    def holder() -> None:
        with gate.slot(wait_s=5, what="holder"):
            held.set()
            done.wait(3)

    t = _run_in_thread(holder)
    assert held.wait(3)
    with pytest.raises(vlm_queue.GateTimeout, match="排队超时"):
        with gate.slot(wait_s=0.05, what="官方布局生成"):
            pass
    done.set()
    t.join(3)
    assert gate.waiting == 0


def test_gate_releases_after_exception() -> None:
    gate = vlm_queue.FifoGate()
    with pytest.raises(ValueError):
        with gate.slot(wait_s=1, what="x"):
            raise ValueError("boom")
    # 异常也必须放行下一个，否则整条批量会永久卡死
    with gate.slot(wait_s=0.5, what="y"):
        pass
