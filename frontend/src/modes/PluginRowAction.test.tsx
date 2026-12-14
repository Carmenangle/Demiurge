// @vitest-environment jsdom
// 行内「登录」按钮 → onRowAction 链路（v0.8）。
//
// 这条链路之前靠人肉点击验证，反复失败却查不出原因；这里用组件测试直接钉住：
// 只要按钮渲染出来，点击就必须把 `{id, label, action}` 交给上层。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { PluginPanelView } from "./PluginPanelView";
import type { PluginPanel } from "../types";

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
});

const loginPanel = (items: PluginPanel["widgets"][number] extends never ? never : any): PluginPanel => ({
  id: "channels",
  title: "登录通道",
  widgets: [{ type: "list", groups: [{ title: "浏览器登录", count: items.length, items }] }],
});

describe("行内登录按钮", () => {
  it("带 action 的条目会渲染出按钮", () => {
    mount(<PluginPanelView panel={loginPanel([
      { id: "codearts", label: "CodeArts", hint: "已登录", icons: "codearts", action: "channel.login" },
    ])} onRowAction={() => undefined} />);
    const buttons = Array.from(container?.querySelectorAll("button") ?? []);
    expect(buttons.some((b) => b.textContent === "登录")).toBe(true);
  });

  it("点击把 id/label/action 交给上层", () => {
    const got: { id: string; label: string; action?: string }[] = [];
    mount(<PluginPanelView panel={loginPanel([
      { id: "codearts", label: "CodeArts", icons: "codearts", action: "channel.login" },
    ])} onRowAction={(item) => got.push(item)} />);

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "登录");
    act(() => { button?.click(); });

    expect(got).toEqual([{ id: "codearts", label: "CodeArts", action: "channel.login" }]);
  });

  it("没有 action 的渠道不渲染按钮", () => {
    mount(<PluginPanelView panel={loginPanel([
      { id: "trae", label: "TRAE", hint: "字节跳动", icons: "trae" },
    ])} onRowAction={() => undefined} />);
    expect(container?.querySelectorAll("button").length).toBe(0);
  });

  it("没传 onRowAction 时按钮禁用（不给出点了没反应的按钮）", () => {
    mount(<PluginPanelView panel={loginPanel([
      { id: "codearts", label: "CodeArts", action: "channel.login" },
    ])} />);
    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "登录");
    expect(button?.disabled).toBe(true);
  });

  it("进行中显示「进行中…」并禁用", () => {
    mount(<PluginPanelView panel={loginPanel([
      { id: "codearts", label: "CodeArts", action: "channel.login" },
    ])} onRowAction={() => undefined} busyId="codearts" />);
    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "进行中…");
    expect(button).toBeTruthy();
    expect(button?.disabled).toBe(true);
  });
});

describe("行内粘贴按钮（P0-3）", () => {
  it("channel.paste 的按钮文案是「粘贴凭据」而不是「登录」", () => {
    // 早先这里一律写"登录"，用户点了一个本该"粘凭据"的渠道，看到的是登录引导，
    // 而按钮其实什么都不做——文案错了会让人以为是登录坏了。
    mount(<PluginPanelView panel={loginPanel([
      { id: "accio", label: "Accio", action: "channel.paste" },
    ])} onRowAction={() => undefined} />);
    const labels = Array.from(container?.querySelectorAll("button") ?? [])
      .map((b) => b.textContent);
    expect(labels).toContain("粘贴凭据");
    expect(labels).not.toContain("登录");
  });

  it("点击粘贴按钮把 action=channel.paste 交给上层", () => {
    const got: { id: string; label: string; action?: string }[] = [];
    mount(<PluginPanelView panel={loginPanel([
      { id: "accio", label: "Accio", action: "channel.paste" },
    ])} onRowAction={(item) => got.push(item)} />);

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "粘贴凭据");
    act(() => { button?.click(); });

    expect(got).toEqual([{ id: "accio", label: "Accio", action: "channel.paste" }]);
  });
});
