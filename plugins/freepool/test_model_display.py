"""模型显示名与可见性的回归测试（2026-12-03 用户截图报障）。

## 用户原话

> Qoder 国际版我明明只勾选了 DeepSeek-Flash，显示的模型很多，
> 且名称都不是 DeepSeek-Flash 这种实际模型名称。
> 透过现象看本质，不是说你只修好这一处就可以，
> 而是后续所有可能出现这种情况的都要去修复。

截图里两件事同时错：

1. **显示的是内部代号**（`auto` / `ultimate` / `smodel` / `dfmodel`），
   而上游 `model_meta[id]["name"]` 里本来就有 `DeepSeek-Flash`；
2. **只勾了一个却列出全部 17 个** —— 遍历时完全没看 `disabled_models`。

## 这批测试的立场

不钉死"某一行改了"，而是钉死**规则**：
所有输出面（`/v1/models`、`/channels`、`routing_groups`、模型卡）
都必须满足同样的两条不变量。**再加一个渠道/一个面板也自动成立**，
所以下面有 `test_所有输出面都不暴露内部代号` 这种遍历式断言。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway  # noqa: E402
import pool  # noqa: E402


def _account(channel: str, name: str, models: list[str], *,
             disabled: list[str] | None = None,
             meta: dict | None = None, **kw):
    base = {
        "id": f"{channel}-{name}", "channel": channel, "name": name,
        "base_url": "", "api_key": "K", "models": models,
        "discovered": list(models),
        "disabled_models": list(disabled or []),
        "model_meta": meta or {},
        "credential_kind": "bearer", "credential_meta": {"access_token": "T"},
        **kw,
    }
    return pool.from_dict([base])[0]


# ── 显示名解析 ────────────────────────────────────────────────────────────

def test_显示名优先用上游给的name():
    """`dfmodel` 是内部代号，`DeepSeek-Flash` 才是给人看的。"""
    account = _account("qoder", "A", ["dfmodel"],
                       meta={"dfmodel": {"name": "DeepSeek-Flash"}})
    assert pool.model_display_name(account, "dfmodel") == "DeepSeek-Flash"


def test_没有name时退回id():
    """`dall-e-3` 这类 id 本身就是真名——不能因为没 name 就藏起来。"""
    account = _account("openai", "A", ["dall-e-3"])
    assert pool.model_display_name(account, "dall-e-3") == "dall-e-3"


def test_name是空白时退回id():
    account = _account("x", "A", ["m"], meta={"m": {"name": "   "}})
    assert pool.model_display_name(account, "m") == "m"


def test_跨账号解析取第一个有name的():
    """同一个模型在不同账号上，一个拉到元数据、一个还没拉。

    按第一个账号取名会随机退回 id —— 用户刷新一次名字就变了。
    """
    a = _account("qoder", "A", ["dfmodel"])
    b = _account("qoder", "B", ["dfmodel"],
                 meta={"dfmodel": {"name": "DeepSeek-Flash"}})
    assert pool.resolve_model_label([a, b], "dfmodel") == "DeepSeek-Flash"
    assert pool.resolve_model_label([b, a], "dfmodel") == "DeepSeek-Flash"


def test_全都没有name时跨账号也退回id():
    a = _account("qoder", "A", ["dfmodel"])
    assert pool.resolve_model_label([a], "dfmodel") == "dfmodel"


def test_空账号列表不崩():
    assert pool.resolve_model_label([], "dfmodel") == "dfmodel"


# ── 可见性（disabled_models 是唯一真源） ──────────────────────────────────

def test_账号停用后模型对渠道不可见():
    """用户在面板上取消勾选 = 写进 `disabled_models`。"""
    account = _account("qoder", "A", ["dfmodel"], disabled=["dfmodel"])
    assert pool.model_is_enabled([account], "qoder", "dfmodel") is False


def test_同渠道多账号时只要一个启用就可见():
    """一个号关了、另一个号还开着 → 模型仍可用，不能藏起来。"""
    a = _account("qoder", "A", ["m"], disabled=["m"])
    b = _account("qoder", "B", ["m"])
    assert pool.model_is_enabled([a, b], "qoder", "m") is True


def test_同渠道所有账号都停用才不可见():
    a = _account("qoder", "A", ["m"], disabled=["m"])
    b = _account("qoder", "B", ["m"], disabled=["m"])
    assert pool.model_is_enabled([a, b], "qoder", "m") is False


def test_别的渠道停用不影响本渠道():
    q = _account("qoder", "A", ["m"], disabled=["m"])
    t = _account("trae", "B", ["m"])
    assert pool.model_is_enabled([q, t], "qoder", "m") is False
    assert pool.model_is_enabled([q, t], "trae", "m") is True


def test_全局可见看任一渠道():
    q = _account("qoder", "A", ["shared"], disabled=["shared"])
    t = _account("trae", "B", ["shared"])
    assert pool.model_visible_everywhere([q, t], "shared") is True
    # 两家都关了才全局不可见。
    t2 = _account("trae", "B", ["shared"], disabled=["shared"])
    assert pool.model_visible_everywhere([q, t2], "shared") is False


def test_没有任何账号持有的模型不可见():
    assert pool.model_visible_everywhere([], "m") is False


# ── /v1/models ────────────────────────────────────────────────────────────

def test_v1_models带显示名与渠道():
    """核心的模型选择器读的就是它，这里是"代号泄露"的第一现场。"""
    account = _account("qoder", "A", ["dfmodel"],
                       meta={"dfmodel": {"name": "DeepSeek-Flash"}})
    rows = gateway.models_payload([account], pool.all_models([account]))["data"]
    assert len(rows) == 1
    row = rows[0]
    # 🔴 id 必须是原始 id：它是发给上游的 `model` 字段，换成显示名会全部 404。
    assert row["id"] == "dfmodel"
    assert row["name"] == "DeepSeek-Flash"
    assert row["channel"] == "qoder"


def test_v1_models在没有显示名时不给name字段():
    """同名不必重复给——前端 `name || id` 结果一样。"""
    account = _account("openai", "A", ["dall-e-3"])
    row = gateway.models_payload([account], pool.all_models([account]))["data"][0]
    assert row["id"] == "dall-e-3"
    assert "name" not in row


# ── 遍历式：所有输出面都不暴露内部代号 ────────────────────────────────────

def test_所有输出面都不暴露内部代号():
    """🔴 这是"不只是修好这一处"的机器化约束。

    任何**新的**输出面只要复用了 `pool.resolve_model_label` 就自动通过；
    自己拼 `title = model_id` 的会在这里露出代号而失败。
    """
    accounts = [
        _account("qoder", "A", ["auto", "smodel", "dfmodel"],
                 meta={
                     "auto": {"name": "Auto"},
                     "smodel": {"name": "Sonus"},
                     "dfmodel": {"name": "DeepSeek-Flash"},
                 }),
    ]
    # 内部代号列表：出现任何一个都说明显示层漏了。
    internal = {"smodel", "dfmodel"}

    payload = gateway.models_payload(accounts, pool.all_models(accounts))
    for row in payload["data"]:
        shown = str(row.get("name") or row["id"])
        assert shown not in internal, f"/v1/models 暴露了内部代号：{row}"

    import serve

    data = serve.panel_data(accounts)
    for group in data.get("routing_groups") or []:
        assert group["title"] not in internal, f"routing_groups 暴露了代号：{group['title']}"
    for card in data.get("model_cards") or []:
        assert card["title"] not in internal, f"model_cards 暴露了代号：{card['title']}"
    for group in data.get("model_card_groups") or []:
        for card in group.get("items") or []:
            assert card["title"] not in internal, f"卡片暴露了代号：{card['title']}"


def test_停用的模型不出现在路由分组里():
    """用户只勾了一个 ⇒ 路由视图里就该只剩那一个。"""
    accounts = [
        _account("qoder", "A", ["auto", "dfmodel"],
                 disabled=["auto"],
                 meta={"auto": {"name": "Auto"}, "dfmodel": {"name": "DeepSeek-Flash"}}),
    ]
    import serve

    data = serve.panel_data(accounts)
    titles = [g["title"] for g in data.get("routing_groups") or []]
    assert "DeepSeek-Flash" in titles
    assert "Auto" not in titles


def test_模型卡保留原始id供开关使用():
    """显示名给人看，`id` 才是 `toggle_model` 的键。

    早先模型卡**没有 `id` 字段**，前端只能拿到 `title`（显示名），
    于是勾开关时把 `DeepSeek-Flash` 当 id 传上去 → 查不到账号 → 点了没反应。
    """
    accounts = [
        _account("qoder", "A", ["dfmodel"],
                 meta={"dfmodel": {"name": "DeepSeek-Flash"}}),
    ]
    import serve

    data = serve.panel_data(accounts)
    card = (data.get("model_cards") or [])[0]
    assert card["title"] == "DeepSeek-Flash"
    assert card["id"] == "dfmodel", "模型卡缺原始 id，开关会拿到显示名"
