"""模型目录的每日自动刷新（2026-12-01 用户要求）。

## 用户原话

> 刷新模型列表这个功能每天都会自动触发一下

## 为什么要每日刷新

上游模型目录会变：新模型上架、旧模型下线、临时不可用的模型恢复。
实测 TRAE 的 `DeepSeek-V4.1-Flash` 就只在某些功能组里出现 ——
如果目录拉取口径本身也在变，用户看到的清单会与厂家应用长期不一致。

## 与「探测」的区别（重要）

用户先前明确要求**探测必须手动**（「在你点按钮时才跑」），那一条仍然有效：
探测会**消耗额度**，绝不能自动跑。

这里的自动刷新**只拉模型目录**，不发起任何生成请求、不消耗额度 ——
它只是一次 GET/POST 拿清单。两者不是同一类行为，不能因为"都要自动化"
就一起放行。

## 实现约束

- 每天最多一次：用 `state.json` 里记录的 `models_refreshed_at` 判断；
- **不给首次启动立刻刷**：`now - last >= 24h` 时才跑。
  首次（`last == 0`）也应该刷一次，否则新装的机器要等到明天；
- 失败**不重试到死**：写回时间戳，明天再来。否则上游挂了会变成
  每轮都重试的忙等；
- 单渠道失败不影响其它渠道（逐个账号 try）。
"""
from __future__ import annotations

import time
from typing import Any, Callable

#: 刷新间隔（秒）。24 小时。
REFRESH_INTERVAL = 24 * 3600

#: 关键点：**首次也要刷**（`last == 0`），否则新机器要空等一天。
#: 但判断写成"距上次超过间隔"，天然覆盖了首次。
def is_due(last_refreshed_at: float, now: float | None = None) -> bool:
    """该不该现在刷。

    🔴 `last_refreshed_at <= 0` 表示**从未刷过**，应当刷 ——
    但如果实现写成 `now - 0 >= 24h`，那也会成立（时间戳是 1970 年），
    所以这里显式处理，免得后来者以为"首次被特别照顾"是多余的分支。
    """
    if last_refreshed_at <= 0:
        return True
    moment = now if now is not None else time.time()
    return (moment - last_refreshed_at) >= REFRESH_INTERVAL


def describe_due(last_refreshed_at: float, now: float | None = None) -> str:
    """给日志/面板用的人话说明。"""
    moment = now if now is not None else time.time()
    if last_refreshed_at <= 0:
        return "从未刷新过"
    elapsed = moment - last_refreshed_at
    if elapsed >= REFRESH_INTERVAL:
        return f"距上次已 {elapsed / 3600:.1f} 小时，该刷新了"
    return f"距上次 {elapsed / 3600:.1f} 小时，{describe_until_due(last_refreshed_at, moment)}"


def describe_until_due(last_refreshed_at: float, now: float | None = None) -> str:
    moment = now if now is not None else time.time()
    remaining = REFRESH_INTERVAL - (moment - last_refreshed_at)
    if remaining <= 0:
        return "已到期"
    if remaining < 3600:
        return f"{int(remaining / 60)} 分钟后刷新"
    return f"{remaining / 3600:.1f} 小时后刷新"


def run_once(
    *,
    last_refreshed_at_getter: Callable[[], float],
    refresh_all: Callable[[], dict[str, Any]],
    mark_refreshed: Callable[[float], None],
    now: float | None = None,
    logger: Any = None,
) -> dict[str, Any] | None:
    """到期就刷一次，返回刷新结果；没到期返回 `None`。

    把三个副作用（读时间戳 / 刷 / 写时间戳）作为参数传进来，
    这样这个函数是**纯的**、可以单测，不必碰真实的 STATE 文件与网络。
    """
    moment = now if now is not None else time.time()
    last = float(last_refreshed_at_getter() or 0.0)
    if not is_due(last, moment):
        if logger is not None:
            logger.debug("模型目录未到期：%s", describe_due(last, moment))
        return None

    if logger is not None:
        logger.info("开始每日模型目录刷新（%s）", describe_due(last, moment))
    try:
        outcome = refresh_all()
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 自动任务绝不能把进程带崩
        if logger is not None:
            logger.warning("每日模型刷新失败：%s", exc)
        # 🔴 失败**也**记时间戳：否则上游挂一天就会变成每轮重试。
        mark_refreshed(moment)
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}

    mark_refreshed(moment)
    if logger is not None:
        logger.info(
            "每日模型刷新完成：更新 %s/%s 个账号，共 %s 个模型",
            outcome.get("updated"), outcome.get("total_accounts"),
            outcome.get("total_models"),
        )
    return outcome


__all__ = [
    "REFRESH_INTERVAL",
    "describe_due",
    "describe_until_due",
    "is_due",
    "run_once",
]
