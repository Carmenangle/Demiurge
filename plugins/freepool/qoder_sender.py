"""Qoder 对话发送器：把 OpenAI 请求转成 Qoder 的加密推理并解回 OpenAI SSE。

## 链路

```
OpenAI 形状的 messages
  → 转成 Qoder 的 history（role/content/tool_calls）
  → qoder_infer 用 WASM 签名 → {url, headers, body(加密)}
  → POST → 上游回「信封 SSE」：data: {"body": "<内层 JSON 字符串>"}
  → 剥信封 → 内层就是 OpenAI 形状的 chunk → 直通给下游
```

## 为什么必须剥信封

Qoder 的 SSE 外层是 `{body: "..."}`，`body` 里才是真正的
`{"choices": [...]}`。直接把外层转给 OpenAI 客户端，前端会解析不到内容
（表现为"有响应但一个字都不出"）。xdpool 同样做了这层 `unwrapQoderEnvelopeStream`。

## 心跳与错误

`body` 为空串是**心跳**，必须丢掉——转发给下游会让有些客户端提前结束。
`body` 里出现 `code` / `error` / `message` 说明是模型报错，要**显式**转成
错误事件，不能当成空回答（那会变成"永远没有输出却显示成功"）。
"""
from __future__ import annotations

import json
from typing import Any

import requests

# 🔴 这里**不能** `from adapters import ...`：`adapters/__init__.py` 会在末尾
# import 本模块来登记 sender，反向 import 就成环（实测报
# "cannot import name 'send_qoder' from partially initialized module"）。
# 需要的两个常量/工具各自取：状态码语义本地定义，Session 自己建。
UPSTREAM_TIMEOUT = 300

#: wasm 模块位置。它随插件一起发布（`plugins/freepool/qoder-auth-wasm.wasm`）。
WASM_FILENAME = "qoder-auth-wasm.wasm"


class UpstreamError(Exception):
    """上游失败。与 `adapters.UpstreamError` 同口径（status 为 None = 网络层失败）。"""

    def __init__(self, status: int | None, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


#: 真正抛出的上游异常类。默认本模块的同名类；`adapters` 登记时会**替换成共享的**
#: 那一个（见 `bind_upstream_error`）。
#:
#: 🔴 必须是同一个类对象：网关里 `except UpstreamError` 来自 `adapters`，
#: 本模块抛自己定义的类时那个 `except` 捕获不到，异常会穿出重试循环，
#: 导致「不换号、不冷却、只报一次错」（2026-12-01 在 buddy 实测踩到，此处同源）。
_UPSTREAM_ERROR: type = UpstreamError


def bind_upstream_error(cls: type) -> None:
    """由 `adapters/__init__` 在登记发送器时调用，统一异常类型。"""
    global _UPSTREAM_ERROR
    _UPSTREAM_ERROR = cls


def _err(status: int | None, message: str) -> Exception:
    """按已绑定的类型构造上游异常。"""
    return _UPSTREAM_ERROR(status, message)


def _session() -> requests.Session:
    """上游可能在本机/局域网：不让系统代理接管（与对话链同口径）。

    Qoder 是公网服务，**保留**系统代理（企业网/代理环境很常见）。
    """
    session = requests.Session()
    session.trust_env = True
    return session


def _wasm_path():
    from pathlib import Path

    # 本文件在 `plugins/freepool/` 下，wasm 与它同级。
    return Path(__file__).resolve().parent / WASM_FILENAME


def _to_openai_messages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """把 OpenAI 的 messages 收敛成 Qoder 认的形状。

    只保留 role / content（字符串化）/ tool_calls / tool_call_id——
    Qoder 不认 OpenAI 的其余扩展字段，多传会让签名后的 body 被上游判为非法。
    """
    out: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        content = message.get("content")
        if isinstance(content, list):
            # 多段内容：拼成纯文本（Qoder 的 history 走纯文本通道）。
            text = "".join(
                str(block.get("text", "")) for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        else:
            text = "" if content is None else str(content)
        item: dict[str, Any] = {"role": role, "content": text}
        if message.get("tool_calls"):
            item["tool_calls"] = message["tool_calls"]
        if message.get("tool_call_id"):
            item["tool_call_id"] = message["tool_call_id"]
        out.append(item)
    return out


def build_client(account: Any):
    """按号池账号构造签名器。凭据缺失时抛可读错误。

    `QoderEncryptedClient` 延迟 import：它依赖 wasmtime，没装的环境在读本模块时
    不该直接炸（本模块会被 `adapters/__init__` 在登记时 import）。
    """
    from qoder_infer import QoderEncryptedClient

    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    machine = str(meta.get("machine_id") or "")
    if not token:
        raise _err(None, f"{account.channel}: 账号没有 access_token，请重新登录")
    if not machine:
        # machine_id 参与签名；缺失时上游会拒。用空串不如直接说清。
        raise _err(None, f"{account.channel}: 账号缺 machine_id，请重新登录")
    uid = str(meta.get("uid") or meta.get("user_id") or machine)
    client = QoderEncryptedClient.create(
        wasm_path=_wasm_path(),
        channel=account.channel,
        uid=uid,
        access_token=token,
        machine_id=machine,
        organization_id=str(meta.get("organization_id") or ""),
        data_policy_agreed=bool(meta.get("data_policy_agreed") or False),
    )
    return client


def send_qoder(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> requests.Response:
    """发一次 Qoder 推理。返回**未读取的** Response（网关负责逐块转发）。

    与 `send_openai` 的签名保持兼容，额外吃 `account`（要凭据快照里的
    machine_id / uid 去签名，`api_key` 那一串只是主令牌，不够）。
    """
    if account is None:
        raise _err(None, "qoder: 缺少账号上下文，无法签名")

    messages = _to_openai_messages(payload)
    model_key = str(payload.get("model") or "auto")
    try:
        client = build_client(account)
        request = client.build_request(
            model_key=model_key,
            messages=messages,
            max_tokens=payload.get("max_tokens"),
            reasoning_effort=payload.get("reasoning_effort"),
            display_name=str(payload.get("_display_name") or ""),
            context_window=payload.get("_context_window"),
        )
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] wasm 层任何失败都要变成可读错误
        # EncryptedInferError 与 WasmGlueError 都在这里收口：调用方只需要
        # "为什么发不出去"这句可读原因，不需要区分是签名失败还是依赖缺失。
        raise _err(None, f"qoder: 生成签名请求失败：{exc}") from exc

    session = _session()
    try:
        response = session.post(
            request["url"],
            headers=request["headers"],
            data=request["body"].encode("utf-8"),
            timeout=UPSTREAM_TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"qoder 上游连接失败：{exc}") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.text[:300]
        except Exception:  # noqa: BLE001 [EXC-留痕] 读错误体失败不该掩盖状态码
            detail = ""
        status = response.status_code
        response.close()
        session.close()
        raise _err(status, f"qoder 上游 {status}：{detail}") from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


def iter_openai_sse(response: Any):
    """把 Qoder 的信封 SSE 转成 OpenAI 形状的 SSE 字节流。

    **不攒整包**：逐行处理，心跳丢弃、错误转码，其余直通。
    """
    done_sent = False
    try:
        for raw_line in response.iter_lines(decode_unicode=False):
            if raw_line is None:
                continue
            line = raw_line.decode("utf-8", "replace").rstrip("\r")
            if not line:
                yield b"\n"
                continue
            if not line.startswith("data:"):
                # 非 data 行（event:/id: 等）原样透传。
                yield (line + "\n").encode("utf-8")
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                done_sent = True
                yield b"data: [DONE]\n\n"
                continue
            inner = _inner_text(payload)
            if inner is None:
                # 不是信封（可能已经是 OpenAI 形状）：直通。
                yield ("data: " + payload + "\n").encode("utf-8")
                continue
            kind = _classify(inner)
            if kind == "heartbeat":
                continue  # 心跳：转发会让客户端提前结束
            if kind == "error":
                yield _error_event(inner)
                continue
            yield ("data: " + inner + "\n").encode("utf-8")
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


def _inner_text(payload: str) -> str | None:
    """取信封里的 `body`。不是信封（没 body 字段）返回 None。"""
    try:
        envelope = json.loads(payload)
    except ValueError:
        return None
    if not isinstance(envelope, dict) or "body" not in envelope:
        return None
    body = envelope["body"]
    if isinstance(body, str):
        return body
    return json.dumps(body, ensure_ascii=False)


def _classify(inner: str) -> str:
    """`heartbeat` / `chunk` / `error`——与 xdpool 的 `classifyInner` 同口径。"""
    trimmed = inner.strip()
    if not trimmed:
        return "heartbeat"
    if "[DONE]" in trimmed:
        return "chunk"
    try:
        parsed = json.loads(trimmed)
    except ValueError:
        return "error"
    if not isinstance(parsed, dict):
        return "heartbeat"
    if isinstance(parsed.get("choices"), list) or "usage" in parsed:
        return "chunk"
    if any(key in parsed for key in ("code", "message", "error", "statusCodeValue", "type")):
        return "error"
    return "heartbeat"


def _error_event(inner: str) -> bytes:
    """把模型错误转成下游能读的 error 事件（不要伪装成空回答）。

    🔴 必须**翻译成用户能懂的话**：Qoder 回的是 `{"code":"112","message":"
    {\"pricingUrl\":\"https://qoder.com/pricing?client=qoder\"}"}`——
    直接把这段丢到界面上，用户只会看到一坨 JSON，不知道是额度用完了。
    """
    message = inner
    code: Any = None
    try:
        parsed = json.loads(inner)
        if isinstance(parsed, dict):
            code = parsed.get("code")
            if isinstance(parsed.get("message"), str):
                message = parsed["message"]
    except ValueError:
        pass

    readable = _explain(code, message)
    event: dict[str, Any] = {"message": readable, "type": "model_error"}
    if code is not None:
        event["code"] = code
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")


#: Qoder 的错误码含义。**只写实测/官方明示的**，推测的一律不写——
#: 给错解释比不给更糟（用户会照着错的结论去操作）。
_QODER_ERROR_CODES: dict[str, str] = {
    "105": "登录状态已失效（凭据里的 uid 缺失或已过期），请重新登录该账号",
    "112": "该账号额度不足或没有此模型的订阅，请到 qoder.com 查看套餐与额度",
}


def _explain(code: Any, raw_message: str) -> str:
    """把上游错误码翻成可读原因；认不出来的**原样带上原文**，不瞎猜。"""
    key = str(code) if code is not None else ""
    hint = _QODER_ERROR_CODES.get(key)
    # 上游的 message 有时是嵌了一层 JSON 的字符串（如 pricingUrl）。
    detail = raw_message
    try:
        nested = json.loads(raw_message)
        if isinstance(nested, dict) and nested.get("pricingUrl"):
            detail = f"价格与套餐：{nested['pricingUrl']}"
    except (ValueError, TypeError):
        pass
    if hint:
        return f"{hint}（Qoder 错误码 {key}）" + (f"。{detail}" if detail and detail != raw_message else "")
    if key:
        return f"Qoder 返回错误 {key}：{raw_message[:300]}"
    return raw_message[:300]
