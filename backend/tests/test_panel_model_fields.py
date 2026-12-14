"""面板字段放行：模型行的 checkbox / 折叠（2026-12-01 用户报障）。

## 两个真 bug 都出在"字段没登记"

1. 模型行带 `action` 且 `actionLabel` 是空串 → 前端把空串当 falsy
   漏到兜底文案，每个模型旁边长出「登录」按钮；
2. 分组缺 `collapsible` → 几十个模型全展开，把账号区挤到几屏之外。

`parse_panel` 是**白名单清洗**：没登记的字段会被静默丢弃。
所以新增字段必须同时登记，否则插件说改了、界面没变化。
"""
from __future__ import annotations

from app import plugin_panels


def test_模型行不该带action():
    """🔴 模型行已有 checkbox，再挂 action 会让前端渲染出多余按钮。"""
    cleaned = plugin_panels.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{
            "type": "list",
            "groups": [{
                "title": "模型", "count": 1,
                "items": [{"id": "a", "label": "x", "checkbox": True,
                           "checkboxAction": "gateway.toggle_model"}],
            }],
        }],
    })
    item = cleaned["widgets"][0]["groups"][0]["items"][0]
    assert "action" not in item
    assert item.get("checkbox") is True
    assert item.get("checkboxAction") == "gateway.toggle_model"


def test_折叠字段被放行():
    """没登记 `collapsible` → 界面永远不折叠。"""
    cleaned = plugin_panels.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{
            "type": "list",
            "groups": [{
                "title": "模型", "count": 0, "items": [],
                "collapsible": True, "defaultOpen": False,
            }],
        }],
    })
    group = cleaned["widgets"][0]["groups"][0]
    assert group.get("collapsible") is True
    assert group.get("defaultOpen") is False


def test_defaultOpen为false也要保留():
    """🔴 `False` 是有效值，不能用 `if group.get(key)` 过滤——
    那会把 `defaultOpen: False` 当成"没给"，默认又变成展开。"""
    cleaned = plugin_panels.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{
            "type": "list",
            "groups": [{"title": "g", "count": 0, "items": [],
                        "collapsible": True, "defaultOpen": False}],
        }],
    })
    group = cleaned["widgets"][0]["groups"][0]
    assert "defaultOpen" in group
    assert group["defaultOpen"] is False


def test_账号行仍带action():
    """放行新字段不能反过来把账号行的 action 吃掉。"""
    from app import plugin_panels as pp

    cleaned = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{
            "type": "list",
            "groups": [{
                "title": "账号", "count": 1,
                "items": [{"id": "a", "label": "号A",
                           "action": "account.delete", "actionLabel": "删除",
                           "health": "invalid", "refresh": True}],
            }],
        }],
    })
    item = cleaned["widgets"][0]["groups"][0]["items"][0]
    assert item["action"] == "account.delete"
    assert item["actionLabel"] == "删除"
    assert item["health"] == "invalid"
    assert item["refresh"] is True
