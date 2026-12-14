import { expect, test } from "@playwright/test";
import { writeFile } from "node:fs/promises";

test("受控共享画布只取本图节点 schema，不再触发全量枚举", async ({ page }) => {
  test.setTimeout(90_000);
  const started = Date.now();
  const requests: Array<Record<string, unknown>> = [];
  const index = new Map<object, number>();
  page.on("request", (request) => {
    if (!request.url().includes("127.0.0.1:8188")) return;
    index.set(request, requests.length);
    requests.push({ path: new URL(request.url()).pathname, method: request.method(), startMs: Date.now() - started });
  });
  page.on("response", (response) => {
    const at = index.get(response.request());
    if (at === undefined) return;
    requests[at].status = response.status();
    requests[at].headersMs = Date.now() - started;
  });
  page.on("requestfailed", (request) => {
    const at = index.get(request);
    if (at === undefined) return;
    requests[at].failure = request.failure()?.errorText;
    requests[at].failedMs = Date.now() - started;
  });
  await page.route("**/api/workflows/templates/shared-canvas-e2e/raw", (route) => route.fulfill({ json: {
    workflow: {
      last_node_id: 3, last_link_id: 0,
      nodes: [
        { id: 1, type: "EmptyLatentImage", pos: [0, 0], size: [280, 120], flags: {}, order: 0, mode: 0, properties: {}, inputs: [], outputs: [], widgets_values: [512, 512, 1] },
        { id: 2, type: "Note", pos: [0, 240], size: [280, 120], flags: {}, order: 1, mode: 0, properties: {}, widgets_values: ["fixture"] },
        { id: 3, type: "Reroute", pos: [360, 0], size: [80, 40], flags: {}, order: 2, mode: 0, properties: {}, inputs: [], outputs: [] },
      ],
      links: [], groups: [], config: {}, extra: {}, version: 0.4,
    },
    exposed_ids: ["1"],
  } }));
  await page.route("**/api/comfyui/status?*", (route) => route.fulfill({ json: { running: true, managed: false } }));
  await page.route("**/api/loras/", (route) => route.fulfill({ json: { items: [] } }));
  let readyMs = -1;
  try {
    await page.goto("/e2e-manual/workflow-shared-canvas.html");
    const frameUrl = await page.locator("iframe").getAttribute("src");
    expect(frameUrl).toContain("laf_type=EmptyLatentImage");
    await expect(page.getByRole("button", { name: "选择完毕" })).toBeEnabled({ timeout: 60_000 });
    readyMs = Date.now() - started;
    const fullRequests = requests.filter((r) => r.path === "/api/object_info");
    const typedRequests = requests.filter((r) => r.path === "/api/object_info/EmptyLatentImage");
    expect(fullRequests).toEqual([]);
    expect(typedRequests.length).toBeGreaterThan(0);
    expect(typedRequests.every((r) => r.status === 200)).toBe(true);
    for (const type of ["Note", "Reroute"]) {
      expect(requests.filter((r) => r.path === `/api/object_info/${type}`)).toHaveLength(1);
    }
    await page.screenshot({ path: "../_tmp/workflow-load-perf/scoped-ready.png" });
  } finally {
    await writeFile("../_tmp/workflow-load-perf/scoped-timings.json", JSON.stringify({ readyMs, requests }, null, 2));
  }
});
