"""OpenAI 兼容网关：`/v1/models` + `/v1/chat/completions`（含流式与故障转移）。

**这一层是插件的门面**：Demiurge 把它当普通 provider 用，不关心号池内部。

三条行为约定：

1. **只挑声明了该模型的账号**（`pool.candidates` 保证）。没有可用账号时回 **503**，
   并在 body 里说清是"没有账号声明这个模型"还是"账号都在冷却"——这两种对用户意义完全不同。
2. **失败自动换号重试**：一次请求最多试 `MAX_ATTEMPTS` 个账号；每个失败都按类型记冷却
   （见 `pool.mark_failure`），401 不重试同一个号、429 立刻换号。
3. **流式直通**：上游 SSE 边读边写，不攒整包（攒了就别交流式了）。
   🔴 流式一旦开始写响应头就不能再换号——所以**换号只在拿到上游响应头之前做**。
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from adapters import SENDERS, UpstreamError
from pool import Account, candidates, mark_failure, mark_success

#: 一次请求最多试几个账号。太多会拖长首字节时间。
MAX_ATTEMPTS = 3

#: 渠道 → 上游协议。没登记的渠道按 OpenAI 兼容处理（绝大多数自建网关如此）。
#:
#: 为什么要按渠道而不是按请求：号池是**混池**——用户可能同时有 OpenAI 兼容上游
#: 和 Qoder。用一个全局协议标志，必然有一类号被用错协议。
CHANNEL_PROTOCOLS: dict[str, str] = {
    "qoder": "qoder",
    "qodercn": "qoder",
    # WorkBuddy / CodeBuddy：OpenAI 形状但**要专有的 X-Domain / X-IDE-* 头**
    # 与按模型族切 UA，所以不能走裸 openai（实测：缺头会 400）。
    "workbuddy": "buddy",
    "buddy": "buddy",
    # Cline：OpenAI 形状，但 bearer 必须带 `workos:` 前缀 + 客户端指纹头。
    "cline": "cline",
    # LobsterAI：OpenAI 形状 + 有道客户端的两个 X-LobsterAI-* 头。
    "lobsterai": "lobsterai",
    # TRAE：`Cloud-IDE-JWT` 认证 + 自定义事件流，完全不是 OpenAI 形状。
    "trae": "trae",
    # ZCode：Anthropic messages 协议 + Anthropic SSE。
    "zcode": "zcode",
    # MiniMax：同为 Anthropic messages，但端点/头不同，单独一套。
    "minimax": "minimax",
    # Loomy：OpenAI 兼容，但 `Authorization` 与 `token` 两个头都要发。
    "loomy": "loomy",
    # Raccoon：OpenAI 兼容 + `extra_body.thinking` 方言 + 三个自定义头。
    "raccoon": "raccoon",
    # CodeArts：OpenAI 兼容 + 华为云 SDK-HMAC-SHA256 签名（AK/SK/STS）。
    "codearts": "codearts",
    # Gemini：Code Assist 内部 RPC（`v1internal:streamGenerateContent`），
    # 既不是 OpenAI 也不是 Anthropic 形状。
    "gemini": "gemini",
}


def account_protocol(account: Account) -> str:
    """这个账号该用哪种发送协议。"""
    return CHANNEL_PROTOCOLS.get(account.channel or "", "openai")


class NoAccount(Exception):
    """没有能接这个请求的账号。`reason` 区分"没声明"与"都在冷却"。"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def explain_no_account(accounts: list[Account], model: str, now: float | None = None) -> str:
    """没有可用账号时，给一句**能指导下一步**的话，而不是干巴巴的 503。"""
    stamp = time.time() if now is None else now
    declared = [a for a in accounts if a.supports(model)]
    if not declared:
        known = sorted({m for a in accounts for m in a.models})
        tail = f"；当前号池只有：{', '.join(known)}" if known else "；号池是空的"
        return f"没有账号声明模型 {model}{tail}"
    blocked = [a for a in declared if a.blocked]
    cooling = [a for a in declared if not a.blocked and a.cooldown_until > stamp]
    if blocked:
        return (f"模型 {model} 的 {len(blocked)} 个账号凭据失效被停用，"
                f"请在管理页更换 key")
    if cooling:
        left = min(a.cooldown_until for a in cooling) - stamp
        return f"模型 {model} 的账号都在冷却（最快 {max(1, int(left))} 秒后恢复）"
    return f"模型 {model} 没有可用账号"


def chat(
    accounts: list[Account],
    payload: dict[str, Any],
    *,
    senders: dict[str, Callable[..., Any]] = SENDERS,
) -> Any:
    """执行一次对话：挑号 → 发 → 失败换号。返回上游 `requests.Response`。

    抛 `NoAccount`（没有可用账号）或 `UpstreamError`（所有尝试都失败）。
    调用方负责读流与 close。
    """
    model = str(payload.get("model") or "")
    stream = bool(payload.get("stream"))
    ordered = candidates(accounts, model)
    if not ordered:
        raise NoAccount(explain_no_account(accounts, model))

    last_error: UpstreamError | None = None
    # 协议标记从副本里取：**不能 pop 调用方的 dict**，否则重试时行为就变了。
    requested_protocol = str(payload.get("_protocol") or "")
    body = {k: v for k, v in payload.items() if k != "_protocol"}
    for account in ordered[:MAX_ATTEMPTS]:
        # 🔴 协议由**账号所属渠道**决定，不是全局一个值：号池里可以同时有
        # OpenAI 兼容上游和 Qoder 这种要 WASM 签名的上游。早先只在网关层取
        # 一个 `_protocol`，混池时必然有一类号用错协议（表现为上游 400/403）。
        protocol = requested_protocol or account_protocol(account)
        sender = senders.get(protocol) or senders["openai"]
        try:
            response = sender(
                base_url=account.base_url,
                api_key=account.api_key,
                payload=body,
                stream=stream,
                # Qoder 需要账号快照（machine_id/uid 参与签名）。
                account=account,
            )
        except UpstreamError as exc:
            last_error = exc
            mark_failure(account, status=exc.status)
            continue
        except TypeError:
            # 自定义 sender 可能不接 `account` 参数（第三方/测试替身）。
            try:
                response = sender(
                    base_url=account.base_url,
                    api_key=account.api_key,
                    payload=body,
                    stream=stream,
                )
            except UpstreamError as exc:
                last_error = exc
                mark_failure(account, status=exc.status)
                continue
        # 🔴 **HTTP 200 不等于成功**（2026-12-04 用户问「一个没号为什么不能轮换」）。
        #
        # TRAE 这类上游把业务错误**塞在 SSE 流里**：HTTP 200 +
        # `event:error {code:4008, message:"exceeded the quota"}`。
        # 早先这里只看状态码，200 就 mark_success + return —— 于是：
        # 不记失败、**不换下一个号**，号池"多号轮换"的核心价值形同虚设。
        #
        # 所以在写响应头之前偷看首个事件：是业务错误就记失败并换号；
        # 没读到错误就把字节塞回去，正常路径零影响。
        trap = _peek_stream_error(response)
        if trap is not None:
            last_error = UpstreamError(200, trap)
            mark_failure(account, status=200)
            try:
                response.close()
            except Exception:  # noqa: BLE001 [EXC-留痕] 关不掉不影响换号
                pass
            continue
        mark_success(account)
        # 把"这个响应该用哪种 SSE 解包"挂在响应上：调用方不必再反查账号。
        try:
            response._pool_protocol = protocol  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 [EXC-留痕] 只读对象挂不上就退回默认
            pass
        return response

    # 全试完了还不行：把最后一次的原因如实抛给调用方（别伪造成功）。
    raise last_error or UpstreamError(None, "没有可用的上游账号")


def _peek_stream_error(response: Any) -> str | None:
    """看看这个 200 响应其实是"业务错误流"吗。是就返回可读原因，否则 `None`。

    ## 为什么不能直接 response.text

    `sender` 返回的是**未读取的流式 Response**（`stream=True`）。
    整包读掉就把流吃了，正常路径再也拿不到内容 —— 那是把"能用的"改坏。
    所以只读**够判断的几行**，然后把读到的字节缓存回去。

    ## 怎么把读掉的字节还回去

    `requests` 的流式响应靠 `_content` / `_content_consumed` 两个约定：
    把已读字节拼回去并标记已消费，下游 `iter_lines()` 会直接从这里取。
    只对带 `iter_lines` 的对象生效；其它（测试替身）直接跳过 ——
    **宁可漏判也不能读坏**。

    ## 判据（要求确实是错误事件，不做宽泛猜测）

    - `event:error` 且带 `code`（TRAE）；
    - 或 `data: {"error": ...}`（OpenAI 兼容上游的流内报错）。
    """
    if not hasattr(response, "iter_lines") or not hasattr(response, "raw"):
        return None
    if getattr(response, "_content_consumed", None) is True:
        return None
    peeked = b""
    try:
        iterator = response.iter_lines(chunk_size=512)
        for index, raw in enumerate(iterator):
            if raw is None:
                continue
            piece = raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
            peeked += piece + b"\n"
            text = peeked.decode("utf-8", errors="replace")
            reason = _stream_error_reason(text)
            if reason is not None:
                return reason
            # 🔴 提前收手的判据必须**只认"真的有内容"**。
            #
            # 早先这里有 `index >= 3`，而 TRAE 的错误事件恰好排在第 4 行
            # （`notify_usage` / data / 空行 / **event:error**）——
            # 于是探测每次都刚好在读到错误前退出，轮换永远不会触发。
            # 教训：以"行数"当边界是不稳的，只该以**内容形态**为准。
            if '"choices"' in text or '"response"' in text:
                return None
        return None
    except Exception:  # noqa: BLE001 [EXC-留痕] 探测失败当正常，绝不误杀
        return None
    finally:
        if peeked:
            try:
                buffered = getattr(response, "_content", None) or b""
                response._content = peeked + buffered  # type: ignore[attr-defined]
                response._content_consumed = True  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 [EXC-留痕] 塞不回去就退回未消费
                pass


def _stream_error_reason(text: str) -> str | None:
    """从已读到的流前缀里认出业务错误（认不出就 `None`）。"""
    lowered = text.lower()
    if "event:error" not in lowered and '"error"' not in lowered:
        return None
    import json as _json

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.lower().startswith("data:"):
            continue
        blob = stripped[5:].strip()
        if not blob or blob == "[DONE]":
            continue
        try:
            frame = _json.loads(blob)
        except ValueError:
            continue
        if not isinstance(frame, dict):
            continue
        message = frame.get("message") or ""
        code = frame.get("code")
        error = frame.get("error")
        if isinstance(error, dict):
            message = message or error.get("message") or ""
            code = code if code is not None else error.get("code")
        if not message and code is None:
            continue
        head = "上游拒绝这次请求"
        if code is not None:
            head += f"（码 {code}）"
        if message:
            head += f"：{message}"
        return head
    return None


def response_protocol(response: Any) -> str:
    """这个上游响应该用哪种解包方式（`openai` / `qoder`）。"""
    return str(getattr(response, "_pool_protocol", "openai") or "openai")


def models_payload(accounts: list[Account], catalog: list[str]) -> dict[str, Any]:
    """`/v1/models` 的响应体。只列**至少有一个可用账号**的模型。

    列出来的每个都必须真能调通——把冷却中的模型也列出来，用户会以为能用。

    ## 🔴 显示名（2026-12-03 用户报障）

    用户截图里是 `auto` / `ultimate` / `smodel` / `dfmodel` 一堆**内部代号**，
    而他只勾了 `DeepSeek-Flash`。上游 `model_meta[id]["name"]` 里本来就有真名，
    但这里只返回了 `id`，核心模型选择器只能照 `id` 显示。

    所以每条额外带 `name`（给人看）与 `channel`（分组用）：

    - **`id` 绝对不能变**：那是发给上游的 `model` 字段，换成显示名会全部 404。
      OpenAI 规范里 `id` 就是调用的键，`name` 只是补充；
    - `channel` 让核心能把同一个模型按渠道分组（用户要的"按渠道分组"）；
    - 取不到显示名就退回 `id`——**不能因为没有名字就把模型藏起来**。
    """
    now = time.time()
    usable = {
        model
        for model in catalog
        if any(a.supports(model) and a.available(now) for a in accounts)
    }
    rows: list[dict[str, Any]] = []
    for model in catalog:
        if model not in usable:
            continue
        # 归属：声明了这个模型、且当前可用的第一个渠道。
        channel = next(
            (
                a.channel for a in accounts
                if a.channel and a.supports(model) and a.available(now)
            ),
            "",
        )
        label = _model_label(accounts, model)
        row: dict[str, Any] = {
            "id": model,
            "object": "model",
            "created": 0,
            "owned_by": "freepool",
        }
        # 只有与 id 不同才给 `name`：相同的话前端 `name || id` 也会得到同一个字，
        # 不给可以少一份可能过期的冗余数据。
        if label and label != model:
            row["name"] = label
        if channel:
            row["channel"] = channel
        rows.append(row)
    return {"object": "list", "data": rows}


def _model_label(accounts: list[Account], model: str) -> str:
    """跨账号解析显示名（实现在 `pool`，这里只是薄包装）。

    为什么要包一层而不是直接 import：`gateway` 是"协议层"，
    它只该知道"有个能给我显示名的函数"，不该自己懂 `model_meta` 的结构。
    """
    try:
        from pool import resolve_model_label

        return resolve_model_label(accounts, model)
    except Exception:  # noqa: BLE001 [EXC-留痕] 显示名拿不到不该让 /v1/models 失败
        return str(model or "")


def sse_relay(response: Any) -> Any:
    """把上游 SSE 逐块转给下游（不攒包、不改内容）。

    🔴 **不重复补 `[DONE]`**：上游自己会发 `data: [DONE]`，再补一个就是两个
    （2026-11-29 实测踩到）。只在**上游没发过**且连接中断时补一个收尾。
    """
    sent_done = False
    try:
        for chunk in response.iter_lines(decode_unicode=False):
            if chunk is None:
                continue
            if b"[DONE]" in chunk:
                sent_done = True
            # 保留原始空行（SSE 的事件分隔），不要被过滤掉。
            yield chunk + b"\n"
    except Exception:  # noqa: BLE001 [EXC-留痕] 上游中断：已发内容有效，补 DONE 收尾
        pass
    finally:
        try:
            response.close()
            session = getattr(response, "_pool_lite_session", None)
            if session is not None:
                session.close()
        except Exception:  # noqa: BLE001 [EXC-留痕] 关闭失败不该影响响应
            pass
    if not sent_done:
        yield b"data: [DONE]\n\n"


def json_relay(response: Any) -> dict[str, Any]:
    """非流式：读整包并归还 Session。"""
    try:
        return response.json()
    finally:
        try:
            response.close()
            session = getattr(response, "_pool_lite_session", None)
            if session is not None:
                session.close()
        except Exception:  # noqa: BLE001 [EXC-留痕] 关闭失败不该影响响应
            pass


def error_body(message: str, code: str = "pool_unavailable") -> dict[str, Any]:
    """OpenAI 风格的错误体（Demiurge 侧与前端都按这个形状解析）。"""
    return {"error": {"message": message, "type": "pool_error", "code": code}}
