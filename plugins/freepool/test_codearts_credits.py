"""CodeArts 积分查询与三跳领取回归测试。

## 锁住什么

用户报障原话：「codearts的一键领取没有做好」。

`codearts_credits` 里每一步都有对应的真实失败模式：

1. **`claim` 之后必须 `confirm`**：少了这一步额度不到账，
   但 HTTP 全是 200，看起来"领成功了"。
2. **`campaignId` 是数字**：强转字符串会让服务端回
   `FIELD_VALIDATION_FAILED`，看不出是类型问题。
3. **Token 计费账号不在活动范围**：提前判 `is_credit_package`，
   别让它去撞一个看不懂的上游错误。
4. **`metrics[].name` 要白名单过滤**：把 Token 指标当积分算会得出荒谬数字。

不发真实网络：签名与 HTTP 用替身，只测解析与流程编排。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codearts_credits as cc  # noqa: E402
import pool  # noqa: E402


def _account(**meta):
    base = {
        "id": "codearts-x", "channel": "codearts", "name": "号A",
        "base_url": "", "api_key": "", "models": [], "discovered": [],
        "credential_kind": "aksk",
        "credential_meta": {
            "access_key_id": "AK", "secret_access_key": "SK",
            "security_token": "ST", **meta,
        },
    }
    return pool.from_dict([base])[0]


def _no_credential_account():
    base = {
        "id": "codearts-y", "channel": "codearts", "name": "号B",
        "base_url": "", "api_key": "", "models": [], "discovered": [],
        "credential_kind": "aksk", "credential_meta": {},
    }
    return pool.from_dict([base])[0]


# ── 积分解析 ──────────────────────────────────────────────────────────────

def test_积分取总包余额():
    metrics = [
        {"name": "usageTotalPackageCredit", "package_credit_amount": 1000,
         "package_credit_used": 800, "package_credit_remain": 200},
        {"name": "usageBonusPackageCredit", "package_credit_amount": 500,
         "package_credit_used": 0, "package_credit_remain": 500},
    ]
    parsed = cc.parse_credit_metrics(metrics)
    assert parsed["total"] == 200          # 以"总积分包"的剩余为准
    assert len(parsed["packages"]) == 2


def test_没有总包时各包相加():
    metrics = [
        {"name": "usageBasicPackageCredit", "package_credit_amount": 100,
         "package_credit_remain": 30},
        {"name": "usageOnDemandPackageCredit", "package_credit_amount": 50,
         "package_credit_remain": 20},
    ]
    assert cc.parse_credit_metrics(metrics)["total"] == 50


def test_Token指标被忽略():
    """🔴 不认识的名字一律忽略：混进来会被算成一个荒谬的数字。"""
    metrics = [
        {"name": "usageTokenInput", "package_credit_remain": 999999},
        {"name": "usageTotalPackageCredit", "package_credit_remain": 7},
    ]
    assert cc.parse_credit_metrics(metrics)["total"] == 7


def test_一个可识别指标都没有时返回None():
    """「查不到」和「0 积分」是两件事。"""
    assert cc.parse_credit_metrics([{"name": "usageTokenInput"}]) is None
    assert cc.parse_credit_metrics([]) is None
    assert cc.parse_credit_metrics("nope") is None


def test_数字写成字符串也能读():
    metrics = [{"name": "usageTotalPackageCredit",
                "package_credit_remain": "123.5"}]
    assert cc.parse_credit_metrics(metrics)["total"] == 123.5


def test_总量与余额都为0的包不列入():
    metrics = [
        {"name": "usageTotalPackageCredit", "package_credit_remain": 0},
        {"name": "usageBonusPackageCredit",
         "package_credit_amount": 0, "package_credit_remain": 0},
    ]
    assert cc.parse_credit_metrics(metrics)["packages"] == []


# ── 活动解析 ──────────────────────────────────────────────────────────────

def test_campaignId保持数字类型():
    """🔴 实测 campaignId 是数字 1；强转字符串会让 body 类型错。"""
    rows = cc.parse_activities([
        {"campaignId": 1, "type": "USER_LOGIN", "claimable": True,
         "status": "CLAIMABLE", "benefitAmount": 1000},
    ])
    assert rows[0]["campaign_id"] == 1
    assert isinstance(rows[0]["campaign_id"], int)


def test_可领积分读benefitAmount():
    assert cc.parse_activities([{"campaignId": 1, "benefitAmount": 1000}])[0]["amount"] == 1000


def test_可领积分兜底读别的字段名():
    assert cc.parse_activities([{"campaignId": 1, "amount": 50}])[0]["amount"] == 50
    assert cc.parse_activities([{"campaignId": 1, "creditAmount": 30}])[0]["amount"] == 30


def test_claimable字符串true也认():
    rows = cc.parse_activities([{"campaignId": 1, "claimable": "true"}])
    assert rows[0]["claimable"] is True
    rows = cc.parse_activities([{"campaignId": 1, "claimable": "false"}])
    assert rows[0]["claimable"] is False


def test_缺campaignId的活动被丢弃():
    assert cc.parse_activities([{"type": "USER_LOGIN"}]) == []
    assert cc.parse_activities([{"campaignId": ""}]) == []
    assert cc.parse_activities("nope") == []


# ── 三跳流程（用替身拦请求） ──────────────────────────────────────────────

class _Calls:
    """记录 `_signed_request` 被调用时的 (method, url, body)。"""

    def __init__(self):
        self.calls: list[tuple[str, str, bytes]] = []


def _stub(monkeypatch, responses: dict[str, dict]):
    """按 URL 末段路由假响应，并把调用记下来。"""
    calls = _Calls()

    def fake_request(method, url, account, body=b"", extra=None):
        calls.calls.append((method, url, body))
        for marker, payload in responses.items():
            if marker in url:
                return payload
        return {"ok": False, "message": f"未预期的请求：{method} {url}"}

    monkeypatch.setattr(cc, "_signed_request", fake_request)
    return calls


def _credit_package():
    return {"ok": True, "data": {"package": {"is_credit_package": True},
                                 "metrics": []}}


def test_领取必须走claim加confirm(monkeypatch):
    """🔴 少了 confirm 额度不到账，而 HTTP 全是 200。"""
    responses = {
        "statistics/plugin": _credit_package(),
        "ops/delivery": {"ok": True, "data": {"items": [
            {"campaignId": 1, "type": "USER_LOGIN", "claimable": True,
             "status": "CLAIMABLE", "benefitAmount": 1000},
        ]}},
        "ops/claim": {"ok": True, "data": {"id": "benefit-1", "benefitAmount": 1000}},
        "ops/confirm": {"ok": True, "data": {}},
    }
    calls = _stub(monkeypatch, responses)
    outcome = cc.claim_quota(_account())

    assert outcome["ok"] is True
    assert outcome["kind"] == "claimed"
    assert outcome["credit"] == 1000

    urls = [url for _method, url, _body in calls.calls]
    assert any("ops/claim" in url for url in urls)
    assert any("ops/confirm" in url for url in urls), "claim 之后没有 confirm"


def test_claim的body里campaignId是数字(monkeypatch):
    """类型错了服务端只回 FIELD_VALIDATION_FAILED，看不出是类型问题。"""
    responses = {
        "statistics/plugin": _credit_package(),
        "ops/delivery": {"ok": True, "data": {"items": [
            {"campaignId": 1, "type": "USER_LOGIN", "claimable": True,
             "status": "CLAIMABLE"},
        ]}},
        "ops/claim": {"ok": True, "data": {"id": "b1"}},
        "ops/confirm": {"ok": True, "data": {}},
    }
    calls = _stub(monkeypatch, responses)
    cc.claim_quota(_account())

    claim_body = next(body for _m, url, body in calls.calls if "ops/claim" in url)
    sent = json.loads(claim_body.decode("utf-8"))
    assert sent["campaignId"] == 1
    assert isinstance(sent["campaignId"], int)
    assert sent["channel"] == "IDE"


def test_没有benefitId时不发confirm(monkeypatch):
    """xdpool 的判据：`benefitId` 非空才 confirm。"""
    responses = {
        "statistics/plugin": _credit_package(),
        "ops/delivery": {"ok": True, "data": {"items": [
            {"campaignId": 1, "type": "USER_LOGIN", "claimable": True,
             "status": "CLAIMABLE"},
        ]}},
        "ops/claim": {"ok": True, "data": {}},
    }
    calls = _stub(monkeypatch, responses)
    outcome = cc.claim_quota(_account())

    assert outcome["kind"] == "claimed"
    urls = [url for _m, url, _b in calls.calls]
    assert not any("ops/confirm" in url for url in urls)


def test_confirm失败要如实说额度可能没到账(monkeypatch):
    """已经 claim 成功但 confirm 失败 —— 不能说"领取成功"。"""
    responses = {
        "statistics/plugin": _credit_package(),
        "ops/delivery": {"ok": True, "data": {"items": [
            {"campaignId": 1, "type": "USER_LOGIN", "claimable": True,
             "status": "CLAIMABLE"},
        ]}},
        "ops/claim": {"ok": True, "data": {"id": "b1"}},
        "ops/confirm": {"ok": False, "message": "HTTP 500：boom"},
    }
    _stub(monkeypatch, responses)
    outcome = cc.claim_quota(_account())

    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"
    assert "未到账" in outcome["message"]


def test_Token计费账号提前拦下(monkeypatch):
    """不在积分活动范围的账号不该去打领取。"""
    responses = {
        "statistics/plugin": {"ok": True, "data": {
            "package": {"is_credit_package": False, "is_token_package": True},
        }},
    }
    calls = _stub(monkeypatch, responses)
    outcome = cc.claim_quota(_account())

    assert outcome["kind"] == "inactive"
    assert "Token" in outcome["message"]
    # 只查了一次账户信息，没有继续去打活动/领取。
    assert len(calls.calls) == 1


def test_找不到每日登录活动时说清(monkeypatch):
    responses = {
        "statistics/plugin": _credit_package(),
        "ops/delivery": {"ok": True, "data": {"items": [
            {"campaignId": 2, "type": "OTHER_THING", "claimable": True},
        ]}},
    }
    _stub(monkeypatch, responses)
    outcome = cc.claim_quota(_account())
    assert outcome["kind"] == "inactive"
    assert "每日登录" in outcome["message"]


def test_已领过是正常状态不是错误(monkeypatch):
    responses = {
        "statistics/plugin": _credit_package(),
        "ops/delivery": {"ok": True, "data": {"items": [
            {"campaignId": 1, "type": "USER_LOGIN", "claimable": False,
             "status": "CLAIMED"},
        ]}},
    }
    _stub(monkeypatch, responses)
    outcome = cc.claim_quota(_account())
    assert outcome["ok"] is True
    assert outcome["kind"] == "already"


def test_不可领且非已领状态说清status(monkeypatch):
    responses = {
        "statistics/plugin": _credit_package(),
        "ops/delivery": {"ok": True, "data": {"items": [
            {"campaignId": 1, "type": "USER_LOGIN", "claimable": False,
             "status": "EXPIRED"},
        ]}},
    }
    _stub(monkeypatch, responses)
    outcome = cc.claim_quota(_account())
    assert outcome["ok"] is False
    assert "EXPIRED" in outcome["message"]


# ── 缺凭据 ────────────────────────────────────────────────────────────────

def test_缺AKSK时是材料问题不是渠道不支持():
    outcome = cc.claim_quota(_no_credential_account())
    assert outcome["ok"] is False
    assert "AK/SK" in outcome["message"]


def test_查额度缺AKSK也给可读原因():
    outcome = cc.query_quota(_no_credential_account())
    assert outcome["ok"] is False
    assert "AK/SK" in outcome["detail"]
