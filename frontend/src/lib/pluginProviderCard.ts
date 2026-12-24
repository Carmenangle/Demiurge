/**
 * 把插件声明的外部网关（`provider_endpoint`）转成一张**标准对话模型卡**。
 *
 * 为什么不新增一种 `ChatModelSource`：模型卡的三分来源（api / ollama / local）贯穿迁移、
 * 手机同步白名单、ModelsPanel 的来源切换 UI。为"插件网关"再加一类，等于把这一整片都改一遍，
 * 而收益只是卡片上多个标签。所以这里把插件网关**降级成一张普通 api 卡**——对话链、代理判定、
 * 模型列表全都零改动。
 *
 * 三条写死的取值及其理由：
 * - `providerProfile: "openai_compatible"` —— relay 只转发 `/v1/chat/completions`；
 *   设成 claude_compatible 会让 `llm._inject_prompt_cache` 往请求里挂 Anthropic 的
 *   `cache_control` 块，relay 原样透传 ⇒ 上游 400。
 * - `proxyMode: "off"` —— 网关是回环地址（127.0.0.1），系统代理接管只会把它送到 Clash。
 * - `apiKey: ""` —— **插件拿不到密钥**（`auth:"user_state"` 的语义是核心代取）。
 *   卡上留空并提示用户自己填，绝不替用户生成或搬运 key。
 */
import type { PluginProvider } from "../types";
import type { ChatModel } from "../stores/settings";
import { useEffect, useMemo, useState } from "react";
import { listPluginProviders, probePluginProviderChannels } from "../api/plugins";

export type ProviderCardInput = Pick<
  PluginProvider,
  "id" | "base_url" | "default_model" | "plugin_label"
>;

/** 生成一张可直接放进 `settings.chatModels` 的卡。`newId` 由调用方给（crypto.randomUUID）。 */
export function pluginProviderToChatModel(provider: ProviderCardInput, newId: string): ChatModel {
  const defaultModel = (provider.default_model || "").trim();
  return {
    id: newId,
    source: "api",
    baseUrl: (provider.base_url || "").trim(),
    apiKey: "",
    modelName: defaultModel,
    // 声明了默认模型就先收成单项目录，后续「探测模型」把整张列表灌进来。
    models: defaultModel ? [{ id: defaultModel }] : [],
    proxyMode: "off",
    providerProfile: "openai_compatible",
    displayName: provider.plugin_label ? `${provider.plugin_label}` : undefined,
  };
}

/**
 * 把探测到的模型列表灌进这张卡的**目录**（幂等合并，不动当前选中）。
 *
 * 为什么不动 `modelName`：用户可能正在用某个模型，拉一次列表就把他切走是意外行为。
 * 当前模型若不在新列表里，`normalizeChatModelCatalog` 会把它补回来（见 settings）。
 *
 * `channels` 可选（M3 第二段）：传了就顺带写上渠道归属，前端可按渠道分组显示。
 * 同 id 的模型在多个渠道下出现时**保留先到的渠道**——上游只认模型名，
 * 渠道只用于展示，不参与请求。
 */
export function mergeProviderModels(
  card: ChatModel,
  probeModels: string[],
  channels?: { name: string; models: string[] }[],
): ChatModel {
  const merged = new Map<string, { id: string; label?: string; channel?: string }>();
  for (const entry of card.models || []) {
    if (entry.id) merged.set(entry.id, { ...entry });
  }
  const channelOf = new Map<string, string>();
  for (const channel of channels || []) {
    for (const modelId of channel.models || []) {
      if (!channelOf.has(modelId)) channelOf.set(modelId, channel.name);
    }
  }
  for (const raw of probeModels) {
    const id = (raw || "").trim();
    if (!id) continue;
    const existing = merged.get(id);
    const channel = channelOf.get(id);
    if (existing) {
      if (channel && !existing.channel) existing.channel = channel;
      continue;
    }
    merged.set(id, channel ? { id, channel } : { id });
  }
  // 目录里已有、但这次才有渠道归属的条目也补上（早先探测过、后来才拿到渠道表）。
  for (const entry of merged.values()) {
    if (!entry.channel) {
      const channel = channelOf.get(entry.id);
      if (channel) entry.channel = channel;
    }
  }
  return { ...card, models: [...merged.values()] };
}

/** 同一网关是否已在对话模型里（按 baseUrl 判；换 key/换模型名不算重复）。 */
export function isProviderAlreadyAdded(existing: { baseUrl?: string }[], baseUrl: string): boolean {
  const wanted = (baseUrl || "").trim().replace(/\/+$/, "").toLowerCase();
  if (!wanted) return false;
  return existing.some((card) => (card.baseUrl || "").trim().replace(/\/+$/, "").toLowerCase() === wanted);
}

type ChannelLabels = { name: string; models: string[]; model_labels?: string[] };
const endpoint = (url: string) => url.trim().replace(/\/+$/, "").toLowerCase();

/** Labels are presentation only; never store them into the request model or override a custom label. */
export function fillPluginModelLabels(card: ChatModel, channels: ChannelLabels[]): ChatModel {
  const directory = new Map<string, { label?: string; channel: string }>();
  for (const group of channels) {
    group.models.forEach((id, index) => {
      const label = group.model_labels?.[index]?.trim();
      const previous = directory.get(id);
      if (!previous || (!previous.label && label && label !== id)) {
        directory.set(id, { label: label && label !== id ? label : undefined, channel: group.name });
      }
    });
  }
  const entries = card.models?.length ? card.models : card.modelName ? [{ id: card.modelName }] : [];
  if (!entries.some(({ id }) => directory.has(id))) return card;
  return { ...card, models: entries.map((entry) => {
    const match = directory.get(entry.id);
    if (!match) return entry;
    return { ...entry, label: entry.label?.trim() && entry.label !== entry.id ? entry.label : match.label ?? entry.label,
      channel: entry.channel || match.channel };
  }) };
}

/** The settings discovery button is optional; the chat picker reads registered gateway metadata itself. */
export function usePluginModelLabels(cards: ChatModel[]): ChatModel[] {
  const endpointKey = Array.from(new Set(cards.filter((card) => card.baseUrl
    && (card.models?.length ? card.models.some((entry) => !entry.label?.trim() || entry.label === entry.id) : card.modelName))
    .map((card) => endpoint(card.baseUrl)))).sort().join("\n");
  const [byEndpoint, setByEndpoint] = useState<Record<string, ChannelLabels[]>>({});
  useEffect(() => {
    let alive = true;
    if (!endpointKey) return;
    const requested = new Set(endpointKey.split("\n"));
    void listPluginProviders().then(async (providers) => {
      const rows = await Promise.all(providers.filter((provider) => provider.channels_url
        && requested.has(endpoint(provider.base_url))).map(async (provider) => {
        const result = await probePluginProviderChannels(provider.id).catch(() => null);
        return [endpoint(provider.base_url), result?.ok ? result.channels : []] as const;
      }));
      if (alive) setByEndpoint(Object.fromEntries(rows));
    }).catch(() => {});
    return () => { alive = false; };
  }, [endpointKey]);
  return useMemo(() => cards.map((card) => {
    const channels = byEndpoint[endpoint(card.baseUrl || "")];
    return channels?.length ? fillPluginModelLabels(card, channels) : card;
  }), [cards, byEndpoint]);
}
