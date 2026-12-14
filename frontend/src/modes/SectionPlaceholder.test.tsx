// @vitest-environment jsdom
// 直接访问插件栏目时不得崩溃（v0.13）。
//
// 真实缺陷（2026-12-01 实测）：地址栏输入 `#/freepool/panel` 后整页白屏，
// React 报 `Cannot read properties of undefined (reading 'find')`。
// 根因：`SectionPlaceholder` 在 `bootstrapPluginViews()` 完成**之前**就渲染了，
// 那时 `SECTION_SUBNAV[section]` 还是 undefined，裸调 `.find` 直接抛。
//
// 这组测试钉住"栏目自身还没登记时也要安全降级"。
import { afterEach, describe, expect, it } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { SectionPlaceholder } from "./SectionPlaceholder";
import { resetPluginNavSections } from "../lib/viewRouting";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

function mount(node: React.ReactNode) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root?.render(node); });
  return container;
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null;
  root = null;
  resetPluginNavSections();
});

describe("SectionPlaceholder 对未知栏目", () => {
  it("未登记的插件栏目不崩溃", () => {
    // `zzz-unknown` 从未注册过 → SECTION_SUBNAV[section] 是 undefined
    expect(() => {
      mount(<SectionPlaceholder section={"zzz-unknown" as never} subView="main" />);
    }).not.toThrow();
  });

  it("未登记时给出载入提示而不是空白", () => {
    mount(<SectionPlaceholder section={"zzz-unknown" as never} subView="main" />);
    const text = container?.textContent ?? "";
    expect(text).toContain("正在载入");
    expect(text).toContain("zzz-unknown");
  });

  it("home 仍然返回空（不显示占位）", () => {
    mount(<SectionPlaceholder section={"home" as never} subView={null} />);
    expect(container?.textContent ?? "").toBe("");
  });

  it("内置栏目仍能正常显示", () => {
    mount(<SectionPlaceholder section={"assets" as never} subView={null} />);
    expect(container?.textContent ?? "").not.toContain("正在载入");
  });
});
