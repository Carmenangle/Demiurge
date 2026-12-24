"""OpenAI 兼容网关：`/v1/models` + `/v1/chat/completions`（含流式与故障转移）。

**这一层是插件的门面**：Demiurge 把它当普通 provider 用，不关心号池内部。

三条行为约定：

1. **只挑声明/发现该模型的可用账号**（`pool.candidates` 保证），按缺失、停用、凭据、限流等分类报错。
2. **按失败范围决定是否换号**：按宿主策略限制次数，401/429 可换号，
   请求不合法不换号；限流默认只影响当前模型，发送器可明确标记账号级额度故障。
3. **流式直通**：上游 SSE 边读边写，不攒整包（攒了就别交流式了）。
   🔴 流式一旦开始写响应头就不能再换号——所以**换号只在拿到上游响应头之前做**。
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from typing import Any

from adapters import SENDERS, UpstreamError
from pool import Account, all_models, candidates, credential_rank, mark_failure, mark_success
from routing import RoutingPolicy, Scheduler
from trae_sender import is_model_rate_limit

MAX_ATTEMPTS = RoutingPolicy().max_credentials
MODEL_ROUTE_PREFIX = "freepool/"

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
    """选号失败：由结构化状态决定调用方是否应该重试。"""

    def __init__(self, reason: str, status: int, code: str):
        super().__init__(reason)
        self.reason = reason
        self.status = status
        self.code = code


def explain_no_account(accounts: list[Account], model: str, now: float | None = None) -> str:
    """没有可用账号时，给一句**能指导下一步**的话，而不是干巴巴的 503。"""
    return _no_account(accounts, model, now).reason


def _no_account(accounts: list[Account], model: str, now: float | None = None) -> NoAccount:
    stamp = time.time() if now is None else now
    declared = [a for a in accounts if model in a.model_ids()]
    if not declared:
        known = sorted(m for m in all_models(accounts) if candidates(accounts, m, stamp))
        sample = f"；可用模型示例：{', '.join(known[:8])}" if known else ""
        return NoAccount(f"没有账号声明模型 {model}；请重新选择可用对话模型{sample}",
                         404, "model_not_found")
    active = [a for a in declared if a.enabled and a.supports(model)]
    if not active:
        return NoAccount(f"模型 {model} 或其账号已停用，请在管理页启用或换模型",
                         403, "model_disabled")
    usable_creds = [a for a in active if not a.blocked and not (
        a.auth_failures > 0 and a.cooldown_until > stamp)]
    if not usable_creds:
        return NoAccount(f"模型 {model} 的可选账号凭据失效，请在管理页续期或更换 key",
                         401, "credentials_unavailable")
    ready_accounts = [a for a in usable_creds if a.available(stamp)]
    if ready_accounts and all(a.model_cooldowns.get(model, 0) > stamp for a in ready_accounts):
        left = min(a.model_cooldowns[model] for a in ready_accounts) - stamp
        return NoAccount(f"模型 {model} 已限流（最快 {max(1, int(left) + 1)} 秒后恢复）",
                         429, "model_rate_limited")
    deadlines = [max(a.cooldown_until, a.model_cooldowns.get(model, 0)) for a in usable_creds]
    if all(t > stamp for t in deadlines):
        left = min(deadlines) - stamp
        return NoAccount(f"模型 {model} 的账号都在冷却（最快 {max(1, int(left) + 1)} 秒后恢复）",
                         503, "pool_cooling_down")
    return NoAccount(f"模型 {model} 没有可用账号", 503, "pool_unavailable")


def upstream_error_response(error: UpstreamError) -> tuple[int, str]:
    """只在 HTTP 边界映射上游错误，保留请求级 4xx。"""
    status = error.status
    if status in (401, 403):
        return 401, "credentials_unavailable"
    if status == 429:
        return 429, "account_rate_limited" if error.account_wide else "model_rate_limited"
    if status is not None and 400 <= status < 500:
        return status, "request_rejected"
    return 502, "upstream_failed"


def _record_upstream_error(account: Account, model: str, error: UpstreamError,
                           policy: RoutingPolicy) -> None:
    mark_failure(account, status=error.status, model="" if error.account_wide else model,
                 transient_cooldown=policy.transient_cooldown)
    if upstream_error_response(error)[1] == "request_rejected":
        raise error


def _trae_device_order(account: Account) -> tuple[int, bool]:
    meta = account.credential_meta
    current_device = bool(re.fullmatch(r"[1-9][0-9]{14}", str(meta.get("device_id") or "")))
    current_machine = bool(re.fullmatch(r"[0-9a-fA-F]{64}", str(meta.get("machine_id") or "")))
    return account.priority, not (current_device and current_machine)


def chat(
    accounts: list[Account],
    payload: dict[str, Any],
    *,
    senders: dict[str, Callable[..., Any]] = SENDERS,
    policy: RoutingPolicy | None = None,
    scheduler: Scheduler | None = None,
    session: str = "",
) -> Any:
    """执行一次对话：挑号 → 发 → 失败换号。返回上游 `requests.Response`。

    抛 `NoAccount`（没有可用账号）或 `UpstreamError`（所有尝试都失败）。
    调用方负责读流与 close。
    """
    route = model = str(payload.get("model") or "")
    channel = ""
    if model.startswith(MODEL_ROUTE_PREFIX):
        channel, separator, model = model.removeprefix(MODEL_ROUTE_PREFIX).partition("/")
        if not channel or not separator or not model:
            raise NoAccount("号池模型标识无效，请重新选择模型", 400, "request_rejected")
        accounts = [account for account in accounts if account.channel == channel]
    stream = bool(payload.get("stream"))
    if not candidates(accounts, model):
        raise _no_account(accounts, model)

    policy = policy or RoutingPolicy()
    scheduler = scheduler or Scheduler()
    last_error: UpstreamError | None = None
    tried: set[str] = set()
    retryable: dict[str, Account] = {}
    # 协议标记从副本里取：**不能 pop 调用方的 dict**，否则重试时行为就变了。
    requested_protocol = "" if channel else str(payload.get("_protocol") or "")
    body = {k: v for k, v in payload.items() if k != "_protocol"}
    body["model"] = model
    for round_index in range(policy.retries + 1):
        if round_index:
            retry_wait = _retry_wait(retryable.values(), model, policy.max_retry_wait)
            if retry_wait is None:
                break
            if retry_wait:
                time.sleep(retry_wait)
        remaining = list(retryable.values()) if round_index else accounts
        retryable = dict(retryable) if round_index else {}
        attempted_this_round: set[str] = set()
        while round_index or not policy.max_credentials or len(tried) < policy.max_credentials:
            ordered = candidates([a for a in remaining if a.id not in attempted_this_round], model)
            if not ordered:
                break
            # 有健康凭据的候选时，不让凭据已过期/被拒的号参与本轮挑选
            # （否则同优先级下 scheduler 仍可能把它们排在前面）。
            if credential_rank(ordered[0]) == 0:
                ordered = [a for a in ordered if credential_rank(a) == 0]
            priority = ordered[0].priority
            tier = [a for a in ordered if a.priority == priority]
            if all(a.channel == "trae" for a in tier):
                device_order = min(_trae_device_order(a) for a in tier)
                tier = [a for a in tier if _trae_device_order(a) == device_order]
            account = scheduler.choose(tier, policy, route, session)
            attempted_this_round.add(account.id)
            tried.add(account.id)
            retryable.pop(account.id, None)
            protocol = requested_protocol or account_protocol(account)
            try:
                response = _send_and_peek(senders.get(protocol) or senders["openai"],
                                          account, body, stream, protocol)
            except UpstreamError as error:
                last_error = error
                _record_upstream_error(account, model, error, policy)
                if upstream_error_response(error)[1] == "upstream_failed":
                    retryable[account.id] = account
                continue
            mark_success(account, model=model)
            scheduler.remember(account, policy, route, session)
            return response

    raise last_error or _no_account(accounts, model)


def _retry_wait(accounts: Iterable[Account], model: str, limit: int) -> float | None:
    now = time.time()
    wait = min((max(0.0, account.cooldown_until - now)
                for account in accounts if account.enabled and not account.blocked
                and account.supports(model) and account.auth_failures == 0
                and account.model_cooldowns.get(model, 0.0) <= now
                and account.cooldown_until <= now + limit), default=None)
    return wait


def _send_and_peek(sender: Callable[..., Any], account: Account, body: dict[str, Any],
                   stream: bool, protocol: str) -> Any:
    args = dict(base_url=account.base_url, api_key=account.api_key, payload=body, stream=stream)
    try:
        response = sender(**args, account=account)
    except TypeError as error:
        if error.__traceback__ is None or error.__traceback__.tb_next is not None:
            raise
        response = sender(**args)
    # TRAE always sends SSE. Check the prelude before forwarding headers or content.
    try:
        trap = (_peek_trae_error(response) if protocol == "trae"
                else _peek_stream_error(response, stream=stream))
        if trap is not None:
            raise UpstreamError(200, trap)
    except UpstreamError:
        _close_response(response)
        raise
    try:
        response._pool_protocol = protocol
    except Exception:  # noqa: BLE001 [EXC-留痕] 只读响应对象使用默认协议
        pass
    return response


def _close_response(response: Any) -> None:
    for obj in (response, getattr(response, "_pool_lite_session", None)):
        if obj is not None:
            try:
                obj.close()
            except Exception:  # noqa: BLE001 — 清理失败不覆盖上游错误
                pass


def _peek_trae_error(response: Any) -> None:
    """Look through a bounded prelude and replay the one existing line iterator."""
    from itertools import chain

    import requests

    lines = iter(response.iter_lines(chunk_size=64, decode_unicode=False))
    prefix: list[bytes] = []
    event = ""
    try:
        for _ in range(32):
            line = next(lines, None)
            if line is None:
                raise UpstreamError(None, "TRAE 未返回对话内容")
            prefix.append(line)
            stripped = line.strip()
            if not stripped:
                event = ""
            elif stripped.startswith(b"event:"):
                event = stripped[6:].strip().decode("utf-8", errors="replace")
            elif stripped.startswith(b"data:"):
                frame = _json_or_none(stripped[5:].strip())
                if not isinstance(frame, dict):
                    continue
                if event == "error" or isinstance(frame.get("error"), dict):
                    detail = frame.get("error") if isinstance(frame.get("error"), dict) else frame
                    code, message = detail.get("code"), str(detail.get("message") or "")[:300]
                    reason = f"TRAE 上游错误（码 {code}）：{message}"
                    if str(code) == "4001" and ("param" in message.lower() or "参数" in message):
                        raise UpstreamError(400, reason)
                    if str(code) == "4008":
                        raise UpstreamError(429, reason, account_wide=True)
                    if is_model_rate_limit(code):
                        raise UpstreamError(429, reason)
                    raise UpstreamError(None, reason)
                if any(frame.get(key) for key in ("response", "reasoning_content", "tool_calls")):
                    break
                if event == "done":
                    raise UpstreamError(None, "TRAE 已结束，但没有返回对话内容")
    except requests.RequestException as exc:
        raise UpstreamError(None, f"TRAE 等待首个对话事件失败（{type(exc).__name__}）") from exc

    replay = chain(prefix, lines)
    response.iter_lines = lambda *args, **kwargs: replay


def _peek_stream_error(response: Any, *, stream: bool = False) -> str | None:
    """看看这个 200 响应其实是"业务错误流"吗。是就返回可读原因，否则 `None`。

    ## 两种模式，因为"读多少"的安全边界不同

    - **非流式（`stream=False`）**：客户端要的就是完整结果，上游也必然在
      response 里给完。这时可以**整包读出来**判断，读出来的字节缓存好交给
      下游，一字节不丢。
    - **流式（`stream=True`）**：绝对不能读干 —— 那等于把流式变大批量。
      只探前几行，读到正常内容（有 `response` / `choices`）立刻收手。

    ## 踩过的坑（务必不要再犯）

    早先两种场景都只读几行、再"回卷"给下游。结果实测量出：
    `requests` 的 `iter_lines()` 走 `raw.stream()`，一旦底层游标被推进，
    回卷**根本不完整** —— 非流式请求因此返回 HTTP 200 但 `content: ""`。
    所以非流式必须整包读、走缓存，别指望回卷。

    ## 判据（要求确实是错误事件，不做宽泛猜测）

    - `event:error` 且带 `code`（TRAE）；
    - 或 `data: {"error": ...}`（OpenAI 兼容上游的流内报错）。
    """
    if not hasattr(response, "iter_lines") or not hasattr(response, "raw"):
        return None
    if getattr(response, "_content_consumed", None) is True:
        return None

    if not stream:
        # 非流式：整包读完，再让所有读取入口都从缓存吐。
        peeked = b""
        try:
            peeked = response.content or b""
        except Exception:  # noqa: BLE001 [EXC-留痕] 读不动就不探测
            return None
        if not peeked:
            return None
        text = peeked.decode("utf-8", errors="replace")

        def _from_cache(*_args: Any, **_kwargs: Any):
            for line in text.splitlines():
                yield line.encode("utf-8")

        def _content_from_cache(*_args: Any, **_kwargs: Any):
            yield peeked

        try:
            response.iter_lines = _from_cache  # type: ignore[assignment]
            response.iter_content = _content_from_cache  # type: ignore[assignment]
            response.json = lambda *a, **k: _json_or_none(peeked)  # type: ignore[assignment]
            response.text = text  # type: ignore[attr-defined]
            response._content = peeked  # type: ignore[attr-defined]
            response._content_consumed = True  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 [EXC-留痕] 装不上就保持原样
            pass
        return _stream_error_reason(text)

    # 流式：**整包读进内存再判断**，之后所有读取入口都从缓存吐。
    #
    # ⚠️ 试过两种"边读边回卷"的做法，都不可靠：
    # - 用 `iter_lines` 探完再套 `_replay` ⇒ 行缓冲错位，只出一帧就断；
    # - 用 `iter_content` 探完再 `raw.read()` ⇒ raw 游标已到头，剩余 0 字节。
    #
    # 根本原因：requests/urllib3 的流式解码把状态藏在好几个地方
    # （raw 游标、解码器缓冲、`iter_lines` 的 pending），**没有安全的回退点**。
    #
    # 所以改成：一次性读完整包（实测 TRAE 一次请求约 0.3 秒、几十 KB），
    # 判断完把完整字节交给缓存版读取器。代价是首字节延迟变成"整包延迟"，
    # 换来的是**内容不丢** —— 内容丢了比慢 0.3 秒严重得多。
    head = b""
    try:
        head = response.content or b""
    except Exception:  # noqa: BLE001 [EXC-留痕] 读不动就不探测
        return None
    if not head:
        return None
    text = head.decode("utf-8", errors="replace")
    reason = _stream_error_reason(text)
    if reason is not None:
        return reason

    def _content_replay(*_args: Any, **_kwargs: Any):
        yield head

    def _lines_replay(*_args: Any, **_kwargs: Any):
        # 🔴 空行是 SSE 的事件分隔符，必须原样回放（2026-12-04 实测）。
        # 过滤掉空行会让下游收到 `data:…\ndata:…` 的粘连流；裸 requests 能忍，
        # 但标准 OpenAI 客户端（SDK / LangChain）按空行分帧，解析结果为零事件。
        # `splitlines()` 本身保留空行，并把 CRLF 归一成单独一行。
        for line in head.splitlines():
            yield line

    try:
        response.iter_content = _content_replay  # type: ignore[assignment]
        response.iter_lines = _lines_replay  # type: ignore[assignment]
        response._content = head  # type: ignore[attr-defined]
        response._content_consumed = True  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 [EXC-留痕] 装不上退回未消费
        pass
    return None


def _json_or_none(raw: bytes) -> Any:
    """尽量把字节解析成 JSON（失败返回 None，由调用方决定怎么办）。"""
    import json as _json

    try:
        return _json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None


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

    - `id` 是请求使用的键。同名跨渠道时附带渠道，转发时恢复原始模型 ID。
    - `channel` 让核心能把同一个模型按渠道分组（用户要的"按渠道分组"）；
    - 取不到显示名就退回 `id`——**不能因为没有名字就把模型藏起来**。
    """
    now = time.time()
    sources: dict[str, dict[str, list[Account]]] = {}
    for account in accounts:
        for model in account.model_ids():
            sources.setdefault(model, {}).setdefault(account.channel, []).append(account)
    rows: list[dict[str, Any]] = []
    for model in catalog:
        holders = sources.get(model, {})
        for channel, scoped in holders.items():
            if not candidates(scoped, model, now):
                continue
            qualified = channel and len(holders) > 1
            model_id = f"{MODEL_ROUTE_PREFIX}{channel}/{model}" if qualified else model
            label = _model_label(scoped, model)
            row: dict[str, Any] = {"id": model_id, "object": "model", "created": 0, "owned_by": "freepool"}
            if label and label != model_id:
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
