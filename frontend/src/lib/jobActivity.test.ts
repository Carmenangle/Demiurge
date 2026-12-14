// 2026-11-19 用户实锤：后台活动点「反推标签 · GBC 场景图 0/1」不跳到那张图的详情。
// 根因之一＝客户端驱动的 job（worker 跑在浏览器里）目标只有前端知道，后端 JobInfo 不带资产引用。
// 这里钉住前端目标登记：registerJobTarget/jobTarget 往返、随快照收敛（防 Map 无界增长）、
// 以及登记后 5s 宽限——job 刚建还没进首次轮询快照时，不被在途轮询误清。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const gen = (id: string) => ({
  id, repo_id: "r1", prompt: "", image_url: `/img/${id}.png`, tags: [],
  created_at: 1700000000, media_type: "image",
}) as never;

const runningJob = (id: string) => ({
  id, kind: "tag_infer", label: "反推标签 · GBC 场景图", total: 1, done: 0,
  status: "running", error: "", started_at: 0, updated_at: 0,
});

let listJobsMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  listJobsMock = vi.fn(async () => ({ jobs: [] as unknown[] }));
  vi.doMock("../api/jobs", () => ({ listJobs: listJobsMock }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.doUnmock("../api/jobs");
  vi.clearAllMocks();
});

const load = () => import("./jobActivity");

describe("jobActivity 目标登记（后台活动深链回资产详情）", () => {
  it("registerJobTarget/jobTarget 往返；未登记的 id 回 undefined", async () => {
    const m = await load();
    m.registerJobTarget("j1", gen("a"));
    expect(m.jobTarget("j1")).toMatchObject({ id: "a", repo_id: "r1" });
    expect(m.jobTarget("nope")).toBeUndefined();
    // 空 jobId 不登记（createJob 失败时 jobId 为空串）
    m.registerJobTarget("", gen("b"));
    expect(m.jobTarget("")).toBeUndefined();
  });

  it("job 离开快照且过了宽限期 ⇒ 目标被收敛清掉（防无界增长）", async () => {
    const m = await load();
    m.registerJobTarget("j1", gen("a"));
    const unsub = m.subscribeJobActivities(() => {});
    await vi.advanceTimersByTimeAsync(1);   //  flush 首次 refresh（快照为空）
    // 刚登记、还在 5s 宽限内：即便快照里没有它也不许清（在途轮询的快照可能早于 job 建立）
    expect(m.jobTarget("j1")).toBeDefined();
    await vi.advanceTimersByTimeAsync(6000);   //  过宽限 + 几轮轮询，快照仍空
    expect(m.jobTarget("j1")).toBeUndefined();
    unsub();
  });

  it("job 仍在快照里（running）⇒ 即便过了宽限期也保留目标", async () => {
    listJobsMock.mockResolvedValue({ jobs: [runningJob("j1")] });
    const m = await load();
    m.registerJobTarget("j1", gen("a"));
    const unsub = m.subscribeJobActivities(() => {});
    await vi.advanceTimersByTimeAsync(6000);
    expect(m.jobTarget("j1")).toMatchObject({ id: "a" });
    unsub();
  });

  it("后端离线（listJobs 抛错）⇒ 保留上次快照与目标，不清空", async () => {
    listJobsMock.mockRejectedValue(new Error("offline"));
    const m = await load();
    m.registerJobTarget("j1", gen("a"));
    const unsub = m.subscribeJobActivities(() => {});
    await vi.advanceTimersByTimeAsync(6000);
    expect(m.jobTarget("j1")).toBeDefined();
    unsub();
  });
});