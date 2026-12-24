"""选号先跳过已过期/已拒绝凭据的账号（2026-12-18 用户报障）。

## 现象

> 出现了访问令牌被拒绝的现象，之前不是说了自动更新保证凭证可用

手机号池里 4 个 TRAE 号为 `refresh_rejected`（401 续期被拒，旧 access token 也失效），
但 `pool.candidates()` 只按 `(priority, last_used)` 排序，`auth_failures` 的 15 分钟冷却
一过就又会把死号排到有效号前面——聊天/探测直接撞出「访问令牌被拒绝」。

## 规则

- 本地已过期、`refresh_rejected` 或 `auth_failures > 0` 的账号标为**不健康**，
  排序时排在所有健康账号之后（哪怕优先级数字更小）；
- 没有健康账号时仍保留这些号作为兜底（不静默变成"没有账号"）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway
import pool


def _account(name: str, *, priority: int = 100, **meta):
    return pool.from_dict([{
        "id": name, "channel": "trae", "name": name,
        "base_url": "", "api_key": "TOK", "models": ["m"],
        "discovered": [], "credential_kind": "bearer",
        "priority": priority,
        "credential_meta": {"access_token": "TOK", **meta},
    }])[0]


def test_本地已过期的号排在健康号之后():
    dead = _account("dead", priority=0, expires_at=str(int((time.time() - 60) * 1000)))
    healthy = _account("healthy", priority=100,
                       expires_at=str(int((time.time() + 3600) * 1000)))
    ordered = pool.candidates([dead, healthy], "m")
    assert [a.name for a in ordered] == ["healthy", "dead"]


def test_续期被拒的号排在健康号之后():
    dead = _account("dead", priority=0, refresh_rejected=True)
    healthy = _account("healthy", priority=100)
    ordered = pool.candidates([dead, healthy], "m")
    assert [a.name for a in ordered] == ["healthy", "dead"]


def test_鉴权失败过或数为零的违规号也靠后():
    dead = _account("dead", priority=0)
    dead.auth_failures = 1
    dead.cooldown_until = 0.0  # 15 分钟冷却已过，旧逻辑会重新优先选它
    healthy = _account("healthy", priority=100)
    ordered = pool.candidates([dead, healthy], "m")
    assert [a.name for a in ordered] == ["healthy", "dead"]


def test_没有健康号时死号仍作为兜底():
    dead = _account("dead", priority=0, refresh_rejected=True)
    assert [a.name for a in pool.candidates([dead], "m")] == ["dead"]


def test_网关对话不会先撞被拒号():
    dead = _account("dead", priority=100, refresh_rejected=True)
    healthy = _account("healthy", priority=100)
    dead.last_used = 0.0
    healthy.last_used = 50.0
    calls = []

    class _Resp:
        raw = object()

        def iter_lines(self, decode_unicode=False, **_kwargs):
            yield b"event: output"
            yield b'data: {"response":"ok"}'

        def close(self):
            pass

    def send(**kw):
        calls.append(kw["account"].id)
        return _Resp()

    gateway.chat([dead, healthy], {"model": "m"}, senders={"trae": send})
    assert calls == ["healthy"]
