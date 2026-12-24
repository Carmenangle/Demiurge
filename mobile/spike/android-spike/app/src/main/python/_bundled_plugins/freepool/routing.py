"""FreePool 的网关策略和进程内轮询、会话粘性状态。"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from pool import Account, COOLDOWN_SERVER


@dataclass(frozen=True)
class RoutingPolicy:
    strategy: str = "round_robin"
    sticky: bool = False
    session_ttl: int = 3600
    retries: int = 0
    max_credentials: int = 3
    max_retry_wait: int = 15
    transient_cooldown: int = COOLDOWN_SERVER
    weights: dict[str, int] = field(default_factory=dict)

    @classmethod
    def parse(cls, data: dict[str, Any]) -> RoutingPolicy:
        defaults = cls()

        def integer(key: str, low: int, high: int) -> int:
            value = data.get(key, getattr(defaults, key))
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} 必须为 {low} 到 {high} 之间的整数")
            return value

        strategy = data.get("strategy", defaults.strategy)
        if strategy not in ("round_robin", "weighted_round_robin", "fill_first"):
            raise ValueError("未知的网关轮询策略")
        sticky = data.get("sticky", defaults.sticky)
        if not isinstance(sticky, bool):
            raise ValueError("会话粘性须为开或关")
        weights = data.get("weights", defaults.weights)
        if not isinstance(weights, dict) or any(type(value) is not int or not 1 <= value <= 100
                                                for value in weights.values()):
            raise ValueError("账号权重必须为 1 到 100 之间的整数")
        return cls(strategy=strategy, sticky=sticky, weights=dict(weights),
                   session_ttl=integer("session_ttl", 60, 86400),
                   retries=integer("retries", 0, 5), max_credentials=integer("max_credentials", 0, 100),
                   max_retry_wait=integer("max_retry_wait", 0, 60),
                   transient_cooldown=integer("transient_cooldown", -1, 3600))


class Scheduler:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._credits: OrderedDict[tuple[str, tuple[str, ...]], dict[str, int]] = OrderedDict()
        self._sessions: OrderedDict[tuple[str, str], tuple[str, float]] = OrderedDict()

    def choose(self, accounts: list[Account], policy: RoutingPolicy, route: str, session: str) -> Account:
        """调用方已按层级过滤。发请求前分配一次，慢请求并发时也能轮换。"""
        with self._lock:
            if policy.sticky and session:
                session_key = route, session
                ref, expires = self._sessions.get(session_key, ("", 0.0))
                if expires > time.monotonic():
                    account = next((account for account in accounts if account.id == ref), None)
                    if account is not None:
                        return account
                self._sessions.pop(session_key, None)
            if policy.strategy == "fill_first":
                return min(accounts, key=lambda account: account.id)
            route_key = route, tuple(sorted(account.id for account in accounts))
            credits = self._credits.setdefault(route_key, dict.fromkeys((account.id for account in accounts), 0))
            self._credits.move_to_end(route_key)
            if len(self._credits) > 512:
                self._credits.popitem(last=False)
            total = 0
            for account in accounts:
                weight = policy.weights.get(account.id, 1) if policy.strategy == "weighted_round_robin" else 1
                credits[account.id] += weight
                total += weight
            ref = max(credits, key=credits.__getitem__)
            credits[ref] -= total
            return next(account for account in accounts if account.id == ref)

    def remember(self, account: Account, policy: RoutingPolicy, route: str, session: str) -> None:
        if not policy.sticky or not session:
            return
        with self._lock:
            key = route, session
            self._sessions[key] = account.id, time.monotonic() + policy.session_ttl
            self._sessions.move_to_end(key)
            if len(self._sessions) > 4096:
                self._sessions.popitem(last=False)
