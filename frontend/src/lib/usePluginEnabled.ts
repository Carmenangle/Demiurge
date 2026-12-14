/**
 * 读「插件是否启用」的共用 hook（2026-12-01）。
 *
 * ## 为什么要有它
 *
 * 「深空液态玻璃」由插件提供后，**三处**需要知道插件开没开：
 * 设置里的主题列表、`App.tsx` 的拉绳挂件、壁纸层。
 * 每处各写一遍 `listPlugins()` 会：三份请求、三份状态、三份错误处理，
 * 而且它们的刷新时机必然不一致（用户禁用插件后一处变了另两处没变）。
 *
 * 所以收成一个 hook，并由它自己负责"窗口重新获得焦点时复查"
 * （用户可能在插件页禁用后切回来，那时要立刻生效）。
 */
import { useEffect, useState } from "react";

import { listPlugins } from "../api/plugins";

/** 这个插件是否处于「已启用」状态。 */
export async function isPluginEnabled(pluginId: string): Promise<boolean> {
  try {
    const plugins = await listPlugins();
    const target = plugins.find((one) => one.id === pluginId);
    // 只有 state === "enabled" 才算；failed / incompatible / disabled 都不算。
    return Boolean(target && target.state === "enabled");
  } catch {
    // 读不到就按未启用处理：宁可少显示一个插件主题，
    // 也不要因为一次网络失败就凭空点亮一个功能。
    return false;
  }
}

export function usePluginEnabled(pluginId: string): boolean {
  const [enabled, setEnabled] = useState(false);

  useEffect(() => {
    let alive = true;
    const probe = () => {
      void isPluginEnabled(pluginId).then((value) => {
        if (alive) setEnabled(value);
      });
    };
    probe();
    // 用户可能在插件页禁用它后切回主界面 —— 那时要立刻反映。
    const onFocus = () => probe();
    window.addEventListener("focus", onFocus);
    return () => {
      alive = false;
      window.removeEventListener("focus", onFocus);
    };
  }, [pluginId]);

  return enabled;
}
