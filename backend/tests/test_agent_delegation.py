import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.ai_agent import router
from app.services import agent_delegation, agent_runner, agent_store, run_trace, thread_admission
from app.services import llm, repo_meta
from app.services.agent_contracts import RunContext
from app.services.agent_task_contracts import TaskStatus, contract_fields


TASK_ID = "delegate-" + "a" * 32
SECRET = "sk-" + "fake-delegation-secret-only"


def _worker_report(**overrides):
    return {
        "task_id": TASK_ID,
        "status": "succeeded",
        "summary": "The answer",
        "artifacts": ["draft.txt"],
        "files_changed": [],
        "tests": ["read back the draft"],
        "evidence": ["line 2 of the submitted text"],
        "remaining_issues": [],
        "handoff": "",
        **overrides,
    }


@pytest.fixture
def traced_delegation(monkeypatch, tmp_path):
    trace_file = tmp_path / "trace.jsonl"
    monkeypatch.setattr(run_trace, "TRACE_FILE", trace_file)
    monkeypatch.setattr(run_trace, "ENABLED", True)
    monkeypatch.setattr(repo_meta, "load_user_state", lambda: {"settings": {"genLang": "en"}})
    monkeypatch.setattr(agent_store, "get_agent", lambda agent_id: {"name": "Review"})
    app = FastAPI()
    app.include_router(router, prefix="/api/ai")
    with TestClient(app) as client:
        yield client, trace_file


def _request(client, **overrides):
    return client.post("/api/ai/multi-agent", json={
        "forced_route": "delegate", "thread_id": TASK_ID, "agent_id": "review",
        "message": "Inspect this text.", "model": "local-test", "output_lang": "en",
        "stream_output": True, **overrides,
    })


def _frames(response):
    assert response.status_code == 200
    frames = [line.removeprefix("data: ") for line in response.text.splitlines() if line.startswith("data: ")]
    assert frames[-1] == "[DONE]"
    return [json.loads(frame) for frame in frames[:-1]]


def _trace_events(trace_file, event):
    records = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").splitlines()]
    return [entry for entry in records if entry["event"] == event]


def _terminal_report(trace_file):
    [record] = _trace_events(trace_file, "delegation.report")
    assert record["thread_id"] == record["data"]["task_id"] == TASK_ID
    [started] = _trace_events(trace_file, "delegation.started")
    assert record["turn_id"] == started["turn_id"]
    return record["data"]


def _model_reply(monkeypatch, reply, *, finish_reason="stop"):
    messages_seen = []

    def answer(base, key, model, messages, *, on_delta, on_finish=None, **kwargs):
        messages_seen.append(messages)
        if reply:
            midpoint = len(reply) // 2
            on_delta(reply[:midpoint])
            on_delta(reply[midpoint:])
        if on_finish:
            on_finish({"finish_reason": finish_reason})
        return reply

    monkeypatch.setattr(llm, "chat_messages_stream", answer)
    return messages_seen


def test_streamed_delegation_delivers_only_summary_and_records_unreviewed_evidence(
    traced_delegation, monkeypatch,
):
    client, trace_file = traced_delegation
    payload = _worker_report(
        artifacts=[f"draft.txt {SECRET}"], files_changed=[f"claimed.txt {SECRET}"],
        tests=[f"readback {SECRET}"], evidence=[f"submitted line {SECRET}"],
        handoff=f"verify the draft {SECRET}",
    )
    seen = _model_reply(monkeypatch, "```json\n" + json.dumps(payload) + "\n```")
    response = _request(client, repo_id="unrelated-story", history=[{"role": "user", "content": "old story"}])
    events = _frames(response)
    assert [event["type"] for event in events] == ["route", "trace", "trace", "replace"]
    assert events[-2]["data"]["detail"] == "delegation.succeeded"
    assert events[-1]["data"] == {"text": payload["summary"]}
    [messages] = seen
    assert [message["role"] for message in messages] == ["system", "user"]
    task = json.loads(messages[1]["content"])
    assert tuple(task) == contract_fields()["delegation_request"]
    assert task["task_id"] == TASK_ID
    assert task["objective"] == "Inspect this text."
    assert task["authorization_level"] == "readonly"
    assert task["allowed_scope"] == ["readonly_delegation"]
    assert task["language"] == "en"
    assert task["dependencies"] == task["input_artifacts"] == []
    assert task["acceptance_criteria"]
    assert task["expected_output_schema"] == list(contract_fields()["worker_report"])
    assert "old story" not in str(messages)
    report = _terminal_report(trace_file)
    assert report["status"] == "succeeded"
    assert report["report_source"] == "worker_report"
    assert report["review_status"] == "unreviewed"
    for field in ("artifacts", "files_changed", "tests", "evidence"):
        assert report[field] == [payload[field][0].replace(SECRET, "[sk-redacted]")]
    assert report["handoff"] == "verify the draft [sk-redacted]"
    assert SECRET not in trace_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("reply", [
    json.dumps(_worker_report(task_id="delegate-" + "b" * 32)),
    json.dumps(_worker_report(task_id=" " + TASK_ID)),
    json.dumps({key: val for key, val in _worker_report().items() if key != "task_id"}),
    json.dumps({key: val for key, val in _worker_report().items() if key != "tests"}),
    json.dumps(_worker_report(status="done")),
    json.dumps(_worker_report(status=[])),
    json.dumps(_worker_report(metadata={"review_status": "passed"})),
    json.dumps(_worker_report())[:-1],
    "```json\n" + json.dumps(_worker_report()),
    json.dumps([_worker_report()]),
    '["incomplete',
    "The result follows:\n" + json.dumps(_worker_report()),
    json.dumps(_worker_report())[:-1] + ',"task_id":"' + TASK_ID + '"}',
])
def test_invalid_streamed_receipt_is_never_delivered(traced_delegation, monkeypatch, reply):
    client, trace_file = traced_delegation
    _model_reply(monkeypatch, reply)
    response = _request(client)
    events = _frames(response)
    assert [event["type"] for event in events] == ["route", "trace", "trace", "error"]
    assert events[-2]["data"]["detail"] == "delegation.failed"
    assert "The answer" not in response.text
    report = _terminal_report(trace_file)
    assert report["status"] == "failed"
    assert report["report_source"] == "runtime"
    assert report["evidence"] == []


@pytest.mark.parametrize(("reply", "finish_reason"), [
    (json.dumps(_worker_report()), "length"),
    ("Legacy answer that was cut off", "length"),
    ("Legacy answer with no upstream terminal marker", ""),
])
def test_incomplete_upstream_response_is_interrupted(traced_delegation, monkeypatch, reply, finish_reason):
    client, trace_file = traced_delegation
    _model_reply(monkeypatch, reply, finish_reason=finish_reason)
    response = _request(client)
    events = _frames(response)
    assert [event["type"] for event in events] == ["route", "trace", "trace", "interrupted"]
    assert events[-2]["data"]["detail"] == "delegation.interrupted"
    assert reply not in response.text
    assert _terminal_report(trace_file)["status"] == "interrupted"


@pytest.mark.parametrize("partial", ["", "private partial output"])
def test_model_transport_failure_distinguishes_interruption(traced_delegation, monkeypatch, partial):
    client, trace_file = traced_delegation

    def answer(*args, **kwargs):
        raise llm.StreamInterrupted(f"private exception {SECRET}", partial)

    monkeypatch.setattr(llm, "chat_messages_stream", answer)
    response = _request(client)
    events = _frames(response)
    status, event_type = ("interrupted", "interrupted") if partial else ("failed", "error")
    assert [event["type"] for event in events] == ["route", "trace", "trace", event_type]
    assert events[-2]["data"]["detail"] == f"delegation.{status}"
    assert _terminal_report(trace_file)["status"] == status
    assert "private" not in response.text + trace_file.read_text(encoding="utf-8")


def test_legacy_response_is_delivered_as_unreviewed_text(traced_delegation, monkeypatch):
    client, trace_file = traced_delegation
    reply = "[说明]\n[1](https://example.test/ref)\nLegacy answer"
    _model_reply(monkeypatch, reply)
    events = _frames(_request(client))
    assert [event["type"] for event in events] == ["route", "trace", "trace", "replace"]
    assert events[-2]["data"]["detail"] == "delegation.legacy_text"
    assert events[-1]["data"] == {"text": reply}
    report = _terminal_report(trace_file)
    assert report["status"] == "legacy_text"
    assert report["review_status"] == "unreviewed"
    assert report["evidence"] == []


def test_valid_report_summary_preserves_bracket_heading_and_markdown_link(traced_delegation, monkeypatch):
    client, trace_file = traced_delegation
    summary = "[说明]\n[1](https://example.test/ref)"
    _model_reply(monkeypatch, json.dumps(_worker_report(summary=summary)))
    events = _frames(_request(client))
    assert events[-1]["type"] == "replace"
    assert events[-1]["data"] == {"text": summary}
    assert _terminal_report(trace_file)["summary"] == summary


@pytest.mark.parametrize(("status", "event_type"), [
    ("pending", "error"), ("running", "error"), ("failed", "error"), ("blocked", "error"),
    ("cancelled", "interrupted"),
])
def test_non_success_worker_receipt_has_no_replace(traced_delegation, monkeypatch, status, event_type):
    client, trace_file = traced_delegation
    _model_reply(monkeypatch, json.dumps(_worker_report(status=status, remaining_issues=["missing input"])))
    events = _frames(_request(client))
    assert [event["type"] for event in events] == ["route", "trace", "trace", event_type]
    assert events[-2]["data"]["detail"] == f"delegation.{status}"
    report = _terminal_report(trace_file)
    if status in {"pending", "running"}:
        assert report["status"] == status
        assert report["remaining_issues"] == ["missing input", "nonterminal_worker_report"]
    else:
        assert report["status"] == status


@pytest.mark.parametrize(("language", "instruction", "empty_word", "error_word", "cancel_word"), [
    ("zh", "简体中文", "未返回结果", "调用失败", "已取消"),
    ("en", "in English", "returned no result", "model request failed", "cancelled"),
    ("ja", "日本語", "結果が返りませんでした", "モデルの呼び出しに失敗", "キャンセル"),
    ("ko", "한국어", "결과를 반환하지 않았습니다", "모델 호출에 실패", "취소"),
])
@pytest.mark.parametrize("outcome", ["empty", "exception", "cancelled", "interrupted"])
def test_delegation_uses_localized_system_and_terminal_message(
    traced_delegation, monkeypatch, language, instruction, empty_word, error_word, cancel_word, outcome,
):
    client, trace_file = traced_delegation
    seen = []

    def answer(base, key, model, messages, **kwargs):
        seen.append(messages[0]["content"])
        if outcome == "exception":
            raise RuntimeError(f"private upstream exception {SECRET}")
        if outcome == "cancelled":
            raise llm.StreamAborted("private upstream cancellation")
        if outcome == "interrupted":
            raise llm.StreamInterrupted("private upstream interruption", "private upstream delta")
        return ""

    monkeypatch.setattr(llm, "chat_messages_stream", answer)
    response = _request(client, output_lang=language)
    events = _frames(response)
    [system] = seen
    assert instruction in system
    assert "请用简洁中文回答" not in system
    if outcome == "cancelled":
        assert [event["type"] for event in events] == ["route", "trace", "trace", "interrupted"]
        assert cancel_word in events[-2]["data"]["text"]
    elif outcome == "interrupted":
        assert [event["type"] for event in events] == ["route", "trace", "trace", "interrupted"]
        locale, _ = agent_delegation.agent_prompt_locales.get_prompt_locale(language)
        assert events[-2]["data"]["text"] == locale.delegation_messages["model_response_incomplete"]
    else:
        assert [event["type"] for event in events] == ["route", "trace", "trace", "error"]
        assert (empty_word if outcome == "empty" else error_word) in events[-1]["data"]["message"]
    report = _terminal_report(trace_file)
    status = outcome if outcome in ("cancelled", "interrupted") else "failed"
    assert report["status"] == status
    assert events[-2]["data"]["detail"] == f"delegation.{status}"
    assert report["language"] == language
    assert report["remaining_issues"]
    assert "private upstream" not in response.text + trace_file.read_text(encoding="utf-8")


def test_invalid_request_language_falls_back_to_state_and_records_reason(traced_delegation, monkeypatch):
    client, trace_file = traced_delegation
    seen = _model_reply(monkeypatch, "")
    events = _frames(_request(client, output_lang="fr"))
    [started] = _trace_events(trace_file, "delegation.started")
    assert started["data"]["language_fallback"] is True
    assert started["data"]["language_fallback_reason"] == "unsupported_request_language"
    assert started["data"]["language"] == "en"
    assert "in English" in seen[0][0]["content"]
    assert "returned no result" in events[-1]["data"]["message"]


@pytest.mark.parametrize(("language", "identity", "input_message", "agent"), [
    ("zh", "独立任务编号", "直接输入任务", "已启用的自定义智能体"),
    ("en", "a separate task ID", "directly as text", "an enabled custom agent"),
    ("ja", "専用のタスク ID", "テキストで直接入力", "有効なカスタムエージェント"),
    ("ko", "별도의 작업 ID", "텍스트로 직접 입력", "활성화된 사용자 지정 에이전트"),
])
def test_invalid_delegation_input_uses_effective_language(
    traced_delegation, monkeypatch, language, identity, input_message, agent,
):
    client, trace_file = traced_delegation
    monkeypatch.setattr(agent_store, "get_agent", lambda agent_id: {"enabled": agent_id != "disabled"})
    for overrides, message in (
        ({"thread_id": "story-thread"}, identity),
        ({"message": " "}, input_message),
        ({"images": ["example.png"]}, input_message),
        ({"image_mask": {"image": "", "mask": "mask.png"}}, input_message),
        ({"agent_id": "disabled"}, agent),
    ):
        response = _request(client, output_lang=language, **overrides)
        assert response.status_code == 400, (overrides, response.json())
        assert message in response.json()["detail"]
    assert not trace_file.exists()


def test_http_cancel_cannot_deliver_buffered_model_response(traced_delegation, monkeypatch):
    client, trace_file = traced_delegation
    started = Event()
    cancelled = Event()

    def answer(base, key, model, messages, *, on_delta, **kwargs):
        reply = json.dumps(_worker_report())
        on_delta(reply)
        started.set()
        assert cancelled.wait(5)
        return reply

    monkeypatch.setattr(llm, "chat_messages_stream", answer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_request, client)
        try:
            assert started.wait(5)
            stopped = client.post("/api/ai/image-agent/cancel", json={"thread_id": TASK_ID})
            assert stopped.json() == {"ok": True, "running": True}
        finally:
            cancelled.set()
        events = _frames(future.result(timeout=5))
    assert [event["type"] for event in events] == ["route", "trace", "trace", "interrupted"]
    assert _terminal_report(trace_file)["status"] == "cancelled"


@pytest.fixture
def delegate_client(monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api/ai")
    monkeypatch.setattr(run_trace, "emit", lambda *args, **kwargs: None)
    with TestClient(app) as client:
        yield client


def test_readonly_delegation_uses_only_the_explicit_task(delegate_client, monkeypatch):
    inputs = []
    writes = []

    def assert_no_story(*args, **kwargs):
        pytest.fail("委派触发了剧情编排")

    def answer(context, messages, **kwargs):
        inputs.append(messages)
        assert context.chat.model == "local-test"
        assert context.repo_id == context.output_dir == context.message_id == ""
        assert not context.has_mcp and not context.illustrate
        assert context.history_override is None
        assert context.history == context.attachments == []
        assert not context.approval_action and not context.card_names
        return "交付结果", "stop"

    monkeypatch.setattr(agent_store, "get_agent", lambda agent_id: {
        "name": "审稿", "systemPrompt": "检查设定冲突", "mcpServerIds": ["existing-tool"],
    } if agent_id == "review" else None)
    monkeypatch.setattr(agent_runner.agent_graph, "stream_multi_agent", assert_no_story)
    monkeypatch.setattr(agent_delegation, "_ask_worker", answer)
    monkeypatch.setattr(agent_runner.generation_store, "persist_text",
                        lambda thread, mid, text, **kw: writes.append((thread, mid)))
    monkeypatch.setattr(agent_runner.generation_store, "persist_user_message",
                        lambda thread, mid, *args: writes.append((thread, mid)))
    task_id = "delegate-" + "1" * 32

    response = delegate_client.post("/api/ai/multi-agent", json={
        "forced_route": "delegate", "thread_id": task_id, "agent_id": "review",
        "message": "只审查这一段", "model": "local-test", "repo_id": "story",
        "message_id": "story-answer", "user_message_id": "story-question",
        "history": [{"role": "user", "content": "旧剧情"}], "output_dir": "story-dir",
        "card_names": ["角色"], "illustrate": True, "approval_action": "submit",
    })

    assert response.status_code == 200
    frames = [line.removeprefix("data: ") for line in response.text.splitlines() if line.startswith("data: ")]
    assert frames[-1] == "[DONE]"
    events = [json.loads(frame) for frame in frames[:-1]]
    assert [event["type"] for event in events] == ["route", "trace", "trace", "replace"]
    assert events[-1]["data"]["text"] == "交付结果"
    assert len(inputs) == 1
    assert inputs[0][0]["content"].startswith("检查设定冲突")
    assert inputs[0][1]["role"] == "user"
    assert json.loads(inputs[0][1]["content"])["objective"] == "只审查这一段"
    assert writes == []


@pytest.mark.parametrize("request_patch", [
    {"thread_id": "story-thread"},
    {"agent_id": "disabled"},
    {"attachments": [{"file_id": "file", "name": "private.txt"}]},
    {"images": ["image.png"]},
])
def test_readonly_delegation_rejects_out_of_scope_input(delegate_client, monkeypatch, request_patch):
    monkeypatch.setattr(agent_store, "get_agent", lambda agent_id: {"enabled": agent_id != "disabled"})
    response = delegate_client.post("/api/ai/multi-agent", json={
        "forced_route": "delegate", "thread_id": "delegate-" + "2" * 32,
        "agent_id": "review", "message": "检查文本", **request_patch,
    })
    assert response.status_code == 400


def test_delegation_does_not_enter_the_persistent_chat_queue(delegate_client):
    response = delegate_client.post("/api/ai/chat-queue/enqueue", json={
        "forced_route": "delegate", "thread_id": "delegate-" + "3" * 32,
        "agent_id": "review", "message": "检查文本",
    })
    assert response.status_code == 400


def test_delegation_is_not_a_story_activity(delegate_client, monkeypatch):
    monkeypatch.setattr(thread_admission, "active_threads", lambda: ["story-thread", "delegate-" + "4" * 32])
    response = delegate_client.get("/api/ai/image-agent/running-threads")
    assert response.json() == {"threads": ["story-thread"]}


def test_isolate_builds_readonly_delegation_contract(monkeypatch):
    monkeypatch.setattr(agent_store, "get_agent", lambda agent_id: {"name": "审稿"})
    context = RunContext(thread_id="delegate-" + "5" * 32, message="检查文本",
                         agent_id="review", output_lang="en")
    isolated = agent_delegation.isolate(context)
    request = isolated.get("delegation_request")
    assert request.task_id == context.thread_id
    assert request.agent_id == "review"
    assert request.language == "en"
    assert request.authorization_level.value == "readonly"


def test_structured_worker_report_is_used_when_model_returns_json():
    request = agent_delegation.DelegationRequest(
        task_id="delegate-" + "6" * 32, agent_id="review", objective="检查",
    )
    report = agent_delegation._report_from_response(request, json.dumps(_worker_report(
        task_id=request.task_id, summary="已完成", evidence=["trace"],
    )))
    assert report.status is TaskStatus.SUCCEEDED
    assert report.summary == "已完成"
    assert report.evidence == ("trace",)


def test_empty_worker_response_becomes_failed_report_with_reason():
    request = agent_delegation.DelegationRequest(
        task_id="delegate-" + "7" * 32, agent_id="review", objective="检查",
    )
    report = agent_delegation._report_from_response(request, "")
    assert report.status is TaskStatus.FAILED
    assert report.remaining_issues == ("model_response_empty",)


def test_malformed_failed_json_cannot_be_promoted_to_success():
    request = agent_delegation.DelegationRequest(
        task_id="delegate-" + "8" * 32, agent_id="review", objective="检查",
    )
    report = agent_delegation._report_from_response(
        request, '{"status":"failed","summary":"失败"}',
    )
    assert report.status is TaskStatus.FAILED
    assert report.remaining_issues == ("invalid_worker_report",)


def test_malformed_succeeded_json_cannot_be_promoted_to_success():
    request = agent_delegation.DelegationRequest(
        task_id="delegate-" + "9" * 32, agent_id="review", objective="检查",
    )
    report = agent_delegation._report_from_response(
        request, '{"status":"succeeded","summary":"完成"}',
    )
    assert report.status is TaskStatus.FAILED
    assert report.remaining_issues == ("invalid_worker_report",)
