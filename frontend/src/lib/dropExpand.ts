// 拖入文件夹展开（2026-11-16 用户报障：把图片拖进资产库的组里没有任何反应）。
// Explorer 拖目录时 dataTransfer.files 只有一个没有扩展名的目录占位符，会被
// 「只收图片/视频」的扩展名过滤整批丢掉 ⇒ 必须用 entry API 递归展开。
// ⚠ webkitGetAsEntry 只在 drop 事件同步阶段可用，入口函数要由监听器直接调用。

/** 单批最多收多少个合格文件（防误拖超大目录后一次上传不可控；需覆盖 3000 图 + 3000 txt 的数据集） */
export const DROP_MAX_FILES = 8000;
/** 递归展开最多检查多少个文件条目（含被 keep 过滤掉的），限制遍历工作量 */
export const DROP_SCAN_MAX = 24000;

export interface ExpandDroppedResult {
  files: File[];
  /** 是否因上限提前收手（结果可能不完整） */
  capped: boolean;
}

function readBatch(reader: FileSystemDirectoryReader): Promise<FileSystemEntry[]> {
  // readEntries 每次最多返回约 100 条，必须反复读到空数组才是一个完整目录
  return new Promise((resolve) => reader.readEntries((batch) => resolve(batch), () => resolve([])));
}

function fileOf(entry: FileSystemFileEntry): Promise<File | null> {
  return new Promise((resolve) => entry.file((file) => resolve(file), () => resolve(null)));
}

/**
 * 把 entry 列表递归展开成文件列表；keep 按文件名（entry.name）过滤，
 * 被过滤掉的条目不创建 File 对象（大目录里大部分是非媒体文件时不白读）。
 */
export async function expandDroppedEntries(
  entries: FileSystemEntry[],
  keep: (fileName: string) => boolean,
): Promise<ExpandDroppedResult> {
  const files: File[] = [];
  let scanned = 0;
  let capped = false;

  const walk = async (entry: FileSystemEntry): Promise<void> => {
    if (capped) return;
    if (entry.isFile) {
      if (scanned >= DROP_SCAN_MAX) { capped = true; return; }
      scanned += 1;
      if (!keep(entry.name)) return;
      if (files.length >= DROP_MAX_FILES) { capped = true; return; }
      const file = await fileOf(entry as FileSystemFileEntry);
      if (file) files.push(file);
      return;
    }
    if (!entry.isDirectory) return;
    const reader = (entry as FileSystemDirectoryEntry).createReader();
    for (;;) {
      const batch = await readBatch(reader);
      if (batch.length === 0) break;
      for (const child of batch) {
        await walk(child);
        if (capped) break;
      }
      if (capped) break;
    }
  };

  for (const entry of entries) {
    await walk(entry);
    if (capped) break;
  }
  return { files, capped };
}
