// @vitest-environment jsdom
// 2026-11-19 用户实锤：点进资产库文件夹/组偶发「共 0 条」+ 空组文案，重新刷新进入才好。
// 根因＝`laf-generation-saved` 的回调里 `setTimeout(() => refresh(), 700)` 没进 cleanup：
// 导航后旧作用域闭包照样落地，用旧作用域的结果覆盖新视图；旧作用域为空（仓库文件夹里
// 图全归了组 ⇒ ungrouped 视图 0 条）时就把新组盖成空。同族还有未捕获 cancel 的即时 refresh。
// 这里真渲染组件钉住：导航后旧作用域的任何迟到回执都不得改画面，同作用域后台刷新仍要生效。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, type ComponentProps } from "react";
import { createRoot, type Root } from "react-dom/client";

import { RepoGallery } from "./RepoGallery";
import { listGenerations, tagStats } from "../api/ai";

vi.mock("../stores/settings", () => ({
  useSettings: () => ({ settings: { outputDir: "", galleryRemoveFile: false, gbc: {} } }),
  activeVlmChat: () => null,
  vlmGapMessage: () => "",
}));
vi.mock("../api/ai", () => ({
  listGenerations: vi.fn(), deleteDoc: vi.fn(), setTags: vi.fn(), describeImage: vi.fn(),
  tagStats: vi.fn(), pruneGenerations: vi.fn(), pruneOrphanRepos: vi.fn(), searchGenerations: vi.fn(),
  setGenerationDescription: vi.fn(), indexVisualGenerations: vi.fn(), recordVisualPreference: vi.fn(),
  generateThumbs: vi.fn(), listTaggers: vi.fn(() => Promise.resolve({ items: [], default: "" })), tagGeneration: vi.fn(), describeFromTags: vi.fn(),
  listTagSnapshots: vi.fn(), activateTagSnapshot: vi.fn(), deleteTagSnapshot: vi.fn(), tagPreflight: vi.fn(),
  gbcTagAsset: vi.fn(), getGbcGraph: vi.fn(), generateMossLayout: vi.fn(), vlmCapacity: vi.fn(),
  listAssetSnapshots: vi.fn(), activateFieldSnapshot: vi.fn(), deleteFieldSnapshot: vi.fn(),
  searchAssets: vi.fn(), listTrash: vi.fn(), restoreAsset: vi.fn(), purgeAsset: vi.fn(),
  clearTrash: vi.fn(), tagFromText: vi.fn(), describeMissingAssets: vi.fn(), importAssets: vi.fn(),
  reindexAssets: vi.fn(),
}));
vi.mock("../api/jobs", () => ({ createJob: vi.fn(), tickJob: vi.fn(), finishJob: vi.fn() }));
vi.mock("../lib/jobActivity", () => ({ subscribeJobActivities: () => () => {} }));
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
  id, repo_id: "r1", prompt: "", image_url: `/img/${id}.png`, tags: [],
  created_at: 1700000000, media_type: "image",
});
const GROUP_ITEMS = [gen("a"), gen("b")];
const EMPTY = { items: [], has_more: false, total: 0 };
const FULL = { items: GROUP_ITEMS, has_more: false, total: 2 };

let container: HTMLDivElement | null = null;
let root: Root | null = null;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
async function flush(ms = 30) { await act(async () => { await sleep(ms); }); }
async function waitFor(pred: () => boolean, ms = 2000) {
  const until = Date.now() + ms;
  while (Date.now() < until) { if (pred()) return; await flush(20); }
  throw new Error(`waitFor 超时；现场文本＝${text().slice(0, 600)}`);
}
const text = () => container?.textContent || "";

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

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
  vi.clearAllMocks();
});

describe("进组/进文件夹后，旧作用域的迟到回执不得覆盖新视图", () => {
  it("saved 事件的 700ms 延迟刷新落在导航之后：空文件夹的 0 条不许盖掉组里的 2 条", async () => {
    vi.mocked(listGenerations).mockImplementation(async (_s, _e, opts = {}) =>
      ((opts as { groupId?: string }).groupId === "g1" ? FULL : EMPTY));
    vi.mocked(tagStats).mockResolvedValue({ items: [] } as never);
    const view = await mount({ repoIds: ["r1"], ungroupedOnly: true });
    await flush();
    // 还在空文件夹作用域时来了一次出图入库事件 ⇒ 即时刷新 + 700ms 延迟刷新都挂着旧闭包
    act(() => { window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: "r1" })); });
    await flush();
    await view.rerender({ repoIds: ["r1"], groupId: "g1", groupName: "某组" });
    await waitFor(() => text().includes("共 2 条"));
    // 漏清的延迟定时器（700ms）与它自带的空重试（再 800ms）都在这一窗里落地
    await flush(1700);
    expect(text()).toContain("共 2 条");
    expect(text()).not.toContain("这个组里还没有图片");
  });

  it("saved 事件的即时刷新请求慢于导航：旧作用域回执后到也不许盖", async () => {
    let releaseOld: ((v: typeof EMPTY) => void) | null = null;
    vi.mocked(listGenerations).mockImplementation((_s, _e, opts = {}) =>
      ((opts as { groupId?: string }).groupId === "g1"
        ? Promise.resolve(FULL)
        : new Promise((r) => { releaseOld = r; })));
    vi.mocked(tagStats).mockResolvedValue({ items: [] } as never);
    const view = await mount({ repoIds: ["r1"], ungroupedOnly: true });
    await flush();
    act(() => { window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: "r1" })); });
    await flush();
    await view.rerender({ repoIds: ["r1"], groupId: "g1", groupName: "某组" });
    await waitFor(() => text().includes("共 2 条"));
    await act(async () => { releaseOld?.(EMPTY); await sleep(30); });
    await flush(900);
    expect(text()).toContain("共 2 条");
    expect(text()).not.toContain("这个组里还没有图片");
  });

  it("同作用域的后台刷新仍要生效（盖章不能把正常刷新也挡掉）", async () => {
    vi.mocked(listGenerations).mockResolvedValue(FULL as never);
    vi.mocked(tagStats).mockResolvedValue({ items: [] } as never);
    await mount({ repoIds: ["r1"], groupId: "g1", groupName: "某组" });
    await waitFor(() => text().includes("共 2 条"));
    vi.mocked(listGenerations).mockResolvedValue({
      items: [...GROUP_ITEMS, gen("c")], has_more: false, total: 3,
    } as never);
    act(() => { window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: "r1" })); });
    await waitFor(() => text().includes("共 3 条"));
  });
});