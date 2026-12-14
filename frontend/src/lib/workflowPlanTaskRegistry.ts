// 后台编排任务与占位消息的对照表（2026-11-29）。
//
// 编排改成后端任务后，「这条占位消息对应哪个 task」必须能在**切页面回来**时找回，
// 否则加载时无从判断该任务是死是活，只能一律判中断（旧 bug）。
//
// 存两处：
// - 模块级 Map：同一次页面生命周期内切页面/切仓库都可靠（组件卸载不丢）；
// - sessionStorage：抗「前端热更重载」但仍不抗「浏览器刷新丢会话」——后者本就
//   无法续跑（后端任务只活在进程内存），如实显示中断即可。
//
// 不用 localStorage：那是跨会话的长期存储，编排任务是瞬时的，留久了只会污染。

const memory = new Map<string, string>();
const SS_PREFIX = "laf_wf_plan_task:";
// 目标工作流卡 id：切页面回来后重建计划卡要用（任务未完成时快照里还没有 portsPlan）。
const SS_CARD_PREFIX = "laf_wf_plan_card:";
const cardMemory = new Map<string, string>();

const canUseSS = () => typeof sessionStorage !== "undefined";

export function rememberPlanTask(messageId: string, taskId: string, cardId = "") {
  if (!messageId || !taskId) return;
  memory.set(messageId, taskId);
  if (cardId) cardMemory.set(messageId, cardId);
  try {
    if (!canUseSS()) return;
    sessionStorage.setItem(SS_PREFIX + messageId, taskId);
    if (cardId) sessionStorage.setItem(SS_CARD_PREFIX + messageId, cardId);
  } catch { /* 隐私模式忽略 */ }
}

/** 该占位消息对应的工作流卡 id（切回后重建计划卡用）。 */
export function recallPlanCard(messageId: string): string {
  if (!messageId) return "";
  const hit = cardMemory.get(messageId);
  if (hit) return hit;
  try {
    const ss = canUseSS() ? sessionStorage.getItem(SS_CARD_PREFIX + messageId) : null;
    if (ss) { cardMemory.set(messageId, ss); return ss; }
  } catch { /* 忽略 */ }
  return "";
}

export function recallPlanTask(messageId: string): string {
  if (!messageId) return "";
  const hit = memory.get(messageId);
  if (hit) return hit;
  try {
    const ss = canUseSS() ? sessionStorage.getItem(SS_PREFIX + messageId) : null;
    if (ss) { memory.set(messageId, ss); return ss; }
  } catch { /* 忽略 */ }
  return "";
}

export function forgetPlanTask(messageId: string) {
  memory.delete(messageId);
  cardMemory.delete(messageId);
  try {
    if (!canUseSS()) return;
    sessionStorage.removeItem(SS_PREFIX + messageId);
    sessionStorage.removeItem(SS_CARD_PREFIX + messageId);
  } catch { /* 忽略 */ }
}

/**
 * 用户删除编排计划（或占位）后彻底注销（2026-11-30 用户实锤：
 * 「输入口编排怎么不能像正常消息一样编辑删除」）。
 *
 * 只删消息不够——后台任务还在跑，`watchPlanTask` 拿到终态后仍然会按 messageId
 * 回填，等于把用户刚删掉的计划卡**又复活一遍**。所以删除必须同时：
 * 摘掉该消息的 task 对照（`reconcilePlanMessages` / `resumePlanWatch` 就不会再认领它），
 * 并登记墓碑——墓碑不清，任何后续回填都写不进来。
 *
 * 墓碑放模块级 Map 而不放 sessionStorage：刷新后消息本来也就不在了，
 * 没必要把墓碑持久化（那会误伤同 id 的未来消息）。
 */
const deleted = new Set<string>();

export function markPlanDeleted(messageId: string) {
  if (!messageId) return;
  deleted.add(messageId);
  forgetPlanTask(messageId);
}

export function isPlanDeleted(messageId: string): boolean {
  return deleted.has(messageId);
}

/** 仅供单测：清墓碑。 */
export function resetPlanTombstonesForTests() {
  deleted.clear();
}

/** 仅供单测：清空。 */
export function resetPlanTasksForTests() {
  memory.clear();
  cardMemory.clear();
  deleted.clear();
  try {
    if (!canUseSS()) return;
    const keys: string[] = [];
    for (let i = 0; i < sessionStorage.length; i++) {
      const k = sessionStorage.key(i);
      if (k && (k.startsWith(SS_PREFIX) || k.startsWith(SS_CARD_PREFIX))) keys.push(k);
    }
    keys.forEach((k) => sessionStorage.removeItem(k));
  } catch { /* 忽略 */ }
}
