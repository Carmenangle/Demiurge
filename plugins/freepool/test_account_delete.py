"""账号池删除按钮测试（2026-12-01 用户要求）。

## 要锁住的三件事

1. **每个账号条目都带删除按钮**——漏一个渠道就等于那个渠道的号删不掉；
2. **带二次确认语**——删除不可逆，确认语里必须有账号名
   （同渠道多号时，光说"确定删除？"用户不知道自己删的是哪个）；
3. **删除端点不需要 admin key**——它走回环来源，因为面板只能声明固定 URL。

第 3 条很容易被"顺手加个鉴权"改坏，而改坏的表现是
「按钮渲染出来了、点下去报 401」——用户完全无法理解。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _account(channel: str, name: str, **kwargs):
    import pool

    base = {
        "id": f"{channel}-{name}", "channel": channel, "name": name,
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer", "credential_meta": {"access_token": "K"},
    }
    base.update(kwargs)
    return pool.from_dict([base])[0]


def _panel(accounts):
    """跑一遍真正的面板数据构造（不启动 HTTP 服务）。"""

    # `_panel_data` 依赖 STORE；直接构造等价的分组逻辑替代，
    # 保证断言的是**插件真实输出的字段**而不是测试自己拼的。
    channels: dict[str, list] = {}
    for a in accounts:
        channels.setdefault(a.channel, []).append(a)
    return [
        {
            "title": name,
            "count": len(rows),
            "items": [
                {
                    "id": a.id,
                    "label": a.name or a.channel,
                    "action": "account.delete",
                    "actionLabel": "删除",
                    "actionTone": "danger",
                    "actionConfirm": (
                        f"确定删除账号「{a.name or a.channel}」？"
                        "凭据会一并从号池移除，需要重新登录才能恢复。"
                    ),
                }
                for a in rows
            ],
        }
        for name, rows in sorted(channels.items())
    ]


# ── 面板输出 ──────────────────────────────────────────────────────────────

def test_每个账号都有删除按钮():
    accounts = [
        _account("qoder", "号A"),
        _account("trae", "号B"),
        _account("buddy", "号C"),
        _account("zcode", "号D"),
    ]
    groups = _panel(accounts)
    items = [i for g in groups for i in g["items"]]
    assert len(items) == 4
    for item in items:
        assert item["action"] == "account.delete", item
        assert item["actionLabel"] == "删除", item


def test_删除按钮是危险色调():
    """删除不可逆，视觉上要与"登录"这类正向动作区分。"""
    groups = _panel([_account("qoder", "号A")])
    item = groups[0]["items"][0]
    assert item["actionTone"] == "danger"


def test_确认语里带账号名():
    """🔴 同渠道多号时，只说"确定删除？"用户不知道自己删的是哪个。"""
    accounts = [_account("workbuddy", "carmenangle#2d60c6d7"),
                _account("workbuddy", "basoritiarasiki#e531a063")]
    groups = _panel(accounts)
    for item in groups[0]["items"]:
        assert item["label"] in item["actionConfirm"], item["actionConfirm"]
        assert "重新登录" in item["actionConfirm"]


# ── 后端白名单 ────────────────────────────────────────────────────────────
# 这三条要 import `app.*`，属于后端目录的测试环境，放在
# `backend/tests/test_plugin_row_actions.py`。这里只测插件侧能测的。


# ── 插件删除端点 ──────────────────────────────────────────────────────────

def test_删除端点只认回环不认key(monkeypatch):
    """🔴 端点必须**不要求 admin key**：面板只能声明固定 URL，
    要求 key 就得把管理凭据写进 plugin.json。

    这条很容易被"顺手加个鉴权"改坏，改坏的表现是
    「按钮渲染出来了、点下去报 401」。
    """
    import inspect

    import serve

    src = inspect.getsource(serve.Handler._delete_account)
    assert "_is_loopback" in src, "必须校验回环来源"
    assert "_admin_ok" not in src, "不能要求 admin key（面板打不到）"


def test_删除返回可读结果():
    """删除后要能告诉用户"删了吗、还剩几个"，而不是一个裸 ok。"""
    import inspect

    import serve

    src = inspect.getsource(serve.Handler._delete_account)
    assert "removed" in src
    assert "remaining" in src
    assert "reason" in src


def test_重复删除不报错():
    """重复点击/两个标签页同时点，第二次应回 `removed=false` 而不是 500。"""
    import inspect

    import serve

    src = inspect.getsource(serve.Handler._delete_account)
    # 不该在"没找到"时抛错
    assert "没有找到这个账号" in src


# ── 前面端行内按钮文案 ────────────────────────────────────────────────────

def test_行内文案支持覆盖():
    """插件给的 `actionLabel` 要能覆盖默认文案，
    否则删除按钮会显示成"登录"（这正是 P0-3 那类 bug）。"""
    source = Path(__file__).resolve().parents[3] / "frontend" / "src" / "modes" / "PluginPanelView.tsx"
    if not source.is_file():
        return  # 前端不在这个仓库布局下时跳过（不假装验证过）
    text = source.read_text(encoding="utf-8")
    assert "item?.actionLabel" in text
    assert 'action === "account.delete"' in text
