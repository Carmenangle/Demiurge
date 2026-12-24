"""面板不许有话说不清的"空壳页"（2026-12-05 用户要求）。

## 用户原话

> 聚合通道既然用不上就给我把那个按钮选项去掉了，包括账号池其他用不上的
> 也是不需要保留和 xd-pool 完全一致的功能按钮

## 当时的实际情况

`plugin.json` 里有个「聚合渠道」面板，**没有任何按钮**，
内容是三句说明 + 一个写死的 `value: "0"`，而且它自己写着
「**为什么这里不做聚合**」和「本插件只做「登录 → 号池 → 网关」这一段」。

一个纯说明、自己承认不做的页面占着一个导航项 —— 用户点进去
什么也干不了。已删除。

## 这批测试钉住两条纪律

1. **每个面板都要有"真东西"**：要么有按钮（真有动作），
   要么有绑定真实数据源的 widget（列表/卡片/统计）。
   只有文案 + 写死数字的面板一律不许存在。
2. **删掉的东西不许回来**：聚合渠道不能再出现。

🔴 只写文案不是错（`hint` 解释"为什么这么设计"有价值），
错的是**整页只有文案**。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402

SPEC_PATH = Path(__file__).resolve().parent / "plugin.json"


def _panels() -> list[dict]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    view = [c for c in spec["contributions"] if c.get("kind") == "view"][0]
    return view["panels"]


def _has_real_action(panel: dict) -> bool:
    for widget in panel.get("widgets") or []:
        if widget.get("type") == "actions" and (widget.get("items") or []):
            return True
    return False


def _has_real_data(panel: dict) -> bool:
    """有绑真实数据源的 widget 吗（list/cards 或带 value_from 的 stats）。"""
    for widget in panel.get("widgets") or []:
        kind = widget.get("type")
        if kind in ("list", "cards") and widget.get("from"):
            return True
        if kind == "stats":
            for item in widget.get("items") or []:
                if item.get("value_from"):
                    return True
    return False


def _hardcoded_only(panel: dict) -> list[str]:
    """返回这个面板里"写死的假数字"（有 value 但没有 value_from）。"""
    fakes = []
    for widget in panel.get("widgets") or []:
        if widget.get("type") != "stats":
            continue
        for item in widget.get("items") or []:
            if "value" in item and "value_from" not in item:
                fakes.append(f"{item.get('label')}={item.get('value')!r}")
    return fakes


def test_每个面板都有真实内容():
    """🔴 核心纪律：不许有"只有文案"的空壳面板。

    用户点进一个导航项，至少要能干一件事或看到真实数据。
    """
    offenders = []
    for panel in _panels():
        if _has_real_action(panel) or _has_real_data(panel):
            continue
        offenders.append(f"{panel.get('id')}（{panel.get('title')}）")
    assert not offenders, (
        f"这些面板既没有按钮也没有真实数据源，属于空壳页：{offenders}"
    )


def test_聚合渠道已删除():
    """用户明确要求去掉；删掉的不要再回来。"""
    ids = [p.get("id") for p in _panels()]
    assert "aggregate" not in ids, "聚合渠道面板又回来了（它是纯说明页，没有功能）"
    assert "聚合" not in SPEC_PATH.read_text(encoding="utf-8"), (
        "plugin.json 里还残留「聚合」字样"
    )


def test_没有写死的假统计除了网关地址():
    """统计数字必须来自数据源；唯一允许写死的是网关地址（它本来就固定）。"""
    for panel in _panels():
        if panel.get("id") == "gateway":
            continue
        fakes = _hardcoded_only(panel)
        assert not fakes, f"{panel.get('id')} 面板里有写死的假数字：{fakes}"


def test_每个action都在核心白名单里():
    """面板上的按钮必须能真的点下去（action 由核心实现）。"""
    import re

    core = (Path(__file__).resolve().parents[2]
            / "backend" / "app" / "plugin_panels.py")
    if not core.exists():
        return  # 只装了插件的环境里跳过
    allowed = set(re.findall(r'^\s+"([a-z]+\.[a-z_]+)",',
                             core.read_text(encoding="utf-8"), re.M))
    known = {a.get("action") for p in _panels()
             for w in (p.get("widgets") or [])
             if w.get("type") == "actions"
             for a in (w.get("items") or [])}
    unknown = {a for a in known if a and a not in allowed}
    assert not unknown, f"这些 action 核心不认识（点了没反应）：{unknown}"


def test_面板数据源都能取到值():
    """每个绑定的数据源在真实 panel_data 里都必须存在。"""
    store_path = Path(__file__).resolve().parent / "data" / "state.json"
    if not store_path.exists():
        return
    store = serve.Store(store_path)
    serve.STORE = store
    data = serve.panel_data(store.snapshot())

    missing = []
    for panel in _panels():
        for widget in panel.get("widgets") or []:
            if widget.get("type") in ("list", "cards") and widget.get("from"):
                key = str(widget["from"]).split(".")[-1]
                if key not in data:
                    missing.append(f"{panel.get('id')} → {key}")
            if widget.get("type") == "stats":
                for item in widget.get("items") or []:
                    src = item.get("value_from")
                    if not src:
                        continue
                    parts = str(src).split(".")
                    if parts and parts[0] == "pool":
                        parts = parts[1:]
                    node = data
                    for part in parts:
                        if isinstance(node, dict) and part in node:
                            node = node[part]
                        else:
                            missing.append(f"{panel.get('id')} → {src}")
                            break
    assert not missing, f"这些数据源取不到值（界面会空白）：{missing}"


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
