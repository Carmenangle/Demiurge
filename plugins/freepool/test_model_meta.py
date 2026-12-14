"""模型元数据 / 免费标记 / 可用性筛选测试（2026-12-01 用户要求）。

## 三条用户诉求

1. **自动领取额度**（像 ZCode 那种"偶尔发"的）
2. **只展示可以用的模型**（不能用的不该混在一起刷屏）
3. **免费模型要标出来**

第 1 条实测**做不了**：ZCode 的领取端点强制阿里云 captcha
（不带、带假的都回 `400/3007 captcha verify failed`），
xdpool 是靠启动 Chromium 自己算验证码的。这条要如实告诉用户，
所以这里也锁一条"能力缺口"的断言，防止以后有人凭想象加上假按钮。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pool  # noqa: E402
import serve  # noqa: E402


def _account(channel: str, name: str, **kwargs):
    base = {
        "id": f"{channel}-{name}", "channel": channel, "name": name,
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer", "credential_meta": {"access_token": "K"},
    }
    base.update(kwargs)
    return pool.from_dict([base])[0]


# ── 免费标记：只认上游的明确事实 ─────────────────────────────────────────

def test_免费标记只认零额度():
    """🔴 `x0.00 credits` 才是免费。没有这个字段 ≠ 免费。

    把"没数据"当成"免费"会让用户以为随便用，最后被扣额度。
    """
    entries = [
        {"id": "free-one", "is_free": True, "credits_raw": "x0.00 credits"},
        {"id": "paid-one", "is_free": False, "credits_raw": "x0.69 credits"},
        {"id": "unknown", "name": "Unknown"},  # 完全没有 credits 信息
    ]
    meta = serve._model_meta_of(entries)
    assert meta["free-one"]["free"] is True
    assert meta["free-one"]["credits"] == "x0.00 credits"
    # 付费的不该有 free 键
    assert "free" not in meta["paid-one"]
    # 没数据的也不该有 free 键
    assert "free" not in meta.get("unknown", {})


def test_免费模型卡片带免费徽章():
    account = _account("buddy", "号A")
    pool.mark_discovered(
        account, ["hy4flash-free", "glm-5.3"],
        meta={
            "hy4flash-free": {"free": True, "credits": "x0.00 credits"},
            "glm-5.3": {"credits": "x0.69 credits"},
        },
    )
    card = serve._model_card("hy4flash-free", [account], {"hy4flash-free"}, 0.0)
    assert card["free"] is True
    assert "免费" in card["badge"]


def test_付费模型不显示免费():
    account = _account("buddy", "号A")
    pool.mark_discovered(
        account, ["glm-5.3"], meta={"glm-5.3": {"credits": "x0.69 credits"}})
    card = serve._model_card("glm-5.3", [account], {"glm-5.3"}, 0.0)
    assert card["free"] is False
    assert "免费" not in card["badge"]


# ── 可用性：探测说不能用就不能用 ─────────────────────────────────────────

def test_探测判定不可用时卡片标不可用():
    """账号"理论上支持"但探测明确说额度用尽 → 归到不可用。

    否则用户选了还是失败，而且不知道原因。
    """
    account = _account("zcode", "号A")
    account.discovered = ["GLM-5.3-Flash"]
    account.model_state = {
        "GLM-5.3-Flash": {"state": "throttled", "detail": "额度已用尽", "at": 1},
    }
    card = serve._model_card("GLM-5.3-Flash", [account], {"GLM-5.3-Flash"}, 0.0)
    assert card["available"] is False
    assert "不可用" in card["badge"]
    # 原因要带出来，不能只给一个"不可用"
    assert "额度已用尽" in card["lines"]


def test_探测可用的模型算可用():
    account = _account("buddy", "号A")
    account.discovered = ["hy4flash-free"]
    account.model_state = {
        "hy4flash-free": {"state": "available", "at": 1},
    }
    card = serve._model_card("hy4flash-free", [account], {"hy4flash-free"}, 0.0)
    assert card["available"] is True


def test_已停用的模型不可用():
    account = _account("buddy", "号A")
    account.discovered = ["m"]
    account.disabled_models = ["m"]
    card = serve._model_card("m", [account], {"m"}, 0.0)
    assert card["available"] is False
    assert "已停用" in card["badge"]


def test_没有探测结论时按账号可用性判断():
    """还没探测过（`model_state` 空）不能一律标不可用——
    那会让用户以为所有模型都坏了。"""
    account = _account("buddy", "号A")
    account.discovered = ["m"]
    card = serve._model_card("m", [account], {"m"}, 0.0)
    assert card["available"] is True


# ── 元数据落盘 ────────────────────────────────────────────────────────────

def test_元数据随模型刷新一起保存():
    account = _account("buddy", "号A")
    pool.mark_discovered(
        account, ["a", "b"],
        meta={"a": {"free": True}, "b": {"credits": "x0.1"}},
    )
    assert account.model_meta["a"]["free"] is True
    assert account.model_meta["b"]["credits"] == "x0.1"
    assert account.discovered == ["a", "b"]


def test_元数据合并而不是覆盖():
    """上游某次没给某模型的元数据，不该把已有结论抹掉。"""
    account = _account("buddy", "号A")
    pool.mark_discovered(account, ["a"], meta={"a": {"free": True}})
    pool.mark_discovered(account, ["a"], meta={"a": {"credits": "x0.00"}})
    # free 与 credits 都在（合并）
    assert account.model_meta["a"].get("free") is True
    assert account.model_meta["a"].get("credits") == "x0.00"


def test_元数据能持久化往返():
    account = _account("buddy", "号A")
    account.model_meta = {"a": {"free": True, "credits": "x0.00 credits"}}
    account.model_state = {"a": {"state": "available", "at": 1}}
    rows = pool.to_dict([account])
    restored = pool.from_dict(rows)[0]
    assert restored.model_meta["a"]["free"] is True
    assert restored.model_state["a"]["state"] == "available"


def test_脏元数据不崩():
    """手改 state.json 塞了乱七八糟的东西，不能让整池起不来。"""
    restored = pool.from_dict([{
        "id": "x", "channel": "buddy", "name": "n", "api_key": "k",
        "model_meta": {"a": "not-a-dict", "b": {"free": True}},
        "model_state": "not-a-dict",
    }])[0]
    assert restored.model_meta == {"b": {"free": True}}
    assert restored.model_state == {}


# ── 能力缺口：自动领取做不了（如实标注） ─────────────────────────────────

def test_zcode领取需要验证码():
    """🔴 这条不是在测功能，是在**锁住"做不了"这个事实**。

    实测（真实账号）：
    - 不带 captcha   → 400 {"code":3007,"msg":"captcha verify failed"}
    - 带假 captcha   → 400 {"code":3007,...}
    - 空 body        → 400 {"code":3007,...}

    所以不能提供"一键领取"按钮——那会让用户以为能领，点了必然失败。
    """
    # 领取端点是已知的（文档用），但**没有任何自动领取的函数**
    import inspect

    import zcode_sender

    module_source = inspect.getsource(zcode_sender)
    assert "billing/claim" not in module_source, (
        "不该实现自动领取：该端点强制阿里云 captcha，无头环境下算不出来"
    )
