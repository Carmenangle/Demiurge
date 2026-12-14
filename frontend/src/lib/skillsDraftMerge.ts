import type { Skill } from "../api/skills";

/**
 * 把后端回包的技能列表按 id 合并进前端草稿（2026-11-18 修审计 P1：rebind / Smithery
 * 添加成功后不再 `setSkills(r.skills)` 整表覆盖——后端列表是「已落盘」状态，整表替换
 * 会把用户未点「保存」的其它技能编辑无声抹掉）。
 *
 * 合并策略（纯函数，UI 只消费）：
 * - 草稿有、后端没有（新建未保存行）⇒ 保留；
 * - 两边都有且不是本次操作目标 ⇒ **草稿为准**（未保存的 whenToUse/tools 编辑不丢）；
 * - 两边都有且是本次操作目标（rebind 的 `targetId`）⇒ 草稿为准 + `tools` 以后端为准
 *   （绑定是这次操作的目的，探测出的 op 清单必须如实回填）；
 * - 后端有、草稿没有（Smithery 新添加的技能）⇒ 采用后端行（append）。
 */
export function mergeSkillsDraft(
  draft: Skill[], server: Skill[], targetId = "",
): Skill[] {
  const byId = new Map(draft.map((s) => [s.id, s]));
  const merged = server.map((srv) => {
    const local = byId.get(srv.id);
    if (!local) return srv;
    if (srv.id === targetId) return { ...local, tools: srv.tools ?? local.tools };
    return local;
  });
  const serverIds = new Set(server.map((s) => s.id));
  const draftOnly = draft.filter((s) => !serverIds.has(s.id));
  return [...merged, ...draftOnly];
}
