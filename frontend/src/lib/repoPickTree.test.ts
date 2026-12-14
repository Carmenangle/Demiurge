import { describe, expect, it } from "vitest";

import {
  defaultImportRepo, groupChoicesFromGroups, repoChoicesFromRepos, repoPickAncestors,
  repoPickPath, repoPickTree, type RepoChoice,
} from "./repoPickTree";
import type { AssetGroupSummary } from "../api/ai/rag";
import type { Repo } from "../stores/repos";

// 导入目标仓库树（2026-11-16 用户定案）：
// 导入弹层必须像文件夹一样「先点开外层仓库，才看到里面的 SAVE01；再点收起」，
// 不能再把同名小仓库平铺成两行分不清父级；默认目标要自动选中并展开祖先。

const choice = (id: string, name: string, parentId?: string, lastUsedAt = 0): RepoChoice => ({
  id, name, parentId, lastUsedAt, createdAt: 1,
});

const choices: RepoChoice[] = [
  choice("p1", "仓库甲", undefined, 100),
  choice("c1", "SAVE01", "p1", 300),
  choice("c2", "SAVE02", "p1", 200),
  choice("p2", "仓库乙", undefined, 150),
  choice("p3", "仓库丙", undefined, 50),
];

describe("导入目标仓库树", () => {
  it("按 parentId 嵌套：顶层仓库下挂自己的小仓库，同层按最近使用排序", () => {
    const tree = repoPickTree(choices);
    expect(tree.map((node) => node.id)).toEqual(["p2", "p1", "p3"]);
    const p1 = tree.find((node) => node.id === "p1")!;
    expect(p1.children.map((node) => node.id)).toEqual(["c1", "c2"]);
    expect(p1.children.map((node) => node.depth)).toEqual([1, 1]);
    // 同名 SAVE 分属不同父级时各自挂在父节点下，不会变成两行无父级的平铺按钮
    expect(tree.filter((node) => node.name === "SAVE01")).toHaveLength(0);
  });

  it("父仓库不存在的孤儿按顶层处理（不丢项）", () => {
    const tree = repoPickTree([...choices, choice("orphan", "失联小仓库", "missing")]);
    expect(tree.map((node) => node.id)).toContain("orphan");
  });

  it("祖先路径给面包屑：顶层 → 自身；找不到返回空数组", () => {
    expect(repoPickPath(choices, "c1")).toEqual(["仓库甲", "SAVE01"]);
    expect(repoPickPath(choices, "p1")).toEqual(["仓库甲"]);
    expect(repoPickPath(choices, "nope")).toEqual([]);
  });

  it("默认目标：组内成员仓库优先，否则最近使用的仓库", () => {
    expect(defaultImportRepo(choices, ["p3", "c2"])).toBe("p3");
    expect(defaultImportRepo(choices, [])).toBe("c1");   // lastUsedAt 最大
    expect(defaultImportRepo(choices, ["missing"])).toBe("c1");
    expect(defaultImportRepo([], [])).toBe("");
  });

  it("默认展开的祖先链：保证选中的小仓库在树里可见", () => {
    expect(repoPickAncestors(choices, "c1")).toEqual(["p1"]);
    expect(repoPickAncestors(choices, "p1")).toEqual([]);
    expect(repoPickAncestors(choices, "nope")).toEqual([]);
  });

  it("repos 存储 → 选择树输入（只带层级与最近使用时间）", () => {
    const repos = [
      { id: "r1", name: "仓库", parentId: "r0", lastUsedAt: 9, createdAt: 1 },
    ] as Repo[];
    expect(repoChoicesFromRepos(repos)).toEqual([
      { id: "r1", name: "仓库", parentId: "r0", lastUsedAt: 9, createdAt: 1, kind: "repo" },
    ]);
  });
});

// 2026-11-18 用户报障：导入弹层只列作品仓库，拖文件夹建的自建组（炼丹素材等）
// 不在选项里。组与仓库同层混排进选择树；组是虚拟文件夹，物理存放仍解析真实仓库。
describe("导入选择树含自建组", () => {
  const group = (id: string, name: string, parent_id = "", created_at = 1): AssetGroupSummary => ({
    id, name, parent_id, created_at, count: 0, latest: null,
  });

  it("groups → 选择树输入：顶层组无父级，组中组挂父组下", () => {
    expect(groupChoicesFromGroups([group("g1", "炼丹素材"), group("g2", "子组", "g1", 5)])).toEqual([
      { id: "g1", name: "炼丹素材", parentId: undefined, createdAt: 1, kind: "group" },
      { id: "g2", name: "子组", parentId: "g1", createdAt: 5, kind: "group" },
    ]);
  });

  it("组与仓库混排建树：组中组嵌套，不丢项", () => {
    const mixed = [...choices, ...groupChoicesFromGroups([
      group("g1", "炼丹素材", "", 400), group("g2", "厚涂精致", "", 250), group("g3", "子组", "g1"),
    ])];
    const tree = repoPickTree(mixed);
    expect(tree.map((node) => node.id)).toEqual(["g1", "g2", "p2", "p1", "p3"]);
    const g1 = tree.find((node) => node.id === "g1")!;
    expect(g1.children.map((node) => node.id)).toEqual(["g3"]);
    expect(g1.kind).toBe("group");
  });

  it("defaultImportRepo 只认真实仓库：组再新也不能当物理存放目标", () => {
    const mixed = [...choices, ...groupChoicesFromGroups([group("g1", "炼丹素材", "", 999)])];
    expect(defaultImportRepo(mixed, [])).toBe("c1");
    expect(defaultImportRepo(mixed, ["g1"])).toBe("c1");
    expect(defaultImportRepo(groupChoicesFromGroups([group("g1", "只有组")]), [])).toBe("");
  });

  it("组摘要带成员仓库 repoIds；选组存放优先认它而非最近使用仓库", () => {
    // 2026-11-20 用户报障：厚涂精致的图在「原创」(p3)，重拖却按最近使用存进 c1，
    // 按文件夹去重扫不到 p3 那份 ⇒ 组内同名两份。组摘要 repo_ids 就是修这个的真源。
    const withRepos: AssetGroupSummary = { ...group("g2", "厚涂精致"), repo_ids: ["p3", "c1"] };
    const carried = groupChoicesFromGroups([withRepos])[0];
    expect(carried.repoIds).toEqual(["p3", "c1"]);
    const mixed = [...choices, ...groupChoicesFromGroups([withRepos])];
    // preferred 用组成员仓库 ⇒ 最早成员所在的 p3 胜出，压过最近使用的 c1
    expect(defaultImportRepo(mixed, carried.repoIds ?? [])).toBe("p3");
    // 无成员仓库（新建组）才回退最近使用
    expect(defaultImportRepo(mixed, [])).toBe("c1");
  });
});
