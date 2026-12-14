import { describe, expect, it } from "vitest";
import { IMPORT_MEDIA_PER_BATCH, importStemKey, planImportBatches, syncOpenDetailFromReceipt } from "./importBatches";

const media = (names: string[]) => names.map((n) => new File([new Uint8Array(1)], n, { type: "image/png" }));
const texts = (names: string[]) => names.map((n) => new File(["prompt"], n, { type: "text/plain" }));

describe("planImportBatches", () => {
  // 2026-11-16 真机事故：138 张的批逐张嵌入跑到 10 分钟被前端超时掐断，
  // 服务端仍写完入库而前端只归组了前两批 ⇒ 后 138 张漏组。批大小必须留出余量。
  it("默认单批媒体上限不超过 100（超时事故回归锁）", () => {
    expect(IMPORT_MEDIA_PER_BATCH).toBeLessThanOrEqual(100);
  });

  it("小批量原样单批（媒体在前、txt 在后，与未分批一致）", () => {
    const ms = media(["a.png", "b.png"]);
    const ts = texts(["a.txt", "b.txt"]);
    const plan = planImportBatches(ms, ts, 10);
    expect(plan).toHaveLength(1);
    expect(plan[0].map((f) => f.name)).toEqual(["a.png", "b.png", "a.txt", "b.txt"]);
  });

  it("超过上限按媒体数切批，同名 txt 跟着自己的媒体走", () => {
    const ms = media(["a.png", "b.png", "c.png", "d.png", "e.png"]);
    const ts = texts(["a.txt", "b.txt", "c.txt", "d.txt", "e.txt"]);
    const plan = planImportBatches(ms, ts, 2);
    expect(plan.map((b) => b.map((f) => f.name))).toEqual([
      ["a.png", "a.txt", "b.png", "b.txt"],
      ["c.png", "c.txt", "d.png", "d.txt"],
      ["e.png", "e.txt"],
    ]);
  });

  it("没配到同名媒体的 txt 并进最后一批（后端照旧计 sidecarMisses）", () => {
    const ms = media(["a.png", "b.png", "c.png"]);
    const ts = texts(["a.txt", "orphan.txt"]);
    const plan = planImportBatches(ms, ts, 2);
    expect(plan).toHaveLength(2);
    expect(plan[0].map((f) => f.name)).toEqual(["a.png", "a.txt", "b.png"]);
    expect(plan[1].map((f) => f.name)).toEqual(["c.png", "orphan.txt"]);
  });

  it("同名 txt 配对忽略大小写与扩展名差异（与后端 stem.lower() 同口径）", () => {
    const ms = media(["IMG_0001.PNG"]);
    const ts = texts(["img_0001.TXT"]);
    expect(importStemKey("IMG_0001.PNG")).toBe("img_0001");
    expect(planImportBatches(ms, ts, 1)[0].map((f) => f.name)).toEqual(["IMG_0001.PNG", "img_0001.TXT"]);
  });

  it("媒体数正好等于上限时仍是单批（不为空尾多开一批）", () => {
    const ms = media(["a.png", "b.png"]);
    const plan = planImportBatches(ms, texts(["a.txt"]), 2);
    expect(plan).toHaveLength(1);
    expect(plan[0]).toHaveLength(3);
  });

  it("默认上限能覆盖 3000 张图的典型数据集并切成多批", () => {
    const ms = media(Array.from({ length: 3000 }, (_, i) => `f${i}.png`));
    const ts = texts(Array.from({ length: 3000 }, (_, i) => `f${i}.txt`));
    const plan = planImportBatches(ms, ts);
    expect(plan.length).toBe(Math.ceil(3000 / IMPORT_MEDIA_PER_BATCH));
    const total = plan.reduce((n, b) => n + b.length, 0);
    expect(total).toBe(6000);
    for (const b of plan) {
      const mediaCount = b.filter((f) => f.name.endsWith(".png")).length;
      expect(mediaCount).toBeLessThanOrEqual(IMPORT_MEDIA_PER_BATCH);
      const txtCount = b.length - mediaCount;
      expect(txtCount).toBe(mediaCount);
    }
  });
});

describe("syncOpenDetailFromReceipt", () => {
  // 2026-11-20 用户报障：重拖「仅更新提示词」后，开着的详情弹窗仍显示旧提示词，
  // 必须手动刷新前端才看得到。根因＝refresh 只重拉列表 items，active 是独立快照不跟着变。
  const row = (id: string, prompt: string) => ({ id, prompt, repo_id: "r1" });

  it("详情没开 ⇒ 不动、不重拉版本", () => {
    const m = new Map([["a", row("a", "new")]]);
    expect(syncOpenDetailFromReceipt(null, m)).toEqual({ next: null, refreshId: "" });
  });

  it("开着的详情不在回执里 ⇒ 原样不动（它的提示词这次没改）", () => {
    const open = { id: "z", prompt: "old", repoId: "r1" };
    const m = new Map([["a", row("a", "new")]]);
    const r = syncOpenDetailFromReceipt(open, m);
    expect(r.next).toBe(open);
    expect(r.refreshId).toBe("");
  });

  it("命中回执 ⇒ 用新行覆盖弹窗内容、回报要重拉版本的 id，且保留 repoId", () => {
    const open = { id: "a", prompt: "old", repoId: "r1", tags: ["x"] };
    const m = new Map([["a", { id: "a", prompt: "new", repo_id: "r1", tags: [] as string[] }]]);
    const r = syncOpenDetailFromReceipt(open, m);
    expect(r.refreshId).toBe("a");
    expect(r.next).not.toBe(open);
    expect(r.next).toEqual({ id: "a", prompt: "new", repoId: "r1", repo_id: "r1", tags: [] });
  });

  it("回执含多条时只同步开着的那一条", () => {
    const open = { id: "b", prompt: "old" };
    const m = new Map([["a", row("a", "na")], ["b", row("b", "nb")]]);
    const r = syncOpenDetailFromReceipt(open, m);
    expect(r.refreshId).toBe("b");
    expect(r.next?.prompt).toBe("nb");
  });
});
