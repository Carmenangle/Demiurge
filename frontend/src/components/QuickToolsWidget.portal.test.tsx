// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QuickToolsWidget } from "./QuickToolsWidget";

vi.mock("./QuickToolsPanel", () => ({
  QuickToolsPanel: ({ onClose }: { onClose: () => void }) => (
    <section className="quick-tools-panel"><button onClick={onClose}>关闭</button></section>
  ),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, String(value)); },
  });
  Element.prototype.setPointerCapture = vi.fn();
  Element.prototype.releasePointerCapture = vi.fn();
  container = document.createElement("div");
  container.className = "app-dock";
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  document.querySelectorAll(".quick-tools-panel").forEach((node) => node.remove());
  vi.unstubAllGlobals();
});

describe("快捷工具浮层层级", () => {
  it("展开面板挂到 body，不被 .app-dock 的层叠上下文困在输入区之下", async () => {
    await act(async () => {
      root.render(<QuickToolsWidget onOpenFull={() => {}} />);
    });
    const fab = container.querySelector<HTMLElement>(".quick-tools-fab");
    expect(fab).toBeTruthy();
    await act(async () => {
      fab?.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true }));
      fab?.dispatchEvent(new MouseEvent("pointerup", { bubbles: true }));
    });

    const panel = document.querySelector(".quick-tools-panel");
    expect(panel).toBeTruthy();
    expect(panel!.parentElement).toBe(document.body);
    expect(container.querySelector(".quick-tools-panel")).toBeNull();
  });
});
