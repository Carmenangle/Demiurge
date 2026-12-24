"""其他渠道的签到/领取补全（2026-12-01 用户问「其他客户端的签到呢」）。

## 盘点结论：xdpool 里共 8 个领取实现，我先前只做了 2 个

| 渠道 | 性质 | 状态 |
|---|---|---|
| trae | 每日签到 | ✅ 已做（上一轮纠正） |
| workbuddy/buddy | 每日签到 | ✅ 已做 |
| **minimax** | 每日签到 | 本轮补齐 |
| **lobsterai** | 每日签到（两跳） | 本轮补齐 |
| **qoder** | 活动领取（两跳） | 本轮补齐 |
| **loomy** | **每日额度初始化** | 本轮补齐 |
| **raccoon** | **每号一次登录奖励** | 本轮补齐 |
| **codearts** | 活动领取（三跳华为签名） | **未实现，如实标注** |

## 三条语义不能混为一谈

写「今日已签到」是错的：
- **Loomy** 是"每日额度初始化"（`alreadyProcessed` = 今天已初始化）；
- **Raccoon** 是"每号一次性"的桌面端登录奖励；
- **CodeArts** 是"活动领取"，还要 confirm 一次。

说成"签到"会让用户以为每天都能点，点不到就以为坏了。

## ⚠️ 验证边界

号池里这 5 个新渠道**一个账号都没有**，所以：
- ✅ 可确定：端点、请求头、body、信封解析、状态分类（全部对照 xdpool 源码）；
- ❌ 不能声称真机可用。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import checkin  # noqa: E402
import pool  # noqa: E402
import quota  # noqa: E402


def test_workbuddy_ended_checkin_activity_is_inactive(monkeypatch):
    class Session:
        def post(self, *_args, **_kwargs):
            return self

        def json(self):
            return {"code": 10001, "msg": "签到活动未开启或已过期"}

        def close(self):
            pass

    monkeypatch.setattr(quota, "_session", Session)
    account = pool.new_account(channel="workbuddy", name="test", base_url="", api_key="test", models=[])
    outcome = quota.claim_quota(account)
    assert outcome["ok"] and outcome["kind"] == "inactive"


def _account(channel: str, **meta):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK", **meta},
    }
    return pool.from_dict([base])[0]


# ── 能力矩阵 ──────────────────────────────────────────────────────────────

def test_六个渠道都支持领取():
    for channel in ("trae", "minimax", "lobsterai", "loomy", "raccoon",
                    "workbuddy", "buddy", "qoder", "qodercn"):
        assert quota.supports(channel, "claim"), channel


def test_codearts支持查询与领取():
    """CodeArts **已实现**（2026-12-03）。

    早先这条断言的是 `supports("codearts", "claim") is False` +
    「尚未实现」的文案，理由是"没拿到可用 AK/SK 实测"。
    现在号池里就有真实账号，协议照 xdpool 逐字段复刻完了：

        查积分 GET  /snap-manager/v1/statistics/plugin
        活动   GET  /v1/ops/delivery?channel=IDE
        领取   POST /v1/ops/claim    {campaignId, channel:"IDE"}
        确认   POST /v1/ops/confirm  {campaignId}     ← 少了它额度不到账

    **这条测试原来在替"没做"背书，现在改为钉住"做了"。**
    """
    assert quota.supports("codearts", "query") is True
    assert quota.supports("codearts", "claim") is True
    # 不支持清单里不该再有它。
    assert "codearts" not in quota.UNSUPPORTED_REASON


def test_codearts缺凭据时给可读原因():
    """没有 AK/SK 时是"材料不全"，不是"渠道不支持"。"""
    import codearts_credits

    result = codearts_credits.claim_quota(_account("codearts"))
    assert result["ok"] is False
    assert "AK/SK" in result["message"]


# ── 领取语义：三种性质要分开 ──────────────────────────────────────────────

def test_每日签到叫一键领取():
    assert quota.claim_kind_label("trae") == "一键领取"
    assert quota.claim_kind_label("minimax") == "一键领取"
    assert quota.claim_kind_label("lobsterai") == "一键领取"


def test_loomy叫初始化今日额度():
    """🔴 不是"签到"——是每日额度初始化。"""
    assert quota.claim_kind_label("loomy") == "初始化今日额度"


def test_raccoon叫领取登录奖励():
    """🔴 每号一次性，不是每日签到。"""
    assert quota.claim_kind_label("raccoon") == "领取登录奖励"


def test_未知渠道默认一键领取():
    assert quota.claim_kind_label("unknown-channel") == "一键领取"


# ── 状态分类：already/inactive 不该算错误 ─────────────────────────────────

def test_已领是成功状态():
    """用户看到"今天已签到"就知道明天再来；看到红色报错会以为坏了。"""
    for kind in ("claimed", "already", "inactive"):
        result = checkin._ok(kind, "x")
        assert result["ok"] is True, kind


def test_failed是失败状态():
    result = checkin._fail("x")
    assert result["ok"] is False
    assert result["kind"] == "failed"


# ── LobsterAI 信封解析 ────────────────────────────────────────────────────

def test_lobsterai信封成功码是六个零():
    assert checkin._lobsterai_unwrap({"code": "000000", "data": {"a": 1}}) == {"a": 1}


def test_lobsterai信封失败码返回None():
    assert checkin._lobsterai_unwrap({"code": "100002", "desc": "x"}) is None


def test_lobsterai无信封时原样返回():
    assert checkin._lobsterai_unwrap({"slotState": "available"}) == {"slotState": "available"}


# ── Qoder 活动列表解析 ────────────────────────────────────────────────────

def test_qoder活动在campaigns键():
    rows = checkin._qoder_campaigns({"campaigns": [{"campaignId": "a"}]})
    assert rows == [{"campaignId": "a"}]


def test_qoder活动在data_campaigns嵌套():
    rows = checkin._qoder_campaigns({"data": {"campaigns": [{"campaignId": "b"}]}})
    assert rows == [{"campaignId": "b"}]


def test_qoder活动在data数组():
    rows = checkin._qoder_campaigns({"data": [{"campaignId": "c"}]})
    assert rows == [{"campaignId": "c"}]


def test_qoder结构异常返回None():
    assert checkin._qoder_campaigns("not-a-dict") is None
    assert checkin._qoder_campaigns({}) is None


# ── 额度查询（新增两个渠道） ──────────────────────────────────────────────

def test_loomy支持查额度():
    """`/points/records` 能给永久+当日额度。"""
    assert quota.supports("loomy", "query") is True


def test_lobsterai支持查额度():
    assert quota.supports("lobsterai", "query") is True


def test_raccoon不支持查额度():
    """Raccoon 只有积分账单端点，没有"余额"这种直接数字。"""
    assert quota.supports("raccoon", "query") is False


# ── 面板文案 ──────────────────────────────────────────────────────────────

def test_面板按钮文案按渠道走():
    """loomy 的按钮不该写"一键领取"。"""
    source = Path(checkin.__file__).parent.joinpath("serve.py").read_text(encoding="utf-8")
    assert "quota.claim_kind_label(channel)" in source


def test_不支持领取的渠道有原因文案():
    """真的做不了的渠道要给原因，而不是给个点了必然失败的按钮。

    ⚠️ 2026-12-03：`codearts` 从这条清单移出 —— 它的三跳签名领取已实现。
    现在只剩 ZCode 是真做不到（偶尔发放 + 强制阿里云验证码）。
    """
    assert quota.UNSUPPORTED_REASON.get("zcode")
    assert quota.UNSUPPORTED_REASON.get("codearts") is None
