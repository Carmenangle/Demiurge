// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { DEFAULT_LIQUID_GLASS } from "../stores/settings";
import { LiquidGlassDock } from "./LiquidGlassDock";

vi.mock("../api/userState", () => ({
  fetchWallpaperSceneProperties: vi.fn(),
  getWallpaperStore: vi.fn(),
  migrateWallpaperStore: vi.fn(),
  scanWorkshopWallpapers: vi.fn(),
  uploadWallpaper: vi.fn(),
  wallpaperThumbUrl: vi.fn(() => "thumb"),
}));
vi.mock("../api/comfyui", () => ({ localViewUrl: vi.fn((p: string) => p) }));
vi.mock("./LiquidGlassWallpaperLibrary", () => ({ LiquidGlassWallpaperLibrary: () => null }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

/** jsdom 无 PointerEvent：MouseEvent 注入 pointerId/clientX/clientY，等价模拟拖拽。 */
function pointerEvent(type: string, clientX: number, clientY: number): MouseEvent {
  const event = new MouseEvent(type, { bubbles: true, cancelable: true, button: 0 });
  Object.defineProperty(event, "pointerId", { value: 1 });
  Object.defineProperty(event, "pointerType", { value: "mouse" });
  Object.defineProperty(event, "clientX", { value: clientX });
  Object.defineProperty(event, "clientY", { value: clientY });
  return event;
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  const store = new Map<string, string>();
  // Node 24 自带的 localStorage 与 jsdom 不兼容（getItem 不是函数），这里换成内存实现
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, String(value)); },
    removeItem: (key: string) => { store.delete(key); },
    clear: () => { store.clear(); },
  });
  // jsdom 未实现指针捕获；组件拖拽会调用，补成空实现。
  Element.prototype.setPointerCapture = vi.fn();
  Element.prototype.releasePointerCapture = vi.fn();
  container = document.createElement("div");
  // 复刻真实挂点：桌面 .app-dock 是 position:fixed，Blink 视为层叠上下文
  container.className = "app-dock";
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  document.querySelectorAll(".lg-panel, .lg-dock-scrim").forEach((n) => n.remove());
  vi.unstubAllGlobals();
});

describe("液态玻璃控制台浮层层级", () => {
  it("面板与遮罩挂到 body，不被 .app-dock 的层叠上下文困在输入区之下", () => {
    act(() => {
      root.render(
        <LiquidGlassDock
          lg={{ ...DEFAULT_LIQUID_GLASS, ropeShown: false }}
          update={() => {}}
        />,
      );
    });
    const mini = container.querySelector<HTMLButtonElement>(".lg-rope-mini");
    expect(mini).toBeTruthy();
    act(() => mini!.click());

    const panel = document.querySelector(".lg-panel");
    expect(panel).toBeTruthy();
    expect(panel!.parentElement).toBe(document.body);
    expect(container.querySelector(".lg-panel")).toBeNull();
    const scrim = document.querySelector(".lg-dock-scrim");
    expect(scrim).toBeTruthy();
    expect(scrim!.parentElement).toBe(document.body);
  });
});

describe("吉祥物拉绳（2026-11-25）", () => {
  it("默认形态是吉祥物，素材来自项目内 public 路径", () => {
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot");
    expect(rope).toBeTruthy();
    expect(rope!.querySelector("img")?.getAttribute("src"))
      .toBe("/liquid-glass-mascot.png");
    // 吉祥物形态不再渲染玻璃小标签的握把/文字
    expect(rope!.querySelector(".lg-rope__grip")).toBeNull();
    // 默认贴顶 -7px：绳子藏在视口上方，只露角色本体
    expect(rope!.style.getPropertyValue("--lg-mascot-y")).toBe("-7px");
  });

  it("手机（≤720px）让开两行顶栏：静止位置落到 78px，不再压住「仓库」选择器（2026-12-06 真机）", () => {
    const original = window.innerWidth;
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 390 });
    try {
      act(() => {
        root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
      });
      const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;
      expect(rope.style.getPropertyValue("--lg-mascot-y")).toBe("78px");
      // 归位同样回 78：只改初始值、归位仍写 -7 的话，点一次「浮标归位」就压回顶栏
      expect(localStorage.getItem("demiurge_liquid_glass_mascot_y")).toBe("78");
    } finally {
      Object.defineProperty(window, "innerWidth", { configurable: true, value: original });
    }
  });

  it("重启后清除旧版遗留纵坐标，吉祥物从顶缘开始", () => {
    localStorage.setItem("demiurge_liquid_glass_mascot_y", "63");
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;
    expect(rope.style.getPropertyValue("--lg-mascot-y")).toBe("-7px");
    expect(localStorage.getItem("demiurge_liquid_glass_mascot_y")).toBe("-7");
  });

  it("单击打开右侧控制台（拖动才有位移，没位移才算点击）", () => {
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;

    act(() => {
      rope.dispatchEvent(pointerEvent("pointerdown", 100, 100));
      rope.dispatchEvent(pointerEvent("pointerup", 100, 100));
    });
    expect(document.querySelector(".lg-panel")).toBeTruthy();
  });

  it("短距离下拉松手回顶，不误开面板", () => {
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;

    act(() => {
      rope.dispatchEvent(pointerEvent("pointerdown", 100, 100));
      rope.dispatchEvent(pointerEvent("pointermove", 100, 130));
      rope.dispatchEvent(pointerEvent("pointerup", 100, 130));
    });

    expect(document.querySelector(".lg-panel")).toBeNull();
    expect(rope.classList.contains("lg-rope--returning")).toBe(true);
    expect(rope.style.getPropertyValue("--lg-mascot-y")).toBe("-7px");
    expect(Number(localStorage.getItem("demiurge_liquid_glass_mascot_y"))).toBe(-7);
  });

  it("下拉达到 60px 打开控制台并回顶", () => {
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;

    act(() => {
      rope.dispatchEvent(pointerEvent("pointerdown", 100, 100));
      rope.dispatchEvent(pointerEvent("pointermove", 100, 160));
      rope.dispatchEvent(pointerEvent("pointerup", 100, 160));
    });

    expect(document.querySelector(".lg-panel")).toBeTruthy();
    expect(Number(localStorage.getItem("demiurge_liquid_glass_mascot_y"))).toBe(-7);
  });

  it("横向拖动改挂点并持久化，纵向保持贴顶", () => {
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;
    expect(rope.style.getPropertyValue("--lg-mascot-x")).toBe("50%");

    act(() => {
      rope.dispatchEvent(pointerEvent("pointerdown", 400, 10));
      rope.dispatchEvent(pointerEvent("pointermove", 700, 10));
      rope.dispatchEvent(pointerEvent("pointerup", 700, 10));
    });

    expect(Number(localStorage.getItem("demiurge_liquid_glass_mascot_x"))).toBeGreaterThan(50);
    expect(rope.style.getPropertyValue("--lg-mascot-x")).not.toBe("50%");
    expect(rope.style.getPropertyValue("--lg-mascot-y")).toBe("-7px");
    expect(rope.classList.contains("lg-rope--returning")).toBe(false);
    expect(document.querySelector(".lg-panel")).toBeNull();
  });

  it("斜向短拖两轴同时跟手，松手只回顶不误开面板", () => {
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;

    act(() => {
      rope.dispatchEvent(pointerEvent("pointerdown", 400, 100));
      rope.dispatchEvent(pointerEvent("pointermove", 600, 140));
    });
    expect(rope.style.getPropertyValue("--lg-mascot-y")).toBe("33px");
    act(() => rope.dispatchEvent(pointerEvent("pointerup", 600, 140)));

    expect(Number(localStorage.getItem("demiurge_liquid_glass_mascot_x"))).toBeGreaterThan(50);
    expect(rope.style.getPropertyValue("--lg-mascot-y")).toBe("-7px");
    expect(Number(localStorage.getItem("demiurge_liquid_glass_mascot_y"))).toBe(-7);
    expect(document.querySelector(".lg-panel")).toBeNull();
  });

  it("斜向下拉达到 60px 也打开控制台并回顶", () => {
    act(() => {
      root.render(<LiquidGlassDock lg={DEFAULT_LIQUID_GLASS} update={() => {}} />);
    });
    const rope = container.querySelector<HTMLElement>(".lg-rope--mascot")!;

    act(() => {
      rope.dispatchEvent(pointerEvent("pointerdown", 400, 100));
      rope.dispatchEvent(pointerEvent("pointermove", 700, 160));
      rope.dispatchEvent(pointerEvent("pointerup", 700, 160));
    });

    expect(Number(localStorage.getItem("demiurge_liquid_glass_mascot_x"))).toBeGreaterThan(50);
    expect(Number(localStorage.getItem("demiurge_liquid_glass_mascot_y"))).toBe(-7);
    expect(document.querySelector(".lg-panel")).toBeTruthy();
  });
});
