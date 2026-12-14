// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import ModalSource from "./WorkflowToolModal.tsx?raw";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../api/comfyui", () => ({
  comfyStatus: vi.fn(async () => ({ running: true })),
  uploadImage: vi.fn(async () => ({ name: "x.png" })),
}));
vi.mock("../api/workflows", () => ({
  getTemplateRaw: vi.fn(async () => ({
    workflow: { nodes: [{ id: 18, type: "KSampler" }, { id: 20, type: "EmptyLatentImage" }, { id: 22, type: "SaveImage" }] },
    exposed_ids: ["18", "20", "22"],
  })),
}));
vi.mock("../api/loras", () => ({ listLoras: vi.fn(async () => ({ items: [] })) }));
vi.mock("../lib/workflowCapture", () => ({
  requestFrameMessage: vi.fn(),
  captureWorkflowApiPrompt: vi.fn(async ({ workflow }: any) => ({
    prompt: { "18": { class_type: "KSampler" } }, workflow, opResults: [],
  })),
}));

import { WorkflowCard } from "./WorkflowCard";
import { captureWorkflowApiPrompt } from "../lib/workflowCapture";
import { comfyStatus } from "../api/comfyui";

const COMFY = "http://127.0.0.1:8188";
let container: HTMLDivElement;
let root: Root;
const onDone = vi.fn();

function message(done = false, draftGraph: unknown = null) {
  return {
    id: "card-1", role: "assistant" as const, text: "",
    workflow: { templateId: "t1", templateName: "T", draftGraph, capturedGraph: null, done },
  } as any;
}

async function render(done = false, draftGraph: unknown = null, autoConfirm = false) {
  await act(async () => {
    root.render(<WorkflowCard msg={message(done, draftGraph)} comfyUrl={COMFY}
      chatModel={{ baseUrl: "", apiKey: "", modelName: "" }} autoConfirm={autoConfirm}
      onDraft={() => {}} onDone={onDone} onReopen={() => {}} onRun={() => {}}
      onNotify={() => {}} onOrchestrate={() => {}} />);
  });
}

function frames(): HTMLIFrameElement[] {
  return [...container.querySelectorAll<HTMLIFrameElement>('iframe[id^="laf-workflow-"]')];
}

async function reply(frame: HTMLIFrameElement, type: string, payload?: unknown) {
  const win = frame.contentWindow;
  if (!win) throw new Error("missing frame window");
  await act(async () => {
    window.dispatchEvent(new MessageEvent("message", {
      source: win as unknown as MessageEventSource, origin: COMFY,
      data: { source: "laf_lock", type, payload },
    }));
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  onDone.mockClear();
  vi.mocked(captureWorkflowApiPrompt).mockClear();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("WorkflowCard 单画布生命周期", () => {
  it("所有所选节点一次载入同一个真实画布，不串行创建 iframe", async () => {
    await render();
    expect(frames()).toHaveLength(1);
    const frame = frames()[0];
    const spy = vi.spyOn(frame.contentWindow as Window, "postMessage");
    await reply(frame, "ready");
    expect(frames()).toHaveLength(1);
    expect(spy.mock.calls.some(([data]) => data?.type === "load"
      && data.payload.shared === true
      && JSON.stringify(data.payload.exposedIds) === JSON.stringify(["18", "20", "22"]))).toBe(true);
  });

  it("共享画布载入前禁止选择完毕，载入并校验全部节点后才自动确认", async () => {
    await render(false, null, true);
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    const submit = container.querySelector<HTMLButtonElement>("button.btn.primary");
    expect(submit?.disabled).toBe(true);
    expect(onDone).not.toHaveBeenCalled();
    await reply(frames()[0], "loaded");
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    expect(onDone).toHaveBeenCalledOnce();
    expect(captureWorkflowApiPrompt).toHaveBeenCalledWith(expect.objectContaining({
      frameWindow: frames()[0].contentWindow,
      reuseFrame: true,
    }));
    expect(submit?.disabled).toBe(false);
  });

  it("缺少所选节点的画布不进入就绪态", async () => {
    await render(false, null, true);
    await reply(frames()[0], "loaded");
    await reply(frames()[0], "graph", {
      workflow: { nodes: [{ id: 18, type: "KSampler" }, { id: 20, type: "EmptyLatentImage" }] },
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    expect(onDone).not.toHaveBeenCalled();
    expect(container.querySelector<HTMLButtonElement>("button.btn.primary")?.disabled).toBe(true);
  });

  it("共享画布最终加载失败不算就绪，不自动提交", async () => {
    await render(false, null, true);
    for (let attempt = 0; attempt < 4; attempt += 1) {
      await act(async () => { await vi.advanceTimersByTimeAsync(240_000); });
    }
    expect(frames()).toHaveLength(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(250); });
    expect(onDone).not.toHaveBeenCalled();
    expect(container.querySelector<HTMLButtonElement>("button.btn.primary")?.disabled).toBe(true);
  });

  it("确认只收起画布不卸载，更改复用同一个 iframe", async () => {
    await render();
    const first = frames()[0];
    await render(true);
    expect(frames()[0]).toBe(first);
    expect(first.closest('[style*="display: none"]')).not.toBeNull();
    await render(false);
    expect(frames()[0]).toBe(first);
    expect(first.closest('[style*="display: none"]')).toBeNull();
  });

  it("草稿回流不重取模板、不重建共享 iframe", async () => {
    await render();
    const first = frames()[0];
    const spy = vi.spyOn(first.contentWindow as Window, "postMessage");
    await render(false, { nodes: [{ id: 18, type: "KSampler", widgets_values: ["changed"] }] });
    expect(frames()[0]).toBe(first);
    expect(spy.mock.calls.some(([data]) => data?.type === "load")).toBe(false);
  });

  it("弹窗 WorkflowCard 的 key 不随草稿和确认状态变化", () => {
    expect(ModalSource).toMatch(/<WorkflowCard\s+key=\{node\.id\}/);
    expect(ModalSource).not.toMatch(/key=\{`\$\{node\.id\}:\$\{node\.wfDraft/);
  });
});

// 2026-11-30 用户实锤：点「应用」后系统提示「正在写入共享画布并自动选择完毕…」，
// 然后界面上再没有任何后续反馈，也看不到画布真正在跑。根因是 laf-finish-card
// 事件在「卡已确认 / 画布忙 / 画布未载入完」三种情况下被静默忽略。
// 这三条锁住：每种跳过都必须给用户一句可读原因，绝不静默。
describe("laf-finish-card 跳过原因必须可见", () => {
  function renderWithNotify(done: boolean, notify: (t: string) => void) {
    act(() => {
      root.render(<WorkflowCard msg={message(done)} comfyUrl={COMFY}
        chatModel={{ baseUrl: "", apiKey: "", modelName: "" }} autoConfirm={false}
        onDraft={() => {}} onDone={onDone} onReopen={() => {}} onRun={() => {}}
        onNotify={notify} onOrchestrate={() => {}} />);
    });
  }

  async function fireFinish(cardId = "card-1") {
    await act(async () => {
      window.dispatchEvent(new CustomEvent("laf-finish-card", {
        detail: { cardId, ops: [{ node_id: "18", input: "seed", action: "set_widget", value: "1" }] },
      }));
    });
  }

  it("已确认的卡收到自动写入请求 ⇒ 说明原因，不静默", async () => {
    const notes: string[] = [];
    renderWithNotify(true, (t) => notes.push(t));
    await fireFinish();
    expect(notes.join("\n")).toContain("已确认");
  });

  it("画布未载入完成 ⇒ 说明原因，不静默", async () => {
    const notes: string[] = [];
    renderWithNotify(false, (t) => notes.push(t));
    // 刚挂载，模板还没回、节点未就绪即触发
    await fireFinish();
    // 原断言只看「载入」二字；2026-11-30 起归因分流，「模板没读到」和「画布在载入」
    // 是两句不同的话（用户实锤：模板都显示出来了却被告知没载入完成）。
    // 这里锁的是本用例的真意——**必须给出可读原因**，且原因指向模板/载入这一层，
    // 不能静默、也不能甩给 ComfyUI（模板根本没回来，ComfyUI 判不到那儿）。
    const text = notes.join("\n");
    expect(text.length).toBeGreaterThan(0);
    expect(text).toMatch(/模板|载入/);
  });

  it("模板读到了、ComfyUI 连不上 ⇒ 明确说「连不上 ComfyUI」，不甩锅给模板", async () => {
    // 用户实锤场景：节点列表来自后端所以显示正常，但 iframe 画布因 ComfyUI 掉线起不来。
    // 旧代码一律回「画布还没载入完成」，用户对着满屏节点无从下手。
    // 这里让模板正常返回、但 ComfyUI 探测不到（comfyStatus 未 resolve），再触发写入。
    vi.mocked(comfyStatus).mockImplementation(() => new Promise(() => {}));
    const notes: string[] = [];
    renderWithNotify(false, (t) => notes.push(t));
    await act(async () => { await Promise.resolve(); });
    await fireFinish();
    const text = notes.join("\n");
    expect(text).toContain("ComfyUI");
  });

  it("事件针对别的卡 ⇒ 本卡完全不响应", async () => {
    const notes: string[] = [];
    renderWithNotify(false, (t) => notes.push(t));
    await fireFinish("other-card");
    expect(notes).toEqual([]);
  });
});
