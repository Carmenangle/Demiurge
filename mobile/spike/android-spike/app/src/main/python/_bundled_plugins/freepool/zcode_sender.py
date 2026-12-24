"""ZCode（智谱）对话发送器 + 模型目录。

## 协议：Anthropic messages

```
POST https://zcode.z.ai/api/v1/zcode-plan/anthropic/v1/messages
Authorization: Bearer <zcode_jwt>
anthropic-version: 2023-06-01
body: 标准 Anthropic messages（content 是块数组，stream: true）
```

响应是**标准 Anthropic SSE**（`event: content_block_delta` + `delta.text`），
不是 OpenAI 形状。所以要自己转。

## 🔴 这个渠道的"静默空响应"

实测（2026-12-01，真实账号）：

```
HTTP 200  Content-Type: application/json
{"code":0,"msg":"","logid":"..."}
```

**没有任何内容，也没有流。** 试过 6 种 body 变体（块数组/纯字符串/加 system/
非流式/换模型）**全部一样**，所以不是请求格式问题。

xdpool 源码对这种情况有明确说明（`zcodeEntitlementErrorMessage`）：

> 账号在模型 "X" 上的额度已用尽或没有可用权益
> （上游返回 200 但没有任何内容，请求未送达模型）

也就是说：**认证过了、请求被接受，但这个账号在该模型上没有权益。**
必须把这句话如实告诉用户——否则用户只会看到"HTTP 200 但没有回答"，
完全无法判断是自己账号的问题还是插件坏了。

## token 身份

JWT 解出来是 `{user_id, token_version, sub, iat}`，**没有 exp**（不过期）。
它**不是** coding-plan 凭据：拿它打 `api.z.ai` 会得到
`{"error":{"message":"token expired or incorrect","type":"401"}}`。
所以它走的是 **start-plan** 渠道（`zcode.z.ai`），不是 `api.z.ai`。
"""
from __future__ import annotations

import json
from typing import Any

import requests

UPSTREAM_TIMEOUT = 300

ORIGIN = "https://zcode.z.ai"
MESSAGES_PATH = "/api/v1/zcode-plan/anthropic/v1/messages"
CONFIGS_PATH = "/api/v1/client/configs"
APP_VERSION = "3.14.3"

_UPSTREAM_ERROR: type = None  # type: ignore[assignment]


def bind_upstream_error(cls: type) -> None:
    """由 `adapters` 在登记时注入共享 UpstreamError（同 buddy/cline 的理由）。"""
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


def build_headers(account: Any) -> dict[str, str]:
    """构造请求头（`buildZcodeHeaders`）。

    这些 `X-ZCode-*` 头不是装饰：服务端按它们判"官方客户端"。
    `X-Device-Mid` 在凭据里有就带上——它是设备指纹。
    """
    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    app_version = str(meta.get("app_version") or APP_VERSION)
    headers = {
        "User-Agent": f"ZCode/{app_version}",
        "HTTP-Referer": ORIGIN,
        "X-ZCode-App-Version": app_version,
        "X-Release-Channel": "stable",
        "X-Client-Language": "zh-CN",
        "X-Client-Timezone": "Asia/Shanghai",
        "X-Platform": "win32",
        "X-Os-Category": "windows",
        "Authorization": f"Bearer {token}",
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    device_mid = str(meta.get("device_mid") or "")
    if device_mid:
        headers["X-Device-Mid"] = device_mid
    return headers


def to_anthropic_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """把 OpenAI 形状的 messages 转成 Anthropic 形状。

    关键差异：`content` 必须是**块数组** `[{type:"text",text:...}]`。
    Anthropic 也要求消息 role 只能是 `user` / `assistant`（没有 `system`），
    system 要单独放到顶层 `system` 字段。
    """
    out: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        if role == "system":
            continue  # 由 build_body 提到顶层
        if role not in ("user", "assistant"):
            role = "user"
        content = message.get("content")
        if isinstance(content, str):
            blocks = [{"type": "text", "text": content}]
        elif isinstance(content, list):
            blocks = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    blocks.append({"type": "text", "text": str(block.get("text", ""))})
                elif block.get("type") in ("image", "image_url", "input_image"):
                    blocks.append(block)  # 原样传，Anthropic 认这个形状
        else:
            blocks = [{"type": "text", "text": ""}]
        if not blocks:
            blocks = [{"type": "text", "text": ""}]
        out.append({"role": role, "content": blocks})
    return out


def _system_text(payload: dict[str, Any]) -> str:
    """收集所有 system 消息的文本（Anthropic 要求放顶层）。"""
    parts: list[str] = []
    for message in payload.get("messages") or []:
        if isinstance(message, dict) and message.get("role") == "system":
            content = message.get("content")
            if isinstance(content, str):
                parts.append(content)
            elif isinstance(content, list):
                parts.extend(
                    str(block.get("text", "")) for block in content
                    if isinstance(block, dict) and block.get("type") == "text"
                )
    return "\n".join(part for part in parts if part)


def build_body(payload: dict[str, Any]) -> dict[str, Any]:
    """构造 Anthropic messages 请求体。"""
    body: dict[str, Any] = {
        "model": str(payload.get("model") or ""),
        "messages": to_anthropic_messages(payload),
        "stream": True,
    }
    system = _system_text(payload)
    if system:
        body["system"] = [{"type": "text", "text": system}]
    max_tokens = payload.get("max_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        body["max_tokens"] = max_tokens
    else:
        # Anthropic 要求 max_tokens 必填；缺失时给一个保守值。
        body["max_tokens"] = 8192
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        converted = [
            {
                "name": str(tool.get("name") or ""),
                **({"description": str(tool["description"])}
                   if tool.get("description") else {}),
                "input_schema": tool.get("parameters") or {"type": "object"},
            }
            for tool in tools if isinstance(tool, dict) and tool.get("name")
        ]
        # 🔴 过滤后可能一个不剩（工具都没名字）：此时**不能**留下空 `tools`
        # ——Anthropic 见到空数组会报参数错误，而不是"没有工具"。
        if converted:
            body["tools"] = converted
    return body


def send_zcode(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 ZCode 对话。返回未读取的 Response。"""
    if account is None:
        raise _err(None, "zcode: 缺少账号上下文")

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{ORIGIN}{MESSAGES_PATH}",
            headers={**build_headers(account), "Accept": "text/event-stream"},
            json=build_body(payload),
            timeout=UPSTREAM_TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"ZCode 连接失败：{exc}") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.text[:300]
        except Exception:  # noqa: BLE001 [EXC-留痕] 读错误体失败不该掩盖状态码
            detail = ""
        status = response.status_code
        response.close()
        session.close()
        raise _err(status, explain_error(status, detail)) from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


def explain_error(status: int, raw: str) -> str:
    """把上游错误翻成可读原因；认不出来原样带上原文。"""
    text = (raw or "").strip()
    if status == 401:
        return f"ZCode：凭据无效或已过期（HTTP 401），请重新登录。{text[:200]}"
    if status == 403:
        return f"ZCode：访问被拒绝（HTTP 403），可能是账号受限。{text[:200]}"
    if status == 429:
        return f"ZCode：上游限流（HTTP 429），稍后重试。{text[:200]}"
    if status >= 500:
        return f"ZCode：上游服务异常（HTTP {status}）。{text[:200]}"
    return f"ZCode 上游 HTTP {status}：{text[:300]}"


#: `code:0` 但无内容 = 额度/权益问题（xdpool 的 `zcodeEntitlementErrorMessage` 同口径）。
ENTITLEMENT_MESSAGE = (
    "ZCode：该账号在此模型上没有可用权益或额度已用尽"
    "（上游返回 200 但没有任何内容，请求未送达模型）。"
    "请等待免费额度按自然日重置、改用其它模型，或换一个有权益的账号。"
)


def iter_openai_sse(response: Any):
    """把 Anthropic SSE 转成 OpenAI 形状。

    Anthropic 的事件形状：

    ```
    event: content_block_delta
    data: {"delta":{"type":"text_delta","text":"文字"}}
    ```

    而客户端要的是 `data: {"choices":[{"delta":{"content":"文字"}}]}`。

    🔴 还要处理"**200 但整个响应体没有任何事件**"这种情况：
    此时必须抛出一个可读的错误，而不是静默地送一个 `[DONE]` ——
    后者会让用户看到"消息发出去了、模型一个字都没回"，
    完全无法判断是自己账号没权益还是插件坏了（实测这个账号就是这样）。
    """
    done_sent = False
    saw_content = False
    saw_any_event = False
    model_seen = ""
    raw_body: list[str] = []
    try:
        for raw_line in response.iter_lines(decode_unicode=False):
            if raw_line is None:
                continue
            line = raw_line.decode("utf-8", "replace").strip()
            if not line:
                continue
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            saw_any_event = True
            raw_body.append(payload[:120])
            try:
                frame = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            # 上游把业务错误塞在 code/msg 里（HTTP 200）。
            if frame.get("code") not in (None, 0):
                message = str(frame.get("msg") or payload)[:300]
                yield _error_frame(f"ZCode 上游错误 {frame.get('code')}：{message}",
                                   frame.get("code"))
                done_sent = True
                return
            event_type = str(frame.get("type") or "")
            model_seen = str(frame.get("model") or model_seen)
            if event_type == "content_block_delta":
                delta = frame.get("delta") or {}
                if isinstance(delta, dict):
                    text = delta.get("text")
                    if isinstance(text, str) and text:
                        saw_content = True
                        yield _chunk({"content": text}, model_seen)
                    thinking = delta.get("thinking")
                    if isinstance(thinking, str) and thinking:
                        saw_content = True
                        yield _chunk({"reasoning_content": thinking}, model_seen)
            elif event_type == "message_stop":
                yield _chunk({}, model_seen, finish_reason="stop")
                done_sent = True
                return
            elif event_type == "error":
                message = str((frame.get("error") or {}).get("message") or payload)[:300]
                yield _error_frame(message)
                done_sent = True
                return
    except Exception:  # noqa: BLE001 [EXC-留痕] 上游中断：已发内容有效
        pass
    finally:
        try:
            response.close()
            session = getattr(response, "_pool_lite_session", None)
            if session is not None:
                session.close()
        except Exception:  # noqa: BLE001 [EXC-留痕] 关闭失败不影响响应
            pass

    # 🔴 整个响应没有任何内容：这是"额度/权益"问题，必须明说。
    if not saw_content:
        hint = ENTITLEMENT_MESSAGE
        if saw_any_event and raw_body:
            hint += f"（上游原始响应：{raw_body[0][:100]}）"
        yield _error_frame(hint)
        return
    if not done_sent:
        yield b"data: [DONE]\n\n"


def _chunk(delta: dict[str, Any], model: str,
           finish_reason: str | None = None) -> bytes:
    frame = {
        "object": "chat.completion.chunk",
        "model": model or "",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")


def _error_frame(message: str, code: Any = None) -> bytes:
    event: dict[str, Any] = {"message": message, "type": "model_error"}
    if code is not None:
        event["code"] = code
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """从 `/api/v1/client/configs` 拉**实时**模型目录（`data.builtinModels`）。

    返回 `[{id, name, context_window, max_output, supports_image}]`。
    失败返回空表（目录拉不到不该让管理面报错）。
    """
    headers = build_headers(account)
    headers["Accept"] = "application/json"
    headers.pop("Content-Type", None)
    app_version = str((getattr(account, "credential_meta", None) or {})
                      .get("app_version") or APP_VERSION)

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            f"{ORIGIN}{CONFIGS_PATH}",
            headers=headers,
            params={"app_version": app_version, "platform": "unknown"},
            timeout=30,
        )
        if response.status_code >= 400:
            return []
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []
    finally:
        session.close()

    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    rows = data.get("builtinModels")
    if isinstance(rows, dict):
        rows = list(rows.values())
    if not isinstance(rows, list):
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("modelId") or row.get("id") or "").strip()
        if not model_id:
            continue
        caps = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
        context = row.get("contextWindow")
        out.append({
            "id": model_id,
            "name": str(row.get("name") or model_id),
            "context_window": int(context) if isinstance(context, (int, float)) and context > 0 else 200_000,
            "supports_image": bool(caps.get("vision")),
        })
    return out


__all__ = [
    "APP_VERSION",
    "CONFIGS_PATH",
    "ENTITLEMENT_MESSAGE",
    "MESSAGES_PATH",
    "ORIGIN",
    "build_body",
    "build_headers",
    "explain_error",
    "fetch_models",
    "iter_openai_sse",
    "send_zcode",
    "to_anthropic_messages",
]
