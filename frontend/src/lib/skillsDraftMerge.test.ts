// mergeSkillsDraft（2026-11-18 审计 P1 修复的属主测试）：rebind / Smithery 添加成功后
// 按 id 合并回草稿，不再整表覆盖——未保存编辑不丢、目标技能 tools 以后端为准。
import { describe, expect, it } from "vitest";
import { mergeSkillsDraft } from "./skillsDraftMerge";
import type { Skill } from "../api/skills";

const A: Skill = {
  id: "a", name: "甲", enabled: true, prompt_fragment: "x",
  whenToUse: "旧触发", tools: ["op.a"], depends_servers: ["ns/a"],
  source: "smithery:ns/a", trust: "external_unreviewed",
};
const B: Skill = { id: "b", name: "乙", enabled: false, prompt_fragment: "y" };

describe("mergeSkillsDraft", () => {
  it("非目标技能以草稿为准（未保存编辑不丢）", () => {
    const draft: Skill[] = [{ ...A, whenToUse: "改到一半未保存", tools: ["op.a", "手填.op"] }];
    const server: Skill[] = [{ ...A, whenToUse: "落盘旧值", tools: ["op.a"] }, B];
    const merged = mergeSkillsDraft(draft, server);
    expect(merged.find((s) => s.id === "a")?.whenToUse).toBe("改到一半未保存");
    expect(merged.find((s) => s.id === "a")?.tools).toEqual(["op.a", "手填.op"]);
    expect(merged.find((s) => s.id === "b")?.name).toBe("乙");       // 后端行照常出现
  });

  it("目标技能 tools 以后端为准（绑定是操作目的），其余字段保留草稿", () => {
    const draft: Skill[] = [
      { ...A, whenToUse: "目标未保存编辑", tools: ["op.a", "手填.op"] },
    ];
    const server: Skill[] = [{ ...A, whenToUse: "落盘旧值", tools: ["op.a", "mcp.s.new"] }];
    const merged = mergeSkillsDraft(draft, server, "a");
    expect(merged[0].tools).toEqual(["op.a", "mcp.s.new"]);
    expect(merged[0].whenToUse).toBe("目标未保存编辑");
  });

  it("草稿独有（新建未保存）行保留，后端新增行追加", () => {
    const draft: Skill[] = [B, { id: "new-row", name: "手写未保存", enabled: true, prompt_fragment: "" }];
    const server: Skill[] = [A, { ...B, enabled: true }];
    const merged = mergeSkillsDraft(draft, server);
    expect(merged.map((s) => s.id)).toEqual(["a", "b", "new-row"]);
    expect(merged.find((s) => s.id === "new-row")?.name).toBe("手写未保存");
  });
});
