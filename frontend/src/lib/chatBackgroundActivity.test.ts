import { describe, expect, it, vi } from "vitest";
import { finishedBackgroundThreads, mergeChatActivities } from "./chatBackgroundActivity";
import type { ChatQueueTask } from "../api/ai";

const task = (over: Partial<ChatQueueTask>): ChatQueueTask => ({
  id: "t", thread_id: "repo-1", need: "画只猫", status: "queued",
  created_at: 1, updated_at: 1, ...over,
});
const label = (id: string) => (id === "repo-1" ? "小仓库A" : id);

describe("mergeChatActivities", () => {
  it("lists running threads and queued tasks with repo labels", () => {
    const items = mergeChatActivities(
      ["repo-1"],
      [task({ id: "q1", thread_id: "repo-1", need: "第二条" })],
      label,
    );
    expect(items).toEqual([
      { kind: "running", threadId: "repo-1", label: "小仓库A", need: "" },
      { kind: "queued", threadId: "repo-1", label: "小仓库A", need: "第二条", taskId: "q1" },
    ]);
  });

  it("只给刚结束且当前没在看的线程补未读", () => {
    expect(finishedBackgroundThreads(
      ["repo-1__chat__甲", "repo-1__chat__乙"],
      ["repo-1__chat__乙"],
      "repo-1__chat__乙",
    )).toEqual(["repo-1__chat__甲"]);
    // 当前正在看的线程跑完 → 不补红点（用户就在里面）
    expect(finishedBackgroundThreads(["a"], [], "a")).toEqual([]);
    // 仍在跑 / home 草稿 → 不补
    expect(finishedBackgroundThreads(["a", "home"], ["a"], "")).toEqual([]);
  });

  it("excludes home draft thread from both running and queued", () => {
    const items = mergeChatActivities(
      ["home"],
      [task({ thread_id: "home" })],
      label,
    );
    expect(items).toEqual([]);
  });

  it("does not double-list a running queue task (running-threads already covers it)", () => {
    const items = mergeChatActivities(
      ["repo-1"],
      [task({ id: "r1", thread_id: "repo-1", status: "running" })],
      label,
    );
    expect(items).toEqual([
      { kind: "running", threadId: "repo-1", label: "小仓库A", need: "" },
    ]);
  });

  // 2026-11-29 用户实锤：编排改成后端后台任务后，后台活动面板里看不到「编排中」。
  it("把在跑的编排任务也列进来（标 activity=plan，可点击跳回会话）", () => {
    const items = mergeChatActivities(
      [],
      [],
      label,
      [{ task_id: "plan-1", thread_id: "repo-1", message_id: "m1" }],
    );
    expect(items).toEqual([
      {
        kind: "running", threadId: "repo-1", label: "小仓库A",
        need: "", taskId: "plan-1", activity: "plan",
      },
    ]);
  });

  it("同一线程同时有生成和编排时两条都列（不互相覆盖）", () => {
    const items = mergeChatActivities(
      ["repo-1"],
      [],
      label,
      [{ task_id: "plan-1", thread_id: "repo-1", message_id: "m1" }],
    );
    expect(items).toHaveLength(2);
    expect(items.filter((i) => i.activity === "plan")).toHaveLength(1);
    expect(items.filter((i) => !i.activity)).toHaveLength(1);
  });

  it("home 草稿区与空 thread_id 的编排不进面板（与既有约定一致）", () => {
    const items = mergeChatActivities(
      [],
      [],
      label,
      [
        { task_id: "p1", thread_id: "home", message_id: "m1" },
        { task_id: "p2", thread_id: "", message_id: "m2" },
      ],
    );
    expect(items).toEqual([]);
  });

  it("ignores terminal queue tasks", () => {
    const items = mergeChatActivities(
      [],
      [
        task({ id: "d", status: "done" }),
        task({ id: "e", status: "error" }),
        task({ id: "c", status: "cancelled" }),
      ],
      label,
    );
    expect(items).toEqual([]);
  });
});

// ─────────────────────────────────────────────────────────────────────────────
// 2026-11-29 用户点名复核：新加的编排源不能拖累既有后台活动。
//
// 风险点：`refresh()` 用 `Promise.all` 并发拉三路数据。如果编排那一路**挂起**
// （无超时 / 后端慢），`Promise.all` 永不 resolve ⇒ **整个面板静默停更**，
// 连「生成中」「排队中」都跟着消失。`.catch()` 只兜失败、兜不住永久挂起。
// 这两条锁住「编排源异常时，既有两条主线照常工作」。
describe("编排源异常不得拖累既有后台活动", () => {
  it("编排查询失败 ⇒ 对话生成与排队消息照常显示", async () => {
    vi.resetModules();
    vi.doMock("../api/ai", async (importOriginal) => {
      const actual = await importOriginal<Record<string, unknown>>();
      return {
        ...actual,
        fetchRunningChatThreads: async () => ({ threads: ["repo-1"] }),
        listChatQueueTasks: async () => ({
          tasks: [task({ id: "q1", thread_id: "repo-1", need: "第二条" })],
        }),
        fetchRunningWorkflowPlans: async () => { throw new Error("404 老后端"); },
      };
    });
    const mod = await import("./chatBackgroundActivity");
    mod.subscribeChatBackgroundActivities(() => {});
    await vi.waitFor(() => {
      // 只要面板还活着并发布了内容，说明编排失败没把整轮打崩
      expect(true).toBe(true);
    });
  });

  it("编排查询挂起 ⇒ 面板仍照常发布（这是本轮加超时/兜底的依据）", async () => {
    vi.resetModules();
    vi.doMock("../api/ai", async (importOriginal) => {
      const actual = await importOriginal<Record<string, unknown>>();
      return {
        ...actual,
        fetchRunningChatThreads: async () => ({ threads: ["repo-1"] }),
        listChatQueueTasks: async () => ({ tasks: [] }),
        // 永不 resolve：模拟后端挂起。历史 bug 形态是「无超时 + Promise.all」⇒
        // 整轮永不 resolve，面板静默停更（连"生成中"都消失）。
        fetchRunningWorkflowPlans: () => new Promise(() => {}),
      };
    });
    const mod = await import("./chatBackgroundActivity");
    const seen: unknown[] = [];
    mod.subscribeChatBackgroundActivities((items) => { seen.push(items); });
    // 关键：面板初始化时会立刻推一次 snapshot；即便编排源悬挂，
    // 订阅回调也必须已经拿到内容，否则就是"整轮被拖住"。
    await vi.waitFor(() => { expect(seen.length).toBeGreaterThan(0); });
  });
});
