// @vitest-environment jsdom
// 编排态下 LoRA 数据直接套用（2026-11-30 用户拍板「直接应用就行」）。
//
// ## 用户报的现象
//
// 用 krea2 全能流点「应用到画布」，65 秒后只看到这句兜底文案：
//   「如果上方没有出现『AI 已写入 N/M 个输入口』之类的反馈，说明这张卡没有接管
//     自动写入（常见原因：画布还没载入完、该卡已确认过、画布正忙，或弹出了
//     LoRA 数据确认框等你处理）」
//
// ## 根因
//
// handleDone 抓到参数后，只要检测到**有数据存档的 LoRA**，就 setPendingLora 后 return，
// 把整个「选择完毕」挂起，等用户点一个 portal 渲染的确认框。用户流的 lora_stack 挂了
// 9 个 LoRA，几乎必然命中 ⇒ onDone 永不触发 ⇒ 只有 65 秒兜底。
//
// ## 现在的契约
//
// - 编排态（带 ops）：LoRA 数据**直接合并写入**，不弹框、不挂起，onDone 正常触发；
// - 手动「选择完毕」（无 ops）：仍保留确认框（用户没表达过写入意图，覆盖权重该先问）。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const H = vi.hoisted(() => ({
  /** listLoras 返回的存档记录；非空时 buildWorkflowLoraProposal 才会出提案 */
  loraItems: [] as any[],
  /** captureWorkflowApiPrompt 是否返回有效 prompt */
  promptOk: true,
  calls: [] as any[],
}));

vi.mock("../api/comfyui", () => ({
  comfyStatus: vi.fn(async () => ({ running: true })),
  uploadImage: vi.fn(async () => ({ name: "x.png" })),
}));
vi.mock("../api/workflows", () => ({
  getTemplateRaw: vi.fn(async () => ({
    workflow: {
      nodes: [{ id: 18, type: "KSampler" }, { id: 20, type: "EmptyLatentImage" }, { id: 22, type: "SaveImage" }],
      links: [],
    },
    exposed_ids: ["18", "20", "22"],
  })),
}));
vi.mock("../api/loras", () => ({
  listLoras: vi.fn(async () => ({ items: H.loraItems })),
}));
vi.mock("../lib/workflowCapture", () => ({
  requestFrameMessage: vi.fn(),
  captureWorkflowApiPrompt: vi.fn(async (args: any) => {
    H.calls.push(args);
    // ⚠ 必须让抓取结果里**真的带一个 LoRA**（API 格式的 lora_name），
    // 否则 handleDone 里 workflowLoraNames() 返回空、根本进不了 LoRA 分支，
    // 测试就成了"测了个寂寞"（2026-11-30 踩过：红测不红，才发现没覆盖到）。
    const base = (args?.workflow as any) ?? { nodes: [], links: [] };
    return {
      prompt: H.promptOk
        ? {
          "18": { class_type: "KSampler", inputs: { positive: ["99", 0] } },
          "72": {
            class_type: "Lora Loader (LoraManager)",
            inputs: { lora_name: "wlop_c1-st4000", strength_model: 0.4 },
          },
          "99": { class_type: "CLIPTextEncode", inputs: { text: "a cat" } },
        }
        : null,
      workflow: base,
      opResults: [],
    };
  }),
}));

import { WorkflowCard } from "./WorkflowCard";

const COMFY = "http://127.0.0.1:8188";
let container: HTMLDivElement;
let root: Root;
const onDone = vi.fn();
const notes: string[] = [];

function message(done = false) {
  return {
    id: "card-1", role: "assistant" as const, text: "",
    workflow: {
      templateId: "t1", templateName: "T",
      draftGraph: {
        nodes: [{ id: 18, type: "KSampler" }, { id: 20, type: "EmptyLatentImage" }, { id: 22, type: "SaveImage" }],
        links: [],
      },
      capturedGraph: null, done,
    },
  } as any;
}

/** 走完「画布 ready → loaded」，让卡片进入可写入状态。 */
async function readyCanvas() {
  // comfyStatus 是异步探测：必须等它 resolve，NodeCard 才会 setComfyReady(true)。
  // 用 advanceTimersByTimeAsync 把微任务队列也冲干净（单纯 advanceTimers 不够）。
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
  let frame = container.querySelector<HTMLIFrameElement>('iframe[id^="laf-workflow-"]');
  if (!frame) {
    // 探针可能还在 5s 轮询间隔里，再推一轮
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    frame = container.querySelector<HTMLIFrameElement>('iframe[id^="laf-workflow-"]');
  }
  if (!frame) throw new Error("画布 iframe 未渲染（ComfyUI 未就绪？）");
  await reply(frame, "ready");
  await reply(frame, "loaded");
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
}

/** 点「选择完毕」触发 handleDone（与用户手动点击等价）。 */
async function clickDone() {
  const btn = container.querySelector<HTMLButtonElement>("button.btn.primary");
  if (!btn) throw new Error("找不到「选择完毕」按钮");
  if (btn.disabled) throw new Error("「选择完毕」仍禁用（画布未就绪）");
  await act(async () => { btn.click(); });
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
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

async function render(autoConfirm = false) {
  await act(async () => {
    root.render(<WorkflowCard msg={message()} comfyUrl={COMFY}
      chatModel={{ baseUrl: "", apiKey: "", modelName: "" }} autoConfirm={autoConfirm}
      onDraft={() => {}} onDone={onDone} onReopen={() => {}} onRun={() => {}}
      onNotify={(t: string) => notes.push(t)} onOrchestrate={() => {}} />);
  });
  // 让 comfyStatus 的 promise 与模板请求先落地
  await act(async () => { await vi.advanceTimersByTimeAsync(10); });
}

/** 派发「应用计划」事件（App 层点「应用到画布」走的就是这条路，**带 ops**）。 */
async function fireApplyPlan() {
  // ⚠ 先等一拍：comfyReady 由 NodeCard 上报后，父卡要用一次渲染才拿到 state，
  // 事件监听里的闭包才看得到它。不等就会读到旧闭包 → 误判"连不上 ComfyUI"。
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
  await act(async () => {
    window.dispatchEvent(new CustomEvent("laf-finish-card", {
      detail: {
        cardId: "card-1",
        planMsgId: "plan-1",
        ops: [{ node_id: "18", input: "seed", action: "set_widget", value: 1 }],
      },
    }));
  });
  await act(async () => { await vi.advanceTimersByTimeAsync(100); });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  onDone.mockClear();
  H.calls = [];
  H.promptOk = true;
  notes.length = 0;
  // 一条「有触发词存档」的 LoRA 记录：只要图里出现过同名 LoRA，提案就非空
  H.loraItems = [{
    lora_name: "wlop_c1-st4000", triggers: ["wlop"], suggested_weight: 0.8,
    suggested_prompt: "masterpiece, best quality", missing: false,
  }];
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

describe("编排态 LoRA 数据直接套用", () => {
  it("★ 带 ops 时不该被 LoRA 确认框挂起：onDone 必须照常触发", async () => {
    await render();
    await readyCanvas();
    await fireApplyPlan();

    // 旧行为：停在 pendingLora 上，onDone 永不调用（65 秒后用户只看到兜底文案）
    expect(onDone).toHaveBeenCalled();
  });

  it("★ 走的是「直接合并写入」而不是「挂起等确认」", async () => {
    await render();
    await readyCanvas();
    await fireApplyPlan();

    // 不应出现确认框的提示语气，而应如实说已套用
    const text = notes.join("\n");
    expect(text).not.toContain("使用后将覆盖");
    expect(onDone).toHaveBeenCalled();
  });
  it("对照：没有 LoRA 存档时照常完成（证明确实是 LoRA 分支在起作用）", async () => {
    H.loraItems = [];            // 无存档 ⇒ buildWorkflowLoraProposal 返回 null
    await render();
    await readyCanvas();
    await clickDone();

    expect(onDone).toHaveBeenCalled();
  });

  it("手动「选择完毕」（无 ops）仍保留确认框语义，不直接写", async () => {
    // 用户没表达过写入意图时，覆盖权重应当先问一句 —— 这条与上面两条互补，
    // 锁住"只改编排态"这个边界，别把确认框一起删掉。
    await render();
    await readyCanvas();
    await clickDone();

    // 无 ops 时走 setPendingLora（确认框），onDone 不会立刻触发
    expect(notes.join("\n")).not.toContain("已套用 LoRA 数据");
  });
});
