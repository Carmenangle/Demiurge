"""MiniMax Code 对话发送器 + 模型目录。

## 协议：Anthropic messages（与 ZCode 同源，但更简单）

```
POST https://agent.minimax.cn/mavis/api/v1/llm/v1/messages
Authorization: Bearer <access_token>
Content-Type: application/json
Accept: text/event-stream
```

请求体是 Anthropic 形状：
- `messages[].content` 是**块数组**；
- `system` 放顶层（没有 system role）；
- 工具用 `input_schema` 而不是 `parameters`；
- 思考通过 `thinking: {type: "adaptive"|"disabled"}` + `output_config.effort`。

响应是**标准 Anthropic SSE**（`content_block_delta`），所以 SSE 转换
可以直接复用 `zcode_sender.iter_openai_sse` —— 那是同一套协议。

## 与 ZCode 的差别（为什么不能直接复用整个模块）

1. **端点不同**：`agent.minimax.cn/mavis/...` vs `zcode.z.ai/zcode-plan/...`；
2. **头简单得多**：只要 Bearer，没有 `X-ZCode-*` 那套指纹头；
3. **模型目录**：`GET /mavis/api/v1/models?region=cn&buildEnv=prod`
   → `providers[providerId=minimax].config.models`（是个 dict，不是数组），
   还带 `model_order` 决定展示顺序。

## 端点验证（2026-12-01，无凭据）

| 请求 | 响应 |
|---|---|
| 带假 token | `401 {"code":401,"message":"auth failed"}` |
| 不带 token | `401 {"code":401,"message":"token is required"}` |

**能区分"token 错"和"没 token"**，说明路径与认证方式都对。
（对比：路径错会 404，认证方式错会得到统一话术。）
"""
from __future__ import annotations

import json
from typing import Any

import requests

UPSTREAM_TIMEOUT = 300

API_HOST = "https://agent.minimax.cn"
ACCOUNT_HOST = "https://account.minimax.cn"
MODELS_PATH = "/mavis/api/v1/models"
INFER_PATH = "/mavis/api/v1/llm/v1/messages"

#: 模型目录要带这两个查询参数，缺了返回不了（xdpool 同口径）。
REGION = "cn"
BUILD_ENV = "prod"

#: OAuth 续期常量（对照 `buildMinimaxRefreshBody`）。
#: 续期端点是 `{ACCOUNT_HOST}/oauth2/token`，**form-urlencoded 不是 JSON** ——
#: 用 JSON 发会得到参数错误，看起来像"refresh_token 无效"。
TOKEN_PATH = "/oauth2/token"
CLIENT_ID = "mcode-public"
SCOPE = "agent.default"
AUDIENCE = "agent-backend"

_UPSTREAM_ERROR: type = None  # type: ignore[assignment]


def bind_upstream_error(cls: type) -> None:
    """由 `adapters` 在登记时注入共享 UpstreamError（同其它渠道的理由）。"""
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
    """取令牌。

    🔴 `access_token` 存在就用它，**不回落**到 `api_key`：
    两者是不同的凭据，悄悄换一个会得到一个看不懂的 401，
    还掩盖了"令牌真的丢了"这个事实。
    """
    meta = getattr(account, "credential_meta", None) or {}
    if "access_token" in meta:
        return str(meta.get("access_token") or "")
    return str(getattr(account, "api_key", "") or "")


def build_headers(account: Any) -> dict[str, str]:
    """推理请求头（`minimaxInferHeaders`）。"""
    return {
        "Authorization": f"Bearer {_token(account)}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }


def _to_anthropic_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """把 OpenAI 形状的 messages 转成 Anthropic 形状。

    `content` 必须是块数组；`system` role 不合法（要提到顶层）。
    """
    out: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        if role == "system":
            continue
        if role not in ("user", "assistant"):
            role = "user"
        content = message.get("content")
        if isinstance(content, str):
            blocks: list[dict[str, Any]] = [{"type": "text", "text": content}]
        elif isinstance(content, list):
            blocks = []
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    blocks.append({"type": "text", "text": str(block.get("text", ""))})
                elif block.get("type") in ("image", "image_url", "input_image"):
                    blocks.append(block)
        else:
            blocks = [{"type": "text", "text": ""}]
        out.append({"role": role, "content": blocks or [{"type": "text", "text": ""}]})
    return out


def _system_text(payload: dict[str, Any]) -> str:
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
    """构造 Anthropic messages 请求体（`buildMinimaxMessagesPayload`）。"""
    body: dict[str, Any] = {
        "model": str(payload.get("model") or ""),
        "stream": True,
        "messages": _to_anthropic_messages(payload),
    }
    system = _system_text(payload)
    if system:
        body["system"] = system
    max_tokens = payload.get("max_tokens")
    if isinstance(max_tokens, int) and max_tokens > 0:
        body["max_tokens"] = max_tokens
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    stop = payload.get("stop")
    if isinstance(stop, list) and stop:
        # Anthropic 叫 `stop_sequences`，不是 `stop`。
        body["stop_sequences"] = [str(item) for item in stop]

    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        converted = [
            {
                "name": str(tool.get("name") or ""),
                **({"description": str(tool["description"])}
                   if tool.get("description") else {}),
                # 🔴 MiniMax 用 `input_schema`（Anthropic 的叫法）。
                "input_schema": tool.get("parameters") or {"type": "object"},
            }
            for tool in tools if isinstance(tool, dict) and tool.get("name")
        ]
        if converted:
            body["tools"] = converted

    # 推理强度：`none` → disabled；有强度 → adaptive + output_config.effort。
    effort = payload.get("reasoning_effort")
    if effort == "none":
        body["thinking"] = {"type": "disabled"}
    elif effort is not None:
        body["thinking"] = {"type": "adaptive"}
        body["output_config"] = {"effort": str(effort)}
    return body


def send_minimax(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 MiniMax 对话。返回未读取的 Response。"""
    if account is None:
        raise _err(None, "minimax: 缺少账号上下文")

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{API_HOST}{INFER_PATH}",
            headers=build_headers(account),
            json=build_body(payload),
            timeout=UPSTREAM_TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"MiniMax 连接失败：{exc}") from exc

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
    """把上游错误翻成可读原因；认不出来原样带上原文。

    上游形状：`{"code":401,"message":"auth failed"}`。
    """
    text = (raw or "").strip()
    code = ""
    message = ""
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            code = str(payload.get("code") or "")
            message = str(payload.get("message") or "")
    except ValueError:
        pass
    if status == 401:
        if "token is required" in message:
            return "MiniMax：请求没带令牌（账号凭据可能为空），请重新登录该账号"
        return f"MiniMax：凭据无效或已过期（HTTP 401）。{message or text[:200]}"
    if status == 403:
        return f"MiniMax：访问被拒绝（HTTP 403），可能是账号受限。{message or text[:200]}"
    if status == 429:
        return f"MiniMax：上游限流（HTTP 429），稍后重试。{message or text[:200]}"
    if status >= 500:
        return f"MiniMax：上游服务异常（HTTP {status}）。{message or text[:200]}"
    if code:
        return f"MiniMax 上游错误 {code}：{message or text[:300]}"
    return f"MiniMax 上游 HTTP {status}：{text[:300]}"


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """从 `/mavis/api/v1/models` 拉**实时**模型目录。

    响应形状：
    ```
    { "providers": [ { "providerId": "minimax",
                       "config": { "models": { "<id>": {...} },
                                   "model_order": ["<id>", ...] } } ] }
    ```
    `models` 是 **dict 而不是数组**，`model_order` 决定展示顺序
    （上游有意图：把常用/推荐的排前面）。

    失败返回空表（目录拉不到不该让管理面报错）。
    """
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            f"{API_HOST}{MODELS_PATH}",
            params={"region": REGION, "buildEnv": BUILD_ENV},
            headers={"Authorization": f"Bearer {_token(account)}",
                     "Accept": "application/json"},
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
    providers = payload.get("providers")
    if not isinstance(providers, list):
        return []
    minimax = next(
        (p for p in providers
         if isinstance(p, dict) and p.get("providerId") == "minimax"),
        None,
    )
    if minimax is None:
        return []
    config = minimax.get("config")
    if not isinstance(config, dict):
        return []
    models = config.get("models")
    if isinstance(models, dict):
        entries = [dict(raw, id=model_id) if isinstance(raw, dict) else {"id": model_id}
                   for model_id, raw in models.items()]
    elif isinstance(models, list):
        entries = [row for row in models if isinstance(row, dict)]
    else:
        return []

    order = config.get("model_order")
    index: dict[str, int] = {}
    if isinstance(order, list):
        for position, model_id in enumerate(order):
            if isinstance(model_id, str):
                index[model_id] = position

    out: list[dict[str, Any]] = []
    for row in entries:
        model_id = str(row.get("id") or row.get("modelId") or "").strip()
        if not model_id:
            continue
        context = row.get("contextWindow") or row.get("maxInputTokens")
        modalities = row.get("modalities")
        supports_image = False
        if isinstance(modalities, dict):
            inputs = modalities.get("input")
            supports_image = isinstance(inputs, list) and "image" in inputs
        out.append({
            "id": model_id,
            "name": str(row.get("name") or row.get("displayName") or model_id),
            "context_window": int(context) if isinstance(context, (int, float)) and context > 0 else 200_000,
            "supports_image": supports_image,
        })
    # 按 `model_order` 排序；不在 order 里的排后面（保持原序）。
    out.sort(key=lambda row: index.get(row["id"], 1_000_000))
    return out


__all__ = [
    "ACCOUNT_HOST",
    "API_HOST",
    "BUILD_ENV",
    "INFER_PATH",
    "MODELS_PATH",
    "REGION",
    "build_body",
    "build_headers",
    "explain_error",
    "fetch_models",
    "send_minimax",
]
