"""领取失败后额度标签不再保留旧的「今日已签」（2026-12-18 用户报障）。

## 现象

> 明明弹窗说了一键领取 trae 有 5 个失败了还显示全部领取了

`poolActionReceipt` 已正确报「领取 X · 跳过 0 · 失败 5」，但 `_claim_quota`
只在 `claimed` 成功时回读额度；失败账号继续保留上一次的 `quota_label`
（`… · 今日已签`），刷新面板后整列仍显示已签，看起来像全部领到了。

## 规则

- 每次领取尝试（成功/失败/跳过）都回读一次额度（仅支持查询的渠道）；
- 回读成功：用上游真实标签覆盖（失败的回执若上游仍说已签，那是真实状态）；
- 回读失败：领取未成功（非 claimed/already）时清掉旧 `quota_label`，
  让面板显示 `quota_error` 原因，而不是继续挂着「今日已签」。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool
import quota
import serve


def _account(channel: str = "trae"):
    return pool.from_dict([{
        "id": "trae-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "TOK", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK", "uid": "U1", "refresh_token": "RT"},
    }])[0]


class _FakeHandler(serve.Handler):
    def __init__(self, body):
        self._test_body = body
        self.payload = None

    def _body(self):
        return self._test_body

    def _json(self, payload, status=200):
        self.payload = payload
        self.status = status


class _FakeStore:
    def __init__(self, accounts):
        self.accounts = accounts
        self.saved = 0

    def snapshot(self):
        return list(self.accounts)

    def save(self):
        self.saved += 1


def _wire(monkeypatch, accounts, *, claim, query):
    monkeypatch.setattr(serve, "_is_loopback", lambda _h: True)
    store = _FakeStore(accounts)
    monkeypatch.setattr(serve, "STORE", store, raising=False)
    monkeypatch.setattr(quota, "claim_quota", lambda a: claim(a))
    monkeypatch.setattr(quota, "query_quota", lambda a: query(a))
    return store


def test_批量领取失败回读成功用真实标签覆盖旧今日已签(monkeypatch):
    account = _account()
    account.quota_label = "849.98 积分 · 签到奖励 · 今日已签"
    _wire(
        monkeypatch, [account],
        claim=lambda a: {"ok": False, "kind": "failed", "message": "HTTP 401"},
        query=lambda a: {"ok": True, "label": "849.98 积分 · 签到奖励 · 今日可签"},
    )

    handler = _FakeHandler({"channel": "trae"})
    handler._claim_quota()

    assert handler.payload["failed"] == 1
    assert handler.payload["claimed"] == 0
    assert handler.payload["ok"] is False
    assert account.quota_label.endswith("今日可签")
    assert "今日已签" not in account.quota_label
    assert account.quota_error == ""


def test_批量领取失败且回读失败时清掉旧的今日已签(monkeypatch):
    account = _account()
    account.quota_label = "849.98 积分 · 签到奖励 · 今日已签"
    _wire(
        monkeypatch, [account],
        claim=lambda a: {"ok": False, "kind": "failed", "message": "HTTP 401"},
        query=lambda a: {"ok": False, "detail": "HTTP 401"},
    )

    handler = _FakeHandler({"channel": "trae"})
    handler._claim_quota()

    assert account.quota_label == "", "失败后不能继续显示旧的今日已签"
    assert account.quota_error == "HTTP 401"


def test_批量领取混合成功失败各自回读(monkeypatch):
    ok_account = _account()
    ok_account.id = "trae-ok"
    ok_account.quota_label = "100 积分 · 今日可签"
    bad_account = _account()
    bad_account.id = "trae-bad"
    bad_account.quota_label = "850 积分 · 今日已签"

    def claim(a):
        if a.id == "trae-ok":
            return {"ok": True, "kind": "claimed", "credit": 100, "message": "已领取 100 积分"}
        return {"ok": False, "kind": "failed", "message": "HTTP 401"}

    def query(a):
        if a.id == "trae-ok":
            return {"ok": True, "label": "100 积分 · 今日已签"}
        return {"ok": False, "detail": "HTTP 401"}

    _wire(monkeypatch, [ok_account, bad_account], claim=claim, query=query)
    handler = _FakeHandler({"channel": "trae"})
    handler._claim_quota()

    assert handler.payload["claimed"] == 1
    assert handler.payload["failed"] == 1
    assert handler.payload["skipped"] == 0
    assert ok_account.quota_label.endswith("今日已签")
    assert bad_account.quota_label == ""
    assert bad_account.quota_error == "HTTP 401"


def test_单号领取失败也回读清旧标签(monkeypatch):
    account = _account()
    account.quota_label = "850 积分 · 今日已签"
    _wire(
        monkeypatch, [account],
        claim=lambda a: {"ok": False, "kind": "failed", "message": "HTTP 401"},
        query=lambda a: {"ok": False, "detail": "HTTP 401"},
    )
    handler = _FakeHandler({"account_id": "trae-x"})
    handler._claim_one_account()

    assert handler.payload["ok"] is False
    assert account.quota_label == ""
    assert account.quota_error == "HTTP 401"
    assert serve.STORE.saved == 1


def test_已领跳过仍保留回读的已签标签(monkeypatch):
    account = _account()
    account.quota_label = "850 积分 · 今日已签"
    _wire(
        monkeypatch, [account],
        claim=lambda a: {"ok": True, "kind": "already", "message": "今日已签到"},
        query=lambda a: {"ok": True, "label": "850 积分 · 今日已签"},
    )
    handler = _FakeHandler({"channel": "trae"})
    handler._claim_quota()

    assert handler.payload["skipped"] == 1
    assert handler.payload["failed"] == 0
    assert account.quota_label.endswith("今日已签")
