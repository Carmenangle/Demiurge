"""FreePool 进程入口：HTTP 服务（网关面 + 管理面）。

启动：
    python serve.py [--port 18326] [--admin-key xxx]

行为约定：
- **默认只听 127.0.0.1**：这是本地插件网关，对外暴露等于把号池交出去。
- **管理面只接受回环来源**（纵深防御：即使被反代出去，也挡掉非本机管理请求）。
- **两类 key**：`admin-key`（管理面，命令行给，不落盘）、`gw_key`（Demiurge 调 /v1/*，
  首次启动生成并打印一次，存 state.json）。
- 上游 api_key **永不回显**（`pool.Account.public_view` 抹掉）。
"""
from __future__ import annotations

import argparse
import json
import re
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
from dataclasses import asdict, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway
import buddy_sender
import model_refresh
import checkin  # noqa: F401  早导入以便 quota 内部用
import credential_auto_refresh
import credential_health
import credential_store
import credentials
import pool
import quota
import routing
import trae_owner
import xdpool_sync
from adapters import codearts as codearts_mod
from adapters import buddy as buddy_mod
from adapters import doubao as doubao_mod
from adapters import cline as cline_mod
from adapters import lobsterai as lobsterai_mod
from adapters import loomy as loomy_mod
from adapters import raccoon as raccoon_mod
from adapters import paste as paste_mod
from adapters import zcode as zcode_mod
from adapters import minimax as minimax_mod
from adapters import qoder as qoder_mod
from adapters import list_models
from adapters import trae as trae_mod

_LOG = logging.getLogger("freepool")

STATE_FILE = Path(__file__).resolve().parent / "state.json"
DEFAULT_PORT = 18326
MAX_BODY = 8 * 1024 * 1024  # 8MB：足够放长上下文，又挡住明显异常的巨包


def _default_state_path() -> Path:
    """状态文件默认落点：**数据与代码分开**。

    优先级：`--state` > 环境变量 `FREEPOOL_STATE` > 插件目录下 `data/state.json`。

    🔴 **不能直接落在插件代码目录根上**（早期实现就是 `__file__/state.json`）：
    插件更新会覆盖/混杂用户数据，目录只读时写入还会静默失败。放 `data/` 子目录，
    这样"代码"与"数据"边界清楚，备份/迁移也只需拷 `data/`。
    """
    override = os.environ.get("FREEPOOL_STATE", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "data" / "state.json"


def _harden(path: Path) -> None:
    """把含凭据的文件收紧到"只有当前用户可读"。

    Windows 上 `os.chmod(0o600)` **不生效**（POSIX 位被 ACL 覆盖，实测仍是
    SYSTEM/Administrators FullControl），所以这里显式用 icacls 去掉继承、只留当前用户。
    失败只告警不抛——收紧不了也比让插件起不来强，但要留痕。
    """
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name != "nt":
        return
    try:
        user = os.environ.get("USERNAME") or ""
        if not user:
            return
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            check=False, capture_output=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _LOG.warning("收紧 %s 权限失败（文件仍含凭据，请自查）：%s", path, exc)


# ── 状态：号池 + 网关 key ─────────────────────────────────────────────────

class SaveError(RuntimeError):
    """号池写盘失败（磁盘占用 / 无权限 / 只读挂载）。

    🔴 单独一个异常类型是为了让 HTTP 层能把它转成**可读的 500**，
    而不是让异常穿透到 `BaseHTTPRequestHandler` 把连接直接掐掉
    （那样用户看到的是"点了没反应"，比报错更难查）。
    """


class Store:
    """号池持久化。写盘用 0600（含上游凭据，不能被别的用户读）。"""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.accounts: list[pool.Account] = []
        self.gw_key = ""
        self.routing_policy = routing.RoutingPolicy()
        self.scheduler = routing.Scheduler()
        self._renewing_accounts: set[str] = set()
        self._renewal_pending_save = False
        #: 上次自动/手动刷新模型目录的时间（0 = 从未）。
        #: 每日自动刷新靠它判断是否到期（见 `model_refresh.py`）。
        self.models_refreshed_at: float = 0.0
        #: 删除墓碑 `{xdpool_id: 删除时刻 ms}`（2026-12-01）。
        #: 用户要求「希望删除也能同步」——本端删掉的号，同步时也把对端删掉。
        #: 只存 id 与时间，**不含任何凭据**。
        self.xdpool_tombstones: dict[str, int] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            self.gw_key = secrets.token_hex(24)
            self.accounts = []
            self._save()
            _LOG.info("首次启动，已生成网关口令")
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            _LOG.error("state.json 读不了（%s），按空号池启动", exc)
            self.gw_key = secrets.token_hex(24)
            self.accounts = []
            # 🔴 **必须落盘**（2026-12-05 用户反复遇到 401「网关 key 无效」）。
            #
            # 早先这里只改内存、不写盘：进程一重启又生成一个新 key，
            # 而用户模型卡上存的是上一个 —— 于是**每次重启插件就 401**。
            # 实测本机历史里出现过 **54 个不同的 gw_key**，正是这个 bug 的证据。
            #
            # 写盘失败也不能吞：至少要让 key 在本次进程内是稳定的。
            try:
                self._save()
            except SaveError as save_exc:
                _LOG.error("state.json 损坏且无法写回新 key：%s", save_exc)
            return
        self.accounts = pool.from_dict(data.get("accounts") or [])
        routing_data = data.get("routing_policy")
        if isinstance(routing_data, dict):
            try:
                self.routing_policy = routing.RoutingPolicy.parse(routing_data)
            except ValueError:
                _LOG.warning("state.json 路由策略无效，使用默认值")
        existing_key = str(data.get("gw_key") or "")
        if existing_key:
            # 有就**永远沿用** —— 网关口令换了，用户卡上那个立刻失效。
            self.gw_key = existing_key
        else:
            self.gw_key = secrets.token_hex(24)
            # 🔴 缺 key 时补一个，并**立刻写回**，否则下次启动又是新的。
            # （同上：本轮实测 54 个不同 key 的根因。）
            _LOG.info("已补齐缺失的网关口令")
            try:
                self._save()
            except SaveError as save_exc:
                _LOG.error("补生成的网关 key 写回失败：%s", save_exc)
        try:
            self.models_refreshed_at = float(data.get("models_refreshed_at") or 0.0)
        except (TypeError, ValueError):
            self.models_refreshed_at = 0.0
        # 删除墓碑（2026-12-01 用户要求「希望删除也能同步」）：
        # `{xdpool_id: 删除时刻 ms}`。同步时据此从对端文件里删掉。
        tombstones = data.get("xdpool_tombstones")
        self.xdpool_tombstones: dict[str, int] = {}
        if isinstance(tombstones, dict):
            for key, value in tombstones.items():
                try:
                    self.xdpool_tombstones[str(key)] = int(value)
                except (TypeError, ValueError):
                    continue

    def _save(self) -> None:
        payload = {
            "gw_key": self.gw_key,
            "accounts": pool.to_dict(self.accounts),
            "routing_policy": asdict(self.routing_policy),
            # 每日模型刷新的到期判断依据（不写进去会每次启动都重刷）。
            "models_refreshed_at": self.models_refreshed_at,
            # 删除墓碑：只记 `xdpool_id → 删除时刻`，不含任何凭据。
            "xdpool_tombstones": self.xdpool_tombstones,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        _harden(tmp)
        try:
            tmp.replace(self.path)
        except OSError as exc:
            # 🔴 原子替换失败必须**变成一个可读的错误**，不能让异常穿透到
            # `BaseHTTPRequestHandler`（2026-12-04 实测）。
            #
            # 实测形态：`PermissionError: [WinError 5]`（目标文件被占用/无权限）
            # ⇒ 异常冒到 `do_POST` 之外 ⇒ socketserver 打印堆栈、
            # **连接直接被关掉**（`RemoteDisconnected`）。
            # 用户那边看到的就是"点了没反应、也没报错"，
            # 完全不知道是"写盘失败"——这比报错更难查。
            #
            # 清掉残留 tmp（否则下次 `write_text` 覆盖倒没事，但会留垃圾）。
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise SaveError(
                f"写盘失败（{type(exc).__name__}）：{exc}。"
                f"目标：{self.path}"
            ) from exc
        self._renewal_pending_save = False

    # 以下都在锁内操作，避免并发请求改到一半
    def snapshot(self) -> list[pool.Account]:
        with self.lock:
            return list(self.accounts)

    def chat_snapshot(self) -> tuple[list[pool.Account], routing.RoutingPolicy, routing.Scheduler]:
        with self.lock:
            return list(self.accounts), self.routing_policy, self.scheduler

    def sync_dsh_credentials(self) -> None:
        with self.lock:
            accounts = [a for a in self.accounts if a.id not in self._renewing_accounts]
            if trae_owner.sync_accounts(accounts):
                self._renewal_pending_save = True
                self.save_pending_renewal()

    def save_pending_renewal(self) -> None:
        with self.lock:
            if self._renewal_pending_save:
                try:
                    self._save()
                except OSError as exc:
                    raise SaveError("续期结果写盘失败") from exc

    def renew_credential(
        self, account: pool.Account, *, automatic: bool, now: float | None = None,
    ) -> dict[str, Any] | None:
        """同账号共享手动/自动占用，网络调用期间其它账号仍可运行。"""
        ref = account.id
        with self.lock:
            if ref in self._renewing_accounts:
                return None if automatic else {
                    "ok": False, "kind": "refresh-in-progress", "message": "此账号正在刷新凭据",
                }
            if not any(current is account for current in self.accounts):
                return None if automatic else {
                    "ok": False, "kind": "credentials-changed", "message": "账号已更新或移除，请刷新列表",
                }
            if automatic and (account.blocked or not credential_auto_refresh.is_due(
                credential_health.credential_state(account, now=now)
            )):
                return None
            self.save_pending_renewal()
            working = replace(account, credential_meta=dict(account.credential_meta))
            expected_meta = account.credential_meta
            self._renewing_accounts.add(ref)

        def commit(outcome: dict[str, Any]) -> bool | None:
            nonlocal expected_meta
            with self.lock:
                if (account.credential_meta is not expected_meta
                        or account.api_key != working.api_key
                        or not any(current is account for current in self.accounts)):
                    return None
                if not credential_health.apply_refresh_outcome(account, outcome):
                    return False
                expected_meta = account.credential_meta
                working.credential_meta = dict(expected_meta)
                working.api_key = account.api_key
                self._renewal_pending_save = True
                self.save_pending_renewal()
                return True

        try:
            return credential_auto_refresh.refresh_account(
                working, apply_outcome=commit, repeat=automatic, now=now,
            )
        finally:
            with self.lock:
                self._renewing_accounts.discard(ref)

    def routing_settings(self, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.lock:
            account_ids = {account.id for account in self.accounts}
            if settings is not None:
                updated = routing.RoutingPolicy.parse(settings)
                updated = replace(updated, weights={
                    ref: weight for ref, weight in updated.weights.items() if ref in account_ids
                })
                if updated != self.routing_policy:
                    previous = self.routing_policy
                    self.routing_policy = updated
                    try:
                        self._save()
                    except (OSError, SaveError) as exc:
                        self.routing_policy = previous
                        raise SaveError("保存网关策略失败") from exc
                    self.scheduler = routing.Scheduler()
            policy = asdict(self.routing_policy)
            policy["weights"] = {ref: weight for ref, weight in self.routing_policy.weights.items()
                                 if ref in account_ids}
            return {
                "ok": True, "policy": policy,
                "accounts": [{"id": a.id, "name": a.name, "channel": a.channel}
                             for a in self.accounts],
            }

    def upsert(self, account: pool.Account) -> pool.Account:
        with self.lock:
            for index, existing in enumerate(self.accounts):
                if existing.id == account.id:
                    self.accounts[index] = account
                    self._save()
                    return account
            self.accounts.append(account)
            self._save()
            return account

    def remove(self, account_id: str) -> bool:
        with self.lock:
            victim = next((a for a in self.accounts if a.id == account_id), None)
            before = len(self.accounts)
            self.accounts = [a for a in self.accounts if a.id != account_id]
            if len(self.accounts) == before:
                return False
            # 记删除墓碑（2026-12-01 用户要求「删除也能同步」）。
            #
            # 🔴 **只给从对端同步来的号记**：需要 `xdpool_id`。
            # 我们自己登录的号不在对端文件里，记了也没东西可删，
            # 反而会让墓碑表无限增长。
            if victim is not None:
                xdpool_id = str(
                    (getattr(victim, "credential_meta", None) or {}).get("xdpool_id") or ""
                )
                if xdpool_id:
                    self.xdpool_tombstones[xdpool_id] = int(time.time() * 1000)
            self._save()
            return True

    def save(self) -> None:
        with self.lock:
            self._save()


STORE: Store

_MOBILE_LOGIN = frozenset({"buddy", "workbuddy", "minimax", "qoder", "qodercn", "raccoon", "trae"})
_MOBILE_CHAT = frozenset({"buddy", "workbuddy", "minimax", "trae"})
_EMBEDDED = hasattr(sys, "getandroidapilevel")


def _local_chat_accounts(accounts: list[pool.Account]) -> list[pool.Account]:
    return [account for account in accounts if account.channel in _MOBILE_CHAT] if _EMBEDDED else accounts


def panel_data(accounts: list[pool.Account]) -> dict[str, Any]:
    """给 Demiurge 面板用的**只读汇总**（v0.5 数据绑定读的就是它）。

    三条约定：
    - **只给汇总与视图**，不含 api_key（`public_view` 抹掉）；
    - 结构稳定：字段名改动会让面板里的绑定路径全部失效，所以这里是契约；
    - 全部是"当场能算出来的事实"，不做任何远程调用（面板刷新不能因为上游慢而卡住）。
    """
    now = time.time()
    # 代理模式（2026-12-06 用户要求的下拉）：让面板显示**当前真实值**，
    # 而不是写死的 direct —— 否则保存后刷新又变回"直连"，用户以为没生效。
    proxy_cfg = buddy_sender.load_proxy_config()
    usable = [a for a in accounts if a.available(now)]
    blocked = [a for a in accounts if a.blocked]
    cooling = [a for a in accounts if not a.blocked and a.cooldown_until > now]
    channels: dict[str, list[pool.Account]] = {}
    for account in accounts:
        channels.setdefault(account.channel or "未分类", []).append(account)
    models = pool.catalog(accounts)
    all_models = pool.all_models(accounts)
    by_channel = pool.models_by_channel(accounts)
    ready_models = [
        model for model in all_models
        if any(a.supports(model) and a.available(now, model) for a in accounts)
    ]
    # ── 渠道 → 模型清单（点开查看 / 逐个勾选开关）──
    channel_model_groups = [
        _channel_model_group(ch, rows, accounts)
        for ch, rows in sorted(by_channel.items())
    ]

    # ── 登录通道：内置清单按登录方式分组，标出哪些已登录 ──
    logged = set(channels)
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for cid, (cname, org, login, accent) in CHANNEL_CATALOG.items():
        # 只有**真实现了登录器**的渠道才给按钮：没实现却给按钮，用户点了必然失败。
        entry: dict[str, Any] = {
            "id": cid,
            "label": cname,
            "hint": ("已登录 · " + org) if cid in logged else org,
            "tone": "ok" if cid in logged else "",
            "icons": cid,
        }
        if cid in LOGIN_ADAPTERS and (not _EMBEDDED or cid in _MOBILE_LOGIN):
            entry["action"] = "channel.login"
            if _EMBEDDED and cid not in _MOBILE_CHAT:
                entry["hint"] += " · 本机支持登录和领取，聊天请用电脑"
        elif _EMBEDDED:
            entry["hint"] += " · 手机本机暂不支持登录"
        elif cid in paste_mod.PASTE_CHANNELS:
            # 粘贴类没有"一键登录"，但用户确实有活可干：给个入口去粘。
            entry["action"] = "channel.paste"
            entry["hint"] = entry["hint"] + " · 需粘贴凭据"
        by_kind.setdefault(login, []).append(entry)
    login_channels = [
        {
            "title": LOGIN_KIND_LABEL.get(kind, kind),
            "count": len(rows),
            "items": sorted(rows, key=lambda r: (r["tone"] != "ok", r["label"])),
        }
        for kind, rows in sorted(
            by_kind.items(),
            key=lambda kv: ["browser", "paste", "apikey", "oauth"].index(kv[0])
            if kv[0] in ["browser", "paste", "apikey", "oauth"] else 9,
        )
    ]

    # ── 账号卡（数据看板用）：每个号一行信息 ──
    account_cards = [
        {
            "id": a.id,
            "title": a.name or a.channel,
            "badge": CHANNEL_CATALOG.get(a.channel, (a.channel,))[0],
            "tone": "danger" if a.blocked else ("warn" if a.cooldown_until > now else "ok"),
            "lines": (
                f"{len(pool.enabled_models(a))} 个启用模型\n"
                f"成功 {a.ok_count} · 失败 {a.fail_count}"
            ),
        }
        for a in sorted(accounts, key=lambda x: (x.priority, x.name))
    ]

    # ── 路由：按"模型 → 哪些号能接"列，让用户看清优先级 ──
    #
    # 🔴 两处必须走 `pool` 的统一入口，不要在本地拼：
    # - `title` 用 `pool.resolve_model_label()`：上游 `model_meta[id]["name"]`
    #   里是**厂家真名**（`dfmodel` → `DeepSeek-Flash`），直接用 id 会把内部代号
    #   露给用户（2026-12-03 用户截图报障）。
    # - 条目必须先过 `model_is_enabled()`：早先这里遍历 `ready_models` 时
    #   **完全没看 `disabled_models`**，于是用户取消勾选的模型仍全量列出。
    routing_groups = [
        {
            "title": pool.resolve_model_label(accounts, model),
            "count": len([
                a for a in accounts
                if a.supports(model) and a.available(now, model)
                and pool.model_is_enabled(accounts, a.channel, model)
            ]),
            "items": [
                {
                    "id": a.id,
                    "label": a.name or a.channel,
                    "hint": f"优先级 {a.priority}" + (
                        f" · {model}"
                        if pool.resolve_model_label(accounts, model) != model else ""
                    ),
                    "tone": "ok" if a.available(now, model) else ("danger" if a.blocked else "warn"),
                    "icons": a.channel,
                }
                for a in sorted(accounts, key=lambda x: (x.priority, x.last_used))
                if a.supports(model)
                and pool.model_is_enabled(accounts, a.channel, model)
            ],
        }
        for model in ready_models
        if pool.model_visible_everywhere(accounts, model)
    ]

    # ── 聚合渠道：与号池是两套体系，这里只列"我们有几类协议" ──
    aggregate_groups = []
    if AGGREGATE_NOTES:
        aggregate_groups = [{"title": "说明", "items": [
            {"id": "note", "label": AGGREGATE_NOTES, "hint": ""}
        ]}]

    return {
        "proxy": {
            "mode": proxy_cfg["mode"],
            "url": proxy_cfg["url"],
            "label": buddy_sender.MODE_LABELS.get(proxy_cfg["mode"], ""),
        },
        "summary": {
            "accounts": len(accounts),
            "usable": len(usable),
            "blocked": len(blocked),
            "cooling": len(cooling),
            "channels": len(channels),
            "models": len(all_models),
            "declared_models": len(models),
            "channels_with_models": len(by_channel),
            "catalog_size": len(CHANNEL_CATALOG),
            "unlogged": len([c for c in CHANNEL_CATALOG if c not in logged]),
            "aggregate_count": 0,
            "paste_channels": len(paste_mod.PASTE_CHANNELS),
            "oauth_channels": len(LOGIN_ADAPTERS),
            "ready_models": len(ready_models),
            "requests_ok": sum(a.ok_count for a in accounts),
            "requests_failed": sum(a.fail_count for a in accounts),
            # 凭据过期的账号数（2026-12-03）。「额度与凭据」面板据此提示
            # "可续期的点刷新凭证"。
            #
            # 🔴 只算 `expired`，**不含 `unknown`**：没有 `expires_at` 的渠道
            # （zcode）永远"无法判定"，把它们算进来会让这个数字恒大于 0，
            # 用户就学不会看它了。
            "expired_credentials": len([
                a for a in accounts
                if credential_health.credential_state(a, now=now)["state"] == "expired"
            ]),
            # 其中**可续期**的（有完整材料）——只有这些点「刷新凭证」才有用。
            "refreshable_credentials": len([
                a for a in accounts
                if credential_health.credential_state(a, now=now)["can_refresh"]
            ]),
        },
        # 按渠道分组（有账号的在前，无账号的渠道不列——它们对用户没有可操作信息）。
        "channel_groups": [
            _account_group(name, rows, now)
            for name, rows in sorted(channels.items())
        ],
        "model_cards": [
            _model_card(model, accounts, ready_models, now)
            for model in all_models
        ],
        # 渠道 → 模型卡（2026-12-01 用户要求「不同渠道的要区分开」）。
        #
        # 🔴 `model_cards` 是**扁平**的全局列表，面板照它渲染会把所有渠道
        # 混成一坨 —— 用户看不出哪个模型属于哪家、倍率是多少。
        # 这份按渠道分组、组内按倍率升序（便宜的在前），
        # 前端优先用它渲染。
        "model_card_groups": _model_card_groups(
            all_models, accounts, ready_models, now),
        # 渠道 → 模型（面板按渠道分组给用户挑）。
        "channel_model_groups": channel_model_groups,
        "login_channels": login_channels,
        # 需要用户选「登录站」的渠道（目前只有 ZCode）。前端据此渲染一个下拉，
        # 不选就用默认。**不给选择的后果**：用户账号在国内站，却被跳到国际站，
        # 登成功了也拿不到能用的凭据（2026-12-01 用户实锤）。
        "login_providers": {
            "zcode": [
                {"id": key, "label": label} for key, label in zcode_mod.PROVIDERS.items()
            ],
        },
        # 粘贴渠道规格（P0-3）：前端点「粘贴凭据」时要用 kind / hint / login_page
        # 渲染弹窗。早先这份清单只在 `paste.channel_specs()` 里存在、**从未随面板下发**，
        # 于是弹窗拿到了空字段（用户看到空白指引）。
        "paste_channels": paste_mod.channel_specs(),
        # 号池互通（2026-12-01 用户要求）：对端（DSH 的 .xdpool）有几个账号、
        # 文件在哪、能不能读。**不含任何凭据**。
        "xdpool": xdpool_sync.sync_summary(),
        "account_cards": account_cards,
        "routing_groups": routing_groups,
        "aggregate_groups": aggregate_groups,
        "channel_models": [
            {"title": ch, "count": len(rows), "models": rows}
            for ch, rows in sorted(by_channel.items())
        ],
    }


#: 内置渠道清单（24 个）：id → (显示名, 组织, 登录方式, 品牌色)。
#:
#: **国际版与国内版分开列**：它们是不同的登录入口与不同的上游端点，混成一个会让用户
#: 登错后再也找不到原因（同一家产品两个站，账号不互通）。
#:
#: 登录方式四种：
#:   browser = 浏览器扫码/网页登录   paste = 粘贴凭据   apikey = 填 API Key   oauth = 第三方授权
CHANNEL_CATALOG: dict[str, tuple[str, str, str, str]] = {
    "codearts": ("CodeArts", "华为云", "browser", "#C7000B"),
    "buddy": ("WorkBuddy 国内版", "腾讯", "browser", "#0A7AFF"),
    "workbuddy": ("WorkBuddy 国际版", "腾讯", "browser", "#0B63CE"),
    "lobsterai": ("LobsterAI", "有道", "browser", "#FF6A00"),
    "qoder": ("Qoder 国际版", "阿里云", "browser", "#615CED"),
    "qodercn": ("Qoder 国内版", "阿里云", "browser", "#7A6CF0"),
    "trae": ("TRAE", "字节跳动", "browser", "#00BFA6"),
    "cline": ("Cline", "Cline Bot", "browser", "#5B5BD6"),
    "loomy": ("Loomy", "科大讯飞", "browser", "#2F6BFF"),
    "raccoon": ("Raccoon", "商汤", "browser", "#00A6A6"),
    "minimax": ("MiniMax Code", "MiniMax", "browser", "#E4007F"),
    "zcode": ("ZCode", "智谱", "browser", "#3B6EF6"),
    "gemini": ("Gemini Code Assist", "Google", "browser", "#4285F4"),
    "magicrew": ("超级麦吉", "Magicrew", "browser", "#7C5CFF"),
    "magicrew-intl": ("MagiCrew 国际", "Magicrew", "browser", "#9B7CFF"),
    "doubao": ("豆包", "字节跳动", "browser", "#325AB4"),
    "autoclaw": ("AutoClaw 国际", "智谱 · OpenClaw", "paste", "#3B82F6"),
    "autoclaw-cn": ("AutoClaw 国内", "智谱 · OpenClaw", "paste", "#60A5FA"),
    "monkeycode": ("MonkeyCode", "MonkeyCode", "paste", "#7B5CFF"),
    "monkeycode-intl": ("MonkeyCode 国际", "MonkeyCode", "paste", "#9B7CFF"),
    "accio": ("Accio", "阿里", "paste", "#FF6A00"),
    "astudio": ("AStudio", "科大讯飞", "paste", "#1E6FFF"),
    "baizhi": ("百智云", "百智云", "apikey", "#2E7BFF"),
    "marvis": ("腾讯 Marvis", "腾讯 · 应用宝 AI", "oauth", "#0052D9"),
}
#: 聚合渠道说明（号池插件本身不聚合第三方 API，这里如实说明边界）。
AGGREGATE_NOTES = "本插件只做号池（登录得到的渠道账号）。第三方 API 聚合不在这里——用 Demiurge 的模型卡直连。"

#: 登录方式的中文名（面板分组标题）。
LOGIN_KIND_LABEL = {
    "browser": "浏览器登录",
    "paste": "粘贴凭据",
    "apikey": "API Key",
    "oauth": "第三方授权",
}


#: 支持"从这里登录"的渠道 → 登录器模块。
#:
#: **只放真实现的**：目前只有 CodeArts（协议照 dsh-xdpool 的 login.ts 复刻）。
#: 其余 23 个渠道**故意不登记**——登记了却没有真协议，就等于给用户一个点了会失败的按钮。
#: 它们仍会出现在「登录通道」页，只是标明"暂不支持从这里登录"。
LOGIN_ADAPTERS: dict[str, Any] = {
    "codearts": codearts_mod,
    # TRAE：浏览器授权 + 本机回调 + ExchangeToken（协议照 dsh-xdpool 的 trae 实现）。
    "trae": trae_mod,
    # 豆包：没有 OAuth，靠**读浏览器 cookie**（CDP 驱动用户自己的浏览器）。
    "doubao": doubao_mod,
    # WorkBuddy / CodeBuddy：换 state + 轮询 token。两个变体共用一套实现，
    # 靠 `start_login(channel)` 里的 channel 参数区分产品身份。
    "buddy": buddy_mod,
    "workbuddy": buddy_mod,
    # Qoder：设备授权（PKCE challenge 进 / verifier 出）。两个变体不同域名。
    "qoder": qoder_mod,
    "qodercn": qoder_mod,
    # MiniMax：标准 OpenID device code（含 slow_down 退避）。
    "minimax": minimax_mod,
    # Cline：WorkOS 设备码 + 再注册一次（WorkOS token 不能直接用）。
    "cline": cline_mod,
    # ZCode：CLI OAuth init + 轮询（Bearer 是会话密钥不是用户凭据）。
    "zcode": zcode_mod,
    # LobsterAI：本机回调 + authCode 换凭据（授权页是 hash 路由）。
    "lobsterai": lobsterai_mod,
    # Loomy：微信扫码 → 绑定账号（讯飞 HMAC-SHA1 签名）。
    "loomy": loomy_mod,
    # Raccoon：短信验证码（手机号 AES-128-CFB 加密后传）。
    "raccoon": raccoon_mod,
}


def _adapter_channel(adapter: Any, channel: str) -> Any:
    """把"渠道"传给需要的适配器。

    CodeArts / TRAE / 豆包 的 `start_login()` 不收参数（一个适配器对一个渠道）；
    buddy 一个适配器服务两个渠道，必须把 channel 传进去；
    zcode 还要按 `provider` 选授权站（国内/国际/开放平台）。
    """
    if adapter in (buddy_mod, qoder_mod):
        return lambda: adapter.start_login(channel)
    return adapter.start_login


def login_status(session_id: str) -> dict[str, Any]:
    """在两个登录器里找这个会话。会话 id 唯一，不必先知道属于哪个渠道。"""
    for adapter in LOGIN_ADAPTERS.values():
        status = adapter.login_status(session_id)
        if status.get("status") != "unknown":
            return status
    return {"status": "unknown", "error": "没有这个登录会话（可能已过期）"}

#: 登录会话 → 渠道 id（登录成功时按它把凭据写进号池）。
LOGIN_CHANNEL: dict[str, str] = {}
_LOGIN_STATUS_LOCK = threading.Lock()
_LOGIN_DEADLINES: dict[str, float] = {}
_LOGIN_RECEIPTS: dict[str, tuple[float, dict[str, Any]]] = {}
_LOGIN_RECEIPT_TTL = 600


def has_pending_login() -> bool:
    """Keep the embedded server alive while a phone user is in the provider app."""
    now = time.monotonic()
    with _LOGIN_STATUS_LOCK:
        return any(deadline > now and session in LOGIN_CHANNEL
                   for session, deadline in _LOGIN_DEADLINES.items())


def _mobile_login_network_ready() -> bool:
    """Android 可能限制后台 UID 的网络，只在本进程回到前台后交换令牌。"""
    from java import jclass

    process_info = jclass("android.app.ActivityManager$RunningAppProcessInfo")()
    jclass("android.app.ActivityManager").getMyMemoryState(process_info)
    return process_info.importance == process_info.IMPORTANCE_FOREGROUND


def _drop_login_session(session_id: str) -> None:
    """两个登录器都试着清一次（谁持有它谁清）。"""
    for adapter in LOGIN_ADAPTERS.values():
        adapter.drop_session(session_id)


def upsert_paste_account(channel: str, credential: dict[str, Any]) -> dict[str, Any]:
    """把粘贴来的凭据写成号池里的一个账号。

    用**渠道名**做去重键：同一个渠道重复粘贴应覆盖上一次（用户是在修凭据，
    不是想加第二个号），否则号池会堆出一排同渠道的重复条目。

    返回 `credentials.build_account_fields` 的结果（含 `persisted` 之外的能力信息）：
    调用方据此决定"能不能报成功"——空 dict 表示凭据不可用，**不能**报成功。
    """
    return _persist(channel, credential, base_url="")


def upsert_pool_account(channel: str, credential: dict[str, Any]) -> dict[str, Any]:
    """把一次**登录**拿到的凭据写进号池（P0-1 修复点）。

    🔴 这里原先只认 CodeArts 的 `{access_key_id, secret_access_key, security_token}`，
    其它 11 个渠道返回 access_token / session / cookies 一律匹配不上 → 静默 return
    → 界面上却显示"账号已加入号池"。现在按渠道声明的凭据形态归一（见 `credentials.py`），
    并对"入池失败"如实返回空结果，由调用方拒绝报成功。

    返回号池账号的**能力描述**；`persisted=True` 才代表真的写进了 STORE。
    """
    return _persist(channel, credential, base_url="")


def _model_card_groups(all_models: list[str], accounts: list[Any],
                       ready_models: set[str], now: float) -> list[dict[str, Any]]:
    """把模型卡按**渠道**分组（2026-12-01 用户要求）。

    ## 用户原话

    > 把所有渠道的都合在一起了,不同渠道的要区分开,同渠道的多个账号可以放一起

    ## 分组口径

    - 一个模型可能被**多个渠道**提供（同一个 id 在不同家都能用）。
      这种情况下它出现在每个渠道下，各显示各的倍率 —— 因为倍率是
      **渠道级**的事实，合起来看就没有意义。
    - 组内按倍率升序：便宜的在前，用户挑起来更顺手（没有倍率的排最后）。
    - 组标题用渠道显示名 + 账号数，让用户知道这一家挂了几个号。

    返回结构直接对应前端的 `cards` widget 分组。
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for model in all_models:
        card = _model_card(model, accounts, ready_models, now)
        # 这张卡由哪些渠道提供（`_model_card` 已经算好了）。
        for channel in card.get("channels") or ["未分类"]:
            # 只保留属于该渠道的倍率 —— 别把别家的倍率挂在它下面。
            rates = [
                str((a.model_meta or {}).get(model, {}).get("credits") or "")
                for a in accounts
                if a.channel == channel and model in a.model_ids()
            ]
            scoped = dict(card)
            scoped["rates"] = sorted({r for r in rates if r})
            groups.setdefault(channel, []).append(scoped)

    out: list[dict[str, Any]] = []
    for channel, cards in groups.items():
        # 组内按倍率升序；没倍率的排最后（不知道价格的别插在最前面）。
        def rate_key(card: dict[str, Any]) -> tuple[int, float]:
            rates = card.get("rates") or []
            if not rates:
                return (1, 0.0)
            first = str(rates[0]).lstrip("xX").split()[0] if rates[0] else ""
            try:
                return (0, float(first))
            except ValueError:
                return (1, 0.0)

        host_accounts = [a for a in accounts if a.channel == channel]
        out.append({
            "title": CHANNEL_CATALOG.get(channel, (channel,))[0],
            "channel": channel,
            "count": len(cards),
            "hint": f"{len(host_accounts)} 个账号",
            "items": sorted(cards, key=rate_key),
        })
    # 渠道按模型数降序：内容多的先给，用户最可能看的就是它。
    return sorted(out, key=lambda g: -int(g["count"]))


def _model_card(model: str, accounts: list[Any], ready_models: set[str],
                now: float) -> dict[str, Any]:
    """一张模型卡。

    ## 三件用户明确要求的事（2026-12-01）

    1. **只展示能用的**：不能用的收进"不可用"分组（前端折叠），
       不要和可用模型混在一起刷屏。
    2. **标出免费**：`x0.00 credits` 这类明确免费的模型打「免费」徽章。
    3. **说清为什么不能用**：探测结论（`model_state`）里的原因要带出来，
       而不是一个干巴巴的"不可用"。

    ## 免费标记只认上游的明确事实

    `free` 只在 `model_meta[...]["free"] is True` 时才为真——那是
    `x0.00 credits` 解析出来的。**没有这个字段不等于免费**，
    绝不能把"没数据"当成"免费"。
    """
    # 🔴 不能用 `a.supports(model)` 找 owner：`supports()` 会把**已停用**的模型
    # 判成 False，于是停用模型的 `owners` 为空，`disabled` 判定随之失效
    # （表现为徽章显示"冷却中"而不是"已停用"，用户看不出是自己关的）。
    # 这里按"这个号有没有这个模型"来算，停用与否单独判断。
    owners = [
        a for a in accounts
        if model in a.model_ids()
    ]
    disabled = bool(owners) and all(model in a.disabled_models for a in owners)

    # 探测结论：取所有账号里最新的那条。
    state: dict[str, Any] = {}
    for account in owners:
        entry = (account.model_state or {}).get(model)
        if isinstance(entry, dict) and entry.get("at", 0) >= state.get("at", 0):
            state = entry
    probe_state = str(state.get("state") or "")

    # 免费：只在有人明确报告免费时为真。
    free = any((a.model_meta or {}).get(model, {}).get("free") is True
               for a in owners)
    credits = ""
    for account in owners:
        info = (account.model_meta or {}).get(model) or {}
        if info.get("credits"):
            credits = str(info["credits"])
            break

    usable = bool(owners) and model in ready_models and not disabled
    # 探测明确说不能用（throttled / region-blocked / unauthorized）时，
    # 即使账号"理论上"支持，也应归到不可用——否则用户选了还是失败。
    blocked_by_probe = probe_state in (
        "throttled", "region-blocked", "unauthorized")

    badge_parts: list[str] = []
    if free:
        badge_parts.append("免费")
    if disabled:
        badge_parts.append("已停用")
    elif blocked_by_probe:
        badge_parts.append("不可用")
    elif usable:
        badge_parts.append("可用")
    else:
        badge_parts.append("冷却中")
    if credits and not free:
        badge_parts.append(credits)

    lines = ["、".join(f"{a.channel}/{a.name}" for a in owners) or "无账号"]
    if probe_state and probe_state != "available":
        detail = str(state.get("detail") or "")[:120]
        lines.append(f"探测：{probe_state}" + (f" — {detail}" if detail else ""))

    # 🔴 倍率与渠道单独给出（2026-12-01 用户要求）：
    # 「模型是哪个渠道的,倍率是多少都没有交代」。
    #
    # `credits` 的实际形态是倍率串：`x0.15` / `x4.34` / `x0.00`（后者即免费）。
    # 它是**该模型消耗多少额度**的倍数，用户挑模型时最关心的就是这个 ——
    # 早先只有"不可用"时才在 badge 里顺带提一句，可用时反而看不到。
    channels_of = sorted({a.channel for a in owners})
    rates = sorted({
        str((a.model_meta or {}).get(model, {}).get("credits") or "")
        for a in owners
    } - {""})

    return {
        # 🔴 显示名走统一入口，不要用 `model`（内部代号，如 `dfmodel`）。
        # 同一张卡在 `lines` 里已经带了 id，用户排查时照样能拿到。
        "title": pool.resolve_model_label(owners or [], model),
        # 🔴 `id` 必须是**原始 model id**：模型卡的开关（`gateway.toggle_model`）
        # 与 `_toggle_model` 都按它查账号的 `disabled_models`。
        # 早先这张卡**没有 `id` 字段**，前端只能拿到 `title`（显示名）；
        # 于是勾选开关时把 `DeepSeek-Flash` 当 id 传上来，查不到任何账号，
        # 表现为"点了没反应"。显示名与 id 是两件事，不能只给一个。
        "id": model,
        "model_id": model,
        "badge": " · ".join(badge_parts),
        "lines": "\n".join(lines),
        "tone": "ok" if (usable and not blocked_by_probe) else (
            "danger" if blocked_by_probe else "warn"),
        "toggle": not disabled,
        "action": "gateway.toggle_model",
        # 前端据此把"不可用"的收进折叠区——用户要求"只展示可以用的模型"。
        "available": usable and not blocked_by_probe,
        "free": free,
        # 渠道（可能跨渠道同模型，所以是数组）与倍率，供面板分组与展示。
        "channels": channels_of,
        "rates": rates,
        "progress": (
            len([a for a in owners if a.supports(model) and a.available(now, model)]) / max(1, len(owners))
        ),
    }


def _quota_error_hint(account: Any, health_state: str, can_query: bool) -> str:
    """额度区该显示的那句"为什么没有额度"。

    优先级：**凭据状态** > 上次查询失败原因。

    ## 🔴 为什么要先看凭据状态（2026-12-04 用户截图）

    截图里 CodeArts 两个号显示「凭据已过期」，额度区**一片空白**。
    原因是 `quota_error` 只在 `refresh-quota` 跑过之后才被写入，
    而用户还没点过刷新 —— 于是"没查过"与"查不到"在界面上长得一样，
    用户只能看到"凭证过期"却不知道额度为什么没有。

    CodeArts 凭据只有 2 小时寿命，过期后额度查询必然 400，
    这时候说"点刷新额度"是误导：**先刷新凭据才对**。
    所以凭据过期/失效时直接给对应指引，而不是把空串交出去。
    """
    if not can_query:
        return ""
    stored = str(getattr(account, "quota_error", "") or "")
    if health_state == "expired":
        return "凭据已过期，查不到额度；请先点「刷新凭据」"
    if health_state == "invalid":
        return "凭据已失效，查不到额度；需要重新登录该账号"
    return stored


def _channel_group_actions(channel: str, can_claim: bool, *, refreshable: bool | None = None) -> list[dict[str, Any]]:
    """该渠道的分组按钮列表（2026-12-01）。

    ## 用户要求

    > 不应该还有个一键刷新凭证的按钮吗就是每个渠道的一键领取的左侧

    所以顺序是：**刷新凭证 → 一键领取**。

    ## 只放真能做的动作

    - `channel.refresh`：`credential_health.can_refresh()` 为真才给。
      凭据没到期的号点了也安全（续期是幂等的），但渠道整体不支持就不显示。
    - `channel.claim`：`quota.supports(channel, "claim")` 为真才给。

    ZCode 这类两个都不支持的，返回空数组 —— 前端不渲染按钮组，
    只靠 `groupActionHint` 说明原因。**不要给一个点了没反应的灰按钮。**
    """
    actions: list[dict[str, Any]] = []
    can_refresh = credential_health.can_refresh(channel) if refreshable is None else refreshable
    if can_refresh:
        actions.append({
            "action": "channel.refresh",
            "label": "刷新凭证",
            "tone": "muted",
            "hint": "向该渠道具备续期材料的账号请求新凭据",
        })
    if can_claim:
        actions.append({
            "action": "channel.claim",
            "label": quota.claim_kind_label(channel),
            "tone": "ok",
            "hint": f"向该渠道每个账号{quota.claim_kind_label(channel)}",
        })
    # 🔴 代理下拉（2026-12-06 用户实锤："刷新凭证旁边就要有直连/全局/代理"）。
    #   放在组按钮数组最后，前端渲染成 select 而不是 button。
    #   代理配置是全局的（不是每渠道一份）——下拉放每个渠道组只是**入口就近**，
    #   改一处对所有渠道生效。
    proxy_cfg = buddy_sender.load_proxy_config()
    actions.append({
        "action": "gateway.set_proxy",
        "kind": "select",
        "label": "连接方式",
        "hint": "直连 / 继承全局 / 指定代理（对所有渠道生效）",
        "value": proxy_cfg["mode"],
        "options": [
            {"value": mode, "label": buddy_sender.MODE_LABELS[mode]}
            for mode in buddy_sender.PROXY_MODES
        ],
    })
    return actions


def _channel_model_group(channel: str, models: list[str],
                         accounts: list[Any]) -> dict[str, Any]:
    """一个渠道的模型清单（图2）。

    ## 用户要求（2026-12-01）

    > 模型旁边没有启用停用按钮（直接的方框打勾就可以表示开关）

    所以每个条目带 `checkbox` 状态 + 整组的一键启用/停用。

    ## 「已停用」的判定

    只有当**该渠道所有持有此模型的账号都停用了它**才算停用。
    只要有一个账号没停用，这个模型就还能用——否则用户会以为不能用了。
    """
    items: list[dict[str, Any]] = []
    for model_id in models:
        holders = [
            a for a in accounts
            if a.channel == channel and model_id in a.model_ids()
        ]
        disabled = bool(holders) and all(
            model_id in a.disabled_models for a in holders)
        meta = next(
            ((a.model_meta or {}).get(model_id) for a in holders
             if isinstance((a.model_meta or {}).get(model_id), dict)),
            {},
        )
        assert isinstance(meta, dict)
        free = meta.get("free") is True
        # 🔴 **用上游给的显示名，不要用原始 id**（2026-12-01 用户报障
        # 「实际获取的模型名称和厂家应用的模型名称差距很大」）。
        #
        # 上游 `model_meta[id].name` 里是给人看的名（`smodel` → `Sonus`、
        # `hy4flash` → 中文名），而 `id` 是调用时必须用的键 ——
        # 两者都该给用户看：**名字给他认，id 给他复制**。
        display = str(meta.get("name") or "").strip()
        label = display or model_id
        # 模型类别（2026-12-01 用户要求标 conversations/drawing/video/music…）。
        #
        # 🔴 先推**显示名**再推 id：上游的 id 常是内部代号
        # （`smodel` / `hy4flash` / `doubao-for-auto`），显示名才是厂家真名
        # （`Sonus` / `Sora-2`）。用 id 兜底是因为有些渠道只给 id
        # （`dall-e-3` 这类本身就是真名）。
        model_kind = (
            _detect_model_kind(display)
            or _detect_model_kind(model_id)
            or "chat"
        )
        hint_parts: list[str] = []
        if free:
            hint_parts.append("免费")
        if disabled:
            hint_parts.append("已停用")
        # 显示名与 id 不同时，把 id 也带上——排查问题时要用它。
        if display and display != model_id:
            hint_parts.append(model_id)
        items.append({
            "id": f"{channel}:{model_id}",
            "label": label,
            "hint": " · ".join(hint_parts),
            "tone": "warn" if disabled else "ok",
            "icons": channel,
            # 方框打勾表示启用（用户明确要求的形式，不是按钮）。
            "checkbox": not disabled,
            # 🔴 **不给 `action`**：勾选框自己就是开关，再挂一个按钮是重复的。
            # 2026-12-01 的 bug：这里曾写 `"action": "gateway.toggle_model"`
            # 配 `"actionLabel": ""`（想着空文案=不显示按钮），但前端把空串
            # 当 falsy 漏到了兜底文案，于是每个模型旁边都长出一个"登录"按钮。
            # 教训：**"不要这个按钮"应该是不给字段，而不是给个空值让下游猜**。
            "checkboxAction": "gateway.toggle_model",
            # 类别（2026-12-01）：前端面板/选择器据此直接标出"生图/视频/音频"。
            "kind": model_kind,
        })
    enabled_count = sum(1 for item in items if item["checkbox"])
    return {
        "title": CHANNEL_CATALOG.get(channel, (channel,))[0],
        "count": len(items),
        "items": items,
        # 🔴 真实渠道 id（同账号分组，理由见那里的注释）：
        # 标题是显示名，不能当 channel 用。
        "channel": channel,
        # 整组一键启用/停用（用户要求"上方栏没有一键启用和一键停用"）。
        "bulkEnable": "group.enable_models",
        "bulkDisable": "group.disable_models",
        "groupActionHint": f"启用 {enabled_count} / 共 {len(items)} 个",
        # 🔴 **默认折叠**（2026-12-01 用户要求）：
        # 「有那么多模型，我建议是每个渠道要有下拉按钮，默认未下拉看不见可以节约空间」。
        # 一个渠道动辄 30~60 个模型，全展开会把面板撑成几屏，
        # 真正要看的账号区反而被挤到下面。
        "collapsible": True,
        "defaultOpen": False,
        # 🔴 「刷新模型列表」（2026-12-01 用户要求）：
        # 「一键启用，一键停用的左侧再加个刷新模型列表的选项」。
        # 上游模型目录会变（新模型上架、旧模型下线），
        # 用户需要能主动拉一次，而不只是等每日自动刷新。
        "refreshModels": "models.refresh",
        "refreshModelsLabel": "刷新模型",
        "refreshModelsHint": (
            "向该渠道重新拉取模型列表（会自动保留已停用的选择）"
        ),
    }


def _account_group(name: str, rows: list[Any], now: float) -> dict[str, Any]:
    """一个渠道的账号分组。

    ## 用户的三个要求（2026-12-01）

    1. **每行显示额度** —— 「用户都不知道免费模型什么时候就结束了」，
       所以额度必须是可见的、每行都有的，而不是藏在详情里；
    2. **每行有检测按钮** —— 探测该账号的模型现在能不能用；
    3. **分组标题栏有一键领取** —— 不必一个个点。

    ## 额度只查支持它的渠道

    `quota.supports()` 说不行就**不给按钮、不显示 0**，而是给一句原因。
    「0 额度」和「查不到」是两件事，混在一起会让用户以为账号没钱了。
    """
    channel = str(rows[0].channel) if rows else name
    channel_label = CHANNEL_CATALOG.get(channel, (channel,))[0]
    can_query = quota.supports(channel, "query")
    can_claim = quota.supports(channel, "claim")

    items: list[dict[str, Any]] = []
    for account in sorted(rows, key=lambda x: (x.priority, x.name)):
        hint = ("凭据失效" if account.blocked
                else "冷却中" if account.cooldown_until > now
                else f"{len(account.model_ids())} 个模型")
        # 凭据健康状态（2026-12-01 用户要求"把失效的号标红"）。
        health = credential_health.credential_state(account, now=now)
        state = str(health.get("state") or "unknown")
        if account.channel == "trae":
            hint = f"{len(account.model_ids())} 个模型 · {model_refresh.describe_due(account.discovered_at, now)}"
            detail = str(health.get("detail") or "")
            if detail:
                hint = f"{hint} · {detail}"
            if health.get("refresh_reason") == trae_owner.SYNC_UNAVAILABLE and state != "rejected":
                hint = f"{hint} · DSH 凭据等待同步"
        # 🔴 三态分开：`invalid`（上游拒绝，必须重登）与 `expired`
        # （本地时间过，可续期）的处置完全不同，混成一个"错误"会让
        # 用户对着可修复的过期去做无用的重新登录。
        if account.blocked and not (account.channel == "trae" and state == "rejected" and health.get("can_refresh")):
            health_state = "invalid"
        elif state == "expired":
            health_state = "expired"
        else:
            health_state = state
        # 底色：失效=红、过期=黄、其余按原状态。
        tone = "danger" if (account.blocked or health_state == "invalid") else (
            "warn" if (account.cooldown_until > now or health_state in {"expired", "rejected"})
            else "ok")

        # 🔴 「孤儿」标记（2026-12-03）：这个账号的 `xdpool_ref` 已不在
        # 对端凭据库里 —— 说明用户在对端**重新登录过**，旧凭据被替换了。
        #
        # 为什么只标记不自动删：删账号是不可逆操作，而"对端文件暂时读不到"
        # 与"账号真被替换"在本地看起来一样。给个明确标记让用户自己决定，
        # 好过悄悄删掉一个可能还在用的号。
        ref_of_account = str((account.credential_meta or {}).get("xdpool_ref") or "")
        remote_refs = _remote_refs()
        # 🔴 凭据库**一个 ref 都没读到**时不做孤儿判断：
        # 那更可能是文件缺失/格式变了，而不是"所有账号都被替换了"。
        # 误标孤儿会让用户以为账号全废了，比不标记糟得多。
        orphan = (
            bool(ref_of_account)
            and bool(remote_refs)
            and ref_of_account not in remote_refs
        )
        item: dict[str, Any] = {
            "id": account.id,
            "label": account.name or account.channel,
            "hint": hint,
            "tone": tone,
            "icons": account.channel or "",
            # 主按钮仍是删除（用户明确要求过）。
            "action": "account.delete",
            "actionLabel": "删除",
            "actionTone": "danger",
            "actionConfirm": (
                f"确定删除账号「{account.name or account.channel}」？"
                "凭据会一并从号池移除，需要重新登录才能恢复。"
            ),
            # 对端已没有了这条凭据（通常是重新登录后旧令牌作废）。
            "orphaned": orphan,
            "orphanReason": (
                "对端凭据库里已没有这个账号的凭据（多半是重新登录后旧令牌作废），"
                "建议删除它并保留新号"
                if orphan else ""
            ),
            # 凭据健康（面板据此标红 + 决定是否给续期按钮）。
            "health": health_state,
            "healthDetail": str(health.get("detail") or ""),
            # 可续期时才给按钮；不能续期时给原因，而不是一个灰色按钮。
            #
            # 🔴 文案对齐 xdpool（2026-12-03 用户要求「照着做」）：
            # xdpool 账号行是「测试 / 优先 / 刷新凭据 / 删除」四个按钮，
            # 而这里原来写的是「续期」—— 同一个动作两个叫法，
            # 用户在两套界面之间切换时每次都要重新理解一遍。
            # 统一用 **刷新凭据**（动作本质是"换一份新凭据"，不是"延期"）。
            "refresh": bool(health.get("can_refresh")),
            "refreshLabel": "刷新凭据",
            "refreshReason": str(health.get("refresh_reason") or ""),
            # 行级「领取」：渠道支持领取时每个号都能单独领
            # （xdpool 的账号行同样带这个动作）。
            #
            # ⚠️ 文案用**短名**，不要用 `claim_kind_label`（那是给分组批量按钮的）：
            # 分组里写「一键领取」是对的，行内也写"一键"就矛盾了
            # —— 一行只领一个号，哪来的一键。
            "claim": can_claim,
            "claimLabel": quota.claim_row_label(channel) if can_claim else "",
            "claimReason": (
                "" if can_claim else quota.UNSUPPORTED_REASON.get(channel, "")
            ),
            # 行级「优先」：把这个号排到该渠道最前面。
            # `priority` 越小越优先（0 = 最高），路由按 (priority, last_used) 排。
            "priority": int(getattr(account, "priority", 100)),
            "priorityLabel": "优先",
            # 已经是本渠道最低优先级时，按钮仍显示但说明"已是优先"
            # （灰掉比消失好：消失会让用户以为这个渠道不支持优先）。
            "alreadyFirst": int(getattr(account, "priority", 100)) == min(
                [int(getattr(a, "priority", 100)) for a in rows] or [100]
            ),
            # 额度：查得到的显示数值，查不到的说清原因（不显示 0）。
            "quota_supported": can_query,
            "quota": (str(getattr(account, "quota_label", "") or "") if can_query
                      else quota.UNSUPPORTED_REASON.get(channel, "")),
            # 查过但失败时，把原因也带出来——否则用户只看到空白，
            # 不知道是"没查过"还是"查失败"。
            #
            # 🔴 凭据已过期/失效时**必须补一句**（2026-12-04 用户截图）：
            # CodeArts 的凭据是 2 小时寿命，过期后额度查询必然 400，
            # 而 `quota_error` 只在**刷新过额度之后**才有值 ——
            # 没刷过时额度区是一片空白，用户看到"凭证过期"却不知道
            # 额度为什么没有，也分不清"没查过"与"查失败"。
            "quota_error": _quota_error_hint(account, health_state, can_query),
            # 检测按钮：探测该账号的模型可用性。
            "probe": not _EMBEDDED or channel in _MOBILE_CHAT,
            "probeLabel": "检测",
        }
        items.append(item)

    group: dict[str, Any] = {
        "title": channel_label,
        "count": len(items),
        "items": items,
        # 🔴 **真实渠道 id 放这里，不要指望前端从 `title` 反推**。
        # 2026-12-01 的 bug：分组标题是**显示名**（"TRAE" / "Qoder 国际版"），
        # 而插件里的 channel 是 `"trae"` / `"qoder"` ——
        # 前端把 title 当 channel 传，大小写不匹配 → 批量启停报
        # "没有 TRAE 的账号"，看起来像"点了没反应"。
        "channel": channel,
        # 一键领取：只有上游真支持时才出现。
        "groupAction": "channel.claim" if can_claim else "",
        # 🔴 文案按渠道语义走（`quota.claim_kind_label`）：
        # Loomy 是「初始化今日额度」、Raccoon 是「领取登录奖励」，
        # 一律写"一键领取/今日已签到"会让用户以为每天都能点。
        "groupActionLabel": quota.claim_kind_label(channel) if can_claim else "",
        "groupActionHint": (
            f"向该渠道每个账号{quota.claim_kind_label(channel)}" if can_claim
            else quota.UNSUPPORTED_REASON.get(channel, "")
        ),
        # ══ 分组按钮列表（2026-12-01 用户要求）════════════════════════
        #
        # 用户原话：「不应该还有个一键刷新凭证的按钮吗就是每个渠道的
        # 一键领取的左侧」。
        #
        # 早先只支持**一个** `groupAction`，所以要放两个按钮就必须改成数组。
        # 顺序即界面顺序：**刷新凭证在左，一键领取在右**（按用户要求）。
        #
        # 🔴 只放该渠道真能做的动作：
        # - `channel.refresh` 需要 `credential_health.can_refresh()` 为真；
        # - `channel.claim` 需要 `quota.supports(channel, "claim")` 为真。
        # 两个都不支持的渠道（如 ZCode）就不出现按钮组，
        # 只在 `groupActionHint` 里说明原因。
        "groupActions": _channel_group_actions(
            channel, can_claim, refreshable=any(row.get("refresh") for row in items) if _EMBEDDED else None),
        # 🔴 **账号分组不挂批量启停**（2026-12-01 用户要求）：
        # 「上面的账号不需要启动和停用的按钮」。
        # 账号区管的是"哪个号能用"，模型开关属于模型区——
        # 两个区放同样的按钮只会让用户不知道自己在开哪个。
        # 批量启停只出现在 `_channel_model_group`（模型清单）里。
    }
    return group


def _save_pool_state() -> None:
    """把号池的**运行时状态**（冷却、失败计数、最近使用）落盘。

    🔴 为什么需要：`gateway.chat` 会在失败账号上调 `pool.mark_failure`，
    那只是改内存里的 `Account` 对象。不落盘的话冷却状态活不过一次重启，
    于是积分耗尽的号会被**每次**优先选中、每次都失败——用户看到的是
    "明明有能用的号，却总是报错"（2026-12-01 实测踩到）。
    """
    try:
        STORE.save()
    except Exception:  # noqa: BLE001 [EXC-留痕] 落盘失败不该让响应本身失败
        _LOG.warning("号池状态落盘失败（不影响本次响应）", exc_info=True)


def _fetch_models_for(account: Any) -> list[str]:
    if account.channel == "trae":
        from trae_sender import fetch_models

        return [item["id"] for item in fetch_models(account)]
    """按渠道取模型 id 列表（兼容旧调用点）。"""
    return [item["id"] for item in _fetch_model_entries(account)]


def _fetch_model_entries(account: Any) -> list[dict[str, Any]]:
    """按渠道取模型目录**含元数据**。

    🔴 **不能统一走 OpenAI 的 `/models`**：各渠道的目录来源完全不同——
    - `workbuddy`/`buddy`：`GET /v3/config`（**实时下发**，含每个模型的 credits，
      免费模型就在里面，如 `hy4flash-free` 是 `x0.00 credits`）；
    - `qoder`/`qodercn`：静态表（上游没有公开目录端点，实测三个候选全 404）；
    - `zcode`：`GET /api/v1/client/configs` 的 `data.builtinModels`；
    - `trae`：`POST /api/ide/v1/batch_get_detail_param` 的 `chat` 组；
    - `cline`：`GET /api/v1/models`；
    - 其余：OpenAI 兼容的 `/models`。
    """
    channel = str(getattr(account, "channel", "") or "")
    if channel in ("workbuddy", "buddy"):
        from buddy_sender import fetch_models

        return fetch_models(account)
    if channel in ("qoder", "qodercn"):
        return [dict(item) for item in qoder_mod.QODER_MODELS]
    if channel == "trae":
        from trae_sender import fetch_model_catalog as trae_models

        return trae_models(account)
    if channel == "cline":
        from cline_sender import fetch_models as cline_models

        return cline_models(account)
    if channel == "zcode":
        from zcode_sender import fetch_models as zcode_models

        return zcode_models(account)
    if channel == "codearts":
        # 🔴 CodeArts 不走 OpenAI 兼容的 `/models`（2026-12-01）：
        # 它要华为云 AK/SK V4 签名。没有这个分支时会走兜底逻辑，
        # 结果永远是「上游没返回模型」——账号导进来了却用不了。
        from codearts_models import fetch_models as codearts_models

        return codearts_models(account)
    if channel == "minimax":
        from minimax_sender import fetch_models as minimax_models

        return minimax_models(account)
    if channel == "loomy":
        from loomy_sender import fetch_models as loomy_models

        return loomy_models(account)
    if channel == "raccoon":
        from raccoon_sender import fetch_models as raccoon_models

        return raccoon_models(account)
    if channel == "codearts":
        from codearts_sender import fetch_models as codearts_models

        return codearts_models(account)
    if channel == "gemini":
        from gemini_sender import fetch_models as gemini_models

        return gemini_models(account)
    return [{"id": mid, "name": mid} for mid in list_models(
        base_url=account.base_url, api_key=account.api_key)]


def _model_meta_of(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把模型目录条目压成 `{id: 元数据}`，只留对用户有意义的字段。

    🔴 `free` **只在能确定时写**：上游给了 `x0.00 credits` 才算免费。
    没数据就不写这个键——"没数据"和"免费"是两件事，混为一谈会让用户
    以为所有模型都免费。
    """
    out: dict[str, dict[str, Any]] = {}
    for item in entries:
        model_id = str(item.get("id") or "")
        if not model_id:
            continue
        meta: dict[str, Any] = {}
        if item.get("name") and item["name"] != model_id:
            meta["name"] = str(item["name"])
        context = item.get("context_window")
        if isinstance(context, int) and context > 0:
            meta["context_window"] = context
        if item.get("supports_image"):
            meta["image"] = True
        if isinstance(item.get("reasoning_effort_options"), list):
            meta["reasoning_effort_options"] = item["reasoning_effort_options"]
        if item.get("trae_function"):
            meta["trae_function"] = item["trae_function"]
        # 免费标记：只认上游明确给的零值。
        if item.get("is_free") is True:
            meta["free"] = True
        credits_raw = str(item.get("credits_raw") or "")
        if credits_raw:
            meta["credits"] = credits_raw
        elif item.get("credits") is not None:
            # 有的渠道只给数字（qoder 的 price_factor）。
            # 🔴 单位不能瞎写 "credits"——qoder 的是**倍率**不是额度，
            # 写成 credits 会让用户以为是剩余额度。
            meta["credits"] = f"x{float(item['credits']):.2f}"
        if meta:
            out[model_id] = meta
    return out


def _channel_models_hint(channel: str) -> list[str]:
    """取该渠道**已有账号**的模型目录，给新同步进来的号当初始目录。

    ## 为什么需要它（2026-12-04 用户报「trae 少了个账号」时发现）

    同步只搬**凭据**（凭据库是唯一有 token 的地方），不搬模型目录 ——
    模型目录是本端向上游逐个账号拉出来的。所以新号同步进来后是「0 个模型」。

    危害不止是显示不好看：`pool.candidates()` 只挑**持有该模型**的号，
    没有模型目录的号**永远不会被路由到**。用户看到"号在里面"，实际用不上。

    同一渠道下的号共用一个上游网关，可用模型集合相同，
    所以直接沿用同渠道已有目录是安全的（比空表准确得多）。

    🔴 只取**真实发现过**的模型（`models ∪ discovered`），
    不虚构；该渠道一个号都没有目录时返回空表，等用户点「刷新模型」。
    """
    hint: set[str] = set()
    for account in STORE.snapshot():
        if account.channel != channel:
            continue
        hint.update(account.model_ids())
    return sorted(model for model in hint if model and model.strip())


def _persist(channel: str, credential: dict[str, Any], *,
             base_url: str, models: list[str] | None = None) -> dict[str, Any]:
    """登录/粘贴凭据的统一入池路径（单一属主：写入规则只在这里）。

    - 按 `(channel, name)` 去重：同一渠道同一个账号重复登录 = 更新凭据，不堆条目；
    - 凭据不可用（`build_account_fields` 返回空）⇒ 返回 `{}`，**不入池也不报成功**；
    - 写盘失败会抛给调用方（避免"界面说存了、磁盘上没有"）。

    🔴 `models` 现在**从凭据里取**（`credential["models"]`），不再恒传空列表：
    登录适配器知道自己的模型目录（如 Qoder 是静态表），登录成功就该一起写进号池。
    早先恒传 `[]`，界面显示"0 个模型"，用户以为账号废了（2026-12-01 实锤）。
    """
    fields = credentials.build_account_fields(channel, credential)
    if not fields:
        return {}
    # 显式传入的 models 优先；否则用凭据自带的那份（适配器写入的目录）。
    resolved_models = list(models) if models else [
        str(m) for m in (credential.get("models") or []) if str(m).strip()
    ]
    with STORE.lock:
        uid = str(credential.get("uid") or "").strip() if channel == "trae" else ""
        existing = None
        if uid:
            existing = next(
                (account for account in STORE.accounts if account.channel == channel
                 and str(account.credential_meta.get("uid") or "").strip() == uid),
                None,
            )
        # TRAE 重新授权按 UID 识别。只有没有 UID 的旧记录可以按名称补齐。
        if existing is None:
            name_key = _normalize_account_name(fields["name"])
            existing = next(
                (account for account in STORE.accounts if account.channel == channel
                 and _normalize_account_name(account.name) == name_key
                 and (channel != "trae" or not str(account.credential_meta.get("uid") or "").strip())),
                None,
            )
        if existing is not None:
            existing.api_key = fields["api_key"]
            existing.credential_kind = fields["credential_kind"]
            existing.credential_meta = fields["credential_meta"]
            if channel == "trae":
                pool.clear_auth_failure(existing)
            if base_url:
                existing.base_url = base_url
            if resolved_models:
                existing.models = list(resolved_models)
            STORE._save()
        else:
            stored = pool.new_account(
                channel=channel, name=fields["name"],
                base_url=base_url, api_key=fields["api_key"],
                models=list(resolved_models), priority=100,
            )
            stored.credential_kind = fields["credential_kind"]
            stored.credential_meta = fields["credential_meta"]
            STORE.upsert(stored)
    return {**fields, "persisted": True}


def _public_credential(channel: str, credential: dict[str, Any] | None) -> dict[str, Any]:
    """登录结果的**对外视图**：只说登到哪个账号、什么时候过期，**不回显任何凭据**。"""
    result = credentials.describe(channel, credential)
    if _EMBEDDED:
        result["chat_ready"] = channel in _MOBILE_CHAT
        result["note"] = ("本机可查询和领取额度；聊天请使用电脑账号池。" if channel == "qodercn"
                          else "" if result["chat_ready"] else "此渠道不在手机本机聊天范围。")
    return result


def _normalize_account_name(name: str) -> str:
    """账号名归一化键：去掉**所有空白**并转小写。

    同一个账号在两处存的名字会因为空白而不同，直接字符串比较必然匹配失败：

    | 来源 | 名字 |
    |---|---|
    | 号池（登录时写入） | `Angel Carmen` / `ZCode 账号` / `Qoder 国内版 CAjf` |
    | 凭据库（上游 nickname） | `AngelCarmen` / `ZCode账号` / `Qoder国内版 CAjf` |

    我用未归一化的名字跑同步，结果是**每个号都多出一条重复**：
    号池里同时出现 `trae/153******84` 和 `trae/用户9768372159676`…
    这比"不同步"更糟 —— 用户会看到两套并行的账号，额度统计全乱。

    中文与全角空格也一并处理：`re.sub(r"\\s+", "", ...)` 覆盖
    `\u3000`（全角空格）与 `\u00a0`（不换行空格）。
    """
    import re

    return re.sub(r"\s+", "", str(name or "")).lower()


#: `_remote_refs` 的缓存：`(读取时刻, ref 集合)`。
#:
#: 面板每次刷新都会调它（`_account_group` 要给每个号判"孤儿"），
#: 而 `.credentials.yaml` 是 11KB、含长 token 的文件 —— 每次重解析没必要。
#: 5 秒足够新鲜（同步是手动触发的），也足以扛住一次面板渲染里的多次调用。
_REMOTE_REFS_CACHE: tuple[float, frozenset[str]] | None = None
_REMOTE_REFS_TTL = 5.0


def _remote_refs() -> frozenset[str]:
    """对端凭据库里现存的 `ref` 名集合（带 5 秒缓存，失败返回空集合）。

    🔴 **读不到时返回空集合，而不是"全部算孤儿"**：
    `_account_group` 用 `ref not in _remote_refs()` 判孤儿，若读失败返回空集合，
    所有带 ref 的账号都会被标成孤儿 —— 那是**误报**，比不标记更糟。
    所以这里在异常时返回一个"什么都不能证明"的特殊值：None 语义用空集表示，
    但调用方会额外确认文件存在（见 `credentials_available`）。
    """
    global _REMOTE_REFS_CACHE
    now = time.time()
    if _REMOTE_REFS_CACHE is not None:
        stamp, cached = _REMOTE_REFS_CACHE
        if now - stamp < _REMOTE_REFS_TTL:
            return cached
    try:
        refs = frozenset(credential_store.read_refs().keys())
    except OSError:
        return frozenset()
    _REMOTE_REFS_CACHE = (now, refs)
    return refs


def _refresh_account_credential(channel: str, display: str, ref_name: str,
                               fields: dict[str, Any]) -> int:
    """把 `.credentials.yaml` 里的新凭据写进**已存在**的账号。返回 1/0。

    ## 匹配优先级（顺序很重要，每一级都有实测依据）

    1. **`uid` 相同** → 同一个号。这是最硬的身份：
       trae 的旧账号叫 `153******84`（手机号），重新登录后昵称变成
       `用户9768372159676`，但两边的 `credential_meta.uid` 都是
       `1079091963108554` —— **只有 uid 能认出这是同一个号**。
    2. **`xdpool_ref` 相同** → 同一个号（同一份凭据被重新导出）。
    3. **名字归一化后相同** → 视为同一个号（昵称基本不变的情形）。

    🔴 **绝不因为"名字相同"就覆盖一个已有**不同**身份（uid/ref）的账号**：
    那是两个真实账号（同一人登录了两次不同号），覆盖会静默丢掉一个。
    所以第 3 条只匹配"没有任何身份标识的账号"。
    """
    meta = fields.get("credential_meta") or {}
    target_key = _normalize_account_name(display)
    incoming_uid = str(meta.get("uid") or "").strip()
    with STORE.lock:
        target = None
        # 1) uid —— 最可靠。
        if incoming_uid:
            target = next(
                (a for a in STORE.accounts
                 if a.channel == channel
                 and str((a.credential_meta or {}).get("uid") or "").strip() == incoming_uid),
                None,
            )
        # 2) 凭据 ref。
        if target is None:
            target = next(
                (a for a in STORE.accounts
                 if str((a.credential_meta or {}).get("xdpool_ref") or "") == ref_name),
                None,
            )
        # 3) 归一化名字，**只匹配没有身份标识的账号**。
        if target is None:
            target = next(
                (
                    a for a in STORE.accounts
                    if a.channel == channel
                    and _normalize_account_name(a.name) == target_key
                    and not (a.credential_meta or {}).get("xdpool_ref")
                    and not str((a.credential_meta or {}).get("uid") or "").strip()
                ),
                None,
            )
        if target is None:
            return 0
        target.api_key = str(fields.get("api_key") or "")
        target.credential_kind = str(fields.get("kind") or target.credential_kind)
        target.credential_meta = dict(meta)
        if channel == "trae":
            pool.clear_auth_failure(target)
        STORE._save()
    return 1


def _qoder_relay() -> Any:
    """Qoder 的信封 SSE 解包器（延迟 import：wasmtime 缺失时不影响其它渠道）。"""
    from qoder_sender import iter_openai_sse

    return iter_openai_sse


#: 协议 → relay 实现。**没登记的就是标准 OpenAI 形状**（直通）。
#:
#: 为什么必须显式列表而不是 if/else 散落：以后每加一个非 OpenAI 形状的渠道，
#: 都要在这里登记；漏登记的后果是"200 但不出字"，而那种失败不会自己暴露。
_RELAY_IMPORTS: dict[str, tuple[str, str]] = {
    "qoder": ("qoder_sender", "iter_openai_sse"),
    "trae": ("trae_sender", "iter_openai_sse"),
    # ZCode 与 MiniMax 都是 Anthropic SSE（content_block_delta），
    # 形状一致，所以共用一个转换器（ZCode 那个已经处理了
    # "200 但无内容"的权益判定，MiniMax 同样会有这种情况）。
    "zcode": ("zcode_sender", "iter_openai_sse"),
    "minimax": ("zcode_sender", "iter_openai_sse"),
    # Gemini 是 Code Assist 内部 RPC：帧里多一层 `response` 包装，
    # 且 `part.thought` 要区分思考与正文，所以用自己的转换器。
    "gemini": ("gemini_sender", "iter_openai_sse"),
    # 以下都是标准 OpenAI SSE，走共享骨架。
    # loomy / raccoon / codearts 的请求形状各有方言，但**响应**是标准 OpenAI。
}


def _relay_for(protocol: str) -> Any:
    """按协议取 SSE 转换器；未知协议返回标准直通。"""
    spec = _RELAY_IMPORTS.get(protocol)
    if spec is None:
        return gateway.sse_relay
    module_name, func_name = spec
    try:
        module = __import__(module_name, fromlist=[func_name])
        return getattr(module, func_name)
    except Exception:  # noqa: BLE001 [EXC-留痕] 缺依赖时退回直通，但要留痕
        _LOG.warning("%s 的 SSE 转换器不可用，退回直通（可能解析不出内容）", protocol)
        return gateway.sse_relay


#: 这些协议的响应**不是** OpenAI JSON，非流式必须先解包再聚合。
#:
#: 🔴 `buddy` / `workbuddy` 也必须在这里（2026-12-05 真机踩到）：
#: `send_buddy` 里写着 `body["stream"] = True` —— 它**总是**要流式响应
#: （上游对 workbuddy.ai 的非流式请求直接回 `11101 non-stream not supported`）。
#: 所以即使客户端发的是 `stream:false`，拿回来的也是 SSE 流；
#: 走 `response.json()` 会得到 `null`，用户看到「HTTP 200 但正文是 null」。
_NON_JSON_PROTOCOLS = frozenset(
    {"trae", "qoder", "zcode", "buddy", "workbuddy", "minimax"}
)


def _needs_stream_unwrap(protocol: str) -> bool:
    """这个协议的响应体需要先按事件流解包吗（非流式路径用）。"""
    return protocol in _NON_JSON_PROTOCOLS


def _aggregate_stream(chunks: Any) -> dict[str, Any]:
    """把（已转成 OpenAI 形状的）SSE 片段聚合成一条完整 `chat.completion`。

    ## 为什么要聚合

    客户端发的是**非流式**请求（`stream:false`），期待一整条 JSON。
    而上游回的是事件流，`response.json()` 直接崩。
    所以先按渠道的转换器把它转成标准 OpenAI SSE 片段，再把 delta 拼起来。

    ## 只做必要的拼接

    - `content` / `reasoning_content`：逐片拼接；
    - `tool_calls`：按 `index` 合并（同一 index 的 arguments 继续拼）；
    - `finish_reason`：取最后一个非空值（没有就给 `stop`）。

    🔴 拼不出来内容时**如实返回空串**，不编造 ——
    调用方看到空 content 会知道"上游没给内容"，
    比给一句假话要好。
    """
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason = ""
    model = ""
    usage: dict[str, Any] = {}

    for raw in chunks:
        if not isinstance(raw, (bytes, bytearray)):
            continue
        for line in raw.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            blob = line[5:].strip()
            if not blob or blob == "[DONE]":
                continue
            try:
                frame = json.loads(blob)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "model_error":
                raise ValueError(str(frame.get("message") or "上游返回错误"))
            if isinstance(frame.get("error"), dict):
                # 流内错误：交给调用方按失败处理，别伪装成空回答。
                raise ValueError(str(frame["error"].get("message") or "上游返回错误"))
            model = str(frame.get("model") or model)
            if isinstance(frame.get("usage"), dict):
                usage = frame["usage"]
            for choice in frame.get("choices") or []:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta") or {}
                if isinstance(delta, dict):
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        content_parts.append(piece)
                    think = delta.get("reasoning_content")
                    if isinstance(think, str) and think:
                        reasoning_parts.append(think)
                    for call in delta.get("tool_calls") or []:
                        if not isinstance(call, dict):
                            continue
                        index = int(call.get("index") or 0)
                        slot = tool_calls.setdefault(index, {
                            "id": call.get("id") or "",
                            "type": call.get("type") or "function",
                            "function": {"name": "", "arguments": ""},
                        })
                        fn = call.get("function") or {}
                        if isinstance(fn, dict):
                            if fn.get("name"):
                                slot["function"]["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += fn["arguments"]
                        if call.get("id"):
                            slot["id"] = call["id"]
                if choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])

    message: dict[str, Any] = {"role": "assistant",
                               "content": "".join(content_parts)}
    if reasoning_parts:
        message["reasoning_content"] = "".join(reasoning_parts)
    if tool_calls:
        message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
    body: dict[str, Any] = {
        "id": f"chatcmpl-pool-{int(time.time() * 1000)}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": finish_reason or "stop",
        }],
    }
    if usage:
        body["usage"] = usage
    return body


#: 模型类别推断（2026-12-01 用户要求标注 conversations/drawing/video/music/ppt）。
#:
#: 🔴 **顺序有意义**：越具体的类别越先判。
#: `gpt-4o-audio-preview` 同时含 `gpt-4o`（对话）和 `audio`（音频），
#: 但它是音频模型；`sora-2-image-to-video` 含 image 却是视频。
#: 判错的成本只是"标签标错"，用户点一下就能改 —— 比要求必须手填类别低得多。
_KIND_RULES: tuple[tuple[str, str], ...] = (
    ("embedding", r"(?:^|[-_/])(?:text-)?embed(?:ding)?(?:[-_/]|$)|bge[-_]|m3e[-_]|gte[-_]|jina[-_]embed"),
    ("audio", r"(?:^|[-_/])(?:audio|music|tts|speech|voice|song|whisper|suno|elevenlabs|musicgen|stable[-_]audio)(?:[-_/]|$)|audio[-_]preview|音乐|语音|音频"),
    # video 早于 image：`sora-2-image-to-video` 含 image 但是视频。
    ("video", r"(?:^|[-_/])(?:sora|veo|kling|pika|runway|gen-?3|hunyuan-?video|wan|x-?video|cogvideo|seedance|vidu|hailuo|moviegen)(?:[-_/]|$)|[-_]video(?:[-_/]|$)|image[-_]to[-_]video|i2v|t2v"),
    # vision 早于 image：`qwen-vl-max` 能读图但不出图。
    ("vision", r"(?:^|[-_/])(?:vl|vision|llava|internvl|cogvlm|pixtral|molmo|qwen[-_]?vl)(?:[-_/]|$|\d)|[-_]vl[-_]|[-_]vl$|gpt-4o(?!-audio)|视觉"),
    ("image", r"(?:^|[-_/])(?:dall-?e|sd|sdxl|stable[-_]diffusion|flux|midjourney|imagen|grok[-_]?image|qwen[-_]?image|seedream|kandinsky|ideogram|recraft|kolors|playground)(?:[-_/]|$|\d)|[-_]image(?:[-_/]|$)|text[-_]to[-_]image|t2i|绘画|生图|绘图|nano[-_]?banana|[-_]banana(?:[-_/]|$)"),
    ("ppt", r"(?:^|[-_/])(?:ppt|pptx|slide|slides|presentation|gamma)(?:[-_/]|$)|演示文稿|幻灯片"),
)


def _detect_model_kind(name: str) -> str:
    """按模型名推断类别；认不出就当对话（多数模型是对话）。

    与前端 `lib/modelKind.ts` 保持同一套关键词 —— 两边都推一遍是刻意的：
    插件不知道自己会不会被面板前置过滤，前端也不知道插件给了什么。
    """
    text = (name or "").strip()
    if not text:
        return ""
    for kind, pattern in _KIND_RULES:
        if re.search(pattern, text, re.IGNORECASE):
            return kind
    return "chat"


def _is_loopback(handler: BaseHTTPRequestHandler) -> bool:
    host = (handler.client_address or ("", 0))[0]
    return host in ("127.0.0.1", "::1", "localhost")


#: 进程退出时用来唤醒每日刷新线程（它平时在 `Event.wait(600)`）。
_STOP_EVENT = threading.Event()


def _refresh_models_core(only_channel: str = "") -> dict[str, Any]:
    """刷新模型目录的核心（HTTP 端点与每日定时任务共用）。

    `only_channel` 非空时只刷该渠道 —— 面板上每个模型分组都有
    「刷新模型」按钮，只刷一个渠道更快，也不会因为别的渠道挂了而整体失败。
    """
    accounts = STORE.snapshot()
    if only_channel:
        accounts = [a for a in accounts if a.channel == only_channel]
    updated = 0
    auth_changed = False
    errors: dict[str, str] = {}
    for account in accounts:
        old_credentials = account.credential_meta
        try:
            entries = _fetch_model_entries(account)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 单个号失败不拖垮整批
            errors[account.id] = str(exc)[:120]
            if (account.channel == "trae" and getattr(exc, "status", None) == 401
                    and account.credential_meta is old_credentials):
                pool.mark_failure(account, status=401)
                auth_changed = True
            continue
        if account.credential_meta is not old_credentials:
            errors[account.id] = "刷新期间凭据已更新，请重新刷新目录"
            continue
        if not entries and account.channel != "trae":
            errors[account.id] = "上游没返回模型（或该号不可用）"
            continue
        pool.mark_discovered(
            account,
            [str(item["id"]) for item in entries],
            # 元数据（含免费标记）一起存：面板要靠它标"免费"。
            meta=_model_meta_of(entries),
        )
        if account.channel == "trae" and account.auth_failures:
            pool.clear_auth_failure(account)
        updated += 1
    if updated or auth_changed:
        STORE.save()
    total = len(pool.all_models(STORE.snapshot()))
    return {
        "ok": updated > 0, "updated": updated,
        "total_accounts": len(accounts), "total_models": total, "errors": errors,
        "reason": next(iter(errors.values()), "") if not updated else "",
    }


def _mark_models_refreshed(moment: float) -> None:
    """记下刷新时间并落盘（失败也要记，见 `model_refresh.run_once` 注释）。"""
    STORE.models_refreshed_at = float(moment)
    try:
        STORE.save()
    except OSError as exc:
        _LOG.warning("写 models_refreshed_at 失败：%s", exc)


def _start_daily_model_refresh() -> threading.Thread:
    """起后台线程：**每天**自动刷一次模型目录（2026-12-01 用户要求）。

    ## 与「探测必须手动」的关系

    用户先前明确要求探测只能手动（「在你点按钮时才跑」），那条**仍然有效**：
    探测会消耗额度，绝不能自动跑。

    这里只拉模型目录，不发起任何生成请求、不消耗额度 ——
    两者不是同一类行为，不能因为"都要自动化"就一起放行。

    ## 为什么每 10 分钟醒一次而不是 sleep(24h)

    进程可能被重启（本会话就重启过十几次）。用"每 10 分钟检查一次是否到期"
    能把重启后错过的刷新补上；`sleep(24h)` 一旦进程重启就永远等不到。
    到期判断靠持久化的 `STORE.models_refreshed_at`，重启不丢。
    """
    def loop() -> None:
        while not _STOP_EVENT.is_set():
            try:
                model_refresh.run_once(
                    last_refreshed_at_getter=lambda: STORE.models_refreshed_at,
                    refresh_all=_refresh_models_core,
                    mark_refreshed=_mark_models_refreshed,
                    logger=_LOG,
                )
            except Exception as exc:  # noqa: BLE001 [EXC-留痕] 定时任务不能把进程带崩
                _LOG.warning("每日模型刷新线程异常：%s", exc)
            _STOP_EVENT.wait(600)

    thread = threading.Thread(target=loop, name="model-daily-refresh", daemon=True)
    thread.start()
    return thread


#: 自动续期的巡检间隔（秒）。10 分钟——阈值是 12 小时，不需要更密；
#: 但进程可能重启，所以用固定轮询而不是 sleep(12h)。
AUTO_REFRESH_TICK_SECONDS = 600


def _auto_credential_refresh_once() -> dict[str, Any]:
    """跑一轮凭据自动续期（独立函数便于测试与线程调用）。"""
    store = STORE
    store.save_pending_renewal()
    return credential_auto_refresh.run_once(
        store.snapshot(),
        renew=lambda account, now: store.renew_credential(account, automatic=True, now=now),
        logger=_LOG,
    )


def _start_auto_credential_refresh() -> threading.Thread:
    """起后台线程：凭据剩余 ≤12 小时自动续期（2026-12-17 用户要求）。

    - 到期前主动续，避免过期后上游拒绝刷新；
    - 单次续期未到渠道上限会连续续（见 `credential_auto_refresh`）；
    - 只读/写本地号池与续期端点，不发起对话、不消耗额度。
    """
    def loop() -> None:
        while not _STOP_EVENT.is_set():
            try:
                _auto_credential_refresh_once()
            except Exception as exc:  # noqa: BLE001 [EXC-留痕] 定时任务不能把进程带崩
                _LOG.warning("凭据自动续期线程异常：%s", exc)
            _STOP_EVENT.wait(AUTO_REFRESH_TICK_SECONDS)

    thread = threading.Thread(target=loop, name="credential-auto-refresh", daemon=True)
    thread.start()
    return thread



class Handler(BaseHTTPRequestHandler):
    server_version = "FreePool/0.1"

    # ── 响应工具 ──────────────────────────────────────────────────────────
    def _json(self, payload: Any, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _error(self, status: int, message: str, code: str = "bad_request") -> None:
        self._json(gateway.error_body(message, code), status)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _bearer(self) -> str:
        header = self.headers.get("Authorization") or ""
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def log_message(self, *args) -> None:
        _LOG.info("%s - %s", self.address_string(), args[0] if args else "")

    # ── 路由 ──────────────────────────────────────────────────────────────
    def do_GET(self) -> None:
        try:
            return self._dispatch_get()
        except SaveError as exc:
            _LOG.error("GET %s 写盘失败：%s", self.path, exc)
            return self._error(500, str(exc), "save_failed")

    def _dispatch_get(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/admin/") and not self._admin_ok():
            return
        if path in ("/ready", "/healthz"):
            return self._json({"ok": True, "accounts": len(STORE.snapshot())})
        if path == "/v1/models":
            if self._bearer() != STORE.gw_key:
                return self._error(401, "网关 key 无效", "unauthorized")
            accounts = _local_chat_accounts(STORE.snapshot())
            # 用 all_models（声明 + 发现）：只给"声明过的"会让刷新过目录却看不到模型。
            # 路由侧仍走 `supports()`，它同样认可发现到的模型，两边口径一致。
            return self._json(gateway.models_payload(accounts, pool.all_models(accounts)))
        if path == "/channels":
            #: 渠道清单（2026-12-01 用户要求「对话模型里按渠道分组」）。
            #
            # 用户原话：「不是 127.0.0.1,而是 trae 然后下方是 trae 的勾选模型,
            # 再是 workbuddy 国际版…」
            #
            # 没有这份清单，核心只能按**地址**分组（`127.0.0.1`）——
            # 因为 `/v1/models` 是扁平列表、不含"这个模型属于哪个渠道"。
            #
            # 与 `/v1/models` 用同一把网关 key：它描述的正是那批模型的分组，
            # 两边的可见性必须一致（否则拿到分组却看不到模型）。
            if self._bearer() != STORE.gw_key:
                return self._error(401, "网关 key 无效", "unauthorized")
            accounts = _local_chat_accounts(STORE.snapshot())
            by_channel: dict[str, list[dict[str, Any]]] = {}
            for model in gateway.models_payload(accounts, pool.all_models(accounts))["data"]:
                by_channel.setdefault(model.get("channel", "未分类"), []).append(model)
            return self._json({
                "channels": [
                    {
                        "id": channel,
                        "name": CHANNEL_CATALOG.get(channel, (channel,))[0],
                        "models": [model["id"] for model in models],
                        "model_labels": [model.get("name", model["id"]) for model in models],
                    }
                    for channel, models in sorted(by_channel.items())
                ],
            })
        if path == "/admin/accounts":
            if not self._admin_ok():
                return
            return self._json({"accounts": [a.public_view() for a in STORE.snapshot()]})
        if path.startswith("/admin/login/status"):
            # 🔴 传 self.path（含查询串）：上面的 `path` 已经被 `split("?")` 截断，
            # 用它解析 session 永远是空的（2026-12-01 踩到，表现为「缺 session」400）。
            return self._login_status(self.path)
        if path == "/admin/gateway-key":            # 供核心代探模型用（2026-12-01）。
            #
            # ## 为什么需要它
            #
            # `/v1/models` 要求网关 key，而前端不知道这把 key（它由插件生成、
            # 只存在本插件的 state.json 里）。于是「探测模型」永远 401，
            # 号池的模型拉不回来 —— 用户看到的是「对话框里没有号池模型」。
            #
            # ## 为什么这样安全
            #
            # - **只接受回环 + admin key**：同机其它进程也不能读取；
            # - 返回的是"访问本网关的口令"，不是上游凭据 ——
            #   方向是 核心→插件，而不是 插件→上游；
            # - 上游 api_key 仍然只留在插件进程内，核心拿不到。
            if not _is_loopback(self):
                return self._error(403, "只接受本机访问", "forbidden")
            return self._json({"ok": True, "key": STORE.gw_key})
        if path == "/admin/panel-data":
            # 面板数据源（Demiurge 的面板绑定会读这里）。**只读、只给汇总**，
            # 不含任何 api_key（`public_view` 已抹掉）。
            #
            # 🔴 这里仍要求统一的 admin key。核心通过注册表注入请求头，
            # 不把口令写进 plugin.json。响应只给计数与脱敏视图，不含上游凭据。
            if not _is_loopback(self):
                return self._error(403, "只接受本机访问", "forbidden")
            return self._json(panel_data(STORE.snapshot()))
        return self._error(404, f"没有这个路径：{path}", "not_found")

    def do_POST(self) -> None:
        # 🔴 兜底：任何处理器抛 `SaveError`（写盘失败）都转成可读的 500，
        # 而不是让它穿透出去把连接掐断（2026-12-04 实测 `RemoteDisconnected`）。
        try:
            return self._dispatch_post()
        except SaveError as exc:
            _LOG.error("POST %s 写盘失败：%s", self.path, exc)
            return self._error(500, str(exc), "save_failed")

    def _dispatch_post(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/admin/") and not self._admin_ok():
            return
        if path == "/v1/chat/completions":
            return self._chat()
        if path == "/admin/accounts":
            return self._upsert_account()
        if path.startswith("/admin/accounts/") and path.endswith("/delete"):
            return self._delete_account(path)
        if path.startswith("/admin/accounts/") and path.endswith("/probe"):
            return self._probe_account(path)
        if path == "/admin/refresh-models":
            return self._refresh_models()
        # 账号行级动作（2026-12-03，对齐 xdpool 的「优先 / 领取」）。
        if path == "/admin/account-priority":
            return self._set_account_priority()
        if path == "/admin/account-claim":
            return self._claim_one_account()
        if path == "/admin/toggle-model":
            return self._toggle_model()
        if path == "/admin/proxy-mode":
            # 上游代理模式（2026-12-06 用户要求的下拉）。默认直连。
            return self._set_proxy_mode()
        if path == "/admin/routing-policy":
            return self._routing_policy()
        if path == "/admin/probe-models":
            # 🔴 真的发一次最小请求去验模型可用性（用户要求"能观察到"）。
            # 这不是读文档猜，是拿真实响应判定。
            return self._probe_models()
        if path == "/admin/refresh-quota":
            return self._refresh_quota()
        if path == "/admin/check-health":
            # 只读本地信息判断凭据状态，不发网络请求（零消耗）。
            return self._check_health()
        if path == "/admin/refresh-credentials":
            return self._refresh_accounts()
        if path == "/admin/claim-quota":
            return self._claim_quota()
        if path == "/admin/models/enable-all":
            return self._bulk_toggle_models(True)
        if path == "/admin/models/disable-all":
            return self._bulk_toggle_models(False)
        if path == "/admin/credentials/import":
            return self._import_credentials()
        if path == "/admin/xdpool/sync":
            return self._sync_xdpool()
        if path == "/admin/login/start":
            return self._login_start()
        if path == "/admin/login/step":
            # 两步式登录（短信）：提交手机号 / 验证码（P0-2）。
            return self._login_phone()
        if path == "/admin/login/paste":
            return self._login_paste()
        return self._error(404, f"没有这个路径：{path}", "not_found")

    # ── 管理面 ────────────────────────────────────────────────────────────
    def _admin_ok(self) -> bool:
        if not _is_loopback(self):
            # 管理面永不对非本机开放：等于把号池交出去。
            self._error(403, "管理接口只接受本机访问", "forbidden")
            return False
        if not ADMIN_KEY or not secrets.compare_digest(
            self._bearer().encode("utf-8"), ADMIN_KEY.encode("utf-8")
        ):
            self._error(401, "管理 key 无效（启动时 --admin-key 指定）", "unauthorized")
            return False
        return True

    def _upsert_account(self) -> None:
        if not self._admin_ok():
            return
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        channel = str(body.get("channel") or "").strip()
        base_url = str(body.get("base_url") or "").strip()
        if not channel or not base_url:
            return self._error(400, "channel 与 base_url 必填")
        if not base_url.startswith(("http://", "https://")):
            return self._error(400, "base_url 必须是 http(s)")
        models = body.get("models") or []
        if not isinstance(models, list) or not models:
            return self._error(400, "models 必填（数组，至少一个模型 id）")
        account = pool.Account(
            id=str(body.get("id") or "") or pool.new_account(
                channel=channel, name="", base_url=base_url, api_key="", models=[],
            ).id,
            channel=channel,
            name=str(body.get("name") or channel),
            base_url=base_url.rstrip("/"),
            api_key=str(body.get("api_key") or ""),
            models=[str(m) for m in models if str(m).strip()],
            # 🔴 不能写 `int(body.get("priority") or 100)`：priority=0 是合法且最高优先，
            # 会被 `or` 当成假值吃成 100，顺序就错了（2026-11-29 踩到）。
            priority=int(body["priority"]) if body.get("priority") is not None else 100,
            enabled=bool(body.get("enabled", True)),
        )
        STORE.upsert(account)
        return self._json({"ok": True, "account": account.public_view()})

    def _refresh_quota(self) -> None:
        """刷新所有账号的额度（2026-12-01 用户要求「账号旁边显示额度」）。

        只查上游**明确支持**的渠道；不支持的保留空串并附原因，
        绝不写 0（那会让用户以为账号没钱了）。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        accounts = STORE.snapshot()
        updated = 0
        errors: dict[str, str] = {}
        for account in accounts:
            if not quota.supports(account.channel, "query"):
                continue
            result = quota.query_quota(account)
            if result.get("ok"):
                account.quota_label = str(result.get("label") or "")
                account.quota_error = ""
                account.quota_at = time.time()
                updated += 1
            else:
                reason = str(result.get("detail") or result.get("reason") or "查询失败")
                account.quota_error = reason[:120]
                errors[account.id] = reason[:120]
        STORE.save()
        return self._json({
            "ok": True, "updated": updated,
            "total": len(accounts), "errors": errors,
        })

    def _claim_quota(self) -> None:
        """给某个渠道（或全部）领取今日额度。

        体：`{"channel": "buddy"}`，省略 channel 表示全渠道。

        🔴 **不支持领取的渠道要如实计入 skipped 并附原因**，
        不能静默跳过——用户点了「一键领取」却什么都没发生，
        会以为按钮坏了。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        channel = str(body.get("channel") or "").strip()

        targets = [
            a for a in STORE.snapshot()
            if not channel or a.channel == channel
        ]
        if not targets:
            return self._json({"ok": False, "reason": "没有可领取的账号"})

        results: list[dict[str, Any]] = []
        claimed = skipped = failed = 0
        for account in targets:
            outcome = quota.claim_quota(account)
            kind = str(outcome.get("kind") or "")
            entry = {
                "account": account.name or account.channel,
                "channel": account.channel,
                "kind": kind,
                "message": str(outcome.get("message") or "")[:160],
                "ok": bool(outcome.get("ok")),
            }
            if kind in ("unsupported", "already", "inactive"):
                skipped += 1
            elif outcome.get("ok") and kind == "claimed":
                claimed += 1
            else:
                failed += 1
            results.append(entry)
            self._readback_claim(account, outcome)

        STORE.save()
        return self._json({
            "ok": claimed > 0 or failed == 0,
            "claimed": claimed, "skipped": skipped, "failed": failed,
            "results": results,
        })

    def _bulk_toggle_models(self, enable: bool) -> None:
        """批量启用/停用某个渠道的全部模型（2026-12-01 用户要求）。

        体：`{"channel": "buddy"}`。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        channel = str(body.get("channel") or "").strip()
        if not channel:
            return self._error(400, "缺 channel")

        touched = 0
        for account in STORE.snapshot():
            if account.channel != channel:
                continue
            targets = set(account.model_ids())
            if enable:
                account.disabled_models = []
            else:
                account.disabled_models = sorted(targets)
            touched += 1
        if touched == 0:
            return self._json({"ok": False, "reason": f"没有 {channel} 的账号"})
        STORE.save()
        return self._json({
            "ok": True, "channel": channel,
            "accounts": touched, "enabled": enable,
        })

    def _check_health(self) -> None:
        """检查所有账号的凭据健康（2026-12-01 用户要求"自动检测标记"）。

        **只读本地信息**（`expires_at` / `blocked`），不发网络请求——
        这样它可以被随时调用而不消耗任何额度或触发风控。
        要真的确认"能不能用"是「检测」按钮（会发真实请求）。

        体：`{"channel": "buddy"}` 可选。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        channel = str(body.get("channel") or "").strip()

        now = time.time()
        rows: list[dict[str, Any]] = []
        for account in STORE.snapshot():
            if channel and account.channel != channel:
                continue
            health = credential_health.credential_state(account, now=now)
            state = str(health.get("state") or "unknown")
            if account.blocked and not (account.channel == "trae" and state == "rejected" and health.get("can_refresh")):
                state = "invalid"
            rows.append({
                "id": account.id,
                "channel": account.channel,
                "account": account.name or account.channel,
                "state": state,
                "detail": str(health.get("detail") or ""),
                "can_refresh": bool(health.get("can_refresh")),
                "refresh_reason": str(health.get("refresh_reason") or ""),
            })
        expired = [r for r in rows if r["state"] == "expired"]
        invalid = [r for r in rows if r["state"] == "invalid"]
        return self._json({
            "ok": True,
            "total": len(rows),
            "expired": len(expired),
            "invalid": len(invalid),
            "refreshable": len([r for r in expired if r["can_refresh"]]),
            "accounts": rows,
        })

    def _refresh_accounts(self) -> None:
        """给过期账号续期（2026-12-01 用户要求"凭证过期的还能刷新"）。

        体：`{"account_id": "xxx"}` 单个，或 `{"channel": "qoder"}` 整批，
        或 `{}` = 所有可续期且已过期的账号。

        🔴 **只续期"过期"的，不碰"失效"的**：
        `invalid`（上游 401/403 拒绝）说明 refresh_token 也废了，
        再续期只会得到又一个 401，白白让用户以为"点了没反应"。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        account_id = str(body.get("account_id") or "").strip()
        channel = str(body.get("channel") or "").strip()

        now = time.time()
        targets = []
        skipped_results = []
        # 🔴 用户**显式点了某个渠道/某个账号**的「刷新凭证」时必须真的去刷，
        # 不管它当前是否已过期（2026-12-04 用户报障）。
        #
        # 早先的判据 `account_id or channel or state == "expired"` 看着像
        # "指定了就刷"，但它仍被上面的 `continue` 挡掉：只有 `expired` 才进
        # targets。于是凭据还剩 1 小时的 CodeArts 点「刷新凭证」得到
        # 「没有需要续期的账号」—— 用户手动要求续期，却被当成
        # "不满足自动续期条件" 拒绝，看起来就是"这个功能没做"。
        #
        # CodeArts 只有 2 小时寿命，用户当然希望提前刷，
        # 而不是等到过期那一刻（过期期间请求全失败）。
        #
        # 自动批量（不指定渠道/账号）仍只刷已过期的 —— 那是"保底修复"。
        explicit = bool(account_id or channel)
        for account in STORE.snapshot():
            if account_id and account.id != account_id:
                continue
            if channel and account.channel != channel:
                continue
            # `blocked`（上游 401/403 拒绝过）不自动刷：refresh_token 多半也废了。
            # 但**显式点名**时仍尝试一次 —— 用户可能刚重新登录过，
            # `blocked` 是旧状态，直接拒绝会让他以为按钮坏了。
            if account.blocked and not explicit:
                continue
            state = credential_health.credential_state(account, now=now)
            if not explicit and state.get("state") not in {"expired", "rejected"}:
                continue
            if state.get("can_refresh"):
                targets.append(account)
            else:
                kind = "owner-unavailable" if trae_owner.is_dsh_owned(account) else "no-refresh-token"
                skipped_results.append({
                    "account": account.name or account.channel,
                    "channel": account.channel, "kind": kind, "ok": False,
                    "message": str(state.get("refresh_reason") or "此账号缺少续期所需材料")[:160],
                })

        if not targets:
            if skipped_results:
                reasons = [f"{row['account']}：{row['message']}" for row in skipped_results]
                return self._json({
                    "ok": False,
                    "reason": "；".join(reasons),
                    "refreshed": 0, "skipped": len(skipped_results), "failed": 0,
                    "results": skipped_results,
                })
            if explicit:
                return self._json({"ok": False, "reason": f"没有 {channel or account_id} 的账号"})
            return self._json({
                "ok": False,
                "reason": "所有账号的凭据都还在有效期内，无需续期；"
                          "如需提前续期，请点具体渠道或账号的「刷新凭证」",
            })

        results: list[dict[str, Any]] = list(skipped_results)
        refreshed = failed = 0
        skipped = len(skipped_results)
        for account in targets:
            outcome = STORE.renew_credential(account, automatic=False)
            assert outcome is not None
            kind = str(outcome.get("kind") or "")
            entry = {
                "account": account.name or account.channel,
                "channel": account.channel,
                "kind": kind,
                "ok": bool(outcome.get("ok")),
                "message": str(outcome.get("message") or "")[:160],
            }
            if outcome.get("ok") and kind in ("refreshed", "synced"):
                refreshed += 1
            elif kind in ("unsupported", "no-refresh-token", "expired", "owner-unavailable",
                          "owner-unchanged", "refresh-in-progress", "credentials-changed"):
                skipped += 1
            else:
                failed += 1
            results.append(entry)

        return self._json({
            "ok": refreshed > 0,
            "refreshed": refreshed, "skipped": skipped, "failed": failed,
            "results": results,
        })

    def _delete_account(self, path: str) -> None:
        """删掉一个账号。

        🔴 **面板的删除按钮打不到带 key 的路径**：Demiurge 的面板只能声明固定 URL，
        若要求 admin key 就得把 key 写进 plugin.json —— 等于公开管理凭据。
        折中与前几个面板端点一致：**只接受本机来源**，且这个动作只删除、
        不读也不回显任何凭据（响应里只有 `removed` 布尔）。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        account_id = path.split("/")[3]
        before = len(STORE.snapshot())
        removed = STORE.remove(account_id)
        if removed:
            _LOG.info("已删除账号 %s（本机面板操作）", account_id)
        # `removed=False` 不是错误：可能是重复点击，如实回但不报错。
        return self._json({
            "ok": removed,
            "removed": removed,
            "remaining": len(STORE.snapshot()) if removed else before,
            "reason": "" if removed else "没有找到这个账号（可能已被删除）",
        })

    def _import_credentials(self) -> None:
        """从 DSH 的 `.credentials.yaml` 导入账号（2026-12-01 用户要求「CodeArts 该怎么办」）。

        ## 为什么要这个

        xdpool 的**完整**号池凭据在 `<DSH_HOME>/.credentials.yaml` 的 `refs` 段，
        而不是 `.xdpool/accounts.json`（那份只有 4 条，且是旧产物）。
        CodeArts 那 2 个号只存在于前者 —— 这就是用户"看不到 CodeArts"的原因。

        ## 请求体

        - `{"dry_run": true}` → 只列出**可导入**的账号（不写任何东西）
        - `{"channels": ["codearts"]}` → 只导入指定渠道（空 = 全部可识别渠道）
        - `{"refs": ["CODEARTS_ACCOUNT_xxx"]}` → 只导入指定 ref

        ## 🔴 安全

        - **只读**对端文件，绝不写回（那是 DSH 的凭据库）；
        - 已有同 `(channel, name)` 的账号**跳过**，不覆盖用户手动配的号；
        - 响应里**不回显任何凭据**，只有计数与名字。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")

        dry_run = bool(body.get("dry_run"))
        wanted_channels = {
            str(c).strip() for c in (body.get("channels") or []) if str(c).strip()
        }
        wanted_refs = {
            str(r).strip() for r in (body.get("refs") or []) if str(r).strip()
        }

        candidates = credential_store.import_candidates()
        if wanted_channels:
            candidates = [c for c in candidates if c["channel"] in wanted_channels]
        if wanted_refs:
            candidates = [c for c in candidates if c["ref"] in wanted_refs]

        # 预览：只报能导什么，不写任何东西。
        if dry_run:
            return self._json({
                "ok": True,
                "dry_run": True,
                "source": str(credential_store.credentials_path()),
                "candidates": candidates,
                "count": len(candidates),
            })

        existing = {(a.channel, a.name) for a in STORE.snapshot()}
        imported: list[str] = []
        skipped: list[str] = []
        failed: list[str] = []
        for candidate in candidates:
            key = (candidate["channel"], candidate["name"])
            if key in existing:
                skipped.append(candidate["name"])
                continue
            loaded = credential_store.load_credential(candidate["ref"])
            if not loaded:
                failed.append(candidate["name"])
                continue
            meta = dict(loaded.get("credential_meta") or {})
            # 与 xdpool 导入保持同一口径：用 ref 记录来源，方便将来判断"这个号是从哪来的"。
            meta.setdefault("xdpool_ref", candidate["ref"])
            try:
                saved = _persist(
                    candidate["channel"],
                    {**meta, "user_name": candidate["name"], "models": []},
                    base_url="",
                )
            except Exception:  # noqa: BLE001 单个号坏掉不该拖垮整批
                failed.append(candidate["name"])
                continue
            if saved.get("persisted"):
                imported.append(candidate["name"])
                existing.add(key)
            else:
                failed.append(candidate["name"])

        if imported:
            STORE.save()
        return self._json({
            "ok": True,
            "dry_run": False,
            "imported": len(imported),
            "skipped": len(skipped),
            "failed": len(failed),
            "imported_names": imported,
            "skipped_names": skipped,
            "failed_names": failed,
        })

    def _probe_account(self, path: str) -> None:
        """读上游模型列表：帮用户确认 base_url 与 key 对不对（不写回）。"""
        if not self._admin_ok():
            return
        account_id = path.split("/")[3]
        account = next((a for a in STORE.snapshot() if a.id == account_id), None)
        if account is None:
            return self._error(404, "没有这个账号", "not_found")
        found = list_models(base_url=account.base_url, api_key=account.api_key)
        return self._json({"ok": bool(found), "models": found})

    def _set_account_priority(self) -> None:
        """把某个账号设为该渠道的**首选**（`priority` 降到 0）。体：`{"account_id": "x"}`。

        ## 为什么需要它

        xdpool 的每个账号行都有「优先」按钮（用户要求「照着做」）。
        没有它时，用户想让某个号先被用只能去改 state.json —— 不现实。

        ## 语义

        `priority` 越小越优先，路由按 `(priority, last_used, id)` 排序
        （见 `pool.candidates`）。所以"优先"= 把该号置 0，
        **并且把同渠道其余号整体加 1**，保证它真的排第一：
        只置 0 而不动别人时，若原本已有多个 0，这个号未必排最前。

        🔴 只影响**同渠道**的账号：跨渠道的优先级没有意义
        （不同渠道的模型目录不同，本来就不互相竞争）。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        account_id = str(body.get("account_id") or "").strip()
        if not account_id:
            return self._error(400, "缺 account_id")
        with STORE.lock:
            target = next(
                (a for a in STORE.accounts if a.id == account_id), None)
            if target is None:
                return self._error(404, "没有这个账号", "not_found")
            peers = [a for a in STORE.accounts if a.channel == target.channel]
            # 同渠道其余号统一 +1（保持它们之间的相对顺序不变）。
            for peer in peers:
                if peer.id != target.id:
                    peer.priority = min(999, int(peer.priority) + 1)
            target.priority = 0
            STORE._save()
            # 🔴 该号还没有模型目录时**必须提示**（2026-12-03 实测踩到）：
            # 刚同步进来的账号 `models`/`discovered` 都是空的，
            # 设成"优先"它也不会被路由到 —— 因为 `pool.candidates` 只挑
            # **持有该模型**的号。用户点了优先、以为生效了，实际什么都没变。
            models_known = bool(set(target.models) | set(target.discovered))
            return self._json({
                "ok": True,
                "account": target.name,
                "channel": target.channel,
                "priority": target.priority,
                "peers": len(peers),
                "models_known": models_known,
                "notice": (
                    "" if models_known else
                    "已设为优先，但这个账号还没有模型目录；"
                    "请先点该渠道的「刷新模型」，否则它不会被路由到"
                ),
            })

    def _claim_one_account(self) -> None:
        """对**单个账号**领取额度。体：`{"account_id": "x"}`。

        xdpool 的账号行同样带领取动作；早先只有渠道级批量领取，
        用户想单独补领一个号时没有入口。

        语义与批量版一致：`claimed` / `already` / `inactive` 都算"正常"，
        只有真的失败才 `ok=False` —— 把"今天已领"报成红色错误会让人以为坏了。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        account_id = str(body.get("account_id") or "").strip()
        if not account_id:
            return self._error(400, "缺 account_id")
        account = next((a for a in STORE.snapshot() if a.id == account_id), None)
        if account is None:
            return self._error(404, "没有这个账号", "not_found")
        if not quota.supports(account.channel, "claim"):
            return self._json({
                "ok": False, "kind": "unsupported",
                "message": quota.UNSUPPORTED_REASON.get(
                    account.channel, f"{account.channel} 不支持领取"),
            })
        outcome = quota.claim_quota(account)
        if self._readback_claim(account, outcome):
            STORE.save()
        return self._json(outcome)

    @staticmethod
    def _readback_claim(account: pool.Account, outcome: dict[str, Any]) -> bool:
        """每次领取尝试后都回读额度标签（2026-12-18 用户报障）。

        🔴 早先只在 `claimed` 成功时回读：领取失败的回执弹窗已如实报「失败 5」，
        但失败账号的 `quota_label` 还留着上一次的「… · 今日已签」，刷新面板后
        整列仍显示已签，看起来像"全部领取了"。

        现在只要有查询能力就回读：
        - 回读成功 → 用上游真实标签覆盖（失败时若上游仍说已签，那是真状态）；
        - 回读失败 → 清掉旧 `quota_label` 并保留 `quota_error`，面板显示原因
          而不是继续挂着过期的「今日已签」。
        """
        if not quota.supports(account.channel, "query"):
            return False
        result = quota.query_quota(account)
        if result.get("ok"):
            account.quota_label = str(result.get("label") or "")
            account.quota_error = ""
            account.quota_at = time.time()
        else:
            reason = str(result.get("detail") or result.get("reason") or "额度回读失败")
            account.quota_error = reason[:120]
            account.quota_label = ""
            account.quota_at = 0.0
        return True

    def _refresh_models(self) -> None:
        """**从每个账号的上游拉全量模型**并写回号池（v0.6）。

        为什么单个账号失败不影响整体：上游常常有个别号凭据过期或临时不通，
        让整批刷新失败等于"一个坏号拖垮目录"。失败的记在 `errors` 里，成功的照常写入。

        🔴 这里要求统一的 admin key。Demiurge 核心通过进程内注册表注入口令，
        不把口令写进 plugin.json。该动作只刷新"上游有哪些模型"，不读也不回显凭据
        （响应里只有计数与错误摘要）。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError):
            body = {}
        # 2026-12-01：支持只刷一个渠道（`{"channel": "trae"}`）。
        # 用户要求每个分组都有「刷新模型」按钮，只刷那个渠道更快、
        # 也不会因为别的渠道失败而整体报错。
        only_channel = str(body.get("channel") or "").strip()
        if only_channel and not any(
                a.channel == only_channel for a in STORE.snapshot()):
            return self._json({
                "ok": False, "reason": f"没有 {only_channel} 的账号",
            })
        return self._json(_refresh_models_core(only_channel))

    # ── 网关面 ────────────────────────────────────────────────────────────
    def _routing_policy(self) -> None:
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        if self.headers.get_content_type() != "application/json":
            return self._error(415, "需要 application/json 请求体")
        try:
            body = self._body()
            if not isinstance(body, dict) or ("policy" in body and not isinstance(body["policy"], dict)):
                raise ValueError("网关策略须为 JSON 对象")
            result = STORE.routing_settings(body.get("policy"))
        except ValueError as exc:
            return self._json({"ok": False, "reason": str(exc)})
        return self._json(result)

    def _set_proxy_mode(self) -> None:
        """保存用户选的代理模式：`direct` / `system` / `proxy`。"""
        body = self._read_json()
        mode = str((body or {}).get("mode") or "").strip().lower()
        url = str((body or {}).get("url") or "").strip()
        try:
            saved = buddy_sender.save_proxy_config(mode, url)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 写不进去要如实说
            return self._error(500, f"保存代理设置失败：{exc}", "save_failed")
        current = buddy_sender._upstream_proxy()
        return self._json({
            "ok": True,
            "mode": saved["mode"],
            "url": saved["url"],
            "effective_proxy": current,
            "label": buddy_sender.MODE_LABELS.get(saved["mode"], saved["mode"]),
        })

    def _toggle_model(self) -> None:
        """开关某个模型（v0.7）。体：`{"model": "x", "enabled": true}`。

        为什么**不要求 admin key**：同 `/admin/panel-data` —— Demiurge 的面板只能声明
        固定 URL，要求 key 就得把凭据写进 plugin.json。折中：只接受本机来源。

        影响面有限：它只改"这个号要不要接这个模型"，不读凭据、不回显凭据。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        model = str(body.get("model") or "").strip()
        if not model:
            return self._error(400, "缺 model")
        enabled = bool(body.get("enabled", True))
        updated = 0
        for account in STORE.snapshot():
            if model in account.model_ids():
                pool.set_model_enabled(account, model, enabled)
                updated += 1
        if updated:
            STORE.save()
        return self._json({"ok": updated > 0, "model": model,
                           "enabled": enabled, "updated": updated})

    def _login_phone(self) -> None:
        """两步式登录的中间步：提交手机号或验证码（P0-2）。

        体：`{"session": "...", "step": "phone"|"code", "phone": "...", "code": "..."}`。

        为什么合成一个端点而不是两个：前端只关心"这一步交给谁"，而 phone/code
        的状态机在适配器里（`need_phone → need_code → done`）。两个端点会让
        "提交手机号"与"提交验证码"的重复校验散落两处，也更容易漏掉 `_set(failed)`。
        端点内部仍按 step 分派，语义不变。

        🔴 验证码只是**转发参数**：不入日志、不回显、不落盘。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        session_id = str(body.get("session") or "").strip()
        step = str(body.get("step") or "phone").strip()
        if not session_id:
            return self._error(400, "缺 session")
        channel = LOGIN_CHANNEL.get(session_id, "")
        if channel != "raccoon":
            # 只有短信两步式渠道需要这一步。其它渠道给了手机号也没处用，
            # 直接说清而不是假装受理（否则用户以为码发出去了，其实没发）。
            return self._json({
                "ok": False,
                "reason": "该登录会话不需要手机号/验证码（只有短信登录渠道需要）",
            })
        if step == "phone":
            phone = str(body.get("phone") or "").strip()
            if not phone:
                return self._json({"ok": False, "reason": "请填写手机号"})
            # 🔴 经 LOGIN_ADAPTERS 分派，**不要**直接 import 具体模块调用：
            # 直连会让"换适配器/测试替换"失效，也让两步式逻辑散落在 serve 里。
            adapter = LOGIN_ADAPTERS.get(channel)
            submit = getattr(adapter, "submit_phone", None)
            if submit is None:
                return self._json({
                    "ok": False,
                    "reason": "该渠道的登录器不支持提交手机号（协议需要更新）",
                })
            started = submit(session_id, phone, str(body.get("captcha_param") or ""))
        elif step == "code":
            code = str(body.get("code") or "").strip()
            if not code:
                return self._json({"ok": False, "reason": "请填写短信验证码"})
            adapter = LOGIN_ADAPTERS.get(channel)
            submit = getattr(adapter, "submit_code", None)
            if submit is None:
                return self._json({
                    "ok": False,
                    "reason": "该渠道的登录器不支持提交验证码（协议需要更新）",
                })
            started = submit(session_id, code)
        else:
            return self._json({"ok": False, "reason": f"不认识的步骤：{step}"})

        status = str(started.get("status") or "")
        if status == "failed":
            return self._json({"ok": False, "status": "failed",
                               "reason": started.get("error") or "提交失败"})
        if status == "done":
            # 与轮询路径共用同一套入池逻辑：**只有真写进 STORE 才算成功**。
            current = login_status(session_id)
            account = current.get("account") or {}
            persisted = upsert_pool_account(channel, account)
            _drop_login_session(session_id)
            LOGIN_CHANNEL.pop(session_id, None)
            if not persisted.get("persisted"):
                return self._json({
                    "ok": False, "status": "failed",
                    "reason": "短信登录已完成，但没拿到可保存的凭据，账号未入池",
                })
            return self._json({
                "ok": True, "status": "done", "persisted": True,
                "account": _public_credential(channel, account),
            })
        return self._json({
            "ok": True, "status": status,
            # 打码手机号只从适配器的 status 里取（那里是唯一算它的地方）。
            "masked_phone": str(login_status(session_id).get("masked_phone") or ""),
        })

    def _probe_models(self) -> None:
        """探测模型可用性：对每个模型发一次**最小真实请求**。

        为什么值得花这点额度：xdpool 的"哪些模型免费/倍率多少"是随插件发布冻结的
        常量，用户永远不知道免费额度什么时候用完（2026-12-01 用户报障原话）。
        探测能把"现在到底能不能用"变成可观测事实。

        只接受本机来源：探测会真的消耗用户额度，不该被外部进程触发。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        channel = str(body.get("channel") or "").strip()
        models = body.get("models")
        if models is not None and not isinstance(models, list):
            return self._error(400, "models 必须是数组")
        accounts = [
            a for a in STORE.snapshot()
            if (not channel or a.channel == channel)
        ]
        if not accounts:
            return self._json({"ok": False, "reason": "没有可探测的账号"})
        try:
            from qoder_probe import probe_models
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 缺依赖要如实说
            return self._json({"ok": False, "reason": f"探测不可用：{exc}"})

        reports = []
        for account in accounts:
            # 目前只有 Qoder 实现了真实探测；其它渠道的探活由各自的协议决定，
            # 不在这里假装能测（"测不出来"比"编一个可用"好）。
            # 现在所有渠道都能探测了（`qoder_probe._probe_request` 按渠道分派）。
            # 早先这里硬卡 `channel not in ("qoder", "qodercn")` 就报"不支持"，
            # 而 `probe_model` 当时确实只会用 Qoder 的签名器 ——
            # 两处都改了之后，这个判断就没必要了。
            report = probe_models(account, models)
            report["supported"] = True
            report["account"] = account.name
            # 🔴 **把探测结论写回账号**：面板要靠它"只展示能用的模型"
            # 并告诉用户为什么某个模型不能用。只返回给前端而不落盘的话，
            # 刷新页面后结论就丢了，用户看到的又回到"全都可用"。
            for model_id, info in (report.get("results") or {}).items():
                if isinstance(info, dict):
                    account.model_state[str(model_id)] = dict(info)
            reports.append(report)
        STORE.save()
        return self._json({"ok": True, "reports": reports})

    def _sync_xdpool(self) -> None:
        """与 DSH 那边的号池互通（读 + 合并 + 可选写回）。

        体：`{"direction": "import"|"export"|"both"}`，默认 `both`。

        🔴 写回时先备份、再原子替换；合并按 `id` 取并集、
        同 id 保留 `savedAtMs` 更新的——不能无脑用本端覆盖对端，
        否则用户在对端重新登录换了 token，会被这里的旧凭据覆盖掉。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        direction = str(body.get("direction") or "both").strip()
        if direction not in ("import", "export", "both"):
            return self._error(400, f"不认识的 direction：{direction}")

        # 🔴 对端有**三份**数据，优先级从高到低（2026-12-03 用户报障）：
        #
        # | 文件 | 实测条数 | 有什么 |
        # |---|---|---|
        # | `.credentials.yaml` 的 `refs:` | **9**（含凭据本体） | 全部渠道 |
        # | `channel-pack/state.json` | 9（只有 `credentialRef`） | 全部渠道元信息 |
        # | `.xdpool/accounts.json` | 5（残缺旧副本） | 只有 workbuddy/buddy |
        #
        # 早先**只读第三份**，于是用户在 xdpool 里新登录的 trae / codearts
        # 号永远同步不过来 —— 那不是"同步有 bug"，是**读错了文件**。
        # 现在以 `.credentials.yaml` 为准（唯一有凭据的地方），
        # `.xdpool` 仅作兜底（它可能含 `savedAtMs` 这类时间戳）。
        remote = xdpool_sync.read_xdpool()

        # ── 导入：对端 → 本端 ──
        imported = 0
        refreshed = 0
        if direction in ("import", "both"):
            known = {(a.channel, a.name) for a in STORE.snapshot()}
            known_refs = {
                str((a.credential_meta or {}).get("xdpool_ref") or "")
                for a in STORE.snapshot()
            }
            # 第一优先：凭据库（`.credentials.yaml`）——唯一含凭据的地方。
            try:
                refs = credential_store.read_refs()
            except OSError:
                refs = {}
            for ref_name, payload in sorted(refs.items()):
                fields = credential_store.to_pool_credential(ref_name, payload)
                if not fields:
                    continue
                channel = credential_store.channel_of_ref(ref_name)
                if not channel:
                    continue
                display = str(
                    (fields.get("credential_meta") or {}).get("user_name") or ref_name
                )
                # 去重键是 (channel, name)。同名已存在时**更新凭据**而不是跳过：
                # 用户重新登录后 token 一定是新的，跳过就等于"同步了个寂寞"。
                if (channel, display) in known or ref_name in known_refs:
                    refreshed += _refresh_account_credential(
                        channel, display, ref_name, fields,
                    )
                    continue
                saved = _persist(
                    channel,
                    {
                        **(fields.get("credential_meta") or {}),
                        "user_name": display,
                        # 🔴 同步进来的新号**往往没有模型目录**（2026-12-04 实测）：
                        # 凭据库只存凭据，模型目录是本端向上游拉出来的。
                        # 早先这里恒传 `[]`，于是新号同步后显示「0 个模型」，
                        # 而且因为路由只挑**持有该模型**的号，它永远不会被用到 ——
                        # 用户看到的是"同步进来了，但好像没生效"。
                        #
                        # 同渠道已经有目录时直接沿用：同一渠道下的号
                        # 可用模型集合是相同的（同一个上游网关），
                        # 这样新号立刻可用，不必等用户想起来点「刷新模型」。
                        # 拉不到就仍是空表，下次刷新会补 —— 不假装有模型。
                        "models": _channel_models_hint(channel),
                    },
                    base_url="",
                )
                if saved.get("persisted"):
                    imported += 1
                    known.add((channel, display))

            # 第二优先：`.xdpool/accounts.json` 里还有凭据的那几条。
            if remote.get("_exists"):
                for row in remote["accounts"]:
                    fields = xdpool_sync.to_pool_account(row)
                    if not fields:
                        continue
                    if (fields["channel"], fields["name"]) in known:
                        continue
                    saved = _persist(
                        fields["channel"],
                        {
                            **fields["credential_meta"],
                            "user_name": fields["name"],
                            # 与上面同一条规则：对端没给目录时沿用同渠道已有的，
                            # 否则新号会「0 个模型」而永远不被路由到。
                            "models": fields.get("models")
                            or _channel_models_hint(fields["channel"]),
                        },
                        base_url="",
                    )
                    if saved.get("persisted"):
                        imported += 1
                        known.add((fields["channel"], fields["name"]))
            if imported or refreshed:
                STORE.save()

        # ── 导出：本端 → 对端（合并，不覆盖） ──
        exported = 0
        deleted = 0
        backup = ""
        if direction in ("export", "both"):
            local_rows = [
                xdpool_sync.to_remote_row(a) for a in STORE.snapshot()
                # 只回传本来属于对端的账号，避免把我们自己登录的塞进对方文件
                if (a.credential_meta or {}).get("xdpool_id")
            ]
            tombstones = dict(STORE.xdpool_tombstones)
            # 🔴 不能因为 `local_rows` 为空就跳过（2026-12-01）：
            # 用户可能把该渠道的号**全删了**，这时 local_rows 是空的，
            # 但删除恰恰需要传播出去。所以判据是"有东西要写"，
            # 即 local_rows 非空 **或** 有墓碑。
            if local_rows or tombstones:
                before_ids = {str(row.get("id") or "") for row in remote["accounts"]}
                merged = xdpool_sync.merge_rows(
                    local_rows, remote["accounts"], tombstones=tombstones,
                )
                after_ids = {str(row.get("id") or "") for row in merged}
                result = xdpool_sync.write_xdpool(merged)
                if not result["ok"]:
                    return self._json({"ok": False, "reason": result["reason"]})
                exported = len(local_rows)
                deleted = len(before_ids - after_ids)
                backup = result.get("backup", "")
                # 墓碑已生效的可以清掉（对端文件里已经没有它们了）。
                remaining = {k: v for k, v in tombstones.items() if k in after_ids}
                if remaining != tombstones:
                    STORE.xdpool_tombstones = remaining
                    STORE.save()

        return self._json({
            "ok": True,
            "imported": imported,
            # 已存在账号的凭据被更新了几个（重新登录后 token 会变，这是常态）。
            "refreshed": refreshed,
            "exported": exported,
            "deleted": deleted,
            "backup": backup,
            # 凭据库路径与条数：用户据此判断"我新登录的号在不在里面"。
            "credential_path": str(credential_store.credentials_path()),
            "remote_path": remote["_path"],
            "remote_count": len(remote["accounts"]),
        })

    def _login_paste(self) -> None:
        """粘贴凭据登录（v0.12）：`{channel, payload}`。

        9 个没有 OAuth 的渠道走这里。**核心不认识具体字段**——只解析结构，
        原样存下来，由上游决定认不认。
        """
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        channel = str(body.get("channel") or "").strip()
        raw = str(body.get("payload") or "")
        if not channel:
            return self._error(400, "缺 channel")
        try:
            credential = paste_mod.build_credential(channel, raw)
        except paste_mod.PasteError as exc:
            return self._json({"ok": False, "reason": str(exc)})
        # 存进号池：同一渠道同名账号覆盖，避免反复粘贴堆出一堆重复条目。
        saved = upsert_paste_account(channel, credential)
        if not saved.get("persisted"):
            # 🔴 解析成功 ≠ 入池成功。早先这里不看返回值，一律回 ok=True，
            # 于是"保存成功"可能对应号池里什么都没变（P1-2）。
            return self._json({
                "ok": False,
                "reason": "凭据解析成功但没能写入号池，请重试；若持续失败请查看插件日志",
            })
        return self._json({
            "ok": True, "channel": channel,
            # chat_ready=False 是**如实口径**：凭据已保存，但该渠道上游协议尚未实现。
            "chat_ready": bool(saved.get("chat_ready")),
            "note": saved.get("note", ""),
            "account": paste_mod.public_credential(channel, credential),
        })

    def _login_start(self) -> None:
        """第一步：返回登录 URL（v0.8）。前端拿到后**立刻** window.open。"""
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        try:
            body = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        channel = str(body.get("channel") or "").strip()
        # ZCode 的授权站由 provider 选（国内 zchat / 国际 chat / 开放平台 bigmodel）。
        # 别的渠道不认它，传下去也无副作用。
        provider = str(body.get("provider") or "").strip()
        if not channel:
            return self._error(400, "缺 channel")
        if _EMBEDDED and channel not in _MOBILE_LOGIN:
            return self._json({"ok": False, "reason": "此渠道暂不支持手机本机登录，请在电脑操作"})
        adapter = LOGIN_ADAPTERS.get(channel)
        if adapter is None:
            return self._json({
                "ok": False,
                "reason": f"该渠道暂不支持从这里登录：{CHANNEL_CATALOG.get(channel, (channel,))[0]}"
                          "（登录方式见「登录通道」页的分组）",
            })
        try:
            # ZCode 的授权站由 `provider` 决定（国内 zchat / 国际 chat / 开放平台 bigmodel）。
            # 其余渠道不认这个参数，传了也无副作用（只有 zcode 的签名有它）。
            if adapter is zcode_mod:
                started = adapter.start_login(channel, provider)
            elif adapter is trae_mod:
                started = adapter.start_login(
                    open_login_first=_EMBEDDED,
                    persist_credential=lambda account: bool(upsert_pool_account(channel, account).get("persisted")),
                    network_ready=_mobile_login_network_ready if _EMBEDDED else None,
                )
            else:
                started = _adapter_channel(adapter, channel)()
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 登录器自身出错要如实回
            return self._json({"ok": False, "reason": f"启动登录失败：{str(exc)[:200]}"})
        if not started.get("session") or started.get("status") == "failed":
            if started.get("session"):
                adapter.drop_session(started["session"])
            return self._json({"ok": False, "reason": started.get("error") or "启动登录失败"})
        # 🔴 登记"这个会话属于哪个渠道"（P0-1 的根因就在这句曾经不存在）：
        # `_login_status` 靠它决定把凭据写进哪个渠道的号池。早先只定义了 LOGIN_CHANNEL
        # 却从无写入点，于是 done 时 `LOGIN_CHANNEL.get(session, "")` 恒为空 →
        # 非 CodeArts 渠道（其实 CodeArts 也一样）全部跳过入池，而界面报成功。
        with _LOGIN_STATUS_LOCK:
            now = time.monotonic()
            for key, (expires, _) in list(_LOGIN_RECEIPTS.items()):
                if expires <= now:
                    _LOGIN_RECEIPTS.pop(key, None)
            for key, expires in list(_LOGIN_DEADLINES.items()):
                if expires <= now:
                    _LOGIN_DEADLINES.pop(key, None)
                    LOGIN_CHANNEL.pop(key, None)
                    _drop_login_session(key)
            LOGIN_CHANNEL[started["session"]] = channel
            _LOGIN_DEADLINES[started["session"]] = now + _LOGIN_RECEIPT_TTL
        return self._json({
            "ok": True, "channel": channel,
            "session": started["session"], "url": started["url"],
            # 设备码类渠道要用户把这段码填进网页，必须透出来。
            "user_code": started.get("user_code") or "",
            # 有的渠道（Raccoon）不是"打开网页就完事"，而是要先收手机号：
            # 前端据此决定展示输入框还是等待态。
            "status": started.get("status") or "pending",
            # 诊断字段（ZCode 用）：`state` 让用户在「授权失败」时能对上
            # 浏览器地址栏里的 state；`expires_in` 是 flow 的剩余秒数
            # （实测只有 300 秒，磨蹭久了必然失败，界面该让用户看见）。
            # 两者都不含凭据。
            "state": started.get("state") or "",
            "expires_in": started.get("expires_in") or 0,
        })

    def _login_status(self, path: str) -> None:
        """第二步：查登录结果。`?session=xxx`。"""
        if not _is_loopback(self):
            return self._error(403, "只接受本机访问", "forbidden")
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(path).query)
        session_id = (query.get("session") or [""])[0]
        if not session_id:
            return self._error(400, "缺 session")
        with _LOGIN_STATUS_LOCK:
            result = self._resolve_login_status(session_id)
        return self._json(result)

    def _resolve_login_status(self, session_id: str) -> dict[str, Any]:
        receipt = _LOGIN_RECEIPTS.get(session_id)
        if receipt and receipt[0] > time.monotonic():
            return receipt[1]
        status = login_status(session_id)
        channel_id = LOGIN_CHANNEL.get(session_id, "")
        # 拿到终态就把凭据写进号池（凭据只在插件内存里存在，不经过任何 HTTP 响应体）
        if status["status"] == "done":
            account = status.get("account") or {}
            # 🔴 入池结果决定响应里的 done 语义（P0-1）：只有真的写进 STORE 才报 done。
            # 早先这里取不到渠道就跳过入池，却照样回 "status":"done"，前端于是显示
            # "账号已加入号池"——数据已经丢了，用户还以为成功。
            persisted = channel_id == "trae" and status.get("persisted") is True
            if channel_id and not persisted:
                persisted = bool(upsert_pool_account(channel_id, account).get("persisted"))
            _drop_login_session(session_id)
            LOGIN_CHANNEL.pop(session_id, None)
            _LOGIN_DEADLINES.pop(session_id, None)
            if not channel_id:
                return {
                    "ok": False, "status": "failed",
                    "reason": "登录会话没有登记渠道（内部错误），凭据未入池；请重新发起登录",
                }
            if not persisted:
                return {
                    "ok": False, "status": "failed",
                    "reason": "登录已完成，但没拿到可保存的凭据（该渠道返回值里没有可用字段），"
                              "账号未入池；请重新发起登录",
                }
            result = {
                "ok": True, "status": "done", "persisted": True,
                "account": _public_credential(channel_id, account),
            }
            _LOGIN_RECEIPTS[session_id] = (time.monotonic() + _LOGIN_RECEIPT_TTL, result)
            return result
        if status["status"] == "failed":
            _drop_login_session(session_id)
            LOGIN_CHANNEL.pop(session_id, None)
            _LOGIN_DEADLINES.pop(session_id, None)
            return {"ok": False, "status": "failed", "reason": status["error"]}
        return {
            "ok": True, "status": status["status"],
            "reason": status.get("error", "") if status["status"] == "unknown" else "",
            # Raccoon 这类两步渠道要靠它显示"已发送至 138****1234"；
            # 早先这一层只回 status，把打码手机号整个丢掉了（P0-2）。
            "masked_phone": status.get("masked_phone") or "",
        }

    def _chat(self) -> None:
        if self._bearer() != STORE.gw_key:
            return self._error(401, "网关 key 无效", "unauthorized")
        try:
            payload = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._error(400, f"请求体不是合法 JSON：{exc}")
        if not str(payload.get("model") or "").strip():
            return self._error(400, "缺 model")
        stream = bool(payload.get("stream"))
        accounts, policy, scheduler = STORE.chat_snapshot()
        # xdpool/DSH 托管的 TRAE 账号：发请求前先同步 DSH 最新凭据（DSH 续期会轮换
        # refresh_token 并作废旧 access_token；本地那份可能"看着没过期、上游已 401"）。
        try:
            STORE.sync_dsh_credentials()
        except Exception:  # noqa: BLE001 [EXC-留痕] 同步失败不该挡住本次对话
            _LOG.warning("同步 xdpool TRAE 凭据失败（继续用本地凭据）", exc_info=True)
        session = self.headers.get("X-FreePool-Session") or ""
        if not re.fullmatch(r"[a-f0-9]{64}", session):
            session = ""
        if _EMBEDDED:
            payload.pop("_protocol", None)  # embedded routing is selected only from the account's channel
        try:
            response = gateway.chat(_local_chat_accounts(accounts), payload, policy=policy,
                                    scheduler=scheduler, session=session)
        except gateway.NoAccount as exc:
            return self._error(exc.status, exc.reason, exc.code)
        except gateway.UpstreamError as exc:
            _save_pool_state()
            status, code = gateway.upstream_error_response(exc)
            return self._error(status, str(exc), code)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 内部错误不冒充可重试的上游故障
            # 🔴 **必须落盘**：`gateway.chat` 在每个失败账号上调用了
            # `pool.mark_failure`（写冷却时间），但那只改内存对象。
            # 不 save 的话冷却状态在重启/下次请求就丢了 —— 表现为
            # "积分耗尽的号每次都被优先选中、每次都失败"（2026-12-01 实测：
            # 请求失败后 state.json 里 `fail_count` 仍是 0）。
            _save_pool_state()
            _LOG.error("号池对话内部异常：%s", type(exc).__name__)
            return self._error(500, "号池内部异常，请查看网关日志", "pool_internal_error")
        _save_pool_state()

        # 🔴 上游的 SSE 形状**不统一**，不能一律直通：
        # - Qoder 回信封（`{body:"<内层 JSON>"}`）；
        # - TRAE 回自定义事件流（`event: output` + `reasoning_content`）；
        # - buddy / cline / lobsterai 是标准 OpenAI 形状，直通即可。
        # 直通一个不兼容的形状，用户看到的是「HTTP 200 但一个字都不出」——
        # 最糟的一类失败：既没报错也没内容（2026-12-01 实测踩到）。
        relay = _relay_for(gateway.response_protocol(response))

        if stream:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            for chunk in relay(response):
                self.wfile.write(chunk)
            return
        try:
            # 🔴 **非流式也要按协议解包**（2026-12-05 用户实测）。
            #
            # 早先这里**无条件** `gateway.json_relay(response)` —— 直接
            # `response.json()`。而 TRAE 回的是自定义事件流：
            #
            #     event:metadata
            #     data:{...}
            #     event:message
            #     data:{"response":"...","reasoning_content":...}
            #
            # 对这段做 `json()` 必然抛 `Expecting value: line 1 column 1`，
            # 于是**上游明明能用，网关却一律报「读上游响应失败」**。
            # 用户看到的是"号是好的、插件用不了"—— 判断完全正确。
            #
            # 上面的 `relay` 早就按协议选好了，只是流式分支用了、这里漏了。
            # 现在两边共用同一个转换器：把事件流聚合成一条标准
            # `chat.completion`，再交给调用方。
            if _needs_stream_unwrap(gateway.response_protocol(response)):
                body = _aggregate_stream(relay(response))
            else:
                body = gateway.json_relay(response)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 读包失败也要给出可读原因
            return self._error(502, f"读上游响应失败：{exc}", "upstream_failed")
        return self._json(body)


ADMIN_KEY = ""


def build_server(*, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 admin_key: str = "", state: str | Path = "") -> ThreadingHTTPServer:
    """构造并配好网关 server（**不 serve_forever**，由调用方决定怎么跑）。

    两个调用方：

    1. `main()`——独立进程形态（桌面端的正常路径）；
    2. Demiurge 的进程内宿主（`app/plugin_gateway_host.py`）。Android 上 APK 里只有
       `libpython3.13.so`、**没有可执行的 python CLI**，`subprocess` 起不来第二个解释器，
       所以手机上只能在核心进程里跑；那条路只对**随包出厂**的插件开（见 plugin_runtime
       的 `.bundled.json` 登记表）。

    🔴 全局 `STORE` / `ADMIN_KEY` 是单实例语义：本函数的两个调用方都假设"一个进程一个网关"。
    """
    global STORE, ADMIN_KEY
    STORE = Store(Path(state) if state else _default_state_path())
    try:
        STORE.sync_dsh_credentials()
    except Exception:  # noqa: BLE001 [EXC-留痕] DSH 文件读不到/坏了不能拖垮网关启动
        _LOG.warning("启动时同步 xdpool TRAE 凭据失败（继续用本地凭据）", exc_info=True)
    ADMIN_KEY = admin_key or secrets.token_hex(16)
    server = ThreadingHTTPServer((host, port), Handler)
    _start_daily_model_refresh()
    _start_auto_credential_refresh()
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FreePool 账号池网关")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--admin-key", default="")
    parser.add_argument("--state", default="", help="状态文件路径（默认 <插件目录>/data/state.json）")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s")
    admin_key = os.environ.pop("DEMIURGE_FREEPOOL_ADMIN_KEY", "") or args.admin_key
    server = build_server(host=args.host, port=args.port, admin_key=admin_key, state=args.state)
    _LOG.info("网关监听 http://%s:%d", args.host, args.port)
    # 每日自动刷新模型目录（2026-12-01 用户要求）。
    # 🔴 与「探测必须手动」不冲突：这里只拉清单，不消耗额度。
    _LOG.warning(
        "模型目录每日自动刷新：%s",
        model_refresh.describe_due(STORE.models_refreshed_at),
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _STOP_EVENT.set()   # 让刷新线程立刻醒来退出
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
