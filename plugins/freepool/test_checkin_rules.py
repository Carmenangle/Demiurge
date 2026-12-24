"""签到回执判定回归（2026-12-17 用户报障）。

## 现象

「账号池就算失败或是被跳过的领取均被视为今日已经签到了」——
领取失败（整句带失败词，但含「已签」子串）被旧逻辑当成 `already`
（`ok=True`、归入跳过），面板显示成今日已签到，当天不再重试。

## 锁住什么

1. 失败报文里带「已签到」子串**不算**已签到（13 条对照措辞里挑代表性的）；
2. 真正整句「已签到 / 今日已领取」仍然算 `already`（正常状态不是错误）；
3. trae / buddy / minimax / qoder 四条分派链都走同一判据；
4. WorkBuddy「签到活动未开启或已过期」仍是 `inactive`，不该被失败词误伤。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import checkin
import checkin_rules
import pool
import quota
import trae_sender


def _account(channel: str = "buddy", **meta):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK", "uid": "U1", **meta},
    }
    return pool.from_dict([base])[0]


# ── 规则本身 ──────────────────────────────────────────────────────────────

def test_带失败词的已签报文不算已签到():
    failures = [
        "今日已签到记录写入失败",
        "今日已签到记录写入失败，请稍后再试",
        "账号已被限制，今日已签到次数异常",
        "当前账号已签出，请重新登录",
        "领取名额已签满",
        "已签到失败",
        "今日已领取异常",
        "already checked in but failed",
        "already claimed error",
    ]
    for message in failures:
        assert checkin_rules.is_already_checkin_message(message) is False, message
        assert checkin_rules.has_checkin_failure_marker(message) is True, message


def test_整句已签到仍算已签到():
    for message in ("已签到", "今日已签到", "今天已签到", "今日已签到。",
                    "今日已领取", "已领取", "已经签到", "already checked in"):
        assert checkin_rules.is_already_checkin_message(message) is True, message


def test_空报文与普通失败不算已签到():
    for message in ("", None, "网络错误：timeout", "HTTP 500", "未知错误"):
        assert checkin_rules.is_already_checkin_message(message) is False, message


# ── TRAE ──────────────────────────────────────────────────────────────────

def test_trae失败报文不再算已签(monkeypatch):
    monkeypatch.setattr(
        trae_sender, "_checkin_post",
        lambda *_a, **_k: (200, {"code": 1005, "message": "今日已签到次数异常"}, ""),
    )
    outcome = trae_sender.claim_checkin(_account("trae"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"


def test_trae整句已签仍是正常状态(monkeypatch):
    monkeypatch.setattr(
        trae_sender, "_checkin_post",
        lambda *_a, **_k: (200, {"code": 1005, "message": "今日已签到"}, ""),
    )
    outcome = trae_sender.claim_checkin(_account("trae"))
    assert outcome["ok"] is True
    assert outcome["kind"] == "already"


# ── 假 Session（各渠道共用） ──────────────────────────────────────────────

class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


class _Session:
    def __init__(self, payload):
        self._payload = payload
        self.trust_env = True

    def post(self, *_a, **_k):
        return _Resp(self._payload)

    def get(self, *_a, **_k):
        return _Resp(self._payload)

    def close(self):
        pass


# ── WorkBuddy / buddy ────────────────────────────────────────────────────

def test_buddy失败报文不再算已签(monkeypatch):
    monkeypatch.setattr(
        quota, "_session",
        lambda: _Session({"code": 10001, "msg": "今日已签到记录写入失败"}),
    )
    outcome = quota._claim_buddy(_account("workbuddy"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"


def test_buddy整句已签仍算正常(monkeypatch):
    monkeypatch.setattr(
        quota, "_session",
        lambda: _Session({"code": 10001, "msg": "今日已签到"}),
    )
    outcome = quota._claim_buddy(_account("workbuddy"))
    assert outcome["ok"] is True
    assert outcome["kind"] == "already"


def test_buddy活动未开启仍是inactive(monkeypatch):
    monkeypatch.setattr(
        quota, "_session",
        lambda: _Session({"code": 10001, "msg": "签到活动未开启或已过期"}),
    )
    outcome = quota._claim_buddy(_account("workbuddy"))
    assert outcome["ok"] is True
    assert outcome["kind"] == "inactive"


# ── MiniMax ──────────────────────────────────────────────────────────────

def test_minimax失败报文不再算已签(monkeypatch):
    monkeypatch.setattr(
        checkin, "_session",
        lambda: _Session({"code": 10001, "msg": "今日已签到记录写入失败"}),
    )
    outcome = checkin.claim_minimax(_account("minimax"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"


def test_minimax整句已签仍算正常(monkeypatch):
    monkeypatch.setattr(
        checkin, "_session",
        lambda: _Session({"code": 10001, "msg": "今日已签到"}),
    )
    outcome = checkin.claim_minimax(_account("minimax"))
    assert outcome["ok"] is True
    assert outcome["kind"] == "already"


# ── Qoder ────────────────────────────────────────────────────────────────

def test_qoder失败报文不再算已签(monkeypatch):
    monkeypatch.setattr(
        checkin, "_session",
        lambda: _Session({"code": 1001, "message": "今日已领取失败"}),
    )
    outcome = checkin._qoder_claim_one("https://openapi.qoder.sh", {}, "cid-1")
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"


def test_qoder整句已领仍算正常(monkeypatch):
    monkeypatch.setattr(
        checkin, "_session",
        lambda: _Session({"code": 1001, "message": "今日已领取"}),
    )
    outcome = checkin._qoder_claim_one("https://openapi.qoder.sh", {}, "cid-1")
    assert outcome["ok"] is True
    assert outcome["kind"] == "already"
