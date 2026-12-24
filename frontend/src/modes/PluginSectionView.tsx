import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Activity, RefreshCw } from "lucide-react";
import { pluginApi, type PluginSource } from "../api/plugins";
import { MOBILE_PROFILE } from "../lib/mobileProfile";
import { poolActionReceipt } from "../lib/poolActionReceipt";
import type { PluginPanel, PluginProvider, PluginRequirementEntry, PluginSummary } from "../types";
import { PluginPanelsView } from "./PluginPanelView";
import { FreePoolRoutingSettings } from "./FreePoolRoutingSettings";
import { LoginPopup } from "./LoginPopup";
import { PasteCredentialDialog } from "./PasteCredentialDialog";
import { syncPluginViews } from "../lib/pluginViews";
import { collectPasteSpecs, type PasteChannelSpec } from "../lib/pluginPasteSpecs";

/**
 * 插件栏目的一级页面（M3）：插件在左侧导航点进来看到的东西。
 *
 * 只展示**核心已经掌握的事实**——插件四态、声明的外部网关、模型档位缺口、探测结果。
 * 插件自己一行代码都不在这里执行（红线：外部插件前端零任意 JS），页面是核心渲染的。
 *
 * 与「设置 → 扩展 → 插件」的分工：那边是**管理面**（装/卸/启停/重扫），这里是从插件
 * 入口进来的**使用面**（这个插件给了我哪些网关、通不通、有哪些模型）。
 */
type Props = { section: string; configuredModels?: string[] };

function notifyPluginModelsChanged() {
  window.dispatchEvent(new Event("demiurge:plugin-models-changed"));
}

export function PluginSectionView(props: Props) {
  const split = MOBILE_PROFILE && props.section === "freepool";
  const [source, setSource] = useState<PluginSource>("local");
  const [busy, setBusy] = useState(false);
  return <>
    {split && <div className="section-content" aria-label="账号池来源">
      <button className="btn" disabled={busy} aria-pressed={source === "local"} onClick={() => setSource("local")}>手机本机</button>
      {" "}
      <button className="btn" disabled={busy} aria-pressed={source === "pc"} onClick={() => setSource("pc")}>电脑</button>
      <p className="field-hint">{source === "local"
        ? "正在管理手机自己的账号，不会修改电脑账号池。联机同库不会切换对话的执行端；要使用手机本机号池对话，请先断开联机。"
        : "正在管理已连接电脑的账号，不会修改手机账号池。"}</p>
    </div>}
    <PoolSection key={split ? source : props.section} {...props} source={split ? source : undefined} onBusy={setBusy} />
  </>;
}

function PoolSection({ section, configuredModels = [], source, onBusy }: {
  section: string;
  /**
   * 用户**已配置的模型档位**（chat/image/video/embed）。
   *
   * 🔴 必须由调用方传真实值（`AppBody` 用 `configuredModelTiers(settings)` 算）。
   * 早先这里没这个 prop，`refresh()` 内部写死 `listPluginRequirements([])`，
   * 于是插件页**永远**认为用户一个档位都没配，顶部一直显示
   * 「还需要配置的模型档位：chat」——即使他已经配好了 chat 模型。
   * 而设置页里的插件面板传的是真实档位、显示正常，两处自相矛盾。
   */
  configuredModels?: string[];
  source?: PluginSource;
  onBusy: (busy: boolean) => void;
}) {
  const {
    bulkPluginModels, claimPluginAccount, claimPluginQuota, deletePluginAccount, importPluginCredentials,
    listPluginPanels, listPluginProviders, listPluginRequirements, listPlugins, listPluginViews,
    pasteChannelCredential, pluginGatewayStatus, probePluginProviderChannels, probePluginProviderHealth,
    pollChannelLogin, probePluginProviderModels, probePluginModels, refreshPluginCredential,
    refreshPluginProviderModels, refreshPluginQuota, setPluginAccountPriority, setPluginProxyMode,
    startChannelLogin, startPluginGateway, stopPluginGateway, submitChannelLoginStep, syncPluginXdpool,
    togglePluginModel,
    freePoolRoutingPolicy,
  } = pluginApi(source);
  const [pluginId, setPluginId] = useState("");
  const [plugins, setPlugins] = useState<PluginSummary[]>([]);
  const [providers, setProviders] = useState<PluginProvider[]>([]);
  const [gaps, setGaps] = useState<Record<string, PluginRequirementEntry>>({});
  const [probes, setProbes] = useState<Record<string, {
    busy?: boolean;
    health?: { ok: boolean; reason: string; latency_ms?: number };
    models?: { ok: boolean; reason: string; models: string[] };
    channels?: {
      ok: boolean; reason: string;
      items: {
        id: string; name: string; org: string;
        login_kind: string; owned_by_pool: boolean; models: string[]; model_count: number;
      }[];
      providers: { id: string; name: string; format: string; models: string[]; model_count: number }[];
      poolModels: string[];
      shimBaseUrl: string;
    };
    /** M5：网关进程状态 running/starting/stopped/failed。 */
    process?: { state: string; pid?: number; reason?: string };
  }>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  /** v0.4：插件声明的面板（有则渲染声明式面板，无则退回原来的内置视图）。 */
  const [panels, setPanels] = useState<PluginPanel[]>([]);
  /** 粘贴渠道规格（P0-3）：来自面板数据源的 `paste_channels`，弹窗靠它显示指引。 */
  const [pasteSpecs, setPasteSpecs] = useState<Record<string, PasteChannelSpec>>({});
  const [activePanel, setActivePanel] = useState("");
  const [busyAction, setBusyAction] = useState("");
  const [busyId, setBusyId] = useState("");
  const [routingSaving, setRoutingSaving] = useState(false);
  useEffect(() => { onBusy(Boolean(busyId || busyAction || routingSaving)); return () => onBusy(false); },
    [busyAction, busyId, routingSaving, onBusy]);
  /** 登录小窗（v0.8）：一次只处理一个渠道的登录。 */
  /** 粘贴凭据弹窗（v0.12）：9 个无 OAuth 的渠道走这条。 */
  const [paste, setPaste] = useState<{
    channel: string; label: string; kind: string; hint: string; loginPage: string;
    busy?: boolean; result?: { ok: boolean; message: string };
  } | null>(null);
  const [login, setLogin] = useState<{
    url: string;
    /** ⚠ 不再持有 window 句柄：桌面壳对所有新窗口 `Deny` 并交系统浏览器，
     *  页面永远拿不到可操作的句柄（`noopener` 下更是恒为 null）。留着它只会
     *  让调用方写出"赋值给 popup.location"这种静默失效的代码。 */
    session: string;
    /** `masked_phone` 只用于"验证码已发送至 …"的提示，不含号码本体。 */
    maskedPhone?: string;
    stepBusy?: boolean;
    state: "pending" | "need_phone" | "need_code" | "done" | "failed";
    message?: string;
  } | null>(null);
  /** 动作执行结果（面板按钮点了之后给一句人话，而不是静默）。 */
  const [notice, setNotice] = useState("");
  /**
   * 通知自动消失（2026-12-04）：浮层停留 6 秒。
   *
   * 6 秒而不是 3 秒：像「续期 2 · 跳过 0 · 失败 0」这种要看清数字的，
   * 3 秒往往刚看清字就没了。用户也可以手动点 × 提前关掉。
   */
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), 6000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  async function refresh() {
    // `configuredModels` 是 props（用户真实配置的档位），不能写死空数组。
    const [list, gateways, requirements, views, declared] = await Promise.all([
      listPlugins(),
      listPluginProviders(),
      listPluginRequirements(configuredModels),
      listPluginViews(),
      listPluginPanels().catch(() => []),
    ]);
    // section → plugin：由插件自己的视图声明反查（一个 section 可能挂多个插件视图，
    // 取第一个声明的那个——导航项也是按它渲染的）。
    const owner = views.find((view) => view.section === section)?.plugin_id || "";
    // 导航跟着后端声明走：插件被禁用后这里会返回空，导航项随即消失（v0.9）。
    // 早先只在启动时注入一次，禁用后侧栏仍挂着入口（2026-12-01 用户实锤）。
    if (!source) void syncPluginViews();
    setPluginId(owner);
    setPlugins(list);
    setProviders(gateways.filter((item) => item.plugin_id === owner));
    setGaps(Object.fromEntries(requirements.plugins.map((item) => [item.id, item])));
    // 面板取该插件声明的那一组；没有就走内置视图（老插件不受影响）。
    const mine = declared.find((item) => item.plugin_id === owner)?.panels ?? [];
    setPanels(mine);
    // 粘贴规格从面板数据源的原始返回值里取。取不到就是空表——`openPaste` 会据此
    // 如实报"没拿到指引"，而不是弹一个空输入框让用户瞎猜（P0-3）。
    setPasteSpecs(collectPasteSpecs(declared.find((item) => item.plugin_id === owner)));
    setActivePanel((current) => current || mine[0]?.id || "");
  }

  // `tierKey` 是 `configuredModels` 的**内容指纹**：直接依赖数组会每次渲染都重跑
  // （父组件每次 render 都是新数组）。用户在设置里配上 chat 模型后回到这里，
  // 缺口提示会立刻消失，而不是要等下一次别的状态变化。
  const tierKey = configuredModels.join(",");
  useEffect(() => {
    refresh()
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [section, tierKey]);

  const patch = (id: string, next: Partial<{ busy: boolean } & Record<string, unknown>>) =>
    setProbes((current) => ({ ...current, [id]: { ...current[id], ...next } }));

  /**
   * 面板动作分派（v0.4）：把声明式按钮映射到核心实现的动作。
   *
   * 🔴 动作是**白名单**：`action` 只能是后端 `ACTIONS` 里那几个，未知的在后端已被剔除，
   * 这里再兜一次（default 分支什么都不做）——插件不能借按钮执行任意逻辑。
   */
  /** 模型卡开关（v0.7）：只发"哪个模型、开还是关"，由插件决定影响面。 */
  /**
   * 删除号池里的一个账号（2026-12-01 用户要求"每个账号对应的删除按钮"）。
   *
   * 🔴 **必须二次确认**：凭据会一并从号池移除，恢复只能重新登录该渠道。
   * 确认语由插件给出（`actionConfirm`，里面带账号名），这样用户能确认
   * 自己删的是哪个号——同渠道多个号时尤其重要。
   *
   * 确认是**原生 `window.confirm`**：壳里没有对话框组件，而删除又是一个
   * 极少触发、不需要好看的操作；原生确认框反而最不容易误触。
   */
  const removeAccount = async (item: {
    id: string; label: string; actionTone?: string; actionConfirm?: string;
  }) => {
    const provider = providers[0];
    if (!provider) return;
    const question = item.actionConfirm
      || `确定删除账号「${item.label || item.id}」？删除后需要重新登录才能恢复。`;
    if (!window.confirm(question)) return;
    setBusyId(item.id);
    setError("");
    try {
      const result = await deletePluginAccount(provider.id, item.id);
      setNotice(result.removed
        ? `已删除账号「${item.label}」，剩余 ${result.remaining ?? 0} 个`
        : `删除未生效：${result.reason || "插件未返回原因"}`);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 给一个账号续期凭据（2026-12-01 用户要求"凭证过期的还能刷新"）。
   *
   * 🔴 **续期 ≠ 重新登录**：续期用 `refresh_token` 换新 `access_token`，
   * 不需要用户做任何事。只有 `refresh_token` 也废了（`invalid`）才要重登。
   * 所以结果的文案要把这两者说清，否则用户会去白登一遍。
   */
  const refreshAccount = async (item: { id: string; label: string }) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyId(`refresh:${item.id}`);
    setError("");
    try {
      const result = await refreshPluginCredential(provider.id, item.id);
      if (result.refreshed) {
        setNotice(`「${item.label}」续期成功，凭据已更新`);
      } else {
        const first = (result.results || []).find((r) => r.message);
        setNotice(`「${item.label}」未能续期：${first?.message || result.reason || "插件未返回原因"}`);
      }
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 把某个账号设为该渠道首选（2026-12-03，对齐 xdpool 账号行的「优先」）。
   *
   * 「谁排前面」由插件决定（号池按 `priority` 升序），核心只转发。
   */
  const prioritizeAccount = async (item: { id: string; label: string }) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyId(`priority:${item.id}`);
    setError("");
    try {
      const result = await setPluginAccountPriority(provider.id, item.id);
      if (!result.ok) {
        setNotice(`设置失败：${result.reason || "插件未返回原因"}`);
      } else {
        // 🔴 插件可能带 `notice`：刚同步进来的号还没有模型目录，
        // 设了"优先"也不会被路由到（只挑持有该模型的号）。
        // 只说"已设为优先"会让用户以为已经生效。
        const head = `「${result.account || item.label}」已设为 ${result.channel || ""} 首选`;
        setNotice(result.notice ? `${head}。⚠️ ${result.notice}` : head);
      }
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 对**单个账号**领取额度（2026-12-03，对齐 xdpool 账号行的领取）。
   *
   * 🔴 `already`（今天已领）与 `inactive`（没有可领活动）都是**正常状态**，
   * 不能显示成失败 —— 那会让用户以为号坏了。
   */
  const claimAccount = async (item: { id: string; label: string }) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyId(`claim:${item.id}`);
    setError("");
    try {
      const result = await claimPluginAccount(provider.id, item.id);
      const kind = result.kind || "";
      if (result.ok && kind === "claimed") {
        setNotice(`「${item.label}」领取成功`
          + (result.credit ? `，+${result.credit}` : ""));
      } else if (kind === "already") {
        setNotice(`「${item.label}」今天已领过（正常状态）`);
      } else if (kind === "inactive") {
        setNotice(`「${item.label}」当前没有可领取的额度`);
      } else {
        setNotice(`「${item.label}」领取失败：${result.message || result.reason || "插件未返回原因"}`);
      }
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 给**整个渠道**的账号续期凭据（2026-12-01 用户要求）。
   *
   * 用户原话：「不应该还有个一键刷新凭证的按钮吗就是每个渠道的
   * 一键领取的左侧」。
   *
   * 🔴 只续期「未失效」的账号：`invalid` 说明 refresh_token 也废了，
   * 再续只会得到又一个 401，白白让用户以为"点了没反应"。
   * 这条语义在插件侧（`_refresh_accounts`）已经实现，这里只管调度。
   */
  const refreshChannel = async (channel: string) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyId(`group:${channel}`);
    setError("");
    setNotice(`正在刷新「${channel}」的凭据…`);
    try {
      const result = await refreshPluginCredential(provider.id, "", channel);
      setNotice(`${channel}：${poolActionReceipt(result, "refresh")}`);
      await refresh().catch((e) => setError((e as Error).message));
    } catch (e) {
      setNotice(`续期结果未确认：${(e as Error).message}`);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 探测某个账号的模型可用性（2026-12-01 用户要求「每行有检测按钮」）。
   *
   * 🔴 探测是**真请求**，会消耗少量额度。所以按钮 title 里写清了这点，
   * 且只探这一个号（不是全池），把代价控制住。
   */
  const probeAccount = async (item: { id: string; label: string }) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyId(`probe:${item.id}`);
    setError("");
    try {
      const result = await probePluginModels(provider.id);
      const reports = (result.reports || []).filter(
        (r) => r.supported && r.account && String(r.account) === item.label,
      );
      if (reports.length === 0) {
        setNotice(`「${item.label}」没有可探测的模型（或该渠道不支持探测）`);
      } else {
        const total = reports.reduce((sum, r) => sum + (r.total || 0), 0);
        const ok = reports.reduce((sum, r) => sum + (r.available || []).length, 0);
        setNotice(`「${item.label}」探测完成：${ok}/${total} 个模型当前可用`);
      }
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 给某个渠道的**全部账号**领一次额度（2026-12-01 用户要求一键领取）。
   *
   * 🔴 结果必须逐条说清：领到几个、跳过几个、失败几个。
   * 只报"成功"会让用户以为所有号都领到了——
   * 而实际上有些渠道根本不支持领取。
   */
  const claimChannel = async (group: string) => {
    const provider = providers[0];
    if (!provider) {
      setNotice("无法领取：账号池网关未就绪");
      return;
    }
    setBusyId(`group:${group}`);
    setError("");
    setNotice(`正在领取「${group}」的额度…`);
    try {
      const result = await claimPluginQuota(provider.id, group);
      setNotice(`${group}：${poolActionReceipt(result, "claim")}`);
      await refresh().catch((e) => setError((e as Error).message));
    } catch (e) {
      setNotice(`领取未确认：${(e as Error).message}`);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 批量启用/停用某个渠道的全部模型（2026-12-01 用户要求）。
   *
   * 停用是不可逆的"看不见"操作（模型从可选中消失），所以要先确认。
   * 启用不需要确认。
   */
  const bulkModels = async (group: string, enable: boolean) => {
    const provider = providers[0];
    if (!provider) return;
    if (!enable && !window.confirm(
      `确定停用「${group}」的全部模型？停用后这些模型不再参与路由。`,
    )) return;
    setBusyId(`group:${group}`);
    setError("");
    try {
      const result = await bulkPluginModels(provider.id, group, enable);
      if (result.ok) notifyPluginModelsChanged();
      setNotice(result.ok
        ? `「${group}」已${enable ? "启用" : "停用"}全部模型（${result.accounts} 个账号）`
        : `未生效：${result.reason || "插件未返回原因"}`);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 重新拉取某个渠道的模型列表（2026-12-01 用户要求）。
   *
   * 为什么要它：上游模型目录会变（新模型上架、旧模型下线，
   * 比如 TRAE 的 `DeepSeek-V4.1-Flash` 只出现在某些组里）。
   * 插件每天也会自动刷一次，但用户需要能**当场**拉最新。
   *
   * 🔴 只刷一个渠道：全量刷新会因为某个号挂了而整体失败，
   * 而且慢得多。
   */
  const refreshModels = async (channel: string) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyId(`refresh:${channel}`);
    setError("");
    try {
      const result = await refreshPluginProviderModels(provider.id, channel);
      if (result.ok) {
        notifyPluginModelsChanged();
        setNotice(
          `${channel} 模型已刷新：${result.total_models ?? 0} 个`
          + (result.errors && Object.keys(result.errors).length
            ? `（${Object.keys(result.errors).length} 个号失败）` : ""),
        );
      } else {
        const first = Object.values(result.errors || {})[0];
        setNotice(`刷新失败：${result.reason || first || "插件未返回原因"}`);
      }
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /** 保存代理模式（2026-12-06 用户要求的下拉）。选中即生效，不改凭据不重启。 */
  const setProxyMode = async (mode: string) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyId(`proxy:${mode}`);
    setError("");
    try {
      const result = await setPluginProxyMode(provider.id, mode);
      if (result.ok) {
        setNotice(`上游连接方式已改为「${result.label ?? mode}」`
          + (result.effective_proxy ? `（${result.effective_proxy}）` : "（直连）"));
      } else {
        setNotice(`代理模式保存失败：${result.reason ?? "插件未返回原因"}`);
      }
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 勾选/取消一个模型（2026-12-01 用户报障「打勾点不动」）。
   *
   * 🔴 条目 id 形如 `qoder:auto` —— **`channel:model`**，模型名本身可能
   * 也带冒号（如 `qwen:7b`），所以只能按**第一个**冒号切分。
   *
   * `currentlyOn` 由面板直接传下来（调用方不反查数据结构：
   * 那既要处理 widget 联合类型，又在面板刷新后容易读到旧值）。
   */
  const toggleModelRow = async (item: { id: string; checkbox?: boolean }) => {
    const provider = providers[0];
    if (!provider) return;
    const separator = item.id.indexOf(":");
    if (separator <= 0) {
      setError(`模型行 id 格式异常：${item.id}`);
      return;
    }
    const model = item.id.slice(separator + 1);
    if (!model) {
      setError(`模型行 id 缺少模型名：${item.id}`);
      return;
    }
    // `undefined` 说明面板没给状态（不该发生），按"当前是开"处理，
    // 也就是点一下变成关——与勾选框的视觉一致。
    const currentlyOn = item.checkbox !== false;
    setBusyId(item.id);
    setError("");
    try {
      const result = await togglePluginModel(provider.id, model, !currentlyOn);
      if (result.ok) notifyPluginModelsChanged();
      setNotice(result.ok
        ? `模型 ${model} 已${result.enabled ? "启用" : "停用"}`
        : `切换失败：${result.reason || "插件未返回原因"}`);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  const toggleItem = async (item: { id?: string; title: string; action?: string; toggle?: boolean }) => {
    const provider = providers[0];
    if (!provider) return;
    const key = item.id ?? item.title;
    setBusyId(key);
    setError("");
    try {
      const result = await togglePluginModel(provider.id, item.title, !item.toggle);
      if (result.ok) notifyPluginModelsChanged();
      setNotice(result.ok
        ? `模型 ${item.title} 已${result.enabled ? "启用" : "停用"}`
        : `切换失败：${result.reason || "插件未返回原因"}`);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyId("");
    }
  };

  /**
   * 打开登录页：**把地址交给浏览器，而不是先开空窗再塞地址**。
   *
   * 🔴 为什么不能"预开空窗"（2026-12-01 用户实锤：点 Qoder 国际版没跳浏览器，反而
   * 弹出一个"文档"文件夹窗口）：
   *
   * 1. 桌面壳（Tauri）的 `on_new_window` 对**所有**新窗口一律 `Deny` 并把 URL 交系统
   *    浏览器。`window.open("", name, features)` 传的是**空地址**，壳收到的 URL 是
   *    `about:blank`——它既不是 http(s) 外链（被拒），也拿不到真实登录地址。
   *    后续 `popup.location.href = url` 赋值作用在一个已被拒绝、根本不存在的窗口上，
   *    静默失败。
   * 2. 壳原先用 `explorer.exe <url>` 交浏览器，它会把这个 URI 当**路径**浏览，
   *    于是出现文件夹窗口（已在 `main.rs` 改为 `rundll32 url.dll,FileProtocolHandler`）。
   *
   * 现在的顺序：先拿到 URL，再用**真的带 http(s) 地址**的 `window.open(url, "_blank")`。
   * 浏览器版里这仍是"用户点击后的手势窗口内"，不会被拦截器拒；桌面壳里壳会把它
   * 交给系统浏览器。两种宿主走同一条路径，不再分叉。
   *
   * 登录页地址同时显示在卡片里并可复制——壳/浏览器任一环节不给开时，用户仍能手动打开。
   */
  const openLoginPage = (url: string) => {
    if (!url) return;
    // `noopener` 让我们拿不到窗口句柄，但这正是需要的：壳不让我们控制那个窗口，
    // 硬留句柄只会得到 ref 为空却以为能操作的假象。
    // 返回值在 `noopener` 下恒为 null，**不能**据此判断成败——真正的兜底是
    // 卡片里始终显示并可复制那个地址（`LoginPopup` 已渲染）。
    window.open(url, "_blank", "noopener");
  };

  const loginEpoch = useRef(0);
  useEffect(() => () => { loginEpoch.current += 1; }, []);

  const startLogin = async (channel: string) => {
    const provider = providers[0];
    if (!provider) {
      // 🔴 不能静默 return：用户点了登录却毫无反应，比报错更难排查。
      setError("找不到这个插件的网关配置，无法发起登录。请点右上角「刷新」重试。");
      return;
    }
    const epoch = ++loginEpoch.current;
    setBusyId(channel);
    setLogin({ url: "", session: "", state: "pending", message: "" });
    try {
      const started = await startChannelLogin(provider.id, channel);
      if (loginEpoch.current !== epoch) return;
      if (!started.ok || !started.session) {
        setLogin({ url: "", session: "", state: "failed", message: started.reason || "启动登录失败" });
        return;
      }
      // 短信两步渠道（P0-2）：不是"打开网页等回调"，要先收手机号。
      // 这类渠道 `url` 只是产品首页，没有可填的登录地址，所以**不要**打开它。
      if (started.status === "need_phone") {
        setLogin({
          url: "", session: started.session,
          state: "need_phone", message: "",
        });
        return;
      }
      if (!started.url) {
        setLogin({
          url: "", session: started.session,
          state: "failed", message: "插件没有返回登录地址，无法继续",
        });
        return;
      }
      // 拿到**真实地址**之后才开（见 openLoginPage 的注释：预开空窗在壳里必失效）。
      if (!MOBILE_PROFILE) openLoginPage(started.url);
      setLogin({
        url: started.url, session: started.session,
        state: started.status === "need_code" ? "need_code" : "pending",
        // 设备码类渠道：用户要在网页里填 `user_code`，旧实现完全不展示它。
        message: started.user_code ? `请在网页里填写设备码：${started.user_code}` : "",
        maskedPhone: started.masked_phone,
      });

      const deadline = Date.now() + (MOBILE_PROFILE ? 600_000 : 200_000);
      while (Date.now() < deadline) {
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        if (loginEpoch.current !== epoch) return;
        const status = await pollChannelLogin(provider.id, started.session).catch((error: unknown) => {
          if (!MOBILE_PROFILE) throw error;
          return null;
        });
        if (loginEpoch.current !== epoch) return;
        if (MOBILE_PROFILE && (!status || status.status === "unavailable")) {
          setLogin((current) => current && current.session === started.session
            ? { ...current, message: "暂时查不到入池结果，正在重试。若已在微信点过授权，请返回 Demiurge，不必重新登录。" }
            : current);
          continue;
        }
        if (!status) continue;
        if (status.status === "done") {
          await finishLogin(started.session, status);
          return;
        }
        if (status.status === "failed" || status.status === "unknown") {
          setLogin({
            url: started.url, session: started.session,
            state: "failed", message: status.reason || "登录失败",
          });
          return;
        }
        // 轮询途中状态可能从 pending 变成 need_phone/need_code（先扫码再补手机号）。
        if (status.status === "need_phone" || status.status === "need_code") {
          setLogin({
            url: started.url, session: started.session,
            state: status.status, message: "", maskedPhone: status.masked_phone,
          });
          return;
        }
      }
      setLogin({
        url: started.url, session: started.session,
        state: "failed", message: "等待入池回执超时；没有确认账号是否已入池。请先刷新账号池查看。",
      });
    } catch (e) {
      if (loginEpoch.current === epoch) {
        const message = (e as Error).message;
        setLogin({ url: "", session: "", state: "failed", message: MOBILE_PROFILE && /failed to fetch|networkerror/i.test(message)
          ? "未能联系所选账号池，尚未发起授权。请确认选的是「手机本机」或电脑在线，再重试。"
          : message });
      }
    } finally {
      if (loginEpoch.current === epoch) setBusyId("");
    }
  };

  /**
   * 登录成功后的收尾（P0-1 / P1-2）：**只有插件确认已入池**才说"已加入号池"。
   *
   * 早先这里无条件显示"账号已加入号池"，而服务端对非 CodeArts 渠道其实把凭据丢了——
   * 界面说成功、号池是空的。现在的口径：
   * - `persisted !== true` ⇒ 说"登录完成但未入池"，不冒充成功；
   * - 入池了但 `chat_ready === false` ⇒ 明说"还不能直接聊天"，并给出原因。
   */
  const finishLogin = async (session: string, status: {
    persisted?: boolean; reason?: string;
    account?: { user_name?: string; chat_ready?: boolean; note?: string };
  }) => {
    const who = status.account?.user_name ? `账号：${status.account.user_name}` : "";
    if (status.persisted !== true) {
      setLogin({
        url: "", session, state: "failed",
        message: status.reason || "登录流程结束了，但账号没有进入号池；请重试",
      });
      return;
    }
    const lines = [who, "已加入号池。"];
    if (status.account?.chat_ready === false) {
      lines.push(status.account.note || "该账号目前不能直接用于聊天。");
    }
    setLogin({
      url: "", session, state: "done",
      message: lines.filter(Boolean).join("\n"),
    });
    await refresh();
    notifyPluginModelsChanged();
  };

  /** 短信两步提交（P0-2）：手机号 → 验证码 → 入池。 */
  const submitLoginStep = async (step: "phone" | "code", value: string) => {
    const provider = providers[0];
    if (!provider || !login?.session) return;
    setLogin({ ...login, stepBusy: true, message: "" });
    try {
      const result = await submitChannelLoginStep(provider.id, {
        session: login.session, step,
        ...(step === "phone" ? { phone: value } : { code: value }),
      });
      if (!result.ok) {
        setLogin({
          ...login, stepBusy: false,
          state: result.status === "failed" ? "failed" : login.state,
          message: result.reason || "提交失败",
        });
        return;
      }
      if (result.status === "done") {
        // 走与轮询成功同一条收尾路径，避免两处"算不算成功"的判断不一致。
        setLogin({ ...login, stepBusy: false });
        await finishLogin(login.session, result);
        return;
      }
      setLogin({
        ...login, stepBusy: false,
        state: result.status === "need_code" ? "need_code" : login.state,
        maskedPhone: result.masked_phone || login.maskedPhone,
        message: "",
      });
    } catch (e) {
      setLogin({ ...login, stepBusy: false, state: "failed", message: (e as Error).message });
    }
  };

  /** 粘贴凭据提交（v0.12）：内容只在本地流转，不回显。 */
  const submitPaste = async (payload: string) => {
    const provider = providers[0];
    if (!provider || !paste) return;
    setPaste({ ...paste, busy: true, result: undefined });
    try {
      const result = await pasteChannelCredential(provider.id, paste.channel, payload);
      if (result.ok) {
        const count = result.account?.field_count ?? 0;
        // 🔴 保存成功 ≠ 能聊天（P1-2）：插件明确回报 chat_ready 时才敢这么说。
        const saved = `已保存${count > 0 ? `（${count} 个字段）` : ""}，凭据内容不会再显示。`;
        setPaste({
          ...paste, busy: false,
          result: {
            ok: true,
            message: result.chat_ready
              ? saved
              : `${saved}\n注意：该渠道的上游对话协议尚未接入，保存下来还不能直接用于聊天。`
                + (result.note ? `\n${result.note}` : ""),
          },
        });
        await refresh();
      } else {
        setPaste({ ...paste, busy: false, result: { ok: false, message: result.reason || "保存失败" } });
      }
    } catch (e) {
      setPaste({ ...paste, busy: false, result: { ok: false, message: (e as Error).message } });
    }
  };

  /**
   * 打开粘贴弹窗（P0-3）。
   *
   * 弹窗要的 `kind / hint / loginPage` 来自插件随面板数据下发的 `paste_channels`
   * 规格（`/admin/panel-data`）。早先这三样**从未送进面板**，而 `setPaste` 也从无
   * 调用点——于是行按钮点了没反应。
   *
   * 规格缺失时**宁可说清也不开空白框**：一个没有指引的输入框比不给入口更糟。
   */
  const openPaste = (channelId: string) => {
    const spec = pasteSpecs[channelId];
    if (!spec) {
      setError(
        `没拿到 ${channelId} 的粘贴指引（插件面板数据里没有该渠道）。`
        + "请点右上角「刷新」重试；若仍失败，说明插件版本与界面不匹配。",
      );
      return;
    }
    setPaste({
      channel: channelId,
      label: spec.label || channelId,
      kind: spec.kind || "cookie",
      hint: spec.hint || "",
      loginPage: spec.login_page || "",
    });
  };

  const runAction = async (action: string) => {
    const provider = providers[0];
    if (!provider) return;
    setBusyAction(action);
    setError("");
    try {
      switch (action) {
        case "gateway.start": {
          const result = await startPluginGateway(provider.id);
          setNotice(result.ok ? (result.starting ? "网关启动中…" : "网关已启动") : result.reason);
          break;
        }
        case "gateway.stop": {
          await stopPluginGateway(provider.id);
          setNotice("网关已停止");
          break;
        }
        case "gateway.status": {
          const result = await pluginGatewayStatus(provider.id);
          setNotice(`网关状态：${result.state}${result.pid ? ` · PID ${result.pid}` : ""}`
            + (result.reason ? ` · ${result.reason}` : ""));
          break;
        }
        case "gateway.models": {
          const result = await probePluginProviderModels(provider.id, "");
          setNotice(result.ok
            ? `模型：${result.models.length > 0 ? result.models.join("、") : "网关没返回任何模型"}`
            : `探测失败：${result.reason}`);
          break;
        }
        case "gateway.health": {
          const result = await probePluginProviderHealth(provider.id);
          setNotice(result.ok ? `连接正常${result.latency_ms != null ? ` · ${result.latency_ms}ms` : ""}`
            : `连接失败：${result.reason}`);
          break;
        }
        case "gateway.channels": {
          const result = await probePluginProviderChannels(provider.id);
          setNotice(result.ok
            ? `号池渠道 ${result.channels.length} 个 · 聚合 provider ${result.providers.length} 个`
              + ` · 可用模型 ${(result.pool_models || []).length} 个`
            : `读取失败：${result.reason}`);
          break;
        }
        case "gateway.refresh_models": {
          const result = await refreshPluginProviderModels(provider.id);
          if (result.ok) notifyPluginModelsChanged();
          setNotice(result.ok
            ? `已刷新 ${result.updated} 个账号的模型目录，共 ${result.total_models} 个模型`
              + (result.errors && Object.keys(result.errors).length > 0
                ? `（${Object.keys(result.errors).length} 个账号失败）` : "")
            : `刷新失败：${result.reason || "插件未返回原因"}`);
          await refresh();
          break;
        }
        case "gateway.probe_models": {
          // 真机探测：每个模型发一次最小请求，把「现在到底能不能用」摊出来。
          // 用户报障过「不知道免费额度什么时候没」——这个动作就是为了能观察到。
          const result = await probePluginModels(provider.id);
          if (!result.ok) {
            setNotice(`探测失败：${result.reason || "插件未返回原因"}`);
            break;
          }
          const lines: string[] = [];
          for (const report of result.reports || []) {
            if (!report.supported) {
              lines.push(`${report.channel}：${report.reason || "不支持探测"}`);
              continue;
            }
            const total = report.total ?? 0;
            const ok = (report.available || []).length;
            lines.push(`${report.channel}：${ok}/${total} 可用`);
            // 不可用的列出来（用户最需要知道"哪个没了"），最多 3 条免得刷屏。
            const broken = Object.entries(report.results || {})
              .filter(([, info]) => (info as { state: string }).state !== "available")
              .slice(0, 3);
            for (const [model, info] of broken) {
              const item = info as { state: string; detail?: string };
              lines.push(`  ${model}：${item.state}${item.detail ? ` — ${item.detail}` : ""}`);
            }
          }
          setNotice(lines.length > 0 ? lines.join("\n") : "没有可探测的渠道");
          await refresh();
          break;
        }
        case "gateway.login":
          // 登录由插件进程实现；核心目前没有通用的登录转发面。
          setNotice("该插件没有提供登录入口（登录在插件自己的界面里完成）");
          break;
        case "quota.refresh":
        case "quota.claim":
        case "credentials.refresh": {
          // 🔴 这三类入口早先**只在渠道分组里**（`channel.claim` /
          // `channel.refresh` 走 `onGroupAction`），没有"对全部账号"的一次性按钮。
          // 用户报障原话：「刷新凭证功能还是没有」——
          // 核心 API（`refresh-quota` / `claim-quota` / `refresh-credentials`）
          // 早就实现了，缺的只是**面板入口**。
          //
          // 三者语义必须分开报数：`updated/claimed/skipped/failed` 混在一起说
          // "成功"会让用户以为所有号都处理好了。
          if (action === "quota.refresh") {
            const result = await refreshPluginQuota(provider.id);
            const failed = Object.keys(result.errors || {}).length;
            setNotice(result.ok
              ? `已刷新 ${result.updated ?? 0}/${result.total ?? 0} 个账号的额度`
                + (failed > 0 ? `（${failed} 个失败，见下方账号行）` : "")
              : `额度刷新失败：${result.reason || "插件未返回原因"}`);
          } else if (action === "quota.claim") {
            const result = await claimPluginQuota(provider.id, "");
            setNotice(poolActionReceipt(result, "claim"));
          } else {
            // 空 accountId + 空 channel = 对**全部**账号续期。
            const result = await refreshPluginCredential(provider.id, "");
            setNotice(poolActionReceipt(result, "refresh"));
          }
          await refresh();
          break;
        }
        case "xdpool.sync":
        case "xdpool.import":
        case "xdpool.export": {
          // 与 XD Pool 互通（2026-12-01 用户疑问暴露：端点早就有，
          // 但**没有 UI 入口**，所以用户只能猜"是不是同步过了"）。
          const direction = action === "xdpool.sync" ? "both"
            : action === "xdpool.import" ? "import" : "export";
          const result = await syncPluginXdpool(provider.id, direction);
          if (!result.ok) {
            setNotice(`同步失败：${result.reason || "插件未返回原因"}`);
            break;
          }
          const parts = [
            `导入 ${result.imported ?? 0}`,
            `导出 ${result.exported ?? 0}`,
          ];
          // 删除传播（2026-12-01 用户要求「希望删除也能同步」）：
          // 只有真的删了才提，否则这行是噪声。
          if (result.deleted) parts.push(`删除 ${result.deleted}`);
          if (result.error) parts.push(result.error);
          setNotice(`${direction === "both" ? "双向同步" : direction === "import" ? "导入" : "导出"}完成：`
            + parts.join(" · "));
          await refresh();
          break;
        }
        case "credentials.import":
        case "credentials.preview": {
          // 从 DSH 凭据库导入（2026-12-01）：CodeArts 的凭据只在那里。
          // 先预览（dry_run），让用户看见"能导哪些号"再决定。
          const preview = action === "credentials.preview";
          const result = await importPluginCredentials(provider.id, { dryRun: preview });
          if (!result.ok) {
            setNotice(`读取凭据失败：${result.reason || "插件未返回原因"}`);
            break;
          }
          if (preview) {
            const candidates = result.candidates || [];
            if (!candidates.length) {
              setNotice("没有可导入的账号（凭据库里没有可识别的渠道）");
              break;
            }
            // 按渠道归并成一句，避免一长串名字糊在一起。
            const byChannel = new Map<string, number>();
            for (const one of candidates) {
              byChannel.set(one.channel, (byChannel.get(one.channel) || 0) + 1);
            }
            const summary = [...byChannel.entries()]
              .map(([channel, count]) => `${channel} ${count}`)
              .join(" · ");
            setNotice(`可导入 ${candidates.length} 个：${summary}（点「导入凭据」执行）`);
            break;
          }
          const parts = [
            `导入 ${result.imported ?? 0}`,
            `跳过 ${result.skipped ?? 0}`,
          ];
          if (result.failed) parts.push(`失败 ${result.failed}`);
          setNotice(`凭据导入完成：${parts.join(" · ")}`);
          await refresh();
          break;
        }
        default:
          break;
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyAction("");
    }
  };

  const probeHealth = async (id: string) => {
    patch(id, { busy: true });
    try {
      const result = await probePluginProviderHealth(id);
      patch(id, { health: { ok: result.ok, reason: result.reason, latency_ms: result.latency_ms } });
    } catch (e) {
      patch(id, { health: { ok: false, reason: (e as Error).message } });
    } finally {
      patch(id, { busy: false });
    }
  };

  const probeModels = async (id: string) => {
    patch(id, { busy: true });
    try {
      const result = await probePluginProviderModels(id, "");
      patch(id, { models: { ok: result.ok, reason: result.reason, models: result.models } });
    } catch (e) {
      patch(id, { models: { ok: false, reason: (e as Error).message, models: [] } });
    } finally {
      patch(id, { busy: false });
    }
  };

  const startGateway = async (id: string) => {
    patch(id, { busy: true });
    try {
      const result = await startPluginGateway(id);
      patch(id, { process: { state: result.ok ? (result.starting ? "starting" : "running") : "failed",
                             pid: result.pid, reason: result.reason } });
    } catch (e) {
      patch(id, { process: { state: "failed", reason: (e as Error).message } });
    } finally {
      patch(id, { busy: false });
    }
  };

  const stopGateway = async (id: string) => {
    patch(id, { busy: true });
    try {
      await stopPluginGateway(id);
      patch(id, { process: { state: "stopped" } });
    } catch (e) {
      patch(id, { process: { state: "failed", reason: (e as Error).message } });
    } finally {
      patch(id, { busy: false });
    }
  };

  const refreshGateway = async (id: string) => {
    try {
      const result = await pluginGatewayStatus(id);
      patch(id, { process: { state: result.state, pid: result.pid, reason: result.reason } });
    } catch {
      // 状态查询失败不打扰用户：进程可能刚被停掉。
    }
  };

  const probeChannels = async (id: string) => {
    patch(id, { busy: true });
    try {
      const result = await probePluginProviderChannels(id);
      patch(id, {
        channels: {
          ok: result.ok,
          reason: result.reason,
          items: result.channels || [],
          providers: result.providers || [],
          poolModels: result.pool_models || [],
          shimBaseUrl: result.shim_base_url || "",
        },
      });
    } catch (e) {
      patch(id, { channels: { ok: false, reason: (e as Error).message, items: [] } });
    } finally {
      patch(id, { busy: false });
    }
  };

  if (loading) return <div className="section-content"><p className="field-hint">加载中…</p></div>;

  const plugin = plugins.find((item) => item.id === pluginId);
  const gap = plugin ? gaps[plugin.id] : undefined;

  return (
    <div className="section-content">
      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 8 }}>
        <h3 style={{ margin: 0 }}>{plugin?.label || pluginId}</h3>
        <span className="field-hint">{plugin ? `${plugin.id} · v${plugin.version}` : "插件未装载"}</span>
        <button className="btn" style={{ marginLeft: "auto" }} onClick={() => { void refresh(); }}>
          <RefreshCw size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />刷新
        </button>
      </div>
      {error && <p className="field-hint" style={{ color: "var(--danger, #c33)" }}>{error}</p>}
      {!plugin && (
        <p className="field-hint">
          这个插件当前没有装载（可能已禁用、被移除或加载失败）。去「设置 → 扩展 → 插件」查看原因。
        </p>
      )}
      {plugin && plugin.state !== "enabled" && (
        <p className="field-hint" style={{ color: "var(--danger, #c33)" }}>
          插件状态：{plugin.state}{plugin.reason ? ` · ${plugin.reason}` : ""}
        </p>
      )}
      {gap && gap.missing_model.length > 0 && (
        <p className="field-hint">还需要配置的模型档位：{gap.missing_model.join("、")}</p>
      )}
      {section === "freepool" && providers.some((provider) => provider.id === "freepool") && (
        <FreePoolRoutingSettings request={freePoolRoutingPolicy} onSaving={setRoutingSaving} />
      )}
      {notice && createPortal(
        // 🔴 操作结果用**右下角浮层 + 自动消失**（2026-12-04 用户要求）。
        //
        // 原来它是一条普通的 `<p>`，钉在页面顶部：
        // 用户点完「刷新凭证」，提示出现在**视口上方**（他正在看下面的账号行），
        // 于是"什么都没发生"；而且它不会消失，堆在那里像一条永久状态栏，
        // 下次进页面还残留上一次操作的结果，与当前状态对不上。
        //
        // 浮层不占布局、不遮挡账号行，几秒后自己退场。
        <div
          role="status"
          className="plugin-action-notice"
          style={{
            maxWidth: 460, padding: "10px 14px", borderRadius: 10,
            background: "rgba(28,30,38,0.96)",
            border: "1px solid rgba(255,255,255,0.14)",
            boxShadow: "0 8px 28px rgba(0,0,0,0.45)",
            color: "var(--text, #e8e8ec)", fontSize: 13, lineHeight: 1.55,
            whiteSpace: "pre-wrap", pointerEvents: "auto",
          }}
        >
          <div style={{ display: "flex", gap: 10, alignItems: "flex-start" }}>
            <span style={{ flex: 1 }}>{notice}</span>
            <button
              type="button"
              onClick={() => setNotice("")}
              aria-label="关闭通知"
              style={{
                background: "transparent", border: "none", cursor: "pointer",
                color: "var(--text-muted, #9a9aa4)", fontSize: 15, lineHeight: 1,
                padding: 0, marginTop: 1,
              }}
            >×</button>
          </div>
        </div>, document.body
      )}

      {/* v0.4：插件声明了面板就渲染声明式面板（核心渲染，插件零任意 JS）；
          没有声明才退回下面的内置视图（老插件不受影响）。 */}
      {panels.length > 0 ? (
        <PluginPanelsView
          panels={panels}
          activeId={activePanel || panels[0].id}
          onPick={setActivePanel}
          onAction={runAction}
          busyAction={busyAction}
          onToggle={toggleItem}
          onRowAction={(item) => {
            // 行内动作分派（P0-3）：早先这里只处理 channel.login，粘贴渠道的按钮
            // 渲染出来了、文案却是"登录"、点下去**什么都不发生**。
            if (item.action === "channel.login") void startLogin(item.id);
            else if (item.action === "channel.paste") openPaste(item.id);
            else if (item.action === "account.delete") void removeAccount(item);
            else if (item.action === "account.probe") void probeAccount(item);
            else if (item.action === "account.refresh") void refreshAccount(item);
            // 账号行级「优先 / 领取」（2026-12-03，对齐 xdpool 账号行）。
            else if (item.action === "account.priority") void prioritizeAccount(item);
            else if (item.action === "account.claim") void claimAccount(item);
            // 🔴 模型方框（2026-12-01）：这不是"登录"，早先漏了分派，
            // 于是打勾点不动。`id` 形如 `qoder:auto`，要拆出渠道与模型名。
            else if (item.action === "gateway.toggle_model" || item.action === "model.toggle") {
              void toggleModelRow(item);
            }
          }}
          onGroupAction={(action, channel) => {
            // 分组级批量动作（2026-12-01）：一键领取 / 一键启用停用 / 刷新模型。
            // 🔴 第二个参数是**渠道 id**（`"trae"`），不是显示名（`"TRAE"`）。
            // 早先传的是 `group.title`，于是插件报"没有 TRAE 的账号"——
            // 用户看到的就是"点了没反应"。
            if (action === "channel.claim") void claimChannel(channel);
            else if (action === "channel.refresh") void refreshChannel(channel);
            else if (action === "group.enable_models") void bulkModels(channel, true);
            else if (action === "group.disable_models") void bulkModels(channel, false);
            else if (action === "models.refresh") void refreshModels(channel);
            // 代理模式下拉：第二个参数是选中的 value（direct/system/proxy）。
            else if (action === "gateway.set_proxy") void setProxyMode(channel);
          }}
          busyId={busyId}
        />
      ) : null}
      {panels.length > 0 ? null : (
        <>
      {providers.length === 0 ? (
        <p className="field-hint">该插件没有声明外部网关。</p>
      ) : providers.map((provider) => {
        const probe = probes[provider.id];
        return (
          <div className="image-model-card" key={provider.id} style={{ marginTop: 8 }}>
            <div className="row-head">
              <strong>{provider.plugin_label}</strong>
              <span className="field-hint" style={{ marginLeft: 8 }}>{provider.base_url}</span>
              <button className="btn" style={{ marginLeft: "auto" }} disabled={probe?.busy}
                onClick={() => probeHealth(provider.id)}>检测连接</button>
              <button className="btn" disabled={probe?.busy}
                onClick={() => probeModels(provider.id)}>探测模型</button>
              <button className="btn" disabled={probe?.busy || !provider.channels_url}
                title={provider.channels_url
                  ? "按渠道读模型归属（核心代读，插件代码不执行）"
                  : "该网关没有声明渠道清单地址"}
                onClick={() => probeChannels(provider.id)}>读渠道清单</button>
              {provider.command && (
                <>
                  <button className="btn" disabled={probe?.busy}
                    onClick={() => startGateway(provider.id)}>启动网关</button>
                  <button className="btn" disabled={probe?.busy}
                    onClick={() => stopGateway(provider.id)}>停止</button>
                  <button className="btn" disabled={probe?.busy}
                    onClick={() => refreshGateway(provider.id)}>状态</button>
                </>
              )}
            </div>
            {provider.default_model && (
              <p className="field-hint">默认模型：{provider.default_model}</p>
            )}
            {provider.command && (
              <p className="field-hint" style={{
                color: probe?.process && probe.process.state === "failed" ? "var(--danger, #c33)" : undefined,
              }}>
                网关进程：{probe?.process
                  ? ({
                    running: "运行中",
                    starting: "启动中…（就绪前不报成功）",
                    stopped: "未运行",
                    failed: `失败（${probe.process.reason || "未知原因"}）`,
                  }[probe.process.state] ?? probe.process.state)
                  : "点「状态」查询"}
                {probe?.process?.pid ? ` · PID ${probe.process.pid}` : ""}
                <span className="field-hint" style={{ marginLeft: 8, opacity: 0.7 }}>
                  登录与号池在插件自己的进程里，核心只负责拉起与探活
                </span>
              </p>
            )}
            {probe?.health && (
              <p className="field-hint" style={{ color: probe.health.ok ? undefined : "var(--danger, #c33)" }}>
                <Activity size={13} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                连接：{probe.health.ok ? "正常" : `失败（${probe.health.reason}）`}
                {probe.health.latency_ms != null ? ` · ${probe.health.latency_ms}ms` : ""}
              </p>
            )}
            {probe?.models && (
              <p className="field-hint" style={{ color: probe.models.ok ? undefined : "var(--danger, #c33)" }}>
                模型：{probe.models.ok
                  ? (probe.models.models.length > 0 ? probe.models.models.join("、") : "网关没返回任何模型")
                  : `失败（${probe.models.reason}）`}
              </p>
            )}
            {probe?.channels && !probe.channels.ok && (
              <p className="field-hint" style={{ color: "var(--danger, #c33)" }}>
                渠道清单：失败（{probe.channels.reason}）
              </p>
            )}
            {probe?.channels?.ok && (
              <div style={{ marginTop: 4 }}>
                {/* 号池渠道与聚合 provider 是两套体系，分开列——混在一起会让人以为它们同源。 */}
                <p className="field-hint">
                  号池渠道 {probe.channels.items.length} 个
                  {probe.channels.poolModels.length > 0
                    ? ` · 可用模型 ${probe.channels.poolModels.length} 个`
                    : ""}
                  {probe.channels.shimBaseUrl ? ` · 通道 ${probe.channels.shimBaseUrl}` : ""}
                </p>
                {probe.channels.items.map((channel) => (
                  <p className="field-hint" key={channel.id} style={{ marginTop: 1 }}>
                    <strong>{channel.name}</strong>
                    {channel.org ? `（${channel.org}）` : ""}
                    {channel.login_kind ? ` · ${channel.login_kind}` : ""}
                    {channel.owned_by_pool ? " · 号池自持" : ""}
                  </p>
                ))}
                {probe.channels.poolModels.length > 0 && (
                  <p className="field-hint" style={{ marginTop: 2 }}>
                    号池模型：{probe.channels.poolModels.slice(0, 10).join("、")}
                    {probe.channels.poolModels.length > 10
                      ? ` …共 ${probe.channels.poolModels.length} 个` : ""}
                  </p>
                )}
                <p className="field-hint" style={{ marginTop: 4 }}>
                  聚合 provider {probe.channels.providers.length} 个
                  （第三方 API，与号池无关）
                </p>
                {probe.channels.providers.filter((p) => p.model_count > 0).slice(0, 8).map((p) => (
                  <p className="field-hint" key={p.id} style={{ marginTop: 1 }}>
                    <strong>{p.name}</strong>
                    {p.format && p.format !== "openai-chat" ? ` · ${p.format}` : ""}：
                    {p.models.slice(0, 5).join("、")}
                    {p.model_count > 5 ? ` …共 ${p.model_count} 个` : ""}
                  </p>
                ))}
              </div>
            )}
          </div>
        );
      })}
        </>
      )}
      {paste ? (
        <PasteCredentialDialog
          channel={paste.channel}
          label={paste.label}
          kind={paste.kind}
          hint={paste.hint}
          loginPage={paste.loginPage}
          busy={paste.busy}
          result={paste.result}
          onSubmit={(payload) => { void submitPaste(payload); }}
          onClose={() => setPaste(null)}
        />
      ) : null}
      {login ? (
        <LoginPopup
          url={login.url}
          state={login.state}
          message={login.message}
          maskedPhone={login.maskedPhone}
          submitting={login.stepBusy}
          onSubmitStep={(step, value) => { void submitLoginStep(step, value); }}
          onClose={() => { loginEpoch.current += 1; setBusyId(""); setLogin(null); }}
          onCopy={() => { void navigator.clipboard?.writeText(login.url).catch(() => undefined); }}
          externalOnTap={MOBILE_PROFILE}
        />
      ) : null}
    </div>
  );
}
