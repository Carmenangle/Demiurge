import { describe, expect, it } from "vitest";

import {
  defaultImportRepo, repoChoicesFromRepos, repoPickAncestors, repoPickPath, repoPickTree,
  type RepoChoice,
} from "./repoPickTree";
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
      { id: "r1", name: "仓库", parentId: "r0", lastUsedAt: 9, createdAt: 1 },
    ]);
  });
});
