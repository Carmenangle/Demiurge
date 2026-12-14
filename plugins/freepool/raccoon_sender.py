"""Raccoon（小浣熊）对话发送器 + 模型目录。

## 协议：OpenAI 兼容，但有两处方言

```
POST https://xiaohuanxiong.com/api/web/llm/v2/chat/completions
```

## 🔴 方言一：思考开关必须放 `extra_body` 里

xdpool 原话：

> 思考档位（开 / 关）。⚠️ **必须在 `extra_body` 内** —— 实测放顶层会被忽略
> （连非法值都不报错）。

"放顶层会被静默忽略"是最难查的一类失败：请求成功、模型正常回话、
**就是不会思考**，而你看不到任何错误。

（对比：CodeArts 的 `thinking` 反而在**顶层**，还有 `extra_body.thinking`。
两个网关是不同方言，混用会静默无效——这条也写进注释，免得后来人"统一"掉。）

## 方言二：四个自定义头

```
X-Org-Code: <office_identity>
X-Raccoon-Language: zh
X-Client-Platform: desktop-windows
```

`X-Org-Code` 来自凭据里的 `office_identity`，为空也要发（服务端认字段存在）。

## 模型目录

`GET {apiBase}/api/web/llm/v2/model_catalog`
"""
from __future__ import annotations

from typing import Any

import requests

UPSTREAM_TIMEOUT = 120

API_BASE = "https://xiaohuanxiong.com"
#: 模型目录与对话都在这个前缀下（**不是** `/api/web/points/v1`，那是积分）。
LLM_PREFIX = "/api/web/llm/v2"
CLIENT_PLATFORM = "desktop-windows"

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
    meta = getattr(account, "credential_meta", None) or {}
    return {
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {_token(account)}",
        # 组织码来自凭据；为空也发（服务端认字段存在）。
        "X-Org-Code": str(meta.get("office_identity") or ""),
        "X-Raccoon-Language": "zh",
        "X-Client-Platform": CLIENT_PLATFORM,
    }


def thinking_extra_body(effort: Any) -> dict[str, Any] | None:
    """把思考档位翻成 `extra_body`。

    `off`/`none` → 关闭；其余非空值 → 开启。
    空/缺失返回 None（不发送该字段，保持服务端默认 = 开）。
    """
    if effort is None:
        return None
    value = str(effort).strip().lower()
    if not value:
        return None
    if value in ("off", "none", "disabled"):
        return {"thinking": {"type": "disabled"}}
    return {"thinking": {"type": "enabled"}}


def build_body(payload: dict[str, Any]) -> dict[str, Any]:
    """构造请求体（OpenAI 形状 + `extra_body` 方言）。"""
    messages: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        content = message.get("content")
        if isinstance(content, list):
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
        # 🔴 tools 必须真的下发到**顶层**：漏发会让模型在正文里臆造 XML 工具调用，
        # harness 认不出 → 任务终止（xdpool 在 Qoder/TRAE 上都踩过）。
        if converted:
            body["tools"] = converted

    # 🔴 思考档位放 `extra_body`：放顶层会被**静默忽略**。
    thinking = thinking_extra_body(payload.get("reasoning_effort"))
    if thinking is not None:
        body["extra_body"] = thinking
    return body


def send_raccoon(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 Raccoon 对话。返回未读取的 Response。"""
    if account is None:
        raise _err(None, "raccoon: 缺少账号上下文")

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{API_BASE}{LLM_PREFIX}/chat/completions",
            headers=build_headers(account),
            json=build_body(payload),
            timeout=UPSTREAM_TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"Raccoon 连接失败：{exc}") from exc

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
    text = (raw or "").strip()
    if status in (401, 403):
        return f"Raccoon：凭据无效或已过期（HTTP {status}），请重新登录。{text[:200]}"
    if status == 402:
        return f"Raccoon：积分不足（HTTP 402）。{text[:200]}"
    if status == 429:
        return f"Raccoon：上游限流（HTTP 429），稍后重试。{text[:200]}"
    if status >= 500:
        return f"Raccoon：上游服务异常（HTTP {status}）。{text[:200]}"
    return f"Raccoon 上游 HTTP {status}：{text[:300]}"


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """从 `/model_catalog` 拉模型目录。失败返回空表。"""
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            f"{API_BASE}{LLM_PREFIX}/model_catalog",
            headers={**build_headers(account), "Accept": "application/json"},
            timeout=30,
        )
        if response.status_code >= 400:
            return []
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []
    finally:
        session.close()

    rows: Any = payload
    if isinstance(payload, dict):
        # 可能是 `{data: [...]}`，也可能 `{data: {models: [...]}}`。
        rows = payload.get("data", payload)
        if isinstance(rows, dict):
            rows = rows.get("models") or rows.get("list") or []
    if not isinstance(rows, list):
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or row.get("model_id") or "").strip()
        if not model_id:
            continue
        capabilities = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
        context = row.get("context_length") or row.get("context_window")
        modalities = capabilities.get("input_modalities")
        supports_image = (isinstance(modalities, list)
                          and "image" in [str(m).lower() for m in modalities])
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
    "API_BASE",
    "CLIENT_PLATFORM",
    "LLM_PREFIX",
    "build_body",
    "build_headers",
    "explain_error",
    "fetch_models",
    "send_raccoon",
    "thinking_extra_body",
]
