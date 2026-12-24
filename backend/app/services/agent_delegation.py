"""一次性只读委派：在独立运行中用选定预设处理用户提交的文本。"""

import json
import re
import time
from collections.abc import Iterator
from typing import Any, TypedDict

from app.services import (
    agent_delegation_orchestrator,
    agent_prompt_locales,
    agent_store,
    builtin_agents,
    llm,
    roleplay_turn,
    run_trace,
)
from app.services.agent_contracts import RunContext
from app.services.agent_prompt_locales import AgentPromptLocale
from app.services.agent_task_contracts import (
    AuthorizationLevel,
    DelegationRequest,
    TaskStatus,
    WorkerReport,
    contract_fields,
    delegation_plan_schema,
    public_payload,
    readonly_review_schema,
    readonly_worker_schema,
)


_JSON_FENCE = re.compile(r"^```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\Z", re.IGNORECASE | re.DOTALL)
_JSON_FRAGMENT = re.compile(
    r'(?im)^[ \t]*(?:\{|```[ \t]*json\b)|\{\s*"[^"\n]+"\s*:'
    r'|^[ \t]*\[(?![^\]\r\n]+\](?:\(|\[|:))'
    r'[ \t]*(?:$|[\[\{"\]0-9-]|(?:true|false|null)\b|[^\]\r\n]*$)'
)
_COMPLETE_MODEL_STOPS = {"stop", "end_turn", "stop_sequence"}
_AUTOMATIC_CALL_TIMEOUT_SECONDS = 90.0


class DelegationError(ValueError):
    pass


def is_task_thread(thread_id: str) -> bool:
    return re.fullmatch(r"delegate-[0-9a-f]{32}", thread_id) is not None


def build_request(context: RunContext) -> DelegationRequest:
    locale, _ = agent_prompt_locales.get_prompt_locale(context.output_lang)
    return DelegationRequest(
        task_id=context.thread_id,
        agent_id=context.agent_id,
        objective=context.message,
        evidence=("explicit_user_message",),
        allowed_scope=("readonly_delegation",),
        expected_output_schema=contract_fields()["worker_report"],
        acceptance_criteria=(locale.delegation_messages["acceptance"],),
        language=locale.language,
        authorization_level=AuthorizationLevel.READONLY,
    )


def isolate(context: RunContext) -> RunContext:
    locale, _ = agent_prompt_locales.get_prompt_locale(context.output_lang)
    messages = locale.delegation_messages
    if not is_task_thread(context.thread_id):
        raise DelegationError(messages["invalid_task_id"])
    if not context.message.strip() or context.images or context.image_mask or context.attachments:
        raise DelegationError(messages["invalid_input"])
    agent: dict[str, Any] | None
    if context.agent_id == agent_delegation_orchestrator.AGENT_ID:
        agent = {"name": locale.automatic_messages["name"]}
    else:
        agent = agent_store.get_agent(context.agent_id)
    if not agent or not agent.get("enabled", True):
        raise DelegationError(messages["inactive_agent"])
    request = build_request(context)
    isolated = RunContext(
        thread_id=context.thread_id, message=context.message,
        chat=context.chat, chat_proxy_url=context.chat_proxy_url,
        provider_profile=context.provider_profile, stream_output=context.stream_output,
        output_lang=request.language, agent_id=context.agent_id, agent_cfg=agent,
        forced_route="delegate", cancel_event=context.cancel_event,
    )
    isolated["delegation_request"] = request
    isolated["language_fallback_reason"] = _language_fallback_reason(context)
    return isolated


def _language_fallback_reason(context: RunContext) -> str:
    reason = str(context.get("language_fallback_reason") or "")
    _, locale_fallback = agent_prompt_locales.get_prompt_locale(context.output_lang)
    return reason or ("unsupported_request_language" if locale_fallback else "")


def _runtime_report(
    request: DelegationRequest, locale: AgentPromptLocale, reason: str,
) -> WorkerReport:
    return WorkerReport(
        task_id=request.task_id,
        status=TaskStatus.CANCELLED if reason == "cancelled" else TaskStatus.FAILED,
        summary=locale.delegation_messages[reason],
        remaining_issues=(reason,),
        metadata={"report_source": "runtime", "interrupted": reason == "model_response_incomplete"},
    )


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _report_from_response(request: DelegationRequest, reply: str) -> WorkerReport | str:
    locale, _ = agent_prompt_locales.get_prompt_locale(request.language)
    raw = (reply or "").strip()
    if raw.lower().startswith(("<think>", "<content>")):
        raw = roleplay_turn.visible_body_of(raw)
    if not raw:
        return _runtime_report(request, locale, "model_response_empty")
    fence = _JSON_FENCE.fullmatch(raw)
    try:
        value = json.loads(fence[1] if fence else raw, object_pairs_hook=_unique_json_object)
    except json.JSONDecodeError:
        if not _JSON_FRAGMENT.search(raw):
            return raw
    except (ValueError, RecursionError):
        return _runtime_report(request, locale, "invalid_worker_report")
    else:
        try:
            report = WorkerReport.from_payload(value, task_id=request.task_id)
        except (ValueError, TypeError):
            return _runtime_report(request, locale, "invalid_worker_report")
        return report
    return _runtime_report(request, locale, "invalid_worker_report")


class _ModelOptions(TypedDict, total=False):
    retries: int
    request_stream_usage: bool
    response_format: dict


def _ask_worker(
    context: RunContext, messages: list[dict], *, stage: dict[str, str] | None = None,
    response_format: dict | None = None,
) -> tuple[str, str]:
    """沿用可取消的流式传输，等整份回执收齐后再交付。"""
    finish_reason = ""
    proxy = context.chat_proxy_url.strip()
    automatic = stage is not None
    trace_fields = stage or {}
    deadline = time.monotonic() + _AUTOMATIC_CALL_TIMEOUT_SECONDS

    def should_abort() -> bool:
        return context.cancel_event.is_set() or (automatic and time.monotonic() >= deadline)

    def check_cancel(_delta: str) -> None:
        if should_abort():
            raise llm.StreamAborted()

    def record_usage(usage: dict) -> None:
        run_trace.emit(context, "model.usage", agent="delegate", model=context.chat.model,
                       usage=usage, **trace_fields)

    def record_finish(result: dict) -> None:
        nonlocal finish_reason
        finish_reason = str(result.get("finish_reason") or "").strip().lower()
        run_trace.emit(context, "model.finish", agent="delegate", model=context.chat.model,
                       finish_reason=finish_reason if finish_reason in _COMPLETE_MODEL_STOPS else "incomplete",
                       **trace_fields)

    timeout = None if context.stream_output else (120.0 if proxy else 200.0)
    options: _ModelOptions = {"retries": 1, "request_stream_usage": False} if automatic else {}
    if response_format is not None:
        options["response_format"] = response_format
    if should_abort():
        raise llm.StreamAborted()
    reply = llm.chat_messages_stream(
        context.chat.base_url, context.chat.api_key, context.chat.model, messages,
        temperature=builtin_agents.ANSWER_TEMPERATURE, provider_profile=context.provider_profile,
        proxy=proxy, on_delta=check_cancel, should_abort=should_abort,
        timeout_override=_AUTOMATIC_CALL_TIMEOUT_SECONDS if automatic else timeout,
        on_usage=record_usage, on_finish=record_finish, **options,
    )
    return reply, finish_reason


def _ask_automatic(context: RunContext, system: str, payload: dict) -> object:
    fail = agent_delegation_orchestrator.CallFailure
    phase = payload["phase"]
    task_id = payload["task_id"] if phase == "plan" else payload["task"]["task_id"]
    stage = {"task_id": task_id, "phase": phase}
    try:
        response_format = None
        if llm.local_ollama_endpoint(context.chat.base_url, context.chat.api_key):
            name = {"plan": "delegation_plan", "review": "review_result"}.get(phase, "worker_report")
            if phase == "plan":
                schema = delegation_plan_schema(task_id=task_id)
            elif phase == "review":
                schema = readonly_review_schema(task_id=task_id, criteria=payload["task"]["acceptance_criteria"])
            else:
                schema = readonly_worker_schema(task_id=task_id)
            response_format = {"type": "json_schema", "json_schema": {"name": name, "schema": schema}}
        reply, finish_reason = _ask_worker(context, [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ], stage=stage, response_format=response_format)
    except llm.StreamAborted as exc:
        if context.cancel_event.is_set():
            raise
        raise fail("model_response_incomplete") from exc
    except Exception as exc:  # noqa: BLE001 - 上游错误只记录类型
        run_trace.emit(context, "model.error", agent="delegate", error_type=type(exc).__name__, **stage)
        reason = "model_response_incomplete" if isinstance(exc, llm.StreamInterrupted) and exc.partial else "model_error"
        raise fail(reason) from exc
    raw = reply.strip()
    if raw.lower().startswith(("<think>", "<content>")):
        raw = roleplay_turn.visible_body_of(raw)
    if not raw:
        raise fail("model_response_empty")
    if finish_reason not in _COMPLETE_MODEL_STOPS:
        raise fail("model_response_incomplete")
    fence = _JSON_FENCE.fullmatch(raw)
    try:
        return json.loads(fence[1] if fence else raw, object_pairs_hook=_unique_json_object)
    except RecursionError as exc:
        raise ValueError("model response is too deeply nested") from exc


def _trace_report(
    context: RunContext, request: DelegationRequest, result: WorkerReport | str, status: str,
) -> None:
    if isinstance(result, WorkerReport):
        data = public_payload(result)
        source = result.metadata.get("report_source", "worker_report")
        data["status"] = status
        if result.status in {TaskStatus.PENDING, TaskStatus.RUNNING}:
            data["remaining_issues"] = (*result.remaining_issues, "nonterminal_worker_report")
    else:
        data = {
            "task_id": request.task_id, "status": status, "summary": result,
            "artifacts": [], "files_changed": [], "tests": [], "evidence": [],
            "remaining_issues": [], "handoff": "",
        }
        source = "legacy_text"
    run_trace.emit(context, "delegation.report", **data, report_source=source,
                   review_status="unreviewed", language=request.language,
                   delegated_agent=request.agent_id, authorization=request.authorization_level.value)


def stream(context: RunContext) -> Iterator[dict]:
    agent = context.agent_cfg or {}
    request = context.get("delegation_request")
    if not isinstance(request, DelegationRequest):
        request = build_request(context)
    locale, _ = agent_prompt_locales.get_prompt_locale(request.language)
    messages = locale.delegation_messages
    fallback_reason = _language_fallback_reason(context)
    custom_system = str(agent.get("systemPrompt") or "").strip()
    system = "\n\n".join(filter(None, (custom_system, locale.delegation_system)))
    payload = public_payload(request)
    payload["objective"] = context.message
    yield {"route": "delegate"}
    yield {"trace": messages["started"].format(agent_name=agent.get("name") or messages["agent_name"])}
    run_trace.emit(
        context, "delegation.started", agent="delegate", task_id=request.task_id,
        delegated_agent=request.agent_id, language=request.language,
        language_fallback=bool(fallback_reason), language_fallback_reason=fallback_reason,
        authorization=request.authorization_level.value, allowed_scope=request.allowed_scope,
        dependencies=request.dependencies, acceptance_criteria=request.acceptance_criteria,
    )
    if request.agent_id == agent_delegation_orchestrator.AGENT_ID:
        yield from agent_delegation_orchestrator.stream(
            context, request, locale, lambda system, payload: _ask_automatic(context, system, payload),
        )
        return
    try:
        if context.cancel_event.is_set():
            raise llm.StreamAborted()
        run_trace.emit(context, "model.request", agent="delegate", model=context.chat.model)
        reply, finish_reason = _ask_worker(context, [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ])
        if reply.strip() and finish_reason not in _COMPLETE_MODEL_STOPS:
            result: WorkerReport | str = _runtime_report(request, locale, "model_response_incomplete")
        else:
            result = _report_from_response(request, reply)
    except llm.StreamAborted:
        result = _runtime_report(request, locale, "cancelled")
    except Exception as exc:  # noqa: BLE001 - 传输错误不透传上游正文、凭据或堆栈
        run_trace.emit(context, "model.error", agent="delegate", error_type=type(exc).__name__)
        reason = "model_response_incomplete" if isinstance(exc, llm.StreamInterrupted) and exc.partial else "model_error"
        result = _runtime_report(request, locale, reason)
    if context.cancel_event.is_set():
        result = _runtime_report(request, locale, "cancelled")

    if isinstance(result, str):
        status = "legacy_text"
        text = messages["legacy_text"]
    else:
        status = "interrupted" if result.metadata.get("interrupted") else result.status.value
        if result.status in {TaskStatus.PENDING, TaskStatus.RUNNING}:
            text = messages["nonterminal"]
        elif result.status in {TaskStatus.SUCCEEDED, TaskStatus.CANCELLED}:
            text = messages[status]
        else:
            text = result.summary

    _trace_report(context, request, result, status)
    yield {"trace": text, "detail": f"delegation.{status}"}
    if isinstance(result, str):
        yield {"replace": result}
    elif status == TaskStatus.SUCCEEDED:
        yield {"replace": result.summary}
    elif status in {TaskStatus.CANCELLED, "interrupted"}:
        yield {"interrupted": True}
    else:
        yield {"error": text}
    yield {"done": True}
