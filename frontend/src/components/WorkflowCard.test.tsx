// @vitest-environment jsdom
// 节点卡内容守卫回归：帧内画的不是本节点时必须重新下发 load 自愈。
// 旧逻辑只数「画布里是否恰好 1 个节点」，被兄弟 iframe 污染的画布同样是 1 个节点
// → 误判成功、永远停在「节点 3 的框里是节点 2」。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../api/comfyui", () => ({
  comfyStatus: vi.fn(async () => ({ running: true })),
  uploadImage: vi.fn(async () => ({ name: "x.png" })),
}));

import { NodeCard } from "./WorkflowCard";

const COMFY = "http://127.0.0.1:8188";
const WF = { nodes: [{ id: 18, type: "KSampler" }, { id: 20, type: "EmptyLatentImage" }] };

let container: HTMLDivElement;
let root: Root;

function frame(): HTMLIFrameElement {
  const el = container.querySelector("iframe");
  if (!el) throw new Error("iframe 未渲染");
  return el as HTMLIFrameElement;
}

// 以 iframe 身份向父页面回一条 laf_lock 消息（走真实来源校验，不作弊）
function reply(type: string, payload?: unknown) {
  const win = frame().contentWindow;
  if (!win) throw new Error("iframe contentWindow 为空");
  act(() => {
    window.dispatchEvent(
      new MessageEvent("message", {
        source: win as unknown as MessageEventSource,
        origin: COMFY,
        data: { source: "laf_lock", type, payload },
      }),
    );
  });
}

function postedTypes(): string[] {
  const pm = (frame().contentWindow as unknown as { postMessage: { mock: { calls: any[][] } } })
    .postMessage;
  return pm.mock.calls.map((c) => (c[0] as { type: string }).type);
}

async function mountCard(nodeId: string) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root.render(<NodeCard cardId="card-1" nodeId={nodeId} index={2} workflow={WF} comfyUrl={COMFY} />);
  });
  // 等 comfyStatus 轮询（async）把 comfyReady 置真、iframe 渲染出来
  for (let i = 0; i < 5 && !container.querySelector("iframe"); i++) {
    await act(async () => { await Promise.resolve(); });
  }
  vi.spyOn(frame().contentWindow as Window, "postMessage");
  reply("ready");    // 触发首次 load
  reply("loaded");   // 触发首检排程
}

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("NodeCard 内容守卫", () => {
  it("帧内是本节点 → 校验通过，不再重发 load", async () => {
    await mountCard("20");
    expect(postedTypes()).toEqual(["load"]);
    await act(async () => { vi.advanceTimersByTime(2300); });   // 首检（loaded 后 2.2s）
    expect(postedTypes()).toEqual(["load", "request_graph"]);
    reply("graph", { workflow: { nodes: [{ id: 20, type: "EmptyLatentImage" }] } });
    expect(postedTypes()).toEqual(["load", "request_graph"]);   // 通过 → 不重发
  });

  it("帧内是别的节点（节点3显示了节点2）→ 重发 load 自愈", async () => {
    await mountCard("20");
    await act(async () => { vi.advanceTimersByTime(2300); });
    reply("graph", { workflow: { nodes: [{ id: 18, type: "KSampler" }] } });
    // 旧行为：count===1 判成功 → 只会停在 request_graph；修复后必须补一条 load
    expect(postedTypes()).toEqual(["load", "request_graph", "load"]);
  });

  it("尺寸回传不是本节点的 → 丢弃，不改本卡比例", async () => {
    await mountCard("20");
    reply("node_size", { id: 18, w: 400, h: 400 });
    expect((container.querySelector(".lock-canvas") as HTMLElement).style.aspectRatio).toBe("");
    reply("node_size", { id: 20, w: 400, h: 200 });
    // jsdom 会把 "2" 规范化成 "2 / 1"
    expect((container.querySelector(".lock-canvas") as HTMLElement).style.aspectRatio).toBe("2 / 1");
  });
});

describe("NodeCard 共享画布多视口", () => {
  it("一个 iframe 内竖向铺满独立节点框，保留每个节点的自适应比例", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root.render(<NodeCard cardId="card-1" nodeId="18" nodeIds={["18", "20"]} shared workflow={WF} comfyUrl={COMFY} />);
    });
    for (let i = 0; i < 5 && !container.querySelector("iframe"); i++) {
      await act(async () => { await Promise.resolve(); });
    }
    vi.spyOn(frame().contentWindow as Window, "postMessage");
    reply("ready");
    reply("loaded");
    reply("shared_layout", {
      mode: "stacked", width: 800, height: 750,
      frames: [{ id: "18", y: 0, w: 800, h: 400 }, { id: "20", y: 416, w: 800, h: 334 }],
    });
    expect(container.querySelectorAll("iframe")).toHaveLength(1);
    expect(container.querySelectorAll("[data-node-viewport]")).toHaveLength(2);
    expect(container.querySelector("[data-shared-mask]")).toBeNull();
    expect(frame().style.clipPath).toBe("");
    expect((container.querySelector(".lock-canvas") as HTMLElement).style.height).toBe("750px");
    expect((container.querySelector('[data-node-viewport="18"]') as HTMLElement).style.width).toBe("100%");
    expect((container.querySelector('[data-node-viewport="20"]') as HTMLElement).style.top).toBe("416px");
    expect((container.querySelector('[data-node-viewport="20"]') as HTMLElement).style.height).toBe("334px");
    expect(postedTypes()).toEqual(["load"]);
  });

  it("部分节点未找到时仍渲染已返回的框，并标出缺失节点（不再整份丢弃成空画布）", async () => {
    vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root.render(<NodeCard cardId="card-partial" nodeId="18" nodeIds={["18", "20", "22"]} shared workflow={WF} comfyUrl={COMFY} />);
    });
    for (let i = 0; i < 5 && !container.querySelector("iframe"); i++) {
      await act(async () => { await Promise.resolve(); });
    }
    vi.spyOn(frame().contentWindow as Window, "postMessage");
    reply("ready");
    reply("loaded");
    // 扩展只解析出 #18，#20/#22 缺失：旧守卫要求 frames.length===3 会整份丢弃 → 空画布。
    reply("shared_layout", {
      mode: "stacked", width: 800, height: 300,
      frames: [{ id: "18", y: 0, w: 800, h: 300 }],
      missingIds: ["20", "22"],
    });
    expect(container.querySelectorAll("[data-node-viewport]")).toHaveLength(1);
    expect((container.querySelector(".lock-canvas") as HTMLElement).style.height).toBe("300px");
    expect(container.textContent).toContain("未载入");
    expect(container.textContent).toContain("#20");
  });
});

// 临时取证：真实 WebView2 里画布 boot 卡住时，失败态要显示最后阶段/心跳数，
// 而不是笼统的「加载超时」——据此区分「应用没跑 / 卡在某阶段 / chunk 预载失败」。
describe("NodeCard 启动取证诊断", () => {
  async function mountSilent(nodeId: string) {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root.render(<NodeCard cardId="card-1" nodeId={nodeId} index={2} workflow={WF} comfyUrl={COMFY} />);
    });
    for (let i = 0; i < 5 && !container.querySelector("iframe"); i++) {
      await act(async () => { await Promise.resolve(); });
    }
    vi.spyOn(frame().contentWindow as Window, "postMessage");
  }

  async function exhaustLoadTimeout() {
    // 4 × 240s：完全无进度才重挂，第 4 次用尽 → failed
    for (let i = 0; i < 4; i++) {
      await act(async () => { vi.advanceTimersByTime(241000); });
    }
  }

  it("冷启动持续报进度 → 不按 30 秒旧 deadline 重挂，最终能载入", async () => {
    await mountSilent("20");
    const original = frame();
    for (let i = 0; i < 10; i++) {
      await act(async () => { vi.advanceTimersByTime(20000); });
      reply("boot", { stage: "module:loaded" });
      expect(frame()).toBe(original);
    }
    await act(async () => { vi.advanceTimersByTime(1000); });
    reply("ready");
    expect(postedTypes()).toContain("load");
    reply("loaded");
    expect(container.textContent).not.toContain("加载超时");
  });

  it("错过 onLoad 和首次 ready → 周期 ping 仍能取回 ready，且只发一次 load", async () => {
    await mountSilent("20");
    await act(async () => { vi.advanceTimersByTime(1500); });
    expect(postedTypes()).toContain("ping_ready");
    reply("ready");
    await act(async () => { vi.advanceTimersByTime(2500); });
    expect(postedTypes().filter((t) => t === "load")).toHaveLength(1);
    reply("loaded");
    const count = postedTypes().filter((t) => t === "ping_ready").length;
    await act(async () => { vi.advanceTimersByTime(5000); });
    expect(postedTypes().filter((t) => t === "ping_ready")).toHaveLength(count);
  });

  it("无进度满 240 秒才重挂，不在 30 秒时打断冷启动", async () => {
    await mountSilent("20");
    const original = frame();
    await act(async () => { vi.advanceTimersByTime(230000); });
    expect(frame()).toBe(original);
    await act(async () => { vi.advanceTimersByTime(11000); });
    expect(frame()).not.toBe(original);
  });

  it("失败态显示最后 boot 阶段与心跳数（定位卡点）", async () => {
    await mountSilent("20");
    reply("boot", { stage: "setup:start", t: Date.now(), mode: "lock" });
    reply("boot", { stage: "storage:clearing", t: Date.now(), mode: "lock" });
    await exhaustLoadTimeout();
    const txt = container.textContent || "";
    expect(txt).toContain("加载超时");
    expect(txt).toContain("storage:clearing");
    expect(txt).toContain("心跳×2");
  });

  it("失败态诊断独占一行，长错误文本可换行且不挤压重试按钮", async () => {
    await mountSilent("20");
    reply("boot", { stage: "error", message: "chunk failed" });
    await exhaustLoadTimeout();
    const header = container.querySelector("div[style*='flex-wrap']") as HTMLElement;
    expect(header).not.toBeNull();
    const diagnostic = [...container.querySelectorAll("span")].find((el) => el.textContent?.includes("诊断·")) as HTMLElement;
    expect(diagnostic.style.flexBasis).toBe("100%");
    expect(diagnostic.style.overflowWrap).toBe("anywhere");
    const retry = [...container.querySelectorAll("button")].find((el) => el.textContent?.includes("重新载入")) as HTMLElement;
    expect(retry.style.marginLeft).toBe("auto");
  });

  it("无任何 boot 心跳 → 诊断显示『无心跳』（应用根本没启动）", async () => {
    await mountSilent("20");
    await exhaustLoadTimeout();
    expect(container.textContent || "").toContain("无心跳");
  });

  it("boot 错误心跳被计数，且错误原文内联可见（截图取证不靠 hover）", async () => {
    await mountSilent("20");
    reply("boot", { stage: "error", src: "vite:preloadError", message: "chunk failed" });
    await exhaustLoadTimeout();
    const txt = container.textContent || "";
    expect(txt).toContain("错误×1");
    // 决定性证据（失败 chunk 原文）必须出现在正文里，不能只藏在 title 提示里——
    // WebView2 的 hover tooltip 截图截不到。
    expect(txt).toContain("chunk failed");
  });
});
