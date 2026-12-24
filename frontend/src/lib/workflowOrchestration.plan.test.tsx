// @vitest-environment jsdom
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatMessage } from "../types/chat";
import type { RichContent } from "../components/RichInput";
import type { Template } from "../api/workflows";

vi.mock("../api/workflows", () => ({ getTemplateRaw: vi.fn() }));
vi.mock("../api/ai", () => ({ workflowPorts: vi.fn() }));
vi.mock("../api/comfyui", () => ({ uploadImage: vi.fn() }));

import { getTemplateRaw } from "../api/workflows";
import { workflowPorts } from "../api/ai";
import { uploadImage } from "../api/comfyui";
import { useWorkflowOrchestration } from "./workflowOrchestration";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const card: ChatMessage = {
  id: "card-1", role: "assistant", text: "",
  workflow: { templateId: "tpl-1", templateName: "测试流", draftGraph: null, capturedGraph: null, done: false },
};
const template = {
  id: "tpl-1", name: "测试流", source_path: "", exposed: [], node_order: ["6"],
  input_node_ids: ["6"], output_node_ids: [], created_at: 1, updated_at: 1,
} as Template;
const raw = {
  exposed_ids: ["6"],
  workflow: {
    nodes: [{ id: 6, type: "CLIPTextEncode", widgets_values: ["旧提示词"] }],
    links: [],
  },
};

let container: HTMLDivElement;
let root: Root;
let messages: ChatMessage[];
let setMessagesValue!: (value: ChatMessage[]) => void;
let latest: ReturnType<typeof useWorkflowOrchestration>;
let pushBot: (text: string) => void;
let runFreeText: (text: string, content?: RichContent, skipUserMsg?: boolean, userMsgId?: string) => void;
const runWorkflowNow = vi.fn();

function Harness() {
  const [value, setValue] = useState<ChatMessage[]>([card]);
  messages = value;
  setMessagesValue = setValue;
  latest = useWorkflowOrchestration({
    messages: value,
    setMessages: setValue,
    templates: [template],
    chat: { baseUrl: "", apiKey: "", modelName: "test" },
    comfyuiUrl: "http://127.0.0.1:8188",
    executionUrl: "http://remote-comfy.test:8188",
    runWorkflowNow,
    pushBot,
    runFreeText,
  });
  return null;
}

async function flush() {
  await act(async () => { await Promise.resolve(); });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getTemplateRaw).mockResolvedValue(raw);
  pushBot = vi.fn();
  runFreeText = vi.fn();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => root.render(<Harness />));
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("工作流编排反馈", () => {
  it("请求期间显示编排中，成功后替换为待确认计划", async () => {
    let resolve!: (value: { summary: string; ops: any[] }) => void;
    vi.mocked(workflowPorts).mockReturnValue(new Promise((done) => { resolve = done; }));
    let task!: Promise<void>;
    act(() => { task = latest.planWorkflowOps(card, "写一个夜景", { text: "写一个夜景", images: [], parts: [{ type: "text", text: "写一个夜景" }] }, true); });
    expect(messages[messages.length - 1]?.text).toBe("正在编排工作流输入口…");
    await act(async () => { resolve({ summary: "计划", ops: [{ node_id: "6", input: "text", action: "set_widget", value: "夜景提示词" }] }); await task; });
    expect(messages[messages.length - 1]?.portsPlan?.summary).toBe("计划");
    expect(messages.some((m) => m.text === "正在编排工作流输入口…")).toBe(false);
  });

  it("规划失败时把编排中占位改为可读失败，不留下假进度", async () => {
    vi.mocked(workflowPorts).mockRejectedValue(new Error("模型未配置"));
    await act(async () => {
      await latest.planWorkflowOps(card, "写一个夜景", { text: "写一个夜景", images: [], parts: [{ type: "text", text: "写一个夜景" }] }, true);
    });
    expect(messages[messages.length - 1]?.text).toContain("规划失败：模型未配置");
    expect(messages.some((m) => m.text === "正在编排工作流输入口…")).toBe(false);
  });

  it("已确认卡应用计划时有任何节点失败就返回 false，阻止运行旧图", async () => {
    const doneCard: ChatMessage = {
      ...card,
      workflow: { ...card.workflow!, done: true, capturedGraph: { "6": { class_type: "CLIPTextEncode", inputs: { text: "旧提示词" } } } },
    };
    const plan: ChatMessage = {
      id: "plan-fail", role: "assistant", text: "",
      portsPlan: {
        cardId: card.id, summary: "计划", images: [], status: "pending",
        ops: [{ node_id: "999", input: "text", action: "set_widget", value: "新提示词" }],
      },
    };
    act(() => setMessagesValue([doneCard, plan]));
    let applied = true;
    await act(async () => { applied = await latest.applyWorkflowOps(plan.id); });
    expect(applied).toBe(false);
    expect((messages[0].workflow!.capturedGraph as any)["6"].inputs.text).toBe("旧提示词");
  });

  it("没配置替换节点时明确失败，不回退普通对话", async () => {
    vi.mocked(getTemplateRaw).mockResolvedValue({ ...raw, exposed_ids: [] });
    await act(async () => {
      await latest.planWorkflowOps(card, "你好", { text: "你好", images: [], parts: [{ type: "text", text: "你好" }] }, true);
    });
    expect(runFreeText).not.toHaveBeenCalled();
    expect(messages[messages.length - 1]?.text).toContain("还没配置可替换的输入节点");
    expect(messages.some((m) => m.text.includes("正在编排"))).toBe(false);
  });

  it("把参考图上传到执行机台，随后以同一机台提交更新图", async () => {
    vi.mocked(uploadImage).mockResolvedValue({ name: "remote-reference.png", raw: {} });
    const plan: ChatMessage = {
      id: "plan-image", role: "assistant", text: "",
      portsPlan: {
        cardId: card.id, summary: "参考图计划", images: ["data:image/png;base64,AA=="], status: "pending",
        ops: [{ node_id: "6", input: "image", action: "set_image", image_index: 1 }],
      },
    };
    act(() => setMessagesValue([{
      ...card, workflow: { ...card.workflow!, done: true, capturedGraph: {
        "6": { class_type: "ImageConsumer", inputs: { image: ["7", 0] } },
        "7": { class_type: "LoadImage", inputs: { image: "old.png" } },
      } },
    }, plan]));
    await act(async () => { expect(await latest.applyWorkflowOps(plan.id)).toBe(true); });
    expect(uploadImage).toHaveBeenCalledWith(expect.any(File), "http://remote-comfy.test:8188");
    expect(messages[0].workflow?.capturedGraph).toMatchObject({
      "7": { inputs: { image: "remote-reference.png" } },
    });
    await vi.waitFor(() => expect(runWorkflowNow).toHaveBeenCalledWith(card.id, "http://remote-comfy.test:8188"));
  });
});
