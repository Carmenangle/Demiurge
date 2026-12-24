/**
 * 把散落的模型配置按「provider（一家）」重新分组（2026-12-01 用户要求）。
 *
 * ## 用户原话
 *
 * > 设置的模型的整体框架要去整改，是像图三这样一家一家的格式去处理，
 * > 然后从每一家的 url 和配置的 key 获取选择模型
 * > （用户自己输入配置更新名称都可以），
 * > 然后还有能识别模型的类别是用来对话的还是生图的，还是生成视频的
 *
 * ## 现有结构的问题
 *
 * 设置里的模型存成**三套平行数组**：`chatModels` / `imageModels` /
 * `videoModels`（这次又加了 `audioModels`）。同一个服务商配了对话+生图，
 * 用户要在三个区里各填一遍 URL 和 Key —— 改地址得改三处，漏一处就半残。
 *
 * 图三那种做法是「一家一张卡，卡内多个模型」，也就是**渠道复用凭据**。
 *
 * ## 为什么是"派生视图"而不是改存储
 *
 * 直接把存储改成 `providers[]` 会破坏所有读 `chatModels` 的地方
 * （ChatView 的三件套、群聊、智能体…），迁移风险远大于收益。
 *
 * 这里做的是**派生视图**：按 `(baseUrl, apiKey)` 把四类模型聚成一家，
 * 每家的 URL/Key 只显示一次，改一处就同步回它名下所有模型。
 * 存储结构不变，读取方零改动。
 *
 * 🔴 **一个模型只属于一家**：`(baseUrl, apiKey)` 相同才算同一家。
 * 只按 baseUrl 分会把"同一个地址不同 key"（多账号）错误合并，
 * 那样改 key 会一次改掉所有账号。
 */

import type { ModelKind } from "./modelKind";
import type { ChatModel } from "../stores/settings";
import { detectModelKind, KIND_ALIASES, KIND_LABELS } from "./modelKind";

/** 任意一类模型配置的公共字段。 */
export type ProviderModelRef = {
  /** 该条配置在它原数组里的 id（回写时用）。 */
  id: string;
  /** 属于哪一类（chat/image/video/audio）。 */
  slot: "chat" | "image" | "video" | "audio";
  modelName: string;
  displayName?: string;
  baseUrl: string;
  apiKey: string;
  models?: ChatModel["models"];
  providerProfile?: ChatModel["providerProfile"];
  /** 用户在设置里显式指定的类别（有则优先）。 */
  kind?: string;
  source?: string;
  /** 对话渠道卡的原始目录。展开视图时保留它，回写仍更新原卡。 */
  models?: { id: string; label?: string; channel?: string; kind?: string }[];
};

/** 一家 provider 及其名下的模型。 */
export type ProviderGroup = {
  /** 稳定的分组键：`baseUrl|apiKey` 的哈希式拼接。 */
  key: string;
  /** 显示名：用户起的名字 > 网址主机名 > "未命名服务商"。 */
  name: string;
  /** 自定义显示名（用户改过就用它，回写时同步到名下所有模型）。 */
  customName?: string;
  baseUrl: string;
  apiKey: string;
  models: ProviderGroupModel[];
};

export type ProviderGroupModel = ProviderModelRef & {
  /** 展开目录项所属的原始模型卡 id。 */
  sourceId?: string;
  /** 展开目录项的真实模型 id。 */
  catalogId?: string;
  /** 推断出的类别（用户显式指定优先）。 */
  kind: ModelKind;
  /** 是否用到了用户显式指定的类别（界面上可以标"自定义"）。 */
  kindExplicit: boolean;
  /**
   * 生图模型是否支持自定义宽高（2026-12-01）。
   *
   * 这个开关原来只在「生图」能力区里能改；那三个区删掉后，
   * 必须在服务商卡里就地能改，否则就是功能丢失。
   */
  supportsCustomSize?: boolean;
};

/** 分组键。用 `\u0000` 分隔，避免 baseUrl/key 里出现普通分隔符导致串键。 */
export function providerKey(baseUrl: string, apiKey: string): string {
  return `${(baseUrl || "").trim()}\u0000${(apiKey || "").trim()}`;
}

/** 从 URL 取主机名当默认显示名；取不到就退回整串，再取不到"未命名服务商"。 */
export function providerDisplayName(baseUrl: string, customName?: string): string {
  const custom = (customName || "").trim();
  if (custom) return custom;
  const value = (baseUrl || "").trim();
  if (!value) return "未命名服务商";
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase();
    // 子路径能区分同一主机的不同网关（`x.com/v1` 与 `x.com/anthropic`）。
    const path = url.pathname.replace(/\/+$/, "");
    return path && path !== "/v1" ? `${host}${path}` : host;
  } catch {
    return value.replace(/\/+$/, "");
  }
}

/**
 * 把四类模型配置聚成 provider 分组。
 *
 * 🔴 顺序稳定：分组按**首次出现**的顺序（先对话、再生图…），
 * 组内保持原顺序。用 `Map` 而不是对象——对象会把数字样式的键重排。
 */
export function groupByProvider(input: {
  chatModels?: ProviderModelRef[];
  imageModels?: ProviderModelRef[];
  videoModels?: ProviderModelRef[];
  audioModels?: ProviderModelRef[];
  /** 用户给某一家起过的名字，键是 `providerKey`。 */
  providerNames?: Record<string, string>;
}): ProviderGroup[] {
  const groups = new Map<string, ProviderGroup>();
  // 🔴 **每套数组必须带上自己的 slot 名**（2026-12-01 踩过）：
  // 早先写成"四套数组直接放在一个列表里遍历"，`model.slot` 就一直是
  // `undefined` —— 于是 `providerPatch` 返回的 slot 分派全部落空，
  // 表现是**「API URL 无法编辑」**（改了不生效），
  // 以及每个模型旁边都显示兜底的「音频配置」。
  // 一个漏字段同时制造了两个看似无关的故障。
  const slots: { name: ProviderModelRef["slot"]; models: ProviderModelRef[] }[] = [
    { name: "chat", models: input.chatModels || [] },
    { name: "image", models: input.imageModels || [] },
    { name: "video", models: input.videoModels || [] },
    { name: "audio", models: input.audioModels || [] },
  ];
  const names = input.providerNames || {};

  for (const { name: slot, models } of slots) {
    for (const model of models) {
      const key = providerKey(model.baseUrl, model.apiKey);
      let group = groups.get(key);
      if (!group) {
        const custom = names[key];
        group = {
          key,
          name: providerDisplayName(model.baseUrl, custom),
          customName: custom,
          baseUrl: model.baseUrl || "",
          apiKey: model.apiKey || "",
          models: [],
        };
        groups.set(key, group);
      }
      const entries = slot === "chat" && model.models?.length
        ? model.models
        : [{ id: model.modelName, label: model.displayName, kind: model.kind }];
      for (const entry of entries) {
        const modelName = String(entry.id || model.modelName || "").trim();
        if (!modelName) continue;
        const hintedKind = entry.kind || model.kind;
        const inferred = detectModelKind(modelName, hintedKind);
        group.models.push({
          ...model,
          id: entries.length > 1 ? `${model.id}::${modelName}` : model.id,
          sourceId: entries.length > 1 ? model.id : undefined,
          catalogId: entries.length > 1 ? modelName : undefined,
          modelName,
          displayName: entry.label || (entries.length > 1 ? undefined : model.displayName),
          kind: inferred,
          slot,
          kindExplicit: isExplicit({ ...model, modelName, kind: hintedKind }),
        });
      }
    }
  }

  return Array.from(groups.values());
}

/**
 * 该条配置是否带显式类别信息。
 *
 * 判据只有一条：**给了合法的 `kind`，且它改变了推断结果**。
 * 给了但和推断一致，说明没提供新信息（用户只是把它固化下来），
 * 界面上不必标「自定义」——否则每条都会标上，标签就失去意义。
 */
function isExplicit(model: ProviderModelRef): boolean {
  if (!model.kind) return false;
  const withHint = detectModelKind(model.modelName, model.kind);
  const withoutHint = detectModelKind(model.modelName);
  return withHint !== withoutHint;
}

/** 按类别归类（界面上"这家有哪些类别的模型"）。 */
export function kindsOf(group: ProviderGroup): ModelKind[] {
  const seen = new Set<ModelKind>();
  const order: ModelKind[] = [];
  for (const model of group.models) {
    if (!seen.has(model.kind)) {
      seen.add(model.kind);
      order.push(model.kind);
    }
  }
  return order;
}

/** 类别标签，带英文别名（用户要求「conversations/drawing/music」这些也要标）。 */
export function kindTag(kind: ModelKind): { label: string; alias: string } {
  return { label: KIND_LABELS[kind], alias: KIND_ALIASES[kind] };
}

/**
 * 把「改一家」的回写拆成每条模型要更新的 patch。
 *
 * 用户改一家的 URL/Key/名字时，要**同步到它名下所有模型**。
 * 返回 `{slot, id, patch}` 列表，调用方按 slot 分派回各自的 setDraft。
 */
export function providerPatch(
  group: ProviderGroup,
  patch: { baseUrl?: string; apiKey?: string; customName?: string },
): { slot: ProviderModelRef["slot"]; id: string; patch: Record<string, unknown> }[] {
  const out: { slot: ProviderModelRef["slot"]; id: string; patch: Record<string, unknown> }[] = [];
  for (const model of group.models) {
    const fields: Record<string, unknown> = {};
    if (patch.baseUrl !== undefined) fields.baseUrl = patch.baseUrl;
    if (patch.apiKey !== undefined) fields.apiKey = patch.apiKey;
    // 显示名同步到每条模型（卡内标题用它），空串表示"跟随 URL"。
    if (patch.customName !== undefined) {
      fields.displayName = patch.customName || undefined;
    }
    if (Object.keys(fields).length) {
      out.push({ slot: model.slot, id: model.sourceId || model.id, patch: fields });
    }
  }
  return out;
}

export function applyProviderPatch<T extends {
  chatModels: { id?: string }[]; imageModels: { id?: string }[];
  videoModels?: { id?: string }[]; audioModels?: { id?: string }[];
}>(input: T, group: ProviderGroup, patch: Parameters<typeof providerPatch>[1]): T {
  const patches = new Map(providerPatch(group, patch).map(
    (item) => [`${item.slot}:${item.id}`, item.patch],
  ));
  const apply = <M extends { id?: string }>(slot: ProviderModelRef["slot"], models: M[]): M[] =>
    models.map((m) => {
      const next = patches.get(`${slot}:${m.id ?? ""}`);
      return next ? { ...m, ...next } : m;
    });
  return {
    ...input,
    chatModels: apply("chat", input.chatModels),
    imageModels: apply("image", input.imageModels),
    videoModels: input.videoModels && apply("video", input.videoModels),
    audioModels: input.audioModels && apply("audio", input.audioModels),
  };
}

// ══ 合并「同一家」的两个地址（2026-12-01 用户要求） ═══════════════════════
//
// 用户场景：`https://gateway.example.com/` 与 `https://gateway.example.com/v1` 其实是同一家，
// 把前者改名成后者时应该问「要不要把模型一并合并过去」。
//
// 🔴 **判定口径（用户定案）**：必须 Key 也相同。
// 用户原话：「key 不同不能判定为 1 家，因为有的 key 有限制无法调用部分模型」。
// 所以即使地址完全一样，Key 不同也绝不提合并 —— 那样会把两个额度池并掉。

/** 端点归一化：去尾斜杠、小写主机、把末尾的 `/v1` 视为可选。 */
export function normalizeEndpoint(raw: string): string {
  const value = (raw || "").trim();
  if (!value) return "";
  const text = value.replace(/\/+$/, "");
  try {
    const url = new URL(text);
    const host = url.hostname.toLowerCase();
    let path = url.pathname.replace(/\/+$/, "");
    // `x.com/v1` 与 `x.com` 视为同一端点（用户举的例子）。
    if (path === "/v1") path = "";
    return `${url.protocol}//${host}${url.port ? `:${url.port}` : ""}${path}`;
  } catch {
    // 不是合法 URL（`ollama` 之类）：去掉末尾 /v1 后小写比较。
    return text.replace(/\/v1$/, "").toLowerCase();
  }
}

/** 两个端点是否等价**且 Key 相同**。 */
export function sameEndpoint(
  a: { baseUrl: string; apiKey: string },
  b: { baseUrl: string; apiKey: string },
): boolean {
  if ((a.apiKey || "").trim() !== (b.apiKey || "").trim()) return false;
  return normalizeEndpoint(a.baseUrl) === normalizeEndpoint(b.baseUrl);
}

/** 可合并候选。 */
export type MergeCandidate = {
  /** 要被并入的那一家。 */
  source: ProviderGroup;
  /** 并到哪里（用户刚把地址改成目标值的那一家）。 */
  target: ProviderGroup;
};

/**
 * 找出「地址等价且 Key 相同」的其他分组 —— 也就是可以合并的那些。
 *
 * 调用时机：用户改完某家的 URL 之后。返回空表示不需要提示。
 */
export function findMergeCandidates(
  groups: ProviderGroup[],
  editedKey: string,
): MergeCandidate[] {
  const edited = groups.find((group) => group.key === editedKey);
  if (!edited) return [];
  const out: MergeCandidate[] = [];
  for (const group of groups) {
    if (group.key === editedKey) continue;
    // 🔴 Key 不同一律不算可合并（用户定案）。
    if ((group.apiKey || "").trim() !== (edited.apiKey || "").trim()) continue;
    if (normalizeEndpoint(group.baseUrl) !== normalizeEndpoint(edited.baseUrl)) continue;
    out.push({ source: group, target: edited });
  }
  return out;
}

/**
 * 合并：把 `source` 名下的模型并入 `target`，source 那条消失。
 *
 * 返回**新的四套数组**（不原地改），调用方直接写回 draft。
 *
 * 🔴 去重：同一 `slot + modelName` 已存在于 target 时跳过 ——
 * 否则合并两次会出现两个一模一样的条目。
 */
export function mergeProviders<
  T extends { id?: string; modelName?: string; baseUrl?: string; apiKey?: string },
>(
  input: {
    chatModels: T[]; imageModels: T[]; videoModels: T[]; audioModels: T[];
  },
  source: ProviderGroup,
  target: ProviderGroup,
): { chatModels: T[]; imageModels: T[]; videoModels: T[]; audioModels: T[] } {
  const sourceIds = new Set<string>();
  for (const model of source.models) sourceIds.add(`${model.slot}:${model.id}`);

  // target 已有的「slot:模型名」——用来判重。
  const existing = new Set<string>();
  for (const model of target.models) {
    if (model.modelName) existing.add(`${model.slot}:${model.modelName}`);
  }

  const apply = (slot: ProviderGroupModel["slot"], list: T[]): T[] => {
    const out: T[] = [];
    for (const item of list) {
      const id = `${slot}:${item.id ?? ""}`;
      if (!sourceIds.has(id)) {
        out.push(item);
        continue;
      }
      // 源条目：重复的丢掉，其余改地址后留下。
      const name = item.modelName || "";
      if (name && existing.has(`${slot}:${name}`)) continue;
      out.push({ ...item, baseUrl: target.baseUrl, apiKey: target.apiKey });
    }
    return out;
  };

  return {
    chatModels: apply("chat", input.chatModels),
    imageModels: apply("image", input.imageModels),
    videoModels: apply("video", input.videoModels),
    audioModels: apply("audio", input.audioModels),
  };
}
