"""续期成功后「过期状态不消失」的回归测试（2026-12-04 用户报障）。

## 用户原话

> 就算刷新凭证上面说明 workbuddy：续期 2 · 跳过 0 · 失败 0，
> 可是如图所示显示的还是过期状态

## 根因（极其隐蔽）

上游 `/v2/plugin/auth/token/refresh` 返回的是**相对秒数**：

    data: { accessToken, refreshToken, expiresIn, refreshExpiresIn, ... }

而 `_refresh_buddy` 只找**绝对时间戳** `expiresAt` / `refreshExpiresAt`。
于是 `updates` 里永远没有 `expires_at` ⇒ 号池里的旧值原封不动
⇒ 面板继续按旧值显示「凭据已过期」。

**续期确实成功了**（`kind=refreshed`，`failed=0`），
但用户看不到任何变化 —— 这正是"说了成功却没用"的典型形态。

## 这批测试钉住

1. `expiresIn` 必须换算成毫秒时间戳进 `updates`；
2. `refreshExpiresIn` 同理；
3. 上游**没给**这两个字段时不得瞎编（不能写 0 或当前时间）；
4. 额度文案里的"过期"必须写明是**额度包**，不能让人读成账号过期。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import credential_health  # noqa: E402
import pool  # noqa: E402
import quota  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status

    def json(self) -> dict:
        return self._payload


class _FakeSession:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status_code = status
        self.trust_env = False

    def post(self, *args, **kwargs):  # noqa: ARG002
        return _FakeResponse(self._payload, self.status_code)

    def close(self) -> None:
        pass


def _buddy_account() -> pool.Account:
    return pool.from_dict([{
        "id": "wb-1", "channel": "workbuddy", "name": "A",
        "base_url": "", "api_key": "TOK",
        "models": ["m"], "discovered": ["m"], "disabled_models": [],
        "credential_kind": "bearer",
        "credential_meta": {
            "access_token": "OLD", "refresh_token": "RT-OLD",
            "expires_at": 1827460185000,
            "refresh_expires_at": 1827460185000,
        },
    }])[0]


def _patch_session(monkeypatch, payload: dict, status: int = 200) -> None:
    """把 `requests.Session` 换成假会话（不发真请求）。"""
    import requests

    monkeypatch.setattr(
        requests, "Session", lambda: _FakeSession(payload, status))


def test_相对秒数被换算成毫秒时间戳(monkeypatch):
    """🔴 `expiresIn` 是秒数，`expires_at` 要毫秒。

    单位搞错会让凭据"过期"在一秒内发生或延后一千年，两者都很糟。
    """
    _patch_session(monkeypatch, {
        "data": {
            "accessToken": "NEW", "refreshToken": "RT-NEW",
            "expiresIn": 3600, "refreshExpiresIn": 86400,
        }
    })
    outcome = credential_health.refresh_credential(_buddy_account())
    assert outcome["ok"] is True
    updates = outcome["updates"]
    assert "expires_at" in updates, (
        "expiresIn 没被换算成 expires_at —— 续期成功后仍会显示过期"
    )
    # 允许几秒误差。
    expected_ms = (time.time() + 3600) * 1000
    assert abs(updates["expires_at"] - expected_ms) < 5000
    assert abs(updates["refresh_expires_at"] - (time.time() + 86400) * 1000) < 5000


def test_拿不到过期时间时不瞎编(monkeypatch):
    """上游没给 `expiresIn` 时不得自己填一个值 —— 那会造出假的有效期。"""
    _patch_session(monkeypatch, {
        "data": {"accessToken": "NEW", "refreshToken": "RT-NEW"}
    })
    outcome = credential_health.refresh_credential(_buddy_account())
    assert outcome["ok"] is True
    assert "expires_at" not in outcome["updates"]
    assert "refresh_expires_at" not in outcome["updates"]


def test_换算后的时间必须晚于旧值(monkeypatch):
    """续期的意义就是"把过期时间往后推"，不能反而更早。

    用**真实量级**：workbuddy 实测 `expiresIn` 是 31057630 秒（359 天）。
    早先我随手写 3600（1 小时），算出来反而比旧值（359 天后）更早 ——
    那是我测试数据不对，不是代码不对。
    """
    account = _buddy_account()
    old = account.credential_meta["expires_at"]
    _patch_session(monkeypatch, {
        "data": {"accessToken": "NEW", "expiresIn": 31057630}
    })
    outcome = credential_health.refresh_credential(account)
    new = outcome["updates"]["expires_at"]
    assert new > old, "续期后过期时间没有推后"


# ── 额度文案：必须写明"额度包" ────────────────────────────────────────────

def test_额度文案说明是额度包过期而不是账号过期():
    """🔴 用户把「1 个已过期」读成"账号过期了"，于是反复点刷新。

    那句讲的是 **Bonus Pack**（额度包）过期，与凭据状态无关。
    主语必须写全 —— 直接测**纯函数**，不伪造 HTTP 响应
    （早先那版要伪造整个响应体，字段对不上就退化成 skip，等于没测）。
    """
    # 真实形态：Bonus Pack 已过期（Status=3）+ Free Plan 剩余 0。
    outcome = quota.format_pack_quota(remaining=0.0, valid_count=1,
                                      expired_count=1)
    label = outcome["label"]
    assert "额度包" in label, f"额度文案没写明是额度包：{label!r}"
    assert "账号" not in label, "文案里出现了「账号」，会被读成账号过期"
    assert outcome["expired_packs"] == 1


def test_额度包全过期时文案也含主语():
    """另一支分支（valid_count == 0）同样不能省主语。"""
    outcome = quota.format_pack_quota(remaining=0.0, valid_count=0,
                                      expired_count=3)
    assert "额度包" in outcome["label"]
    assert "3" in outcome["label"]


def test_两种过期措辞都含额度包():
    """任何分支都不能出现"N 个已过期"这种省掉主语的写法。"""
    source = (Path(__file__).resolve().parent / "quota.py").read_text(
        encoding="utf-8")
    assert "个已过期" not in source or "个额度包已过期" in source
    # 更严格：不允许出现"· N 个已过期"（主语被省掉）的 f-string 片段。
    assert '{expired_count} 个已过期' not in source, (
        "还有省掉「额度包」的写法，用户会读成账号过期"
    )
