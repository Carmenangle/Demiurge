import { SEMANTIC_PROMPT, type Template } from "../api/workflows";
import type { ChatMessage } from "../types/chat";
import { workflowFieldBinding } from "./imagePromptProfiles";
import { isWorkflowRunRequest } from "./workflowCommand";

export interface WorkflowGraph {
  [nodeId: string]: {
    class_type?: string;
    inputs: Record<string, any>;
  };
}

export interface CompiledWorkflowPrompt {
  messageId: string;
  prompt: string;
  nodeId: string;
  input: string;
}

export interface WorkflowRunContext {
  card: ChatMessage;
  pendingPlan?: ChatMessage;
  compiled?: CompiledWorkflowPrompt;
  bindingError?: string;
}

const BLOCKED_PROMPT_REQUEST = /(?:如何|怎么|怎样|为什么|是否|能否|能不能|不要|别|无需|不需要|how\s+to|why|can\s+you|could\s+you)/;

export function isWorkflowPromptRequest(text: string): boolean {
  const normalized = text.trim().toLowerCase();
  if (!normalized || isWorkflowRunRequest(normalized) || BLOCKED_PROMPT_REQUEST.test(normalized)) return false;
  return /(?:提示词|prompt|moss|krea|自然语言|nl)/.test(normalized)
    && /(?:编写|编译|生成|转换|改写|优化|翻译|重写|整理|编排|变成|改成|布局)/.test(normalized);
}

export function extractCompiledPrompt(text: string): string {
  const blocks = [...text.matchAll(/```[^\n]*\n([\s\S]*?)```/g)]
    .map((match) => match[1].trim())
    .filter(Boolean);
  return (blocks[blocks.length - 1] || text).trim();
}

function positivePromptFields(template: Template) {
  return template.exposed.filter((field) => (
    workflowFieldBinding(field) === SEMANTIC_PROMPT
    || (!field.binding && field.semantic === SEMANTIC_PROMPT)
  ));
}

function writablePromptTarget(graph: unknown, template: Template): CompiledWorkflowPrompt | null {
  const source = graph as WorkflowGraph | null;
  const seen = new Set<string>();
  const targets: CompiledWorkflowPrompt[] = [];
  for (const field of positivePromptFields(template)) {
    const nodeId = String(field.node_id);
    const key = `${nodeId}\u0000${field.field}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const input = source?.[nodeId]?.inputs;
    if (!input || !Object.prototype.hasOwnProperty.call(input, field.field) || Array.isArray(input[field.field])) continue;
    targets.push({ messageId: "", prompt: "", nodeId, input: field.field });
  }
  return targets.length === 1 ? targets[0] : null;
}

export function resolveWorkflowRunContext(
  messages: readonly ChatMessage[],
  templates: readonly Template[],
  commandId?: string,
  explicitCardId?: string,
): WorkflowRunContext | null {
  const commandIndex = commandId ? messages.findIndex((message) => message.id === commandId) : messages.length - 1;
  if (commandIndex < 0) return null;
  const beforeCommand = messages.slice(0, commandIndex);
  const card = explicitCardId
    ? beforeCommand.find((message) => message.id === explicitCardId && message.workflow)
    : [...beforeCommand].reverse().find((message) => message.workflow);
  if (!card?.workflow) return null;
  if (explicitCardId) return { card };

  const cardIndex = beforeCommand.findIndex((message) => message.id === card.id);
  let requestIndex = beforeCommand.length - 1;
  while (requestIndex >= 0 && beforeCommand[requestIndex].role !== "user") requestIndex -= 1;
  const isCompileTurn = requestIndex > cardIndex && isWorkflowPromptRequest(beforeCommand[requestIndex].text);
  const plansAfterRequest = isCompileTurn
    ? beforeCommand.slice(requestIndex + 1).filter((message) => message.portsPlan?.cardId === card.id)
    : [];
  const pendingPlan = [...(isCompileTurn ? plansAfterRequest : beforeCommand.slice(cardIndex + 1))]
    .reverse().find((message) => message.portsPlan?.cardId === card.id && message.portsPlan.status === "pending");
  if (pendingPlan) return { card, pendingPlan };
  if (!isCompileTurn || plansAfterRequest.length > 0) return { card };

  const source = [...beforeCommand.slice(requestIndex + 1)].reverse().find((message) => (
    message.role === "assistant" && !message.system && !message.workflow && !message.portsPlan
    && !/^(?:规划失败|启动失败|没能读到|没找到|没有已确认)/.test(message.text.trim())
  ));
  const prompt = source ? extractCompiledPrompt(source.text) : "";
  if (!source || !prompt || card.workflow.promptSourceMessageId === source.id) return { card };
  const template = templates.find((item) => item.id === card.workflow!.templateId);
  if (!template) return { card, bindingError: "找不到目标工作流模板，已停止提交；请刷新模板列表后重试。" };
  const target = writablePromptTarget(card.workflow.capturedGraph, template);
  if (!target) {
    return {
      card,
      bindingError: positivePromptFields(template).length > 0
        ? "模板的正向提示词绑定不是唯一可写输入，已停止提交；请检查模板绑定或重新选择节点。"
        : "这个模板没有可用的正向提示词绑定，已停止提交；请先到工作流模板配置提示词输入节点。",
    };
  }
  return { card, compiled: { ...target, messageId: source.id, prompt } };
}

export type PromptGraphResult = {
  ok: true;
  graph: WorkflowGraph;
  nodeId: string;
  input: string;
} | {
  ok: false;
  reason: string;
};

export function applyCompiledPromptToGraph(graph: unknown, template: Template, prompt: string): PromptGraphResult {
  const target = writablePromptTarget(graph, template);
  if (!target) {
    const hasBinding = positivePromptFields(template).length > 0;
    return {
      ok: false,
      reason: hasBinding
        ? "模板的正向提示词绑定不是唯一可写输入，已停止提交；请检查模板绑定或重新选择节点。"
        : "这个模板没有可用的正向提示词绑定，已停止提交；请先到工作流模板配置提示词输入节点。",
    };
  }
  const next = JSON.parse(JSON.stringify(graph)) as WorkflowGraph;
  next[target.nodeId].inputs[target.input] = prompt;
  return { ok: true, graph: next, nodeId: target.nodeId, input: target.input };
}
