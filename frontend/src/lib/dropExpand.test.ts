import { describe, expect, it } from "vitest";

import { DROP_MAX_FILES, DROP_SCAN_MAX, expandDroppedEntries } from "./dropExpand";

// 2026-11-16 用户报障：把（文件夹里的）图片拖进资产库的组，蓝框亮了、松开什么都没发生。
// 根因是 Explorer 拖目录只给一个没有扩展名的目录占位 ⇒ 被媒体扩展名过滤整批丢掉。
// 这里锁住 entry 递归展开的四个真实失败路径：嵌套目录、readEntries 分批、上限、读失败跳过。

interface FakeFileEntry extends FileSystemFileEntry {
  __fileCalls: number;
}

function fileEntry(name: string, opts: { fail?: boolean; counter?: { calls: number } } = {}): FakeFileEntry {
  const e = {
    isFile: true,
    isDirectory: false,
    name,
    __fileCalls: 0,
    file: (ok: (f: File) => void, err?: (e: DOMException) => void) => {
      e.__fileCalls += 1;
      if (opts.counter) opts.counter.calls += 1;
      if (opts.fail) err?.(new DOMException("unreadable"));
      else ok(new File(["x"], name));
    },
  };
  return e as unknown as FakeFileEntry;
}

function dirEntry(children: FileSystemEntry[], opts: { chunk?: number; failRead?: boolean } = {}): FileSystemDirectoryEntry {
  const chunk = opts.chunk ?? 100;
  let cursor = 0;
  return {
    isFile: false,
    isDirectory: true,
    name: "dir",
    createReader: () => ({
      readEntries: (ok: (batch: FileSystemEntry[]) => void, err?: (e: DOMException) => void) => {
        if (opts.failRead) { err?.(new DOMException("read failed")); return; }
        const batch = children.slice(cursor, cursor + chunk);
        cursor += batch.length;
        ok(batch);
      },
    }),
  } as unknown as FileSystemDirectoryEntry;
}

const keepMedia = (name: string) => /\.(png|jpe?g|txt)$/i.test(name);

describe("expandDroppedEntries（拖入文件夹展开）", () => {
  it("嵌套目录递归展开，非媒体文件不创建 File 对象", async () => {
    const junkCounter = { calls: 0 };
    const root = dirEntry([
      fileEntry("cover.png"),
      fileEntry("notes.psd", { counter: junkCounter }),
      dirEntry([fileEntry("a.png"), fileEntry("a.txt"), fileEntry("Thumbs.db", { counter: junkCounter })]),
      dirEntry([dirEntry([fileEntry("deep.jpg")])]),
    ]);
    const { files, capped } = await expandDroppedEntries([root], keepMedia);
    expect(files.map((f) => f.name)).toEqual(["cover.png", "a.png", "a.txt", "deep.jpg"]);
    expect(capped).toBe(false);
    expect(junkCounter.calls).toBe(0);
  });

  it("readEntries 一次只给一批（~100 条），必须读到空为止", async () => {
    const many = Array.from({ length: 250 }, (_, i) => fileEntry(`img_${String(i).padStart(3, "0")}.png`));
    const { files } = await expandDroppedEntries([dirEntry(many, { chunk: 100 })], keepMedia);
    expect(files).toHaveLength(250);
    expect(files[0].name).toBe("img_000.png");
    expect(files[249].name).toBe("img_249.png");
  });

  it("超过单批上限就收手并标 capped", async () => {
    const many = Array.from({ length: DROP_MAX_FILES + 90 }, (_, i) => fileEntry(`p${i}.png`));
    const { files, capped } = await expandDroppedEntries([dirEntry(many, { chunk: 100 })], keepMedia);
    expect(files).toHaveLength(DROP_MAX_FILES);
    expect(capped).toBe(true);
  });

  it("大目录里的非媒体文件也计入扫描上限：扫满就停", async () => {
    let keepCalls = 0;
    const junk = Array.from({ length: DROP_SCAN_MAX + 200 }, (_, i) => fileEntry(`j${i}.bin`));
    const { files, capped } = await expandDroppedEntries([dirEntry(junk, { chunk: 100 })], (n) => {
      keepCalls += 1;
      return keepMedia(n);
    });
    expect(files).toHaveLength(0);
    expect(capped).toBe(true);
    expect(keepCalls).toBe(DROP_SCAN_MAX);
  });

  it("单个文件读失败只跳过它，不拖垮整批", async () => {
    const root = dirEntry([fileEntry("bad.png", { fail: true }), fileEntry("ok.png")]);
    const { files } = await expandDroppedEntries([root], keepMedia);
    expect(files.map((f) => f.name)).toEqual(["ok.png"]);
  });

  it("目录读取失败按空目录处理，不抛错", async () => {
    const root = dirEntry([fileEntry("lost.png")], { failRead: true });
    const { files, capped } = await expandDroppedEntries([root], keepMedia);
    expect(files).toHaveLength(0);
    expect(capped).toBe(false);
  });
});
