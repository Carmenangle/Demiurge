// @vitest-environment jsdom
// 三层信任徽章（2026-11-17 第④刀）：统一文案口径与来源 title。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { TrustBadge } from "./TrustBadge";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

function render(el: ReactElement) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root?.render(el); });
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
  vi.unstubAllGlobals();
});

describe("TrustBadge", () => {
  it("外部未审核：琥珀徽章 + 来源 title", () => {
    render(<TrustBadge trust="external_unreviewed" source="smithery:ns/sk" />);
    const span = container?.querySelector("span");
    expect(span?.textContent).toBe("外部 · 未审核");
    expect(span?.getAttribute("title")).toBe("来源：smithery:ns/sk");
  });

  it("本地用户管理：缺省 trust 也按本地展示", () => {
    render(<TrustBadge />);
    expect(container?.textContent).toBe("本地 · 用户管理");
  });

  it("user_managed 显式值同口径", () => {
    render(<TrustBadge trust="user_managed" source="本地固化" />);
    expect(container?.textContent).toBe("本地 · 用户管理");
    expect(container?.querySelector("span")?.getAttribute("title")).toBe("来源：本地固化");
  });
});