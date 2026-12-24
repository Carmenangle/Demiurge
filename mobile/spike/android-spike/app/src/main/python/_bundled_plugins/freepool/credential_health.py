"""凭据健康检查与续期（2026-12-01 用户要求）。

## 用户两条诉求

> 加个自动检测标记，把失效的号在面板上标红
> 然后针对凭证过期的还能够刷新凭证

## 能力矩阵（对照 xdpool 源码，逐条核实过）

| 渠道 | 续期端点 | 需要的字段 |
|---|---|---|
| workbuddy / buddy | `POST /v2/plugin/auth/token/refresh` | `refresh_token` + 自定义头 |
| qoder / qodercn | `POST /api/v1/deviceToken/refresh` | `refresh_token` + `machine_id` |
| lobsterai | `POST /api/auth/refresh` | `refreshToken`（驼峰）|
| minimax | `POST /oauth2/token`（form-urlencoded）| `refresh_token` + client_id |
| cline | `POST /api/v1/auth/refresh` | — |
| **codearts** | 华为 STS `POST /v1/oauth2/tokens` | `refresh_token` + `code_verifier` + DPoP 私钥（ES256）|
| **trae** | `POST {oauth}/ExchangeToken` | `RefreshToken` + `uid` |
| **zcode** | ❌ 无 | JWT 无 exp，本就不靠续期 |

🔴 **这张表曾经写错过两行，都是"文档与实现不一致"**：

- **trae 被标成「❌ 无，过期只能重新登录」** —— 实际 `trae_sender.refresh_trae`
  一直在用 `ExchangeToken` 换新令牌。错误的文档会让后来者（包括我）
  以为这条路不通，从而把「续期失败」误判成"上游不支持"，白白让用户去重登。
- **codearts 被标成「过期需重新登录」** —— 实际有完整的 refresh_token +
  code_verifier + DPoP 续期。

**判据永远是 `REFRESH_SUPPORT` 与 `_refresh_capability()`，不是这张表。**
本表只是导览，改实现时必须同步它（`test_deploy_sync.py` 之外，
`test_trae_refresh.py` / `test_codearts_refresh.py` 钉的是行为）。

⚠️ **`codearts` 的 refresh_token 是单次使用的**（`STS5.1806 the refresh token
has been used`）：换到新的必须**立刻落盘**，否则旧的已作废、新的又丢了，
账号直接报废。所以 `refresh_credential()` **只换不存**，
调用方必须合并 `updates` 并 `save()`（见 `serve._refresh_accounts`）。

## 🔴 健康状态与凭据续期是两件事

- **失效**（`invalid`）：上游明确拒绝（401/403），重试也没用 → 标红 + 给续期按钮；
- **过期**（`expired`）：本地 `expires_at` 已过 → 先续期再判定；
- **可用**（`ok`）：最近一次请求成功。

不能把三者混成一个"错误"——`expired` 是**可修复**的，
`invalid`（refresh_token 也废了）才需要用户重新登录。
"""
from __future__ import annotations

import time
from typing import Any

import requests

TIMEOUT = 25

#: 渠道 → 续期实现标识。`None` = 该渠道没有续期能力（过期只能重登）。
#:
#: 🔴 **qoder 从这张表里拿掉过，又放回来了**（2026-12-01 实测）：
#: 它的续期端点要求 CSRF token（`400 CSRFInvalid`）——
#: 而真实原因是打错了域（auth 域 vs openapi 域），见 `_refresh_qoder`。
REFRESH_SUPPORT: dict[str, str] = {
    "workbuddy": "buddy",
    "buddy": "buddy",
    "lobsterai": "lobsterai",
    "minimax": "minimax",
    "cline": "cline",
    # ✅ 2026-12-01 恢复：早先因为 `400 CSRFInvalid` 判定"服务端加了门槛"，
    # 但真实原因是我们打了 **auth 域** `qoder.com`，而续期在
    # **openapi 域** `openapi.qoder.sh`。改对域名后实测 HTTP 200 拿到新令牌。
    # 用户原话：「xdpool 的凭证失效都是可以刷新的」——他是对的。
    "qoder": "qoder",
    "qodercn": "qoder",
    # ✅ 2026-12-03 新增：CodeArts 用华为 STS 临时凭据（**两小时**寿命），
    # 但 refresh_token 有几个月，走 OAuth2 + DPoP 换新的一套 AK/SK/ST。
    # 早先这里写的是「STS 临时凭据，过期后需要重新登录」—— 那是错的，
    # 代价是两个账号在 2026-12-02T13:28 过期后彻底不可用。
    "codearts": "codearts",
    # ✅ 2026-12-03 新增：TRAE 的 `ExchangeToken` 就是续期端点。
    # 早先写的是「TRAE 没有公开的续期端点」—— 那是错的，
    # 真机实测 HTTP 200 换来新令牌，并用 `X-Cloudide-Token` 验过可用。
    "trae": "trae",
}

#: 不能续期的渠道，说明原因（面板上直接显示，比一个灰色按钮有用）。
NO_REFRESH_REASON = {
    "zcode": "ZCode 的 JWT 没有过期时间，不依赖续期",
    "gemini": "Gemini 的续期流程尚未实现，过期后请重新登录",
    "raccoon": "Raccoon 的续期流程尚未实现，过期后请重新登录",
}


def can_refresh(channel: str) -> bool:
    return channel in REFRESH_SUPPORT


def refresh_reason(channel: str) -> str:
    """这个渠道为什么不能续期（能续期时返回空串）。"""
    if can_refresh(channel):
        return ""
    return NO_REFRESH_REASON.get(channel, "该渠道没有可用的续期端点")


def _meta(account: Any) -> dict[str, Any]:
    return getattr(account, "credential_meta", None) or {}


def _has_refresh_token(account: Any) -> bool:
    """凭据里有没有续期所需的材料（空串不算）。

    ## 🔴 「有 refresh_token」不等于「能续期」

    CodeArts 走华为 STS，除了 `refresh_token` 还要 `code_verifier` 与
    DPoP 私钥 —— 三缺一都换不到新凭据。只看 refresh_token 会让面板给出
    「可续期」的按钮，点下去必然失败，且失败原因说不清。

    所以这里按渠道检查**完整材料**：材料不全就是 `False`，
    面板会显示"需要重新登录"而不是一个点了没反应的按钮。
    """
    meta = _meta(account)
    if not str(meta.get("refresh_token") or "").strip():
        return False
    channel = str(getattr(account, "channel", "") or "")
    if channel == "codearts":
        return bool(str(meta.get("code_verifier") or "").strip()) \
            and isinstance(meta.get("dpop_private_key_jwk"), dict) \
            and bool(meta.get("dpop_private_key_jwk"))
    return True


def apply_refresh_outcome(account: Any, outcome: dict[str, Any]) -> bool:
    """把一次续期结果合并进内存里的账号；返回是否真的改动了账号。

    调用方负责在返回 True 时落盘。手动和自动续期共用这一份合并语义：

    - 成功（`refreshed` / `synced`）：合并 `updates` 里非 None 字段，
      清 `refresh_rejected`，同步 `api_key`（调用用的主令牌），清鉴权冷却/失败计数；
    - TRAE 的 `expired`（401 续期被拒）：标 `refresh_rejected`，之后不再反复撞上游，
      需要用户重新登录。
    """
    kind = str(outcome.get("kind") or "")
    channel = str(getattr(account, "channel", "") or "")
    meta_before = dict(_meta(account))
    token_before = str(getattr(account, "api_key", "") or "")
    auth_before = (
        int(getattr(account, "auth_failures", 0) or 0),
        bool(getattr(account, "blocked", False)),
        float(getattr(account, "cooldown_until", 0.0) or 0.0),
        str(getattr(account, "cooldown_reason", "") or ""),
    )
    if outcome.get("ok") and kind in ("refreshed", "synced"):
        updates = outcome.get("updates") or {}
        if not isinstance(updates, dict):
            updates = {}
        merged = dict(meta_before)
        for key, value in updates.items():
            if value is not None:
                merged[key] = value
        merged.pop("refresh_rejected", None)
        account.credential_meta = merged
        token = updates.get("access_token")
        if isinstance(token, str) and token.strip():
            account.api_key = token
        try:
            import pool

            pool.clear_auth_failure(account)
        except ImportError:  # 纯单测环境没有 pool 时忽略；主流程里必然可导入
            pass
    elif channel == "trae" and kind == "expired":
        account.credential_meta = {**meta_before, "refresh_rejected": True}
    else:
        return False
    auth_after = (
        int(getattr(account, "auth_failures", 0) or 0),
        bool(getattr(account, "blocked", False)),
        float(getattr(account, "cooldown_until", 0.0) or 0.0),
        str(getattr(account, "cooldown_reason", "") or ""),
    )
    return (
        dict(_meta(account)) != meta_before
        or str(getattr(account, "api_key", "") or "") != token_before
        or auth_after != auth_before
    )


def parse_expiry(value: Any) -> float:
    """把 `expires_at` 统一解析成**秒级**时间戳（0 = 无法识别）。

    ## 🔴 实测有三种格式，混着用会算出天文数字

    | 渠道 | 存的样子 |
    |---|---|
    | qoder | ISO 字符串 `"2026-12-31T13:25:45Z"` |
    | workbuddy | **毫秒整数** `1827460185000` |
    | trae | **毫秒的字符串** `"1797128074530"` |

    我第一版只按"秒"处理，于是 `1827460185000` 被当成秒
    → 面板显示「凭据有效（剩 21130370 天）」。
    **这种错不报错，只给一个荒谬的数字**，比崩溃更难发现。

    归一化规则：
    - 数字 / 数字串 > 1e11 视为毫秒（1e11 秒 ≈ 公元 5138 年，不可能是秒）；
    - 其余按秒；
    - ISO 字符串按 `fromisoformat` 解析。
    """
    if value is None or value == "":
        return 0.0
    if isinstance(value, str):
        text = value.strip().replace("Z", "+00:00")
        # 纯数字串按数值处理（trae 存的是毫秒字符串）。
        if not text.replace(".", "").replace("-", "").isdigit():
            try:
                from datetime import datetime

                return datetime.fromisoformat(text).timestamp()
            except ValueError:
                return 0.0
        value = text
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0
    if number <= 0:
        return 0.0
    # > 1e11 必然是毫秒（当秒算是公元 5138 年后）。
    if number > 1e11:
        number /= 1000.0
    return number


def _refresh_capability(account: Any) -> tuple[bool, str]:
    """这个账号能不能续期，以及**不能时为什么**。

    ## 🔴 两种"不能续期"必须分开说

    | 情况 | `can_refresh` | 原因 |
    |---|---|---|
    | 渠道没有续期端点（zcode） | False | `NO_REFRESH_REASON[channel]` |
    | **渠道有端点，但该账号缺材料** | False | "凭据里没有 refresh_token，需要重新登录" |

    早先两者都只看 `can_refresh(channel)`，于是第二种情况的
    `refresh_reason` 是**空串**——面板上既不出现按钮，又不给任何原因，
    用户只看到账号"过期"了却不知道该怎么办。

    这不是理论问题：CodeArts 的凭据要 `refresh_token` + `code_verifier`
    + DPoP 私钥三件套，从别处导入的账号很容易缺后两个。
    """
    channel = str(getattr(account, "channel", "") or "")
    if not can_refresh(channel):
        return False, refresh_reason(channel)
    if channel == "trae":
        import trae_owner

        if trae_owner.is_dsh_owned(account):
            if trae_owner.latest_meta(account) is not None:
                return True, ""
            return False, trae_owner.SYNC_UNAVAILABLE
    if channel == "trae" and _meta(account).get("refresh_rejected"):
        return False, "上游已拒绝续期令牌，需要重新登录"
    if not _has_refresh_token(account):
        meta = _meta(account)
        # CodeArts 的三件套里，缺的往往不是 refresh_token 本身。
        if channel == "codearts" and str(meta.get("refresh_token") or "").strip():
            if not str(meta.get("code_verifier") or "").strip():
                return False, "凭据缺少登录时的 code_verifier，无法续期，需要重新登录"
            return False, "凭据缺少 DPoP 私钥，无法续期，需要重新登录"
        return False, "凭据里没有 refresh_token，需要重新登录"
    return True, ""


def credential_state(account: Any, *, now: float | None = None) -> dict[str, Any]:
    """**只凭本地信息**判断凭据状态（不发请求）。

    返回 `{state, detail, expires_in, can_refresh, refresh_reason}`：
    - `ok`：没过期；
    - `expired`：本地 `expires_at` 已过；
    - `unknown`：没有 `expires_at`（很多渠道不存），只能靠实测。

    🔴 这里**不猜**：没有过期时间就是 `unknown`，不能说成 `ok`。
    """
    moment = now if now is not None else time.time()
    meta = _meta(account)
    expiry = parse_expiry(meta.get("expires_at"))
    can, reason = _refresh_capability(account)
    if account.channel == "trae" and getattr(account, "auth_failures", 0) > 0:
        return {
            "state": "rejected",
            "detail": "访问令牌被上游拒绝，可尝试刷新凭据" if can else reason,
            "expires_in": expiry - moment if expiry > 0 else None,
            "can_refresh": can,
            "refresh_reason": reason,
        }
    expires_in: float | None = None
    if expiry > 0:
        expires_in = expiry - moment
        # 提前 60 秒算过期（余量：正好卡在边界上续期容易失败）。
        if expires_in <= 60:
            return {
                "state": "expired",
                "detail": f"凭据已过期（{_human(expires_in)}）",
                "expires_in": expires_in,
                "can_refresh": can,
                "refresh_reason": reason,
            }
        return {
            "state": "ok",
            "detail": (
                f"访问令牌本地有效期剩 {_human(expires_in)}"
                + ("，下次续期需重新登录" if meta.get("refresh_rejected") else "")
                if account.channel == "trae" else f"凭据有效（剩 {_human(expires_in)}）"
            ),
            "expires_in": expires_in,
            "can_refresh": can,
            "refresh_reason": reason,
        }
    return {
        "state": "unknown",
        "detail": "凭据没有过期时间，需实测确认",
        "expires_in": None,
        "can_refresh": can,
        "refresh_reason": reason,
    }


def _human(seconds: float) -> str:
    """把秒数说成人话。负数按已过期展示。"""
    if seconds < 0:
        return f"已过期 {_human(-seconds)}"
    if seconds < 3600:
        return f"{int(seconds / 60)} 分钟"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} 小时"
    return f"{seconds / 86400:.1f} 天"


# ══ 各渠道续期 ═════════════════════════════════════════════════════════════

def refresh_credential(account: Any) -> dict[str, Any]:
    """给这个账号续期一次。返回 `{ok, kind, message, updates}`。

    `updates` 是要合并回 `credential_meta` 的字段（`access_token` 等），
    **不含 refresh_token 以外的敏感回显**。
    """
    channel = str(getattr(account, "channel", "") or "")
    kind = REFRESH_SUPPORT.get(channel)
    if kind is None:
        return {
            "ok": False, "kind": "unsupported",
            "message": refresh_reason(channel),
        }
    if kind == "trae":
        import trae_owner

        if trae_owner.is_dsh_owned(account):
            return _sync_trae(account)
    # 与 `credential_state` 同口径：材料不全时要说**缺的是哪一样**，
    # 而不是笼统一句"没有 refresh_token"（CodeArts 常常缺的是私钥）。
    can, reason = _refresh_capability(account)
    if not can:
        return {
            "ok": False, "kind": "no-refresh-token",
            "message": reason or "凭据里没有续期所需的材料，需要重新登录该账号",
        }
    handler = {
        "buddy": _refresh_buddy,
        "qoder": _refresh_qoder,
        "lobsterai": _refresh_lobsterai,
        "minimax": _refresh_minimax,
        "cline": _refresh_cline,
        "codearts": _refresh_codearts,
        "trae": _refresh_trae,
    }.get(kind)
    if handler is None:
        return {"ok": False, "kind": "unsupported",
                "message": f"{channel} 的续期尚未实现"}
    try:
        return handler(account)
    except requests.RequestException as exc:
        return {"ok": False, "kind": "failed", "message": f"网络错误：{exc}"[:200]}
    except (ValueError, KeyError) as exc:
        return {"ok": False, "kind": "failed", "message": f"响应解析失败：{exc}"[:200]}


def _refresh_buddy(account: Any) -> dict[str, Any]:
    """`POST {endpoint}/v2/plugin/auth/token/refresh`。

    头里三样都要：`Authorization: Bearer <旧token>`、
    `x-refresh-token`、`x-auth-refresh-source`。
    """
    from buddy_sender import PRODUCTS

    channel = str(account.channel)
    product = PRODUCTS.get(channel) or PRODUCTS["workbuddy"]
    meta = _meta(account)
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{product['endpoint']}/v2/plugin/auth/token/refresh",
            headers={
                "Authorization": f"Bearer {meta.get('access_token') or ''}",
                "x-domain": product.get("api_domain") or "",
                "User-Agent": product.get("user_agent") or "",
                "x-refresh-token": str(meta.get("refresh_token") or ""),
                "x-auth-refresh-source": "plugin",
                "Content-Type": "application/json",
            },
            json={},
            timeout=TIMEOUT,
        )
        payload = response.json()
    finally:
        session.close()

    if response.status_code in (401, 403):
        return {"ok": False, "kind": "expired",
                "message": "续期被拒绝（refresh_token 也失效了），请重新登录"}
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return {"ok": False, "kind": "failed",
                "message": f"续期响应异常：{str(payload)[:120]}"}
    updates: dict[str, Any] = {}
    for src, dst in (("accessToken", "access_token"),
                     ("refreshToken", "refresh_token"),
                     ("expiresAt", "expires_at"),
                     ("refreshExpiresAt", "refresh_expires_at")):
        if data.get(src) is not None:
            updates[dst] = data[src]
    # 🔴 上游实际返回的是**相对秒数** `expiresIn` / `refreshExpiresIn`，
    # 不是绝对时间戳 `expiresAt`（2026-12-04 逐个字段核对出来的）。
    #
    # 后果很隐蔽：续期**成功**（`kind=refreshed`，面板提示「续期 2 · 失败 0」），
    # 但 `updates` 里没有过期时间 ⇒ 号池里的 `expires_at` 还是那个旧值
    # ⇒ 面板继续显示「凭据已过期」。
    # 用户原话：「就算刷新凭证上面说明 workbuddy：续期 2 · 跳过 0 · 失败 0，
    # 可是如图所示显示的还是过期状态」—— 说的就是这一条。
    #
    # 换算成**毫秒时间戳**，与本模块其它渠道口径一致（`expires_at` 一律毫秒）。
    if data.get("expiresIn") is not None:
        try:
            seconds = float(data["expiresIn"])
        except (TypeError, ValueError):
            seconds = 0.0
        if seconds > 0:
            updates["expires_at"] = int((time.time() + seconds) * 1000)
    if data.get("refreshExpiresIn") is not None:
        try:
            refresh_seconds = float(data["refreshExpiresIn"])
        except (TypeError, ValueError):
            refresh_seconds = 0.0
        if refresh_seconds > 0:
            updates["refresh_expires_at"] = int(
                (time.time() + refresh_seconds) * 1000)
    if "access_token" not in updates:
        return {"ok": False, "kind": "failed", "message": "续期响应里没有新的 access_token"}
    return {"ok": True, "kind": "refreshed", "message": "续期成功", "updates": updates}


def _refresh_qoder(account: Any) -> dict[str, Any]:
    """`POST {openapi}/api/v1/deviceToken/refresh`，body `{refresh_token, machine_id}`。

    ## 🔴 域名（2026-12-01 用户纠正后实测）

    续期走的是 **openapi 域**，不是 auth 域：

    | 用途 | 国际版 | 国内版 |
    |---|---|---|
    | 登录（authBase） | `https://qoder.com` | `https://qoder.cn` |
    | **续期（openApiBase）** | `https://openapi.qoder.sh` | `https://openapi.qoder.com.cn` |

    早先我们打的是 `qoder.com`（auth 域）→ 服务端回
    `400 CSRFInvalid / Invalid or missing CSRF token`。

    我据此断言「Qoder 的服务端新增了 CSRF 门槛、自动续期不可用」，
    并把 qoder 从 `REFRESH_SUPPORT` 里拿掉了 —— **这是错的**。
    用户指出「xdpool 的凭证失效都是可以刷新的」，一测就打脸：

        POST https://openapi.qoder.sh/api/v1/deviceToken/refresh  → HTTP 200
        {"device_token":"dt-…","refresh_token":"drt-…","token_type":"Bearer",
         "expires_at":"2027-01-01T10:30:36Z", …}

    参考实现（dsh-our-free-model 的 `refreshCredential`）也是打
    `product.openApiBase`。**请求体和请求头我们本来就是对的，
    唯一错的是域名。**

    教训：`CSRFInvalid` 这种"看起来像服务端加了门槛"的错误，
    先怀疑自己打错了主机 —— 不同子域往往对应不同的鉴权策略。
    """
    meta = _meta(account)
    channel = str(account.channel)
    origin = ("https://openapi.qoder.com.cn" if channel == "qodercn"
              else "https://openapi.qoder.sh")
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{origin}/api/v1/deviceToken/refresh",
            headers={"Content-Type": "application/json", "Accept": "application/json",
                     "User-Agent": "Qoder/1.0.0"},
            json={"refresh_token": str(meta.get("refresh_token") or ""),
                  "machine_id": meta.get("machine_id") or ""},
            timeout=TIMEOUT,
        )
        payload = response.json()
    finally:
        session.close()

    if response.status_code in (401, 403):
        return {"ok": False, "kind": "expired",
                "message": "续期被拒绝（HTTP 401/403），请重新登录"}
    if response.status_code == 400 and isinstance(payload, dict) \
            and "CSRF" in str(payload.get("errorCode") or ""):
        # 正常打对域名不该走到这里；留一条明确提示，别让用户以为点了没反应。
        return {
            "ok": False, "kind": "unsupported",
            "message": f"Qoder 续期仍被拒（CSRF）：{origin} —— 可能是域名又变了，"
                       f"请核对 openApiBase；临时可重新登录该账号",
        }
    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else payload
    updates: dict[str, Any] = {}
    if not isinstance(data, dict):
        return {"ok": False, "kind": "failed", "message": "续期响应结构异常"}
    # 🔴 Qoder 的新令牌字段名是 `device_token`（不是 `access_token`）。
    # 实测响应：{device_token, refresh_token, token_type, expires_at,
    #            refresh_token_expires_at, created_at}
    for src, dst in (("device_token", "access_token"),
                     ("access_token", "access_token"),
                     ("refresh_token", "refresh_token"),
                     ("expires_at", "expires_at"),
                     ("expiresAt", "expires_at")):
        if data.get(src) is not None:
            updates.setdefault(dst, data[src])
    if "access_token" not in updates:
        return {"ok": False, "kind": "failed", "message": "续期响应里没有新令牌"}
    return {"ok": True, "kind": "refreshed", "message": "续期成功", "updates": updates}


def _refresh_lobsterai(account: Any) -> dict[str, Any]:
    """`POST {apiBase}/api/auth/refresh`，body 里字段是 **驼峰** `refreshToken`。"""
    from lobsterai_sender import API_BASE, CLIENT_VERSION

    meta = _meta(account)
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{API_BASE}/api/auth/refresh",
            headers={"Content-Type": "application/json",
                     "User-Agent": f"LobsterAI/{CLIENT_VERSION}"},
            json={"clientVersion": CLIENT_VERSION,
                  "refreshToken": str(meta.get("refresh_token") or "")},
            timeout=TIMEOUT,
        )
        payload = response.json()
    finally:
        session.close()

    if response.status_code in (401, 403):
        return {"ok": False, "kind": "expired",
                "message": "续期被拒绝，请重新登录"}
    if isinstance(payload, dict) and payload.get("code") not in (None, "000000"):
        return {"ok": False, "kind": "failed",
                "message": f"{payload.get('code')} {payload.get('desc') or ''}".strip()}
    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else {}
    updates: dict[str, Any] = {}
    for src, dst in (("accessToken", "access_token"),
                     ("refreshToken", "refresh_token"),
                     ("expiresIn", "expires_in")):
        if data.get(src) is not None:
            updates[dst] = data[src]
    if "access_token" not in updates:
        return {"ok": False, "kind": "failed", "message": "续期响应里没有 accessToken"}
    return {"ok": True, "kind": "refreshed", "message": "续期成功", "updates": updates}


def _refresh_minimax(account: Any) -> dict[str, Any]:
    """`POST {accountHost}/oauth2/token`，**form-urlencoded**。

    ⚠️ 不是 JSON：`grant_type=refresh_token&refresh_token=...&client_id=...`。
    用 JSON 发会得到参数错误，看起来像"refresh_token 无效"。
    """
    from minimax_sender import (
        ACCOUNT_HOST, AUDIENCE, CLIENT_ID, SCOPE, TOKEN_PATH,
    )

    meta = _meta(account)
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{ACCOUNT_HOST}{TOKEN_PATH}",
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json"},
            data={
                "grant_type": "refresh_token",
                "refresh_token": str(meta.get("refresh_token") or ""),
                "client_id": CLIENT_ID,
                "scope": SCOPE,
                "audience": AUDIENCE,
            },
            timeout=TIMEOUT,
        )
        payload = response.json()
    finally:
        session.close()

    if response.status_code in (401, 403):
        return {"ok": False, "kind": "expired",
                "message": "续期被拒绝，请重新登录"}
    if not isinstance(payload, dict):
        return {"ok": False, "kind": "failed", "message": "续期响应不是对象"}
    if payload.get("error"):
        return {"ok": False, "kind": "failed",
                "message": f"续期失败：{payload.get('error')}"}
    updates: dict[str, Any] = {}
    if payload.get("access_token"):
        updates["access_token"] = payload["access_token"]
    if payload.get("refresh_token"):
        updates["refresh_token"] = payload["refresh_token"]
    if isinstance(payload.get("expires_in"), (int, float)):
        updates["expires_at"] = time.time() + float(payload["expires_in"])
    if "access_token" not in updates:
        return {"ok": False, "kind": "failed", "message": "续期响应里没有 access_token"}
    return {"ok": True, "kind": "refreshed", "message": "续期成功", "updates": updates}


def _refresh_cline(account: Any) -> dict[str, Any]:
    """`POST {apiBase}/api/v1/auth/refresh`（不是 WorkOS 设备码那套）。"""
    from cline_sender import API_BASE

    meta = _meta(account)
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{API_BASE}/api/v1/auth/refresh",
            headers={"Authorization": f"Bearer {meta.get('access_token') or ''}",
                     "Content-Type": "application/json"},
            json={"refreshToken": str(meta.get("refresh_token") or "")},
            timeout=TIMEOUT,
        )
        payload = response.json()
    finally:
        session.close()

    if response.status_code in (401, 403):
        return {"ok": False, "kind": "expired",
                "message": "续期被拒绝，请重新登录"}
    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else (payload if isinstance(payload, dict) else {})
    updates: dict[str, Any] = {}
    for src, dst in (("accessToken", "access_token"),
                     ("accessToken", "access_token"),
                     ("token", "access_token"),
                     ("refreshToken", "refresh_token")):
        if data.get(src) is not None:
            updates.setdefault(dst, data[src])
    if "access_token" not in updates:
        return {"ok": False, "kind": "failed", "message": "续期响应里没有新令牌"}
    return {"ok": True, "kind": "refreshed", "message": "续期成功", "updates": updates}


def _refresh_codearts(account: Any) -> dict[str, Any]:
    """CodeArts：华为 STS OAuth2 + DPoP 换新的一套 AK/SK/ST。

    实现在 `codearts_refresh`（含 DPoP 签名与单次使用 refresh_token 的判据）。

    ## 为什么这个渠道最该有续期

    它的凭据是 **两小时** 寿命的临时三件套，是整个号池里最短的。
    没有续期的话，用户登录一次只能用两小时，之后只能重新扫码 ——
    而它的 refresh_token 明明有好几个月。

    ## 🔴 续期成功但没落盘 = 把账号烧掉

    refresh_token 是单次使用的（`STS5.1806 the refresh token has been used`）。
    所以调用方必须**把 `updates` 立刻合并进 `credential_meta` 并保存**；
    这里只负责换，落盘在 `serve._refresh_accounts`。
    """
    from codearts_refresh import refresh_codearts

    return refresh_codearts(_meta(account))


def _refresh_trae(account: Any) -> dict[str, Any]:
    import trae_sender

    return trae_sender.refresh_trae(account)


def _sync_trae(account: Any) -> dict[str, Any]:
    import trae_owner

    updates = trae_owner.updates_from_dsh(account)
    if updates is None:
        return {"ok": False, "kind": "owner-unavailable", "message": trae_owner.SYNC_UNAVAILABLE}
    if not updates:
        return {"ok": False, "kind": "owner-unchanged", "message": "DSH 尚无更新的 TRAE 凭据"}
    return {
        "ok": True,
        "kind": "synced",
        "message": "xdpool 托管账号：已读取 DSH 的最新凭据",
        "updates": updates,
    }


__all__ = [
    "NO_REFRESH_REASON",
    "REFRESH_SUPPORT",
    "apply_refresh_outcome",
    "can_refresh",
    "credential_state",
    "refresh_credential",
    "refresh_reason",
]
