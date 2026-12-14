// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { RepoDetailView, ReposView } from "./RepoViews";
import { type Repo } from "../../stores/repos";
import { type Settings } from "../../stores/settings";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

const settings = { embedModel: "", outputDir: "" } as unknown as Settings;
const repo: Repo = { id: "repo-a", name: "仓库甲", createdAt: Date.now() };
const work: Repo = { id: "work-a", name: "作品一号", parentId: "repo-a", createdAt: Date.now() };

function mountDetail(overrides: { children?: Repo[]; onBrowseCards?: () => void } = {}) {
  const props = {
    repo,
    children: overrides.children ?? [],
    coverOf: () => undefined,
    settings,
    onBack: vi.fn(),
    onOpen: vi.fn(),
    onBind: vi.fn(),
    onRename: vi.fn(),
    onDelete: vi.fn(),
    onNewSub: vi.fn(),
    onBrowseCards: overrides.onBrowseCards ?? vi.fn(),
  };
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root.render(<RepoDetailView {...props} />); });
  return props;
}

function mountRepos(repos: Repo[]) {
  const props = {
    repos,
    title: "作品仓库",
    coverOf: () => undefined,
    onOpen: vi.fn(),
    onBind: vi.fn(),
    onRename: vi.fn(),
    onDelete: vi.fn(),
    onNew: vi.fn(),
    childrenOf: () => [],
    settings,
  };
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root.render(<ReposView {...props} />); });
  return props;
}

function clickButton(text: string) {
  const btn = [...container.querySelectorAll("button")].find((b) => b.textContent?.includes(text));
  expect(btn, `按钮「${text}」应存在`).toBeTruthy();
  act(() => { btn!.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
});

describe("RepoDetailView 空态（选了仓库、没有作品）", () => {
  it("术语统一为「作品」，空态带内联新建/从角色卡创建动作", () => {
    const props = mountDetail();
    expect(container.textContent).toContain("还没有作品");
    expect(container.textContent).not.toContain("小仓库");
    const actions = container.querySelector(".empty-state-actions");
    expect(actions).toBeTruthy();
    expect(actions!.textContent).toContain("新建作品");
    expect(actions!.textContent).toContain("从角色卡创建");
    clickButton("从角色卡创建");
    expect(props.onBrowseCards).toHaveBeenCalledTimes(1);
    // 空态内联「新建作品」（页头还有一个同名按钮，点第一个=页头）
    const newBtns = [...actions!.querySelectorAll("button")];
    act(() => { newBtns[0].dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(props.onNewSub).toHaveBeenCalledTimes(1);
  });

  it("有作品但搜索无结果：只给无结果文案，不出新建动作", () => {
    mountDetail({ children: [work] });
    const input = container.querySelector("input") as HTMLInputElement;
    // React 受控输入：要走原生 setter 再派 input 事件，直接赋 value 不会触发 onChange
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
    act(() => {
      setter.call(input, "不存在的名字");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(container.textContent).toContain("没有名称含「不存在的名字」的作品");
    expect(container.querySelector(".empty-state-actions")).toBeNull();
  });
});

describe("ReposView 空态（0 仓库）", () => {
  it("空态内联「新建仓库」可点", () => {
    const props = mountRepos([]);
    const actions = container.querySelector(".empty-state-actions");
    expect(actions).toBeTruthy();
    expect(actions!.textContent).toContain("新建仓库");
    act(() => {
      (actions!.querySelector("button") as HTMLButtonElement).dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(props.onNew).toHaveBeenCalledTimes(1);
  });
});