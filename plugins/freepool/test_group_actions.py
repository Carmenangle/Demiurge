"""渠道分组的多按钮（2026-12-01 用户要求）。

## 用户原话

> 不应该还有个一键刷新凭证的按钮吗就是每个渠道的一键领取的左侧

## 改动

早先分组只支持**单个** `groupAction`，放不下「刷新凭证 + 一键领取」。
改成 `groupActions` 数组，**顺序即界面顺序**。

## 只给真能用的按钮

| 渠道 | 刷新凭证 | 一键领取 |
|---|---|---|
| qoder | ✅ | ✅ |
| workbuddy | ✅ | ✅ |
| qoder / qodercn | ✅ | ✅ |
| workbuddy / buddy | ✅ | ✅ |
| trae | ✅（`ExchangeToken`） | ✅ |
| codearts | ✅（STS + DPoP） | ✅ |
| zcode | ❌ | ❌ |

ZCode 两个都不支持 → 空数组，前端不渲染按钮组，
靠 `groupActionHint` 说明原因。**不给点了没反应的灰按钮。**
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

import serve  # noqa: E402


def _actions(channel: str, can_claim: bool) -> list[str]:
    return [one["action"] for one in serve._channel_group_actions(channel, can_claim)]


def test_刷新凭证在一键领取左侧():
    """🔴 用户要求的位置：刷新凭证在左；代理下拉紧随其后（2026-12-06）。"""
    actions = _actions("qoder", True)
    assert actions == ["channel.refresh", "channel.claim", "gateway.set_proxy"]


def test_trae现在两个按钮都有():
    """TRAE **有**续期端点 → 「刷新凭证」与「一键领取」都在（2026-12-03 纠正）。

    早先这条断言 `actions == ["channel.claim"]`，理由是「TRAE 没有公开续期端点」。
    真机验通后该结论作废：续期在 `api.trae.com.cn` 的 `ExchangeToken`，
    而不是对话域 `mchost.guru`。
    """
    actions = _actions("trae", True)
    assert actions == ["channel.refresh", "channel.claim", "gateway.set_proxy"]


def test_codearts两个按钮都有():
    """用户报障点：CodeArts 的「一键领取」现在真的有了。"""
    actions = _actions("codearts", True)
    assert actions == ["channel.refresh", "channel.claim", "gateway.set_proxy"]


def test_不能领取时只给刷新加代理():
    """不能领取时仍要有代理下拉——用户要它在「刷新凭证」旁边。"""
    actions = _actions("qoder", False)
    assert actions == ["channel.refresh", "gateway.set_proxy"]


def test_两个都不支持仍给代理下拉():
    """ZCode 没有领取/续期，但代理下拉照样要有（就近入口）。"""
    assert _actions("zcode", False) == ["gateway.set_proxy"]


def test_按钮带文案和提示():
    actions = serve._channel_group_actions("qoder", True)
    assert actions[0]["label"] == "刷新凭证"
    assert actions[0]["hint"]
    assert actions[1]["label"]  # 领取文案按渠道语义走


def test_领取按钮是主色调():
    """一键领取用绿色（主），刷新凭证中性（次），避免两个都抢眼。"""
    actions = serve._channel_group_actions("qoder", True)
    assert actions[0].get("tone") == "muted"
    assert actions[1].get("tone") == "ok"


# ── 核心侧清洗 ────────────────────────────────────────────────────────────

def test_核心清洗保留顺序():
    from app import plugin_panels

    cleaned = plugin_panels._clean_group_actions([
        {"action": "channel.refresh", "label": "刷新凭证", "tone": "muted"},
        {"action": "channel.claim", "label": "一键领取", "tone": "ok"},
    ])
    assert [one["action"] for one in cleaned] == ["channel.refresh", "channel.claim"]


def test_核心清洗丢弃无action项():
    from app import plugin_panels

    cleaned = plugin_panels._clean_group_actions([
        {"label": "没有动作"},
        {"action": "", "label": "空"},
        {"action": "channel.claim", "label": "好"},
        "不是对象",
    ])
    assert cleaned == [{"action": "channel.claim", "label": "好"}]


def test_核心清洗缺label时用action兜底():
    from app import plugin_panels

    cleaned = plugin_panels._clean_group_actions([{"action": "x.y"}])
    assert cleaned[0]["label"] == "x.y"
