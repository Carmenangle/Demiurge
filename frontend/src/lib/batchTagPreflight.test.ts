// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// 2026-11-18 用户定案：批量打标前预检「同方式已打过标」——弹窗给跳过/覆盖；
// 打标方式不一样（不同 model 快照）不算冲突 ⇒ 直接再存一版快照，不弹窗。
const gallery = readFileSync(new URL("../components/RepoGallery.tsx", import.meta.url), "utf8");
const ragApi = readFileSync(new URL("../api/ai/rag.ts", import.meta.url), "utf8");

describe("批量打标预检（同方式已打过标 ⇒ 弹跳过/覆盖）", () => {
  it("批量所选先按当前模式的快照 model 预检，命中才弹窗", () => {
    // model 同源：wd14/pixai=打标器 spec id、gbc="gbc"、vlm/ai=模式名；desc/tipo 不产快照不预检
    expect(gallery).toContain("const tagMethodModel = (mode: string)");
    expect(gallery).toContain("tagPreflight(targets.map((g) => g.id), method)");
    expect(gallery).toContain("if (already.length > 0) setTagDupAsk(");
    expect(gallery).toContain("setTagDupAsk({ targets, already, mode: tagMode })");
  });

  it("弹窗四选：跳过已打标 / 新建快照并存 / 全部覆盖 / 取消；跳过后全已打标要兜底提示", () => {
    expect(gallery).toContain("跳过已打标");
    expect(gallery).toContain("全部覆盖");
    // 并存（2026-11-18 用户补充）：重打全部但已打过标的新快照只入库、旧版保持生效
    expect(gallery).toContain("新建快照并存（旧版保持生效）");
    expect(gallery).toContain('runTagDupResolution("coexist")');
    expect(gallery).toContain("{ keepActive: resolution === \"coexist\" }");
    expect(gallery).toContain("runTagDupResolution");
    expect(gallery).toContain("所选全部已用此方式打过标，没有要打的图。");
  });

  it("预检端点契约（快照真源在主表，不需要嵌入配置）", () => {
    expect(ragApi).toContain("export function tagPreflight");
    expect(ragApi).toContain('"/rag/tag-preflight"');
  });
});
