"""上游适配器：把"一次对话请求"发到某个账号指向的上游，并归一化结果。

**为什么分适配器**：不同上游的协议真的不一样（实测：openai-chat / anthropic-messages /
openai-responses 三种并存）。把 Anthropic 当 OpenAI 打，拿到的是一个你看不懂的 400。

本模块只内置 `openai` 一种（覆盖绝大多数：官方 API、自建网关、百智云这类 Anthropic 协议
上游在**网关侧**先用 OpenAI 兼容口转一次的场景）。新增协议 = 加一个 `_send_xxx` 并登记进
`SENDERS`，**不要**在调用点写 if/else 散落一堆特判。
"""
from __future__ import annotations

import sys
from typing import Any

import requests

#: 单次上游请求的超时（秒）。流式也要有个上限，否则卡死的上游会一直占着连接。
UPSTREAM_TIMEOUT = 300


class UpstreamError(Exception):
    """上游失败。`status` 为 None 表示网络层失败（没拿到 HTTP 响应）。"""

    def __init__(self, status: int | None, message: str, *, account_wide: bool = False):
        super().__init__(message)
        self.status = status
        self.message = message
        self.account_wide = account_wide


def _headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _session() -> requests.Session:
    """上游可能是本机/局域网网关：不让系统代理接管（与 Demiurge 对话链同口径）。"""
    session = requests.Session()
    session.trust_env = False
    return session


def send_openai(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
) -> requests.Response:
    """发到 OpenAI 兼容上游。返回**未读取的** Response（流式由调用方逐块转发）。

    失败统一抛 `UpstreamError`，把 HTTP 状态码带出来——号池靠它决定冷却多久。
    """
    url = f"{base_url.rstrip('/')}/chat/completions"
    body = dict(payload)
    body["stream"] = stream
    session = _session()
    try:
        response = session.post(
            url, headers=_headers(api_key), json=body,
            timeout=UPSTREAM_TIMEOUT, stream=stream,
        )
    except requests.RequestException as exc:
        session.close()
        raise UpstreamError(None, f"上游连接失败：{exc}") from exc
    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.text[:300]
        except Exception:  # noqa: BLE001 [EXC-留痕] 读错误体失败不该掩盖原始状态码
            detail = ""
        status = response.status_code
        response.close()
        session.close()
        raise UpstreamError(status, f"上游 {status}：{detail}") from None
    # 调用方负责 close；但 Session 若要复用需挂在 response 上，这里简化：流式读完即关。
    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


def list_models(*, base_url: str, api_key: str) -> list[str]:
    """读上游模型列表；失败返回空表（探测失败不该让整个管理面报错）。"""
    url = f"{base_url.rstrip('/')}/models"
    session = _session()
    try:
        response = session.get(url, headers=_headers(api_key), timeout=15)
        if response.status_code >= 400:
            return []
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []
    finally:
        session.close()
    rows = payload.get("data") if isinstance(payload, dict) else payload
    out: list[str] = []
    for item in rows or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and item.get("id"):
            out.append(str(item["id"]))
    return out


#: 协议 → 发送实现。新增协议在这里登记。
#:
#: `qoder` 不是 OpenRouter/OpenAI 兼容口：它要 WASM 签名的 `Bearer COSY.<…>`
#: 与加密 body，所以走独立实现（见 `qoder_sender.py`）。网关按
#: `payload["_protocol"]` 选这里的分支。
SENDERS = {
    "openai": send_openai,
}


def _register_optional_senders() -> None:
    """延迟登记各渠道的专用发送器。

    为什么延迟：`qoder_sender` 依赖 `qoder_wasm` → 需要 wasmtime；
    `buddy_sender` 独立。没装 wasmtime 的环境（或不需要 Qoder 的用户）不该因为
    import 失败而整个插件起不来——那是"一个渠道拖垮所有渠道"。
    """
    import logging

    log = logging.getLogger("freepool")
    for protocol, module_name, func_name in (
        ("qoder", "qoder_sender", "send_qoder"),
        ("buddy", "buddy_sender", "send_buddy"),
        ("cline", "cline_sender", "send_cline"),
        ("lobsterai", "lobsterai_sender", "send_lobsterai"),
        ("trae", "trae_sender", "send_trae"),
        ("zcode", "zcode_sender", "send_zcode"),
        ("minimax", "minimax_sender", "send_minimax"),
        ("loomy", "loomy_sender", "send_loomy"),
        ("raccoon", "raccoon_sender", "send_raccoon"),
        ("codearts", "codearts_sender", "send_codearts"),
        ("gemini", "gemini_sender", "send_gemini"),
    ):
        try:
            module = __import__(module_name, fromlist=[func_name])
            # 🔴 把**共享的** UpstreamError 类注入进去，让模块抛出的异常
            # 能被网关的 `except UpstreamError` 捕获。
            # 不这么做的话，模块里自己定义的同名类会被漏接，
            # 异常穿出重试循环 → 不换号、不冷却（2026-12-01 实测踩到）。
            binder = getattr(module, "bind_upstream_error", None)
            if callable(binder):
                binder(UpstreamError)
            # OpenAI 兼容的渠道共用 `openai_compat` 的基类，异常绑定在那里。
            compat = sys.modules.get("openai_compat")
            if compat is not None and hasattr(compat, "bind_upstream_error"):
                compat.bind_upstream_error(UpstreamError)
            SENDERS[protocol] = getattr(module, func_name)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 缺依赖要留痕但不阻断
            log.warning("%s 推理不可用（%s）；其它渠道不受影响", protocol, exc)


_register_optional_senders()
