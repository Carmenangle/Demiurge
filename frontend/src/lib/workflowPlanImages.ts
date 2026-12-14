// 后台编排的图片暂存（2026-11-29）。
//
// 为什么需要：编排改成后端后台任务后，计划卡由后端写进快照——但**图片不进快照**
// （体积大、且快照是历史真源，不该塞 base64）。而计划卡的 `images` 是 apply 时
// 上传 ComfyUI 的图源，缺了就点不动「确认」。
//
// 所以图片按 `threadId + messageId` 存在**模块级** Map 里：模块生命周期跟着页面走，
// 组件卸载/切页面不丢；刷新则会丢——此时计划卡会显示但应用按钮因缺图而禁用，
// 用户重新发一次即可（与刷新丢在途请求同口径，不额外兜底）。

type PlanImage = string;

const store = new Map<string, PlanImage[]>();

const keyOf = (threadId: string, messageId: string) => `${threadId}|${messageId}`;

export function rememberPlanImages(threadId: string, messageId: string, images: PlanImage[]) {
  if (!threadId || !messageId) return;
  if (!images || images.length === 0) return;
  store.set(keyOf(threadId, messageId), images);
}

export function recallPlanImages(threadId: string, messageId: string): PlanImage[] {
  if (!threadId || !messageId) return [];
  return store.get(keyOf(threadId, messageId)) || [];
}

export function forgetPlanImages(threadId: string, messageId: string) {
  store.delete(keyOf(threadId, messageId));
}

/** 仅供单测：清空。 */
export function resetPlanImagesForTests() {
  store.clear();
}
