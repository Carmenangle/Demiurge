"""给代理模式新增的核心契约补回归：select 控件 / 新 action / 数据绑定。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app import plugin_panels as pp  # noqa: E402


def test_select是合法控件():
    assert "select" in pp.WIDGETS, "代理下拉用的 select 控件类型没登记"
    # 必须允许 value_from，否则保存后刷新面板还会显示写死的默认值。
    assert "value_from" in pp.WIDGETS["select"]


def test_新动作在白名单且有文案():
    assert "gateway.set_proxy" in pp.ACTIONS, "下拉选中时调的 action 不在白名单"
    assert "gateway.set_proxy" in pp.ACTION_LABELS, "缺默认文案"


def test_select绑定真实值():
    """`value_from: pool.proxy.mode` 必须被解析成真实值。"""
    raw = {
        "id": "proxy.mode", "title": "代理",
        "widgets": [{
            "type": "select", "id": "proxy.mode", "label": "上游连接方式",
            "value_from": "pool.proxy.mode", "action": "gateway.set_proxy",
            "options": [{"value": "direct", "label": "直连"}],
        }],
    }
    panel = pp.parse_panel(raw)
    assert panel is not None
    widgets = panel["widgets"] if isinstance(panel, dict) else []
    assert widgets
    assert "value_from" not in widgets[0], "绑定路径没被消费掉"


def test_plugin_json里下拉声明完整():
    """面板声明必须真的有这个下拉，且指向正确 action / 数据源。"""
    import json

    spec = json.loads((ROOT / "backend/data/plugins/freepool/plugin.json")
                      .read_text(encoding="utf-8"))
    view = [c for c in spec["contributions"] if c.get("kind") == "view"][0]
    quota = next(p for p in view["panels"] if p["id"] == "quota")
    selects = [w for w in quota["widgets"] if w.get("type") == "select"]
    assert selects, "额度面板里没有代理下拉"
    widget = selects[0]
    assert widget.get("action") == "gateway.set_proxy"
    assert widget.get("value_from") == "pool.proxy.mode"
    values = {o["value"] for o in widget.get("options") or []}
    assert values == {"direct", "system", "proxy"}, f"下拉选项不对：{values}"


def test_每个渠道组都有代理下拉():
    """用户实锤："刷新凭证旁边就要有直连/全局/代理"——位置在**账号池的渠道组**。

    早先把下拉放在独立的「额度与凭据」页，用户截图里根本看不到 ⇒ 等于没做。
    这里断言每个渠道组的 `groupActions` 里都有一个 `kind:"select"` 的项。
    """
    import json
    import pool
    import serve

    # state.json 只在部署副本里（源码插件目录没有运行态数据）。
    plugin_dir = ROOT / "backend/data/plugins/freepool"
    state = json.loads((plugin_dir / "data" / "state.json").read_text(encoding="utf-8"))
    accounts = pool.from_dict(state["accounts"])
    data = serve.panel_data(accounts)
    groups = data.get("channel_groups") or []
    assert groups, "没有渠道组"
    for group in groups:
        selects = [a for a in (group.get("groupActions") or [])
                   if a.get("kind") == "select" and a.get("action") == "gateway.set_proxy"]
        assert selects, f"{group.get('title')} 组没有代理下拉"
        values = {o["value"] for o in selects[0].get("options") or []}
        assert values == {"direct", "system", "proxy"}


def test_默认直连():
    """用户定案：默认直连，不隐式继承系统代理。"""
    # 只查源码里的默认分支，不碰用户真实配置。
    source = (ROOT / "plugins/freepool/buddy_sender.py").read_text(encoding="utf-8")
    assert 'mode = "direct"' in source, "默认模式不是直连"


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print()
    print("全部通过" if not failures else f"{failures} 条失败")
