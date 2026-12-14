import { describe, expect, it, vi } from "vitest";
// 用 Vite 的 ?raw 把扩展源码当字符串读进来，避免为一个测试引入 @types/node
import SRC from "../../../comfyui-ext/laf_lock/js/laf_lock.js?raw";
import SCOPED_SRC from "../../../comfyui-ext/laf_lock/js/scoped_object_info.js?raw";

// laf_lock.js 是 ComfyUI 侧扩展（顶层 import 了 ComfyUI 的 app.js），没法在 vitest 里直接 import。
// 但它出过的这个 bug 本质是个数值关系：widget 弹出层的 z-index 必须高于画布覆盖层，
// 否则 lora_name 之类的下拉会藏到画布底下 —— 表现为「点了选不了模型」。
// 这里直接读源码断言这个不变量，将来谁调高画布层级就会被这条测试拦住。
const num = (re: RegExp): number => {
  const m = SRC.match(re);
  if (!m) throw new Error(`没在 laf_lock.js 里找到：${re}`);
  return Number(m[1]);
};

describe("laf_lock 按需节点 schema", () => {
  const install = (url: string, nativeFetch: Function) => {
    const window = { fetch: nativeFetch };
    new Function("window", "location", "Request", "URL", "Response", SCOPED_SRC)(
      window, new URL(url), Request, URL, Response,
    );
    return window;
  };

  it("只拦锁定模式的全量请求，按类型并行取 schema 并合并", async () => {
    const nativeFetch = vi.fn(async (input: string | URL | Request) => {
      const url = input instanceof Request ? input.url : String(input);
      if (url.endsWith("/api/object_info/EmptyLatentImage")) {
        return Response.json({ EmptyLatentImage: { input: { width: "INT" } } });
      }
      if (url.endsWith("/api/object_info/Power%20Lora%20Loader%20(rgthree)")) {
        return Response.json({ "Power Lora Loader (rgthree)": { input: { lora_name: "COMBO" } } });
      }
      throw new Error(`unexpected ${url}`);
    });
    const window = install("http://127.0.0.1:8188/?laf_lock=1&laf_type=EmptyLatentImage&laf_type=Power%20Lora%20Loader%20(rgthree)", nativeFetch);
    const response = await window.fetch("http://127.0.0.1:8188/api/object_info");
    expect(await response.json()).toEqual({
      EmptyLatentImage: { input: { width: "INT" } },
      "Power Lora Loader (rgthree)": { input: { lora_name: "COMBO" } },
    });
    expect(nativeFetch).toHaveBeenCalledTimes(2);
    expect(nativeFetch.mock.calls.some(([url]) => String(url).endsWith("/api/object_info"))).toBe(false);
  });

  it("虚拟节点或未安装类型返回 200 {} 时按全量清单语义省略，不拖垮整张图", async () => {
    const nativeFetch = vi.fn(async (input: Request) => {
      if (input.url.endsWith("/EmptyLatentImage")) {
        return Response.json({ EmptyLatentImage: { input: { width: "INT" } } });
      }
      return Response.json({});
    });
    const window = install(
      "http://127.0.0.1:8188/?laf_lock=1&laf_type=EmptyLatentImage&laf_type=Reroute&laf_type=Subgraph&laf_type=MissingCustom",
      nativeFetch,
    );
    const response = await window.fetch("http://127.0.0.1:8188/api/object_info");
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ EmptyLatentImage: { input: { width: "INT" } } });
    expect(nativeFetch).toHaveBeenCalledTimes(4);
  });

  it("任一类型读取失败时明确返回错误，绝不回退全量请求", async () => {
    const nativeFetch = vi.fn().mockRejectedValueOnce(new Error("typed failed"));
    const window = install("http://127.0.0.1:8188/?laf_lock=1&laf_type=Missing", nativeFetch);
    const response = await window.fetch("http://127.0.0.1:8188/api/object_info");
    expect(response.status).toBe(502);
    expect(await response.json()).toEqual({ error: "typed failed" });
    expect(nativeFetch).toHaveBeenCalledTimes(1);
  });

  it("完整功能画布与普通 ComfyUI 不安装拦截器", () => {
    const nativeFetch = vi.fn();
    expect(install("http://127.0.0.1:8188/?laf_full=1&laf_type=EmptyLatentImage", nativeFetch).fetch).toBe(nativeFetch);
    expect(install("http://127.0.0.1:8188/?laf_type=EmptyLatentImage", nativeFetch).fetch).toBe(nativeFetch);
    expect(nativeFetch).not.toHaveBeenCalled();
  });

  it("保留调用方取消信号，且并发读取不超过 8 路", async () => {
    const controller = new AbortController();
    let active = 0;
    let peak = 0;
    const nativeFetch = vi.fn(async (input: Request) => {
      expect(input.signal.aborted).toBe(false);
      peak = Math.max(peak, ++active);
      await new Promise((resolve) => setTimeout(resolve, 2));
      active--;
      const type = decodeURIComponent(input.url.split("/").pop()!);
      return Response.json({ [type]: { name: type } });
    });
    const types = Array.from({ length: 17 }, (_, i) => `Node${i}`);
    const query = types.map((type) => `&laf_type=${type}`).join("");
    const window = install(`http://127.0.0.1:8188/?laf_lock=1${query}`, nativeFetch);
    const response = await window.fetch("http://127.0.0.1:8188/api/object_info", { signal: controller.signal });
    expect(response.status).toBe(200);
    expect(Object.keys(await response.json())).toHaveLength(17);
    expect(peak).toBe(8);
    controller.abort();
    expect(nativeFetch.mock.calls.every(([request]) => request.signal.aborted)).toBe(true);
  });
});

describe("laf_lock 层级不变量", () => {
  const canvasZ = () => num(/setProperty\("z-index",\s*"(\d+)",\s*"important"\)/);
  const popupZ = () => num(/const POPUP_Z = "(\d+)"/);

  it("弹出层必须盖在画布覆盖层之上", () => {
    expect(popupZ()).toBeGreaterThan(canvasZ());
  });

  it("CSS 里的弹出层 z-index 与 JS 常量一致", () => {
    // 两处都要改，只改一处会让首帧或后续挂载之一失效
    const cssZ = num(/z-index:\s*(\d+) !important;\s*\n\s*visibility: visible/);
    expect(cssZ).toBe(popupZ());
  });

  it("长按进度环仍在弹出层之上（否则选节点时看不到环）", () => {
    const ringZ = num(/#laf-ring\s*\{[^}]*z-index:\s*(\d+)/);
    expect(ringZ).toBeGreaterThan(popupZ());
  });

  it("弹出层白名单覆盖 combo widget 实际用的 litegraph 菜单类名", () => {
    // 实测前端里模型下拉就是 .litecontextmenu（append 到 document.body）
    expect(SRC).toContain(".litecontextmenu");
    expect(SRC).toContain(".p-autocomplete-overlay");
    expect(SRC).toContain(".graphdialog");
  });

  it("hideEl 在隐藏之前先放过弹出层", () => {
    // 顺序反了就会先隐藏再提权，下拉仍然不可见
    const body = SRC.slice(SRC.indexOf("function hideEl"));
    const guardAt = body.indexOf("isPopupLayer");
    const hideAt = body.indexOf('setProperty("display", "none"');
    expect(guardAt).toBeGreaterThan(-1);
    expect(guardAt).toBeLessThan(hideAt);
  });

  it("CSS 不写死弹出层的 display（会破坏菜单关闭）", () => {
    const block = SRC.slice(
      SRC.indexOf(".litecontextmenu, .litegraph.litecontextmenu"),
      SRC.indexOf("#laf-ring {"),
    );
    expect(block).not.toMatch(/display:\s*[a-z]+ !important/);
  });
});

describe("laf_lock 节点控件右键边界", () => {
  const fnSrc = SRC.match(/function shouldBlockCanvasButton\(event, canvas\) \{[\s\S]*?\n\}/)?.[0] ?? "";
  const shouldBlock = (target: unknown, canvas: unknown = {}, widget: unknown = null) =>
    new Function("PROTECTED_INTERACTION_SELECTOR", "clientToGraph", "nodeAtClient", "isCanvasWidgetAtClient", `${fnSrc}; return shouldBlockCanvasButton;`)(
      ".dom-widget,.aa-control,.aa-ui-popover,.aa-ui-context-menu,.aa-ui-dialog-backdrop",
      () => [10, 20],
      () => ({ getWidgetOnPos: () => widget }),
      () => Boolean(widget),
    )({ target, button: 2, clientX: 30, clientY: 40 }, canvas);

  it("画布与节点空白右键仍被拦截，防止结构菜单撑爆页面", () => {
    const canvas = {};
    expect(shouldBlock(canvas, canvas)).toBe(true);
    expect(shouldBlock({ closest: () => null }, canvas)).toBe(false);
  });

  it("DOM widget 与自定义弹层的右键不被全局守卫吞掉", () => {
    const widget = { closest: (selector: string) => selector.includes(".dom-widget") ? {} : null };
    const popup = { closest: (selector: string) => selector.includes(".aa-ui-context-menu") ? {} : null };
    expect(shouldBlock(widget, {})).toBe(false);
    expect(shouldBlock(popup, {})).toBe(false);
  });

  it("画布内绘制的 LoRA widget 按坐标命中后放行，中键仍拦截", () => {
    const canvas = {};
    const loraWidget = { name: "lora_0", type: "custom" };
    expect(shouldBlock(canvas, canvas, loraWidget)).toBe(false);
    const predicate = new Function("PROTECTED_INTERACTION_SELECTOR", "clientToGraph", "nodeAtClient", "isCanvasWidgetAtClient", `${fnSrc}; return shouldBlockCanvasButton;`)(
      ".dom-widget,.aa-control", () => [10, 20], () => ({ getWidgetOnPos: () => loraWidget }), () => true,
    );
    expect(predicate({ target: canvas, button: 1, clientX: 30, clientY: 40 }, canvas)).toBe(true);
  });

  it("画布结构 contextmenu 始终拦截，DOM widget 菜单仍放行", () => {
    const menuSrc = SRC.match(/function shouldBlockContextMenu\(event, canvas\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    const shouldBlockMenu = (target: unknown, canvas: unknown) =>
      new Function("PROTECTED_INTERACTION_SELECTOR", `${menuSrc}; return shouldBlockContextMenu;`)(
        ".dom-widget,.aa-control,.aa-ui-popover,.aa-ui-context-menu,.aa-ui-dialog-backdrop",
      )({ target, button: 2, clientX: 30, clientY: 40 }, canvas);
    const canvas = {};
    const widget = { closest: (selector: string) => selector.includes(".dom-widget") ? {} : null };
    expect(shouldBlockMenu(canvas, canvas)).toBe(true);
    expect(shouldBlockMenu(widget, canvas)).toBe(false);
  });

  it("LiteGraph 内部结构右键入口也按 widget 坐标分流", () => {
    const lockSrc = SRC.match(/function lockCanvas\(\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    const callSrc = SRC.match(/function callCanvasContextMenu\(original, node, event\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    const calls: unknown[] = [];
    const canvas = {
      processContextMenu: (_node: unknown, event: unknown) => calls.push(event),
    };
    const lock = new Function("app", "sharedCanvasList", "isCanvasWidgetAtClient", "callCanvasContextMenu", "LiteGraph", `${callSrc}\n${lockSrc}; return lockCanvas;`)(
      { canvas },
      () => [canvas],
      (event: { clientX: number }) => event.clientX === 1,
      (original: Function, node: unknown, event: unknown) => original(node, event),
      { ContextMenu: function () {} },
    );
    lock();
    canvas.processContextMenu(null, { clientX: 0 });
    canvas.processContextMenu({ type: "Power Lora Loader (rgthree)" }, { clientX: 1 });
    expect(calls).toEqual([{ clientX: 1 }]);
  });

  it("自定义 slot 菜单放行，扩展随后无效的结构菜单兜底被忽略", () => {
    const fnSrc = SRC.match(/function callCanvasContextMenu\(original, node, event\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    const created: unknown[] = [];
    const originalMenu = function (this: unknown, values: unknown, options: unknown) {
      created.push({ values, options });
    };
    const LiteGraph = { ContextMenu: originalMenu as unknown as new (values: unknown, options: unknown) => unknown };
    const call = new Function("LiteGraph", `${fnSrc}; return callCanvasContextMenu;`)(LiteGraph);
    const node = {};
    const event = { type: "pointerdown" };
    call((n: unknown, e: unknown) => {
      expect([n, e]).toEqual([node, event]);
      new LiteGraph.ContextMenu([{ content: "Toggle Off" }], { title: "LORA WIDGET" });
      new LiteGraph.ContextMenu(undefined, undefined);
    }, node, event);
    expect(created).toEqual([{ values: [{ content: "Toggle Off" }], options: { title: "LORA WIDGET" } }]);
    expect(LiteGraph.ContextMenu).toBe(originalMenu);
  });

  it("Aaalice 的 popover、context menu 与 dialog 都进入弹层白名单", () => {
    expect(SRC).toContain('".aa-ui-popover"');
    expect(SRC).toContain('".aa-ui-context-menu"');
    expect(SRC).toContain('".aa-ui-dialog-backdrop"');
  });

  it("LoRA Manager 的 body 级 Quick Picker 不被画布隔离隐藏", () => {
    expect(SRC).toContain('".lm-popover"');
  });
});

describe("laf_lock 隔离显隐所有权", () => {
  const promoteSrc = SRC.match(/function promotePopup\(el\) \{[\s\S]*?\n\}/)?.[0] ?? "";
  const hideSrc = SRC.match(/function hideEl\(el\) \{[\s\S]*?\n\}/)?.[0] ?? "";
  const makeStyle = (display: string, priority = "") => {
    const values = new Map<string, string>([[ "display", display ]]);
    const priorities = new Map<string, string>([[ "display", priority ]]);
    return {
      getPropertyValue: (name: string) => values.get(name) || "",
      getPropertyPriority: (name: string) => priorities.get(name) || "",
      setProperty: (name: string, value: string, nextPriority = "") => {
        values.set(name, value);
        priorities.set(name, nextPriority);
      },
      removeProperty: (name: string) => { values.delete(name); priorities.delete(name); },
    };
  };

  it("弹层提权不抹掉控件自主维护的 display:none", () => {
    const style = makeStyle("none");
    const promote = new Function("POPUP_Z", `${promoteSrc}; return promotePopup;`)("2147483400");
    promote({ style });
    expect(style.getPropertyValue("display")).toBe("none");
  });

  it("只恢复由画布隔离写入的 display，并保留原优先级", () => {
    const style = makeStyle("flex", "important");
    const element = { tagName: "DIV", id: "", style };
    const hide = new Function("isPopupLayer", `${hideSrc}; return hideEl;`)(() => false);
    const promote = new Function("POPUP_Z", `${promoteSrc}; return promotePopup;`)("2147483400");
    hide(element);
    expect(style.getPropertyValue("display")).toBe("none");
    expect(style.getPropertyPriority("display")).toBe("important");
    promote(element);
    expect(style.getPropertyValue("display")).toBe("flex");
    expect(style.getPropertyPriority("display")).toBe("important");
  });
});

describe("laf_lock 共享视口滚轮", () => {
  it("普通滚轮仍锁画布，Ctrl/Meta 滚轮交给浏览器缩放", () => {
    const fnSrc = SRC.match(/function lockSharedViewport\(\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    let wheel: ((event: Record<string, unknown>) => void) | undefined;
    const element = { addEventListener: (type: string, listener: (event: Record<string, unknown>) => void) => {
      if (type === "wheel") wheel = listener;
    } };
    const canvas = { canvas: element };
    const lock = new Function("loadedShared", "sharedCanvasList", "isCanvasWidgetAtClient", `${fnSrc}; return lockSharedViewport;`)(
      true, () => [canvas], () => false,
    );
    lock();
    expect(wheel).toBeTypeOf("function");
    const run = (ctrlKey: boolean, metaKey: boolean) => {
      const event = { ctrlKey, metaKey, preventDefault: vi.fn(), stopImmediatePropagation: vi.fn() };
      wheel!(event);
      return event;
    };
    expect(run(false, false).preventDefault).toHaveBeenCalledOnce();
    expect(run(true, false).preventDefault).not.toHaveBeenCalled();
    expect(run(true, false).stopImmediatePropagation).toHaveBeenCalledOnce();
    expect(run(false, true).preventDefault).not.toHaveBeenCalled();
    expect(run(false, true).stopImmediatePropagation).toHaveBeenCalledOnce();
  });
});

describe("laf_lock 单画布完整拓扑合同", () => {
  it("载图等待 ComfyUI 注册 canvasStore，避免启动期 getCanvas 竞态", async () => {
    const fnSrc = SRC.match(/async function waitForCanvasStore\(\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    expect(fnSrc).toContain("window.app !== app");
    expect(SRC).toMatch(/applyLoadRunning = true;\s*try \{\s*await waitForCanvasStore\(\);/);
    vi.useFakeTimers();
    try {
      const app = {};
      const window: { app?: unknown } = {};
      const wait = new Function("window", "app", `${fnSrc}; return waitForCanvasStore;`)(window, app);
      let ready = false;
      const pending = wait().then(() => { ready = true; });
      await vi.advanceTimersByTimeAsync(16);
      expect(ready).toBe(false);
      window.app = app;
      await vi.advanceTimersByTimeAsync(16);
      await pending;
      expect(ready).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("共享模式只渲染所选节点，不调用会删节点断线的 keepOnly", () => {
    const apply = SRC.slice(SRC.indexOf("async function applyLoad"), SRC.indexOf("// 测量单节点真实尺寸"));
    expect(apply).toContain("if (shared)");
    expect(apply).toMatch(/if \(shared\) arrangeSelectedNodes\(exposedIds\);\s*else keepOnly\(exposedIds\);/);
    expect(apply).toContain("arrangeSelectedNodes(loadedExposedIds)");
    expect(apply).not.toContain("fitAll(loadedExposedIds)");
    expect(SRC).toContain('toParent("shared_layout", { mode: "stacked", width, height, frames, missingIds })');
    expect(SRC).toContain("new Ctor(el, app.graph, { skip_render: true, skip_events: false })");
    expect(SRC).toContain("canvas.links_render_mode = LiteGraph.HIDDEN_LINK");
    expect(SRC).not.toContain("n.pos = [x / scale");
  });

  it("多框 top 必须压过 ComfyUI 的 inset important，secondary canvas 不抢主画布", () => {
    const prepare = SRC.slice(SRC.indexOf("function prepareSharedCanvas"), SRC.indexOf("function arrangeSelectedNodes"));
    const arrange = SRC.slice(SRC.indexOf("function arrangeSelectedNodes"), SRC.indexOf("function positionSharedDomWidgets"));
    expect(prepare).toContain('el.style.setProperty("top", `${y}px`, "important")');
    expect(arrange).toContain('container.style.setProperty("height", `${height}px`, "important")');
    expect(arrange).toContain("app.graph.attachCanvas(primary)");
  });

  it("节点解析失败不静默丢弃：回传 missingIds", () => {
    const arrange = SRC.slice(SRC.indexOf("function arrangeSelectedNodes"), SRC.indexOf("function positionSharedDomWidgets"));
    // 根因锁：不能再静默 filter(Boolean) 丢掉解析失败的节点，否则 frames 少于所选数 → 前端整份拒收 → 空画布
    expect(arrange).toContain("missingIds");
    expect(arrange).not.toMatch(/getNodeById\(Number\(id\)\)\)\.filter\(Boolean\)/);
    expect(arrange).toContain("toParent(\"shared_layout\"");
  });

  it("共享模式按所属画布补全 DOM widget 尺寸，并提升隔离宿主层避免被副画布盖住", () => {
    const fnSrc = SRC.match(/function positionSharedDomWidgets\(\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    const properties = new Map<string, string>();
    const hostProperties = new Map<string, string>();
    const style = {
      setProperty: (name: string, value: string, priority = "") => properties.set(name, priority ? `${value} !${priority}` : value),
      removeProperty: (name: string) => properties.delete(name),
    };
    const hostStyle = {
      setProperty: (name: string, value: string, priority = "") => hostProperties.set(name, priority ? `${value} !${priority}` : value),
    };
    const host = { style: hostStyle, getAttribute: () => "" };
    const element = { style, parentElement: host, closest: () => element };
    const node = { id: 2, pos: [100, 50], size: [440, 680], widgets: [{ element, margin: 10, y: 20, computedHeight: 100 }] };
    const canvas = { canvas: { getBoundingClientRect: () => ({ left: 30, top: 60 }) }, ds: { offset: [5, 10], scale: 2 } };
    const position = new Function(
      "loadedShared", "loadedExposedIds", "sharedCanvasList", "app", "document", "POPUP_Z",
      fnSrc + "; return positionSharedDomWidgets;",
    )(true, ["2"], () => [canvas], { graph: { getNodeById: () => node } }, { body: {}, querySelectorAll: () => [] }, "2147483400");
    position();
    expect(properties.get("width")).toBe("420px !important");
    expect(properties.get("height")).toBe("80px !important");
    expect(properties.get("transform")).toBe("scale(2) !important");
    expect(hostProperties.get("position")).toBe("relative !important");
    expect(hostProperties.get("z-index")).toBe("2147483400 !important");
  });

  it("共享模式守护与原生转换校验完整图签名，而非只校验所选子集", () => {
    expect(SRC).toMatch(/function sigFromWorkflow\(workflow, exposedIds, shared = false\)/);
    expect(SRC).toMatch(/sigFromWorkflow\(loadedWorkflow, loadedExposedIds, loadedShared\)/);
  });
});

describe("laf_lock postMessage 载荷边界", () => {
  it("自定义节点返回 Vue reactive proxy 时仍能回传原生 API 图", () => {
    const fnSrc = SRC.match(/function toParent\(type, payload\) \{[\s\S]*?\n\}/)?.[0] ?? "";
    const postMessage = vi.fn((message: unknown) => structuredClone(message));
    const toParent = new Function("window", `${fnSrc}; return toParent;`)({
      parent: { postMessage },
    });
    const output = { "1": { inputs: { text: "ok" } } };
    expect(() => toParent("api_prompt", { ok: true, output: new Proxy(output, {}) })).not.toThrow();
    expect(postMessage).toHaveBeenCalledWith({
      source: "laf_lock", type: "api_prompt", payload: { ok: true, output },
    }, "*");
  });
});

// ComfyUI 0.42 的前端会在扩展模块执行前用 Vue Router 把地址改成 "/#<clientId>"，
// location.search 里的 laf_lock/laf_full 就此消失 → 扩展判定为非受控模式，父页永远收不到 ready
// （画布空白、N:0、无报错）。这里把判定函数抠出来真跑一遍，钉住「按导航条目初始 URL 判定」这条。
describe("laf_lock 模式判定", () => {
  const fnSrc = SRC.match(/function initialSearch\(\) \{[\s\S]*?\n\}/)?.[0] ?? "";
  const resolveSearch = (navName: string | null, curSearch: string, navThrows = false): string => {
    const performance = {
      getEntriesByType: () => {
        if (navThrows) throw new Error("no navigation timing");
        return navName === null ? [] : [{ name: navName }];
      },
    };
    return new Function("performance", "location", `${fnSrc}; return initialSearch;`)(
      performance,
      { search: curSearch },
    )();
  };

  it("能从源码里找到 initialSearch", () => {
    expect(fnSrc).toContain("getEntriesByType");
  });

  it("当前地址被改写成 /#clientId 时，仍按导航条目里的初始 URL 认出锁定模式", () => {
    expect(resolveSearch("http://127.0.0.1:8188/?laf_lock=1", "")).toBe("?laf_lock=1");
    expect(resolveSearch("http://127.0.0.1:8188/?laf_full=1", "")).toBe("?laf_full=1");
  });

  it("没有导航条目或读不到时退回 location.search", () => {
    expect(resolveSearch(null, "?laf_lock=1")).toBe("?laf_lock=1");
    expect(resolveSearch(null, "?laf_lock=1", true)).toBe("?laf_lock=1");
  });

  it("判定后 LOCK/FULL 都从解析结果取值，不再直接用 location.search 构造参数", () => {
    expect(SRC).toMatch(/new URLSearchParams\(initialSearch\(\)\)/);
    expect(SRC).not.toMatch(/new URLSearchParams\(location\.search\)/);
  });
});

// 临时取证：嵌入式画布在真实 WebView2 里 boot 卡点定位。父页面靠这些心跳判断
// 「应用根本没跑（无心跳）/ 跑到某阶段卡住 / chunk 预载失败」，而不是只看到笼统的加载超时。
// 这里钉住心跳存在 + 早期错误捕获 + 不破坏红线 #13（先堵写再清存储）的顺序。
describe("laf_lock 启动取证心跳", () => {
  it("有 boot 心跳原语，且经 toParent(\"boot\") 回传父页", () => {
    expect(SRC).toContain("function boot(");
    expect(SRC).toContain('toParent("boot"');
  });

  it("模块一执行就报 module:loaded（区分『扩展没跑』与『setup 卡住』）", () => {
    expect(SRC).toContain('boot("module:loaded")');
  });

  it("捕获 vite:preloadError / 早期错误（chunk 预载失败是关键信号）", () => {
    expect(SRC).toContain('window.addEventListener("vite:preloadError"');
    expect(SRC).toContain('window.addEventListener("unhandledrejection"');
  });

  it("LOCK setup 各阶段都有心跳，且 ready 前最后一步是 canvas:locked", () => {
    for (const stage of [
      "setup:start", "persist:blocked", "storage:clearing",
      "storage:cleared", "guards:installed", "listener:attached", "canvas:locked",
    ]) {
      expect(SRC).toContain(`boot("${stage}")`);
    }
    const lock = SRC.slice(SRC.indexOf("if (LOCK) {"), SRC.indexOf("// 载入工作流"));
    // LOCK 段里有两处 toParent("ready")：ping_ready 补回在前、setup 收尾在后。
    // canvas:locked 必须早于 setup 收尾那一处（用 lastIndexOf 定位），不是补回那处。
    expect(lock.indexOf('boot("canvas:locked")')).toBeLessThan(lock.lastIndexOf('toParent("ready"'));
  });

  it("红线 #13 不被取证心跳破坏：先 installPersistenceBlocker 再 clearComfyStorage", () => {
    const lock = SRC.slice(SRC.indexOf("if (LOCK) {"), SRC.indexOf("// 载入工作流"));
    const blockAt = lock.indexOf("installPersistenceBlocker();");
    const clearAt = lock.indexOf("await clearComfyStorage();");
    expect(blockAt).toBeGreaterThan(-1);
    expect(blockAt).toBeLessThan(clearAt);
    // 心跳顺序与真实步骤一致：堵写 → 清存储中 → 清完
    expect(lock.indexOf('boot("persist:blocked")')).toBeLessThan(lock.indexOf('boot("storage:clearing")'));
    expect(lock.indexOf('boot("storage:clearing")')).toBeLessThan(lock.indexOf('boot("storage:cleared")'));
  });
});
