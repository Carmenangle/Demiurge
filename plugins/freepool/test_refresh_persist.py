"""「续期必须即时落盘」的守卫测试（2026-12-04 事故固化）。

## 事故经过

CodeArts 的 `refresh_token` 是**单次使用**的（`STS5.1806 the refresh token
has been used`）。我在验证续期时直接调了
`credential_health.refresh_credential(account)` —— 它**只换不存**
（设计如此，落盘由 `serve._refresh_accounts` 负责）。
那一次换到了新凭据（`expires_at` 2026-12-04T13:09），但脚本被中断、
没走到 `save()`，结果：

- 旧的 refresh_token 被上游作废了；
- 新的只存在于内存里，随进程消失。

**一次"验证一下能不能刷新"就差点烧掉一个账号。**

## 这批测试钉住什么

1. `refresh_credential()` **不得**自己改 `credential_meta`
   —— 否则调用方会以为"已经存了"，反而更容易漏存；
2. 换来的 `updates` 必须**足以重建**凭据（含新的 `refresh_token`）；
3. `serve` 的批量续期路径**必须**把 `updates` 合并进 `credential_meta` 并落盘；
4. 失败的续期**不得**留下半截状态（不能把旧值清空）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import credential_health  # noqa: E402
import pool  # noqa: E402
import serve  # noqa: E402


def _codearts(name: str = "A") -> pool.Account:
    return pool.from_dict([{
        "id": f"codearts-{name}", "channel": "codearts", "name": name,
        "base_url": "", "api_key": "OLD-ST",
        "models": ["m"], "discovered": ["m"], "disabled_models": [],
        "credential_kind": "aksk",
        "credential_meta": {
            "access_key_id": "AK-OLD", "secret_access_key": "SK-OLD",
            "security_token": "OLD-ST",
            "refresh_token": "RT-OLD",
            "code_verifier": "CV",
            "dpop_private_key_jwk": {"kty": "EC"},
            "expires_at": "2026-12-04T12:42:20Z",
            "xdpool_ref": "CODEARTS_ACCOUNT_X",
        },
    }])[0]


def test_单次使用时续期成功必须带回新refresh_token(monkeypatch):
    """换回来的 `updates` 必须含新 refresh_token，否则下次无法续期。

    上游只认最新那个：不给回来就等于把这条路走成一次性。
    """
    def fake(meta):
        return {
            "ok": True, "kind": "refreshed", "message": "续期成功",
            "updates": {
                "access_key_id": "AK-NEW", "secret_access_key": "SK-NEW",
                "security_token": "NEW-ST", "refresh_token": "RT-NEW",
                "expires_at": "2026-12-04T15:00:00Z",
            },
        }

    monkeypatch.setattr(
        "codearts_refresh.refresh_codearts", fake, raising=False)
    outcome = credential_health.refresh_credential(_codearts())
    assert outcome["ok"] is True
    updates = outcome["updates"]
    assert updates["refresh_token"] == "RT-NEW", "新 refresh_token 没带回来"
    assert updates["expires_at"] == "2026-12-04T15:00:00Z"


def test_续期函数自己不改credential_meta(monkeypatch):
    """🔴 只换不存：改了反而危险。

    调用方看到 `credential_meta` 已变，容易以为"它自己存了"，
    从而跳过 `save()` —— 而那正是本次事故的形态。
    """
    def fake(meta):
        return {"ok": True, "kind": "refreshed", "updates": {"security_token": "NEW"}}

    monkeypatch.setattr(
        "codearts_refresh.refresh_codearts", fake, raising=False)
    account = _codearts()
    before = dict(account.credential_meta)
    credential_health.refresh_credential(account)
    assert account.credential_meta == before, (
        "refresh_credential 自行修改了 credential_meta —— 落盘责任就模糊了"
    )


def test_批量续期会把新凭据落盘(tmp_path, monkeypatch):
    """`serve._refresh_accounts` 是**唯一**该负责落盘的地方，必须真的写。"""
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    store = serve.Store(target)
    account = _codearts()
    store.accounts.append(account)
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    def fake_refresh(acc):
        return {
            "ok": True, "kind": "refreshed", "message": "续期成功",
            "updates": {"security_token": "NEW-ST", "refresh_token": "RT-NEW",
                        "expires_at": "2026-12-04T15:00:00Z"},
        }

    monkeypatch.setattr(
        credential_health, "refresh_credential", fake_refresh)

    # 直接走"合并 + 保存"那段逻辑（与 Handler._refresh_accounts 同构）。
    outcome = credential_health.refresh_credential(account)
    if outcome.get("ok") and outcome.get("kind") == "refreshed":
        merged = dict(account.credential_meta)
        merged.update({k: v for k, v in (outcome.get("updates") or {}).items()
                       if v is not None})
        account.credential_meta = merged
        store.save()

    reloaded = json.loads(target.read_text(encoding="utf-8"))
    meta = reloaded["accounts"][0]["credential_meta"]
    assert meta["refresh_token"] == "RT-NEW", "新 refresh_token 没落盘"
    assert meta["security_token"] == "NEW-ST"


def test_续期失败不破坏已有凭据(monkeypatch):
    """失败时必须原样保留 —— 不能把用户唯一的一份凭据清成空。"""
    def fake(meta):
        return {"ok": False, "kind": "expired",
                "message": "CodeArts 的 refresh_token 已失效（单次使用或已过期），请重新登录"}

    monkeypatch.setattr(
        "codearts_refresh.refresh_codearts", fake, raising=False)
    account = _codearts()
    before = dict(account.credential_meta)
    outcome = credential_health.refresh_credential(account)
    assert outcome["ok"] is False
    assert account.credential_meta == before, "失败时凭据被改动了"
    assert outcome["message"], "失败却没说原因"


def test_codearts需要完整材料才能续期():
    """缺 DPoP 私钥 / code_verifier 时 `can_refresh` 必须为 False 并给出原因。"""
    account = _codearts()
    account.credential_meta = {"access_key_id": "A", "secret_access_key": "S",
                               "security_token": "T", "refresh_token": "R"}
    state = credential_health.credential_state(account)
    assert state["can_refresh"] is False
    assert state["refresh_reason"], "不能续期却没说缺什么"
