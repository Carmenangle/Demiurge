// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-11-25 两次用户实锤：快捷工具/后台活动被钉死在右下、无法上下拖动。
// 根因是主题/底栏/移动端里多条 `top:auto !important` / `bottom:...!important` 压过了
// 组件的 inline top。位置唯一真源＝组件 style.top（拖拽时 setFabTop），CSS 不得再抢。
const styles = readFileSync(new URL("../styles.css", import.meta.url), "utf8");
const quickCss = readFileSync(new URL("../styles/quick-tools.css", import.meta.url), "utf8");
const quick = readFileSync(new URL("./QuickToolsWidget.tsx", import.meta.url), "utf8");
const support = readFileSync(new URL("./SupportWidget.tsx", import.meta.url), "utf8");

describe("浮标纵向位置合同（2026-11-25）", () => {
  it("两个浮标的纵向位置只由组件 inline top 决定", () => {
    expect(quick).toContain("style={{ top: fabTop, bottom: \"auto\" }}");
    expect(support).toContain("style={{ top: fabTop, bottom: \"auto\" }}");
    // 不允许再用 CSS 变量 + !important 抢 top（会与 inline top 形成第二属主）
    expect(styles).not.toContain("top: var(--fab-top");
    expect(styles).not.toContain("--fab-top");
  });

  it("主题/移动端样式不得再用 !important 钉死浮标底部", () => {
    // 旧写法（第二次实锤根因）：support-fab / quick-tools-fab 的 top:auto!important
    const supportPinned = /\.support-fab\s*\{[^}]*top:\s*auto\s*!important/.test(styles);
    const quickPinned = /\.quick-tools-fab\s*\{[^}]*top:\s*auto\s*!important/.test(quickCss);
    expect(supportPinned).toBe(false);
    expect(quickPinned).toBe(false);
  });

  it("后台活动默认抬到快捷工具上方 66px，并与旧默认/重叠位置做一次性迁移", () => {
    expect(support).toContain("window.innerHeight - 214");
    expect(support).toContain("window.innerHeight - 80");
    expect(support).toContain("quickTop - 66");
  });
});
