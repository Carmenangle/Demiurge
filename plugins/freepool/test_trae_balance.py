"""TRAE 真实积分余额（2026-12-01 用户第二次纠正积分）。

## 用户给的对照

xdpool 截图里 TRAE 三个号真实积分是：

    153******84   0
    155******52   177.22（当时）
    153******09   2194.73

而我们三个号**都显示「200 积分」**。

## 为什么错

早先读的是签到状态里的 `credits: 100` + `extra_credits: 100` ——
那是「**签到一次能拿多少**」，不是「**账上现在有多少**」。

真实余额在另一个端点：

    POST https://api.trae.cn/trae/api/v2/pay/ide_user_ent_usage
    body {"require_usage": true, "req_source": 2}

响应 `user_entitlement_pack_list[]`，每包：

    entitlement_base_info.quota.credits_limit   ← 总量
    usage.credits_amount                        ← 已用
    entitlement_base_info.display_desc          ← 包名

剩余 = limit - used，各包相加即总余额。

## 关键教训

**「签到额度」和「账户余额」是两个完全不同的东西。**
名字都带"积分"，但一个是"能领多少"，一个是"现有多少"。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import quota  # noqa: E402

CHECKIN_OK = {
    "ok": True, "active": True, "today_checked_in": True,
    "streak_days": 0, "daily_credit": 100.0, "total_credit": 200.0,
    "has_credit_fields": True, "detail": "",
}


def _pack(name: str, limit: float, used: float) -> dict:
    return {
        "entitlement_base_info": {
            "quota": {"credits_limit": limit},
            "display_desc": name,
        },
        "usage": {"credits_amount": used},
        "expire_time": 1796000000,
    }


def _patch(monkeypatch, balance):
    monkeypatch.setattr(
        "trae_sender.fetch_credit_balance",
        lambda _a: balance if callable(balance) is False else balance,
    )


def test_真的是读余额不是读签到额度(monkeypatch):
    """🔴 核心回归：签到额度是 200，但余额必须是 2194.73。"""
    balance = {
        "ok": True, "total": 2194.73, "detail": "",
        "packages": [
            {"name": "新用户福利", "total": 1500, "used": 0, "remaining": 1500},
            {"name": "每月登录赠送", "total": 500, "used": 5.27, "remaining": 494.73},
            {"name": "签到奖励", "total": 100, "used": 0, "remaining": 100},
        ],
    }
    _patch(monkeypatch, balance)
    monkeypatch.setattr("trae_sender.fetch_checkin_status", lambda _a: CHECKIN_OK)

    class Account:
        channel = "trae"

    result = quota._query_trae(Account())
    assert result["remaining"] == 2194.73
    assert "2194.73" in result["label"]
    # 不能出现签到额度的 200。
    assert "200 积分" not in result["label"]


def test_零余额说清是包都用尽(monkeypatch):
    balance = {
        "ok": True, "total": 0.0, "detail": "",
        "packages": [
            {"name": "每月登录赠送", "total": 500, "used": 500, "remaining": 0},
            {"name": "签到奖励", "total": 100, "used": 100, "remaining": 0},
        ],
    }
    _patch(monkeypatch, balance)
    monkeypatch.setattr("trae_sender.fetch_checkin_status", lambda _a: CHECKIN_OK)

    class Account:
        channel = "trae"

    result = quota._query_trae(Account())
    assert result["remaining"] == 0.0
    assert "用尽" in result["label"]


def test_有余额时列出包名(monkeypatch):
    balance = {
        "ok": True, "total": 156.07, "detail": "",
        "packages": [
            {"name": "签到奖励", "total": 100, "used": 0, "remaining": 100},
            {"name": "新用户福利", "total": 100, "used": 43.93, "remaining": 56.07},
        ],
    }
    _patch(monkeypatch, balance)
    monkeypatch.setattr("trae_sender.fetch_checkin_status", lambda _a: CHECKIN_OK)

    class Account:
        channel = "trae"

    result = quota._query_trae(Account())
    assert "156.07" in result["label"]
    assert "签到奖励" in result["label"]


def test_签到状态仍作为提示(monkeypatch):
    """签到信息不该丢 —— 只是不再充当积分数字。"""
    balance = {"ok": True, "total": 50.0, "detail": "", "packages": []}
    _patch(monkeypatch, balance)
    monkeypatch.setattr("trae_sender.fetch_checkin_status", lambda _a: CHECKIN_OK)

    class Account:
        channel = "trae"

    result = quota._query_trae(Account())
    assert "今日已签" in result["label"]


def test_余额查询失败时不冒充0(monkeypatch):
    _patch(monkeypatch, {"ok": False, "detail": "HTTP 500", "total": 0, "packages": []})
    monkeypatch.setattr("trae_sender.fetch_checkin_status", lambda _a: CHECKIN_OK)

    class Account:
        channel = "trae"

    result = quota._query_trae(Account())
    assert "查询不到" in result["label"]
