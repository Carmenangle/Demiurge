"""Gemini Code Assist 对话链路测试（2026-12-01）。

## 这个渠道最绕，四个「与直觉相反」的点

| 点 | 直觉 | 实际 |
|---|---|---|
| `Accept` 头 | 流式该带 `text/event-stream` | **刻意不带**（抓包一致）|
| 请求体键序 | JSON 无所谓 | **必须字母序**，否则 400 |
| `thinkingBudget: -1` | 负数=没有思考 | **-1 是"自适应"**，必须照发 |
| `part.thought` | 都是正文 | `true` 是**思考**，混进正文用户会看到推理过程 |

## 端点实测

- `daily-cloudcode-pa.googleapis.com` → **ConnectTimeout**（我这边网络到不了）
- `daily-cloudcode-pa.sandbox.googleapis.com` → `401 Request had invalid
  authentication credentials. Expected OAuth 2 access token`

401 说明 **sandbox 端点活着、路径与认证方式都对**。
daily 超时也暴露了备用端点兜底的必要性。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gemini_sender as gm  # noqa: E402


def _account(**meta):
    return type("A", (), {
        "channel": "gemini", "api_key": "KEY",
        "credential_meta": meta or {"access_token": "TOK"},
    })()


# ── 端点与身份 ────────────────────────────────────────────────────────────

def test_端点两个镜像():
    assert len(gm.ENDPOINTS) == 2
    assert "daily-cloudcode-pa.googleapis.com" in gm.ENDPOINTS[0]
    assert "sandbox" in gm.ENDPOINTS[1]
    assert gm.STREAM_PATH == "/v1internal:streamGenerateContent?alt=sse"


def test_身份头伪装antigravity():
    """上游按这些头判"官方 IDE 客户端"。"""
    headers = gm.build_headers(_account())
    assert headers["User-Agent"] == "antigravity/4.3.0 (cmdc-pak)"
    assert headers["x-client-name"] == "antigravity"
    assert headers["x-vscode-sessionid"] == "proxy"
    assert headers["Authorization"] == "Bearer TOK"


def test_流式刻意不带Accept():
    """🔴 抓包一致：流式请求**不带** `Accept`。

    带上可能拿到非 SSE 响应，而那种失败看起来像"上游不返回内容"。
    """
    assert "Accept" not in gm.build_headers(_account())
    # 只有明确要求 JSON 时才带
    assert gm.build_headers(_account(), json_accept=True)["Accept"] == "application/json"


# ── 模型是合成的 ──────────────────────────────────────────────────────────

def test_上游只有一个真模型():
    assert gm.UPSTREAM_MODEL == "gemini-3.8-flash"


def test_档位派生四个模型id():
    ids = [row["id"] for row in gm.fetch_models(_account())]
    assert ids == [f"{gm.UPSTREAM_MODEL}-{tier}" for tier in gm.EFFORT_IDS]


def test_剥档位后缀():
    assert gm.canonical_model_id("gemini-3.8-flash-high") == "gemini-3.8-flash"
    assert gm.canonical_model_id("gemini-3.8-flash") == "gemini-3.8-flash"


def test_非法模型被拒():
    try:
        gm.model_spec("gpt-4")
    except ValueError as exc:
        assert "不在本渠道目录" in str(exc)
    else:
        raise AssertionError("非法模型应当被拒")


def test_档位对应思考预算():
    assert gm.model_spec("gemini-3.8-flash-low")["thinking_budget"] == 1000
    assert gm.model_spec("gemini-3.8-flash-medium")["thinking_budget"] == 4000
    assert gm.model_spec("gemini-3.8-flash-high")["thinking_budget"] == 10000
    assert gm.model_spec("gemini-3.8-flash-tiered")["thinking_budget"] == -1


def test_自适应档必须照发负一():
    """🔴 `-1` 是"自适应"，不是"关闭思考"。

    写成 `if budget >= 0: 发` 会让自适应档**静默**退化成服务端默认。
    """
    env = gm.build_request({
        "model": "gemini-3.8-flash-tiered",
        "messages": [{"role": "user", "content": "x"}],
    })
    config = env["request"]["generationConfig"]["thinkingConfig"]
    assert config["thinkingBudget"] == -1
    assert config["includeThoughts"] is True


# ── 请求体 ────────────────────────────────────────────────────────────────

def test_外层信封结构():
    """真正的 Gemini 请求在 `request` 里，外面包一层信封。"""
    env = gm.build_request({
        "model": "gemini-3.8-flash-medium",
        "messages": [{"role": "user", "content": "hi"}],
    })
    for key in ("model", "project", "request", "requestId", "userAgent"):
        assert key in env, key
    assert env["userAgent"] == "antigravity"
    assert env["requestId"].startswith("agent/")
    assert "contents" in env["request"]


def test_role映射assistant到model():
    """Gemini 的助手角色叫 `model`，不叫 `assistant`。"""
    env = gm.build_request({
        "model": "gemini-3.8-flash-medium",
        "messages": [
            {"role": "user", "content": "q"},
            {"role": "assistant", "content": "a"},
        ],
    })
    roles = [row["role"] for row in env["request"]["contents"]]
    assert roles == ["user", "model"]


def test_system提到systemInstruction():
    env = gm.build_request({
        "model": "gemini-3.8-flash-medium",
        "messages": [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": "hi"},
        ],
    })
    instruction = env["request"]["systemInstruction"]
    assert instruction["parts"][0]["text"] == "你是助手"
    # system 不能留在 contents 里
    assert all(row["role"] != "system" for row in env["request"]["contents"])


def test_空消息被拒():
    try:
        gm.build_request({"model": "gemini-3.8-flash-medium", "messages": []})
    except ValueError as exc:
        assert "没有可用的文本内容" in str(exc)
    else:
        raise AssertionError("空消息应当被拒")


def test_工具用functionDeclarations():
    env = gm.build_request({
        "model": "gemini-3.8-flash-medium",
        "messages": [{"role": "user", "content": "x"}],
        "tools": [{"name": "f", "description": "d", "parameters": {"type": "object"}}],
    })
    tools = env["request"]["tools"]
    assert tools[0]["functionDeclarations"][0]["name"] == "f"


# ── 字母序序列化 ──────────────────────────────────────────────────────────

def test_请求体按键字母序():
    """🔴 上游对字段顺序敏感，非字母序会 400。"""
    raw = gm.marshal_alphabetical({"z": 1, "a": {"y": 2, "b": 3}})
    assert raw == '{"a":{"b":3,"y":2},"z":1}'


def test_数组元素不重排():
    """只排 dict 的键，**不能**把数组顺序也打乱（那会破坏消息顺序）。"""
    raw = gm.marshal_alphabetical([{"b": 1, "a": 2}, {"d": 3, "c": 4}])
    assert raw == '[{"a":2,"b":1},{"c":4,"d":3}]'


# ── schema 清洗 ───────────────────────────────────────────────────────────

def test_schema多余键被剔除():
    """上游对多余键是**硬拒**（400），而 OpenAI 风格 schema 常带这些。"""
    cleaned = gm.sanitize_schema({
        "type": "object",
        "properties": {"x": {"type": "string"}},
        "additionalProperties": False,
        "$schema": "http://x",
        "title": "T",
    })
    assert "additionalProperties" not in cleaned
    assert "$schema" not in cleaned
    assert cleaned["type"] == "object"
    assert cleaned["title"] == "T"


def test_schema嵌套也被清洗():
    cleaned = gm.sanitize_schema({
        "type": "object",
        "properties": {"n": {"type": "object", "$ref": "#/x", "title": "N"}},
    })
    assert "$ref" not in cleaned["properties"]["n"]
    assert cleaned["properties"]["n"]["title"] == "N"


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


def test_思考不进正文():
    """🔴🔴 `part.thought === true` 是思考。

    混进正文会让用户看到模型把推理过程当答案贴出来。
    """
    response = _FakeResponse([
        'data: {"response":{"candidates":[{"content":{"parts":'
        '[{"text":"我在想","thought":true}]}}]}}',
        'data: {"response":{"candidates":[{"content":{"parts":'
        '[{"text":"答案"}]}}]}}',
    ])
    frames = _parse(gm.iter_openai_sse(response))
    deltas = [f["choices"][0]["delta"] for f in frames]
    assert any(d.get("reasoning_content") == "我在想" for d in deltas)
    assert any(d.get("content") == "答案" for d in deltas)
    # 思考不能出现在 content 里
    content = "".join(d.get("content", "") for d in deltas)
    assert "我在想" not in content


def test_解开response包装():
    """帧里多一层 `response`；只读外层会拿不到 candidates。"""
    response = _FakeResponse([
        'data: {"response":{"candidates":[{"content":{"parts":'
        '[{"text":"正文"}]}}]}}',
    ])
    frames = _parse(gm.iter_openai_sse(response))
    assert frames[0]["choices"][0]["delta"]["content"] == "正文"


def test_兼容无包装的帧():
    response = _FakeResponse([
        'data: {"candidates":[{"content":{"parts":[{"text":"直给"}]}}]}',
    ])
    frames = _parse(gm.iter_openai_sse(response))
    assert frames[0]["choices"][0]["delta"]["content"] == "直给"


def test_工具调用转成openai形状():
    response = _FakeResponse([
        'data: {"response":{"candidates":[{"content":{"parts":'
        '[{"functionCall":{"name":"f","args":{"a":1}}}]}}]}}',
    ])
    frames = _parse(gm.iter_openai_sse(response))
    call = frames[0]["choices"][0]["delta"]["tool_calls"][0]
    assert call["function"]["name"] == "f"
    assert json.loads(call["function"]["arguments"]) == {"a": 1}


def test_无内容时报可读错误():
    """上游 200 但没内容时不能静默成功——用户会以为"发出去了但没回"。"""
    response = _FakeResponse(['data: {"response":{"candidates":[]}}'])
    frames = _parse(gm.iter_openai_sse(response))
    assert frames
    assert frames[0]["type"] == "model_error"


def test_完全空响应也报错误():
    frames = _parse(gm.iter_openai_sse(_FakeResponse([])))
    assert frames
    assert frames[0]["type"] == "model_error"


def test_sse行解析():
    assert gm.parse_sse_line('data: {"a":1}') == '{"a":1}'
    assert gm.parse_sse_line("event: x") is None
    assert gm.parse_sse_line("data: [DONE]") is None
    assert gm.parse_sse_line("") is None


# ── 端点兜底 ──────────────────────────────────────────────────────────────

def test_daily挂了会用sandbox(monkeypatch):
    """实测 daily 端点在我这边 **ConnectTimeout**，sandbox 返回 401（活着）。

    没有备用兜底的话，daily 不可达就等于整个渠道不可用。
    """
    calls: list[str] = []

    class _Resp:
        status_code = 200
        text = ""

        def close(self):
            pass

    class _Session:
        trust_env = True

        def post(self, url, **kwargs):
            calls.append(url)
            if len(calls) == 1:
                raise gm.requests.RequestException("connect timeout")
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(gm.requests, "Session", lambda: _Session())
    gm.send_gemini(base_url="", api_key="", payload={
        "model": "gemini-3.8-flash-medium",
        "messages": [{"role": "user", "content": "x"}],
    }, stream=True, account=_account())
    assert len(calls) == 2
    assert "sandbox" in calls[1]


def test_两个端点都挂时报可读错误(monkeypatch):
    class _Session:
        trust_env = True

        def post(self, url, **kwargs):
            raise gm.requests.RequestException("down")

        def close(self):
            pass

    monkeypatch.setattr(gm.requests, "Session", lambda: _Session())
    try:
        gm.send_gemini(base_url="", api_key="", payload={
            "model": "gemini-3.8-flash-medium",
            "messages": [{"role": "user", "content": "x"}],
        }, stream=True, account=_account())
    except Exception as exc:  # noqa: BLE001
        assert "两个端点都不可用" in str(exc)
    else:
        raise AssertionError("应当报错")


# ── 注册 ──────────────────────────────────────────────────────────────────

def test_在gateway里登记了():
    from adapters import SENDERS
    import gateway

    assert gateway.CHANNEL_PROTOCOLS.get("gemini") == "gemini"
    assert "gemini" in SENDERS


def test_异常类型被绑定():
    from adapters import UpstreamError as shared

    assert gm._UPSTREAM_ERROR is shared


# ── project ───────────────────────────────────────────────────────────────

def test_项目号兜底常量():
    """探测不到项目号时的兜底。⚠️ 这是上游公开的消费者项目号，
    不是账号自己的——注释里写清了，免得误以为拿对了。"""
    assert gm.DEFAULT_PROJECT == "aicode-consumers"


def test_凭据里的项目号优先():
    env = gm.build_request(
        {"model": "gemini-3.8-flash-medium",
         "messages": [{"role": "user", "content": "x"}]},
        project="my-project-123",
    )
    assert env["project"] == "my-project-123"
