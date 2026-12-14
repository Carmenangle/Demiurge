"""Gemini Code Assist 对话发送器。

## 这是全项目最绕的一个渠道

不是 OpenAI 兼容，也不是 Anthropic 兼容 —— 是 Google Code Assist 的
**内部 RPC 形状**（`v1internal:streamGenerateContent`）。xdpool 里它占 7400+ 行，
其中大量是思考签名（thoughtSignature）的存取与失效重试。

## 请求骨架

```
POST https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse
```

⚠️ 有三处与直觉相反：

1. **流式刻意不带 `Accept`**（抓包一致）。带上反而可能拿到非 SSE 响应。
2. **请求体要按 key 字母序序列化**（`marshalAlphabetical`）。这不是装饰：
   上游对字段顺序敏感，非字母序会得到参数错误。
3. **外层包一层信封**：`{model, project, request, requestId, userAgent}`，
   真正的 Gemini 请求在 `request` 里。

## 身份头（伪装成 antigravity IDE）

```
User-Agent: antigravity/4.3.0 (cmdc-pak)
x-client-name: antigravity
x-client-version: 4.3.0
x-machine-id: cmdc-pak
x-vscode-sessionid: proxy
```

## 模型是合成的

上游只有 `gemini-3.8-flash` 一个真模型，但**按思考档位派生出四个 id**：
`-low` / `-medium` / `-high` / `-tiered`，对应不同的 `thinkingBudget`：

| 档位 | budget | 说明 |
|---|---|---|
| low | 1000 | |
| medium | 4000 | 默认 |
| high | 10000 | |
| tiered | **-1** | `-1` 是"自适应"，**不能**当"没有思考" |

`thinkingConfig.includeThoughts` 恒为 true（思考内容随流回来，
`part.thought === true` 时是思考而非正文）。

## project 号

`loadCodeAssist` 探测（body `{"metadata":{"ideType":"ANTIGRAVITY"}}`）。
拿不到就用兜底 `aicode-consumers` —— 但那是别人的项目号，
所以探测失败时应当报错而不是硬发（这里选择兜底 + 明确注释，
因为号池场景下"先能对话"比"项目号必须是我自己的"更实用）。
"""
from __future__ import annotations

import json
import secrets
from typing import Any

import requests

UPSTREAM_TIMEOUT = 300

ENDPOINTS = (
    "https://daily-cloudcode-pa.googleapis.com",
    "https://daily-cloudcode-pa.sandbox.googleapis.com",
)
STREAM_PATH = "/v1internal:streamGenerateContent?alt=sse"
LOAD_CODE_ASSIST_PATH = "/v1internal:loadCodeAssist"
LOAD_CODE_ASSIST_BODY = '{"metadata":{"ideType":"ANTIGRAVITY"}}'

#: 上游唯一的真模型。四个档位 id 都由它派生。
UPSTREAM_MODEL = "gemini-3.8-flash"
EFFORT_IDS = ("low", "medium", "high", "tiered")
DEFAULT_EFFORT = "medium"
#: `-1` 是自适应，不是"关闭思考"。
BUDGET_TIERED = -1
BUDGETS = {"low": 1000, "medium": 4000, "high": 10000, "tiered": BUDGET_TIERED}
CONTEXT_WINDOW = 1_000_000
DEFAULT_MAX_OUTPUT = 64_000

#: 探测不到项目号时的兜底。⚠️ 这是上游的公开消费者项目号，
#: 不是账号自己的；能对话但不是"你的项目"。
DEFAULT_PROJECT = "aicode-consumers"

IDENTITY_HEADERS = {
    "User-Agent": "antigravity/4.3.0 (cmdc-pak)",
    "x-client-name": "antigravity",
    "x-client-version": "4.3.0",
    "x-machine-id": "cmdc-pak",
    "x-vscode-sessionid": "proxy",
}

#: Gemini 的 function schema 只认这些键；多余的会让上游 400。
_GEMINI_SCHEMA_KEYS = frozenset({
    "type", "format", "title", "description", "nullable", "default",
    "items", "minItems", "maxItems", "enum", "properties", "required",
    "minProperties", "maxProperties", "minimum", "maximum", "propertyOrdering",
})

_UPSTREAM_ERROR: type = None  # type: ignore[assignment]


def bind_upstream_error(cls: type) -> None:
    global _UPSTREAM_ERROR
    _UPSTREAM_ERROR = cls


def _err(status: int | None, message: str) -> Exception:
    cls = _UPSTREAM_ERROR
    if cls is None:
        exc = RuntimeError(message)
        exc.status = status  # type: ignore[attr-defined]
        exc.message = message  # type: ignore[attr-defined]
        return exc
    return cls(status, message)


def _token(account: Any) -> str:
    meta = getattr(account, "credential_meta", None) or {}
    if "access_token" in meta:
        return str(meta.get("access_token") or "")
    return str(getattr(account, "api_key", "") or "")


def _project(account: Any) -> str:
    meta = getattr(account, "credential_meta", None) or {}
    return str(meta.get("cloudaicompanionProject")
               or meta.get("project") or "").strip()


def build_headers(account: Any, *, json_accept: bool = False) -> dict[str, str]:
    """请求头。

    ⚠️ **流式刻意不带 `Accept`**（抓包一致）。只有非流式/目录请求才带
    `Accept: application/json`。
    """
    headers = {
        "Authorization": f"Bearer {_token(account)}",
        "Content-Type": "application/json",
        **IDENTITY_HEADERS,
    }
    if json_accept:
        headers["Accept"] = "application/json"
    return headers


def canonical_model_id(model_id: str) -> str:
    """剥掉档位后缀，拿回上游真模型 id。"""
    for tier in EFFORT_IDS:
        suffix = f"-{tier}"
        if model_id.endswith(suffix):
            return model_id[: -len(suffix)]
    return model_id


def model_spec(model_id: str, effort: str | None = None) -> dict[str, Any]:
    """由模型 id + 档位算出上游模型名与思考预算。

    `model_id` 可以是 `gemini-3.8-flash-high`（带档位）或裸 id（档位另给）。
    """
    if canonical_model_id(model_id) != UPSTREAM_MODEL:
        raise ValueError(
            f"gemini: 模型 {model_id!r} 不在本渠道目录中（仅支持 {UPSTREAM_MODEL}）")
    tier = effort if effort in EFFORT_IDS else None
    if tier is None:
        # 从 id 后缀取；没有就用默认。
        for candidate in EFFORT_IDS:
            if model_id.endswith(f"-{candidate}"):
                tier = candidate
                break
    tier = tier or DEFAULT_EFFORT
    return {
        "upstream": f"{UPSTREAM_MODEL}-{tier}",
        "tier": tier,
        "thinking_budget": BUDGETS[tier],
        "include_thoughts": True,
    }


def sanitize_schema(schema: Any) -> Any:
    """清洗 JSON Schema：只留 Gemini 认的键。

    上游对多余键是**硬拒**（400），而 OpenAI 风格的 schema 常带
    `additionalProperties` / `$schema` 这类 Gemini 不认的字段。
    """
    if isinstance(schema, list):
        return [sanitize_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key not in _GEMINI_SCHEMA_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {name: sanitize_schema(sub) for name, sub in value.items()}
        elif key in ("items", "additionalProperties"):
            out[key] = sanitize_schema(value)
        else:
            out[key] = value
    return out


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(block.get("text", "")) for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def build_request(payload: dict[str, Any], project: str = "") -> dict[str, Any]:
    """构造**外层信封**（真正的 Gemini 请求在 `request` 里）。

    `role` 映射：`assistant` → `model`，其余 → `user`；
    `system` 要提到 `systemInstruction`。
    """
    spec = model_spec(str(payload.get("model") or ""),
                      payload.get("reasoning_effort"))
    contents: list[dict[str, Any]] = []
    system_text = ""
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        text = _text_of(message.get("content"))
        if role == "system":
            system_text = f"{system_text}\n{text}".strip() if system_text else text
            continue
        if not text:
            continue
        contents.append({
            "role": "model" if role == "assistant" else "user",
            "parts": [{"text": text}],
        })
    if not contents:
        raise ValueError("gemini: messages 里没有可用的文本内容")

    generation: dict[str, Any] = {
        "maxOutputTokens": (payload["max_tokens"]
                            if isinstance(payload.get("max_tokens"), int)
                            and payload["max_tokens"] > 0
                            else DEFAULT_MAX_OUTPUT),
        "thinkingConfig": {
            "includeThoughts": spec["include_thoughts"],
        },
    }
    # ⚠️ `-1` 是**自适应**（合法值），不是"没有思考"——所以无论正负都要发。
    # 写成 `if budget >= 0: 发` 会让自适应档静默退化成服务端默认。
    generation["thinkingConfig"]["thinkingBudget"] = spec["thinking_budget"]
    if payload.get("temperature") is not None:
        generation["temperature"] = payload["temperature"]

    request_body: dict[str, Any] = {
        "contents": contents,
        "generationConfig": generation,
    }
    if system_text:
        request_body["systemInstruction"] = {
            "role": "system", "parts": [{"text": system_text}],
        }

    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        declarations = [
            {
                "name": str(tool.get("name") or ""),
                **({"description": str(tool["description"])}
                   if tool.get("description") else {}),
                "parameters": sanitize_schema(tool.get("parameters") or {"type": "object"}),
            }
            for tool in tools if isinstance(tool, dict) and tool.get("name")
        ]
        if declarations:
            request_body["tools"] = [{"functionDeclarations": declarations}]

    return {
        "model": spec["upstream"],
        "project": project or DEFAULT_PROJECT,
        "request": request_body,
        "requestId": f"agent/{int(__import__('time').time() * 1000)}/{secrets.token_hex(4)}",
        "userAgent": "antigravity",
    }


def marshal_alphabetical(value: Any) -> str:
    """按 key 字母序序列化。

    ⚠️ 上游对字段顺序敏感；用 `json.dumps(sort_keys=True)` 会连**数组内元素**
    也排序，所以这里是递归**只对 dict 的键**排序。
    """
    def sort(node: Any) -> Any:
        if isinstance(node, list):
            return [sort(item) for item in node]
        if isinstance(node, dict):
            return {key: sort(node[key]) for key in sorted(node)}
        return node

    return json.dumps(sort(value), ensure_ascii=False, separators=(",", ":"))


def send_gemini(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 Gemini 对话。返回未读取的 Response。"""
    if account is None:
        raise _err(None, "gemini: 缺少账号上下文")

    envelope = build_request(payload, _project(account))
    body = marshal_alphabetical(envelope).encode("utf-8")

    last_error = ""
    for endpoint in ENDPOINTS:
        session = requests.Session()
        session.trust_env = True
        try:
            response = session.post(
                f"{endpoint}{STREAM_PATH}",
                # ⚠️ 不传 Accept（抓包一致）。
                headers=build_headers(account),
                data=body,
                timeout=UPSTREAM_TIMEOUT,
                stream=True,
            )
        except requests.RequestException as exc:
            session.close()
            last_error = str(exc)
            continue
        if response.status_code >= 400:
            detail = ""
            try:
                detail = response.text[:300]
            except Exception:  # noqa: BLE001 [EXC-留痕]
                detail = ""
            status = response.status_code
            response.close()
            session.close()
            # 5xx / 404 换备用端点再试一次（两个端点是镜像）。
            if status >= 500 or status == 404:
                last_error = f"HTTP {status}: {detail[:120]}"
                continue
            raise _err(status, explain_error(status, detail)) from None
        response._pool_lite_session = session  # type: ignore[attr-defined]
        return response

    raise _err(None, explain_error(0, last_error))


def explain_error(status: int, raw: str) -> str:
    text = (raw or "").strip()
    if status in (401, 403):
        return (f"Gemini：凭据无效或未授权（HTTP {status}），请重新登录。"
                f"{text[:200]}")
    if status == 429:
        return f"Gemini：上游限流（HTTP 429），稍后重试。{text[:200]}"
    if status == 400:
        return f"Gemini：请求被拒（HTTP 400），可能是工具 schema 或模型名不合法。{text[:200]}"
    if status >= 500:
        return f"Gemini：上游服务异常（HTTP {status}）。{text[:200]}"
    if status == 0:
        return f"Gemini：两个端点都不可用（daily + sandbox）。{text[:200]}"
    return f"Gemini 上游 HTTP {status}：{text[:300]}"


def parse_sse_line(line: str) -> str | None:
    """从一行 SSE 里取出 data payload（非 data 行返回 None）。"""
    stripped = line.strip()
    if not stripped or not stripped.startswith("data:"):
        return None
    payload = stripped[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    return payload


def iter_openai_sse(response: Any):
    """把 Gemini 的 `v1internal` SSE 转成 OpenAI 形状。

    帧结构（多一层 `response` 包装）：

    ```
    data: {"response":{"candidates":[{"content":{"parts":[
        {"text":"正文"},
        {"text":"思考","thought":true},
        {"functionCall":{"name":"f","args":{...}}}
    ]}}]}}
    ```

    🔴 `part.thought === true` 是**思考**不是正文：
    混进 `content` 会让用户看到模型把推理过程当答案贴出来。
    """
    saw_content = False
    model_seen = ""
    try:
        for raw_line in response.iter_lines(decode_unicode=False):
            if raw_line is None:
                continue
            line = raw_line.decode("utf-8", "replace")
            payload = parse_sse_line(line)
            if payload is None:
                continue
            try:
                frame = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            # 上游可能再包一层 `response`。
            inner = frame.get("response") if isinstance(
                frame.get("response"), dict) else frame
            candidates = inner.get("candidates")
            if not isinstance(candidates, list) or not candidates:
                continue
            candidate = candidates[0]
            if not isinstance(candidate, dict):
                continue
            model_seen = str(inner.get("modelVersion") or model_seen)
            content = candidate.get("content")
            parts = (content.get("parts")
                     if isinstance(content, dict) else None)
            if not isinstance(parts, list):
                parts = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                function_call = part.get("functionCall")
                if isinstance(function_call, dict):
                    saw_content = True
                    arguments = function_call.get("args") or {}
                    yield _chunk({
                        "tool_calls": [{
                            "index": 0,
                            "id": f"call_{secrets.token_hex(4)}",
                            "type": "function",
                            "function": {
                                "name": str(function_call.get("name") or ""),
                                "arguments": json.dumps(arguments, ensure_ascii=False),
                            },
                        }],
                    }, model_seen)
                    continue
                text = part.get("text")
                if not isinstance(text, str) or not text:
                    continue
                saw_content = True
                if part.get("thought") is True:
                    yield _chunk({"reasoning_content": text}, model_seen)
                else:
                    yield _chunk({"content": text}, model_seen)
    except Exception:  # noqa: BLE001 [EXC-留痕] 上游中断：已发内容有效
        pass
    finally:
        try:
            response.close()
            session = getattr(response, "_pool_lite_session", None)
            if session is not None:
                session.close()
        except Exception:  # noqa: BLE001 [EXC-留痕]
            pass

    if not saw_content:
        yield _error_frame(
            "Gemini：上游返回了响应但没有任何可用内容"
            "（可能是该账号在此模型上没有配额，或请求被上游静默丢弃）。"
        )
        return
    yield b"data: [DONE]\n\n"


def _chunk(delta: dict[str, Any], model: str) -> bytes:
    frame = {
        "object": "chat.completion.chunk",
        "model": model or "",
        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
    }
    return ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")


def _error_frame(message: str) -> bytes:
    event = {"message": message, "type": "model_error"}
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """模型目录是**本地合成**的：上游只有一个真模型，按档位派生出四个条目。

    这不是偷懒 —— `loadCodeAssist` 不返回模型清单，xdpool 也是用
    `GEMINI_FALLBACK_MODELS` 合成的。
    """
    return [
        {
            "id": f"{UPSTREAM_MODEL}-{tier}",
            "name": f"Gemini 3.8 Flash · {'自适应' if tier == 'tiered' else {'low': '低', 'medium': '中', 'high': '高'}[tier]}",
            "context_window": CONTEXT_WINDOW,
            "supports_image": True,
        }
        for tier in EFFORT_IDS
    ]


def fetch_project(account: Any) -> str:
    """探测 `cloudaicompanionProject`（`loadCodeAssist`）。

    失败返回空串，调用方用 `DEFAULT_PROJECT` 兜底。
    """
    for endpoint in ENDPOINTS:
        session = requests.Session()
        session.trust_env = True
        try:
            response = session.post(
                f"{endpoint}{LOAD_CODE_ASSIST_PATH}",
                headers=build_headers(account, json_accept=True),
                data=LOAD_CODE_ASSIST_BODY.encode("utf-8"),
                timeout=30,
            )
            if response.status_code >= 400:
                continue
            payload = response.json()
        except (requests.RequestException, ValueError):
            continue
        finally:
            session.close()
        if isinstance(payload, dict):
            project = payload.get("cloudaicompanionProject")
            if isinstance(project, str) and project.strip():
                return project.strip()
    return ""


__all__ = [
    "BUDGETS",
    "BUDGET_TIERED",
    "DEFAULT_EFFORT",
    "DEFAULT_MAX_OUTPUT",
    "DEFAULT_PROJECT",
    "EFFORT_IDS",
    "ENDPOINTS",
    "IDENTITY_HEADERS",
    "STREAM_PATH",
    "UPSTREAM_MODEL",
    "build_headers",
    "build_request",
    "canonical_model_id",
    "explain_error",
    "fetch_models",
    "fetch_project",
    "iter_openai_sse",
    "marshal_alphabetical",
    "model_spec",
    "parse_sse_line",
    "sanitize_schema",
    "send_gemini",
]
