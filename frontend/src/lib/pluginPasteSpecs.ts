import type { PluginPanels } from "../types";

/**
 * 粘贴渠道规格（P0-3）：从插件面板数据源里取出"哪个渠道要粘什么"。
 *
 * ## 为什么要有这个模块
 *
 * 交接实测到的缺陷：`channel.paste` 的行按钮渲染出来了、点了却什么都不发生。
 * 三个断点里最隐蔽的一个是——`PasteCredentialDialog` 需要的 `kind / hint / loginPage`
 * 从来没有进过前端：
 *
 * - 插件侧 `paste.channel_specs()` 早就实现了这份清单；
 * - 但 `panel_data()` 没有把它下发（已补）；
 * - 就算下发了，它也不是任何一个控件能绑定的东西（"点按钮时才知道要显示哪条"），
 *   所以只能在面板数据源的**原始返回值**里取。
 *
 * ## 为什么放在 lib 而不是组件里
 *
 * 这是纯取值逻辑（吃一个 JSON、吐一张表），没有任何 React 依赖——按架构合同
 * "状态、编排和纯逻辑放进 lib"，它能被直接单测，不需要渲染组件。
 *
 * 🔴 这份数据是"插件声明、核心代取"的只读 JSON，**不含凭据**：只有展示用的
 * label / kind / hint / login_page。凭据永远只在用户的粘贴框与服务端之间流动。
 */

/** 一条粘贴渠道规格。字段名跟插件侧 `paste.channel_specs()` 保持一致。 */
export type PasteChannelSpec = {
  id: string;
  label: string;
  /** `cookie` / `apikey`：决定弹窗让用户粘什么。 */
  kind: string;
  /** 渠道登录页（弹窗里给"去这里登录"的按钮）。 */
  login_page: string;
  /** 具体到"打开哪个页面、复制哪一段"的指引。 */
  hint: string;
};

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/**
 * 把面板数据源里的 `paste_channels` 收成 `{渠道id: 规格}`。
 *
 * 容错口径（**坏数据降级，绝不抛**）：
 * - 没有 `data`、没有 `pool`、`paste_channels` 不是数组 ⇒ 返回空表；
 * - 单条缺 `id` ⇒ 跳过该条（没有 id 就没法把按钮与规格对上）；
 * - 其它字段缺就是空串（`openPaste` 会据此给出"指引缺失"的提示）。
 *
 * 为什么不校验得更严格：插件版本与界面可能不同步，宁可让用户看到
 * "这条渠道没有指引"（可行动），也不要因为一条脏数据让整个页面白屏。
 */
export function collectPasteSpecs(entry?: PluginPanels): Record<string, PasteChannelSpec> {
  const specs: Record<string, PasteChannelSpec> = {};
  if (!entry?.data) return specs;
  const pool = entry.data.pool;
  if (!pool || typeof pool !== "object") return specs;
  const rows = (pool as { paste_channels?: unknown }).paste_channels;
  if (!Array.isArray(rows)) return specs;
  for (const row of rows) {
    if (!row || typeof row !== "object") continue;
    const record = row as Record<string, unknown>;
    const id = str(record.id);
    if (!id) continue;
    specs[id] = {
      id,
      label: str(record.label) || id,
      kind: str(record.kind) || "cookie",
      login_page: str(record.login_page),
      hint: str(record.hint),
    };
  }
  return specs;
}
