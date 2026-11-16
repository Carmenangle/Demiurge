import { describe, expect, it } from "vitest";
import { IMPORT_MEDIA_PER_BATCH, importStemKey, planImportBatches } from "./importBatches";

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
