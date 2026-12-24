import { useEffect, useState } from "react";
import { fetchProxyStatus, getUserState, type ProxyStatus } from "../api/userState";
import { loadMobileLocalModels } from "../api/mobileRemote";
import {
  pushSettings, USER_STATE_RECONNECT_EVENT, clearUserStateFallback,
  markRemoteModelSync, markUserStateFallback,
} from "../lib/userStateSync";
import { overlayModelSettings } from "../lib/mobileModelSettings";
import { MOBILE_PROFILE, remoteActiveOnce } from "../lib/mobileProfile";
import {
  effectiveGlobalProxyUrl, globalProxyAddress, normalizeProxyMode, resolveEndpointProxy, type ProxyMode,
} from "../lib/modelProxy";
import { normalizeSearchProvider, type SearchProvider } from "../lib/searchSource";

export type ManualTheme = "bright" | "night" | "eye-care" | "green" | "gray" | "liquid-glass";
export type Theme = ManualTheme | "system";

const MANUAL_THEMES: readonly ManualTheme[] = [
  "bright",
  "night",
  "eye-care",
  "green",
  "gray",
  "liquid-glass",
];

// 界面语言（2026-11-29 用户定案）：简体中文为默认与文案真源，en/ja/ko 走 lib/i18n 字典，
// 未翻译条目自动回退中文原文（中文即键）。清单单一属主在此，面板与 lib/i18n 只引用。
export type UiLang = "zh" | "en" | "ja" | "ko";

export const UI_LANGS: readonly { value: UiLang; label: string; htmlLang: string }[] = [
  { value: "zh", label: "简体中文", htmlLang: "zh-CN" },
  { value: "en", label: "English", htmlLang: "en" },
  { value: "ja", label: "日本語", htmlLang: "ja" },
  { value: "ko", label: "한국어", htmlLang: "ko" },
];

export function normalizeUiLang(value: unknown): UiLang {
  return UI_LANGS.some((l) => l.value === value) ? (value as UiLang) : "zh";
}

// 生成语言（2026-11-29 用户定案）：生成工件（视频提示词/分镜/剧情正文指令/智能体回答）的
// 输出语言。"follow" = 跟随界面语言；显式选择则独立。图像成稿固定英文交付（T172 合同），
// 剧情对白引语与角色卡专名保留原文。语言码与 backend/services/translation.py 同步。
export type GenLang = "follow" | UiLang;

export const GEN_LANGS: readonly { value: GenLang; label: string }[] = [
  { value: "follow", label: "跟随界面语言" },
  { value: "zh", label: "简体中文" },
  { value: "en", label: "English" },
  { value: "ja", label: "日本語" },
  { value: "ko", label: "한국어" },
];

export function normalizeGenLang(value: unknown): GenLang {
  return value === "follow" || UI_LANGS.some((l) => l.value === value)
    ? (value as GenLang)
    : "follow";
}

// 模型来源三分（2026-10-30 用户定案）：云端 API / 本机 Ollama / 本地模型文件，三者互不混称。
// 对话的 local = 本机 GGUF 导入 Ollama（与视觉大模型同款链路，不新增推理运行时）。
export type ChatModelSource = "api" | "ollama" | "local";
export type RemoteModelSource = "api" | "ollama";

export const OLLAMA_DEFAULT_BASE_URL = "http://localhost:11434/v1";

/** 地址是否指向 Ollama。只用于旧数据归类与切换来源时的默认值，不参与运行时判定。 */
export function isOllamaEndpoint(baseUrl: string): boolean {
  const value = (baseUrl || "").toLowerCase();
  return value.includes("11434") || value.includes("ollama");
}

export interface ChatModel {
  id?: string;        // 多模型列表里的唯一 id（单模型旧数据可无）
  enabled?: boolean;
  displayName?: string;
  source?: ChatModelSource; // 旧数据无此字段 ⇒ 按 baseUrl/ggufPath 推断
  apiKey: string;
  baseUrl: string;
  modelName: string;
  providerProfile?: "openai_compatible" | "claude_compatible";
  proxyMode?: ProxyMode;
  proxyUrl?: string; // 运行时解析值；不要求持久化
  /** 本地模型（GGUF）主文件路径；仅 source=local 有意义。 */
  ggufPath?: string;
  /** 本地模型视觉投影文件；仅视觉模型需要。 */
  mmprojPath?: string;
  /** 导入 Ollama 后使用的模型名（source=local 时用于重导入/展示）。 */
  ollamaName?: string;
  /**
   * **模型目录**（2026-11-29 用户定案 A 方案）：一张卡 = 一个渠道（key+url），卡内可挂多个模型。
   *
   * 为什么必须有：XD Pool 这类池子同一个 `api_key`/`url` 下有十几个模型，一模型一卡会产生
   * 一堆看不出同源关系的散卡。有了目录，卡就是「渠道」，模型是渠道内的选项。
   *
   * 🔴 **`modelName` 仍是"当前选中的那个"**，不是历史字段：对话链只读 `modelName`
   * （`ChatView` 组件的三件套），所以两处必须始终一致——`normalizeChatModelCatalog()`
   * 负责这个不变量，任何写目录的地方都要先过它。
   */
  models?: ChatModelEntry[];
}

/** 卡内模型目录的一项。`id` 是真实的模型名（发给上游的就是它）。 */
export interface ChatModelEntry {
  id: string;
  /** 可选显示名；不填就用 id。 */
  label?: string;
  /**
   * 渠道归属（M3 第二段）：同一个网关下不同渠道的模型能分组显示。
   *
   * 来源＝插件声明的 `channels_url` 由核心代读后摊出的「渠道 → 模型」。
   * **仅用于展示分组**：发给上游的永远只有 `id`，不带渠道名（上游不认识它）。
   */
  channel?: string;
  /**
   * 模型类别（2026-12-01）：号池/插件下发的类别提示。
   *
   * 有这个字段时选择器直接标出类别，不必靠名字猜；
   * 没有就按 `lib/modelKind` 的名字推断兜底。
   */
  kind?: string;
}

/**
 * 让一张卡的「目录」与「当前选中模型」保持一致（幂等，纯函数）。
 *
 * 三条规则，各有真实来源：
 * 1. 旧卡（无 `models`）⇒ 把现有 `modelName` 收成单项目录（单模型卡等价于一模型目录）；
 * 2. 目录里没有 `modelName` 但 `modelName` 非空 ⇒ **补进目录而不是丢弃**——用户正在用的模型
 *    不能在"拉一次模型列表"之后就凭空消失；
 * 3. `modelName` 为空而目录非空 ⇒ 选第一个（否则卡上"有模型却不能用"）。
 */
export function normalizeChatModelCatalog(model: ChatModel): ChatModel {
  const current = (model.modelName || "").trim();
  const raw = Array.isArray(model.models) ? model.models : [];
  const entries: ChatModelEntry[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    const id = (typeof item === "string" ? item : item?.id || "").trim();
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const label = typeof item === "string" ? "" : (item?.label || "").trim();
    // 渠道归属只用于分组展示，规范化时**保留**它（丢了就分不出组）。
    const channel = typeof item === "string" ? "" : (item?.channel || "").trim();
    const entry: ChatModelEntry = { id };
    if (label) entry.label = label;
    if (channel) entry.channel = channel;
    entries.push(entry);
  }
  if (current && !seen.has(current)) {
    entries.push({ id: current });
    seen.add(current);
  }
  const modelName = current || entries[0]?.id || "";
  return { ...model, modelName, models: entries };
}

/** 对话模型的有效来源：显式 source > ggufPath ⇒ local > Ollama 地址 ⇒ ollama > api。 */
export function chatModelSource(
  model: Pick<ChatModel, "source" | "baseUrl" | "ggufPath">,
): ChatModelSource {
  if (model.source === "local") return "local";
  if (model.source === "ollama") return "ollama";
  if (model.source === "api") return "api";
  if ((model.ggufPath || "").trim()) return "local";
  return isOllamaEndpoint(model.baseUrl) ? "ollama" : "api";
}

/** 远程模型（视觉/嵌入）的有效来源；source 缺失时按地址推断。 */
export function remoteModelSource(model: { source?: RemoteModelSource; baseUrl: string }): RemoteModelSource {
  if (model.source === "api" || model.source === "ollama") return model.source;
  return isOllamaEndpoint(model.baseUrl) ? "ollama" : "api";
}

function normalizeProviderProfile(
  value: ChatModel["providerProfile"], preserveExplicitValue: boolean,
): NonNullable<ChatModel["providerProfile"]> {
  if (preserveExplicitValue && (
    value === "claude_compatible" || value === "openai_compatible"
  )) return value;
  // Provider Profile 描述接口 wire，不描述模型家族。旧版按模型名推断会把
  // OpenAI-compatible 代理上的 Claude 错编译成 Claude wire，故一次性迁回默认档。
  return "openai_compatible";
}

// 嵌入模型（知识库 RAG 用）：OpenAI 兼容形式，可填智谱/OpenAI/Ollama 等
export type EmbeddingMode = "remote" | "local";

export interface EmbedModel {
  mode: EmbeddingMode;
  source?: RemoteModelSource; // remote 模式下区分云端 API / 本机 Ollama（两档只影响界面与默认值）
  apiKey: string;
  baseUrl: string;
  modelName: string;
  proxyMode?: ProxyMode;
  proxyUrl?: string; // 运行时解析值；不要求持久化
  /** 可选：本地嵌入模型目录；远程/Ollama 模式可留空。 */
  modelDir?: string;
  /** 可选：本地 Cross-Encoder Reranker 模型目录。 */
  rerankerDir?: string;
}

// 视觉大模型（Visual CI 用）：OpenAI 兼容形式，可填智谱/OpenAI/Ollama 等；本地模式支持 GGUF 导入 Ollama
export type VlmMode = "remote" | "local";

export interface VlmModel {
  mode: VlmMode;
  source?: RemoteModelSource; // remote 模式下区分云端 API / 本机 Ollama
  apiKey: string;
  baseUrl: string;
  modelName: string;
  proxyMode?: ProxyMode;
  proxyUrl?: string; // 运行时解析值；不要求持久化
  /** 本地 GGUF 模式：主模型文件路径（可导入 Ollama 后自动转 remote）。 */
  ggufPath?: string;
  /** 本地 GGUF 模式：视觉投影文件路径（mmproj，可自动配对）。 */
  mmprojPath?: string;
  /** 导入 Ollama 时使用的模型名。 */
  ollamaName?: string;
}

/** 视觉大模型存档（2026-11-07 用户定案「多个模型的存档 + 选一个为主」）：
 *  存档是配置的库，`vlmModel` 仍是选中档的运行时镜像（所有消费端零改动）。 */
export interface VlmPreset extends VlmModel {
  id: string;
  name: string;
}

/** 嵌入模型存档，语义同 VlmPreset：库是 embedPresets，运行读选中档镜像。 */
export interface EmbedPreset extends EmbedModel {
  id: string;
  name: string;
}

/** GBC 场景图引擎（外部工具，2026-11-06）：torch + SAM-3 不进安装包，
 *  这里只登记 gbc.exe 与两份权重目录；VLM 复用上面的「视觉大模型」。 */
export interface GbcEngine {
  exePath: string;      // gbc.exe 完整路径（自带 venv 的 console script）
  sam3Dir: string;      // SAM-3 权重目录（含 *.safetensors）
  embedDir: string;     // EmbeddingGemma 权重目录
  device: "cuda" | "cpu"; // 检测/嵌入跑在哪；显存不够（本地 VLM 同时在跑）就选 cpu
  maxTopLevel: number;  // 最多分析几个顶层物体
}

export const DEFAULT_GBC: GbcEngine = {
  exePath: "", sam3Dir: "", embedDir: "", device: "cuda", maxTopLevel: 10,
};

export interface ImageModel {
  id: string;
  displayName?: string;
  apiKey: string;
  baseUrl: string;
  modelName: string;
  supportsCustomSize?: boolean;
  proxyMode?: ProxyMode;
}

export interface VideoModel {
  id: string;
  displayName?: string;
  apiKey: string;
  baseUrl: string;
  modelName: string;
  proxyMode?: ProxyMode;
}

/**
 * 音频/音乐生成模型（2026-12-01）。
 *
 * 与 `VideoModel` 同构 —— 它们都是"给一段文字、产出一个媒体文件"，
 * 配置项完全一致。单独一个类型是为了让后续给音频加专有参数
 * （时长/音色/格式）时不必污染视频配置。
 */
export interface AudioModel {
  id: string;
  displayName?: string;
  apiKey: string;
  baseUrl: string;
  modelName: string;
  proxyMode?: ProxyMode;
  /** 音色（部分上游支持，如 `alloy` / `nova`）。留空由上游决定。 */
  voice?: string;
  /** 时长上限（秒）。留空由上游决定。 */
  maxSeconds?: number;
}

// 用户自定义的提示词风格存档：content 是整段风格模板（画风/结构/负面词，自由粘贴），
// AI 参照其组织形态来写提示词。切换器选中时 imageStyle = "preset:<id>"。
export interface StylePreset {
  id: string;
  name: string;
  content: string;
}

// 用户人设存档：可定制多个「我是谁」，按情况自由切换。name 填 {{user}} 宏，content 填 personaDescription。
// 运行时只把选中档的 name/content 透传后端（字段仍是 user_name/user_persona），后端零改。
export interface UserPersona {
  id: string;
  name: string;
  content: string;
}

// 多元数据插入预设（按作品绑定）：剧情高潮点用哪个 ComfyUI 工作流模板出图 + 可选角色 LoRA。
// 提示词由后端从高潮段生成所选 profile，运行时按 exposed 的隐藏 binding 注入原工作流字段。
// ⑥ 单角色的出图绑定：LoRA（ComfyUI 标签系用）+ 底图（gpt-image 系锁一致性用；无 LoRA 时必填）。
export interface CharacterLoraBinding {
  loraName?: string;    // 该角色的 LoRA 文件名（空=无角色 LoRA，回退风格 LoRA + 底图）
  loraWeight?: number;  // LoRA 权重（默认 0.8）
  baseImage?: string;   // 该角色底图（本地文件路径，走 local-view）；可选的一致性参考
  /** 服装键 → 该服装**完整态**底图（本地路径）。2026-11-20 用户定案：
   *  键由剧情自动归并（婚纱/常服/兔女郎…，同套只存一张），底图只存完整态，
   *  半褪/破损由视频提示词约束；可在角色配置里改名或重生成。 */
  wardrobeImages?: Record<string, string>;
}

// ⑦ 单角色的音色绑定：参考音轨（IndexTTS 系语音克隆，作品专属）
export interface CharacterVoiceBinding {
  voiceRef?: string;    // 参考音轨本地文件路径（<repo>/voices/<角色名>.wav，走 local-view）
}

/** 风格 LoRA 栈的一枚：name＝ComfyUI `models/loras` 下的相对文件名；enabled 缺省 true。 */
export interface LoraStackEntry {
  name: string;
  weight: number;
  enabled?: boolean;
}

/** 已保存的风格 LoRA 组（全局库，跨作品复用）：组只存组合，不绑定任何作品预设。 */
export interface StyleLoraGroup {
  id: string;
  name: string;
  loras: LoraStackEntry[];
}

/** 本地翻译字符统计（按服务累计；不是百度/Google 账户余额）。 */
export interface TranslateUsage {
  baidu: number;
  google: number;
}

// 2026-11-12 用户定案：按「生成能力」预配工作流模板，不再让用户每次切换单一模板。
// 图片：文生图 / 图生图 / 局部重绘 / 参考生图；视频：文生视频 / 图生视频 / 首尾帧。
// 未填的槽回落 legacy `templateId` / `videoTemplateId`，旧预设零迁移。
export type ImageTemplateMode = "text2img" | "img2img" | "inpaint" | "reference";
export type VideoTemplateMode = "text2video" | "image2video" | "firstlast";

export interface MediaInsertPreset {
  // ⑦ 三开关：剧情自动生成时按勾选类型分发（图片/视频/音频，多选）；旧预设视为 enableImage=true
  enableImage?: boolean;   // 生成图片
  enableVideo?: boolean;   // 生成视频
  enableAudio?: boolean;   // 生成音频
  templateId: string;       // 图片工作流模板 id（空=未预设，不异步出图）
  /** 按能力分组的图片模板；`text2img` 未填时回落 `templateId`。 */
  imageTemplates?: Partial<Record<ImageTemplateMode, string>>;
  loraMode?: "none" | "single" | "multi"; // 无 LoRA / 高潮角色栈或风格兜底 / 默认风格+高潮角色栈
  appearanceSource?: "worldbook" | "character_card"; // 稳定外貌取世界书角色条目或绑定角色卡
  // 2026-11-08 用户定稿：文生图=提示词+LoRA（不读底图）；图生图=底图+LoRA／云端图生图。
  // 旧预设无该字段时按改动前的隐式口径回填（见 lib/illustrationMedia.resolveIllustrationImageMode）。
  imageMode?: "text2img" | "img2img";
  // 画面人称（2026-09-20）：手选优先于后端自动判定（按锚点段）。空/未设 = 自动。
  // 第一人称 ⇒ 叙事者「我」不占画面；第三人称 ⇒ 主人公算一个主体。
  viewpoint?: "first_person" | "third_person";
  // 高潮点模式「批量生图数目」（2026-09-24）：仅高潮点模式出现，最小 1、无上限。
  // 未设/0 = 1 张（单张路径逐字不变）；≥ 锚点数 ⇒ 全出，< 锚点数 ⇒ 按判据 score 降序取前 N。
  batchImageCount?: number;
  promptProfile?: string; // 存储原样（旧数据可能是已下线的 krea2；2026-10-25 起可为 custom:<id>）；使用处经 normalizePromptProfile 归一
  // 2026-10-25 提示词模版：promptProfile 为 custom:<id> 时同时存其内置协议族；
  // 模版被删时后端按该 kind 降级内置（悬空引用防护）。
  promptProfileKind?: string;
  // 视频提示词模版 id（builtin:<kind> / custom:<hex> / 空=内置默认骨架）；
  // 按当前视频模式派发（kind 不匹配 ⇒ 后端用内置，不报错）。
  videoPromptTemplateId?: string;
  qualityPrompt?: string;   // Anima 固定质量行；空则使用后端 profile 默认值
  negativePrompt?: string;  // 独立负面提示词；仅模板暴露 negative_prompt 时注入
  latentLongEdge?: 1024 | 2048 | 4096; // 用户只定最长边；Agent 决定画幅比例
  loraName?: string;        // [兼容旧数据] 单角色 LoRA 文件名；已被 characterLoras 取代
  loraWeight?: number;      // [兼容旧数据] LoRA 权重（默认 0.8）
  characterLoras?: Record<string, CharacterLoraBinding>; // ⑥ 角色名→LoRA+底图；出图按在场角色取
  styleLora?: string;       // [兼容旧数据] 单枚兜底风格 LoRA；新预设写 styleLoras，仍镜像首枚
  styleLoraWeight?: number; // [兼容旧数据] 风格 LoRA 权重（默认 0.8）
  /** ⑥ 风格 LoRA 栈（2026-11-25）：风格 LoRA 通常成组使用；关掉的行不出标签、不参与出图。
   *  缺省时回退旧 styleLora/styleLoraWeight；空数组＝用户明确清空，不回落旧字段。 */
  styleLoras?: LoraStackEntry[];
  styleBaseImage?: string;  // ⑥ 兜底风格底图（在场角色都无底图时，gpt-image 系用）
  videoTemplateId?: string; // 视频工作流模板 id（空=不出视频，恒用图片模板）
  /** 按能力分组的视频模板；未填时回落 `videoTemplateId`。 */
  videoTemplates?: Partial<Record<VideoTemplateMode, string>>;
  smartVideo?: boolean;     // 智能模态：开=后端编排出视频分镜的画多出图后再挂视频槽，其余只出图
  /** 全局模式·参考形态：auto＝按槽级通道自动判；local＝纯 ComfyUI（视频仅图片1）；
   *  cloud＝图片阶段用场景图+角色状态图，视频图片1=本镜分镜图、图片2+=角色身份底图。 */
  referenceForm?: "auto" | "local" | "cloud";
  /** 槽级「启用 ComfyUI 模板」开关（2026-11-20）：键＝text2img/img2img/inpaint/reference/video/audio；
   *  缺省 true（沿用模板）；false ⇒ 该槽走设置里的云端模型（图片 imageModels／视频 videoModels）。 */
  slotTemplates?: Record<string, boolean>;
  // 首尾帧生成（用户定稿 2026-08-28）：图片按剧情首尾帧（首帧+尾帧）生成，视频模式随之
  // 变为 firstlast 剧情影片；关闭时视频为 climax 高潮点动作代入。旧预设按 videoMode 回填。
  firstlast?: boolean;
  /** 2026-11-09 全局模式默认分镜序列；显式 false 才回退旧整楼 firstlast 长片。 */
  shotSequence?: boolean;
  // V1.2 视频最小事实：时长与镜头运动是用户预设（不从模型输出读），映射视频模板 exposed 隐藏 binding；
  // 空值 = 模板原值（旧预设兼容，不迁移不报错）。
  videoDurationHint?: number;   // 视频时长（秒）；0/空=模板原值
  videoCamera?: "static" | "pan" | "zoom"; // 镜头运动；空=模板原值
  // V1.6/W3 转场视频时长（坑G）：短桥段不预设死值，有值才写（缺省交视频模型默认，绝不兑底正片时长）
  transitionDurationHint?: number;
  // V1.5/B1 视频模式：climax=高潮点动作代入（精简版）；firstlast=首尾帧剧情影片（七段式）。
  // [兼容旧数据] 现由 firstlast 选项推导（见上），保留字段仅为旧预设兼容。
  videoMode?: "climax" | "firstlast";
  // ⑦ 音频（IndexTTS 系）：模板 + 按角色参考音轨（每个作品专属、每角色一个）
  audioTemplateId?: string;  // 音频工作流模板 id（空=不配音）
  characterVoices?: Record<string, CharacterVoiceBinding>; // 角色名→参考音轨（音色）
}

// 液态玻璃主题（独立主题）的完整控制台配置。语义对齐 dsh-plugin-wallpaper-engine：
// glassAlpha / sidebarAlpha / contentAlpha 越大越透明；其余滑杆为直观百分比。
export type LiquidGlassWallpaperKind = "image" | "video";
export type LiquidGlassRopeForm = "mascot" | "orb";
export type LiquidGlassFit = "cover" | "contain" | "center" | "fill";

export interface LiquidGlassWallpaper {
  id: string;
  path: string;
  name: string;
  kind: LiquidGlassWallpaperKind;
  preview?: string;   // 工坊作品自带预览图（GIF/PNG），优先用作列表封面
  lowRes?: boolean;   // 只有作品预览图且分辨率过低（该作品浏览器渲染不了，只能贴预览图）
  workshopId?: string; // 创意工坊作品 id（列表/跳转用，渲染不再按它取包）
  scenePkg?: boolean;  // true=作品带 scene.pkg，可在页面内实时渲染而非只用静态预览
  /**
   * 场景包来源标识（后端 `scene_package` 的唯一入参）：`workshop:<id>` 或 `local:<绝对路径>`。
   * 与 workshopId 分开是因为本地文件夹里的 Wallpaper Engine 工程没有工坊 id，但仍能实时渲染。
   */
  sceneSource?: string;
  /**
   * 该壁纸自己的 WE 预设覆盖值（键=general.properties 里的属性名）。
   * 只存用户改过的键；没写的键由渲染器回落到工程默认值，用户在 Wallpaper Engine
   * 里的取值则由后端在首次读取时作为初值给出（见 api/userState.fetchWallpaperSceneProperties）。
   */
  preset?: Record<string, string | number | boolean>;
}

export interface LiquidGlassSettings {
  accent: string;              // 主色（按钮/滑杆/选中态/高光）
  glassColor: string;          // 玻璃基色
  glassAlpha: number;          // 玻璃透明度 0~60（越大越透）
  glassBlur: number;           // 玻璃模糊 px
  border: number;              // 玻璃边框强度 0~100
  scrim: number;               // 壁纸暗化 0~100
  glassWindow: boolean;        // 设置窗口玻璃
  sidebarGlass: boolean;       // 侧栏玻璃
  sidebarBlur: number;         // 侧栏模糊 px
  sidebarAlpha: number;        // 侧栏透明度 0~200（越大越透）
  sidebarColor: string;        // 侧栏玻璃基色
  contentAlpha: number;        // 内容面透明度 0~80（越大越透）
  contentColor: string;        // 内容面底色（空=默认深色玻璃面）
  wallpapers: LiquidGlassWallpaper[];
  activeWallpaperId: string;
  wallpaperDir: string;        // 壁纸库存放地址（扫描该文件夹生成预览，不写入其中）
  wallpaperHidden: string[];   // 壁纸库中「已隐藏」的路径（不删除源文件）
  wallpaperStoreDir: string;   // 自定义壁纸存储位置（空=后端默认；支持 ~ 表示用户主目录）
  wallpaperFit: LiquidGlassFit;
  wallpaperBlur: number;       // 壁纸模糊 px
  wallpaperBrightness: number; // 亮度 %（100=原样）
  wallpaperContrast: number;   // 对比度 %
  wallpaperSaturate: number;   // 饱和度 %
  flip: boolean;               // 水平翻转
  playbackRate: number;        // 视频倍速 0.5~2
  pauseOnHidden: boolean;      // 最小化/切标签页暂停
  pauseOnBlur: boolean;        // 窗口失焦暂停
  pauseOnBattery: boolean;     // 电池供电暂停
  wallpaperPaused: boolean;    // 用户手动暂停
  rotationEnabled: boolean;    // 自动轮换
  rotationInterval: number;    // 轮换间隔（秒）
  ropeShown: boolean;          // 显示右侧拉绳
  ropeForm: LiquidGlassRopeForm;
  ropeScale: number;           // 拉绳大小 0.5~2.5
}

export const DEFAULT_LIQUID_GLASS: LiquidGlassSettings = {
  accent: "#8fb4ff",
  glassColor: "#ffffff",
  glassAlpha: 12,
  glassBlur: 24,
  border: 35,
  scrim: 25,
  glassWindow: true,
  sidebarGlass: true,
  sidebarBlur: 24,
  sidebarAlpha: 120,
  sidebarColor: "#ffffff",
  contentAlpha: 30,
  contentColor: "#0d1524",
  wallpapers: [],
  activeWallpaperId: "",
  wallpaperDir: "",
  wallpaperHidden: [],
  wallpaperStoreDir: "",
  wallpaperFit: "cover",
  wallpaperBlur: 0,
  wallpaperBrightness: 100,
  wallpaperContrast: 100,
  wallpaperSaturate: 100,
  flip: false,
  playbackRate: 1,
  pauseOnHidden: true,
  pauseOnBlur: false,
  pauseOnBattery: false,
  wallpaperPaused: false,
  rotationEnabled: false,
  rotationInterval: 30,
  ropeShown: true,
  ropeForm: "mascot",
  ropeScale: 1,
};

const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;
const LIQUID_GLASS_FITS: readonly LiquidGlassFit[] = ["cover", "contain", "center", "fill"];
const LIQUID_GLASS_ROPE_FORMS: readonly LiquidGlassRopeForm[] = ["mascot", "orb"];

function normalizeHexColor(value: unknown, fallback: string): string {
  return typeof value === "string" && HEX_COLOR_RE.test(value) ? value : fallback;
}

function clampLiquidGlassNumber(
  value: unknown, lo: number, hi: number, fallback: number, roundInt = false,
): number {
  const n = Number(value);
  if (!Number.isFinite(n)) return fallback;
  const clamped = Math.min(hi, Math.max(lo, n));
  return roundInt ? Math.round(clamped) : clamped;
}

export function liquidGlassWallpaperKind(path: string): LiquidGlassWallpaperKind {
  return /\.(mp4|webm|mov|m4v|ogv)(?:[?#].*)?$/i.test(path) ? "video" : "image";
}

export function normalizeLiquidGlass(raw: unknown): LiquidGlassSettings {
  const o = (raw && typeof raw === "object" ? raw : {}) as Partial<LiquidGlassSettings>;
  const wallpapers: LiquidGlassWallpaper[] = [];
  const seenPaths = new Set<string>();
  for (const item of Array.isArray(o.wallpapers) ? o.wallpapers : []) {
    if (!item || typeof item !== "object") continue;
    const path = typeof item.path === "string" ? item.path.trim() : "";
    if (!path || seenPaths.has(path)) continue;
    seenPaths.add(path);
    const preview = typeof item.preview === "string" ? item.preview.trim() : "";
    // scene 实时渲染的两条线必须一起留：只有 id 没有 pkg 标记（或反之）都渲染不出来，
    // 少了这一步，重载后作品会静默退回静态预览（2026-10-23 第三刀）。
    const workshopId = typeof item.workshopId === "string" ? item.workshopId.trim() : "";
    const sceneSource = typeof item.sceneSource === "string" ? item.sceneSource.trim() : "";
    // 场景来源既可能是工坊 id，也可能是本地工程目录：只认工坊会把本地工程判成「不能实时渲染」。
    const scenePkg = item.scenePkg === true && (sceneSource !== "" || /^\d{1,20}$/.test(workshopId));
    const preset: Record<string, string | number | boolean> = {};
    if (item.preset && typeof item.preset === "object") {
      for (const [key, value] of Object.entries(item.preset)) {
        if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
          preset[key] = value;
        }
      }
    }
    wallpapers.push({
      id: typeof item.id === "string" && item.id.trim() ? item.id : crypto.randomUUID(),
      path,
      name: typeof item.name === "string" && item.name.trim()
        ? item.name.trim()
        : path.split(/[\\/]/).pop() || "壁纸",
      kind: liquidGlassWallpaperKind(path),
      ...(preview ? { preview } : {}),
      ...(item.lowRes === true ? { lowRes: true } : {}),
      ...(workshopId ? { workshopId } : {}),
      ...(sceneSource ? { sceneSource } : {}),
      ...(scenePkg ? { scenePkg: true } : {}),
      ...(Object.keys(preset).length > 0 ? { preset } : {}),
    });
  }
  // 显式空串＝用户主动「关闭壁纸」，重载后必须保持关闭；缺失/失效才回退到第一张。
  const activeId = o.activeWallpaperId === ""
    ? ""
    : wallpapers.some((w) => w.id === o.activeWallpaperId)
      ? String(o.activeWallpaperId)
      : (wallpapers[0]?.id || "");
  const hidden: string[] = [];
  const seenHidden = new Set<string>();
  for (const p of Array.isArray(o.wallpaperHidden) ? o.wallpaperHidden : []) {
    if (typeof p !== "string") continue;
    const path = p.trim();
    if (!path || seenHidden.has(path)) continue;
    seenHidden.add(path);
    hidden.push(path);
  }
  return {
    accent: normalizeHexColor(o.accent, DEFAULT_LIQUID_GLASS.accent),
    glassColor: normalizeHexColor(o.glassColor, DEFAULT_LIQUID_GLASS.glassColor),
    glassAlpha: clampLiquidGlassNumber(o.glassAlpha, 0, 60, DEFAULT_LIQUID_GLASS.glassAlpha, true),
    glassBlur: clampLiquidGlassNumber(o.glassBlur, 0, 60, DEFAULT_LIQUID_GLASS.glassBlur, true),
    border: clampLiquidGlassNumber(o.border, 0, 100, DEFAULT_LIQUID_GLASS.border, true),
    scrim: clampLiquidGlassNumber(o.scrim, 0, 100, DEFAULT_LIQUID_GLASS.scrim, true),
    glassWindow: o.glassWindow !== false,
    sidebarGlass: o.sidebarGlass !== false,
    sidebarBlur: clampLiquidGlassNumber(o.sidebarBlur, 0, 60, DEFAULT_LIQUID_GLASS.sidebarBlur, true),
    sidebarAlpha: clampLiquidGlassNumber(o.sidebarAlpha, 0, 200, DEFAULT_LIQUID_GLASS.sidebarAlpha, true),
    sidebarColor: normalizeHexColor(o.sidebarColor, DEFAULT_LIQUID_GLASS.sidebarColor),
    contentAlpha: clampLiquidGlassNumber(o.contentAlpha, 0, 80, DEFAULT_LIQUID_GLASS.contentAlpha, true),
    contentColor: o.contentColor === ""
      ? ""
      : normalizeHexColor(o.contentColor, DEFAULT_LIQUID_GLASS.contentColor),
    wallpapers,
    activeWallpaperId: activeId,
    wallpaperDir: typeof o.wallpaperDir === "string"
      ? o.wallpaperDir.trim().replace(/^"(.*)"$/, "$1").trim()
      : "",
    wallpaperHidden: hidden,
    wallpaperStoreDir: typeof o.wallpaperStoreDir === "string"
      ? o.wallpaperStoreDir.trim().replace(/^"(.*)"$/, "$1").trim()
      : "",
    wallpaperFit: LIQUID_GLASS_FITS.includes(o.wallpaperFit as LiquidGlassFit)
      ? o.wallpaperFit as LiquidGlassFit
      : DEFAULT_LIQUID_GLASS.wallpaperFit,
    wallpaperBlur: clampLiquidGlassNumber(o.wallpaperBlur, 0, 60, DEFAULT_LIQUID_GLASS.wallpaperBlur, true),
    wallpaperBrightness: clampLiquidGlassNumber(o.wallpaperBrightness, 20, 160, DEFAULT_LIQUID_GLASS.wallpaperBrightness, true),
    wallpaperContrast: clampLiquidGlassNumber(o.wallpaperContrast, 20, 160, DEFAULT_LIQUID_GLASS.wallpaperContrast, true),
    wallpaperSaturate: clampLiquidGlassNumber(o.wallpaperSaturate, 0, 200, DEFAULT_LIQUID_GLASS.wallpaperSaturate, true),
    flip: o.flip === true,
    playbackRate: clampLiquidGlassNumber(o.playbackRate, 0.5, 2, DEFAULT_LIQUID_GLASS.playbackRate),
    pauseOnHidden: o.pauseOnHidden !== false,
    pauseOnBlur: o.pauseOnBlur === true,
    pauseOnBattery: o.pauseOnBattery === true,
    wallpaperPaused: o.wallpaperPaused === true,
    rotationEnabled: o.rotationEnabled === true,
    rotationInterval: clampLiquidGlassNumber(o.rotationInterval, 10, 600, DEFAULT_LIQUID_GLASS.rotationInterval, true),
    ropeShown: o.ropeShown !== false,
    ropeForm: LIQUID_GLASS_ROPE_FORMS.includes(o.ropeForm as LiquidGlassRopeForm)
      ? o.ropeForm as LiquidGlassRopeForm
      : DEFAULT_LIQUID_GLASS.ropeForm,
    ropeScale: clampLiquidGlassNumber(o.ropeScale, 0.5, 2.5, DEFAULT_LIQUID_GLASS.ropeScale),
  };
}

export function activeLiquidGlassWallpaper(s: Settings): LiquidGlassWallpaper | null {
  return s.liquidGlass.wallpapers.find((w) => w.id === s.liquidGlass.activeWallpaperId) || null;
}

/**
 * 场景壁纸的来源标识（后端 scene 通道的唯一入参）。
 * 旧存档只有 workshopId、没有 sceneSource，按工坊口径补出来，避免升级后已应用的
 * 工坊壁纸失去实时渲染；非 scene 作品返回空串。
 */
export function liquidGlassSceneSource(w: LiquidGlassWallpaper | null | undefined): string {
  if (!w || w.scenePkg !== true) return "";
  if (w.sceneSource) return w.sceneSource;
  return w.workshopId ? `workshop:${w.workshopId}` : "";
}


/** ComfyUI 地址簿里的一台额外机台。`id` 稳定（路由引用它），`name` 只作显示。 */
export interface ComfyMachine {
  id: string;
  name: string;
  url: string;
}

/** 按模态选机：值是 `ComfyMachine.id` 或 id 数组（多机台池，2026-11-09）；
 *  缺省/空数组＝条目 0（`comfyuiUrl`）。读侧兼容旧的单字符串。 */
export interface ComfyRoute {
  image?: string | string[];
  video?: string | string[];
  audio?: string | string[];
}

export interface Settings {
  theme: Theme;
  uiLang?: UiLang; // 界面语言（zh 缺省=中文原文直出；en/ja/ko 走 lib/i18n 字典，缺失回退中文）
  genLang?: GenLang; // 生成语言（follow=跟随界面语言；控制视频提示词/分镜/正文指令/智能体回答的输出语言）
  liquidGlass: LiquidGlassSettings; // 液态玻璃独立主题的全套外观配置（其他主题忽略）
  chatModels: ChatModel[];          // 对话模型（可多个供应商）
  activeChatModelId?: string;       // 当前选中的对话模型 id
  videoDirectorModel?: string;      // 独立视频导演引用的对话模型卡 id，空串关闭
  videoDirectorProfile?: "" | "kling_4_5";
  providerProfileSemanticsVersion?: number; // v2 起只保留用户明确选择，禁止按模型名猜 wire
  embedModel: EmbedModel;  // 知识库 RAG 嵌入模型（选中存档的运行时镜像）
  embedPresets?: EmbedPreset[];   // 嵌入模型存档库
  activeEmbedPresetId?: string;   // 当前选中的嵌入存档 id
  vlmModel: VlmModel;      // 视觉大模型（Visual CI 验收用；选中存档的运行时镜像）
  vlmPresets?: VlmPreset[];       // 视觉大模型存档库
  activeVlmPresetId?: string;     // 当前选中的视觉存档 id
  gbc?: GbcEngine;         // GBC 场景图引擎（外部工具 + 模型目录）
  imageModels: ImageModel[];
  activeImageModelId?: string;
  videoModels: VideoModel[];
  activeVideoModelId?: string;
  /**
   * 音频/音乐生成模型（2026-12-01 用户要求「又新加了个 music 的选项」）。
   *
   * 与 `videoModels` 同构：对话框在「生图」与「视频」之间给它一个专用选择器。
   * 为什么单独一套而不复用：生图/视频/音频的调用协议不同
   * （音频多为 `/v1/audio/speech`），混在一个列表里没法发请求。
   */
  audioModels: AudioModel[];
  activeAudioModelId?: string;
  imageStyle?: string;  // [旧·兼容] 生图提示词风格：""(自动)/sd/gpt/banana，或 "preset:<id>" 指向自定义存档；2026-10-25 起由「提示词模版」接管（见 promptTemplateId），旧数据一次性迁移后不再写
  stylePresets?: StylePreset[];  // [旧·兼容] 用户自定义风格存档；已迁移进提示词模版（promptTemplatesMigrated 后清空）
  // 2026-10-25 提示词模版：全局选中的生图提示词模版（builtin:<kind> / custom:<hex> / 空=不启用）。
  // 选中自定义模版时其「追加指令」作为 styleTemplate 透传后端（替代旧风格存档）。
  promptTemplateId?: string;
  promptTemplatesMigrated?: boolean;  // 旧风格存档一次性迁移完成标记（失败保留旧数据下轮再试）
  workflowDir: string; // 工作流默认读取路径（后端扫描该目录及子目录的 .json）
  outputDir: string; // 仓库文件夹：作品私有产物（图片+会话记录+好感度+往事+参考图）落 <此>/<作品名>/
  characterDir: string; // 角色卡文件夹：导入的卡按「小仓库」落此目录（含卡本体+内嵌世界书/正则+对话）
  worldbookDir: string; // 世界书文件夹：独立世界书文件落此目录（Phase 2）
  presetDir: string; // 偏置预设文件夹：ST OpenAI 预设落此目录（剧情主生成；聊天室取 chatHistory 之前的头部做防拦截）
  activePresetName: string; // 当前激活的偏置预设名（空=不用预设，走内置扮演提示）
  userName: string; // [兼容旧数据] 用户人设名；已迁移进 userPersonas，运行时读选中档
  userPersona: string; // [兼容旧数据] 用户人设描述；已迁移进 userPersonas
  userPersonas?: UserPersona[]; // 用户人设多档：可定制多个「我是谁」自由切换
  activeUserPersonaId?: string; // 当前选中的用户人设 id（空=不注入用户人设）
  illustrate: boolean; // 剧情插画开关：开=高潮点自动配图（复用生图模型，能动性 D 阶段）
  promptOnlyGeneration: boolean; // 试跑：只生成提示词，**不提交 ComfyUI**（图片/视频都不出图），成稿照常上报 trace 供审查
  mediaInsert?: Record<string, MediaInsertPreset>; // 多元数据插入预设，按作品(repoId)绑定 ComfyUI 模板+LoRA
  /** 风格 LoRA 组全局库（2026-11-25）：多元数据面板保存/套用，跨作品共用。 */
  styleLoraGroups: StyleLoraGroup[];
  comfyuiPath: string; // ComfyUI 本体目录（含 main.py），用于后端启动
  comfyuiPython: string; // ComfyUI 自己的 Python；禁止使用本工具 Runtime 代替
  comfyuiUrl: string; // ComfyUI 访问地址，iframe 嵌入与 API 调用
  /** ComfyUI 额外机台（条目 0 就是 comfyuiUrl 本身，不在这里重复）。
   *  name 只是标签，**URL 才是真值**——历史/重新生成记的是 URL，改名不断历史。 */
  comfyExtra?: ComfyMachine[];
  /** 各模态用哪台机（值是 comfyExtra 的 id；省略＝跟随条目 0）。 */
  comfyRoute?: ComfyRoute;
  modelsDir: string; // ComfyUI models 目录（模型下载落盘，留空则用 comfyuiPath/models）
  hfToken: string; // HuggingFace token（下载鉴权模型用）
  civitaiToken: string; // Civitai API key（下载鉴权模型用）
  proxyUrl: string; // 联网搜索代理地址（手填兜底值；系统代理探测不到时用它）
  proxyEnabled: boolean; // 是否启用代理（关则直连外网）。由「继承全局」探测自动写回，不是用户开关
  // 2026-09-10「继承全局」升级：系统代理（WinINET/环境变量）探测结果。非空且监听时优先于 proxyUrl。
  systemProxyUrl?: string; // 探测到的系统代理地址（空=系统没配代理）
  systemProxySource?: "system" | "env" | "manual" | "none"; // 生效来源，供界面说明
  searchProvider?: SearchProvider; // 联网搜索源（默认 auto=后端按 bing-cn→ddg 回落）
  smitheryKey?: string; // Smithery MCP 市场 API Key（浏览/连接托管 MCP 服务器用）
  // 翻译工具（多功能工具 / 快捷工具共用）：百度/Google 二选一；密钥只落后端设置档，
  // localStorage 由 stripSecrets 清空。语言码与 backend/services/translation.py 同步。
  translateProvider: "baidu" | "google";
  baiduTranslateAppId: string;
  baiduTranslateKey: string;
  googleTranslateKey: string;
  translateSource: string; // auto/zh/en/ja/ko/fr/de/ru/es/pt
  translateTarget: string; // zh/en/ja/ko/fr/de/ru/es/pt
  translateDomain: string; // 百度开放平台垂直领域；空=通用
  /** 本应用内的字符用量（百度没有公开的剩余额度 API，只做本地统计 + 控制台入口）。 */
  translateUsage: TranslateUsage;
  pixivRefreshToken?: string; // pixiv refresh token（「上网素材 → pixiv 市场」搜索/下载用；OAuth 令牌已含账号身份）
  danbooruLogin?: string; // danbooru 用户名（与 API Key 配对做 Basic 鉴权；单独 key 不生效）
  danbooruApiKey?: string; // danbooru API key（可选：与用户名配对可提额；都不填=匿名搜索）
  chatBgPath?: string; // 小仓库对话背景图（本地文件路径，走 local-view 读取）
  chatBgOpacity?: number; // 对话背景透明度 0~1（默认 0.15）
  chatBgFit?: "cover" | "contain"; // 填充方式：cover 铺满裁剪 / contain 完整显示
  chatBgScale?: number; // 缩放 0.5~2（默认 1）
  chatBgPosX?: number; // 水平位置 0~100（默认 50 居中）
  chatBgPosY?: number; // 垂直位置 0~100（默认 50 居中）
  activeAgentId?: string; // 当前对话选中的 Agent 预设 id（空=内置默认行为）
  agentAccessMode?: "approval" | "full"; // 智能编造 Agent 访问标准：approval=允许后访问（默认）/ full=完全访问
  streamOutput: boolean; // 智能体回复是否按模型增量实时输出
  contextReminderTokens: number; // 累计上下文达到该估算 token 数时提醒压缩
  contextMaxTokens: number; // 每轮传给 Agent 的历史上下文估算 token 硬上限（0=无限，仍受模型窗口钳制）；上下文长度的唯一用户设置
  compactTriggerPct: number; // 历史占用达有效预算该百分比即自动压缩（LLM 摘要旧段；0=关闭；默认 80）
  selfhealAttempts: number; // 截断自愈次数上限（0=不自愈，直接报错；默认 3）
  // 2026-09-04 设置整合：智能体参数预设（温度/采样/输入输出上限）的权威来源——不再由
  // preset JSON 顶层字段决定。默认值取自 GrayWill-0.46-demiurge.json（demiurge 版基线）。
  presetSampling: PresetSampling;
  // 通用：不知道该放哪个分区的设置项
  galleryRemoveFile: boolean; // 资产库删除时默认同时删除本机图片文件
  /** 聊天室自动对话：开启后私聊打开时允许角色主动找上门（默认开）。 */
  chatRoomAutoChat?: boolean;
  /** 聊天室插入多元数据：开启后角色可在聊天里自发请求自拍图/视频（默认关）。 */
  chatRoomMediaInsert?: boolean;
  /** 聊天头像自动更新：角色生成自拍后把该图设为聊天头像（默认开；底图只作初始头像）。 */
  chatRoomAvatarUpdate?: boolean;
  /** 聊天室：预设防拦截头最多保留多少字符（默认 900）。 */
  chatGuardMaxChars: number;
  /** 聊天室：输出上限 tokens（0=跟随全局预设；>0=聊天独立上限）。 */
  chatDefaultMaxTokens: number;
  /** 输出上限语义版本：2=0 跟随全局；旧存档迁移用。 */
  chatOutputCapVersion?: number;
  /** 聊天室：同一话题最多追问次数（默认 3；0=关闭追问）。 */
  chatFollowupMax: number;
  /** 聊天室：会话窗口结束后最多重开次数（默认 2；0=关闭重开）。 */
  chatReopenMax: number;
  /** 聊天室：快照闲置多少分钟后允许主动找上门（默认 120；0=不设门槛）。 */
  chatInitiativeIdleMinutes: number;
  /** 聊天室：同一角色两次主动消息的最小间隔分钟数（默认 360；0=不设冷却）。 */
  chatInitiativeCooldownMinutes: number;
  /** 聊天室：每角色每天最多主动发起几次（默认 6；0=不限）。 */
  chatInitiativeDailyMax: number;
  /** 追问/重开频率档位。 */
  chatCadence: "quiet" | "normal" | "frequent";
  /** 最后一条消息后多久内算「正在聊」（分钟）。 */
  chatActiveWindowMinutes: number;
  /** 连续 bot 气泡上限（超过不再追问）。 */
  chatMaxBotTurns: number;
  /** 主动/追问的最低好感度。 */
  chatMinAffinity: number;
  /** 深夜安静时段开始/结束（HH:MM；空=关闭）。 */
  chatQuietStart: string;
  chatQuietEnd: string;
  /** 群聊活跃度。 */
  chatGroupActivity: "quiet" | "normal" | "lively";
}

export interface PresetSampling {
  temperature: number;            // 0~2
  topP: number;                   // 0~1
  topK: number;                   // >=1
  frequencyPenalty: number;       // -2~2
  presencePenalty: number;        // -2~2
  openaiMaxContext: number;       // 输入上下文窗口上限 tokens（>=1000）
  openaiMaxTokens: number;        // 单次输出上限 tokens（>=256），最终受 cap_min 收敛到模型上限
}

export const DEFAULT_CONTEXT_REMINDER_TOKENS = 12_000;
export const DEFAULT_CONTEXT_MAX_TOKENS = 20_000;
export const DEFAULT_COMPACT_TRIGGER_PCT = 80;
export const DEFAULT_SELFHEAL_ATTEMPTS = 3;
// 聊天室行为上限默认值（设置→聊天室可调）。
export const DEFAULT_CHAT_GUARD_MAX_CHARS = 900;
export const DEFAULT_CHAT_DEFAULT_MAX_TOKENS = 0;
export const DEFAULT_CHAT_FOLLOWUP_MAX = 3;
export const DEFAULT_CHAT_REOPEN_MAX = 2;
export const DEFAULT_CHAT_INITIATIVE_IDLE_MINUTES = 120;
export const DEFAULT_CHAT_INITIATIVE_COOLDOWN_MINUTES = 360;
export const DEFAULT_CHAT_INITIATIVE_DAILY_MAX = 6;
export const DEFAULT_CHAT_CADENCE = "normal" as const;
export const DEFAULT_CHAT_ACTIVE_WINDOW_MINUTES = 15;
export const DEFAULT_CHAT_MAX_BOT_TURNS = 5;
export const DEFAULT_CHAT_MIN_AFFINITY = 30;
export const DEFAULT_CHAT_QUIET_START = "00:30";
export const DEFAULT_CHAT_QUIET_END = "08:30";
export const DEFAULT_CHAT_GROUP_ACTIVITY = "normal" as const;

// 2026-09-04：智能体参数预设默认值 = GrayWill-0.46-demiurge.json 顶层基线。
// 用户在「设置 → 智能体 → 智能体参数预设」可改；未改走默认，与历史行为一致。
// cap_min 仍生效：openai_max_tokens=600000 落到 deepseek-v4-flash 上限 393216 钳到 393216。
export const DEFAULT_PRESET_SAMPLING: PresetSampling = {
  temperature: 1,
  topP: 0.98,
  topK: 50,
  frequencyPenalty: 0,
  presencePenalty: 0,
  openaiMaxContext: 2_000_000,
  openaiMaxTokens: 600_000,
};

export function normalizePresetSampling(raw: Partial<PresetSampling> | null | undefined): PresetSampling {
  // 钳制：参照 wire schema 的范围（min/max）。非法/缺失字段逐项回退到 GrayWill 默认。
  const n = (v: unknown, lo: number, hi: number, fallback: number, roundInt = false): number => {
    const x = Number(v);
    if (!Number.isFinite(x)) return fallback;
    const c = Math.min(hi, Math.max(lo, x));
    return roundInt ? Math.round(c) : c;
  };
  return {
    temperature: n(raw?.temperature, 0, 2, DEFAULT_PRESET_SAMPLING.temperature),
    topP: n(raw?.topP, 0, 1, DEFAULT_PRESET_SAMPLING.topP),
    topK: Math.round(n(raw?.topK, 1, Number.MAX_SAFE_INTEGER, DEFAULT_PRESET_SAMPLING.topK, true)),
    frequencyPenalty: n(raw?.frequencyPenalty, -2, 2, DEFAULT_PRESET_SAMPLING.frequencyPenalty),
    presencePenalty: n(raw?.presencePenalty, -2, 2, DEFAULT_PRESET_SAMPLING.presencePenalty),
    openaiMaxContext: Math.round(n(raw?.openaiMaxContext, 1_000, 4_000_000, DEFAULT_PRESET_SAMPLING.openaiMaxContext, true)),
    openaiMaxTokens: Math.round(n(raw?.openaiMaxTokens, 256, 4_000_000, DEFAULT_PRESET_SAMPLING.openaiMaxTokens, true)),
  };
}

export function normalizeContextBudgets(reminder: unknown, max: unknown) {
  const parsedMax = Number(max);
  // max=0 表示「无上限」（剧情模式不裁历史，全量入上下文）；其余仍钳到 [4000, 200000]。
  const safeMax = Number.isFinite(parsedMax) && parsedMax <= 0
    ? 0
    : Number.isFinite(parsedMax)
      ? Math.min(200_000, Math.max(4_000, Math.round(parsedMax)))
      : DEFAULT_CONTEXT_MAX_TOKENS;
  // 无上限时提醒值不受 max 约束，只需 >=1000；有上限时仍须低于上限 1000。
  const reminderCeil = safeMax === 0 ? Number.MAX_SAFE_INTEGER : safeMax - 1_000;
  const parsedReminder = Number(reminder);
  const safeReminder = Number.isFinite(parsedReminder)
    ? Math.min(reminderCeil, Math.max(1_000, Math.round(parsedReminder)))
    : Math.min(DEFAULT_CONTEXT_REMINDER_TOKENS, reminderCeil);
  return { reminder: safeReminder, max: safeMax };
}

/** 风格 LoRA 权重唯一清洗口径：0~2、保留两位小数，非法值回落 0.8。 */
export function normalizeLoraWeight(value: unknown, fallback = 0.8): number {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return fallback;
  return Math.round(Math.min(2, Math.max(0, parsed)) * 100) / 100;
}

/** LoRA 栈清洗：空名丢弃、同名去重（保序）、权重收敛；enabled 缺省视为启用。 */
export function normalizeLoraStack(raw: unknown): LoraStackEntry[] {
  if (!Array.isArray(raw)) return [];
  const out: LoraStackEntry[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const entry = item as Partial<LoraStackEntry>;
    const name = typeof entry.name === "string" ? entry.name.trim() : "";
    if (!name || seen.has(name)) continue;
    seen.add(name);
    out.push({
      name,
      weight: normalizeLoraWeight(entry.weight),
      ...(entry.enabled === false ? { enabled: false } : {}),
    });
  }
  return out;
}

/** 风格 LoRA 组库清洗：组名/成员都为空的不保留；id 冲突或缺失时补 UUID。 */
export function normalizeStyleLoraGroups(raw: unknown): StyleLoraGroup[] {
  if (!Array.isArray(raw)) return [];
  const out: StyleLoraGroup[] = [];
  const ids = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const entry = item as Partial<StyleLoraGroup>;
    const name = typeof entry.name === "string" ? entry.name.trim() : "";
    const loras = normalizeLoraStack(entry.loras);
    if (!name || loras.length === 0) continue;
    let id = typeof entry.id === "string" ? entry.id.trim() : "";
    if (!id || ids.has(id)) id = crypto.randomUUID();
    ids.add(id);
    out.push({ id, name, loras });
  }
  return out;
}

// Demiurge 专用 key：与源项目 ComfyUI-Wrapping-paper（同为 127.0.0.1:5173 同源、旧 key laf_settings）
// 隔离 localStorage，避免两项目串数据（源项目模型配置/密钥漏进 Demiurge）。不迁移旧 key，干净起步。
const KEY = "demiurge_settings";

// 手机默认云端嵌入（2026-10-30 用户定案）：手机上不存在「本机 Ollama」，把回环默认值摆出来
// 只会误导。默认给云端 API 空档（填地址/Key 即用）；没填可用配置时，执行请求的电脑会
// 自动回退到它自己的嵌入设置（见后端 services/embed_resolution）。
const MOBILE_DEFAULT_EMBED: EmbedModel = {
  mode: "remote", source: "api", apiKey: "", baseUrl: "", modelName: "", proxyMode: "inherit",
};

const DEFAULT: Settings = {
  theme: "system",
  uiLang: "zh",
  genLang: "follow",
  liquidGlass: DEFAULT_LIQUID_GLASS,
  chatModels: [],
  embedModel: MOBILE_PROFILE
    ? MOBILE_DEFAULT_EMBED
    : { mode: "remote", source: "ollama", apiKey: "ollama", baseUrl: OLLAMA_DEFAULT_BASE_URL, modelName: "qwen3-embedding:latest", proxyMode: "on" },
  vlmModel: { mode: "remote", source: "ollama", apiKey: "ollama", baseUrl: OLLAMA_DEFAULT_BASE_URL, modelName: "gemma4:latest", proxyMode: "on" },
  gbc: DEFAULT_GBC,
  imageModels: [],
  videoModels: [],
  audioModels: [],
  imageStyle: "",
  stylePresets: [],
  promptTemplateId: "",
  promptTemplatesMigrated: false,
  workflowDir: "",
  outputDir: "",
  characterDir: "",
  worldbookDir: "",
  presetDir: "",
  activePresetName: "",
  userName: "",
  userPersona: "",
  userPersonas: [],
  illustrate: false,
  promptOnlyGeneration: false,
  mediaInsert: {},
  styleLoraGroups: [],
  comfyuiPath: "",
  comfyuiPython: "",
  comfyuiUrl: "http://127.0.0.1:8188",
  comfyExtra: [],
  comfyRoute: {},
  modelsDir: "",
  hfToken: "",
  civitaiToken: "",
  proxyUrl: "http://127.0.0.1:7897",
  proxyEnabled: true,
  systemProxyUrl: "",
  systemProxySource: "none",
  searchProvider: "auto",
  smitheryKey: "",
  translateProvider: "baidu",
  baiduTranslateAppId: "",
  baiduTranslateKey: "",
  googleTranslateKey: "",
  translateSource: "auto",
  translateTarget: "zh",
  translateDomain: "",
  translateUsage: { baidu: 0, google: 0 },
  pixivRefreshToken: "",
  danbooruLogin: "",
  danbooruApiKey: "",
  chatBgPath: "",
  chatBgOpacity: 0.15,
  chatBgFit: "cover",
  chatBgScale: 1,
  chatBgPosX: 50,
  chatBgPosY: 50,
  streamOutput: false,
  contextReminderTokens: DEFAULT_CONTEXT_REMINDER_TOKENS,
  contextMaxTokens: DEFAULT_CONTEXT_MAX_TOKENS,
  compactTriggerPct: DEFAULT_COMPACT_TRIGGER_PCT,
  selfhealAttempts: DEFAULT_SELFHEAL_ATTEMPTS,
  presetSampling: DEFAULT_PRESET_SAMPLING,
  agentAccessMode: "approval",
  galleryRemoveFile: false,
  chatRoomAutoChat: true,
  chatRoomMediaInsert: false,
  chatRoomAvatarUpdate: true,
  chatGuardMaxChars: DEFAULT_CHAT_GUARD_MAX_CHARS,
  chatDefaultMaxTokens: DEFAULT_CHAT_DEFAULT_MAX_TOKENS,
  chatFollowupMax: DEFAULT_CHAT_FOLLOWUP_MAX,
  chatReopenMax: DEFAULT_CHAT_REOPEN_MAX,
  chatInitiativeIdleMinutes: DEFAULT_CHAT_INITIATIVE_IDLE_MINUTES,
  chatInitiativeCooldownMinutes: DEFAULT_CHAT_INITIATIVE_COOLDOWN_MINUTES,
  chatInitiativeDailyMax: DEFAULT_CHAT_INITIATIVE_DAILY_MAX,
  chatCadence: DEFAULT_CHAT_CADENCE,
  chatActiveWindowMinutes: DEFAULT_CHAT_ACTIVE_WINDOW_MINUTES,
  chatMaxBotTurns: DEFAULT_CHAT_MAX_BOT_TURNS,
  chatMinAffinity: DEFAULT_CHAT_MIN_AFFINITY,
  chatQuietStart: DEFAULT_CHAT_QUIET_START,
  chatQuietEnd: DEFAULT_CHAT_QUIET_END,
  chatGroupActivity: DEFAULT_CHAT_GROUP_ACTIVITY,
};

// 旧数据迁移：单 chatModel 字段 → chatModels 列表（向后兼容）
function normalizeEmbedModel(raw: Partial<EmbedModel>): EmbedModel {
  return {
    ...raw,
    mode: raw.mode === "local" || raw.mode === "remote"
      ? raw.mode
      : raw.modelDir?.trim() ? "local" : "remote",
    // 旧数据只有 baseUrl：按地址补来源（11434/ollama ⇒ Ollama），新数据保留用户显式选择。
    source: remoteModelSource({ source: raw.source, baseUrl: String(raw.baseUrl ?? "") }),
    proxyMode: normalizeProxyMode(raw.proxyMode),
    apiKey: String(raw.apiKey ?? ""),
    baseUrl: String(raw.baseUrl ?? ""),
    modelName: String(raw.modelName ?? ""),
  };
}

function normalizeVlmModel(raw: Partial<VlmModel>): VlmModel {
  return {
    ...raw,
    mode: raw.mode === "local" || raw.mode === "remote"
      ? raw.mode
      : (raw.ggufPath?.trim() || raw.mmprojPath?.trim()) ? "local" : "remote",
    source: remoteModelSource({ source: raw.source, baseUrl: String(raw.baseUrl ?? "") }),
    proxyMode: normalizeProxyMode(raw.proxyMode),
    apiKey: String(raw.apiKey ?? ""),
    baseUrl: String(raw.baseUrl ?? ""),
    modelName: String(raw.modelName ?? ""),
  };
}

function presetDefaultName(m: { modelName?: string; mode?: string }): string {
  const model = (m.modelName || "").trim();
  if (model) return model;
  return m.mode === "local" ? "本地模型" : "未命名模型";
}

function uniquePresetName(presets: { name: string }[], base: string): string {
  if (!presets.some((p) => p.name === base)) return base;
  let n = 2;
  while (presets.some((p) => p.name === `${base} ${n}`)) n += 1;
  return `${base} ${n}`;
}

/** 存档里的模型字段（去掉 id/name 与运行时 proxyUrl），用于镜像回单字段。 */
export function vlmPresetFields(p: VlmModel): VlmModel {
  return {
    mode: p.mode,
    source: p.source,
    apiKey: p.apiKey,
    baseUrl: p.baseUrl,
    modelName: p.modelName,
    proxyMode: p.proxyMode,
    ggufPath: p.ggufPath,
    mmprojPath: p.mmprojPath,
    ollamaName: p.ollamaName,
  };
}

export function embedPresetFields(p: EmbedModel): EmbedModel {
  return {
    mode: p.mode,
    source: p.source,
    apiKey: p.apiKey,
    baseUrl: p.baseUrl,
    modelName: p.modelName,
    proxyMode: p.proxyMode,
    modelDir: p.modelDir,
    rerankerDir: p.rerankerDir,
  };
}

function normalizeVlmPresets(
  raw: unknown, fallback: VlmModel, activeId: unknown,
): { presets: VlmPreset[]; activeId: string } {
  const list = Array.isArray(raw) ? raw : [];
  const presets: VlmPreset[] = list
    .filter((p): p is Partial<VlmPreset> => Boolean(p) && typeof p === "object")
    .map((p) => {
      const fields = normalizeVlmModel(p);
      return {
        ...fields,
        id: typeof p.id === "string" && p.id ? p.id : crypto.randomUUID(),
        name: (p.name || "").trim() || presetDefaultName(fields),
      };
    });
  if (presets.length === 0) {
    const id = crypto.randomUUID();
    return { presets: [{ ...fallback, id, name: presetDefaultName(fallback) }], activeId: id };
  }
  const active = presets.some((p) => p.id === activeId) ? String(activeId) : presets[0].id;
  // 单字段是运行时真源：旧端只改过 vlmModel 时，把选中档字段对齐过去。
  return {
    presets: presets.map((p) => (p.id === active ? { ...p, ...fallback } : p)),
    activeId: active,
  };
}

function normalizeEmbedPresets(
  raw: unknown, fallback: EmbedModel, activeId: unknown,
): { presets: EmbedPreset[]; activeId: string } {
  const list = Array.isArray(raw) ? raw : [];
  const presets: EmbedPreset[] = list
    .filter((p): p is Partial<EmbedPreset> => Boolean(p) && typeof p === "object")
    .map((p) => {
      const fields = normalizeEmbedModel(p);
      return {
        ...fields,
        id: typeof p.id === "string" && p.id ? p.id : crypto.randomUUID(),
        name: (p.name || "").trim() || presetDefaultName(fields),
      };
    });
  if (presets.length === 0) {
    const id = crypto.randomUUID();
    return { presets: [{ ...fallback, id, name: presetDefaultName(fallback) }], activeId: id };
  }
  const active = presets.some((p) => p.id === activeId) ? String(activeId) : presets[0].id;
  return {
    presets: presets.map((p) => (p.id === active ? { ...p, ...fallback } : p)),
    activeId: active,
  };
}

function migrate(s: Record<string, unknown>): Settings {
  const merged = { ...DEFAULT, ...s } as Settings & { chatModel?: ChatModel };
  const legacyCloud = merged as Settings & {
    baiduCloudApiKey?: string;
    baiduCloudSecretKey?: string;
  };
  delete legacyCloud.baiduCloudApiKey;
  delete legacyCloud.baiduCloudSecretKey;
  merged.theme = normalizeTheme(s.theme);
  merged.uiLang = normalizeUiLang(s.uiLang);
  merged.genLang = normalizeGenLang(s.genLang);
  merged.videoDirectorModel = typeof s.videoDirectorModel === "string" ? s.videoDirectorModel : undefined;
  merged.videoDirectorProfile = s.videoDirectorProfile === "kling_4_5" || s.videoDirectorProfile === ""
    ? s.videoDirectorProfile : undefined;
  merged.liquidGlass = normalizeLiquidGlass(s.liquidGlass);
  merged.styleLoraGroups = normalizeStyleLoraGroups(s.styleLoraGroups);
  merged.streamOutput = s.streamOutput === true;
  merged.agentAccessMode = s.agentAccessMode === "full" ? "full" : "approval";
  merged.searchProvider = normalizeSearchProvider(s.searchProvider);
  merged.translateProvider = s.translateProvider === "google" ? "google" : "baidu";
  merged.baiduTranslateAppId = typeof s.baiduTranslateAppId === "string" ? s.baiduTranslateAppId : "";
  merged.baiduTranslateKey = typeof s.baiduTranslateKey === "string" ? s.baiduTranslateKey : "";
  merged.googleTranslateKey = typeof s.googleTranslateKey === "string" ? s.googleTranslateKey : "";
  merged.translateSource = typeof s.translateSource === "string" && s.translateSource
    ? s.translateSource : "auto";
  merged.translateTarget = typeof s.translateTarget === "string" && s.translateTarget
    ? s.translateTarget : "zh";
  merged.translateDomain = typeof s.translateDomain === "string" ? s.translateDomain : "";
  const savedUsage = (s.translateUsage && typeof s.translateUsage === "object")
    ? s.translateUsage as Partial<TranslateUsage> : {};
  const usageNumber = (value: unknown) => {
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : 0;
  };
  merged.translateUsage = {
    baidu: usageNumber(savedUsage.baidu),
    google: usageNumber(savedUsage.google),
  };
  const savedEmbed = (s.embedModel || {}) as Partial<EmbedModel>;
  // mode/source/proxyMode 显式置回旧值：缺省要走推断（modelDir⇒local、地址⇒API/Ollama、
  // 无 proxyMode⇒继承全局），不能被 DEFAULT 里的具体值冒充「用户显式选择」。
  merged.embedModel = normalizeEmbedModel({
    ...DEFAULT.embedModel, ...savedEmbed,
    mode: savedEmbed.mode, source: savedEmbed.source, proxyMode: savedEmbed.proxyMode,
  });
  const savedVlm = (s.vlmModel || {}) as Partial<VlmModel>;
  merged.vlmModel = normalizeVlmModel({
    ...DEFAULT.vlmModel, ...savedVlm,
    mode: savedVlm.mode, source: savedVlm.source, proxyMode: savedVlm.proxyMode,
  });
  const embedPresets = normalizeEmbedPresets(s.embedPresets, merged.embedModel, s.activeEmbedPresetId);
  merged.embedPresets = embedPresets.presets;
  merged.activeEmbedPresetId = embedPresets.activeId;
  const vlmPresets = normalizeVlmPresets(s.vlmPresets, merged.vlmModel, s.activeVlmPresetId);
  merged.vlmPresets = vlmPresets.presets;
  merged.activeVlmPresetId = vlmPresets.activeId;
  const savedGbc = (s.gbc || {}) as Partial<GbcEngine>;
  const parsedTopLevel = Number(savedGbc.maxTopLevel);
  merged.gbc = {
    ...DEFAULT_GBC,
    ...savedGbc,
    device: savedGbc.device === "cpu" ? "cpu" : "cuda",
    maxTopLevel: Number.isFinite(parsedTopLevel)
      ? Math.min(20, Math.max(1, Math.round(parsedTopLevel)))
      : DEFAULT_GBC.maxTopLevel,
  };
  const contextBudgets = normalizeContextBudgets(
    s.contextReminderTokens,
    s.contextMaxTokens,
  );
  merged.contextReminderTokens = contextBudgets.reminder;
  merged.contextMaxTokens = contextBudgets.max;
  // 2026-09-11 上下文 token 化：条数设置（contextCount/旧 historyPerRole）废弃移除，
  // 上下文长度由 token 预算唯一决定；新增压缩触发百分比。
  delete (merged as unknown as Record<string, unknown>).contextCount;
  delete (merged as unknown as Record<string, unknown>).historyPerRole;
  const parsedCompact = Number(s.compactTriggerPct);
  merged.compactTriggerPct = Number.isFinite(parsedCompact)
    ? Math.min(100, Math.max(0, Math.round(parsedCompact)))
    : DEFAULT_COMPACT_TRIGGER_PCT;
  const parsedSelfheal = Number(s.selfhealAttempts);
  merged.selfhealAttempts = Number.isFinite(parsedSelfheal)
    ? Math.min(5, Math.max(0, Math.round(parsedSelfheal)))
    : DEFAULT_SELFHEAL_ATTEMPTS;
  // 聊天室行为上限：旧 settings 缺字段回默认；非法值 clamp，避免 0/负数写出奇怪行为。
  const chatInt = (value: unknown, lo: number, hi: number, fallback: number) => {
    const parsed = Number(value);
    return Number.isFinite(parsed)
      ? Math.min(hi, Math.max(lo, Math.round(parsed)))
      : fallback;
  };
  const chatEnum = <T extends string>(value: unknown, allowed: readonly T[], fallback: T): T => {
    const raw = String(value ?? "").trim().toLowerCase();
    return (allowed as readonly string[]).includes(raw) ? raw as T : fallback;
  };
  const chatTime = (value: unknown, fallback: string) => {
    if (value === undefined || value === null) return fallback;
    const raw = String(value).trim();
    if (!raw) return "";
    return /^([01]\d|2[0-3]):[0-5]\d$/.test(raw) ? raw : fallback;
  };
  merged.chatGuardMaxChars = chatInt(
    s.chatGuardMaxChars, 0, 5_000, DEFAULT_CHAT_GUARD_MAX_CHARS,
  );
  // 语义版本 2：0=跟随全局预设，>0=聊天独立上限；旧存档里的 1200 兜底值迁移为 0。
  const chatOutputVersion = Number(s.chatOutputCapVersion);
  merged.chatDefaultMaxTokens = chatOutputVersion >= 2
    ? chatInt(s.chatDefaultMaxTokens, 0, 131_072, DEFAULT_CHAT_DEFAULT_MAX_TOKENS)
    : DEFAULT_CHAT_DEFAULT_MAX_TOKENS;
  merged.chatOutputCapVersion = 2;
  merged.chatFollowupMax = chatInt(s.chatFollowupMax, 0, 10, DEFAULT_CHAT_FOLLOWUP_MAX);
  merged.chatReopenMax = chatInt(s.chatReopenMax, 0, 10, DEFAULT_CHAT_REOPEN_MAX);
  merged.chatInitiativeIdleMinutes = chatInt(
    s.chatInitiativeIdleMinutes, 0, 10_080, DEFAULT_CHAT_INITIATIVE_IDLE_MINUTES,
  );
  merged.chatInitiativeCooldownMinutes = chatInt(
    s.chatInitiativeCooldownMinutes, 0, 10_080, DEFAULT_CHAT_INITIATIVE_COOLDOWN_MINUTES,
  );
  merged.chatInitiativeDailyMax = chatInt(
    s.chatInitiativeDailyMax, 0, 100, DEFAULT_CHAT_INITIATIVE_DAILY_MAX,
  );
  merged.chatCadence = chatEnum(
    s.chatCadence, ["quiet", "normal", "frequent"] as const, DEFAULT_CHAT_CADENCE,
  );
  merged.chatActiveWindowMinutes = chatInt(
    s.chatActiveWindowMinutes, 0, 1_440, DEFAULT_CHAT_ACTIVE_WINDOW_MINUTES,
  );
  merged.chatMaxBotTurns = chatInt(
    s.chatMaxBotTurns, 1, 50, DEFAULT_CHAT_MAX_BOT_TURNS,
  );
  merged.chatMinAffinity = chatInt(
    s.chatMinAffinity, -100, 100, DEFAULT_CHAT_MIN_AFFINITY,
  );
  merged.chatQuietStart = chatTime(s.chatQuietStart, DEFAULT_CHAT_QUIET_START);
  merged.chatQuietEnd = chatTime(s.chatQuietEnd, DEFAULT_CHAT_QUIET_END);
  merged.chatGroupActivity = chatEnum(
    s.chatGroupActivity, ["quiet", "normal", "lively"] as const, DEFAULT_CHAT_GROUP_ACTIVITY,
  );
  // 2026-09-04：旧 settings 缺 presetSampling → 逐字段 normalize，缺/非法回退 GrayWill 默认。
  merged.presetSampling = normalizePresetSampling(s.presetSampling as Partial<PresetSampling> | undefined);
  if ((!merged.chatModels || merged.chatModels.length === 0) && merged.chatModel) {
    const old = merged.chatModel;
    if (old.baseUrl || old.modelName || old.apiKey) {
      const id = crypto.randomUUID();
      merged.chatModels = [{ ...old, id }];
      merged.activeChatModelId = id;
    }
  }
  const preserveProviderProfile = Number(s.providerProfileSemanticsVersion) >= 2;
  // 给缺 id 的对话模型补 id；旧版曾按模型名自动写 profile，v2 一次性迁回 OpenAI wire。
  merged.chatModels = (merged.chatModels || []).map((m) => normalizeChatModelCatalog({
    ...m, id: m.id || crypto.randomUUID(), proxyMode: normalizeProxyMode(m.proxyMode),
    providerProfile: normalizeProviderProfile(m.providerProfile, preserveProviderProfile),
    source: chatModelSource(m),
  }));
  merged.providerProfileSemanticsVersion = 2;
  merged.imageModels = (merged.imageModels || []).map((m) => ({
    ...m, proxyMode: normalizeProxyMode(m.proxyMode),
  }));
  merged.videoModels = (merged.videoModels || []).map((m) => ({
    ...m, proxyMode: normalizeProxyMode(m.proxyMode),
  }));
  // 音频模型（2026-12-01 新增）：老数据没有这个字段，`|| []` 兜住。
  merged.audioModels = (merged.audioModels || []).map((m) => ({
    ...m, id: m.id || crypto.randomUUID(),
    proxyMode: normalizeProxyMode(m.proxyMode),
  }));
  delete merged.chatModel;
  // 用户人设：旧单值(userName/userPersona) → 迁进 userPersonas[0] 并设为选中
  merged.userPersonas = (merged.userPersonas || []).map((p) =>
    p.id ? p : { ...p, id: crypto.randomUUID() },
  );
  if (merged.userPersonas.length === 0 && (merged.userName?.trim() || merged.userPersona?.trim())) {
    const id = crypto.randomUUID();
    merged.userPersonas = [{ id, name: merged.userName || "", content: merged.userPersona || "" }];
    merged.activeUserPersonaId = id;
  }
  return merged;
}

export function normalizeTheme(value: unknown): Theme {
  // 旧白天主题就是现在的米黄护眼方案；旧暗色归入夜间方案。
  if (value === "light") return "eye-care";
  if (value === "dark") return "night";
  if (value === "system" || MANUAL_THEMES.includes(value as ManualTheme)) return value as Theme;
  return DEFAULT.theme;
}

// localStorage 持久化剥离密钥（2026-10-24 XSS→密钥链加固）：localStorage 可被任意同源
// 脚本/扩展读取，且与「密钥只落后端 user_state.json」的架构合同漂移。写盘前清空全部
// 密钥/令牌字段（与 exportSettings(keepKeys=false) 同一张清单，改字段两边同步）；
// 内存里的 settings 不受影响（编辑/回传后端照常用真值），密钥真源在后端，启动水合回填。
export function stripSecrets(s: Settings): Settings {
  const out: Settings = JSON.parse(JSON.stringify(s));
  out.chatModels = (out.chatModels || []).map((m) => ({ ...m, apiKey: "" }));
  out.imageModels = (out.imageModels || []).map((m) => ({ ...m, apiKey: "" }));
  out.videoModels = (out.videoModels || []).map((m) => ({ ...m, apiKey: "" }));
  out.audioModels = (out.audioModels || []).map((m) => ({ ...m, apiKey: "" }));
  out.embedModel = { ...out.embedModel, apiKey: "" };
  out.vlmModel = { ...out.vlmModel, apiKey: "" };
  out.embedPresets = (out.embedPresets || []).map((p) => ({ ...p, apiKey: "" }));
  out.vlmPresets = (out.vlmPresets || []).map((p) => ({ ...p, apiKey: "" }));
  out.hfToken = "";
  out.civitaiToken = "";
  out.smitheryKey = "";
  out.baiduTranslateKey = "";
  out.googleTranslateKey = "";
  out.pixivRefreshToken = "";
  out.danbooruLogin = "";
  out.danbooruApiKey = "";
  return out;
}

// persist/load 的 Storage 参数是测试注入缝：jsdom 30 的 localStorage 在 Node 25 下不可用
// （Node 内置桩遮蔽，见 ARCHITECTURE 条 51），测试注入 MemoryStorage——lastSelection.ts 同款惯例。
function persist(s: Settings, storage: Storage = window.localStorage): void {
  storage.setItem(KEY, JSON.stringify(stripSecrets(s)));
}

/** 读 localStorage 存档并顺带清洗旧密钥存量（useSettings 初始化用；导出供回归测试）。 */
export function loadPersistedSettings(storage: Storage = window.localStorage): Settings {
  try {
    const migrated = migrate(JSON.parse(storage.getItem(KEY) || "{}"));
    // 一次性清洗：旧版本写进 localStorage 的完整 settings（含密钥）读入后立刻
    // 用剥离版覆写，之后所有写入路径都经 persist，密钥不再回潮。
    const cleaned = stripSecrets(migrated);
    storage.setItem(KEY, JSON.stringify(cleaned));
    return cleaned;
  } catch {
    return migrate({});
  }
}

// 取当前选中的对话模型（无选中则取第一个，再无则空配置）
export function activeChatModel(s: Settings): ChatModel {
  const model = (
    s.chatModels.find((m) => m.id === s.activeChatModelId) ||
    s.chatModels[0] ||
    { apiKey: "", baseUrl: "", modelName: "", proxyMode: "inherit" }
  );
  // 本地/Ollama 卡兜底到本机 Ollama：旧卡可能只存了模型名，没存地址。
  const isLocalServer = model.source === "ollama" || model.source === "local";
  const baseUrl = isLocalServer ? (model.baseUrl || OLLAMA_DEFAULT_BASE_URL) : model.baseUrl;
  return {
    ...model,
    baseUrl,
    apiKey: model.apiKey || (isLocalServer ? "ollama" : ""),
    // 回环端点必须直连（与视觉/嵌入同一口径）：全局代理不应接管 127.0.0.1 的 Ollama。
    proxyUrl: resolveEndpointProxy(baseUrl, model.proxyMode, globalProxyAddress(s), s.proxyEnabled),
  };
}

export function resolvedEmbedModel(s: Settings): EmbedModel {
  return {
    ...s.embedModel,
    proxyUrl: resolveEndpointProxy(
      s.embedModel.baseUrl, s.embedModel.proxyMode, globalProxyAddress(s), s.proxyEnabled,
    ),
  };
}

/** 视觉大模型（VLM）→ 图像描述/反推用的 Chat 形态（2026-10-18）。
 *  与 useChatSession 的 Visual CI 取值同源：local(gguf) 走 ollamaName，remote 走 baseUrl+modelName。
 *  ⚠ 图像描述/反推必须用视觉模型，不能用普通对话模型（云对话模型普遍拒识图，
 *    用户实测「素材生成视觉描述后仍空」的根绪就在此）。未配置返回 null。 */
export function activeVlmChat(
  s: Settings,
): { baseUrl: string; apiKey: string; modelName: string; proxyUrl?: string } | null {
  const vlm = s.vlmModel;
  if (!vlm) return null;
  if (vlm.mode === "local") {
    if (!vlm.ollamaName) return null;
    return { baseUrl: "http://localhost:11434/v1", apiKey: "ollama", modelName: vlm.ollamaName, proxyUrl: "" };
  }
  if (!vlm.baseUrl || !vlm.modelName) return null;
  return {
    baseUrl: vlm.baseUrl,
    apiKey: vlm.apiKey || "",
    modelName: vlm.modelName,
    // 回环端点（本地 Ollama 127.0.0.1）必须直连、不走全局代理，否则 describe 502
    //（resolveEndpointProxy 对 loopback 返空；resolveModelProxy 不豁免回环，不能用）。
    proxyUrl: resolveEndpointProxy(vlm.baseUrl, vlm.proxyMode, globalProxyAddress(s), s.proxyEnabled),
  };
}

/** activeVlmChat 返 null 时，给出「为什么不能用」的精准提示（2026-10-18：用户配了本地 GGUF
 *  却报「未配置视觉大模型」，根因是本地模式没走完「导入到 Ollama＋保存」）。 */
export function vlmGapMessage(s: Settings): string {
  const v = s.vlmModel;
  if (!v) return "未配置视觉大模型：请到「设置 → 模型」配置「视觉大模型（VLM）」。";
  if (v.mode === "local") {
    if (!v.ggufPath) return "本地视觉模型还没选 GGUF 文件：请到「设置 → 模型 → 视觉大模型」填写本地模型路径。";
    if (!v.ollamaName) {
      return "本地视觉模型（GGUF）还没导入 Ollama：请在「设置 → 模型 → 视觉大模型」点「导入到 Ollama」，"
        + "或直接切到「API / Ollama」模式、模型名填 Ollama 里已有的名字后保存。";
    }
    return "本地视觉模型已导入但不可用：请确认 Ollama 已启动、且导入的模型名正确。";
  }
  if (!v.baseUrl || !v.modelName) {
    return "未配置视觉大模型：请到「设置 → 模型 → 视觉大模型（VLM）」填写接口地址与模型名。";
  }
  return "视觉大模型不可用：请检查接口地址 / 模型名是否正确。";
}

// ── 视觉 / 嵌入模型存档（2026-11-07）：选一个为主，其余是库 ──
// 写入口径只有一条：改字段 = 改「单字段镜像 + 选中档」，切换档 = 把该档字段灌进单字段。
// 消费端（activeVlmChat / resolvedEmbedModel / GBC / RAG）继续只读单字段，零改动。

export function vlmPresetName(p: VlmPreset): string {
  return (p.name || "").trim() || presetDefaultName(p);
}

export function embedPresetName(p: EmbedPreset): string {
  return (p.name || "").trim() || presetDefaultName(p);
}

export function activeVlmPreset(s: Settings): VlmPreset | null {
  const presets = s.vlmPresets || [];
  return presets.find((p) => p.id === s.activeVlmPresetId) || presets[0] || null;
}

export function activeEmbedPreset(s: Settings): EmbedPreset | null {
  const presets = s.embedPresets || [];
  return presets.find((p) => p.id === s.activeEmbedPresetId) || presets[0] || null;
}

export function withVlmPatch(s: Settings, patch: Partial<VlmModel>): Settings {
  return {
    ...s,
    vlmModel: { ...s.vlmModel, ...patch },
    vlmPresets: (s.vlmPresets || []).map((p) =>
      p.id === s.activeVlmPresetId ? { ...p, ...patch } : p),
  };
}

export function withEmbedPatch(s: Settings, patch: Partial<EmbedModel>): Settings {
  return {
    ...s,
    embedModel: { ...s.embedModel, ...patch },
    embedPresets: (s.embedPresets || []).map((p) =>
      p.id === s.activeEmbedPresetId ? { ...p, ...patch } : p),
  };
}

export function selectVlmPreset(s: Settings, id: string): Settings {
  const preset = (s.vlmPresets || []).find((p) => p.id === id);
  if (!preset) return s;
  return { ...s, activeVlmPresetId: id, vlmModel: vlmPresetFields(preset) };
}

export function selectEmbedPreset(s: Settings, id: string): Settings {
  const preset = (s.embedPresets || []).find((p) => p.id === id);
  if (!preset) return s;
  return { ...s, activeEmbedPresetId: id, embedModel: embedPresetFields(preset) };
}

export function addVlmPreset(s: Settings): Settings {
  const presets = s.vlmPresets || [];
  const preset: VlmPreset = {
    ...vlmPresetFields(s.vlmModel),
    id: crypto.randomUUID(),
    name: uniquePresetName(presets, "新存档"),
  };
  return {
    ...s,
    vlmPresets: [...presets, preset],
    activeVlmPresetId: preset.id,
    vlmModel: vlmPresetFields(preset),
  };
}

export function addEmbedPreset(s: Settings): Settings {
  const presets = s.embedPresets || [];
  const preset: EmbedPreset = {
    ...embedPresetFields(s.embedModel),
    id: crypto.randomUUID(),
    name: uniquePresetName(presets, "新存档"),
  };
  return {
    ...s,
    embedPresets: [...presets, preset],
    activeEmbedPresetId: preset.id,
    embedModel: embedPresetFields(preset),
  };
}

export function removeVlmPreset(s: Settings, id: string): Settings {
  const presets = s.vlmPresets || [];
  if (presets.length <= 1) return s; // 至少留一档：删空 = 没有「为主」的配置
  const next = presets.filter((p) => p.id !== id);
  if (id !== s.activeVlmPresetId) return { ...s, vlmPresets: next };
  const fallback = next[0];
  return {
    ...s,
    vlmPresets: next,
    activeVlmPresetId: fallback.id,
    vlmModel: vlmPresetFields(fallback),
  };
}

export function removeEmbedPreset(s: Settings, id: string): Settings {
  const presets = s.embedPresets || [];
  if (presets.length <= 1) return s;
  const next = presets.filter((p) => p.id !== id);
  if (id !== s.activeEmbedPresetId) return { ...s, embedPresets: next };
  const fallback = next[0];
  return {
    ...s,
    embedPresets: next,
    activeEmbedPresetId: fallback.id,
    embedModel: embedPresetFields(fallback),
  };
}

export function renameVlmPreset(s: Settings, id: string, name: string): Settings {
  return {
    ...s,
    vlmPresets: (s.vlmPresets || []).map((p) => (p.id === id ? { ...p, name } : p)),
  };
}

export function renameEmbedPreset(s: Settings, id: string, name: string): Settings {
  return {
    ...s,
    embedPresets: (s.embedPresets || []).map((p) => (p.id === id ? { ...p, name } : p)),
  };
}

export function modelDisplayName(model: { displayName?: string; modelName: string }): string {
  return model.displayName?.trim() || model.modelName.trim() || "未命名模型";
}

// 取当前选中的用户人设（无选中或已删则返回空档，即不注入用户人设）。
export function activeUserPersona(s: Settings): UserPersona {
  const empty = { id: "", name: "", content: "" };
  return (s.userPersonas || []).find((p) => p.id === s.activeUserPersonaId) || empty;
}

export function resolveTheme(theme: Theme, prefersDark: boolean): ManualTheme {
  if (theme !== "system") return theme;
  return prefersDark ? "night" : "bright";
}

// 液态玻璃主题把聊天背景升格为全应用壁纸；默认 15% 透明度会失去壁纸存在感，
// 故加一个可见度下限（仍随原滑杆单调变化）。
export function chatBgRenderOpacity(theme: Theme, opacity: number): number {
  if (theme !== "liquid-glass") return opacity;
  return Math.min(1, 0.55 + opacity * 0.45);
}

export function applyTheme(theme: Theme) {
  const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = resolveTheme(theme, prefersDark);
}

// 把 /proxy-status 的探测结果折叠进 settings（2026-09-10「继承全局」升级）：
// - proxyEnabled ← 是否探到可用代理（自动写回，不是用户开关）
// - systemProxyUrl ← 生效的系统/环境变量代理地址（仅当它真的可用时记录，否则留空，
//   由 effectiveGlobalProxyUrl 回退到手填 proxyUrl）
// 三个字段都没变化时返回原对象，避免无谓重渲染与回写。
export function withProxyStatus(p: Settings, st: ProxyStatus): Settings {
  const systemUrl = (st.source === "system" || st.source === "env") ? (st.address || "") : "";
  const nextSource = (st.source || "none") as Settings["systemProxySource"];
  if (p.proxyEnabled === st.listening
    && p.systemProxyUrl === systemUrl
    && p.systemProxySource === nextSource) {
    return p;
  }
  return { ...p, proxyEnabled: st.listening, systemProxyUrl: systemUrl, systemProxySource: nextSource };
}

export function useSettings() {
  const [settings, setSettings] = useState<Settings>(loadPersistedSettings);
  const [hydrated, setHydrated] = useState(false); // 后端为准：回填完成前不回写后端

  // 启动时拉后端存档，有则以后端为准覆盖本地（跨浏览器/换机恢复）。
  // 联机同库开着却连不上电脑时：保持「未水合」——界面跑本机缓存，但绝不把这份快照
  // 回写电脑（后端 set_state 整体替换 repos/settings）。电脑回来后由 MobileOnlineWatch
  // 广播 USER_STATE_RECONNECT_EVENT，这里重新水合一次。
  // 联机时模型设置归手机：电脑快照只提供非模型设置，再用手机本机模型覆盖其上
  //（手机没配过的字段继续跟电脑，见 lib/mobileModelSettings）。
  useEffect(() => {
    let alive = true;
    const hydrate = async () => {
      const remote = await remoteActiveOnce();
      if (!alive) return;
      try {
        const s = await getUserState();
        if (!alive) return;
        let hydrated: Settings | null = null;
        if (s.settings) {
          let migrated = migrate(s.settings as unknown as Record<string, unknown>);
          if (remote) {
            // 本机端点取不到（旧壳/本机后端离线）按「手机还没有自己的模型」处理：沿用电脑那份
            const local = await loadMobileLocalModels().catch(() => null);
            if (!alive) return;
            migrated = overlayModelSettings(migrated, local?.models ?? null);
          }
          hydrated = migrated;
          setSettings(migrated);
          persist(migrated); // localStorage 不落密钥（剥离见 stripSecrets）
        }
        // 分流保存开关与基线：联机才把模型字段另存手机本机（基线＝本次水合呈现的模型）
        markRemoteModelSync(remote, hydrated);
        clearUserStateFallback();
        setHydrated(true);
      } catch {
        if (!alive) return;
        if (remote) { markUserStateFallback(); return; } // 电脑的真值还没拿到，禁止回写
        setHydrated(true); // 电脑端/手机本机模式：后端离线沿用 localStorage（原行为）
      }
      // 启动时快速探测（不做出网验证，避免每次开机等网络超时）；完整验证在设置里手动触发。
      fetchProxyStatus()
        .then((st) => { if (alive) setSettings((p) => withProxyStatus(p, st)); })
        .catch(() => { /* 后端离线保持现值 */ });
    };
    void hydrate();
    const onReconnect = () => { void hydrate(); };
    window.addEventListener(USER_STATE_RECONNECT_EVENT, onReconnect);
    return () => {
      alive = false;
      window.removeEventListener(USER_STATE_RECONNECT_EVENT, onReconnect);
    };
  }, []);

  useEffect(() => {
    persist(settings); // localStorage 不落密钥（剥离见 stripSecrets）；密钥真源在后端 user_state.json
    applyTheme(settings.theme);
    if (hydrated) pushSettings(settings); // 回填完成后，本地变更（及升级时的本地存量）镜像到后端
  }, [settings, hydrated]);

  // 跟随系统时，监听系统主题变化
  useEffect(() => {
    if (settings.theme !== "system") return;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const handler = () => applyTheme("system");
    mq.addEventListener("change", handler);
    return () => mq.removeEventListener("change", handler);
  }, [settings.theme]);

  const update = (patch: Partial<Settings>) => setSettings((p) => ({ ...p, ...patch }));
  const updateLiquidGlass = (patch: Partial<LiquidGlassSettings>) =>
    setSettings((p) => ({ ...p, liquidGlass: { ...p.liquidGlass, ...patch } }));

  // 继承全局的实时检测（2026-09-10 升级）：后端先读**系统代理**（WinINET/环境变量）、
  // 再回退手填地址，TCP 探活后返回生效值。结果经 withProxyStatus 写回
  // proxyEnabled / systemProxyUrl；opts.search=true 时额外真跑一次搜索（设置页手动触发）。
  const refreshProxyStatus = async (opts: { search?: boolean } = {}) => {
    try {
      const st = await fetchProxyStatus(opts);
      setSettings((p) => withProxyStatus(p, st));
      return st;
    } catch {
      return null; // 后端离线保持现值
    }
  };

  const addImageModel = () =>
    setSettings((p) => ({
      ...p,
      imageModels: [
        ...p.imageModels,
        { id: crypto.randomUUID(), apiKey: "", baseUrl: "", modelName: "新模型", proxyMode: "inherit" },
      ],
    }));

  const updateImageModel = (id: string, patch: Partial<ImageModel>) =>
    setSettings((p) => ({
      ...p,
      imageModels: p.imageModels.map((m) => (m.id === id ? { ...m, ...patch } : m)),
    }));

  const removeImageModel = (id: string) =>
    setSettings((p) => ({
      ...p,
      imageModels: p.imageModels.filter((m) => m.id !== id),
      activeImageModelId: p.activeImageModelId === id ? undefined : p.activeImageModelId,
    }));

  const addStylePreset = (name: string, content: string): string => {
    const id = crypto.randomUUID();
    setSettings((p) => ({ ...p, stylePresets: [...(p.stylePresets || []), { id, name, content }] }));
    return id;
  };

  const updateStylePreset = (id: string, patch: Partial<StylePreset>) =>
    setSettings((p) => ({
      ...p,
      stylePresets: (p.stylePresets || []).map((s) => (s.id === id ? { ...s, ...patch } : s)),
    }));

  const removeStylePreset = (id: string) =>
    setSettings((p) => ({
      ...p,
      stylePresets: (p.stylePresets || []).filter((s) => s.id !== id),
      imageStyle: p.imageStyle === `preset:${id}` ? "" : p.imageStyle,  // 删掉正选中的存档 → 回退自动
    }));

  return {
    settings, update, updateLiquidGlass, addImageModel, updateImageModel, removeImageModel,
    addStylePreset, updateStylePreset, removeStylePreset, refreshProxyStatus,
  };
}

// 导出设置为 JSON。keepKeys=false 时清空所有密钥/令牌字段（模型 apiKey、下载令牌等），
// 只留结构与非敏感配置，便于分享/迁移不泄露凭证。
// ⚠ 密钥字段清单单一属主＝stripSecrets（localStorage 持久化同用），不得另抄一份。
export function exportSettings(s: Settings, keepKeys: boolean): string {
  if (!keepKeys) {
    return JSON.stringify(stripSecrets(s), null, 2);
  }
  return JSON.stringify(s, null, 2);
}

// 从导出的 JSON 文本回填设置。走 migrate 做校验+旧字段迁移+补默认，非法 JSON 抛错。
export function importSettings(json: string): Settings {
  const parsed = JSON.parse(json);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("不是有效的设置 JSON");
  }
  return migrate(parsed as Record<string, unknown>);
}

// 从 imageStyle 取选中存档的 content（内置风格返回空串）。供生图链路透传给后端。
// ⚠ 2026-10-25 起「提示词模版」接管：新链路用 lib/promptTemplates.promptTemplateInstructions
//   （选中自定义模版的追加段）；本函数仅保留给旧数据/回归对照，不再有新调用点。
export function activeStyleTemplate(s: Settings): string {
  const v = s.imageStyle || "";
  if (!v.startsWith("preset:")) return "";
  const id = v.slice("preset:".length);
  return (s.stylePresets || []).find((p) => p.id === id)?.content || "";
}

/** 全局模式参考形态 → 请求字段值：只有显式选 local/cloud 才透传；
 *  auto/未设 ⇒ 空串，由后端按槽级通道判定并在回执里报 form + source。 */
export function referenceFormOverrideOf(
  preset?: { referenceForm?: "auto" | "local" | "cloud" } | null,
): "" | "local" | "cloud" {
  const form = preset?.referenceForm;
  return form === "local" || form === "cloud" ? form : "";
}

/** 槽级「启用模板」→ 请求用的**禁用槽列表**（2026-11-20）：只列显式关闭的槽，
 *  缺省（未出现）＝启用模板；后端据此决定该槽走 ComfyUI 还是云端模型。 */
export function templateDisabledSlotsOf(
  preset?: { slotTemplates?: Record<string, boolean> } | null,
): string[] {
  const map = preset?.slotTemplates || {};
  return Object.keys(map).filter((key) => map[key] === false);
}
