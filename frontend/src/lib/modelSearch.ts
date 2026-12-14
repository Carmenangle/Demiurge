export function filterModelNames(models: string[], query: string): string[] {
  const terms = query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return models;
  return models.filter((model) => {
    const name = model.toLocaleLowerCase();
    return terms.every((term) => name.includes(term));
  });
}

/** 槽位要的能力：对话＝completion，视觉描述＝vision，嵌入＝embedding。 */
export type ModelCapability = "completion" | "vision" | "embedding";

export type ModelCapabilities = Record<string, string[]> | undefined;

/**
 * 按能力筛模型名。**能力未知一律保留**：云端服务不报能力、旧后端不带这个字段、
 * 名字与能力表对不上，都不能把列表清空（否则用户一个模型都选不到）。
 */
export function filterByCapability(
  models: string[], capabilities: ModelCapabilities, capability?: ModelCapability,
): string[] {
  if (!capability || !capabilities) return models;
  return models.filter((name) => {
    const caps = capabilities[name];
    return !caps?.length || caps.includes(capability);
  });
}

/** 已填的模型名是否**明确**不具备该能力（能力未知不算冲突，不误报）。 */
export function modelCapabilityConflict(
  modelName: string, capabilities: ModelCapabilities, capability?: ModelCapability,
): boolean {
  if (!capability || !capabilities) return false;
  const caps = capabilities[modelName.trim()];
  return Boolean(caps?.length) && !caps.includes(capability);
}
