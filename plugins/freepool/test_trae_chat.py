"""TRAE 对话链路测试。

## 这条链路的两个「静默失败」

1. 认证头不是 Bearer 而是 `Cloud-IDE-JWT`，且 token 要在三个头里各带一次；
2. 上游是**自定义事件流**（`event: output` + `reasoning_content`），
   不是 OpenAI 的 `data: {"choices":...}`。

第 2 条尤其致命：网关曾把原始事件流直通给客户端，
表现为 **HTTP 200 但一个字都不出**——既没报错也没内容。
这种失败不会自己暴露，所以专门锁住。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import trae_sender as ts  # noqa: E402


def _account(**meta):
    return type("A", (), {
        "channel": "trae", "api_key": "TOKEN",
        "credential_meta": meta or {
            "access_token": "TOK", "uid": "U1",
            "machine_id": "M1", "device_id": "D1",
        },
    })()


# ── 认证头 ────────────────────────────────────────────────────────────────

def test_认证用Cloud_IDE_JWT不是Bearer():
    """🔴 TRAE 用 `Cloud-IDE-JWT <token>`，用 Bearer 会 401，
    而且错误信息不会提示"是认证方案不对"。"""
    headers = ts.build_headers(_account())
    assert headers["Authorization"] == "Cloud-IDE-JWT TOK"
    assert not headers["Authorization"].startswith("Bearer")


def test_token要在三个头里各带一次():
    headers = ts.build_headers(_account())
    assert headers["X-Cloudide-Token"] == "TOK"
    assert headers["X-Ide-Token"] == "TOK"
    assert headers["Authorization"].endswith("TOK")


def test_设备指纹头必备():
    """缺 machine_id/device_id 上游会把请求当成"非官方客户端"。"""
    headers = ts.build_headers(_account(machine_id="M1", device_id="D1", uid="U1"))
    assert headers["X-Machine-Id"] == "M1"
    assert headers["X-Device-Id"] == "D1"
    assert headers["X-Uid"] == "U1"


def test_缺device_id时按uid派生15位数字():
    """2026-12-16：缺 `X-Device-Id` 上游会回 `event:error code 4011`（伪装限流）。
    存储里没有 device_id 时按 uid 派生一个 15 位数字（首位非 0）。"""
    headers = ts.build_headers(_account(access_token="T", uid="U"))
    assert re.fullmatch(r"[1-9][0-9]{14}", headers["X-Device-Id"])
    assert "X-Machine-Id" not in headers  # machine_id 缺失仍不硬造


def test_没有uid时不硬造device():
    headers = ts.build_headers(_account(access_token="T", uid=""))
    assert "X-Device-Id" not in headers
    assert "X-Machine-Id" not in headers


def test_产品头齐():
    headers = ts.build_headers(_account())
    assert headers["X-App-Id"] == ts.APP_ID
    assert headers["X-Ide-Version"] == ts.IDE_VERSION
    assert headers["User-Agent"] == ts.USER_AGENT
    assert headers["Request-Traffic-Type"] == "prod"
    assert headers["Accept"] == "text/event-stream"


# ── 请求体 ────────────────────────────────────────────────────────────────

def test_内容必须转成块数组():
    """TRAE 的 `content` 要块数组 `[{type:"text",text:...}]`，
    送纯字符串会被上游拒。"""
    body = ts.build_body({
        "model": "DeepSeek-V4-Flash",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert body["messages"][0]["content"] == [{"type": "text", "text": "hi"}]
    assert body["stream"] is True
    assert body["function"] == ts.FUNCTION


def test_模型名去掉档位后缀():
    """模型名可能带 `__` 后缀（档位），`config_name` 只取前半段。"""
    body = ts.build_body({"model": "DeepSeek-V4-Flash__max", "messages": []})
    assert body["config_name"] == "DeepSeek-V4-Flash"
    assert body["model"] == "DeepSeek-V4-Flash"


def test_空模型回退默认():
    body = ts.build_body({"messages": []})
    assert body["config_name"] == ts.DEFAULT_MODEL


def test_工具调用字段名转换():
    """TRAE 用旧名字 `function_call`，OpenAI 用 `function`。"""
    body = ts.build_body({"messages": [{
        "role": "assistant",
        "tool_calls": [{"id": "1", "function": {"name": "f", "arguments": "{}"}}],
    }]})
    call = body["messages"][0]["tool_calls"][0]
    assert "function_call" in call
    assert "function" not in call


def test_无名字的工具调用被剔除():
    body = ts.build_body({"messages": [{
        "role": "assistant",
        "tool_calls": [{"id": "1", "function": {"name": "", "arguments": "{}"}}],
    }]})
    assert "tool_calls" not in body["messages"][0]


# ── SSE 转换（最关键） ────────────────────────────────────────────────────

class _FakeResponse:
    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self, decode_unicode=False):
        for line in self._lines:
            yield line.encode("utf-8")

    def close(self):
        pass


def _parse_chunks(chunks):
    out = []
    for raw in chunks:
        text = raw.decode("utf-8", "replace").strip()
        if not text or text == "data: [DONE]":
            continue
        out.append(json.loads(text[5:]))
    return out


def test_自定义事件流转成OpenAI形状():
    """🔴🔴 最关键的回归：`event: output` 必须转成 `data: {"choices":...}`。

    早先网关把原始事件流**直通**给客户端，表现为 HTTP 200 但一个字都不出
    （2026-12-01 实测）。这条断言就是为了钉死它。
    """
    response = _FakeResponse([
        "event:metadata",
        'data:{"session_id":"s1"}',
        "event:output",
        'data:{"response":"","reasoning_content":"思考中"}',
        "event:output",
        'data:{"response":"收到","reasoning_content":""}',
        "event:done",
        'data:{"finish_reason":"stop"}',
    ])
    frames = _parse_chunks(ts.iter_openai_sse(response))
    assert frames, "必须产出帧"
    for frame in frames:
        # 每一帧都必须是 OpenAI 形状，不能把 event:/reasoning_content 原样透出去
        assert frame.get("object") == "chat.completion.chunk"
        assert isinstance(frame.get("choices"), list)


def test_思考与正文分开送():
    response = _FakeResponse([
        "event:output", 'data:{"response":"","reasoning_content":"想一想"}',
        "event:output", 'data:{"response":"答案","reasoning_content":""}',
        "event:done", 'data:{"finish_reason":"stop"}',
    ])
    frames = _parse_chunks(ts.iter_openai_sse(response))
    deltas = [f["choices"][0]["delta"] for f in frames]
    assert any(d.get("reasoning_content") == "想一想" for d in deltas)
    assert any(d.get("content") == "答案" for d in deltas)


def test_message事件也含有正文():
    response = _FakeResponse([
        "event:message", 'data:{"response":"OK"}',
        "event:done", 'data:{"finish_reason":"stop"}',
    ])
    frames = _parse_chunks(ts.iter_openai_sse(response))
    assert frames[0]["choices"][0]["delta"]["content"] == "OK"


def test_错误事件转成可读错误帧():
    response = _FakeResponse([
        "event:error", 'data:{"code":4001,"message":"额度不足"}',
    ])
    frames = _parse_chunks(ts.iter_openai_sse(response))
    assert frames
    assert frames[0]["type"] == "model_error"
    assert "额度不足" in frames[0]["message"]


def test_无done时也补结束标记():
    response = _FakeResponse([
        "event:output", 'data:{"response":"x","reasoning_content":""}',
    ])
    chunks = list(ts.iter_openai_sse(response))
    assert chunks[-1] == b"data: [DONE]\n\n"


def test_忽略无关事件():
    """`token_usage` / `timing_cost` 这类事件不该透传（会干扰下游）。"""
    response = _FakeResponse([
        "event:timing_cost", 'data:{"name":"x"}',
        "event:token_usage", 'data:{"total":1}',
        "event:done", 'data:{"finish_reason":"stop"}',
    ])
    frames = _parse_chunks(ts.iter_openai_sse(response))
    for frame in frames:
        assert frame.get("object") == "chat.completion.chunk"


# ── 模型目录 ──────────────────────────────────────────────────────────────

def test_只取chat组的模型(monkeypatch):
    """TRAE 把模型按用途分组；只有 `chat` 组能通过 llm_utils_chat 用。
    把 inline_chat（补全）也算进来，用户选了会得到"模型不存在"。"""
    payload = {
        "function_configs": [
            {"function": "chat", "config_info_list": [
                {"config_name": "DeepSeek-V4-Flash", "display_name": "DS Flash"},
                {"config_name": "Doubao_1_6"},
            ]},
            {"function": "inline_chat", "config_info_list": [
                {"config_name": "seed_m8"},
            ]},
            {"function": "git_ai", "config_info_list": [
                {"config_name": "deepseek-V3"},
            ]},
        ]
    }

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Session:
        trust_env = True

        def post(self, *a, **k):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(ts.requests, "Session", lambda: _Session())
    rows = ts.fetch_models(_account())
    ids = [r["id"] for r in rows]
    assert ids == ["DeepSeek-V4-Flash", "Doubao_1_6"]
    assert "seed_m8" not in ids
    assert "deepseek-V3" not in ids


def test_禁用模型被跳过(monkeypatch):
    payload = {"function_configs": [{"function": "chat", "config_info_list": [
        {"config_name": "a", "is_enabled": True},
        {"config_name": "b", "is_enabled": False},
    ]}]}

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Session:
        trust_env = True

        def post(self, *a, **k):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(ts.requests, "Session", lambda: _Session())
    assert [r["id"] for r in ts.fetch_models(_account())] == ["a"]


def test_模型目录失败返回空表(monkeypatch):
    class _Session:
        trust_env = True

        def post(self, *a, **k):
            raise ts.requests.RequestException("boom")

        def close(self):
            pass

    monkeypatch.setattr(ts.requests, "Session", lambda: _Session())
    assert ts.fetch_models(_account()) == []


def test_官方目录的模型名称上下文和推理档位(monkeypatch):
    def model(name, effort, **fields):
        return dict(config_name=name, reasoning_effort_config={"options": effort}, **fields)

    class Response:
        status_code = 200

        def json(self):
            return {"function_configs": [
                {"function": "chat", "config_info_list": [model("deepseek-v4.1-flash", ["light"])]},
                {"function": ts.FUNCTION, "config_info_list": [
                    model("deepseek-v4.1-flash", ["light", "high"],
                          display_config={"display_name": "DeepSeek-V4.1-Flash"},
                          context_window_tokens=200000),
                    model("locked", ["high"], is_locked=True),
                    model("hidden", ["high"], is_invisible_to_user=True),
                ]},
            ]}

    monkeypatch.setattr(ts.requests.Session, "post", lambda *_a, **_kw: Response())
    entries = ts.fetch_model_catalog(_account())
    assert entries == [{
        "id": "deepseek-v4.1-flash", "name": "DeepSeek-V4.1-Flash",
        "context_window": 200000, "reasoning_effort_options": ["light", "high"], "trae_function": ts.FUNCTION,
    }]
    model_id = entries[0]["id"]
    meta = {model_id: entries[0]}
    payload = {"model": model_id, "reasoning_effort": "high"}
    assert ts.build_body(payload, meta)["reasoning_effort"] == "high"
    assert ts.build_body(payload, {model_id: {**entries[0], "trae_function": "chat"}})["function"] == "chat"
    assert "reasoning_effort" not in ts.build_body({**payload, "reasoning_effort": "extra_high"}, meta)
    assert "reasoning_effort" not in ts.build_body(payload)
