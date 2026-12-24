"""华为云 AK/SK V4 签名 + CodeArts 模型目录（2026-12-01）。

## 为什么需要这个文件

从 DSH 凭据库导入 CodeArts 账号后，**模型目录拉不出来** ——
因为它不走 OpenAI 兼容的 `/models`，而是走华为云的签名接口。

`_fetch_model_entries` 里 codearts 没有分支，落到了兜底逻辑，
于是报「上游没返回模型」，账号导进来了却用不了。

## 算法来源

对照 `dsh-our-free-model` 的 `signRequestHuawei` / `buildCanonicalRequest`：

```
SDK-HMAC-SHA256
dateStamp
sha256(canonicalRequest)          ← stringToSign

canonicalRequest =
  method\n
  uri(末尾补 /)\n
  querystring\n
  header行(k:v，按 k 升序，\n 连接)\n
  \n
  signedHeaders(k; 连接)\n
  sha256(body)

signature = hmac_sha256(sk, stringToSign)
Authorization: SDK-HMAC-SHA256 Access=<ak>,SignedHeaders=<...>,Signature=<...>
```

参与签名的头（固定四项 + 可选）：
`host` / `x-sdk-date` / `x-sdk-content-sha256` / `x-security-token`。

## 🔴 两个模型来源，都要读

| URL | 取什么 |
|---|---|
| `opengw.developer.huaweicloud.com/api/v1/gateway/config` | `result.models[]` |
| `snap-access.cn-north-4.myhuaweicloud.com/v1/model/builtin` | `builtinModels[]` |

第二个要多带三个**不参与签名**的头：`Content-Type` / `Agent-Type: PromptCenter` / `X-Language: zh-cn`。

任一失败只降级、不报错 —— 能拿到一半模型也比"0 个"强。
"""
from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import requests

GATEWAY_CONFIG_URL = "https://opengw.developer.huaweicloud.com/api/v1/gateway/config"
SNAP_BUILTIN_URL = "https://snap-access.cn-north-4.myhuaweicloud.com/v1/model/builtin"
TIMEOUT = 20

#: 视觉模型的 id 标记（对照 dsh 的 `parseModelInfo`）：
#: 带 `-VL-` 或结尾 `-VL` 的在这个通道上不可用，直接剔除。
_VL_MARKERS = ("-VL-",)


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256_hex(key: bytes, data: bytes) -> str:
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def _date_stamp() -> str:
    """`20261202T193000Z` 形态（UTC，去掉毫秒）。"""
    now = datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%SZ")


def build_canonical_request(method: str, uri: str, query: str,
                            headers: dict[str, str], payload_hash: str) -> str:
    """按华为云的规定拼规范请求。"""
    signed = sorted(headers.keys())
    header_lines = "\n".join(f"{key}:{headers.get(key) or ''}" for key in signed)
    return "\n".join([
        method.upper(),
        uri,
        query,
        header_lines,
        "",
        ";".join(signed),
        payload_hash,
    ])


def sign_headers(ak: str, sk: str, security_token: str, method: str, url: str,
                 body: bytes = b"",
                 extra: dict[str, str] | None = None) -> dict[str, str]:
    """返回可直接用于 requests 的头（含 Authorization）。

    ## 🔴 `extra` 是**不参与签名**的头

    对照 dsh 的 `fetchSignedGet`：它先 `signRequestHuawei(...)` 拿到
    **签名头**，然后才把 `extraUnsignedHeaders` 加上去 ——
    那三个头（Content-Type / Agent-Type / X-Language）
    **不在 SignedHeaders 里**，也不参与 canonicalRequest。

    我第一版把它们一起塞进签名计算，结果 snap 接口报
    `APIG.0301 verify ak sk signature fail`。签名错在自己多加的头。
    """
    parsed = urlparse(url)
    uri = parsed.path or "/"
    if not uri.endswith("/"):
        uri += "/"
    query = parsed.query
    payload_hash = _sha256_hex(body)
    stamp = _date_stamp()

    # 只这四项参与签名（与 dsh 完全一致）。
    signed: dict[str, str] = {
        "host": parsed.netloc,
        "x-sdk-date": stamp,
        "x-sdk-content-sha256": payload_hash,
        "x-security-token": security_token,
    }
    if method.upper() != "GET":
        signed["content-type"] = "application/json"

    canonical = build_canonical_request(method, uri, query, signed, payload_hash)
    string_to_sign = "\n".join([
        "SDK-HMAC-SHA256",
        stamp,
        _sha256_hex(canonical.encode("utf-8")),
    ])
    signature = _hmac_sha256_hex(sk.encode("utf-8"), string_to_sign.encode("utf-8"))
    signed_names = ";".join(sorted(signed.keys()))

    # 返回：签名头 + 不参与签名的额外头。
    out: dict[str, str] = {
        "x-sdk-date": stamp,
        "x-sdk-content-sha256": payload_hash,
        "x-security-token": security_token,
        "Authorization": (
            f"SDK-HMAC-SHA256 Access={ak},"
            f"SignedHeaders={signed_names},Signature={signature}"
        ),
    }
    if method.upper() != "GET":
        out["content-type"] = "application/json"
    for key, value in (extra or {}).items():
        out[key] = value
    return out


def _signed_get(url: str, ak: str, sk: str, token: str,
                extra: dict[str, str] | None = None) -> Any:
    """发一次签名 GET，返回解析后的 JSON（失败返回 None）。"""
    try:
        headers = sign_headers(ak, sk, token, "GET", url, b"", extra)
        # `host` 由 requests 自己算，传了反而可能冲突。
        headers.pop("host", None)
        response = requests.get(url, headers=headers, timeout=TIMEOUT)
        if response.status_code >= 400:
            return None
        return response.json()
    except (requests.RequestException, ValueError):
        return None


def _normalize_model_id(raw: str) -> str:
    """去掉 `-1234` 这类 4 位数字后缀（同一模型的不同版本号）。"""
    text = str(raw or "").strip()
    if len(text) > 5:
        suffix = text[-5:]
        if suffix.startswith("-") and suffix[1:].isdigit() and len(suffix[1:]) == 4:
            return text[:-5]
    return text


def _parse_model(item: Any, seen: set[str]) -> dict[str, Any] | None:
    """把一条上游模型转成 `{id, name, label}`。"""
    if not isinstance(item, dict):
        return None
    raw_id = item.get("model_id")
    if not isinstance(raw_id, str) or not raw_id:
        return None
    model_id = _normalize_model_id(raw_id)
    # 视觉模型在这个通道上不可用，剔除（与 dsh 口径一致）。
    if any(marker in model_id for marker in _VL_MARKERS) or model_id.endswith("-VL"):
        return None
    if model_id in seen:
        return None
    seen.add(model_id)
    raw_name = item.get("model_name")
    name = _normalize_model_id(raw_name) if isinstance(raw_name, str) and raw_name else model_id
    return {"id": model_id, "name": name}


def fetch_models(account: Any) -> list[dict[str, Any]]:
    """拉 CodeArts 的模型目录。**永不抛错**，拿不到就返回空表。

    账号的 `credential_meta` 里要有 `access_key_id` / `secret_access_key` /
    `security_token`（从 DSH 凭据库导入时会带过来）。
    """
    meta = getattr(account, "credential_meta", None) or {}
    ak = str(meta.get("access_key_id") or "")
    sk = str(meta.get("secret_access_key") or "")
    token = str(meta.get("security_token") or "")
    if not (ak and sk):
        return []

    models: list[dict[str, Any]] = []
    seen: set[str] = set()

    # 1) 网关配置：`result.models[]`
    payload = _signed_get(GATEWAY_CONFIG_URL, ak, sk, token)
    if isinstance(payload, dict):
        rows = ((payload.get("result") or {}).get("models")) or payload.get("models")
        if isinstance(rows, list):
            for item in rows:
                parsed = _parse_model(item, seen)
                if parsed:
                    models.append(parsed)

    # 2) 内置模型：`builtinModels[]`（要多带三个不参与签名的头）
    payload = _signed_get(SNAP_BUILTIN_URL, ak, sk, token, {
        "Content-Type": "application/json",
        "Agent-Type": "PromptCenter",
        "X-Language": "zh-cn",
    })
    if isinstance(payload, dict):
        rows = payload.get("builtinModels")
        if isinstance(rows, list):
            for item in rows:
                parsed = _parse_model(item, seen)
                if parsed:
                    models.append(parsed)

    return models


def describe(account: Any) -> str:
    """给面板用的一句话说明（不含凭据）。"""
    meta = getattr(account, "credential_meta", None) or {}
    if not meta.get("access_key_id"):
        return "CodeArts 需要 AK/SK（请从 DSH 凭据库导入）"
    return "CodeArts 走华为云签名接口"
