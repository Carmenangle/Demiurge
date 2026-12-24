import { expect, test } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("https://fonts.googleapis.com/**", (route) => route.abort());
});

test("桌面视频导演只保存对话模型卡 id 和执行格式，重新载入仍生效", async ({ page }) => {
  test.skip(process.env.VITE_MOBILE_PROFILE === "1", "仅桌面显示视频导演设置");
  await page.setViewportSize({ width: 1440, height: 900 });
  const card = { source: "api", apiKey: "", baseUrl: "https://example.test/v1", modelName: "test-model" };
  let settings: Record<string, unknown> = {
    uiLang: "zh", theme: "bright", outputDir: "D:/fixture",
    chatModels: [{ ...card, id: "director", displayName: "分镜模型卡" }, { ...card, id: "disabled", enabled: false }],
  };
  await page.route((url) => url.pathname === "/api/user-state", (route) => {
    const request = route.request();
    const headers = { "access-control-allow-origin": "*", "access-control-allow-headers": "content-type",
      "access-control-allow-methods": "GET, POST, OPTIONS" };
    if (request.method() === "OPTIONS") return route.fulfill({ status: 204, headers });
    if (request.method() === "POST") {
      settings = request.postDataJSON().settings ?? settings;
      return route.fulfill({ json: { ok: true }, headers });
    }
    return route.fulfill({ json: { settings, repos: [] }, headers });
  });

  await page.goto("/#/settings/models");
  const model = page.getByRole("combobox", { name: "视频导演模型", exact: true });
  const profile = page.getByRole("combobox", { name: "视频导演执行格式", exact: true });
  await expect(model).toHaveValue("");
  await expect(profile).toHaveValue("");
  await expect(model.locator("option")).toHaveCount(2);
  await expect(page.getByText(/全局分镜默认关闭.*每段正文调用一次/)).toBeVisible();
  await expect(page.getByText("可灵 4.5 格式适用于单首帧视频。")).toBeVisible();
  await model.selectOption({ label: "分镜模型卡" });
  await profile.selectOption({ label: "可灵 4.5" });
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => settings).toMatchObject({ videoDirectorModel: "director", videoDirectorProfile: "kling_4_5" });
  await page.reload();
  await expect(model).toHaveValue("director");
  await expect(profile).toHaveValue("kling_4_5");
  await model.selectOption("");
  await page.getByRole("button", { name: "保存", exact: true }).click();
  await expect.poll(() => settings.videoDirectorModel).toBe("");
});

test("手机联机模型页隐藏视频导演的电脑本机配置", async ({ page }) => {
  test.skip(process.env.VITE_MOBILE_PROFILE !== "1", "需要手机构建");
  const headers = { "access-control-allow-origin": "*", "access-control-allow-headers": "content-type" };
  await page.route((url) => url.pathname === "/api/mobile/remote", (route) => route.fulfill({
    json: { active: true, enabled: true, base_url: "http://192.168.0.20:8010", token_set: true }, headers,
  }));
  await page.route((url) => url.pathname === "/api/user-state", (route) => route.fulfill({
    json: { repos: [], settings: { uiLang: "zh", theme: "bright", outputDir: "D:/fixture" } }, headers,
  }));
  await page.goto("/#/settings/models");
  await expect(page.getByText("联机中：这里的模型设置只存手机。", { exact: true })).toBeVisible();
  await expect(page.getByRole("combobox", { name: /视频导演/ })).toHaveCount(0);
});

test("从局域网浏览器打开桌面模型页也不显示视频导演配置", async ({ page }, testInfo) => {
  test.skip(process.env.VITE_MOBILE_PROFILE === "1", "使用桌面构建模拟局域网浏览器");
  const desktopHost = new URL(testInfo.project.use.baseURL!);
  const lanHost = `https://192.0.2.10:${desktopHost.port}`;
  await page.route(`${lanHost}/**`, async (route) => {
    const local = new URL(route.request().url());
    local.protocol = desktopHost.protocol;
    local.hostname = desktopHost.hostname;
    const response = await route.fetch({ url: local.toString() });
    await route.fulfill({ response });
  });
  await page.goto(`${lanHost}/#/settings/models`);
  await expect(page.getByText(/模型测试只做无计费连接/)).toBeVisible();
  await expect(page.getByRole("combobox", { name: /视频导演/ })).toHaveCount(0);
});
