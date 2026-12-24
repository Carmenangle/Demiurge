import { apiGet, apiPost } from "./client";
import type {
  PluginAgentRoute, PluginLoadReport, PluginPanels, PluginProvider, PluginRenderer,
  PluginRequirements, PluginSummary, PluginTurnStage, PluginView,
} from "../types";

export type PluginSource = "local" | "pc";

export type FreePoolRoutingPolicy = {
  strategy: "round_robin" | "weighted_round_robin" | "fill_first";
  sticky: boolean;
  session_ttl: number;
  retries: number;
  max_credentials: number;
  max_retry_wait: number;
  transient_cooldown: number;
  weights: Record<string, number>;
};

export function pluginApi(source?: PluginSource) {
  const pathFor = (path: string) => source
    ? path.replace(/^\/plugins\//, `/mobile/${source}-freepool/`)
    : path;
  const get: typeof apiGet = (path, timeout) => apiGet(pathFor(path), timeout ?? (source ? 12000 : undefined));
  const post: typeof apiPost = (path, body, timeout, signal, hint) =>
    apiPost(pathFor(path), body, timeout, signal, hint);

  function freePoolRoutingPolicy(policy?: FreePoolRoutingPolicy) {
    return post<{
      ok: boolean;
      reason?: string;
      policy?: FreePoolRoutingPolicy;
      accounts?: { id: string; name: string; channel: string }[];
    }>("/plugins/providers/freepool/routing-policy", policy ? { policy } : {});
  }

  /** 插件四态列表（只读；启停走下面两个 POST）。 */
  function listPlugins() {
    return get<PluginSummary[]>("/plugins/");
  }

  /** 插件声明的声明式面板（v0.4）：页面结构 + 控件，由核心渲染。零任意 JS。 */
  function listPluginPanels(pluginId = "") {
    const query = pluginId ? `?plugin_id=${encodeURIComponent(pluginId)}` : "";
    return get<PluginPanels[]>(`/plugins/panels${query}`);
  }

  /** 插件声明的模型档位缺口（M2）。`configuredModels` 由调用方按当前设置推导。 */
  function listPluginRequirements(configuredModels: string[]) {
    const query = configuredModels.length > 0
      ? `?configured_models=${encodeURIComponent(configuredModels.join(","))}`
      : "";
    return get<PluginRequirements>(`/plugins/requirements${query}`);
  }

  /** 插件声明可用的外部网关（`provider_endpoint` 贡献点，M2）。不含密钥。 */
  function listPluginProviders() {
    return get<PluginProvider[]>("/plugins/providers");
  }

  /**
   * 建对话模型卡时该填哪把 key（2026-12-04 用户报「模型能选但用不了」）。
   *
   * 🔴 只对**本机回环**网关返回非空：外部网关的 key 只有用户自己知道，
   * 核心没有也不该有。返回的是"访问本机插件网关的口令"，不是上游凭据。
   *
   * 为什么需要它：早先建的卡 `apiKey` 恒为空串，而号池网关的 `/v1/*`
   * 要求网关 key —— 于是「探测模型」能成功（它走核心代取），
   * 真发对话却 401 `网关 key 无效`。用户看到"模型能选、就是发不出去"。
   */
  function getPluginGatewayKey(baseUrl: string) {
    const query = baseUrl ? `?base_url=${encodeURIComponent(baseUrl)}` : "";
    return get<{ key: string }>(`/plugins/gateway-key${query}`);
  }

  /** 核心代探该网关的模型列表（`models_ref` 的声明由后端实现；key 走用户自己那张卡）。 */
  function probePluginProviderModels(providerId: string, apiKey: string) {
    return post<{
      ok: boolean; reason: string; models: string[]; latency_ms?: number; source?: string;
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/models`, { api_key: apiKey });
  }

  /** 探活该网关（先 /healthz，退 /models）。 */
  function probePluginProviderHealth(providerId: string) {
    return get<{ ok: boolean; reason: string; source?: string; latency_ms?: number }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/health`,
    );
  }

  /** 插件声明的视图（M3）：核心据此在左侧导航注入入口。零任意 JS。 */
  function listPluginViews(timeout?: number) {
    return get<PluginView[]>("/plugins/views", timeout);
  }

  /** 插件自带网关进程（M5）：状态 / 启动 / 停止。登录与号池在插件进程内，核心只负责拉起。 */
  function pluginGatewayStatus(providerId: string) {
    return get<{ state: string; pid?: number; reason?: string; ready_url?: string }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/process`,
    );
  }
  function startPluginGateway(providerId: string) {
    return post<{ ok: boolean; reason: string; pid?: number; starting?: boolean }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/start`, {},
    );
  }
  function stopPluginGateway(providerId: string) {
    return post<{ ok: boolean; reason: string; stopped: boolean }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/stop`, {},
    );
  }

  /** 插件声明的渲染器 / 管线阶段 / Agent 路由（M4）。`executable=false` = 只声明、不执行。 */
  function listPluginRenderers() {
    return get<PluginRenderer[]>("/plugins/renderers");
  }
  function listPluginTurnStages() {
    return get<PluginTurnStage[]>("/plugins/turn-stages");
  }
  function listPluginAgentRoutes() {
    return get<PluginAgentRoute[]>("/plugins/agent-routes");
  }

  /** 核心代读该网关的「渠道 → 模型」（M3 第二段；格式由插件声明的 channels_format 决定）。
   *
   * 🔴 `channels` 与 `providers` 是**两套互不相干的体系**（实测 dsh-xdpool：24 个号池渠道 vs 77 个
   * 聚合 provider，id 完全不重叠）。号池侧的模型统一在 `pool_models`，不挂到单个渠道上。
   */
  function probePluginProviderChannels(providerId: string) {
    return get<{
      ok: boolean; reason: string; latency_ms?: number;
      channels: {
        id: string; name: string; org: string;
        login_kind: string; owned_by_pool: boolean; models: string[]; model_count: number;
          model_labels?: string[];
      }[];
      providers: {
        id: string; name: string; category: string; format: string;
        configured: boolean; models: string[]; model_count: number;
      }[];
      pool_models?: string[];
      shim_base_url?: string;
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/channels`);
  }

  /** 重扫 `DATA_DIR/plugins` 并重建运行时视图（幂等）。 */
  function reloadPlugins() {
    return post<PluginLoadReport>("/plugins/reload", {});
  }

  /** 启用/禁用单个插件：禁用只摘除贡献点，不删插件文件。 */
  function setPluginEnabled(pluginId: string, enabled: boolean) {
    return post<PluginSummary>(`/plugins/${pluginId}/${enabled ? "enable" : "disable"}`, {});
  }
  /** 让插件从各账号上游拉全量模型目录（v0.6）。核心只转发，怎么拉由插件决定。 */
  function refreshPluginProviderModels(providerId: string, channel = "") {
    return post<{
      ok: boolean;
      reason?: string;
      updated?: number;
      total_accounts?: number;
      total_models?: number;
      errors?: Record<string, string>;
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/refresh-models`,
       channel ? { channel } : {});
  }

  /** 设置号池上游的代理模式（2026-12-06 用户要求的下拉）。
   *
   * `mode`：`direct`（默认/直连） / `system`（继承全局系统代理） / `proxy`（用 url）。
   * 只改连接路由，不碰凭据、不重启；立即影响下一次请求。
   */
  function setPluginProxyMode(providerId: string, mode: string, url = "") {
    return post<{
      ok: boolean;
      reason?: string;
      mode?: string;
      label?: string;
      effective_proxy?: string;
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/proxy-mode`,
       { mode, url });
  }

  /** 删掉号池里的一个账号（2026-12-01）。
   *
   * 🔴 **不可逆**：凭据一并移除，恢复只能重新登录该渠道。
   * 调用方必须先弹二次确认（面板条目里的 `actionConfirm` 就是那句文案）。
   */
  function deletePluginAccount(providerId: string, accountId: string) {
    return post<{
      ok: boolean;
      removed?: boolean;
      remaining?: number;
      reason?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}`
      + `/accounts/${encodeURIComponent(accountId)}/delete`,
      {},
    );
  }

  /** 把某账号设为该渠道首选（2026-12-03）。
   *
   * 对齐 xdpool 账号行的「优先」按钮。语义由插件决定
   * （号池：`priority` 置 0 并把同渠道其余号整体 +1，保证真的排第一）。
   */
  function setPluginAccountPriority(providerId: string, accountId: string) {
    return post<{
      ok: boolean;
      account?: string;
      channel?: string;
      priority?: number;
      peers?: number;
      /** 该号有没有模型目录。为 false 时"优先"实际不会生效。 */
      models_known?: boolean;
      /** 需要额外提醒用户的话（如"还没有模型目录，请先刷新模型"）。 */
      notice?: string;
      reason?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/account-priority`,
      { account_id: accountId },
    );
  }

  /** 对**单个**账号领取额度（2026-12-03）。
   *
   * 与渠道级 `claimPluginQuota` 分开：这里把该号的结论原样交回。
   * 🔴 `kind: "already"`（今天已领）是**正常状态**，不能显示成红色错误。
   */
  function claimPluginAccount(providerId: string, accountId: string) {
    return post<{
      ok: boolean;
      kind?: string;
      message?: string;
      credit?: number | null;
      reason?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/account-claim`,
      { account_id: accountId },
    );
  }

  /** 检查所有账号的凭据健康（2026-12-01）：**只读本地信息，不发请求**。
   *
   * 所以可以随时调用，零消耗。要真确认"能不能用"是探测（会发真实请求）。
   */
  function checkPluginCredentialHealth(providerId: string) {
    return post<{
      ok: boolean;
      total?: number;
      expired?: number;
      invalid?: number;
      refreshable?: number;
      accounts?: {
        id: string; channel: string; account: string;
        state: string; detail: string;
        can_refresh: boolean; refresh_reason: string;
      }[];
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/check-health`,
      {},
    );
  }

  /** 给账号续期凭据（2026-12-01）：用 `refresh_token` 换新的 `access_token`。
   *
   * 🔴 **续期 ≠ 重新登录**。只有 `refresh_token` 也废了才需要重登，
   * 所以文案要把两者说清——否则用户会去白登一遍。
   */
  function refreshPluginCredential(
    providerId: string,
    accountId: string,
    channel = "",
  ) {
    return post<{
      ok: boolean;
      refreshed?: number;
      skipped?: number;
      failed?: number;
      reason?: string;
      results?: {
        account: string; channel: string; kind: string; ok: boolean; message: string;
      }[];
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/refresh-credentials`,
      // `channel` 与 `account_id` 二选一（2026-12-01）：
      // 传 channel = 整渠道批量续期（分组标题栏的「刷新凭证」用这个）。
      channel ? { channel } : { account_id: accountId },
    );
  }

  /**
   * 从 DSH 凭据库（`.credentials.yaml`）导入账号（2026-12-01）。
   *
   * CodeArts 的凭据只在那里，不在 `.xdpool/accounts.json`
   * （那份只有 4 条，是旧产物）。`dryRun` 先预览能导哪些，**不含凭据**。
   */
  function importPluginCredentials(
    providerId: string,
    options: { dryRun?: boolean; channels?: string[]; refs?: string[] } = {},
  ) {
    return post<{
      ok: boolean;
      dry_run?: boolean;
      source?: string;
      count?: number;
      candidates?: {
        ref: string; channel: string; name: string;
        kind: string; expires_at?: string | number; has_token: boolean;
      }[];
      imported?: number;
      skipped?: number;
      failed?: number;
      imported_names?: string[];
      skipped_names?: string[];
      failed_names?: string[];
      reason?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/credentials/import`,
      {
        dry_run: options.dryRun === true,
        channels: options.channels || [],
        refs: options.refs || [],
      },
    );
  }

  /**
   * 与 XD Pool 互通（2026-12-01）。
   *
   * `direction`：`import`（对端→本端）/ `export`（本端→对端）/ `both`。
   *
   * 🔴 **同步不会删账号**：合并是按 id 取并集，在任一端删掉的号
   * 另一端仍会保留 —— 刻意的，避免误删你在别处登录的账号。
   */
  function syncPluginXdpool(providerId: string, direction: "import" | "export" | "both") {
    return post<{
      ok: boolean;
      imported?: number;
      exported?: number;
      /** 从对端删掉的个数（删除传播，2026-12-01）。 */
      deleted?: number;
      reason?: string;
      error?: string;
      backup?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/xdpool/sync`,
      { direction },
    );
  }

  /** 给某渠道（`channel` 为空 = 全渠道）领取今日额度（2026-12-01）。
   *
   * 🔴 结果要**逐条**看：`claimed` 领到几个、`skipped` 不支持几个、
   * `failed` 失败几个。只报"成功"会让用户以为所有号都领到了。
   */
  function claimPluginQuota(providerId: string, channel: string) {
    return post<{
      ok: boolean;
      claimed?: number;
      skipped?: number;
      failed?: number;
      reason?: string;
      results?: {
        account: string; channel: string; kind: string; message: string; ok: boolean;
      }[];
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/claim-quota`,
      { channel },
    );
  }

  /** 刷新所有账号的额度（2026-12-01）。 */
  function refreshPluginQuota(providerId: string) {
    return post<{
      ok: boolean;
      updated?: number;
      total?: number;
      errors?: Record<string, string>;
      /** 整体失败时的原因（插件在整批都起不来时给）。 */
      reason?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/refresh-quota`,
      {},
    );
  }

  /** 批量启用/停用某渠道的全部模型（2026-12-01）。 */
  function bulkPluginModels(providerId: string, channel: string, enable: boolean) {
    return post<{
      ok: boolean;
      channel?: string;
      accounts?: number;
      enabled?: boolean;
      reason?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}`
      + `/models/${enable ? "enable-all" : "disable-all"}`,
      { channel },
    );
  }

  /** 探测模型可用性（2026-12-01）：**真的发一次最小请求**，回报现在能不能用。
   *
   * 为什么需要它：xdpool 的「哪些模型免费 / 倍率多少」是随插件发布冻结的常量，
   * 用户永远不知道免费额度什么时候用完。这个动作把状态变成可观测事实。
   *
   * ⚠️ 会消耗少量额度（每个模型几个 token）。
   */
  function probePluginModels(providerId: string, models?: string[]) {
    return post<{
      ok: boolean;
      reason?: string;
      reports?: {
        channel: string;
        account?: string;
        supported: boolean;
        reason?: string;
        total?: number;
        available?: string[];
        results?: Record<string, {
          state: string; detail?: string; latency_ms?: number; at?: number; code?: unknown;
        }>;
      }[];
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/probe-models`, { models });
  }

  /** 开关某个模型（v0.7）。`enabled=false` 让它不再参与路由与展示为「可用」。 */
  function togglePluginModel(providerId: string, model: string, enabled: boolean) {
    return post<{
      ok: boolean; model?: string; enabled?: boolean; updated?: number; reason?: string;
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/toggle-model`, { model, enabled });
  }

  /** 两步式登录第一步（v0.8）：拿到登录 URL，**立刻**由前端 window.open。
   *
   * `status` 不是装饰：`need_phone` 表示这是短信两步式渠道，**没有可打开的登录页**，
   * 前端必须改渲染手机号输入框而不是等待态（P0-2）。`user_code` 是设备码类渠道
   * 要用户填进网页的那串码。
   */
  function startChannelLogin(providerId: string, channel: string) {
    return post<{
      ok: boolean; channel?: string; session?: string; url?: string; reason?: string;
      user_code?: string; status?: string; masked_phone?: string;
    }>(
      `/plugins/providers/${encodeURIComponent(providerId)}/login/start`,
      { channel },
    );
  }

  /** 两步式登录第二步：轮询结果。`done` / `failed` 都是终态。 */
  function pollChannelLogin(providerId: string, session: string) {
    return get<{
      ok: boolean; status: string; reason?: string;
      /** 只有真写进插件号池才是 true（P0-1）：别拿 status=done 当入池证据。 */
      persisted?: boolean;
      /** 短信渠道的状态文案用得到（`need_phone` / `need_code`）。 */
      masked_phone?: string;
      account?: {
        user_name?: string; expires_at?: string; has_credential?: boolean;
        kind?: string; chat_ready?: boolean; note?: string; has_refresh?: boolean;
        persisted?: boolean;
      };
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/login/status?session=${encodeURIComponent(session)}`);
  }

  /** 两步式登录的中间步（P0-2）：短信渠道先提交手机号、再提交验证码。
   *
   * 🔴 手机号与验证码是凭据级内容：这里只做转发，不进任何本地存储或日志。
   */
  function submitChannelLoginStep(
    providerId: string,
    body: { session: string; step: "phone" | "code"; phone?: string; code?: string; captcha_param?: string },
  ) {
    return post<{
      ok: boolean; status?: string; reason?: string; persisted?: boolean; masked_phone?: string;
      account?: {
        user_name?: string; kind?: string; chat_ready?: boolean; note?: string;
        has_refresh?: boolean; persisted?: boolean;
      };
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/login/step`, body);
  }

  /** 粘贴凭据登录（v0.12）：9 个没有 OAuth 的渠道走这里。
   *
   * `chat_ready=false` 是如实口径：凭据已保存，但该渠道上游协议尚未实现，
   * **不能**据此告诉用户"可以聊天了"（P1-2）。
   */
  function pasteChannelCredential(providerId: string, channel: string, payload: string) {
    return post<{
      ok: boolean; channel?: string; reason?: string;
      chat_ready?: boolean; note?: string;
      account?: { configured: boolean; kind: string; field_count: number };
    }>(`/plugins/providers/${encodeURIComponent(providerId)}/login/paste`, { channel, payload });
  }

  return {
  listPlugins, listPluginPanels, listPluginRequirements, listPluginProviders,
    getPluginGatewayKey, probePluginProviderModels, probePluginProviderHealth, listPluginViews,
    pluginGatewayStatus, startPluginGateway, stopPluginGateway, listPluginRenderers,
    listPluginTurnStages, listPluginAgentRoutes, probePluginProviderChannels, reloadPlugins,
    setPluginEnabled, refreshPluginProviderModels, setPluginProxyMode, deletePluginAccount,
    setPluginAccountPriority, claimPluginAccount, checkPluginCredentialHealth, refreshPluginCredential,
    importPluginCredentials, syncPluginXdpool, claimPluginQuota, refreshPluginQuota,
    bulkPluginModels, probePluginModels, togglePluginModel, startChannelLogin,
    pollChannelLogin, submitChannelLoginStep, pasteChannelCredential,
    freePoolRoutingPolicy,
  };
}

export const {
  listPlugins, listPluginPanels, listPluginRequirements, listPluginProviders,
  getPluginGatewayKey, probePluginProviderModels, probePluginProviderHealth, listPluginViews,
  pluginGatewayStatus, startPluginGateway, stopPluginGateway, listPluginRenderers,
  listPluginTurnStages, listPluginAgentRoutes, probePluginProviderChannels, reloadPlugins,
  setPluginEnabled, refreshPluginProviderModels, setPluginProxyMode, deletePluginAccount,
  setPluginAccountPriority, claimPluginAccount, checkPluginCredentialHealth, refreshPluginCredential,
  importPluginCredentials, syncPluginXdpool, claimPluginQuota, refreshPluginQuota,
  bulkPluginModels, probePluginModels, togglePluginModel, startChannelLogin,
  pollChannelLogin, submitChannelLoginStep, pasteChannelCredential,
} = pluginApi();
