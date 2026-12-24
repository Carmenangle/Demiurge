"""OpenAI 兼容渠道的通用发送器骨架。

## 为什么抽一层

`cline` / `zcode` / `minimax` 三个渠道的上游都是**标准 OpenAI 协议**，
差异只在：端点、请求头、bearer 是否要加前缀、错误码文案。
把它们各自的 `send` 各写一遍，等于同一段重试/错误/SSE 逻辑抄三次——
改一处漏两处（本仓库已经有过这种教训）。

所以这里把"共同的部分"固化，各渠道只填**真的不一样**的那几个字段。

## 与 `adapters.send_openai` 的区别

那个是给"用户自己填 base_url + key"的通用号用的（极简，什么都不加）。
这里是给**官方客户端协议**用的：要带厂商的指纹头（`X-Title` / `HTTP-Referer`
之类），少一个就可能被风控拦，而错误信息不会告诉你"是你的头不对"。
"""
from __future__ import annotations

from typing import Any

import requests

#: 上游超时。官方客户端也是长连接，给足。
UPSTREAM_TIMEOUT = 300

#: 真正抛出的上游异常类。由 `adapters` 在登记时注入共享的那个
#: （见 `bind_upstream_error`）——直接用 `adapters.UpstreamError` 会循环 import。
_UPSTREAM_ERROR: type = None  # type: ignore[assignment]


def bind_upstream_error(cls: type) -> None:
    """由 `adapters/__init__` 在登记发送器时调用，统一异常类型。

    🔴 **必须是同一个类对象**：网关里写的是 `except UpstreamError`（来自
    `adapters`）。若本模块抛自己定义的类，那个 `except` 捕获不到，
    异常会穿出重试循环 → 不换号、不冷却（2026-12-01 在 buddy 上实测踩到）。
    """
    global _UPSTREAM_ERROR
    _UPSTREAM_ERROR = cls


def _err(status: int | None, message: str) -> Exception:
    cls = _UPSTREAM_ERROR
    if cls is None:
        # 兜底：没被绑定就自己造一个（单测直接 import 本模块的场景）。
        exc = RuntimeError(message)
        exc.status = status  # type: ignore[attr-defined]
        exc.message = message  # type: ignore[attr-defined]
        return exc
    return cls(status, message)


def session_for_upstream() -> requests.Session:
    """公网服务：**保留**系统代理（企业网/代理环境很常见）。"""
    session = requests.Session()
    session.trust_env = True
    return session


def build_bearer(token: str, prefix: str = "") -> str:
    """拼 `Authorization` 的值。

    🔴 Cline 的令牌**必须带 `workos:` 前缀**且不能重复加：
    官方客户端拿到的 token 有时已带前缀、有时不带，都要归一。
    """
    text = (token or "").strip()
    if not text:
        return ""
    if not prefix:
        return text
    return text if text.startswith(prefix) else f"{prefix}{text}"


def send_openai_like(
    *,
    endpoint: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    label: str,
    timeout: int = UPSTREAM_TIMEOUT,
) -> requests.Response:
    """发一次 OpenAI 兼容的流式请求，返回**未读取的** Response。

    失败统一抛上游异常（可被网关的 `except UpstreamError` 接住）。
    """
    body = {key: value for key, value in payload.items() if not key.startswith("_")}
    body["stream"] = True

    session = session_for_upstream()
    try:
        response = session.post(
            endpoint, headers=headers, json=body, timeout=timeout, stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"{label} 连接失败：{exc}") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.text[:300]
        except Exception:  # noqa: BLE001 [EXC-留痕] 读错误体失败不该掩盖状态码
            detail = ""
        status = response.status_code
        response.close()
        session.close()
        raise _err(status, explain_error(status, detail, label)) from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


def explain_error(status: int, raw: str, label: str) -> str:
    """把上游错误翻成可读原因；认不出来**原样带上原文**，不瞎猜。"""
    text = (raw or "").strip()
    if status == 401:
        return f"{label}：凭据无效或已过期（HTTP 401），请重新登录该账号"
    if status == 403:
        return f"{label}：访问被拒绝（HTTP 403）。可能是地区限制或账号受限。{text[:200]}"
    if status == 402:
        return f"{label}：余额/积分不足（HTTP 402）。{text[:200]}"
    if status == 429:
        return f"{label}：上游限流（HTTP 429），稍后重试。{text[:200]}"
    if status >= 500:
        return f"{label}：上游服务异常（HTTP {status}），稍后重试。{text[:200]}"
    return f"{label} 上游 HTTP {status}：{text[:300]}"


def iter_openai_sse(response: Any):
    """标准 OpenAI SSE 直通。

    ⚠️ 只做两件额外的事：
    1. 丢弃空行（有些客户端见空行会提前结束）；
    2. 把上游塞在 SSE 里的 error 帧转成可读的 `model_error`，
       否则用户看到的是一个 200 + 一坨原始 JSON。
    """
    import json as _json

    done_sent = False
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
            if payload == "[DONE]":
                done_sent = True
                yield b"data: [DONE]\n\n"
                continue
            if '"choices"' not in payload and '"error"' in payload:
                try:
                    parsed = _json.loads(payload)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("error"):
                    yield _error_event(parsed["error"], payload)
                    continue
            yield ("data: " + payload + "\n\n").encode("utf-8")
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
    if not done_sent:
        yield b"data: [DONE]\n\n"


def _error_event(error: Any, raw: str) -> bytes:
    """把 SSE 里的错误帧转成下游可读事件。"""
    import json as _json

    message = None
    if isinstance(error, dict):
        message = error.get("message")
    event = {"message": str(message or raw)[:300], "type": "model_error"}
    return ("data: " + _json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
