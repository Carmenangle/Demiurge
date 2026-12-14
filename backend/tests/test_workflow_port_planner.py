import pytest

from app.services import workflow_port_planner as planner
from app.services import image_prompt_style


def _args(**overrides):
    values = {
        "scene": "把提示词改成夜景",
        "image_count": 0,
        "node_schema": [{"id": "1", "widgets": []}],
        "model_name": "anima.safetensors",
        "style": "",
        "style_template": "",
        "force": False,
        "repo_id": "",
        "base_url": "url",
        "api_key": "key",
        "model": "model",
        "proxy": "",
    }
    values.update(overrides)
    return values


def test_plan_owns_parse_force_and_enrichment_order(monkeypatch):
    calls = []
    monkeypatch.setattr(image_prompt_style, "guidance_for", lambda *_: "ANIMA")
    monkeypatch.setattr(planner, "_validate_models", lambda *_: calls.append("validate"))
    monkeypatch.setattr(planner, "_inject_lora", lambda *_: calls.append("lora"))
    monkeypatch.setattr(planner, "_inject_colors", lambda *_: calls.append("colors"))

    result = planner.plan(
        **_args(force=True),
        chat_fn=lambda *_args, **_kwargs: "```json\n{\"is_orchestration\":false,\"ops\":[]}\n```",
    )

    assert result["is_orchestration"] is True
    assert calls == ["validate", "lora", "colors"]


def test_plan_rejects_missing_scene_and_nodes_before_model_call():
    called = False

    def chat_fn(*_args, **_kwargs):
        nonlocal called
        called = True
        return "{}"

    with pytest.raises(planner.WorkflowPortPlanError, match="内容为空"):
        planner.plan(**_args(scene="", image_count=0), chat_fn=chat_fn)
    assert called is False


def test_plan_reports_unparseable_model_output():
    with pytest.raises(planner.WorkflowPortPlanResponseError, match="未返回可解析"):
        planner.plan(**_args(), chat_fn=lambda *_args, **_kwargs: "not-json")


# ─────────────────────────────────────────────────────────────────────────────
# force 模式下的空计划重试（2026-11-30 用户实锤）
#
# 真机复现：同一需求连跑 3 次，2 次正确、1 次得到
# `{"is_orchestration":false,"summary":"","ops":[]}`（模型偶发判成「不是编排」）。
# force 会把 is_orchestration 强改成 true，空 ops 原样传到前端，用户只看到
# 一句「规划没有生成可应用的节点参数」，无从判断是模型抽风还是自己没写清。
# ─────────────────────────────────────────────────────────────────────────────
_EMPTY = '{"is_orchestration":false,"summary":"","ops":[]}'
_GOOD = ('{"is_orchestration":true,"summary":"填好了","ops":[{"node_id":"1",'
         '"input":"text","action":"set_widget","value":"a night scene"}]}')


def _count_calls(monkeypatch, responses):
    """按顺序返回 responses；返回 (chat_fn, calls) 供断言调用次数与温度。"""
    seen: list[float] = []
    seq = list(responses)

    def chat_fn(*_args, **kwargs):
        seen.append(kwargs.get("temperature"))
        return seq.pop(0) if seq else _EMPTY

    return chat_fn, seen


def test_force_retries_when_model_returns_empty_plan(monkeypatch):
    """第一次空、第二次有 op ⇒ 用第二次的结果，不把空计划丢给用户。"""
    monkeypatch.setattr(planner, "_validate_models", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_lora", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_colors", lambda *_: None)
    chat_fn, temps = _count_calls(monkeypatch, [_EMPTY, _GOOD])

    result = planner.plan(**_args(force=True), chat_fn=chat_fn)

    assert len(result["ops"]) == 1
    assert result["summary"] == "填好了"
    assert len(temps) == 2, "应重试一次"
    assert temps[0] != temps[1], "重试应换温度，避免同一条贪心路径反复给空"


def test_force_retry_is_bounded_and_returns_last_empty(monkeypatch):
    """一直空也只在有限次数后放弃，绝不无限重试。"""
    monkeypatch.setattr(planner, "_validate_models", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_lora", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_colors", lambda *_: None)
    calls: list[int] = []

    def chat_fn(*_a, **_k):
        calls.append(1)
        return _EMPTY

    result = planner.plan(**_args(force=True), chat_fn=chat_fn)

    assert result["ops"] == []
    # 上限 = 首次 + 重试次数；绝不无限重试
    assert len(calls) == planner._EMPTY_PLAN_RETRIES + 1


def test_non_force_does_not_retry_on_not_orchestration(monkeypatch):
    """非 force（意图判定）不重试：「不是编排」是有效结论，重试会把它掰成编排。"""
    monkeypatch.setattr(planner, "_validate_models", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_lora", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_colors", lambda *_: None)
    seen: list[float] = []

    def chat_fn(*_args, **kwargs):
        seen.append(kwargs.get("temperature"))
        return _EMPTY

    result = planner.plan(**_args(force=False), chat_fn=chat_fn)

    assert len(seen) == 1, "非 force 只该调一次模型"
    assert result["is_orchestration"] is False, "不能被 force 强改"


def test_force_still_forces_is_orchestration_on_success(monkeypatch):
    """force 的既有语义保留：拿到 op 后仍把 is_orchestration 置 true。"""
    monkeypatch.setattr(planner, "_validate_models", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_lora", lambda *_: None)
    monkeypatch.setattr(planner, "_inject_colors", lambda *_: None)

    result = planner.plan(
        **_args(force=True),
        chat_fn=lambda *_a, **_k: _GOOD.replace('"is_orchestration":true', '"is_orchestration":false'),
    )

    assert result["is_orchestration"] is True
    assert len(result["ops"]) == 1
