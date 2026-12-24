"""TRAE 模型遗漏 + 刷新按钮 + 每日自动刷新（2026-12-01 用户报障）。

## 三条要求

1. **TRAE 看不到 DeepSeek-V4.1-Flash** —— 「你读取的模型还是有遗漏的现象」
2. 「一键启用、一键停用的左侧再加个刷新模型列表的选项」
3. 「刷新模型列表这个功能每天都会自动触发一下」

## 第一条的根因（实测得出，不是猜）

`fetch_models` 只保留 `function == "chat"` 的组，理由是注释里写的
"只有 chat 组能走 llm_utils_chat"。**这个判断是错的。**

实测 `POST /api/agent/v3/llm_utils_chat`：

```
deepseek-v4.1-flash   HTTP 200  event:metadata   ← 能跑，但在 solo_* 组
Doubao-Seed-2.1-Turbo HTTP 200  ok               ← solo_agent 组
glm-5.2               HTTP 200  ok               ← solo_design_remote 组
computer_use_subagent 4001 param invalid         ← 内部工具，确实不能
```

上游共 413 个条目，旧规则只留 29 个，**砍掉 384 个**。
`DeepSeek-V4.1-Flash` 就在被砍掉的那部分里。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import model_refresh as mr  # noqa: E402
import credential_health  # noqa: E402
import gateway  # noqa: E402
import pool  # noqa: E402
import serve  # noqa: E402
import trae_sender as ts  # noqa: E402


def test_trae刷新替换旧目录且401与成功空表分开(monkeypatch):
    account = pool.new_account(channel="trae", name="demo", base_url="local", api_key="test", models=["old"])
    now = time.time()
    account.credential_meta = {"expires_at": now + 600, "refresh_token": "placeholder"}
    account.disabled_models = ["new"]
    monkeypatch.setattr(serve, "STORE", SimpleNamespace(snapshot=lambda: [account], save=lambda: None),
                        raising=False)
    monkeypatch.setattr(serve, "_fetch_model_entries", lambda _a: [{"id": "new", "name": "Official"}])
    assert serve._refresh_models_core("trae")["ok"] is True
    assert account.model_ids() == ["new"]
    assert pool.models_by_channel([account]) == {"trae": ["new"]}
    assert pool.enabled_models(account) == []
    assert pool.candidates([account], "old") == []

    def rejected(_account):
        raise gateway.UpstreamError(401, "TRAE：访问令牌被上游拒绝")

    monkeypatch.setattr(serve, "_fetch_model_entries", rejected)
    result = serve._refresh_models_core("trae")
    assert result["ok"] is False
    assert "访问令牌" in result["reason"]
    assert account.model_ids() == ["new"]
    health = credential_health.credential_state(account, now=now)
    assert health["state"] == "rejected" and health["can_refresh"]

    monkeypatch.setattr(serve, "_fetch_model_entries", lambda _a: [])
    result = serve._refresh_models_core("trae")
    assert result["ok"] is True
    assert account.model_ids() == []
    assert account.auth_failures == 0


def test_重新登录解除TRAE鉴权失败但保留模型限流(monkeypatch):
    account = pool.new_account(channel="trae", name="demo", base_url="local", api_key="old", models=["m"])
    with_lock = serve.threading.RLock()
    monkeypatch.setattr(serve, "STORE", SimpleNamespace(accounts=[account], lock=with_lock, _save=lambda: None),
                        raising=False)
    monkeypatch.setattr(serve.credentials, "build_account_fields", lambda *_: {
        "name": "demo", "api_key": "new", "credential_kind": "oauth", "credential_meta": {},
    })
    for _ in range(pool.AUTH_FAILURES_TO_BLOCK):
        pool.mark_failure(account, status=401)
    account.model_cooldowns["m"] = time.time() + 60

    serve._persist("trae", {}, base_url="local")

    assert not account.blocked and account.auth_failures == 0
    assert account.cooldown_until == 0
    assert account.api_key == "new"
    assert account.model_cooldowns["m"] > time.time()


# ── 1) TRAE 组白名单 ──────────────────────────────────────────────────────

def test_chat组仍在白名单():
    assert "chat" in ts.CHAT_GROUPS


def test_solo组在白名单():
    """🔴 用户要找的 deepseek-v4.1-flash 只在这些组里。"""
    for group in ("solo_agent", "solo_agent_remote", "solo_work_remote",
                  "solo_agent_lite", "solo_work_lite",
                  "solo_design_lite", "solo_design_remote"):
        assert group in ts.CHAT_GROUPS, group


def test_非对话组不在白名单():
    """`inline_chat`（补全）/ `git_ai`（提交信息）不是对话用途。"""
    for group in ("inline_chat", "git_ai", "utils", "code_reviewer",
                  "code_review_summary", "custom_agent_generation"):
        assert group not in ts.CHAT_GROUPS, group


def test_实测全失败的组被排除():
    """`multimodal` / `system_diagnosis` 抽样全部 `event:error`。"""
    for group in ("multimodal", "system_diagnosis"):
        assert group not in ts.CHAT_GROUPS, group


def test_内部工具模型被排除():
    """这些 id 实测回 4001 param invalid，不该让人选。"""
    for model in ("computer_use_subagent", "computer_use_grounding",
                  "multimodal_image_kimi-k2.5", "fast_apply"):
        assert model in ts.NON_CONVERSATIONAL_MODELS


def test_源码用白名单而不是只认chat():
    """🔴 锁住 `if name != "chat"` 这个写死的判断。"""
    text = Path(ts.__file__).read_text(encoding="utf-8")
    assert 'name not in CHAT_GROUPS' in text
    assert 'name != "chat"' not in text


# ── 2) 每日刷新的到期判断 ────────────────────────────────────────────────

def test_从未刷新过应当到期():
    assert mr.is_due(0) is True


def test_刚刷过不到期():
    now = 1_700_000_000.0
    assert mr.is_due(now - 3600, now) is False


def test_超过24小时到期():
    now = 1_700_000_000.0
    assert mr.is_due(now - 25 * 3600, now) is True


def test_刚好24小时算到期():
    now = 1_700_000_000.0
    assert mr.is_due(now - mr.REFRESH_INTERVAL, now) is True


def test_人话描述():
    now = 1_700_000_000.0
    assert "从未" in mr.describe_due(0, now)
    assert "小时" in mr.describe_due(now - 3600, now)
    assert "该刷新" in mr.describe_due(now - 25 * 3600, now)


# ── 3) run_once 的副作用顺序 ──────────────────────────────────────────────

def test_到期就刷并记时间戳():
    calls = {"refreshed": 0, "marked": []}

    def refresh_all():
        calls["refreshed"] += 1
        return {"ok": True, "updated": 2, "total_accounts": 2, "total_models": 10}

    outcome = mr.run_once(
        last_refreshed_at_getter=lambda: 0.0,
        refresh_all=refresh_all,
        mark_refreshed=lambda moment: calls["marked"].append(moment),
        now=1_700_000_000.0,
    )
    assert outcome is not None
    assert outcome["ok"] is True
    assert calls["refreshed"] == 1
    assert calls["marked"] == [1_700_000_000.0]


def test_没到期不刷():
    calls = {"refreshed": 0}
    now = 1_700_000_000.0
    outcome = mr.run_once(
        last_refreshed_at_getter=lambda: now - 3600,
        refresh_all=lambda: calls.__setitem__("refreshed", calls["refreshed"] + 1) or {},
        mark_refreshed=lambda moment: None,
        now=now,
    )
    assert outcome is None
    assert calls["refreshed"] == 0


def test_刷新抛异常也记时间戳():
    """🔴 否则上游挂一天会变成每轮都重试的忙等。"""
    marked: list[float] = []
    outcome = mr.run_once(
        last_refreshed_at_getter=lambda: 0.0,
        refresh_all=lambda: (_ for _ in ()).throw(RuntimeError("上游 500")),
        mark_refreshed=marked.append,
        now=1_700_000_000.0,
    )
    assert outcome is not None
    assert outcome["ok"] is False
    assert "上游 500" in outcome["reason"]
    assert marked == [1_700_000_000.0]


# ── 4) 刷新按钮的字段 ────────────────────────────────────────────────────

def test_模型分组带刷新按钮():
    """用户要求它在一键启用/停用左侧。"""
    import pool
    import serve

    account = pool.from_dict([{
        "id": "t", "channel": "trae", "name": "A", "api_key": "K",
        "base_url": "", "discovered": ["m"],
        "credential_meta": {"access_token": "K"},
    }])[0]
    group = serve._channel_model_group("trae", ["m"], [account])
    assert group["refreshModels"] == "models.refresh"
    assert group["refreshModelsLabel"] == "刷新模型"


def test_账号分组没有刷新按钮():
    """刷新针对模型目录，账号区不该有。"""
    import pool
    import serve

    account = pool.from_dict([{
        "id": "t", "channel": "trae", "name": "A", "api_key": "K",
        "base_url": "", "discovered": [],
        "credential_meta": {"access_token": "K"},
    }])[0]
    group = serve._account_group("trae", [account], time.time())
    assert "refreshModels" not in group
