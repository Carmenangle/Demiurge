// 编排后台任务的结果监听（2026-11-29 第二轮）。
//
// ## 它补的是哪个洞
//
// 第一轮把编排改成后端后台任务时，只做了「提交 + 切回来按快照恢复」，
// **没有等结果**：`planWorkflowOps` 拿到 task_id 就返回了。后端跑完会把计划写进
// 快照，但前端的 messages state 没人更新——用户**停留在当前页面**发编排，
// 就会永远卡在「正在编排工作流输入口…」。这比改造前更糟（原来是切页面才断）。
//
// ## 职责划分
//
// - 后端：跑规划，把结果写进快照（刷新/切页面后的真源）。
// - 本模块：轮询任务状态，**在页面还开着的时候**把结果推给调用方更新 UI。
// - 调用方组件卸载：回调被摘掉，轮询继续到终态为止；结果仍在快照里，
//   切回来由 useSessionLoad 恢复，不丢。
//
// 轮询是模块级的：一个 task 一个循环，多个订阅者共享，终态即停。

import { fetchWorkflowPortsTask, type PortsPlan } from "../api/ai";

export interface PlanWatchHandlers {
  /** 规划成功：拿回 plan，由调用方落成计划卡。 */
  onDone?: (plan: PortsPlan) => void;
  /** 规划失败：后端给的可读原因。 */
  onFailed?: (error: string) => void;
  /** 任务查不到（后端重启/超龄）：调用方应如实显示中断。 */
  onGone?: () => void;
}

type Entry = {
  handlers: Set<PlanWatchHandlers>;
  timer: ReturnType<typeof setTimeout> | null;
  stopped: boolean;
};

const entries = new Map<string, Entry>();

const POLL_MS = 1500;
// 上限保护：任务正常几十秒内结束；若后端异常一直 running，也不能让轮询无限挂着。
const MAX_POLLS = 400;   // 400 × 1.5s ≈ 10 分钟

async function tick(taskId: string, entry: Entry, count: number) {
  if (entry.stopped) return;
  let terminal: "done" | "failed" | "gone" | null = null;
  let plan: PortsPlan | null = null;
  let error = "";
  try {
    const st = await fetchWorkflowPortsTask(taskId);
    if (st.status === "done") { terminal = "done"; plan = st.plan; }
    else if (st.status === "failed") { terminal = "failed"; error = st.error || "规划失败"; }
    // running → 继续等
  } catch {
    // 404（进程重启/超龄）或网络异常：按「查不到」处理，让调用方如实收尾，
    // 不要永远转圈。
    terminal = "gone";
  }
  if (!terminal && count >= MAX_POLLS) {
    terminal = "failed";
    error = "编排等待超时，请重试。";
  }

  if (entry.stopped) return;
  if (terminal === null) {
    entry.timer = setTimeout(() => { void tick(taskId, entry, count + 1); }, POLL_MS);
    return;
  }

  // 终态：通知所有订阅者后停止轮询。
  entry.stopped = true;
  if (entry.timer) { clearTimeout(entry.timer); entry.timer = null; }
  entries.delete(taskId);
  for (const h of entry.handlers) {
    try {
      if (terminal === "done") h.onDone?.(plan || { summary: "", ops: [] });
      else if (terminal === "failed") h.onFailed?.(error);
      else h.onGone?.();
    } catch { /* 单个订阅者异常不影响其它 */ }
  }
  entry.handlers.clear();
}

/**
 * 监听一个编排任务直到终态。返回**取消订阅**函数：
 * 组件卸载时调用它摘掉自己的回调，但轮询本身会继续跑到终态（结果由快照兜底）。
 */
export function watchPlanTask(taskId: string, handlers: PlanWatchHandlers): () => void {
  if (!taskId) return () => {};
  let entry = entries.get(taskId);
  if (!entry) {
    entry = { handlers: new Set(), timer: null, stopped: false };
    entries.set(taskId, entry);
    entry.timer = setTimeout(() => { void tick(taskId, entry!, 1); }, POLL_MS);
  }
  const current = entry;
  current.handlers.add(handlers);
  return () => { current.handlers.delete(handlers); };
}

/** 仅供单测：全部停掉。 */
export function resetPlanWatchersForTests() {
  for (const entry of entries.values()) {
    entry.stopped = true;
    if (entry.timer) clearTimeout(entry.timer);
    entry.handlers.clear();
  }
  entries.clear();
}
