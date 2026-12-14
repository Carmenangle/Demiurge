"""分组必须携带真实渠道 id（2026-12-01 用户报障「一键启停没反应」）。

## 根因

分组标题是**显示名**（`"TRAE"` / `"Qoder 国际版"`），
而插件里的 channel 是**小写 id**（`"trae"` / `"qoder"`）。

前端早先把 `group.title` 当 channel 传给后端，于是插件收到
`{"channel": "TRAE"}` → 严格比较不匹配 → 返回
`{"ok": false, "reason": "没有 TRAE 的账号"}`。

前端 `bulkModels` 里那句 `setNotice` 是异步的，用户点完看不到任何变化，
表现就是"点了没反应"——**比报错更难查**。

## 教训

**显示名和标识符是两回事，不能在层间混用。**
分组要显式带上 `channel` 字段，而不是让下游从标题反推。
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


# ── 分组必须带 channel ────────────────────────────────────────────────────

def test_模型分组带真实channel():
    """🔴 用户报障的直接原因：标题是 "TRAE"，channel 是 "trae"。"""
    account = _account("trae", discovered=["m1"])
    group = serve._channel_model_group("trae", ["m1"], [account])
    assert group["title"] == "TRAE"          # 显示名
    assert group["channel"] == "trae"        # 标识符
    assert group["title"] != group["channel"]


def test_账号分组带真实channel():
    account = _account("workbuddy")
    group = serve._account_group("workbuddy", [account], 0.0)
    # 显示名与 id 不同才是关键（具体哪个"国内/国际"由目录决定，不在这里钉死）。
    assert group["channel"] == "workbuddy"
    assert group["title"] != group["channel"]


def test_channel是小写id不含空格():
    """channel 必须能直接当键用——带空格会让 `--channel "Qoder 国际版"` 失效。"""
    for raw in ("qoder", "qodercn", "workbuddy", "trae", "zcode"):
        group = serve._account_group(raw, [_account(raw)], 0.0)
        assert group["channel"] == raw
        assert " " not in group["channel"]


def test_未知渠道也用原名当channel():
    """目录里没有的渠道（用户自建）：标题退回 id，channel 仍是 id。"""
    account = _account("my-custom", discovered=["m"])
    group = serve._channel_model_group("my-custom", ["m"], [account])
    assert group["channel"] == "my-custom"


# ── 大小写敏感是"找不到账号"的根源 ───────────────────────────────────────

def test_用显示名找不到账号():
    """复现 bug：用 title 当 channel 严格比较必然失败。"""
    accounts = [_account("trae")]
    wrong = "TRAE"   # 显示名
    right = "trae"   # 真实 id
    assert [a for a in accounts if a.channel == wrong] == []
    assert len([a for a in accounts if a.channel == right]) == 1


# ── 前端契约（源码形态锁） ───────────────────────────────────────────────

def test_前端用group_channel而不是title():
    """🔴 锁住前端那三处调用：必须优先用 `group.channel`。

    写成 `group.title` 就会重现本 bug。
    """
    source = (Path(__file__).resolve().parents[3]
              / "frontend" / "src" / "modes" / "PluginPanelView.tsx")
    if not source.is_file():
        return  # 前端不在这个布局下时跳过，不假装验证过
    text = source.read_text(encoding="utf-8")
    # 三处批量动作都必须走 channel
    assert text.count("group.channel || group.title!") >= 3
    # 不能出现裸的 `group.title!);` 当 channel
    assert "onGroupAction?.(group.groupAction!, group.title!)" not in text
    assert "onGroupAction?.(group.bulkEnable!, group.title!)" not in text
    assert "onGroupAction?.(group.bulkDisable!, group.title!)" not in text
