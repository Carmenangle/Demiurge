"""Qoder 额度查询（2026-12-01 第二次踩同一个坑）。

## 又一次"打错域名"

续期修好（`openapi.qoder.sh`）之后，额度查询仍报 **HTTP 401**。
原因一样：`/sash/api/v2/me/usage` 也在 **openapi 域**，
而我们用的是 auth 域 `qoder.com`。

实测：
    https://qoder.com/sash/api/v2/me/usage              → 401
    https://openapi.qoder.sh/sash/api/v2/me/usage       → 200 ✅

## 响应结构（实测）

```json
{"qoderUsage": {
    "userQuota":  {"total": 0,    "used": 0,    "remaining": 0},
    "addOnQuota": {"total": 1600, "used": 1600, "remaining": 0},
    "isQuotaExceeded": true}}
```

可用额度 = `userQuota.remaining + addOnQuota.remaining`。
这个号的真实情况就是 **0 / 1600，额度已用尽** —— 不是查询失败。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import quota  # noqa: E402

REAL = {
    "displayMode": "qoder",
    "qoderUsage": {
        "userId": "01a1669f",
        "userType": "personal_standard",
        "usageType": "credits",
        "isQuotaExceeded": True,
        "userQuota": {"total": 0, "used": 0, "remaining": 0, "unit": "credits"},
        "addOnQuota": {"total": 1600, "used": 1600, "remaining": 0,
                       "unit": "credits"},
    },
}


def _patch(monkeypatch, payload=None, status=200, capture=None):
    class FakeResponse:
        status_code = status

        @staticmethod
        def json():
            return payload if payload is not None else REAL

    class FakeSession:
        def get(self, url, **_kwargs):
            if capture is not None:
                capture.append(url)
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(quota, "_session", lambda: FakeSession())
    monkeypatch.setattr(quota, "_token", lambda _a: "tok")


class Account:
    channel = "qoder"


class AccountCn:
    channel = "qodercn"


def test_用量域名是openapi(monkeypatch):
    """🔴 核心回归：必须打 openapi 域。用 auth 域会 401。"""
    captured: list[str] = []
    _patch(monkeypatch, capture=captured)
    quota._query_qoder(Account())
    assert captured == ["https://openapi.qoder.sh/sash/api/v2/me/usage"]


def test_国内版用量域名(monkeypatch):
    captured: list[str] = []
    _patch(monkeypatch, capture=captured)
    quota._query_qoder(AccountCn())
    assert captured == ["https://openapi.qoder.com.cn/sash/api/v2/me/usage"]


def test_读套餐与加油包之和(monkeypatch):
    """真实响应：套餐 0 + 加油包 0 = 0。"""
    _patch(monkeypatch)
    result = quota._query_qoder(Account())
    assert result["ok"] is True
    assert result["remaining"] == 0.0


def test_有余额时正确求和(monkeypatch):
    payload = {
        "qoderUsage": {
            "userQuota": {"total": 500, "used": 100, "remaining": 400},
            "addOnQuota": {"total": 1000, "used": 200, "remaining": 800},
        },
    }
    _patch(monkeypatch, payload=payload)
    result = quota._query_qoder(Account())
    assert result["remaining"] == 1200.0
    assert "1200" in result["label"]


def test_额度用尽时说清原因(monkeypatch):
    """「0 / 1600 Credits」比光一个 0 有用得多。"""
    _patch(monkeypatch)
    result = quota._query_qoder(Account())
    assert "1600" in result["label"]
    assert "用尽" in result["label"]


def test_没有加油包也能算(monkeypatch):
    payload = {"qoderUsage": {"userQuota": {"total": 100, "remaining": 60}}}
    _patch(monkeypatch, payload=payload)
    result = quota._query_qoder(Account())
    assert result["remaining"] == 60.0


def test_401如实报错(monkeypatch):
    _patch(monkeypatch, payload={}, status=401)
    result = quota._query_qoder(Account())
    assert result["ok"] is False
    assert "401" in result["detail"]


# ── 2026-12-03：分层显示（套餐 / 加油包分开） ──────────────────────────────

def test_套餐与加油包分开显示(monkeypatch):
    """🔴 只看总数会让人以为"还有 200，怎么调不通"。

    国内版真实数据：套餐 2000 已用尽（余 0）+ 加油包 3100 用 2900（余 200）。
    只显示「200 / 5100」会让人以为套餐还有额度。
    """
    payload = {"qoderUsage": {
        "userQuota": {"total": 2000, "used": 2000, "remaining": 0},
        "addOnQuota": {"total": 3100, "used": 2900, "remaining": 200},
        "isQuotaExceeded": False,
    }}
    _patch(monkeypatch, payload=payload)
    result = quota._query_qoder(AccountCn())

    assert result["remaining"] == 200.0
    # 两个桶都要在文案里出现，并且各带自己的数字。
    assert "套餐 0/2000" in result["label"]
    assert "加油包 200/3100" in result["label"]


def test_套餐全用尽但总量还有时不算额度用尽(monkeypatch):
    """`isQuotaExceeded=False` 时不该说"额度已用尽"（加油包还有钱）。"""
    payload = {"qoderUsage": {
        "userQuota": {"total": 2000, "remaining": 0},
        "addOnQuota": {"total": 3100, "remaining": 200},
        "isQuotaExceeded": False,
    }}
    _patch(monkeypatch, payload=payload)
    assert "用尽" not in quota._query_qoder(AccountCn())["label"]


def test_请求头带桌面app身份(monkeypatch):
    """`Cosy-ClientType: 10` 是桌面 app 身份，缺了活动可能不下发。

    这里通过拦 headers 确认它真的发出去了。
    """
    captured: list[dict] = []

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return REAL

    class FakeSession:
        def get(self, url, headers=None, **_kwargs):
            captured.append(headers or {})
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(quota, "_session", lambda: FakeSession())
    monkeypatch.setattr(quota, "_token", lambda _a: "tok")
    quota._query_qoder(Account())

    assert captured[0]["Cosy-ClientType"] == "10"
    assert captured[0]["User-Agent"] == "Qoder"
