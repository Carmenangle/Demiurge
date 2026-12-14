import { describe, expect, it } from "vitest";

import {
  childFolderCards, childGroupCards, findSiblingGroup, groupAncestorPath, groupDisplayPath, groupFolderCards,
  mergeSameDirNames, repoFolderCards, repoGroupCards, sortFolderCards,
} from "./assetFolders";
import type { AssetGroupSummary } from "../api/ai/rag";
import type { Repo } from "../stores/repos";
import type { RepoChoice } from "./repoPickTree";

// 资产库文件夹卡片（2026-11-16）：根目录＝顶层仓库 + 组。
// 关键口径：顶层仓库卡片的张数/封面要包含子仓库（打开后是「小仓库 + 直属图」，
// 两者数量必须对得上）；组中组同理折叠整棵子树；空仓库默认不出现。

const repo = (id: string, name: string, parentId?: string, createdAt = 1): Repo => ({
  id, name, parentId, createdAt,
});

const repos: Repo[] = [
  repo("p1", "仓库甲", undefined, 100),
  repo("c1", "SAVE01", "p1", 200),
  repo("c2", "SAVE02", "p1", 300),
  repo("p2", "空仓库", undefined, 50),
];

const folders = {
  p1: { count: 5, grouped: 1, latest: { url: "u-p1", thumbUrl: "", mediaType: "image", created_at: 1000 } },
  c1: { count: 7, grouped: 2, latest: { url: "u-c1", thumbUrl: "", mediaType: "image", created_at: 3000 } },
  c2: { count: 2, grouped: 0, latest: { url: "u-c2", thumbUrl: "", mediaType: "video", created_at: 2000 } },
  p2: { count: 0, grouped: 0, latest: null },
};

const group = (
  id: string, name: string, count: number,
  opts: Partial<AssetGroupSummary> = {},
): AssetGroupSummary => ({
  id, name, parent_id: "", created_at: 1, count, latest: null, ...opts,
});

describe("仓库文件夹卡片", () => {
  it("顶层仓库折叠自身 + 全部子仓库的张数与最新封面", () => {
    const cards = repoFolderCards(repos, folders);
    const p1 = cards.find((c) => c.id === "p1")!;
    expect(p1.count).toBe(14);                       // 5 + 7 + 2
    expect(p1.grouped).toBe(3);                      // 已转移到组的张数（1 + 2）
    expect(p1.latest?.url).toBe("u-c1");             // 子仓库最新那张（3000）
    expect(p1.repoIds).toEqual(["p1", "c1", "c2"]);
  });

  it("没有任何产出的仓库默认不出现（用户定案：空文件夹不占位置）", () => {
    const cards = repoFolderCards(repos, folders);
    expect(cards.map((c) => c.id)).toEqual(["p1"]);  // p2 0 张 0 在组 ⇒ 不出现
    // 图全在组里（count 0 + grouped > 0）仍要出现，不然用户以为图丢了
    const groupedOnly = repoFolderCards(
      [repo("p3", "全在组里")],
      { p3: { count: 0, grouped: 4, latest: null } },
    );
    expect(groupedOnly.map((c) => c.id)).toEqual(["p3"]);
    // 空小仓库同样不出现
    expect(childFolderCards(repos, "p1", folders).map((c) => c.id)).toEqual(["c1", "c2"]);
    expect(childFolderCards(
      [repo("p1", "仓库甲"), repo("c3", "空SAVE", "p1")],
      "p1",
      { c3: { count: 0, grouped: 0, latest: null } },
    )).toEqual([]);
  });

  it("后端缺摘要时不炸：全部按 0 张处理 ⇒ 不收任何仓库卡", () => {
    expect(repoFolderCards(repos, {})).toEqual([]);
  });
});

describe("组文件夹卡片（组中组）与排序", () => {
  it("组卡片取组自己的张数/封面（与仓库摘要无关）", () => {
    const groups = [group("grp-1", "喜欢", 3, {
      created_at: 500,
      latest: { url: "g1", thumbUrl: "g1t", mediaType: "image", created_at: 4000 },
    })];
    const cards = groupFolderCards(groups);
    expect(cards[0]).toMatchObject({ kind: "group", id: "grp-1", name: "喜欢", count: 3 });
    expect(cards[0].latest?.thumbUrl).toBe("g1t");
    expect(cards[0].repoIds).toEqual([]);
  });

  it("顶层组卡片的张数/封面折叠整棵子树；子组卡只在自己的父组里出现", () => {
    const groups = [
      group("top", "顶层", 2, {
        latest: { url: "t", thumbUrl: "", mediaType: "image", created_at: 1000 },
      }),
      group("mid", "中层", 3, {
        parent_id: "top",
        latest: { url: "m", thumbUrl: "", mediaType: "image", created_at: 3000 },
      }),
      group("leaf", "叶层", 4, {
        parent_id: "mid",
        latest: { url: "l", thumbUrl: "", mediaType: "image", created_at: 2000 },
      }),
      group("other", "别处", 1),
    ];
    const topCards = groupFolderCards(groups);
    expect(topCards.map((c) => c.id).sort()).toEqual(["other", "top"]);
    const top = topCards.find((c) => c.id === "top")!;
    expect(top.count).toBe(9);                        // 2 + 3 + 4
    expect(top.latest?.url).toBe("m");                // 子树里最新那张（3000）
    const midCards = childGroupCards(groups, "top");
    expect(midCards.map((c) => c.id)).toEqual(["mid"]);
    expect(midCards[0].count).toBe(7);                // 自身 + 叶层
    expect(childGroupCards(groups, "mid").map((c) => c.id)).toEqual(["leaf"]);
    expect(childGroupCards(groups, "leaf")).toEqual([]);
  });

  it("父组缺失的孤儿组当顶层（坏数据不让整棵子树消失）", () => {
    const cards = groupFolderCards([group("orphan", "孤儿", 1, { parent_id: "gone" })]);
    expect(cards.map((c) => c.id)).toEqual(["orphan"]);
  });

  it("面包屑祖先链从顶层到当前组（含自身），成环不死循环", () => {
    const groups = [
      group("top", "顶层", 0),
      group("mid", "中层", 0, { parent_id: "top" }),
      group("leaf", "叶层", 0, { parent_id: "mid" }),
    ];
    expect(groupAncestorPath(groups, "leaf").map((g) => g.id)).toEqual(["top", "mid", "leaf"]);
    expect(groupAncestorPath(groups, "missing")).toEqual([]);
    const cyclic = [
      group("a", "A", 0, { parent_id: "b" }),
      group("b", "B", 0, { parent_id: "a" }),
    ];
    expect(groupAncestorPath(cyclic, "a").map((g) => g.id)).toEqual(["b", "a"]);
  });

  it("排序：最近有图的在前，空组垫底（不抢首位）", () => {
    const cards = sortFolderCards([
      ...repoFolderCards(repos, folders),
      ...groupFolderCards([
        group("grp-1", "喜欢", 3),
        group("grp-2", "新建但空", 0, { created_at: 10000 }),
      ]),
    ]);
    expect(cards[0].id).toBe("p1");                   // 最新封面 3000
    expect(cards[1].id).toBe("grp-1");                // 有图组排在空组前
    expect(cards.slice(2).map((c) => c.id)).toEqual(["grp-2"]);
  });
});

// 2026-11-16 用户定案：拖文件夹＝把整个组投进来（组视图＝子组、根目录＝顶层组）。
// 2026-11-25 用户定案：在某个仓库里新建的组，「挂在那个仓库下」显示（仓库甲 / 素材），
// 根目录不重复出现；归属仓库被删（注册表里找不到）⇒ 回根目录，组不消失。
describe("组挂仓库（归属仓库）", () => {
  const repoIds = ["p1", "c1", "c2", "p2"];
  const groups = [
    group("g-root", "根组", 1),
    group("g-repo", "素材", 2, { repo_id: "p1" }),
    group("g-child", "子组", 0, { parent_id: "g-repo", repo_id: "p1" }),
    group("g-gone", "孤儿仓库组", 0, { repo_id: "deleted-repo" }),
    group("g-c1", "小仓库组", 1, { repo_id: "c1" }),
  ];

  it("根目录不再显示挂在仓库下的组；归属仓库不存在时回根目录", () => {
    expect(groupFolderCards(groups, repoIds).map((c) => c.id).sort())
      .toEqual(["g-gone", "g-root"]);
  });

  it("仓库视图只列归属本仓库的顶层组（子组只在父组里出现）", () => {
    expect(repoGroupCards(groups, "p1", repoIds).map((c) => c.id)).toEqual(["g-repo"]);
    expect(repoGroupCards(groups, "c1", repoIds).map((c) => c.id)).toEqual(["g-c1"]);
    expect(repoGroupCards(groups, "p2", repoIds)).toEqual([]);
    expect(repoGroupCards(groups, "p1", repoIds).map((c) => c.id)).not.toContain("g-child");
    // p1 的组卡张数折叠子树（2 + 0）
    expect(repoGroupCards(groups, "p1", repoIds)[0].count).toBe(2);
  });

  it("完整组路径拼归属仓库（含小仓库）+ 组祖先；根目录组不加空前缀", () => {
    const choices: RepoChoice[] = [
      { id: "p1", name: "仓库甲", kind: "repo" },
      { id: "c1", name: "小仓库乙", parentId: "p1", kind: "repo" },
    ];
    const scoped = [
      group("g-repo", "素材", 2, { repo_id: "c1" }),
      group("g-child", "子组", 0, { parent_id: "g-repo", repo_id: "c1" }),
      group("g-root", "根组", 1),
      group("g-gone", "失联仓库组", 0, { repo_id: "deleted-repo" }),
    ];
    expect(groupDisplayPath(scoped, choices, "g-repo")).toEqual(["仓库甲", "小仓库乙", "素材"]);
    expect(groupDisplayPath(scoped, choices, "g-child")).toEqual(["仓库甲", "小仓库乙", "素材", "子组"]);
    expect(groupDisplayPath(scoped, choices, "g-root")).toEqual(["根组"]);
    expect(groupDisplayPath(scoped, choices, "g-gone")).toEqual(["失联仓库组"]);
    expect(groupDisplayPath(scoped, choices, "missing")).toEqual([]);
  });

  it("不传仓库注册表时保持旧行为（全部顶层组算根目录）", () => {
    expect(groupFolderCards(groups).map((c) => c.id).sort())
      .toEqual(["g-c1", "g-gone", "g-repo", "g-root"]);
  });
});

describe("同目录同名合并（2026-12-02 用户语义：同一文件夹下不会有两个同名文件夹）", () => {
  const rc = [
    { kind: "repo" as const, id: "r1", name: "仓库甲", count: 5, grouped: 1,
      latest: { url: "u-repo", thumbUrl: "", mediaType: "image", created_at: 1000 },
      repoIds: ["r1"], createdAt: 100 },
  ];
  const latestNewer = { url: "u-group", thumbUrl: "", mediaType: "image", created_at: 2000 };

  it("同目录同名 ⇒ 折进文件夹卡，并记 mergedGroupId（点进去走 union 视图）", () => {
    const g = [{ kind: "group" as const, id: "g1", name: "仓库甲", count: 3,
      latest: latestNewer, repoIds: [], createdAt: 1, homeRepoId: "r1" }];
    const merged = mergeSameDirNames(rc, g);
    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({ kind: "repo", id: "r1", count: 8, mergedGroupId: "g1" });
    expect(merged[0].latest?.url).toBe("u-group");
  });

  it("不同名的组留在本目录（不合并）", () => {
    const g = [{ kind: "group" as const, id: "g3", name: "别的组", count: 2,
      latest: null, repoIds: [], createdAt: 1, homeRepoId: "r1" }];
    const merged = mergeSameDirNames(rc, g);
    expect(merged.map((c) => c.id).sort()).toEqual(["g3", "r1"]);
    expect(merged.find((c) => c.id === "r1")?.count).toBe(5);
  });

  it("Anima 目录下「角色甲」子文件夹 + 同名组 ⇒ 4+6=10，组卡消失", () => {
    const folders = [{ kind: "repo" as const, id: "han", name: "角色甲", count: 4,
      latest: null, repoIds: ["han"], createdAt: 1 }];
    const groupCards = [{ kind: "group" as const, id: "grp-han", name: "角色甲", count: 6,
      latest: null, repoIds: [], createdAt: 2, homeRepoId: "anima" }];
    const merged = mergeSameDirNames(folders, groupCards);
    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({ id: "han", count: 10, mergedGroupId: "grp-han" });
  });

  it("不改入参（文件夹卡/组卡对象不被 mutate）", () => {
    const g = [{ kind: "group" as const, id: "g1", name: "仓库甲", count: 3,
      latest: latestNewer, repoIds: [], createdAt: 1, homeRepoId: "r1" }];
    mergeSameDirNames(rc, g);
    expect(rc[0].count).toBe(5);
    expect(rc[0].latest?.url).toBe("u-repo");
  });
});

describe("拖入文件夹→同名组复用", () => {
  const groups = [
    group("top-a", "平涂", 10),
    group("sub-a", "平涂赛璐璐训练集", 3, { parent_id: "top-a" }),
    group("sub-b", "别的", 1, { parent_id: "top-a" }),
  ];

  it("同层同名命中（前后空白与空 parent_id 都归一）", () => {
    expect(findSiblingGroup(groups, "top-a", " 平涂赛璐璐训练集 ")?.id).toBe("sub-a");
    expect(findSiblingGroup(groups, "", "平涂")?.id).toBe("top-a");
  });

  it("不同层不串：组内重名不会复用根目录的同名组", () => {
    expect(findSiblingGroup(groups, "sub-a", "平涂")).toBeUndefined();
    expect(findSiblingGroup(groups, "top-a", "不存在")).toBeUndefined();
    expect(findSiblingGroup(groups, "top-a", "   ")).toBeUndefined();
  });

  // 2026-11-25：顶层同名组按归属仓库分区——拖进仓库甲的同名文件夹要复用仓库甲的组，
  // 不能并进根目录那个；子组继承父组归属，只看 parent。
  it("顶层同名按归属仓库分区，子组只看 parent", () => {
    const scoped = [
      group("g-root", "素材", 2),
      group("g-repo", "素材", 3, { repo_id: "p1" }),
    ];
    expect(findSiblingGroup(scoped, "", "素材", "p1")?.id).toBe("g-repo");
    expect(findSiblingGroup(scoped, "", "素材", "other")).toBeUndefined();
    expect(findSiblingGroup(scoped, "", "素材")?.id).toBe("g-root");
    expect(findSiblingGroup(
      [group("c", "素材", 1, { parent_id: "p", repo_id: "p1" })],
      "p", "素材", "other",
    )?.id).toBe("c");
  });
});
