"""Qoder 活动领取回归测试（2026-12-03 第三次"打错域名"）。

## 背景

用户两条报障：

> 像 Qoder 国内版就还没有将积分显示和积分领取做好

我先前把活动/领取打在 **auth 域**（`qoder.com` / `qoder.cn`），两个版本都回：

    HTTP 401 {"code":"UNAUTHORIZED","message":"missing cookie header"}

读起来像"这是浏览器的接口，脚本不该调"，其实**又是打错了主机** ——
活动与用量一样在 **openapi 域**。改对后：

    列表 200（拿到 campaigns）
    领取端点用假 id 探测 → 400 FIELD_VALIDATION_FAILED（端点存在）

## 本文件锁住四件事

1. **域名是 openapi**，不是 auth；
2. **成功判据是 `status == "CLAIMED"`**，不是 HTTP 200；
3. **可领判据是 `claimStatus == "CLAIMABLE"`**，不是"不等于 CLAIMED"；
4. **`replayed: true` 是"今天已领"**，是正常状态不是错误。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import checkin  # noqa: E402
import pool  # noqa: E402


def _account(channel: str = "qodercn", **meta):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "TOK", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK", **meta},
    }
    return pool.from_dict([base])[0]


class _Resp:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body
        self.text = str(body)

    def json(self):
        return self._body


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.trust_env = True

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"method": "GET", "url": url, "headers": headers or {}})
        return self.responses.pop(0)

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"method": "POST", "url": url, "headers": headers or {},
                           "json": json})
        return self.responses.pop(0)

    def close(self):
        pass


def _patch(monkeypatch, responses):
    session = _Session(responses)
    monkeypatch.setattr(checkin, "_session", lambda: session)
    monkeypatch.setattr(checkin, "_token", lambda _a: "TOK")
    return session


def _patch_quota(monkeypatch, responses):
    """`quota` 有自己的 `_session`，要单独拦（两者是不同模块）。"""
    import quota

    session = _Session(responses)
    monkeypatch.setattr(quota, "_session", lambda: session)
    monkeypatch.setattr(quota, "_token", lambda _a: "TOK")
    return session


def _campaigns(rows):
    return {"shouldShowCampaignPopup": False, "showCampaign": True,
            "claimable": any(r.get("claimStatus") == "CLAIMABLE" for r in rows),
            "campaigns": rows}


# ── 域名 ──────────────────────────────────────────────────────────────────

def test_国际版活动打到openapi域(monkeypatch):
    """🔴 核心回归：用 auth 域 `qoder.com` 会 401 missing cookie header。"""
    session = _patch(monkeypatch, [_Resp(200, _campaigns([]))])
    checkin.claim_qoder(_account("qoder"))

    url = session.calls[0]["url"]
    assert url.startswith("https://openapi.qoder.sh")
    assert "qoder.com/sash" not in url


def test_国内版活动打到openapi域(monkeypatch):
    session = _patch(monkeypatch, [_Resp(200, _campaigns([]))])
    checkin.claim_qoder(_account("qodercn"))

    url = session.calls[0]["url"]
    assert url.startswith("https://openapi.qoder.com.cn")


def test_请求头带桌面app身份(monkeypatch):
    """`Cosy-ClientType: 10` —— 服务端据此进入活动下发分支。"""
    session = _patch(monkeypatch, [_Resp(200, _campaigns([]))])
    checkin.claim_qoder(_account())

    headers = session.calls[0]["headers"]
    assert headers["Cosy-ClientType"] == "10"
    assert headers["User-Agent"] == "Qoder"
    assert headers["Authorization"] == "Bearer TOK"


# ── 领取判据 ──────────────────────────────────────────────────────────────

def test_领取成功要求status为CLAIMED(monkeypatch):
    session = _patch(monkeypatch, [
        _Resp(200, _campaigns([
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
        ])),
        _Resp(200, {"status": "CLAIMED", "replayed": False,
                    "benefit": {"amount": 100}}),
    ])
    outcome = checkin.claim_qoder(_account())

    assert outcome["ok"] is True
    assert outcome["kind"] == "claimed"
    assert outcome["credit"] == 100.0
    assert session.calls[1]["method"] == "POST"
    assert "/c1/claim" in session.calls[1]["url"]


def test_HTTP200但status不是CLAIMED必须报失败(monkeypatch):
    """🔴 最糟的谎报：服务端明确拒绝，却显示"领到了"。"""
    _patch(monkeypatch, [
        _Resp(200, _campaigns([
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
        ])),
        _Resp(200, {"status": "FAILED"}),
    ])
    outcome = checkin.claim_qoder(_account())
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"
    assert "FAILED" in outcome["message"]


def test_replayed表示今天已领(monkeypatch):
    """已领是正常状态，不该显示成红色错误。"""
    _patch(monkeypatch, [
        _Resp(200, _campaigns([
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
        ])),
        _Resp(200, {"replayed": True, "status": "CLAIMED"}),
    ])
    outcome = checkin.claim_qoder(_account())
    assert outcome["ok"] is True
    assert outcome["kind"] == "already"


def test_既没status也没错误码时不谎报成功(monkeypatch):
    """什么都读不出来时按失败报 —— 不猜。"""
    _patch(monkeypatch, [
        _Resp(200, _campaigns([
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
        ])),
        _Resp(200, {}),
    ])
    outcome = checkin.claim_qoder(_account())
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"


# ── 可领筛选 ──────────────────────────────────────────────────────────────

def test_只领CLAIMABLE的活动(monkeypatch):
    """🔴 不能拿"不是 CLAIMED"当可领：那会把未来才开放的活动也塞进循环。"""
    session = _patch(monkeypatch, [
        _Resp(200, _campaigns([
            # 可领
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
            # 未来才开放：不是 CLAIMED，但也不该领
            {"campaignId": "c2", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "NOT_STARTED"},
            # 活动类型不对
            {"campaignId": "c3", "actionType": "VIEW_DETAILS",
             "claimStatus": "CLAIMABLE"},
        ])),
        _Resp(200, {"status": "CLAIMED"}),
    ])
    checkin.claim_qoder(_account())

    posts = [call for call in session.calls if call["method"] == "POST"]
    assert len(posts) == 1
    assert "/c1/claim" in posts[0]["url"]


def test_已领活动不发请求(monkeypatch):
    session = _patch(monkeypatch, [
        _Resp(200, _campaigns([
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMED"},
        ])),
    ])
    outcome = checkin.claim_qoder(_account())

    assert outcome["kind"] == "already"
    assert len([c for c in session.calls if c["method"] == "POST"]) == 0


def test_没有活动时说不inactive(monkeypatch):
    _patch(monkeypatch, [_Resp(200, _campaigns([]))])
    outcome = checkin.claim_qoder(_account())
    assert outcome["kind"] == "inactive"
    assert outcome["ok"] is True


def test_列表401时说清是401(monkeypatch):
    _patch(monkeypatch, [_Resp(401, {"code": "UNAUTHORIZED"})])
    outcome = checkin.claim_qoder(_account())
    assert outcome["ok"] is False
    assert "401" in outcome["message"]


def test_多个活动逐个领取并累加(monkeypatch):
    _patch(monkeypatch, [
        _Resp(200, _campaigns([
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
            {"campaignId": "c2", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
        ])),
        _Resp(200, {"status": "CLAIMED", "benefit": {"amount": 100}}),
        _Resp(200, {"status": "CLAIMED", "benefit": {"amount": 50}}),
    ])
    outcome = checkin.claim_qoder(_account())
    assert outcome["kind"] == "claimed"
    assert outcome["credit"] == 150.0


def test_金额是字符串也能读(monkeypatch):
    _patch(monkeypatch, [
        _Resp(200, _campaigns([
            {"campaignId": "c1", "actionType": "CLAIM_BENEFIT",
             "claimStatus": "CLAIMABLE"},
        ])),
        _Resp(200, {"status": "CLAIMED", "benefit": {"amount": "300"}}),
    ])
    assert checkin.claim_qoder(_account())["credit"] == 300.0


def test_额度查询与领取共用同一套域名定义(monkeypatch):
    """两处各写一份域名，迟早会分叉（这正是本次踩坑的根因）。"""
    import quota

    usage_session = _patch_quota(monkeypatch, [_Resp(200, {"qoderUsage": {
        "userQuota": {"total": 1, "remaining": 1}}})])
    quota._query_qoder(_account("qodercn"))
    usage_url = usage_session.calls[0]["url"]

    claim_session = _patch(monkeypatch, [_Resp(200, _campaigns([]))])
    checkin.claim_qoder(_account("qodercn"))
    claim_url = claim_session.calls[0]["url"]

    # 同一个主机前缀。
    assert usage_url.split("/sash/")[0] == claim_url.split("/sash/")[0]


# ── 分派链：能力表说 True 时必须真的走到实现 ──────────────────────────────

def test_quota分派真的调到claim_qoder(monkeypatch):
    """🔴 这是「Qoder 积分领取没做好」的真正原因。

    能力矩阵里 `qoder.claim` 一直是 `True`，`checkin.claim_qoder` 也早就写好了，
    但 `quota._claim_qoder` 的函数体是**写死的失败**：

        return {"ok": False, "message": "……当前版本未实现（额度查询可用）"}

    于是"实现存在但永远走不到"，用户点「一键领取」只看到"未实现"。
    **不是缺功能，是分派链断在最后一步。**

    这条测试钉住"能力表说支持 → 真的调到实现"。
    """
    import quota

    called: list[object] = []

    def fake(account):
        called.append(account)
        return {"ok": True, "supported": True, "kind": "already",
                "message": "今天已领取"}

    monkeypatch.setattr(checkin, "claim_qoder", fake)
    outcome = quota.claim_quota(_account("qodercn"))

    assert called, "quota.claim_quota 没有把请求转发到 checkin.claim_qoder"
    assert outcome["kind"] == "already"


def test_所有声明可领取的渠道都不会返回写死的未实现(monkeypatch):
    """能力表说 `claim=True` 的渠道，入口不能回一句"当前版本未实现"。"""
    import quota

    for channel in quota.QUOTA_SUPPORT:
        if not quota.supports(channel, "claim"):
            continue
        # 用一份"什么都没有"的凭据：实现要怎么失败都行，
        # 但不能是"没实现"这句话。
        account = _account(channel)
        outcome = quota.claim_quota(account)
        message = str(outcome.get("message") or "")
        assert "未实现" not in message, f"{channel} 的领取入口还是空壳：{message}"
