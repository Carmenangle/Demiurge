// @vitest-environment jsdom
// 编排计划卡的消息级操作（2026-11-30 用户实锤：
// 「输入口编排怎么不能像正常消息一样编辑删除」）。
//
// 改造前这张卡只有「应用到画布 / 忽略」两个业务按钮，没有删除入口——
// 用户想丢掉一张不想要的计划只能干看着它留在对话里。
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { PortsPlanCard } from "./ChatMessages";

const PLAN = {
  cardId: "card-1",
  summary: "把提示词写进 #168",
  ops: [{ node_id: "168", action: "set_widget" as const, input: "value", value: "一只猫" }],
  images: [],
  status: "pending" as const,
};

let container: HTMLDivElement;
let root: Root;

function mount(props: Partial<React.ComponentProps<typeof PortsPlanCard>> = {}) {
  const onApply = vi.fn();
  const onIgnore = vi.fn();
  const onDelete = vi.fn();
  act(() => {
    root.render(
      <PortsPlanCard
        plan={PLAN}
        onApply={onApply}
        onIgnore={onIgnore}
        onDelete={onDelete}
        {...props}
      />,
    );
  });
  return { onApply, onIgnore, onDelete };
}

const $ = (sel: string) => container.querySelector(sel) as HTMLElement | null;
const buttonByLabel = (label: string) =>
  container.querySelector(`button[aria-label="${label}"]`) as HTMLButtonElement | null;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.restoreAllMocks();
});

describe("编排计划卡的操作菜单", () => {
  it("★ 提供删除入口（这是用户缺的那个功能）", () => {
    mount();
    // 收起态只有一个「…」
    expect(buttonByLabel("展开操作")).toBeTruthy();

    act(() => { buttonByLabel("展开操作")!.click(); });

    expect(buttonByLabel("删除该消息")).toBeTruthy();
    expect(buttonByLabel("复制计划")).toBeTruthy();
  });

  it("★ 点删除会把删除意图交给上层（走普通消息同一路径）", () => {
    const { onDelete } = mount();
    act(() => { buttonByLabel("展开操作")!.click(); });
    act(() => { buttonByLabel("删除该消息")!.click(); });

    expect(onDelete).toHaveBeenCalledTimes(1);
  });

  it("复制把摘要 + 每条 op 写成可粘贴的纯文本", async () => {
    const writeText = vi.fn(async (_text: string) => {});
    Object.assign(navigator, { clipboard: { writeText } });
    mount();
    act(() => { buttonByLabel("展开操作")!.click(); });
    act(() => { buttonByLabel("复制计划")!.click(); });

    expect(writeText).toHaveBeenCalledTimes(1);
    const text = String(writeText.mock.calls[0][0]);
    expect(text).toContain("把提示词写进 #168");
    expect(text).toContain("一只猫");
  });

  it("业务按钮不受影响：待执行时仍有「应用到画布 / 忽略」", () => {
    const { onApply } = mount();
    const applyBtn = [...container.querySelectorAll("button")]
      .find((b) => b.textContent?.includes("应用到画布")) as HTMLButtonElement | undefined;
    expect(applyBtn).toBeTruthy();
    act(() => { applyBtn!.click(); });
    expect(onApply).toHaveBeenCalledTimes(1);
  });

  it("★ 已应用的计划仍可重试（按钮变成「重新应用到画布」）", () => {
    // 2026-11-30 用户实锤：卡片标「已应用」不等于真的写进画布
    //（画布没载入完 / 已确认过 / 画布忙 / LoRA 框没人处理都会失败）。
    // 失败后用户不该被迫重打整条需求 → 已应用态保留一个可重入按钮。
    mount({ plan: { ...PLAN, status: "applied" } });
    const retryBtn = [...container.querySelectorAll("button")]
      .find((b) => b.textContent?.includes("重新应用到画布"));
    expect(retryBtn).toBeTruthy();
    expect(container.textContent).toContain("已应用");
    // 「忽略」只在待执行态出现（已应用后再忽略没有意义）
    const ignoreBtn = [...container.querySelectorAll("button")]
      .find((b) => b.textContent?.trim() === "忽略");
    expect(ignoreBtn).toBeUndefined();
  });
});
