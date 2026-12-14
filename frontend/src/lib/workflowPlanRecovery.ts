// 编排占位的后端裁决（2026-11-29）。
//
// ## 它修的是什么
//
// 用户报：「切换别的页面就显示编排已中断」。旧实现在**每次会话加载**时无条件把
// 「正在编排工作流输入口…」占位改写成「已中断」——而那时后台请求往往还活着，
// 只是前端组件卸载后没人接 Promise 罢了。
//
// ## 现在的判定
//
// 加载时拿每条占位消息对应的 task_id 去问后端：
// - 任务在跑 / 已完成 ⇒ 保持占位，交给后续轮询把结果渲染出来；
// - 任务查不到（后端重启、超龄清理、task_id 丢失）⇒ 才如实标成「已中断」。
//
// 保守原则：**除"明确查不到"之外一律不判死**。宁可多显示一会儿"正在编排"，
// 也不能再出现「切个标签页就说中断」这种骗人的提示。
//
// 与 `agent_runner` 的 `/image-agent/running` 同思路：先问服务端真相，再决定 UI。

import type { ChatMessage } from "../types/chat";
import { fetchWorkflowPortsTask } from "../api/ai";
import { WORKFLOW_PLANNING_INTERRUPTED_TEXT, WORKFLOW_PLANNING_PLACEHOLDER } from "./workflowOrchestration";
import { recallPlanCard, recallPlanTask, isPlanDeleted } from "./workflowPlanTaskRegistry";
import { recallPlanImages } from "./workflowPlanImages";
import { watchPlanTask } from "./workflowPlanWatcher";

/** 单条占位的裁决：running=任务还活着，gone=确已中断。 */
export async function judgePlanMessage(messageId: string): Promise<"running" | "gone"> {
  const taskId = recallPlanTask(messageId);
  // 没有 task_id（刷新后丢失 / 本次升级前提交的旧占位）⇒ 无法定向续跑。
  // 这与「刷新丢在途请求」同口径，如实判中断，不假装还在跑。
  if (!taskId) return "gone";
  try {
    const st = await fetchWorkflowPortsTask(taskId);
    return st.status === "failed" ? "gone" : "running";
  } catch {
    // 404 = 任务不存在（进程重启 / 超龄清理）⇒ 真中断。
    // 网络类异常也走这里：后端不可用时同样无法续跑，判中断比永远转圈诚实。
    return "gone";
  }
}

/**
 * 对消息列表里的编排占位做后端裁决，返回修正后的列表。
 *
 * 只改写**判为 gone** 的那些；判为 running 的原样返回（保持「正在编排」文案，
 * 由快照轮询把最终结果带回来）。
 */
export async function reconcilePlanMessages(items: ChatMessage[]): Promise<ChatMessage[]> {
  // 已删除的计划不必再问后端：它已经不在了，裁决只会白打一轮接口。
  const pending = items.filter(
    (m) => m.text === WORKFLOW_PLANNING_PLACEHOLDER && !isPlanDeleted(m.id),
  );
  if (pending.length === 0) return items;

  const verdicts = new Map<string, "running" | "gone">();
  for (const m of pending) {
    verdicts.set(m.id, await judgePlanMessage(m.id));
  }
  if (![...verdicts.values()].includes("gone")) return items;

  return items.map((m) => (
    m.text === WORKFLOW_PLANNING_PLACEHOLDER && verdicts.get(m.id) === "gone"
      ? { ...m, text: WORKFLOW_PLANNING_INTERRUPTED_TEXT }
      : m
  ));
}

/**
 * 恢复出来的计划卡补图源（2026-11-29）。
 *
 * 后端写快照时 `portsPlan.images` 恒为空（图片是 dataURI，不进快照），但「应用」
 * 要按 image_index 取图上传 ComfyUI。同一次页面生命周期内图在本模块里还有，
 * 补回来；刷新后图没了，此时计划卡仍能看，只是涉及图片的 op 会提示缺图。
 */
export function restorePlanImages(items: ChatMessage[], threadId: string): ChatMessage[] {
  let changed = false;
  const next = items.map((m) => {
    if (!m.portsPlan || (m.portsPlan.images || []).length > 0) return m;
    const images = recallPlanImages(threadId, m.id);
    if (images.length === 0) return m;
    changed = true;
    return { ...m, portsPlan: { ...m.portsPlan, images } };
  });
  return changed ? next : items;
}

/**
 * 切页面回来后，对**仍在跑**的编排重新接上结果监听。
 *
 * 为什么必须做：监听回调是组件闭包。原组件卸载后，后台轮询即使拿到结果也只会
 * 去更新一个已经不存在的组件；新挂载的组件若只是按快照渲染，就会一直停在
 * 「正在编排…」直到下一次切走切回。用户看到的就会是"编排卡住"。
 *
 * 完成时按计划卡原样落进 messages；失败/查不到则写可读文案。
 */
export function resumePlanWatch(
  items: ChatMessage[],
  threadId: string,
  setMessages: (updater: (prev: ChatMessage[]) => ChatMessage[]) => void,
  isAlive: () => boolean = () => true,
): void {
  const patch = (messageId: string, make: (m: ChatMessage) => ChatMessage) => {
    if (!isAlive()) return;
    // 用户已删除这条计划 → 迟到的终态绝不回填（否则计划卡被删后自己复活，
    // 2026-11-30 实锤：删了卡、后台任务跑完又长出来一张）。
    if (isPlanDeleted(messageId)) return;
    setMessages((prev) => prev.map((m) => (m.id === messageId ? make(m) : m)));
  };
  for (const m of items) {
    if (m.text !== WORKFLOW_PLANNING_PLACEHOLDER) continue;
    if (isPlanDeleted(m.id)) continue;
    const taskId = recallPlanTask(m.id);
    if (!taskId) continue;
    const messageId = m.id;
    const stop = watchPlanTask(taskId, {
      onDone: (plan) => {
        stop();
        patch(messageId, (old) => ({
          ...old,
          text: "",
          portsPlan: {
            // cardId 优先用注册表里的（提交时记的），缺了再沿用已有值
            cardId: recallPlanCard(messageId) || old.portsPlan?.cardId || "",
            summary: plan.summary || "",
            ops: plan.ops || [],
            images: recallPlanImages(threadId, messageId),
            status: "pending",
          },
        }));
      },
      onFailed: (error) => {
        stop();
        patch(messageId, (old) => ({ ...old, text: `规划失败：${error}` }));
      },
      onGone: () => {
        stop();
        patch(messageId, (old) => ({ ...old, text: WORKFLOW_PLANNING_INTERRUPTED_TEXT }));
      },
    });
  }
}
