/**
 * 把渠道卡的模型目录按渠道分段（M3 第二段）。
 *
 * 背景：DSH 的 `/v1/models` 是扁平列表，没有"哪个模型属于哪个渠道"；渠道归属来自
 * 插件声明的 `channels_url` 由核心代读后摊出的「渠道 → 模型」。有了它，同模型不同渠道
 * 才分得清——这正是用户要"分组明确"的原因。
 *
 * 规则（纯函数，按出现顺序稳定）：
 * - 无渠道的条目归到 `key: ""` 段（放在最前，保持"自己的模型优先可见"）；
 * - 同渠道连续条目合到一段；不重排（用户看到的顺序＝加入顺序）；
 * - 段内不重复（同一渠道同一模型只出现一次）。
 */
import type { ChatModelEntry } from "../stores/settings";

export type CatalogSegment = { key: string; entries: ChatModelEntry[] };

export function groupCatalogEntries(entries: ChatModelEntry[]): CatalogSegment[] {
  const segments: CatalogSegment[] = [];
  const index = new Map<string, CatalogSegment>();
  const seen = new Set<string>();
  for (const entry of entries) {
    if (!entry?.id) continue;
    const key = (entry.channel || "").trim();
    const dedupeKey = `${key}\u0000${entry.id}`;
    if (seen.has(dedupeKey)) continue;
    seen.add(dedupeKey);
    let segment = index.get(key);
    if (!segment) {
      segment = { key, entries: [] };
      index.set(key, segment);
      segments.push(segment);
    }
    segment.entries.push(entry);
  }
  // 无渠道段置顶：那是"还没拿到渠道归属"或用户手填的，放最前不挡路。
  return segments.sort((a, b) => (a.key === b.key ? 0 : a.key === "" ? -1 : b.key === "" ? 1 : 0));
}