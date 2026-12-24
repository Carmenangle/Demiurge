"""凭据到期前的自动续期（2026-12-17 用户要求）。

## 用户原话

> 关于凭证的刷新如果用户未能及时刷新就会过期，且后续刷新凭证均会被拒绝，
> 所以说需要自动刷新凭证保证不过期，定时间在12小时内就会刷新，
> 且我发现有的刷新凭证，刷新一次后只刷新到1天，再刷新后才到13天，
> 后续刷新也是13天，也就是说可能需要多次自动刷新凭证保证时长到上限即可

## 规则

1. **触发窗口**：本地 `expires_at` 剩余 ≤ **12 小时**（含已过期、被拒）才自动续期；
   12 小时以外不碰上游（避免无意义刷新与 token 轮换）。
2. **只续可续的**：以 `credential_health.credential_state()["can_refresh"]` 为准；
   缺 refresh_token / 已标 `refresh_rejected` 的号不处理（再撞只会得到同样的 401）。
3. **一次不够就到上限**：实测 TRAE 刷新一次只延到 1 天，再刷一次才到 13 天，
   之后再刷仍是 13 天。因此每次成功后续看新的剩余时间，未到渠道上限就继续，
   直到到上限（`CHANNEL_FULL_LIFETIME_SECONDS`，允许 1 小时误差）、
   不再变长或到达单轮最大次数（`MAX_REFRESH_ATTEMPTS`）。
4. **DSH 托管号只同步**（2026-12-16 单属主约定）：`refresh_credential` 返回
   `synced` 时不循环、不调用 `ExchangeToken`，只把 DSH 最新凭据搬进本地。
5. **失败不能刷屏**：非过期态的账号成功续期后 60 分钟内不再自动续（
   `AUTO_REFRESH_COOLDOWN_SECONDS`），避免 2 小时寿命的短令牌每 10 分钟刷一次。

上游请求由凭据适配器负责。宿主协调账号占用，并在每次轮换后提交凭据。
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

#: 剩余有效期 ≤ 12 小时即自动续期。
AUTO_REFRESH_WINDOW_SECONDS = 12 * 3600

#: 单轮到上限最多连续续期次数（实测 1 天→13 天只要 2 次，留 1 次余量）。
MAX_REFRESH_ATTEMPTS = 3

#: 渠道刷新后的「满时长」上限（秒）。只有实测确认会分多次才到上限的渠道才登记。
#: TRAE：2026-12-17 实测第一次只到 1 天，再刷到 13 天，后续保持 13 天。
CHANNEL_FULL_LIFETIME_SECONDS: dict[str, float] = {
    "trae": 13 * 24 * 3600,
}

#: 判定「已到上限」的容差：实测落地 12.97 天（13 天差 43 分钟）不能算没到。
FULL_LIFETIME_TOLERANCE_SECONDS = 3600

#: 同一账号两次自动续期之间的最小间隔（仅对仍处于 ok 状态的短寿命令牌生效）。
AUTO_REFRESH_COOLDOWN_SECONDS = 60 * 60

#: 进程内记录：账号 id → 上次自动尝试时刻。只用于防抖，不落盘（重启后最多多重试一次）。
_LAST_AUTO_ATTEMPT: dict[str, float] = {}


def reset_cooldown() -> None:
    """清空进程内防抖记录（测试用）。"""
    _LAST_AUTO_ATTEMPT.clear()


def _remaining_seconds(account: Any, now: float) -> float:
    """按本地 `expires_at` 算剩余秒数；没有/读不出返回负无穷（视为已过期）。"""
    from credential_health import parse_expiry

    meta = getattr(account, "credential_meta", None) or {}
    expiry = parse_expiry(meta.get("expires_at"))
    if expiry <= 0:
        return float("-inf")
    return expiry - now


def is_due(health: dict[str, Any]) -> bool:
    """按 `credential_health.credential_state()` 的结果判断是否该自动续期。"""
    if not health.get("can_refresh"):
        return False
    state = str(health.get("state") or "")
    if state in ("expired", "rejected"):
        return True
    expires_in = health.get("expires_in")
    if expires_in is None:
        return False
    return float(expires_in) <= AUTO_REFRESH_WINDOW_SECONDS


def refresh_account(
    account: Any,
    *,
    refresh_fn: Callable[[Any], dict[str, Any] | None] | None = None,
    apply_outcome: Callable[[dict[str, Any]], bool | None] | None = None,
    repeat: bool = True,
    now: float | None = None,
) -> dict[str, Any]:
    """对单个账号续期，必要时连续多次直到时长到上限。

    返回 `{ok, attempts, changed, kind, message}`。
    """
    import credential_health

    moment = time.time() if now is None else now
    if refresh_fn is None:
        refresh_fn = credential_health.refresh_credential
    channel = str(getattr(account, "channel", "") or "")
    target = CHANNEL_FULL_LIFETIME_SECONDS.get(channel)
    previous_remaining = _remaining_seconds(account, moment)

    attempts = 0
    ok = False
    kind = ""
    message = ""
    changed = False
    while attempts < MAX_REFRESH_ATTEMPTS:
        attempts += 1
        outcome = refresh_fn(account) or {}
        kind = str(outcome.get("kind") or "")
        message = str(outcome.get("message") or "")
        ok = bool(outcome.get("ok"))
        applied = (apply_outcome(outcome) if apply_outcome is not None
                   else credential_health.apply_refresh_outcome(account, outcome))
        if applied is None:
            ok, kind, message = False, "credentials-changed", "账号凭据已更新或移除，本次续期结果已丢弃"
            break
        changed = changed or applied
        if not ok or kind != "refreshed" or not repeat or target is None:
            break
        remaining = _remaining_seconds(account, moment)
        if remaining >= target - FULL_LIFETIME_TOLERANCE_SECONDS or remaining <= previous_remaining + 60:
            break
        previous_remaining = remaining
    return {
        "ok": ok,
        "attempts": attempts,
        "changed": changed,
        "kind": kind,
        "message": message,
    }


def run_once(
    accounts: list[Any],
    *,
    renew: Callable[[Any, float], dict[str, Any] | None],
    now: float | None = None,
    logger: Any = None,
) -> dict[str, Any]:
    """扫描一轮，具备条件时交给宿主协调续期与落盘。"""
    import credential_health

    moment = time.time() if now is None else now
    checked = renewed = failed = 0
    results: list[dict[str, Any]] = []

    for account in accounts:
        if getattr(account, "blocked", False):
            continue
        health = credential_health.credential_state(account, now=moment)
        if not is_due(health):
            continue
        # 防抖：仍处于有效期内（ok）的账号，距离上次自动续期不足冷却期的跳过；
        # 已过期/被拒的情况必须每次都试（等它恢复）。
        if health.get("state") == "ok":
            last = _LAST_AUTO_ATTEMPT.get(str(account.id), 0.0)
            if moment - last < AUTO_REFRESH_COOLDOWN_SECONDS:
                continue
        try:
            result = renew(account, moment)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 单号异常不能拖垮整轮
            _LAST_AUTO_ATTEMPT[str(account.id)] = moment
            checked += 1
            failed += 1
            if logger is not None:
                logger.warning("自动续期异常（%s）：%s", getattr(account, "name", ""), type(exc).__name__)
            continue
        if result is None:
            continue
        _LAST_AUTO_ATTEMPT[str(account.id)] = moment
        checked += 1
        if result.get("ok"):
            renewed += 1
            if logger is not None:
                logger.info(
                    "自动续期成功（%s / %s，%d 次）：%s",
                    getattr(account, "channel", ""), getattr(account, "name", ""),
                    result.get("attempts", 1), result.get("message", ""),
                )
        elif result.get("kind") not in ("owner-unavailable", "owner-unchanged", "credentials-changed"):
            failed += 1
            if logger is not None:
                logger.warning(
                    "自动续期失败（%s / %s，%d 次）：%s",
                    getattr(account, "channel", ""), getattr(account, "name", ""),
                    result.get("attempts", 1), result.get("message", ""),
                )
        results.append({
            "account": getattr(account, "name", ""),
            "channel": getattr(account, "channel", ""),
            **result,
        })

    return {
        "checked": checked,
        "renewed": renewed,
        "failed": failed,
        "results": results,
    }


__all__ = [
    "AUTO_REFRESH_COOLDOWN_SECONDS",
    "AUTO_REFRESH_WINDOW_SECONDS",
    "CHANNEL_FULL_LIFETIME_SECONDS",
    "FULL_LIFETIME_TOLERANCE_SECONDS",
    "MAX_REFRESH_ATTEMPTS",
    "is_due",
    "refresh_account",
    "reset_cooldown",
    "run_once",
]
