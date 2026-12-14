// @vitest-environment jsdom
// 技能扩展契约 UI（2026-11-17 第③刀）：契约区默认折叠、展开可编辑触发/工具绑定、
// 重新绑定走 /skills/rebind 并回填、保存整体写回契约字段、trust 徽章展示。
// 2026-11-18 补 rebind 失败路径（审计 P3「前端 rebind 失败路径无测试」）：业务 ok:false、
// 网络异常、挂起期间按钮门禁、bindErrors 部分失败；失败路径不得整表覆盖未保存编辑。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

const CONTRACT_SKILL = {
  id: "sk1", name: "批量生图助手", enabled: true,
  prompt_fragment: "正文", whenToUse: "用户要批量生图时",
  tools: ["workflow.submit_batch", "mcp.srv1.echo_text"],
  depends_servers: ["ns/srv"], source: "smithery:ns/sk", trust: "external_unreviewed",
};

async function flush() {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
}

// /skills/rebind 的回执形状（后端 routers/skills.py：HTTP 200 + 业务 ok:false 表示失败）
type FetchReply = { ok: boolean; json: () => Promise<unknown> };

async function mount(skills: object[] = [CONTRACT_SKILL], knowledge: object[] = [], rebindReply?: () => Promise<FetchReply>) {
  vi.resetModules();
  vi.stubEnv("VITE_API_BASE", "/api");
  const fetchSpy = vi.fn(async (input: unknown, init?: { body?: string; method?: string }) => {
    const url = String(input);
    if (url.includes("/agents/knowledge/config")) {
      if (init?.body) return { ok: true, json: async () => JSON.parse(init.body!) };
      return { ok: true, json: async () => ({ mode: "smart", always_docs: [] }) };
    }
    if (url.includes("/agents/knowledge/")) {
      return { ok: true, json: async () => ({ name: "x", file: "x.md", size: 1, mtime: 0, truncated: false, content: "正文" }) };
    }
    if (url.endsWith("/agents/knowledge")) return { ok: true, json: async () => knowledge };
    if (url.includes("/skills/rebind")) {
      if (rebindReply) return await rebindReply();
      return {
        ok: true,
        json: async () => ({
          ok: true,
          skills: [{ ...CONTRACT_SKILL, tools: [...CONTRACT_SKILL.tools, "mcp.srv1.new_tool"] }],
          boundTools: ["mcp.srv1.new_tool"], bindErrors: [], error: "",
        }),
      };
    }
    if (url.includes("/skills")) {
      if (init?.body) return { ok: true, json: async () => JSON.parse(init.body!) };
      return { ok: true, json: async () => skills };
    }
    return { ok: true, json: async () => [] };
  });
  vi.stubGlobal("fetch", fetchSpy);
  const { SkillsPanel } = await import("./SkillsPanel");
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => { root?.render(<SkillsPanel />); });
  await flush();
  return fetchSpy;
}

function text() { return container?.textContent ?? ""; }

function button(label: string) {
  return Array.from(container?.querySelectorAll("button") ?? [])
    .find((b) => (b.textContent ?? "").includes(label)) as HTMLButtonElement | undefined;
}

// 受控 input 的 React onChange 触发（原生 setter + input 事件，绕过 React 值拦截）
function setInputValue(el: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
  setter.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("SkillsPanel 契约 UI", () => {
  it("契约区默认折叠，trust 徽章与来源可见", async () => {
    await mount();
    expect(text()).toContain("外部 · 未审核");
    expect(text()).toContain("技能契约");
    expect(text()).toContain("2 个工具");
    expect(text()).not.toContain("触发场景（whenToUse）");
  });

  it("展开后可编辑触发场景与工具绑定", async () => {
    await mount();
    await act(async () => { button("技能契约")?.click(); });
    await flush();
    expect(text()).toContain("触发场景（whenToUse）");
    expect(text()).toContain("工具绑定");
    expect(text()).toContain("ns/srv");
    const areas = Array.from(container?.querySelectorAll("textarea") ?? []);
    const toolsArea = areas.find((t) => (t.value ?? "").includes("workflow.submit_batch"));
    expect(toolsArea?.value).toContain("mcp.srv1.echo_text");
  });

  it("重新绑定调 rebind 并回填工具与提示", async () => {
    const spy = await mount();
    await act(async () => { button("技能契约")?.click(); });
    await flush();
    await act(async () => { button("重新绑定 MCP 工具")?.click(); });
    await flush();
    const call = spy.mock.calls.find(([u]) => String(u).includes("/skills/rebind"));
    expect(call).toBeTruthy();
    expect(JSON.parse((call![1] as { body: string }).body)).toEqual({ skill_id: "sk1" });
    expect(text()).toContain("重新绑定完成");
    const areas = Array.from(container?.querySelectorAll("textarea") ?? []);
    expect(areas.some((t) => (t.value ?? "").includes("mcp.srv1.new_tool"))).toBe(true);
  });

  it("保存整体写回契约字段", async () => {
    const spy = await mount();
    await act(async () => { button("保存")?.click(); });
    await flush();
    const call = spy.mock.calls.find(([u, i]) =>
      String(u).endsWith("/skills") && (i as { body?: string })?.body);
    expect(call).toBeTruthy();
    const body = JSON.parse((call![1] as { body: string }).body);
    expect(body[0].whenToUse).toBe("用户要批量生图时");
    expect(body[0].tools).toEqual(CONTRACT_SKILL.tools);
    expect(body[0].depends_servers).toEqual(["ns/srv"]);
    expect(body[0].trust).toBe("external_unreviewed");
  });

  it("纯提示词技能显示本地徽章", async () => {
    await mount([{ id: "p1", name: "质量词", enabled: true, prompt_fragment: "x" }]);
    expect(text()).toContain("本地 · 用户管理");
    expect(text()).not.toContain("外部 · 未审核");
  });

  it("本地技能组与扩展技能组同屏（管理面收敛至技能扩展）", async () => {
    await mount([CONTRACT_SKILL], [{
      name: "固化02-小说转合集卡规范", file: "固化02-小说转合集卡规范.md",
      size: 43008, mtime: 1761000000000, truncated: false,
      skill: "curing-02-novel-to-collection", whenToUse: "用户给一部小说时", tools: ["novel.survey"],
    }]);
    expect(text()).toContain("本地技能");
    expect(text()).toContain("技能 · curing-02-novel-to-collection");
    expect(text()).toContain("扩展技能");
    expect(text()).not.toContain("固化知识库");
  });
});

describe("重新绑定失败路径（2026-11-18 审计 P3）", () => {
  it("ok:false 业务失败 → 失败提示原文；未保存编辑不被整表覆盖", async () => {
    await mount([CONTRACT_SKILL], [], async () => ({
      ok: true,
      json: async () => ({ ok: false, skills: [], boundTools: [], bindErrors: [], error: "该技能没有声明 MCP 依赖" }),
    }));
    await act(async () => { button("技能契约")?.click(); });
    await flush();
    const when = Array.from(container?.querySelectorAll("input") ?? [])
      .find((i) => (i as HTMLInputElement).value === "用户要批量生图时") as HTMLInputElement | undefined;
    expect(when).toBeTruthy();
    await act(async () => { setInputValue(when!, "改过的触发场景"); });
    await act(async () => { button("重新绑定 MCP 工具")?.click(); });
    await flush();
    expect(text()).toContain("「批量生图助手」重新绑定失败：该技能没有声明 MCP 依赖");
    expect(text()).not.toContain("重新绑定完成");
    // 失败路径不 setSkills：失败回执即使带整表 skills 也不回填，未保存的 whenToUse 编辑原样保留
    const after = Array.from(container?.querySelectorAll("input") ?? [])
      .find((i) => (i as HTMLInputElement).value === "改过的触发场景");
    expect(after).toBeTruthy();
  });

  it("网络异常 → catch 提示失败原文，按钮恢复可用", async () => {
    await mount([CONTRACT_SKILL], [], async () => { throw new TypeError("Failed to fetch"); });
    await act(async () => { button("技能契约")?.click(); });
    await flush();
    await act(async () => { button("重新绑定 MCP 工具")?.click(); });
    await flush();
    expect(text()).toContain("重新绑定失败：Failed to fetch");
    expect((button("重新绑定 MCP 工具") as HTMLButtonElement | undefined)?.disabled).toBe(false);
  });

  it("挂起期间按钮禁用显示绑定中，失败回执后恢复可重试", async () => {
    let resolveRebind!: (r: FetchReply) => void;
    await mount([CONTRACT_SKILL], [], () => new Promise<FetchReply>((res) => { resolveRebind = res; }));
    await act(async () => { button("技能契约")?.click(); });
    await flush();
    await act(async () => { button("重新绑定 MCP 工具")?.click(); });
    await flush();
    const pending = button("绑定中…") as HTMLButtonElement | undefined;
    expect(pending).toBeTruthy();
    expect(pending?.disabled).toBe(true);
    await act(async () => {
      resolveRebind({ ok: true, json: async () => ({ ok: false, skills: [], boundTools: [], bindErrors: [], error: "探测超时" }) });
    });
    await flush();
    expect(text()).toContain("重新绑定失败：探测超时");
    expect((button("重新绑定 MCP 工具") as HTMLButtonElement | undefined)?.disabled).toBe(false);
  });

  it("bindErrors 部分失败 → 成功提示同时带绑定数与失败明细", async () => {
    await mount([CONTRACT_SKILL], [], async () => ({
      ok: true,
      json: async () => ({
        ok: true,
        skills: [{ ...CONTRACT_SKILL, tools: [...CONTRACT_SKILL.tools, "mcp.srv1.half_tool"] }],
        boundTools: ["mcp.srv1.half_tool"], bindErrors: ["ns/srv 探测超时"], error: "",
      }),
    }));
    await act(async () => { button("技能契约")?.click(); });
    await flush();
    await act(async () => { button("重新绑定 MCP 工具")?.click(); });
    await flush();
    expect(text()).toContain("「批量生图助手」重新绑定：1 个工具已绑定");
    expect(text()).toContain("部分依赖探测失败：ns/srv 探测超时");
  });
});