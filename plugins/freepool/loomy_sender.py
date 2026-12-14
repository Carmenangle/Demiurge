"""Loomy（讯飞）对话发送器 + 模型目录。

## 协议：标准 OpenAI 兼容

```
POST https://loomyad.xunfei.cn/api/v1/chat/completions
```

## 🔴 头部很特别：`Authorization` 和 `token` 都要发

xdpool 的原话：

> chat 端点只认 Bearer（业务端点才认 token），这里两个都发。

只发一个会拿不到授权（或拿到"能连上但没权限"这种更难查的失败）。

## 业务响应是信封结构

非 SSE 的业务接口用 `{code, desc, data}`：
- `code === "000000"` 才是成功（不是 `0`，是**六个零的字符串**）；
- `code === "100002"` 是认证错误。

⚠️ **chat 端点是例外**：它返回裸 SSE，不是这个信封。
把信封解析套到 chat 上会得到"解析失败"，把 SSE 当信封解析同理。

## 模型目录

`GET {apiBase}/models` → `{data: [...]}` 或裸数组。
只取 `type === "chat"` 的条目（其余是同站的翻译/语音模型）。

⚠️ `name` 里带倍率：`"DeepSeek V4 Flash 0731 · x3.0"`。
xdpool 会把它拆成 name + 倍率分开显示；我们原样保留 `name`
（拆开需要改面板结构，收益不抵风险）。
"""
from __future__ import annotations

import json
from typing import Any

import requests

UPSTREAM_TIMEOUT = 120

API_BASE = "https://loomyad.xunfei.cn/api/v1"
ACCOUNT_BASE = "https://account.xfinfr.com"

#: 业务信封的成功码（**字符串，六个零**）。
OK_CODE = "000000"
AUTH_ERROR_CODE = "100002"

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


def build_headers(account: Any) -> dict[str, str]:
    """chat 请求头。

    🔴 `Authorization: Bearer <t>` 与 `token: <t>` **两个都要发**：
    该站不同端点认不同字段，只发一个会让某些路径静默无权限。
    """
    token = _token(account)
    return {
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "token": token,
    }


def build_body(payload: dict[str, Any]) -> dict[str, Any]:
    """构造请求体。

    标准 OpenAI 形状，但注意两点：
    - `system` 是 **messages 里的一条消息**（不是顶层字段）；
    - 工具用 `{type:"function", function:{...}}` 包装。
    """
    messages: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        content = message.get("content")
        if isinstance(content, list):
            # 块数组 → 纯文本（该站不收 Anthropic 块）
            content = "\n".join(
                str(block.get("text", "")) for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        messages.append({"role": role, "content": content if content is not None else ""})

    body: dict[str, Any] = {
        "model": str(payload.get("model") or ""),
        "messages": messages,
        "stream": True,
    }
    if payload.get("max_tokens") is not None:
        body["max_tokens"] = payload["max_tokens"]
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    stop = payload.get("stop")
    if isinstance(stop, list) and stop:
        body["stop"] = [str(item) for item in stop]
    # 思考档位：顶层 `reasoning_effort`（该站不认 `extra_body` 方言）。
    if payload.get("reasoning_effort") is not None:
        body["reasoning_effort"] = str(payload["reasoning_effort"])

    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        converted = [
            {
                "type": "function",
                "function": {
                    "name": str(tool.get("name") or ""),
                    **({"description": str(tool["description"])}
                       if tool.get("description") else {}),
                    **({} if tool.get("parameters") is None
                       else {"parameters": tool["parameters"]}),
                },
            }
            for tool in tools if isinstance(tool, dict) and tool.get("name")
        ]
        if converted:
            body["tools"] = converted
    return body


def parse_envelope(payload: Any) -> tuple[bool, str, Any]:
    """解析业务信封：`{code, desc, data}`。

    返回 `(ok, message, data)`。`code` 必须是**字符串** `"000000"`；
    数字 `0` 不算成功（该站就是发字符串）。
    """
    if not isinstance(payload, dict):
        return False, "响应不是 JSON 对象", None
    code = payload.get("code")
    message = str(payload.get("desc") or payload.get("message") or "")
    if str(code) != OK_CODE:
        return False, message or f"业务错误 {code}（缺少 code）", None
    return True, message, payload.get("data")


def send_loomy(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 Loomy 对话。返回未读取的 Response。"""
    if account is None:
        raise _err(None, "loomy: 缺少账号上下文")

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{API_BASE}/chat/completions",
            headers=build_headers(account),
            json=build_body(payload),
            timeout=UPSTREAM_TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"Loomy 连接失败：{exc}") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.text[:300]
        except Exception:  # noqa: BLE001 [EXC-留痕]
            detail = ""
        status = response.status_code
        response.close()
        session.close()
        raise _err(status, explain_error(status, detail)) from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


def explain_error(status: int, raw: str) -> str:
    """把上游错误翻成可读原因。"""
    text = (raw or "").strip()
    code = ""
    message = ""
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            code = str(payload.get("code") or "")
            message = str(payload.get("desc") or payload.get("message") or "")
    except ValueError:
        pass
    if code == AUTH_ERROR_CODE:
        return f"Loomy：登录已失效（业务码 {AUTH_ERROR_CODE}），请重新登录。{message}"
    if status in (401, 403):
        return f"Loomy：凭据无效或已过期（HTTP {status}）。{message or text[:200]}"
    if status == 429:
        return f"Loomy：上游限流（HTTP 429），稍后重试。{message or text[:200]}"
    if status >= 500:
        return f"Loomy：上游服务异常（HTTP {status}）。{message or text[:200]}"
    if code:
        return f"Loomy 上游错误 {code}：{message or text[:300]}"
    return f"Loomy 上游 HTTP {status}：{text[:300]}"


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """从 `{apiBase}/models` 拉模型目录，只留 `type == "chat"` 的条目。

    失败返回空表（目录拉不到不该让管理面报错）。
    """
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            f"{API_BASE}/models",
            headers={"Authorization": f"Bearer {_token(account)}",
                     "token": _token(account), "Accept": "application/json"},
            timeout=30,
        )
        if response.status_code >= 400:
            return []
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []
    finally:
        session.close()

    # 可能被包在信封里，也可能直接是数组。
    ok, _message, data = parse_envelope(payload)
    rows = data if ok else payload
    if isinstance(rows, dict):
        rows = rows.get("data") or rows.get("models") or []
    if not isinstance(rows, list):
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        # 🔴 只收 chat：同站还有翻译/语音等模型，混进来会让用户选了必然失败。
        if str(row.get("type") or "") != "chat":
            continue
        model_id = str(row.get("id") or "").strip()
        if not model_id:
            continue
        capabilities = row.get("capabilities")
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        modalities = capabilities.get("input_modalities")
        supports_image = (isinstance(modalities, list)
                          and "image" in [str(m).lower() for m in modalities])
        context = row.get("context_length")
        out.append({
            "id": model_id,
            "name": str(row.get("name") or model_id),
            "context_window": (int(context)
                               if isinstance(context, (int, float)) and context > 0
                               else 200_000),
            "supports_image": supports_image,
        })
    return out


__all__ = [
    "ACCOUNT_BASE",
    "API_BASE",
    "AUTH_ERROR_CODE",
    "OK_CODE",
    "build_body",
    "build_headers",
    "explain_error",
    "fetch_models",
    "parse_envelope",
    "send_loomy",
]
