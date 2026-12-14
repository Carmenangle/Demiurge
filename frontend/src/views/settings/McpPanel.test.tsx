// @vitest-environment jsdom
// MCP 面板展示收敛（2026-11-17 第④刀）：trust 徽章、http 类型补齐（Smithery 托管
// 服务器此前 type=http 在只有 stdio/sse 的下拉里显示为空）。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

const SERVERS = [
  { id: "m1", name: "本地文件系统", type: "stdio", command: "npx", args: [], url: "",
    enabled: true, source: "local", trust: "user_managed" },
  { id: "m2", name: "Smithery 远程", type: "http", command: "", args: [],
    url: "https://server.smithery.ai/x/mcp", enabled: false,
    source: "smithery:x", trust: "external_unreviewed" },
];

async function flush() {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
}

async function mount() {
  vi.resetModules();
  vi.stubEnv("VITE_API_BASE", "/api");
  const fetchSpy = vi.fn(async (input: unknown, init?: { body?: string }) => {
    const url = String(input);
    if (url.includes("/mcp")) {
      if (init?.body) return { ok: true, json: async () => JSON.parse(init.body!) };
      return { ok: true, json: async () => SERVERS };
    }
    return { ok: true, json: async () => [] };
  });
  vi.stubGlobal("fetch", fetchSpy);
  const { McpPanel } = await import("./McpPanel");
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => { root?.render(<McpPanel />); });
  await flush();
  return fetchSpy;
}

function text() { return container?.textContent ?? ""; }

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("McpPanel 展示收敛", () => {
  it("本地与外部服务器各显对应 trust 徽章", async () => {
    await mount();
    expect(text()).toContain("本地 · 用户管理");
    expect(text()).toContain("外部 · 未审核");
  });

  it("http 类型服务器：下拉选中 http 且 URL 可编辑", async () => {
    await mount();
    const selects = Array.from(container?.querySelectorAll("select") ?? []);
    expect(selects.length).toBe(2);
    expect(selects[1].value).toBe("http");
    expect(selects[1].querySelector("option[value='http']")).toBeTruthy();
    const urlInput = Array.from(container?.querySelectorAll("input") ?? [])
      .find((i) => i.value === "https://server.smithery.ai/x/mcp");
    expect(urlInput).toBeTruthy();
  });
});