"""Qoder（阿里云）登录适配器：设备授权（PKCE）+ 轮询（v0.12）。

**协议来源**：逐字段对照本机已安装的 `dsh-our-free-model` 插件
（`vendor/jet-hub/pack.js` 的 `qoder.ts` 段：`createQoderPkce` / `createQoderDeviceSession` /
`buildQoderAuthUrl` / `buildQoderPollUrl` / `pollQoderDeviceToken` / `parseQoderTokenPayload`）。
2026-12-01 用户报「Qoder 登录没成功」后逐条复核，修掉四处偏差（见下）。

与 OpenID device code 的差别：Qoder 用自己的 `nonce` 当会话 id，
授权 URL 里带 PKCE **challenge**，轮询时换成 **verifier**：

```
1. pkce = (verifier, challenge=S256(verifier))
   nonce = uuid4,  machine_id = uuid4
2. 授权页 https://qoder.com/device/selectAccounts
     ?challenge=<challenge>&challenge_method=S256
     &nonce=<nonce>&machine_id=<machine_id>&client_id=<clientId>
3. 轮询 https://openapi.qoder.sh/api/v1/deviceToken/poll
     ?nonce=<nonce>&verifier=<verifier>&challenge_method=S256
   → accessToken
```

## 2026-12-01 复核修掉的四处偏差

| # | 我们原来的做法 | xdpool 实际做法 | 后果 |
|---|---|---|---|
| 1 | `token_urlsafe(48)`（≤64 字符、字符集无 `.`/`~`） | `43 + floor(86*random)` 字符，字符集 `A-Za-z0-9-._~` | 长度/字符集不符 RFC 7636 与上游校验 |
| 2 | `qodercn` 的 `open_api_base = openapi.qoder.cn` | `openapi.qoder.com.cn` | **国内版轮询打到不存在的域名**，必然超时 |
| 3 | token 只认 `accessToken` / `access_token` | 认 `token` / `device_token` / `access_token` | 上游若返回 `token`，我们**解析成空**、白等到超时 |
| 4 | 任意 `>=400` 都当作"继续等" | **只有 404** 表示"还没授权"；其它错误立即失败 | 5xx/401 被当成"用户还没点授权"，白等 3 分钟 |

⚠️ **404 是正常状态，不是错误**：未授权时上游就是返回 404，xdpool 也是
`if (response.status === 404) { sleep; continue; }`。所以不要"修"它。
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
import uuid
from typing import Any
from urllib.parse import urlencode

import requests

#: Qoder 国际版。国内版（qodercn）域名不同，见 PRODUCTS。
PRODUCTS: dict[str, dict[str, str]] = {
    "qoder": {
        "auth_base": "https://qoder.com",
        "open_api_base": "https://openapi.qoder.sh",
        "client_id": "e883ade2-e6e3-4d6d-adf7-f92ceff5fdcb",
        "label": "Qoder 国际版",
    },
    "qodercn": {
        # 🔴 国内版的 openApi 是 `openapi.qoder.com.cn`，**不是** `openapi.qoder.cn`
        # （2026-12-01 对照 xdpool 的 QODER_CN 常量修正）。原来那个域名不存在，
        # 轮询会一直失败到超时，用户看到的是"登录没反应"。
        "auth_base": "https://qoder.cn",
        "open_api_base": "https://openapi.qoder.com.cn",
        # 🔴🔴 **client_id 与国际版完全不同**（2026-12-01 对照修正）。
        # 取自 xdpool 的 `QODER_CN.clientId`（CN asar 的 `Vpe.authClientIds.prod`），
        # 源码原话：「国际版两个 id 在 CN asar 里命中 0 次。用错的症状是
        # **「授权页 302 正常、点击授权后报参数无效」**」——这正是用户截图里的现象。
        "client_id": "732aef47-9cf2-46a2-95fe-4cebb5d0d1fa",
        "label": "Qoder 国内版",
    },
}

DEVICE_SELECT_PATH = "/device/selectAccounts"
POLL_PATH = "/api/v1/deviceToken/poll"

#: Qoder 的**模型目录**（静态表）。
#:
#: 为什么内置而不是去拉 `/v1/models`：Qoder 没有公开的 OpenAI 兼容模型列表端点
#: （`openapi.qoder.sh` 只做 deviceToken/userinfo 这类身份接口）；模型清单来自官方
#: 客户端 catalog。xdpool 同样内置 `QODER_FALLBACK_MODELS`，没有远程拉取。
#:
#: 逐条对照 `pack.js` 的 `QODER_FALLBACK_MODELS`（国际版，2026-12-01）。
#: `context_window` 取官方**档位表的最大档**——不是 `max_input_tokens`：
#: 两者常自相矛盾（CN 的 `dmodel`：max_input_tokens 96000，档位表却是 {200K,400K,1M}），
#: 而官方客户端只认后者。
QODER_MODELS: list[dict[str, Any]] = [
    {"id": "auto", "name": "Auto", "context_window": 200_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.5},
    {"id": "ultimate", "name": "Ultimate", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 2.0},
    {"id": "performance", "name": "Performance", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 1.1},
    {"id": "efficient", "name": "Efficient", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.3},
    {"id": "smodel", "name": "Sonus", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 8.0},
    {"id": "cmodel", "name": "Cantus", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 4.0},
    # ⚠️ `price_factor: 0` 是**免费**（实测），不是缺失 —— 0 是合法值，
    # 任何 `or` 兜底把它吃成默认价都是错的。
    {"id": "qmodel_38max", "name": "Qwen3.8-Max", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.2},
    {"id": "qfmodel", "name": "Qwen3.8-Flash", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.0,
     "is_free": True},
    {"id": "qmodel_latest", "name": "Qwen3.8-Latest", "context_window": 200_000,
     "supports_image": True, "supports_thinking": False, "price_factor": 0.1},
    {"id": "qmodel", "name": "Qwen3.8", "context_window": 200_000,
     "supports_image": True, "supports_thinking": False, "price_factor": 0.04},
    {"id": "kmodel_latest", "name": "Kimi-K3", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 1.4},
    {"id": "kmodel", "name": "Kimi-K2.8-Preview", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.8},
    {"id": "gmodel", "name": "GLM-5.3", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.8},
    {"id": "gfmodel", "name": "GLM-5.3-Flash", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.1},
    {"id": "dmodel", "name": "DeepSeek-V4-Pro", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.5},
    {"id": "dfmodel", "name": "DeepSeek-Flash", "context_window": 1_000_000,
     "supports_image": True, "supports_thinking": True, "price_factor": 0.1},
    {"id": "mmodel", "name": "MiniMax-M3", "context_window": 200_000,
     "supports_image": True, "supports_thinking": False, "price_factor": 0.2},
]

#: 倍率的**来源与时效**（面板必须显示这个，否则用户无法判断数据是否可信）。
#:
#: 🔴 Qoder **没有公开的倍率/价格端点**（实测 `/api/v1/models`、
#: `/api/v1/model/list`、`/api/v1/catalog` 全 404）。xdpool 的做法是把这些值
#: 硬编码进插件（注释写"逐条对照 catalog-v6 实测 2026-09-21"），于是：
#: **免费额度什么时候用完、倍率什么时候变，用户都无从得知**——
#: 这正是用户报障的核心（"不具备实时性"）。
#:
#: 我们只能做到两件事，且必须如实标注：
#: 1. 显示"这个倍率是什么时候、从哪里抄来的"；
#: 2. 用真实探测（`qoder_probe`）告诉用户**现在到底能不能用**。
#: 绝不做"看起来实时"的假象。
PRICE_SOURCE = "xdpool 内置表（对照官方 catalog 实测 2026-09-21）"
PRICE_AS_OF = "2026-09-21"


def model_ids() -> list[str]:
    """给号池用的模型 id 列表（登录成功后写进 `Account.models`）。

    🔴 没有它，界面会显示"已登录 · 0 个模型"，用户以为账号废了
    （2026-12-01 用户实锤）。Qoder 的目录是**静态**的，登录成功即可写满。
    """
    return [item["id"] for item in QODER_MODELS]


def model_display(model_id: str) -> str:
    """模型 id → 人类可读名（面板展示用，取不到就回 id）。"""
    for item in QODER_MODELS:
        if item["id"] == model_id:
            return str(item["name"])
    return model_id


def fetch_userinfo(product: dict[str, str], access_token: str) -> dict[str, Any]:
    """用 access_token 查用户信息，取 **uid / 昵称 / 组织**。

    ## 为什么必须查

    加密推理的签名要用 `uid`（xdpool 的 `ensureUid` 缺它就抛
    "凭据缺少 uid，加密推理无法签名"）。而 deviceToken 的轮询响应里**不一定带**
    `user_id`——实测这个账号就没有，于是签名里 uid 为空，上游回
    `{"message": "Login expired", "code": "105"}`。
    **那看起来像 token 过期，其实是 uid 缺失。**

    ## 端点

    `openapi.qoder.sh/api/v1/userinfo`（xdpool 的 `QODER_USERINFO_PATH`），
    认证头是 `Authorization: Bearer <access_token>`。
    实测返回：`{id, name, username, email, organization_id, ...}`，
    其中 **`id` 就是 uid**。

    失败返回空 dict（调用方据此决定是否降级），不抛——
    查不到用户信息不该让登录本身失败。
    """
    url = f"{product['open_api_base']}/api/v1/userinfo"
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.get(
            url,
            headers={"Authorization": f"Bearer {access_token}",
                     "Accept": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code >= 400:
            return {}
        body = response.json()
    except (requests.RequestException, ValueError):
        return {}
    finally:
        session.close()
    if not isinstance(body, dict):
        return {}
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    return {
        # `id` 是用户 uuid，就是签名要的 uid。
        "uid": str(data.get("id") or data.get("user_id") or ""),
        "user_name": str(
            data.get("name") or data.get("nickname")
            or data.get("username") or ""
        ),
        "organization_id": str(data.get("organization_id") or ""),
        "organization_name": str(data.get("organization_name") or ""),
        "email": str(data.get("email") or ""),
    }

#: 轮询上限与间隔。xdpool 是 300s / 1s，这里保持一致的语义。
LOGIN_TIMEOUT = 300
POLL_INTERVAL = 1.0
REQUEST_TIMEOUT = 30
#: 连续网络/服务端失败多少次后放弃（xdpool 是 5）。**只对真正的错误计数**，
#: 404（未授权）不算失败，否则用户还没点授权就被判死了。
POLL_MAX_FAILURES = 5

#: PKCE verifier 的合法字符集（RFC 7636 unreserved）。
_PKCE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


def create_pkce() -> tuple[str, str]:
    """返回 `(verifier, challenge)`。

    🔴 **verifier 的生成方式对齐 xdpool**（`createQoderPkce`）：
    长度 `43 + floor(86*random)`（即 43..128，RFC 7636 允许的区间），
    字符从 unreserved 字母表里取。早先用 `secrets.token_urlsafe(48)` 只有 64 字符
    且字符集缺 `.`/`~`——虽然不是"错"，但与上游校验的实现不同源，属于没必要的风险。

    challenge = base64url(SHA256(verifier))，去掉 `=` 填充。
    """
    length = 43 + int(86 * secrets.randbelow(1000) / 1000)
    raw = secrets.token_bytes(length)
    verifier = "".join(_PKCE_ALPHABET[byte % len(_PKCE_ALPHABET)] for byte in raw)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    # 与 xdpool 逐字一致：先标准 base64，再把 +/ 换成 -_ 并去掉填充。
    challenge = (
        base64.b64encode(digest).decode("ascii")
        .replace("+", "-").replace("/", "_").rstrip("=")
    )
    return verifier, challenge


def build_auth_url(product: dict[str, str], challenge: str, nonce: str, machine_id: str) -> str:
    """授权页 URL。参数名逐项对齐原实现。"""
    params = {
        "challenge": challenge,
        "challenge_method": "S256",
        "nonce": nonce,
        "machine_id": machine_id,
        "client_id": product["client_id"],
    }
    return f"{product['auth_base']}{DEVICE_SELECT_PATH}?{urlencode(params)}"


def build_poll_url(product: dict[str, str], nonce: str, verifier: str) -> str:
    params = {"nonce": nonce, "verifier": verifier, "challenge_method": "S256"}
    return f"{product['open_api_base']}{POLL_PATH}?{urlencode(params)}"


def parse_token(payload: Any) -> dict[str, Any] | None:
    """从轮询响应里取 accessToken。拿不到返回 None（继续等）。

    🔴 **字段名对齐 xdpool 的 `parseQoderTokenPayload`**：它按序读
    `["token", "device_token", "access_token"]`，且**直接读顶层**（不剥 `data`）。
    我们原来只认 `accessToken`/`access_token`——上游只要返回 `token`，我们就会
    解析成空、白等到超时（这正是"登录没反应"的一种成因）。

    同时保留 `data` 包裹的兼容分支：上游换版本时两种形状都可能出现，
    多认一种不会有害，少认一种就会静默失败。
    """
    if not isinstance(payload, dict):
        return None
    # 优先按 xdpool 的口径读顶层；取不到再试 `data` 里的同一组键。
    candidates: list[dict[str, Any]] = [payload]
    nested = payload.get("data")
    if isinstance(nested, dict):
        candidates.append(nested)

    for source in candidates:
        token = ""
        for key in ("token", "device_token", "access_token", "accessToken"):
            value = source.get(key)
            if isinstance(value, str) and value:
                token = value
                break
        if not token:
            continue
        refresh = source.get("refresh_token") or source.get("refreshToken") or ""
        # 🔴 `uid` 必须取出来：加密推理签名要用它（xdpool 的 `ensureUid` 缺它就
        # 直接抛 "凭据缺少 uid，加密推理无法签名"）。早先漏读，签名里 uid 是空的，
        # 上游回 `Login expired`（code 105）——看起来像 token 过期，其实是 uid 缺失。
        uid = (
            source.get("user_id") or source.get("userId")
            or source.get("uid") or ""
        )
        return {
            # 对外统一叫 access_token（号池只关心"有一段能用的令牌"）。
            "access_token": token,
            "refresh_token": str(refresh or ""),
            # 视频/推理签名都要用它，留空会让上游拒签。
            "uid": str(uid or ""),
            "user_name": str(
                source.get("name") or source.get("user_name")
                or source.get("userName") or source.get("nickname") or ""
            ),
            # 过期时间透出去，便于判断"拿了但已过期"（xdpool 有 expire_time）。
            "expires_at": source.get("expires_at") or source.get("expire_time") or "",
        }
    return None


_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _set(session_id: str, status: str, *, credential: dict | None = None,
         error: str = "") -> None:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["status"] = status
            entry["credential"] = credential
            entry["error"] = error


def start_login(channel: str = "qoder") -> dict[str, Any]:
    """第一步：拼好授权 URL 立即返回，轮询在后台跑。"""
    product = PRODUCTS.get(channel)
    if product is None:
        return {"session": "", "status": "failed", "url": "", "error": f"不支持的渠道：{channel}"}

    verifier, challenge = create_pkce()
    nonce = str(uuid.uuid4())
    machine_id = str(uuid.uuid4())
    login_url = build_auth_url(product, challenge, nonce, machine_id)
    poll_url = build_poll_url(product, nonce, verifier)
    session_id = secrets.token_hex(12)
    with _LOCK:
        _SESSIONS[session_id] = {
            "status": "pending", "error": "", "credential": None, "url": login_url,
        }

    def _poll() -> None:
        deadline = time.time() + LOGIN_TIMEOUT
        session = requests.Session()
        session.trust_env = True
        last = ""
        failures = 0
        try:
            while time.time() < deadline:
                time.sleep(POLL_INTERVAL)
                try:
                    # 请求头与 xdpool 完全一致：只带 Accept，不带 Authorization
                    # （这个端点靠 URL 里的 nonce+verifier 认身份）。
                    response = session.get(
                        poll_url,
                        headers={"Accept": "application/json", "User-Agent": "qoder"},
                        timeout=REQUEST_TIMEOUT,
                    )
                except requests.RequestException as exc:
                    # 网络抖动：计数，超过上限才放弃（xdpool 也是 5 次）。
                    failures += 1
                    last = f"网络错误：{exc}"
                    if failures >= POLL_MAX_FAILURES:
                        raise LoginError(
                            f"无法连接 Qoder 登录服务（连续 {failures} 次失败）：{exc}"
                        ) from exc
                    continue
                failures = 0
                # 🔴 404 = **还没在网页上授权**，是正常状态，不是错误（xdpool 同口径）。
                if response.status_code == 404:
                    last = "等待网页授权"
                    continue
                if response.status_code >= 400:
                    # 401/5xx 不是"用户还没点"，是服务端明确拒绝：立即失败，
                    # 别让用户对着"等待授权超时"白等 3 分钟（原来把两者混为一谈）。
                    raise LoginError(
                        f"Qoder 登录服务返回 HTTP {response.status_code}："
                        f"{response.text[:200]}"
                    )
                try:
                    payload = response.json()
                except ValueError:
                    last = "响应不是 JSON"
                    continue
                parsed = parse_token(payload)
                if parsed is None:
                    last = "响应里没有令牌字段"
                    continue  # 还没在网页上确认
                parsed["machine_id"] = machine_id
                # 🔴 补齐 uid / 昵称 / 组织：加密推理签名必须带 uid。
                # 轮询响应常常没有 user_id（实测这个账号就没有），缺了会让上游
                # 回 "Login expired"（code 105）——看起来像过期，其实是缺 uid。
                if not str(parsed.get("uid") or ""):
                    info = fetch_userinfo(product, parsed["access_token"])
                    if info.get("uid"):
                        parsed["uid"] = info["uid"]
                    if info.get("organization_id"):
                        parsed["organization_id"] = info["organization_id"]
                    if info.get("user_name") and not str(parsed.get("user_name") or ""):
                        parsed["user_name"] = info["user_name"]
                # 账号名要**能认人**：优先真实昵称，否则用令牌尾号。
                if not str(parsed.get("user_name") or "").strip():
                    token = str(parsed.get("access_token") or "")
                    suffix = token[-4:] if len(token) >= 4 else ""
                    parsed["user_name"] = (
                        f"{product['label']} {suffix}" if suffix else product["label"]
                    )
                # 🔴 模型目录随凭据一起写：Qoder 的目录是静态的，登录成功就能填满。
                parsed["models"] = model_ids()
                _set(session_id, "done", credential=parsed)
                return
            raise LoginError(f"等待授权超时（{LOGIN_TIMEOUT} 秒）。最后状态：{last or '无响应'}")
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 失败要如实回给前端
            _set(session_id, "failed", error=str(exc)[:300])
        finally:
            session.close()

    threading.Thread(target=_poll, daemon=True).start()
    return {"session": session_id, "status": "pending", "url": login_url, "error": ""}


def login_status(session_id: str) -> dict[str, Any]:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is None:
            return {"status": "unknown", "error": "没有这个登录会话（可能已过期）"}
        return {
            "status": entry["status"],
            "error": entry["error"],
            "account": entry["credential"],
            "url": entry["url"],
        }


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)
