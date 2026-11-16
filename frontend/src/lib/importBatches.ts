// 大批量导入分批（2026-11-16 用户报障：一次拖入 3000 张图 + 3000 个同名 txt）。
// 单请求塞几千个文件会撞前端上传超时、也看不到任何进度；按「媒体数」切成多批顺序传。
// ⚠ 媒体与同名 txt 必须留在同一批：后端只在**单个请求内**按文件名配对 txt（红线 16），
//    跨批拆散会让 txt 变成「没配到同名图」被忽略。
// 批大小从 200 降到 100（2026-11-16 真机）：单批耗时不由上传决定，而是逐张嵌入——
//    本机实测从 ~1.2s/张 恶化到 ~5.6s/张，138 张的批跑到 10 分钟被前端超时掐断
//    （服务端仍把文件写完并入库，前端只归组了已收到回执的前两批 ⇒ 后 138 张漏组）。
//    100/批 + 30 分钟超时给足余量。

/** 单批最多带多少个媒体文件（txt 侧车不计数，跟着自己的媒体走） */
export const IMPORT_MEDIA_PER_BATCH = 100;

/** 与后端 `Path(name).stem.strip().lower()` 同口径：去最后一个扩展名 + 去空白 + 小写 */
export function importStemKey(fileName: string): string {
  return fileName.replace(/\.[^./\\]*$/, "").trim().toLowerCase();
}

/**
 * 把「媒体 + 同名 txt」切成多批。小批量（≤ limit）原样返回单批，行为与未分批完全一致。
 * 没配到同名媒体的 txt 并进最后一批——后端仍会计入 sidecarMisses，提示口径不变。
 */
export function planImportBatches(media: File[], sidecars: File[], limit = IMPORT_MEDIA_PER_BATCH): File[][] {
  if (media.length <= limit || limit <= 0) return [[...media, ...sidecars]];
  const byStem = new Map<string, File[]>();
  for (const f of sidecars) {
    const key = importStemKey(f.name);
    const bucket = byStem.get(key);
    if (bucket) bucket.push(f);
    else byStem.set(key, [f]);
  }
  const batches: File[][] = [];
  let current: File[] = [];
  let mediaInCurrent = 0;
  for (const m of media) {
    if (mediaInCurrent >= limit) {
      batches.push(current);
      current = [];
      mediaInCurrent = 0;
    }
    current.push(m);
    mediaInCurrent += 1;
    const key = importStemKey(m.name);
    const extras = byStem.get(key);
    if (extras) {
      current.push(...extras);
      byStem.delete(key);
    }
  }
  for (const bucket of byStem.values()) current.push(...bucket);
  if (current.length > 0) batches.push(current);
  return batches;
}
