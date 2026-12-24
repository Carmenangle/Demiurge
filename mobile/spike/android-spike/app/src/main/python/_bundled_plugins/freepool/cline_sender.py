"""Cline 对话发送器。

## 协议

标准 OpenAI 兼容，但有两个**必须照抄**的细节（少一个就会被拦）：

1. **`Authorization` 的令牌要带 `workos:` 前缀**，且不能重复加：
   `Bearer workos:<token>`。官方客户端的 `clineBearerValue` 做的就是这件事。
2. **客户端指纹头**：`HTTP-Referer: https://cline.bot`、`X-Title: Cline`、
   `X-IS-MULTIROOT: false`、`X-CLIENT-TYPE: cline-sdk`。

## 来源

逐字段对照 `dsh-our-free-model` 的 `ClineAdapter.send`（pack.js:41875）
与 `CLINE` 产品配置（pack.js:40916）、`clineHeaders`（pack.js:40898）。
"""
from __future__ import annotations

from typing import Any

import requests

from openai_compat import (
    build_bearer,
    iter_openai_sse,
    send_openai_like,
)

#: 产品常量（pack.js:40916 的 `CLINE`）。
API_BASE = "https://api.cline.bot"
APP_BASE = "https://app.cline.bot"
CHAT_PATH = "/api/v1/chat/completions"
MODELS_PATH = "/api/v1/models"

#: 🔴 令牌前缀。官方客户端的 bearer 是 `workos:<token>`，
#: 直接送裸 token 会认证失败（而且错误信息不会告诉你少了前缀）。
TOKEN_PREFIX = "workos:"

#: 客户端指纹头（pack.js:40921 的 `clientHeaders`）。
CLIENT_HEADERS: dict[str, str] = {
    "HTTP-Referer": "https://cline.bot",
    "X-Title": "Cline",
    "X-IS-MULTIROOT": "false",
    "X-CLIENT-TYPE": "cline-sdk",
}


def resolve_token(account: Any) -> str:
    """从账号快照取令牌，并归一成带前缀的形式。

    🔴 **`access_token` 存在就用它，不再回落到 `api_key`**：
    早先写的是 `meta.get("access_token") or account.api_key`，
    于是"access_token 明确为空"会被悄悄替换成 `api_key` ——
    那是一个**不同的**凭据，用错会得到一个看不懂的 401，
    而且掩盖了"这个号的令牌真的丢了"这个该报出来的事实。
    """
    meta = getattr(account, "credential_meta", None) or {}
    if "access_token" in meta:
        raw = str(meta.get("access_token") or "")
    else:
        raw = str(getattr(account, "api_key", "") or "")
    return build_bearer(raw, TOKEN_PREFIX)


def build_headers(account: Any) -> dict[str, str]:
    """构造请求头（`clineHeaders` + SSE 需要的两个头）。"""
    token = resolve_token(account)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
    }
    headers.update(CLIENT_HEADERS)
    return headers


def send_cline(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 Cline 对话。返回未读取的 Response。

    ⚠️ 端点用**本模块的常量**而不是 `base_url`：Cline 走的是官方客户端协议，
    `api.cline.bot` 是固定的；用用户填的 base_url 会走到不相干的地方。
    """
    if account is None:
        # 没账号上下文也能发（只是没有 workos: 前缀归一），但通常应该有。
        token = build_bearer(str(api_key or ""), TOKEN_PREFIX)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
            **CLIENT_HEADERS,
        }
    else:
        headers = build_headers(account)
    return send_openai_like(
        endpoint=f"{API_BASE}{CHAT_PATH}",
        headers=headers,
        payload=payload,
        label="Cline",
    )


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """从 `GET /api/v1/models` 拉模型目录。

    返回 `[{id, name}]`；失败返回空表（目录拉不到不该让管理面报错）。
    """
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            f"{API_BASE}{MODELS_PATH}",
            headers={
                "Authorization": f"Bearer {resolve_token(account)}",
                "Accept": "application/json",
                **CLIENT_HEADERS,
            },
            timeout=30,
        )
        if response.status_code >= 400:
            return []
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []
    finally:
        session.close()

    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, str):
            out.append({"id": row, "name": row})
            continue
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or "").strip()
        if model_id:
            out.append({"id": model_id, "name": str(row.get("name") or model_id)})
    return out


__all__ = [
    "API_BASE",
    "CHAT_PATH",
    "CLIENT_HEADERS",
    "MODELS_PATH",
    "TOKEN_PREFIX",
    "build_headers",
    "fetch_models",
    "iter_openai_sse",
    "resolve_token",
    "send_cline",
]
