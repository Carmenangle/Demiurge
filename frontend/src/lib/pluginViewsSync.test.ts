// 插件导航必须跟着**后端当前声明**走（v0.9）。
//
// 真实缺陷（2026-12-01 用户实锤）：在设置里禁用插件后，侧栏的「账号池」入口仍然挂着。
// 根因是导航只在启动时注入一次、之后从不撤销——后端 `/views` 已返回空数组，
// 前端却还留着上一轮注册的那一格。这组测试钉住「声明即事实」。
import { afterEach, describe, expect, it, vi } from "vitest";
import { NAV_SECTIONS, isPluginNavSection, resetPluginNavSections } from "./viewRouting";
import { registerPluginViews, syncPluginViews } from "./pluginViews";
import type { PluginView } from "../types";

const listViews = vi.hoisted(() => vi.fn<() => Promise<PluginView[]>>());
vi.mock("../api/plugins", () => ({ listPluginViews: listViews }));
vi.mock("./mobileProfile", () => ({ MOBILE_PROFILE: false }));

const view = (over: Partial<PluginView> = {}): PluginView => ({
  plugin_id: "freepool",
  plugin_label: "FreePool 账号池",
  view_key: "freepool.panel",
  section: "freepool",
  label: "账号池",
  order: 55,
  entry: "freepool.panel",
  ...over,
});

function builtinIds(): string[] {
  return NAV_SECTIONS.filter((s) => !isPluginNavSection(s.id)).map((s) => s.id);
}

afterEach(() => {
  resetPluginNavSections();
  listViews.mockReset();
});

describe("插件导航跟随声明", () => {
  it("有声明时注入入口", () => {
    registerPluginViews([view()]);
    expect(NAV_SECTIONS.some((s) => s.id === "freepool")).toBe(true);
  });

  it("后端返回空数组时，同步后入口必须消失", async () => {
    // 先造出"曾经注册过"的状态
    registerPluginViews([view()]);
    expect(NAV_SECTIONS.some((s) => s.id === "freepool")).toBe(true);

    // 模拟插件被禁用：后端 /views 返回空
    const fetchViews = async () => [] as PluginView[];
    const registration = await syncWith(fetchViews);

    expect(NAV_SECTIONS.some((s) => s.id === "freepool")).toBe(false);
    expect(registration.added).toEqual([]);
  });

  it("同步不会碰内置导航项", async () => {
    const before = builtinIds();
    registerPluginViews([view()]);
    await syncWith(async () => []);
    expect(builtinIds()).toEqual(before);
  });

  it("重新启用后入口恢复", async () => {
    await syncWith(async () => []);
    expect(NAV_SECTIONS.some((s) => s.id === "freepool")).toBe(false);

    await syncWith(async () => [view()]);
    expect(NAV_SECTIONS.some((s) => s.id === "freepool")).toBe(true);
  });

  it("请求失败时也清空插件项（反映'当前没有'这个事实）", async () => {
    registerPluginViews([view()]);
    await syncWith(async () => { throw new Error("backend down"); });
    expect(NAV_SECTIONS.some((s) => s.id === "freepool")).toBe(false);
  });

  it("视图接口返回非列表时安全清空插件项", async () => {
    registerPluginViews([view()]);
    expect(await syncWith(async () => ({}) as PluginView[])).toEqual({
      added: [], updated: [], rejected: [],
    });
    expect(isPluginNavSection("freepool")).toBe(false);
  });

  it("请求期间保留账号池，只应用最新声明", async () => {
    registerPluginViews([view()]);
    let finishOld: (views: PluginView[]) => void = () => {};
    const oldSync = syncWith(() => new Promise((resolve) => { finishOld = resolve; }));
    expect(isPluginNavSection("freepool")).toBe(true);
    await syncWith(async () => []);
    finishOld([view()]);
    await oldSync;
    expect(isPluginNavSection("freepool")).toBe(false);
  });
});

function syncWith(fetch: () => Promise<PluginView[]>) {
  listViews.mockImplementationOnce(fetch);
  return syncPluginViews();
}

describe("syncPluginViews 确实存在且可调用", () => {
  it("导出为函数（防止被误删）", () => {
    expect(typeof syncPluginViews).toBe("function");
  });
});
