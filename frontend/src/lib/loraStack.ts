import {
  normalizeLoraStack, normalizeLoraWeight,
  type LoraStackEntry, type MediaInsertPreset,
} from "../stores/settings";

/** `<lora:文件名:权重>` 标签的唯一解析口径；权重可省略。 */
const LORA_TAG_RE = /<lora:\s*([^:>]+?)\s*(?::\s*([^>]*?)\s*)?>/gi;

export type StyleLoraSource = Pick<
  MediaInsertPreset,
  "styleLoras" | "styleLora" | "styleLoraWeight" | "loraName" | "loraWeight"
>;

/** 标签里的权重固定两位小数（与 ComfyUI 标签串、用户示例逐字同口径）。 */
export function formatLoraWeight(weight: number): string {
  return normalizeLoraWeight(weight).toFixed(2);
}

/** 只输出启用行；关掉的行既不进标签框，也不参与出图。 */
export function formatLoraTags(items: readonly LoraStackEntry[]): string {
  return items
    .filter((item) => item.name.trim() && item.enabled !== false)
    .map((item) => `<lora:${item.name.trim()}:${formatLoraWeight(item.weight)}>`)
    .join(" ");
}

/**
 * 解析标签串为栈。兼容用户粘贴的整段风格组；缺权重时按目录建议权重回填。
 * 同名只保留第一次出现的权重（与出图侧去重顺序一致）。
 */
export function parseLoraTags(
  text: string, weightFor?: (name: string) => number,
): LoraStackEntry[] {
  const out: LoraStackEntry[] = [];
  const seen = new Set<string>();
  for (const match of text.matchAll(LORA_TAG_RE)) {
    const name = (match[1] || "").trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    const rawWeight = (match[2] || "").trim();
    const parsed = rawWeight ? Number(rawWeight) : Number.NaN;
    out.push({
      name,
      weight: Number.isFinite(parsed)
        ? normalizeLoraWeight(parsed)
        : normalizeLoraWeight(weightFor?.(name) ?? 0.8),
    });
  }
  return out;
}

/** 预设里的风格栈：显式 `styleLoras`（含空数组＝主动清空）优先，否则回退旧单枚字段。 */
export function presetStyleLoraStack(
  preset: StyleLoraSource | null | undefined,
): LoraStackEntry[] {
  if (preset && Array.isArray(preset.styleLoras)) return normalizeLoraStack(preset.styleLoras);
  const legacyName = (preset?.styleLora || preset?.loraName || "").trim();
  if (!legacyName) return [];
  return [{
    name: legacyName,
    weight: normalizeLoraWeight(preset?.styleLoraWeight ?? preset?.loraWeight ?? 0.8),
  }];
}

/** 出图链只看启用行。 */
export function enabledLoras(items: readonly LoraStackEntry[]): LoraStackEntry[] {
  return items.filter((item) => item.name.trim() && item.enabled !== false);
}

/** 风格栈的出图口径（旧预设零迁移）。 */
export function illustrationStyleLoras(
  preset: StyleLoraSource | null | undefined,
): LoraStackEntry[] {
  return enabledLoras(presetStyleLoraStack(preset));
}
