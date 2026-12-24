"""LobsterAI（有道）对话发送器。

## 协议

**标准 OpenAI 兼容**（源码注释原话：「上游返回标准 OpenAI SSE」，
移植自 Go 侧 `sse.go`）。所以 SSE 直通即可。

端点：`https://lobsterai-server.youdao.com/api/proxy/v1/chat/completions`
（注意是 `-server` 子域；`lobsterai.youdao.com` 是门户页，不是 API）。

## 两个必须照抄的头

`X-LobsterAI-Client-Capabilities` 与 `X-LobsterAI-Client-Version`。
后者官方是去 `api-overmind.youdao.com` 拉最新版本号，拿不到才用兜底值
（`2026.9.4`）。这里直接用兜底值——**不去拉**：拉版本号会多一次网络往返，
而且失败还得走兜底，不值得为它增加首字节延迟。

## 来源

`LobsteraiAdapter.send`（pack.js:36572）、`lobsteraiChatHeaders`（pack.js:35280）、
产品常量（pack.js:35572-35825）。
"""
from __future__ import annotations

from typing import Any

from openai_compat import iter_openai_sse, send_openai_like

API_BASE = "https://lobsterai-server.youdao.com"
PORTAL_BASE = "https://lobsterai.youdao.com"
CHAT_PATH = "/api/proxy/v1/chat/completions"

#: 客户端标识。官方会去拉的动态版本，这里固定兜底值（见模块注释）。
CLIENT_VERSION = "2026.9.4"
CLIENT_CAPABILITIES = "kimi-k3-agentic-v1,thinking-level-control-v1"
USER_AGENT = "LobsterAI/0.1.0"


def build_headers(account: Any) -> dict[str, str]:
    """构造请求头（`lobsteraiChatHeaders`）。

    🔴 `access_token` 存在就用它，**不回落**到 `api_key`：两者是不同的凭据，
    悄悄换一个会得到一个看不懂的 401，还掩盖了"令牌真的丢了"这个事实。
    """
    meta = getattr(account, "credential_meta", None) or {}
    if "access_token" in meta:
        token = str(meta.get("access_token") or "")
    else:
        token = str(getattr(account, "api_key", "") or "")
    return {
        "Authorization": f"Bearer {token}",
        # 上游是流式：`Accept` 要同时声明两种，只写 application/json 会拿到整包。
        "Accept": "text/event-stream, application/json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-LobsterAI-Client-Capabilities": CLIENT_CAPABILITIES,
        "X-LobsterAI-Client-Version": CLIENT_VERSION,
    }


def send_lobsterai(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 LobsterAI 对话。返回未读取的 Response。"""
    if account is None:
        headers = {
            "Authorization": f"Bearer {str(api_key or '')}",
            "Accept": "text/event-stream, application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "X-LobsterAI-Client-Capabilities": CLIENT_CAPABILITIES,
            "X-LobsterAI-Client-Version": CLIENT_VERSION,
        }
    else:
        headers = build_headers(account)
    return send_openai_like(
        endpoint=f"{API_BASE}{CHAT_PATH}",
        headers=headers,
        payload=payload,
        label="LobsterAI",
    )


__all__ = [
    "API_BASE",
    "CHAT_PATH",
    "CLIENT_CAPABILITIES",
    "CLIENT_VERSION",
    "PORTAL_BASE",
    "USER_AGENT",
    "build_headers",
    "iter_openai_sse",
    "send_lobsterai",
]
