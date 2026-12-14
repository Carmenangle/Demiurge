// @vitest-environment jsdom
/** 类别徽章真实渲染（2026-12-01 用户要求）。
 *
 * 这条测试存在的理由：`kindTag` 用到的别名表可能被构建器当成
 * 死代码摇掉，那时 bundle 里的 `title` 会变成 `类别：对话（undefined）`。
 * 静态查字符串看不出来（变量名会被压缩重排），只有真渲染才能确认。
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";

import { KindBadge } from "./ProviderCard";
import { KIND_ALIASES, KIND_LABELS, type ModelKind } from "../../lib/modelKind";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

afterEach(() => {
  if (root) act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

function renderBadge(kind: ModelKind): HTMLElement {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root?.render(<KindBadge kind={kind} />); });
  const span = container.querySelector("span");
  if (!span) throw new Error("没渲染出徽章");
  return span;
}

describe("KindBadge", () => {
  it("显示中文标签", () => {
    expect(renderBadge("chat").textContent).toBe("对话");
    expect(renderBadge("image").textContent).toBe("生图");
    expect(renderBadge("audio").textContent).toBe("音频");
    expect(renderBadge("video").textContent).toBe("视频");
  });

  it("🔴 title 里带用户点名的英文别名（不能是 undefined）", () => {
    // 用户明确要 conversations / drawing / music 这些标识。
    const cases: [ModelKind, string][] = [
      ["chat", "conversations"],
      ["image", "drawing"],
      ["audio", "music"],
      ["video", "video"],
      ["ppt", "ppt"],
    ];
    for (const [kind, alias] of cases) {
      const title = renderBadge(kind).getAttribute("title") || "";
      expect(title, `${kind} 的 title`).toContain(alias);
      expect(title, `${kind} 的 title 不应有 undefined`).not.toContain("undefined");
    }
  });

  it("每个类别都能渲染且不报错", () => {
    for (const kind of Object.keys(KIND_LABELS) as ModelKind[]) {
      const span = renderBadge(kind);
      expect(span.textContent).toBe(KIND_LABELS[kind]);
      expect(KIND_ALIASES[kind]).toBeTruthy();
    }
  });
});
