"""号池核心：账号存储 / 轮换 / 故障转移（纯逻辑，无网络）。

设计要点（每条都对应一个真实失败模式）：

1. **一个账号 = (channel, base_url, api_key) 三元组**，外加它支持的 `models` 列表。
   同一个上游可以挂多个账号，同一模型可以来自多个账号——这正是"多号池"的意义。
2. **按模型的可用账号集合**：请求 `model=X` 时，只从**声明了 X** 的账号里挑。
   没声明的账号不许接（否则拿 A 家的 key 打 B 家的模型，只会得到一个看不懂的 404）。
3. **轮换 = 优先级 + 最近最少使用**：同优先级里挑最久没用的那个（round-robin 的公平版），
   避免一个号被打爆、其它号闲着。
4. **故障转移**：某个账号失败（认证失效 / 限流 / 5xx）时**标记冷却**并试下一个；
   冷却到期自动恢复。冷却中的账号不参与挑选，但不会被删除——用户的凭据还在那里。
5. **失败不等于坏**：只有 `401/403`（凭据问题）才逐步升格为"需要用户处理"，
   限流与 5xx 只是临时冷却。把限流当坏号停掉，会让用户莫名少一半容量。

本模块**不做 I/O、不读环境**，存储由调用方把 dict 交进来/拿出去，便于单测与替换。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

#: 冷却时长（秒）。按失败类型分档：限流短、服务端错中等、凭据错长。
COOLDOWN_RATE_LIMIT = 30
COOLDOWN_SERVER = 60
COOLDOWN_AUTH = 900
#: 连续多少次凭据失败后标成"需要用户处理"。
AUTH_FAILURES_TO_BLOCK = 3


@dataclass
class Account:
    """一个上游账号。`api_key` 是凭据本体，**永不回显**（见 `public_view`）。"""

    id: str
    channel: str
    name: str
    base_url: str
    api_key: str
    models: list[str] = field(default_factory=list)
    #: **上游实际提供的全部模型**（`/v1/models` 拉到的）。
    #:
    #: 与 `models` 的分工：`models` 是"用户/插件**声明**这个号能接哪些"，用于路由；
    #: `discovered` 是"上游**真的**有哪些"，用于给用户挑。两者分开是因为上游往往有几十个
    #: 模型，全塞进路由会让一个号被莫名其妙地用于它没验证过的模型。
    discovered: list[str] = field(default_factory=list)
    #: `discovered` 的刷新时间戳（0 = 从没拉过）。
    discovered_at: float = 0.0
    #: 用户**关掉**的模型（v0.7）。存"禁用"而不是"启用"：上游目录天天变，
    #: 存启用列表会因为新模型没进列表而被误伤；存禁用则默认全开、只关用户明确不要的。
    disabled_models: list[str] = field(default_factory=list)
    #: 模型元数据（2026-12-01）：`{模型 id: {free, credits, context_window, image}}`。
    #:
    #: **为什么要存**：用户要知道"哪个免费""哪个能用"。
    #: - `free` 只在上游**明确**说免费时才为 True（buddy 的 `x0.00 credits`）；
    #:   其余渠道没有该字段，就**不写这个键**——不写不等于"免费"。
    #: - `credits` 保留上游原文（如 `x0.03 credits`），比一个裸数字更有说服力。
    #:
    #: 用 dict 索引模型 id，避免和 `discovered`（有序列表）语义混淆。
    model_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: 探测结论：`{模型 id: {state, detail, at}}`（`qoder_probe` 写的）。
    #: 面板据此**只展示能用的模型**，并给出"为什么不能用"。
    model_state: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: 最近一次查到的额度文案（如 `"1234 积分"`）。
    #:
    #: 只存**已格式化的显示串**，不存数字：各渠道单位不同（积分 / Credits /
    #: Token），存数字必然要在显示层再分一次单位，容易把 Token 当积分。
    #: 空串表示"没查到或该渠道不支持"，与"0 额度"是两件事。
    quota_label: str = ""
    #: 额度查询失败的原因（空 = 没失败或没查过）。
    #: 与 `quota_label` 分开存：失败不该把上次的数字抹掉，
    #: 但界面要能同时说清"这是旧数据 + 这次为什么没查到"。
    quota_error: str = ""
    #: 额度查询时间戳（0 = 从未查过）。
    quota_at: float = 0.0
    #: 越小越优先；同优先级按 last_used 轮换。
    priority: int = 100
    enabled: bool = True
    #: 冷却到期时间戳（0 = 不在冷却）。
    cooldown_until: float = 0.0
    #: 冷却原因（给用户看的）。
    cooldown_reason: str = ""
    model_cooldowns: dict[str, float] = field(default_factory=dict)
    #: 连续凭据失败次数；达到阈值后标 blocked，需要用户换 key。
    auth_failures: int = 0
    blocked: bool = False
    #: 最近一次使用时间（轮换依据）。
    last_used: float = 0.0
    #: 累计成功/失败次数（给面板看，不参与决策）。
    ok_count: int = 0
    fail_count: int = 0
    #: 凭据形态（`aksk` / `bearer` / `cookie` / `session` / 空 = 手工加的通用上游）。
    #:
    #: 为什么要存它：`api_key` 只是一个字符串，**看不出**它是 Bearer token 还是整段
    #: Cookie。没有这个标记，面板只能说"配了 key"，用户以为能聊天，实际把 Cookie 当
    #: Bearer 发出去必然 401（2026-12-01 交接 P1-2 指出的"保存成功 ≠ 可聊天"）。
    credential_kind: str = ""
    #: 登录得到凭据的**完整快照**（含 refresh_token 等主 key 之外的部分）。
    #:
    #: 🔴 这里**有秘密**，`public_view` 必须整块抹掉，只透出"有没有 refresh"。
    #: 为什么要留全量：适配器可能返回 access_token + refresh_token + uid；只把主 token
    #: 塞进 `api_key` 会让 refresh_token 当场蒸发——等 access_token 过期，账号就废了，
    #: 而这属于"登录成功但数据丢了"的同一类缺陷（P0-1）。
    credential_meta: dict[str, Any] = field(default_factory=dict)

    def public_view(self) -> dict[str, Any]:
        """对外的视图：**抹掉 api_key 与凭据快照**，只给"配没配"这个事实。"""
        data = asdict(self)
        key = data.pop("api_key", "")
        meta = data.pop("credential_meta", {}) or {}
        data["has_key"] = bool(key)
        # 只透出"有没有可续期的 refresh token"，不透出它的值、也不透出其它字段名。
        data["has_refresh"] = bool(meta.get("refresh_token"))
        return data

    def available(self, now: float, model: str = "") -> bool:
        return (
            self.enabled
            and not self.blocked
            and self.cooldown_until <= now
            and self.model_cooldowns.get(model, 0.0) <= now
        )

    def model_ids(self) -> list[str]:
        if self.channel == "trae" and self.discovered_at > 0:
            return self.discovered
        return list(dict.fromkeys([*self.models, *self.discovered]))

    def supports(self, model: str) -> bool:
        """这个号能不能接 `model`。

        **声明过的算，上游实际提供过的也算**（v0.6）：
        用户加号时往往只知道 base_url 和 key，让 ta 手抄几十个模型名不现实。
        既然刷新已经把上游的目录拉回来了，就该能用——否则"拉到了但选不了"。

        没声明也没发现过的模型仍然拒绝：那才是真不知道能不能接。
        """
        if model in self.disabled_models:
            return False
        return model in self.model_ids()


def new_account(
    *,
    channel: str,
    name: str,
    base_url: str,
    api_key: str,
    models: list[str],
    priority: int = 100,
) -> Account:
    return Account(
        id=uuid.uuid4().hex[:12],
        channel=channel.strip(),
        name=name.strip() or channel.strip(),
        base_url=base_url.strip().rstrip("/"),
        api_key=api_key.strip(),
        models=[m.strip() for m in models if m and m.strip()],
        priority=priority,
    )


def all_models(accounts: list[Account]) -> list[str]:
    """**全部已知模型**：每个账号 `declared ∪ discovered` 的并集。

    与 `catalog()` 的区别：`catalog()` 只算**声明过的**（用于 `/v1/models` 与路由），
    这里算**上游真实提供的**（用于给用户在面板上挑）。

    为什么必须分开：上游动辄几十个模型，全部塞进路由会让某个号被用于它没验证过的模型；
    但用户在界面上需要看到全量才能"一次挑好"。
    """
    seen: list[str] = []
    for account in accounts:
        for model in account.model_ids():
            if model and model not in seen:
                seen.append(model)
    return seen


def models_by_channel(accounts: list[Account]) -> dict[str, list[str]]:
    """渠道 → 该渠道下所有模型（面板按渠道分组展示用）。"""
    grouped: dict[str, list[str]] = {}
    for account in accounts:
        bucket = grouped.setdefault(account.channel or "未分类", [])
        for model in account.model_ids():
            if model and model not in bucket:
                bucket.append(model)
    return grouped


def set_model_enabled(account: Account, model: str, enabled: bool) -> None:
    """开启/关闭某个模型（v0.7 模型卡上的开关）。

    存"禁用"而不是"启用"：上游目录天天变，存启用列表会让新模型因不在列表里而失效；
    存禁用则默认全开，只关用户明确不要的那些。
    """
    disabled = [m for m in account.disabled_models if m != model]
    if not enabled:
        disabled.append(model)
    account.disabled_models = disabled


def enabled_models(account: Account) -> list[str]:
    """该号当前**启用**的模型（声明 + 发现，去掉禁用的）。"""
    return [
        m for m in account.model_ids()
        if m not in account.disabled_models
    ]


# ══ 模型显示名与可见性：唯一实现点 ═════════════════════════════════════════
#
# ## 🔴 为什么必须有这一层（2026-12-03 用户报障）
#
# 用户截图里 Qoder 国际版列出了 `auto` / `ultimate` / `smodel` / `dmodel` 一堆
# **内部代号**，而他明明只勾选了 `DeepSeek-Flash`。两件事同时错：
#
# 1. **显示名没用上游给的**：`model_meta["dfmodel"]["name"]` 本来就是
#    `DeepSeek-Flash`，但 `routing_groups` / `_model_card` 直接把 `model`
#    （id）塞进了 `title`，于是界面上全是代号。
# 2. **已停用 / 未勾选的模型照样列出来**：`routing_groups` 遍历的是
#    `ready_models`（"有账号且账号可用"），**完全没看 `disabled_models`**。
#
# 教训不是"把某一行的 `title` 改一下"，而是**显示名与可见性必须只有一个
# 实现点**：任何新面板、新接口、新渠道只要走这几个函数就自动正确；
# 绕过它们自己拼 `title = model` 的地方，必然复发。


def model_display_name(account: Account | None, model_id: str) -> str:
    """单个账号视角的显示名。

    优先级：`model_meta[id]["name"]`（上游给人看的名） → `id`。

    上游的 id 常是内部代号（`smodel` / `dfmodel` / `hy4flash`），
    `name` 才是厂家真名（`Sonus` / `DeepSeek-Flash`）。但也有些渠道的 id
    本身就是真名（`dall-e-3`、`deepseek-v4.1-flash`），所以取不到就退回 id——
    **不能因为"没有 name"就把模型藏起来**。
    """
    if account is not None:
        info = (account.model_meta or {}).get(model_id)
        if isinstance(info, dict):
            name = str(info.get("name") or "").strip()
            if name:
                return name
    return str(model_id or "").strip()


def resolve_model_label(accounts: list[Account], model_id: str) -> str:
    """**跨账号**解析显示名：谁有 name 就用谁的。

    为什么不能只看一个账号：模型卡是"这个模型"级别的，而名字存在
    **每个账号各自的 `model_meta`** 里。同一个 `dfmodel` 在 A 号有
    `DeepSeek-Flash`、在 B 号还没拉到元数据（`{}`），
    按第一个账号取名就会随机退回 id —— 用户刷新一次名字就变了。
    """
    for account in accounts:
        name = model_display_name(account, model_id)
        if name and name != model_id:
            return name
    return str(model_id or "").strip()


def model_is_enabled(accounts: list[Account], channel: str,
                     model_id: str) -> bool:
    """该模型在某渠道下**是否还应该展示**。

    规则与 `_channel_model_group` 的"已停用"判定同源：
    **该渠道所有持有此模型的账号都停用了它**才算停用。
    只要有一个号没停用，模型就还能用——否则用户会以为不能用了。

    🔴 `disabled_models` 是**唯一**的停用真源。任何"可用模型列表"
    都必须过这一关，否则用户取消勾选的模型会继续出现
    （本次报障的第 2 个现象）。
    """
    holders = [
        a for a in accounts
        if a.channel == channel and model_id in a.model_ids()
    ]
    if not holders:
        return False
    return not all(model_id in a.disabled_models for a in holders)


def model_visible_everywhere(accounts: list[Account], model_id: str) -> bool:
    """该模型在**任一**渠道还有启用的账号 → 全局可见。

    用于 `routing_groups` 这类"模型 → 哪些号能接"的视图：
    只要还有一家没关它，这个模型就该出现。
    """
    channels = {
        a.channel for a in accounts
        if model_id in a.model_ids()
    }
    if not channels:
        return False
    return any(model_is_enabled(accounts, ch, model_id) for ch in channels)


def mark_discovered(account: Account, models: list[str], now: float | None = None,
                    meta: dict[str, dict[str, Any]] | None = None) -> None:
    """记下一次上游模型拉取结果。拉空**不清空**旧值：上游偶发返回空不该让用户丢掉目录。

    `meta` 是模型元数据（`{id: {free, credits, ...}}`），有就一起写。
    🔴 `free` **只在上游明确说免费时才为 True**——其余情况根本不写这个键，
    不能把"没数据"当成"免费"（那会让用户以为随便用）。
    """
    if account.channel == "trae":
        account.discovered = [m for m in dict.fromkeys(models) if m]
        account.discovered_at = time.time() if now is None else now
        account.model_meta = meta or {}
    elif models:
        account.discovered = [m for m in dict.fromkeys(models) if m]
        account.discovered_at = time.time() if now is None else now
        if meta:
            # 合并而不是覆盖：上游某次没给某模型的元数据，不该把已有结论抹掉。
            # 粒度是**每个模型的字段级合并**——整条替换会把上次的 `free` 冲掉
            # （`{free: true}` 被 `{credits: x0.00}` 整个换掉）。
            merged = dict(account.model_meta)
            for model_id, info in meta.items():
                if not isinstance(info, dict):
                    continue
                key = str(model_id)
                previous = merged.get(key)
                merged[key] = (
                    {**previous, **info} if isinstance(previous, dict) else dict(info)
                )
            account.model_meta = merged


def catalog(accounts: list[Account]) -> list[str]:
    """所有账号声明过的模型并集（`/v1/models` 返回它）。"""
    seen: list[str] = []
    for account in accounts:
        for model in account.model_ids() if account.channel == "trae" else account.models:
            if model not in seen:
                seen.append(model)
    return seen


def credential_rank(account: Account, now: float | None = None) -> int:
    """0 = 健康，1 = 凭据已不可用（本地过期 / 续期被拒 / 鉴权失败过）。

    2026-12-18：`candidates()` 原先只看 `(priority, last_used)`，
    死号的 15 分钟冷却一过就会重新排到有效号前面，聊天又撞出「访问令牌被拒绝」。
    这里让健康号永远优先；全部不健康时仍保留旧顺序兜底。
    """
    stamp = time.time() if now is None else now
    meta = getattr(account, "credential_meta", None) or {}
    if meta.get("refresh_rejected") or int(getattr(account, "auth_failures", 0) or 0) > 0:
        return 1
    try:
        from credential_health import parse_expiry

        expiry = parse_expiry(meta.get("expires_at"))
    except (ImportError, TypeError, ValueError):
        expiry = 0.0
    if expiry > 0 and expiry <= stamp:
        return 1
    return 0


def candidates(accounts: list[Account], model: str, now: float | None = None) -> list[Account]:
    """能接 `model` 的账号，按「凭据健康 → 优先级 → 最久未用」排好序。

    - 只算**声明了这个模型**的账号：拿 A 家 key 打 B 家模型只会得到看不懂的 404。
    - 冷却中 / 已停用 / 已 block 的跳过。
    - 本地过期 / `refresh_rejected` / 有过鉴权失败的号排到所有健康号之后
      （没有健康号时仍可兜底）。
    - 排序稳定：同优先级里 `last_used` 小的在前（round-robin 的公平版）。
    """
    stamp = time.time() if now is None else now
    usable = [a for a in accounts if a.supports(model) and a.available(stamp, model)]
    usable.sort(key=lambda a: (credential_rank(a, stamp), a.priority, a.last_used, a.id))
    return usable


def pick(accounts: list[Account], model: str, now: float | None = None) -> Account | None:
    """挑第一个可用账号；没有就 None（调用方据此回 503 而不是崩）。"""
    ordered = candidates(accounts, model, now)
    return ordered[0] if ordered else None


def mark_used(account: Account, now: float | None = None) -> None:
    account.last_used = time.time() if now is None else now
    account.ok_count += 1


def mark_failure(account: Account, *, status: int | None, now: float | None = None,
                 model: str = "", transient_cooldown: int = COOLDOWN_SERVER) -> None:
    """记录一次失败并决定冷却多久。

    🔴 **失败不等于坏**：只把 401/403 当凭据问题逐步升格；限流与 5xx 只是临时冷却。
    把限流当坏号永久停掉，会让用户莫名少一半容量。
    """
    stamp = time.time() if now is None else now
    account.fail_count += 1
    if status in (401, 403):
        account.auth_failures += 1
        account.cooldown_until = stamp + COOLDOWN_AUTH
        account.cooldown_reason = f"凭据无效（HTTP {status}）"
        if account.auth_failures >= AUTH_FAILURES_TO_BLOCK:
            account.blocked = True
            account.cooldown_reason = f"凭据连续失败 {account.auth_failures} 次，请更换 key"
        return
    if status == 429:
        if model:
            deadline = stamp + COOLDOWN_RATE_LIMIT
            account.model_cooldowns[model] = max(account.model_cooldowns.get(model, 0.0), deadline)
            return
        account.cooldown_until = stamp + COOLDOWN_RATE_LIMIT
        account.cooldown_reason = "上游限流（429）"
        return
    if status is not None and 400 <= status < 500:
        # 请求级拒绝（如 400/11115 prompt too long、参数错）：换号也会得到同样结果，
        # 冷却账号只会把一次可诊断的请求错误放大成整池 503。2026-12-07 实测：
        # 3.3 MB 模板清单触发 400 后两个号各冷却 60 s，后续重试全撞
        # 「账号都在冷却」，真正的上游原因被埋掉。只记失败数，不进冷却。
        account.cooldown_reason = f"上游拒绝请求（{status}）"
        return
    # 5xx / 网络错误 / 未知：中等冷却，不算凭据问题。
    if transient_cooldown >= 0:
        deadline = stamp + (transient_cooldown or COOLDOWN_SERVER)
        if deadline > account.cooldown_until:
            account.cooldown_until = deadline
            account.cooldown_reason = f"上游异常（{status if status is not None else 'network'}）"


def clear_auth_failure(account: Account) -> None:
    auth_cooldown = account.auth_failures > 0 or account.cooldown_reason.startswith("凭据无效")
    account.blocked = False
    account.auth_failures = 0
    if auth_cooldown:
        account.cooldown_until = 0.0
        account.cooldown_reason = ""


def mark_success(account: Account, now: float | None = None, *, model: str = "") -> None:
    """成功后清掉冷却与凭据失败计数（恢复正常容量）。"""
    mark_used(account, now)
    account.cooldown_until = 0.0
    account.cooldown_reason = ""
    account.auth_failures = 0
    if model:
        account.model_cooldowns.pop(model, None)


def to_dict(accounts: list[Account]) -> list[dict[str, Any]]:
    return [asdict(a) for a in accounts]


def from_dict(rows: list[dict[str, Any]]) -> list[Account]:
    """从持久化恢复；**容错**：单条坏数据跳过，不整体失败（否则一次手改就让插件起不来）。"""
    out: list[Account] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            out.append(Account(
                id=str(row.get("id") or uuid.uuid4().hex[:12]),
                channel=str(row.get("channel") or ""),
                name=str(row.get("name") or ""),
                base_url=str(row.get("base_url") or ""),
                api_key=str(row.get("api_key") or ""),
                models=[str(m) for m in (row.get("models") or []) if str(m).strip()],
                discovered=[str(m) for m in (row.get("discovered") or []) if str(m).strip()],
                disabled_models=[
                    str(m) for m in (row.get("disabled_models") or []) if str(m).strip()
                ],
                discovered_at=float(row.get("discovered_at") or 0.0),
                # 模型元数据与探测结论：容错读，坏数据跳过（不能让一条脏数据崩掉整池）。
                model_meta={
                    str(k): dict(v) for k, v in (row.get("model_meta") or {}).items()
                    if isinstance(v, dict)
                } if isinstance(row.get("model_meta"), dict) else {},
                model_state={
                    str(k): dict(v) for k, v in (row.get("model_state") or {}).items()
                    if isinstance(v, dict)
                } if isinstance(row.get("model_state"), dict) else {},
                quota_label=str(row.get("quota_label") or ""),
                quota_error=str(row.get("quota_error") or ""),
                quota_at=float(row.get("quota_at") or 0.0),
                # priority=0 是合法值（最高优先），不能写成 `or 100`——`or` 会把 0 吃成 100。
                priority=int(row["priority"]) if row.get("priority") is not None else 100,
                enabled=bool(row.get("enabled", True)),
                cooldown_until=float(row.get("cooldown_until") or 0.0),
                cooldown_reason=str(row.get("cooldown_reason") or ""),
                model_cooldowns={
                    m: float(until) for m, until in row["model_cooldowns"].items()
                    if isinstance(until, (int, float)) and 0 < until < float("inf")
                } if isinstance(row.get("model_cooldowns"), dict) else {},
                auth_failures=int(row.get("auth_failures") or 0),
                blocked=bool(row.get("blocked", False)),
                last_used=float(row.get("last_used") or 0.0),
                ok_count=int(row.get("ok_count") or 0),
                fail_count=int(row.get("fail_count") or 0),
                credential_kind=str(row.get("credential_kind") or ""),
                credential_meta=(
                    dict(row["credential_meta"])
                    if isinstance(row.get("credential_meta"), dict) else {}
                ),
            ))
        except (TypeError, ValueError):
            continue
    return out
