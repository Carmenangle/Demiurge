"""各渠道的每日签到 / 领取额度（2026-12-01 补全）。

## 用户问「其他客户端的签到呢都做好了吗」——答案是：还差 5 个

xdpool 里的领取实现一共 **6 个**（不含 ZCode 那种要验证码的）：

| 渠道 | 端点 | 性质 |
|---|---|---|
| trae | `api.trae.cn/.../checkin_credits/claim` | 每日签到 ✅ 已做 |
| **minimax** | `/minimax-cloud/api/v1/signin/claim` | 每日签到 |
| **workbuddy/buddy** | `/v2/billing/meter/daily-checkin` | 每日签到 ✅ 已做 |
| **lobsterai** | `/api/client-activities/slot` → `check_in` | 每日签到（两跳）|
| **qoder** | `me/campaigns` → `CLAIM_BENEFIT` | 活动领取（两跳）|
| **loomy** | `/points/first-login` | **首次登录额度**（每日重置）|
| **raccoon** | `/login/points/grant` | **登录奖励**（每号一次）|
| **codearts** | `/v1/ops/claim` + `confirm` | 活动领取（华为签名）|

注意后三个**不是"每日签到"**：
- Loomy 是"每日额度初始化"（`alreadyProcessed` 表示今天已初始化）；
- Raccoon 是**每号一次性**的桌面端登录奖励；
- CodeArts 要先查活动列表再领，还要 confirm 一次。

文案上不能一律写"今日已签到"——那会让用户以为每天都有。
"""
from __future__ import annotations

import secrets
from typing import Any

import requests

TIMEOUT = 25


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


def _ok(kind: str, message: str, credit: Any = None, **extra: Any) -> dict[str, Any]:
    """构造一个「成功但可能没领到东西」的结论。

    `already` / `inactive` 都是**正常状态**，不是错误——
    显示成红色报错会让用户以为功能坏了。
    """
    result: dict[str, Any] = {
        "ok": kind in ("claimed", "already", "inactive"),
        "kind": kind,
        "message": message,
    }
    if credit is not None:
        result["credit"] = credit
    result.update(extra)
    return result


def _fail(message: str, code: Any = None) -> dict[str, Any]:
    return {"ok": False, "kind": "failed", "message": message, "code": code}


# ══ MiniMax 每日签到 ═══════════════════════════════════════════════════════

def claim_minimax(account: Any) -> dict[str, Any]:
    """`POST /minimax-cloud/api/v1/signin/claim`。

    上游形状：`{code: 0, data: {points}}`。
    """
    from minimax_sender import API_HOST

    session = _session()
    try:
        response = session.post(
            f"{API_HOST}/minimax-cloud/api/v1/signin/claim",
            headers={"Authorization": f"Bearer {_token(account)}",
                     "Content-Type": "application/json"},
            json={},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return _fail(f"HTTP {response.status_code}: {response.text[:120]}")
        payload = response.json()
    except requests.RequestException as exc:
        return _fail(f"网络错误：{exc}")
    except ValueError:
        return _fail("响应不是 JSON")
    finally:
        session.close()

    if not isinstance(payload, dict):
        return _fail("响应不是对象")
    code = payload.get("code")
    message = str(payload.get("msg") or payload.get("message") or "")
    if code == 0:
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        points = data.get("points") or data.get("credit")
        return _ok("claimed",
                   f"已领取 {points}" if points else "领取成功", credit=points)
    # 已领 / 无资格都是正常状态。
    # 判据走 `checkin_rules`：带失败词的报文不算已签到（见该模块文档）。
    import checkin_rules

    if checkin_rules.is_already_checkin_message(message):
        return _ok("already", message or "今天已签到")
    if "资格" in message or "结束" in message:
        return _ok("inactive", message or "当前无领取资格")
    if code is None:
        return _fail(message or "MiniMax 没有返回可识别的签到结果，未确认领到积分")
    return _fail(f"{code} {message}".strip(), code)


# ══ LobsterAI 每日签到（两跳：查活动槽 → 领） ═════════════════════════════

def claim_lobsterai(account: Any) -> dict[str, Any]:
    """`/api/client-activities/slot` → `/{code}/actions/check_in`。

    两跳都必要：
    1. 先问"现在有可用活动槽吗"（`slotState == "available"`）；
    2. 再用 `activityCode` + `configRevision` 领取。

    `idempotencyKey` 是客户端幂等键，服务端据此去重 ——
    重复提交不会重复发放，但每次都要给一个新 uuid。
    """
    from lobsterai_sender import API_BASE, CHAT_PATH  # noqa: F401
    from lobsterai_sender import CLIENT_VERSION

    token = _token(account)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    session = _session()
    try:
        # 第一跳：活动槽
        slot_response = session.get(
            f"{API_BASE}/api/client-activities/slot",
            headers=headers,
            params={"clientVersion": CLIENT_VERSION},
            timeout=TIMEOUT,
        )
        if slot_response.status_code >= 400:
            return _fail(f"活动槽查询失败：HTTP {slot_response.status_code}")
        slot_body = slot_response.json()
        slot = _lobsterai_unwrap(slot_body)
        if not isinstance(slot, dict):
            return _fail("活动槽响应结构异常")

        if str(slot.get("slotState") or "") != "available":
            return _ok("inactive",
                       f"当前无可用活动（slotState={slot.get('slotState')}）")

        activity_code = str(slot.get("activityCode") or "")
        if not activity_code:
            return _fail("活动槽缺少 activityCode")

        # 第二跳：领取
        claims = secrets.token_hex(16)
        claim_response = session.post(
            f"{API_BASE}/api/client-activities/{activity_code}/actions/check_in",
            headers=headers,
            json={
                "configRevision": slot.get("configRevision"),
                "idempotencyKey": claims,
                "payload": {},
            },
            timeout=TIMEOUT,
        )
        if claim_response.status_code >= 400:
            return _fail(f"签到失败：HTTP {claim_response.status_code}")
        claim_body = claim_response.json()
    except requests.RequestException as exc:
        return _fail(f"网络错误：{exc}")
    except ValueError:
        return _fail("响应不是 JSON")
    finally:
        session.close()

    data = _lobsterai_unwrap(claim_body)
    if not isinstance(data, dict):
        return _fail("签到响应结构异常")
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    credit = None
    for key in ("creditsGranted", "rewardCredits", "credits"):
        if isinstance(result.get(key), (int, float)):
            credit = result[key]
            break
    message = str(result.get("message") or "")
    return _ok("claimed",
               message or (f"已领取 {credit}" if credit else "签到成功"),
               credit=credit)


def _lobsterai_unwrap(payload: Any) -> Any:
    """解 LobsterAI 的 `{code, desc, data}` 信封（`000000` 为成功）。"""
    if not isinstance(payload, dict):
        return None
    code = payload.get("code")
    if code is not None and str(code) != "000000":
        return None
    return payload.get("data", payload)


# ══ Qoder 活动领取（两跳：查活动 → 逐个领） ═══════════════════════════════

def claim_qoder(account: Any) -> dict[str, Any]:
    """`me/campaigns` → 对每个 `CLAIM_BENEFIT` 活动领取。

    ## 🔴 域名（2026-12-03 实测纠正）

    活动列表与领取都在 **openapi 域**，不是 auth 域：

    | 用途 | 国际版 | 国内版 |
    |---|---|---|
    | 登录（authBase） | `https://qoder.com` | `https://qoder.cn` |
    | **活动 / 领取 / 用量（openApiBase）** | `https://openapi.qoder.sh` | `https://openapi.qoder.com.cn` |

    这里原先写的是 auth 域，实测两个版本都回：

        HTTP 401 {"code":"UNAUTHORIZED","message":"missing cookie header"}

    「缺 cookie」看起来像"不该由脚本调用"，实际只是**打错了主机**——
    这与额度/续期犯过的是同一个错（见 `quota._query_qoder` 的注释）。
    改到 openapi 域后：列表 200，领取端点的假 id 探测回
    `400 FIELD_VALIDATION_FAILED`（端点存在，只是 id 无效）。

    ## 这个渠道的坑

    - 活动列表里的 `actionType == "CLAIM_BENEFIT"` 才是可领的，
      其它类型（`VIEW_DETAILS` 这类）不是；
    - `claimStatus == "CLAIMED"` 表示已领；
    - `claimStatus == "CLAIMABLE"` 才是可领**判据**——不能拿"不是 CLAIMED"
      当可领，那会把未来才开放的活动也塞进领取循环；
    - **活动每天 10:00（UTC+8）才刷新**，在那之前看到的是昨天那轮 ——
      此时点领取会"什么都领不到"，文案要说清而不是报错。
    """
    channel = str(getattr(account, "channel") or "")
    origin = ("https://openapi.qoder.com.cn" if channel == "qodercn"
              else "https://openapi.qoder.sh")
    # 桌面 app 身份（`'10'`）—— 服务端据此进入活动下发分支（对照 xdpool
    # `creditsHeaders`）。缺了它列表仍能读，但活动可能不下发。
    headers = {"Authorization": f"Bearer {_token(account)}",
               "Accept": "application/json",
               "User-Agent": "Qoder",
               "Cosy-ClientType": "10"}
    session = _session()
    try:
        response = session.get(f"{origin}/sash/api/v1/me/campaigns",
                               headers=headers, timeout=TIMEOUT)
        if response.status_code >= 400:
            return _fail(f"活动列表查询失败：HTTP {response.status_code}")
        payload = response.json()
    except requests.RequestException as exc:
        return _fail(f"网络错误：{exc}")
    except ValueError:
        return _fail("响应不是 JSON")
    finally:
        session.close()

    campaigns = _qoder_campaigns(payload)
    if campaigns is None:
        return _fail("活动列表结构异常")

    claimable = [
        row for row in campaigns
        if str(row.get("actionType") or "") == "CLAIM_BENEFIT"
        and str(row.get("claimStatus") or "").upper() == "CLAIMABLE"
        and row.get("campaignId")
    ]
    if not claimable:
        claimed_before = any(
            str(row.get("actionType") or "") == "CLAIM_BENEFIT"
            and str(row.get("claimStatus") or "").upper() == "CLAIMED"
            for row in campaigns
        )
        if claimed_before:
            # 未刷新与已领是两件事：10:00 前看到的是昨天那轮。
            return _ok("already", "今天已领取（或今日活动尚未刷新，每日 10:00 更新）")
        return _ok("inactive", "当前没有可领取的活动")

    total = 0.0
    claimed_count = 0
    already_count = 0
    first_error = ""
    for row in claimable:
        campaign_id = str(row["campaignId"])
        try:
            verdict = _qoder_claim_one(origin, headers, campaign_id)
        except requests.RequestException as exc:
            verdict = _fail(f"网络错误：{exc}")
        kind = str(verdict.get("kind") or "")
        if kind == "claimed":
            claimed_count += 1
            credit = verdict.get("credit")
            if isinstance(credit, (int, float)):
                total += float(credit)
        elif kind == "already":
            # 🔴 `already` 是**正常状态**，不是错误。
            # 早先它落进 `first_error` 分支，于是"今天已领"被当成失败报出来
            # （`_ok` 给了 `ok=True`，`_fail` 又把它包成 `ok=False`）。
            already_count += 1
        elif not first_error:
            first_error = str(verdict.get("message") or "")

    if claimed_count:
        return _ok("claimed",
                   f"领取 {claimed_count} 个活动"
                   + (f"，共 {total:g}" if total else ""),
                   credit=total or None)
    if already_count and not first_error:
        return _ok("already", "今天已领取")
    if first_error:
        return _fail(first_error)
    return _ok("already", "今天已领取")


def _qoder_campaigns(payload: Any) -> list[dict[str, Any]] | None:
    """从响应里挖出活动数组（各版本字段名不同，宽松兼容）。"""
    if not isinstance(payload, dict):
        return None
    for key in ("campaigns", "data", "list"):
        value = payload.get(key)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, dict)]
        if isinstance(value, dict):
            inner = value.get("campaigns")
            if isinstance(inner, list):
                return [row for row in inner if isinstance(row, dict)]
    return None


def _qoder_claim_one(origin: str, headers: dict[str, str],
                     campaign_id: str) -> dict[str, Any]:
    """领一个活动。

    ## 🔴 HTTP 200 不等于领取成功

    对照 xdpool 的 `claimQoderCampaign`，真实响应体是：

    ```json
    {"status": "CLAIMED", "replayed": false, "benefit": {"amount": 100}}
    ```

    成功判据是 **`status == "CLAIMED"`**：
    - `replayed: true` → 今天已领过（正常状态，不是错误）；
    - `status` 存在但不是 `CLAIMED` → **领取未成功**，要如实报失败。

    早先这里只要 HTTP < 400 就当 `claimed`，于是"服务端拒绝但回了 200"
    会被显示成"领到了"——那正是最糟的一类谎报。
    """
    session = _session()
    try:
        response = session.post(
            f"{origin}/sash/api/v1/me/campaigns/{campaign_id}/claim",
            headers={**headers, "Content-Type": "application/json"},
            json={},
            timeout=TIMEOUT,
        )
        text = response.text or ""
        if response.status_code >= 400:
            return _fail(f"HTTP {response.status_code}: {text[:120]}")
        try:
            payload = response.json() if text.strip() else {}
        except ValueError:
            return _fail(f"领取响应不是 JSON：{text[:120]}")
    finally:
        session.close()

    if not isinstance(payload, dict):
        return _fail("响应不是对象")

    # 已领过：正常状态，不该显示成红色错误。
    if payload.get("replayed") is True:
        return _ok("already", "今天已领取")
    # 兼容老/新两种信封：业务错误码优先于 status。
    code = payload.get("code")
    message = str(payload.get("errorMessage") or payload.get("msg")
                  or payload.get("message") or "")
    if code not in (None, 0) or payload.get("errorCode"):
        import checkin_rules

        if checkin_rules.is_already_checkin_message(message):
            return _ok("already", message or "今天已领取")
        detail = f"{payload.get('errorCode') or code} {message}".strip()
        return _fail(detail or "领取失败")

    status = str(payload.get("status") or "").upper()
    benefit = payload.get("benefit")
    amount = None
    if isinstance(benefit, dict):
        raw_amount = benefit.get("amount")
        if isinstance(raw_amount, (int, float)):
            amount = raw_amount
        elif isinstance(raw_amount, str) and raw_amount.strip().isdigit():
            amount = float(raw_amount.strip())
    elif isinstance(payload.get("amount"), (int, float)):
        amount = payload["amount"]

    if status == "CLAIMED":
        return _ok("claimed", "领取成功",
                   credit=amount if amount else None)
    if status:
        # 有 status 但不是 CLAIMED：服务端明确说没领到。
        return _fail(f"领取未成功（status={status}）")
    # 既没 status 也没错误码：无法判定，按失败报，不谎报成功。
    return _fail(f"领取结果无法判定：{text.strip()[:120]}")


# ══ Loomy 每日额度初始化 ═══════════════════════════════════════════════════

def claim_loomy(account: Any) -> dict[str, Any]:
    """`POST /points/first-login`。

    ⚠️ 这**不是"每日签到"**，是"每日额度初始化"：
    成功后返回当天可用额度（`dailyQuota` - `dailyConsumed`），
    `alreadyProcessed: true` 表示今天已经初始化过。

    文案要写"今日额度已初始化"，不能写"已签到"——
    用户会以为是个可反复点的签到。
    """
    from loomy_sender import API_BASE, build_headers

    session = _session()
    try:
        response = session.post(
            f"{API_BASE}/points/first-login",
            headers=build_headers(account),
            json={},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return _fail(f"HTTP {response.status_code}: {response.text[:120]}")
        payload = response.json()
    except requests.RequestException as exc:
        return _fail(f"网络错误：{exc}")
    except ValueError:
        return _fail("响应不是 JSON")
    finally:
        session.close()

    # 信封：{code: "000000", data: {...}}
    if isinstance(payload, dict) and payload.get("code") not in (None, "000000"):
        return _fail(f"{payload.get('code')} {payload.get('desc') or ''}".strip())
    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else {}

    quota = data.get("dailyQuota")
    balance = data.get("dailyBalance")
    consumed = data.get("dailyConsumed")
    if data.get("alreadyProcessed") is True:
        detail = ""
        if isinstance(balance, (int, float)) and isinstance(quota, (int, float)):
            detail = f"（每日 {balance:g}/{quota:g}）"
        elif isinstance(quota, (int, float)):
            detail = f"（每日 {quota:g}）"
        return _ok("already", f"今日额度已初始化{detail}")
    granted = None
    if isinstance(quota, (int, float)):
        granted = max(0.0, float(quota) - (float(consumed) if isinstance(consumed, (int, float)) else 0.0))
    return _ok("claimed",
               f"今日额度已发放 {granted:g}" if granted is not None else "今日额度已发放",
               credit=granted)


# ══ Raccoon 登录奖励（每号一次，不是每日） ═════════════════════════════════

def claim_raccoon(account: Any) -> dict[str, Any]:
    """`POST /api/web/desktop/v1/login/points/grant`。

    ⚠️ 这是**每号一次性**的桌面端登录奖励，不是每日签到。
    已领过返回 `granted: false` —— 那是正常状态。
    """
    from raccoon_sender import API_BASE, build_headers

    session = _session()
    try:
        response = session.post(
            f"{API_BASE}/api/web/desktop/v1/login/points/grant",
            headers=build_headers(account),
            json={},
            timeout=TIMEOUT,
        )
        if response.status_code >= 400:
            return _fail(f"HTTP {response.status_code}: {response.text[:120]}")
        payload = response.json()
    except requests.RequestException as exc:
        return _fail(f"网络错误：{exc}")
    except ValueError:
        return _fail("响应不是 JSON")
    finally:
        session.close()

    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else {}
    if data.get("granted") is not True:
        # 注意文案：这是"一次性登录奖励"，不是"今天已签到"。
        return _ok("already", "该账号已领取过桌面端登录奖励（每号一次）")
    popup = data.get("popup") if isinstance(data.get("popup"), dict) else {}
    points = popup.get("points")
    return _ok("claimed",
               f"已领取 {points} 积分" if points else "领取成功",
               credit=points)


# ══ CodeArts 活动领取（华为签名，三跳） ═══════════════════════════════════

def claim_codearts(account: Any) -> dict[str, Any]:
    """CodeArts 活动领取：`delivery` → `claim` → `confirm`。

    ✅ **2026-12-03 已实现**，实现在 `codearts_credits.claim_quota`。

    早先这里返回「三跳华为云签名……当前版本尚未实现」，理由是
    "在没拿到可用凭据实测之前，写一套未验证的流程风险高于收益"。
    现在号池里就有真实 CodeArts 账号，协议照 xdpool 逐字段复刻，
    所以不再是"没做"，而是转发到真实现。

    保留这个函数是因为 `quota.claim_quota` 按渠道分派到这里，
    删掉会破坏那条分派链；它现在只是薄转发。
    """
    import codearts_credits

    return codearts_credits.claim_quota(account)
