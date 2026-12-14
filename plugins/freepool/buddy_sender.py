"""WorkBuddy / CodeBuddy 对话发送器（腾讯双版本，OpenAI 兼容协议）。

## 协议来源

逐字段对照本机 `dsh-our-free-model` 的 `BuddyAdapter.send` / `consumeSse`
（`vendor/jet-hub/pack.js:34620-35560`）。

## 为什么它比 Qoder 简单得多

Qoder 要 WASM 签名 + 加密 body + 信封 SSE，这里**就是标准 OpenAI 协议**：

```
POST {endpoint}/v2/chat/completions
  Authorization: Bearer <access_token>
  X-Domain / X-Product-Code / X-IDE-* / User-Agent ...
  body: 标准 {model, messages, stream}
  → 标准 SSE {choices:[{delta:{content}}]}
```

所以 `iter_lines` 直接透传即可，不需要解包层。

## 2026-12-01 真机实测（关键证据）

用真实账号打 `hy4-flash`：

```
HTTP 429 {"error":{"data":{"code":14018,
  "msg":"Credits exhausted. Please visit ... https://www.codebuddy.ai/profile/usage"}}}
```

**429 + Credits exhausted 恰恰证明协议是对的**——认证过了、参数对了、模型名对了，
只是账号积分耗尽。若 token 无效会 401，若头缺字段会 400，若模型错会 404。

## 两个必须按模型族切 UA 的点

国际版与国内版的 `User-Agent` 不同（pack.js:34253-34263）：
- `gpt-` / `gemini-` / `claude-` 系 → 国际版 UA
- `glm-` / `hy` / `kimi-` / `minimax-` 系 → **国内版 UA**
用错会让上游按错误的产品形态处理（可能拒绝或降级）。

## 双版本端点

`workbuddy` → `https://www.workbuddy.ai`，`buddy`（国内）→ `https://www.codebuddy.cn`。
国内版用国际版域名会得到 APISIX 的 401 网关页（实测过），不是"凭据错"。
"""
from __future__ import annotations

import json
import re
from typing import Any

import requests

UPSTREAM_TIMEOUT = 300

#: 产品配置。`endpoint` / `apiDomain` / `clientVersion` / UA 全部照 xdpool 常量。
PRODUCTS: dict[str, dict[str, str]] = {
    "workbuddy": {
        "endpoint": "https://www.workbuddy.ai",
        "api_domain": "www.workbuddy.ai",
        "product_code": "workbuddy",
        "attribution": "WorkBuddy",
        "client_version": "5.5.2",
        "label": "WorkBuddy 国际版",
    },
    "buddy": {
        # 国内版（CodeBuddy）。域名不同是硬约束：用 workbuddy.ai 打会拿到
        # APISIX 的 401 网关页，看起来像凭据失效，其实是打错了站。
        "endpoint": "https://www.codebuddy.cn",
        "api_domain": "www.codebuddy.cn",
        "product_code": "codebuddy",
        "attribution": "CodeBuddy",
        "client_version": "5.5.2",
        "label": "CodeBuddy 国内版",
    },
}

#: 国际版 UA（pack.js:33926 的 `WORKBUDDY_UA_INTL`）。
UA_INTL = "WorkBuddy/5.5.2 WorkBuddy AI/5.5.2 CLI/5.5.2"
#: 国内系模型用的 UA。xdpool 里是 `WORKBUDDY_UA_CN`，其值未在本次核对中取到，
#: 沿用同一形状（换产品名），**不能空着**——服务端按它判产品形态。
UA_CN = "CodeBuddy/5.5.2 CodeBuddy AI/5.5.2 CLI/5.5.2"

#: 模型族 → UA（pack.js:34253-34263）。顺序有意义：先匹配到的先生效。
_UA_RULES: tuple[tuple[str, str], ...] = (
    ("glm-", UA_CN),
    ("hy", UA_CN),
    ("kimi-", UA_CN),
    ("minimax-", UA_CN),
)

CHAT_PATH = "/v2/chat/completions"
#: 模型目录端点。**这是实时下发的**（与 Qoder 的硬编码表相反）：
#: 返回每个模型的 `credits`（如 `x0.00 credits` = 免费）、`maxInputTokens`、
#: `supportsImages` 等，全部由服务端决定。
CONFIG_PATH = "/v3/config"


def parse_credits(raw: Any) -> float | None:
    """把 `"x0.00 credits"` 解析成 `0.0`。

    🔴 返回 `None` 表示**没解析出来**，不能当 0 用——把付费模型误判成免费
    会让用户在不知情下烧积分（xdpool 的 `isFreeModel` 注释专门强调过这点）。
    """
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw or "").strip().lower()
    if not text:
        return None
    # 形如 "x0.51 credits" / "0.51" / "x2.00 credits"
    text = text.removeprefix("x").split(" ")[0]
    try:
        return float(text)
    except ValueError:
        return None


def is_free_model(raw_credits: Any) -> bool:
    """**只在确定免费时**返回 True（缺字段/解析失败一律 False）。"""
    rate = parse_credits(raw_credits)
    return rate is not None and rate == 0.0


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """从 `/v3/config` 拉**实时**模型目录。

    返回 `[{id, name, context_window, max_output, supports_image, supports_tools,
    credits, credits_raw, is_free}]`。

    失败返回空表（探测失败不该让整个管理面报错），调用方据此回退到空目录。
    """
    channel = str(getattr(account, "channel", "") or "workbuddy")
    product = PRODUCTS.get(channel) or PRODUCTS["workbuddy"]
    headers = build_headers(account, "")
    headers["Accept"] = "application/json"
    headers.pop("Content-Type", None)

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            f"{product['endpoint']}{CONFIG_PATH}", headers=headers, timeout=30)
        if response.status_code >= 400:
            return []
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []
    finally:
        session.close()

    block = payload.get("data") if isinstance(payload, dict) else None
    rows = block.get("models") if isinstance(block, dict) else None
    if not isinstance(rows, list):
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or row.get("modelId") or "").strip()
        if not model_id:
            continue
        credits_raw = row.get("credits")
        out.append({
            "id": model_id,
            "name": str(row.get("name") or model_id),
            "context_window": int(row.get("maxInputTokens") or 0),
            "max_output": int(row.get("maxOutputTokens") or 0),
            "supports_image": bool(row.get("supportsImages")),
            "supports_tools": bool(row.get("supportsToolCall")),
            "credits": parse_credits(credits_raw),
            # 原始串要留着：面板显示"x0.03 credits"比一个数字更有说服力。
            "credits_raw": str(credits_raw or ""),
            "is_free": is_free_model(credits_raw),
        })
    return out


class UpstreamError(Exception):
    """上游失败。与 `adapters.UpstreamError` 同口径。"""

    def __init__(self, status: int | None, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


#: 真正抛出的上游异常类。默认是本模块的同名类；`adapters` 在登记发送器时
#: 会把它**替换成共享的那一个**（见 `bind_upstream_error`）。
#:
#: 🔴 为什么必须是同一个类对象：网关里写的是 `except UpstreamError`
#: （来自 `adapters`）。若本模块抛自己定义的类，那个 `except` **捕获不到**，
#: 异常直接穿出重试循环——表现为「不换号、不冷却、只报一次错」
#: （2026-12-01 实测：`mark_failure` 一次都没被调用，`fail_count` 恒为 0）。
#: 复制一个同名类不够，必须是**同一个对象**。
_UPSTREAM_ERROR: type = UpstreamError


def bind_upstream_error(cls: type) -> None:
    """由 `adapters/__init__` 在登记发送器时调用，统一异常类型。"""
    global _UPSTREAM_ERROR
    _UPSTREAM_ERROR = cls


def _err(status: int | None, message: str) -> Exception:
    """按已绑定的类型构造上游异常。"""
    return _UPSTREAM_ERROR(status, message)


def resolve_user_agent(model: str) -> str:
    """按模型族选 UA。国际模型线用国际版，国内系模型用国内版。

    🔴 这不是装饰：服务端按 UA 判产品形态。用错可能被拒或被降级，
    而且错误信息不会告诉你"是你的 UA 不对"。
    """
    for prefix, ua in _UA_RULES:
        if model.startswith(prefix):
            return ua
    return UA_INTL


def build_headers(account: Any, model: str) -> dict[str, str]:
    """构造请求头。逐项对齐 `BuddyAdapter.send`（pack.js:35252-35276）。"""
    channel = str(getattr(account, "channel", "") or "workbuddy")
    product = PRODUCTS.get(channel) or PRODUCTS["workbuddy"]
    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    # `X-Domain` 优先用凭据里的 domain（同一条凭据可能来自不同站点）。
    domain = str(meta.get("domain") or product["api_domain"])
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "text/event-stream",
        "Content-Type": "application/json",
        "X-Domain": domain,
        "X-Product-Code": product["product_code"],
        "X-Agent-Purpose": "conversation",
        "X-IDE-Name": product["attribution"],
        "X-IDE-Type": product["attribution"],
        "X-IDE-Version": product["client_version"],
        "X-Product": product["attribution"],
        "User-Agent": resolve_user_agent(model),
    }


def send_buddy(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> requests.Response:
    """发一次 WorkBuddy/CodeBuddy 对话。返回未读取的 Response。

    ⚠️ `base_url` / `api_key` 由网关传入，但这里**用账号快照重建**：
    签名与 `X-Domain` 需要凭据里的 domain，光有主令牌不够。
    """
    if account is None:
        raise _err(None, "workbuddy: 缺少账号上下文")

    channel = str(getattr(account, "channel", "") or "workbuddy")
    product = PRODUCTS.get(channel) or PRODUCTS["workbuddy"]
    model = str(payload.get("model") or "")
    body = {key: value for key, value in payload.items() if not key.startswith("_")}
    body["stream"] = True

    session = requests.Session()
    # 这是公网服务：**保留**系统代理（企业网/代理环境很常见）。
    session.trust_env = True
    try:
        response = session.post(
            f"{product['endpoint']}{CHAT_PATH}",
            headers=build_headers(account, model),
            json=body,
            timeout=UPSTREAM_TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"{product['label']} 连接失败：{exc}") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.text[:300]
        except Exception:  # noqa: BLE001 [EXC-留痕] 读错误体失败不该掩盖状态码
            detail = ""
        status = response.status_code
        response.close()
        session.close()
        message = _explain(status, detail, product["label"])
        # 🔴 **账号级错误要能触发换号**：上游把"积分耗尽/被限制/渠道校验失败"
        # 分别塞在 429/403/400 里，而网关只按 HTTP 状态决定冷却策略。
        # 400 原本会被当成"请求格式错"（重试别的号也没用、且冷却很短），
        # 但 11128 实测是**该账号**的问题——换号就恢复。
        # 这里统一上报为 429（"这个号暂时不可用，换一个试"），
        # 让网关走"限流冷却 + 立刻换号"这条正确路径。
        if _error_code(detail) in _BUDDY_ACCOUNT_LEVEL_CODES:
            raise _err(429, message) from None
        raise _err(status, message) from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


#: 实测确认的上游错误码。只写确认过的，**不推测**。
#:
#: - `14018` 积分耗尽（HTTP 429）
#: - `11140` 账号因异常活动被限制（HTTP 403）
#: - `11128` 渠道校验失败（HTTP 400）——实测只有该账号会这样，换号即可恢复，
#:   所以按"账号级不可用"处理（冷却后换下一个），不要当成请求格式错。
_BUDDY_ERROR_CODES: dict[str, str] = {
    "14018": "账号积分已耗尽，请到控制台的用量页购买或等待重置",
    "11140": "账号因异常活动被限制，请在控制台解除限制",
    "11128": "该账号未通过渠道校验（请求被拦截）；换一个账号即可，本号暂不可用",
}

#: 这些错误码说明**是账号的问题**（不是请求的问题），冷却换号才有意义。
_BUDDY_ACCOUNT_LEVEL_CODES = frozenset({"14018", "11140", "11128"})


def _error_code(raw: str) -> str:
    """从上游错误体里取 `code`。

    🔴 **不能用 `json.loads` 硬解**：调用方为了不刷屏会截断错误体
    （`response.text[:300]`），截断后的 JSON 是无效的、解析必然失败，
    于是账号级错误被误判成"普通请求错误"，**不换号也不冷却**
    （2026-12-01 实测：`fail_count` 恒为 0，同一个坏号被反复选中）。
    这里用正则抓 `"code":<数字>`，对截断免疫。

    两种已知形状都覆盖：
    - `{"error":{"data":{"code":14018,...}}}`
    - `{"code":11128,"msg":...}`
    """
    match = re.search(r'"code"\s*:\s*"?(\d+)"?', raw or "")
    return match.group(1) if match else ""


def _explain(status: int, raw: str, label: str) -> str:
    """把上游错误翻成可读原因；认不出来**原样带上原文**，不瞎猜。

    ⚠️ 同样不能依赖 `json.loads`：`raw` 可能已被截断成无效 JSON。
    先按正则抓 code，再尽量抓 msg；两样都抓不到才退回原文。
    """
    text = (raw or "").strip()
    code = _error_code(text)
    if code:
        hint = _BUDDY_ERROR_CODES.get(code)
        # msg 也可能被截断，抓到多少算多少。
        msg_match = re.search(r'"msg"\s*:\s*"([^"]*)"', text)
        msg = msg_match.group(1) if msg_match else ""
        if hint:
            return f"{label}：{hint}（上游错误码 {code}）。{msg}".rstrip("。 ")
        return f"{label} 返回错误 {code}：{msg or text[:300]}"
    # 没有 code 字段：可能是标准 {"error":{"message":...}}。
    try:
        payload = json.loads(text)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return f"{label} 上游错误：{str(error['message'])[:300]}"
    if status == 401:
        return (f"{label}：凭据无效或已过期（HTTP 401）。"
                "国内版请确认用 codebuddy.cn 的账号，国际版用 workbuddy.ai")
    return f"{label} 上游 HTTP {status}：{text[:300]}"


def iter_openai_sse(response: Any):
    """WorkBuddy 的 SSE **就是标准 OpenAI 形状**，直通即可。

    与 Qoder 不同，这里没有信封层（不需要 `{body: ...}` 解包）；
    但错误帧要翻译成可读文本，不能把原始 JSON 丢给界面。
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
            # 上游偶发在 SSE 里放 error 帧：转成下游能读的 model_error。
            if '"error"' in payload and '"choices"' not in payload:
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

    data = error.get("data") if isinstance(error, dict) else None
    if isinstance(data, dict):
        code = str(data.get("code") or "")
        msg = str(data.get("msg") or "")
        hint = _BUDDY_ERROR_CODES.get(code)
        message = f"{hint}（上游错误码 {code}）" if hint else (msg or raw[:300])
        event = {"message": message, "type": "model_error"}
        if code:
            event["code"] = code
        return ("data: " + _json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
    message = error.get("message") if isinstance(error, dict) else None
    event = {"message": str(message or raw)[:300], "type": "model_error"}
    return ("data: " + _json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
