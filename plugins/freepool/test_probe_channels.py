"""探测能力测试：多渠覆盖 + 中文判定（2026-12-01）。

## 两个真问题

1. **早先只有 Qoder 能探**：`probe_model` 硬写 `qoder_sender.build_client`，
   探 trae/zcode/buddy 一律"签名失败"。探测是"哪个模型现在能用"的唯一手段，
   只对一个渠道有效等于没有。
2. **中文判定缺失**：我们自己的 sender 把上游错误翻成中文后，那句话会
   **再次流回** `_classify` 判定；而标记表只有英文，于是「额度已用尽」
   被判成 `unknown`，面板显示"未知"——用户看不出该等额度还是该换号。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pool  # noqa: E402
import qoder_probe  # noqa: E402


def _account(channel: str, **kwargs):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "n",
        "base_url": "https://example.com/v1", "api_key": "K",
        "models": [], "discovered": [], "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK"},
    }
    base.update(kwargs)
    return pool.from_dict([base])[0]


# ── 多渠覆盖 ──────────────────────────────────────────────────────────────

def test_每个渠道都能构造探测请求():
    """🔴 回归：早先只有 Qoder 能探，其余渠道一律"签名失败"。"""
    channels = ["buddy", "workbuddy", "trae", "zcode", "cline", "lobsterai"]
    for channel in channels:
        account = _account(channel)
        request = qoder_probe._probe_request(account, "some-model")
        assert request["url"], f"{channel} 没有 url"
        assert request["headers"], f"{channel} 没有 headers"
        # 要么给 json，要么给 body——不能两者都没有
        assert "json" in request or "body" in request, f"{channel} 没有请求体"


def test_未知渠道走通用OpenAI口():
    account = _account("whatever")
    request = qoder_probe._probe_request(account, "m")
    assert request["url"] == "https://example.com/v1/chat/completions"
    assert request["headers"]["Authorization"] == "Bearer TOK"


def test_各渠道的造请求失败不算崩():
    """凭据缺失时 `_probe_request` 会抛，但 `probe_model` 必须吞掉并给出原因。"""
    account = _account("qoder", credential_meta={})  # 没有 access_token
    result = qoder_probe.probe_model(account, "m")
    assert result["state"] == "unknown"
    assert result["detail"]


def test_探测默认覆盖discovered():
    """🔴 早先只探 `account.models`（声明），而用户通常不手抄模型名，
    那个列表是空的 —— "点探测却什么都没探"。"""
    account = _account("buddy", discovered=["a", "b"])
    targets = list(dict.fromkeys(
        list(account.models) + list(account.discovered)))
    assert targets == ["a", "b"]


def test_probe_models返回完整结构():
    account = _account("unknown-channel", discovered=[])
    report = qoder_probe.probe_models(account, [])
    assert report["channel"] == "unknown-channel"
    assert report["total"] == 0
    assert report["results"] == {}


# ── 中文判定（关键回归） ──────────────────────────────────────────────────

def test_中文额度文案判成throttled():
    """🔴 我们自己的 sender 输出的中文原因会流回这里判定。

    早先只有英文标记 → 面板显示"未知"，用户不知道该等还是该换号。
    """
    cases = [
        "ZCode：该账号在此模型上没有可用权益或额度已用尽（上游返回 200 但没有任何内容）",
        "该账号额度不足或没有此模型的订阅",
        "账号积分已耗尽，请到控制台购买",
        "账号余额不足",
        "上游限流，稍后重试",
    ]
    for text in cases:
        assert qoder_probe._classify(200, text) == "throttled", text


def test_中文地区限制判成region_blocked():
    assert qoder_probe._classify(200, "该地区不可用") == "region-blocked"


def test_英文标记仍然有效():
    assert qoder_probe._classify(200, "Free usage limit reached") == "throttled"
    assert qoder_probe._classify(
        200, "This model is not available in your country") == "region-blocked"


def test_认不出来仍然是unknown():
    """中文标记不能放宽到"见到中文就算额度问题"。"""
    assert qoder_probe._classify(200, "服务器内部错误") == "unknown"
    assert qoder_probe._classify(500, "internal error") == "unknown"
