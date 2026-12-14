// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 工作副本可能是 CRLF，先归一化换行，避免平台差异误报。
const css = readFileSync(new URL("../styles.css", import.meta.url), "utf8").replace(/\r\n/g, "\n");
const gallery = readFileSync(
  new URL("../components/RepoGallery.tsx", import.meta.url),
  "utf8",
).replace(/\r\n/g, "\n");

/** 取 `selector { ... }` 单条规则的声明体（第一个 `{}`）。 */
function ruleBody(selector: string): string {
  const at = css.indexOf(`${selector} {`);
  expect(at, `找不到规则 ${selector}`).toBeGreaterThanOrEqual(0);
  const open = css.indexOf("{", at);
  const close = css.indexOf("}", open);
  return css.slice(open + 1, close);
}

// 2026-11-29 用户实锤：「资产库导入的内容在生成内容首页全是裂图（扁条状），但进入对应组正常」。
// 真根因不是图片丢了 —— 后端 local-view 实测 200/image 全通、磁盘文件与缩略图 100% 在位 ——
// 而是 `.gallery-cell img` 只有 `height:auto`：图片**加载完成前**没有内在尺寸，
// 元素高度塌成 0，整格被压成一条细线，alt「生成图」与破图图标挤在缝里，整页看着全是破图。
// 这组合同锁死「未加载要有兜底高度、加载后要撤掉兜底」，防止回归成塌陷条。
describe("资产库图片网格：未加载不得塌成条（2026-11-29 裂图回归）", () => {
  it("`.gallery-cell img` 必须有加载前的兜底高度（min-height 或 aspect-ratio）", () => {
    const body = ruleBody(".gallery-cell img");
    const hasFallback = /min-height:\s*\d+px/.test(body) || /aspect-ratio:\s*[\d.\/ ]+/.test(body);
    expect(
      hasFallback,
      "`.gallery-cell img` 少了加载前兜底高度：图片未加载时 height:auto ⇒ 高度 0 ⇒ 整格塌成条（用户看到满屏破图）",
    ).toBe(true);
  });

  it("兜底高度必须可撤销：加载完成后撤掉，超宽图不被垫高", () => {
    // CSS：存在 is-loaded 覆盖规则把 min-height 归零
    const loaded = ruleBody(".gallery-cell img.is-loaded");
    expect(loaded.replace(/\s/g, "")).toContain("min-height:0");
    // 组件：onLoad 里真的加上了这个类（否则覆盖规则永远不生效，图会被 120px 垫高留空档）
    expect(gallery).toContain('classList.add("is-loaded")');
  });

  it("网格 <img> 仍保留缩略图→原图回退（既有 2026-10-18 裂图修复不得被本轮改掉）", () => {
    expect(gallery).toContain('el.dataset.fb = "1"');
    expect(gallery).toContain("el.src = g.image_url");
  });

  it("详情大图同样不许塌陷：加载前有最小占位", () => {
    // 详情弹窗的 <img> 有 maxWidth/maxHeight:100%，无内在尺寸时同样会塌成 0
    expect(gallery).toContain("minWidth: 160");
    expect(gallery).toContain("minHeight: 120");
  });
});
