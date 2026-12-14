// @vitest-environment jsdom
// 登录页打开方式（2026-12-01 用户实锤）：**不许预开空窗再塞地址**。
//
// ## 这条 bug 的现场
//
// 用户点 Qoder 国际版「登录」，期望跳浏览器，结果弹出一个「文档」文件夹窗口，
// 登录页压根没出现。两个原因叠在一起：
//
// 1. 前端先 `window.open("", name, features)` 抢手势窗口，拿到句柄后再
//    `popup.location.href = url`。桌面壳（Tauri）的 `on_new_window` 对所有新窗口
//    一律 `Deny`：传空地址时壳收到的是 `about:blank`，既不是 http(s) 外链、
//    也拿不到真实登录地址；那个"窗口"根本不存在，后续赋值静默失效。
// 2. 壳用 `explorer.exe <url>` 交浏览器，而 explorer 会把这个 URI 当**路径**浏览，
//    于是打开的是文件夹（壳侧契约在 url_policy.rs 的接线锁里）。
//
// 所以这里的断言是：登录流程里 `window.open` 的**第一个参数必须是真实 http(s) 地址**，
// 且不允许出现"空地址预开窗"的调用。
//
// 用 `?raw` 读源码而不是 fs：本用例跑在 jsdom 环境，没有 node fs（实测报
// "The URL must be of scheme file"）。`?raw` 是 Vite 的能力，与运行环境无关。
import { describe, expect, it } from "vitest";
import sectionSource from "./PluginSectionView.tsx?raw";
import popupSource from "./LoginPopup.tsx?raw";

/** 只取可执行代码行：注释里提到反例（`window.open("", ...)`）是应该的——
 *  这里正是在解释为什么不能那样写，把它算进违规会自我误报。
 *  与 `url_policy.rs` 的接线锁同一口径：数调用点，不数字符串出现次数。 */
function codeLines(source: string): string[] {
  return source
    .split("\n")
    .filter((line) => {
      const trimmed = line.trimStart();
      return !trimmed.startsWith("//") && !trimmed.startsWith("*") && !trimmed.startsWith("/*");
    });
}

describe("登录页必须用真实地址打开", () => {
  it("源码里不存在预开空窗的调用", () => {
    // 匹配 `window.open("")` / `window.open('', ...)` 这类空地址预开。
    const emptyOpen = /window\.open\(\s*(["'])\1\s*,/;
    const offenders = codeLines(sectionSource).filter((line) => emptyOpen.test(line));
    expect(offenders, `不得用空地址预开窗口：桌面壳会把它拒成 about:blank\n${offenders.join("\n")}`)
      .toEqual([]);
  });

  it("openLoginPage 用真实地址 + noopener 打开", () => {
    const opener = sectionSource.split("const openLoginPage")[1]?.split("};")[0] ?? "";
    expect(opener, "必须保留 openLoginPage 门面").not.toBe("");
    // 传的是参数 url（真实地址），不是空串。
    expect(opener).toContain("window.open(url,");
    // `noopener`：不给句柄，避免下一个维护者又去写 popup.location。
    expect(opener).toContain("noopener");
  });

  it("登录状态里不再持有 window 句柄", () => {
    // 句柄字段一旦回来，就说明又退化成"壳拒绝后仍假装能控制窗口"那套。
    expect(sectionSource).not.toContain("popup: Window | null");
    expect(popupSource).not.toContain("popup: Window | null");
    for (const line of [...codeLines(sectionSource), ...codeLines(popupSource)]) {
      expect(line, `不该再操作 popup 窗口：${line.trim()}`).not.toMatch(/popup\??\.(close|location)/);
    }
  });
});
