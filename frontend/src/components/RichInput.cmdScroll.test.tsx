// @vitest-environment jsdom
// /w 工作流模板下拉：键盘下移选中项超出可视区时，容器必须跟随滚动（用户报障：
// 只能滚轮看到下方模板）。钉住「键盘导航滚进可视区」且「鼠标悬停不触发滚动」（防抖动）。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class MemoryStorage implements Storage {
  private map = new Map<string, string>();
  get length() { return this.map.size; }
  clear() { this.map.clear(); }
  getItem(k: string) { return this.map.get(k) ?? null; }
  key(i: number) { return [...this.map.keys()][i] ?? null; }
  removeItem(k: string) { return this.map.delete(k); }
  setItem(k: string, v: string) { this.map.set(k, String(v)); }
}
vi.stubGlobal("localStorage", new MemoryStorage());

import { act, createRef } from "react";
import { createRoot, type Root } from "react-dom/client";
import { RichInput, parseActiveSeg, type RichInputHandle } from "./RichInput";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const NAMES = Array.from({ length: 12 }, (_, i) => `模板${String(i + 1).padStart(2, "0")}`);
const ITEM_H = 40;
const VIEWPORT = 240;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  localStorage.clear();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => { root.unmount(); });
  container.remove();
  localStorage.clear();
});

function mount() {
  const ref = createRef<RichInputHandle>();
  act(() => {
    root.render(
      <RichInput ref={ref} threadId="t1" templateNames={NAMES} onSubmit={vi.fn()} onNotify={vi.fn()} />,
    );
  });
  return container.querySelector("textarea") as HTMLTextAreaElement;
}

function typeText(el: HTMLTextAreaElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
  act(() => {
    setter.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

function press(el: HTMLTextAreaElement, key: string) {
  act(() => {
    el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
  });
}

// jsdom 无布局：手动给下拉容器与条目装几何（每项 40px、视口 240px），让滚动数学可断言。
function mockGeometry(menu: HTMLElement) {
  Object.defineProperty(menu, "clientHeight", { value: VIEWPORT, configurable: true });
  menu.scrollTop = 0;
  Array.from(menu.children).forEach((child, i) => {
    Object.defineProperty(child, "offsetTop", { value: i * ITEM_H, configurable: true });
    Object.defineProperty(child, "offsetHeight", { value: ITEM_H, configurable: true });
  });
}

describe("/w 下拉键盘导航跟随滚动", () => {
  it("ArrowDown 超出可视区时容器下滚，选中项保持可见", () => {
    const ta = mount();
    typeText(ta, "/w");
    const menu = container.querySelector(".cmd-popup") as HTMLElement;
    expect(menu).toBeTruthy();
    mockGeometry(menu);

    for (let i = 0; i < 7; i++) press(ta, "ArrowDown"); // active=7，itemTop=280
    expect(menu.scrollTop).toBe(7 * ITEM_H + ITEM_H - VIEWPORT); // 80
    expect(menu.children[7].className).toContain("active");
  });

  it("ArrowUp 回到上方时容器上滚回顶", () => {
    const ta = mount();
    typeText(ta, "/w");
    const menu = container.querySelector(".cmd-popup") as HTMLElement;
    mockGeometry(menu);

    for (let i = 0; i < 7; i++) press(ta, "ArrowDown");
    expect(menu.scrollTop).toBeGreaterThan(0);
    for (let i = 0; i < 7; i++) press(ta, "ArrowUp"); // active=0
    expect(menu.scrollTop).toBe(0);
  });

  it("循环wrap：末项再下移回到首项，容器滚回顶", () => {
    const ta = mount();
    typeText(ta, "/w");
    const menu = container.querySelector(".cmd-popup") as HTMLElement;
    mockGeometry(menu);

    for (let i = 0; i < NAMES.length; i++) press(ta, "ArrowDown"); // 12 次 wrap 回 0
    expect(menu.children[0].className).toContain("active");
    expect(menu.scrollTop).toBe(0);
  });

  it("鼠标悬停改选中不触发滚动（防 hover 抖动）", () => {
    const ta = mount();
    typeText(ta, "/w");
    const menu = container.querySelector(".cmd-popup") as HTMLElement;
    mockGeometry(menu);

    act(() => {
      // React onMouseEnter 由 mouseover 合成（原生 mouseenter 不触发 React 委托）
      menu.children[10].dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
    });
    expect(menu.children[10].className).toContain("active");
    expect(menu.scrollTop).toBe(0); // 悬停不滚
  });
});

// 斜杠补全解析：2026-12-05 用户报障两处回归
describe("parseActiveSeg 按光标解析活动命令", () => {
  it("单独 / 解析为空命令（应列出命令表）", () => {
    expect(parseActiveSeg("/")).toMatchObject({ cmd: "", arg: "" });
  });

  it("粘贴内容后在开头敲 /w，按光标仍能解析出 w", () => {
    const text = "/w 一段很长的粘贴内容\n第二行文字";
    // 光标停在 /w 之后（开头位置）
    expect(parseActiveSeg(text, 2)).toMatchObject({ cmd: "w", arg: "" });
  });

  it("命令后带空格参数 w 名 解析出 arg", () => {
    expect(parseActiveSeg("/w 模板A", 8)).toMatchObject({ cmd: "w", arg: "模板A" });
  });

  it("斜杠在词中（如 http://）不误判为命令", () => {
    expect(parseActiveSeg("见 http://x", 10)).toBeNull();
  });

  it("/skills 解析出 skills 命令", () => {
    expect(parseActiveSeg("/skills", 7)).toMatchObject({ cmd: "skills", arg: "" });
  });
});