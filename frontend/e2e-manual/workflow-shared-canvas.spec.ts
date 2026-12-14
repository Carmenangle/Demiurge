import { expect, test, type Page } from "@playwright/test";

const fixture = {
  workflow: {
    last_node_id: 3,
    last_link_id: 2,
    nodes: [
      { id: 1, type: "ResolutionPreset", pos: [0, 0], size: [320, 270], flags: {}, order: 0, mode: 0, properties: {} },
      {
        id: 2, type: "Power Lora Loader (rgthree)", pos: [420, 0], size: [360, 300], flags: {}, order: 1, mode: 0,
        properties: {}, widgets_values: [{ lora: "__e2e_nonexistent__.safetensors", strength: 1, clipStrength: 1, on: true }],
      },
      {
        id: 3, type: "EmptyLatentImage", pos: [840, 0], size: [280, 120], flags: {}, order: 2, mode: 0,
        inputs: [
          { name: "width", type: "INT", link: 1 },
          { name: "height", type: "INT", link: 2 },
          { name: "batch_size", type: "INT", link: null, widget: { name: "batch_size" } },
        ],
        outputs: [], properties: {}, widgets_values: [512, 512, 1],
      },
    ],
    links: [[1, 1, 0, 3, 0, "INT"], [2, 1, 1, 3, 1, "INT"]],
    groups: [], config: {}, extra: {}, version: 0.4,
  },
  exposed_ids: ["1", "2", "3"],
};

async function readyFrame(page: Page, data: unknown = fixture) {
  await page.route("**/api/workflows/templates/shared-canvas-e2e/raw", (route) => route.fulfill({ json: data }));
  await page.route("**/api/comfyui/status?*", (route) => route.fulfill({ json: { running: true, managed: false } }));
  await page.route("**/api/loras/", (route) => route.fulfill({ json: { items: [] } }));
  await page.route("**/aaalice/krita/status", (route) => route.fulfill({ json: { installed: true, enabled: true, online: false, document: null, protocol_compatible: true } }));
  await page.goto("/e2e-manual/workflow-shared-canvas.html");
  const submit = page.getByRole("button", { name: "选择完毕" });
  await expect(submit).toBeEnabled({ timeout: 180_000 });
  const frame = page.frameLocator('iframe[title="所选节点工作流画布"]');
  await expect(frame.locator("canvas[data-laf-node-id]")).toHaveCount(3);
  await expect(frame.locator(".aa-resolution-preset")).toBeVisible();
  await expect(frame.locator("canvas").first()).toBeVisible();
  await expect(page.locator("[data-node-viewport]")).toHaveCount(3);
  return { frame, submit };
}

test.setTimeout(240_000);

async function widgetPoint(page: Page, widgetName: string) {
  const frame = page.frames().find((candidate) => candidate.url().includes("laf_lock"));
  if (!frame) throw new Error("missing shared ComfyUI frame");
  await frame.locator('canvas[data-laf-node-id="2"]').scrollIntoViewIfNeeded();
  const frameBox = await page.locator('iframe[title="所选节点工作流画布"]').boundingBox();
  expect(frameBox).not.toBeNull();
  const point = await frame.evaluate((name) => {
    const app = (globalThis as any).app;
    const node = app.graph.getNodeById(2);
    const canvas = document.querySelector('canvas[data-laf-node-id="2"]').__laf_canvas_instance;
    const widget = node.widgets.find((candidate: any) => candidate.name === name);
    if (!widget) throw new Error(`missing widget ${name}`);
    const rect = canvas.canvas.getBoundingClientRect();
    return {
      x: rect.left + (node.pos[0] + canvas.ds.offset[0] + 24) * canvas.ds.scale,
      y: rect.top + (node.pos[1] + canvas.ds.offset[1] + widget.last_y + widget.height / 2) * canvas.ds.scale,
    };
  }, widgetName);
  await page.evaluate((targetY) => window.scrollBy(0, targetY - window.innerHeight / 2), frameBox!.y + point.y);
  const visibleFrameBox = await page.locator('iframe[title="所选节点工作流画布"]').boundingBox();
  expect(visibleFrameBox).not.toBeNull();
  return { x: visibleFrameBox!.x + point.x, y: visibleFrameBox!.y + point.y };
}

async function sharedDomPoint(page: Page, selector: string, nodeId: number) {
  const frame = page.frames().find((candidate) => candidate.url().includes("laf_lock"));
  if (!frame) throw new Error("missing shared ComfyUI frame");
  await frame.locator(`canvas[data-laf-node-id="${nodeId}"]`).scrollIntoViewIfNeeded();
  const frameBox = await page.locator('iframe[title="所选节点工作流画布"]').boundingBox();
  expect(frameBox).not.toBeNull();
  const point = await frame.locator(selector).evaluate((element) => {
    const rect = element.getBoundingClientRect();
    return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
  });
  await page.evaluate((targetY) => window.scrollBy(0, targetY - window.innerHeight / 2), frameBox!.y + point.y);
  const visibleFrameBox = await page.locator('iframe[title="所选节点工作流画布"]').boundingBox();
  expect(visibleFrameBox).not.toBeNull();
  return { x: visibleFrameBox!.x + point.x, y: visibleFrameBox!.y + point.y };
}

async function nodeCanvasBox(page: Page, frame: ReturnType<Page["frameLocator"]>, id: number) {
  const canvasBox = await frame.locator(`canvas[data-laf-node-id="${id}"]`).boundingBox();
  const iframeBox = await page.locator('iframe[title="所选节点工作流画布"]').boundingBox();
  expect(canvasBox).not.toBeNull();
  expect(iframeBox).not.toBeNull();
  return { x: iframeBox!.x + canvasBox!.x, y: iframeBox!.y + canvasBox!.y, width: canvasBox!.width, height: canvasBox!.height };
}

const customWidgetFixture = {
  workflow: {
    last_node_id: 4,
    last_link_id: 0,
    nodes: [
      { id: 1, type: "PrimitiveStringMultiline", pos: [0, 0], size: [740, 510], flags: {}, order: 0, mode: 0, properties: {}, widgets_values: [""] },
      { id: 2, type: "ResolutionPreset", pos: [840, 0], size: [380, 470], flags: {}, order: 1, mode: 0, properties: {}, widgets_values: [null] },
      {
        id: 3, type: "Lora Loader (LoraManager)", pos: [1300, 0], size: [440, 680], flags: {}, order: 2, mode: 0,
        properties: {}, widgets_values: [{ version: 1, textWidgetName: "text" }, "", []],
      },
      {
        id: 4, type: "FetchFromKrita", pos: [1780, 0], size: [330, 240], flags: {}, order: 3, mode: 0,
        inputs: [], outputs: [{ name: "Image", type: "IMAGE" }, { name: "Mask", type: "MASK" }, { name: "Metadata", type: "METADATA" }],
        properties: {}, widgets_values: [""],
      },
    ],
    links: [], groups: [], config: {}, extra: {}, version: 0.4,
  },
  exposed_ids: ["1", "2", "3"],
};

test("自定义 DOM widget 在共享多画布中保持真实尺寸和可见控件", async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.stack || error.message));
  const { frame } = await readyFrame(page, customWidgetFixture);
  const widgets = await frame.locator("body").evaluate((body) => {
    const app = (body.ownerDocument.defaultView as any).app;
    return [1, 2, 3].flatMap((id) => {
      const node = app.graph.getNodeById(id);
      return (node.widgets || [])
        .map((widget: any) => widget.element?.closest?.(".dom-widget"))
        .filter(Boolean)
        .map((element: HTMLElement) => {
          const rect = element.getBoundingClientRect();
          const control = element.querySelector("input,textarea,select,button,[role=button]") as HTMLElement | null;
          const controlRect = control?.getBoundingClientRect();
          const ownerRect = element.ownerDocument.querySelector(
            `canvas[data-laf-node-id="${node.id}"]`,
          )?.getBoundingClientRect();
          const x = controlRect ? controlRect.x + controlRect.width / 2 : 0;
          const y = controlRect ? controlRect.y + controlRect.height / 2 : 0;
          const hit = controlRect ? element.ownerDocument.elementFromPoint(x, y) : null;
          return {
            width: rect.width,
            height: rect.height,
            controlVisible: Boolean(control && control.getBoundingClientRect().width > 0 && control.getBoundingClientRect().height > 0),
            controlInsideFrame: Boolean(
              controlRect && ownerRect &&
              x >= ownerRect.left && x <= ownerRect.right &&
              y >= ownerRect.top && y <= ownerRect.bottom,
            ),
            controlReceivesPointer: Boolean(control && hit && (control === hit || control.contains(hit))),
          };
        });
    });
  });
  expect(widgets.length).toBeGreaterThanOrEqual(4);
  for (const widget of widgets) {
    expect(widget.width).toBeGreaterThan(10);
    expect(widget.height).toBeGreaterThan(10);
    expect(widget.controlVisible).toBe(true);
    expect(widget.controlInsideFrame).toBe(true);
    expect(widget.controlReceivesPointer).toBe(true);
  }
  const hiddenKritaDisplay = await frame.locator("body").evaluate(async (body) => {
    const widget = body.querySelector(".aa-krita")?.closest(".dom-widget") as HTMLElement | null;
    if (!widget) throw new Error("missing unselected Krita widget");
    if (widget.style.display !== "none") throw new Error("unselected Krita widget should start hidden");
    const mutation = document.createElement("span");
    body.append(mutation);
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await new Promise((resolve) => requestAnimationFrame(resolve));
    const display = widget.style.display;
    mutation.remove();
    return display;
  });
  expect(hiddenKritaDisplay).toBe("none");
  await frame.locator(".aa-resolution-preset-trigger").click();
  await expect(frame.locator(".aa-resolution-preset-popover")).toBeVisible();
  await frame.locator("body").press("Escape");
  const width = frame.locator(".aa-resolution-number-input").first();
  await width.fill("640");
  await width.press("Enter");
  await expect.poll(() => frame.locator("body").evaluate((body) =>
    (body.ownerDocument.defaultView as any).app.graph.getNodeById(2).properties.resolutionPresetState.width,
  )).toBe(640);

  const addLora = await sharedDomPoint(page, ".lm-lora-add-button", 3);
  await page.mouse.click(addLora.x, addLora.y);
  const loraPanel = frame.locator(".lm-quick-panel");
  await expect(loraPanel).toBeVisible();
  await expect(loraPanel.getByText("Quick Pick · LoRA", { exact: true })).toBeVisible();
  await frame.locator("body").press("Escape");
  await expect(loraPanel).toHaveCount(0);

  await page.screenshot({ path: testInfo.outputPath("shared-canvas-custom-widgets.png"), fullPage: true });
  expect(errors).toEqual([]);
});

test("单画布同时展示并保留全部所选节点，调整后无重载抓参", async ({ page }, testInfo) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.stack || error.message));
  const { frame, submit } = await readyFrame(page);
  await expect(page.locator('iframe[id^="laf-workflow-"]')).toHaveCount(1);
  const hostBox = await page.locator(".workflow-node-viewports").boundingBox();
  expect(hostBox).not.toBeNull();
  const visualFrames = await page.locator("[data-node-viewport]").evaluateAll((elements) =>
    elements.map((element) => {
      const rect = element.getBoundingClientRect();
      return { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
    }),
  );
  for (const visualFrame of visualFrames) {
    expect(visualFrame.width).toBeCloseTo(hostBox!.width, 0);
  }
  for (let index = 1; index < visualFrames.length; index += 1) {
    expect(visualFrames[index].y).toBeGreaterThanOrEqual(visualFrames[index - 1].y + visualFrames[index - 1].height + 12);
  }

  const graph = await frame.locator("body").evaluate((body) => {
    const app = (body.ownerDocument.defaultView as any).app;
    const canvases = [1, 2, 3].map((id) => {
      const el = document.querySelector(`canvas[data-laf-node-id="${id}"]`) as any;
      const canvas = el.__laf_canvas_instance;
      const rect = el.getBoundingClientRect();
      const node = app.graph.getNodeById(id);
      const ds = canvas.ds;
      return {
        id,
        canvas: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
        box: {
          x: (node.pos[0] + ds.offset[0]) * ds.scale,
          y: (node.pos[1] - 30 + ds.offset[1]) * ds.scale,
          w: node.size[0] * ds.scale,
          h: (Number(node.computedHeight || node.size[1]) + 30) * ds.scale,
        },
        ratio: (Number(node.computedHeight || node.size[1]) + 30) / node.size[0],
        visibleIds: (canvas.visible_nodes || []).map((entry: any) => String(entry.id)),
      };
    });
    return {
      count: app.graph._nodes.length,
      links: Object.keys(app.graph.links).length,
      canvases,
      resolution: app.graph.getNodeById(1).properties.resolutionPresetState,
    };
  });
  expect(graph.count).toBe(3);
  expect(graph.links).toBe(2);
  for (const entry of graph.canvases) {
    expect(entry.visibleIds).toEqual([String(entry.id)]);
    const viewport = await page.locator(`[data-node-viewport="${entry.id}"]`).evaluate((element) => {
      const style = (element as HTMLElement).style;
      return { y: parseFloat(style.top), w: parseFloat(style.width), h: parseFloat(style.height) };
    });
    expect(entry.canvas.y).toBeCloseTo(viewport.y, 0);
    expect(entry.canvas.width).toBeCloseTo(hostBox!.width, 0);
    expect(entry.canvas.height).toBeCloseTo(viewport.h, 0);
    expect(entry.canvas.height / entry.canvas.width).toBeCloseTo(entry.ratio, 2);
    expect(entry.box.x).toBeGreaterThanOrEqual(0);
    expect(entry.box.y).toBeGreaterThanOrEqual(0);
    expect(entry.box.x + entry.box.w).toBeLessThanOrEqual(entry.canvas.width + 1);
    expect(entry.box.y + entry.box.h).toBeLessThanOrEqual(entry.canvas.height + 1);
  }

  const canvasState = () => frame.locator("body").evaluate((body) =>
    [1, 2, 3].map((id) => {
      const canvas = (document.querySelector(`canvas[data-laf-node-id="${id}"]`) as any).__laf_canvas_instance;
      return { id, scale: canvas.ds.scale, offset: [...canvas.ds.offset] };
    }),
  );
  const beforeViewportActions = await canvasState();
  const wheelCancellation = await frame.locator('canvas[data-laf-node-id="1"]').evaluate((canvas) => {
    const dispatch = (ctrlKey: boolean, metaKey: boolean) => {
      const event = new WheelEvent("wheel", { bubbles: true, cancelable: true, deltaY: -240, ctrlKey, metaKey });
      canvas.dispatchEvent(event);
      return event.defaultPrevented;
    };
    return { normal: dispatch(false, false), ctrl: dispatch(true, false), meta: dispatch(false, true) };
  });
  expect(wheelCancellation).toEqual({ normal: true, ctrl: false, meta: false });
  for (const id of [1, 2, 3]) {
    const canvasBox = await nodeCanvasBox(page, frame, id);
    await page.mouse.move(canvasBox.x + 8, canvasBox.y + 8);
    await page.mouse.down();
    await page.mouse.move(canvasBox.x + 80, canvasBox.y + 48, { steps: 6 });
    await page.mouse.up();
    await page.mouse.wheel(0, -480);
  }
  await expect.poll(canvasState).toEqual(beforeViewportActions);

  await frame.locator(".aa-resolution-preset-trigger").click();
  await expect(frame.locator(".aa-resolution-preset-popover")).toBeVisible();
  await frame.locator("body").press("Escape");
  const width = frame.locator(".aa-resolution-number-input").first();
  await width.fill("768");
  await width.press("Enter");
  await expect.poll(() => frame.locator("body").evaluate((body) =>
    (body.ownerDocument.defaultView as any).app.graph.getNodeById(1).properties.resolutionPresetState.width,
  )).toBe(768);
  const height = frame.locator(".aa-resolution-number-input").nth(1);
  await height.fill("512");
  await height.press("Enter");
  await expect.poll(() => frame.locator("body").evaluate((body) =>
    (body.ownerDocument.defaultView as any).app.graph.getNodeById(1).properties.resolutionPresetState.height,
  )).toBe(512);

  for (const id of [1, 2, 3]) {
    const canvasBox = await nodeCanvasBox(page, frame, id);
    await page.mouse.click(canvasBox.x + 8, canvasBox.y + 8, { button: "right" });
    await expect(frame.locator(".litecontextmenu")).toHaveCount(0);
  }

  const addLora = await widgetPoint(page, "➕ Add Lora");
  await page.mouse.click(addLora.x, addLora.y);
  const chooser = frame.locator(".litecontextmenu");
  await expect(chooser).toBeVisible();
  await expect(chooser.getByText("Choose a lora", { exact: true })).toBeVisible();
  expect(await chooser.locator(".litemenu-entry").count()).toBeGreaterThan(0);
  await frame.locator("body").press("Escape");

  const loraRow = await widgetPoint(page, "lora_1");
  await page.mouse.click(loraRow.x, loraRow.y, { button: "right" });
  const menu = frame.locator(".litecontextmenu");
  await expect(menu).toBeVisible();
  await expect(menu.getByText(/Toggle On|Toggle Off/)).toBeVisible();
  await frame.locator("body").press("Escape");

  const iframe = page.locator('iframe[id^="laf-workflow-"]');
  const identity = await iframe.evaluate((element) => {
    (window as any).__sharedFrameIdentity = element;
    return element.id;
  });
  await submit.click();
  await expect.poll(() => page.evaluate(() => Boolean((window as any).__sharedCapture))).toBe(true);
  expect(await iframe.evaluate((element) => element === (window as any).__sharedFrameIdentity)).toBe(true);
  expect(await iframe.getAttribute("id")).toBe(identity);

  const capture = await page.evaluate(() => (window as any).__sharedCapture);
  expect(capture.draft.nodes).toHaveLength(3);
  expect(capture.draft.links).toHaveLength(2);
  expect(capture.graph["1"].class_type).toBe("ResolutionPreset");
  const resolution = JSON.parse(capture.graph["1"].inputs.resolution_json);
  expect(resolution.width).toBe(768);
  expect(resolution.height).toBe(512);
  expect(capture.graph["3"].inputs.width).toEqual(["1", 0]);
  expect(capture.graph["3"].inputs.height).toEqual(["1", 1]);
  await page.screenshot({ path: testInfo.outputPath("shared-canvas-captured.png"), fullPage: true });
  expect(errors).toEqual([]);
});
