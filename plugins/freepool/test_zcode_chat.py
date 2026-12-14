"""ZCode 对话链路测试。

## 这个渠道的核心难点：**200 但没有内容**

实测真实账号：上游返回 `HTTP 200, application/json, {"code":0,"msg":"","logid":"..."}`，
没有任何 SSE 事件，也没有数据。试过 6 种 body 变体（块数组/纯字符串/加 system/
非流式/换模型）全一样——所以不是请求格式问题，而是**账号在该模型上没有权益**。

这一条最要紧：如果不处理，用户看到的是「消息发出去了、模型一个字都没回」，
完全无法判断是账号问题还是插件坏了。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import zcode_sender as zs  # noqa: E402


def _account(**meta):
    return type("A", (), {
        "channel": "zcode", "api_key": "TOK",
        "credential_meta": meta or {"access_token": "TOK"},
    })()


# ── 协议常量 ──────────────────────────────────────────────────────────────

def test_端点与协议():
    assert zs.ORIGIN == "https://zcode.z.ai"
    assert zs.MESSAGES_PATH == "/api/v1/zcode-plan/anthropic/v1/messages"
    assert zs.CONFIGS_PATH == "/api/v1/client/configs"


def test_请求头带官方客户端标识():
    """这些 `X-ZCode-*` 头服务端用来判"官方客户端"，缺了会被拒。"""
    headers = zs.build_headers(_account())
    assert headers["Authorization"] == "Bearer TOK"
    assert headers["X-ZCode-App-Version"] == zs.APP_VERSION
    assert headers["X-Release-Channel"] == "stable"
    assert headers["X-Platform"] == "win32"
    assert headers["anthropic-version"] == "2023-06-01"
    assert headers["User-Agent"].startswith("ZCode/")


def test_有设备指纹就带上():
    headers = zs.build_headers(_account(access_token="T", device_mid="MID"))
    assert headers["X-Device-Mid"] == "MID"
    assert "X-Device-Mid" not in zs.build_headers(_account(access_token="T"))


# ── Anthropic 请求体转换 ──────────────────────────────────────────────────

def test_content要转成块数组():
    """🔴 Anthropic 要求 `content` 是块数组，送纯字符串会被拒。"""
    body = zs.build_body({
        "model": "GLM-5.3-Flash",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert body["messages"][0]["content"] == [{"type": "text", "text": "hi"}]
    assert body["stream"] is True


def test_system要提到顶层():
    """Anthropic 没有 `system` role，system 必须放顶层 `system` 字段。"""
    body = zs.build_body({
        "model": "m",
        "messages": [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": "hi"},
        ],
    })
    assert body["system"] == [{"type": "text", "text": "你是助手"}]
    # system 消息不能留在 messages 里
    assert all(m["role"] != "system" for m in body["messages"])


def test_多个system被合并():
    body = zs.build_body({
        "model": "m",
        "messages": [
            {"role": "system", "content": "A"},
            {"role": "system", "content": "B"},
            {"role": "user", "content": "hi"},
        ],
    })
    assert "A" in body["system"][0]["text"]
    assert "B" in body["system"][0]["text"]


def test_max_tokens必填():
    """Anthropic 要求 max_tokens 必填，缺失时不能省。"""
    body = zs.build_body({"model": "m", "messages": []})
    assert isinstance(body["max_tokens"], int)
    assert body["max_tokens"] > 0


def test_保留调用方给的max_tokens():
    body = zs.build_body({"model": "m", "messages": [], "max_tokens": 64})
    assert body["max_tokens"] == 64


def test_未知role归到user():
    body = zs.build_body({
        "model": "m",
        "messages": [{"role": "tool", "content": "x"}],
    })
    assert body["messages"][0]["role"] == "user"


def test_工具转成input_schema():
    body = zs.build_body({
        "model": "m", "messages": [],
        "tools": [{"name": "f", "description": "d", "parameters": {"type": "object"}}],
    })
    assert body["tools"][0]["name"] == "f"
    assert body["tools"][0]["input_schema"] == {"type": "object"}


def test_无名工具被剔除():
    body = zs.build_body({"model": "m", "messages": [], "tools": [{"parameters": {}}]})
    assert "tools" not in body


# ── SSE 转换 ──────────────────────────────────────────────────────────────

class _FakeResponse:
    def __init__(self, lines):
        self._lines = lines

    def iter_lines(self, decode_unicode=False):
        for line in self._lines:
            yield line.encode("utf-8")

    def close(self):
        pass


def _parse(chunks):
    out = []
    for raw in chunks:
        text = raw.decode("utf-8", "replace").strip()
        if not text or text == "data: [DONE]":
            continue
        out.append(json.loads(text[5:]))
    return out


def test_anthropic事件转成openai形状():
    """`content_block_delta` + `delta.text` → `choices[0].delta.content`。"""
    response = _FakeResponse([
        'data: {"type":"message_start","model":"GLM-5.3-Flash"}',
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"收到"}}',
        'data: {"type":"message_stop"}',
    ])
    frames = _parse(zs.iter_openai_sse(response))
    assert frames
    for frame in frames:
        assert frame.get("object") == "chat.completion.chunk"
    texts = [f["choices"][0]["delta"].get("content")
             for f in frames if f["choices"][0]["delta"].get("content")]
    assert texts == ["收到"]


def test_思考内容单独送():
    response = _FakeResponse([
        'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"想"}}',
        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"答"}}',
        'data: {"type":"message_stop"}',
    ])
    frames = _parse(zs.iter_openai_sse(response))
    deltas = [f["choices"][0]["delta"] for f in frames]
    assert any(d.get("reasoning_content") == "想" for d in deltas)
    assert any(d.get("content") == "答" for d in deltas)


def test_200无内容要报可读错误():
    """🔴🔴 最关键的回归。

    真实账号就是这个状态：上游 200、`{"code":0,"msg":""}`、零事件。
    如果不处理，用户看到的是"发出去了但一个字都没回"，
    完全无法判断是账号没权益还是插件坏了。
    """
    response = _FakeResponse(['data: {"code":0,"msg":"","logid":"abc"}'])
    frames = _parse(zs.iter_openai_sse(response))
    assert frames, "必须产出一帧错误，而不是静默成功"
    assert frames[0]["type"] == "model_error"
    assert "权益" in frames[0]["message"] or "额度" in frames[0]["message"]


def test_完全空响应也报错误():
    """一个事件都没有时同样要报，而不是送一个 [DONE] 让用户以为成功了。"""
    response = _FakeResponse([])
    frames = _parse(zs.iter_openai_sse(response))
    assert frames
    assert frames[0]["type"] == "model_error"


def test_上游code非零转成错误():
    response = _FakeResponse(['data: {"code":3001,"msg":"parameter error"}'])
    frames = _parse(zs.iter_openai_sse(response))
    assert frames[0]["type"] == "model_error"
    assert "3001" in frames[0]["message"]


def test_anthropic_error事件转成错误():
    response = _FakeResponse([
        'data: {"type":"error","error":{"message":"overloaded"}}',
    ])
    frames = _parse(zs.iter_openai_sse(response))
    assert frames[0]["type"] == "model_error"
    assert "overloaded" in frames[0]["message"]


# ── 模型目录 ──────────────────────────────────────────────────────────────

def test_模型目录解析builtinModels(monkeypatch):
    payload = {"data": {"builtinModels": [
        {"modelId": "GLM-5.3", "name": "GLM-5.3", "contextWindow": 1_000_000,
         "capabilities": {}},
        {"modelId": "GLM-5.3-Flash", "name": "GLM-5.3-Flash",
         "contextWindow": 1_000_000, "capabilities": {"vision": True}},
        {"name": "无 id 的条目"},
    ]}}

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Session:
        trust_env = True

        def get(self, *a, **k):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(zs.requests, "Session", lambda: _Session())
    rows = zs.fetch_models(_account())
    ids = [r["id"] for r in rows]
    assert ids == ["GLM-5.3", "GLM-5.3-Flash"]
    flash = rows[1]
    assert flash["context_window"] == 1_000_000
    assert flash["supports_image"] is True
    assert rows[0]["supports_image"] is False


def test_模型目录支持dict形态(monkeypatch):
    """上游有时给 `{id: {...}}` 而不是数组。两种都要能读。"""
    payload = {"data": {"builtinModels": {
        "a": {"modelId": "a", "name": "A"},
    }}}

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Session:
        trust_env = True

        def get(self, *a, **k):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(zs.requests, "Session", lambda: _Session())
    assert [r["id"] for r in zs.fetch_models(_account())] == ["a"]


def test_模型目录失败返回空表(monkeypatch):
    class _Session:
        trust_env = True

        def get(self, *a, **k):
            raise zs.requests.RequestException("boom")

        def close(self):
            pass

    monkeypatch.setattr(zs.requests, "Session", lambda: _Session())
    assert zs.fetch_models(_account()) == []


def test_上下文窗口缺失给保守值(monkeypatch):
    payload = {"data": {"builtinModels": [{"modelId": "x"}]}}

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Session:
        trust_env = True

        def get(self, *a, **k):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(zs.requests, "Session", lambda: _Session())
    rows = zs.fetch_models(_account())
    assert rows[0]["context_window"] > 0


# ── 异常类型绑定 ──────────────────────────────────────────────────────────

def test_异常类型被adapters绑定():
    from adapters import UpstreamError as shared

    assert zs._UPSTREAM_ERROR is shared
