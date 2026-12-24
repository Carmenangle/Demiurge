import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

function requiredEnv(name: string): string {
  const value = process.env[name] || "";
  if (!value) throw new Error(`缺少环境变量 ${name}`);
  return value;
}

const EVIDENCE_DIR = requiredEnv("E2E_P61_EVIDENCE_DIR");
const CAPTURE_URL = requiredEnv("E2E_P61_CAPTURE_URL");
const REPO_ID = requiredEnv("E2E_P61_REPO_ID");
const REPO_NAME = requiredEnv("E2E_P61_REPO_NAME");
const TEMPLATE_ID = requiredEnv("E2E_P61_TEMPLATE_ID");
const WORKS_DIR = requiredEnv("E2E_P61_WORKS_DIR");

const OTHER_RUNNING_ID = "other-running-001";
const FIRST_PROMPT = "E2E_P61_FIRST_PROMPT";
const LAST_PROMPT = "E2E_P61_LAST_PROMPT";

interface CaptureState {
  prompt_requests: Array<Record<string, unknown>>;
  interrupt_requests: Array<Record<string, unknown>>;
  queue_requests: Array<Record<string, unknown>>;
  history_requests: Array<Record<string, unknown>>;
  queue_post_requests: Array<Record<string, unknown>>;
  queue_deletes: Array<Record<string, unknown>>;
  queue_running: unknown[];
  queue_pending: unknown[];
  interrupted_tasks: unknown[];
  removed_tasks: unknown[];
  cleared_tasks: unknown[];
}

async function captureState(): Promise<CaptureState> {
  const resp = await fetch(`${CAPTURE_URL}/__capture_state`, { cache: "no-store" });
  if (!resp.ok) throw new Error(`捕获器状态读取失败：HTTP ${resp.status}`);
  return (await resp.json()) as CaptureState;
}

const seedMessages = [
  { id: "p61-msg-user", role: "user", text: "请画这一幕" },
  {
    id: "p61-msg-assistant",
    role: "assistant",
    text: "正文第一段\n\n正文第二段",
    parts: [
      { type: "text", text: "正文第一段\n\n正文第二段" },
      {
        type: "media-slot",
        slotId: "p61-slot-1",
        status: "failed",
        kind: "image",
        error: "首帧生图失败：模拟失败",
        retryArgs: {
          prompt: "原始P",
          messageId: "p61-msg-assistant",
          slotId: "p61-slot-1",
          source: "manual",
          eventVideoMode: "firstlast",
          sceneSpec: { narrative: "剧情N" },
          finalFramePrompts: { first: FIRST_PROMPT, last: LAST_PROMPT },
          firstFrameDesc: "首帧画面",
          lastFrameDesc: "尾帧画面",
        },
      },
    ],
  },
];

test("P6.1 首尾帧空回执：一次点击只提交一次，不中断、不误伤其他任务", async ({ page, request }) => {
  test.setTimeout(180_000);
  mkdirSync(EVIDENCE_DIR, { recursive: true });

  const pageErrors: string[] = [];
  const dialogs: string[] = [];
  const browserSubmitRequests: Array<{ method: string; path: string; at: number }> = [];
  const browserInterruptRequests: Array<{ method: string; path: string; at: number }> = [];
  const browserFailureReports: Array<{ method: string; path: string; status?: number }> = [];

  page.on("pageerror", (err) => pageErrors.push(String(err)));
  page.on("dialog", (dialog) => {
    dialogs.push(dialog.message());
    void dialog.dismiss();
  });
  page.on("request", (req) => {
    try {
      const url = new URL(req.url());
      if (url.pathname === "/api/comfyui/submit") {
        browserSubmitRequests.push({ method: req.method(), path: url.pathname, at: Date.now() });
      } else if (url.pathname === "/api/comfyui/interrupt") {
        browserInterruptRequests.push({ method: req.method(), path: url.pathname, at: Date.now() });
      } else if (url.pathname === "/api/ai/image-agent/illustration-failure") {
        browserFailureReports.push({ method: req.method(), path: url.pathname });
      }
    } catch {
      /* ignore */
    }
  });
  page.on("response", (resp) => {
    try {
      const url = new URL(resp.url());
      if (url.pathname === "/api/ai/image-agent/illustration-failure") {
        const hit = browserFailureReports.find(
          (item) => item.method === resp.request().method() && item.status === undefined,
        );
        if (hit) hit.status = resp.status();
      }
    } catch {
      /* ignore */
    }
  });

  // 1) 隔离后端里种一个首尾帧失败槽（thread_id 与 ChatView 的 threadKey(repoId) 一致）
  const seedResp = await request.post("/api/ai/chat/snapshot/save", {
    data: { thread_id: REPO_ID, messages: seedMessages },
  });
  expect(seedResp.ok()).toBe(true);
  expect(await seedResp.json()).toMatchObject({ ok: true, saved: true });
  const seedChecked = await request.get(`/api/ai/chat/snapshot?thread_id=${encodeURIComponent(REPO_ID)}`);
  expect(seedChecked.ok()).toBe(true);
  const seedCheckedJson = await seedChecked.json();
  expect(JSON.stringify(seedCheckedJson)).toContain("首帧生图失败：模拟失败");

  // 2) 打开真实 ChatView harness；等模板列表到达并等设置水合完成
  const templatesResponsePromise = page.waitForResponse((resp) => {
    try {
      return new URL(resp.url()).pathname === "/api/workflows/templates"
        && resp.request().method() === "GET";
    } catch {
      return false;
    }
  }, { timeout: 60_000 });
  const params = new URLSearchParams({ repoId: REPO_ID, repoName: REPO_NAME });
  await page.goto(`/e2e-manual/fabric-approval.html?${params.toString()}`);
  const templatesResp = await templatesResponsePromise;
  expect(templatesResp.status()).toBe(200);
  const templatesJson = await templatesResp.json();
  expect(
    (templatesJson.items as Array<{ id?: string }>).some((item) => item.id === TEMPLATE_ID),
  ).toBe(true);

  await expect.poll(async () => page.evaluate((repoId) => {
    try {
      const raw = localStorage.getItem("demiurge_settings");
      const settings = raw ? JSON.parse(raw) : null;
      return {
        comfyuiUrl: settings?.comfyuiUrl || "",
        templateId: settings?.mediaInsert?.[repoId]?.templateId || "",
        outputDir: settings?.outputDir || "",
      };
    } catch {
      return { comfyuiUrl: "", templateId: "", outputDir: "" };
    }
  }, REPO_ID), { timeout: 30_000, intervals: [200, 500, 1000] }).toEqual({
    comfyuiUrl: CAPTURE_URL,
    templateId: TEMPLATE_ID,
    outputDir: WORKS_DIR,
  });
  // 让 React 提交水合后的 settings / templates 状态
  await page.waitForTimeout(600);

  // 3) 点击前：失败槽可见、捕获器无提交无中断、模拟的其他任务仍在运行
  const failedSlot = page.locator(".media-slot.media-slot-failed");
  await expect(failedSlot).toHaveCount(1, { timeout: 30_000 });
  await expect(failedSlot).toContainText("首帧生图失败：模拟失败");
  const retryButton = page.locator('button.media-slot-retry[aria-label="重新生成"]');
  await expect(retryButton).toHaveCount(1);
  await expect(retryButton).toBeVisible();
  const failedTextBefore = (await failedSlot.innerText()).trim();
  await page.screenshot({ path: join(EVIDENCE_DIR, "01-before-retry.png"), fullPage: true });

  const before = await captureState();
  expect(before.prompt_requests).toHaveLength(0);
  expect(before.interrupt_requests).toHaveLength(0);
  expect(before.queue_deletes).toHaveLength(0);
  expect(before.queue_running).toEqual([[0, OTHER_RUNNING_ID]]);
  expect(before.queue_pending).toEqual([]);

  // 4) 用户只点一次「重新生成」，等页面出现 pending 且捕获器收到恰好一次 /prompt
  const submitResponsePromise = page.waitForResponse((resp) => {
    try {
      return new URL(resp.url()).pathname === "/api/comfyui/submit"
        && resp.request().method() === "POST";
    } catch {
      return false;
    }
  }, { timeout: 120_000 });
  await retryButton.click();

  const pendingSlot = page.locator(".media-slot.media-slot-pending");
  await expect(pendingSlot).toBeVisible({ timeout: 10_000 });
  const pendingText = (await pendingSlot.innerText()).trim();
  expect(pendingText).toContain("插画生成中");

  await expect.poll(async () => {
    try {
      return (await captureState()).prompt_requests.length;
    } catch {
      return -1;
    }
  }, { timeout: 20_000, intervals: [200, 500, 1000] }).toBe(1);
  const midState = await captureState();
  expect(midState.prompt_requests).toHaveLength(1);
  expect(midState.interrupt_requests).toHaveLength(0);
  expect(midState.queue_deletes).toHaveLength(0);
  expect(midState.queue_running).toEqual([[0, OTHER_RUNNING_ID]]);
  expect(midState.queue_pending).toEqual([]);

  // 5) 等后端 25s 确认窗口走完：提交失败（500 提交未确认），失败槽回来且仍可手动重试
  const submitResp = await submitResponsePromise;
  const submitStatus = submitResp.status();
  let submitBody: unknown = null;
  try {
    submitBody = await submitResp.json();
  } catch {
    try {
      submitBody = await submitResp.text();
    } catch {
      submitBody = null;
    }
  }
  const submitText = typeof submitBody === "string" ? submitBody : JSON.stringify(submitBody);
  expect(submitStatus).toBe(500);
  expect(submitText).toContain("提交未确认");

  await expect(page.locator(".media-slot.media-slot-failed")).toHaveCount(1, { timeout: 15_000 });
  await expect(page.locator(".media-slot.media-slot-failed")).toContainText("首帧生图失败：");
  await expect(page.locator(".media-slot.media-slot-failed")).toContainText("提交未确认");
  const failedTextAfter = (await page.locator(".media-slot.media-slot-failed").innerText()).trim();
  await expect(page.locator('button.media-slot-retry[aria-label="重新生成"]')).toBeVisible();

  // 留出延迟重提/中断的观察窗
  await page.waitForTimeout(3_000);
  await page.screenshot({ path: join(EVIDENCE_DIR, "02-after-failure.png"), fullPage: true });

  // 6) 收尾断言：一次用户操作只产生一次实际提交，其他任务未被误伤
  const afterState = await captureState();
  expect(afterState.prompt_requests).toHaveLength(1);
  expect(afterState.interrupt_requests).toHaveLength(0);
  expect(afterState.queue_deletes).toHaveLength(0);
  expect(afterState.queue_post_requests ?? []).toHaveLength(0);
  expect(afterState.queue_running).toEqual([[0, OTHER_RUNNING_ID]]);
  expect(afterState.queue_pending).toEqual([]);
  expect(afterState.interrupted_tasks).toEqual([]);
  expect(afterState.removed_tasks).toEqual([]);
  expect(afterState.cleared_tasks).toEqual([]);
  expect(browserSubmitRequests).toHaveLength(1);
  expect(browserInterruptRequests).toHaveLength(0);
  expect(pageErrors).toEqual([]);
  expect(dialogs).toEqual([]);

  const promptRecord = afterState.prompt_requests[0] as {
    body?: {
      prompt_id?: string;
      prompt?: { "1"?: { inputs?: { text?: string } }; "9"?: { inputs?: { filename_prefix?: string } } };
    };
  };
  const promptId = String(promptRecord.body?.prompt_id || "");
  expect(promptId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
  const textNode = String(promptRecord.body?.prompt?.["1"]?.inputs?.text || "");
  const filenamePrefix = String(promptRecord.body?.prompt?.["9"]?.inputs?.filename_prefix || "");
  expect(textNode).toBe(FIRST_PROMPT);
  expect(filenamePrefix).toMatch(/^Demiurge_[0-9a-f]{12}_[0-9a-f]{8}$/);
  expect(filenamePrefix).not.toBe("E2E_P61");

  const historyPaths = afterState.history_requests.map((item) => String(item.path || ""));
  expect(historyPaths).toContain(`/history/${promptId}`);
  expect(afterState.queue_requests.length).toBeGreaterThanOrEqual(2);

  const evidence = {
    generatedAt: new Date().toISOString(),
    repoId: REPO_ID,
    repoName: REPO_NAME,
    templateId: TEMPLATE_ID,
    captureUrl: CAPTURE_URL,
    otherRunningId: OTHER_RUNNING_ID,
    before: {
      prompt_requests: before.prompt_requests.length,
      interrupt_requests: before.interrupt_requests.length,
      queue_deletes: before.queue_deletes.length,
      queue_running: before.queue_running,
      queue_pending: before.queue_pending,
    },
    mid: {
      prompt_requests: midState.prompt_requests.length,
      interrupt_requests: midState.interrupt_requests.length,
      queue_deletes: midState.queue_deletes.length,
      queue_running: midState.queue_running,
      queue_pending: midState.queue_pending,
      history_requests: midState.history_requests.length,
      queue_requests: midState.queue_requests.length,
    },
    after: {
      prompt_requests: afterState.prompt_requests.length,
      interrupt_requests: afterState.interrupt_requests.length,
      queue_deletes: afterState.queue_deletes.length,
      queue_post_requests: (afterState.queue_post_requests ?? []).length,
      queue_running: afterState.queue_running,
      queue_pending: afterState.queue_pending,
      interrupted_tasks: afterState.interrupted_tasks,
      removed_tasks: afterState.removed_tasks,
      cleared_tasks: afterState.cleared_tasks,
      history_requests: afterState.history_requests.length,
      queue_requests: afterState.queue_requests.length,
    },
    pendingText,
    failedTextBefore,
    failedTextAfter,
    submitResponse: { status: submitStatus, body: submitBody },
    browserSubmitRequests,
    browserInterruptRequests,
    browserFailureReports,
    pageErrors,
    dialogs,
    prompt: {
      prompt_id: promptId,
      textNode,
      filenamePrefix,
      historyPathsPolled: historyPaths,
      queueRequestsCount: afterState.queue_requests.length,
    },
  };
  writeFileSync(join(EVIDENCE_DIR, "browser_evidence.json"), JSON.stringify(evidence, null, 2), "utf-8");
});
