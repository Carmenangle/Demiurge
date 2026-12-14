import { type Generation } from "../api/ai/rag";

/** 资产库导航落点（组 / 仓库文件夹 / 根目录 / 同目录同名合并的 union 视图）。 */
export type FocusScope =
  | { kind: "root" }
  | { kind: "repo"; repoId: string }
  | { kind: "group"; groupId: string }
  /** 同目录同名合并视图（2026-12-02）：子仓库未归组图 + 同名组图同屏（如 Anima/角色甲 4+6=10 张） */
  | { kind: "repoGroup"; repoId: string; groupId: string };

/**
 * 首页资产卡深链落点（2026-11-18）：**组优先**——用户按组组织素材，图片虽落在某
 * 仓库/作品文件夹，点击落点认组；未归组回落所属仓库文件夹；都没有回根目录。
 * 纯函数（2026-11-18 审计 P3 从 AssetsView 视图层归位 lib，与 repoPresentation 同域）。
 */
export function focusToScope(f: Generation | null | undefined): FocusScope {
  if (!f) return { kind: "root" };
  if (f.group_id) return { kind: "group", groupId: f.group_id };
  if (f.repo_id) return { kind: "repo", repoId: f.repo_id };
  return { kind: "root" };
}
