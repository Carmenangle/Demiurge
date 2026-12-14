"""上游模型类别元数据的读取（2026-12-01 用户报障）。

## 用户问题

> 图1 关于图2 的模型识别怎么会识别为对话模型，不是生图模型吗

图 2 是 OpenRouter 风格的模型卡，明确标着 `Drawing`。
而 `nano-banana-pro` 早先被标成「对话」—— 原因有两层：

1. **关键词表缺 `banana`**（已补）；
2. **更根本**：`discover_models` 只取 `id`，把上游的类别元数据全丢了，
   前端只能靠名字猜。

这里覆盖第 2 层的解析逻辑：上游给 `Drawing` 就得认出来。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.ai_provider_service import _map_kind_word, kind_from_upstream  # noqa: E402


# ── OpenRouter 风格的 output_modalities ──────────────────────────────────

def test_output_modalities_image():
    """`architecture.output_modalities` 含 image → 生图。"""
    item = {"id": "x", "architecture": {"output_modalities": ["text", "image"]}}
    assert kind_from_upstream(item) == "image"


def test_output_modalities_video():
    item = {"id": "x", "architecture": {"output_modalities": ["video"]}}
    assert kind_from_upstream(item) == "video"


def test_output_modalities_audio():
    item = {"id": "x", "architecture": {"output_modalities": ["audio"]}}
    assert kind_from_upstream(item) == "audio"


def test_output_modalities_only_text():
    """纯文本输出 = 对话。"""
    item = {"id": "x", "architecture": {"output_modalities": ["text"]}}
    assert kind_from_upstream(item) == ""


def test_video优先于image():
    """同时能出图和视频 → 按更"重"的算视频（与前端口径一致）。"""
    item = {"id": "x", "architecture": {"output_modalities": ["image", "video"]}}
    assert kind_from_upstream(item) == "video"


# ── 直接给的类别字段 ──────────────────────────────────────────────────────

def test_type字段():
    assert kind_from_upstream({"id": "x", "type": "image"}) == "image"
    assert kind_from_upstream({"id": "x", "type": "video"}) == "video"


def test_category字段():
    assert kind_from_upstream({"id": "x", "category": "drawing"}) == "image"


def test_中文类别():
    assert kind_from_upstream({"id": "x", "type": "图像生成"}) == "image"
    assert kind_from_upstream({"id": "x", "type": "音乐"}) == "audio"


# ── 标签数组 ──────────────────────────────────────────────────────────────

def test_tags里的Drawing():
    """用户截图里那个 `Drawing` 标签就在这类字段里。"""
    assert kind_from_upstream({"id": "x", "tags": ["Drawing"]}) == "image"


def test_categories里的视频():
    assert kind_from_upstream({"id": "x", "categories": ["video"]}) == "video"


def test_多个标签按优先级():
    # 同时有 image 和 video：video 更具体，先判。
    assert kind_from_upstream({"id": "x", "tags": ["image", "video"]}) == "video"


# ── 边界 ──────────────────────────────────────────────────────────────────

def test_没有任何元数据返回空():
    """空串 = 上游没给，交给名字推断；不能瞎猜成 chat。"""
    assert kind_from_upstream({"id": "x"}) == ""


def test_非字典输入返回空():
    assert kind_from_upstream("not-a-dict") == ""  # type: ignore[arg-type]


def test_认不出的词返回空():
    assert _map_kind_word("某个没见过的词") == ""
    assert _map_kind_word("") == ""


def test_图生视频是视频():
    """`image-to-video` 含 image，但是视频。"""
    assert _map_kind_word("image-to-video") == "video"
    assert _map_kind_word("text-to-image") == "image"
