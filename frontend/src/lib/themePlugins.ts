/**
 * 主题的可用性由插件决定（2026-12-01 用户定案）。
 *
 * ## 用户原话
 *
 * > 就是原本设置主题只有五个，没有深空液态玻璃，也没有拉绳小挂件，
 * > 打开了插件才能看到深空液态玻璃的主题选项和对应的拉绳，还有其绑定的壁纸功能
 *
 * ## 这意味着什么
 *
 * 「深空液态玻璃」不是一个普通主题，而是一个**插件功能**：
 *
 * | 开关状态 | 主题列表 | 拉绳挂件 | 壁纸库 |
 * |---|---|---|---|
 * | 插件启用 | 6 个（含深空液态玻璃） | 显示 | 可用 |
 * | 插件禁用 | 5 个 | 不渲染 | 入口不出现 |
 *
 * ## 🔴 为什么不能只过滤主题列表
 *
 * 只藏选项不够。如果用户上次选中了 `liquid-glass` 然后又禁用插件，
 * 主题值仍是 `liquid-glass` —— 界面会停在"没有主题"的空白状态。
 * 所以**禁用时必须回退到原生主题**（见 `resolveTheme`）。
 *
 * 同理，禁用插件后 `App.tsx` 里那个拉绳挂件也必须不再渲染，
 * 否则插件删了挂件还在，用户会以为没生效。
 */

/** 提供「深空液态玻璃」主题的插件 id。 */
export const LIQUID_GLASS_PLUGIN_ID = "liquid-glass";

/** 原生主题：与插件无关，永远可选。 */
export const CORE_THEMES = [
  "bright",
  "night",
  "eye-care",
  "green",
  "gray",
] as const;

/** 插件提供的主题。 */
export const PLUGIN_THEMES = ["liquid-glass"] as const;

/**
 * 当前可见的主题列表。
 *
 * `pluginEnabled` 为 false 时不包含插件主题 —— 用户要求
 * 「原本设置主题只有五个」。
 */
export function availableThemes(pluginEnabled: boolean): readonly string[] {
  return pluginEnabled ? [...CORE_THEMES, ...PLUGIN_THEMES] : [...CORE_THEMES];
}

/** 这个主题是不是插件提供的。 */
export function isPluginTheme(theme: string): boolean {
  return (PLUGIN_THEMES as readonly string[]).includes(theme);
}

/**
 * 主题是否真的能用。
 *
 * 插件主题需要插件启用；原生主题总是可用。
 * `system` 也总是可用（它不是具体主题）。
 */
export function themeAllowed(theme: string, pluginEnabled: boolean): boolean {
  if (!isPluginTheme(theme)) return true;
  return pluginEnabled;
}

/**
 * 把"当前选中的主题"收敛到可用集合里。
 *
 * 🔴 这是关键的一步：只过滤选项列表而不收敛选中的值，
 * 用户会停在「主题已选中但样式不存在」的空白界面。
 *
 * 回退顺序：插件主题不可用 → 优先沿用**上次的原生主题**（如果有），
 * 否则用 `fallback`（默认 night）。
 */
export function resolveTheme(
  current: string,
  pluginEnabled: boolean,
  fallback = "night",
  lastCoreTheme?: string,
): string {
  if (themeAllowed(current, pluginEnabled)) return current;
  // 用户上次用的原生主题还记得就用它 —— 比硬跳 fallback 更少"跳变感"。
  if (lastCoreTheme && !isPluginTheme(lastCoreTheme)) return lastCoreTheme;
  return fallback;
}
