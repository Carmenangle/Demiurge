// @vitest-environment jsdom
//
// useHomeRecentAssets 特征网（2026-11-17 首页改版）：
//   ① 口径：请求范围 = 全量仓库 id、limit=10；来源标签「父仓库 · 作品」/直属仓库名。
//   ② 门禁：enabled=false 或无仓库不发请求（仓库恢复完成前不查询）。
//   ③ 过期响应丢弃：旧请求晚返回不得覆盖新结果。
//   ④ 三态与重试：首载失败 → error + reload 重试成功 → ready。
//   ⑤ 刷新：laf-generation-saved 触发 600ms 防抖后台刷新；卸载后事件不再触发。
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useHomeRecentAssets, type HomeRecentAssetsState } from "./useHomeRecentAssets";
import { type Repo } from "../stores/repos";
import { type Settings } from "../stores/settings";
import { type Generation } from "../api/ai/rag";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const H = vi.hoisted(() => ({
  /** 每次 listGenerations 的实参快照（范围/上限口径断言用） */
  calls: [] as Array<{ repoIds: string[]; limit: number }>,
  /** 排队响应：每次调用弹出一个工厂；空队 = 直接拒绝 */
  queue: [] as Array<() => { items: Generation[] } | Promise<{ items: Generation[] }>>,
}));

vi.mock("../api/ai/rag", () => ({
  listGenerations: (repoIds: unknown, _embed: unknown, opts: { limit?: number }) => {
    void _embed;
    H.calls.push({ repoIds: Array.isArray(repoIds) ? repoIds as string[] : [repoIds as string], limit: opts?.limit ?? 0 });
    const next = H.queue.shift();
    if (!next) return Promise.reject(new Error("no queued response"));
    return Promise.resolve(next());
  },
}));

let container: HTMLDivElement | null = null;
let root: Root | null = null;
let lastState: HomeRecentAssetsState | null = null;

const now = Date.now();
const parent: Repo = { id: "repo-a", name: "仓库甲", createdAt: 1 };
const work: Repo = { id: "work-1", name: "作品一号", parentId: "repo-a", createdAt: 2 };

function makeSettings(): Settings {
  return {
    outputDir: "", characterDir: "", chatModels: [], activeChatModelId: "",
    embedModel: { mode: "remote", apiKey: "", baseUrl: "http://127.0.0.1:9", modelName: "e" },
    proxyEnabled: false,
  } as unknown as Settings;
}

const gen = (id: string, repoId: string, patch: Partial<Generation> = {}): Generation => ({
  id, repo_id: repoId, prompt: "", image_url: `file://${id}.png`, tags: [], created_at: now, ...patch,
});

// Host 以 props 承载 repos/settings：同类型重渲染 = 同一 hook 实例，deps 变化触发重载
function mountHost(repos: Repo[], enabled: boolean) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const settings = makeSettings();
  const Host = (props: { repos: Repo[]; settings: Settings; enabled: boolean }) => {
    lastState = useHomeRecentAssets(props.repos, props.settings, props.enabled);
    return null;
  };
  act(() => { root!.render(<Host repos={repos} settings={settings} enabled={enabled} />); });
  return { settings, Host };
}

/** 微任务冲刷：listGenerations().then/catch 链需要几跳 */
async function flushLoads() {
  await act(async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });
}

beforeEach(() => {
  H.calls.length = 0;
  H.queue.length = 0;
  vi.useFakeTimers();
});

afterEach(() => {
  if (root) { act(() => { root!.unmount(); }); root = null; }
  if (container) { container.remove(); container = null; }
  vi.useRealTimers();
});

describe("useHomeRecentAssets 口径与门禁", () => {
  it("enabled=true 时请求全量仓库 id、limit=10，来源标签组优先、未归组区分作品与直属仓库", async () => {
    H.queue.push(() => ({
      items: [
        gen("g1", "work-1", { mediaType: "video", group_path: ["炼丹素材", "厚涂精致"] }),
        gen("g2", "repo-a"),
        gen("g3", "gone-repo"),
      ],
    }));
    const { Host, settings } = mountHost([parent, work], true);
    await flushLoads();
    expect(H.calls).toEqual([{ repoIds: ["repo-a", "work-1"], limit: 10 }]);
    expect(lastState!.status).toBe("ready");
    expect(lastState!.items.map((a) => a.gen.id)).toEqual(["g1", "g2", "g3"]);
    // 2026-11-18 用户定案：归组资产标签=组路径（图片虽在作品文件夹，首页认组）；
    // 未归组才回落「父仓库 · 作品」/ 仓库名
    expect(lastState!.items.map((a) => a.sourceLabel)).toEqual([
      "炼丹素材 · 厚涂精致", "仓库甲", "未知仓库",
    ]);
    void Host; void settings;
  });

  it("enabled=false 不发请求", () => {
    mountHost([parent, work], false);
    expect(H.calls.length).toBe(0);
    expect(lastState!.status).toBe("loading");
  });

  it("仓库表为空不发请求（首跑态）", () => {
    mountHost([], true);
    expect(H.calls.length).toBe(0);
  });
});

describe("useHomeRecentAssets 过期响应与重试", () => {
  it("旧请求晚返回不覆盖新结果", async () => {
    // 第一轮挂起（慢请求）
    let releaseOld: (value: { items: Generation[] }) => void = () => {};
    H.queue.push(() => new Promise<{ items: Generation[] }>((resolve) => { releaseOld = resolve; }));
    const { Host, settings } = mountHost([parent], true);
    await flushLoads();
    expect(lastState!.status).toBe("loading");

    // 第二轮（快请求）：repos 换新数组身份触发重载，先到先得
    H.queue.push(() => ({ items: [gen("g-new", "repo-a")] }));
    act(() => { root!.render(<Host repos={[parent]} settings={settings} enabled={true} />); });
    await flushLoads();
    expect(lastState!.status).toBe("ready");
    expect(lastState!.items.map((a) => a.gen.id)).toEqual(["g-new"]);

    // 放行慢请求：晚返回但序列号已过期，不得覆盖
    act(() => { releaseOld({ items: [gen("g-old", "repo-a")] }); });
    await flushLoads();
    expect(lastState!.items.map((a) => a.gen.id)).toEqual(["g-new"]);
  });

  it("首载失败进 error，reload 重试成功回 ready", async () => {
    const { Host, settings } = mountHost([parent], true);
    await flushLoads();  // 空队列 = 拒绝
    expect(lastState!.status).toBe("error");
    expect(lastState!.items).toEqual([]);

    H.queue.push(() => ({ items: [gen("g1", "repo-a")] }));
    await act(async () => { lastState!.reload(); await flushLoads(); });
    expect(lastState!.status).toBe("ready");
    expect(lastState!.items.map((a) => a.sourceLabel)).toEqual(["仓库甲"]);
    void Host; void settings;
  });
});

describe("useHomeRecentAssets 刷新触发", () => {
  it("laf-generation-saved 走 600ms 防抖后台刷新；卸载后不再触发", async () => {
    H.queue.push(() => ({ items: [gen("g1", "repo-a")] }));
    mountHost([parent], true);
    await flushLoads();
    expect(H.calls.length).toBe(1);

    act(() => { window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: "repo-a" })); });
    act(() => { vi.advanceTimersByTime(500); });
    expect(H.calls.length).toBe(1);  // 防抖窗内不刷新
    act(() => { window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: "repo-a" })); });
    act(() => { vi.advanceTimersByTime(600); });
    expect(H.calls.length).toBe(2);  // 重置后的 600ms 到点
    await flushLoads();
    expect(lastState!.status).toBe("ready");

    if (root) { act(() => { root!.unmount(); }); root = null; }
    act(() => { window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: "repo-a" })); });
    act(() => { vi.advanceTimersByTime(1000); });
    expect(H.calls.length).toBe(2);  // 卸载后事件不触发
  });
});
