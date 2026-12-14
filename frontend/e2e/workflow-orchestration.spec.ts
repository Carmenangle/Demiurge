import { expect, test, type Page } from "@playwright/test";

async function selectWork(page: Page) {
  const pickers = page.locator(".repo-picker select");
  await pickers.nth(0).selectOption("library");
  await pickers.nth(1).selectOption("work");
  await expect(page.locator('[data-message-id="workflow-scene"]')).toBeVisible();
}

test("AI 编排明确提示发送，并展示规划中到计划卡的完整反馈", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  await page.goto("/#/story");
  await selectWork(page);

  const card = page.locator('[data-message-id="workflow-scene"]');
  await card.getByRole("button", { name: "AI 编排" }).click();
  const input = page.locator("textarea.rich-input");
  await expect(input).toHaveValue("/a 编排测试流 ");
  await expect(input).toBeFocused();
  await expect(page.getByText("已填入编排命令，请补充需求后按 Enter 发送")).toBeVisible();
  await expect(input).toBeVisible();
  await page.screenshot({ path: "../_tmp/e2e-workflow-orchestration/01-clicked.png" });

  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let requestBody: any;
  await page.route("**/api/ai/workflow-ports", async (route) => {
    requestBody = route.request().postDataJSON();
    await gate;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        summary: "已规划夜景提示词",
        ops: [{ node_id: "6", input: "text", action: "set_widget", value: "夜景提示词" }],
      }),
    });
  });

  await input.fill("/a 编排测试流 写一个夜景");
  await input.press("Enter");
  await expect(page.getByText("正在编排工作流输入口…")).toBeVisible();
  await expect.poll(() => requestBody?.scene).toBe("写一个夜景");
  expect(requestBody.force).toBe(true);
  expect(requestBody.node_schema).toEqual(expect.arrayContaining([
    expect.objectContaining({ id: "6", type: "CLIPTextEncode" }),
  ]));
  await page.screenshot({ path: "../_tmp/e2e-workflow-orchestration/02-planning.png" });

  release();
  await expect(page.getByText("已规划夜景提示词")).toBeVisible();
  await expect(page.getByText("正在编排工作流输入口…")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "应用到画布" })).toBeVisible();
  await page.screenshot({ path: "../_tmp/e2e-workflow-orchestration/03-plan.png" });
  expect(errors).toEqual([]);
});

test("对话忙时 /a 仍走编排，不落入多 Agent 队列", async ({ page }) => {
  let releaseAgent!: () => void;
  const agentGate = new Promise<void>((resolve) => { releaseAgent = resolve; });
  let enqueueCount = 0;
  let planBody: any;
  await page.route("**/api/ai/multi-agent", async (route) => {
    await agentGate;
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: 'data: {"type":"done"}\n\n',
    });
  });
  await page.route("**/api/ai/chat-queue/enqueue", async (route) => {
    enqueueCount += 1;
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ task: { id: "queued-a" } }) });
  });
  await page.route("**/api/ai/workflow-ports", async (route) => {
    planBody = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(planBody.scene === "写一个夜景" ? {
        summary: "忙时已编排",
        ops: [{ node_id: "6", input: "text", action: "set_widget", value: "夜景提示词" }],
      } : { is_orchestration: false, summary: "", ops: [] }),
    });
  });

  await page.goto("/#/story");
  await selectWork(page);
  const input = page.locator("textarea.rich-input");
  await input.fill("先聊一句");
  await input.press("Enter");
  await expect(page.locator(".msg-user").filter({ hasText: "先聊一句" })).toBeVisible();

  await input.fill("/a 编排测试流 写一个夜景");
  await input.press("Enter");
  await expect(page.getByText("忙时已编排").last()).toBeVisible();
  await expect(page.getByRole("button", { name: "应用到画布" })).toBeVisible();
  expect(enqueueCount).toBe(0);
  expect(planBody).toMatchObject({ scene: "写一个夜景", force: true });

  await input.fill("这句普通对话仍需排队");
  await input.press("Enter");
  await expect.poll(() => enqueueCount).toBe(1);

  releaseAgent();
});

test("明确要求提交并运行工作流时直接提交，不调用编排或云端生图", async ({ page }) => {
  let plannerCalls = 0;
  let agentCalls = 0;
  let submitBody: any;
  await page.route("**/api/ai/workflow-ports", async (route) => {
    plannerCalls += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ is_orchestration: false, summary: "", ops: [] }),
    });
  });
  await page.route("**/api/ai/multi-agent", async (route) => {
    agentCalls += 1;
    await route.fulfill({ status: 200, contentType: "text/event-stream", body: 'data: {"type":"done"}\n\n' });
  });
  await page.route("**/api/comfyui/status*", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ running: true }),
  }));
  await page.route("**/api/comfyui/submit_graph", async (route) => {
    submitBody = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ prompt_id: "e2e-natural-workflow-run", node_count: 7 }),
    });
  });

  await page.goto("/#/story");
  await selectWork(page);
  const input = page.locator("textarea.rich-input");
  await input.fill("帮我提交到工作流并运行工作流");
  await input.press("Enter");

  await expect(page.getByText(/已提交到 ComfyUI 生成（prompt_id: e2e-natural-workflow-run/)).toBeVisible();
  await expect(page.getByText("正在编排工作流输入口…")).toHaveCount(0);
  expect(submitBody.workflow).toBeTruthy();
  expect(plannerCalls).toBe(0);
  expect(agentCalls).toBe(0);
});

test("自然语言运行消费前文编译代码块，并写入模板真实提示词绑定", async ({ page }) => {
  let agentCalls = 0;
  let plannerCalls = 0;
  let submitBody: any;
  const graph = {
    "329": { class_type: "PrimitiveStringMultiline", inputs: { value: "旧提示词" } },
    "6": { class_type: "CLIPTextEncode", inputs: { text: "负面词" } },
  };
  const items = [
    { id: "stale-card", role: "assistant", text: "", workflow: { templateId: "workflow-e2e", templateName: "编排测试流", done: true, draftGraph: null, capturedGraph: { ...graph, "329": { ...graph["329"], inputs: { value: "过期卡提示词" } } } } },
    { id: "workflow-scene", role: "assistant", text: "", workflow: { templateId: "workflow-e2e", templateName: "编排测试流", done: true, draftGraph: null, capturedGraph: graph } },
    { id: "compile-request", role: "user", text: "请把这段内容编译成工作流提示词" },
    { id: "compiled-output", role: "assistant", text: "编译说明：\n```text\nbrowser compiled prompt\nsecond line\n```\n以上为结果。" },
  ];
  await page.route(/\/api\/ai\/chat\/snapshot\?/, (route) => route.fulfill({
    status: 200, contentType: "application/json", body: JSON.stringify({ items }),
  }));
  await page.route("**/api/workflows/templates", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ items: [{
      id: "workflow-e2e", name: "编排测试流", source_path: "", node_order: ["329"], input_node_ids: ["329"], output_node_ids: [], created_at: 1, updated_at: 1,
      exposed: [{ node_id: "329", field: "value", label: "提示词", control: "textarea", semantic: "text", binding: "prompt", default: "" }],
    }] }),
  }));
  await page.route("**/api/ai/workflow-ports", async (route) => {
    plannerCalls += 1;
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ is_orchestration: false, ops: [] }) });
  });
  await page.route("**/api/ai/multi-agent", async (route) => {
    agentCalls += 1;
    await route.fulfill({ status: 200, contentType: "text/event-stream", body: 'data: {"type":"done"}\n\n' });
  });
  await page.route("**/api/comfyui/status*", (route) => route.fulfill({
    status: 200, contentType: "application/json", body: JSON.stringify({ running: true }),
  }));
  await page.route("**/api/comfyui/submit_graph", async (route) => {
    submitBody = route.request().postDataJSON();
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ prompt_id: "e2e-bound-prompt", node_count: 2 }) });
  });

  await page.goto("/#/story");
  await selectWork(page);
  const input = page.locator("textarea.rich-input");
  await input.fill("帮我提交到工作流并运行工作流");
  await input.press("Enter");

  await expect(page.getByText(/已提交到 ComfyUI 生成（prompt_id: e2e-bound-prompt/)).toBeVisible();
  expect(submitBody.workflow["329"].inputs.value).toBe("browser compiled prompt\nsecond line");
  expect(submitBody.workflow["6"].inputs.text).toBe("负面词");
  expect(plannerCalls).toBe(0);
  expect(agentCalls).toBe(0);
});

test("已选工作流下编写提示词强制出节点计划，应用后运行提交新参数", async ({ page }) => {
  let plannerBody: any;
  let agentCalls = 0;
  let submitBody: any;
  const graph = { "329": { class_type: "PrimitiveStringMultiline", inputs: { value: "旧提示词" } } };
  const items = [{
    id: "workflow-scene", role: "assistant", text: "",
    workflow: { templateId: "workflow-e2e", templateName: "编排测试流", done: true, draftGraph: null, capturedGraph: graph },
  }];
  await page.route(/\/api\/ai\/chat\/snapshot\?/, (route) => route.fulfill({
    status: 200, contentType: "application/json", body: JSON.stringify({ items }),
  }));
  await page.route("**/api/workflows/templates", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ items: [{
      id: "workflow-e2e", name: "编排测试流", source_path: "", node_order: ["329"], input_node_ids: ["329"], output_node_ids: [], created_at: 1, updated_at: 1,
      exposed: [{ node_id: "329", field: "value", label: "提示词", control: "textarea", semantic: "text", binding: "prompt", default: "" }],
    }] }),
  }));
  await page.route("**/api/workflows/templates/workflow-e2e/raw", (route) => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify({ exposed_ids: ["329"], workflow: { nodes: [{ id: 329, type: "PrimitiveStringMultiline", widgets_values: ["旧提示词"] }], links: [] } }),
  }));
  await page.route("**/api/ai/workflow-ports", async (route) => {
    plannerBody = route.request().postDataJSON();
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ summary: "已编译到提示词口", ops: [{ node_id: "329", input: "value", action: "set_widget", value: "planned prompt" }] }),
    });
  });
  await page.route("**/api/ai/multi-agent", async (route) => {
    agentCalls += 1;
    await route.fulfill({ status: 200, contentType: "text/event-stream", body: 'data: {"type":"done"}\n\n' });
  });
  await page.route("**/api/comfyui/status*", (route) => route.fulfill({
    status: 200, contentType: "application/json", body: JSON.stringify({ running: true }),
  }));
  await page.route("**/api/comfyui/submit_graph", async (route) => {
    submitBody = route.request().postDataJSON();
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ prompt_id: "e2e-planned-prompt", node_count: 1 }) });
  });

  await page.goto("/#/story");
  await selectWork(page);
  const input = page.locator("textarea.rich-input");
  await input.fill("请把这段内容编译成工作流提示词");
  await input.press("Enter");
  await page.getByText("已编译到提示词口").waitFor();
  expect(plannerBody).toMatchObject({ scene: "请把这段内容编译成工作流提示词", force: true });
  expect(agentCalls).toBe(0);

  await input.fill("帮我提交到工作流并运行工作流");
  await input.press("Enter");
  await expect(page.getByText(/已更新参数 1\/1 项/)).toBeVisible();
  await expect(page.getByText(/已提交到 ComfyUI 生成（prompt_id: e2e-planned-prompt/)).toBeVisible();
  expect(submitBody.workflow["329"].inputs.value).toBe("planned prompt");
  expect(agentCalls).toBe(0);
});

test("AI 编排失败时替换占位并透出模型错误", async ({ page }) => {
  await page.route("**/api/ai/workflow-ports", (route) => route.fulfill({
    status: 502,
    contentType: "application/json",
    body: JSON.stringify({ detail: "对话模型未配置" }),
  }));
  await page.goto("/#/story");
  await selectWork(page);
  await page.locator('[data-message-id="workflow-scene"]').getByRole("button", { name: "AI 编排" }).click();
  const input = page.locator("textarea.rich-input");
  await input.fill("/a 编排测试流 写一个夜景");
  await input.press("Enter");
  await expect(page.getByText("规划失败：对话模型未配置")).toBeVisible();
  await expect(page.getByText("正在编排工作流输入口…")).toHaveCount(0);
  await page.screenshot({ path: "../_tmp/e2e-workflow-orchestration/04-failed.png" });
});

test("刷新后恢复的编排占位被终结为中断提示，不冒充仍在请求", async ({ page }) => {
  let plannerCalls = 0;
  const saved: any[] = [];
  const items = [
    { id: "workflow-scene", role: "assistant", text: "", workflow: { templateId: "workflow-e2e", templateName: "编排测试流", done: false, draftGraph: null, capturedGraph: null } },
    { id: "interrupted-planning", role: "assistant", text: "正在编排工作流输入口…" },
  ];
  await page.route(/\/api\/ai\/chat\/snapshot(?:\/save)?(?:\?|$)/, async (route) => {
    if (route.request().method() === "POST") saved.push(route.request().postDataJSON());
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ items }) });
  });
  await page.route("**/api/ai/workflow-ports", async (route) => {
    plannerCalls += 1;
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ ops: [] }) });
  });

  await page.goto("/#/story");
  await selectWork(page);
  await expect(page.getByText(/编排已中断（页面重新加载或后端重启）/)).toBeVisible();
  await expect(page.getByText("正在编排工作流输入口…")).toHaveCount(0);
  await expect.poll(() => saved.some((body) => body.messages?.some((message: any) => (
    message.id === "interrupted-planning" && message.text.includes("编排已中断")
  )))).toBe(true);
  expect(plannerCalls).toBe(0);
  await page.screenshot({ path: "../_tmp/e2e-workflow-orchestration/05-interrupted.png" });
});
