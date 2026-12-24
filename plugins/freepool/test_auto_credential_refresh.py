"""凭据到期前自动续期的回归（2026-12-17 用户要求）。

## 用户原话

> 关于凭证的刷新如果用户未能及时刷新就会过期，且后续刷新凭证均会被拒绝，
> 所以说需要自动刷新凭证保证不过期，定时间在12小时内就会刷新，
> 且我发现有的刷新凭证，刷新一次后只刷新到1天，再刷新后才到13天，
> 后续刷新也是13天，也就是说可能需要多次自动刷新凭证保证时长到上限即可

## 锁住什么

1. 剩余有效期 ≤ 12 小时（含已过期/被拒）才触发；12 小时以外不碰；
2. 单次续期只给 1 天时（TRAE 实测）会再续，直到到 13 天上限；
3. 到 13 天后不再续（后续刷新也是 13 天，不该刷到第二次以后还继续）；
4. DSH 托管的 TRAE 只同步一次，绝不重复调续期（单属主约定，2026-12-16）；
5. 续期被拒（401/expired）的 TRAE 标 `refresh_rejected`，之后不再反复撞上游；
6. `run_once` 只将符合条件的账号交给宿主续期。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import credential_auto_refresh as auto
import pool

NOW = 1_790_000_000.0
HOUR = 3600.0
DAY = 86400.0


def _account(channel: str = "trae", *, expires_in: float | None = HOUR, **meta):
    base_meta = {"access_token": "OLD", "uid": "U1", **meta}
    if expires_in is not None:
        base_meta["expires_at"] = str(int((NOW + expires_in) * 1000))
    row = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "OLD", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": base_meta,
    }
    return pool.from_dict([row])[0]


def _refreshed(token: str, expires_in: float, refresh_token: str = "R1"):
    return {
        "ok": True, "kind": "refreshed", "message": "续期成功",
        "updates": {
            "access_token": token,
            "refresh_token": refresh_token,
            "expires_at": str(int((NOW + expires_in) * 1000)),
        },
    }


# ── 触发窗口 ──────────────────────────────────────────────────────────────

def test_剩余不足12小时触发():
    account = _account(expires_in=11 * HOUR, refresh_token="RT")
    health = auto_state(account)
    assert auto.is_due(health) is True


def test_正好12小时触发_超过不触发():
    assert auto.is_due(auto_state(_account(expires_in=12 * HOUR, refresh_token="RT"))) is True
    assert auto.is_due(auto_state(_account(expires_in=12 * HOUR + 1, refresh_token="RT"))) is False
    assert auto.is_due(auto_state(_account(expires_in=13 * DAY, refresh_token="RT"))) is False


def test_已过期触发():
    assert auto.is_due(auto_state(_account(expires_in=-HOUR, refresh_token="RT"))) is True


def test_没有refresh_token不触发():
    health = auto_state(_account(expires_in=HOUR))
    assert health["can_refresh"] is False
    assert auto.is_due(health) is False


def test_没有过期时间不触发():
    account = _account(expires_in=None, refresh_token="RT")
    health = auto_state(account)
    assert health["expires_in"] is None
    assert auto.is_due(health) is False


def auto_state(account):
    import credential_health

    return credential_health.credential_state(account, now=NOW)


# ── 多次续期到上限 ────────────────────────────────────────────────────────

def test_TRAE续期一次只到1天会再续到13天():
    """实测 TRAE 第一次刷新只到 1 天，第二次才到 13 天。"""
    account = _account(expires_in=HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        if len(calls) == 1:
            return _refreshed("TOK1", 1 * DAY, "RT1")
        return _refreshed("TOK2", 13 * DAY, "RT2")

    result = auto.refresh_account(account, refresh_fn=refresh, now=NOW)

    assert len(calls) == 2, "第一次只到1天，应该再续一次到上限"
    assert result["ok"] is True
    assert result["attempts"] == 2
    meta = account.credential_meta
    assert meta["access_token"] == "TOK2"
    assert meta["refresh_token"] == "RT2"
    assert account.api_key == "TOK2"
    assert int(meta["expires_at"]) == int((NOW + 13 * DAY) * 1000)


def test_到13天后不再继续刷():
    account = _account(expires_in=HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        return _refreshed("TOK", 13 * DAY)

    result = auto.refresh_account(account, refresh_fn=refresh, now=NOW)

    assert len(calls) == 1
    assert result["attempts"] == 1


def test_续期不增长时停止_不无限重试():
    account = _account(expires_in=HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        return _refreshed("TOK", 1 * DAY)

    result = auto.refresh_account(account, refresh_fn=refresh, now=NOW)

    # 第一次 1h→1d（有增长），第二次还是 1d（不再增长）⇒ 停在 2 次。
    assert len(calls) == 2
    assert result["attempts"] == 2


def test_13天少43分钟也算到上限():
    """实测上限落地值 12.97 天（13 天减 43 分钟）必须视为已到上限，不能反复刷。"""
    account = _account(expires_in=HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        return _refreshed("TOK", 12.97 * DAY)

    auto.refresh_account(account, refresh_fn=refresh, now=NOW)
    assert len(calls) == 1


def test_非TRAE渠道单次续期即可():
    account = _account("qoder", expires_in=HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        return _refreshed("TOK", 2 * DAY)

    auto.refresh_account(account, refresh_fn=refresh, now=NOW)
    assert len(calls) == 1


def test_DSH托管只同步一次不重复续期():
    account = _account(expires_in=HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        return {
            "ok": True, "kind": "synced", "message": "已同步 dsh",
            "updates": {"access_token": "DSH-TOK", "expires_at": str(int((NOW + 1 * DAY) * 1000))},
        }

    result = auto.refresh_account(account, refresh_fn=refresh, now=NOW)

    assert len(calls) == 1, "synced 是 DSH 单属主，绝不能被自动循环再触发"
    assert result["ok"] is True
    assert account.credential_meta["access_token"] == "DSH-TOK"


# ── 失败与拒绝 ────────────────────────────────────────────────────────────

def test_TRAE续期被拒会标refresh_rejected并停止():
    account = _account(expires_in=-HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        return {"ok": False, "kind": "expired", "message": "续期被拒 401"}

    result = auto.refresh_account(account, refresh_fn=refresh, now=NOW)

    assert result["ok"] is False
    assert account.credential_meta.get("refresh_rejected") is True
    assert len(calls) == 1
    # 下一轮它不再可续期，不该反复撞上游。
    assert auto.is_due(auto_state(account)) is False


def test_网络失败只尝试一次():
    account = _account(expires_in=HOUR, refresh_token="RT")
    calls: list[str] = []

    def refresh(_acc):
        calls.append("x")
        return {"ok": False, "kind": "failed", "message": "网络错误"}

    result = auto.refresh_account(account, refresh_fn=refresh, now=NOW)
    assert result["ok"] is False
    assert len(calls) == 1


# ── run_once ──────────────────────────────────────────────────────────────

def test_run_once只处理到期账号():
    due = _account(expires_in=HOUR, refresh_token="RT")
    due.id = "due"
    fresh = _account(expires_in=5 * DAY, refresh_token="RT")
    fresh.id = "fresh"
    blocked = _account(expires_in=HOUR, refresh_token="RT")
    blocked.id = "blocked"
    blocked.blocked = True
    def renew(account, now):
        if account.id == "due":
            return auto.refresh_account(account, refresh_fn=lambda _a: _refreshed("NEW", 13 * DAY), now=now)
        raise AssertionError("不该续期未到期/blocked 账号")

    result = auto.run_once([due, fresh, blocked], renew=renew, now=NOW)

    assert result["checked"] == 1
    assert result["renewed"] == 1
    assert due.credential_meta["access_token"] == "NEW"


def test_run_once跳过正在续期的账号且下轮仍可尝试():
    due = _account(expires_in=HOUR, refresh_token="RT")
    due.id = "attempt-skipped"
    fresh = _account(expires_in=5 * DAY, refresh_token="RT")

    result = auto.run_once([fresh, due], renew=lambda _a, _now: None, now=NOW)

    assert result["checked"] == 0
    result = auto.run_once([due], renew=lambda _a, _now: {"ok": True}, now=NOW + 1)
    assert result["renewed"] == 1


# ── 真实分派链（credential_health.refresh_credential → trae_sender） ───────

def test_真实分派链连续两次续期到13天(monkeypatch):
    """不注入 refresh_fn：走真实的 credential_health → trae_sender 链路。"""
    import credential_store
    import trae_sender

    account = _account(expires_in=HOUR, refresh_token="RT")
    calls: list[int] = []

    monkeypatch.setattr(credential_store, "read_refs", dict)

    def fake_refresh_trae(_account):
        calls.append(1)
        token = f"TOK{len(calls)}"
        if len(calls) == 1:
            return {
                "ok": True, "kind": "refreshed", "message": "续期成功",
                "updates": {
                    "access_token": token, "refresh_token": "RT1",
                    "expires_at": str(int((NOW + 1 * DAY) * 1000)),
                },
            }
        return {
            "ok": True, "kind": "refreshed", "message": "续期成功",
            "updates": {
                "access_token": token, "refresh_token": "RT2",
                "expires_at": str(int((NOW + 13 * DAY) * 1000)),
            },
        }

    monkeypatch.setattr(trae_sender, "refresh_trae", fake_refresh_trae)

    result = auto.refresh_account(account, now=NOW)

    assert len(calls) == 2
    assert result["ok"] is True
    assert account.credential_meta["access_token"] == "TOK2"
    assert account.credential_meta["refresh_token"] == "RT2"
    assert account.api_key == "TOK2"


# ── serve 接线 ────────────────────────────────────────────────────────────

def test_serve巡检函数会续期并落盘(monkeypatch, tmp_path):
    import credential_health
    import serve

    account = _account(expires_in=HOUR, refresh_token="RT")
    account.id = "serve-due"
    state_path = tmp_path / "state.json"
    store = serve.Store(state_path)
    store.upsert(account)
    monkeypatch.setattr(serve, "STORE", store, raising=False)
    auto.reset_cooldown()

    # 巡检用真实当前时间；把本地过期时间改到「现在」附近。
    now = time.time()
    account.credential_meta["expires_at"] = now + HOUR
    seen = []

    def refresh(working):
        token = working.credential_meta["refresh_token"]
        seen.append(token)
        if token == "RT":
            return {"ok": True, "kind": "refreshed", "updates": {
                "access_token": "FIRST", "refresh_token": "RT1", "expires_at": now + DAY,
            }}
        assert serve.Store(state_path).snapshot()[0].credential_meta["refresh_token"] == "RT1"
        return {"ok": True, "kind": "refreshed", "updates": {
            "access_token": "SERVED", "refresh_token": "RT2", "expires_at": now + 13 * DAY,
        }}

    monkeypatch.setattr(credential_health, "refresh_credential", refresh)

    result = serve._auto_credential_refresh_once()

    assert result["checked"] == 1
    assert result["renewed"] == 1
    assert seen == ["RT", "RT1"]
    assert account.credential_meta["access_token"] == "SERVED"
    assert serve.Store(state_path).snapshot()[0].api_key == "SERVED"


def test_续期写盘失败后先补写最新凭据不重复提交(monkeypatch, tmp_path):
    import serve

    now = time.time()
    acc = _account(expires_in=HOUR, refresh_token="RT")
    acc.credential_meta["expires_at"] = now + HOUR
    state_path = tmp_path / "state.json"
    store = serve.Store(state_path)
    store.upsert(acc)
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    def refresh(_account):
        return {"ok": True, "kind": "refreshed", "updates": {
            "access_token": "NEW", "refresh_token": "RT1", "expires_at": now + 13 * DAY,
        }}

    def cannot_write():
        raise PermissionError("测试写盘失败")

    with monkeypatch.context() as patch:
        patch.setattr(serve.credential_health, "refresh_credential", refresh)
        patch.setattr(store, "_save", cannot_write)
        with pytest.raises(serve.SaveError):
            store.renew_credential(acc, automatic=True, now=now)

    assert serve.Store(state_path).snapshot()[0].credential_meta["refresh_token"] == "RT"
    assert acc.credential_meta["refresh_token"] == "RT1"
    monkeypatch.setattr(serve.credential_health, "refresh_credential",
                        lambda _a: pytest.fail("恢复保存不应重新发起续期"))
    assert serve._auto_credential_refresh_once()["checked"] == 0
    assert serve.Store(state_path).snapshot()[0].credential_meta["refresh_token"] == "RT1"


def test_启动流程挂了自动续期线程():
    import serve

    source = Path(serve.__file__).read_text(encoding="utf-8")
    assert "_start_auto_credential_refresh()" in source
    # build_server 里要真的启动它，而不是只定义。
    build_body = source.split("def build_server(", 1)[1].split("def main(", 1)[0]
    assert "_start_auto_credential_refresh()" in build_body
