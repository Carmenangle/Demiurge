"""可观测性测试：模型探测判定 + 错误码翻译 + 号池互通。

## 为什么这些断言值得写

用户的报障原话是「不具备实时性，用户都不知道免费模型什么时候就结束了」。
这类问题**不会让任何测试变红**——代码一直"正确"地返回 200，只是信息是旧的。
所以要专门锁住"能不能把真实状态讲清楚"这几条。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import qoder_probe  # noqa: E402
import xdpool_sync  # noqa: E402
from qoder_sender import _explain  # noqa: E402


# ── 判定：认不出来必须报 unknown，不能猜 ─────────────────────────────────

def test_额度用尽被识别():
    assert qoder_probe._classify(200, "Free usage limit reached") == "throttled"
    assert qoder_probe._classify(200, "quota exceeded") == "throttled"
    assert qoder_probe._classify(429, "") == "throttled"
    assert qoder_probe._classify(402, "") == "throttled"


def test_地区限制被识别():
    assert qoder_probe._classify(
        200, "This model is not available in your country") == "region-blocked"


def test_凭据问题被识别():
    assert qoder_probe._classify(401, "") == "unauthorized"
    assert qoder_probe._classify(403, "") == "unauthorized"


def test_认不出来的错误不乱贴标签():
    """🔴 核心纪律：不认识的错误必须 unknown。

    给错解释比不给更糟——用户会照着错结论去操作（比如以为额度没了去充值，
    实际是网络问题）。
    """
    assert qoder_probe._classify(500, "internal error") == "unknown"
    assert qoder_probe._classify(200, "something weird") == "unknown"


def test_每个状态都有中文标签():
    for state in (
        qoder_probe.STATE_AVAILABLE, qoder_probe.STATE_THROTTLED,
        qoder_probe.STATE_REGION_BLOCKED, qoder_probe.STATE_UNAUTHORIZED,
        qoder_probe.STATE_NO_OUTPUT, qoder_probe.STATE_UNKNOWN,
    ):
        assert qoder_probe.STATE_LABELS.get(state), state


# ── 错误码翻译 ────────────────────────────────────────────────────────────

def test_错误112翻成额度提示():
    """🔴 回归：原来把 `{"code":"112","message":"{\\"pricingUrl\\":...}"}`
    原样丢给界面，用户只看到一坨 JSON，不知道是额度没了。"""
    text = _explain("112", '{"pricingUrl":"https://qoder.com/pricing?client=qoder"}')
    assert "额度" in text
    assert "112" in text
    # 上游给的价格链接要保留（用户能直接去开通）
    assert "qoder.com/pricing" in text


def test_错误105提示重新登录():
    text = _explain("105", "Login expired")
    assert "重新登录" in text
    assert "105" in text


def test_未知错误码保留原文():
    text = _explain("999", "some upstream text")
    assert "999" in text
    assert "some upstream text" in text


def test_没有错误码时只回原文():
    assert _explain(None, "plain message") == "plain message"


def test_错误详情里的嵌套JSON被摊平():
    cleaned = qoder_probe._clean_detail(
        '{"code":"112","message":"{\\"pricingUrl\\":\\"https://q.com/p\\"}"}')
    assert "https://q.com/p" in cleaned
    assert "\\" not in cleaned


# ── 号池互通 ──────────────────────────────────────────────────────────────

def test_按domain认渠道():
    assert xdpool_sync.channel_of({"domain": "www.workbuddy.ai"}) == "workbuddy"
    assert xdpool_sync.channel_of({"domain": "www.codebuddy.cn"}) == "buddy"


def test_认不出的domain不硬塞进已知渠道():
    """🔴 认不出就该如实标来源，不能猜成某个已知渠道——那会让用户以为账号串了。"""
    got = xdpool_sync.channel_of({"domain": "unknown.example.com"})
    assert got == "xdpool:unknown.example.com"
    assert got not in ("workbuddy", "buddy", "qoder")


def test_没有domain时标unknown():
    assert xdpool_sync.channel_of({}) == "xdpool:unknown"


def test_对端账号能转成号池字段():
    row = {
        "id": "abc123", "label": "某人#tag", "savedAtMs": 1795915391623,
        "credential": {
            "accessToken": "AT", "refreshToken": "RT", "uid": "U1",
            "domain": "www.workbuddy.ai", "nickname": "昵称",
            "expiresAtMs": 123, "refreshExpiresAtMs": 456,
        },
    }
    fields = xdpool_sync.to_pool_account(row)
    assert fields["channel"] == "workbuddy"
    assert fields["api_key"] == "AT"
    assert fields["credential_kind"] == "bearer"
    meta = fields["credential_meta"]
    assert meta["uid"] == "U1"
    assert meta["refresh_token"] == "RT"
    assert meta["xdpool_id"] == "abc123"
    assert fields["origin"] == "xdpool"


def test_缺token的对端账号被跳过():
    assert xdpool_sync.to_pool_account({"id": "x", "credential": {}}) is None
    assert xdpool_sync.to_pool_account({"id": "x"}) is None
    assert xdpool_sync.to_pool_account({}) is None


def test_合并按id取并集():
    local = [
        {"id": "a", "savedAtMs": 100, "label": "本端A"},
        {"id": "c", "savedAtMs": 300, "label": "仅本端"},
    ]
    remote = [
        {"id": "a", "savedAtMs": 200, "label": "对端A更新"},
        {"id": "b", "savedAtMs": 100, "label": "仅对端"},
    ]
    merged = {row["id"]: row for row in xdpool_sync.merge_rows(local, remote)}
    assert set(merged) == {"a", "b", "c"}
    # 同 id 取 savedAtMs 更新的那条（对端 200 > 本端 100）
    assert merged["a"]["label"] == "对端A更新"


def test_合并时本端更新则保留本端():
    """反向也要成立：本端刚重新登录过，不能被对端的旧凭据盖掉。"""
    local = [{"id": "a", "savedAtMs": 500, "label": "本端新"}]
    remote = [{"id": "a", "savedAtMs": 100, "label": "对端旧"}]
    merged = xdpool_sync.merge_rows(local, remote)
    assert merged[0]["label"] == "本端新"


def test_合并不会丢对端独有账号():
    local: list[dict] = []
    remote = [{"id": "x", "savedAtMs": 1}]
    assert len(xdpool_sync.merge_rows(local, remote)) == 1


def test_对端文件不存在时不创建(monkeypatch, tmp_path):
    """🔴 对端没装插件时不能凭空造一个文件。"""
    monkeypatch.setattr(xdpool_sync, "xdpool_path", lambda: tmp_path / "nope" / "accounts.json")
    data = xdpool_sync.read_xdpool()
    assert data["_exists"] is False
    assert data["accounts"] == []
    # 写也应该被拒
    result = xdpool_sync.write_xdpool([])
    assert result["ok"] is False


def test_对端文件坏JSON时不崩(monkeypatch, tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text("{ not json", encoding="utf-8")
    monkeypatch.setattr(xdpool_sync, "xdpool_path", lambda: path)
    data = xdpool_sync.read_xdpool()
    assert data["accounts"] == []
    # 不能因为读不动就把用户的文件覆盖成空
    assert path.read_text(encoding="utf-8") == "{ not json"


def test_summary不含凭据(monkeypatch, tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({
        "version": 1,
        "accounts": [{
            "id": "a", "label": "标签",
            "credential": {"accessToken": "SECRET-TOKEN", "domain": "www.workbuddy.ai"},
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(xdpool_sync, "xdpool_path", lambda: path)
    summary = xdpool_sync.sync_summary()
    blob = json.dumps(summary, ensure_ascii=False)
    assert "SECRET-TOKEN" not in blob
    assert summary["count"] == 1
    assert summary["labels"] == ["标签"]
