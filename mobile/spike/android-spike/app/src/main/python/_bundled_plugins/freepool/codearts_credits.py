"""CodeArts 的积分查询与一键领取（华为云签名三跳）。

## 为什么单独一个模块

CodeArts 不是 OpenAI 兼容，也不是 Bearer：每个请求都要
`SDK-HMAC-SHA256` 签名（实现在 `codearts_models.sign_headers`）。
积分与领取因此不能走 `quota` 里那些"发个 Bearer GET"的分支。

用户诉求：

> codearts的一键领取没有做好

## 三跳流程（逐项对照 xdpool `codearts-credits.ts`）

```
1) GET  /snap-manager/v1/statistics/plugin            ← 账号是否积分计费 + 余额
2) GET  /v1/ops/delivery?channel=IDE                  ← 活动列表，找 type=USER_LOGIN
3) POST /v1/ops/claim    {campaignId, channel:"IDE"}  ← 领取，拿到 benefitId
4) POST /v1/ops/confirm  {campaignId}                 ← 确认到账
```

### 🔴 claim 之后必须 confirm

少了第 4 跳，额度**不会到账**——claim 只是"占位"，confirm 才真正入账。
这是最容易漏的一步（xdpool 的实现里 `benefitId` 非空才 confirm）。

### 🔴 "非积分计费账号"要提前拦

`statistics/plugin` 里有 `package.is_credit_package`。
Token 计费账号**不在积分活动范围内**，去打领取必然失败。
所以先判 `is_credit_package`，为假时直接回 `inactive` 并说清原因，
而不是让它去撞一个看不懂的上游错误。

### 🔴 `campaignId` 是**数字**

实测活动列表里 `campaignId: 1`（数字，不是字符串）。
用 `str()` 强转看起来无害，但拼进 JSON body 后类型就变了 ——
服务端回 `FIELD_VALIDATION_FAILED`，看不出是类型问题。
所以这里原样保留（`str` 只用做判空/日志）。
"""
from __future__ import annotations

from typing import Any

import requests

from codearts_models import SNAP_BUILTIN_URL  # noqa: F401  (保持与模型目录同源引用)

SNAP_BASE = "https://snap-access.cn-north-4.myhuaweicloud.com"
PACKAGE_INFO_PATH = "/snap-manager/v1/statistics/plugin"
OPS_DELIVERY_PATH = "/v1/ops/delivery"
OPS_CLAIM_PATH = "/v1/ops/claim"
OPS_CONFIRM_PATH = "/v1/ops/confirm"
OPS_CHANNEL = "IDE"
DAILY_LOGIN_TYPE = "USER_LOGIN"
#: 这三个状态都表示"已经领过了"，不是错误。
CLAIMED_STATUSES = ("CLAIMED", "CONFIRMED", "CONSUMED")
TIMEOUT = 30

#: `statistics/plugin` 的 `metrics[].name` → 给人看的名字。
CREDIT_METRIC_LABELS: dict[str, str] = {
    "usageTotalPackageCredit": "总积分包",
    "usageBasicPackageCredit": "基础积分包",
    "usageOnDemandPackageCredit": "按需积分包",
    "usageBonusPackageCredit": "赠送积分包",
}
TOTAL_CREDIT_METRIC = "usageTotalPackageCredit"

#: 多带这三个头但**不参与签名**（与 `codearts_models` 同一口径）。
SNAP_EXTRA_HEADERS = {"Agent-Type": "PromptCenter", "X-Language": "zh-cn"}


def _credential(account: Any) -> tuple[str, str, str]:
    meta = getattr(account, "credential_meta", None) or {}
    return (
        str(meta.get("access_key_id") or ""),
        str(meta.get("secret_access_key") or ""),
        str(meta.get("security_token") or ""),
    )


def _signed_request(method: str, url: str, account: Any,
                    body: bytes = b"",
                    extra: dict[str, str] | None = None) -> dict[str, Any]:
    """发一次签名请求，返回 `{ok, status, data, message}`。

    **永不抛异常**：调用方要的是"能不能领"，不是栈回溯。
    """
    from codearts_models import sign_headers

    ak, sk, token = _credential(account)
    if not (ak and sk):
        return {"ok": False, "status": 0,
                "message": "凭据里缺少 AK/SK（请从 DSH 凭据库导入 CodeArts 账号）"}
    try:
        headers = sign_headers(ak, sk, token, method, url, body, extra)
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 签名失败要能说清原因
        return {"ok": False, "status": 0,
                "message": f"签名失败：{type(exc).__name__}: {exc}"[:200]}
    headers.pop("host", None)
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.request(
            method, url, headers=headers,
            data=body if body else None, timeout=TIMEOUT,
        )
        status = response.status_code
        text = response.text or ""
    except requests.RequestException as exc:
        return {"ok": False, "status": 0, "message": f"网络错误：{exc}"[:200]}
    finally:
        session.close()

    try:
        payload: Any = response.json() if text.strip() else {}
    except ValueError:
        payload = None

    if status >= 400:
        detail = ""
        if isinstance(payload, dict):
            code = str(payload.get("error_code") or "")
            msg = str(payload.get("error_msg") or payload.get("message") or "")
            detail = " ".join(part for part in (code, msg) if part)
        if not detail:
            detail = " ".join(text.split())[:160]
        return {"ok": False, "status": status, "payload": payload,
                "message": f"HTTP {status}：{detail}" if detail else f"HTTP {status}"}
    if payload is None:
        return {"ok": False, "status": status,
                "message": f"响应不是 JSON：{' '.join(text.split())[:120]}"}

    # 信封：`{code, message, data}`。`code != 0` 是业务失败，
    # 但 HTTP 仍是 200 —— 只看状态码会把业务失败当成功。
    if isinstance(payload, dict) and isinstance(payload.get("code"), int) \
            and payload.get("code") != 0:
        message = str(payload.get("message") or payload.get("msg") or "")
        return {"ok": False, "status": status, "payload": payload,
                "code": payload.get("code"),
                "message": f"业务码 {payload.get('code')}：{message}".strip("：")}
    data = payload.get("data") if isinstance(payload, dict) else None
    return {
        "ok": True, "status": status, "payload": payload,
        "data": data if isinstance(data, dict) else (payload if isinstance(payload, dict) else {}),
    }


def _read_number(source: Any, key: str) -> float:
    """宽松读数字（上游有时把数字写成字符串）。"""
    if not isinstance(source, dict):
        return 0.0
    value = source.get(key)
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value.strip())
        except ValueError:
            return 0.0
    return 0.0


def _read_bool(source: Any, key: str) -> bool:
    if not isinstance(source, dict):
        return False
    value = source.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return False


def parse_credit_metrics(metrics: Any) -> dict[str, Any] | None:
    """从 `statistics/plugin` 的 `metrics[]` 里算积分余额。

    响应里一条 metric 长这样：

    ```json
    {"name": "usageTotalPackageCredit",
     "package_credit_amount": 1000, "package_credit_used": 800,
     "package_credit_remain": 200}
    ```

    `name` 不在 `CREDIT_METRIC_LABELS` 里的一律忽略 —— 那些是 Token 类指标，
    混进积分会被算成一个荒谬的数字。
    """
    if not isinstance(metrics, list):
        return None
    packages: list[dict[str, Any]] = []
    total_remain: float | None = None
    saw_any = False
    for item in metrics:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        label = CREDIT_METRIC_LABELS.get(name)
        if label is None:
            continue
        saw_any = True
        amount = _read_number(item, "package_credit_amount")
        used = _read_number(item, "package_credit_used")
        remain = _read_number(item, "package_credit_remain")
        if name == TOTAL_CREDIT_METRIC:
            total_remain = remain
        # 总量与余额都为 0 的包不展示（那是发过又用完的空壳）。
        if amount <= 0 and remain <= 0:
            continue
        packages.append({
            "name": label, "total": amount, "used": used, "remaining": remain,
        })
    if not saw_any:
        return None
    if total_remain is None:
        total_remain = sum(pkg["remaining"] for pkg in packages)
    return {"total": round(total_remain, 2), "packages": packages}


def query_quota(account: Any) -> dict[str, Any]:
    """查 CodeArts 的积分。返回 `{ok, supported, remaining, unit, label, detail}`。"""
    url = f"{SNAP_BASE}{PACKAGE_INFO_PATH}"
    result = _signed_request("GET", url, account)
    if not result.get("ok"):
        return {"ok": False, "supported": True,
                "detail": str(result.get("message") or "查询失败")[:160]}
    data = result.get("data") or {}
    package = data.get("package") if isinstance(data, dict) else None
    package = package if isinstance(package, dict) else {}

    is_credit = _read_bool(package, "is_credit_package")
    is_token = _read_bool(package, "is_token_package")
    credit = parse_credit_metrics(data.get("metrics") if isinstance(data, dict) else None)

    if not is_credit:
        # Token 计费账号不在积分活动范围：如实说清，不给一个假的 0。
        reason = ("Token 计费账号，不在积分范围" if is_token
                  else "非积分计费账号，不在积分范围")
        return {"ok": False, "supported": True, "detail": reason}

    if credit is None:
        return {"ok": False, "supported": True,
                "detail": "上游没返回积分指标（可能该账号未开通积分包）"}

    remaining = float(credit["total"])
    label = f"{remaining:g} 积分"
    packages = credit.get("packages") or []
    active = [pkg for pkg in packages if float(pkg.get("remaining") or 0) > 0]
    if active:
        names = "、".join(str(pkg["name"]) for pkg in active[:3])
        label += f" · {names}"
    elif packages:
        label += f" · {len(packages)} 个积分包均已用尽"
    return {"ok": True, "supported": True, "remaining": remaining,
            "unit": "credit", "label": label}


def parse_activities(items: Any) -> list[dict[str, Any]]:
    """把 `ops/delivery` 的 `items[]` 归一成活动列表。"""
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # 🔴 campaignId 实测是**数字**；原样保留，别强转字符串。
        campaign_id = item.get("campaignId")
        if isinstance(campaign_id, bool) or not isinstance(campaign_id, (int, str)):
            continue
        if str(campaign_id).strip() == "":
            continue
        out.append({
            "campaign_id": campaign_id,
            "type": str(item.get("type") or ""),
            "title": str(item.get("title") or ""),
            "claimable": _read_bool(item, "claimable"),
            "status": str(item.get("status") or ""),
            # 可领积分：实测字段名是 `benefitAmount`（1000）；另两个是兜底。
            "amount": (_read_number(item, "benefitAmount")
                       or _read_number(item, "amount")
                       or _read_number(item, "creditAmount")),
        })
    return out


def claim_quota(account: Any) -> dict[str, Any]:
    """领一次 CodeArts 每日登录积分（三跳 + confirm）。

    返回 `{ok, supported, kind, message, credit}`，`kind` 取值与
    `quota.claim_quota` 一致。
    """
    # 1) 先判计费类型：Token 账号不在活动范围，提前拦。
    info = _signed_request("GET", f"{SNAP_BASE}{PACKAGE_INFO_PATH}", account)
    if not info.get("ok"):
        return {"ok": False, "supported": True, "kind": "failed",
                "message": f"账户信息查询失败：{info.get('message')}"[:200]}
    package = (info.get("data") or {}).get("package")
    package = package if isinstance(package, dict) else {}
    if not _read_bool(package, "is_credit_package"):
        reason = ("Token 计费账号，不在积分活动范围"
                  if _read_bool(package, "is_token_package")
                  else "非积分计费账号，不在积分活动范围")
        return {"ok": False, "supported": True, "kind": "inactive",
                "message": reason}

    # 2) 查活动，找每日登录那一项。
    delivery = _signed_request(
        "GET", f"{SNAP_BASE}{OPS_DELIVERY_PATH}?channel={OPS_CHANNEL}",
        account, extra=SNAP_EXTRA_HEADERS,
    )
    if not delivery.get("ok"):
        return {"ok": False, "supported": True, "kind": "failed",
                "message": f"活动列表查询失败：{delivery.get('message')}"[:200]}
    activities = parse_activities((delivery.get("data") or {}).get("items"))
    activity = next((row for row in activities if row["type"] == DAILY_LOGIN_TYPE), None)
    if activity is None:
        return {"ok": False, "supported": True, "kind": "inactive",
                "message": "未找到每日登录活动"}
    if not activity["claimable"]:
        if activity["status"].upper() in CLAIMED_STATUSES:
            return {"ok": True, "supported": True, "kind": "already",
                    "message": "今天已领取"}
        return {"ok": False, "supported": True, "kind": "inactive",
                "message": f"当前不可领取（status={activity['status']}）"}

    # 3) claim：拿 benefitId。
    import json

    campaign_id = activity["campaign_id"]
    claim_body = json.dumps(
        {"campaignId": campaign_id, "channel": OPS_CHANNEL},
        separators=(",", ":"),
    ).encode("utf-8")
    claim = _signed_request("POST", f"{SNAP_BASE}{OPS_CLAIM_PATH}", account,
                            body=claim_body)
    if not claim.get("ok"):
        return {"ok": False, "supported": True, "kind": "failed",
                "message": f"领取失败：{claim.get('message')}"[:200]}
    claim_data = claim.get("data") or {}

    # 4) confirm：**到账靠这一步**，benefitId 非空才做（与 xdpool 一致）。
    benefit_id = claim_data.get("id") if isinstance(claim_data, dict) else None
    if benefit_id not in (None, ""):
        confirm_body = json.dumps({"campaignId": campaign_id},
                                  separators=(",", ":")).encode("utf-8")
        confirm = _signed_request("POST", f"{SNAP_BASE}{OPS_CONFIRM_PATH}", account,
                                  body=confirm_body)
        if not confirm.get("ok"):
            # 已经 claim 成功但 confirm 失败：额度大概率没到账，必须如实说。
            return {"ok": False, "supported": True, "kind": "failed",
                    "message": (f"已领取但确认失败（额度可能未到账）："
                                f"{confirm.get('message')}")[:200]}

    credit = 0.0
    for key in ("benefitAmount", "credit", "credits", "creditAmount", "amount"):
        value = _read_number(claim_data, key)
        if value:
            credit = value
            break
    if not credit:
        credit = float(activity.get("amount") or 0)
    return {
        "ok": True, "supported": True, "kind": "claimed",
        "credit": credit or None,
        "message": f"已领取 {credit:g} 积分" if credit else "领取成功",
    }


__all__ = [
    "CREDIT_METRIC_LABELS",
    "DAILY_LOGIN_TYPE",
    "PACKAGE_INFO_PATH",
    "claim_quota",
    "parse_activities",
    "parse_credit_metrics",
    "query_quota",
]
