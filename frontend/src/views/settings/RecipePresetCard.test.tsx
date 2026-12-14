// @vitest-environment jsdom
// 固化配方卡：步骤清单默认折叠、长文本参数二级折叠、重放类型徽章。
// 钉住「用户对黑箱签字」的修复——保留/重放前必须能看见里面装了什么工具与参数。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import type { RecipeInfo } from "../../lib/planTaskActivity";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

const LONG_CONTENT = "四季套装设定正文。" .repeat(40); // 360 字，远超展示折叠阈值

function recipe(over: Partial<RecipeInfo> = {}): RecipeInfo {
  return {
    id: "r1",
    name: "设定文档流程",
    intent: "整理设定成文档",
    status: "saved",
    origin: "fabric",
    created_at: 1,
    replay_safety: "hard",
    plan: {
      steps: [
        { operation: "file.read_text", params: { path: "D:/x/时尚穿搭.md" } },
        { operation: "doc.create_repo", params: { rel_path: "设定总集.md", content: LONG_CONTENT } },
      ],
      approval_required: ["doc.create_repo"],
    },
    ...over,
  };
}

async function mount(r: RecipeInfo, onKeep = vi.fn(), onRemove = vi.fn()) {
  const { RecipePresetCard } = await import("./RecipePresetCard");
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root?.render(<RecipePresetCard recipe={r} onKeep={onKeep} onRemove={onRemove} />);
  });
  return { onKeep, onRemove };
}

function text() {
  return container?.textContent ?? "";
}

function button(label: string) {
  return Array.from(container?.querySelectorAll("button") ?? [])
    .find((b) => (b.textContent ?? "").includes(label)) as HTMLButtonElement | undefined;
}

async function click(label: string) {
  const b = button(label);
  expect(b, `找不到按钮「${label}」`).toBeTruthy();
  await act(async () => { b?.click(); });
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null;
  root = null;
});

describe("RecipePresetCard 步骤可见性", () => {
  it("默认折叠：只见名字与步数，不见工具与参数", async () => {
    await mount(recipe());
    expect(text()).toContain("设定文档流程");
    expect(text()).toContain("2 步");
    expect(text()).not.toContain("doc.create_repo");
    expect(text()).not.toContain("时尚穿搭.md");
    expect(button("展开步骤")).toBeTruthy();
  });

  it("展开后逐步可见工具名与参数，再点收起回到折叠", async () => {
    await mount(recipe());
    await click("展开步骤");
    expect(text()).toContain("file.read_text");
    expect(text()).toContain("doc.create_repo");
    expect(text()).toContain("时尚穿搭.md");
    expect(text()).toContain("设定总集.md");
    await click("收起步骤");
    expect(text()).not.toContain("doc.create_repo");
  });

  it("长文本参数默认截断，展开全文后可见全文，可再收起", async () => {
    await mount(recipe());
    await click("展开步骤");
    expect(text()).not.toContain(LONG_CONTENT);
    expect(text()).toContain("360 字");
    await click("展开全文");
    expect(text()).toContain(LONG_CONTENT);
    await click("收起全文");
    expect(text()).not.toContain(LONG_CONTENT);
  });

  it("短参数不折叠，直接可见", async () => {
    await mount(recipe());
    await click("展开步骤");
    expect(text()).toContain("D:/x/时尚穿搭.md");
    const expandButtons = Array.from(container?.querySelectorAll("button") ?? [])
      .filter((b) => (b.textContent ?? "").includes("展开全文"));
    expect(expandButtons.length).toBe(1);
  });

  it("需审批步骤带标记（approval_required 命中）", async () => {
    await mount(recipe());
    await click("展开步骤");
    expect(text()).toContain("需审批");
  });
});

describe("RecipePresetCard 重放类型徽章", () => {
  it("hard 标「可整条重放」", async () => {
    await mount(recipe({ replay_safety: "hard" }));
    expect(text()).toContain("可整条重放");
    expect(text()).not.toContain("仅骨架复用");
  });

  it("skeleton 标「仅骨架复用」", async () => {
    await mount(recipe({ replay_safety: "skeleton" }));
    expect(text()).toContain("仅骨架复用");
    expect(text()).not.toContain("可整条重放");
  });

  it("后端未带分类（旧后端）不显示徽章，不谎报", async () => {
    await mount(recipe({ replay_safety: undefined }));
    expect(text()).not.toContain("可整条重放");
    expect(text()).not.toContain("仅骨架复用");
  });
});

describe("RecipePresetCard 保留/删除", () => {
  it("草稿有保留按钮，点击回调 onKeep", async () => {
    const { onKeep } = await mount(recipe({ status: "draft" }));
    await click("保留");
    expect(onKeep).toHaveBeenCalledWith("r1");
  });

  it("已保留不显示保留按钮", async () => {
    await mount(recipe({ status: "saved" }));
    expect(button("保留")).toBeUndefined();
  });

  it("删除按钮回调 onRemove", async () => {
    const { onRemove } = await mount(recipe());
    const trash = container?.querySelector("button[title='删除这条固化流程']") as HTMLButtonElement | null;
    expect(trash).toBeTruthy();
    await act(async () => { trash?.click(); });
    expect(onRemove).toHaveBeenCalledWith("r1");
  });
});