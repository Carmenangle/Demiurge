"""probe_shot_plan 视频画幅单一真源：默认 9:16（864x1536），显式覆盖才走 16:9。

回归背景（2026-11-13）：11-12 新批 `probe_*_scenes.json` / `probe_luoluo_scene*.json`
共 206 镜全 16:9，根因是 `simulate()` 内 `video_config` 硬写 `1280x720`；
而 11-11 的 30 镜定稿是靠 `_tmp/enrich_beats_local.py` 单独重编译到 `864x1536`，
两条链没收口 ⇒ 同一作品出现两种画幅口径。

用户定案：视频画幅 864x1536 / 9:16（H3 首帧模板）。宽屏只作显式对比，
不得成为默认值。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "scripts"))

import probe_shot_plan as probe  # noqa: E402


def _compile() -> dict:
    """零 LLM 的最小 simulate（deterministic profile，不碰网络/ComfyUI）。"""
    return probe.simulate(
        probe.DEMO_TEXT, probe.DEMO_ANCHORS, 0, 0,
        base_spec=dict(probe.BASE_SPEC), profile_llm=False,
    )


def _meta_heads(result: dict) -> list[str]:
    return [
        str(shot.get("video_prompt") or "").split("\n\n", 1)[0]
        for shot in result.get("shots") or []
    ]


def test_default_video_size_is_9x16():
    assert probe.VIDEO_SIZE == "864x1536"
    heads = _meta_heads(_compile())
    assert heads, "simulate 应至少产出一镜"
    assert all("9:16" in head for head in heads)
    assert all("16:9" not in head for head in heads)


def test_explicit_16x9_override_still_works(monkeypatch):
    monkeypatch.setattr(probe, "VIDEO_SIZE", "1280x720")
    heads = _meta_heads(_compile())
    assert heads
    assert all("16:9" in head for head in heads)
    assert all("9:16" not in head for head in heads)


def test_size_override_changes_only_aspect_token(monkeypatch):
    """同入参只换画幅 ⇒ 逐字差异只有 [元信息] 的 9:16 ↔ 16:9 token。"""
    monkeypatch.setattr(probe, "VIDEO_SIZE", "864x1536")
    portrait = _compile()
    monkeypatch.setattr(probe, "VIDEO_SIZE", "1280x720")
    landscape = _compile()
    assert len(portrait["shots"]) == len(landscape["shots"])
    for a, b in zip(portrait["shots"], landscape["shots"]):
        prompt_a = str(a.get("video_prompt") or "")
        prompt_b = str(b.get("video_prompt") or "")
        assert prompt_b.replace("16:9", "9:16") == prompt_a
