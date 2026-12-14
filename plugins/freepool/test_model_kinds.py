"""模型类别标注（2026-12-01 用户要求）。

> 这些模型包括设置里面配置的模型，要把定位标注好，
> 比如说 conversations、video、drawing、music、ppt 这些类别，
> 你要在对应模型的旁边…标好

## 前后端各推一次是刻意的

插件不知道前端会不会前置过滤，前端也不知道插件给没给 `kind`。
两边用**同一套关键词**，任一边缺失都能兜住；两边一致时有测试保证。

（前端实现在 `frontend/src/lib/modelKind.ts`，有 26 条自己的测试。）
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pool  # noqa: E402
import serve  # noqa: E402


def _account(channel: str, **kwargs):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer", "credential_meta": {"access_token": "K"},
    }
    base.update(kwargs)
    return pool.from_dict([base])[0]


# ── 类别推断 ──────────────────────────────────────────────────────────────

def test_对话模型():
    for name in ("gpt-5.6-terra", "claude-opus-4-8", "deepseek-v4-pro",
                 "glm-5.1", "kimi-k2"):
        assert serve._detect_model_kind(name) == "chat", name


def test_生图模型():
    for name in ("dall-e-3", "flux-1.1-pro", "sdxl", "midjourney-v6",
                 "seedream-3", "qwen-image"):
        assert serve._detect_model_kind(name) == "image", name


def test_视频模型():
    for name in ("sora-2", "veo-3", "kling-2.0", "runway-gen3",
                 "hunyuan-video", "seedance-1.0"):
        assert serve._detect_model_kind(name) == "video", name


def test_音频模型():
    for name in ("suno-v4", "tts-1", "whisper-1", "elevenlabs-v3",
                 "musicgen-large"):
        assert serve._detect_model_kind(name) == "audio", name


def test_视觉模型():
    for name in ("qwen-vl-max", "llava-1.6", "internvl2", "pixtral-12b"):
        assert serve._detect_model_kind(name) == "vision", name


def test_嵌入模型():
    for name in ("text-embedding-3-large", "bge-m3"):
        assert serve._detect_model_kind(name) == "embedding", name


def test_ppt模型():
    assert serve._detect_model_kind("gamma-presentation") == "ppt"


# ── 顺序敏感的两个坑 ──────────────────────────────────────────────────────

def test_音频优先于对话():
    """🔴 `gpt-4o-audio-preview` 含 `gpt-4o`，但它是音频模型。"""
    assert serve._detect_model_kind("gpt-4o-audio-preview") == "audio"


def test_视频优先于生图():
    """🔴 `sora-2-image-to-video` 含 image，但它是视频模型。"""
    assert serve._detect_model_kind("sora-2-image-to-video") == "video"


def test_视觉优先于生图():
    """`qwen-vl-max` 能读图但不出图。"""
    assert serve._detect_model_kind("qwen-vl-max") == "vision"
    assert serve._detect_model_kind("qwen-image") == "image"


# ── 边界 ──────────────────────────────────────────────────────────────────

def test_空名返回空串():
    """空串表示"没推断出来"，调用方可以再试显示名。"""
    assert serve._detect_model_kind("") == ""
    assert serve._detect_model_kind("   ") == ""


def test_认不出当对话():
    assert serve._detect_model_kind("some-unknown-model") == "chat"


# ── 面板输出 ──────────────────────────────────────────────────────────────

def test_模型条目带kind():
    account = _account("qoder", discovered=["gpt-5.6-terra"])
    item = serve._channel_model_group("qoder", ["gpt-5.6-terra"], [account])["items"][0]
    assert item["kind"] == "chat"


def test_生图模型标成image():
    account = _account("qoder", discovered=["dall-e-3"])
    item = serve._channel_model_group("qoder", ["dall-e-3"], [account])["items"][0]
    assert item["kind"] == "image"


def test_用显示名也能推断():
    """id 认不出时退回显示名（`smodel` → `Sonus` 这类）。"""
    account = _account("qoder", discovered=["smodel"],
                       model_meta={"smodel": {"name": "Sora-2"}})
    item = serve._channel_model_group("qoder", ["smodel"], [account])["items"][0]
    assert item["kind"] == "video"
