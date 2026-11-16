import { afterEach, describe, expect, it, vi } from "vitest";
// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";
import { importAssets } from "./ai";

// 资产库拖拽导入的 wire 契约：multipart 必带 repo_id/output_dir/全部 files，
// 后端按文件返回 {items:[{item,duplicate}], errors:[{name,error}], duplicates}。
// 语义索引不在请求里等：后端收到记录后由后台队列补写（回执不再带 embedded）。
describe("importAssets wire", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("multipart 携带仓库根与全部文件，返回 items+errors", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      items: [{ item: { id: "gen-1", prompt: "1girl" }, duplicate: false }],
      errors: [{ name: "b.txt", error: "不支持的文件类型：.txt" }],
      duplicates: 0,
    }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const files = [
      new File(["a"], "a.png", { type: "image/png" }),
      new File(["b"], "b.mp4", { type: "video/mp4" }),
    ];
    const result = await importAssets("repo-1", "D:/works", files);

    expect(result.items[0].item.prompt).toBe("1girl");
    expect(result.items[0].duplicate).toBe(false);
    expect(result.duplicates).toBe(0);
    expect(result.errors[0].name).toBe("b.txt");

    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(String(url)).toMatch(/\/api\/rag\/assets\/import$/);
    const form = init.body as FormData;
    expect(form.get("repo_id")).toBe("repo-1");
    expect(form.get("output_dir")).toBe("D:/works");
    expect(form.get("group_id")).toBe("");
    expect(form.get("on_conflict")).toBe("rename");
    expect(form.getAll("files").map((f) => (f as File).name)).toEqual(["a.png", "b.mp4"]);
  });

  // 2026-11-16 用户定案：同名不同内容必须由用户选（覆盖不可自动做）——
  // UI 走 ask，服务端把冲突文件原样退回，不落盘也不归组。
  it("ask 策略随表单传给服务端，冲突清单原样返回", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      items: [], errors: [], conflicts: [{ name: "0001.png", existingName: "0001.png" }],
    }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await importAssets("repo-1", "D:/works",
      [new File(["a"], "0001.png", { type: "image/png" })], "grp-1", "ask");

    expect(result.conflicts?.[0]).toEqual({ name: "0001.png", existingName: "0001.png" });
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.body as FormData).get("on_conflict")).toBe("ask");
  });

  // 2026-11-16 用户报障：删掉的图重拖回来却没显示（文件写了，记录还留在回收站）。
  // 后端改为显式恢复并回执 revived 计数；前端据此提示「恢复 N 个」。
  it("回收站里的图被重导时，回执带 revived 计数", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      items: [{ item: { id: "gen-1" }, duplicate: true, revived: true }],
      errors: [], duplicates: 1, revived: 1,
    }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await importAssets("repo-1", "D:/works",
      [new File(["a"], "a.png", { type: "image/png" })]);

    expect(result.revived).toBe(1);
    expect(result.items[0].revived).toBe(true);
  });

  // 2026-11-16 真机事故：第 3 批 10 分钟超时后前端放弃，服务端照旧写完 ⇒ 138 张漏归组。
  // 归组改由服务端入库时完成（group_id 随批传），客户端断开不再留下半状态。
  it("带组导入时把 group_id 传给服务端（服务端入库即归组）", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      items: [{ item: { id: "gen-1" }, duplicate: false }], errors: [], grouped: 1,
    }), { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await importAssets("repo-1", "D:/works",
      [new File(["a"], "a.png", { type: "image/png" })], "grp-abcd1234");

    expect(result.grouped).toBe(1);
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect((init.body as FormData).get("group_id")).toBe("grp-abcd1234");
  });

  it("非 2xx 抛出后端 detail（未配置仓库文件夹等）", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({ detail: "尚未配置「仓库文件夹」" }),
      { status: 400, headers: { "Content-Type": "application/json" } },
    )));
    await expect(importAssets("repo-1", "", [new File(["a"], "a.png")]))
      .rejects.toThrow("仓库文件夹");
  });

  // 2026-11-16 真机：旧的 10 分钟上限被 138 张的批跑穿（当时逐张同步嵌入）；
  // 现在导入不等嵌入，但视频/超大文件夹仍需宽松上限，保留 30 分钟作安全网。
  it("上传超时给到 30 分钟（超时事故回归锁）", () => {
    const src = readFileSync("src/api/ai/rag.ts", "utf-8").replace(/\r\n/g, "\n");
    expect(src).toContain('"/rag/assets/import", form, 30 * 60 * 1000');
  });
});
