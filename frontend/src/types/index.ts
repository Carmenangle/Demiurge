export type DraftParams = {
  positive_prompt?: string;
  negative_prompt?: string;
  checkpoint?: string;
  width?: number;
  height?: number;
};

export type AIProvider = {
  id: string;
  name: string;
  base_url: string;
  provider_type: string;
  default_model: string;
  enabled: boolean;
  models: string[];
};

export type AIProviderPayload = {
  name: string;
  base_url: string;
  api_key: string;
  provider_type: string;
  default_model: string;
  enabled: boolean;
  models: string[];
};

export type DiscoverModelsResponse = {
  ok: boolean;
  models: string[];
  source: string;
  error: string;
  /** 模型名 → 能力（Ollama /api/tags）。空/缺席＝能力未知，不得据此筛掉模型。 */
  capabilities?: Record<string, string[]>;
  /** 模型 id → 类别（`chat` / `image` / `video` / `audio`）。 */
  kinds?: Record<string, string>;
  /**
   * 模型 id → **显示名**（2026-12-03）。
   *
   * 号池网关的 `id` 是内部代号（`smodel` / `dfmodel`），`name` 才是厂家真名
   * （`Sonus` / `DeepSeek-Flash`）。**`id` 仍是调用键**，这里只影响显示。
   * 缺席＝没有更好的名字，直接显示 `id`。
   */
  labels?: Record<string, string>;
  /** 模型 id → 渠道归属，用于按渠道分组显示。 */
  channels?: Record<string, string>;
};

/** v0.3 插件运行时四态（词法真源：`backend/app/plugin_runtime.py`，两处必须同时改）。 */
export type PluginState = "enabled" | "disabled" | "failed" | "incompatible";

/** 一条贡献点声明：`kind` 判别，其余字段按 kind 取。前端只展示，不消费。 */
export type PluginContribution = { kind: string } & Record<string, unknown>;

export type PluginSummary = {
  id: string;
  label: string;
  version: string;
  api_version: number;
  /** builtin / user / external */
  source: string;
  description: string;
  permissions: string[];
  contributions: PluginContribution[];
  state: PluginState;
  /** failed / incompatible 的原因；空串＝无 */
  reason: string;
};

export type PluginLoadReport = {
  api_version: number;
  counts: Record<string, number>;
  plugins: PluginSummary[];
};

/** M2：单个插件的模型档位需求（`backend/app/plugin_runtime.py::plugin_requirements`）。 */
export type PluginRequirementEntry = {
  id: string;
  label: string;
  /** 该插件声明的档位（chat/image/video/audio/embed） */
  needs_model: string[];
  /** 已声明但当前没配的档位；空 = 满足 */
  missing_model: string[];
  satisfied: boolean;
};

export type PluginRequirements = {
  configured_models: string[];
  tiers: string[];
  plugins: PluginRequirementEntry[];
  /** 所有插件缺的档位去重汇总 */
  missing: string[];
  ok: boolean;
};

/** 插件声明可用的外部网关（M2 第二段）。**不含任何密钥**。 */
export type PluginProvider = {
  plugin_id: string;
  plugin_label: string;
  id: string;
  base_url: string;
  /** 可选：`plugin.json` 声明的默认模型名，前端据此预填 */
  default_model: string;
  auth: string;
  /** 渠道清单地址（M3 第二段）；空 = 该网关不提供渠道归属 */
  channels_url: string;
  /** 渠道清单格式，目前只支持 "xdpool" */
  channels_format: string;
  /** M5：插件自带网关进程的启动命令（空 = 该网关不自带进程） */
  command: string;
  args: string[];
  /** 进程就绪探测地址（声明了 command 就必有） */
  ready_url: string;
};

/**
 * 插件视图声明（M3）：插件在左侧主导航拥有入口的唯一途径。
 *
 * **零任意 JS**：这里只有数据（section/label/order），没有组件、没有脚本入口；
 * `entry` 只是「这个视图属于哪个插件」的标识，前端**永不 import 它**。
 */
export type PluginView = {
  plugin_id: string;
  plugin_label: string;
  view_key: string;
  /** 导航 section id；空串 = 只注册视图、不占导航位 */
  section: string;
  label: string;
  order: number | null;
  entry: string;
};

/**
 * v0.4 声明式面板：插件交出**页面结构**，核心渲染。
 *
 * 🔴 插件前端零任意 JS：这里全是数据（tone 是样式提示词，action 是白名单动作 id），
 * 没有组件、没有表达式、没有脚本。未知控件后端已降级成 `hint`，前端无需再防。
 */
export type PanelWidget =
  | { type: "stats"; items: { label: string; value: string; hint?: string; tone?: string }[] }
  | {
      type: "list";
      groups: {
        title: string;
        count?: number;
        items: { id: string; label: string; hint?: string; tone?: string; icons?: string }[];
      }[];
      /** 数据绑定失败时后端留下的源名（前端据此给一句"没取到"） */
      unresolved?: string;
    }
  | {
      type: "cards";
      items: {
        id?: string; title: string; badge?: string; lines?: string; tone?: string;
        toggle?: boolean;
        /** 0..1 的进度（数据驱动），用于画细进度条。 */
        progress?: number;
        /** 白名单动作 id（如 `gateway.toggle_model`）。 */
        action?: string;
        /** 模型卡：当前可不可以用（前端据此折叠"不可用"那批）。 */
        available?: boolean;
        /** 模型卡：是否明确免费（上游 `x0.00`）。 */
        free?: boolean;
        /** 模型卡：由哪些渠道提供（同 id 可能跨渠道）。 */
        channels?: string[];
        /** 模型卡：倍率串（`x0.15`）；`x0.00` 即免费。 */
        rates?: string[];
      }[];
      /**
       * 分组形态（2026-12-01）：给了就按组渲染。
       * 用户要求「不同渠道的要区分开，同渠道的多个账号可以放一起」。
       */
      groups?: {
        title: string; channel?: string; count?: number; hint?: string;
        items: {
          id?: string; title: string; badge?: string; lines?: string; tone?: string;
          toggle?: boolean; progress?: number; action?: string;
          available?: boolean; free?: boolean;
          channels?: string[]; rates?: string[];
        }[];
      }[];
      unresolved?: string;
    }
  | { type: "actions"; items: { id: string; label: string; action: string; tone?: string }[] }
  /** 下拉选择（2026-12-06 代理模式）：选中即调 action，带 value。 */
  | {
      type: "select";
      id: string;
      label?: string;
      hint?: string;
      value?: string;
      action: string;
      options: { value: string; label: string }[];
    }
  | { type: "code"; text: string; copy?: boolean }
  | { type: "hint"; text: string; tone?: string }
  | { type: "divider" };

export type PluginPanel = {
  id: string;
  title: string;
  widgets: PanelWidget[];
};

export type PluginPanels = {
  plugin_id: string;
  plugin_label: string;
  panels: PluginPanel[];
  /** 面板数据源取不到时的原因（`{源名: 原因}`）；绑定了的控件会显示 `—`。 */
  data_errors?: Record<string, string>;
  /** 数据源的**原始返回值**（`{源名: JSON}`），供控件绑定之外的界面逻辑取用。
   *
   * 为什么需要它：控件绑定只能把值填进控件，塞不进"点按钮时才知道"的场景——
   * 典型是粘贴渠道规格（要拿 kind/hint/login_page 渲染弹窗）。这与绑定到控件的是
   * 同一份"插件声明、核心代取"的只读数据，没有引入新的信任边界。
   */
  data?: Record<string, unknown>;
};

/**
 * M4：三类「插件想插一手」的声明。`executable=false` 表示**只声明、不执行**
 * （外部插件一律如此——没有沙箱前核心不执行插件代码）。
 */
export type PluginRenderer = {
  plugin_id: string;
  plugin_label: string;
  source: string;
  media: string;
  format: string;
  factory_ref: string;
  executable: boolean;
};

export type PluginTurnStage = {
  plugin_id: string;
  plugin_label: string;
  source: string;
  phase: string;
  stage_ref: string;
  order: number;
  executable: boolean;
};

export type PluginAgentRoute = {
  plugin_id: string;
  plugin_label: string;
  source: string;
  route: string;
  node_ref: string;
  executable: boolean;
};