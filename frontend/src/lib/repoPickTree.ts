// 资产库「导入到哪个作品」：仓库选择树的纯逻辑（2026-11-16 用户定案）。
//
// 此前导入弹层把 repoIds 平铺成按钮 ⇒ 同名的小仓库（SAVE01/SAVE02）分不清父级，
// 用户还得自己在脑子里记住层级。现在按 parentId 组织成可展开的树：
// 外层仓库点开才看到里面的小仓库，再点收起；默认目标仓库自动选中并展开其祖先。
// 组件只负责展开/收起与选中态，排序与层级都在这里（纯函数可测）。
import type { AssetGroupSummary } from "../api/ai/rag";
import type { Repo } from "../stores/repos";

export interface RepoChoice {
  id: string;
  name: string;
  parentId?: string;
  lastUsedAt?: number;
  createdAt?: number;
  /** repo＝真实仓库（物理存放）；group＝自建组（虚拟文件夹，选中后仍需解析物理仓库） */
  kind?: "repo" | "group";
  /** 仅 group：直属成员所在物理仓库（按组内最早成员排序），解析存放目标时优先认它 */
  repoIds?: string[];
}

export interface RepoPickNode extends RepoChoice {
  depth: number;
  children: RepoPickNode[];
}

function activity(choice: RepoChoice): number {
  return choice.lastUsedAt || choice.createdAt || 0;
}

function sortChoices(list: RepoChoice[]): RepoChoice[] {
  return [...list].sort(
    (a, b) => activity(b) - activity(a) || a.name.localeCompare(b.name, "zh-Hans-CN"),
  );
}

/** AssetsView 的 repos 存储 → 选择树输入（只取展示/排序需要的字段）。 */
export function repoChoicesFromRepos(repos: Repo[]): RepoChoice[] {
  return repos.map((repo) => ({
    id: repo.id,
    name: repo.name,
    parentId: repo.parentId,
    lastUsedAt: repo.lastUsedAt,
    createdAt: repo.createdAt,
    kind: "repo" as const,
  }));
}

/** 资产库自建组 → 选择树输入：与仓库同层混排（同首页文件夹卡），组中组挂父组下。 */
export function groupChoicesFromGroups(groups: AssetGroupSummary[]): RepoChoice[] {
  return groups.map((group) => ({
    id: group.id,
    name: group.name,
    parentId: group.parent_id || undefined,
    createdAt: group.created_at,
    kind: "group" as const,
    repoIds: group.repo_ids,
  }));
}

/** 按 parentId 建树；同层按最近使用排序。父仓库不存在的孤儿按顶层处理（不丢项）。 */
export function repoPickTree(choices: RepoChoice[]): RepoPickNode[] {
  const ids = new Set(choices.map((choice) => choice.id));
  const childrenOf = new Map<string, RepoChoice[]>();
  for (const choice of choices) {
    const parent = choice.parentId && ids.has(choice.parentId) ? choice.parentId : "";
    const list = childrenOf.get(parent) || [];
    list.push(choice);
    childrenOf.set(parent, list);
  }
  const nodeOf = (choice: RepoChoice, depth: number): RepoPickNode => ({
    ...choice,
    depth,
    children: sortChoices(childrenOf.get(choice.id) || []).map((child) => nodeOf(child, depth + 1)),
  });
  return sortChoices(childrenOf.get("") || []).map((choice) => nodeOf(choice, 0));
}

/** 从顶层到该仓库的名称路径（含自身）；找不到或成环时返回已走到的部分。 */
export function repoPickPath(choices: RepoChoice[], id: string): string[] {
  const byId = new Map(choices.map((choice) => [choice.id, choice]));
  const path: string[] = [];
  const seen = new Set<string>();
  let current = byId.get(id);
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    path.unshift(current.name);
    current = current.parentId ? byId.get(current.parentId) : undefined;
  }
  return path;
}

/** 默认目标仓库：优先「组内已加载图所属仓库」里仍存在的第一个，否则最近使用的仓库。
 *  只认真实仓库——组是虚拟文件夹，不能当物理存放目标。返回空串＝没有任何仓库可选。 */
export function defaultImportRepo(choices: RepoChoice[], preferred: string[] = []): string {
  const repos = choices.filter((choice) => choice.kind !== "group");
  const ids = new Set(repos.map((choice) => choice.id));
  const preferredHit = preferred.find((id) => ids.has(id));
  if (preferredHit) return preferredHit;
  return sortChoices(repos)[0]?.id || "";
}

/** 默认展开的祖先节点：保证选中项在树里一眼可见。 */
export function repoPickAncestors(choices: RepoChoice[], id: string): string[] {
  const byId = new Map(choices.map((choice) => [choice.id, choice]));
  const ancestors: string[] = [];
  const seen = new Set<string>();
  let current = byId.get(id);
  while (current?.parentId && !seen.has(current.id)) {
    seen.add(current.id);
    const parent = byId.get(current.parentId);
    if (!parent) break;
    ancestors.push(parent.id);
    current = parent;
  }
  return ancestors;
}
