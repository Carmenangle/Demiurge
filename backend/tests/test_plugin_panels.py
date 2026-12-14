"""声明式面板解析（v0.4）：控件白名单 / 未知降级 / 动作校验。

核心不变量：插件写什么都**不能让页面崩**；写错的控件降级成一行说明，写错的动作直接不渲染。
"""
from __future__ import annotations

from app import plugin_panels as pp


# ── 控件白名单 ────────────────────────────────────────────────────────────

def test_每种控件只保留认识的字段():
    panel = pp.parse_panel({
        "id": "pool", "title": "账号池",
        "widgets": [
            {"type": "stats", "items": [{"label": "账号", "value": "12", "恶意": "x"}]},
        ],
    })
    item = panel["widgets"][0]["items"][0]
    assert item == {"label": "账号", "value": "12"}


def test_未知控件降级成提示而不是消失或崩():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "iframe", "src": "http://evil"}],
    })
    assert panel["widgets"][0]["type"] == "hint"
    assert "iframe" in panel["widgets"][0]["text"]


def test_缺必填字段的控件被跳过():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "code"}, {"type": "hint", "text": "留着"}],
    })
    assert [w["type"] for w in panel["widgets"]] == ["hint"]


def test_divider不需要字段():
    panel = pp.parse_panel({"id": "p", "title": "t", "widgets": [{"type": "divider"}]})
    assert panel["widgets"][0] == {"type": "divider"}


# ── 动作白名单（安全边界）─────────────────────────────────────────────────

def test_未知动作不渲染成按钮():
    """点了什么都不做的按钮比没有按钮更糟。"""
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "actions", "items": [
            {"action": "gateway.start"},
            {"action": "shell.exec", "label": "执行命令"},
        ]}],
    })
    actions = panel["widgets"][0]["items"]
    assert [a["action"] for a in actions] == ["gateway.start"]


def test_动作有默认文案插件可覆盖():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "actions", "items": [
            {"action": "gateway.start"},
            {"action": "gateway.stop", "label": "关掉"},
        ]}],
    })
    items = panel["widgets"][0]["items"]
    assert items[0]["label"] == pp.ACTION_LABELS["gateway.start"]
    assert items[1]["label"] == "关掉"


def test_动作清单里的每一个都有默认文案():
    """新增动作忘了配文案，按钮会显示成裸 action id。"""
    for action in pp.ACTIONS:
        assert action in pp.ACTION_LABELS, action


def test_控件清单里的每个都真的能被解析():
    """`WIDGETS` 是合同：表里有的，parse_panel 必须认。"""
    for kind, required in pp.WIDGETS.items():
        widget = {"type": kind}
        for field in required:
            widget[field] = [] if field != "text" else "x"
        panel = pp.parse_panel({"id": "p", "title": "t", "widgets": [widget]})
        assert panel["widgets"][0]["type"] == kind, kind


# ── 分组列表 ──────────────────────────────────────────────────────────────

def test_列表分组规整且保留必要字段():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "list", "groups": [{
            "title": "已登录", "count": 7,
            "items": [{"id": "codearts", "label": "CodeArts", "hint": "2 个号",
                       "icons": "az", "secret": "不该出现"}],
        }]}],
    })
    group = panel["widgets"][0]["groups"][0]
    assert group["title"] == "已登录"
    assert group["count"] == 7
    assert group["items"][0] == {
        "id": "codearts", "label": "CodeArts", "hint": "2 个号", "icons": "az",
    }


def test_非对象的条目被跳过():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "list", "groups": [{"title": "g", "items": ["字符串", {"id": "a"}]}]}],
    })
    assert [item["id"] for item in panel["widgets"][0]["groups"][0]["items"]] == ["a"]


# ── 面板级容错 ────────────────────────────────────────────────────────────

def test_缺id或标题的面板被拒():
    assert pp.parse_panel({"title": "t"}) is None
    assert pp.parse_panel({"id": "p"}) is None
    assert pp.parse_panel("不是对象") is None


def test_单个坏面板不影响其它面板():
    panels = pp.parse_panels([
        {"id": "good", "title": "好的"},
        {"title": "缺 id"},
        None,
        {"id": "also", "title": "也好"},
    ])
    assert [p["id"] for p in panels] == ["good", "also"]


def test_空面板列表返回空():
    assert pp.parse_panels([]) == []
    assert pp.parse_panels(None) == []


def test_代码块默认允许复制():
    panel = pp.parse_panel({"id": "p", "title": "t",
                            "widgets": [{"type": "code", "text": "{}"}]})
    assert panel["widgets"][0]["copy"] is True

    off = pp.parse_panel({"id": "p", "title": "t",
                          "widgets": [{"type": "code", "text": "{}", "copy": False}]})
    assert off["widgets"][0]["copy"] is False


# ── v0.5 数据绑定 ─────────────────────────────────────────────────────────

def test_数据源只接受http地址与合法名字():
    sources = pp.parse_data_sources({
        "pool": {"url": "http://127.0.0.1:1/x"},
        "Bad Name": {"url": "http://x/y"},          # 名字非法
        "ftp": {"url": "ftp://x/y"},                # 协议非法
        "noUrl": {"headers": {}},                   # 缺 url
    })
    assert list(sources) == ["pool"]


def test_取值路径按层取不认表达式():
    data = {"a": {"b": [{"c": 7}]}}
    assert pp.read_path(data, "a.b.0.c") == 7
    # 下面这些**不是**取值，是求值企图 ⇒ 一律 None
    assert pp.read_path(data, "a.b[0].c") is None
    assert pp.read_path(data, "len(a)") is None
    assert pp.read_path(data, "a + b") is None
    assert pp.read_path(data, "a..b") is None


def test_取值缺失返回None而不是抛():
    assert pp.read_path({}, "a.b") is None
    assert pp.read_path({"a": 1}, "a.b.c") is None
    assert pp.read_path({"a": []}, "a.0") is None
    assert pp.read_path(None, "a") is None


def test_值渲染成界面文字():
    assert pp.bind_value(None) == "—"      # 不显示 "None"：那看着像 bug
    assert pp.bind_value(True) == "是"
    assert pp.bind_value(False) == "否"
    assert pp.bind_value(12) == "12"
    assert pp.bind_value("x") == "x"
    assert "{" in pp.bind_value({"k": 1})


def test_统计项绑到真值():
    widget = {"type": "stats", "items": [
        {"label": "账号总数", "value_from": "pool.summary.accounts"},
        {"label": "固定", "value": "12"},
    ]}
    resolved = pp.resolve_widget(widget, {"pool": {"summary": {"accounts": 7}}})
    assert resolved["items"][0]["value"] == "7"
    assert resolved["items"][1]["value"] == "12"


def test_绑不到时显示破折号并说明():
    widget = {"type": "stats", "items": [
        {"label": "账号", "value_from": "pool.summary.nope", "hint": "原提示"},
    ]}
    resolved = pp.resolve_widget(widget, {"pool": {"summary": {}}})
    assert resolved["items"][0]["value"] == "—"
    # 已有 hint 保留，不被覆盖
    assert resolved["items"][0]["hint"] == "原提示"


def test_绑不到且没hint时自动给一句原因():
    widget = {"type": "stats", "items": [{"label": "账号", "value_from": "pool.x"}]}
    resolved = pp.resolve_widget(widget, {"pool": {}})
    assert resolved["items"][0]["hint"] == "暂无数据"


def test_列表绑到分组数组():
    widget = {"type": "list", "from": "pool.channel_groups"}
    data = {"pool": {"channel_groups": [{"title": "CodeArts", "items": []}]}}
    resolved = pp.resolve_widget(widget, data)
    assert resolved["groups"][0]["title"] == "CodeArts"


def test_列表绑定失败降级成空并留标记():
    widget = {"type": "list", "from": "pool.missing"}
    resolved = pp.resolve_widget(widget, {"pool": {}})
    assert resolved["groups"] == []
    assert resolved["unresolved"] == "pool.missing"


def test_卡片绑到数组():
    widget = {"type": "cards", "from": "pool.model_cards"}
    data = {"pool": {"model_cards": [{"title": "m1", "badge": "可用"}]}}
    resolved = pp.resolve_widget(widget, data)
    assert resolved["items"][0]["title"] == "m1"


def test_代码块绑到字符串():
    widget = {"type": "code", "text_from": "pool.snippet"}
    resolved = pp.resolve_widget(widget, {"pool": {"snippet": "{\"a\":1}"}})
    assert resolved["text"] == "{\"a\":1}"


def test_整块面板一起解析():
    panel = {"id": "p", "title": "t", "widgets": [
        {"type": "stats", "items": [{"label": "a", "value_from": "pool.n"}]},
        {"type": "hint", "text": "说明"},
    ]}
    resolved = pp.resolve_panel(panel, {"pool": {"n": 3}})
    assert resolved["widgets"][0]["items"][0]["value"] == "3"
    assert resolved["widgets"][1]["text"] == "说明"


def test_用from绑定的列表不会被当成坏控件丢掉():
    """🔴 早先 `list` 的必填是 `groups`，用 `from` 绑数据源的整块控件被静默丢弃
    （2026-11-30 实测：面板里渠道分组永远是空的）。"""
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "list", "from": "pool.channel_groups"}],
    })
    assert len(panel["widgets"]) == 1
    assert panel["widgets"][0]["type"] == "list"
    assert panel["widgets"][0]["from"] == "pool.channel_groups"


def test_用from绑定的卡片不会被丢掉():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "cards", "from": "pool.model_cards"}],
    })
    assert len(panel["widgets"]) == 1
    assert panel["widgets"][0]["from"] == "pool.model_cards"


def test_用text_from绑定的代码块不会被丢掉():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "code", "text_from": "pool.snippet"}],
    })
    assert len(panel["widgets"]) == 1
    assert panel["widgets"][0]["text_from"] == "pool.snippet"


def test_列表既没groups也没from才算非法():
    panel = pp.parse_panel({
        "id": "p", "title": "t",
        "widgets": [{"type": "list"}, {"type": "hint", "text": "还在"}],
    })
    assert [w["type"] for w in panel["widgets"]] == ["hint"]
