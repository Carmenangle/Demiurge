// @vitest-environment jsdom
// 本地技能管理面（2026-11-17 收敛刀）：自 AgentPanel 迁至技能扩展，只读卡＋注入模式＋常驻＋查看弹窗。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

const SKILL_DOC = {
  name: "固化02-小说转合集卡规范", file: "固化02-小说转合集卡规范.md",
  size: 43008, mtime: 1761000000000, truncated: false,
  skill: "curing-02-novel-to-collection",
  whenToUse: "用户给一部小说要求做成合集角色卡时",
  tools: ["novel.survey", "worldbook.upsert_repo"],
};
const PLAIN_DOC = {
  name: "普通规范", file: "普通规范.md", size: 100, mtime: 1760000000000, truncated: false,
};

async function flush() {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
}

async function mount(docs: object[] = [SKILL_DOC, PLAIN_DOC]) {
  vi.resetModules();
  vi.stubEnv("VITE_API_BASE", "/api");
  const fetchSpy = vi.fn(async (input: unknown, init?: { body?: string; method?: string }) => {
    const url = String(input);
    if (url.includes("/agents/knowledge/config")) {
      if (init?.body) return { ok: true, json: async () => JSON.parse(init.body!) };
      return { ok: true, json: async () => ({ mode: "smart", always_docs: [] }) };
    }
    if (url.includes("/agents/knowledge/")) {
      return { ok: true, json: async () => ({ ...SKILL_DOC, content: "# 规范标题\n小说正文锚点" }) };
    }
    if (url.endsWith("/agents/knowledge")) return { ok: true, json: async () => docs };
    return { ok: true, json: async () => [] };
  });
  vi.stubGlobal("fetch", fetchSpy);
  const { LocalSkillsSection } = await import("./LocalSkillsSection");
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => { root?.render(<LocalSkillsSection />); });
  await flush();
  return fetchSpy;
}

function text() { return container?.textContent ?? ""; }

function button(label: string) {
  return Array.from(container?.querySelectorAll("button") ?? [])
    .find((b) => (b.textContent ?? "").includes(label)) as HTMLButtonElement | undefined;
}

function pinCheckbox() {
  const label = Array.from(container?.querySelectorAll("label") ?? [])
    .find((l) => (l.textContent ?? "").includes("常驻"));
  return label?.querySelector("input[type=checkbox]") as HTMLInputElement | undefined;
}

function configPuts(spy: ReturnType<typeof vi.fn>) {
  return spy.mock.calls
    .filter(([u, i]) => String(u).includes("/agents/knowledge/config") && (i as { method?: string })?.method === "PUT")
    .map(([, i]) => JSON.parse((i as { body: string }).body));
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("LocalSkillsSection 本地技能管理面", () => {
  it("技能卡以 skills 身份展示：slug/触发/工具/信任徽章，无固化知识库品牌", async () => {
    await mount();
    expect(text()).toContain("本地技能");
    expect(text()).toContain("技能 · curing-02-novel-to-collection");
    expect(text()).toContain("触发：用户给一部小说要求做成合集角色卡时");
    expect(text()).toContain("工具：novel.survey、worldbook.upsert_repo");
    expect(text()).toContain("本地 · 用户管理");
    expect(text()).toContain("普通知识");
    expect(text()).not.toContain("固化知识库");
  });

  it("模式切换写 PUT config（smart/always）", async () => {
    const spy = await mount();
    await act(async () => { button("always")?.click(); });
    await flush();
    await act(async () => { button("smart")?.click(); });
    await flush();
    const puts = configPuts(spy);
    expect(puts.length).toBe(2);
    expect(puts[0].mode).toBe("always");
    expect(puts[1].mode).toBe("smart");
  });

  it("常驻勾选增删 always_docs", async () => {
    const spy = await mount();
    await act(async () => { pinCheckbox()?.click(); });
    await flush();
    await act(async () => { pinCheckbox()?.click(); });
    await flush();
    const puts = configPuts(spy);
    expect(puts.length).toBe(2);
    expect(puts[0].always_docs).toEqual(["固化02-小说转合集卡规范"]);
    expect(puts[1].always_docs).toEqual([]);
  });

  it("查看打开 markdown 弹窗并可关闭", async () => {
    await mount();
    await act(async () => { button("查看")?.click(); });
    await flush();
    expect(text()).toContain("小说正文锚点");
    const close = container?.querySelector("button[title=关闭]") as HTMLButtonElement | undefined;
    expect(close).toBeTruthy();
    await act(async () => { close?.click(); });
    await flush();
    expect(text()).not.toContain("小说正文锚点");
  });

  it("普通知识文档无常驻勾选（常驻只给 smart 下的技能文档）", async () => {
    await mount();
    const pins = Array.from(container?.querySelectorAll("label") ?? [])
      .filter((l) => (l.textContent ?? "").includes("常驻"));
    expect(pins.length).toBe(1);
  });
});