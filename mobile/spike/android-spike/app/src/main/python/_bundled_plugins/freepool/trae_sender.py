"""TRAE（字节）对话发送器。

## 协议（与 OpenAI 兼容**不同**，不能直通）

```
POST https://trae-api-cn.mchost.guru/api/agent/v3/llm_utils_chat
Authorization: Cloud-IDE-JWT <token>     ← 不是 Bearer！
X-Cloudide-Token / X-Ide-Token: <token>  ← 另外两处也要带
X-Uid / X-App-Id / X-Ide-Version / X-Machine-Id / X-Device-Id ...
```

响应是**自定义事件流**，不是 `data: {...}` 的 OpenAI SSE：

```
event: output
data: {"response":"文字","reasoning_content":"思考"}

event: done
data: {"finish_reason":"stop"}
```

所以必须自己解事件帧再转成 OpenAI 形状（见 `iter_openai_sse`）。

## 来源

逐字段对照 `dsh-our-free-model`：
- `traeSOLOHeaders`（pack.js:39660 附近）
- `TRAE` 产品常量（appId / ideVersion / userAgent）
- `transformToSOLOBody`（pack.js:39516）—— body 要转成 SOLO 形状
- `parseTraeSSELine`（pack.js:39631）
"""
from __future__ import annotations

import json
from typing import Any

import requests

UPSTREAM_TIMEOUT = 300

AGENT_HOST = "https://trae-api-cn.mchost.guru"
CHAT_PATH = "/api/agent/v3/llm_utils_chat"
MODELS_PATH = "/api/ide/v1/batch_get_detail_param"

#: 模型目录请求体（照 pack.js 的 `batch_get_detail_param` 调用）。
#: `functions` 列要全给——少一个会导致返回的组不全。
MODELS_BODY: dict[str, Any] = {
    "function_configs": [],
    "is_ide": True,
    "functions": [
        "chat", "inline_chat", "git_ai", "custom_agent_generation", "utils",
        "code_reviewer", "code_review_summary", "solo_agent", "solo_agent_remote",
        "solo_work_remote", "solo_agent_lite", "solo_work_lite", "solo_design_lite",
        "solo_design_remote", "multimodal", "system_diagnosis",
    ],
    "agent_type": "",
    "current_config_info": {"config_name": "", "is_custom_model": False},
    "mode_type": 0,
    "access_type": 0,
    "ab_force_vids": "",
    "ab_autotest_advanced_mode": 0,
    "show_custom_model": True,
}

#: 产品常量（pack.js 的 `TRAE`）。
APP_ID = "6eefa01c-1036-4c7e-9ca5-d891f63bfcd8"
IDE_VERSION = "0.1.52"
IDE_VERSION_CODE = "20260811"
DEVICE_BRAND = "Apple"
OS_VERSION = "macOS 15.7.4"
USER_AGENT = "Trae/0.1.52"

#: 请求体的 `function` 字段。这是 TRAE 的功能档位，缺了会被拒。
FUNCTION = "solo_work_lite"
DEFAULT_MODEL = "glm-5.2"
MAX_PROMPT_TOKENS = 936_000
MAX_OUTPUT_TOKENS = 64_000

_UPSTREAM_ERROR: type = None  # type: ignore[assignment]


def bind_upstream_error(cls: type) -> None:
    """由 `adapters` 在登记时注入共享的 UpstreamError（同 buddy/cline 的理由）。"""
    global _UPSTREAM_ERROR
    _UPSTREAM_ERROR = cls


def _err(status: int | None, message: str) -> Exception:
    cls = _UPSTREAM_ERROR
    if cls is None:
        exc = RuntimeError(message)
        exc.status = status  # type: ignore[attr-defined]
        exc.message = message  # type: ignore[attr-defined]
        return exc
    return cls(status, message)


def is_model_rate_limit(code: object) -> bool:
    return str(code) == "4011"


def build_headers(account: Any) -> dict[str, str]:
    """构造请求头（`traeSOLOHeaders`）。

    🔴 **认证头不是 Bearer**：TRAE 用 `Cloud-IDE-JWT <token>`，
    而且同一个 token 还要出现在 `X-Cloudide-Token` 与 `X-Ide-Token` 里。
    用 Bearer 会直接 401，且错误信息不会提示"是认证方案不对"。
    """
    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    uid = str(meta.get("uid") or "")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": USER_AGENT,
        "Authorization": f"Cloud-IDE-JWT {token}",
        "X-Cloudide-Token": token,
        "X-Ide-Token": token,
        "X-Uid": uid,
        "X-App-Id": APP_ID,
        "X-App-Version": "default",
        "X-Ide-Version": IDE_VERSION,
        "X-Ide-Version-Code": IDE_VERSION_CODE,
        "X-App-Version-Code": IDE_VERSION_CODE,
        "X-Ide-Version-Type": "stable",
        "X-Device-Type": "macos",
        "X-OS-Version": OS_VERSION,
        "X-Device-Brand": DEVICE_BRAND,
        "Request-Traffic-Type": "prod",
    }
    # 设备指纹：缺了它上游会把请求当成"非官方客户端"。
    machine_id = str(meta.get("machine_id") or "")
    if machine_id:
        headers["X-Machine-Id"] = machine_id
    device_id = chat_device_id(meta)
    if device_id:
        headers["X-Device-Id"] = device_id
    return headers


def _solo_message(message: dict[str, Any]) -> dict[str, Any]:
    """把一条消息转成 SOLO 形状（`transformSOLOMessage`）。

    关键差异：`content` 必须是**块数组** `[{type:"text",text:...}]`，
    送纯字符串会被上游拒。
    """
    out = dict(message)
    content = out.get("content")
    if isinstance(content, str):
        out["content"] = [{"type": "text", "text": content}]
    # 工具调用：`function` → `function_call`（TRAE 用旧名字）。
    calls = out.get("tool_calls")
    if isinstance(calls, list):
        converted = []
        for call in calls:
            if not isinstance(call, dict):
                continue
            item = dict(call)
            if isinstance(item.get("function"), dict):
                item["function_call"] = item.pop("function")
            fn = item.get("function_call")
            if isinstance(fn, dict) and str(fn.get("name") or "").strip():
                converted.append(item)
        if converted:
            out["tool_calls"] = converted
        else:
            out.pop("tool_calls", None)
    return out


def build_body(payload: dict[str, Any], model_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """构造 SOLO 请求体（`transformToSOLOBody`）。"""
    body = {
        key: value for key, value in payload.items() if not key.startswith("_")
    }
    body["stream"] = True
    messages = body.get("messages")
    if isinstance(messages, list):
        body["messages"] = [_solo_message(m) for m in messages if isinstance(m, dict)]
    model = str(body.get("model") or "")
    # 模型名可能带 `__` 后缀（档位），配置名只取前半段。
    base = model.split("__")[0] if "__" in model else model
    config_name = base or DEFAULT_MODEL
    body["config_name"] = config_name
    body["model"] = config_name
    capabilities = (model_meta or {}).get(config_name) or {}
    function = capabilities.get("trae_function")
    body["function"] = function if isinstance(function, str) and function in CHAT_GROUPS else FUNCTION
    effort = body.pop("reasoning_effort", None)
    options = capabilities.get("reasoning_effort_options")
    if isinstance(effort, str) and isinstance(options, list) and effort in options:
        body["reasoning_effort"] = effort
    return body


def send_trae(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 TRAE 对话。返回未读取的 Response（自定义事件流）。"""
    if account is None:
        raise _err(None, "trae: 缺少账号上下文（要 machine_id / device_id 构造指纹头）")

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{AGENT_HOST}{CHAT_PATH}",
            headers=build_headers(account),
            json=build_body(payload, getattr(account, "model_meta", None)),
            timeout=UPSTREAM_TIMEOUT,
            stream=True,
        )
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"TRAE 连接失败：{exc}") from exc

    if response.status_code >= 400:
        try:
            raw = response.text
        except Exception:  # noqa: BLE001 [EXC-留痕] 读错误体失败不该掩盖状态码
            raw = ""
        status = response.status_code
        response.close()
        session.close()
        try:
            frame = json.loads(raw)
        except ValueError:
            frame = None
        if isinstance(frame, dict):
            item = frame.get("error", frame)
            if isinstance(item, dict) and is_model_rate_limit(item.get("code")):
                raise _err(429, "TRAE 上游错误（码 4011）：当前模型暂时限流") from None
        raise _err(status, explain_error(status, raw[:300])) from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


def explain_error(status: int, raw: str) -> str:
    """把上游错误翻成可读原因；认不出来原样带上原文。"""
    text = (raw or "").strip()
    if status == 401:
        return f"TRAE：凭据无效或已过期（HTTP 401），请重新登录。{text[:200]}"
    if status == 403:
        return f"TRAE：访问被拒绝（HTTP 403），可能是地区限制或账号受限。{text[:200]}"
    if status == 429:
        return f"TRAE：上游限流（HTTP 429），稍后重试。{text[:200]}"
    if status >= 500:
        return f"TRAE：上游服务异常（HTTP {status}）。{text[:200]}"
    return f"TRAE 上游 HTTP {status}：{text[:300]}"


#: 这些功能组里的模型**能**走 `llm_utils_chat`（逐组实测过，见 `fetch_models`）。
#:
#: ⚠️ 只列实测确认能调通的组。`multimodal` / `system_diagnosis` 抽到的
#: 全部 `event:error`，`inline_chat`（补全）/ `git_ai`（提交信息）/
#: `utils` / `code_reviewer` 不是对话用途，都不在表里。
CHAT_GROUPS: frozenset[str] = frozenset({
    "chat",
    "solo_agent",
    "solo_agent_remote",
    "solo_work_remote",
    "solo_agent_lite",
    "solo_work_lite",
    "solo_design_lite",
    "solo_design_remote",
})

#: 这些模型 id 是给内部子代理/工具用的，不是给人选的对话模型。
#: 实测它们回 `event:error`（4001 param is invalid）。
NON_CONVERSATIONAL_MODELS: frozenset[str] = frozenset({
    "computer_use_subagent",
    "computer_use_grounding",
    "multimodal_image_kimi-k2.5",
    "fast_apply",
})


def fetch_model_catalog(account: Any) -> list[dict[str, Any]]:
    """从 `POST /api/ide/v1/batch_get_detail_param` 拉**实时**模型目录。

    这是 TRAE 的模型目录接口（不是 OpenAI 的 GET `/models`）：
    返回 16 个功能组，每组一份模型清单，**含 `credits`/上下文/是否启用**。

    ## 🔴 不能只取 `chat` 组（2026-12-01 用户报障）

    早先只保留 `function == "chat"` 的组，理由是"只有 chat 组能走
    `llm_utils_chat`"。**这个判断是错的。**

    实测（`_probe_groups.py`，逐组抽样真调一次）：

    | 组 | 抽样结果 |
    |---|---|
    | `chat` | 能调通 |
    | `solo_agent` / `solo_agent_remote` / `solo_work_remote` | **多数能调通** |
    | `solo_agent_lite` / `solo_work_lite` / `solo_design_*` | **多数能调通** |
    | `multimodal` / `system_diagnosis` | 全部 `event:error` |
    | `inline_chat` / `git_ai` / `utils` / `code_reviewer` | 不是对话用途 |

    用户要的 `DeepSeek-V4.1-Flash`（id `deepseek-v4.1-flash`）
    **只在 `solo_*` 组里出现**，实测 `HTTP 200` 且返回 `event:metadata` ——
    被那条过滤规则整个砍掉了。**说的和做的不一致：注释在描述意图，
    代码却把 384/413 个候选扔了。**

    所以改成"**并入**能对话的组"，排除表用**实测**得出的：

    成功的空目录与请求失败分开，调用方可明确替换或保留最近一次目录。
    """
    headers = build_headers(account)
    headers["Accept"] = "application/json"

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{AGENT_HOST}{MODELS_PATH}", headers=headers, json=MODELS_BODY, timeout=60)
        if response.status_code >= 400:
            status = response.status_code
            detail = ("访问令牌被上游拒绝，请刷新凭据"
                      if status == 401 else f"模型目录请求失败（HTTP {status}）")
            raise _err(status, f"TRAE：{detail}")
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise _err(None, f"TRAE 模型目录读取失败（{type(exc).__name__}）") from exc
    finally:
        session.close()

    groups = payload.get("function_configs", payload.get("FunctionConfigs")) if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        raise _err(None, "TRAE 未返回有效的模型目录")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    found_chat_catalog = not groups
    # Prefer the capabilities for the function used by our outgoing requests.
    ordered_groups = sorted(groups, key=lambda group: not (
        isinstance(group, dict) and group.get("function", group.get("Function")) == FUNCTION
    ))
    for group in ordered_groups:
        if not isinstance(group, dict):
            continue
        name = str(group.get("function") or group.get("Function") or "")
        # 🔴 并入所有实测能对话的组（不是只 `chat`）。见 CHAT_GROUPS 注释。
        if name not in CHAT_GROUPS:
            continue
        items = group.get("config_info_list", group.get("ConfigInfoList"))
        if not isinstance(items, list):
            raise _err(None, "TRAE 对话目录格式无效")
        found_chat_catalog = True
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("config_name") or item.get("ConfigName") or "").strip()
            if not model_id or model_id in seen:
                continue
            if item.get("is_enabled") is False or item.get("isEnabled") is False:
                continue
            if item.get("is_locked") is True or item.get("isLocked") is True:
                continue
            if item.get("is_invisible_to_user") is True or item.get("config_switch") is False:
                continue
            # 内部工具模型，不是给人选的对话模型。
            if model_id in NON_CONVERSATIONAL_MODELS:
                continue
            # 🔴 跳过 `custom_model_*`：它们是**用户自建模型槽**的内部名，
            # 上游没给 `display_name`，选它等于选一个没有语义的占位符。
            # 真实模型在同组里另有正式条目（如 `custom_model_deepseek_v4`
            # 对应的 `DeepSeek-V4-Pro`），保留前者只是噪声。
            if model_id.startswith("custom_model_"):
                continue
            seen.add(model_id)
            # 🔴 上游把显示名放在 **`display_config.display_name`**（嵌套两层），
            # 不是顶层 `display_name`。早先读顶层 → 永远取不到 →
            # 退回 `config_name`（`doubao-for-auto` 这种），
            # 用户看到的就是「和厂家应用里的名字差距很大」（2026-12-01 报障）。
            display = item.get("display_config") or item.get("DisplayConfig")
            display_name = ""
            if isinstance(display, dict):
                display_name = str(display.get("display_name") or display.get("DisplayName") or "").strip()
            if not display_name:
                # 兼容扁平形态（有的版本直接给顶层字段）。
                display_name = str(item.get("display_name") or item.get("DisplayName") or item.get("name") or "").strip()
            context = (item.get("context_window_tokens") or item.get("max_input_tokens")
                       or item.get("MaxInputTokens"))
            entry: dict[str, Any] = {
                "id": model_id,
                "name": display_name or model_id,
                "context_window": int(context) if str(context).isdigit() else 0,
                "trae_function": name,
            }
            effort = item.get("reasoning_effort_config")
            if isinstance(effort, dict) and isinstance(effort.get("options"), list):
                entry["reasoning_effort_options"] = [level for level in effort["options"]
                                                     if isinstance(level, str) and level.strip()]
            out.append(entry)
    if not found_chat_catalog:
        raise _err(None, "TRAE 响应没有对话目录")
    return out


def fetch_models(account: Any) -> list[dict[str, Any]]:
    try:
        return fetch_model_catalog(account)
    except (_UPSTREAM_ERROR or RuntimeError):
        return []


def iter_openai_sse(response: Any):
    """把 TRAE 的**自定义事件流**转成 OpenAI 形状的 SSE。

    TRAE 的帧是 `event: <名字>` + `data: <json>`，中间空行分隔；
    而客户端要的是 `data: {"choices":[{"delta":{...}}]}`。

    🔴 早先误以为可以直接透传——那是错的：直接把 `event:/data:` 原样发给
    OpenAI 客户端，它会一个字都解析不出来（表现为"有响应但不出字"）。
    """
    done_sent = False
    event_name = ""
    model_seen = ""
    try:
        for raw_line in response.iter_lines(decode_unicode=False):
            if raw_line is None:
                continue
            line = raw_line.decode("utf-8", "replace")
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("event:"):
                event_name = stripped[6:].strip()
                continue
            if not stripped.startswith("data:"):
                continue
            payload = stripped[5:].strip()
            if not payload:
                continue
            try:
                frame = json.loads(payload)
            except ValueError:
                continue

            if not isinstance(frame, dict):
                continue
            if event_name in ("output", "message"):
                delta: dict[str, Any] = {}
                text = frame.get("response")
                if isinstance(text, str) and text:
                    delta["content"] = text
                reasoning = frame.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning:
                    delta["reasoning_content"] = reasoning
                if frame.get("tool_calls"):
                    delta["tool_calls"] = frame["tool_calls"]
                model_seen = str(frame.get("model") or model_seen)
                if delta:
                    yield _chunk(delta, model_seen)
            elif event_name == "error":
                message = str(frame.get("message") or payload)[:300]
                code = frame.get("code")
                event: dict[str, Any] = {"message": f"TRAE 上游错误：{message}",
                                         "type": "model_error"}
                if code is not None:
                    event["code"] = code
                yield ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
            elif event_name == "done":
                reason = frame.get("finish_reason")
                yield _chunk({}, model_seen, finish_reason=str(reason or "stop"))
                done_sent = True
                break
            # `token_usage` 等其它事件：忽略（下游不需要，透传反而会干扰）。
    except requests.RequestException as exc:
        event = {"type": "model_error", "message": f"TRAE 响应中断（{type(exc).__name__}）"}
        yield ("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8")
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


def _chunk(delta: dict[str, Any], model: str,
           finish_reason: str | None = None) -> bytes:
    """拼一个 OpenAI 形状的 chunk。"""
    frame: dict[str, Any] = {
        "object": "chat.completion.chunk",
        "model": model or "",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return ("data: " + json.dumps(frame, ensure_ascii=False) + "\n\n").encode("utf-8")


# ══ 每日签到领积分（2026-12-01 用户纠正后补） ═══════════════════════════════
#
# 🔴 **之前判断错了**：我用 `trae-api-cn.mchost.guru` 打签到端点得到 404，
# 就断言"TRAE 不支持领取"。用户纠正：xdpool 能领，只是他今天已经领过了。
#
# 真正的原因有三层，每一层都会让请求失败：
#
# 1. **域名不同**：签到在 `api.trae.cn`，不是对话用的 `mchost.guru`；
# 2. **请求头不同**：签到要一套 `X-Device-Id` / `X-Market-User-Id` /
#    `Vscode-Sessionid`，且**这三个值都从 uid 派生**（见 `_seeded_stream`）；
# 3. **404 是"资源不存在"而不是"没权限"** —— 少那个头时服务端根本
#    认不出这是签到请求，所以回 404 而不是 401。
#
# 教训：**一次 404 不足以判定"渠道不支持"**。要区分「端点/头不对」和
# 「功能不存在」——前者是 bug，后者才是能力缺失。

CHECKIN_HOST = "https://api.trae.cn"
CHECKIN_STATUS_PATH = "/trae/api/v2/ug/checkin_credits/status"
CHECKIN_CLAIM_PATH = "/trae/api/v2/ug/checkin_credits/claim"
#: 真实积分余额（2026-12-01）：签到额度 ≠ 账上余额，这是后者。
#: 响应 `user_entitlement_pack_list[]`，见 `fetch_credit_balance`。
ENTRY_USAGE_PATH = "/trae/api/v2/pay/ide_user_ent_usage"

#: 签到请求的 UA 与对话不同（对话走 SOLO 网关，签到走市场网关）。
CHECKIN_USER_AGENT = "VSCode 1.107.1 (TRAE SOLO CN)"


def _seeded_stream(seed: str, salt: str, nbytes: int) -> list[int]:
    """`sha256(f"{salt}:{seed}" + counter_be32)` 反复取字节直到够数。

    照抄 xdpool 的 `seededStream`。**确定性**：
    同一个 uid 永远得到同一套设备身份，这样服务端不会把它当成新设备。
    （随机生成也能连上，但每次换身份会被风控盯上。）
    """
    import hashlib

    prefix = f"{salt}:{seed}".encode("utf-8")
    out: list[int] = []
    counter = 0
    while len(out) < nbytes:
        counter_bytes = counter.to_bytes(4, "big")
        digest = hashlib.sha256(prefix + counter_bytes).digest()
        for byte in digest:
            out.append(byte)
            if len(out) >= nbytes:
                break
        counter += 1
    return out[:nbytes]


def derive_device_id(uid: str) -> str:
    """15 位数字设备 id（`seededDigits(15, uid, "devid")`）。"""
    return "".join(str(byte % 10) for byte in _seeded_stream(uid, "devid", 15))


def chat_device_id(meta: dict[str, Any]) -> str:
    """对话请求头用的 15 位数字 `device_id`（2026-12-16）。

    首选凭据里存的（xdpool 导入的 15 位数字）；缺失时按 `uid` 稳定派生一个
    （与签到设备号同算法，首位保证非 0）。实测缺 `X-Device-Id` 时上游会回
    `event:error code 4011`（伪装成限流），补上 15 位数字后正常出字。
    """
    stored = str(meta.get("device_id") or "").strip()
    if stored:
        return stored
    uid = str(meta.get("uid") or "").strip()
    if not uid:
        return ""
    derived = derive_device_id(uid)
    if derived.startswith("0"):
        derived = "1" + derived[1:]
    return derived


def derive_market_user_id(uid: str) -> str:
    """由 uid 派生的 UUIDv4 形状市场用户 id。

    置版本位（`bs[6] = bs[6] & 15 | 64`）与变体位
    （`bs[8] = bs[8] & 63 | 128`）—— 这两步不能省，
    否则得到的是个"长得像 UUID 但不是 v4"的串。
    """
    bs = _seeded_stream(uid, "market", 16)
    bs[6] = (bs[6] & 15) | 64
    bs[8] = (bs[8] & 63) | 128
    hexed = "".join(f"{byte:02x}" for byte in bs)
    return (f"{hexed[0:8]}-{hexed[8:12]}-{hexed[12:16]}-"
            f"{hexed[16:20]}-{hexed[20:32]}")


def derive_session_id(uid: str) -> str:
    """64 字符的 vscode session id（`seededStream(uid, "sess", 32)`）。"""
    return "".join(f"{byte:02x}" for byte in _seeded_stream(uid, "sess", 32))


def build_checkin_headers(account: Any) -> dict[str, str]:
    """签到专用请求头。

    与对话头**不通用**：这里多出三样由 uid 派生的身份字段，
    少了任何一个服务端都认不出请求（回 404，不是 401）。
    """
    import secrets as _secrets
    import uuid as _uuid

    meta = getattr(account, "credential_meta", None) or {}
    token = str(meta.get("access_token") or getattr(account, "api_key", "") or "")
    uid = str(meta.get("uid") or "")
    trace_id = f"00-{_secrets.token_hex(16)}-01"
    return {
        "Content-Type": "application/json",
        "Accept": "*/*",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "zh-CN",
        "User-Agent": CHECKIN_USER_AGENT,
        # 签到也用 Cloud-IDE-JWT，不是 Bearer。
        "Authorization": f"Cloud-IDE-JWT {token}",
        "X-Market-Client-Id": "VSCode 1.107.1",
        "X-Market-User-Id": derive_market_user_id(uid),
        "X-User-Region": "CN",
        "X-Device-Id": derive_device_id(uid),
        "X-Lgw-Req-Sdk-Type": "3",
        "Package-Type": "stable_cn",
        "X-Lscbd-Aid": "787976",
        "X-Lscbd-Platform": "windows",
        "App-Version": IDE_VERSION,
        "X-Tt-Trace-Id": trace_id,
        "Vscode-Sessionid": derive_session_id(uid),
        "X-Request-Id": str(_uuid.uuid4()),
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "no-cors",
        "Sec-Fetch-Site": "none",
    }


def _checkin_post(account: Any, path: str,
                  payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any] | None, str]:
    """发一次请求到 TRAE 的 `api.trae.cn`，返回 `(http_status, json_body, error)`。

    `payload` 默认 `{}`（签到端点就吃空体）。
    查**真实积分余额**的那个端点要 `{"require_usage": true, "req_source": 2}`。
    """
    meta = getattr(account, "credential_meta", None) or {}
    uid = str(meta.get("uid") or "")
    if not uid:
        return 0, None, "缺少 uid，无法派生设备身份（请重新登录该账号）"

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{CHECKIN_HOST}{path}",
            headers={**build_checkin_headers(account),
                     "Content-Type": "application/json"},
            data=json.dumps(payload if payload is not None else {}),
            timeout=30,
        )
        status = response.status_code
        text = response.text
    except requests.RequestException as exc:
        return 0, None, f"网络错误：{exc}"
    finally:
        session.close()

    if status >= 400:
        snippet = " ".join(text.split())[:100]
        return status, None, f"HTTP {status}: {snippet}"
    try:
        parsed = json.loads(text)
    except ValueError:
        return status, None, f"响应不是 JSON：{text.strip()[:80]}"
    if not isinstance(parsed, dict):
        return status, None, "响应不是对象"
    return status, parsed, ""


def _parse_checkin_body(body: dict[str, Any]) -> dict[str, Any]:
    """把 `/checkin/status` 的响应体解析成统一结构。

    抽成独立函数是为了能**离线测**：真实接口一天只能签一次、
    且会消耗网络，测试不该依赖它。解析逻辑才是易错的地方。

    ## 🔴 积分字段名（2026-12-01 实测纠正）

    上游实际返回：

    ```json
    {"checked_in": true, "code": 0, "credits": 100,
     "extra_credits": 100, "enable": true, ...}
    ```

    而早先代码读的是 `total_credits` —— **这个键不存在**，于是取不到就
    兜底成 0，最终显示「0 积分 · 每日 100 · 今日已签」。
    用户的报障「积分显示均为 0」就是这么来的：数字一直都有，只是读错了键。

    口径：
    - `credits` = 签到可得的基础额度（每日）；
    - `extra_credits` = 额外赠送；
    - 总额 = 两者之和；有 `total_credits` 时直接用它。
    """
    code = body.get("code")
    try:
        code_num = int(str(code).strip())
    except (TypeError, ValueError):
        code_num = 0 if code is None else -1
    if code_num != 0:
        return {"ok": False,
                "detail": f"业务错误 {code}：{body.get('message') or body.get('msg') or ''}"}

    def num(key: str) -> float:
        value = body.get(key)
        return float(value) if isinstance(value, (int, float)) else 0.0

    daily_credit = num("credits")
    extra_credit = num("extra_credits")
    total_credit = num("total_credits")
    if not total_credit:
        # 没有总额字段就自己加。两者都为 0 时结果仍是 0。
        total_credit = daily_credit + extra_credit

    return {
        "ok": True,
        "active": body.get("enable") is True,
        "today_checked_in": body.get("checked_in") is True,
        "streak_days": int(num("streak_days")),
        "daily_credit": daily_credit,
        "total_credit": total_credit,
        # 把"上游到底给了哪些额度字段"交给调用方，方便它在没有积分时
        # 说"查不到"而不是"0 积分"。
        "has_credit_fields": bool(
            body.get("credits") is not None
            or body.get("extra_credits") is not None
            or body.get("total_credits") is not None
        ),
        "detail": "",
    }


def fetch_credit_balance(account: Any) -> dict[str, Any]:
    """查 TRAE 的**真实积分余额**（2026-12-01 用户纠正）。

    ## 为什么要这个函数

    早先 `quota._query_trae` 用签到状态里的 `credits + extra_credits`
    当积分显示 —— 那是**「签到一次能拿多少」**，不是「账上现在有多少」。

    用户给 xdpool 截图，三个号真实积分是 `0` / `177.22` / `2194.73`，
    而我们三个都显示「200 积分」。**数字对不上，因为读的不是同一个东西。**

    ## 正确端点（对照 dsh-our-free-model 的 `fetchTraeCreditBalance`）

    ```
    POST https://api.trae.cn/trae/api/v2/pay/ide_user_ent_usage
    body {"require_usage": true, "req_source": 2}
    ```

    响应 `user_entitlement_pack_list[]`，每个额度包：

    - `entitlement_base_info.quota.credits_limit` —— 该包总量
    - `usage.credits_amount` —— 已用
    - `expire_time` —— 到期（秒级时间戳）
    - `entitlement_base_info.display_desc` —— 包名（"每月登录赠送"/"签到奖励"）

    剩余 = `credits_limit - credits_amount`，所有包相加即总余额。

    ⚠️ 包名用 `display_desc` 而不是 `base.name`：后者实测是 undefined。
    """
    status, body, error = _checkin_post(
        account, ENTRY_USAGE_PATH,
        payload={"require_usage": True, "req_source": 2},
    )
    if body is None:
        return {"ok": False, "detail": error or f"HTTP {status}"}
    packs = body.get("user_entitlement_pack_list")
    if not isinstance(packs, list):
        return {"ok": False, "detail": "响应里没有额度包列表（可能该账号无额度）"}

    packages: list[dict[str, Any]] = []
    total = 0.0
    for item in packs:
        if not isinstance(item, dict):
            continue
        base = item.get("entitlement_base_info")
        if not isinstance(base, dict):
            continue
        quota = base.get("quota")
        if not isinstance(quota, dict):
            continue
        try:
            limit = float(quota.get("credits_limit") or 0)
        except (TypeError, ValueError):
            continue
        if limit <= 0:
            continue
        usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
        try:
            used = float(usage.get("credits_amount") or 0)
        except (TypeError, ValueError):
            used = 0.0
        remaining = limit - used
        total += remaining
        packages.append({
            "name": str(base.get("display_desc") or item.get("display_desc") or "资源包"),
            "total": limit,
            "used": used,
            "remaining": remaining,
            "expire_time": item.get("expire_time") or 0,
        })
    return {"ok": True, "total": round(total, 2), "packages": packages, "detail": ""}


def fetch_checkin_status(account: Any) -> dict[str, Any]:
    """查签到状态。

    返回 `{ok, active, today_checked_in, streak_days, daily_credit,
    total_credit, has_credit_fields, detail}`。
    字段解析见 `_parse_checkin_body`。
    """
    _status, body, error = _checkin_post(account, CHECKIN_STATUS_PATH)
    if body is None:
        return {"ok": False, "detail": error}
    return _parse_checkin_body(body)


def claim_checkin(account: Any) -> dict[str, Any]:
    """领一次签到积分。

    返回 `{ok, kind, message, credit}`；`kind` 同 `quota.claim_quota` 的约定：
    `claimed` / `already` / `inactive` / `failed`。

    🔴 **`already`（今天已领）是成功状态**，不是错误 —— 用户看到"今天已签到"
    就知道明天再来，看到红色报错会以为坏了。
    """
    status, body, error = _checkin_post(account, CHECKIN_CLAIM_PATH)
    if body is None:
        # 404 在签到这里是「请求头不对」的典型表现，要说清而不是报"不支持"。
        hint = ""
        if status == 404:
            hint = "（404 通常意味着设备身份头不匹配，请确认账号 uid 完整）"
        return {"ok": False, "kind": "failed", "message": f"{error}{hint}"}

    raw_code = body.get("code")
    try:
        code = int(str(raw_code).strip())
    except (TypeError, ValueError):
        code = 0 if raw_code is None else -1

    message = str(body.get("message") or body.get("msg") or "")
    credit = body.get("credits") or body.get("credit")
    credit_value = float(credit) if isinstance(credit, (int, float)) else None

    if code == 0:
        return {
            "ok": True, "kind": "claimed",
            "credit": credit_value,
            "message": (f"已领取 {credit_value:g} 积分" if credit_value
                        else "领取成功"),
        }
    # 已经领过 —— 这是正常状态。
    # 🔴 必须整句锚定：失败报文里常带「已签到」子串（如「今日已签到记录写入失败」
    # 「今日已签到次数异常」），子串匹配会把失败翻成已签到、当天不再重试。
    import checkin_rules

    if checkin_rules.is_already_checkin_message(message) or (
            code == 1005 and not checkin_rules.has_checkin_failure_marker(message)):
        return {"ok": True, "kind": "already",
                "message": message or "今天已签到"}
    if "资格" in message or "结束" in message:
        return {"ok": True, "kind": "inactive",
                "message": message or "当前无领取资格"}
    return {"ok": False, "kind": "failed",
            "message": f"{code} {message}".strip()}


#: TRAE 的 OAuth 域（**不是**对话用的 `mchost.guru`，也不是签到的 `api.trae.cn`）。
#: 换来换 token 都在这里，三个域各管一摊事。
OAUTH_HOST = "https://api.trae.com.cn"
EXCHANGE_PATH = "/cloudide/api/v3/trae/oauth/ExchangeToken"
USERINFO_PATH = "/cloudide/api/v3/trae/GetUserInfo"
#: ExchangeToken 的 OAuth client_id（pack.js 的 `TRAE.clientId`）。
CLIENT_ID = "en1oxy7wnw8j9n"


def oauth_headers() -> dict[str, str]:
    """ExchangeToken / GetUserInfo 的头。

    ⚠️ 只有三样，**不带** `Authorization` —— GetUserInfo 用的是
    `X-Cloudide-Token`（见 `fetch_trae_userinfo`）。带错头会回 401，
    看起来像"令牌无效"，实际是协议用错了字段。
    """
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }


def _read_result(body: Any) -> dict[str, Any]:
    """取 `Result` / `result` 段；都没有时按空字典处理。"""
    if not isinstance(body, dict):
        return {}
    for key in ("Result", "result"):
        inner = body.get(key)
        if isinstance(inner, dict):
            return inner
    return {}


def _first_str(source: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = source.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def refresh_trae(account: Any) -> dict[str, Any]:
    """用 refresh_token 换新的 access_token。

    ## 协议（对照 xdpool `TraeAuth.refreshCredential`）

    ```
    POST https://api.trae.com.cn/cloudide/api/v3/trae/oauth/ExchangeToken
    {"ClientID": "en1oxy7wnw8j9n", "RefreshToken": "<旧的>",
     "ClientSecret": "-", "UserID": ""}
    ```

    响应（`Result` 段）：

    ```json
    {"Token": "...", "RefreshToken": "...", "TokenExpireAt": 1797128087726,
     "TokenExpireDuration": 849225841, "RefreshExpireAt": 1811470487726}
    ```

    ## 🔴 三个字段口径

    1. `TokenExpireAt` 是**毫秒**；`TokenExpireDuration` 单位是**秒**但值大得
       离谱（实测 8.5 亿秒 ≈ 27 年），所以**优先用绝对时间戳**，用量只在
       绝对时间缺失时兜底；
    2. `RefreshToken` 会轮换，但**没回传时必须沿用旧的**——覆盖成空串
       等于把账号的续期能力删掉；
    3. 只有 `Token` 为空才算失败；HTTP 200 但 `Result` 空说明请求被软拒。

    ## 真机实测（2026-12-03）

    `HTTP 200` → `Token` 长度 1004、`RefreshToken` 已轮换，
    用 `X-Cloudide-Token` 打 GetUserInfo 回 200 并拿到 uid / 手机号，
    证明新令牌**真的可用**（旧 access_token 在同一时刻已 401 过期）。
    """
    meta = getattr(account, "credential_meta", None) or {}
    refresh_token = str(meta.get("refresh_token") or "").strip()
    if not refresh_token:
        return {"ok": False, "kind": "no-refresh-token",
                "message": "TRAE 凭据里没有 refresh_token，需要重新登录该账号"}

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{OAUTH_HOST}{EXCHANGE_PATH}",
            headers=oauth_headers(),
            json={
                "ClientID": CLIENT_ID,
                "RefreshToken": refresh_token,
                "ClientSecret": "-",
                "UserID": "",
            },
            timeout=30,
        )
        status = response.status_code
        text = response.text or ""
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None
    except requests.RequestException as exc:
        return {"ok": False, "kind": "failed", "message": f"网络错误：{exc}"[:200]}
    finally:
        session.close()

    if status == 401:
        return {"ok": False, "kind": "expired",
                "message": "TRAE 拒绝续期令牌（HTTP 401），请重新登录"}
    if status == 403:
        return {"ok": False, "kind": "failed",
                "message": "TRAE 拒绝续期请求（HTTP 403），令牌有效性未确认"}
    if status >= 400:
        snippet = " ".join(text.split())[:160]
        return {"ok": False, "kind": "failed",
                "message": f"续期失败（HTTP {status}）：{snippet}"}

    result = _read_result(payload)
    access_token = _first_str(result, ("Token", "token", "accessToken"))
    if not access_token:
        snippet = " ".join(text.split())[:160]
        return {"ok": False, "kind": "failed",
                "message": f"续期响应里没有新令牌：{snippet}"}

    new_refresh = _first_str(result, ("RefreshToken", "refreshToken"))
    updates: dict[str, Any] = {
        "access_token": access_token,
        # 没回传就沿用旧的（见上面第 2 条）。
        "refresh_token": new_refresh or refresh_token,
    }
    # 过期时间：绝对时间戳优先，单位毫秒。
    expire_at = result.get("TokenExpireAt")
    if isinstance(expire_at, bool) or not isinstance(expire_at, (int, float, str)):
        expire_at = None
    if expire_at is not None:
        try:
            stamp = float(str(expire_at).strip())
        except (TypeError, ValueError):
            stamp = 0.0
        if stamp > 0:
            # 秒级值（< 1e11）归一成毫秒，与 `credential_health.parse_expiry` 同口径。
            updates["expires_at"] = str(int(stamp * 1000 if stamp < 1e11 else stamp))
    if "expires_at" not in updates:
        duration = result.get("TokenExpireDuration")
        if isinstance(duration, (int, float)) and duration > 0:
            # 这道兜底只在没有绝对时间戳时用；正常响应都带 TokenExpireAt。
            import time as _time
            updates["expires_at"] = str(int((_time.time() + float(duration)) * 1000))
    refresh_expire = result.get("RefreshExpireAt")
    if isinstance(refresh_expire, (int, float)) and not isinstance(refresh_expire, bool):
        stamp = float(refresh_expire)
        updates["refresh_expires_at"] = str(int(stamp * 1000 if stamp < 1e11 else stamp))
    return {"ok": True, "kind": "refreshed", "message": "续期成功", "updates": updates}


def fetch_trae_userinfo(access_token: str) -> dict[str, Any]:
    """用 access_token 取用户信息（续期后验证新令牌真的可用）。

    🔴 头是 **`X-Cloudide-Token`**，不是 `Authorization`：带错会得到 401，
    看起来像"令牌无效"，其实只是协议用错了字段（实测踩到）。
    """
    if not access_token:
        return {"ok": False, "message": "空令牌"}
    headers = {**oauth_headers(), "X-Cloudide-Token": access_token}
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{OAUTH_HOST}{USERINFO_PATH}",
            headers=headers,
            json={"ReqSource": "IDE", "IDEVersion": IDE_VERSION},
            timeout=30,
        )
        status = response.status_code
        text = response.text or ""
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None
    except requests.RequestException as exc:
        return {"ok": False, "message": f"网络错误：{exc}"[:160]}
    finally:
        session.close()

    if status >= 400:
        return {"ok": False, "message": f"HTTP {status}：{' '.join(text.split())[:120]}"}
    result = _read_result(payload)
    uid = _first_str(result, ("UserID", "userId", "uid"))
    if not uid:
        return {"ok": False, "message": "响应里没有 uid"}
    return {
        "ok": True,
        "uid": uid,
        "screen_name": _first_str(result, ("ScreenName", "screenName")),
        # 实测字段名是 **NonPlainTextMobile / NonPlainTextEmail**（脱敏形态）。
        "phone": _first_str(result, ("NonPlainTextMobile", "nonPlainTextMobile")),
        "email": _first_str(result, ("NonPlainTextEmail", "nonPlainTextEmail")),
        "enterprise_id": _first_str(result, ("EnterpriseID", "enterpriseId")),
    }


__all__ = [
    "AGENT_HOST",
    "APP_ID",
    "CHAT_PATH",
    "CHECKIN_CLAIM_PATH",
    "CHECKIN_HOST",
    "CHECKIN_STATUS_PATH",
    "CHECKIN_USER_AGENT",
    "CLIENT_ID",
    "EXCHANGE_PATH",
    "FUNCTION",
    "IDE_VERSION",
    "OAUTH_HOST",
    "USERINFO_PATH",
    "USER_AGENT",
    "build_body",
    "build_checkin_headers",
    "build_headers",
    "claim_checkin",
    "derive_device_id",
    "derive_market_user_id",
    "derive_session_id",
    "explain_error",
    "fetch_checkin_status",
    "fetch_trae_userinfo",
    "iter_openai_sse",
    "oauth_headers",
    "refresh_trae",
    "send_trae",
]
