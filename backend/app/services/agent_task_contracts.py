"""总控委派、子任务回执和项目审核的纯数据合同。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, fields
from enum import StrEnum
from typing import Any, Mapping, get_origin, get_type_hints

from app.services.output_lang import DEFAULT_OUTPUT_LANG, OUTPUT_LANGS


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class ReviewStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"


class AuthorizationLevel(StrEnum):
    """请求涉及的操作级别。它不签发权限，执行时仍需检查授权和能力租约。"""

    READONLY = "readonly"
    LOW_RISK_INTERNAL = "low_risk_internal"
    STRUCTURAL_CHANGE = "structural_change"
    PERSISTENT_DATA = "persistent_data"
    DELETE_OR_MIGRATE = "delete_or_migrate"
    EXTERNAL_OPERATION = "external_operation"


def _text(value: object, field_name: str, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    result = value.strip()
    if required and not result:
        raise ValueError(f"{field_name} cannot be empty")
    return result


def _items(value: object, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field_name} must be an array of strings")
    return tuple(_text(item, field_name) for item in value)


def _task_id(value: object, field_name: str, *, required: bool = True) -> str:
    result = _text(value, field_name, required=required)
    if any(char.isspace() for char in result):
        raise ValueError(f"{field_name} cannot contain whitespace")
    return result


def _check_success(evidence: tuple[str, ...], remaining_issues: tuple[str, ...]) -> None:
    if not evidence:
        raise ValueError("success requires evidence")
    if remaining_issues:
        raise ValueError("success conflicts with remaining_issues")


def _check_non_success(
    status: TaskStatus | ReviewStatus,
    remaining_issues: tuple[str, ...],
    repair_request: str = "",
) -> None:
    if status in {TaskStatus.FAILED, TaskStatus.BLOCKED, ReviewStatus.FAILED,
                  ReviewStatus.BLOCKED} and not (remaining_issues or repair_request):
        raise ValueError("failed or blocked results require a reason or repair request")


@dataclass(frozen=True)
class DelegationRequest:
    """总控发给一个领域会话的任务载荷。"""

    task_id: str
    agent_id: str
    objective: str
    evidence: tuple[str, ...] = ()
    allowed_scope: tuple[str, ...] = ()
    input_artifacts: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    expected_output_schema: tuple[str, ...] = ()
    acceptance_criteria: tuple[str, ...] = ()
    language: str = DEFAULT_OUTPUT_LANG
    authorization_level: AuthorizationLevel = AuthorizationLevel.READONLY
    parent_task_id: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_id", _task_id(self.task_id, "task_id"))
        object.__setattr__(self, "agent_id", _task_id(self.agent_id, "agent_id"))
        object.__setattr__(self, "objective", _text(self.objective, "objective"))
        for field_name in (
            "evidence", "allowed_scope", "input_artifacts",
            "expected_output_schema", "acceptance_criteria",
        ):
            object.__setattr__(self, field_name, _items(getattr(self, field_name), field_name))
        language = _text(self.language, "language").lower()
        if language not in OUTPUT_LANGS:
            raise ValueError(f"unsupported language: {language}")
        object.__setattr__(self, "language", language)
        object.__setattr__(self, "authorization_level", AuthorizationLevel(self.authorization_level))
        parent = _task_id(self.parent_task_id, "parent_task_id", required=False)
        dependencies = _items(self.dependencies, "dependencies")
        for dependency in dependencies:
            _task_id(dependency, "dependencies")
        if self.task_id == parent or self.task_id in dependencies:
            raise ValueError("a task cannot be its own parent or dependency")
        object.__setattr__(self, "parent_task_id", parent)
        object.__setattr__(self, "dependencies", dependencies)
        if not isinstance(self.metadata, Mapping):
            raise ValueError("metadata must be a mapping")


@dataclass(frozen=True)
class WorkerReport:
    """领域会话返回给总控的结构化回执。"""

    task_id: str
    status: TaskStatus
    summary: str
    artifacts: tuple[str, ...] = ()
    files_changed: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    remaining_issues: tuple[str, ...] = ()
    handoff: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_payload(cls, value: object, *, task_id: str) -> WorkerReport:
        """验证模型回执的完整公开字段和原样任务编号。"""
        if not isinstance(value, dict) or value.keys() != set(contract_fields()["worker_report"]):
            raise ValueError("worker report fields do not match the public contract")
        if value["task_id"] != task_id:
            raise ValueError("worker report task_id does not match the request")
        return cls(**value)

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_id", _task_id(self.task_id, "task_id"))
        object.__setattr__(self, "status", TaskStatus(self.status))
        object.__setattr__(self, "summary", _text(self.summary, "summary"))
        for field_name in (
            "artifacts", "files_changed", "tests", "evidence", "remaining_issues",
        ):
            object.__setattr__(self, field_name, _items(getattr(self, field_name), field_name))
        object.__setattr__(self, "handoff", _text(self.handoff, "handoff", required=False))
        if self.status is TaskStatus.SUCCEEDED:
            _check_success(self.evidence, self.remaining_issues)
        else:
            _check_non_success(self.status, self.remaining_issues, self.handoff)
        if not isinstance(self.metadata, Mapping):
            raise ValueError("metadata must be a mapping")


@dataclass(frozen=True)
class ReviewResult:
    """项目审核智能体对一个子任务的审核结果。"""

    task_id: str
    status: ReviewStatus
    criteria: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    remaining_issues: tuple[str, ...] = ()
    repair_request: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_payload(cls, value: object, *, task_id: str) -> ReviewResult:
        if not isinstance(value, dict) or value.keys() != set(contract_fields()["review_result"]):
            raise ValueError("review result fields do not match the public contract")
        if value["task_id"] != task_id:
            raise ValueError("review result task_id does not match the request")
        return cls(**value)

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_id", _task_id(self.task_id, "task_id"))
        object.__setattr__(self, "status", ReviewStatus(self.status))
        for field_name in ("criteria", "evidence", "remaining_issues"):
            object.__setattr__(self, field_name, _items(getattr(self, field_name), field_name))
        repair = _text(self.repair_request, "repair_request", required=False)
        object.__setattr__(self, "repair_request", repair)
        if self.status is ReviewStatus.PASSED:
            _check_success(self.evidence, self.remaining_issues)
            if not self.criteria or repair:
                raise ValueError("a pass requires reviewed criteria and no repair_request")
        else:
            _check_non_success(self.status, self.remaining_issues, repair)
        if not isinstance(self.metadata, Mapping):
            raise ValueError("metadata must be a mapping")


_CONTRACTS = {
    "delegation_request": DelegationRequest,
    "worker_report": WorkerReport,
    "review_result": ReviewResult,
}


def _public_fields(model: type[DelegationRequest | WorkerReport | ReviewResult]) -> tuple[str, ...]:
    return tuple(item.name for item in fields(model) if item.name != "metadata")


def contract_fields() -> dict[str, tuple[str, ...]]:
    """只向模型公开业务字段。metadata 留在本地，不能作为授权或证据。"""
    return {key: _public_fields(model) for key, model in _CONTRACTS.items()}


def public_payload(value: DelegationRequest | WorkerReport | ReviewResult) -> dict[str, Any]:
    return {name: getattr(value, name) for name in _public_fields(type(value))}


def contract_schema(key: str) -> dict[str, Any]:
    """为各语言生成相同的 JSON 结构。成功条件与依赖关系由数据类核对。"""
    types = get_type_hints(_CONTRACTS[key])
    properties: dict[str, dict[str, Any]] = {}
    for name in contract_fields()[key]:
        annotation = types[name]
        if get_origin(annotation) is tuple:
            properties[name] = {"type": "array", "items": {"type": "string"}}
        elif name == "language":
            properties[name] = {"type": "string", "enum": list(OUTPUT_LANGS)}
        elif annotation is str:
            properties[name] = {"type": "string"}
        elif issubclass(annotation, StrEnum):
            properties[name] = {"type": "string", "enum": [item.value for item in annotation]}
        else:
            raise TypeError(f"unsupported contract field: {name}")
    return {
        "type": "object", "properties": properties, "required": list(properties),
        "additionalProperties": False,
    }


MAX_DELEGATED_TASKS = 3
READONLY_ROLES = ("roleplay", "world", "judge", "recall", "curator", "video_director", "review")
_LOCAL_ID = r"[a-z][a-z0-9_-]{0,31}"


def _object_schema(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object", "properties": properties, "required": list(properties),
        "additionalProperties": False,
    }


def readonly_worker_schema(*, task_id: str) -> dict[str, Any]:
    schema = contract_schema("worker_report")
    properties = schema["properties"]
    properties["task_id"]["enum"] = [task_id]
    for field_name in ("artifacts", "files_changed", "tests"):
        properties[field_name]["maxItems"] = 0
    return schema


def readonly_review_schema(*, task_id: str, criteria: tuple[str, ...]) -> dict[str, Any]:
    properties = contract_schema("review_result")["properties"]
    properties["task_id"]["enum"] = [task_id]
    properties["criteria"]["items"]["enum"] = list(criteria)
    count = {"minItems": len(criteria), "maxItems": len(criteria)}
    # 审核员仍需独立判断并选取引文。这里只约束通过时的字段形状和数量。
    return {"oneOf": [
        _object_schema({
            **properties,
            "status": {"type": "string", "enum": [ReviewStatus.PASSED.value]},
            "criteria": {**properties["criteria"], **count},
            "evidence": {**properties["evidence"], **count},
            "remaining_issues": {**properties["remaining_issues"], "maxItems": 0},
            "repair_request": {"type": "string", "enum": [""]},
        }),
        _object_schema({
            **properties,
            "status": {"type": "string", "enum": [ReviewStatus.FAILED.value, ReviewStatus.BLOCKED.value]},
        }),
    ]}


def delegation_plan_schema(*, task_id: str = "") -> dict[str, Any]:
    text = {"type": "string"}
    identity = {"type": "string", "pattern": f"^{_LOCAL_ID}$"}
    identities = {"type": "array", "items": identity, "uniqueItems": True}
    task = _object_schema({
        "task_id": identity,
        "role": {"type": "string", "enum": list(READONLY_ROLES)},
        "objective": text,
        "dependencies": identities,
        "source_excerpts": {"type": "array", "items": text},
        "acceptance_criteria": {"type": "array", "items": text, "minItems": 1, "uniqueItems": True},
    })
    properties: dict[str, Any] = {
        "task_id": text,
        "tasks": {"type": "array", "items": task, "maxItems": MAX_DELEGATED_TASKS},
        "output_ids": identities,
        "direct_answer": text,
        "blocked_reason": text,
    }
    if not task_id:
        return _object_schema(properties)

    # 约束模型只能写出一种计划形态。任务闭包、角色和逐字引用仍由运行时检查。
    base = {**properties, "task_id": {"type": "string", "enum": [task_id]}}
    empty_text = {"type": "string", "enum": [""]}
    nonempty_text = {"type": "string", "minLength": 1}
    empty_array = {"type": "array", "maxItems": 0}
    no_tasks = {**base, "tasks": empty_array, "output_ids": empty_array}
    return {"oneOf": [
        _object_schema({**no_tasks, "direct_answer": nonempty_text, "blocked_reason": empty_text}),
        _object_schema({
            **base,
            "tasks": {**properties["tasks"], "minItems": 1},
            "output_ids": {**identities, "minItems": 1},
            "direct_answer": empty_text, "blocked_reason": empty_text,
        }),
        _object_schema({**no_tasks, "direct_answer": empty_text, "blocked_reason": nonempty_text}),
    ]}


def _plan_ids(value: object, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or re.fullmatch(_LOCAL_ID, item) is None for item in value
    ):
        raise ValueError(f"{field_name} must be an array of local task IDs")
    if len(value) != len(set(value)):
        raise ValueError(f"{field_name} contains duplicate IDs")
    return tuple(value)


@dataclass(frozen=True, slots=True)
class PlannedTask:
    task_id: str
    role: str
    objective: str
    dependencies: tuple[str, ...]
    source_excerpts: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DelegationPlan:
    tasks: tuple[PlannedTask, ...]
    output_ids: tuple[str, ...]
    direct_answer: str
    blocked_reason: str

    @classmethod
    def from_payload(cls, value: object, *, task_id: str, source: str) -> DelegationPlan:
        schema = delegation_plan_schema()
        if not isinstance(value, dict) or value.keys() != set(schema["required"]):
            raise ValueError("plan fields do not match the public contract")
        if value["task_id"] != task_id:
            raise ValueError("plan task_id does not match the request")
        tasks = value["tasks"]
        if not isinstance(tasks, list) or len(tasks) > MAX_DELEGATED_TASKS:
            raise ValueError("invalid number of tasks")
        required = set(schema["properties"]["tasks"]["items"]["required"])
        planned: list[PlannedTask] = []
        for task in tasks:
            if not isinstance(task, dict) or task.keys() != required:
                raise ValueError("task fields do not match the public contract")
            local_id, = _plan_ids([task["task_id"]], "task_id")
            role = task["role"]
            if role not in READONLY_ROLES:
                raise ValueError("invalid read-only role")
            snippets = _items(task["source_excerpts"], "source_excerpts")
            if any(snippet not in source for snippet in snippets):
                raise ValueError("source excerpt does not occur in the user input")
            criteria = _items(task["acceptance_criteria"], "acceptance_criteria")
            if not criteria or len(criteria) != len(set(criteria)):
                raise ValueError("each task requires distinct acceptance criteria")
            planned.append(PlannedTask(
                local_id, role, _text(task["objective"], "objective"),
                _plan_ids(task["dependencies"], "dependencies"), snippets, criteria,
            ))

        ids = {task.task_id for task in planned}
        output_ids = _plan_ids(value["output_ids"], "output_ids")
        if len(ids) != len(planned) or not ids.issuperset(output_ids):
            raise ValueError("duplicate task or unknown output")
        known: set[str] = set()
        while known != ids:
            ready = {
                task.task_id for task in planned
                if task.task_id not in known and known.issuperset(task.dependencies)
            }
            if not ready:
                raise ValueError("cycle or unknown dependency")
            known.update(ready)

        direct = _text(value["direct_answer"], "direct_answer", required=False)
        blocked = _text(value["blocked_reason"], "blocked_reason", required=False)
        if (
            (planned and not output_ids)
            or sum(map(bool, (blocked, direct, planned))) != 1
            or task_id in {direct, blocked}
        ):
            raise ValueError("plan requires exactly one of a blocked reason, direct answer, or task graph")
        return cls(tuple(planned), output_ids, direct, blocked)
