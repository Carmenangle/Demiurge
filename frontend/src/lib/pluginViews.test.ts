// 插件视图注入（M3）：把插件声明变成左侧导航项。
// 红线：只注册**声明式数据**，不执行插件代码；非法声明必须被拒而不是塞进导航。
import { afterEach, describe, expect, it } from "vitest";
import { registerPluginViews } from "./pluginViews";
import { NAV_SECTIONS, SECTION_SUBNAV, isNavSection, isPluginNavSection, resetPluginNavSections } from "./viewRouting";

const view = (over: Partial<{
  plugin_id: string; plugin_label: string; view_key: string;
  section: string; label: string; order: number | null; entry: string;
}> = {}) => ({
  plugin_id: "xdpool-relay",
  plugin_label: "XD Pool 网关接入",
  view_key: "xdpool.panel",
  section: "xdpool",
  label: "XD Pool",
  order: 60,
  entry: "xdpool.panel",
  ...over,
});

afterEach(() => resetPluginNavSections());

describe("registerPluginViews", () => {
  it("把插件栏目加进左侧导航并带一个子项", () => {
    const result = registerPluginViews([view()]);

    expect(result.added).toEqual(["xdpool"]);
    expect(isNavSection("xdpool")).toBe(true);
    expect(isPluginNavSection("xdpool")).toBe(true);
    expect(SECTION_SUBNAV.xdpool.map((i) => i.id)).toEqual(["panel"]);
    expect(NAV_SECTIONS.find((s) => s.id === "xdpool")?.label).toBe("XD Pool");
  });

  it("子项 id 取 view_key 尾段（xdpool.panel → panel）", () => {
    registerPluginViews([view({ view_key: "xdpool.gateway", section: "xdpool" })]);
    expect(SECTION_SUBNAV.xdpool.map((i) => i.id)).toEqual(["gateway"]);
  });

  it("同一栏目多个视图 ⇒ 子项累计", () => {
    registerPluginViews([
      view({ view_key: "xdpool.panel" }),
      view({ view_key: "xdpool.gateway" }),
    ]);
    expect(SECTION_SUBNAV.xdpool.map((i) => i.id)).toEqual(["panel", "gateway"]);
  });

  it("没有 section 的视图不占导航位", () => {
    const result = registerPluginViews([view({ section: "" })]);
    expect(result.added).toEqual([]);
    expect(NAV_SECTIONS.some((s) => s.id === "")).toBe(false);
  });

  it("非法 section id 被拒（会进 hash，不能放开）", () => {
    const result = registerPluginViews([view({ section: "../../etc" })]);
    expect(result.rejected).toEqual(["../../etc"]);
    expect(isNavSection("../../etc")).toBe(false);
  });

  it("不能占用 home（创作工作区不归插件）", () => {
    const result = registerPluginViews([view({ section: "home" })]);
    expect(result.rejected).toEqual(["home"]);
  });

  it("重复注册同栏目只更新文案，不重复插入", () => {
    registerPluginViews([view()]);
    const before = NAV_SECTIONS.length;
    const result = registerPluginViews([view({ label: "XD 池子" })]);

    expect(result.updated).toEqual(["xdpool"]);
    expect(NAV_SECTIONS.length).toBe(before);
    expect(NAV_SECTIONS.find((s) => s.id === "xdpool")?.label).toBe("XD 池子");
  });

  it("内置栏目不受影响、内置项仍是插件栏目之外", () => {
    registerPluginViews([view()]);
    expect(isPluginNavSection("assets")).toBe(false);
    expect(isPluginNavSection("home")).toBe(false);
    expect(NAV_SECTIONS.slice(0, 6).map((s) => s.id)).toEqual(
      ["home", "assets", "workflows", "system", "tools", "guide"],
    );
  });
});
