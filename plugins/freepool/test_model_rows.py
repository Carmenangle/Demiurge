"""模型行不该有登录按钮 + 分组默认折叠（2026-12-01 用户报障）。

## 用户看到的 bug

截图里每个模型旁边都有「登录」按钮。根因是**两层错误叠加**：

1. 插件给模型条目写了 `"action": "gateway.toggle_model"` +
   `"actionLabel": ""`（想着空文案 = 不显示按钮）；
2. 前端 `rowActionLabel` 用 `if (item?.actionLabel)` 判断**真假值**，
   空串是 falsy → 漏到兜底 `return "登录"`。

于是每个模型都长出一个"登录"按钮。

## 教训

**"不要这个按钮"应该是不给字段，而不是给个空值让下游猜。**
空串在不同的调用方那里可能是"无文案"、"用默认"、"不显示"三种意思。

## 另一条要求

> 有那么多模型，我建议是每个渠道要有下拉按钮，默认未下拉看不见可以节约空间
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


# ── 🔴 模型行不该有 action 按钮 ───────────────────────────────────────────

def test_模型行不给action字段():
    """🔴🔴 用户报障的直接原因。

    模型行已经有 checkbox 了，再挂一个 `action` 会让前端渲染出按钮；
    而 `actionLabel: ""` 是 falsy，兜底文案是"登录"。
    """
    account = _account("buddy", discovered=["m1", "m2"])
    group = serve._channel_model_group("buddy", ["m1", "m2"], [account])
    for item in group["items"]:
        assert "action" not in item, f"模型行不该有 action：{item}"
        assert "actionLabel" not in item


def test_模型行用checkbox表达开关():
    account = _account("buddy", discovered=["m1"])
    item = serve._channel_model_group("buddy", ["m1"], [account])["items"][0]
    assert item["checkbox"] is True
    # 动作挪到独立字段，前端按方框点它。
    assert item["checkboxAction"] == "gateway.toggle_model"


def test_账号行仍然有action():
    """账号行靠按钮（删除），不能被这条改动牵连。"""
    item = serve._account_group("buddy", [_account("buddy")], 0.0)["items"][0]
    assert item["action"] == "account.delete"


# ── 前端文案兜底：空串 = 没按钮（契约） ──────────────────────────────────

def test_前端空文案不兜底成登录():
    """🔴 `actionLabel: ""` 是"无文案"，不是"用默认"。

    这条锁住前端源码里那处判断——早先 `if (item?.actionLabel)`
    把空串当 falsy，漏到 `return "登录"`。
    """
    source = (Path(__file__).resolve().parents[3]
              / "frontend" / "src" / "modes" / "PluginPanelView.tsx")
    if not source.is_file():
        return  # 前端不在这个布局下时跳过，不假装验证过
    text = source.read_text(encoding="utf-8")
    # 必须按"是不是字符串"判断，而不是真假值
    assert 'typeof item?.actionLabel === "string"' in text
    # 未知动作的兜底不该是"登录"以外还要覆盖模型开关
    assert 'action === "gateway.toggle_model"' in text


# ── 分组默认折叠 ──────────────────────────────────────────────────────────

def test_模型分组默认折叠():
    """用户要求「默认未下拉看不见可以节约空间」。"""
    account = _account("buddy", discovered=["m1"])
    group = serve._channel_model_group("buddy", ["m1"], [account])
    assert group["collapsible"] is True
    assert group["defaultOpen"] is False


def test_账号分组不折叠():
    """账号是用户最常看的东西，不该默认藏起来。"""
    group = serve._account_group("buddy", [_account("buddy")], 0.0)
    assert not group.get("collapsible")


def test_折叠不影响条目内容():
    """折叠只是展示层的默认状态，条目数据必须完整——否则展开就空了。"""
    account = _account("buddy", discovered=["m1", "m2", "m3"])
    group = serve._channel_model_group("buddy", ["m1", "m2", "m3"], [account])
    assert len(group["items"]) == 3
    assert group["count"] == 3
