/**
 * 插件网关 → 对话模型卡的自动同步（2026-12-01 用户要求）。
 *
 * ## 用户原话
 *
 * > 改成号池自动出现在对话模型里
 *
 * ## 手动路径有多绕（这是要解决的东西）
 *
 * 设置 → 插件 → 找到 FreePool 卡 → 点「添加到对话模型」→
 * 再点「探测模型」→ 再点保存。六步，而且中间任何一步失败
 * （网关没启动、key 不对）用户都看不出来。
 *
 * ## 自动同步的口径
 *
 * 每次拿到"当前可用的插件网关 + 它们的模型清单"时：
 *
 * 1. **没同步过** → 建一张卡（`source: "api"`，`baseUrl` = 网关地址）；
 * 2. **卡已存在但模型清单变了** → 更新它的 `models` 目录（不换选中）；
 * 3. **网关不在了**（插件禁用/卸载）→ **不删卡**。
 *
 * 🔴 第 3 点很重要：卡里可能存着用户的 key、也可能正被某个会话引用。
 * 自动删除是破坏性行为。禁用一个插件不该顺手删掉用户的模型配置 ——
 * 卡还在，只是上层会因为它连不上而报错，用户可以自己决定删不删。
 *
 * 🔴 也不动 `modelName`（当前选中的那个）：用户可能正在用某个模型，
 * 自动同步把他切走是意外行为。新卡才会设初值。
 */

import type { ChatModel } from "../stores/settings";

/** 核心下发的插件网关声明（`/api/plugins/providers`）。 */
export type PluginGateway = {
  id: string;
  plugin_label?: string;
  base_url: string;
  default_model?: string;
};

/** 一次同步所需的输入。 */
export type SyncInput = {
  /** 当前所有对话模型卡。 */
  chatModels: ChatModel[];
  /** 已启用插件的网关声明。 */
  gateways: PluginGateway[];
  /**
   * 网关 id → 它当前提供的模型名列表。
   * 缺这个 key 表示"没探测到"（网关离线/失败）—— 此时**不动**该卡，
   * 免得因为一次网络失败就把用户已有的模型清单清空。
   */
  modelsByGateway: Record<string, string[]>;
  /**
   * 网关 id → 渠道清单（2026-12-01 用户要求）。
   *
   * 用户原话：「不是 127.0.0.1,而是 trae 然后下方是 trae 的勾选模型,
   * 再是 workbuddy 国际版…」
   *
   * 没有它，`groupChatModels` 只能按**地址**分组（因为一张卡一个 baseUrl），
   * 于是号池那一整坨模型全挂在 `127.0.0.1` 下面 —— 正是用户不想要的。
   * 有了它，每个模型条目带上渠道名，分组就变成「TRAE / WorkBuddy 国际版」。
   */
  channelsByGateway?: Record<string, { id: string; name: string; models: string[] }[]>;
};

/** 同步结果。 */
export type SyncResult = {
  chatModels: ChatModel[];
  /** 新建了几张卡。 */
  created: number;
  /** 更新了几张卡的模型目录。 */
  updated: number;
};

/** 判断某张卡是否对应这个网关（按 baseUrl 归一比较）。 */
export function cardMatchesGateway(card: ChatModel, gateway: PluginGateway): boolean {
  return normalizeUrl(card.baseUrl) === normalizeUrl(gateway.base_url);
}

/** 归一化 URL：去尾斜杠、小写，用于"是不是同一张卡"的判断。 */
export function normalizeUrl(raw: string | undefined): string {
  return (raw || "").trim().replace(/\/+$/, "").toLowerCase();
}

/**
 * 建一个「模型名 → 渠道名」查询函数。
 *
 * 🔴 同一个模型可能在多个渠道下都有（号池里 TRAE 和 WorkBuddy 都有
 * `deepseek-v4.1-flash`）。这里**保留先到的渠道** —— 与后端
 * `provider_channels` 的口径一致；上游只认模型名，渠道只用于展示。
 */
export function channelLookup(
  channels: { id: string; name: string; models: string[] }[] | undefined,
): (modelId: string) => string {
  const map = new Map<string, string>();
  for (const channel of channels || []) {
    for (const modelId of channel.models || []) {
      if (!map.has(modelId)) map.set(modelId, channel.name || channel.id);
    }
  }
  return (modelId: string) => map.get(modelId) || "";
}

/**
 * 执行一次同步。**纯函数**：不改入参，返回新数组。
 */
export function syncPluginGateways(input: SyncInput): SyncResult {
  const next = input.chatModels.map((card) => ({ ...card }));
  let created = 0;
  let updated = 0;

  for (const gateway of input.gateways) {
    if (!normalizeUrl(gateway.base_url)) continue;
    // 没有模型清单就跳过：宁可不同步，也不要把已有清单清空。
    const models = input.modelsByGateway[gateway.id];
    if (!models || models.length === 0) continue;

    const existing = next.find((card) => cardMatchesGateway(card, gateway));
    const channelOf = channelLookup(input.channelsByGateway?.[gateway.id]);
    const buildCatalog = () => models.map((id) => {
      // 每条带上渠道名：`groupChatModels` 据此分成「TRAE / WorkBuddy 国际版」。
      const channel = channelOf(id);
      return channel ? { id, channel } : { id };
    });
    if (existing) {
      // 🔴 变更检测要比**完整目录**（id + 渠道），不能只比 id 列表。
      //
      // 2026-12-01 踩到：渠道信息首次到位时模型 id 完全没变，
      // 早先的判据（只比 id）认为"没变化"→ 不重写 →
      // `channel` 永远写不进已有卡，用户看到的是「并未看到变化」。
      //
      // 用 JSON 比较而不是比数组引用：上游返回的顺序可能变，
      // 但只要 id+渠道的组合一致就不该触发重写（否则每次启动都会改设置）。
      const before = (existing.models || [])
        .map((one) => `${one.id}\u0001${(one as { channel?: string }).channel || ""}`)
        .join("\u0000");
      const built = buildCatalog();
      const after = built
        .map((one) => `${one.id}\u0001${one.channel || ""}`)
        .join("\u0000");
      if (before !== after) {
        existing.models = built;
        updated += 1;
      }
      continue;
    }

    // 新建：`modelName` 取第一个模型（否则卡是空的名，对话发不出去）。
    const first = models[0];
    next.push({
      id: crypto.randomUUID(),
      source: "api",
      baseUrl: gateway.base_url.trim(),
      // key 由核心在探测/调用时代取（本地回环网关），这里留空。
      apiKey: "",
      modelName: gateway.default_model?.trim() || first,
      models: buildCatalog(),
      proxyMode: "off",
      providerProfile: "openai_compatible",
      displayName: gateway.plugin_label || undefined,
    });
    created += 1;
  }

  return { chatModels: next, created, updated };
}
