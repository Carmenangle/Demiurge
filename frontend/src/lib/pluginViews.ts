/**
 * 插件视图注入（M3）：把后端 `/api/plugins/views` 的声明式导航项注册进左侧主导航。
 *
 * 红线（与 v0.3 08 篇一致）：**外部插件前端零任意 JS**。插件交出来的是
 * `{ section, label, order, view_key }` 这种数据，**不是**组件或脚本；页面由核心渲染，
 * `entry` 只作标识、永不被 import/执行。
 *
 * 时机：**启动时一次性**（`bootstrapPluginViews()`，在 App 首次渲染前 await）。
 * 不做热更新——插件是代码级注册，v0.3 的既有惯例是「注册后提示重启」，导航跟着一起变
 * 会让用户在点击中途被改掉栏目位置。
 *
 * 失败一律降级：后端没起来 / 没有插件 / 声明非法 ⇒ 导航保持内置基线，
 * **绝不因为插件让应用起不来**（与后端「单插件失败不阻断核心」同一条不变量）。
 */
import { registerPluginNavSection, resetPluginNavSections } from "./viewRouting";
import { listPluginViews, pluginApi } from "../api/plugins";
import { MOBILE_PROFILE } from "./mobileProfile";
import type { PluginView } from "../types";

/** 注册结果，供启动日志/测试观察（不面向用户）。 */
export type PluginViewRegistration = {
  added: string[];
  updated: string[];
  rejected: string[];
};

const EMPTY: PluginViewRegistration = { added: [], updated: [], rejected: [] };
let pluginViewSync = 0;

async function visibleViews(): Promise<PluginView[]> {
  if (!MOBILE_PROFILE) return listPluginViews();
  const [pc, local] = await Promise.allSettled([
    listPluginViews(5000), pluginApi("local").listPluginViews(5000),
  ]);
  const views = pc.status === "fulfilled" ? pc.value : [];
  const localPool = local.status === "fulfilled" ? local.value.filter((view) => view.section === "freepool") : [];
  return [...views.filter((view) => view.section !== "freepool" || !localPool.length), ...localPool];
}

/**
 * 把一组视图声明注册进导航。纯函数式（不联网），便于直接单测。
 *
 * 只有带 `section` 的声明才占导航位；同一插件多个视图进同一 section 时，子项累计。
 */
export function registerPluginViews(views: PluginView[]): PluginViewRegistration {
  const result: PluginViewRegistration = { added: [], updated: [], rejected: [] };
  const grouped = new Map<string, { label: string; items: { id: string; label: string }[] }>();
  for (const view of views) {
    const section = (view.section || "").trim();
    if (!section) {
      // 没声明 nav：视图存在但不上导航（插件只想要页面入口时不占位）。
      continue;
    }
    const entry = grouped.get(section) ?? { label: (view.label || section).trim(), items: [] };
    if ((view.label || "").trim()) entry.label = view.label.trim();
    // 子项 id 用视图标识的尾段：`xdpool.panel` → `panel`，保持短且稳定。
    const subId = (view.view_key || "").split(".").pop() || "main";
    if (!entry.items.some((item) => item.id === subId)) {
      entry.items.push({ id: subId, label: (view.label || view.view_key || subId).trim() });
    }
    grouped.set(section, entry);
  }
  for (const [section, entry] of grouped) {
    const outcome = registerPluginNavSection({ section, label: entry.label, items: entry.items });
    if (outcome === "added") result.added.push(section);
    else if (outcome === "updated") result.updated.push(section);
    else result.rejected.push(section);
  }
  return result;
}


/**
 * **按后端当前声明整体同步导航**（v0.9）。
 *
 * 与 `bootstrapPluginViews` 的区别：那个只"往上加"，所以**插件被禁用后导航不会消失**
 * ——后端 `/views` 已经返回空数组，前端却还留着上次注册的那一格
 * （2026-12-01 用户在设置里禁用了插件，侧栏仍挂着「账号池」）。
 *
 * 请求完成后同步替换注册表。等待期间保留已挂载的栏目，避免桌面账号池
 * 误判成「正在载入」占位页并卸载当前界面。
 */
export async function syncPluginViews(): Promise<PluginViewRegistration> {
  const version = ++pluginViewSync;
  const views = await visibleViews().catch(() => []);
  if (version !== pluginViewSync) return EMPTY;
  resetPluginNavSections();
  try {
    return registerPluginViews(views);
  } catch {
    return EMPTY;
  }
}

/**
 * 启动时拉一次并注册。**永不抛错**：网络/解析失败都返回空结果，导航留在内置基线。
 */
export async function bootstrapPluginViews(): Promise<PluginViewRegistration> {
  try {
    const views = await visibleViews();
    return registerPluginViews(views);
  } catch {
    return EMPTY;
  }
}
