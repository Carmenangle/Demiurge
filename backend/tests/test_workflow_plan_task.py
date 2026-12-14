"""工作流编排后台任务的行为网（2026-11-29）。

锁三件事，对应那次「切页面即中断」的缺陷：
1. 任务在后台线程跑完，不阻塞提交方（提交立刻返回 task_id）；
2. 结果写回**占位那条消息**（不追加幽灵消息、不覆盖正文以外的字段）；
3. 同一条占位不会被重复提交；任务查不到时调用方能据此如实判中断。
"""
from __future__ import annotations

import threading
import time

import pytest

from app.services import chat_snapshot, workflow_plan_task


@pytest.fixture(autouse=True)
def _reset():
    workflow_plan_task.reset_for_tests()
    yield
    workflow_plan_task.reset_for_tests()


def _wait_done(task_id: str, timeout: float = 5.0) -> workflow_plan_task.PlanTask:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = workflow_plan_task.get(task_id)
        assert task is not None
        if task.status != "running":
            return task
        time.sleep(0.01)
    raise AssertionError("任务未在超时内结束")


def test_start_returns_immediately_and_records_running():
    """提交立刻返回，不等 LLM——这是「切页面不阻塞」的前提。"""
    gate = threading.Event()

    def slow_runner():
        gate.wait(5)
        return {"summary": "ok", "ops": []}

    task = workflow_plan_task.start("t1", "m1", slow_runner)
    # 提交方已经拿到结果，而 runner 还卡在 gate 上没返回
    assert task.status == "running"
    assert workflow_plan_task.is_running("t1") is True

    gate.set()
    done = _wait_done(task.task_id)
    assert done.status == "done"
    assert done.plan == {"summary": "ok", "ops": []}
    assert workflow_plan_task.is_running("t1") is False


def test_success_writes_plan_back_to_the_placeholder_message(monkeypatch):
    """成功 ⇒ 结果写回占位那条消息（清正文 + 落 portsPlan），不新造消息。"""
    calls: list[tuple[str, str, dict]] = []

    def fake_merge(thread_id, mid, **fields):
        calls.append((thread_id, mid, fields))

    monkeypatch.setattr(chat_snapshot, "merge_fields", fake_merge)

    task = workflow_plan_task.start(
        "t1", "m1", lambda: {"summary": "s", "ops": [{"node_id": "1"}]}, card_id="card-9",
    )
    _wait_done(task.task_id)

    assert len(calls) == 1
    thread_id, mid, fields = calls[0]
    assert (thread_id, mid) == ("t1", "m1")
    # 清空占位正文，计划走结构化字段（前端按普通计划卡渲染）
    assert fields["text"] == ""
    # portsPlan 必须是前端能直接应用的完整形状：cardId 定位画布、status 决定按钮状态。
    plan = fields["portsPlan"]
    assert plan["summary"] == "s"
    assert plan["ops"] == [{"node_id": "1"}]
    assert plan["cardId"] == "card-9", "缺 cardId ⇒ 切回后计划卡点不动"
    assert plan["status"] == "pending"
    assert plan["images"] == [], "图片不进快照（体积大），由前端本地补回"


def test_failure_becomes_readable_terminal_state_not_hanging(monkeypatch):
    """失败 ⇒ 任务终态 failed + 占位正文改成可读原因，绝不悬在 running。"""
    monkeypatch.setattr(chat_snapshot, "merge_fields", lambda *a, **k: None)

    def boom():
        raise RuntimeError("模型未配置")

    task = workflow_plan_task.start("t1", "m1", boom)
    done = _wait_done(task.task_id)

    assert done.status == "failed"
    assert done.error == "模型未配置"


def test_failure_persists_readable_text(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(chat_snapshot, "merge_fields", lambda *a, **k: calls.append(k))

    task = workflow_plan_task.start("t1", "m1", lambda: (_ for _ in ()).throw(RuntimeError("连接超时")))
    _wait_done(task.task_id)

    assert calls and calls[0]["text"] == "规划失败：连接超时"


def test_snapshot_write_failure_does_not_change_task_verdict(monkeypatch):
    """快照写失败是 best-effort：结果仍在内存，前端轮询 task 接口照样能拿到。"""
    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(chat_snapshot, "merge_fields", broken)

    task = workflow_plan_task.start("t1", "m1", lambda: {"summary": "ok", "ops": []})
    done = _wait_done(task.task_id)

    assert done.status == "done"
    assert done.plan == {"summary": "ok", "ops": []}


def test_same_placeholder_cannot_be_submitted_twice():
    """同一条占位重复提交要拒绝，否则后写覆盖先写、计划卡错乱。"""
    gate = threading.Event()
    task = workflow_plan_task.start("t1", "m1", lambda: (gate.wait(5), {})[1])
    try:
        with pytest.raises(workflow_plan_task.PlanTaskBusy):
            workflow_plan_task.start("t1", "m1", lambda: {})
    finally:
        gate.set()
        _wait_done(task.task_id)


def test_unknown_task_returns_none_so_caller_can_mark_interrupted():
    """查不到任务（进程重启/超龄）⇒ None：调用方据此如实判中断，不能继续显示"正在编排"。"""
    assert workflow_plan_task.get("nope") is None


def test_running_items_exposes_inflight_plans_for_activity_panel():
    """在跑的任务必须能被后台活动面板列出来（2026-11-29 用户实锤：面板看不到编排中）。"""
    gate = threading.Event()
    task = workflow_plan_task.start(
        "t1", "m1", lambda: (gate.wait(5), {})[1], card_id="card-9",
    )
    try:
        items = workflow_plan_task.running_items()
        assert len(items) == 1
        assert items[0]["thread_id"] == "t1"
        assert items[0]["message_id"] == "m1"
        assert items[0]["task_id"] == task.task_id
    finally:
        gate.set()
        _wait_done(task.task_id)

    # 终态后不再出现在「在跑」列表里，否则面板会一直显示编排中
    assert workflow_plan_task.running_items() == []


def test_placeholder_text_matches_frontend_contract():
    """跨端契约：占位文案必须与前端 WORKFLOW_PLANNING_PLACEHOLDER 逐字一致。"""
    assert workflow_plan_task.PLACEHOLDER_TEXT == "正在编排工作流输入口…"


def test_http_exception_detail_is_readable_not_mojibake(monkeypatch):
    """HTTPException 的中文 detail 必须原样透出，不能变成 `502: ���û...`。

    2026-11-29 实测：`str(HTTPException)` 在 Windows 下会把中文编码坏，
    用户会看到一串问号。所以失败原因要优先取 `.detail`。
    """
    from fastapi import HTTPException

    monkeypatch.setattr(chat_snapshot, "merge_fields", lambda *a, **k: None)

    def boom():
        raise HTTPException(status_code=502, detail="调用对话模型失败：连接超时")

    task = workflow_plan_task.start("t1", "m1", boom)
    done = _wait_done(task.task_id)

    assert done.status == "failed"
    assert done.error == "调用对话模型失败：连接超时"
    assert "\ufffd" not in done.error          # 无替换字符（乱码标志）
    assert "502:" not in done.error            # 不带状态码前缀污染中文
