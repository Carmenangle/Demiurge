// @vitest-environment jsdom
// 市场搜不到时的联网仓库推荐兜底（2026-11-17 落刀）。
// 真实失败路径：AI 搭工作流「去安装」跳到市场，节点名在市场清单里零命中，
// 此前用户只能自己去找 GitHub 地址。这里钉住：零命中 → 联网搜按钮 → 候选卡
// （标题/摘要/地址）→ 复制地址 / 一键安装（必须经确认弹窗，走既有 install-tracked）。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MarketTab } from "./MarketTab";
import { listMarket, searchNodeRepos, startTrackedInstall } from "../../api/nodeManager";

vi.mock("../../api/nodeManager", () => ({
  listMarket: vi.fn(async () => ({ items: [] })),
  searchNodeRepos: vi.fn(async () => ({ query: "", candidates: [], provider: "" })),
  startTrackedInstall: vi.fn(async () => ({ already_running: false })),
  updateProgress: vi.fn(async () => ({
    running: false, finished: false, note: "", phase: "", percent: 0,
    received_bytes: 0, speed_bps: 0, objects_done: 0, objects_total: 0,
    deps: [], deps_total_bytes: 0, old: "", new: "", changed: false,
    error: "", message: "", pending_sensitive: [], task_kind: "", subject: "", target_path: "",
  })),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// Node 25 的内置 localStorage 桩遮蔽 jsdom（settings.test 同源坑）
class MemoryStorage implements Storage {
  private m = new Map<string, string>();
  get length() { return this.m.size; }
  clear() { this.m.clear(); }
  getItem(k: string) { return this.m.get(k) ?? null; }
  key(i: number) { return [...this.m.keys()][i] ?? null; }
  removeItem(k: string) { this.m.delete(k); }
  setItem(k: string, v: string) { this.m.set(k, String(v)); }
}

const CAND = {
  title: "ComfyUI-ImageUpscaleWithModel",
  url: "https://github.com/acme/ComfyUI-ImageUpscaleWithModel",
  snippet: "model-based upscale node",
};

let container: HTMLDivElement | null = null;
let root: Root | null = null;
let writeText: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.stubGlobal("localStorage", new MemoryStorage());
  localStorage.setItem("demiurge_settings", JSON.stringify({
    comfyuiPath: "D:/ComfyUI", comfyuiPython: "",
    proxyUrl: "http://127.0.0.1:7897", proxyEnabled: true,
  }));
  window.matchMedia = ((q: string) => ({
    matches: false, media: q, onchange: null,
    addEventListener() {}, removeEventListener() {},
    addListener() {}, removeListener() {}, dispatchEvent: () => false,
  })) as never;
  // settings store 水合会问后端；测试里一律离线（沿用 localStorage 种子）
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 502, json: async () => ({}), text: async () => "" })));
  writeText = vi.fn(async () => {});
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  vi.mocked(listMarket).mockResolvedValue({ items: [] });
  vi.mocked(searchNodeRepos).mockResolvedValue({ query: "ComfyUI ImageUpscaleWithModel github", candidates: [CAND], provider: "bing-cn" });
  vi.mocked(startTrackedInstall).mockResolvedValue({ already_running: false });
});

afterEach(() => {
  act(() => { root?.unmount(); });
  root = null;
  container?.remove();
  container = null;
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function mount(initialSearch = "ImageUpscaleWithModel") {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(<MarketTab url="http://127.0.0.1:8188" initialSearch={initialSearch} />);
    await Promise.resolve();
  });
}

function text() { return container?.textContent ?? ""; }

function buttonByLabel(label: string, scope: ParentNode | null = container) {
  return Array.from(scope?.querySelectorAll("button") ?? [])
    .find((b) => (b.textContent ?? "").trim() === label) as HTMLButtonElement | undefined;
}

async function click(el: HTMLElement | undefined) {
  expect(el).toBeTruthy();
  await act(async () => { el!.click(); await Promise.resolve(); });
}

const repoSearchBtn = () => buttonByLabel("联网搜 GitHub 仓库");

describe("MarketTab · 市场零命中时的联网仓库兜底", () => {
  it("市场有匹配结果时不显示联网兜底", async () => {
    vi.mocked(listMarket).mockResolvedValue({ items: [{
      id: "acme", title: "ImageUpscaleWithModel Pack", author: "acme",
      repository: "https://github.com/acme/x", description: "", install_type: "git",
      state: "not-installed", updatable: false, version: "", stars: 1, last_update: "", trust: true,
    }] });
    await mount();
    expect(repoSearchBtn()).toBeUndefined();
  });

  it("零命中 → 点联网搜 → 用搜索词+生效代理请求，候选卡渲染标题/摘要/地址", async () => {
    await mount();
    expect(text()).toContain("市场里没有匹配");
    await click(repoSearchBtn());
    expect(searchNodeRepos).toHaveBeenCalledWith("ImageUpscaleWithModel", "http://127.0.0.1:7897");
    const link = container!.querySelector("a.market-title") as HTMLAnchorElement;
    expect(link.textContent).toBe(CAND.title);
    expect(link.href).toBe(CAND.url);
    expect(container!.querySelector("code.repo-url")?.textContent).toBe(CAND.url);
    expect(text()).toContain(CAND.snippet);
  });

  it("复制地址按钮把仓库地址写进剪贴板", async () => {
    await mount();
    await click(repoSearchBtn());
    const copy = Array.from(container!.querySelectorAll("button"))
      .find((b) => b.getAttribute("aria-label") === "复制地址");
    await click(copy);
    expect(writeText).toHaveBeenCalledWith(CAND.url);
  });

  it("安装必须先经确认弹窗；确认后走既有 install-tracked（不直接装）", async () => {
    await mount();
    await click(repoSearchBtn());
    await click(buttonByLabel("安装"));
    expect(startTrackedInstall).not.toHaveBeenCalled();
    const modal = container!.querySelector(".modal");
    expect(modal?.textContent).toContain(CAND.url);
    await click(buttonByLabel("安装", modal));
    expect(startTrackedInstall).toHaveBeenCalledWith(
      "D:/ComfyUI", CAND.url,
      expect.objectContaining({ pythonExe: "", proxy: "http://127.0.0.1:7897" }),
    );
  });

  it("确认弹窗点取消则不安装", async () => {
    await mount();
    await click(repoSearchBtn());
    await click(buttonByLabel("安装"));
    await click(buttonByLabel("取消", container!.querySelector(".modal")));
    expect(startTrackedInstall).not.toHaveBeenCalled();
    expect(container!.querySelector(".modal")).toBeNull();
  });

  it("联网也搜不到 → 提示手动找地址粘贴安装", async () => {
    vi.mocked(searchNodeRepos).mockResolvedValue({ query: "q", candidates: [], provider: "" });
    await mount();
    await click(repoSearchBtn());
    expect(text()).toContain("联网也没找到候选仓库");
  });

  it("联网搜索失败 → 显示错误，不残留旧候选", async () => {
    vi.mocked(searchNodeRepos).mockRejectedValue(new Error("网络超时"));
    await mount();
    await click(repoSearchBtn());
    expect(text()).toContain("联网搜索失败：网络超时");
    expect(container!.querySelector("code.repo-url")).toBeNull();
  });

  it("改搜索词后旧候选清空（避免张冠李戴）", async () => {
    await mount();
    await click(repoSearchBtn());
    expect(container!.querySelector("code.repo-url")).toBeTruthy();
    const input = container!.querySelector(".page-toolbar input") as HTMLInputElement;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      setter.call(input, "另一个节点");
      input.dispatchEvent(new Event("input", { bubbles: true }));
      await Promise.resolve();
    });
    expect(container!.querySelector("code.repo-url")).toBeNull();
    expect(repoSearchBtn()).toBeTruthy();
  });
});