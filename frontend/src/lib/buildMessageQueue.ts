import type { WorkflowBuildActivity } from "./workflowBuildActivity";

/** 尚未提交给后端的搭建消息：只存在前端，等当前 active 任务结束后再发。 */
export type QueuedBuildMessage = {
  id: string;
  sessionId: string;
  need: string;
  advisor: boolean;
  direct: boolean;
  incremental: boolean;
  createdAt: number;
};

function matchesSession(activitySessionId: string, sessionId: string): boolean {
  const key = sessionId || "draft";
  return activitySessionId === key || activitySessionId === "draft";
}

/** 当前会话里真正占用 worker 的任务；终态不算 active。 */
export function activeSessionBuilds(
  activities: WorkflowBuildActivity[], sessionId: string,
): WorkflowBuildActivity[] {
  return activities.filter((activity) => (
    matchesSession(activity.sessionId, sessionId)
    && (activity.status === "running" || activity.status === "queued")
  ));
}

/** 正在读画布/建会话（尚未产生 activity）也算忙，避免两次发送并发提交。 */
export function shouldQueueBuild(
  activities: WorkflowBuildActivity[], sessionId: string, submitting: boolean,
): boolean {
  return submitting || activeSessionBuilds(activities, sessionId).length > 0;
}

export function sessionBuildQueue(
  queue: QueuedBuildMessage[], sessionId: string,
): QueuedBuildMessage[] {
  return queue.filter((item) => matchesSession(item.sessionId, sessionId));
}

export function enqueueBuildMessage(
  queue: QueuedBuildMessage[], item: QueuedBuildMessage,
): QueuedBuildMessage[] {
  return [...queue, item];
}

export function removeBuildMessage(
  queue: QueuedBuildMessage[], id: string,
): QueuedBuildMessage[] {
  return queue.filter((item) => item.id !== id);
}

/** 取当前会话队首，并把剩余队列原样返回；不修改入参。 */
export function nextBuildMessage(
  queue: QueuedBuildMessage[], sessionId: string,
): { item: QueuedBuildMessage; rest: QueuedBuildMessage[] } | null {
  const index = queue.findIndex((item) => matchesSession(item.sessionId, sessionId));
  if (index < 0) return null;
  return {
    item: queue[index],
    rest: [...queue.slice(0, index), ...queue.slice(index + 1)],
  };
}
