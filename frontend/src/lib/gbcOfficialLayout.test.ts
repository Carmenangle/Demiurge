// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-11-07：GBC 面板只交付官方布局 JSON（用户定案：MOSS JSON / 草稿 / 归一化
// Layout 与手动「生成官方布局提示词」按钮都不要，打标完自动走生成流程）。
const gallery = readFileSync(new URL("../components/RepoGallery.tsx", import.meta.url), "utf8");
const ragApi = readFileSync(new URL("../api/ai/rag.ts", import.meta.url), "utf8");
const materialModal = readFileSync(new URL("../components/WebMaterialDetailModal.tsx", import.meta.url), "utf8");
const materialTagging = readFileSync(new URL("./webMaterialTagging.ts", import.meta.url), "utf8");

describe("GBC → 官方布局 JSON", () => {
  it("打标成功后自动生成官方布局，面板只留复制入口", () => {
    expect(gallery).toContain("const layout = await genMossLayout(g.id);");
    expect(gallery).toContain("generateMossLayout(id, vlmChat, controller.signal)");
    expect(gallery).toContain('label="复制官方布局 JSON"');
    expect(gallery).toContain("官方布局生成中…");
    // 三个旧出口与手动生成按钮不再交付
    expect(gallery).not.toContain("复制 MOSS JSON");
    expect(gallery).not.toContain("复制 MOSS 草稿");
    expect(gallery).not.toContain("复制 Layout（构图）");
    expect(gallery).not.toContain("生成官方布局提示词");
  });

  it("老资产打开详情时补生成（有实体但还没有官方布局）", () => {
    expect(gallery).toContain("saved.moss_layout?.layout");
    expect(gallery).toContain("void genMossLayout(id);");
  });

  // 2026-11-19 真机：删掉场景图后布局永远写不进去，但「生成中」一直挂着、按钮 disabled。
  it("删/切场景图、重跑 GBC 都会中断在途布局，按钮随之解锁", () => {
    expect(gallery).toContain("const cancelMoss = (id: string) => {");
    expect(gallery).toContain("cancelMoss(g.id);");
    // 主动取消不再回取存档（图可能已经没了，回取会把旧布局塞回面板）
    expect(gallery).toContain("if (controller.signal.aborted) return { ok: false, error: \"已停止\" };");
    // 按钮锁仍包含 mossBusy（taggingLock.test.tsx 锁着），靠 cancelMoss 解锁而不是放开按钮
    expect(gallery).toContain("!!mossBusy[active.id]");
  });

  it("官方布局的 style / 角色卡 / 逐项描述仍可预览", () => {
    expect(gallery).toContain("<strong>Style</strong>");
    expect(gallery).toContain("<strong>角色卡</strong>");
    expect(gallery).toContain("<strong>逐项描述</strong>");
  });
});

describe("GBC 契约", () => {
  it("API 层只保留官方布局，不再导出归一化 Layout / MOSS 交付形", () => {
    expect(ragApi).toContain("export function generateMossLayout");
    expect(ragApi).toContain("export interface MossLayoutParts");
    expect(ragApi).toContain("moss_layout?: Partial<MossLayoutPayload>;");
    expect(ragApi).toContain('"/rag/moss-layout"');
    expect(ragApi).not.toContain("export type GbcLayout");
    expect(ragApi).not.toContain("moss_draft");
  });
});

// 2026-11-18 P1：整图观察对账告警（unlisted＝标签漏了什么 / absent＝画面看不到）上屏，
// 帮助判断「该补哪些标签」。后端已写 payload.scene/audit.warnings，前端两个详情面板都要渲染。
describe("GBC 画面审计上屏", () => {
  it("契约带 scene/audit，资产库与素材两个详情面板都渲染 audit.warnings", () => {
    expect(ragApi).toContain("audit?: { warnings: string[] }");
    expect(ragApi).toContain("scene?: { unlisted?: string[]; absent?: string[]");
    expect(gallery).toContain("<strong>画面审计</strong>");
    expect(gallery).toContain("activeGbc.moss_layout.audit.warnings.map");
    expect(materialModal).toContain("<strong>画面审计</strong>");
    expect(materialModal).toContain("gbc.moss_layout.audit.warnings.map");
  });

  it("新生成的布局当场带上 scene/audit（不必重开详情才看到告警）", () => {
    expect(gallery).toContain("scene: r.scene, audit: r.audit");
    expect(materialTagging).toContain("scene: layout.scene,");
    expect(materialTagging).toContain("audit: layout.audit,");
  });
});

describe("删掉场景图后立刻中断在途布局（2026-11-19 真机：干等 300s）", () => {
  it("忙碌但当前资产的场景图已消失 ⇒ 兜底取消，不等超时", () => {
    // 兜底 effect 的判据本身：mossBusy 为真而 gbcGraphs[id] 已空
    expect(gallery).toContain("!mossBusy[id] || gbcGraphs[id]");
    // 三条已知入口（重跑 GBC / 切版本 / 删版本）之外，任何让图变空的路径也要接住
    const calls = gallery.match(/cancelMoss\(/g) || [];
    expect(calls.length).toBeGreaterThanOrEqual(4);
  });

  it("取消后不再回写旧布局（aborted 分支直接返回）", () => {
    expect(gallery).toContain('if (controller.signal.aborted) return { ok: false, error: "已停止" }');
  });
});
