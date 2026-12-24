import json
from dataclasses import asdict, fields, replace

import pytest

from app.services.agent_task_contracts import (
    AuthorizationLevel,
    DelegationRequest,
    ReviewResult,
    ReviewStatus,
    TaskStatus,
    WorkerReport,
    contract_fields,
)


def test_delegation_request_normalizes_and_preserves_contract_fields():
    request = DelegationRequest(
        task_id="task-1",
        agent_id="video_director",
        objective="规划一段视频",
        evidence=["正文窗口"],
        allowed_scope=["backend/app/services/video_prompt.py"],
        acceptance_criteria=["每拍有动作和机位"],
        language="EN",
        authorization_level=AuthorizationLevel.READONLY,
    )
    assert request.language == "en"
    assert request.evidence == ("正文窗口",)
    assert request.authorization_level is AuthorizationLevel.READONLY


def test_worker_report_and_review_result_are_structured():
    report = WorkerReport(
        task_id="task-1", status=TaskStatus.SUCCEEDED, summary="完成",
        artifacts=("plan.json",), tests=("pytest tests/test_x.py",), evidence=("trace",),
    )
    review = ReviewResult(
        task_id="task-1", status=ReviewStatus.PASSED,
        criteria=("覆盖正文",), evidence=("测试通过",),
    )
    assert report.status.value == "succeeded"
    assert review.status.value == "passed"
    assert "handoff" in contract_fields()["worker_report"]


@pytest.mark.parametrize("field,value", [
    ("task_id", ""), ("agent_id", "agent id"), ("objective", ""), ("language", "fr"),
])
def test_delegation_request_rejects_invalid_identity_and_language(field, value):
    values = {"task_id": "task-1", "agent_id": "agent", "objective": "目标", "language": "zh"}
    values[field] = value
    with pytest.raises(ValueError):
        DelegationRequest(**values)


def test_worker_report_rejects_unknown_status():
    with pytest.raises(ValueError):
        WorkerReport(task_id="task-1", status="done", summary="完成")


@pytest.mark.parametrize("key,instance", [
    ("delegation_request", DelegationRequest(
        task_id="task-1", agent_id="video_director", objective="编排分镜",
        allowed_scope=("第一段",), evidence=("原文",), dependencies=("task-0",),
        expected_output_schema=("时间轴",), acceptance_criteria=("每拍有出处",),
        parent_task_id="root", language="ja", metadata={"private": "仅供本地使用"},
    )),
    ("worker_report", WorkerReport(
        task_id="task-1", status=TaskStatus.SUCCEEDED, summary="已核实",
        tests=("pytest",), evidence=("镜头表",),
    )),
    ("review_result", ReviewResult(
        task_id="task-1", status=ReviewStatus.PASSED, criteria=("每拍有出处",),
        evidence=("镜头表第 2 行",),
    )),
])
def test_public_contract_round_trips_without_local_metadata(key, instance):
    names = contract_fields()[key]
    assert names == tuple(f.name for f in fields(instance) if f.name != "metadata")
    data = asdict(instance)
    wire = json.dumps({name: data[name] for name in names}, ensure_ascii=False)
    assert "private" not in wire
    restored = type(instance)(**json.loads(wire))
    assert restored == instance
    assert restored.task_id == "task-1"


@pytest.mark.parametrize("field,bad", [
    ("task_id", 1), ("agent_id", True), ("objective", {"instruction": "执行"}),
    ("parent_task_id", None), ("parent_task_id", "root id"),
    ("parent_task_id", " task-1 "), ("dependencies", [" task-1 "]),
    ("dependencies", ["task 2"]), ("dependencies", "task-2"),
    ("authorization_level", "approved"), ("allowed_scope", {"admin": True}),
    ("input_artifacts", [None]), ("evidence", [False]), ("evidence", [" "]),
    ("expected_output_schema", 44), ("acceptance_criteria", None),
])
def test_invalid_or_self_referential_delegation_is_rejected(field, bad):
    request = DelegationRequest(task_id="task-1", agent_id="world", objective="检查事件")
    with pytest.raises(ValueError):
        replace(request, **{field: bad})


@pytest.mark.parametrize("bad", [
    {"evidence": []}, {"evidence": [42]}, {"evidence": ["   "]}, {"evidence": "text"},
    {"evidence": {"trace": 1}}, {"remaining_issues": ["缺镜头"]}, {"remaining_issues": None},
])
def test_invalid_evidence_or_unresolved_issues_prevent_success_and_pass(bad):
    payload = {"task_id": "task-1", "evidence": ["trace-1"], **bad}
    with pytest.raises(ValueError):
        WorkerReport(status="succeeded", summary="完成", **payload)
    with pytest.raises(ValueError):
        ReviewResult(status="passed", criteria=["检查过"], **payload)


def test_review_needs_criteria_and_no_pending_repair_to_pass():
    with pytest.raises(ValueError):
        ReviewResult(task_id="task-1", status="passed", evidence=["trace-1"])
    with pytest.raises(ValueError):
        ReviewResult(task_id="task-1", status="passed", criteria=["第一项"],
                     evidence=["trace-1"], repair_request="还需修复")


def test_non_success_can_report_a_real_blocker_without_fabricating_evidence():
    report = WorkerReport(task_id="task-1", status="blocked", summary="缺少输入",
                          remaining_issues=["缺原文"])
    review = ReviewResult(task_id="task-1", status="blocked", remaining_issues=["缺原文"])
    assert report.status is TaskStatus.BLOCKED and not report.evidence
    assert review.status is ReviewStatus.BLOCKED and not review.evidence
    with pytest.raises(ValueError):
        replace(report, summary=["完成"])
    with pytest.raises(ValueError):
        replace(report, handoff=3)
    with pytest.raises(ValueError):
        replace(review, repair_request={})


@pytest.mark.parametrize("status", [TaskStatus.FAILED, TaskStatus.BLOCKED])
def test_worker_non_success_requires_reason_or_handoff(status):
    with pytest.raises(ValueError):
        WorkerReport(task_id="task-1", status=status, summary="无法完成")
    report = WorkerReport(task_id="task-1", status=status, summary="无法完成",
                          handoff="缺少上游产物")
    assert report.status is status


@pytest.mark.parametrize("status", [ReviewStatus.FAILED, ReviewStatus.BLOCKED])
def test_review_non_success_requires_reason_or_repair(status):
    with pytest.raises(ValueError):
        ReviewResult(task_id="task-1", status=status)
    review = ReviewResult(task_id="task-1", status=status,
                          repair_request="补充测试证据")
    assert review.status is status
