// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { HomeLauncher, type HomeLauncherProps } from "./HomeLauncher";
import { type Repo } from "../stores/repos";
import { type Settings } from "../stores/settings";
import { type Generation } from "../api/ai/rag";
import { type HomeRecentAssetsState } from "../lib/useHomeRecentAssets";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// useHomeRecentAssets 真实实现在 useHomeRecentAssets.test.ts 单测（含过期响应/防抖刷新）；
// 这里只锁组件接线：状态怎么渲染、动作怎么回调、取数门禁（hydrated && repos.length>0）怎么传。
const H = vi.hoisted(() => ({
  state: {
    status: "ready",
    items: [],
    reload: () => {},
  } as HomeRecentAssetsState,
  lastArgs: null as unknown[] | null,
}));

vi.mock("../lib/useHomeRecentAssets", () => ({
  useHomeRecentAssets: (...args: unknown[]) => { H.lastArgs = args; return H.state; },
}));

let container: HTMLDivElement;
let root: Root;
let lastProps: HomeLauncherProps | null = null;

const now = Date.now();
const repoA: Repo = { id: "repo-a", name: "仓库甲", createdAt: now - 86400000 };
const workA1: Repo = { id: "work-a1", name: "作品一号", parentId: "repo-a", createdAt: now - 4000, lastUsedAt: now - 1000 };
const workA2: Repo = { id: "work-a2", name: "作品二号", parentId: "repo-a", createdAt: now - 3000, lastUsedAt: now - 2000 };

const gen = (id: string, patch: Partial<Generation> = {}): Generation => ({
  id, prompt: "", image_url: `file://${id}.png`, tags: [], created_at: now - 1000, ...patch,
});

function makeSettings(patch: Partial<Settings> = {}): Settings {
  return {
    outputDir: "", characterDir: "", chatModels: [], activeChatModelId: "",
    ...patch,
  } as unknown as Settings;
}

function mount(overrides: Partial<HomeLauncherProps> = {}) {
  const props: HomeLauncherProps = {
    hydrated: true,
    repos: [],
    topRepos: [],
    recentWorks: [],
    settings: makeSettings(),
    coverOf: () => undefined,
    onCharacterCards: vi.fn(),
    onWorldbook: vi.fn(),
    onPreset: vi.fn(),
    onNewRepo: vi.fn(),
    onOpenWork: vi.fn(),
    onBrowseWorks: vi.fn(),
    onBrowseAssets: vi.fn(),
    onOpenAsset: vi.fn(),
    onGuide: vi.fn(),
    onSettings: vi.fn(),
    ...overrides,
  };
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root.render(<HomeLauncher {...props} />); });
  lastProps = props;
  return props;
}

// mock 的 hook 每次渲染读 H.state：改完状态用同一份 props 重渲染即可换态
function rerender() {
  act(() => { root.render(<HomeLauncher {...lastProps!} />); });
}

function clickButton(text: string) {
  const btn = [...container.querySelectorAll("button")].find((b) => b.textContent?.includes(text));
  expect(btn, `按钮「${text}」应存在`).toBeTruthy();
  act(() => { btn!.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  H.lastArgs = null;
});

describe("HomeLauncher 未就绪态", () => {
  it("hydrated=false 只渲染入口卡与恢复提示，不出首跑引导也不出继续创作/资产区", () => {
    mount({ hydrated: false });
    expect(container.textContent).toContain("正在恢复仓库与作品");
    expect(container.textContent).toContain("角色卡");
    expect(container.textContent).not.toContain("开始你的第一部作品");
    expect(container.textContent).not.toContain("继续创作");
    expect(container.textContent).not.toContain("资产管理");
  });
});

describe("HomeLauncher 首跑态（0 仓库）", () => {
  it("渲染三步引导；路径/模型未配置时前两步未完成", () => {
    mount();
    expect(container.textContent).toContain("开始你的第一部作品");
    const steps = container.querySelectorAll(".home-step");
    expect(steps.length).toBe(3);
    expect(steps[0].classList.contains("is-done")).toBe(false);
    expect(steps[1].classList.contains("is-done")).toBe(false);
    expect(container.textContent).toContain("配置仓库与素材路径");
    expect(container.textContent).toContain("配置对话模型");
    expect(container.textContent).toContain("创建第一个仓库与作品");
    // 三张素材入口卡保留；标题从「素材管理」同步为「资产管理」
    expect(container.textContent).toContain("资产管理");
    expect(container.textContent).toContain("世界书");
    expect(container.textContent).toContain("预设");
  });

  it("路径与模型已配置时对应步骤标记完成、按钮变「查看」", () => {
    mount({
      settings: makeSettings({
        outputDir: "D:/works", characterDir: "D:/cards",
        chatModels: [{ id: "m1", modelName: "test-model", baseUrl: "http://x", apiKey: "k" }],
        activeChatModelId: "m1",
      } as Partial<Settings>),
    });
    const steps = container.querySelectorAll(".home-step");
    expect(steps[0].classList.contains("is-done")).toBe(true);
    expect(steps[1].classList.contains("is-done")).toBe(true);
    expect([...container.querySelectorAll(".home-step-actions button")].filter((b) => b.textContent === "查看").length).toBe(2);
  });

  it("动作接线：去配置→设置面板、新建仓库、从角色卡创建、新手指引", () => {
    const props = mount();
    const configBtns = [...container.querySelectorAll("button")].filter((b) => b.textContent === "去配置");
    expect(configBtns.length).toBe(2);
    act(() => { configBtns[0].dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(props.onSettings).toHaveBeenCalledWith("paths");
    act(() => { configBtns[1].dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(props.onSettings).toHaveBeenCalledWith("models");
    clickButton("新建仓库");
    expect(props.onNewRepo).toHaveBeenCalledTimes(1);
    clickButton("从角色卡创建");
    expect(props.onCharacterCards).toHaveBeenCalledTimes(1);
    clickButton("新手指引");
    expect(props.onGuide).toHaveBeenCalledTimes(1);
  });
});

// 首跑门禁 = 三步引导的 done 判定（outputDir+characterDir 双字段 / chatModels+activeChatModel().modelName）。
// 2026-11-18 审计补边界：全空/全配好两端之外，半配置与回退接线也要锁死。
describe("HomeLauncher 首跑门禁边界", () => {
  it("路径门禁：只配 outputDir 不算完成（outputDir 与 characterDir 缺一不可）", () => {
    mount({ settings: makeSettings({ outputDir: "D:/works" }) });
    const steps = container.querySelectorAll(".home-step");
    expect(steps[0].classList.contains("is-done")).toBe(false);
    expect(steps[0].querySelector("button")?.textContent).toBe("去配置");
  });

  it("路径门禁：只配 characterDir 同样不算完成", () => {
    mount({ settings: makeSettings({ characterDir: "D:/cards" }) });
    const steps = container.querySelectorAll(".home-step");
    expect(steps[0].classList.contains("is-done")).toBe(false);
  });

  it("模型门禁：chatModels 非空但激活项 modelName 为空不算完成", () => {
    mount({ settings: makeSettings({
      chatModels: [{ id: "m1", modelName: "", baseUrl: "http://x", apiKey: "k" }],
      activeChatModelId: "m1",
    }) });
    const steps = container.querySelectorAll(".home-step");
    expect(steps[1].classList.contains("is-done")).toBe(false);
    expect(steps[1].querySelector("button")?.textContent).toBe("去配置");
  });

  it("模型门禁：activeChatModelId 失配回退首个模型判定（activeChatModel 接线）", () => {
    mount({ settings: makeSettings({
      chatModels: [{ id: "m1", modelName: "fallback-model", baseUrl: "http://x", apiKey: "k" }],
      activeChatModelId: "deleted-id",
    }) });
    const steps = container.querySelectorAll(".home-step");
    expect(steps[1].classList.contains("is-done")).toBe(true);
    expect(steps[1].querySelector("button")?.textContent).toBe("查看");
  });

  it("混合门禁态：步骤与按钮逐项判定互不污染，动作接线逐键不变", () => {
    const props = mount({ settings: makeSettings({ outputDir: "D:/works", characterDir: "D:/cards" }) });
    const steps = container.querySelectorAll(".home-step");
    expect(steps[0].classList.contains("is-done")).toBe(true);
    expect(steps[1].classList.contains("is-done")).toBe(false);
    const seeBtn = steps[0].querySelector("button")!;
    const goBtn = steps[1].querySelector("button")!;
    expect(seeBtn.textContent).toBe("查看");
    expect(goBtn.textContent).toBe("去配置");
    act(() => { seeBtn.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(props.onSettings).toHaveBeenCalledWith("paths");
    act(() => { goBtn.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(props.onSettings).toHaveBeenCalledWith("models");
  });
});

// 资产摘要取数门禁：useHomeRecentAssets 第三参 enabled = hydrated && repos.length>0。
// 未水合就打资产接口会让空态/错误态在首帧闪现（2026-11-17 防闪换合同的一部分）。
describe("HomeLauncher 资产摘要取数门禁接线", () => {
  it("hydrated=false 不取数（仓库表未恢复前不打资产接口）", () => {
    mount({ hydrated: false, repos: [repoA] });
    expect(H.lastArgs?.[2]).toBe(false);
  });

  it("hydrated 但 0 仓库不取数（首跑态不走资产接口）", () => {
    mount({ hydrated: true, repos: [] });
    expect(H.lastArgs?.[2]).toBe(false);
  });

  it("hydrated 且有仓库才启用；仓库表按引用原样透传", () => {
    const props = mount({ hydrated: true, repos: [repoA], topRepos: [repoA] });
    expect(H.lastArgs?.[2]).toBe(true);
    expect(H.lastArgs?.[0]).toBe(props.repos);
  });
});

describe("HomeLauncher 老用户工作台（有仓库）", () => {
  it("继续创作按最近排序渲染，点击带父仓库 id 进作品", () => {
    const props = mount({
      repos: [repoA, workA1, workA2],
      topRepos: [repoA],
      recentWorks: [workA2, workA1],
    });
    expect(container.textContent).toContain("继续创作");
    const cards = [...container.querySelectorAll(".home-recent-card")];
    expect(cards.length).toBe(2);
    expect(cards[0].textContent).toContain("作品二号");
    expect(cards[0].textContent).toContain("仓库甲");
    act(() => { cards[0].dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(props.onOpenWork).toHaveBeenCalledWith("repo-a", "work-a2");
    // 区头「全部作品」链接仍接 assets/works
    clickButton("全部作品");
    expect(props.onBrowseWorks).toHaveBeenCalledTimes(1);
  });

  it("仓库 chips 不再出现；新建仓库上移页头；快捷管理与新手指引保留", () => {
    const props = mount({
      repos: [repoA, workA1],
      topRepos: [repoA],
      recentWorks: [],
    });
    // recentWorks 为空时不出继续创作横滑条（提示文案里可以提「继续创作」）
    expect(container.querySelector(".home-recent-row")).toBeNull();
    expect(container.querySelector(".home-repo-chip")).toBeNull();
    // 页头 actions 里的新建仓库仍可用（入口不随仓库板块消失）
    clickButton("新建仓库");
    expect(props.onNewRepo).toHaveBeenCalledTimes(1);
    // 图标与文字不挤压：页头 .btn 非 flex，图标按仓库惯例带 verticalAlign/-2px + marginRight/4
    const headerIcon = container.querySelector(".page-actions .btn svg") as SVGElement | null;
    expect(headerIcon).not.toBeNull();
    expect(getComputedStyle(headerIcon!).marginRight).toBe("4px");
    // 快捷管理三入口（紧凑版）
    expect(container.textContent).toContain("快捷管理");
    expect(container.textContent).toContain("角色卡");
    expect(container.textContent).toContain("世界书");
    expect(container.textContent).toContain("预设");
    // 底部重复的「浏览全部作品」删除，但「全部资产」与新手指引在
    expect(container.textContent).not.toContain("浏览全部作品");
    clickButton("全部资产");
    expect(props.onBrowseAssets).toHaveBeenCalledTimes(1);
    clickButton("新手指引");
    expect(props.onGuide).toHaveBeenCalledTimes(1);
  });

  it("资产管理 ready：渲染最近资产卡；卡片点击深链该资产，区头「全部资产」才进聚合页", () => {
    H.state = {
      status: "ready",
      reload: vi.fn(),
      items: [
        { gen: gen("g1", { mediaType: "image", group_path: ["炼丹素材", "厚涂精致"] }), sourceLabel: "炼丹素材 · 厚涂精致" },
        { gen: gen("g2", { mediaType: "video" }), sourceLabel: "仓库甲" },
        { gen: gen("g3", { mediaType: "audio" }), sourceLabel: "仓库甲 · 作品二号" },
      ],
    };
    const props = mount({ repos: [repoA, workA1, workA2], topRepos: [repoA], recentWorks: [] });
    const cards = [...container.querySelectorAll(".home-asset-card")];
    expect(cards.length).toBe(3);
    // 归组资产的来源标签=组路径（组优先，2026-11-18 用户定案），不是仓库·作品
    expect(cards[0].textContent).toContain("炼丹素材 · 厚涂精致");
    // 视频/音频的媒体类型差异落在缩略图节点上
    expect(cards[1].querySelector(".home-asset-badge")).not.toBeNull();
    expect(cards[2].querySelector(".home-asset-thumb.is-placeholder")).not.toBeNull();
    // 卡片点击：带完整生成记录深链（App 落组/作品 scope 并开详情弹窗），不进聚合页
    act(() => { cards[0].dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(props.onOpenAsset).toHaveBeenCalledTimes(1);
    expect((props.onOpenAsset as ReturnType<typeof vi.fn>).mock.calls[0][0]).toMatchObject({ id: "g1" });
    expect(props.onBrowseAssets).not.toHaveBeenCalled();
    // 区头「全部资产」仍是聚合页入口
    clickButton("全部资产");
    expect(props.onBrowseAssets).toHaveBeenCalledTimes(1);
  });

  it("资产管理三态可区分：加载提示 / 失败可重试 / 成功且为空才显示暂无", () => {
    mount({ repos: [repoA], topRepos: [repoA], recentWorks: [] });

    H.state = { status: "loading", items: [], reload: vi.fn() };
    rerender();
    expect(container.textContent).toContain("正在加载最近资产");
    expect(container.textContent).not.toContain("暂无资产");

    const reload = vi.fn();
    H.state = { status: "error", items: [], reload };
    rerender();
    expect(container.textContent).toContain("最近资产加载失败");
    expect(container.textContent).not.toContain("正在加载最近资产");
    act(() => { clickButton("重试"); });
    expect(reload).toHaveBeenCalledTimes(1);

    H.state = { status: "ready", items: [], reload: vi.fn() };
    rerender();
    expect(container.textContent).toContain("暂无资产");
  });
});
