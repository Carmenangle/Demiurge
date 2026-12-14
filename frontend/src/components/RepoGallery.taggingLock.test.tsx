// @vitest-environment jsdom
// 2026-11-19 用户实锤：同一张图正在生成 GBC 场景图，那张图的「生成场景图」按钮却还能点；
// 视觉描述同理。根因＝tagging 原是单 id（并发只锁最后一张）＋自动补 MOSS 布局只设 mossBusy
// 不设 tagging ⇒ 打开老资产自动补布局时场景图按钮照样可点。改成逐张 busy 集合后钉住：
// 在跑的那张锁、别的图不连坐仍可点；启动即标记（堵 createJob/容量探测两段 await 窗口）。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, type ComponentProps } from "react";
import { createRoot, type Root } from "react-dom/client";

import { RepoGallery } from "./RepoGallery";
import {
  listGenerations, tagStats, getGbcGraph, gbcTagAsset, generateMossLayout, vlmCapacity,
  listAssetSnapshots, listTagSnapshots, describeImage, setGenerationDescription,
} from "../api/ai";
import { createJob, tickJob, finishJob } from "../api/jobs";
import { registerJobTarget } from "../lib/jobActivity";

vi.mock("../stores/settings", () => ({
  useSettings: () => ({
    settings: {
      outputDir: "", galleryRemoveFile: false,
      gbc: { exePath: "/gbc.exe", sam3Dir: "/sam", embedDir: "/emb" },
    },
  }),
  activeVlmChat: () => ({ baseUrl: "http://localhost:11434/v1", apiKey: "", modelName: "vlm-x:latest" }),
  vlmGapMessage: () => "",
}));
vi.mock("../api/ai", () => ({
  listGenerations: vi.fn(), deleteDoc: vi.fn(), setTags: vi.fn(), describeImage: vi.fn(),
  tagStats: vi.fn(), pruneGenerations: vi.fn(), pruneOrphanRepos: vi.fn(), searchGenerations: vi.fn(),
  setGenerationDescription: vi.fn(), indexVisualGenerations: vi.fn(), recordVisualPreference: vi.fn(),
  generateThumbs: vi.fn(), listTaggers: vi.fn(() => Promise.resolve({ items: [], default: "" })),
  tagGeneration: vi.fn(), describeFromTags: vi.fn(),
  listTagSnapshots: vi.fn(), activateTagSnapshot: vi.fn(), deleteTagSnapshot: vi.fn(), tagPreflight: vi.fn(),
  gbcTagAsset: vi.fn(), getGbcGraph: vi.fn(), generateMossLayout: vi.fn(), vlmCapacity: vi.fn(),
  listAssetSnapshots: vi.fn(), activateFieldSnapshot: vi.fn(), deleteFieldSnapshot: vi.fn(),
  searchAssets: vi.fn(), listTrash: vi.fn(), restoreAsset: vi.fn(), purgeAsset: vi.fn(),
  clearTrash: vi.fn(), tagFromText: vi.fn(), describeMissingAssets: vi.fn(), importAssets: vi.fn(),
  reindexAssets: vi.fn(),
}));
vi.mock("../api/jobs", () => ({ createJob: vi.fn(), tickJob: vi.fn(), finishJob: vi.fn() }));
vi.mock("../lib/jobActivity", () => ({ subscribeJobActivities: () => () => {}, registerJobTarget: vi.fn() }));
vi.mock("../lib/imageData", () => ({ imageDataUri: vi.fn(() => Promise.resolve("data:image/png;base64,AAAA")) }));
vi.mock("../lib/overlayRoute", () => ({ useOverlayRoute: () => {} }));
vi.mock("./Lightbox", () => ({ openLightbox: vi.fn() }));
vi.mock("./RepoSyncModal", () => ({ RepoSyncModal: () => null }));
vi.mock("./Modal", () => ({ AlertModal: () => null, ConfirmModal: () => null }));
vi.mock("./CopyButton", () => ({ CopyButton: () => null }));
vi.mock("./Pager", () => ({ Pager: () => null }));
vi.mock("./canvas/ToastLayer", () => ({ ToastLayer: () => null }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const EMBED = { baseUrl: "http://localhost:11434/v1", apiKey: "", modelName: "embed-x:latest" };
const gen = (id: string) => ({
  id, repo_id: "r1", prompt: "", image_url: `/img/${id}.png`,
  tags: ["1girl", "solo"], created_at: 1700000000, media_type: "image",
});
const genA = gen("a");
const genB = gen("b");
const OUTLINE = { entities: [{ name: "e1", caption: "一个物体" }], relations: [], elapsed_s: 1, moss_items: 1 };
// 残缺：有实体、无官方布局且 layout_gap 非空 ⇒ 打开详情会自动补一次 MOSS 布局
const INCOMPLETE = { ok: true, outline: OUTLINE, layout_gap: ["e1"] };
// 完整：有布局且 gap 空 ⇒ 不自动补
const COMPLETE = { ok: true, outline: OUTLINE, moss_layout: { layout: { items: [] } }, layout_gap: [] };
const MOSS_OK = {
  ok: true, layout: { items: [] },
  parts: { style: "", caption: "", lighting: "", cast: [], items: [] },
  model: "vlm-x:latest", elapsed_s: 2, scene: {}, audit: { warnings: [] },
};
const GBC_RESULT = {
  ok: true, model: "wd14", snapshot_id: "", tags: ["1girl", "solo"], total: 2,
  outline: OUTLINE, elapsed_s: 1, warning: "",
};

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((res) => { resolve = res; });
  return { promise, resolve };
}
function makeLocalStorage() {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => (m.has(k) ? m.get(k)! : null),
    setItem: (k: string, v: string) => { m.set(k, String(v)); },
    removeItem: (k: string) => { m.delete(k); },
    clear: () => m.clear(),
    key: (i: number) => Array.from(m.keys())[i] ?? null,
    get length() { return m.size; },
  };
}

let container: HTMLDivElement | null = null;
let root: Root | null = null;
const onFocusOpened = vi.fn();

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
async function flush(ms = 30) { await act(async () => { await sleep(ms); }); }
async function waitFor(pred: () => boolean, ms = 2000) {
  const until = Date.now() + ms;
  while (Date.now() < until) { if (pred()) return; await flush(20); }
  throw new Error(`waitFor 超时；现场＝${(container?.textContent || "").slice(0, 600)}`);
}
const inModal = (sel: string) =>
  container?.querySelector<HTMLButtonElement>(`.asset-detail-modal ${sel}`) ?? null;
// 两个专属按钮的 title 取自 TAG_MODE_HINT（真模块，未 mock），前缀唯一可定位
const gbcBtn = () => inModal('button[title^="反推（GBC"]');
const descBtn = () => inModal('button[title^="视觉描述"]');
const label = (b: HTMLButtonElement | null) => b?.querySelector(".tag-pill-label")?.textContent ?? "";

type GalleryProps = ComponentProps<typeof RepoGallery>;
async function mount(props: Omit<GalleryProps, "embed">) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const render = (p: Omit<GalleryProps, "embed">) => act(async () => {
    root?.render(<RepoGallery {...p} embed={EMBED as never} enhanced />);
  });
  await render(props);
  return { rerender: render };
}

beforeEach(() => {
  vi.stubGlobal("localStorage", makeLocalStorage());
  vi.mocked(listGenerations).mockResolvedValue({ items: [genA, genB], has_more: false, total: 2 } as never);
  vi.mocked(tagStats).mockResolvedValue({ items: [] } as never);
  vi.mocked(listAssetSnapshots).mockResolvedValue({ tags: { snapshots: [], active: "" } } as never);
  vi.mocked(listTagSnapshots).mockResolvedValue({ snapshots: [], active: "" } as never);
  vi.mocked(vlmCapacity).mockResolvedValue({ local: true, concurrency: 1, reason: "" } as never);
  vi.mocked(getGbcGraph).mockResolvedValue({ ok: false } as never);
  vi.mocked(gbcTagAsset).mockResolvedValue(GBC_RESULT as never);
  vi.mocked(generateMossLayout).mockResolvedValue(MOSS_OK as never);
  vi.mocked(describeImage).mockResolvedValue({ prompt: "一段描述" } as never);
  vi.mocked(setGenerationDescription).mockResolvedValue({ ok: true } as never);
  vi.mocked(createJob).mockResolvedValue({ ok: true, job_id: "job1" } as never);
  vi.mocked(tickJob).mockResolvedValue({ ok: true } as never);
  vi.mocked(finishJob).mockResolvedValue({ ok: true } as never);
});
afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("逐张 busy 集合：在跑的那张锁场景图/描述按钮，别的图不连坐", () => {
  it("打开老资产自动补 MOSS 布局时，那张图的场景图按钮锁着（用户实锤的 bug）", async () => {
    const moss = deferred<unknown>();
    vi.mocked(getGbcGraph).mockImplementation(async (id) => (id === "a" ? INCOMPLETE : { ok: false }) as never);
    vi.mocked(generateMossLayout).mockImplementation(() => moss.promise as never);
    await mount({ repoIds: ["r1"], focusGen: genA as never, onFocusOpened });
    // 残缺存档落地 ⇒ 自动补布局 ⇒ generateMossLayout 挂起 ⇒ mossBusy[a]=true ⇒ 按钮锁
    await waitFor(() => gbcBtn()?.disabled === true);
    expect(label(gbcBtn())).toBe("生成中…");
    // 布局写完 ⇒ 解锁，变「重跑场景图」
    await act(async () => { moss.resolve(MOSS_OK); await sleep(30); });
    await waitFor(() => gbcBtn()?.disabled === false);
    expect(label(gbcBtn())).toBe("重跑场景图");
  });

  it("点「生成场景图」启动即锁（createJob 仍挂起也已锁），跑完逐张解锁", async () => {
    const job = deferred<unknown>();
    const tag = deferred<unknown>();
    const moss = deferred<unknown>();
    vi.mocked(getGbcGraph).mockResolvedValue(COMPLETE as never);   // 完整 ⇒ 不自动补
    vi.mocked(createJob).mockImplementation(() => job.promise as never);
    vi.mocked(gbcTagAsset).mockImplementation(() => tag.promise as never);
    vi.mocked(generateMossLayout).mockImplementation(() => moss.promise as never);
    await mount({ repoIds: ["r1"], focusGen: genA as never, onFocusOpened });
    await waitFor(() => label(gbcBtn()) === "重跑场景图");
    act(() => { gbcBtn()!.click(); });
    // createJob 还没回，但启动即 markTagging ⇒ 按钮已锁（await 窗口修复的判据）
    await flush();
    expect(vi.mocked(createJob)).toHaveBeenCalled();
    expect(gbcBtn()?.disabled).toBe(true);
    expect(label(gbcBtn())).toBe("生成中…");
    // 放行 createJob ⇒ 登记深链目标 ⇒ 容量探测 ⇒ gbcTagAsset 挂起：仍锁
    await act(async () => { job.resolve({ ok: true, job_id: "job1" }); await sleep(30); });
    expect(vi.mocked(registerJobTarget)).toHaveBeenCalledWith("job1", expect.objectContaining({ id: "a" }));
    expect(gbcBtn()?.disabled).toBe(true);
    // gbcTagAsset 完 ⇒ 自动接 genMossLayout（挂起）：仍锁（mossBusy）
    await act(async () => { tag.resolve(GBC_RESULT); await sleep(30); });
    expect(gbcBtn()?.disabled).toBe(true);
    // 布局完 ⇒ worker finally 逐张解锁
    await act(async () => { moss.resolve(MOSS_OK); await sleep(40); });
    await waitFor(() => gbcBtn()?.disabled === false);
    expect(label(gbcBtn())).toBe("重跑场景图");
  });

  it("一张在自动补布局时切到另一张：那张的场景图/描述按钮仍可点；切回原图仍锁", async () => {
    const moss = deferred<unknown>();
    vi.mocked(getGbcGraph).mockImplementation(async (id) => (id === "a" ? INCOMPLETE : { ok: false }) as never);
    vi.mocked(generateMossLayout).mockImplementation(() => moss.promise as never);
    const view = await mount({ repoIds: ["r1"], focusGen: genA as never, onFocusOpened });
    await waitFor(() => gbcBtn()?.disabled === true);   // A 锁着
    // 切到 B（同一组件实例 rerender，busy 按 id 隔离，不连坐）
    await view.rerender({ repoIds: ["r1"], focusGen: genB as never, onFocusOpened });
    await waitFor(() => gbcBtn() !== null);
    expect(gbcBtn()?.disabled).toBe(false);
    expect(label(gbcBtn())).toBe("生成场景图");
    expect(descBtn()?.disabled).toBe(false);
    // 切回 A：布局还在跑 ⇒ 仍锁
    await view.rerender({ repoIds: ["r1"], focusGen: genA as never, onFocusOpened });
    await waitFor(() => gbcBtn()?.disabled === true);
    await act(async () => { moss.resolve(MOSS_OK); await sleep(30); });
  });

  it("视觉描述同理：点「写描述」生成期间该按钮锁着，写完解锁变「重写描述」", async () => {
    const desc = deferred<unknown>();
    vi.mocked(getGbcGraph).mockResolvedValue({ ok: false } as never);
    vi.mocked(describeImage).mockImplementation(() => desc.promise as never);
    await mount({ repoIds: ["r1"], focusGen: genA as never, onFocusOpened });
    await waitFor(() => label(descBtn()) === "写描述");
    act(() => { descBtn()!.click(); });
    await waitFor(() => descBtn()?.disabled === true);
    expect(label(descBtn())).toBe("生成中…");
    await act(async () => { desc.resolve({ prompt: "一段自然语言描述" }); await sleep(40); });
    await waitFor(() => descBtn()?.disabled === false);
    expect(label(descBtn())).toBe("重写描述");
  });
});
