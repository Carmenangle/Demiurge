"""真实 FreePool HTTP → LLM → Fabric → Comfy /prompt；仅外部服务用本地替身。"""
from __future__ import annotations

import importlib
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import httpx
import openai
import pytest

from app.services import (
    agent_fabric, agent_graph_plan, agent_request_context, capability_sandbox, fabric_checkpoint,
    fabric_loop, llm, model_lease, plan_tasks, repo_meta, reranker, template_store,
)


@contextmanager
def _serve(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join(timeout=5)


def test_空凭据走已保存同卡_真实401只请求一次(monkeypatch, tmp_path):
    statuses = []

    class AuthGateway(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            ok = self.headers.get("Authorization") == "Bearer saved-test-key"
            status = 200 if ok else 401
            statuses.append(status)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            body = {"choices": [{"message": {"role": "assistant", "content": "OK"}}]} if ok else {
                "error": "Invalid API key",
            }
            self.wfile.write(json.dumps(body).encode())

    with _serve(AuthGateway) as base:
        monkeypatch.setattr(repo_meta, "load_user_state", lambda: {"settings": {"chatModels": [
            {"baseUrl": base + "/v1", "modelName": "sol", "apiKey": "saved-test-key"},
        ]}})
        payload = {"base_url": base + "/v1", "model": "sol"}
        context = agent_request_context.from_payload(payload)
        assert llm.chat(context.chat.base_url, context.chat.api_key, context.chat.model, "", "只回复 OK") == "OK"
        rejected = agent_request_context.from_payload({**payload, "api_key": "explicit-wrong"})
        ctx = {"chat_base": rejected.chat.base_url, "chat_key": rejected.chat.api_key, "chat_model": "sol"}
        monkeypatch.setattr(agent_fabric, "_fabric_knowledge_history", lambda *_a, **_kw: "")
        monkeypatch.setattr(fabric_checkpoint, "resumable", lambda **_: {"steps": [], "messages": []})
        monkeypatch.setattr(capability_sandbox, "grant", lambda *_a, **_kw: {"id": "unused"})
        result = agent_fabric._run_fabric_content_loop(
            ctx, {}, intent_text="批量生图", judge_text="批量生图", text="批量生图",
            trace=[], output_dir=str(tmp_path), configured={"chat", "image"})
        assert "401" in result["result_text"] and "重试仍败" not in result["result_text"]
        assert statuses == [200, 401]


def test_旧模型停止且换模型后实走两条批量提交(monkeypatch, tmp_path):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "plugins" / "freepool"))
    plugin = importlib.import_module("serve")
    account_pool = importlib.import_module("pool")
    state_path = tmp_path / "pool.json"
    state_path.write_text('{"gw_key":"test-key"}', encoding="utf-8")
    store = plugin.Store(state_path)
    monkeypatch.setattr(plugin, "STORE", store, raising=False)
    monkeypatch.setattr(reranker, "release_accelerator_memory", lambda: None)
    template = {"api_workflow": {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}}},
                "prompt_node_id": "1"}
    monkeypatch.setattr(template_store, "get_template", lambda key: template if key == "t" else None)
    upstream_calls, queued, gateway_calls, gateway_status = [], [], [], []
    batch = {"template_id": "t", "variants": [{"prompt": "first"}, {"prompt": "second"}]}
    decisions = iter([{"tool": "workflow.submit_batch", "params": batch},
                      {"done": True, "reply": "两条已排队"}])

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            status = 200
            if self.path == "/prompt":
                queued.append(payload)
                result = {"prompt_id": payload["prompt_id"]}
            else:
                assert self.path == "/v1/chat/completions"
                upstream_calls.append(payload["model"])
                if payload["model"] == "oversized":
                    status, result = 400, {"error": {"message": "11115 prompt too long"}}
                else:
                    result = {"id": "chat-test", "model": payload["model"], "choices": [{
                        "index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": json.dumps(next(decisions))},
                    }]}
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(result).encode("utf-8"))

    class Gateway(plugin.Handler):
        def do_POST(self):
            gateway_calls.append(self.path)
            return super().do_POST()

        def send_response(self, code, message=None):
            gateway_status.append(code)
            return super().send_response(code, message)

    with _serve(Upstream) as upstream, _serve(Gateway) as gateway:
        account = account_pool.new_account(channel="test", name="test", base_url=upstream + "/v1",
                                           api_key="stub", models=[])
        store.accounts = [account]
        account_pool.mark_discovered(account, ["old"])
        account_pool.mark_discovered(account, ["live", "oversized"])
        monkeypatch.setattr(agent_fabric, "_fabric_knowledge_history", lambda *_a, **_kw: "")
        monkeypatch.setattr(fabric_checkpoint, "resumable", lambda **_: {"steps": [], "messages": []})
        monkeypatch.setattr(capability_sandbox, "grant", lambda *_a, **_kw: {"id": "unused"})
        ctx = {"chat_base": gateway + "/v1", "chat_key": store.gw_key, "chat_model": "old",
               "thread_id": "freepool-contract"}
        failure = agent_fabric._run_fabric_content_loop(
            ctx, {}, intent_text="批量生图", judge_text="批量生图", text="批量生图",
            trace=[], output_dir=str(tmp_path), configured={"chat", "image"})
        assert "请重新选择可用对话模型" in failure["result_text"]
        assert "重试仍败" not in failure["result_text"]
        assert gateway_calls == ["/v1/chat/completions"]
        assert gateway_status == [404]
        assert upstream_calls == queued == []

        monkeypatch.setattr(agent_graph_plan, "_fabric_knowledge_history", lambda *_a, **_kw: "")
        monkeypatch.setattr(plan_tasks, "_agent_access_mode", lambda: capability_sandbox.ACCESS_FULL)
        full_failure = agent_graph_plan._pc_run_full_loop(
            ctx, {}, text="批量生图", judge_text="批量生图", trace=[], output_dir=str(tmp_path),
            configured={"chat", "image"})
        assert full_failure is not None and "请重新选择可用对话模型" in full_failure["result_text"]
        assert gateway_status == [404, 404]  # 两种访问模式各一次
        assert upstream_calls == queued == []

        refused = fabric_loop.run_loop(
            intent="批量生图", configured_models={"chat", "image"},
            chat_base=gateway + "/v1", chat_key=store.gw_key, chat_model="oversized", chat_fn=llm.chat,
        )
        assert refused.pool_error == "request_rejected"
        assert "11115" in refused.error
        assert gateway_status == [404, 404, 400]
        assert upstream_calls == ["oversized"] and not queued

        # 注入测试 Comfy 地址，不接触本机工作队列。
        batch["url"] = upstream
        with monkeypatch.context() as scoped:
            scoped.setattr(model_lease, "acquire", lambda *_a, **_kw: SimpleNamespace(token="test"))
            scoped.setattr(model_lease, "rebind", lambda *_: True)
            scoped.setattr(capability_sandbox, "authorize", lambda *_a, **_kw: None)
            result = fabric_loop.run_loop(
                intent="批量生图", configured_models={"chat", "image"},
                chat_base=gateway + "/v1", chat_key=store.gw_key, chat_model="live",
                chat_fn=llm.chat, access_mode=capability_sandbox.ACCESS_FULL, max_steps=2,
            )
        assert result.status == "queued"
        assert upstream_calls == ["oversized", "live", "live"]
        assert len(queued) == 2
        assert [item["prompt"]["1"]["inputs"]["text"] for item in queued] == ["first", "second"]
        assert queued[0]["prompt_id"] != queued[1]["prompt_id"]


@pytest.mark.parametrize("status,code", [(503, "pool_unavailable"), (429, "model_rate_limited")])
def test_旧网关503与限流不触发第二次请求(status, code):
    error_cls = openai.RateLimitError if status == 429 else openai.InternalServerError
    request = httpx.Request("POST", "http://localhost/v1/chat/completions")
    error = error_cls("pool refused", response=httpx.Response(status, request=request),
                      body={"type": "pool_error", "code": code})
    assert not llm._is_transient(error)
    assert llm.pool_error_code(error) == code


def test_原生结构化号池错误不会再走文本通道():
    def native(*_, **_kw):
        request = httpx.Request("POST", "http://localhost/v1/chat/completions")
        raise openai.NotFoundError("model gone", response=httpx.Response(404, request=request),
                                  body={"type": "pool_error", "code": "model_not_found"})

    def legacy(*_, **_kw):
        pytest.fail("号池拒绝不能换成文本请求再发")

    result = fabric_loop.run_loop(intent="批量生图", chat_model="old", chat_fn=legacy,
                                  structured_chat_fn=native)
    assert result.status == "error" and result.pool_error == "model_not_found"
