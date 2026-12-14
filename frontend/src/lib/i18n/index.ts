// 界面语言层（2026-11-29 用户定案）：gettext 式「中文原文即键」——zh 直出键本身，
// en/ja/ko 查字典，缺失条目自动回退中文原文（渐进迁移不破坏界面）。
// 语言真源在 stores/settings.ts 的 uiLang（唯一用户入口 = 设置→通用→语言）；
// 这里只持有「当前生效语言」的运行时镜像，App.tsx 用 setUiLang(settings.uiLang) 同步。
// 纯逻辑进 lib（架构合同：组件只管渲染）；不引第三方 i18n 库。
import { useSyncExternalStore } from "react";
import { UI_LANGS, type UiLang } from "../../stores/settings";
import { en } from "./dictionaries/en";
import { ja } from "./dictionaries/ja";
import { ko } from "./dictionaries/ko";

// 字典键 = 中文原文（与包裹点逐字一致，含标点）。en/ja/ko 键集可以不一致（缺失回退）。
// ⚠ 加载合同：字典仍小可静态导入；等体量明显增大（数百键以上）须改动态 import + 缓存，
//   不得让根入口膨胀（tech-manual F/11 红线）。
const DICTIONARIES: Record<Exclude<UiLang, "zh">, Record<string, string>> = { en, ja, ko };

let currentLang: UiLang = "zh";
const listeners = new Set<() => void>();

export function getUiLang(): UiLang {
  return currentLang;
}

export function subscribeUiLang(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function htmlLangOf(lang: UiLang): string {
  // htmlLang 归属 UI_LANGS 单一清单（settings.ts），这里只按值查
  return UI_LANGS.find((l) => l.value === lang)?.htmlLang ?? "zh-CN";
}

/** 切换生效语言：通知订阅者重渲染，并同步 <html lang>（无障碍/字体回退读它）。 */
export function setUiLang(lang: UiLang): void {
  if (lang === currentLang) return;
  currentLang = lang;
  if (typeof document !== "undefined") {
    document.documentElement.lang = htmlLangOf(lang);
  }
  for (const listener of listeners) listener();
}

/** 插值：{name} 占位符。未传 params 时原样返回（键里的 {{user}} 宏等字面量不受影响）。 */
function interpolate(template: string, params?: Record<string, string | number>): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (whole, name: string) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : whole);
}

/** 取当前语言的文案：zh 直出键；en/ja/ko 查字典，未命中回退键（中文原文）。 */
export function t(key: string, params?: Record<string, string | number>): string {
  const translated = currentLang === "zh" ? key : DICTIONARIES[currentLang][key] ?? key;
  return interpolate(translated, params);
}

/** 当前语言对应的 BCP47 locale（Intl/日期格式化用）：zh→zh-CN、en→en、ja→ja、ko→ko。 */
export function uiLocale(): string {
  return htmlLangOf(currentLang);
}

/** React 组件入口：订阅语言变化，返回 { t }。语言切换时组件自动重渲染。 */
export function useT(): { t: typeof t } {
  useSyncExternalStore(subscribeUiLang, getUiLang);
  return { t };
}
