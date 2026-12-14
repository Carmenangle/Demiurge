// @vitest-environment jsdom
// v0.3 插件管理面板（M0 架子）：四态展示、启停、重扫。
// 钉住的是**只读事实 + 两个动作**——面板不得出现任何插件配置表单或代码执行入口。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import type { PluginSummary } from "../../types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

const ENABLED: PluginSummary = {
  id: "demo-provider",
  label: "示例网关接入插件",
  version: "0.1.0",
  api_version: 1,
  source: "builtin",
  description: "内置示例",
  permissions: ["needs_model:chat", "provider:demo-provider"],
  contributions: [{ kind: "provider_endpoint" }, { kind: "ui_decl" }],
  state: "enabled",
  reason: "",
};

const BROKEN: PluginSummary = {
  ...ENABLED,
  id: "sneaky",
  label: "缺权限插件",
  source: "user",
  permissions: [],
  contributions: [{ kind: "turn_stage" }],
  state: "failed",
  reason: "贡献了 turn_stage 却没声明权限 turn_stage:writeback",
};

function disabledCopy(plugin: PluginSummary): PluginSummary {
  return { ...plugin, state: "disabled", reason: "在禁用清单中" };
}

async function flush() {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
}

async function mount(
  rows: PluginSummary[] = [ENABLED, BROKEN],
  configuredModels: string[] = [],
  options: {
    onAddProvider?: (provider: { id: string; base_url: string; plugin_id: string; plugin_label: string; default_model: string; auth: string }) => void;
    onAdoptProviderModels?: (provider: { id: string; base_url: string; plugin_id: string; plugin_label: string; default_model: string; auth: string }, models: string[]) => void;
    existingChatModels?: { baseUrl?: string; apiKey?: string }[];
    expandDemo?: boolean;
  } = {},
) {
  vi.resetModules();
  vi.stubEnv("VITE_API_BASE", "/api");
  const calls: { url: string; method: string }[] = [];
  const fetchSpy = vi.fn(async (input: unknown, init?: { method?: string }) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method });
    // `/plugins/providers` 与 `/plugins/requirements` 都必须**先**判：它们是 GET，
    // 路径以 /plugins/ 开头，放到列表分支后面会被吃掉（真机同样的坑：路由顺序）。
    // M4 三类声明（按插件返回；mock 里给 ENABLED 一条可执行、一条仅声明）。
    if (url.includes("/plugins/renderers")) {
      return {
        ok: true,
        json: async () => rows.filter((r) => r.id === ENABLED.id).map((r) => ({
          plugin_id: r.id, plugin_label: r.label, source: r.source,
          media: "image", format: "demo-placeholder", factory_ref: "x:y", executable: true,
        })),
      };
    }
    if (url.includes("/plugins/turn-stages")) {
      return {
        ok: true,
        json: async () => rows.filter((r) => r.id === ENABLED.id).map((r) => ({
          plugin_id: r.id, plugin_label: r.label, source: r.source,
          phase: "assemble", stage_ref: "x:y", order: 100, executable: false,
        })),
      };
    }
    if (url.includes("/plugins/agent-routes")) {
      return { ok: true, json: async () => [] };
    }
    // 探测端点要在 `/plugins/providers` 通配**之前**判：它们也以 /plugins/providers 开头。
    if (url.includes("/health")) {
      return { ok: true, json: async () => ({ ok: true, reason: "", latency_ms: 12 }) };
    }
    if (url.includes("/models")) {
      return {
        ok: true,
        json: async () => ({ ok: true, reason: "", models: ["buddy:deepseek-v4.1-flash", "hy4flash-free"] }),
      };
    }
    if (url.includes("/plugins/providers")) {
      return {
        ok: true,
        json: async () => rows
          .filter((row) => row.state === "enabled")
          .map((row) => ({
            plugin_id: row.id,
            plugin_label: row.label,
            id: row.id,
            base_url: "http://127.0.0.1:18326/v1",
            default_model: "buddy:deepseek-v4.1-flash",
            auth: "user_state",
          })),
      };
    }
    if (url.includes("/plugins/requirements")) {
      const plugins = rows
        .filter((row) => row.state === "enabled")
        .map((row) => {
          const tiers = row.permissions
            .map((perm) => perm.split(":"))
            .filter(([prefix]) => prefix === "needs_model")
            .map(([, tier]) => tier);
          return tiers.length === 0 ? null : {
            id: row.id,
            label: row.label,
            needs_model: tiers,
            missing_model: tiers.filter((tier) => !configuredModels.includes(tier)),
            satisfied: tiers.every((tier) => configuredModels.includes(tier)),
          };
        })
        .filter(Boolean);
      const missing = [...new Set(plugins.flatMap((p) => p!.missing_model))];
      return {
        ok: true,
        json: async () => ({
          configured_models: configuredModels,
          tiers: ["chat", "image", "video", "audio", "embed"],
          plugins,
          missing,
          ok: missing.length === 0,
        }),
      };
    }
    if (url.endsWith("/plugins/") && method === "GET") {
      return { ok: true, json: async () => rows };
    }
    if (url.includes("/plugins/demo-provider/disable")) {
      return { ok: true, json: async () => disabledCopy(ENABLED) };
    }
    if (url.includes("/plugins/reload")) {
      return {
        ok: true,
        json: async () => ({
          api_version: 1,
          counts: { enabled: 1, disabled: 1, failed: 0, incompatible: 0 },
          plugins: [ENABLED, disabledCopy(BROKEN)],
        }),
      };
    }
    return { ok: true, json: async () => ({}) };
  });
  vi.stubGlobal("fetch", fetchSpy);
  const { PluginsPanel } = await import("./PluginsPanel");
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(
      <PluginsPanel
        configuredModels={configuredModels}
        existingChatModels={options.existingChatModels}
        onAddProvider={options.onAddProvider}
        onAdoptProviderModels={options.onAdoptProviderModels}
      />,
    );
  });
  await flush();
  const demo = container.querySelector<HTMLInputElement>('input[type="checkbox"]');
  if (demo && options.expandDemo !== false) {
    await act(async () => { demo.click(); });
  }
  return { calls, fetchSpy };
}

function text() { return container?.textContent ?? ""; }

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("PluginsPanel（v0.3 M0）", () => {
  it("内置示例默认收起，需要时可以展开", async () => {
    await mount([ENABLED], [], { expandDemo: false });
    expect(text()).not.toContain(ENABLED.label);
    const toggle = container!.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    await act(async () => { toggle.click(); });
    expect(text()).toContain(ENABLED.label);
  });

  it("列出插件并显示四态、贡献点与权限", async () => {
    await mount();
    expect(text()).toContain("示例网关接入插件");
    expect(text()).toContain("已启用");
    expect(text()).toContain("加载失败");
    expect(text()).toContain("provider_endpoint、ui_decl");
    expect(text()).toContain("needs_model:chat、provider:demo-provider");
    expect(text()).toContain("贡献了 turn_stage 却没声明权限");
  });

  it("禁用按钮走 POST /plugins/<id>/disable 并把卡片切成已禁用", async () => {
    const { calls } = await mount();
    const disable = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "禁用");
    await act(async () => { disable?.click(); });
    await flush();

    expect(calls.some((c) => c.method === "POST" && c.url.includes("/plugins/demo-provider/disable"))).toBe(true);
    expect(text()).toContain("已禁用");
    expect(text()).toContain("贡献点已摘除");
  });

  it("失败插件的启停按钮禁用（只显示原因，不提供操作）", async () => {
    await mount();
    const buttons = Array.from(container?.querySelectorAll("button") ?? []);
    const failedCard = buttons.find((b) => b.textContent === "启用" && b.disabled);
    expect(failedCard).toBeTruthy();
  });

  it("重扫按钮回填报告里的四态计数", async () => {
    const { calls } = await mount();
    const reload = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => (b.textContent ?? "").includes("重扫插件目录"));
    await act(async () => { reload?.click(); });
    await flush();

    expect(calls.some((c) => c.url.includes("/plugins/reload"))).toBe(true);
    expect(text()).toContain("启用 1 / 禁用 1 / 失败 0 / 不兼容 0");
  });

  it("面板不提供任何配置表单（没有输入框，按钮只做启停/重扫/加卡）", async () => {
    await mount();
    expect(container?.querySelectorAll('input:not([type="checkbox"]), textarea, select').length).toBe(0);
    const labels = Array.from(container?.querySelectorAll("button") ?? [])
      .map((b) => (b.textContent ?? "").trim());
    // M2 加了「添加到对话模型 / 检测连接 / 探测模型」：它们仍然只是**动作**
    // （交给上层写模型配置、或由核心代探），不是插件自己的配置表单。
    expect(labels.every((label) => [
      "禁用", "启用", "重扫插件目录", "添加到对话模型", "已添加", "检测连接", "探测模型",
    ].includes(label))).toBe(true);
  });
});

describe("PluginsPanel · M2 模型档位缺口", () => {
  it("把当前已配置档位作为查询参数传给缺口端点", async () => {
    const { calls } = await mount([ENABLED, BROKEN], ["chat", "image"]);

    const call = calls.find((c) => c.url.includes("/plugins/requirements"));
    expect(call).toBeTruthy();
    expect(call!.url).toContain("configured_models=chat%2Cimage");
  });

  it("档位没配时卡片标出缺口、顶部给出汇总", async () => {
    await mount([ENABLED, BROKEN], []);

    expect(text()).toContain("需要但尚未配置的模型档位：chat");
    expect(text()).toContain("有插件需要的模型档位还没配：chat");
  });

  it("档位配好时显示已就绪、且不出现缺口提示", async () => {
    await mount([ENABLED, BROKEN], ["chat"]);

    expect(text()).toContain("所需模型档位已就绪：chat");
    expect(text()).not.toContain("需要但尚未配置的模型档位");
    expect(text()).not.toContain("有插件需要的模型档位还没配");
  });

  it("没有声明档位的失败插件不会被算成缺口", async () => {
    await mount([BROKEN], []);

    expect(text()).not.toContain("需要的模型档位还没配");
    expect(text()).toContain("加载失败");
  });
});

describe("PluginsPanel · M2 网关一键添加", () => {
  it("启用的插件显示外部网关与「添加到对话模型」按钮", async () => {
    await mount();

    expect(text()).toContain("外部网关");
    expect(text()).toContain("http://127.0.0.1:18326/v1");
    expect(text()).toContain("buddy:deepseek-v4.1-flash");
  });

  it("点击后把该网关交给上层（不自己写模型配置）", async () => {
    const added: string[] = [];
    await mount([ENABLED], [], { onAddProvider: (p) => added.push(`${p.id}|${p.base_url}`) });

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => (b.textContent ?? "").includes("添加到对话模型"));
    await act(async () => { button?.click(); });

    expect(added).toEqual(["demo-provider|http://127.0.0.1:18326/v1"]);
  });

  it("该网关已在对话模型里时按钮置灰并显示已添加", async () => {
    await mount([ENABLED], [], { existingChatModels: [{ baseUrl: "http://127.0.0.1:18326/v1" }] });

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => (b.textContent ?? "").includes("已添加"));
    expect(button).toBeTruthy();
    expect(button!.disabled).toBe(true);
  });

  it("「检测连接」把结果就地显示出来", async () => {
    await mount([ENABLED]);

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "检测连接");
    await act(async () => { button?.click(); });
    await flush();

    expect(text()).toContain("连接：正常");
    expect(text()).toContain("12ms");
  });

  it("「探测模型」显示网关返回的模型", async () => {
    await mount([ENABLED]);

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "探测模型");
    await act(async () => { button?.click(); });
    await flush();

    expect(text()).toContain("2 个");
    expect(text()).toContain("buddy:deepseek-v4.1-flash");
  });

  it("探测模型时 key 只从用户自己那张卡取，不从插件拿", async () => {
    const { calls } = await mount([ENABLED], [], {
      existingChatModels: [{ baseUrl: "http://127.0.0.1:18326/v1", apiKey: "user-filled-key" }],
    });

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "探测模型");
    await act(async () => { button?.click(); });
    await flush();

    const probe = calls.find((c) => c.url.includes("/providers/") && c.url.includes("/models"));
    expect(probe?.url).toContain("api_key=user-filled-key");
  });

  it("探测出模型后可一次把它们加入该网关那张卡的目录", async () => {
    const adopted: { baseUrl: string; models: string[] }[] = [];
    await mount([ENABLED], [], {
      existingChatModels: [{ baseUrl: "http://127.0.0.1:18326/v1" }],
      onAdoptProviderModels: (provider, models) => adopted.push({ baseUrl: provider.base_url, models }),
    });

    const probe = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "探测模型");
    await act(async () => { probe?.click(); });
    await flush();

    const adopt = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "全部加入目录");
    await act(async () => { adopt?.click(); });

    expect(adopted).toEqual([{
      baseUrl: "http://127.0.0.1:18326/v1",
      models: ["buddy:deepseek-v4.1-flash", "hy4flash-free"],
    }]);
  });

  it("还没添加到对话模型时「全部加入目录」置灰（不偷偷建卡）", async () => {
    await mount([ENABLED], []);

    const probe = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "探测模型");
    await act(async () => { probe?.click(); });
    await flush();

    const adopt = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "全部加入目录");
    expect(adopt?.disabled).toBe(true);
  });
});

describe("PluginsPanel · M4 三类声明", () => {
  it("可执行的渲染器标「已生效」，仅声明的阶段标「不执行」", async () => {
    await mount([ENABLED]);

    expect(text()).toContain("渲染格式 demo-placeholder（image）（已生效）");
    expect(text()).toContain("回合阶段 assemble（仅声明，不执行）");
  });
});
