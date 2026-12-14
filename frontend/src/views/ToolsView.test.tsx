// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { ToolsView } from "./ToolsView";
import { importSettings } from "../stores/settings";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("ToolsView", () => {
  it("does not duplicate the standalone LoRA data page", () => {
    const html = renderToStaticMarkup(<ToolsView repoId="test-work" />);
    expect(html).toContain("多功能工具");
    expect(html).not.toContain("LoRA 数据保存");
  });

  it("registers the collage tool (多图拼接)", () => {
    const html = renderToStaticMarkup(<ToolsView repoId="test-work" />);
    expect(html).toContain("拼图");
    expect(html).toContain("多张图按顺序横向或竖向拼成一张");
  });

  it("registers the translation tool (百度 / Google)", () => {
    const html = renderToStaticMarkup(<ToolsView repoId="test-work" />);
    expect(html).toContain("翻译");
    expect(html).toContain("百度开放平台全功能 / Google 文本翻译");
  });

  it("opens the translation page from the tool card", async () => {
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(
        <ToolsView repoId="test-work" settings={importSettings("{}")} update={() => {}} />,
      );
    });
    const card = Array.from(container.querySelectorAll("button"))
      .find((item) => (item.textContent || "").includes("翻译"));
    expect(card).toBeTruthy();
    await act(async () => { card!.click(); });

    expect(container.textContent).toContain("百度翻译开放平台全功能 / Google 文本翻译");
    expect(container.querySelector('textarea[aria-label="翻译原文"]')).toBeTruthy();
    act(() => root.unmount());
    container.remove();
  });
});
