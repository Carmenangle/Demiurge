// 编排任务监听的行为网（2026-11-29 第二轮）。
//
// 锁的是一个真实缺陷：第一轮把编排改成后端后台任务后，前端**只提交不等待**——
// 结果进了快照，但当前页面的 messages 没人更新，用户不切页面就永远卡在
// 「正在编排工作流输入口…」。这比改造前更糟（原来是切页面才断）。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetPlanWatchersForTests, watchPlanTask } from "./workflowPlanWatcher";

const H = vi.hoisted(() => ({
  calls: [] as string[],
  /** 下一次查询返回的状态；done/failed 后保持不变 */
  status: "running" as "running" | "done" | "failed",
  plan: null as unknown,
  error: "",
  throwOnFetch: false,
}));

vi.mock("../api/ai", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    fetchWorkflowPortsTask: async (taskId: string) => {
      H.calls.push(`fetch:${taskId}`);
      if (H.throwOnFetch) throw new Error("task-404");
      return {
        task_id: taskId,
        status: H.status,
        plan: H.plan,
        error: H.error,
      };
    },
  };
});

beforeEach(() => {
  vi.useFakeTimers();
  H.calls = [];
  H.status = "running";
  H.plan = null;
  H.error = "";
  H.throwOnFetch = false;
  resetPlanWatchersForTests();
});

afterEach(() => {
  resetPlanWatchersForTests();
  vi.useRealTimers();
});

describe("编排任务监听", () => {
  it("任务完成 ⇒ 回调拿到 plan（页面不切换也能收到结果）", async () => {
    H.plan = { summary: "填了提示词", ops: [{ node_id: "3", input: "text", action: "set_widget" }] };
    const onDone = vi.fn();

    watchPlanTask("task-1", { onDone });
    // 第一次轮询仍在 running
    await vi.advanceTimersByTimeAsync(1500);
    expect(onDone).not.toHaveBeenCalled();

    // 后端跑完了
    H.status = "done";
    await vi.advanceTimersByTimeAsync(1500);
    expect(onDone).toHaveBeenCalledTimes(1);
    expect(onDone.mock.calls[0][0].summary).toBe("填了提示词");
    expect(onDone.mock.calls[0][0].ops).toHaveLength(1);
  });

  it("任务失败 ⇒ 回调拿到可读原因，不悬着", async () => {
    H.status = "failed";
    H.error = "模型未配置";
    const onFailed = vi.fn();

    watchPlanTask("task-2", { onFailed });
    await vi.advanceTimersByTimeAsync(1500);
    expect(onFailed).toHaveBeenCalledWith("模型未配置");
  });

  it("任务查不到（进程重启/超龄）⇒ 回调 gone，让调用方如实显示中断", async () => {
    H.throwOnFetch = true;
    const onGone = vi.fn();

    watchPlanTask("task-3", { onGone });
    await vi.advanceTimersByTimeAsync(1500);
    expect(onGone).toHaveBeenCalledTimes(1);
  });

  it("终态后停止轮询，不再无限打后端", async () => {
    H.status = "done";
    H.plan = { summary: "", ops: [] };
    const onDone = vi.fn();

    watchPlanTask("task-4", { onDone });
    await vi.advanceTimersByTimeAsync(1500);
    const afterFirst = H.calls.length;

    await vi.advanceTimersByTimeAsync(10_000);
    expect(H.calls.length).toBe(afterFirst);
    expect(onDone).toHaveBeenCalledTimes(1);
  });

  it("多个订阅者共享同一个轮询循环", async () => {
    H.status = "done";
    H.plan = { summary: "s", ops: [] };
    const a = vi.fn();
    const b = vi.fn();

    watchPlanTask("task-5", { onDone: a });
    watchPlanTask("task-5", { onDone: b });
    await vi.advanceTimersByTimeAsync(1500);

    expect(a).toHaveBeenCalledTimes(1);
    expect(b).toHaveBeenCalledTimes(1);
    // 一个任务只该有一条轮询链
    expect(H.calls.filter((c) => c === "fetch:task-5")).toHaveLength(1);
  });

  it("取消订阅后回调不再触发，但轮询仍跑到终态（结果由快照兜底）", async () => {
    H.status = "done";
    H.plan = { summary: "s", ops: [] };
    const onDone = vi.fn();

    const stop = watchPlanTask("task-6", { onDone });
    stop();
    await vi.advanceTimersByTimeAsync(1500);
    expect(onDone).not.toHaveBeenCalled();
  });
});
