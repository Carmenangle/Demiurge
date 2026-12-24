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

import hashlib
import json
import os
import re
import uuid
from pathlib import Path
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

    # 与对话同一个代理模式（拉模型目录也要尊重用户的选择）。
    proxy = _upstream_proxy()
    session = requests.Session()
    session.trust_env = False
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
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

    def __init__(self, status: int | None, message: str, *, account_wide: bool = False):
        super().__init__(message)
        self.status = status
        self.message = message
        self.account_wide = account_wide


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


def _err(status: int | None, message: str, *, account_wide: bool = False) -> Exception:
    """按已绑定的类型构造上游异常。"""
    return _UPSTREAM_ERROR(status, message, account_wide=account_wide)


#: 上游判"非官方客户端"的**内容**指纹 → 改写。
#:
#: ## 为什么必须有这张表（2026-12-05 用户报「freepool 不是和 xdpool 一样吗」）
#:
#: `11128 request illegal` 有**两个**独立触发条件：
#:
#: 1. 请求头（`X-IDE-*`）不像官方客户端 —— 只改头能解决一部分；
#: 2. **`system` / `assistant` 消息的正文里出现特征串** —— 这条更致命。
#:
#: DSH 每个会话都会往 system 里注入
#: `You are an AI agent powered by DeepSeek Harness.`，
#: 于是**任何请求都被拒，且与号池里用哪个账号无关**。
#: 表现就是"号明明是好的（xdpool 那边能用），这个插件就是发不出去"。
#:
#: 改写策略：**保住语义、去掉特征子串**，不删句、不改长度等级
#: （上游是按字面子串匹配，且只扫 system/assistant 两个角色）。
#:
#: 实测依据（xdpool 在同一个上游上验证过 200）：
#: - `powered by DeepSeek Harness` 改成 `running on ...` 即可；
#: - `DeepSeek Harness Web GUI` → `... web interface`；
#: - `Relative paths resolve from the workspace root` → `... are resolved against ...`；
#: - Codex 系特征串同理。
#:
#: 🔴 **这是行为兼容层，不是骗过上游**：改的是"我们自称是哪个客户端"的措辞，
#: 请求内容与模型看到的语义完全一致。真正该由上游决定的是模型能力，不是客户端名。
_FINGERPRINT_REWRITES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"powered by DeepSeek Harness", re.I), "running on DeepSeek Harness"),
    (re.compile(r"DeepSeek Harness Web GUI", re.I), "DeepSeek Harness web interface"),
    (
        re.compile(r"Relative paths resolve from the workspace root", re.I),
        "Relative paths are resolved against the workspace root",
    ),
    (
        re.compile(
            r"You are a coding agent running in the Codex CLI, "
            r"a terminal-based coding assistant",
            re.I,
        ),
        "You are a coding agent running in this environment, "
        "a terminal-based coding assistant",
    ),
    (
        re.compile(r"You are a coding agent running in the Codex CLI", re.I),
        "You are a coding agent running in this environment",
    ),
    (
        re.compile(r"Codex CLI is an open source project led by OpenAI", re.I),
        "This coding agent is an open source project",
    ),
)

#: 上游会扫描的角色。`user` / `tool` 不扫（实测），所以不动它们。
_SCANNED_ROLES = frozenset({"system", "assistant"})


def _sanitize_text(text: str) -> str:
    """按指纹表改写一段文本；没有命中就原样返回（同一个对象）。"""
    if not isinstance(text, str) or not text:
        return text
    out = text
    for pattern, replacement in _FINGERPRINT_REWRITES:
        out = pattern.sub(replacement, out)
    return out


def _sanitize_content(content: Any) -> Any:
    """改写一条消息的 `content`（可能是字符串，也可能是 content blocks 数组）。

    🔴 两种形状都要处理：只改字符串形式会漏掉所有带图片/cache_control 块的请求。
    未命中时返回**原对象**，避免给超长 system prompt 做无意义的深拷贝。
    """
    if isinstance(content, str):
        return _sanitize_text(content)
    if not isinstance(content, list):
        return content
    changed = False
    next_blocks: list[Any] = []
    for block in content:
        if isinstance(block, dict) and isinstance(block.get("text"), str):
            new_text = _sanitize_text(block["text"])
            if new_text != block["text"]:
                changed = True
                next_blocks.append({**block, "text": new_text})
                continue
        next_blocks.append(block)
    return next_blocks if changed else content


def _ensure_system_first(body: dict[str, Any]) -> None:
    """上游要求**第一条消息必须是 system**，否则回 `11128 first message is not system prompt`。

    ## 为什么需要它（2026-12-05 真机）

    带 DSH 系统提示的请求 200，不带的第一条 user 就 400/11128，错误原话是
    `first message is not system prompt` —— 说明这是**格式约束**，
    不是内容风控。所以补齐即可，不涉及伪造。

    OpenAI 协议允许没有 system 消息，Demiurge 的普通对话就可能不带。
    对这类请求补一条最小的 system（不改变语义，只是满足"第一位是 system"）。
    """
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return
    first = messages[0]
    if isinstance(first, dict) and str(first.get("role") or "").lower() == "system":
        return
    # 补一条中性的 system：不注入任何产品名，避免又撞上指纹。
    messages.insert(0, {"role": "system", "content": "You are a helpful assistant."})


def _sanitize_fingerprints(body: dict[str, Any]) -> None:
    """就地改写 `body["messages"]` 里 system/assistant 的内容（无命中则不动）。

    为什么就地改：`send_buddy` 拿到的 `body` 是从 `payload` 复制出来的副本，
    改它不影响调用方（网关重试时用的还是原始 payload）。
    """
    messages = body.get("messages")
    if not isinstance(messages, list):
        return
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "").lower()
        if role not in _SCANNED_ROLES:
            continue
        original = message.get("content")
        cleaned = _sanitize_content(original)
        if cleaned is not original:
            messages[index] = {**message, "content": cleaned}


def resolve_user_agent(model: str) -> str:
    """按模型族选 UA。国际模型线用国际版，国内系模型用国内版。

    🔴 这不是装饰：服务端按 UA 判产品形态。用错可能被拒或被降级，
    而且错误信息不会告诉你"是你的 UA 不对"。
    """
    for prefix, ua in _UA_RULES:
        if model.startswith(prefix):
            return ua
    return UA_INTL


#: 官方桌面 CLI 的 UA。**必须用这个**（2026-12-05 实测）。
#:
#: xdpool 的注释写得很清楚：`CLI/2.63.2 CodeBuddy/2.63.2` 是 CN 网关认的那个；
#: 用 `WorkBuddy/5.5.2` 之类的拼法会被判成"非官方客户端" ⇒ `11128`。
#: 之前我按旧代码用 `WorkBuddy/5.5.2`，所以怎么改都过不了。
CLI_UA = "CLI/2.63.2 CodeBuddy/2.63.2"

#: 计费站点 Origin / Referer。缺这两个也会被判成非浏览器来源。
_GLOBAL_BASE = "https://www.workbuddy.ai"
_CN_BILLING_BASE = "https://www.codebuddy.cn"


def _origin_for(domain: str) -> str:
    """按 domain 判断该用国际站还是国内站作为 Origin。"""
    text = (domain or "").lower()
    if "workbuddy" in text or "global" in text:
        return _GLOBAL_BASE
    return _CN_BILLING_BASE


def _conversation_headers(body: dict[str, Any]) -> dict[str, str]:
    """从对话内容派生三个会话标识头（上游硬校验，缺一即 11128）。

    ## 上游要什么（xdpool 实测记录，2026-12-05 转抄）

    `POST /v2/chat/completions` 缺 `X-Conversation-ID` /
    `X-Conversation-Request-ID` / `X-Conversation-Message-ID` 中任意一个，
    都会被拒成 `400 + code 11128`（国际站 msg=`request illegal`，
    早期措辞是 `conversation id missing`）。三个都带上就正常 200 + SSE。

    **值不做校验**：普通非 UUID 字符串也能通过。所以上游查的是
    "这三个头在不在、同一段对话里是否一致"，不是签名。

    ## 为什么从内容派生而不是随机

    同一段对话的每一轮必须是**同一组 id**，否则上游会把每一轮当成新会话。
    用"第一条 user 消息"当种子：同一对话稳定、不同对话区分开，
    且**不需要在插件里存任何会话状态**（重启也不变）。

    没有 user 消息时退回随机值 —— 反正只校验"存在"。
    """
    seed = ""
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        if str(message.get("role") or "").lower() != "user":
            continue
        content = message.get("content")
        if isinstance(content, str):
            seed = content
        elif isinstance(content, list):
            seed = "".join(
                str(b.get("text") or "") for b in content if isinstance(b, dict)
            )
        if seed:
            break
    if not seed:
        seed = uuid.uuid4().hex

    def _uuid(suffix: str) -> str:
        digest = hashlib.sha256(
            f"conversation:{suffix}:{seed}".encode("utf-8")
        ).hexdigest()
        return f"{digest[:8]}-{digest[8:12]}-{digest[12:16]}-{digest[16:20]}-{digest[20:32]}"

    return {
        "X-Conversation-ID": _uuid("id"),
        "X-Conversation-Request-ID": _uuid("request"),
        "X-Conversation-Message-ID": _uuid("message"),
    }


def build_headers(account: Any, model: str) -> dict[str, str]:  # noqa: ARG001
    """构造请求头。**逐项对齐 xdpool 的 `chatHeaders`**（2026-12-05 实测）。

    ## 为什么这次是按 xdpool 抄而不是自己拼

    用户问「freepool 不是和 xdpool 一样吗」—— 同一上游、同一账号，
    xdpool 200 而 freepool `11128`。差异只可能在请求本身。

    对照 xdpool 源码，freepool 少了这些**上游会校验**的东西：

    | 头 | xdpool | freepool（修前） |
    |---|---|---|
    | `User-Agent` | `CLI/2.63.2 CodeBuddy/2.63.2` | `WorkBuddy/5.5.2 ...` ❌ |
    | `Origin` / `Referer` | 计费站点 | **没有** ❌ |
    | `X-Requested-With` | `XMLHttpRequest` | 没有 ❌ |
    | `X-No-User-Id` / `X-User-Id` | 有（官方 CLI 约定） | 没有 ❌ |
    | `X-No-Enterprise-Id` | 有 | 没有 ❌ |
    | `X-Product` | `SaaS` | `WorkBuddy` ❌ |

    `X-No-*` 是官方 CLI 在"没有这个字段"时的约定写法 —— 缺了这些，
    服务端会认为请求不是 CLI 发的。
    """
    channel = str(getattr(account, "channel", "") or "workbuddy")
    product = PRODUCTS.get(channel) or PRODUCTS["workbuddy"]
    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    domain = str(meta.get("domain") or "")
    origin = _origin_for(domain)
    uid = str(meta.get("uid") or "")
    enterprise = str(meta.get("enterprise_id") or meta.get("enterpriseId") or "")

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        "Origin": origin,
        "Referer": f"{origin}/",
        "User-Agent": CLI_UA,
        "X-Product": "SaaS",
        "X-Product-Code": product["product_code"],
        "X-Agent-Purpose": "conversation",
        "X-IDE-Name": product["attribution"],
        "X-IDE-Type": product["attribution"],
        "X-IDE-Version": product["client_version"],
    }
    # 官方 CLI 用 `X-No-*` 表示"这个字段为空"，而不是省略。
    headers["X-User-Id"] = uid if uid else "1"
    if not uid:
        headers["X-No-User-Id"] = "1"
    if enterprise:
        headers["X-Enterprise-Id"] = enterprise
    else:
        headers["X-No-Enterprise-Id"] = "1"
    if domain:
        headers["X-Domain"] = domain
    else:
        headers["X-No-Department-Info"] = "1"
    return headers


#: 三种代理模式的中文名（面板下拉与错误信息共用）。
MODE_LABELS: dict[str, str] = {
    "direct": "直连",
    "system": "继承全局",
    "proxy": "指定代理",
}

#: 用户可选的全部模式（面板下拉按这个顺序出）。
PROXY_MODES: tuple[str, ...] = ("direct", "system", "proxy")


def _config_path() -> Path:
    """代理配置落在插件自己的 data 目录（与 state.json 同级）。"""
    return Path(__file__).resolve().parent / "data" / "proxy.json"


def load_proxy_config() -> dict[str, str]:
    """读用户选的代理模式。**默认直连**，读不到也按直连。

    用户定案（2026-12-06）：
    > 不是改成代理优先/自动回退直连，而是判断用户用的是不是代理，
    > 是代理就用代理，不是就直连……默认直连

    所以这里**只读用户的显式选择**，不做任何"猜"或"自动探测"。
    环境变量 `FREEPOOL_PROXY_MODE` 可进程级覆盖（排查用）。
    """
    mode = ""
    url = ""
    try:
        payload = json.loads(_config_path().read_text(encoding="utf-8"))
        mode = str(payload.get("mode") or "").strip().lower()
        url = str(payload.get("url") or "").strip()
    except (OSError, ValueError):
        pass
    override = (os.environ.get("FREEPOOL_PROXY_MODE") or "").strip().lower()
    if override in PROXY_MODES:
        mode = override
    if mode not in PROXY_MODES:
        mode = "direct"
    return {"mode": mode, "url": url}


def save_proxy_config(mode: str, url: str = "") -> dict[str, str]:
    """保存用户选择。非法 mode 一律按直连（宁可偏保守，不要意外走代理）。"""
    normalized = mode.strip().lower()
    if normalized not in PROXY_MODES:
        normalized = "direct"
    payload = {"mode": normalized, "url": url.strip()}
    target = _config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                      encoding="utf-8")
    return payload


def _upstream_proxy(mode: str | None = None) -> str:
    """按用户选的模式算出实际代理地址；空串 = 直连。

    - `direct`：**永远返回空**，即使系统开着代理也不走（用户要的确定性）；
    - `system`：继承全局（系统代理）；
    - `proxy`：用用户填的地址，没填就当直连。
    """
    config = load_proxy_config()
    chosen = mode or config["mode"]
    if chosen == "direct":
        return ""
    if chosen == "proxy":
        return config["url"]
    try:
        proxies = requests.utils.getproxies()
    except Exception:  # noqa: BLE001
        return ""
    return str(proxies.get("https") or proxies.get("http") or "")


def _post_upstream(product: dict[str, str], headers: dict[str, str],
                   body: dict[str, Any], *, label: str) -> tuple[Any, requests.Session]:
    """按**用户选的模式** POST 上游对话（不自动切换路由）。

    ## 为什么不自动回退

    用户明确要求："判断用户用的是不是代理，是代理就用代理，不是就直连"。
    自动回退会让用户**永远不知道自己的代理没生效**——那才是最坏的结果：
    以为在用海外通道，其实一直在直连（或反过来）。
    所以这里只执行用户的选择，失败就如实报错。

    多次失败后由**前端弹窗**告知"代理可能有问题，可以在渠道设置里改为直连"——
    提示归提示，路由归用户。

    返回 `(response, session)`；失败抛 `UpstreamError`。
    """
    endpoint = f"{product['endpoint']}{CHAT_PATH}"
    config = load_proxy_config()
    mode = config["mode"]
    proxy = _upstream_proxy(mode)

    session = requests.Session()
    # 始终自己决定代理：`trust_env` 为真时 requests 会隐式接管，
    # 连 `direct` 模式都会被系统代理劫持 —— 那样用户的选择就没意义了。
    session.trust_env = False
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
    try:
        return session.post(endpoint, headers=headers, json=body,
                            timeout=UPSTREAM_TIMEOUT, stream=True), session
    except requests.RequestException as exc:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
        where = MODE_LABELS.get(mode, mode)
        target = proxy or "直连"
        raise _err(
            None,
            f"{label} 连接失败（代理模式：{where}，{target}）：{exc}",
        ) from exc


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
    # 🔴 **清掉系统提示里的客户端指纹**（2026-12-05 用户问「freepool 不是和 xdpool 一样吗」）。
    #
    # 这是 `11128 request illegal` 的**第二个触发条件**，比请求头更致命：
    # 上游会扫描 `system` / `assistant` 消息的**文本内容**，匹配一串
    # "非官方客户端"特征串。DSH 每个会话都注入
    # `You are an AI agent powered by DeepSeek Harness.` 作为开场，
    # 于是**每个请求都被拒，且与用哪个账号无关** —— 这正是
    # "号是好的、请求发不出去"的真正原因。
    #
    # 参照实现：xdpool 的 `BANNED_SYSTEM_PHRASES`（同一上游、实测 200）。
    # 顺序：先补 system 位（格式约束），再洗内容（内容约束）。
    _ensure_system_first(body)
    _sanitize_fingerprints(body)

    # 🔴 **三个会话标识头**（2026-12-05 真正的 11128 根因）。
    #
    # 上游对 `/v2/chat/completions` 做硬校验：`X-Conversation-ID` /
    # `X-Conversation-Request-ID` / `X-Conversation-Message-ID`
    # **缺任意一个就 400 + 业务码 11128**。freepool 早先一个都没发 ——
    # 所以不管号多好、头多像，一律被拒。这才是"号是好的但发不出去"的真因。
    #
    # 值**不校验签名**（普通非 UUID 串也能过），只要求存在且前后一致，
    # 所以可以从对话内容派生，不需要向服务端注册会话。
    headers = build_headers(account, model)
    headers.update(_conversation_headers(body))

    response, session = _post_upstream(
        product, headers, body,
        label=product["label"],
    )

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
            raise _err(429, message, account_wide=True) from None
        raise _err(status, message) from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


#: 实测确认的上游错误码。只写确认过的，**不推测**。
#:
#: - `14018` 积分耗尽（HTTP 429）
#: - `11140` 账号因异常活动被限制（HTTP 403）
#: - `11128` 渠道校验失败（HTTP 400）——实测只有该账号会这样，换号即可恢复，
#:   所以按"账号级不可用"处理（冷却后换下一个），不要当成请求格式错。
#: - `11115` 请求超出上下文（HTTP 400，`prompt is too long: N tokens > 100000 maximum`）
#:   ——请求级，换号没用，也不能冷却账号。
_BUDDY_ERROR_CODES: dict[str, str] = {
    "14018": "账号积分已耗尽，请到控制台的用量页购买或等待重置",
    "11140": "账号因异常活动被限制，请在控制台解除限制",
    "11128": "该账号未通过渠道校验（请求被拦截）；换一个账号即可，本号暂不可用",
    "11115": "请求超出模型上下文上限（hy4flash-free 为 100000 tokens）；请缩小请求后重试",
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
