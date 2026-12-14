import { useEffect, useState } from "react";
import { Package, Plus, RefreshCw } from "lucide-react";
import {
  listPluginAgentRoutes, listPluginProviders, listPluginRenderers, listPluginRequirements,
  listPlugins, listPluginTurnStages, probePluginProviderHealth, probePluginProviderModels,
  reloadPlugins, setPluginEnabled,
} from "../../api/plugins";
import { isProviderAlreadyAdded } from "../../lib/pluginProviderCard";
import type {
  PluginAgentRoute, PluginProvider, PluginRenderer, PluginRequirementEntry, PluginSummary,
  PluginTurnStage,
} from "../../types";
import { syncPluginViews } from "../../lib/pluginViews";

/** 四态文案（词法真源：`backend/app/plugin_runtime.py`；state 值本身是接口合同）。 */
const STATE_TEXT: Record<string, string> = {
  enabled: "已启用",
  disabled: "已禁用",
  failed: "加载失败",
  incompatible: "版本不兼容",
};

const SOURCE_TEXT: Record<string, string> = {
  builtin: "内置",
  user: "用户",
  external: "外部",
};

/** 单个网关的探测状态：模型列表 / 健康 / 是否进行中。 */
type ProbeState = {
  busy?: boolean;
  health?: { ok: boolean; reason: string; latency_ms?: number };
  models?: { ok: boolean; reason: string; models: string[] };
};

type Props = {  /** 当前已配置的模型档位（由设置推导，见 `lib/pluginTiers.ts`）。 */
  configuredModels?: string[];
  /** 已有对话模型卡（判"这个网关加过没有"，探测模型时也从这里取用户填的 key）。 */
  existingChatModels?: { baseUrl?: string; apiKey?: string }[];
  /** 把一个插件网关加进对话模型。由 SettingsView 落到 `draft.chatModels`。 */
  onAddProvider?: (provider: PluginProvider) => void;
  /** 把探测到的模型列表灌进该网关那张卡的目录（渠道卡）。 */
  onAdoptProviderModels?: (provider: PluginProvider, models: string[]) => void;
};

/**
 * v0.3 插件管理（M0 四态 + M2 模型档位缺口）。
 *
 * 刻意不做的事：不给插件开任何配置表单（贡献点的配置在 M2+ 各自的面板里）、不执行
 * 插件代码（外部插件的入口根本不加载）。这里能做的只有启停、重扫、看缺口。
 *
 * M2 的可见面：插件声明 `needs_model:chat` 而当前没配对话模型时，卡片直接标出缺口
 * ——否则用户只会觉得"装了没用"。判据在后端 `plugin_requirements`（与能力可用性同源）。
 */
export function PluginsPanel({
  configuredModels = [],
  existingChatModels = [],
  onAddProvider,
  onAdoptProviderModels,
}: Props) {
  const [plugins, setPlugins] = useState<PluginSummary[]>([]);
  // 内置示例插件默认收起（2026-12-01）：它不是产品功能，只是装载链路自检桩。
  const [showBuiltinDemo, setShowBuiltinDemo] = useState(false);
  const [requirements, setRequirements] = useState<Record<string, PluginRequirementEntry>>({});
  const [providers, setProviders] = useState<PluginProvider[]>([]);
  /** M4：三类「想插一手」的声明（按插件分组显示，关键看 executable）。 */
  const [declarations, setDeclarations] = useState<{
    renderers: PluginRenderer[];
    stages: PluginTurnStage[];
    routes: PluginAgentRoute[];
  }>({ renderers: [], stages: [], routes: [] });
  const [missing, setMissing] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  /** 档位集合的内容指纹：设置里真改了模型配置才需要重算缺口。 */
  const tierKey = configuredModels.join(",");
  /** 已加过的网关地址（判重复用）。 */
  const existingUrlKey = (existingChatModels || []).map((card) => card.baseUrl || "").join("|");
  /** 每个网关的探测结果（按 provider id）：模型列表 / 健康 / 进行中。 */
  const [probes, setProbes] = useState<Record<string, ProbeState>>({});

  /** 找到用户为这个网关填的那张卡（取它的 key）。**插件永远拿不到密钥**，key 只来自用户。 */
  function apiKeyFor(baseUrl: string): string {
    const wanted = (baseUrl || "").trim().replace(/\/+$/, "").toLowerCase();
    const card = (existingChatModels || []).find(
      (item) => (item.baseUrl || "").trim().replace(/\/+$/, "").toLowerCase() === wanted,
    );
    return card?.apiKey || "";
  }

  const patchProbe = (providerId: string, patch: Partial<ProbeState>) =>
    setProbes((current) => ({ ...current, [providerId]: { ...current[providerId], ...patch } }));

  const probeHealth = async (providerId: string) => {
    patchProbe(providerId, { busy: true });
    try {
      const result = await probePluginProviderHealth(providerId);
      patchProbe(providerId, { health: { ok: result.ok, reason: result.reason, latency_ms: result.latency_ms } });
    } catch (e) {
      patchProbe(providerId, { health: { ok: false, reason: (e as Error).message } });
    } finally {
      patchProbe(providerId, { busy: false });
    }
  };

  const probeModels = async (providerId: string, baseUrl: string) => {
    patchProbe(providerId, { busy: true });
    try {
      const result = await probePluginProviderModels(providerId, apiKeyFor(baseUrl));
      patchProbe(providerId, { models: { ok: result.ok, reason: result.reason, models: result.models } });
    } catch (e) {
      patchProbe(providerId, { models: { ok: false, reason: (e as Error).message, models: [] } });
    } finally {
      patchProbe(providerId, { busy: false });
    }
  };

  async function applyRows(rows: PluginSummary[], tiers: string[]) {
    const [gaps, gateways, renderers, stages, routes] = await Promise.all([
      listPluginRequirements(tiers),
      listPluginProviders(),
      listPluginRenderers(),
      listPluginTurnStages(),
      listPluginAgentRoutes(),
    ]);
    setPlugins(rows);
    setRequirements(Object.fromEntries(gaps.plugins.map((item) => [item.id, item])));
    setMissing(gaps.missing);
    setProviders(gateways);
    setDeclarations({ renderers, stages, routes });
  }

  useEffect(() => {
    listPlugins()
      .then((rows) => applyRows(rows, configuredModels))
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
    // tierKey 是 configuredModels 的内容指纹；直接依赖数组会每次渲染都重跑。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tierKey, existingUrlKey]);

  const toggle = async (plugin: PluginSummary) => {
    const next = plugin.state !== "enabled";
    setBusy(plugin.id);
    setError("");
    try {
      const updated = await setPluginEnabled(plugin.id, next);
      const rows = plugins.map((row) => (row.id === plugin.id ? updated : row));
      // 启停会改变缺口（禁用摘贡献点后不再产生需求），所以重算而不是照抄旧值。
      await applyRows(rows, configuredModels);
      // 🔴 启停会增删「导航入口」这类贡献点，侧栏必须跟着变；
      // 早先只在启动时注入一次，禁用后入口仍挂着（2026-12-01 用户实锤）。
      void syncPluginViews();
      setNotice(next ? `已启用 ${updated.label}` : `已禁用 ${updated.label}（贡献点已摘除，文件未删）`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const reload = async () => {
    setBusy("__reload__");
    setError("");
    try {
      const report = await reloadPlugins();
      await applyRows(report.plugins, configuredModels);
      void syncPluginViews();
      const counts = report.counts || {};
      setNotice(`重扫完成：启用 ${counts.enabled ?? 0} / 禁用 ${counts.disabled ?? 0} / `
        + `失败 ${counts.failed ?? 0} / 不兼容 ${counts.incompatible ?? 0}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  if (loading) return <div className="settings-section"><p className="field-hint">加载中…</p></div>;

  return (
    <div className="settings-section">
      <div className="settings-actions-head" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h4 style={{ margin: 0 }}>插件</h4>
        <button className="btn" onClick={reload} disabled={busy === "__reload__"}>
          <RefreshCw size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />
          {busy === "__reload__" ? "重扫中…" : "重扫插件目录"}
        </button>
      </div>
      <p className="field-hint" style={{ marginTop: 8 }}>
        插件按 manifest 声明贡献点；核心只装载与校验，不执行插件代码。内置插件随源码发布，
        外部插件放 <code>data/plugins/&lt;id&gt;/plugin.json</code>。禁用只摘除贡献点，不删文件。
        {notice && <span className="settings-saved" style={{ marginLeft: 8 }}>{notice}</span>}
      </p>
      {missing.length > 0 && (
        <p className="field-hint">
          有插件需要的模型档位还没配：{missing.join("、")}
          （去「模型」页配好；未配置时该插件依赖模型的能力会显示为缺口）
        </p>
      )}
      {error && <p className="field-hint" style={{ color: "var(--danger, #c33)" }}>操作失败：{error}</p>}

      {plugins.length === 0 && <p className="field-hint">还没有插件。</p>}
      {/* 内置示例插件的开关（2026-12-01）：它默认收起，需要排障时再展开。 */}
      {plugins.some((one) => one.source === "builtin" && one.id === "demo-provider") && (
        <label style={{
          display: "flex", alignItems: "center", gap: 6,
          fontSize: 12, color: "var(--text-muted)", margin: "0 0 8px",
        }}>
          <input
            type="checkbox"
            checked={showBuiltinDemo}
            onChange={(event) => setShowBuiltinDemo(event.target.checked)}
          />
          显示内置示例插件（用于验证插件装载链路，非产品功能）
        </label>
      )}
      {plugins.map((plugin) => {
        // 🔴 内置示例插件默认收起。
        //
        // 不删它：它是插件链路的**自检桩**（manifest 解析 → 贡献点登记 →
        // 权限交叉校验），`test_plugin_runtime.py` 有十几处引用。
        // 但它不是产品功能，占一整块版面没意义。
        const isDemo = plugin.source === "builtin" && plugin.id === "demo-provider";
        if (isDemo && !showBuiltinDemo) return null;
        const failed = plugin.state === "failed" || plugin.state === "incompatible";
        const gap = requirements[plugin.id];
        return (
          <div className="image-model-card" key={plugin.id}>
            <div className="row-head">
              <label style={{ display: "flex", alignItems: "center", gap: 6, flex: 1, minWidth: 0 }}>
                <Package size={15} />
                <span style={{ fontWeight: 600 }}>{plugin.label}</span>
                <span className="field-hint" style={{ marginLeft: 4 }}>{plugin.id}</span>
                <span className="field-hint">v{plugin.version || "?"} · api {plugin.api_version}</span>
              </label>
              <span className={`field-hint`} style={{ marginRight: 8 }}>{STATE_TEXT[plugin.state] ?? plugin.state}</span>
              <button
                className="btn"
                disabled={failed || busy === plugin.id}
                onClick={() => toggle(plugin)}
                title={failed ? "加载失败/版本不兼容的插件不可启停" : ""}
              >
                {plugin.state === "enabled" ? "禁用" : "启用"}
              </button>
            </div>
            <p className="field-hint" style={{ marginTop: 4 }}>
              {SOURCE_TEXT[plugin.source] ?? plugin.source}插件 · {plugin.description || "无描述"}
            </p>
            {failed && plugin.reason && (
              <p className="field-hint" style={{ color: "var(--danger, #c33)" }}>原因：{plugin.reason}</p>
            )}
            {gap && gap.missing_model.length > 0 && (
              <p className="field-hint" style={{ color: "var(--danger, #c33)" }}>
                需要但尚未配置的模型档位：{gap.missing_model.join("、")}
              </p>
            )}
            {gap && gap.satisfied && gap.needs_model.length > 0 && (
              <p className="field-hint">所需模型档位已就绪：{gap.needs_model.join("、")}</p>
            )}
            <p className="field-hint" style={{ marginTop: 4 }}>
              贡献点：
              {plugin.contributions.length === 0 ? "无" : plugin.contributions
                .map((c) => c.kind)
                .join("、")}
            </p>
            <p className="field-hint">
              权限：{plugin.permissions.length === 0 ? "无（外部插件默认空权限）" : plugin.permissions.join("、")}
            </p>
            {(() => {
              // M4：三类「想插一手」的声明。**executable=false 必须显式标出来**——
              // 否则用户会以为外部插件声明了渲染器/阶段就真的生效了。
              const mine = {
                renderers: declarations.renderers.filter((r) => r.plugin_id === plugin.id),
                stages: declarations.stages.filter((s) => s.plugin_id === plugin.id),
                routes: declarations.routes.filter((r) => r.plugin_id === plugin.id),
              };
              const rows: { key: string; text: string; live: boolean }[] = [
                ...mine.renderers.map((r) => ({
                  key: `r-${r.format}`,
                  text: `渲染格式 ${r.format}（${r.media}）`,
                  live: r.executable,
                })),
                ...mine.stages.map((s) => ({
                  key: `s-${s.phase}`,
                  text: `回合阶段 ${s.phase}`,
                  live: s.executable,
                })),
                ...mine.routes.map((r) => ({
                  key: `a-${r.route}`,
                  text: `Agent 路由 ${r.route}`,
                  live: r.executable,
                })),
              ];
              if (rows.length === 0) return null;
              return (
                <p className="field-hint" style={{ marginTop: 2 }}>
                  {rows.map((row) => (
                    <span key={row.key} style={{ marginRight: 10 }}>
                      {row.text}
                      {row.live ? "（已生效）" : "（仅声明，不执行）"}
                    </span>
                  ))}
                </p>
              );
            })()}
            {providers.filter((item) => item.plugin_id === plugin.id).map((provider) => {
              const added = isProviderAlreadyAdded(existingChatModels || [], provider.base_url);
              const probe = probes[provider.id];
              return (
                <div key={provider.id} style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 4 }}>
                  <span className="field-hint">
                    外部网关：<code>{provider.base_url}</code>
                    {provider.default_model ? ` · ${provider.default_model}` : " · 需自行填模型名"}
                  </span>
                  <button
                    className="btn"
                    disabled={added || !onAddProvider || plugin.state !== "enabled"}
                    onClick={() => onAddProvider?.(provider)}
                    title={added ? "该网关已在对话模型里" : "加一张对话模型卡（key 需自己填）"}
                  >
                    <Plus size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                    {added ? "已添加" : "添加到对话模型"}
                  </button>
                  <button
                    className="btn"
                    disabled={probe?.busy || plugin.state !== "enabled"}
                    onClick={() => probeHealth(provider.id)}
                    title="由核心代探（插件代码不执行）"
                  >
                    检测连接
                  </button>
                  <button
                    className="btn"
                    disabled={probe?.busy || plugin.state !== "enabled"}
                    onClick={() => probeModels(provider.id, provider.base_url)}
                    title="用你在这张卡上填的 key 拉模型列表；没填 key 也能试（部分网关不校验）"
                  >
                    探测模型
                  </button>
                </div>
              );
            })}
            {providers.filter((item) => item.plugin_id === plugin.id).map((provider) => {
              const probe = probes[provider.id];
              if (!probe?.health && !probe?.models) return null;
              return (
                <div key={`probe-${provider.id}`} className="field-hint" style={{ marginTop: 2 }}>
                  {probe.health && (
                    <span style={{ marginRight: 12, color: probe.health.ok ? undefined : "var(--danger, #c33)" }}>
                      连接：{probe.health.ok ? "正常" : `失败（${probe.health.reason}）`}
                      {probe.health.latency_ms != null ? ` · ${probe.health.latency_ms}ms` : ""}
                    </span>
                  )}
                  {probe.models && (
                    <span style={{ color: probe.models.ok ? undefined : "var(--danger, #c33)" }}>
                      模型：
                      {probe.models.ok
                        ? (probe.models.models.length > 0
                          ? `${probe.models.models.length} 个 · ${probe.models.models.slice(0, 4).join("、")}`
                          : "网关没返回任何模型")
                        : `失败（${probe.models.reason}）`}
                    </span>
                  )}
                  {probe.models?.ok && probe.models.models.length > 0 && (
                    <button
                      className="btn"
                      style={{ marginLeft: 8 }}
                      disabled={!onAdoptProviderModels || !isProviderAlreadyAdded(existingChatModels || [], provider.base_url)}
                      title={isProviderAlreadyAdded(existingChatModels || [], provider.base_url)
                        ? "把这些模型一次灌进该网关那张卡的目录"
                        : "先「添加到对话模型」，再把模型列表灌进那张卡"}
                      onClick={() => onAdoptProviderModels?.(provider, probe.models!.models)}
                    >
                      全部加入目录
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        );
      })}
    </div>
  );
}