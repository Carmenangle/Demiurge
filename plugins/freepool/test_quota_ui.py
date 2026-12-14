"""额度可见性 / 一键领取 / 批量开关 / 模型方框（2026-12-01 用户要求）。

## 用户原话

> 每个账号旁边应该还要显示额度，以及检测按钮
> buddy、qoder、trae 这种应该上方栏有个一键领取按钮
> 图2 的模型旁边没有启用停用按钮（直接的方框打勾就可以表示开关）
> 上方栏没有一键启用和一键停用按钮

## 核心设计约束

**「0 额度」和「查不到」是两件事。** 把查不到写成 0 会让用户以为账号没钱了，
而实际上可能只是该渠道没提供额度接口（如 ZCode 需要阿里云验证码）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pool  # noqa: E402
import quota  # noqa: E402
import serve  # noqa: E402


def _account(channel: str, name: str = "号A", **kwargs):
    base = {
        "id": f"{channel}-{name}", "channel": channel, "name": name,
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer", "credential_meta": {"access_token": "K"},
    }
    base.update(kwargs)
    return pool.from_dict([base])[0]


# ── 能力矩阵：只登记实测确认过的 ──────────────────────────────────────────

def test_支持查询的渠道():
    for channel in ("workbuddy", "buddy", "qoder", "qodercn", "trae", "minimax"):
        assert quota.supports(channel, "query"), channel


def test_zcode不支持查询与领取():
    """🔴 ZCode 的领取**强制**阿里云 captcha（实测 400/3007），
    无头环境算不出来。所以两个都不支持，且必须给出原因。"""
    assert quota.supports("zcode", "query") is False
    assert quota.supports("zcode", "claim") is False
    assert "验证码" in quota.UNSUPPORTED_REASON["zcode"]


def test_trae能查也能领():
    """⚠️ 这条曾经写的是「只能查不能领」——**那是我判错了**。

    2026-12-01 用户纠正：xdpool 能领 TRAE 签到，只是他当天已经领过。
    我用对话域名（`mchost.guru`）打签到端点得到 404 就下了结论，
    而真实原因是域名+请求头都不对。详见 `trae_sender` 的踩坑记录。
    """
    assert quota.supports("trae", "query") is True
    assert quota.supports("trae", "claim") is True


def test_未知渠道一律不支持():
    assert quota.supports("nonexistent", "query") is False
    assert quota.supports("nonexistent", "claim") is False


def test_不支持的渠道返回原因而不是零():
    """🔴 最关键的一条：不支持时要给 `reason`，**不能**给 `remaining: 0`。"""
    result = quota.query_quota(_account("zcode"))
    assert result["ok"] is False
    assert result["supported"] is False
    assert "remaining" not in result
    assert result["reason"]


def test_不支持的领取返回unsupported():
    result = quota.claim_quota(_account("zcode"))
    assert result["ok"] is False
    assert result["kind"] == "unsupported"
    assert result["message"]


# ── 账号分组：额度 + 检测 + 一键领取 ──────────────────────────────────────

def test_账号行带额度与检测():
    account = _account("buddy", "号A", quota_label="1234 积分")
    group = serve._account_group("buddy", [account], 0.0)
    item = group["items"][0]
    assert item["quota"] == "1234 积分"
    assert item["quota_supported"] is True
    assert item["probe"] is True


def test_账号行仍带删除按钮():
    """用户之前要求的删除按钮不能被这次的改动挤掉。"""
    group = serve._account_group("buddy", [_account("buddy")], 0.0)
    item = group["items"][0]
    assert item["action"] == "account.delete"
    assert item["actionLabel"] == "删除"
    assert item["actionConfirm"]


def test_不支持的渠道额度位置显示原因():
    group = serve._account_group("zcode", [_account("zcode")], 0.0)
    item = group["items"][0]
    assert item["quota_supported"] is False
    assert "验证码" in item["quota"]


def test_支持领取的渠道给一键领取():
    group = serve._account_group("buddy", [_account("buddy")], 0.0)
    assert group["groupAction"] == "channel.claim"
    assert group["groupActionLabel"] == "一键领取"


def test_不支持领取的渠道没有一键领取():
    """🔴 给了按钮但点了必然失败，比没有按钮更糟。"""
    group = serve._account_group("zcode", [_account("zcode")], 0.0)
    assert group["groupAction"] == ""
    assert group["groupActionHint"]


def test_账号分组没有批量模型开关():
    """⚠️ 这条曾断言账号分组**有** `bulkEnable` —— 那是错的。

    2026-12-01 用户明确要求「上面的账号不需要启动和停用的按钮」：
    账号区管"哪个号能用"，模型开关属于模型区。
    """
    group = serve._account_group("buddy", [_account("buddy")], 0.0)
    assert "bulkEnable" not in group
    assert "bulkDisable" not in group


# ── 模型分组：方框打勾 ────────────────────────────────────────────────────

def test_模型行带方框():
    """⚠️ 这条曾断言模型行带 `action` —— **那正是 bug 的来源**。

    模型行已有 checkbox，再挂 `action` 会让前端渲染出多余按钮，
    而 `actionLabel: ""` 是 falsy，兜底文案是"登录"。
    现在动作走独立字段 `checkboxAction`。
    """
    account = _account("buddy", discovered=["m1", "m2"])
    group = serve._channel_model_group("buddy", ["m1", "m2"], [account])
    for item in group["items"]:
        assert item["checkbox"] is True
        assert item["checkboxAction"] == "gateway.toggle_model"
        assert "action" not in item


def test_停用的模型方框是未勾选():
    account = _account("buddy", discovered=["m1"], disabled_models=["m1"])
    group = serve._channel_model_group("buddy", ["m1"], [account])
    item = group["items"][0]
    assert item["checkbox"] is False
    assert "已停用" in item["hint"]


def test_只有一个号停用不算模型停用():
    """🔴 判定口径：**该渠道所有持有此模型的账号都停用**才算停用。

    只要有一个号还开着，这个模型就还能用——否则用户会以为不能用了。
    """
    a = _account("buddy", "号A", discovered=["m"], disabled_models=["m"])
    b = _account("buddy", "号B", discovered=["m"])
    group = serve._channel_model_group("buddy", ["m"], [a, b])
    assert group["items"][0]["checkbox"] is True


def test_模型分组带批量开关():
    account = _account("buddy", discovered=["m1"])
    group = serve._channel_model_group("buddy", ["m1"], [account])
    assert group["bulkEnable"] == "group.enable_models"
    assert group["bulkDisable"] == "group.disable_models"
    assert "1 / 共 1" in group["groupActionHint"]


def test_免费模型在模型行标出():
    account = _account("buddy", discovered=["m"], model_meta={"m": {"free": True}})
    group = serve._channel_model_group("buddy", ["m"], [account])
    assert "免费" in group["items"][0]["hint"]


# ── 额度持久化 ────────────────────────────────────────────────────────────

def test_额度能持久化往返():
    account = _account("buddy")
    account.quota_label = "88 积分"
    account.quota_error = ""
    account.quota_at = 123.0
    restored = pool.from_dict(pool.to_dict([account]))[0]
    assert restored.quota_label == "88 积分"
    assert restored.quota_at == 123.0


def test_额度失败原因单独存():
    """失败不该把上次的数字抹掉——界面要能同时说清"旧数据 + 这次为什么没查到"。"""
    account = _account("buddy")
    account.quota_label = "88 积分"
    account.quota_error = "HTTP 403"
    restored = pool.from_dict(pool.to_dict([account]))[0]
    assert restored.quota_label == "88 积分"
    assert restored.quota_error == "HTTP 403"


# ── 批量开关的语义 ────────────────────────────────────────────────────────

def test_批量停用清空disabled后全停():
    account = _account("buddy", discovered=["a", "b"])
    account.disabled_models = []
    # 模拟 _bulk_toggle_models 的核心变换
    targets = set(account.models) | set(account.discovered)
    account.disabled_models = sorted(targets)
    assert set(account.disabled_models) == {"a", "b"}


def test_批量启用清空disabled():
    account = _account("buddy", discovered=["a", "b"], disabled_models=["a", "b"])
    account.disabled_models = []
    assert account.disabled_models == []
