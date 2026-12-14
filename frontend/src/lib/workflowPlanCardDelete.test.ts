// 编排计划卡「删除」的墓碑契约（2026-11-30）。
//
// 用户实锤：「输入口编排怎么不能像正常消息一样编辑删除」。
// 光加按钮不够——计划卡背后有一个**还在跑的后台任务**，它拿到终态后会按
// messageId 回填。删了消息却不管任务 ⇒ 卡被删掉后自己又长回来。
//
// 这里锁三件事：
// ① 删除时注销 task 对照（之后 reconcile 不会再为它打接口）；
// ② 已删除的占位不再重接监听（resumePlanWatch 不订阅）；
// ③ 监听回调即使已经挂上、终态迟到，也**不回填**。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatMessage } from "../types/chat";
import { resetPlanWatchersForTests, watchPlanTask } from "./workflowPlanWatcher";
import {
  isPlanDeleted,
  markPlanDeleted,
  recallPlanTask,
  rememberPlanTask,
  resetPlanTasksForTests,
} from "./workflowPlanTaskRegistry";
import { reconcilePlanMessages, resumePlanWatch } from "./workflowPlanRecovery";
import { WORKFLOW_PLANNING_PLACEHOLDER } from "./workflowOrchestration";

const H = vi.hoisted(() => ({
  calls: [] as string[],
  status: "running" as "running" | "done" | "failed",
  plan: null as unknown,
}));

vi.mock("../api/ai", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    fetchWorkflowPortsTask: async (taskId: string) => {
      H.calls.push(`fetch:${taskId}`);
      return { task_id: taskId, status: H.status, plan: H.plan, error: "" };
    },
  };
});

const PLACEHOLDER: ChatMessage = {
  id: "msg-1", role: "assistant", text: WORKFLOW_PLANNING_PLACEHOLDER,
};

beforeEach(() => {
  vi.useFakeTimers();
  H.calls = [];
  H.status = "running";
  H.plan = { summary: "计划", ops: [{ node_id: "168", action: "set_widget", input: "value", value: "x" }] };
  resetPlanWatchersForTests();
  resetPlanTasksForTests();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("编排计划删除后的墓碑", () => {
  it("删除会注销 task 对照，之后 recall 拿不到", () => {
    rememberPlanTask("msg-1", "task-1", "card-1");
    expect(recallPlanTask("msg-1")).toBe("task-1");

    markPlanDeleted("msg-1");

    expect(isPlanDeleted("msg-1")).toBe(true);
    expect(recallPlanTask("msg-1")).toBe("");
  });

  it("已删除的占位不再去问后端（reconcile 不白打接口）", async () => {
    rememberPlanTask("msg-1", "task-1");
    markPlanDeleted("msg-1");

    const out = await reconcilePlanMessages([PLACEHOLDER]);

    expect(H.calls).toHaveLength(0);
    expect(out[0].text).toBe(WORKFLOW_PLANNING_PLACEHOLDER);  // 原样返回，没被判成「已中断」
  });

  it("已删除的占位不再重接监听（resumePlanWatch 不订阅）", () => {
    rememberPlanTask("msg-1", "task-1");
    markPlanDeleted("msg-1");
    const setMessages = vi.fn();

    resumePlanWatch([PLACEHOLDER], "thread-1", setMessages);

    vi.advanceTimersByTime(10_000);
    expect(H.calls).toHaveLength(0);       // 一次都没轮询
    expect(setMessages).not.toHaveBeenCalled();
  });

  it("★ 监听已挂上、后来才删除：终态迟到也不回填（不许复活）", async () => {
    rememberPlanTask("msg-1", "task-1");
    const setMessages = vi.fn();

    // 先按正常流程接上监听（此刻还没删）
    resumePlanWatch([PLACEHOLDER], "thread-1", setMessages);
    // 用户随后删掉这张卡
    markPlanDeleted("msg-1");
    // 后台任务这时才跑完
    H.status = "done";

    await vi.advanceTimersByTimeAsync(2_000);

    expect(setMessages).not.toHaveBeenCalled();  // 没有任何回填
  });

  it("对照：没删除时同样流程会正常回填（证明上面不是假阴性）", async () => {
    rememberPlanTask("msg-1", "task-1");
    const setMessages = vi.fn();
    resumePlanWatch([PLACEHOLDER], "thread-1", setMessages);
    H.status = "done";

    await vi.advanceTimersByTimeAsync(2_000);

    expect(setMessages).toHaveBeenCalled();
    const updater = setMessages.mock.calls[0][0] as (p: ChatMessage[]) => ChatMessage[];
    const next = updater([PLACEHOLDER]);
    expect(next[0].portsPlan?.summary).toBe("计划");
    expect(next[0].text).toBe("");
  });

  it("resetPlanTasksForTests 同时清墓碑（避免用例间串味）", () => {
    markPlanDeleted("msg-1");
    expect(isPlanDeleted("msg-1")).toBe(true);
    resetPlanTasksForTests();
    expect(isPlanDeleted("msg-1")).toBe(false);
  });
});

describe("watchPlanTask 自身不会被删除影响", () => {
  it("直接订阅的监听仍会收到终态（墓碑只挡回填，不挡轮询机制本身）", async () => {
    const onDone = vi.fn();
    watchPlanTask("task-9", { onDone });
    H.status = "done";

    await vi.advanceTimersByTimeAsync(2_000);

    expect(onDone).toHaveBeenCalledTimes(1);
  });
});
