"""CodeArts（华为云）对话发送器。

## 协议：OpenAI 兼容 + **华为云 SDK-HMAC-SHA256 签名**

```
POST https://snap-access.cn-north-4.myhuaweicloud.com/api/v2/chat/completions
```

认证不是 Bearer，而是华为云的 AK/SK 签名：

```
Authorization: SDK-HMAC-SHA256 Access=<ak>,SignedHeaders=<sorted headers>,Signature=<hex>
```

签名算法（`signRequestHuawei`，逐步照抄）：

1. `uri = pathname`，**不以 `/` 结尾要补一个**（这一条最容易漏，
   补漏会导致签名对不上而报 401，看起来像"AK 错了"）；
2. `payloadHash = sha256(body)`；
3. 参与签名的头至少要有 `host` / `x-sdk-date` / `x-sdk-content-sha256` /
   `x-security-token`；非 GET 还要加 `content-type`；
4. canonicalRequest = `method\nuri\nquery\n<排序后的 header 行>\n\n<signedHeaders>\n<payloadHash>`；
5. stringToSign = `SDK-HMAC-SHA256\n<dateStamp>\nsha256(canonicalRequest)`；
6. `Signature = hmac_sha256(sk, stringToSign)`（**sk 当 key**）。

`dateStamp` 的格式是 `YYYYMMDDTHHMMSSZ`（ISO8601 去掉 `-` 和 `:`，毫秒截掉）。

## 凭据是三件套

`access_key_id` / `secret_access_key` / `security_token`，缺一不可。
（这是临时凭据，`security_token` 就是 STS token。）

## 请求体的几个必需字段

- `prompt_cache_key`：让服务端启用前缀缓存；缺了缓存命中恒为 0；
- `include: ["reasoning.encrypted_content"]` + `reasoning_summary: "auto"`：
  让服务端返回思考内容与摘要；
- `tool_stream: true`：超大的工具参数分段流式传，避免单条 SSE 过大被掐断；
- `max_tokens` 默认 **65536**：文档类工具调用要数万 token 的生成空间，
  沿用后端默认会被截断成非法 JSON（实测 65536 可用、131072 反而空流）；
- 思考关闭是**顶层** `thinking: {type:"disabled"}`（与 Raccoon 的
  `extra_body.thinking` 是不同方言，别"统一"掉）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import requests

UPSTREAM_TIMEOUT = 300

CHAT_API_BASE = "https://snap-access.cn-north-4.myhuaweicloud.com/api/v2"
SNAP_ENGINE_FILE = "https://snap-access.cn-north-4.myhuaweicloud.com"

#: 默认输出上限。见模块文档：太低会把工具参数截断成非法 JSON。
DEFAULT_MAX_TOKENS = 65536

_UPSTREAM_ERROR: type = None  # type: ignore[assignment]


def bind_upstream_error(cls: type) -> None:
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


def _credential(account: Any) -> tuple[str, str, str]:
    """取 AK / SK / STS token 三件套。"""
    meta = getattr(account, "credential_meta", None) or {}
    return (
        str(meta.get("access_key_id") or ""),
        str(meta.get("secret_access_key") or ""),
        str(meta.get("security_token") or ""),
    )


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256_hex(key: bytes, data: bytes) -> str:
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def normalize_uri(path: str) -> str:
    """规范化签名用的 URI：**不以 `/` 结尾要补一个**。

    🔴 这是华为云签名的硬要求。漏了会让签名与服务端算的不一致 → 401，
    而 401 会让人去换 AK，真正原因只是少了一个斜杠。

    抽成独立函数是为了能被单独测到（埋在 `sign_request` 里的话，
    测试只能间接推断，改坏了也不一定红）。
    """
    uri = path or "/"
    if not uri.endswith("/"):
        uri += "/"
    return uri


def sdk_date_stamp(now: datetime | None = None) -> str:
    """`YYYYMMDDTHHMMSSZ`（ISO8601 去掉 `-` 与 `:`，毫秒截掉）。"""
    moment = now or datetime.now(timezone.utc)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def build_canonical_request(method: str, uri: str, query: str,
                            headers: dict[str, str], payload_hash: str) -> tuple[str, str]:
    """构造 canonicalRequest，返回 `(text, signedHeaders)`。

    ⚠️ 头名要**转小写并排序**；值里的首尾空白要去掉（华为云规定）。
    """
    signed_headers = sorted(key.lower() for key in headers)
    header_lines = []
    for name in signed_headers:
        # 大小写不敏感地取值
        value = next(
            (str(entry) for key, entry in headers.items() if key.lower() == name), "")
        header_lines.append(f"{name}:{value.strip()}")
    canonical = "\n".join([
        method.upper(),
        uri,
        query,
        "\n".join(header_lines),
        "",
        ";".join(signed_headers),
        payload_hash,
    ])
    return canonical, ";".join(signed_headers)


def sign_request(ak: str, sk: str, security_token: str, method: str,
                 url: str, body: bytes,
                 extra_headers: dict[str, str] | None = None,
                 now: datetime | None = None) -> dict[str, str]:
    """生成全套签名头。

    返回的头**包含**参与签名的那些（`host` / `x-sdk-date` / ...），
    调用方直接用即可。
    """
    parts = urlsplit(url)
    uri = normalize_uri(parts.path or "/")
    query = parts.query

    date_stamp = sdk_date_stamp(now)
    payload_hash = _sha256_hex(body)

    headers: dict[str, str] = {
        "host": parts.netloc,
        "x-sdk-date": date_stamp,
        "x-sdk-content-sha256": payload_hash,
        "x-security-token": security_token,
    }
    if extra_headers:
        headers.update(extra_headers)
    if method.upper() != "GET":
        headers.setdefault("content-type", "application/json")

    canonical, signed = build_canonical_request(method, uri, query, headers, payload_hash)
    canonical_hash = _sha256_hex(canonical.encode("utf-8"))
    string_to_sign = f"SDK-HMAC-SHA256\n{date_stamp}\n{canonical_hash}"
    signature = _hmac_sha256_hex(sk.encode("utf-8"), string_to_sign.encode("utf-8"))
    headers["Authorization"] = (
        f"SDK-HMAC-SHA256 Access={ak},"
        f"SignedHeaders={signed},Signature={signature}"
    )
    return headers


def build_body(payload: dict[str, Any]) -> dict[str, Any]:
    """构造请求体（OpenAI 形状 + CodeArts 的必需字段）。"""
    messages: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "user")
        content = message.get("content")
        if isinstance(content, list):
            content = "\n".join(
                str(block.get("text", "")) for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        messages.append({"role": role, "content": content if content is not None else ""})

    body: dict[str, Any] = {
        "model": str(payload.get("model") or ""),
        "messages": messages,
        "stream": True,
        # 让服务端启用前缀缓存并在 usage 里回 cached_tokens；
        # 缺这个字段缓存命中恒为 0。
        "prompt_cache_key": str(payload.get("session_id") or "pool-lite"),
        "include": ["reasoning.encrypted_content"],
        "reasoning_summary": "auto",
        # 超大工具参数分段流式传，避免单条 SSE 过大被掐断。
        "tool_stream": True,
        # 文档类工具调用需要数万 token；沿用后端默认会被截断成非法 JSON。
        "max_tokens": (payload["max_tokens"]
                       if isinstance(payload.get("max_tokens"), int)
                       and payload["max_tokens"] > 0
                       else DEFAULT_MAX_TOKENS),
    }
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    stop = payload.get("stop")
    if isinstance(stop, list) and stop:
        body["stop"] = [str(item) for item in stop]

    tools = payload.get("tools")
    if isinstance(tools, list) and tools:
        converted = [
            {
                "type": "function",
                "function": {
                    "name": str(tool.get("name") or ""),
                    "description": str(tool.get("description") or ""),
                    "parameters": tool.get("parameters") or {"type": "object"},
                },
            }
            for tool in tools if isinstance(tool, dict) and tool.get("name")
        ]
        if converted:
            body["tools"] = converted

    # 🔴 思考关闭是**顶层** `thinking`（与 Raccoon 的 `extra_body.thinking`
    # 是不同网关的方言，混用会静默无效）。「开启」是服务端默认，不发该字段。
    effort = payload.get("reasoning_effort")
    if effort is not None and str(effort).strip().lower() in ("off", "none", "disabled"):
        body["thinking"] = {"type": "disabled"}
    return body


def send_codearts(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    stream: bool,
    account: Any = None,
) -> Any:
    """发一次 CodeArts 对话。返回未读取的 Response。"""
    if account is None:
        raise _err(None, "codearts: 缺少账号上下文")

    ak, sk, security_token = _credential(account)
    if not ak or not sk or not security_token:
        raise _err(
            None,
            "CodeArts：凭据不全（需要 access_key_id / secret_access_key / "
            "security_token 三件套），请重新登录该账号",
        )

    url = f"{CHAT_API_BASE}/chat/completions"
    body = json.dumps(build_body(payload), ensure_ascii=False).encode("utf-8")
    headers = sign_request(ak, sk, security_token, "POST", url, body)
    headers["Accept"] = "text/event-stream"

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(url, headers=headers, data=body,
                                timeout=UPSTREAM_TIMEOUT, stream=True)
    except requests.RequestException as exc:
        session.close()
        raise _err(None, f"CodeArts 连接失败：{exc}") from exc

    if response.status_code >= 400:
        detail = ""
        try:
            detail = response.text[:300]
        except Exception:  # noqa: BLE001 [EXC-留痕]
            detail = ""
        status = response.status_code
        response.close()
        session.close()
        raise _err(status, explain_error(status, detail)) from None

    response._pool_lite_session = session  # type: ignore[attr-defined]
    return response


def explain_error(status: int, raw: str) -> str:
    text = (raw or "").strip()
    if status == 401:
        return (f"CodeArts：签名校验失败或凭据过期（HTTP 401）。"
                f"注意这是 AK/SK 签名，不是 Bearer；STS token 会过期，"
                f"过期需重新登录。{text[:200]}")
    if status == 403:
        return f"CodeArts：无权访问该模型或服务未开通（HTTP 403）。{text[:200]}"
    if status == 429:
        return f"CodeArts：上游限流或排队（HTTP 429），稍后重试。{text[:200]}"
    if status >= 500:
        return f"CodeArts：上游服务异常（HTTP {status}）。{text[:200]}"
    return f"CodeArts 上游 HTTP {status}：{text[:300]}"


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """CodeArts 的模型目录来自 snap 网关的 builtin 列表。

    ⚠️ 上游 `/v1/model/builtin` 需要完整 AK/SK 签名；凭据不全时返回空表
    （目录拉不到不该让管理面报错，用户仍可手填模型名）。
    """
    if account is None:
        return []
    ak, sk, security_token = _credential(account)
    if not ak or not sk or not security_token:
        return []

    url = "https://snap-access.cn-north-4.myhuaweicloud.com/v1/model/builtin"
    headers = sign_request(ak, sk, security_token, "GET", url, b"")
    headers["Accept"] = "application/json"

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(url, headers=headers, timeout=30)
        if response.status_code >= 400:
            return []
        payload = response.json()
    except (requests.RequestException, ValueError):
        return []
    finally:
        session.close()

    rows: Any = payload
    if isinstance(payload, dict):
        rows = payload.get("data", payload)
        if isinstance(rows, dict):
            rows = rows.get("models") or rows.get("list") or []
    if not isinstance(rows, list):
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or row.get("model_id")
                       or row.get("model_name") or "").strip()
        if not model_id:
            continue
        # 视觉模型走另一条链路，混进来会让用户选了必然失败。
        if "-VL-" in model_id.upper() or model_id.upper().endswith("-VL"):
            continue
        out.append({
            "id": model_id,
            "name": str(row.get("name") or model_id),
            "context_window": 200_000,
            "supports_image": False,
        })
    return out


__all__ = [
    "CHAT_API_BASE",
    "DEFAULT_MAX_TOKENS",
    "SNAP_ENGINE_FILE",
    "build_body",
    "build_canonical_request",
    "explain_error",
    "fetch_models",
    "sdk_date_stamp",
    "send_codearts",
    "sign_request",
]
