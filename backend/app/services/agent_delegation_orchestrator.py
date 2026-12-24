"""在一次只读委派中编排隔离的推理、实际产物审核和定向返修。"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass, replace
from threading import Lock
from typing import Any

from app.services import llm, run_trace
from app.services.agent_contracts import RunContext
from app.services.agent_prompt_locales import AgentPromptLocale
from app.services.agent_task_contracts import (
    MAX_DELEGATED_TASKS,
    DelegationPlan,
    DelegationRequest,
    PlannedTask,
    ReviewResult,
    ReviewStatus,
    TaskStatus,
    WorkerReport,
    contract_fields,
    contract_schema,
    delegation_plan_schema,
    public_payload,
)


AGENT_ID = "builtin:orchestrator"
MAX_PARALLEL = 2
MAX_CALLS = 1 + MAX_DELEGATED_TASKS * 4  # 计划 + 工作/审核/一次返修/重审
_PROGRESS_POLL_SECONDS = 0.2
_PLAN_SCHEMA = json.dumps(delegation_plan_schema(), separators=(",", ":"))
_WORKER_SCHEMA = json.dumps(contract_schema("worker_report"), separators=(",", ":"))
_REVIEW_SCHEMA = json.dumps(contract_schema("review_result"), separators=(",", ":"))
ModelCall = Callable[[str, dict[str, Any]], object]


class CallFailure(RuntimeError):
    """内部原因键。上游异常正文和候选结果不随异常传播。"""


@dataclass(frozen=True, slots=True)
class TaskOutcome:
    status: TaskStatus
    text: str = ""
    reason: str = ""


class _Run:
    def __init__(
        self, context: RunContext, request: DelegationRequest, locale: AgentPromptLocale,
        ask: ModelCall,
    ) -> None:
        self.context = context
        self.request = request
        self.locale = locale
        self.ask = ask
        self.calls = 0
        self.review_calls = 0
        self.lock = Lock()

    def call(self, phase: str, system: str, *, trace_task_id: str, **payload: Any) -> object:
        with self.lock:
            if self.context.cancel_event.is_set():
                raise llm.StreamAborted()
            if self.calls >= MAX_CALLS:
                raise CallFailure("failed")
            self.calls += 1
            if phase == "review":
                self.review_calls += 1
        run_trace.emit(self.context, "model.request", agent="delegate", phase=phase,
                       task_id=trace_task_id, model=self.context.chat.model)
        result = self.ask(system, {"phase": phase, **payload})
        if self.context.cancel_event.is_set():
            raise llm.StreamAborted()
        return result

    def progress(self, tasks: int, verified: int) -> dict:
        with self.lock:
            calls = self.calls
        run_trace.emit(self.context, "delegation.progress", task_id=self.request.task_id,
                       tasks=tasks, verified=verified, calls=calls, limit=MAX_CALLS)
        return {
            "detail": "delegation.progress",
            "trace": self.locale.automatic_messages["progress"].format(
                tasks=tasks, verified=verified, calls=calls, limit=MAX_CALLS,
            ),
        }

    def review(
        self, task: DelegationRequest, text: str, inputs: dict[str, Any], attempt: int,
    ) -> ReviewResult:
        system = "\n".join((self.locale.automatic_messages["review"], _REVIEW_SCHEMA))
        reason = ""
        try:
            value = self.call(
                "review", system, trace_task_id=task.task_id, **inputs,
                deliverable=text, user_objective=self.context.message,
                expected_output_schema=contract_fields()["review_result"],
            )
            result = ReviewResult.from_payload(value, task_id=task.task_id)
            if result.status is ReviewStatus.PASSED and (
                result.criteria != task.acceptance_criteria
                or len(result.evidence) != len(task.acceptance_criteria)
                or not all(excerpt in text for excerpt in result.evidence)
            ):
                reason = "unverified_review"
        except ValueError:
            reason = "invalid_review"
        if reason:
            result = ReviewResult(
                task.task_id, ReviewStatus.FAILED, remaining_issues=(reason,),
                repair_request=self.locale.automatic_messages["repair"],
            )
        run_trace.emit(
            self.context, "delegation.task_review", task_id=task.task_id,
            status=result.status.value, attempt=attempt, reason=reason,
            criteria_count=len(result.criteria), evidence_count=len(result.evidence),
        )
        return result

    def run_task(self, item: PlannedTask, dependencies: dict[str, str]) -> TaskOutcome:
        task_id = f"{self.request.task_id}/{item.task_id}"
        task = DelegationRequest(
            task_id=task_id, parent_task_id=self.request.task_id,
            agent_id=item.role, objective=item.objective, evidence=item.source_excerpts,
            dependencies=tuple(dependencies), allowed_scope=self.request.allowed_scope,
            expected_output_schema=self.request.expected_output_schema, language=self.request.language,
            acceptance_criteria=item.acceptance_criteria,
        )
        return self.run_candidate(task, item.role, item.source_excerpts, dependencies)

    def run_candidate(
        self, task: DelegationRequest, role: str, source: tuple[str, ...],
        dependencies: dict[str, str], *, candidate: str = "",
    ) -> TaskOutcome:
        delivery_criterion = self.locale.automatic_messages["delivery_criterion"]
        if delivery_criterion not in task.acceptance_criteria:
            task = replace(task, acceptance_criteria=(*task.acceptance_criteria, delivery_criterion))
        inputs = {"task": public_payload(task), "source_excerpts": source, "dependency_outputs": dependencies}
        system = "\n".join((
            self.locale.domain_system_prompts[role], self.locale.automatic_messages["worker"], _WORKER_SCHEMA,
        ))
        revision: dict[str, object] = {}
        reason = ""
        status = TaskStatus.FAILED
        try:
            for attempt in (1, 2):
                if not candidate or revision:
                    payload = {"revision": revision} if revision else {}
                    value = self.call("repair" if revision else "work", system, trace_task_id=task.task_id,
                                      **inputs, **payload)
                    report = WorkerReport.from_payload(value, task_id=task.task_id)
                    if report.artifacts or report.files_changed or report.tests:
                        reason = "external_execution_claim"
                        break
                    if report.status is not TaskStatus.SUCCEEDED:
                        status = TaskStatus.BLOCKED if report.status is TaskStatus.BLOCKED else TaskStatus.FAILED
                        reason = "worker_" + report.status.value
                        break
                    candidate = report.summary
                review = self.review(task, candidate, inputs, attempt)
                if review.status is ReviewStatus.PASSED:
                    return TaskOutcome(TaskStatus.SUCCEEDED, candidate)
                if review.status is ReviewStatus.BLOCKED:
                    status = TaskStatus.BLOCKED
                    reason = "review_blocked"
                    break
                reason = "review_failed"
                revision = {
                    "deliverable": candidate, "remaining_issues": review.remaining_issues,
                    "repair_request": review.repair_request,
                }
        except ValueError:
            reason = "invalid_worker_report"
        except CallFailure as exc:
            reason = str(exc)
        except llm.StreamAborted:
            status = TaskStatus.CANCELLED
            reason = "cancelled"
        run_trace.emit(self.context, "delegation.task_incomplete", task_id=task.task_id,
                       status=status.value, reason=reason)
        return TaskOutcome(status, reason=reason)

    def run_graph(
        self, plan: DelegationPlan, outcomes: dict[str, TaskOutcome],
    ) -> Iterator[dict]:
        waiting = {task.task_id: task for task in plan.tasks}
        running: dict[Future[TaskOutcome], str] = {}
        calls = self.calls
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL, thread_name_prefix="delegate") as pool:
            while (waiting or running) and not self.context.cancel_event.is_set():
                for identity, task in tuple(waiting.items()):
                    if not all(dep in outcomes for dep in task.dependencies):
                        continue
                    if any(outcomes[dep].status is not TaskStatus.SUCCEEDED for dep in task.dependencies):
                        del waiting[identity]
                        outcomes[identity] = TaskOutcome(TaskStatus.BLOCKED)
                        run_trace.emit(self.context, "delegation.task_incomplete",
                                       task_id=f"{self.request.task_id}/{identity}",
                                       status=TaskStatus.BLOCKED.value, reason="dependency_not_approved")
                    elif len(running) < MAX_PARALLEL:
                        del waiting[identity]
                        deps = {
                            f"{self.request.task_id}/{dep}": outcomes[dep].text
                            for dep in task.dependencies
                        }
                        future = pool.submit(copy_context().run, self.run_task, task, deps)
                        running[future] = identity
                if not running:
                    continue  # 计划已验无环。下一轮处理刚阻塞任务的后代。
                done, _ = wait(running, timeout=_PROGRESS_POLL_SECONDS, return_when=FIRST_COMPLETED)
                for future in done:
                    outcomes[running.pop(future)] = future.result()
                with self.lock:
                    current_calls = self.calls
                if done or current_calls != calls:
                    calls = current_calls
                    verified = sum(item.status is TaskStatus.SUCCEEDED for item in outcomes.values())
                    yield self.progress(len(plan.tasks), verified)
        # 取消让所有在途传输退出。保留取消前同时完成的独立审核结果。
        for future, identity in running.items():
            outcomes[identity] = future.result()


def stream(
    context: RunContext, request: DelegationRequest, locale: AgentPromptLocale, ask: ModelCall,
) -> Iterator[dict]:
    run = _Run(context, request, locale, ask)
    messages = locale.automatic_messages
    statuses: dict[str, TaskOutcome] = {}
    selected: list[str] = []
    verified_count = 0
    status = "failed"
    reason = "failed"
    text = ""
    try:
        direct_example = json.dumps({
            "task_id": request.task_id, "tasks": [], "output_ids": [],
            "direct_answer": messages["direct_example"], "blocked_reason": "",
        }, ensure_ascii=False)
        payload = run.call(
            "plan", "\n".join((messages["plan"], direct_example, _PLAN_SCHEMA)),
            trace_task_id=request.task_id, task_id=request.task_id,
            objective=context.message, language=request.language,
        )
        try:
            plan = DelegationPlan.from_payload(payload, task_id=request.task_id, source=context.message)
        except ValueError as exc:
            raise CallFailure("invalid_plan") from exc
        if plan.blocked_reason:
            status, reason, text = "blocked", "missing_permission_or_input", plan.blocked_reason
        elif plan.direct_answer:
            yield run.progress(1, 0)
            result = run.run_candidate(request, "review", (context.message,), {}, candidate=plan.direct_answer)
            verified_count = int(result.status is TaskStatus.SUCCEEDED)
            yield run.progress(1, verified_count)
            if verified_count:
                status, reason, text = "succeeded", "", result.text
            elif result.status is TaskStatus.BLOCKED:
                status, reason = "blocked", "missing_permission_or_input"
            else:
                reason = result.reason
                if reason == "model_response_incomplete":
                    status = "interrupted"
        else:
            yield run.progress(len(plan.tasks), 0)
            yield from run.run_graph(plan, statuses)
            verified = {identity: result.text for identity, result in statuses.items()
                        if result.status is TaskStatus.SUCCEEDED}
            verified_count = len(verified)
            selected = [verified[identity] for identity in plan.output_ids if identity in verified]
            if verified_count == len(plan.tasks):
                status, reason = "succeeded", ""
                text = "\n\n".join(selected)
            elif any(item.status is TaskStatus.BLOCKED for item in statuses.values()) and all(
                item.status in {TaskStatus.BLOCKED, TaskStatus.SUCCEEDED} for item in statuses.values()
            ):
                status, reason = "blocked", "missing_permission_or_input"
    except llm.StreamAborted:
        status, reason = "cancelled", "cancelled"
    except CallFailure as exc:
        reason = str(exc)
        if reason == "model_response_incomplete":
            status = "interrupted"
    except ValueError:
        reason = "invalid_plan"
    if status in {"failed", "blocked"}:
        for part in selected:
            if context.cancel_event.is_set():
                break
            yield {"detail": "delegation.partial_result", "trace": part}
    if context.cancel_event.is_set():
        status, reason = "cancelled", "cancelled"

    review_status = "unreviewed"
    if status == "succeeded":
        review_status = "passed"
    elif run.review_calls and status in {"failed", "blocked"}:
        review_status = status
    run_trace.emit(
        context, "delegation.report", task_id=request.task_id, status=status,
        report_source="orchestrator", review_status=review_status,
        reason=reason, language=request.language, delegated_agent=request.agent_id,
        authorization=request.authorization_level.value, calls=run.calls, verified_count=verified_count,
    )
    if status == "succeeded":
        yield {"detail": "delegation.succeeded", "trace": messages["passed"]}
        yield {"replace": text}
    elif status in {"cancelled", "interrupted"}:
        yield {"detail": f"delegation.{status}", "trace": locale.delegation_messages[reason]}
        yield {"interrupted": True}
    else:
        if status == "blocked":
            text = text or locale.failure_messages["blocked"]
        else:
            text = messages.get(reason) or locale.delegation_messages.get(reason) or messages["failed"]
        yield {"detail": f"delegation.{status}", "trace": text}
        yield {"error": text}
    yield {"done": True}
