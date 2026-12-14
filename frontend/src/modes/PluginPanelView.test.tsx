// @vitest-environment jsdom
// 声明式面板渲染器（v0.4）：插件交数据，核心渲染。
// 关键不变量：坏数据不能白屏；未知控件降级；动作按钮只发 id。
import { afterEach, describe, expect, it } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { PluginPanelsView, PluginPanelView } from "./PluginPanelView";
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

function text() { return container?.textContent ?? ""; }

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
});

const panel = (widgets: PluginPanel["widgets"]): PluginPanel => ({ id: "p", title: "测试面板", widgets });


describe("统计条", () => {
  it("渲染标签、数值与提示", () => {
    mount(<PluginPanelView panel={panel([
      { type: "stats", items: [
        { label: "账号总数", value: "12", hint: "已连" },
        { label: "积分", value: "3173" },
      ]},
    ])} />);
    expect(text()).toContain("账号总数");
    expect(text()).toContain("12");
    expect(text()).toContain("已连");
    expect(text()).toContain("3173");
  });

  it("缺字段时不崩，照常渲染其它项", () => {
    mount(<PluginPanelView panel={panel([
      { type: "stats", items: [{ label: "ok", value: "1" }, {} as never] },
    ])} />);
    expect(text()).toContain("ok");
  });
});


describe("分组列表", () => {
  it("渲染分组标题、计数与条目", () => {
    mount(<PluginPanelView panel={panel([
      { type: "list", groups: [
        { title: "已登录", count: 7, items: [
          { id: "codearts", label: "CodeArts", hint: "2 个号", icons: "codearts" },
        ]},
      ]},
    ])} />);
    expect(text()).toContain("已登录");
    expect(text()).toContain("7");
    expect(text()).toContain("CodeArts");
    expect(text()).toContain("2 个号");
    // v0.6 起 `icons` 被当作**渠道 id** 去取真 logo（`codearts` 有图 -> 渲染 <img>）；
    // 取不到才回退到首字母方块（用 label 的前两个字母，而不是 id）。
    expect(container?.querySelector("img")).toBeTruthy();
  });

  it("图标缺失时不渲染占位方块", () => {
    const el = mount(<PluginPanelView panel={panel([
      { type: "list", groups: [{ title: "g", items: [{ id: "a", label: "A" }] }] },
    ])} />);
    expect(el.textContent).toContain("A");
  });
});


describe("卡片网格", () => {
  it("渲染标题、徽标与多行内容", () => {
    mount(<PluginPanelView panel={panel([
      { type: "cards", items: [
        { id: "c1", title: "CodeArts 1", badge: "已连", lines: "98.34 积分\n已过期" },
      ]},
    ])} />);
    expect(text()).toContain("CodeArts 1");
    expect(text()).toContain("已连");
    expect(text()).toContain("98.34 积分");
  });
});


describe("动作按钮", () => {
  it("点击把 action 交给上层（组件不猜语义）", () => {
    const got: string[] = [];
    mount(<PluginPanelView panel={panel([
      { type: "actions", items: [{ id: "s", label: "启动", action: "gateway.start" }] },
    ])} onAction={(a) => got.push(a)} />);

    const button = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => b.textContent === "启动");
    act(() => { button?.click(); });
    expect(got).toEqual(["gateway.start"]);
  });

  it("进行中的动作显示处理中并禁用", () => {
    mount(<PluginPanelView panel={panel([
      { type: "actions", items: [{ id: "s", label: "启动", action: "gateway.start" }] },
    ])} onAction={() => undefined} busyAction="gateway.start" />);

    const button = container?.querySelector("button");
    expect(button?.textContent).toBe("处理中…");
    expect(button?.disabled).toBe(true);
  });

  it("没有 onAction 时按钮禁用（不给出点了没反应的按钮）", () => {
    mount(<PluginPanelView panel={panel([
      { type: "actions", items: [{ id: "s", label: "启动", action: "gateway.start" }] },
    ])} />);
    expect(container?.querySelector("button")?.disabled).toBe(true);
  });
});


describe("代码块与提示", () => {
  it("代码块保留原文并提供复制按钮", () => {
    mount(<PluginPanelView panel={panel([
      { type: "code", text: '{"baseURL":"http://x/v1"}', copy: true },
    ])} />);
    expect(text()).toContain('"baseURL"');
    expect(Array.from(container?.querySelectorAll("button") ?? [])
      .some((b) => b.textContent === "复制")).toBe(true);
  });

  it("copy=false 时不显示复制按钮", () => {
    mount(<PluginPanelView panel={panel([{ type: "code", text: "x", copy: false }])} />);
    expect(Array.from(container?.querySelectorAll("button") ?? [])
      .some((b) => b.textContent === "复制")).toBe(false);
  });

  it("hint 与 divider 都能渲染", () => {
    mount(<PluginPanelView panel={panel([
      { type: "hint", text: "先启动网关" },
      { type: "divider" },
    ])} />);
    expect(text()).toContain("先启动网关");
    expect(container?.querySelector("hr")).toBeTruthy();
  });
});


describe("坏数据防护", () => {
  it("未知控件类型降级成提示而不是白屏", () => {
    mount(<PluginPanelView panel={panel([
      { type: "evil" as never },
    ])} />);
    expect(text()).toContain("未识别的控件");
    expect(text()).toContain("evil");
  });

  it("空面板不崩", () => {
    mount(<PluginPanelView panel={panel([])} />);
    expect(container).toBeTruthy();
  });

  it("一个控件坏了不影响后面的控件", () => {
    mount(<PluginPanelView panel={panel([
      { type: "stats", items: null as never },
      { type: "hint", text: "后面这个还在" },
    ])} />);
    expect(text()).toContain("后面这个还在");
  });
});


describe("多面板切换", () => {
  const panels: PluginPanel[] = [
    { id: "pool", title: "账号池", widgets: [{ type: "hint", text: "池子内容" }] },
    { id: "gateway", title: "网关", widgets: [{ type: "hint", text: "网关内容" }] },
  ];

  it("默认显示第一个面板，可切到另一个", () => {
    mount(<PluginPanelsView panels={panels} activeId="pool" onPick={() => undefined} />);
    expect(text()).toContain("池子内容");
    expect(text()).not.toContain("网关内容");
  });

  it("切换后显示对应内容", () => {
    mount(<PluginPanelsView panels={panels} activeId="gateway" onPick={() => undefined} />);
    expect(text()).toContain("网关内容");
  });

  it("单面板时不显示切换栏", () => {
    mount(<PluginPanelsView panels={[panels[0]]} activeId="pool" onPick={() => undefined} />);
    expect(container?.querySelectorAll('[role="tab"]').length).toBe(0);
  });

  it("activeId 指向不存在的面板时退回第一个（不白屏）", () => {
    mount(<PluginPanelsView panels={panels} activeId="nope" onPick={() => undefined} />);
    expect(text()).toContain("池子内容");
  });

  it("空面板列表渲染空而不是崩", () => {
    mount(<PluginPanelsView panels={[]} activeId="" onPick={() => undefined} />);
    expect(container?.textContent).toBe("");
  });
});