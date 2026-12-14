// @vitest-environment jsdom
//
// 执行过程面板折叠回归（2026-11-23 用户实锤）：
// 「对话还在执行中，下拉思考流程后就收不回了」——旧渲染是 `(showTrace || streaming)`，
// 流式期间强制常开，点标题只转箭头不收起。修复后：进入流式自动展开一次，之后听用户的
// showTrace；执行中/完成后都能折叠与再次展开。

import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("dompurify", () => ({ default: { sanitize: (html: string) => html } }));
vi.mock("../../lib/planTaskActivity", () => ({
  approvePlanTask: vi.fn(), cancelPlanTask: vi.fn(), getPlanTask: vi.fn(),
  keepRecipe: vi.fn(), deleteRecipe: vi.fn(), listRecipes: vi.fn(async () => ({})),
}));
vi.mock("../../api/artifacts", () => ({ openArtifactFolder: vi.fn() }));

import { AssistantMessage } from "./ChatMessages";

let container: HTMLDivElement;
let root: Root;

afterEach(() => {
  act(() => { root.unmount(); });
  container.remove();
});

function mount(streaming: boolean) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root.render(
      <AssistantMessage
        msg={{
          id: "m1",
          role: "assistant",
          text: "",
          agentTrace: [{ text: "主管分派 → 剧情扮演" }],
        } as never}
        streaming={streaming}
        onSendImage={() => {}}
      />,
    );
  });
}

function traceBody(): Element | null {
  return container.querySelector(".agent-trace-body");
}

describe("执行过程面板折叠", () => {
  it("执行中：自动展开一次，可以折叠，也能再次展开", () => {
    mount(true);
    const head = container.querySelector(".agent-trace-head") as HTMLButtonElement;

    expect(head).toBeTruthy();
    expect(traceBody()).not.toBeNull(); // 进入流式自动展开

    act(() => { head.click(); });
    expect(traceBody()).toBeNull(); // 修复点：旧实现 streaming 强制常开

    act(() => { head.click(); });
    expect(traceBody()).not.toBeNull();
  });

  it("已完成：默认收起，点开后可再收起", () => {
    mount(false);
    const head = container.querySelector(".agent-trace-head") as HTMLButtonElement;

    expect(traceBody()).toBeNull();
    act(() => { head.click(); });
    expect(traceBody()).not.toBeNull();
    act(() => { head.click(); });
    expect(traceBody()).toBeNull();
  });

  it("流式开始：工具/思考 chip 自动展开（框内实时展示过程）", () => {
    // 2026-12-05 用户实锤：非剧情模式下要像 DSH 一样实时看到工具调用逐条滚出
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root.render(
        <AssistantMessage
          msg={{
            id: "m2", role: "assistant", text: "",
            agentTrace: [
              { text: "🔧 调用工具：file.read_text", detail: "读取文件" },
              { text: "🔧 调用工具：workflow.submit_batch", detail: "提交本批任务" },
            ],
          } as never}
          streaming
          onSendImage={() => {}}
        />,
      );
    });
    // 工具明细面板直接在框内可见（无需再点 chip）
    expect(container.querySelector(".agent-trace-panel")).not.toBeNull();
    expect(container.textContent).toContain("workflow.submit_batch");
  });
});
