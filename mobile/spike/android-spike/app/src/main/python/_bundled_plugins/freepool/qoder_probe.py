"""模型可用性探测（拍的是**真实一次最小请求**，不是看文档猜）。

## 为什么需要它

用户的原话：「不具备实时性，用户都不知道免费模型什么时候就结束了，
也不能时刻观察到积分在不用模型的倍率消耗上有没有更新」。

xdpool 的倍率与"哪些模型免费"是**硬编码常量**（随插件发布冻结），
所以免费额度今天没了、倍率明天变了，它还按老数据告诉你能用——用户被扣了额度才发现。

## 做法（照 our-free-model 的 `probe.js`）

对每个模型发**一次最小请求**（几个 token、一句固定话），按响应判定：

| 判定 | 依据 |
|---|---|
| `available` | 真的吐出了内容 |
| `throttled` | 上游说额度/限流（"free usage limit reached" 之类） |
| `region-blocked` | 上游说地区不可用 |
| `unauthorized` | 401/403（凭据问题，要重新登录） |
| `unknown` | 超时/网络/认不出的错误——**不猜** |

## 关键纪律

1. **不谎报**：认不出来就是 `unknown`，把上游原话存下来给用户看，不编解释。
2. **记录时间**：每条结论带 `at`（毫秒）。没有时间的结论等于假结论——
   用户看到"未知"却不知道是几小时前的，比没有更糟。
3. **本身要花额度**：探测是真请求，所以 `max_tokens` 压到极小，并支持
   "只探指定的几个模型"。
"""
from __future__ import annotations

import json
import time
from typing import Any

import requests

from qoder_sender import build_client

#: 判定值。顺序即面板上的严重程度（available 最好）。
STATE_AVAILABLE = "available"
STATE_THROTTLED = "throttled"
STATE_REGION_BLOCKED = "region-blocked"
STATE_UNAUTHORIZED = "unauthorized"
STATE_NO_OUTPUT = "no-output"
STATE_UNKNOWN = "unknown"

STATE_LABELS: dict[str, str] = {
    STATE_AVAILABLE: "可用",
    STATE_THROTTLED: "额度用尽/限流",
    STATE_REGION_BLOCKED: "地区不可用",
    STATE_UNAUTHORIZED: "凭据失效",
    STATE_NO_OUTPUT: "无输出",
    STATE_UNKNOWN: "未知",
}

#: 上游措辞 → 判定。**只放实测确认过的原话**，别凭想象加。
#:
#: 🔴 中文也要收：我们自己的 sender 把上游错误翻成中文后，
#: 这句话会**再次流回这里判定**。早先只有英文标记，于是
#: 「额度已用尽」被判成 `unknown`——面板显示"未知"而不是"额度用尽"，
#: 用户看不出该等额度还是该换号（2026-12-01 实测 zcode）。
_THROTTLE_MARKERS = (
    "free usage limit", "limit reached", "quota", "exceeded",
    "rate limit", "too many requests", "insufficient",
    # 中文（我们自己的 sender 输出的可读原因）
    "额度已用尽", "额度不足", "积分已耗尽", "积分不足", "余额不足",
    "没有可用权益", "限流", "频率限制", "超出限制",
)
_REGION_MARKERS = (
    "not available in your country", "region", "unsupported country",
    "地区不可用", "不支持的地区",
)

#: 探测只输出这么点，尽量少花额度。
PROBE_MAX_TOKENS = 8
PROBE_PROMPT = "hi"


def _classify(status: int, detail: str) -> str:
    """按状态码 + 上游原话判定。**认不出返回 unknown**，绝不猜。"""
    if status in (401, 403):
        return STATE_UNAUTHORIZED
    lowered = (detail or "").lower()
    if any(marker in lowered for marker in _REGION_MARKERS):
        return STATE_REGION_BLOCKED
    if any(marker in lowered for marker in _THROTTLE_MARKERS):
        return STATE_THROTTLED
    if status == 429:
        return STATE_THROTTLED
    if status in (402,):
        return STATE_THROTTLED
    return STATE_UNKNOWN


def _clean_detail(raw: str) -> str:
    """上游原话去噪：JSON 里嵌套的 JSON 字符串要摊平，但**不改写内容**。"""
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except ValueError:
        return text[:300]
    if isinstance(parsed, dict):
        # 常见形状：{"code": "112", "message": "{\"pricingUrl\": \"...\"}"}
        message = parsed.get("message")
        if isinstance(message, str):
            try:
                inner = json.loads(message)
                if isinstance(inner, dict) and inner.get("pricingUrl"):
                    return f"{message} （{inner['pricingUrl']}）"
            except ValueError:
                pass
            return message[:300]
        if parsed.get("error"):
            return str(parsed["error"])[:300]
    return text[:300]


def _probe_request(account: Any, model_id: str) -> dict[str, Any]:
    """按**账号所属渠道**构造一个最小探测请求。

    ## 为什么不能只用 Qoder 的签名器（2026-12-01 修）

    早先这里硬写 `qoder_sender.build_client`，于是探 trae/zcode/buddy 时
    必然失败（签名器不认识那些渠道），面板上全是"签名失败"。
    探测是"哪个模型现在能用"的唯一手段，只对一个渠道有效等于没有。

    现在按渠道分派到各自的 sender，返回统一的
    `{url, headers, body(可选), json(可选)}`。
    """
    channel = str(getattr(account, "channel", "") or "")
    messages = [{"role": "user", "content": PROBE_PROMPT}]

    if channel in ("qoder", "qodercn"):
        client = build_client(account)
        request = client.build_request(
            model_key=model_id,
            messages=messages,
            max_tokens=PROBE_MAX_TOKENS,
            display_name=model_id,
        )
        return {
            "url": request["url"],
            "headers": request["headers"],
            "body": request["body"].encode("utf-8"),
        }

    payload = {
        "model": model_id,
        "messages": messages,
        "max_tokens": PROBE_MAX_TOKENS,
        "stream": True,
    }
    if channel in ("workbuddy", "buddy"):
        from buddy_sender import build_headers, CHAT_PATH, PRODUCTS

        product = PRODUCTS.get(channel) or PRODUCTS["workbuddy"]
        return {
            "url": f"{product['endpoint']}{CHAT_PATH}",
            "headers": build_headers(account, model_id),
            "json": payload,
        }
    if channel == "trae":
        from trae_sender import AGENT_HOST, CHAT_PATH, build_body, build_headers

        return {
            "url": f"{AGENT_HOST}{CHAT_PATH}",
            "headers": build_headers(account),
            "json": build_body(payload),
        }
    if channel == "zcode":
        from zcode_sender import MESSAGES_PATH, ORIGIN, build_body, build_headers

        return {
            "url": f"{ORIGIN}{MESSAGES_PATH}",
            "headers": {**build_headers(account), "Accept": "text/event-stream"},
            "json": build_body(payload),
        }
    if channel == "cline":
        from cline_sender import API_BASE, CHAT_PATH, build_headers

        return {
            "url": f"{API_BASE}{CHAT_PATH}",
            "headers": build_headers(account),
            "json": payload,
        }
    if channel == "lobsterai":
        from lobsterai_sender import API_BASE, CHAT_PATH, build_headers

        return {
            "url": f"{API_BASE}{CHAT_PATH}",
            "headers": build_headers(account),
            "json": payload,
        }

    # 其余渠道：走通用 OpenAI 兼容口。
    base = str(getattr(account, "base_url", "") or "").rstrip("/")
    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    return {
        "url": f"{base}/chat/completions",
        "headers": {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        "json": payload,
    }


def _relay_for(channel: str):
    """按渠道取 SSE 转换器（与 `serve._relay_for` 同口径）。"""
    if channel in ("qoder", "qodercn"):
        from qoder_sender import iter_openai_sse

        return iter_openai_sse
    if channel == "trae":
        from trae_sender import iter_openai_sse

        return iter_openai_sse
    if channel == "zcode":
        from zcode_sender import iter_openai_sse

        return iter_openai_sse
    # buddy / cline / lobsterai / 通用口都是标准 OpenAI 形状。
    from openai_compat import iter_openai_sse

    return iter_openai_sse


def probe_model(account: Any, model_id: str, *, timeout: int = 60) -> dict[str, Any]:
    """探测**一个**模型。返回 `{state, detail, latency_ms, at}`，永不抛。

    「永不抛」是刻意的：一个模型探测失败不该让整轮探测中断——
    那正是"一个坏号拖垮整批"的老毛病。
    """
    started = time.time()
    stamp = int(started * 1000)
    channel = str(getattr(account, "channel", "") or "")
    try:
        request = _probe_request(account, model_id)
        relay = _relay_for(channel)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 构造请求失败也要给出可读结论
        return {
            "state": STATE_UNKNOWN,
            "detail": f"构造请求失败：{exc}",
            "latency_ms": int((time.time() - started) * 1000),
            "at": stamp,
        }

    session = requests.Session()
    session.trust_env = True
    try:
        post_kwargs: dict[str, Any] = {
            "headers": request["headers"], "timeout": timeout, "stream": True,
        }
        if "json" in request:
            post_kwargs["json"] = request["json"]
        else:
            post_kwargs["data"] = request["body"]
        response = session.post(request["url"], **post_kwargs)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 网络层失败
        session.close()
        return {
            "state": STATE_UNKNOWN,
            "detail": f"网络错误：{exc}"[:300],
            "latency_ms": int((time.time() - started) * 1000),
            "at": stamp,
        }

    try:
        if response.status_code >= 400:
            detail = _clean_detail(response.text[:400])
            return {
                "state": _classify(response.status_code, detail),
                "detail": f"HTTP {response.status_code}：{detail}" if detail else f"HTTP {response.status_code}",
                "latency_ms": int((time.time() - started) * 1000),
                "at": stamp,
            }

        saw_output = False
        first_delta: int | None = None
        for chunk in relay(response):
            text = chunk.decode("utf-8", "replace").strip()
            if not text or text.startswith("data: [DONE]"):
                continue
            if '"model_error"' in text:
                body = text[5:] if text.startswith("data:") else text
                try:
                    payload = json.loads(body)
                except ValueError:
                    payload = {}
                detail = str(payload.get("message") or body)[:300]
                code = payload.get("code")
                state = _classify(200, detail)
                if state == STATE_UNKNOWN and str(code) == "112":
                    # 112 实测就是额度/订阅问题（带 pricingUrl）。
                    state = STATE_THROTTLED
                if state == STATE_UNKNOWN and str(code) == "105":
                    state = STATE_UNAUTHORIZED
                return {
                    "state": state,
                    "detail": detail,
                    "code": code,
                    "latency_ms": int((time.time() - started) * 1000),
                    "at": stamp,
                }
            if '"choices"' in text:
                saw_output = True
                if first_delta is None:
                    first_delta = int((time.time() - started) * 1000)
                break
        if saw_output:
            return {
                "state": STATE_AVAILABLE,
                "detail": "",
                "latency_ms": first_delta or int((time.time() - started) * 1000),
                "at": stamp,
            }
        return {
            "state": STATE_NO_OUTPUT,
            "detail": "上游没有返回任何内容",
            "latency_ms": int((time.time() - started) * 1000),
            "at": stamp,
        }
    finally:
        try:
            response.close()
        except Exception:  # noqa: BLE001 [EXC-留痕]
            pass
        session.close()


def probe_models(account: Any, models: list[str] | None = None) -> dict[str, Any]:
    """探测一组模型，返回可直接给面板的状态表。

    `models` 为空时探该账号的**全部已知模型**（声明 + 发现）。

    🔴 早先只看 `account.models`（声明），而用户通常不手抄模型名，
    那个列表是空的 —— 于是"点探测却什么都没探"。
    必须用 `discovered`（上游真实提供的）兜住。
    """
    if models:
        targets = list(models)
    else:
        targets = list(dict.fromkeys(
            list(getattr(account, "models", None) or [])
            + list(getattr(account, "discovered", None) or [])
        ))
    results: dict[str, dict[str, Any]] = {}
    for model_id in targets:
        results[model_id] = probe_model(account, model_id)
    available = [m for m, r in results.items() if r["state"] == STATE_AVAILABLE]
    return {
        "channel": getattr(account, "channel", ""),
        "at": int(time.time() * 1000),
        "results": results,
        "available": available,
        "total": len(results),
    }
