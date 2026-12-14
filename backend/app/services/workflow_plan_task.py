"""工作流输入口编排的后台任务（2026-11-29 修复「切页面即中断」）。

## 为什么要有这一层

`/ai/workflow-ports` 原本是**同步**接口：前端 `await workflowPorts(...)` 拿到计划后
自己塞进消息气泡。问题在于这个 Promise 绑在 ChatView 的组件实例上——用户切到别的
页面（组件卸载、`dispatch({t:"reset"})` 清空状态），结果回来时已经没人接了；
而重新挂载时 `recoverInterruptedWorkflowPlans` 一见到占位就把消息改写成
「编排已中断（页面重新加载或后端重启）」。用户实际只是切了个标签页，却被判死。

这与项目既有约定相反：`useChatSession` 里 `abortRef` 的注释写得很清楚——
**「仅显式停止才中断；导航离开保持后台运行」**。对话生成早就后台化了，
编排这条链是漏网的一支。

## 设计（照 agent_runner / thread_admission 的现成模式）

- 前端 POST `/ai/workflow-ports/async`：立刻拿 `task_id` 返回，不等 LLM。
- 后端把 `plan()` 丢进守护线程跑；完成/失败都**写回快照**那条占位消息：
  - 成功 ⇒ `portsPlan` 字段 + 清空占位正文（前端按普通计划卡渲染）
  - 失败 ⇒ 占位正文改成可读失败原因
- 前端切回来轮询 `/ai/workflow-ports/task/{task_id}` 与快照，两边任一先到即可渲染。

与 `thread_admission` 的关系：编排**不占** thread 的运行名额。它不是对话回合，
不该挡住用户继续发消息；两者并发是安全的（一个写快照的消息字段，一个跑对话流）。

## 边界

- 任务状态只在本进程内存里（重启即丢）。这与既有 `workflowRuntime` 同口径：
  重启后确实无法续跑，此时前端如实显示中断是对的。
- 落快照是**尽力而为**：快照写失败不能让任务变成 error——结果仍在内存里，
  前端轮询 task 接口照样能拿到。
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# 占位正文：与前端 `WORKFLOW_PLANNING_PLACEHOLDER` 必须逐字一致（跨端契约）。
PLACEHOLDER_TEXT = "正在编排工作流输入口…"
# 失败时的可读文案前缀：前端与后端共用同一措辞，避免两处漂移。
FAILED_PREFIX = "规划失败："

# 任务存活上限：超过即视为泄漏（LLM 挂死时线程会一直占着），仅供看门狗清理登记。
TASK_STALE_SECONDS = 30 * 60


class PlanTaskBusy(RuntimeError):
    """同一 thread + 同一条占位消息已有编排在跑。"""


@dataclass
class PlanTask:
    task_id: str
    thread_id: str
    message_id: str
    # 目标工作流卡的消息 id：前端计划卡（portsPlan.cardId）必须有它才能「应用」。
    # 后端写快照时一并带上，否则切页面恢复出来的计划卡点不动（2026-11-29 复核）。
    card_id: str = ""
    status: str = "running"          # running | done | failed
    plan: dict | None = None
    error: str = ""
    created_at: float = field(default_factory=time.monotonic)

    def as_payload(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "status": self.status,
            "plan": self.plan,
            "error": self.error,
        }


_tasks: dict[str, PlanTask] = {}
# thread_id + '|' + message_id ⇒ task_id：防止同一条占位被重复提交
_by_placeholder: dict[str, str] = {}
_lock = threading.Lock()


def _key(thread_id: str, message_id: str) -> str:
    return f"{thread_id}|{message_id}"


def _prune_stale(*, now: float | None = None) -> None:
    """清理超龄任务登记（持锁时调用）。"""
    cur = time.monotonic() if now is None else now
    for tid, task in list(_tasks.items()):
        if cur - task.created_at > TASK_STALE_SECONDS:
            _tasks.pop(tid, None)
            _by_placeholder.pop(_key(task.thread_id, task.message_id), None)


def get(task_id: str) -> PlanTask | None:
    with _lock:
        _prune_stale()
        return _tasks.get(task_id)


def is_running(thread_id: str) -> bool:
    """该 thread 是否有编排任务在跑（前端据此决定切回时是否继续轮询）。"""
    with _lock:
        _prune_stale()
        return any(
            t.thread_id == thread_id and t.status == "running" for t in _tasks.values()
        )


def running_items() -> list[dict[str, str]]:
    """所有在跑的编排任务（后台活动面板据此列出「编排中」条目）。

    与 `thread_admission.active_threads()` 并列：对话生成走那条，编排走这条——
    编排**不占**对话的运行名额（用户可以继续发消息），但**必须在后台活动里
    看得见**，否则用户以为它没跑（2026-11-29 用户实锤）。
    """
    with _lock:
        _prune_stale()
        return [
            {
                "task_id": t.task_id,
                "thread_id": t.thread_id,
                "message_id": t.message_id,
            }
            for t in _tasks.values() if t.status == "running"
        ]


def _persist_success(task: PlanTask, plan: dict) -> None:
    """把成功结果写回快照：清占位正文 + 落 portsPlan（best-effort）。

    portsPlan 必须是**前端能直接渲染/应用**的完整形状：`cardId` 与 `status` 缺一不可
    （前端 `applyWorkflowOps` 按 cardId 找目标工作流卡）。图片不落快照（体积大，
    且快照是历史真源），由前端 `workflowPlanImages` 在本地按 thread+message 补回。
    """
    from app.services import chat_snapshot

    ports_plan = {
        "cardId": task.card_id,
        "summary": str(plan.get("summary") or ""),
        "ops": plan.get("ops") or [],
        "images": [],
        "status": "pending",
    }
    try:
        chat_snapshot.merge_fields(
            task.thread_id, task.message_id,
            text="",
            portsPlan=ports_plan,
        )
    except Exception:  # noqa: BLE001 [EXC-保留] 快照写失败不改变任务终态
        logger.warning(
            "编排结果落快照失败 thread=%s mid=%s（结果仍在内存，前端可轮询取）",
            task.thread_id, task.message_id, exc_info=True,
        )


def _persist_failure(task: PlanTask, error: str) -> None:
    from app.services import chat_snapshot

    try:
        chat_snapshot.merge_fields(
            task.thread_id, task.message_id, text=f"{FAILED_PREFIX}{error}",
        )
    except Exception:  # noqa: BLE001 [EXC-保留] 同上
        logger.warning(
            "编排失败原因落快照失败 thread=%s mid=%s",
            task.thread_id, task.message_id, exc_info=True,
        )


def _error_text(exc: BaseException) -> str:
    """把异常变成**可读中文**失败原因。

    🔴 不能直接 `str(exc)`：FastAPI 的 `HTTPException.__str__` 在 Windows 上会把
    detail 里的中文编码成乱码（实测 `502: 调用对话模型失败` → `502: ���û...`），
    用户会看到一串问号。`WorkflowPortPlanResponseError` 这类自带中文的也一样。
    所以优先取 `detail`，其次取 args，都拿不到才退回类名。
    """
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    args = getattr(exc, "args", ())
    if args and isinstance(args[0], str) and args[0].strip():
        return args[0].strip()
    text = str(exc).strip()
    return text or exc.__class__.__name__


def _run(task: PlanTask, runner) -> None:
    """守护线程体：跑规划，把结果写回任务与快照。"""
    try:
        plan = runner()
    except Exception as exc:  # noqa: BLE001 [EXC-保留] 任何失败都要变成可读终态，不能悬着
        msg = _error_text(exc)
        with _lock:
            task.status = "failed"
            task.error = msg
            _by_placeholder.pop(_key(task.thread_id, task.message_id), None)
        logger.info("编排后台任务失败 task=%s: %s", task.task_id, msg)
        _persist_failure(task, msg)
        return

    with _lock:
        task.status = "done"
        task.plan = plan
        _by_placeholder.pop(_key(task.thread_id, task.message_id), None)
    _persist_success(task, plan)


def start(thread_id: str, message_id: str, runner, *, card_id: str = "") -> PlanTask:
    """登记并启动一个后台编排任务；runner() 返回 plan dict，可抛异常。

    同一 (thread, message) 已有在跑的任务时抛 PlanTaskBusy——防止前端重试把
    同一条占位重复提交，导致后写覆盖先写。
    """
    key = _key(thread_id, message_id)
    with _lock:
        _prune_stale()
        running = _by_placeholder.get(key)
        if running and _tasks.get(running) and _tasks[running].status == "running":
            raise PlanTaskBusy("这条编排请求已在后台运行")
        task = PlanTask(
            task_id=uuid.uuid4().hex,
            thread_id=thread_id,
            message_id=message_id,
            card_id=card_id,
        )
        _tasks[task.task_id] = task
        _by_placeholder[key] = task.task_id

    threading.Thread(
        target=_run, args=(task, runner),
        name=f"wf-plan-{task.task_id[:8]}", daemon=True,
    ).start()
    return task


def reset_for_tests() -> None:
    """仅供单测：清空内存登记。"""
    with _lock:
        _tasks.clear()
        _by_placeholder.clear()
