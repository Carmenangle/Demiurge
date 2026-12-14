// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

// 首页资产卡深链合同（2026-11-18 用户定案）：点击首页资产卡 → 进入资产库对应
// 组（组优先）/作品界面，并打开该资产的详情弹窗——不是统一进聚合页。
// RepoGallery 挂载链太重（设置 store/打标器/job 全家桶），沿用本目录源码合同模式
// （RepoGallery.emptyState.test.ts），按结构锁；端到端行为由隔离后端冒烟验证。
//
// 三个真失败路径：
// ① 弹窗等列表加载完才开 ⇒ 组里的旧图不在第一页，深链必丢；
// ② 焦点消费后 scope 切换重挂载画廊 ⇒ 弹窗重复弹出；
// ③ scope 落错（组资产落成仓库文件夹）⇒ 用户点「厚涂精致」的图进了「原创」文件夹。

const gallerySrc = readFileSync("src/components/RepoGallery.tsx", "utf-8").replace(/\r\n/g, "\n");
const assetsSrc = readFileSync("src/views/PlaceholderViews.tsx", "utf-8").replace(/\r\n/g, "\n");
const focusSrc = readFileSync("src/lib/assetFocus.ts", "utf-8").replace(/\r\n/g, "\n");
const appSrc = readFileSync("src/App.tsx", "utf-8").replace(/\r\n/g, "\n");

function focusEffectBlock(src: string = gallerySrc): string {
  const start = src.indexOf("useEffect(() => {\n    if (!focusGen) return;");
  expect(start, "找不到 focusGen 打开弹窗的 effect").toBeGreaterThanOrEqual(0);
  const end = src.indexOf("}, [focusGen", start);
  expect(end, "focusGen effect 结构变了").toBeGreaterThan(start);
  return src.slice(start, end);
}

describe("RepoGallery 深链焦点必须立即开弹窗", () => {
  it("focusGen 到达即用首页带来的完整记录 setActive，不等 items 加载（组里的旧图不在第一页也不丢）", () => {
    const block = focusEffectBlock();
    expect(block).toContain("setActive({ ...focusGen, repoId: focusGen.repo_id })");
    expect(block).not.toContain("items");  // 打开路径不得依赖已加载列表
    expect(block).toContain("onFocusOpened?.()");
  });

  it("焦点一次性：消费回调清空上游，重挂载不再重复弹", () => {
    // effect 依赖里带 onFocusOpened（消费后 focusGen 为 null ⇒ 早退），且 Props 文档写明一次性
    expect(focusEffectBlock()).toContain("if (!focusGen) return;");
    expect(gallerySrc).toContain("focusGen?: Generation | null;");
    expect(gallerySrc).toContain("onFocusOpened?: () => void;");
    expect(gallerySrc).toContain("上游清空一次性状态，避免后续 scope 切换重挂载时重复弹");
  });
});

describe("AssetsView 深链 scope 落点组优先", () => {
  it("focusToScope：group_id → 组视图，未归组 → 仓库文件夹视图，都没有 → 根目录", () => {
    // 2026-11-18 落点纯函数归位 lib/assetFocus（合同条款：纯逻辑不留在视图层）
    const start = focusSrc.indexOf("export function focusToScope(");
    expect(start).toBeGreaterThanOrEqual(0);
    const end = focusSrc.indexOf("\n}", start);  // 函数体结束（第一个顶格右花括号）
    expect(end).toBeGreaterThan(start);
    const block = focusSrc.slice(start, end);
    const orderGroupId = block.indexOf("if (f.group_id)");
    const orderRepoId = block.indexOf("if (f.repo_id)");
    expect(orderGroupId).toBeGreaterThan(-1);
    expect(orderRepoId).toBeGreaterThan(orderGroupId);  // 组优先于仓库
    expect(block).toContain('return { kind: "root" };');
  });

  it("scope 与焦点都在首帧取值（挂载即落组视图，不闪根目录），并向上清空一次性状态", () => {
    expect(assetsSrc).toContain("useState<Scope>(() => focusToScope(focusAsset))");
    expect(assetsSrc).toContain("useState<Generation | null>(() => focusAsset ?? null)");
    const consumeStart = assetsSrc.indexOf("if (!focusAsset) return;");
    expect(consumeStart).toBeGreaterThanOrEqual(0);
    const consumeBlock = assetsSrc.slice(consumeStart, assetsSrc.indexOf("}, [focusAsset", consumeStart));
    expect(consumeBlock).toContain("setScope(focusToScope(focusAsset))");
    expect(consumeBlock).toContain("setFocusGen(focusAsset)");
    expect(consumeBlock).toContain("onConsumeFocus?.()");
    // 画廊接线：焦点与释放回调都传给 RepoGallery
    expect(assetsSrc).toContain("focusGen={focusGen}");
    expect(assetsSrc).toContain("onFocusOpened={releaseFocus}");
  });
});

describe("App 深链入口", () => {
  // 2026-11-19：首页资产卡与后台活动反推 job 共用同一深链入口（提取成命名 helper openAssetDetail）。
  function openAssetDetailBlock(): string {
    const start = appSrc.indexOf("const openAssetDetail = (gen: Generation) => {");
    expect(start, "找不到 openAssetDetail 深链 helper").toBeGreaterThanOrEqual(0);
    const end = appSrc.indexOf("};", start);
    expect(end, "openAssetDetail 结构变了").toBeGreaterThan(start);
    return appSrc.slice(start, end);
  }

  it("openAssetDetail 置焦点并写 #/assets/generations（返回键可退回首页）", () => {
    const block = openAssetDetailBlock();
    expect(block).toContain("setAssetFocus(gen)");
    expect(block).toContain('window.location.hash = "#/assets/generations";');
    expect(block).toContain('setSubView("generations")');
  });

  it("首页资产卡与后台活动 job 条目都接到同一深链入口", () => {
    expect(appSrc).toContain("onOpenHomeAsset={openAssetDetail}");
    expect(appSrc).toContain("onOpenAsset={openAssetDetail}");
  });
});
