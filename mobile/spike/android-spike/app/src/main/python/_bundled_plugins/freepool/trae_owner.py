"""TRAE 凭据的续期属主：xdpool/DSH 托管的号由 DSH 续期，FreePool 只读同步。

## 背景（2026-12-16 实测）

同一批 TRAE 账号同时存在于 xdpool(DSH) 与 FreePool 时，两边各持一份
`access_token` + `refresh_token`。TRAE 的 `ExchangeToken` 会**轮换 refresh_token
并立即作废旧 access_token**：DSH 一刷新，FreePool 那份就变成「本地 expires_at
还没到、上游已经 401 code 1001」的死令牌；若 FreePool 再点续期，还会用旧
refresh_token 把整条续期链踢断。

## 单一属主规则

- 带 `TRAE_ACCOUNT_*` 的 `xdpool_ref` → **DSH 负责续期**；
  FreePool 只在启动 / 对话前 / 用户点续期时从 `<DSH_HOME>/.credentials.yaml`
  覆盖最新字段。凭据库不可用或找不到匹配账号时仍由 DSH 负责。
- 其它 TRAE 账号（FreePool 自己登录的）→ FreePool 继续自己续期（`trae_sender`）。
"""
from __future__ import annotations

import logging
from typing import Any

import credential_store
import pool

_LOG = logging.getLogger("freepool")

#: 从 DSH 凭据覆盖到本地的字段。空值不覆盖（不把本地已有的 device_id 等抹掉）。
SYNC_FIELDS: tuple[str, ...] = (
    "access_token",
    "refresh_token",
    "uid",
    "machine_id",
    "device_id",
    "expires_at",
    "refresh_expires_at",
)
TRAE_REF_PREFIX = "TRAE_ACCOUNT_"
SYNC_UNAVAILABLE = "此 TRAE 账号由 DSH 续期，当前宿主未读取到对应凭据，等待同步"


def _meta(account: Any) -> dict[str, Any]:
    meta = getattr(account, "credential_meta", None)
    return meta if isinstance(meta, dict) else {}


def _expiry_seconds(value: Any) -> float:
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0
    return number / 1000.0 if number > 1e11 else number


def _dsh_ref_for(account: Any, refs: dict[str, Any]) -> str:
    """该账号在 DSH 凭据库里对应的 TRAE ref；找不到返回空串。"""
    meta = _meta(account)
    ref = str(meta.get("xdpool_ref") or "").strip()
    if ref and isinstance(refs.get(ref), dict):
        return ref
    # 只有明确来自 xdpool 的号才做 uid 重认，避免误匹配本地自己登录的号。
    if not ref.startswith(TRAE_REF_PREFIX):
        return ""
    uid = str(meta.get("uid") or "").strip()
    if not uid:
        return ""
    matches = [
        name for name, payload in refs.items()
        if isinstance(payload, dict)
        and name.startswith(TRAE_REF_PREFIX)
        and str(payload.get("uid") or "").strip() == uid
    ]
    if not matches:
        return ""
    return max(matches, key=lambda name: _expiry_seconds(refs[name].get("expires_at")))


def _latest_meta(ref: str, refs: dict[str, Any]) -> dict[str, Any] | None:
    payload = refs.get(ref)
    if not isinstance(payload, dict):
        return None
    converted = credential_store.to_pool_credential(ref, payload)
    if not converted:
        return None
    meta = converted.get("credential_meta") or {}
    if not str(meta.get("access_token") or "").strip():
        return None
    return meta


def _resolve(account: Any, refs: dict[str, Any] | None) -> tuple[str, dict[str, Any]] | None:
    if not is_dsh_owned(account):
        return None
    pool_refs = credential_store.read_refs() if refs is None else refs
    if not pool_refs:
        return None
    ref = _dsh_ref_for(account, pool_refs)
    if not ref:
        return None
    latest = _latest_meta(ref, pool_refs)
    return (ref, latest) if latest is not None else None


def is_dsh_owned(account: Any) -> bool:
    """导入标记确定属主，读取凭据库与属主判定相互独立。"""
    return (
        getattr(account, "channel", "") == "trae"
        and str(_meta(account).get("xdpool_ref") or "").strip().startswith(TRAE_REF_PREFIX)
    )


def latest_meta(account: Any, refs: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]] | None:
    """`(ref, 最新 credential_meta)`；不是 DSH 托管账号返回 None。"""
    return _resolve(account, refs)


def updates_from_dsh(account: Any, refs: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """相对本地凭据需要合并的字段（空 dict = 已是最新）；非托管返回 None。"""
    got = _resolve(account, refs)
    if got is None:
        return None
    ref, latest = got
    meta = _meta(account)
    updates: dict[str, Any] = {}
    for key in SYNC_FIELDS:
        value = latest.get(key)
        if value in (None, ""):
            continue
        if str(meta.get(key) or "") != str(value):
            updates[key] = value
    if str(meta.get("xdpool_ref") or "") != ref:
        updates["xdpool_ref"] = ref
    return updates


def sync_account(account: Any, refs: dict[str, Any] | None = None) -> bool:
    """把 DSH 当前凭据覆盖进 account（只覆盖非空字段）。有变化返回 True。"""
    updates = updates_from_dsh(account, refs)
    if not updates:
        return False
    meta = dict(_meta(account))
    meta.update(updates)
    meta.pop("refresh_rejected", None)
    account.credential_meta = meta
    token = str(meta.get("access_token") or "")
    if token:
        account.api_key = token
    pool.clear_auth_failure(account)
    return True


def sync_accounts(accounts: list[Any], refs: dict[str, Any] | None = None) -> list[Any]:
    """批量同步；返回真正变了的账号。没有 TRAE 账号时不读 DSH 文件。"""
    trae_accounts = [a for a in accounts if is_dsh_owned(a)]
    if not trae_accounts:
        return []
    pool_refs = credential_store.read_refs() if refs is None else refs
    if not pool_refs:
        return []
    changed: list[Any] = []
    for account in trae_accounts:
        if sync_account(account, pool_refs):
            changed.append(account)
    if changed:
        _LOG.info("从 xdpool 同步了 %d 个 TRAE 账号的最新凭据", len(changed))
    return changed
