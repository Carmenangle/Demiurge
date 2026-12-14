"""MiniMax 对话链路测试（2026-12-01）。

## 协议要点

Anthropic messages —— 与 ZCode 同源但更简单：
- `content` 是块数组，`system` 在顶层；
- 工具用 `input_schema`（不是 `parameters`）；
- `stop` 要改名成 `stop_sequences`；
- 思考走 `thinking: {type: adaptive|disabled}` + `output_config.effort`。

## 端点已实测（无凭据）

| 请求 | 响应 |
|---|---|
| 带假 token | `401 {"code":401,"message":"auth failed"}` |
| 不带 token | `401 {"code":401,"message":"token is required"}` |

**能区分"token 错"和"没 token"**，说明路径与认证方式都对。

## ⚠️ 验证边界

号池里**没有** minimax 账号，所以：
- ✅ 可确定：端点、请求头、body 形状、错误分类（都对照源码 + 实测 401）；
- ❌ 不能声称：真实对话可用（没跑过带有效凭据的请求）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import minimax_sender as mm  # noqa: E402


def _account(**meta):
    return type("A", (), {
        "channel": "minimax", "api_key": "KEY",
        "credential_meta": meta or {"access_token": "TOK"},
    })()


# ── 端点与头 ──────────────────────────────────────────────────────────────

def test_端点与产品常量():
    assert mm.API_HOST == "https://agent.minimax.cn"
    assert mm.MODELS_PATH == "/mavis/api/v1/models"
    assert mm.INFER_PATH == "/mavis/api/v1/llm/v1/messages"
    # 模型目录要带这两个参数，缺了返回不了
    assert mm.REGION == "cn"
    assert mm.BUILD_ENV == "prod"


def test_请求头只要Bearer():
    """MiniMax 比 ZCode 简单得多：没有那套 `X-ZCode-*` 指纹头。"""
    headers = mm.build_headers(_account())
    assert headers["Authorization"] == "Bearer TOK"
    assert headers["Accept"] == "text/event-stream"
    assert headers["Content-Type"] == "application/json"
    # 不该混入别的渠道的头
    assert not any(key.startswith("X-ZCode") for key in headers)


def test_token不静默回落到api_key():
    """🔴 `access_token` 存在就用它，即使为空。

    回落会把"令牌真的丢了"掩盖成另一个凭据，得到一个看不懂的 401。
    """
    account = type("A", (), {
        "channel": "minimax", "api_key": "FALLBACK",
        "credential_meta": {"access_token": ""},
    })()
    assert mm.build_headers(account)["Authorization"] == "Bearer "


# ── Anthropic 请求体 ──────────────────────────────────────────────────────

def test_content转成块数组():
    body = mm.build_body({
        "model": "m", "messages": [{"role": "user", "content": "hi"}],
    })
    assert body["messages"][0]["content"] == [{"type": "text", "text": "hi"}]
    assert body["stream"] is True


def test_system提到顶层且是字符串():
    """MiniMax 的 `system` 是**字符串**（不是 ZCode 的块数组）。"""
    body = mm.build_body({
        "model": "m",
        "messages": [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": "hi"},
        ],
    })
    assert body["system"] == "你是助手"
    assert all(m["role"] != "system" for m in body["messages"])


def test_多个system被合并():
    body = mm.build_body({
        "model": "m",
        "messages": [
            {"role": "system", "content": "A"},
            {"role": "system", "content": "B"},
            {"role": "user", "content": "x"},
        ],
    })
    assert "A" in body["system"] and "B" in body["system"]


def test_stop改名成stop_sequences():
    """Anthropic 叫 `stop_sequences`；送 `stop` 会被拒。"""
    body = mm.build_body({
        "model": "m", "messages": [], "stop": ["END", "STOP"],
    })
    assert body["stop_sequences"] == ["END", "STOP"]
    assert "stop" not in body


def test_工具用input_schema():
    body = mm.build_body({
        "model": "m", "messages": [],
        "tools": [{"name": "f", "description": "d", "parameters": {"type": "object"}}],
    })
    assert body["tools"][0]["input_schema"] == {"type": "object"}
    assert "parameters" not in body["tools"][0]


def test_无名工具被剔除且不留空数组():
    """过滤后为空时不能留 `tools: []`——上游会报参数错误。"""
    body = mm.build_body({"model": "m", "messages": [], "tools": [{"parameters": {}}]})
    assert "tools" not in body


def test_思考强度映射():
    """`none` → disabled；有强度 → adaptive + output_config.effort。"""
    off = mm.build_body({"model": "m", "messages": [], "reasoning_effort": "none"})
    assert off["thinking"] == {"type": "disabled"}
    assert "output_config" not in off

    on = mm.build_body({"model": "m", "messages": [], "reasoning_effort": "high"})
    assert on["thinking"] == {"type": "adaptive"}
    assert on["output_config"] == {"effort": "high"}


def test_不指定强度时不动思考字段():
    body = mm.build_body({"model": "m", "messages": []})
    assert "thinking" not in body
    assert "output_config" not in body


def test_max_tokens可选():
    """与 Anthropic 不同：MiniMax 的 max_tokens 可以不传（不硬塞默认值）。"""
    without = mm.build_body({"model": "m", "messages": []})
    assert "max_tokens" not in without
    with_max = mm.build_body({"model": "m", "messages": [], "max_tokens": 64})
    assert with_max["max_tokens"] == 64


def test_未知role归到user():
    body = mm.build_body({
        "model": "m", "messages": [{"role": "tool", "content": "x"}],
    })
    assert body["messages"][0]["role"] == "user"


# ── 错误处理 ──────────────────────────────────────────────────────────────

def test_401翻成可读中文():
    text = mm.explain_error(401, '{"code":401,"message":"auth failed"}')
    assert "凭据" in text
    assert "401" in text


def test_没带token时提示更具体():
    """`token is required` 和 `auth failed` 是两种不同的问题：
    前者是凭据为空，后者是凭据错了。混为一谈会让用户白折腾。"""
    text = mm.explain_error(401, '{"code":401,"message":"token is required"}')
    assert "没带令牌" in text


def test_其它状态码也翻成中文():
    assert "拒绝" in mm.explain_error(403, "")
    assert "限流" in mm.explain_error(429, "")
    assert "服务异常" in mm.explain_error(503, "")


def test_认不出的错误保留code与原文():
    text = mm.explain_error(400, '{"code":1234,"message":"bad param"}')
    assert "1234" in text
    assert "bad param" in text


# ── 模型目录 ──────────────────────────────────────────────────────────────

def test_模型目录按model_order排序(monkeypatch):
    """`models` 是 **dict 不是数组**，`model_order` 决定展示顺序
    （上游有意图：把推荐的排前面）。"""
    payload = {"providers": [{
        "providerId": "minimax",
        "config": {
            "models": {
                "b-model": {"name": "B", "maxInputTokens": 100000},
                "a-model": {"name": "A", "maxInputTokens": 200000},
            },
            # 顺序：a 在前
            "model_order": ["a-model", "b-model"],
        },
    }]}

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

    monkeypatch.setattr(mm.requests, "Session", lambda: _Session())
    rows = mm.fetch_models(_account())
    assert [r["id"] for r in rows] == ["a-model", "b-model"]
    assert rows[0]["context_window"] == 200000


def test_模型目录只取minimax这个provider(monkeypatch):
    payload = {"providers": [
        {"providerId": "other", "config": {"models": {"x": {}}}},
        {"providerId": "minimax", "config": {"models": {"m": {"name": "M"}}}},
    ]}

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

    monkeypatch.setattr(mm.requests, "Session", lambda: _Session())
    assert [r["id"] for r in mm.fetch_models(_account())] == ["m"]


def test_模型目录识别图片能力(monkeypatch):
    payload = {"providers": [{"providerId": "minimax", "config": {
        "models": {
            "vision": {"modalities": {"input": ["text", "image"]}},
            "text": {"modalities": {"input": ["text"]}},
        },
    }}]}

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

    monkeypatch.setattr(mm.requests, "Session", lambda: _Session())
    rows = {r["id"]: r for r in mm.fetch_models(_account())}
    assert rows["vision"]["supports_image"] is True
    assert rows["text"]["supports_image"] is False


def test_模型目录失败返回空表(monkeypatch):
    class _Session:
        trust_env = True

        def get(self, *a, **k):
            raise mm.requests.RequestException("boom")

        def close(self):
            pass

    monkeypatch.setattr(mm.requests, "Session", lambda: _Session())
    assert mm.fetch_models(_account()) == []


def test_模型目录结构异常返回空表():
    for bad in (None, [], {"providers": "x"},
                {"providers": [{"providerId": "minimax"}]},
                {"providers": [{"providerId": "minimax", "config": {"models": "x"}}]}):

        class _Resp:
            status_code = 200

            def json(self, payload=bad):
                return payload

        class _Session:
            trust_env = True

            def get(self, *a, **k):
                return _Resp()

            def close(self):
                pass

        # 逐个用 monkeypatch 太啰嗦，这里直接换 Session 类
        original = mm.requests.Session
        mm.requests.Session = lambda: _Session()
        try:
            assert mm.fetch_models(_account()) == [], bad
        finally:
            mm.requests.Session = original


# ── 异常与注册 ────────────────────────────────────────────────────────────

def test_异常类型被adapters绑定():
    from adapters import UpstreamError as shared

    assert mm._UPSTREAM_ERROR is shared


def test_在gateway里登记了协议():
    from adapters import SENDERS
    import gateway

    assert gateway.CHANNEL_PROTOCOLS.get("minimax") == "minimax"
    assert "minimax" in SENDERS
