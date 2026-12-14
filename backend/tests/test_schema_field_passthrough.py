"""找出「服务层返回 dict，但被 response_model 静默截断」的字段。

## 为什么要有这个检查

用户反复报「模型名字还是 dfmodel 这种代号」，我改了三轮都没生效，
根因是：`discover_models()` 在服务层**算出了** `labels` / `channels`，
但路由是 `response_model=DiscoverModelsResponse` + `model_validate()`，
pydantic **默认丢弃未声明的字段** —— 数据在最后一道关卡被无声吞掉。

这类 bug 的共同特征：
- 服务层是对的、单元测试也是绿的（测试直接调服务层，绕过了 schema）；
- 只有**真实 HTTP 响应**里少了字段；
- 因为不报错，所以能反复"修好"又"没修好"。

## 检查方式

对每个「带 response_model 的路由」，把它调用的服务函数的**实际返回键**
与 schema 的 `model_fields` 对比，列出多出来的键。
多出来的键不一定是 bug（有些是内部字段），但**必须逐个确认**，
而不是等用户截图来发现。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas import ai_provider as schema_mod  # noqa: E402

#: 路由 → (服务函数的返回值样例, 该路由的 response_model)
#: 这里手写样例而不是真调上游：目的是**校验管道**，不是校验业务。
CASES = [
    (
        "POST /ai/providers/discover-models",
        "DiscoverModelsResponse",
        {
            "ok": True,
            "models": ["dfmodel", "smodel"],
            "source": "http://gw/v1/models",
            "error": "",
            "capabilities": {},
            "kinds": {},
            "labels": {"dfmodel": "DeepSeek-Flash", "smodel": "Sonus"},
            "channels": {"dfmodel": "qoder", "smodel": "qoder"},
        },
        # 这些键**必须**能穿过 response_model（前端要用）。
        {"labels", "channels"},
    ),
]


def test_discover_models的显示名字段不会被截断():
    """🔴 这条就是用户报了三轮的那个 bug 的守卫。

    服务层算出 `labels` 却进不了响应 → 前端只能显示内部代号。
    """
    for route, model_name, sample, must_pass in CASES:
        model = getattr(schema_mod, model_name)
        validated = model.model_validate(sample)
        dumped = validated.model_dump()
        for key in must_pass:
            assert key in dumped, (
                f"{route} 的响应里丢了 `{key}` —— "
                f"{model_name} 没声明该字段，pydantic 会静默丢弃。\n"
                f"这正是「界面显示 dfmodel 而不是 DeepSeek-Flash」的原因。"
            )
            assert dumped[key] == sample[key], (
                f"{route} 的 `{key}` 内容被改动了：{dumped[key]} != {sample[key]}"
            )


def test_服务层产出的键必须能全部穿过schema():
    """通用检查：服务层给的键若在 schema 里不存在，逐个列出。

    多出来的键不一定是错（有些是内部用），但**必须显式确认**：
    这里要求出现在 `must_pass` 或 `INTENTIONAL_DROPS` 里，
    新增字段时忘了加 schema 会立刻失败。
    """
    #: 服务层返回但**有意**不进响应的键（内部实现细节）。
    INTENTIONAL_DROPS: set[str] = set()

    for route, model_name, sample, must_pass in CASES:
        model = getattr(schema_mod, model_name)
        declared = set(model.model_fields.keys())
        produced = set(sample.keys())
        silently_dropped = produced - declared - INTENTIONAL_DROPS
        assert not silently_dropped, (
            f"{route}：这些键服务层产出了、但 {model_name} 没声明，"
            f"会被静默丢弃：{sorted(silently_dropped)}\n"
            f"  要么加进 schema，要么加进 INTENTIONAL_DROPS 并写明原因。"
        )


def test_原始id不会被显示名替换():
    """🔴 `models` 里的 id 是发给上游的调用键，永远是原始值。

    显示名只能走 `labels` 旁路 —— 混进 `models` 会导致上游 404。
    """
    for _route, model_name, sample, _must in CASES:
        model = getattr(schema_mod, model_name)
        dumped = model.model_validate(sample).model_dump()
        assert dumped["models"] == sample["models"], (
            "`models` 里的 id 被改动了 —— 它必须是原始调用键"
        )
        # 显示名必须另外存在。
        assert dumped.get("labels"), "没有 labels 旁路，前端只能显示代号"
