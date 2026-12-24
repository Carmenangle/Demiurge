/**
 * 插件网关 → 对话模型的自动同步（2026-12-01 用户要求）。
 *
 * ## 用户原话
 *
 * > 改成号池自动出现在对话模型里
 *
 * ## 为什么做成 hook 而不是在某个页面里写一段
 *
 * 同步要满足三个条件才会发生：
 *
 * 1. **插件已启用**（`listPluginProviders` 有它）；
 * 2. **网关在线**（`ready_url` 能通）—— 离线时探测必然失败，
 *    这时不该反复重试，更不该把已有模型清空；
 * 3. **拿到了模型清单**。
 *
 * 这套编排如果散在 SettingsView 里，那么"用户不开设置页就不同步"
 * —— 而用户要的恰恰是**打开应用就能在对话框里看到号池**。
 * 所以放在应用级（App），启动时跑一次，之后在插件页回来时复查。
 *
 * ## 失败策略
 *
 * 🔴 **一律静默失败，不弹错**。自动同步是"锦上添花"：
 * 网关没起来、插件被禁用、探测超时都很正常。为这些弹提示会制造噪声。
 * 真正的错误由用户手动点「探测模型」时才显示。
 */

import { useEffect, useRef } from "react";

import {
  getPluginGatewayKey, listPluginProviders, probePluginProviderChannels, probePluginProviderModels,
} from "../api/plugins";
import { syncPluginGateways, type PluginGateway } from "./pluginGatewaySync";
import type { ChatModel } from "../stores/settings";
import { MOBILE_PROFILE, remoteActiveOnce } from "./mobileProfile";

/** 探测单个网关的模型；失败返回 null（表示"别动这张卡"）。 */
async function probeGatewayModels(gateway: PluginGateway): Promise<string[] | null> {
  try {
    const result = await probePluginProviderModels(gateway.id, "");
    return result.ok && Array.isArray(result.models) ? result.models : null;
  } catch {
    // 网关离线 / 超时 / 插件没实现 —— 都按"这次拿不到"处理。
    return null;
  }
}

/**
 * 读单个网关的**渠道清单**（2026-12-01）。
 *
 * 用户要求对话模型按渠道分组（「不是 127.0.0.1，而是 trae…再是
 * workbuddy 国际版」）。这份清单给出"哪个模型属于哪个渠道"。
 *
 * 拿不到就返回 `null` —— 上层退回按地址分组，不影响模型可用性。
 */
async function probeGatewayChannels(
  gateway: PluginGateway,
): Promise<{ id: string; name: string; models: string[] }[] | null> {
  try {
    const result = await probePluginProviderChannels(gateway.id);
    if (!result.ok || !result.channels?.length) return null;
    return result.channels.map((one) => ({
      id: String(one.id ?? ""),
      name: String(one.name ?? one.id ?? ""),
      models: (one.models || []).map(String),
    }));
  } catch {
    return null;
  }
}

/**
 * 拉一次全部网关的模型并算出同步结果。
 *
 * 🔴 **只算不写**：`useSettings` 是 React state（没有模块级读取），
 * 所以写回必须由组件用它的 `update` 完成。这样 hook 保持纯粹、
 * 也能被单独测试（见 `pluginGatewaySync.test.ts`）。
 */
export async function computeSync(chatModels: ChatModel[]): Promise<{
  chatModels: ChatModel[];
  created: number;
  updated: number;
}> {
  let gateways: PluginGateway[] = [];
  try {
    gateways = (await listPluginProviders()) as PluginGateway[];
  } catch {
    return { chatModels, created: 0, updated: 0 };
  }
  if (!gateways.length) return { chatModels, created: 0, updated: 0 };

  // 并发探测：网关数量通常是个位数，不必串行等。
  const entries = await Promise.all(
    gateways.map(async (gateway) => {
      const [models, channels] = await Promise.all([
        probeGatewayModels(gateway),
        probeGatewayChannels(gateway),
      ]);
      return [gateway.id, models, channels] as const;
    }),
  );
  const modelsByGateway: Record<string, string[]> = {};
  const channelsByGateway: Record<string, { id: string; name: string; models: string[] }[]> = {};
  for (const [id, models, channels] of entries) {
    if (models) modelsByGateway[id] = models;
    // 渠道清单只用于**展示分组**，拿不到就退回按地址分组，不影响可用性。
    if (channels?.length) channelsByGateway[id] = channels;
  }

  const result = syncPluginGateways({ chatModels, gateways, modelsByGateway, channelsByGateway });
  if (MOBILE_PROFILE && !(await remoteActiveOnce())) {
    // Only autofill the handset gateway's own key, never copy the PC key while linked.
    for (const gateway of gateways) {
      if (gateway.id !== "freepool" || !modelsByGateway[gateway.id]) continue;
      const card = result.chatModels.find((candidate) => candidate.baseUrl === gateway.base_url);
      if (!card) continue;
      const response = await getPluginGatewayKey(card.baseUrl).catch(() => null);
      if (response?.key && card.apiKey !== response.key) {
        card.apiKey = response.key;
        result.updated += 1;
      }
    }
  }
  return result;
}

/**
 * 应用级挂载：启动同步一次 + 窗口聚焦时复查（2026-12-01）。
 *
 * 为什么聚焦时也要查：用户在插件页禁用了号池、或者刚登录完账号，
 * 切回主界面时应该立刻反映，而不是等他重启应用。
 *
 * 🔴 **一律静默失败**。网关没起来、插件被禁用、探测超时都很正常，
 * 为这些弹提示会制造噪声。真正的错误由用户手动点「探测模型」时才显示。
 */
export function usePluginGatewaySync(
  chatModels: ChatModel[],
  update: (patch: { chatModels: ChatModel[] }) => void,
): void {
  // 用 ref 存最新值，避免把它放进依赖导致 effect 反复重建。
  const latestModels = useRef(chatModels);
  latestModels.current = chatModels;
  const latestUpdate = useRef(update);
  latestUpdate.current = update;

  useEffect(() => {
    let alive = true;
    let running = false;
    let revision = 0;

    const run = () => {
      if (running || !alive) return;
      running = true;
      const started = revision;
      const models = latestModels.current;
      void computeSync(models)
        .then((result) => {
          if (!alive || started !== revision) return;
          if (models !== latestModels.current) {
            revision++;
            return;
          }
          if (result.created || result.updated) {
            latestUpdate.current({ chatModels: result.chatModels });
          }
        })
        .catch(() => { /* 自动同步一律静默失败 */ })
        .finally(() => {
          running = false;
          if (started !== revision) run();
        });
    };

    run();
    const onFocus = () => { revision++; run(); };
    const poll = window.setInterval(() => {
      if (document.visibilityState === "visible") run();
    }, 60_000);
    window.addEventListener("focus", onFocus);
    window.addEventListener("demiurge:plugin-models-changed", onFocus);
    return () => {
      alive = false;
      window.clearInterval(poll);
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("demiurge:plugin-models-changed", onFocus);
    };
  }, []);
}
