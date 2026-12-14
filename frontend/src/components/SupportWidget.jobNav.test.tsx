// @vitest-environment jsdom
// 2026-11-19 用户实锤：后台活动点「反推标签 · GBC 场景图 0/1」不跳到那张图的详情页。
// 根因＝SupportWidget 的 job 条目原是纯 <div> 无 onClick（comfy/chat/plan 都有导航，唯独 job 没有）。
// 这里真渲染面板钉住：有前端登记目标的 job 条目可点 → onOpenAsset 收到该资产；无目标/无回调则不导航。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

import { SupportWidget } from "./SupportWidget";

const { GEN, JOBS } = vi.hoisted(() => ({
  GEN: {
    id: "a", repo_id: "r1", prompt: "", image_url: "/img/a.png", tags: [],
    created_at: 1700000000, media_type: "image",
  },
  JOBS: [
    { id: "j1", kind: "tag_infer", label: "反推标签 · GBC 场景图（标签＋关系图＋MOSS）", total: 1, done: 0, status: "running", error: "", started_at: 0, updated_at: 0 },
    { id: "j2", kind: "visual_index", label: "视觉索引（10 条）", total: 10, done: 3, status: "running", error: "", started_at: 0, updated_at: 0 },
  ],
}));

vi.mock("../lib/workflowBuildActivity", () => ({ subscribeWorkflowBuildActivities: () => () => {} }));
vi.mock("../lib/chatBackgroundActivity", () => ({ subscribeChatBackgroundActivities: () => () => {} }));
vi.mock("../lib/comfyBackgroundActivity", () => ({ subscribeComfyBackgroundActivities: () => () => {} }));
vi.mock("../lib/subsystemActivity", () => ({ subscribeSubsystemActivities: () => () => {} }));
vi.mock("../lib/planTaskActivity", () => ({ subscribePlanTaskActivities: () => () => {}, visiblePlanActivities: () => [] }));
vi.mock("../lib/floatingPanels", () => ({ announceFloatingPanel: () => {}, subscribeFloatingPanels: () => () => {} }));
vi.mock("../lib/jobActivity", () => ({
  subscribeJobActivities: (fn: (items: unknown[]) => void) => { fn(JOBS); return () => {}; },
  JOB_KIND_LABEL: { tag_infer: "反推打标", visual_index: "视觉索引" },
  // j1 有前端登记的目标资产；j2（后端驱动的视觉索引）没有 ⇒ 不可点。
  jobTarget: (id: string) => (id === "j1" ? GEN : undefined),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

beforeEach(() => {
  // 本机 jsdom 的 localStorage shim 不完整（getItem 不是函数）；面板 FAB 位置/隐藏态读它，桩一份。
  const ls = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (k: string) => (ls.has(k) ? ls.get(k)! : null),
    setItem: (k: string, v: string) => { ls.set(k, String(v)); },
    removeItem: (k: string) => { ls.delete(k); },
    clear: () => ls.clear(),
    key: (i: number) => [...ls.keys()][i] ?? null,
    get length() { return ls.size; },
  });
  // FAB 用 setPointerCapture 拖拽；jsdom 没实现，桩掉才能模拟点开面板。
  (Element.prototype as unknown as Record<string, unknown>).setPointerCapture = vi.fn();
  (Element.prototype as unknown as Record<string, unknown>).releasePointerCapture = vi.fn();
});
afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  document.querySelectorAll(".support-panel").forEach((node) => node.remove());
  container = null; root = null;
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function openPanel(onOpenAsset?: (gen: unknown) => void) {
  container = document.createElement("div");
  container.className = "app-dock";
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(
      <SupportWidget chat={null} embed={null} repoId="home"
        onOpenChat={() => {}} onOpenAsset={onOpenAsset as never} />,
    );
  });
  const fab = container.querySelector(".support-fab") as HTMLElement;
  await act(async () => {
    fab.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientY: 100 }));
    fab.dispatchEvent(new MouseEvent("pointerup", { bubbles: true, clientY: 100 }));
  });
}

const jobItem = (label: string) =>
  [...document.querySelectorAll(".support-activity")]
    .find((el) => el.textContent?.includes(label)) as HTMLElement | undefined;

describe("后台活动 job 条目深链回资产详情", () => {
  it("有登记目标的反推 job：点击 → onOpenAsset 收到该资产，面板关闭", async () => {
    const onOpenAsset = vi.fn();
    await openPanel(onOpenAsset);
    const item = jobItem("GBC 场景图");
    expect(item).toBeTruthy();
    expect(document.querySelector(".support-panel")?.parentElement).toBe(document.body);
    expect(container?.querySelector(".support-panel")).toBeNull();
    expect(item?.style.cursor).toBe("pointer");
    await act(async () => { item?.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(onOpenAsset).toHaveBeenCalledTimes(1);
    expect(onOpenAsset.mock.calls[0][0]).toMatchObject({ id: "a", repo_id: "r1" });
    expect(container?.querySelector(".support-panel")).toBeFalsy();
    expect(document.querySelector(".support-panel")).toBeFalsy();   // setOpen(false)
  });

  it("无登记目标的后端 job（视觉索引）：不可点，点击不导航", async () => {
    const onOpenAsset = vi.fn();
    await openPanel(onOpenAsset);
    const item = jobItem("视觉索引");
    expect(item).toBeTruthy();
    expect(item?.style.cursor).toBe("default");
    await act(async () => { item?.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(onOpenAsset).not.toHaveBeenCalled();
  });

  it("未提供 onOpenAsset 回调：即便有目标也不导航（不崩）", async () => {
    await openPanel(undefined);
    const item = jobItem("GBC 场景图");
    expect(item?.style.cursor).toBe("default");
    await act(async () => { item?.dispatchEvent(new MouseEvent("click", { bubbles: true })); });
    expect(document.querySelector(".support-panel")).toBeTruthy();
  });
});