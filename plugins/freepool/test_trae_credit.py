"""TRAE 积分解析（2026-12-01 用户报障「积分显示均为 0」）。

## 真实根因

用户截图里每个 TRAE 账号都显示「0 积分 · 每日 100 · 今日已签」——
签到状态是对的，唯独积分是 0。

查上游原始响应（`/checkin/status`）：

```json
{"checked_in": true, "code": 0, "credits": 100,
 "did_checked_in": true, "enable": true,
 "extra_credits": 100, "message": "success"}
```

而代码读的是 `total_credits` —— **这个键根本不存在**，于是
`num("total_credits")` → 0.0，`_query_trae` 又用 `or 0.0` 兜底，
最终显示「0 积分」。

**数字一直都有，只是读错了键名。**
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from trae_sender import _parse_checkin_body  # noqa: E402


def _body(**over: object) -> dict:
    base = {
        "checked_in": True, "code": 0, "credits": 100,
        "did_checked_in": True, "enable": True,
        "extra_credits": 100, "message": "success",
    }
    base.update(over)
    return base


def test_真实响应解析出总额():
    """🔴 用户报障的直接修复点：credits + extra_credits = 200。"""
    result = _parse_checkin_body(_body())
    assert result["ok"] is True
    assert result["daily_credit"] == 100.0
    assert result["total_credit"] == 200.0


def test_签到状态字段正确():
    result = _parse_checkin_body(_body(checked_in=True, enable=True))
    assert result["today_checked_in"] is True
    assert result["active"] is True


def test_未签到时状态为假():
    result = _parse_checkin_body(_body(checked_in=False))
    assert result["today_checked_in"] is False


def test_有总额字段时直接用():
    result = _parse_checkin_body(_body(total_credits=500))
    assert result["total_credit"] == 500.0


def test_只有基础额度():
    result = _parse_checkin_body(_body(extra_credits=0))
    assert result["total_credit"] == 100.0


def test_没有任何额度字段时标记为查不到():
    """没给字段 ≠ 没钱。要有办法区分这两件事。"""
    body = {k: v for k, v in _body().items() if "credit" not in k}
    result = _parse_checkin_body(body)
    assert result["has_credit_fields"] is False


def test_有额度字段时为真():
    assert _parse_checkin_body(_body())["has_credit_fields"] is True


def test_业务错误不当成功():
    result = _parse_checkin_body({"code": 1234, "message": "失败了"})
    assert result["ok"] is False
    assert "1234" in result["detail"]


def test_streak_days():
    assert _parse_checkin_body(_body(streak_days=7))["streak_days"] == 7
