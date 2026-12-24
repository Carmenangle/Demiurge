import { expect, test, type Page } from "@playwright/test";

test.use({ isMobile: true, hasTouch: true });

const portrait = { width: 369, height: 777 };
const landscape = { width: 777, height: 332 };
const cors = { "access-control-allow-origin": "*", "access-control-allow-headers": "content-type" };

test("手机编辑收键盘后恢复栏目，重发只保留编辑前的楼层", async ({ page }) => {
  await page.setViewportSize(portrait);
  await page.addInitScript(() => {
    const viewport = window.visualViewport!;
    let occluded = 0;
    Object.defineProperty(viewport, "height", { get: () => innerHeight - occluded });
    window.addEventListener("test-keyboard-resize", (event) => {
      occluded = (event as CustomEvent<number>).detail;
      viewport.dispatchEvent(new Event("resize"));
    });
  });
  const original = [
    { id: "p1", role: "user", text: "保留的上一轮" },
    { id: "p2", role: "assistant", text: "保留的回复" },
    { id: "u1", role: "user", text: "要编辑的原文" },
    { id: "a1", role: "assistant", text: "旧模型回复" },
    { id: "u2", role: "user", text: "编辑点下面的用户消息" },
  ];
  let snapshot = original;
  let rejectSave = true;
  const requests: Array<Record<string, unknown>> = [];
  await page.route("**/api/ai/chat/snapshot?*", (route) =>
    route.fulfill({ json: { items: snapshot }, headers: cors }));
  await page.route("**/api/ai/chat/snapshot/save", async (route) => {
    if (route.request().method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
      return;
    }
    const { messages } = route.request().postDataJSON();
    const truncate = messages.length === 2;
    if (!truncate || !rejectSave) snapshot = messages;
    await route.fulfill({ json: { ok: true, saved: !truncate || !rejectSave }, headers: cors });
  });
  await page.route("**/api/ai/multi-agent", async (route) => {
    if (route.request().method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
      return;
    }
    requests.push(route.request().postDataJSON());
    await route.fulfill({ body: "data: [DONE]\n\n", contentType: "text/event-stream", headers: cors });
  });
  await setupChat(page, "green");
  const fileButton = page.locator(".chat-upload-btn");
  expect(await fileButton.evaluate((button) => {
    const frame = button.getBoundingClientRect();
    const icon = button.querySelector("svg")!.getBoundingClientRect();
    return Math.abs(frame.x + frame.width / 2 - icon.x - icon.width / 2);
  })).toBeLessThanOrEqual(1);
  const chooser = page.waitForEvent("filechooser");
  await fileButton.tap();
  await chooser;
  const floor = page.locator(".msg-user").filter({ hasText: original[2].text });
  await floor.getByRole("button", { name: "展开操作" }).tap();
  await floor.getByRole("button", { name: "编辑此消息" }).tap();
  const input = page.locator(".chat-input-bar textarea");
  const head = page.locator(".chat-view-head");
  await expect(input).toHaveValue(original[2].text);
  await expect(input).toBeFocused();
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("test-keyboard-resize", { detail: 300 })));
  await expect(head).toBeHidden();
  await page.evaluate(() => window.dispatchEvent(new CustomEvent("test-keyboard-resize", { detail: 0 })));
  await expect(head).toBeVisible();
  await expect(input).toBeFocused();
  await input.fill("修改后的问题");
  await page.locator(".chat-send-btn").tap();
  await expect(page.getByText(/保存编辑回退失败/)).toBeVisible();
  await expect(input).toHaveValue("修改后的问题");
  await expect(page.getByText("旧模型回复", { exact: true })).toBeVisible();
  expect(requests).toHaveLength(0);
  rejectSave = false;
  await page.locator(".chat-send-btn").tap();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0]).toMatchObject({
    message: "修改后的问题",
    history: [{ role: "user", content: original[0].text }, { role: "assistant", content: original[1].text }],
  });
  await expect(page.getByText("修改后的问题", { exact: true })).toBeVisible();
  for (const { text } of original.slice(2)) await expect(page.getByText(text, { exact: true })).toHaveCount(0);
});

test("电脑和手机可单独委派审稿且剧情消息不变", async ({ page, browser }) => {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  try {
    for (const target of [page, desktop]) {
      if (target === page) await target.setViewportSize(portrait);
      const story = { id: "story-note", role: "assistant", text: "角色停在门口。" };
      const payloads: Array<Record<string, unknown>> = [];
      await target.route((url) => url.pathname === "/api/agents", (route) =>
        route.fulfill({ json: [{ id: "review", name: "审稿", enabled: true }], headers: cors }));
      await target.route((url) => url.pathname === "/api/ai/chat/snapshot", (route) =>
        route.fulfill({ json: { items: [story] }, headers: cors }));
      await target.route((url) => url.pathname === "/api/ai/multi-agent", async (route) => {
        if (route.request().method() === "OPTIONS") {
          await route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
          return;
        }
        payloads.push(route.request().postDataJSON());
        await route.fulfill({ body: delegationStream(
          ["trace", { detail: "delegation.succeeded", text: "收到有效的结构化委派回执。" }],
          ["replace", { text: "审稿结果" }],
        ),
          contentType: "text/event-stream", headers: cors });
      });
      await setupChat(target);
      await expect(target.locator(".chat-stream").getByText(story.text)).toBeVisible();
      const more = target.locator(".head-tools-toggle");
      if (await more.isVisible()) await more.click();
      await target.getByRole("button", { name: "只读委派", exact: true }).click();
      const dialog = target.getByRole("dialog", { name: "只读委派" });
      await dialog.getByLabel("任务和参考文本").fill("检查这段设定");
      await dialog.getByRole("button", { name: "开始委派" }).click();
      await expect(dialog.getByLabel("结果")).toHaveValue("审稿结果");
      await expect(dialog.getByRole("status")).toHaveText("已完成");
      await expect(dialog.getByRole("status")).toHaveAttribute("data-status", "succeeded");
      expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
      if (target === page) {
        await target.setViewportSize(landscape);
        const body = dialog.locator(".readonly-delegation-body");
        await body.evaluate((el) => { el.scrollTop = el.scrollHeight; });
        expect(await body.evaluate((el) => el.scrollTop)).toBeGreaterThan(0);
        await expect(dialog.getByRole("button", { name: "关闭", exact: true })).toBeInViewport();
      }
      await dialog.getByRole("button", { name: "关闭", exact: true }).click();
      await expect(dialog).toBeHidden();
      await expect(target.locator(".chat-stream").getByText(story.text)).toBeVisible();
      await expect(target.locator(".chat-stream").getByText("审稿结果")).toHaveCount(0);
      expect(payloads).toHaveLength(1);
      expect(payloads[0]).toMatchObject({ thread_id: expect.stringMatching(/^delegate-[0-9a-f]{32}$/),
        forced_route: "delegate", agent_id: "review", message: "检查这段设定", history: [] });
      for (const key of ["repo_id", "card_names", "message_id", "comfy_illustrate"]) {
        expect(payloads[0]).not.toHaveProperty(key);
      }
    }
  } finally {
    await desktop.close();
  }
});

function delegationStream(...events: Array<[string, Record<string, string>]>) {
  return events.map(([type, data]) =>
    `data: ${JSON.stringify({ protocol: "laf-chat-stream", version: 1, type, data })}\n\n`,
  ).join("") + "data: [DONE]\n\n";
}

test("没有已启用预设时可选择自动分工并显示已审核的部分结果", async ({ page }) => {
  await page.setViewportSize(portrait);
  await page.route((url) => url.pathname === "/api/agents", (route) =>
    route.fulfill({ json: [{ id: "review", name: "审稿", enabled: false }], headers: cors }));
  await page.route((url) => url.pathname === "/api/ai/multi-agent", (route) => {
    if (route.request().method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
    }
    expect(route.request().postDataJSON()).toMatchObject({ agent_id: "builtin:orchestrator",
      forced_route: "delegate", history: [], output_lang: "ja" });
    return route.fulfill({ body: delegationStream(
      ["trace", { detail: "delegation.progress", text: "審査中" }],
      ["trace", { detail: "delegation.partial_result", text: "確認済みの提案" }],
      ["trace", { detail: "delegation.failed", text: "一部のタスクが失敗しました。" }],
      ["error", { message: "一部のタスクが失敗しました。" }],
    ), contentType: "text/event-stream", headers: cors });
  });
  await setupChat(page, "bright", "ja");
  await page.locator(".head-tools-toggle").tap();
  await page.getByRole("button", { name: "只读委派", exact: true }).tap();
  const dialog = page.getByRole("dialog", { name: "只读委派" });
  await dialog.getByLabel("任务和参考文本").fill("复核这段设定");
  await expect(dialog.getByRole("button", { name: "开始委派" })).toBeDisabled();
  await dialog.getByRole("combobox").selectOption({ label: "自动分工" });
  await expect(dialog.getByText(/最多 3 个任务.*2 个并行.*13 次/)).toBeVisible();
  await dialog.getByRole("button", { name: "开始委派" }).tap();
  await expect(dialog.getByRole("status")).toHaveAttribute("data-status", "failed");
  await expect(dialog.getByRole("status")).toContainText("委派失败");
  await expect(dialog.getByRole("status")).toContainText("一部のタスクが失敗しました。");
  await expect(dialog.getByLabel("已审核的部分结果")).toHaveValue("確認済みの提案");
  await expect(dialog.getByLabel("结果", { exact: true })).toHaveCount(0);
  await expect(page.locator(".chat-stream").getByText("確認済みの提案")).toHaveCount(0);
});

test("手机委派区分旧文本与日语受阻、非终态回执", async ({ page }) => {
  await page.setViewportSize(portrait);
  await page.route((url) => url.pathname === "/api/agents", (route) =>
    route.fulfill({ json: [{ id: "review", name: "审稿", enabled: true }], headers: cors }));
  const scenarios = {
    legacy_text: delegationStream(
      ["trace", { detail: "delegation.legacy_text", text: "旧形式のテキストを受信しました。" }],
      ["replace", { text: "原稿を確認しました。" }],
    ),
    blocked: delegationStream(
      ["trace", { detail: "delegation.blocked", text: "確認対象の原稿がありません。" }],
      ["error", { message: "確認対象の原稿がありません。" }],
    ),
    running: delegationStream(
      ["trace", { detail: "delegation.running", text: "委任の最終報告が返りませんでした。" }],
      ["error", { message: "委任の最終報告が返りませんでした。" }],
    ),
  };
  await page.route((url) => url.pathname === "/api/ai/multi-agent", (route) => {
    if (route.request().method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
    }
    const task = route.request().postDataJSON();
    expect(task.output_lang).toBe("ja");
    return route.fulfill({ body: scenarios[task.message as keyof typeof scenarios],
      contentType: "text/event-stream", headers: cors });
  });
  await setupChat(page, "bright", "ja");
  await page.locator(".head-tools-toggle").tap();
  await page.getByRole("button", { name: "只读委派", exact: true }).tap();
  const dialog = page.getByRole("dialog", { name: "只读委派" });

  for (const [status, caption, detail] of [
    ["legacy_text", "收到旧格式文本，尚未审核", ""],
    ["blocked", "委派受阻", "確認対象の原稿がありません。"],
    ["running", "回执仍处于运行状态", "委任の最終報告が返りませんでした。"],
  ]) {
    await dialog.getByLabel("任务和参考文本").fill(status);
    await dialog.getByRole("button", { name: "开始委派" }).tap();
    await expect(dialog.getByRole("status")).toHaveAttribute("data-status", status);
    await expect(dialog.getByRole("status")).toContainText(caption);
    if (detail) {
      await expect(dialog.getByRole("status")).toContainText(detail);
      await expect(dialog.getByLabel("结果")).toHaveCount(0);
    } else {
      await expect(dialog.getByLabel("结果")).toHaveValue("原稿を確認しました。");
    }
    await expect(dialog.getByRole("button", { name: "开始委派" })).toBeEnabled();
  }
});

test("触屏停止委派后不会提交表单重跑", async ({ page }) => {
  await page.setViewportSize(portrait);
  const tasks: string[] = [];
  const canceled: string[] = [];
  let release = () => {};
  const hold = new Promise<void>((resolve) => { release = resolve; });
  await page.route((url) => url.pathname === "/api/agents", (route) =>
    route.fulfill({ json: [{ id: "review", name: "审稿", enabled: true }], headers: cors }));
  await page.route((url) => url.pathname === "/api/ai/multi-agent", async (route) => {
    if (route.request().method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
      return;
    }
    tasks.push(route.request().postDataJSON().thread_id);
    await hold;
    await route.abort().catch(() => {});
  });
  await page.route((url) => url.pathname === "/api/ai/image-agent/cancel", (route) => {
    if (route.request().method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
    }
    canceled.push(route.request().postDataJSON().thread_id);
    return route.fulfill({ json: { ok: true }, headers: cors });
  });
  try {
    await setupChat(page);
    await page.locator(".head-tools-toggle").tap();
    await page.getByRole("button", { name: "只读委派", exact: true }).tap();
    const dialog = page.getByRole("dialog", { name: "只读委派" });
    await dialog.getByLabel("任务和参考文本").fill("检查这个段落");
    await dialog.getByRole("button", { name: "开始委派" }).tap();
    await expect.poll(() => tasks.length).toBe(1);
    const stop = dialog.getByRole("button", { name: "停止", exact: true });
    const stopElement = await stop.elementHandle();
    await stop.tap();
    await expect(dialog.getByRole("status")).toHaveText("已停止");
    await expect(dialog.getByRole("status")).toHaveAttribute("data-status", "cancelled");
    await expect.poll(() => canceled).toEqual(tasks);
    expect(await stopElement?.evaluate((element) => element.isConnected)).toBe(false);
    expect(tasks).toHaveLength(1);
    await expect(dialog.getByRole("button", { name: "开始委派" })).toBeVisible();
  } finally {
    release();
  }
});

for (const uiLang of ["en", "ja", "ko"]) {
  test(`杂项设置 ${uiLang} 无横向滚动`, async ({ page }) => {
    await page.setViewportSize(portrait);
    await page.route((url) => url.pathname === "/api/user-state", (route) => route.fulfill({
      json: { settings: { theme: "night", uiLang } }, headers: cors,
    }));
    await page.goto("/#/settings/misc", { waitUntil: "domcontentloaded" });
    await expect(page.locator("html")).toHaveAttribute("lang", uiLang);
    const body = page.locator(".settings-content-body");
    await expect(body).toBeVisible();
    const overflow = await body.evaluate((el) => {
      const right = el.getBoundingClientRect().right;
      const offenders = [...el.querySelectorAll("*")].filter((node) => node.getBoundingClientRect().right > right + 1)
        .slice(0, 8).map((node) => [node.tagName, node.textContent?.trim().slice(0, 80), getComputedStyle(node).whiteSpace,
          Math.ceil(node.getBoundingClientRect().right - right)]);
      el.scrollLeft = el.scrollWidth;
      return { width: el.scrollWidth - el.clientWidth, offset: el.scrollLeft, offenders };
    });
    expect(overflow, uiLang).toEqual({ width: 0, offset: 0, offenders: [] });
  });
}

test("手机和电脑的对话选择器在号池只启用一个模型时同步收敛", async ({ page, browser }) => {
  await page.setViewportSize(portrait);
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const endpoint = "http://127.0.0.1:18326/v1";
  try {
    for (const target of [page, desktop]) {
      let enabled = ["pool-keep", "pool-remove"];
      const provider = { id: "freepool", plugin_id: "freepool", base_url: endpoint, default_model: "pool-remove" };
      await target.route((url) => url.pathname === "/api/plugins/providers", (route) => route.fulfill({ json: [provider], headers: cors }));
      await target.route((url) => url.pathname === "/api/plugins/providers/freepool/models", (route) =>
        route.fulfill({ json: { ok: true, models: enabled }, headers: cors }));
      await target.route((url) => url.pathname === "/api/plugins/providers/freepool/channels", (route) =>
        route.fulfill({ json: { ok: true, channels: [{ id: "trae", name: "TRAE", models: enabled }] }, headers: cors }));
      await target.route((url) => url.pathname === "/api/user-state", (route) => route.fulfill({
        json: { repos: [{ id: "library", name: "测试仓库" }, { id: "work", parentId: "library", name: "测试作品" }],
          settings: { theme: "bright", activeChatModelId: "pool", chatModels: [{ id: "pool", source: "api", baseUrl: endpoint,
            apiKey: "", modelName: "pool-remove", models: [{ id: "pool-keep" }, { id: "pool-remove" }] }] } }, headers: cors,
      }));
      await target.goto("/#/story");
      await target.locator(".repo-picker select").nth(0).selectOption("library");
      await target.locator(".repo-picker select").nth(1).selectOption("work");
      const switcher = target.locator(".chat-actions .model-switch-btn").first();
      await switcher.click();
      const menu = target.locator(".model-switch-menu");
      await expect(menu.getByText("pool-remove", { exact: true })).toBeVisible();
      enabled = ["pool-keep"];
      await target.evaluate(() => window.dispatchEvent(new Event("demiurge:plugin-models-changed")));
      await expect(menu.getByText("pool-remove", { exact: true })).toHaveCount(0);
      await expect(menu.getByText("pool-keep", { exact: true })).toBeVisible();
      enabled = [];
      await target.evaluate(() => window.dispatchEvent(new Event("demiurge:plugin-models-changed")));
      await expect(menu.getByText("pool-keep", { exact: true })).toHaveCount(0);
    }
  } finally {
    await desktop.close();
  }
});

test("电脑和手机把账号池追加到主导航末尾", async ({ page, browser }) => {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const declarePool = (target: Page) => target.route((url) => ["/api/plugins/views", "/api/mobile/local-freepool/views"].includes(url.pathname), (route) => route.fulfill({
    json: [{ plugin_id: "freepool", section: "freepool", label: "账号池", view_key: "freepool.panel" }], headers: cors,
  }));
  try {
    await declarePool(page);
    await declarePool(desktop);
    await page.route((url) => ["/api/mobile/local-freepool/", "/api/mobile/local-freepool/providers",
      "/api/mobile/local-freepool/requirements", "/api/mobile/local-freepool/panels"].includes(url.pathname), (route) => route.fulfill({
      json: route.request().url().includes("/requirements") ? { plugins: [] } : [], headers: cors,
    }));
    await page.setViewportSize({ width: 320, height: 640 });
    await page.goto("/#/story", { waitUntil: "domcontentloaded" });
    await desktop.goto("/#/story", { waitUntil: "domcontentloaded" });
    const mobileNav = page.locator(".nav-sections");
    const desktopNav = desktop.locator(".nav-sections");
    await expect(desktopNav.getByRole("button").last()).toHaveText("账号池");
    await expect(mobileNav.getByRole("button")).toHaveText(await desktopNav.getByRole("button").allTextContents());
    const accountPool = mobileNav.getByRole("button", { name: "账号池", exact: true });
    await accountPool.scrollIntoViewIfNeeded();
    await expect(accountPool).toBeInViewport({ ratio: 0.99 });
    await accountPool.tap();
    await expect(page).toHaveURL(/#\/freepool\/panel$/);
    if (process.env.VITE_MOBILE_PROFILE === "1") {
      await expect(page.locator('[aria-label="账号池来源"]').getByRole("button", { name: "手机本机" })).toBeVisible();
      await expect(page.locator('[aria-label="账号池来源"]').getByRole("button", { name: "电脑" })).toBeVisible();
    }
  } finally {
    await desktop.close();
  }
});

async function setupChat(page: Page, theme = "bright", genLang = "follow") {
  await page.route("https://fonts.googleapis.com/**", (route) => route.abort());
  await page.route((url) => url.pathname === "/api/user-state", (route) => route.fulfill({
    json: {
      repos: [{ id: "library", name: "测试仓库" }, { id: "work", parentId: "library", name: "测试作品" }],
      settings: {
        theme, genLang, outputDir: "D:/fixture",
        chatModels: Array.from({ length: 12 }, (_, index) => ({
          id: `model-${index}`, modelName: `model-${index}`, baseUrl: "https://example.test/v1",
          apiKey: "", source: "api",
        })),
      },
    },
    headers: cors,
  }));
  await page.goto("/#/story");
  const pickers = page.locator(".repo-picker select");
  await pickers.nth(0).selectOption("library");
  await pickers.nth(1).selectOption("work");
  await expect(page.locator(".chat-stream")).toBeVisible();
}

test("号池网关策略可从导航打开并写回当前宿主", async ({ page }) => {
  const mobile = process.env.VITE_MOBILE_PROFILE === "1";
  await page.setViewportSize(mobile ? { width: 320, height: 640 } : { width: 1440, height: 900 });
  const saves: unknown[] = [];
  const policy = { strategy: "round_robin", sticky: false, session_ttl: 3600,
    retries: 0, max_credentials: 3, max_retry_wait: 15, transient_cooldown: 60, weights: {} };
  const hint = "39 个模型 · 距上次 0.2 小时，23.8 小时后刷新 · 访问令牌本地有效期剩 12.4 天 · DSH 凭据等待同步";
  const panels = [{ plugin_id: "freepool", panels: [{ id: "pool", title: "账号池", widgets: [{
    type: "list", groups: [{ title: "TRAE", items: [{ id: "a", label: "测试账号", hint }] }],
  }] }] }];
  await page.route((url) => /\/api\/(?:plugins|mobile\/local-freepool)(?:\/|$)/.test(url.pathname), (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() === "OPTIONS") {
      return route.fulfill({ status: 204, headers: { ...cors, "access-control-allow-methods": "POST" } });
    }
    if (path.endsWith("/routing-policy")) {
      const { policy: edited } = request.postDataJSON();
      if (edited) saves.push({ path, ...edited });
      return route.fulfill({ json: { ok: true, policy: edited || policy,
        accounts: [{ id: "a", name: "a-very-long-TRAE-account-label-used-for-the-narrow-screen-check", channel: "TRAE" }],
      }, headers: cors });
    }
    const json = path.endsWith("/views")
      ? [{ plugin_id: "freepool", section: "freepool", label: "账号池", view_key: "freepool.panel" }]
      : path.endsWith("/providers")
        ? [{ id: "freepool", plugin_id: "freepool" }]
        : path.endsWith("/requirements") ? { plugins: [] }
          : path.endsWith("/panels") ? panels : [];
    return route.fulfill({ json, headers: cors });
  });
  await page.goto("/#/story", { waitUntil: "domcontentloaded" });
  const entry = page.locator(".nav-sections").getByRole("button", { name: "账号池", exact: true });
  await entry.scrollIntoViewIfNeeded();
  await entry.tap();
  const accountHint = page.getByText(hint, { exact: true });
  await expect(accountHint).toBeVisible();
  if (mobile) {
    expect(await accountHint.evaluate((element) => {
      const row = element.closest(".plugin-list-row")!;
      return {
        wraps: element.getBoundingClientRect().height > parseFloat(getComputedStyle(element).fontSize) * 2,
        overflow: row.scrollWidth - row.clientWidth,
      };
    })).toEqual({ wraps: true, overflow: 0 });
  }
  const settings = page.locator(".freepool-routing");
  await settings.getByText("网关策略", { exact: true }).tap();
  await settings.getByRole("button", { name: "加权轮询", exact: true }).tap();
  await settings.getByLabel("会话粘性").check();
  await settings.getByText("故障转移与冷却", { exact: true }).tap();
  await settings.getByLabel("额外重试轮数").fill("2");
  await settings.getByRole("button", { name: "保存网关策略" }).tap();
  await expect(settings.getByRole("status")).toHaveText("已保存");
  const prefix = mobile ? "/api/mobile/local-freepool" : "/api/plugins";
  expect(saves).toEqual([expect.objectContaining({
    path: `${prefix}/providers/freepool/routing-policy`, strategy: "weighted_round_robin", sticky: true, retries: 2,
  })]);
  expect(await settings.evaluate((element) => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1);
});

test("手机输入工具保持一行，更多工具与模型菜单可触达", async ({ page }) => {
  await page.route((url) => url.pathname === "/api/agents", (route) =>
    route.fulfill({ json: [{ id: "review", name: "审稿", enabled: true }], headers: cors }));
  await page.setViewportSize({ width: 320, height: 640 });
  await setupChat(page, "liquid-glass");
  const actions = page.locator(".chat-actions");
  const send = actions.getByRole("button", { name: "发送" });
  const more = actions.getByRole("button", { name: "更多输入工具" });
  for (const viewport of [{ width: 320, height: 640 }, portrait, landscape]) {
    await page.setViewportSize(viewport);
    await expect(send).toBeInViewport();
    await expect(more).toBeInViewport();
    const row = await actions.evaluate((bar) => {
      const bounds = bar.getBoundingClientRect();
      const boxes = [...bar.children].map((child) => child.getBoundingClientRect()).filter((box) => box.width > 0);
      return {
        fits: boxes.every((box) => box.left >= bounds.left - 1 && box.right <= bounds.right + 1),
        centerOffset: Math.max(...boxes.map((box) => box.top + box.height / 2)) -
          Math.min(...boxes.map((box) => box.top + box.height / 2)),
      };
    });
    expect(row).toEqual({ fits: true, centerOffset: 0 });
    await more.tap();
    const extra = actions.locator(".chat-extra-panel.open");
    await expect(extra).toBeInViewport();
    const prompt = extra.getByRole("button", { name: "提示词模版", exact: true });
    await prompt.tap();
    await expect(extra.getByRole("button", { name: "不启用（原样直出）" })).toBeInViewport();
    await more.tap();
    await expect(extra).toBeHidden();
  }
});

test("横屏阅读不被会话头挤掉，更多和模型选择可完整访问", async ({ page }) => {
  await page.setViewportSize(landscape);
  await setupChat(page);
  const stream = page.locator(".chat-stream");
  expect((await stream.boundingBox())!.height).toBeGreaterThanOrEqual(85);
  const more = page.locator(".head-tools-toggle");
  await more.click();
  const tools = page.locator(".head-tools.open");
  const footer = page.locator(".app-nav.sidebar");
  const menuBox = (await tools.boundingBox())!;
  const footerBox = (await footer.boundingBox())!;
  expect(menuBox.y + menuBox.height).toBeLessThan(footerBox.y);
  await tools.getByText("恢复", { exact: true }).scrollIntoViewIfNeeded();
  await tools.getByText("恢复", { exact: true }).click({ trial: true });
  await more.click();
  await page.locator(".chat-actions .model-switch-btn:not([disabled])").first().click();
  const menu = page.locator(".model-switch-menu");
  await expect(menu).toBeVisible();
  for (const view of [landscape, portrait, landscape]) {
    await page.setViewportSize(view);
    await expect.poll(async () => {
      const box = (await menu.boundingBox())!;
      return box.x >= 0 && box.y >= 0 && box.x + box.width <= view.width && box.y + box.height <= view.height;
    }).toBe(true);
  }
  await menu.getByRole("button", { name: "model-11", exact: true }).click({ trial: true });
  await page.keyboard.press("Escape");
  const input = page.locator("textarea.rich-input");
  await input.fill("只检查布局，不发送消息");
  await page.locator(".chat-send-btn").click({ trial: true });
});

test("工作流编辑不重复显示列表操作，更新按钮在表单之后", async ({ page }) => {
  await page.setViewportSize(portrait);
  await page.route((url) => url.pathname.includes("/api/workflows/") && url.pathname.includes("parse"), (route) => route.fulfill({
    json: { nodes: [{ id: "6", class_type: "CLIPTextEncode", title: "输入", fields: [] }] },
    headers: cors,
  }));
  await page.goto("/#/workflows/templates");
  const list = page.locator(".workflow-template-page");
  await expect(list.getByText("选择文件导入", { exact: true })).toBeVisible();
  await list.getByTitle("编辑", { exact: true }).click();
  await expect(list.getByRole("heading", { name: "配置工作流模板" })).toBeVisible();
  await expect(list.getByText("选择文件导入", { exact: true })).toHaveCount(0);
  const name = list.getByPlaceholder("模板名称");
  await name.fill("未保存的工作流草稿");
  await page.setViewportSize(landscape);
  await expect(name).toHaveValue("未保存的工作流草稿");
  const save = list.getByRole("button", { name: "更新模板" });
  await expect(save).toHaveCSS("position", "static");
  expect((await save.boundingBox())!.y).toBeGreaterThan((await name.boundingBox())!.y);
  await save.scrollIntoViewIfNeeded();
  await save.click({ trial: true });
  await list.getByRole("button", { name: /返回/ }).click();
  await expect(list.getByText("选择文件导入", { exact: true })).toBeVisible();
});

test("手机诊断在慢请求与断线时保持独立可见，重试后可正常关闭", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  let finishFirst = () => {};
  const first = new Promise<void>((resolve) => { finishFirst = resolve; });
  let requests = 0;
  await page.route((url) => url.pathname === "/api/narrative/ci", async (route) => {
    if (++requests === 1) {
      await first;
      await route.fulfill({ status: 502, json: { detail: "联机模式：连不上电脑" }, headers: cors });
      return;
    }
    await route.fulfill({ json: { items: requests === 2 ? Array.from({ length: 12 }, (_, index) => ({
      id: `diagnostic-${index}`, severity: "warning", code: "test", turn: index + 1,
      status: "open", message: `检查项 ${index + 1}`, evidence: "长证据".repeat(150),
    })) : [] }, headers: cors });
  });
  await setupChat(page);
  await page.locator(".head-tools-toggle").tap();
  await page.getByText("诊断", { exact: true }).tap();
  await expect(page.getByText("加载中…", { exact: true })).toBeVisible();
  await expect(page.locator(".head-tools.open")).toHaveCount(0);
  const dialog = page.getByRole("dialog", { name: "剧情一致性诊断" });
  for (const viewport of [{ width: 320, height: 640 }, landscape]) {
    await page.setViewportSize(viewport);
    await expect.poll(async () => {
      const box = await dialog.boundingBox();
      return !!box && box.x >= 0 && box.y >= 0 && box.x + box.width <= viewport.width
        && box.y + box.height <= viewport.height;
    }).toBe(true);
  }
  finishFirst();
  await expect(dialog.getByRole("alert")).toContainText("连不上电脑");
  await expect(dialog.getByText(/暂无未处置/)).toHaveCount(0);
  await dialog.getByRole("button", { name: "重试" }).tap();
  await expect(dialog.getByText("检查项 12", { exact: true })).toBeAttached();
  expect(await dialog.locator(".nci-dialog-body").evaluate((body) => body.scrollHeight > body.clientHeight)).toBe(true);
  await dialog.getByText("检查项 12", { exact: true }).scrollIntoViewIfNeeded();
  await expect(dialog.getByRole("button", { name: "关闭" })).toBeInViewport();
  await dialog.getByRole("button", { name: "关闭" }).tap();
  await expect(dialog).toHaveCount(0);
  await expect(page).toHaveURL(/#\/story$/);
  await page.locator(".head-tools-toggle").tap();
  await page.getByText("诊断", { exact: true }).tap();
  await expect(dialog.getByText(/暂无未处置/)).toBeVisible();
  await page.goBack();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator(".chat-stream")).toBeVisible();
});

test("手机清缓存断线时保留对话，连接恢复后只清当前作品", async ({ page }) => {
  await page.setViewportSize(portrait);
  const original = { id: "before-clear", role: "user", text: "清缓存前的消息" };
  let snapshot = [original];
  let restoredConnection = false;
  let finishClear = () => {};
  const clearCanFinish = new Promise<void>((resolve) => { finishClear = resolve; });
  const clearRequests: unknown[] = [];
  const newSnapshots: Array<{ messages: typeof snapshot }> = [];
  await page.route((url) => url.pathname === "/api/ai/chat/snapshot", (route) =>
    route.fulfill({ json: { items: snapshot }, headers: cors }));
  await page.route((url) => url.pathname === "/api/ai/chat/snapshot/save", async (route) => {
    const payload = route.request().postDataJSON();
    newSnapshots.push(payload);
    await route.fulfill({ json: { ok: true, saved: true }, headers: cors });
  });
  await page.route((url) => url.pathname === "/api/ai/chat/clear-cache", async (route) => {
    clearRequests.push(route.request().postDataJSON());
    if (!restoredConnection) {
      await route.fulfill({ status: 502, json: { detail: "联机模式：连不上电脑" }, headers: cors });
      return;
    }
    await clearCanFinish;
    snapshot = [];
    await route.fulfill({ json: { ok: true, removed: 1 }, headers: cors });
  });
  await setupChat(page);
  const stream = page.locator(".chat-stream");
  await expect(stream.getByText(original.text)).toBeVisible();
  const openClear = async () => {
    await page.locator(".head-tools-toggle").tap();
    await page.getByText("清缓存", { exact: true }).tap();
    await expect(page.getByText(/清空「测试作品」的对话/)).toBeVisible();
  };
  const confirm = page.getByRole("button", { name: "确认", exact: true });
  await openClear();
  await page.getByRole("button", { name: "取消", exact: true }).tap();
  expect(clearRequests).toHaveLength(0);
  await expect(page).toHaveURL(/#\/story$/);
  await openClear();
  await confirm.tap();
  await expect(page.getByRole("heading", { name: "清除缓存失败" })).toBeVisible();
  await expect(page.getByText("联机模式：连不上电脑", { exact: true })).toBeVisible();
  await expect(stream.getByText(original.text)).toBeVisible();
  await expect(stream.getByText(/清除缓存失败/)).toHaveCount(0);
  if (process.env.VITE_MOBILE_PROFILE === "1") {
    await page.getByRole("button", { name: "离线资源同步" }).tap();
    await expect(page).toHaveURL(/#\/settings\/sync$/);
    await page.goBack();
  } else {
    await page.getByRole("button", { name: "知道了" }).tap();
  }
  await expect(page).toHaveURL(/#\/story$/);
  await expect(stream.getByText(original.text)).toBeVisible();
  restoredConnection = true;
  await openClear();
  await confirm.tap();
  await expect(page.getByRole("button", { name: "处理中…" })).toBeDisabled();
  await expect(stream.getByText(original.text)).toBeVisible();
  finishClear();
  await expect(page.getByText("缓存已清除", { exact: true })).toBeVisible();
  await expect(stream.getByText(original.text)).toHaveCount(0);
  expect(clearRequests).toEqual(Array(2).fill({ thread_id: "work", output_dir: "D:/fixture" }));
  expect(newSnapshots.every(({ messages }) => messages.every((m) => m.id === original.id))).toBe(true);
  await page.reload();
  await expect(stream).toBeVisible();
  await expect(stream.getByText(original.text)).toHaveCount(0);
});

test("长文件名参考图在窄屏与短横屏都能退出节点详情", async ({ page }, testInfo) => {
  const filename = `20261212_184304_763564_${"992e84ee".repeat(12)}.png`;
  await page.setViewportSize({ width: 320, height: 640 });
  await page.route((url) => url.pathname === "/api/user-state/canvas-layout", (route) => route.fulfill({
    json: {
      nodes: {}, edges: [], viewport: { x: 20, y: 30, scale: 1 },
      reference_images: [{ id: "fixture-reference", title: filename, imageUrl: "/demiurge-icon.png",
        x: 20, y: 60, w: 230, h: 150 }],
    },
    headers: cors,
  }));
  await setupChat(page, "liquid-glass");
  await page.locator(".head-tools-toggle").tap();
  await page.getByText("画布", { exact: true }).tap();
  const card = page.locator('[data-card-id="fixture-reference"]');
  await card.dblclick();
  const existingClose = page.locator(".modal button.icon-btn");
  const closeBounds = (await existingClose.boundingBox())!;
  expect(closeBounds.x + closeBounds.width).toBeLessThanOrEqual(320);
  const detail = page.getByRole("dialog");
  await expect(detail.getByRole("img", { name: filename })).toBeVisible();
  const close = detail.getByRole("button", { name: "关闭节点详情" });
  await expect(close).toBeInViewport();
  await expect(detail.getByRole("button", { name: "发送至对话框" })).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath("node-detail-portrait.png") });
  await page.setViewportSize(landscape);
  await expect(close).toBeInViewport();
  await expect(detail.getByRole("button", { name: "删除" })).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath("node-detail-landscape.png") });
  await close.tap();
  await expect(detail).toHaveCount(0);
  await expect(page).toHaveURL(/#\/story$/);
  await page.setViewportSize({ width: 320, height: 640 });
  await card.dblclick();
  await expect(detail).toBeVisible();
  await expect(page).toHaveURL(/#\/story\/@canvas-node-detail$/);
  await page.goBack();
  await expect(detail).toHaveCount(0);
  await expect(card).toBeVisible();
});

test("同一生成节点在电脑和手机展示完整来源、模板与提示词", async ({ page, browser }, testInfo) => {
  const desktop = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const prompt = `场景提示词：${"雨后的街道、逆光和反射。".repeat(55)}结尾标记`;
  const folder = "本周镜头/夜景分镜/pictures";
  const imageUrl = `/api/comfyui/local-view?path=${encodeURIComponent(`D:/fixture/${folder}/scene.png`)}`;
  const generation = {
    id: "gen-scene-data", image_url: imageUrl, prompt, tags: ["夜景"],
    template_name: "夜景分镜工作流", model_name: "对照主模型", lora_names: "氛围LoRA",
    group_path: ["镜头素材", "夜景"],
  };
  const openNode = async (target: Page) => {
    await target.route((url) => url.pathname === "/api/ai/chat/snapshot", (route) => route.fulfill({
      json: { items: [{ id: "scene-message", role: "assistant", text: "测试镜头", image: imageUrl }] }, headers: cors,
    }));
    await target.route((url) => url.pathname === "/api/rag/generations", (route) => route.fulfill({
      json: { items: [generation] }, headers: cors,
    }));
    await target.route((url) => url.pathname === "/api/comfyui/local-view", (route) => route.fulfill({
      path: "public/demiurge-icon.png", contentType: "image/png",
    }));
    await target.route((url) => url.pathname === "/api/user-state/canvas-layout", (route) => route.fulfill({
      json: { nodes: { "img-gen-scene-data": { x: 20, y: 100 } }, edges: [], viewport: { x: 0, y: 0, scale: 1 } },
      headers: cors,
    }));
    await setupChat(target, "liquid-glass");
    if (await target.locator(".head-tools-toggle").isVisible()) await target.locator(".head-tools-toggle").tap();
    await target.locator('button[title*="点击切换画布"]').click();
    await target.locator('[data-card-id="img-gen-scene-data"]').dblclick();
    return target.locator(".canvas-detail-modal");
  };

  try {
    await page.setViewportSize(portrait);
    const desktopPanel = await openNode(desktop);
    const phonePanel = await openNode(page);
    for (const panel of [desktopPanel, phonePanel]) {
      await expect(panel.getByText(generation.template_name, { exact: true })).toBeVisible();
      await expect(panel.getByText(prompt, { exact: true })).toHaveCount(1);
      await expect(panel.getByText(folder, { exact: true })).toBeVisible();
      await expect(panel.getByText("镜头素材 / 夜景", { exact: true })).toBeVisible();
    }
    await expect(phonePanel.getByText(generation.template_name, { exact: true })).toBeInViewport();
    await expect(phonePanel.getByRole("heading", { name: "提示词" })).toBeInViewport();
    await expect(phonePanel.getByRole("button", { name: "关闭节点详情" })).toBeInViewport();
    expect((await phonePanel.boundingBox())!.height).toBeGreaterThanOrEqual(portrait.height - 2);
    await desktop.screenshot({ path: testInfo.outputPath("same-node-desktop.png") });
    await page.screenshot({ path: testInfo.outputPath("same-node-phone.png") });
    await page.setViewportSize(landscape);
    await expect(phonePanel.getByText(generation.template_name, { exact: true })).toBeInViewport();
    await expect(phonePanel.getByRole("button", { name: "关闭节点详情" })).toBeInViewport();
    await page.screenshot({ path: testInfo.outputPath("same-node-landscape.png") });

    const content = phonePanel.locator(".canvas-detail-content");
    await content.evaluate((el) => { el.scrollTop = el.scrollHeight; });
    const promptEndVisible = await content.evaluate((el) => {
      const promptText = el.querySelector(".canvas-detail-prompt")?.firstChild;
      if (!promptText?.textContent) return false;
      const range = document.createRange();
      range.setStart(promptText, promptText.textContent.length - "结尾标记".length);
      range.setEnd(promptText, promptText.textContent.length);
      const bounds = range.getBoundingClientRect();
      const visible = el.getBoundingClientRect();
      return bounds.height > 0 && bounds.top >= visible.top && bounds.bottom <= visible.bottom;
    });
    expect(promptEndVisible).toBe(true);
    await expect(phonePanel.getByRole("button", { name: "关闭节点详情" })).toBeInViewport();
  } finally {
    await desktop.close();
  }
});
