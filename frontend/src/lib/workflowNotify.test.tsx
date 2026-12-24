// @vitest-environment jsdom
// 进度/状态反馈走临时提示，不占对话上下文（2026-11-30 用户拍板）。
//
// ## 用户的原话
//
// 「像『生成较复杂、仍在后台进行，出图后会自动载入』、『已更新参数 1/1 项（已确认工作流）
//   ✓ #168 value 直接输入 /s 提交』这种内容本质算提示，所以说不是在对话中呈现而是在
//   弹窗提示再消失，不占据对话的上下文」
//
// ## 分界线（这是本套件要锁的唯一一条规则）
//
// 「用户以后还回不回来看」
//   - 进度 / 成功 / 已完成 ⇒ 说过就过期 ⇒ notify（toast，自动消失，不进快照）
//   - 错误 / 需要用户行动    ⇒ 用户要回头看清 ⇒ pushBot（留在对话）
//
// 反向回归最怕的是"一刀切全塞进 toast"：提交失败的原因一闪而过，用户就再也查不到了。
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatMessage } from "../types/chat";
import { useWorkflowOrchestration } from "./workflowOrchestration";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const card = {
  id: "card-1", role: "assistant" as const, text: "",
  workflow: {
    templateId: "t1", templateName: "T", done: true, draftGraph: null,
    capturedGraph: {
      "168": { class_type: "PrimitiveStringMultiline", inputs: { value: "old" } },
    },
  },
} as unknown as ChatMessage;

const plan = {
  id: "plan-1", role: "assistant" as const, text: "",
  portsPlan: {
    cardId: "card-1", summary: "改提示词",
    ops: [{ node_id: "168", action: "set_widget", input: "value", value: "new" }],
    images: [], status: "pending" as const,
  },
} as unknown as ChatMessage;

let container: HTMLDivElement;
let root: Root;
let latest: ReturnType<typeof useWorkflowOrchestration>;
let pushBot: ReturnType<typeof vi.fn<(text: string) => void>>;
let onNotify: ReturnType<typeof vi.fn<(msg: string, kind?: "info" | "error" | "success") => void>>;

function Harness({ initial, notified, runner }: {
  initial: ChatMessage[];
  notified: boolean;
  runner?: () => void;
}) {
  const [value, setValue] = useState<ChatMessage[]>(initial);
  latest = useWorkflowOrchestration({
    messages: value,
    setMessages: setValue,
    templates: [],
    chat: { baseUrl: "", apiKey: "", modelName: "test" },
    comfyuiUrl: "http://127.0.0.1:8188",
    pushBot,
    onNotify: notified ? onNotify : undefined,
    runFreeText: vi.fn(),
    runWorkflowNow: runner,
  });
  return null;
}

async function render(initial: ChatMessage[], notified = true, runner?: () => void) {
  act(() => root.render(<Harness initial={initial} notified={notified} runner={runner} />));
  await act(async () => { await Promise.resolve(); });
}

beforeEach(() => {
  pushBot = vi.fn();
  onNotify = vi.fn();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.restoreAllMocks();
});

const botTexts = () => pushBot.mock.calls.map((c) => String(c[0]));
const toastTexts = () => onNotify.mock.calls.map((c) => String(c[0]));

describe("编排通知：进度进 toast、错误进对话", () => {
  it("★ 「已更新参数」走 toast，不在对话里多一条", async () => {
    await render([card, plan], true);
    await act(async () => { await latest.applyWorkflowOps("plan-1"); });

    expect(toastTexts().some((t) => t.includes("已更新参数"))).toBe(true);
    expect(botTexts().some((t) => t.includes("已更新参数"))).toBe(false);
  });

  it("★ 目标工作流卡不存在 ⇒ 仍进对话（错误要能回头看清）", async () => {
    const orphan = {
      id: "plan-1", role: "assistant" as const, text: "",
      portsPlan: { cardId: "missing", summary: "", ops: [], images: [], status: "pending" as const },
    } as unknown as ChatMessage;

    await render([orphan], true);
    await act(async () => { await latest.applyWorkflowOps("plan-1"); });

    expect(botTexts().some((t) => t.includes("目标工作流卡不存在"))).toBe(true);
    expect(toastTexts().some((t) => t.includes("目标工作流卡不存在"))).toBe(false);
  });

  it("没有 onNotify 时退回 pushBot（不能静默丢失反馈）", async () => {
    await render([card, plan], false);
    await act(async () => { await latest.applyWorkflowOps("plan-1"); });

    expect(pushBot).toHaveBeenCalled();
  });

  it("★ 同一计划卡可以重复应用（失败后原地重试，不必重打需求）", async () => {
    await render([card, plan], true);

    const first = await act(async () => latest.applyWorkflowOps("plan-1"));
    const second = await act(async () => latest.applyWorkflowOps("plan-1"));

    // 两次都应真正执行并成功，而不是第二次因为"已应用"直接短路
    expect(first).toBe(true);
    expect(second).toBe(true);
    // 已确认卡走同步写入，每次都推一条「已更新参数」
    const okMsgs = toastTexts().filter((t) => t.includes("已更新参数"));
    expect(okMsgs.length).toBe(2);
  });

  it("★ 同一计划卡可以重复应用（未确认卡路径，走画布派发）", async () => {
    // 未确认卡：每次 apply 都应重新派发 laf-finish-card，不能被"已应用"短路
    const draftCard = {
      id: "card-2", role: "assistant" as const, text: "",
      workflow: { templateId: "t1", templateName: "T", done: false, draftGraph: { nodes: [], links: [] }, capturedGraph: null },
    } as unknown as ChatMessage;
    const draftPlan = {
      id: "plan-2", role: "assistant" as const, text: "",
      portsPlan: {
        cardId: "card-2", summary: "",
        ops: [{ node_id: "168", action: "set_widget", input: "value", value: "new" }],
        images: [], status: "applied" as const,     // 已应用状态也要能重试
      },
    } as unknown as ChatMessage;

    const dispatched: string[] = [];
    const onFinish = (e: Event) => { dispatched.push(String((e as CustomEvent).detail?.cardId)); };
    window.addEventListener("laf-finish-card", onFinish);
    try {
      await render([draftCard, draftPlan], true);
      await act(async () => { await latest.applyWorkflowOps("plan-2"); });
      await act(async () => { latest.applyWorkflowOps("plan-2"); });
    } finally {
      window.removeEventListener("laf-finish-card", onFinish);
    }

    expect(dispatched.filter((id) => id === "card-2").length).toBe(2);
  });

  it("★ 进度/成功提示都不进对话（只走 toast）", async () => {
    await render([card, plan], true);
    await act(async () => { await latest.applyWorkflowOps("plan-1"); });

    // 除了错误类，成功路径不该在对话里留任何系统消息
    expect(botTexts()).toEqual([]);
  });
});

// ---------------------------------------------------------------------------
// AI 编排默认直接提交（2026-11-30 用户拍板）
//
// 「指令 /s 如果是 ai 编排默认是不发出的，而是 ai 直接输入参数直接提交执行」
// ---------------------------------------------------------------------------

describe("编排写完直接提交", () => {
  it("★ 全部 op 成功 ⇒ 自动触发提交，不需要用户再打 /s", async () => {
    const runWorkflowNow = vi.fn();
    await render([card, plan], true, runWorkflowNow);

    await act(async () => { await latest.applyWorkflowOps("plan-1"); });
    // 用 setTimeout(0) 让图先进 state 再提交
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });

    expect(runWorkflowNow).toHaveBeenCalledWith("card-1", expect.any(String));
  });

  it("★ 有 op 失败 ⇒ 不自动提交（别用错参数出图）", async () => {
    const runWorkflowNow = vi.fn();
    // node_id 不存在 ⇒ applyOpsToCaptured 标记该条失败
    const badPlan = {
      id: "plan-1", role: "assistant" as const, text: "",
      portsPlan: {
        cardId: "card-1", summary: "",
        ops: [{ node_id: "999", action: "set_widget", input: "value", value: "x" }],
        images: [], status: "pending" as const,
      },
    } as unknown as ChatMessage;

    await render([card, badPlan], true, runWorkflowNow);
    await act(async () => { await latest.applyWorkflowOps("plan-1"); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });

    expect(runWorkflowNow).not.toHaveBeenCalled();
    // 但要如实告诉用户为什么没自动跑
    expect(toastTexts().some((t) => t.includes("暂停自动出图"))).toBe(true);
  });

  it("没有注入 runWorkflowNow 时退回提示手动 /s（老调用方仍可用）", async () => {
    await render([card, plan], true, undefined);
    await act(async () => { await latest.applyWorkflowOps("plan-1"); });

    expect(toastTexts().some((t) => t.includes("/s"))).toBe(true);
  });
});
