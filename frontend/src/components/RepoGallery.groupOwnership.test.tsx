// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, type ComponentProps } from "react";
import { createRoot, type Root } from "react-dom/client";

import { RepoGallery } from "./RepoGallery";
import { listGenerations, tagStats } from "../api/ai";
import type { AssetGroupSummary } from "../api/ai/rag";
import type { RepoChoice } from "../lib/repoPickTree";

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
vi.mock("../lib/jobActivity", () => ({ subscribeJobActivities: () => () => {}, registerJobTarget: vi.fn() }));
vi.mock("../lib/overlayRoute", () => ({ useOverlayRoute: () => {} }));
vi.mock("./Lightbox", () => ({ openLightbox: vi.fn() }));
vi.mock("./RepoSyncModal", () => ({ RepoSyncModal: () => null }));
vi.mock("./Modal", () => ({ AlertModal: () => null, ConfirmModal: () => null }));
vi.mock("./CopyButton", () => ({ CopyButton: () => null }));
vi.mock("./Pager", () => ({ Pager: () => null }));
vi.mock("./canvas/ToastLayer", () => ({
  ToastLayer: ({ toasts }: { toasts: Array<{ id: number; msg: string }> }) => (
    <div>{toasts.map((toast) => <span key={toast.id}>{toast.msg}</span>)}</div>
  ),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const EMBED = { baseUrl: "http://localhost:11434/v1", apiKey: "", modelName: "embed-x:latest" };
const GEN = {
  id: "asset-1", repo_id: "repo-current", prompt: "", image_url: "/img/asset-1.png",
  tags: [], created_at: 1700000000, media_type: "image",
};
const GROUP = (id: string, name: string, parent_id = "", repo_id = ""): AssetGroupSummary => ({
  id, name, parent_id, repo_id, created_at: 1, count: 0, latest: null,
});
const GROUPS = [
  GROUP("group-home", "角色组", "", "repo-child"),
  GROUP("group-child", "子组", "group-home"),
  GROUP("group-root", "根目录组"),
  GROUP("group-other", "另一仓库组", "", "repo-other"),
];
const REPO_CHOICES: RepoChoice[] = [
  { id: "repo-current", name: "仓库甲", kind: "repo" },
  { id: "repo-child", name: "小仓库乙", parentId: "repo-current", kind: "repo" },
  { id: "repo-other", name: "仓库丙", kind: "repo" },
];

let container: HTMLDivElement | null = null;
let root: Root | null = null;
const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
async function flush(ms = 30) { await act(async () => { await sleep(ms); }); }
async function waitFor(predicate: () => boolean) {
  const until = Date.now() + 2000;
  while (Date.now() < until) {
    if (predicate()) return;
    await flush(20);
  }
  throw new Error(`waitFor 超时；现场＝${container?.textContent || ""}`);
}
const button = (label: string) =>
  Array.from(container?.querySelectorAll<HTMLButtonElement>("button") || [])
    .find((item) => item.textContent?.includes(label)) ?? null;

type GalleryProps = ComponentProps<typeof RepoGallery>;
async function mount(props: Partial<GalleryProps> = {}) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(<RepoGallery
      repoIds={["repo-current", "repo-child", "repo-other"]}
      embed={EMBED as never}
      enhanced
      assetGroups={GROUPS}
      repoChoices={REPO_CHOICES}
      onMoveToGroup={vi.fn(async () => 1)}
      onCreateGroup={vi.fn(async () => GROUP("group-created", "新组"))}
      {...props}
    />);
  });
  await waitFor(() => Boolean(container?.textContent?.includes("共 1 条")));
}
async function openMoveMenu() {
  act(() => { button("批量选择")?.click(); });
  await flush();
  act(() => { button("选本页")?.click(); });
  await flush();
  act(() => { button("转移到组")?.click(); });
  await waitFor(() => Boolean(container?.querySelector(".asset-move-menu")));
}

beforeEach(() => {
  vi.stubGlobal("localStorage", {
    getItem: () => null, setItem: () => {}, removeItem: () => {}, clear: () => {},
  });
  vi.mocked(listGenerations).mockResolvedValue({ items: [GEN], has_more: false, total: 1 } as never);
  vi.mocked(tagStats).mockResolvedValue({ items: [] } as never);
});
afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null;
  root = null;
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe("转移菜单的组归属与新建组仓库选择", () => {
  it("仓库下的组显示完整仓库路径 / 组路径，根目录组不伪加仓库", async () => {
    await mount();
    await openMoveMenu();
    const menu = container?.querySelector(".asset-move-menu");
    expect(menu?.textContent).toContain("仓库甲 / 小仓库乙 / 角色组");
    expect(menu?.textContent).toContain("仓库甲 / 小仓库乙 / 角色组 / 子组");
    expect(menu?.textContent).toContain("仓库丙 / 另一仓库组");
    expect(menu?.textContent).toContain("根目录组");
    expect(container?.querySelector<HTMLSelectElement>('select[aria-label="新组归属仓库"]')?.value).toBe("");
  });

  it("新建组并转移可选择其他仓库，默认当前仓库，实际下发所选 repo_id", async () => {
    const onCreateGroup = vi.fn(async () => GROUP("group-created", "新组", "", "repo-other"));
    const onMoveToGroup = vi.fn(async () => 1);
    await mount({ newGroupRepoId: "repo-current", onCreateGroup, onMoveToGroup });
    await openMoveMenu();
    const picker = container?.querySelector<HTMLSelectElement>('select[aria-label="新组归属仓库"]');
    expect(picker).not.toBeNull();
    expect(picker?.value).toBe("repo-current");
    expect(Array.from(picker?.options || []).map((option) => option.textContent)).toContain("仓库丙");
    expect(Array.from(picker?.options || []).map((option) => option.textContent)).toContain("仓库甲 / 小仓库乙");
    await act(async () => {
      if (picker) {
        picker.value = "repo-other";
        picker.dispatchEvent(new Event("change", { bubbles: true }));
      }
      const input = container?.querySelector<HTMLInputElement>('.asset-move-new input');
      if (input) {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        setter?.call(input, "新组");
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
      await sleep(0);
    });
    await act(async () => { button("新建")?.click(); await sleep(30); });
    expect(onCreateGroup).toHaveBeenCalledWith("新组", undefined, "repo-other");
    expect(onMoveToGroup).toHaveBeenCalledWith(["asset-1"], "group-created");
    expect(container?.textContent).toContain("已把 1 张转移到组「仓库丙 / 新组」");
  });

  it("组内新建的是子组：不显示仓库选择，归属由父组继承", async () => {
    const onCreateGroup = vi.fn(async () => GROUP("group-created", "子组", "group-home"));
    await mount({ groupId: "group-home", groupName: "角色组", onCreateGroup });
    await openMoveMenu();
    expect(container?.querySelector('select[aria-label="新组归属仓库"]')).toBeNull();
    const input = container?.querySelector<HTMLInputElement>('.asset-move-new input');
    expect(input?.placeholder).toContain("新建子组并转移");
    await act(async () => {
      if (input) {
        const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
        setter?.call(input, "子组");
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
      await sleep(0);
    });
    await act(async () => { button("新建")?.click(); await sleep(30); });
    expect(onCreateGroup).toHaveBeenCalledWith("子组", "group-home", undefined);
    expect(container?.textContent).toContain("已把 1 张转移到组「仓库甲 / 小仓库乙 / 角色组 / 子组」");
  });
});
