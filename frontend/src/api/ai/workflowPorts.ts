// 工作流输入口编排（原 api/ai.ts 编排段，2026-10-24 按资源域拆分）：
// AI 根据需求 + 选中节点的输入口结构，规划如何填充各输入口。返回操作计划（不执行，前端确认后再 apply）。
import { apiGet, apiPost } from "../client";
import { chatBody, POLL_TIMEOUT_MS, type Chat } from "./wire";

export interface PortOp {
  node_id: string;
  input: string;
  output?: string;             // replace_output：输出口名
  action: "set_widget" | "set_image" | "replace_output";
  value?: string | number | boolean;
  image_index?: number;        // set_image / 图像 replace_output：用第几张用户图（从 1 开始）
  kind?: "image" | "text";     // replace_output：替换源类型
  reason?: string;
}
export interface PortsPlan {
  summary: string;
  ops: PortOp[];
  is_orchestration?: boolean;   // false=AI 判定这句不是编排意图，前端应转普通对话
}

export function workflowPorts(
  scene: string,
  imageCount: number,
  nodeSchema: unknown[],
  modelName: string,
  chat: Chat,
  force = false,
  style = "",
  styleTemplate = "",
  repoId = "",
) {
  return apiPost<PortsPlan>("/ai/workflow-ports", {
    scene,
    image_count: imageCount,
    node_schema: nodeSchema,
    model_name: modelName,
    ...chatBody(chat),
    force,
    style,
    style_template: styleTemplate,
    repo_id: repoId,   // 后端据此取该仓库的当前色彩约束
  }, 180_000, undefined, "可能是模型未配置、中转较慢或节点结构过大。请检查对话模型配置后重试。");
}

// ===== 后台版（2026-11-29：切页面不再中断编排）=====
// 同步版的 Promise 绑在 ChatView 组件上，用户切到别的页面就没人接结果，
// 重新挂载时又被判成「编排已中断」。后台版把规划丢给服务端线程，
// 结果写回快照；前端切回来轮询即可，刷新/切页面都不影响执行。

/** 提交后台编排：立刻返回 task_id，不等 LLM。cardId 会随结果落快照，供计划卡「应用」定位画布。 */
export function startWorkflowPortsTask(
  threadId: string,
  messageId: string,
  scene: string,
  imageCount: number,
  nodeSchema: unknown[],
  modelName: string,
  chat: Chat,
  force = false,
  style = "",
  styleTemplate = "",
  repoId = "",
  cardId = "",
) {
  return apiPost<{ task_id: string; status: string }>("/ai/workflow-ports/async", {
    thread_id: threadId,
    message_id: messageId,
    card_id: cardId,
    scene,
    image_count: imageCount,
    node_schema: nodeSchema,
    model_name: modelName,
    ...chatBody(chat),
    force,
    style,
    style_template: styleTemplate,
    repo_id: repoId,
  }, 30_000, undefined, "提交编排任务失败，请检查后端是否在线。");
}

export interface WorkflowPortsTask {
  task_id: string;
  status: "running" | "done" | "failed";
  plan: PortsPlan | null;
  error: string;
}

/** 查询后台编排任务；404（进程重启/超龄）按失败处理，前端据此如实显示中断。 */
export function fetchWorkflowPortsTask(taskId: string) {
  return apiGet<WorkflowPortsTask>(
    `/ai/workflow-ports/task/${encodeURIComponent(taskId)}`,
  );
}

export interface RunningWorkflowPlan {
  task_id: string;
  thread_id: string;
  message_id: string;
}

/**
 * 在跑的编排任务：后台活动面板据此列出「编排中」（2026-11-29 用户实锤面板看不到编排）。
 *
 * 🔴 必须带超时：它在 `Promise.all` 里与「正在跑的对话」「排队消息」并发拉取。
 * 不传超时的话，后端慢/挂起时这个 await 永不返回 ⇒ `Promise.all` 永不 resolve
 * ⇒ **整个后台活动面板静默停更**，连对话生成的「生成中」都跟着消失。
 * 那种情况下 `.catch()` 兜不住（它只兜失败，兜不住永久挂起）。
 */
export function fetchRunningWorkflowPlans() {
  return apiGet<{ items: RunningWorkflowPlan[] }>(
    "/ai/workflow-ports/running", POLL_TIMEOUT_MS,
  );
}
