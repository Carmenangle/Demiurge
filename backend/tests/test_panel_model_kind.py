"""面板字段放行：模型类别（2026-12-01）。

用户要求在每个模型旁边标出类别（conversations/video/drawing/music/ppt）。
插件推导出 `kind` 后，核心的 `parse_panel` 是**白名单清洗** ——
没登记的字段会被静默丢弃，界面上就永远看不到类别。
"""
from __future__ import annotations

from app import plugin_panels


def test_放行kind字段():
    cleaned = plugin_panels.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{
            "type": "list",
            "groups": [{
                "title": "g", "count": 2,
                "items": [
                    {"id": "a", "label": "Auto", "kind": "chat"},
                    {"id": "b", "label": "Dall-E", "kind": "image"},
                ],
            }],
        }],
    })
    items = cleaned["widgets"][0]["groups"][0]["items"]
    assert items[0].get("kind") == "chat"
    assert items[1].get("kind") == "image"


def test_没kind时不凭空造():
    cleaned = plugin_panels.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{
            "type": "list",
            "groups": [{"title": "g", "count": 1,
                        "items": [{"id": "a", "label": "x"}]}],
        }],
    })
    item = cleaned["widgets"][0]["groups"][0]["items"][0]
    # 缺失就是缺失 —— 让前端自己去推断，不要在这里编一个。
    assert "kind" not in item
