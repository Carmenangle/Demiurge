"""TRAE 单属主（2026-12-16）：xdpool 托管的号由 DSH 续期，FreePool 只读同步。

根因实测：DSH 刷新 TRAE 会轮换 refresh_token 并立即作废旧 access_token；
FreePool 本地 `expires_at` 还显示有效，但 token 已被上游 401 code 1001 拒绝；
若 FreePool 再点续期，会用旧 refresh_token 把 DSH 的续期链一起踢死。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import credential_health
import pool
import trae_owner
import trae_sender


def _account(meta: dict, name: str = "号A", channel: str = "trae"):
    return pool.from_dict([{
        "id": "trae-x", "channel": channel, "name": name,
        "base_url": "", "api_key": str(meta.get("access_token") or ""),
        "models": [], "discovered": [],
        "credential_kind": "bearer", "credential_meta": dict(meta),
    }])[0]


def _refs():
    return {
        "TRAE_ACCOUNT_NEW": {
            "access_token": "DSH-AT", "refresh_token": "DSH-RT",
            "uid": "U1", "machine_id": "M32", "device_id": "123456789012345",
            "expires_at": "1798641253483", "refresh_token_expire_at": "",
        },
    }


def test_sync从DSH覆盖令牌与device_id并清失败标记():
    account = _account({
        "access_token": "OLD-AT", "refresh_token": "OLD-RT", "uid": "U1",
        "machine_id": "OLD-M", "xdpool_ref": "TRAE_ACCOUNT_NEW",
        "expires_at": "1798000000000",
    })
    account.auth_failures = 2
    account.blocked = True
    assert trae_owner.sync_account(account, _refs()) is True
    meta = account.credential_meta
    assert meta["access_token"] == "DSH-AT" == account.api_key
    assert meta["refresh_token"] == "DSH-RT"
    assert meta["device_id"] == "123456789012345"
    assert meta["expires_at"] == "1798641253483"
    assert account.auth_failures == 0 and account.blocked is False


def test_同步幂等_无变化时返回False():
    account = _account({
        "access_token": "DSH-AT", "refresh_token": "DSH-RT", "uid": "U1",
        "machine_id": "M32", "device_id": "123456789012345",
        "expires_at": "1798641253483", "xdpool_ref": "TRAE_ACCOUNT_NEW",
    })
    assert trae_owner.sync_account(account, _refs()) is False


def test_旧ref失效时按uid重认并取到期最晚的ref():
    refs = {
        "TRAE_ACCOUNT_A": {"access_token": "A-AT", "uid": "U1", "expires_at": "1798600000000"},
        "TRAE_ACCOUNT_B": {"access_token": "B-AT", "uid": "U1", "expires_at": "1799000000000"},
    }
    account = _account({
        "access_token": "OLD", "uid": "U1", "xdpool_ref": "TRAE_ACCOUNT_GONE",
    })
    assert trae_owner.sync_account(account, refs) is True
    assert account.credential_meta["xdpool_ref"] == "TRAE_ACCOUNT_B"
    assert account.credential_meta["access_token"] == "B-AT"


def test_没有xdpool_ref的本地号不会被uid误匹配():
    account = _account({"access_token": "LOCAL", "uid": "U1"})
    assert trae_owner.is_dsh_owned(account) is False
    assert trae_owner.sync_account(account, _refs()) is False


def test_托管号点续期只同步绝不打ExchangeToken(monkeypatch):
    account = _account({
        "access_token": "OLD", "refresh_token": "OLD-RT", "uid": "U1",
        "xdpool_ref": "TRAE_ACCOUNT_NEW",
    })
    monkeypatch.setattr(trae_owner.credential_store, "read_refs", _refs)

    def boom(*_args, **_kwargs):
        raise AssertionError("托管号不得调用 ExchangeToken")

    monkeypatch.setattr(trae_sender, "refresh_trae", boom)
    outcome = credential_health.refresh_credential(account)
    assert outcome["ok"] is True
    assert outcome["kind"] == "synced"
    assert outcome["updates"]["access_token"] == "DSH-AT"
    assert outcome["updates"]["device_id"] == "123456789012345"


def test_本地号点续期仍走ExchangeToken(monkeypatch):
    account = _account({"access_token": "LOCAL", "refresh_token": "LOCAL-RT", "uid": "U9"})
    monkeypatch.setattr(trae_owner.credential_store, "read_refs", dict)
    called = []
    monkeypatch.setattr(
        trae_sender, "refresh_trae",
        lambda acc: called.append(acc.id) or {"ok": True, "kind": "refreshed", "updates": {}},
    )
    outcome = credential_health.refresh_credential(account)
    assert outcome["ok"] is True and outcome["kind"] == "refreshed"
    assert called == ["trae-x"]


@pytest.mark.parametrize("refs", [{}, {"TRAE_ACCOUNT_NEW": {"uid": "U1", "refresh_token": "RT"}}])
def test_托管凭据缺失时归属不变且不接管续期(monkeypatch, refs):
    account = _account({
        "access_token": "OLD", "refresh_token": "OLD-RT", "uid": "U1",
        "xdpool_ref": "TRAE_ACCOUNT_NEW",
    })
    monkeypatch.setattr(trae_owner.credential_store, "read_refs", lambda: refs)

    def boom(*_args, **_kwargs):
        pytest.fail("托管号不得调用 ExchangeToken")

    monkeypatch.setattr(trae_sender, "refresh_trae", boom)
    assert trae_owner.is_dsh_owned(account)
    assert credential_health._refresh_capability(account) == (False, trae_owner.SYNC_UNAVAILABLE)
    outcome = credential_health.refresh_credential(account)
    assert (outcome["ok"], outcome["kind"]) == (False, "owner-unavailable")
    assert not credential_health.apply_refresh_outcome(account, outcome)
    assert account.credential_meta["refresh_token"] == "OLD-RT"


def test_DSH尚无变化时不报告续期成功或清掉鉴权错误(monkeypatch):
    account = _account({
        "access_token": "DSH-AT", "refresh_token": "DSH-RT", "uid": "U1",
        "machine_id": "M32", "device_id": "123456789012345", "expires_at": "1798641253483",
        "xdpool_ref": "TRAE_ACCOUNT_NEW", "refresh_rejected": True,
    })
    account.auth_failures = 1
    monkeypatch.setattr(trae_owner.credential_store, "read_refs", _refs)
    outcome = credential_health.refresh_credential(account)
    assert (outcome["ok"], outcome["kind"]) == (False, "owner-unchanged")
    assert not credential_health.apply_refresh_outcome(account, outcome)
    assert account.auth_failures == 1 and account.credential_meta["refresh_rejected"]


def test_托管号即使本地标了refresh_rejected仍可同步(monkeypatch):
    account = _account({
        "access_token": "OLD", "uid": "U1", "xdpool_ref": "TRAE_ACCOUNT_NEW",
        "refresh_rejected": True,
    })
    monkeypatch.setattr(trae_owner.credential_store, "read_refs", _refs)
    assert credential_health._refresh_capability(account)[0] is True


def test_无TRAE账号时sync_accounts不读凭据文件(monkeypatch):
    def boom():
        raise AssertionError("不该读 DSH 凭据")

    monkeypatch.setattr(trae_owner.credential_store, "read_refs", boom)
    other = _account({"access_token": "X"}, channel="qoder", name="Q")
    assert trae_owner.sync_accounts([other]) == []
