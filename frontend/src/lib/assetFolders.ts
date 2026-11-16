// 资产库文件夹（2026-11-16）：把「仓库 → 小仓库」与用户自建「组」统一成文件夹卡片。
//
// 为什么需要这一层：资产库此前是全站平铺（千图库里找一张图只能靠搜索）。现在默认
// 文件夹式导航——根目录是顶层仓库 + 组，点进仓库看小仓库与图，点进组看子组与图。
// 卡片要的两样东西（张数 + 最新封面）由后端一次聚合（/rag/asset-folders 与
// /rag/asset-groups/list），这里只负责**组织**：
// - 顶层仓库的张数/封面要包含子仓库（「仓库」这张文件夹打开后是「小仓库 + 直属图」）；
// - 组中组同理：组卡片的张数/封面折叠整棵子树（打开后是「子组 + 直属图」）；
// - 没有任何产出的仓库默认不出现（用户定案：空仓库不占位置）。组是用户显式建的，
//   空组仍显示——它要能被点开、改名、删除。
import type { AssetFolderSummary, AssetGroupSummary } from "../api/ai/rag";
import type { Repo } from "../stores/repos";

export interface FolderCard {
  kind: "repo" | "group";
  id: string;                 // 仓库 id / 组 id
  name: string;
  count: number;              // 未归组张数（组卡片＝组内张数，含子组）
  grouped?: number;           // 已转移到组的张数（仅仓库文件夹；0 张时提示「图在组里」）
  latest: AssetFolderSummary["latest"];
  repoIds: string[];          // 仓库文件夹：自身 + 子仓库；组文件夹：空
  createdAt: number;          // 空文件夹/空组排序用
}

function foldSummary(
  ids: string[],
  folders: Record<string, AssetFolderSummary>,
): { count: number; grouped: number; latest: AssetFolderSummary["latest"] } {
  let count = 0;
  let grouped = 0;
  let latest: AssetFolderSummary["latest"] = null;
  for (const id of ids) {
    const summary = folders[id];
    if (!summary) continue;
    count += summary.count || 0;
    grouped += summary.grouped || 0;
    if (!summary.latest) continue;
    if (!latest || (summary.latest.created_at || 0) > (latest.created_at || 0)) latest = summary.latest;
  }
  return { count, grouped, latest };
}

/** 拖入文件夹时要归入的同名组：同层（同父）同名 → 复用（重拖同一文件夹不建重复组）。 */
export function findSiblingGroup(
  groups: AssetGroupSummary[],
  parentId: string,
  name: string,
): AssetGroupSummary | undefined {
  const want = name.trim();
  if (!want) return undefined;
  return groups.find((g) => (g.parent_id || "") === (parentId || "") && g.name.trim() === want);
}

/** 顶层仓库 → 文件夹卡片（张数/封面按「自身 + 全部子仓库」折叠；空仓库不出现）。 */
export function repoFolderCards(
  repos: Repo[],
  folders: Record<string, AssetFolderSummary>,
): FolderCard[] {
  const children = new Map<string, Repo[]>();
  for (const repo of repos) {
    if (!repo.parentId) continue;
    const list = children.get(repo.parentId) || [];
    list.push(repo);
    children.set(repo.parentId, list);
  }
  return repos.filter((repo) => !repo.parentId).map((repo) => {
    const ids = [repo.id, ...(children.get(repo.id) || []).map((child) => child.id)];
    const folded = foldSummary(ids, folders);
    return {
      kind: "repo" as const,
      id: repo.id,
      name: repo.name,
      count: folded.count,
      grouped: folded.grouped,
      latest: folded.latest,
      repoIds: ids,
      createdAt: repo.createdAt || 0,
    };
  }).filter((card) => card.count + (card.grouped || 0) > 0);
}

/** 某个仓库文件夹的直属子仓库 → 文件夹卡片（小仓库张数只算自己；空小仓库不出现）。 */
export function childFolderCards(
  repos: Repo[],
  parentId: string,
  folders: Record<string, AssetFolderSummary>,
): FolderCard[] {
  return repos
    .filter((repo) => repo.parentId === parentId)
    .map((repo) => {
      const folded = foldSummary([repo.id], folders);
      return {
        kind: "repo" as const,
        id: repo.id,
        name: repo.name,
        count: folded.count,
        grouped: folded.grouped,
        latest: folded.latest,
        repoIds: [repo.id],
        createdAt: repo.createdAt || 0,
      };
    })
    .filter((card) => card.count + (card.grouped || 0) > 0);
}

/** 父组缺失（坏数据/父组刚被删）一律当顶层，避免整棵子树在界面上消失。 */
function effectiveParent(group: AssetGroupSummary, byId: Map<string, AssetGroupSummary>): string {
  const parent = group.parent_id || "";
  return parent && byId.has(parent) ? parent : "";
}

/** 组子树闭合：自身 + 全部后代组（带环防护）。 */
function groupSubtree(groups: AssetGroupSummary[], rootId: string): AssetGroupSummary[] {
  const byId = new Map(groups.map((group) => [group.id, group]));
  const children = new Map<string, AssetGroupSummary[]>();
  for (const group of groups) {
    const parent = effectiveParent(group, byId);
    if (!parent) continue;
    const list = children.get(parent) || [];
    list.push(group);
    children.set(parent, list);
  }
  const out: AssetGroupSummary[] = [];
  const seen = new Set<string>();
  const queue = [rootId];
  while (queue.length > 0) {
    const id = queue.shift()!;
    const group = byId.get(id);
    if (!group || seen.has(id)) continue;
    seen.add(id);
    out.push(group);
    queue.push(...(children.get(id) || []).map((child) => child.id));
  }
  return out;
}

function groupFolderCard(group: AssetGroupSummary, subtree: AssetGroupSummary[]): FolderCard {
  let count = 0;
  let latest: AssetFolderSummary["latest"] = null;
  for (const node of subtree) {
    count += node.count || 0;
    if (!node.latest) continue;
    if (!latest || (node.latest.created_at || 0) > (latest.created_at || 0)) latest = node.latest;
  }
  return {
    kind: "group" as const,
    id: group.id,
    name: group.name,
    count,
    latest,
    repoIds: [],
    createdAt: group.created_at || 0,
  };
}

/** 顶层组 → 文件夹卡片（张数/封面折叠整棵子树）。 */
export function groupFolderCards(groups: AssetGroupSummary[]): FolderCard[] {
  const byId = new Map(groups.map((group) => [group.id, group]));
  return groups
    .filter((group) => effectiveParent(group, byId) === "")
    .map((group) => groupFolderCard(group, groupSubtree(groups, group.id)));
}

/** 某个组内的直属子组 → 文件夹卡片（组中组；张数/封面含各自子树）。 */
export function childGroupCards(
  groups: AssetGroupSummary[],
  parentId: string,
): FolderCard[] {
  const byId = new Map(groups.map((group) => [group.id, group]));
  return groups
    .filter((group) => effectiveParent(group, byId) === parentId)
    .map((group) => groupFolderCard(group, groupSubtree(groups, group.id)));
}

/** 面包屑：从顶层到该组的祖先链（含自身）。找不到/成环时返回已走到的部分。 */
export function groupAncestorPath(
  groups: AssetGroupSummary[],
  groupId: string,
): AssetGroupSummary[] {
  const byId = new Map(groups.map((group) => [group.id, group]));
  const path: AssetGroupSummary[] = [];
  const seen = new Set<string>();
  let current = byId.get(groupId);
  while (current && !seen.has(current.id)) {
    seen.add(current.id);
    path.unshift(current);
    const parent = effectiveParent(current, byId);
    current = parent ? byId.get(parent) : undefined;
  }
  return path;
}

/** 排序：最近有图的在前；没图的按新建时间/名字垫底（不让空文件夹抢首位）。 */
export function sortFolderCards(cards: FolderCard[]): FolderCard[] {
  return [...cards].sort((a, b) => {
    const at = a.latest?.created_at || 0;
    const bt = b.latest?.created_at || 0;
    if (at !== bt) return bt - at;
    if (a.count !== b.count) return b.count - a.count;
    if (a.createdAt !== b.createdAt) return b.createdAt - a.createdAt;
    return a.name.localeCompare(b.name, "zh-Hans-CN");
  });
}

/** 面包屑/标题用：仓库文件夹显示仓库标签（「仓库 · 作品」由上层决定）。 */
export function folderCardById(cards: FolderCard[], id: string): FolderCard | undefined {
  return cards.find((card) => card.id === id);
}
