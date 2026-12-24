import json
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Event, Lock, Thread

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.ai_agent import router
from app.services import agent_runner, agent_store, llm, run_trace
from app.services.agent_prompt_locales import get_prompt_locale
from app.services.agent_task_contracts import contract_schema


TASK_ID = "delegate-" + "8" * 32
USER_INPUT = "请分析原文 A 和原文 B，然后仅交付一份视频提示词。仅用于审阅的背景。"


@pytest.fixture
def orchestrator(monkeypatch, tmp_path):
    trace_path = tmp_path / "trace.jsonl"
    monkeypatch.setattr(run_trace, "TRACE_FILE", trace_path)
    monkeypatch.setattr(run_trace, "ENABLED", True)

    def unexpected(*args, **kwargs):
        pytest.fail("内置总控使用了剧情图、预设或持久化写入")

    monkeypatch.setattr(agent_store, "get_agent", unexpected)
    monkeypatch.setattr(agent_runner.agent_graph, "stream_multi_agent", unexpected)
    monkeypatch.setattr(agent_runner.generation_store, "persist_user_message", unexpected)
    monkeypatch.setattr(agent_runner.generation_store, "persist_text", unexpected)
    app = FastAPI()
    app.include_router(router, prefix="/api/ai")
    with TestClient(app) as client:
        yield client, trace_path


def _request(client, **overrides):
    return client.post("/api/ai/multi-agent", json={
        "agent_id": "builtin:orchestrator", "thread_id": TASK_ID, "forced_route": "delegate",
        "message": USER_INPUT, "model": "chosen-model", "output_lang": "zh",
        "stream_output": True, **overrides,
    })


def _events(response):
    assert response.status_code == 200, response.text
    frames = [line.removeprefix("data: ") for line in response.text.splitlines() if line.startswith("data: ")]
    assert frames[-1] == "[DONE]"
    return [json.loads(frame) for frame in frames[:-1]]


def _reports(trace_path, event):
    return [item["data"] for line in trace_path.read_text(encoding="utf-8").splitlines()
            if (item := json.loads(line))["event"] == event]


def _task(task_id, *, role="review", dependencies=(), source="原文 A"):
    return {
        "task_id": task_id, "role": role, "objective": f"任务 {task_id}",
        "dependencies": list(dependencies), "source_excerpts": [source],
        "acceptance_criteria": [f"条件 {task_id}"],
    }


def _plan(*tasks, output_ids=None, answer="", blocked_reason="", **overrides):
    return {
        "task_id": TASK_ID, "tasks": list(tasks),
        "output_ids": [task["task_id"] for task in tasks] if output_ids is None else output_ids,
        "direct_answer": answer, "blocked_reason": blocked_reason, **overrides,
    }


def _worker(payload, summary, **overrides):
    return {
        "task_id": payload["task"]["task_id"], "status": "succeeded", "summary": summary,
        "artifacts": [], "files_changed": [], "tests": [], "evidence": ["执行者的断言"],
        "remaining_issues": [], "handoff": "", **overrides,
    }


def _review(payload, **overrides):
    criteria = payload["task"]["acceptance_criteria"]
    return {
        "task_id": payload["task"]["task_id"], "status": "passed",
        "criteria": criteria, "evidence": [payload["deliverable"]] * len(criteria),
        "remaining_issues": [], "repair_request": "", **overrides,
    }


def _install_model(monkeypatch, respond):
    calls = []
    lock = Lock()

    def answer(base, key, model, messages, *, on_delta, on_finish, **kwargs):
        assert model == "chosen-model"
        assert kwargs["retries"] == 1
        assert kwargs["request_stream_usage"] is False
        assert "response_format" not in kwargs
        assert llm.freepool_session.get()
        assert [item["role"] for item in messages] == ["system", "user"]
        payload = json.loads(messages[1]["content"])
        with lock:
            calls.append(payload)
        result = json.dumps(respond(payload, kwargs), ensure_ascii=False)
        on_delta(result)
        on_finish({"finish_reason": "stop"})
        return result

    monkeypatch.setattr(llm, "chat_messages_stream", answer)
    return calls


def test_parallel_roots_feed_only_verified_results_to_final_output(orchestrator, monkeypatch):
    client, trace = orchestrator
    roots = Barrier(2, timeout=5)
    plan = _plan(
        _task("t3", role="video_director", dependencies=("t1", "t2")),
        _task("t1"), _task("t2", source="原文 B"), output_ids=["t3"],
    )

    def respond(payload, _):
        if payload["phase"] == "plan":
            assert payload["objective"] == USER_INPUT
            return plan
        task = payload["task"]
        assert task["authorization_level"] == "readonly"
        assert task["parent_task_id"] == TASK_ID and task["task_id"].startswith(TASK_ID + "/")
        local_id = task["task_id"].split("/")[-1]
        if payload["phase"] == "review":
            assert "worker_report" not in payload and "执行者的断言" not in str(payload)
            assert payload["user_objective"] == USER_INPUT
            return _review(payload)
        assert payload["phase"] == "work"
        assert "仅用于审阅的背景" not in str(payload)
        if local_id == "t3":
            assert payload["dependency_outputs"] == {
                TASK_ID + "/t1": "已核验底稿 A",
                TASK_ID + "/t2": "已核验底稿 B",
            }
            assert task["dependencies"] == [TASK_ID + "/t1", TASK_ID + "/t2"]
            return _worker(payload, "最终视频提示词")
        assert payload["dependency_outputs"] == {}
        expected_source = "原文 A" if local_id == "t1" else "原文 B"
        assert payload["source_excerpts"] == [expected_source]
        roots.wait()
        return _worker(payload, "已核验底稿 " + expected_source[-1])

    calls = _install_model(monkeypatch, respond)
    events = _events(_request(client, repo_id="story", history=[{"role": "user", "content": "旧剧情"}],
                             message_id="story-answer", approval_action="submit"))
    assert len(calls) == 7
    assert [event["data"]["text"] for event in events if event["type"] == "replace"] == ["最终视频提示词"]
    assert events[-2]["data"]["detail"] == "delegation.succeeded"
    progress = [event["data"]["text"] for event in events if event["data"].get("detail") == "delegation.progress"]
    assert any("7/13" in text for text in progress)
    assert "旧剧情" not in str(calls)
    [report] = _reports(trace, "delegation.report")
    assert report["report_source"] == "orchestrator" and report["review_status"] == "passed"
    assert len(_reports(trace, "delegation.task_review")) == 3


@pytest.mark.parametrize("plan", [
    _plan(_task("t1"), _task("t1")),
    _plan(_task("t1", dependencies=("missing",))),
    _plan(_task("t1", dependencies=("t2",)), _task("t2", dependencies=("t1",))),
    _plan(_task("t1", role="external_submit")),
    _plan(_task("t1", role="video")),
    _plan(_task("../t1")),
    _plan({**_task("t1"), "tool": "generate"}),
    _plan(_task("t1", source="原文外的模型捏造资料")),
    _plan(_task("t1"), output_ids=["other"]),
    _plan(_task("t1"), task_id="another-task"),
    _plan(_task("t1"), answer="重复交付"),
    _plan(answer=TASK_ID),
    _plan(answer="直答", blocked_reason="阻塞"),
    _plan(*(_task(f"t{i}") for i in range(1, 5))),
])
def test_invalid_plan_is_rejected_before_any_worker_call(orchestrator, monkeypatch, plan):
    client, trace = orchestrator
    calls = _install_model(monkeypatch, lambda *_: plan)
    events = _events(_request(client))
    assert len(calls) == 1
    assert events[-2]["data"]["detail"] == "delegation.failed"
    assert not [event for event in events if event["type"] == "replace"]
    assert not _reports(trace, "delegation.task_review")


def test_direct_candidate_is_reviewed_without_worker_call(orchestrator, monkeypatch):
    client, trace = orchestrator

    def respond(payload, _):
        if payload["phase"] == "plan":
            return _plan(answer="直接回答")
        assert payload["phase"] == "review" and payload["deliverable"] == "直接回答"
        return _review(payload)

    calls = _install_model(monkeypatch, respond)
    events = _events(_request(client))
    assert [call["phase"] for call in calls] == ["plan", "review"]
    assert events[-1]["data"] == {"text": "直接回答"}
    assert _reports(trace, "delegation.report")[0]["verified_count"] == 1


def test_direct_candidate_can_be_repaired_once(orchestrator, monkeypatch):
    client, _ = orchestrator

    def respond(payload, _):
        phase = payload["phase"]
        if phase == "plan":
            return _plan(answer="直接初稿")
        if phase == "repair":
            assert payload["revision"]["repair_request"] == "补上直接答案"
            return _worker(payload, "已审核直接回答")
        if payload["deliverable"] == "直接初稿":
            return _review(
                payload, status="failed", evidence=[], remaining_issues=["缺少答案"],
                repair_request="补上直接答案",
            )
        return _review(payload)

    calls = _install_model(monkeypatch, respond)
    events = _events(_request(client))
    assert [call["phase"] for call in calls] == ["plan", "review", "repair", "review"]
    assert events[-1]["data"] == {"text": "已审核直接回答"}


def test_evidence_mismatch_repairs_once_and_rechecks_before_dependency(orchestrator, monkeypatch):
    client, trace = orchestrator
    plan = _plan(_task("t1"), _task("t2", dependencies=("t1",)), output_ids=["t2"])

    def respond(payload, _):
        if payload["phase"] == "plan":
            return plan
        root = payload["task"]["task_id"].endswith("/t1")
        if payload["phase"] == "review":
            if payload["deliverable"] == "初稿":
                return _review(payload, evidence=["并不存在的证据"] * len(payload["task"]["acceptance_criteria"]))
            return _review(payload)
        if not root:
            assert set(payload["dependency_outputs"].values()) == {"修订稿"}
            return _worker(payload, "最终稿")
        if payload["phase"] == "repair":
            assert payload["revision"]["deliverable"] == "初稿"
            return _worker(payload, "修订稿")
        return _worker(payload, "初稿")

    calls = _install_model(monkeypatch, respond)
    events = _events(_request(client))
    assert [call["phase"] for call in calls] == ["plan", "work", "review", "repair", "review", "work", "review"]
    assert [item["status"] for item in _reports(trace, "delegation.task_review")] == ["failed", "passed", "passed"]
    assert events[-1]["data"] == {"text": "最终稿"}


@pytest.mark.parametrize("output_ids, expected", [
    (["t3", "t2"], ["已审部分"]),
    (["t3"], []),
])
def test_rejected_repair_blocks_dependent_and_delivers_only_selected_partial(
    orchestrator, monkeypatch, output_ids, expected,
):
    client, _ = orchestrator
    plan = _plan(_task("t1"), _task("t2"), _task("t3", dependencies=("t1", "t2")), output_ids=output_ids)

    def respond(payload, _):
        if payload["phase"] == "plan":
            return plan
        task_id = payload["task"]["task_id"]
        assert not task_id.endswith("/t3")
        verified = task_id.endswith("/t2")
        if payload["phase"] == "review":
            return _review(payload) if verified else _review(payload, task_id=TASK_ID + "/t3")
        return _worker(payload, "已审部分" if verified else "不能交付的候选")

    calls = _install_model(monkeypatch, respond)
    events = _events(_request(client))
    assert len(calls) == 7 and sum(call["phase"] == "repair" for call in calls) == 1
    assert events[-2]["data"]["detail"] == "delegation.failed"
    assert [event["data"]["text"] for event in events
            if event["data"].get("detail") == "delegation.partial_result"] == expected
    assert "不能交付的候选" not in str(events)
    assert not [event for event in events if event["type"] == "replace"]


def test_execution_request_can_block_without_tools_even_with_approval_fields(orchestrator, monkeypatch):
    client, _ = orchestrator
    calls = _install_model(monkeypatch, lambda *_: _plan(blocked_reason="执行提交需要另行授权。"))
    events = _events(_request(client, message="请现在提交视频生成。", approval_action="submit", approval_id="fake"))
    assert [call["phase"] for call in calls] == ["plan"]
    assert "approval_id" not in str(calls)
    assert events[-2]["data"] == {"detail": "delegation.blocked", "text": "执行提交需要另行授权。"}


def test_worker_execution_claim_is_rejected_before_review(orchestrator, monkeypatch):
    client, _ = orchestrator
    plan = _plan(_task("t1"))

    def respond(payload, _):
        if payload["phase"] == "plan":
            return plan
        return _worker(payload, "已经提交生成", artifacts=["fake.mp4"], files_changed=["fake.json"])

    events = _events(_request(client))
    assert events[-2]["data"]["detail"] == "delegation.failed"
    assert "已经提交生成" not in str(events)


def test_http_cancel_propagates_to_all_running_children_and_stops_graph(orchestrator, monkeypatch):
    client, _ = orchestrator
    launched = Barrier(3, timeout=5)
    release = Event()
    plan = _plan(_task("t1"), _task("t2"), _task("t3", dependencies=("t1", "t2")), output_ids=["t3"])

    def respond(payload, kwargs):
        if payload["phase"] == "plan":
            return plan
        assert payload["phase"] == "work"
        launched.wait()
        assert release.wait(5) and kwargs["should_abort"]()
        raise llm.StreamAborted()

    calls = _install_model(monkeypatch, respond)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_request, client)
        try:
            launched.wait()
            stop = client.post("/api/ai/image-agent/cancel", json={"thread_id": TASK_ID})
            assert stop.json() == {"ok": True, "running": True}
        finally:
            release.set()
        events = _events(future.result(timeout=5))
    assert len(calls) == 3
    assert events[-2]["data"]["detail"] == "delegation.cancelled"
    assert events[-1]["type"] == "interrupted"


def test_cancel_does_not_publish_previously_approved_outputs(orchestrator, monkeypatch):
    client, trace = orchestrator
    running = Event()
    release = Event()
    plan = _plan(_task("t1"), _task("t2", dependencies=("t1",)))

    def respond(payload, kwargs):
        if payload["phase"] == "plan":
            return plan
        if payload["phase"] == "review":
            return _review(payload)
        if payload["task"]["task_id"].endswith("/t1"):
            return _worker(payload, "已过审但取消时不可发布")
        running.set()
        assert release.wait(5) and kwargs["should_abort"]()
        raise llm.StreamAborted()

    _install_model(monkeypatch, respond)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_request, client)
        try:
            assert running.wait(5)
            assert client.post("/api/ai/image-agent/cancel", json={"thread_id": TASK_ID}).json()["running"]
        finally:
            release.set()
        events = _events(future.result(timeout=5))
    assert events[-2]["data"]["detail"] == "delegation.cancelled"
    assert "已过审但取消时不可发布" not in str(events)
    assert _reports(trace, "delegation.report")[0]["verified_count"] == 1


def test_review_checks_order_and_evidence_for_every_criterion(orchestrator, monkeypatch):
    client, trace = orchestrator
    task = {**_task("t1"), "acceptance_criteria": ["条件 A", "条件 B"]}

    def respond(payload, _):
        if payload["phase"] == "plan":
            return _plan(task)
        if payload["phase"] == "review":
            if payload["deliverable"] == "初稿":
                return _review(payload, evidence=["初稿"])
            return _review(payload, criteria=payload["task"]["acceptance_criteria"][::-1])
        return _worker(payload, "实际交付" if payload["phase"] == "repair" else "初稿")

    calls = _install_model(monkeypatch, respond)
    events = _events(_request(client))
    assert [call["phase"] for call in calls] == ["plan", "work", "review", "repair", "review"]
    assert events[-2]["data"]["detail"] == "delegation.failed"
    assert [entry["reason"] for entry in _reports(trace, "delegation.task_review")] == [
        "unverified_review", "unverified_review",
    ]


def test_call_budget_and_delivery_order_after_repairs(orchestrator, monkeypatch):
    client, trace = orchestrator
    plan = _plan(
        _task("t1"), _task("t2", dependencies=("t1",)), _task("t3", dependencies=("t2",)),
        output_ids=["t3", "t1"],
    )

    def respond(payload, _):
        phase = payload["phase"]
        if phase == "plan":
            return plan
        identity = payload["task"]["task_id"].rsplit("/", 1)[1]
        if phase == "review":
            if payload["deliverable"].startswith("待修"):
                return _review(payload, status="failed", remaining_issues=["需要修订"])
            return _review(payload)
        return _worker(payload, ("已验 " if phase == "repair" else "待修 ") + identity)

    calls = _install_model(monkeypatch, respond)
    events = _events(_request(client, message="以倒序交付两个结果。原文 A"))
    assert [call["phase"] for call in calls] == ["plan"] + ["work", "review", "repair", "review"] * 3
    assert events[-1]["data"] == {"text": "已验 t3\n\n已验 t1"}
    assert _reports(trace, "delegation.report")[0]["calls"] == 13


@pytest.mark.parametrize("language", ["zh", "en", "ja", "ko"])
def test_invalid_plans_report_localized_error(orchestrator, monkeypatch, language):
    client, trace = orchestrator
    calls = _install_model(monkeypatch, lambda *_: _plan(task_id="invalid"))
    events = _events(_request(client, output_lang=language))
    locale, _ = get_prompt_locale(language)
    assert calls[0]["language"] == language
    assert events[-2]["data"] == {
        "detail": "delegation.failed", "text": locale.automatic_messages["invalid_plan"],
    }
    assert _reports(trace, "delegation.report")[0]["language"] == language


def test_trace_suppresses_task_text_and_review_evidence(orchestrator, monkeypatch):
    client, trace = orchestrator
    source = "仅运行可见的原文"
    delivered = "仅运行可见的模型交付正文"

    def respond(payload, _):
        if payload["phase"] == "plan":
            return _plan(_task("t1", source=source))
        if payload["phase"] == "review":
            return _review(payload)
        return _worker(payload, delivered)

    _install_model(monkeypatch, respond)
    events = _events(_request(client, message=source))
    assert events[-1]["data"] == {"text": delivered}
    log = trace.read_text(encoding="utf-8")
    assert source not in log and delivered not in log


@pytest.mark.parametrize("mode", ["answer", "graph", "reject", "cancel", "incomplete"])
def test_ollama_schema_over_real_streaming_transport(orchestrator, mode):
    client, trace = orchestrator
    received = []
    streaming = Event()
    release = Event()
    locale, _ = get_prompt_locale("zh")
    criterion = locale.automatic_messages["delivery_criterion"]
    task = {**_task("t1"), "acceptance_criteria": ["使用中文", "交付标题", criterion]}
    title = "港口的最后一盏灯"
    wrapped = f"我为原文写了一个标题：{title}。"

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(body)
            if mode == "cancel":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                streaming.set()
                release.wait(5)
                return
            if mode == "reject":
                error = b'{"error":{"message":"unsupported parameter: stream_options"}}'
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(error)))
                self.end_headers()
                self.wfile.write(error)
                return
            payload = json.loads(body["messages"][-1]["content"])
            if payload["phase"] == "plan":
                answer = _plan(task) if mode == "graph" else _plan(answer=title)
            elif payload["phase"] == "work":
                answer = _worker(payload, wrapped)
            elif payload["phase"] == "repair":
                assert payload["revision"]["repair_request"] == "去掉标题前的说明及句末标点。"
                answer = _worker(payload, title)
            elif payload["deliverable"] == wrapped:
                answer = _review(
                    payload, status="failed", evidence=[], remaining_issues=["标题外还有说明。"],
                    repair_request="去掉标题前的说明及句末标点。",
                )
            else:
                answer = _review(payload)
            base = {"id": "chatcmpl-test", "object": "chat.completion.chunk", "created": 1,
                    "model": "chosen-model"}
            frames = [
                {**base, "choices": [{
                    "index": 0, "delta": {"role": "assistant", "content": json.dumps(answer)},
                    "finish_reason": None,
                }]},
                {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": (
                    "length" if mode == "incomplete" and payload["phase"] == "review" else "stop"
                )}],
                 "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10}},
            ]
            reply = ("".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as upstream:
        listener = Thread(target=upstream.serve_forever, daemon=True)
        listener.start()
        try:
            config = {"base_url": f"http://127.0.0.1:{upstream.server_port}/v1", "api_key": "ollama"}
            if mode == "cancel":
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(_request, client, **config)
                    try:
                        assert streaming.wait(5)
                        response = client.post("/api/ai/image-agent/cancel", json={"thread_id": TASK_ID})
                        assert response.json() == {"ok": True, "running": True}
                        events = _events(future.result(timeout=3))
                    finally:
                        release.set()
            else:
                events = _events(_request(client, **config))
        finally:
            upstream.shutdown()
            listener.join(timeout=5)
    schemas = [body["response_format"]["json_schema"] for body in received]
    names = ["delegation_plan"]
    if mode == "graph":
        names.extend(["worker_report", "review_result", "worker_report", "review_result"])
    if mode in {"answer", "incomplete"}:
        names.append("review_result")
    assert [schema["name"] for schema in schemas] == names
    plan_shapes = schemas[0]["schema"]["oneOf"]
    assert len(plan_shapes) == 3
    assert all(shape["properties"]["task_id"]["enum"] == [TASK_ID] for shape in plan_shapes)
    assert plan_shapes[0]["properties"]["blocked_reason"]["enum"] == [""]
    assert plan_shapes[1]["properties"]["tasks"]["minItems"] == 1
    assert plan_shapes[2]["properties"]["direct_answer"]["enum"] == [""]
    assert all(body["stream"] and "stream_options" not in body for body in received)
    planner_prompt = received[0]["messages"][0]["content"]
    assert locale.orchestrator_system.splitlines()[0] in planner_prompt
    assert "input_artifacts" not in planner_prompt
    if mode == "reject":
        assert events[-2]["data"]["detail"] == "delegation.failed"
    elif mode == "cancel":
        assert events[-2]["data"]["detail"] == "delegation.cancelled"
        assert events[-1]["type"] == "interrupted"
    else:
        if mode == "graph":
            worker = schemas[1]["schema"]["properties"]
            assert worker["task_id"]["enum"] == [TASK_ID + "/t1"]
            assert [worker[field]["maxItems"] for field in ("artifacts", "files_changed", "tests")] == [0, 0, 0]
            assert "summary" in received[1]["messages"][0]["content"]
            assert locale.delegation_system not in received[1]["messages"][0]["content"]
            assert [entry["status"] for entry in _reports(trace, "delegation.task_review")] == ["failed", "passed"]
            assert wrapped not in str(events)
        expected_id = TASK_ID + "/t1" if mode == "graph" else TASK_ID
        expected_criteria = task["acceptance_criteria"] if mode == "graph" else [
            locale.delegation_messages["acceptance"], criterion,
        ]
        passed, nonpass = (shape["properties"] for shape in schemas[-1]["schema"]["oneOf"])
        assert passed["task_id"]["enum"] == nonpass["task_id"]["enum"] == [expected_id]
        assert passed["status"]["enum"] == ["passed"]
        assert nonpass["status"]["enum"] == ["failed", "blocked"]
        assert passed["criteria"]["items"]["enum"] == expected_criteria
        for field in ("criteria", "evidence"):
            assert passed[field]["minItems"] == passed[field]["maxItems"] == len(expected_criteria)
            assert "minItems" not in nonpass[field]
        assert passed["evidence"]["items"] == contract_schema("review_result")["properties"]["evidence"]["items"]
        assert passed["remaining_issues"]["maxItems"] == 0
        assert passed["repair_request"]["enum"] == [""]
        review_prompt = received[-1]["messages"][0]["content"]
        assert "task.acceptance_criteria" in review_prompt and "evidence[i]" in review_prompt
        assert title not in review_prompt
        if mode == "incomplete":
            assert events[-2]["data"]["detail"] == "delegation.interrupted"
            assert events[-1]["type"] == "interrupted"
            assert not any(event["type"] == "replace" for event in events)
            assert [item["phase"] for item in _reports(trace, "model.usage")] == ["plan"]
        else:
            assert events[-1]["data"] == {"text": title}
            assert [item["usage"]["total_tokens"] for item in _reports(trace, "model.usage")] == [10] * len(schemas)
