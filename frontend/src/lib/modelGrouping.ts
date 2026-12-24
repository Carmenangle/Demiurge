/**
 * 对话模型按渠道分组（2026-12-01 用户要求）。
 *
 * ## 用户原话
 *
 * > 在对话框选项的模型处没有号池启用的模型也没有用对应渠道去分组，
 * > 我之前有交代过，模型分组参考图四的结构，显示渠道名、
 * > 对应模型名称与显示名称那样，
 * > 所以说当前项目如果有地址一致但是模型名不一致的帮忙放在一起
 *
 * ## 分组规则（按优先级）
 *
 * 1. **有 `channel` 就用它**（号池来源的模型带渠道 id）；
 * 2. 否则**按 baseUrl 归组** —— 这是用户明确要求的
 *    「地址一致但是模型名不一致的帮忙放在一起」：
 *    同一个端点下挂多个模型（XD Pool 这类池子常见），
 *    不归组会变成一长串看不出区别的条目；
 * 3. 都没有（本地/Ollama）用来源类型兜底。
 *
 * ## 为什么单独成文件
 *
 * 分组是**纯函数**，不该埋在组件里。埋在 JSX 里就没法为
 * 「同地址不同模型名要合并」这条写测试 —— 而这正是用户点名的需求。
 */

/** 分组所需的最小字段集（只依赖这几个，便于测试）。 */
export type GroupableModel = {
  id?: string;
  modelName: string;
  displayName?: string;
  baseUrl?: string;
  source?: string;
  channel?: string;
  /** 号池渠道的显示名（插件下发）。有就用它当分组标题。 */
  channelLabel?: string;
};

export type ModelGroup<T extends GroupableModel> = {
  /** 分组键（渠道 id 或归一化后的 baseUrl）。 */
  key: string;
  /** 分组标题：渠道显示名，取不到就退回地址/来源名。 */
  title: string;
  /** 副标题：地址，让用户确认是哪个端点。 */
  subtitle: string;
  items: T[];
};

/** 归一化地址：去掉末尾斜杠、统一小写主机名，避免同一个端点分成两组。 */
export function normalizeBaseUrl(raw: string | undefined): string {
  const value = (raw || "").trim();
  if (!value) return "";
  try {
    const url = new URL(value);
    // 只把协议+主机+路径当作身份；查询串与 hash 不参与（它们不影响端点身份）。
    const path = url.pathname.replace(/\/+$/, "");
    return `${url.protocol}//${url.hostname.toLowerCase()}${url.port ? `:${url.port}` : ""}${path}`;
  } catch {
    // 不是合法 URL（如 "ollama"、"local"）就原样返回，交给来源兜底。
    return value.replace(/\/+$/, "").toLowerCase();
  }
}

/**
 * 把模型列表按渠道/地址分组。
 *
 * 🔴 **顺序稳定**：分组按首次出现的顺序，组内保持原顺序。
 * 用 `Map` 而不是对象，因为对象会把数字样式的键重排 ——
 * 模型 id 确实可能是纯数字（如 `"4"`），那会让顺序莫名变化。
 */
export function groupChatModels<T extends GroupableModel>(
  models: T[],
): ModelGroup<T>[] {
  const groups = new Map<string, ModelGroup<T>>();

  for (const model of models) {
    // 1) 渠道优先
    const channel = (model.channel || "").trim();
    // 2) 否则按地址；3) 再否则按来源
    const address = normalizeBaseUrl(model.baseUrl);
    const key = channel
      ? `channel:${channel}`
      : address
        ? `url:${address}`
        : `source:${(model.source || "unknown").trim() || "unknown"}`;

    let group = groups.get(key);
    if (!group) {
      let title: string;
      let subtitle: string;
      if (channel) {
        title = (model.channelLabel || channel).trim() || channel;
        subtitle = address || "";
      } else if (address) {
        // 没有渠道信息时用主机名当标题：比一整串 URL 好认。
        title = hostnameOf(model.baseUrl) || address;
        subtitle = address;
      } else {
        title = sourceLabel(model.source);
        subtitle = "";
      }
      group = { key, title, subtitle, items: [] };
      groups.set(key, group);
    }
    group.items.push(model);
  }

  return Array.from(groups.values());
}

/** 取主机名用于标题（失败返回空串）。 */
function hostnameOf(raw: string | undefined): string {
  const value = (raw || "").trim();
  if (!value) return "";
  try {
    return new URL(value).hostname;
  } catch {
    return "";
  }
}

/** 来源的显示名。 */
function sourceLabel(source: string | undefined): string {
  const value = (source || "").trim();
  if (value === "ollama") return "Ollama（本地）";
  if (value === "local") return "本地模型";
  if (value === "plugin") return "号池";
  if (!value) return "未分类";
  return value;
}

/**
 * 渠道卡 → 可选的模型条目（2026-12-01 用户要求）。
 *
 * ## 用户报障
 *
 * > 你这只有一个 freepool 的账号池也不告诉我有哪些模型
 *
 * ## 为什么需要这一步
 *
 * 一张渠道卡（`ChatModel`）可以挂多个模型（`models` 目录）。
 * 但对话框的选择器是"一条卡 = 一个选项"，于是号池那种
 * 一卡挂 5~116 个模型的，在选择器里就只显示一个卡名 ——
 * 用户根本选不到里面的具体模型。
 *
 * 这里把卡**摊开**：卡内每个模型各成一个可选项，
 * 显示名用「卡名 · 模型名」，这样既知道是哪家、也知道是哪个模型。
 *
 * 🔴 卡内没有目录（`models` 为空或只有一项且等于 `modelName`）时
 * 原样返回那张卡 —— 普通单模型卡不该被拆出多余的前缀。
 */
export function expandChatModelCards<T extends GroupableModel & {
  models?: { id: string; label?: string; channel?: string }[];
}>(cards: T[]): (T & { name: string })[] {
  const out: (T & { name: string })[] = [];
  for (const card of cards) {
    const catalog = (card.models || []).filter((one) => one.id);
    // 单模型卡：不需要摊开，也不加前缀（前缀对用户是噪声）。
    //
    // 🔴 但**名字仍要取条目的显示名**（2026-12-04 用户第三次报障）。
    // 早先这里是 `name: card.modelName` —— 而 `modelName` 是**调用键**（`dfmodel`），
    // 于是"只勾选了一个模型"的卡（最常见的情况！）永远显示内部代号，
    // 哪怕 `models[0].label` 里明明存着 `DeepSeek-Flash`。
    //
    // 分支一旦走这里就绕过了下面的 `entry.label || entry.id`，
    // 所以用户看到的 `dfmodel` 和前面所有修复都不冲突 —— 它压根没走到那段代码。
    if (catalog.length <= 1) {
      const only = catalog[0];
      if (!only && !card.modelName) continue;
      const display = (only?.label || "").trim();
      out.push({
        ...card,
        modelName: card.modelName,
        channel: only?.channel || card.channel,
        name: display || card.modelName,
      });
      continue;
    }
    const prefix = (card.displayName || "").trim();
    for (const entry of catalog) {
      out.push({
        ...card,
        // 每一项都指向同一个 baseUrl/key，但用不同的 modelName。
        modelName: entry.id,
        // 🔴 把渠道带上：`groupChatModels` 优先按 `channel` 分组，
        // 这样标题是「TRAE / WorkBuddy 国际版」而不是地址 `127.0.0.1`
        // （2026-12-01 用户明确要求）。
        channel: entry.channel || card.channel,
        // 有渠道时不再加卡名前缀：分组标题已经说明是哪家，
        // 每条再重复一遍"FreePool 账号池 · "是噪声。
        name: entry.channel
          ? (entry.label || entry.id)
          : (prefix ? `${prefix} · ${entry.label || entry.id}` : (entry.label || entry.id)),
      });
    }
  }
  return out;
}
/**
 * 把分组压回一维列表（`ModelSwitcher` 只认一维）。
 *
 * 分组标题用「分隔行」表示：`kind: "label"`。
 * 这样不用改 `ModelSwitcher` 的签名就能分组显示。
 */
export type FlatModelEntry<T> =
  | { kind: "label"; text: string; sub?: string }
  | { kind: "item"; model: T };

/** 摊开后每条取值的分隔符。用 `::` 是因为模型名里几乎不会有它。 */
const ENTRY_SEP = "::";

/**
 * 摊开后每个条目的取值 id：`卡片id::模型名`。
 *
 * 为什么不能直接用模型名当取值：两张卡可能提供同名模型
 * （号池和某家直连都有 `deepseek-v4.1-flash`），用模型名会撞。
 */
export function entryValue(cardId: string, modelName: string): string {
  return `${cardId}${ENTRY_SEP}${modelName}`;
}

/** 把 `onPick` 收到的值还原成 `{cardId, modelName}`。 */
export function parseEntryValue(value: string): { cardId: string; modelName: string } {
  const index = value.indexOf(ENTRY_SEP);
  if (index < 0) {
    // 单模型卡直接传卡 id —— 没有模型名可拆。
    return { cardId: value, modelName: "" };
  }
  return {
    cardId: value.slice(0, index),
    modelName: value.slice(index + ENTRY_SEP.length),
  };
}

export function flattenGroups<T extends GroupableModel>(
  groups: ModelGroup<T>[],
): FlatModelEntry<T>[] {
  // 只有一个分组时不插标题：单组还加个"XX 渠道"是纯噪声。
  if (groups.length <= 1) {
    return groups.flatMap((group) =>
      group.items.map((model) => ({ kind: "item" as const, model })));
  }
  return groups.flatMap((group) => [
    { kind: "label" as const, text: group.title, sub: group.subtitle },
    ...group.items.map((model) => ({ kind: "item" as const, model })),
  ]);
}
