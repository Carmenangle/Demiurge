import { describe, expect, it } from "vitest";

import type { Template } from "../api/workflows";
import type { ChatMessage } from "../types/chat";
import {
  applyCompiledPromptToGraph,
  extractCompiledPrompt,
  isWorkflowPromptRequest,
  resolveWorkflowRunContext,
} from "./workflowRunContext";

const template = {
  id: "tpl-1",
  name: "测试流",
  source_path: "",
  node_order: ["329", "6"],
  input_node_ids: ["329"],
  output_node_ids: [],
  created_at: 1,
  updated_at: 1,
  exposed: [
    { node_id: "329", field: "value", label: "提示词", control: "textarea", semantic: "text", binding: "prompt", default: "" },
    { node_id: "6", field: "text", label: "负面", control: "textarea", semantic: "text", binding: "negative_prompt", default: "" },
  ],
} as Template;

const graph = {
  "329": { class_type: "PrimitiveStringMultiline", inputs: { value: "旧提示词" } },
  "6": { class_type: "CLIPTextEncode", inputs: { text: "负面词", clip: ["7", 0] } },
  "7": { class_type: "CheckpointLoaderSimple", inputs: { ckpt_name: "model.safetensors" } },
};

function card(id: string, done = true): ChatMessage {
  return {
    id,
    role: "assistant",
    text: "",
    workflow: { templateId: "tpl-1", templateName: "测试流", draftGraph: null, capturedGraph: graph, done },
  };
}

const command: ChatMessage = { id: "run", role: "user", text: "帮我提交到工作流并运行工作流" };

function compiledTurn(sourceId = "compiled"): ChatMessage[] {
  return [
    card("card-1"),
    { id: "request", role: "user", text: "请把这段内容编译成工作流提示词" },
    { id: sourceId, role: "assistant", text: "说明如下：\n```text\ncompiled prompt\nsecond line\n```\n以上是结果。" },
  ];
}

describe("工作流提示词语义", () => {
  it.each([
    "请把这段内容编译成工作流提示词",
    "帮我编写一个 MOSS 布局提示词",
    "把这段内容改成英文 prompt",
    "让 AI 编排成 MOSS 官方布局格式的提示词",
  ])("识别已选工作流下的提示词编写请求：%s", (text) => {
    expect(isWorkflowPromptRequest(text)).toBe(true);
  });

  it.each([
    "不要编写提示词",
    "怎么写提示词",
    "帮我写一个夜景",
    "运行工作流",
    "把工作流的尺寸改成 1024",
  ])("不接管否定、问答或普通参数修改：%s", (text) => {
    expect(isWorkflowPromptRequest(text)).toBe(false);
  });

  it("优先提取最后一个代码块，不把说明文字当提示词", () => {
    expect(extractCompiledPrompt("示例：\n```text\nexample\n```\n最终：\n```\nfinal prompt\n```\n说明")).toBe("final prompt");
  });
});

describe("运行命令的上下文绑定", () => {
  it("选择最新工作流卡，不回退到更旧的已确认卡", () => {
    const messages = [card("old"), card("latest"), command];
    expect(resolveWorkflowRunContext(messages, [template], "run")?.card.id).toBe("latest");
  });

  it("最新卡未确认时也不冒充旧卡可运行", () => {
    const messages = [card("old"), card("latest", false), command];
    expect(resolveWorkflowRunContext(messages, [template], "run")?.card).toMatchObject({ id: "latest", workflow: { done: false } });
  });

  it("优先认领同一张卡最新的待应用计划", () => {
    const plan: ChatMessage = {
      id: "plan", role: "assistant", text: "",
      portsPlan: { cardId: "card-1", summary: "计划", ops: [], images: [], status: "pending" },
    };
    const messages = [...compiledTurn(), plan, command];
    expect(resolveWorkflowRunContext(messages, [template], "run")?.pendingPlan?.id).toBe("plan");
  });

  it("不把其他工作流卡的计划套到当前卡", () => {
    const plan: ChatMessage = {
      id: "plan", role: "assistant", text: "",
      portsPlan: { cardId: "other", summary: "计划", ops: [], images: [], status: "pending" },
    };
    const messages = [...compiledTurn(), plan, command];
    expect(resolveWorkflowRunContext(messages, [template], "run")?.pendingPlan).toBeUndefined();
  });

  it("恢复前文编译产物并定位模板真实 prompt 绑定", () => {
    const context = resolveWorkflowRunContext([...compiledTurn(), command], [template], "run");
    expect(context?.compiled).toEqual({
      messageId: "compiled",
      prompt: "compiled prompt\nsecond line",
      nodeId: "329",
      input: "value",
    });
  });

  it("前文编译稿存在但目标绑定缺失时返回终止原因，不回退旧图", () => {
    const missingCard = {
      ...card("card-1"),
      workflow: { ...card("card-1").workflow!, capturedGraph: { "6": graph["6"] } },
    };
    const context = resolveWorkflowRunContext([missingCard, ...compiledTurn().slice(1), command], [template], "run");
    expect(context?.compiled).toBeUndefined();
    expect(context?.bindingError).toContain("不是唯一可写输入");
  });

  it("旧的已应用计划不阻止新一轮编译产物恢复", () => {
    const oldPlan: ChatMessage = {
      id: "old-plan", role: "assistant", text: "",
      portsPlan: { cardId: "card-1", summary: "旧计划", ops: [], images: [], status: "applied" },
    };
    const context = resolveWorkflowRunContext([card("card-1"), oldPlan, ...compiledTurn().slice(1), command], [template], "run");
    expect(context?.compiled?.messageId).toBe("compiled");
  });

  it("新一轮编译产物优先于更早的待应用计划", () => {
    const oldPlan: ChatMessage = {
      id: "old-plan", role: "assistant", text: "",
      portsPlan: { cardId: "card-1", summary: "旧计划", ops: [], images: [], status: "pending" },
    };
    const context = resolveWorkflowRunContext([card("card-1"), oldPlan, ...compiledTurn().slice(1), command], [template], "run");
    expect(context?.pendingPlan).toBeUndefined();
    expect(context?.compiled?.messageId).toBe("compiled");
  });

  it("已消费的编译消息不会覆盖用户随后手工改过的图", () => {
    const latest = { ...card("card-1"), workflow: { ...card("card-1").workflow!, promptSourceMessageId: "compiled" } };
    const context = resolveWorkflowRunContext([latest, ...compiledTurn().slice(1), command], [template], "run");
    expect(context?.compiled).toBeUndefined();
  });

  it("用户忽略计划后不从旧正文偷偷恢复参数", () => {
    const plan: ChatMessage = {
      id: "plan", role: "assistant", text: "",
      portsPlan: { cardId: "card-1", summary: "计划", ops: [], images: [], status: "ignored" },
    };
    const context = resolveWorkflowRunContext([...compiledTurn(), plan, command], [template], "run");
    expect(context?.compiled).toBeUndefined();
  });

  it("卡片按钮显式指定卡时不消费聊天上下文", () => {
    const context = resolveWorkflowRunContext([...compiledTurn(), command], [template], "run", "card-1");
    expect(context?.compiled).toBeUndefined();
    expect(context?.pendingPlan).toBeUndefined();
  });
});

describe("编译产物写入 capturedGraph", () => {
  it("只改模板绑定的正向提示词字段，保留其他节点与原图", () => {
    const result = applyCompiledPromptToGraph(graph, template, "new prompt");
    expect(result.ok).toBe(true);
    if (!result.ok) return;
    expect(result.graph["329"].inputs.value).toBe("new prompt");
    expect(result.graph["6"].inputs.text).toBe("负面词");
    expect(result.graph["7"].inputs.ckpt_name).toBe("model.safetensors");
    expect(graph["329"].inputs.value).toBe("旧提示词");
  });

  it("绑定字段不存在或仍是连线时拒绝猜测写入", () => {
    expect(applyCompiledPromptToGraph({ "6": graph["6"] }, template, "new prompt")).toMatchObject({ ok: false });
    expect(applyCompiledPromptToGraph({
      "329": { class_type: "PrimitiveStringMultiline", inputs: { value: ["8", 0] } },
      "6": graph["6"],
    }, template, "new prompt")).toMatchObject({ ok: false });
  });

  it("出现多个可写正向提示词口时拒绝任意挑选", () => {
    const ambiguous = {
      ...template,
      exposed: [...template.exposed, { ...template.exposed[0], node_id: "9" }],
    } as Template;
    const result = applyCompiledPromptToGraph({ ...graph, "9": { class_type: "PrimitiveStringMultiline", inputs: { value: "另一口" } } }, ambiguous, "new prompt");
    expect(result.ok).toBe(false);
  });
});
