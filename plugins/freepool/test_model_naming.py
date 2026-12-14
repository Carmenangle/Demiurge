"""账号区不该有批量启停 + 模型要显示上游给的名称（2026-12-01 用户报障）。

## 用户两条反馈

> 上面的账号不需要启动和停用的按钮
> 实际获取的模型名称和厂家应用的模型名称差距很大

## 第二条的根因

上游 `model_meta[id].name` 里**本来就有**给人看的名字：
`smodel` → `Sonus`、`hy4flash` → 中文名。
但 `_channel_model_group` 一直用 `label = model_id`，等于把
"调用标识符"当"显示名"给用户看 —— 所以他看到的是一串 `smodel` / `hy4std`。

**名字给他认，id 给他复制**：两者都要有，但不能只给后者。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pool  # noqa: E402
import serve  # noqa: E402


def _account(channel: str, **kwargs):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer", "credential_meta": {"access_token": "K"},
    }
    base.update(kwargs)
    return pool.from_dict([base])[0]


# ── 账号区不该有批量启停 ──────────────────────────────────────────────────

def test_账号分组没有批量启停():
    """🔴 用户原话：「上面的账号不需要启动和停用的按钮」。

    账号区管"哪个号能用"，模型开关属于模型区。
    两个区放同样的按钮，用户不知道自己在开哪个。
    """
    group = serve._account_group("qoder", [_account("qoder")], 0.0)
    assert "bulkEnable" not in group
    assert "bulkDisable" not in group


def test_模型分组仍有批量启停():
    """模型区才需要它——这条不能被上面的改动牵连。"""
    account = _account("qoder", discovered=["m1"])
    group = serve._channel_model_group("qoder", ["m1"], [account])
    assert group["bulkEnable"] == "group.enable_models"
    assert group["bulkDisable"] == "group.disable_models"


def test_账号分组保留一键领取():
    """领取额度是账号区该做的事，不能一起删掉。"""
    group = serve._account_group("workbuddy", [_account("workbuddy")], 0.0)
    assert group["groupAction"] == "channel.claim"


# ── 模型显示名 ────────────────────────────────────────────────────────────

def test_用上游给的显示名():
    """🔴 用户报障的核心：`smodel` 实际叫 `Sonus`。"""
    account = _account("qoder", discovered=["smodel"],
                       model_meta={"smodel": {"name": "Sonus"}})
    item = serve._channel_model_group("qoder", ["smodel"], [account])["items"][0]
    assert item["label"] == "Sonus"


def test_显示名不同时hint带原始id():
    """名字给他认，id 给他复制——排查问题要用 id。"""
    account = _account("qoder", discovered=["smodel"],
                       model_meta={"smodel": {"name": "Sonus"}})
    item = serve._channel_model_group("qoder", ["smodel"], [account])["items"][0]
    assert "smodel" in item["hint"]


def test_显示名等于id时不重复显示():
    """`auto` 的名字也是 `Auto`（只是大小写），但若完全相同就不该重复。"""
    account = _account("qoder", discovered=["same"],
                       model_meta={"same": {"name": "same"}})
    item = serve._channel_model_group("qoder", ["same"], [account])["items"][0]
    assert item["label"] == "same"
    assert "same" not in item["hint"]


def test_上游没给名字就退回id():
    """不能因为缺 name 就显示空白——那比 id 更糟。"""
    account = _account("qoder", discovered=["unknown-x"])
    item = serve._channel_model_group("qoder", ["unknown-x"], [account])["items"][0]
    assert item["label"] == "unknown-x"


def test_name为空串也退回id():
    account = _account("qoder", discovered=["x"],
                       model_meta={"x": {"name": "   "}})
    item = serve._channel_model_group("qoder", ["x"], [account])["items"][0]
    assert item["label"] == "x"


def test_免费标记与显示名共存():
    account = _account("workbuddy", discovered=["hy4flash-free"],
                       model_meta={"hy4flash-free": {"name": "快速", "free": True}})
    item = serve._channel_model_group("workbuddy", ["hy4flash-free"], [account])["items"][0]
    assert item["label"] == "快速"
    assert "免费" in item["hint"]


def test_多个账号取第一个有效name():
    """同渠道多号时，谁有 name 用谁的（不该因为第一个号没 name 就全空）。"""
    a = _account("workbuddy", name="号A", discovered=["m"])
    b = _account("workbuddy", name="号B", discovered=["m"],
                 model_meta={"m": {"name": "真名"}})
    item = serve._channel_model_group("workbuddy", ["m"], [a, b])["items"][0]
    assert item["label"] == "真名"


# ── 条目 id 不受影响 ──────────────────────────────────────────────────────

def test_id仍用原始模型名():
    """显示名变了，但 id 必须仍是 `channel:modelId` ——
    勾选框要靠它拆出真模型名去调 toggle。
    """
    account = _account("qoder", discovered=["smodel"],
                       model_meta={"smodel": {"name": "Sonus"}})
    item = serve._channel_model_group("qoder", ["smodel"], [account])["items"][0]
    assert item["id"] == "qoder:smodel"
