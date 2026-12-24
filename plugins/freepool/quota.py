"""号池额度观察与领取。

## 用户诉求（2026-12-01）

> 每个账号旁边应该还要显示额度
> 上方的 buddy / qoder / trae 这种应该有个一键领取按钮

## 能力矩阵（实测/源码核对，不猜）

| 渠道 | 查额度 | 领额度 | 说明 |
|---|---|---|---|
| workbuddy / buddy | ✅ | ✅ | `get-user-resource` + `daily-checkin` |
| qoder / qodercn | ✅ | ✅ | `me/usage` + `me/campaigns`（**都在 openapi 域**）|
| trae | ✅ | ✅ | 签到在 **`api.trae.cn`**，头要 uid 派生（见 trae_sender）|
| minimax | ✅ | ✅ | `credit/details` + `signin/claim` |
| codearts | ✅ | ✅ | 华为云签名三跳：`statistics/plugin` → `ops/delivery` → `claim` → `confirm` |
| zcode | ❌ | ❌ | **偶尔发放**（不是每日），且领取强制阿里云 captcha |
| loomy / raccoon | 部分 | ✅ | 见 `checkin.py` 的三种领取语义 |

## 🔴 一条踩过的坑（2026-12-01 用户纠正）

我先前用 `trae-api-cn.mchost.guru`（对话域名）打签到端点得到 **404**，
据此断言「TRAE 不支持领取」。**用户纠正：xdpool 能领，只是他今天已经领过了。**

真正原因是三件事叠加，没有一件是"功能不存在"：
1. 域名错了（签到在 `api.trae.cn`）；
2. 请求头错了（缺由 uid 派生的 `X-Device-Id` / `X-Market-User-Id` 等）；
3. 404 是"资源不存在"而非"没权限"——服务端根本没认出这是签到请求。

**教训：一次 404 不足以判定「渠道不支持」。**
要区分「端点/头不对」（是 bug，要修）和「功能真不存在」（才是能力缺失）。

## 🔴 第二次犯同一个错（2026-12-03）

Qoder 的活动/领取我原先打在 **auth 域**（`qoder.com` / `qoder.cn`），
实测两个版本都回 `401 {"message":"missing cookie header"}`。
读起来像"这是浏览器的接口，脚本不该调"，其实**又是打错了主机**——
活动与用量一样在 **openapi 域**。改对后列表 200、领取端点可探到。

同一家的不同子域对应不同鉴权策略，**报错说"缺 cookie/CSRF"时先怀疑主机名**。

## ZCode 是「偶尔发放」不是「每日」

用户原话：「zcode 则是偶尔发放免费额度不是每天都有机会领取」。
这类渠道的自动领取即使技术上做得到（实际也做不到，要阿里云验证码），
**做成"一键领取"会误导**——用户会以为每天都能领，点不到就以为坏了。
所以文案要写清"偶尔发放"，而不是"每日领取"。
"""
from __future__ import annotations

from typing import Any

import requests

TIMEOUT = 25

#: 渠道 → 是否支持查额度 / 领取。**只登记实测确认过的**。
QUOTA_SUPPORT: dict[str, dict[str, bool]] = {
    "workbuddy": {"query": True, "claim": True},
    "buddy": {"query": True, "claim": True},
    "qoder": {"query": True, "claim": True},
    "qodercn": {"query": True, "claim": True},
    # ✅ 能领（2026-12-01 纠正）：签到在 api.trae.cn，头要 uid 派生。
    "trae": {"query": True, "claim": True},
    "minimax": {"query": True, "claim": True},
    # ✅ 新增（2026-12-01 用户问"其他客户端的签到"后补全）：
    # lobsterai 是两跳签到；loomy 是「每日额度初始化」；
    # raccoon 是「每号一次登录奖励」。三者语义不同，文案要分开。
    "lobsterai": {"query": True, "claim": True},
    "loomy": {"query": True, "claim": True},
    "raccoon": {"query": False, "claim": True},
    # ✅ 2026-12-03 补齐（用户原话「codearts的一键领取没有做好」）：
    # 查额度走 `snap-manager/v1/statistics/plugin`，领取走三跳签名
    # （每活动 delivery → claim → confirm）。实现在 `codearts_credits.py`。
    # 早先这里标的是两个 False，理由是"没拿到可用 AK/SK 实测" ——
    # 现在号池里就有两个真实账号，协议照 xdpool 逐字段复刻完了。
    "codearts": {"query": True, "claim": True},
    # ❌ ZCode 是「偶尔发放」+ 强制阿里云 captcha，两条都不支持。
    "zcode": {"query": False, "claim": False},
}

#: 为什么不支持（面板上直接显示这句话，比一个灰色的 0 有用）。
UNSUPPORTED_REASON = {
    "zcode": (
        "ZCode 的免费额度是**偶尔发放**（不是每日），"
        "且领取需要阿里云验证码，无法自动完成；有额度时请到官网手动领"
    ),
}

#: 各渠道的领取**性质**（决定文案）。
#:
#: 🔴 一律写"今日已签到"是错的：Loomy 是每日额度初始化、
#: Raccoon 是每号一次的登录奖励。说成"签到"会让用户以为每天都能点。
CLAIM_KIND: dict[str, str] = {
    "workbuddy": "daily", "buddy": "daily", "qoder": "daily", "qodercn": "daily",
    "trae": "daily", "minimax": "daily", "lobsterai": "daily",
    "loomy": "daily-quota",   # 每日额度初始化，不是签到
    "raccoon": "once",        # 每号一次性登录奖励
    "codearts": "daily",      # 每日登录活动
}


def claim_kind_label(channel: str) -> str:
    """这个渠道的领取该叫什么（**分组批量按钮**上用）。"""
    kind = CLAIM_KIND.get(channel, "daily")
    if kind == "once":
        return "领取登录奖励"
    if kind == "daily-quota":
        return "初始化今日额度"
    return "一键领取"


def claim_row_label(channel: str) -> str:
    """**账号行内**领取按钮的短名（2026-12-03，对齐 xdpool 账号行）。

    🔴 为什么不能直接复用 `claim_kind_label`：那个是给**分组标题栏**的批量
    按钮写的，文案是「一键领取」。同一句话放到**单行**上就自相矛盾了 ——
    一行只领一个号，哪来的一键。用户看到「一键领取」在每行重复四遍，
    会以为点一下就能把整个渠道都领了。

    语义特殊的渠道保留各自的说法（Loomy / Raccoon 的领取性质不同，
    统一说"领取"会让人以为每天都能点）。
    """
    kind = CLAIM_KIND.get(channel, "daily")
    if kind == "once":
        return "领取奖励"
    if kind == "daily-quota":
        return "初始化额度"
    return "领取"


def supports(channel: str, action: str = "query") -> bool:
    return bool(QUOTA_SUPPORT.get(channel, {}).get(action))


def _meta(account: Any) -> dict[str, Any]:
    return getattr(account, "credential_meta", None) or {}


def _token(account: Any) -> str:
    meta = _meta(account)
    if "access_token" in meta:
        return str(meta.get("access_token") or "")
    return str(getattr(account, "api_key", "") or "")


def _session() -> requests.Session:
    session = requests.Session()
    session.trust_env = True
    return session


def query_quota(account: Any) -> dict[str, Any]:
    """查某个账号的额度。

    返回 `{ok, supported, remaining, unit, label, detail}`：
    - `supported=False` 时有 `reason`（**不是** 0 额度）；
    - `ok=False` 时有 `detail`（查询失败的原因）。
    """
    channel = str(getattr(account, "channel", "") or "")
    if not supports(channel, "query"):
        return {
            "ok": False,
            "supported": False,
            "reason": UNSUPPORTED_REASON.get(channel, "该渠道没有可用的额度查询接口"),
        }
    try:
        if channel in ("workbuddy", "buddy"):
            return _query_buddy(account)
        if channel in ("qoder", "qodercn"):
            return _query_qoder(account)
        if channel == "trae":
            return _query_trae(account)
        if channel == "minimax":
            return _query_minimax(account)
        if channel == "loomy":
            return _query_loomy(account)
        if channel == "lobsterai":
            return _query_lobsterai(account)
        if channel == "codearts":
            # 华为云签名接口，与上面那些"发 Bearer GET"完全不同（见模块）。
            import codearts_credits

            return codearts_credits.query_quota(account)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 单个号查询失败不该拖垮整批
        return {"ok": False, "supported": True, "detail": f"{type(exc).__name__}: {exc}"[:200]}
    return {"ok": False, "supported": False, "reason": "该渠道暂不支持额度查询"}


def _query_buddy(account: Any) -> dict[str, Any]:
    """`POST /v2/billing/meter/get-user-resource` → 各积分包的 `CycleCapacityRemain`。"""
    from buddy_sender import PRODUCTS

    product = PRODUCTS.get(str(account.channel)) or PRODUCTS["workbuddy"]
    session = _session()
    try:
        response = session.post(
            f"{product['endpoint']}/v2/billing/meter/get-user-resource",
            headers={
                "Authorization": f"Bearer {_token(account)}",
                "Content-Type": "application/json",
            },
            json={"require_usage": True, "req_source": 2},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return {"ok": False, "supported": True,
                    "detail": f"HTTP {response.status_code}"}
        payload = response.json()
    finally:
        session.close()

    if not isinstance(payload, dict) or payload.get("code") != 0:
        return {"ok": False, "supported": True,
                "detail": f"上游返回 {str(payload)[:120]}"}
    data = payload.get("data") or {}
    response_block = data.get("Response") if isinstance(data, dict) else None
    inner = (response_block or {}).get("Data") if isinstance(response_block, dict) else None
    accounts = (inner or {}).get("Accounts") if isinstance(inner, dict) else None
    if not isinstance(accounts, list):
        return {"ok": False, "supported": True, "detail": "响应里没有账号额度列表"}

    remaining = 0.0
    expired_count = 0
    valid_count = 0
    for item in accounts:
        if not isinstance(item, dict):
            continue
        # Status == 3 是已过期，不计入可用额度。
        if item.get("Status") == 3:
            expired_count += 1
            continue
        valid_count += 1
        try:
            remaining += float(item.get("CycleCapacityRemain") or 0)
        except (TypeError, ValueError):
            continue
    # 🔴 「0 积分」要说清是怎么个 0（2026-12-01 用户报障后补）。
    #
    # 实测两个号都是：Bonus Pack 已过期（Status=3）+ Free Plan 剩余 0。
    # 光写「0.0 积分」会让用户以为是查询失败或系统 bug ——
    # 加一句"额度包已全部过期"就把"真的没钱"和"没查到"区分开了。
    return format_pack_quota(remaining, valid_count, expired_count)


def format_pack_quota(remaining: float, valid_count: int,
                      expired_count: int) -> dict[str, Any]:
    """把「剩余额度 + 额度包状态」拼成面板文案（**纯函数，无 IO**）。

    抽出来是为了能被单元测试直接钉住 —— 早先它内联在 `_query_buddy` 里，
    要测一句文案就得伪造整个 HTTP 响应，测着测着就写成 `skip` 了，
    等于没测。

    ## 🔴 两句都必须出现「额度包」三个字（2026-12-04 用户报障）

    下面那支原来写的是「N 个已过期」，而它就显示在账号行里、紧挨着
    「刷新凭据」和「凭据有效（剩 359 天）」。用户把它读成"这个账号过期了"，
    于是反复点「刷新凭证」——刷新也确实成功（续期 2 · 失败 0），
    但界面那句还在，看起来就像"刷新没生效"。

    **主语必须写全，不能省。** 额度包过期与凭据健康是两件事：
    前者是说没钱，后者是说登不进去。
    """
    label = f"{round(remaining, 2)} 积分"
    if valid_count == 0 and expired_count > 0:
        label += f" · {expired_count} 个额度包均已过期"
    elif remaining <= 0 and expired_count > 0:
        label += f" · {expired_count} 个额度包已过期"
    return {
        "ok": True,
        "supported": True,
        "remaining": round(remaining, 2),
        "unit": "credit",
        "label": label,
        # 额度包过期数与**凭据**状态无关：面板拿它做区分展示，
        # 不要让用户以为凭据也坏了。
        "expired_packs": expired_count,
    }


def _query_qoder(account: Any) -> dict[str, Any]:
    """`GET {openapi}/sash/api/v2/me/usage`。

    ## 🔴 域名（2026-12-01 实测纠正）

    用量端点也在 **openapi 域**，不是 auth 域：

    | 用途 | 国际版 | 国内版 |
    |---|---|---|
    | 登录（authBase） | `https://qoder.com` | `https://qoder.cn` |
    | **用量/续期（openApiBase）** | `https://openapi.qoder.sh` | `https://openapi.qoder.com.cn` |

    早先用的是 `qoder.com` → 一直 **HTTP 401**。我曾据此以为
    "这个号的凭据有问题"，其实凭据是好的，只是打错了主机。
    （续期端点犯过同一个错，见 `credential_health._refresh_qoder`。）

    ## 响应结构（实测）

    ```json
    {"qoderUsage": {
        "userQuota":    {"total": 0,    "used": 0,    "remaining": 0, "unit": "credits"},
        "addOnQuota":   {"total": 1600, "used": 1600, "remaining": 0, "unit": "credits"},
        "isQuotaExceeded": true, "usageType": "credits"}}
    ```

    可用额度 = `userQuota.remaining + addOnQuota.remaining`
    （套餐额度 + 加油包额度，用户实际能用的就是这两者之和）。
    """
    channel = str(getattr(account, "channel") or "")
    origin = ("https://openapi.qoder.com.cn" if channel == "qodercn"
              else "https://openapi.qoder.sh")
    session = _session()
    try:
        response = session.get(
            f"{origin}/sash/api/v2/me/usage",
            headers={"Authorization": f"Bearer {_token(account)}",
                     "Accept": "application/json",
                     # 桌面 app 身份，与活动接口同源（对照 xdpool `creditsHeaders`）。
                     "User-Agent": "Qoder",
                     "Cosy-ClientType": "10"},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return {"ok": False, "supported": True,
                    "detail": f"HTTP {response.status_code}"}
        payload = response.json()
    finally:
        session.close()

    if not isinstance(payload, dict):
        return {"ok": False, "supported": True, "detail": "响应不是对象"}
    usage = payload.get("qoderUsage")
    usage = usage if isinstance(usage, dict) else payload

    # 1) 新版结构：套餐额度 + 加油包额度，两者相加才是可用总量。
    buckets: list[tuple[str, dict[str, Any]]] = [
        (label, usage[key])  # type: ignore[misc]
        for label, key in (("套餐", "userQuota"), ("加油包", "addOnQuota"))
        if isinstance(usage.get(key), dict)
    ]
    if buckets:
        remaining = 0.0
        total = 0.0
        # 分别记账：`0 / 1600 · 额度已用尽` 与 `200 / 5100` 必须一眼区分开，
        # 只知道总数会让人以为"还有 200，怎么调不通"（套餐那 2000 已用尽）。
        parts: list[str] = []
        for bucket_label, bucket in buckets:
            try:
                bucket_remaining = float(bucket.get("remaining") or 0)
                bucket_total = float(bucket.get("total") or 0)
            except (TypeError, ValueError):
                continue
            remaining += bucket_remaining
            total += bucket_total
            if bucket_total > 0:
                parts.append(f"{bucket_label} {bucket_remaining:g}/{bucket_total:g}")
        label = f"{remaining:g} / {total:g} Credits"
        if parts:
            label += f"（{'，'.join(parts)}）"
        if usage.get("isQuotaExceeded") is True and remaining <= 0:
            label += " · 额度已用尽"
        return {"ok": True, "supported": True, "remaining": remaining,
                "unit": "credit", "label": label}

    # 2) 旧版/其它版本：宽松读几个可能的键。
    for key in ("remainingCredits", "remaining_credits", "creditsRemaining"):
        if isinstance(usage.get(key), (int, float)):
            value = float(usage[key])
            return {"ok": True, "supported": True, "remaining": value,
                    "unit": "credit", "label": f"{value:g} Credits"}
    total = usage.get("totalCredits") or usage.get("total_credits")
    used = usage.get("usedCredits") or usage.get("used_credits")
    if isinstance(total, (int, float)) and isinstance(used, (int, float)):
        value = max(0.0, float(total) - float(used))
        return {"ok": True, "supported": True, "remaining": value,
                "unit": "credit", "label": f"{value:g} / {float(total):g} Credits"}
    return {"ok": False, "supported": True,
            "detail": "上游没返回可识别的额度字段（可能该账号未开通额度）"}


def _query_trae(account: Any) -> dict[str, Any]:
    """TRAE 的额度 = **真实积分余额**（2026-12-01 用户纠正）。

    ## 🔴 之前读错了东西

    早先这里用签到状态里的 `credits + extra_credits` 当积分显示 ——
    那是「**签到一次能拿多少**」，不是「**账上现在有多少**」。

    用户拿 xdpool 截图对比：真实积分是 `0` / `177.22` / `2194.73`，
    而我们三个号都显示「200 积分」。**这不是精度问题，是读错了对象。**

    正确来源是 `trae_sender.fetch_credit_balance()`
    （`POST /trae/api/v2/pay/ide_user_ent_usage` → `user_entitlement_pack_list`），
    把每个额度包的 `credits_limit - credits_amount` 相加。

    签到状态仍然要查 —— 但只用于「今日已签/可签」这个提示，
    不再参与积分数字。
    """
    from trae_sender import fetch_checkin_status, fetch_credit_balance

    parts: list[str] = []

    # 1) 真实余额（主信息）
    balance = fetch_credit_balance(account)
    if balance.get("ok"):
        remaining = float(balance.get("total") or 0)
        packages = balance.get("packages") or []
        parts.append(f"{remaining:g} 积分")
        # 说清这笔钱由哪些包组成，用户能对上上游的"积分明细"
        active = [p for p in packages if float(p.get("remaining") or 0) > 0]
        if active:
            names = "、".join(str(p.get("name")) for p in active[:3])
            parts.append(names)
        elif packages:
            parts.append(f"{len(packages)} 个额度包均已用尽")
    else:
        remaining = 0.0
        parts.append("积分查询不到")

    # 2) 签到状态（只作提示，不参与数字）
    status = fetch_checkin_status(account)
    if status.get("ok"):
        if status.get("today_checked_in"):
            parts.append("今日已签")
        elif status.get("active"):
            parts.append("今日可签")
        streak = status.get("streak_days") or 0
        if streak:
            parts.append(f"连续 {streak} 天")

    return {
        "ok": balance.get("ok") or status.get("ok") or False,
        "supported": True,
        "remaining": float(remaining),
        "unit": "credit",
        "label": " · ".join(parts),
        "checked_in": bool(status.get("today_checked_in")),
    }


def _query_minimax(account: Any) -> dict[str, Any]:
    """`GET /minimax-cloud/api/v1/credit/details`。"""
    from minimax_sender import API_HOST

    session = _session()
    try:
        response = session.get(
            f"{API_HOST}/minimax-cloud/api/v1/credit/details",
            headers={"Authorization": f"Bearer {_token(account)}",
                     "Accept": "application/json"},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return {"ok": False, "supported": True,
                    "detail": f"HTTP {response.status_code}"}
        payload = response.json()
    finally:
        session.close()

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return {"ok": False, "supported": True, "detail": "响应缺少 data"}
    total = 0.0
    details = data.get("details")
    if isinstance(details, list):
        for entry in details:
            if isinstance(entry, dict) and isinstance(entry.get("remaining_amount"), (int, float)):
                total += float(entry["remaining_amount"])
    elif isinstance(data.get("total_count"), (int, float)):
        total = float(data["total_count"])
    else:
        return {"ok": False, "supported": True, "detail": "响应里没有额度字段"}
    return {"ok": True, "supported": True, "remaining": round(total, 2),
            "unit": "credit", "label": f"{round(total, 2)} 积分"}


def _query_loomy(account: Any) -> dict[str, Any]:
    """`GET /points/records?pageNo=1&pageSize=1&recordType=all`。

    返回里 `balance` 是永久积分、`dailyBalance` 是当日额度、
    `availableBalance` 是两者之和。三者都要能读到才给结论。
    """
    from loomy_sender import API_BASE, build_headers

    session = _session()
    try:
        response = session.get(
            f"{API_BASE}/points/records",
            headers={**build_headers(account), "Accept": "application/json"},
            params={"pageNo": 1, "pageSize": 1, "recordType": "all"},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return {"ok": False, "supported": True,
                    "detail": f"HTTP {response.status_code}"}
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "supported": True, "detail": f"{type(exc).__name__}"}
    finally:
        session.close()

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return {"ok": False, "supported": True, "detail": "响应缺少 data"}

    def num(key: str) -> float:
        value = data.get(key)
        return float(value) if isinstance(value, (int, float)) else 0.0

    permanent = num("balance")
    daily = num("dailyBalance")
    available = num("availableBalance") or (permanent + daily)
    return {
        "ok": True, "supported": True,
        "remaining": available, "unit": "credit",
        "label": f"{available:g} 积分（当日 {daily:g}）",
    }


def _query_lobsterai(account: Any) -> dict[str, Any]:
    """`GET /api/user/profile-summary` 里的积分字段。"""
    from lobsterai_sender import API_BASE, CLIENT_VERSION

    session = _session()
    try:
        response = session.get(
            f"{API_BASE}/api/user/profile-summary",
            headers={"Authorization": f"Bearer {_token(account)}",
                     "Accept": "application/json"},
            params={"clientVersion": CLIENT_VERSION},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return {"ok": False, "supported": True,
                    "detail": f"HTTP {response.status_code}"}
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "supported": True, "detail": f"{type(exc).__name__}"}
    finally:
        session.close()

    # 信封：{code:"000000", data:{...}}
    if isinstance(payload, dict) and payload.get("code") not in (None, "000000"):
        return {"ok": False, "supported": True,
                "detail": f"{payload.get('code')} {payload.get('desc') or ''}".strip()}
    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else {}
    for key in ("creditBalance", "credits", "balance", "points"):
        value = data.get(key)
        if isinstance(value, (int, float)):
            return {"ok": True, "supported": True,
                    "remaining": float(value), "unit": "credit",
                    "label": f"{float(value):g} 积分"}
    return {"ok": False, "supported": True,
            "detail": "响应里没有可识别的积分字段"}


def claim_quota(account: Any) -> dict[str, Any]:
    """领一次额度。

    返回 `{ok, supported, kind, message, credit}`。`kind` 取值：
    `claimed`（领到了）/ `already`（今天已领）/ `inactive`（无资格）/
    `failed`（失败）/ `unsupported`（渠道不支持）。

    🔴 **不支持就明说**，不要返回 `ok: true` ——
    那会让用户以为"点了就领到了"。
    """
    channel = str(getattr(account, "channel", "") or "")
    if not supports(channel, "claim"):
        return {
            "ok": False, "supported": False, "kind": "unsupported",
            "message": UNSUPPORTED_REASON.get(channel, "该渠道不支持自动领取"),
        }
    try:
        if channel in ("workbuddy", "buddy"):
            return _claim_buddy(account)
        if channel in ("qoder", "qodercn"):
            return _claim_qoder(account)
        if channel == "trae":
            # ✅ 能领：`api.trae.cn` + uid 派生头。之前判错，见模块文档。
            from trae_sender import claim_checkin

            outcome = claim_checkin(account)
            return {
                "ok": bool(outcome.get("ok")),
                "supported": True,
                "kind": str(outcome.get("kind") or "failed"),
                "credit": outcome.get("credit"),
                "message": str(outcome.get("message") or "")[:200],
            }
        if channel == "minimax":
            return _claim_minimax(account)
        # 2026-12-01 补全的渠道（实现在 `checkin.py`）。
        if channel == "lobsterai":
            import checkin

            return checkin.claim_lobsterai(account)
        if channel == "loomy":
            import checkin

            return checkin.claim_loomy(account)
        if channel == "raccoon":
            import checkin

            return checkin.claim_raccoon(account)
        if channel == "codearts":
            # 三跳签名（delivery → claim → confirm），实现在 `codearts_credits`。
            # 经 `checkin` 转发只是为了保持"渠道 → 领取实现"这条分派链单一。
            import checkin

            return checkin.claim_codearts(account)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕]
        return {"ok": False, "supported": True, "kind": "failed",
                "message": f"{type(exc).__name__}: {exc}"[:200]}
    return {"ok": False, "supported": False, "kind": "unsupported",
            "message": "该渠道不支持自动领取"}


def _claim_buddy(account: Any) -> dict[str, Any]:
    """`POST /v2/billing/meter/daily-checkin`。"""
    from buddy_sender import PRODUCTS

    product = PRODUCTS.get(str(account.channel)) or PRODUCTS["workbuddy"]
    session = _session()
    try:
        response = session.post(
            f"{product['endpoint']}/v2/billing/meter/daily-checkin",
            headers={"Authorization": f"Bearer {_token(account)}",
                     "Content-Type": "application/json"},
            json={},
            timeout=TIMEOUT,
        )
        payload = response.json()
    finally:
        session.close()

    if not isinstance(payload, dict):
        return {"ok": False, "supported": True, "kind": "failed",
                "message": "响应不是对象"}
    code = payload.get("code")
    message = str(payload.get("msg") or payload.get("message") or "")
    if code == 0:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        credit = data.get("credit")
        return {"ok": True, "supported": True, "kind": "claimed",
                "credit": credit,
                "message": f"已领取 {credit}" if credit is not None else "领取成功"}
    # 已领过 / 无资格都是"正常状态"，不该显示成错误。
    # 判据走 `checkin_rules`：带失败词的报文不算已签到（见该模块文档）。
    import checkin_rules

    text = f"{code} {message}"
    if checkin_rules.is_already_checkin_message(message):
        return {"ok": True, "supported": True, "kind": "already",
                "message": message or "今天已领过"}
    if any(marker in message for marker in ("资格", "结束", "活动未开启", "活动已过期")):
        return {"ok": True, "supported": True, "kind": "inactive",
                "message": message or "当前无领取资格"}
    return {"ok": False, "supported": True, "kind": "failed", "message": text}


def _claim_qoder(account: Any) -> dict[str, Any]:
    """Qoder 的活动领取（`me/campaigns` 里的 `CLAIM_BENEFIT`）。

    ✅ **2026-12-03 已实现**，实现在 `checkin.claim_qoder`。

    ## 🔴 这里曾经是个写死的失败

    早先这个函数体是：

        return {"ok": False, "kind": "failed",
                "message": "Qoder 的活动领取需要先查活动列表，当前版本未实现"}

    而 `checkin.claim_qoder` **早就写好了**（两跳 + 活动筛选 + 已领识别）——
    于是"实现存在但永远走不到"，用户点「一键领取」只会看到"当前版本未实现"。
    这正是用户报障「Qoder 国内版积分领取没有做好」的直接原因：
    不是缺功能，是**分派链断在最后一步**。

    教训：能力矩阵说 True、实现也有，但入口返回硬编码失败时，
    面板上看起来就是"没做"。**改能力表时必须回读入口函数体。**
    """
    import checkin

    return checkin.claim_qoder(account)


def _claim_minimax(account: Any) -> dict[str, Any]:
    """MiniMax 每日签到（实现在 `checkin.py`，这里只转发）。"""
    import checkin

    return checkin.claim_minimax(account)


__all__ = [
    "CLAIM_KIND",
    "QUOTA_SUPPORT",
    "UNSUPPORTED_REASON",
    "claim_kind_label",
    "claim_row_label",
    "claim_quota",
    "format_pack_quota",
    "query_quota",
    "supports",
]
