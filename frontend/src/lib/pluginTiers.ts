/**
 * 从设置推导「已配置的模型档位」——插件 `needs_model` 判缺口的输入。
 *
 * 档位词法真源是后端 `plugin_runtime.NEEDS_MODEL_TIERS`（chat/image/video/audio/embed），
 * 与 `capability_registry.NEEDS_MODELS` 同一套（后端侧有跨模块一致性锁）。
 *
 * 判据与 `HomeLauncher` 的首跑门禁、`ModelsPanel` 的「已配置」提示同源：
 * **列表里有同一张卡且 modelName 非空**才算配上——只填了地址没填模型名不算。
 * 这里刻意不做任何"猜默认值"：缺就是缺，面板会把缺口显示出来。
 */

type ModelCard = { modelName?: string };

export type TierSource = {
  chatModels?: ModelCard[];
  imageModels?: ModelCard[];
  videoModels?: ModelCard[];
  embedModel?: ModelCard;
};

/** 一张卡算不算「配好了」。 */
function usable(card: ModelCard | undefined): boolean {
  return Boolean((card?.modelName || "").trim());
}

/** 返回已配置的档位（按固定顺序，便于测试与展示稳定）。 */
export function configuredModelTiers(settings: TierSource): string[] {
  const tiers: string[] = [];
  if ((settings.chatModels || []).some(usable)) tiers.push("chat");
  if ((settings.imageModels || []).some(usable)) tiers.push("image");
  if ((settings.videoModels || []).some(usable)) tiers.push("video");
  // 音频暂无独立的模型配置面（TTS 走 ComfyUI 槽位），如实不报。
  if (usable(settings.embedModel)) tiers.push("embed");
  return tiers;
}
