import { expect, test, type Page } from "@playwright/test";

// V1.3 视频槽全链路：独立文件（不带文件级 beforeEach 的 addInitScript，
// 避免 Playwright 的 LIFO 注册顺序导致图片 pending 覆盖视频 pending）。
async function selectWork(page: Page) {
  const pickers = page.locator(".repo-picker select");
  await pickers.nth(0).selectOption("library");
  await pickers.nth(1).selectOption("work");
  await expect(page.locator('[data-message-id="assistant-scene"]')).toBeVisible();
}

test("新客户端从后端接管视频，在原消息回填", async ({ page }) => {
  const executionUrl = "http://127.0.0.1:28188";
  const watched: string[] = [];
  await page.route(/\/api\/comfyui\/pending\?thread_id=work(?:&|$)/, (route) => route.fulfill({
    json: { items: [{
      prompt_id: "mock-video-prompt", thread_id: "work", kind: "video", created_at: Date.now() / 1000,
      recovery: { comfyuiUrl: executionUrl, outputNodeIds: ["save"],
        target: { messageId: "assistant-scene", slotId: "slot-video" } },
    }] },
    headers: { "access-control-allow-origin": "*" },
  }));
  await page.route("**/api/comfyui/result?**", (route) => {
    const params = new URL(route.request().url()).searchParams;
    if (params.get("prompt_id") === "mock-video-prompt") watched.push(params.get("url") || "");
    return route.continue();
  });
  await page.goto("/#/story");
  expect(await page.evaluate(() => localStorage.getItem("laf_pending_gen_work"))).toBeNull();
  await selectWork(page);
  const message = page.locator('[data-message-id="assistant-scene"]');
  // 视频原位回填：slot-video 变为 <video>，不新增消息、正文保留
  await expect(message.locator('video[src="http://127.0.0.1:18110/mock.mp4"]')).toBeVisible();
  await expect(page.locator('[data-message-id="assistant-scene"]')).toHaveCount(1);
  await expect(message.getByText("这是图片之后的收束段落。")).toBeVisible();
  expect(watched).toEqual([executionUrl]);
});
