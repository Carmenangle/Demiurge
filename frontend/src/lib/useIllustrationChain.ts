// 自动插画/视频提交链（T2.2-A 从 lib/useChatSession.ts 外移）。
//
// ▍搬移原则：只搬收口 —— 本文件 submitIllustration 函数体与搬移前**逐字一致**（同层级、零去缩进）；
//   需要的 hook 闭包符号一律以**同名 deps** 解构注入（settings/templates/repo/threadId/cardNames/
//   promptProfile/characterBaseImages/chat/modelProxies/effectivePersona/messagesRef/setMessages/
//   pollResult/discardFailedIllustration，共 14 名）⇒「行为面 = 搬移前」由「逐字搬移锁 + 直断言行为网」
//   两件互补证据承担（useIllustrationChain.test.tsx）。
//
// ▍红线（防「顺手统一」，改动即破行为面）
//   ① 编译链判据逐字保留：manual **必须重编译**（storedProfileUsable 含 `source !== "manual"`）；
//      编译失败禁止把中文帧描述原文提交给 ComfyUI（compileFramePrompt 显式 throw）；
//   ② pollResult 7 参接线逐字保留：主槽 `useVideo ? "video" : "image"` + baseSlotRef（视频 derived_from）；
//   ③ 认领重试（自动路径两轮 + saveSnapshot 刷新）的次数与顺序逐字保留；首尾帧提交失败
//      不自动重提、不无 ID 中断（P6.1），仅已确认 prompt_id 的 stalled 自愈带 ID 中断并重提一次；
//      `IllustrationSubmit` 参数合同留在 useChatSession.ts（跨层契约，勿迁）。

import { useRef, type Dispatch, type MutableRefObject, type SetStateAction } from "react";
import type { AiImageRegeneration, ChatMessage, RegenerationSnapshot } from "../types/chat";
import type { Repo } from "../stores/repos";
import type { useSettings } from "../stores/settings";
import { activeUserPersona } from "../stores/settings";
import type { Template } from "../api/workflows";
import type { Model, IllustrationSubmit } from "./useChatSession";
import type { ImageQuality } from "./viewRouting";
import {
  submitWorkflow, interruptComfy, uploadImage, localViewUrl, viewUrl,
  moveComfyOutputToInput, uploadRemoteImageToInput, mergeAudio,
} from "../api/comfyui";
import { ensureComfyReady } from "./comfyReadiness";
import { listLoras } from "../api/loras";
import {
  saveSnapshot, claimIllustrationSubmission, genFramePrompts, genProfilePrompt,
  reportIllustrationSubmission, reportIllustrationStage, regenerateImage, generateVideo,
} from "../api/ai";
import {
  ensureAnimaIllustrationStyle, latentSizeFor,
  replacePromptQualityLine, workflowFieldBinding, illustrationTemplateValues,
  normalizePromptProfile,
} from "./imagePromptProfiles";
import {
  illustrationLoraConfigurationError, illustrationWorkflowMedia, resolveIllustrationActors,
  resolveIllustrationTemplateId, resolveVideoTemplateId,
  isSegmentBridgeEvent, resolveVideoMode, resolveVideoTemplateChoice, resolveVideoDuration,
  resolveBaseImageSource, imagePixelSizeFromBlob, alignSizeForVideoNode,
  planFirstlastFrameTasks, firstlastFrameValues,
  planFirstlastReferenceImages, planShotReferenceImages, planShotImageReferenceInputs, trimShotRoleReferencePrompt,
  imageTemplateCapabilities,
  firstlastSlotLayout, transitionVideoValues, illustrationRequestMedia,
} from "./illustrationMedia";
import {
  applyLoraTriggerWords, resolveLoraPromptMetadata, resolveVideoBaseImageRef,
  resolveReadySlotImageUrl, resolveTransitionBaseImage, resolvePrevTailDesc,
  findMediaSlotState, type SlotMediaState,
} from "./chatGeneration";
import { templateRegenerationSnapshot } from "./regeneration";
import { prepareDialogueAudio } from "./dialogueAudio";
import { sameComfyUrl } from "./comfyMachines";
import { pickComfyHostFor } from "./comfyHostPool";
import { pollWorkflowResult, type PendingGeneration } from "./workflowGenerationRuntime";
import { appendImageSlot, appendTransitionSlot, appendVideoSlotAfter, bindMediaSlotPrompt, markMediaSlotFailed, markMediaSlotKind, resolveMediaSlot, type ShotSlotMeta } from "./chatSessionEvents";

/** 插画链的 hook 闭包依赖（T2.2-A 同名 deps 注入；类型逐字抄 useChatSession 内声明）。 */
export interface IllustrationChainDeps {
  settings: ReturnType<typeof useSettings>["settings"];
  templates: Template[];
  repo?: Repo;
  threadId: string;
  cardNames: string[];
  promptProfile: ReturnType<typeof normalizePromptProfile>;
  characterBaseImages: ReturnType<typeof illustrationRequestMedia>["characterBaseImages"];
  chat: Model;
  // 第 134 刀：槽级通道分流用的云端模型（真源＝ChatView 已解析的当前档，不在此重解析）
  genModel: Model;
  videoModel?: Model;
  embedModel: Model;
  // 云端出图宽高/质量档：真源＝底部生成偏好（`resolveImageSize` 已按模型能力收敛），
  // ⛔ 不用 ComfyUI 的 latentSize——那是 SD latent 尺寸，云端模型多数只收自己的档。
  size: string;
  imageQuality: ImageQuality;
  modelProxies: { chatProxyUrl: string; genProxyUrl: string; videoProxyUrl: string; embedProxyUrl: string };
  effectivePersona: NonNullable<ReturnType<typeof activeUserPersona>>;
  messagesRef: MutableRefObject<ChatMessage[]>;
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>;
  pollResult: (
    promptId: string,
    outputNodeIds?: string[],
    regeneration?: RegenerationSnapshot,
    target?: PendingGeneration["target"],
    prompt?: string,
    mediaType?: "image" | "video" | "audio",
    baseSlotRef?: PendingGeneration["baseSlotRef"],
    comfyuiUrlOverride?: string,
  ) => void;
  discardFailedIllustration: (
    messageId: string, slotId: string, stage: string, error: string, promptId?: string, retryArgs?: unknown,
  ) => void;
}

// 第 60～66 刀之后的「试跑」开关（2026-09-28 用户需求）：跑剧情时只生成提示词、不提交 ComfyUI。
// 动机：批量生图约 4.7 分钟/张，审查提示词不该等出图；视频同理。
// 语义：**编译链一字不改**（60～66 刀全部照跑），只是把「提交 + 轮询」整段换成「上报 trace」。
// 2026-11-08 用户点名：视频槽的试跑描述必须说视频（成片/出视频），不能沿用图片那套「出图」。
const PROMPT_ONLY_NOTE =
  "试跑：只生成提示词，未提交 ComfyUI（图片不出图）；成稿见 trace 的 illustration.submitted；点「重新生成」用成稿直接出图";
const PROMPT_ONLY_VIDEO_NOTE =
  "试跑：只生成提示词，未提交 ComfyUI（视频不出片）；成稿见 trace 的 illustration.submitted；点「重新生成」用成稿直接出视频";

// 第 58 刀（2026-09-24）：999 模式 12 个槽**同时** POST /comfyui/submit —— ComfyUI
// 首个任务触发模型加载、其余在队列里等，5/12 张撞上 60s 提交超时（真机实锤）。
// ⇒ 提交**串行化**：同一时刻只有一次提交在途（模型加载只发生一次，后续提交秒回）。
// 2026-11-09 多机台：提交队列按**目标机台**串行（只解决同机冷加载），跨机并行。
const _submitQueues = new Map<string, Promise<unknown>>();
function enqueueSubmitTo<T>(url: string, run: () => Promise<T>): Promise<T> {
  const key = (url || "").trim().toLowerCase();
  const previous = _submitQueues.get(key) || Promise.resolve();
  const chained = previous.then(run, run);
  _submitQueues.set(key, chained.catch(() => undefined));
  return chained;
}

// 第 74 刀（2026-10-31 首尾帧多批次）：段桥视频要拿「上一张画面的成图」当图片1，但多批事件是
// **逐条独立**提交的（每条 illustrate_request 各起一条链、互不 await）⇒ 两张图的完成先后
// **不保证**（ComfyUI 队列顺序、认领重试、卡死自愈重提都会挪时间）。故做**有界等待**。
// 判据只有两种结局：等到 ready 的图片 ⇒ 交真图；等不到（槽不存在 / 失败 / 超时 / 不是图片）
// ⇒ 交空串，调用方退「高潮片段延续」（第 59 刀用户定案的降级）。
// ⚠ 绝不无限等：视频槽一旦不提交就永远是 pending，是本仓 2026-08-31／09-01 两次实锤的形态。
const BRIDGE_PREV_WAIT_MS = 300_000;
const BRIDGE_PREV_TICK_MS = 1_000;

export async function waitForSlotMedia(
  read: (slotId: string) => SlotMediaState | undefined,
  slotId: string,
  opts: { timeoutMs?: number; tickMs?: number } = {},
): Promise<string> {
  const timeoutMs = opts.timeoutMs ?? BRIDGE_PREV_WAIT_MS;
  const tickMs = opts.tickMs ?? BRIDGE_PREV_TICK_MS;
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const state = slotId ? read(slotId) : undefined;
    if (!state || state.status === "failed") return "";
    if (state.status === "ready" && state.mediaType === "image" && state.url) return state.url;
    if (Date.now() >= deadline) return "";
    await new Promise((resolve) => setTimeout(resolve, tickMs));
  }
}

export function useIllustrationChain({
  settings, templates, repo, threadId, cardNames, promptProfile, characterBaseImages,
  chat, genModel, videoModel, embedModel, size, imageQuality, modelProxies, effectivePersona, messagesRef, setMessages,
  pollResult, discardFailedIllustration,
}: IllustrationChainDeps) {
  // 剧情高潮点异步出图/出视频：后端发来 booru 提示词 + motion 动态强度，按本作品预设组 values 提交 ComfyUI，
  // 走 pollResult 现成异步闭环（徽记显示进度 + 离开继续 + 点击返回）。未预设模板 → 静默跳过。
  // 智能模态：smartVideo 开 且 预设了视频模板 且 后端编出了视频提示词 → 出图后接视频，否则只出图。
  //
  // 第 100 刀：同一轮（同一条消息 + 同一台视频机）的参考音频只拼一次、只传一次——正片/重试多次
  // 提交共用同一份上传结果。失败的任务不驻留（下一个槽可重试）。
  const dialogueAudioJobs = useRef(new Map<string, Promise<string>>()).current;
  const submitIllustration = async (input: IllustrationSubmit) => {
    // 解构带默认值：函数体沿用局部名，签名收成对象后调用点不必再数位置（审计 C7）。
    const {
    prompt: promptIn, motion = 0, actors = [], messageId, slotId, sceneSpec, turnId = "",
    source = "automatic", eventVideoMode, firstFrameDesc = "", lastFrameDesc = "",
    prevTailDesc = "", lastFrameUrl = "", videoPrompt = "", videoParams, transition = "",
    transitionVideoPrompt = "", transitionVideoParams,
    finalPrompt = "", finalFramePrompts,
    videoOnly: retryVideoOnly = false, videoBaseUrl = "", videoBaseSlotId = "",
    bridgePrevSlotId = "", bridgeVideo = false, bridgePrevImageUrl = "",
    videoDialogue,
    shotSequenceId = "", shotIndex = 0, shotTotal = 0, shotType,
    shotDurationS = 0, imageKey = "", incomingShotIndex, incomingShotType,
    imageChannel, videoChannel, shotReferenceForm, shotReferenceFormSource,
    shotSceneReference, shotImageReferences = [], shotCharacterReferences = [],
    shotCharacterRefs = [], shotMissingCharacterRefs = [],
  } = input;
    const sceneLinked = eventVideoMode === "shots" && sceneSpec?.scene_linked === true;
    const videoOnly = sceneLinked || retryVideoOnly;
  // 2026-10-18 试跑成稿直送（用户定案）：快照带成稿 ⇒ 本次是「用成稿跑图」——
  // 逐字采用、跳过编译链，且**绕过试跑闸**（显式点「重新生成」优先于批量开关；
  // 试跑开关只拦自动链，不该拦用户对单个槽的显式动作）。无成稿（普通失败槽）
  // ⇒ 走原路径：原参重编译（2026-08-30 定案）。
  const finalDraft = (finalPrompt || "").trim();
  const finalFrameDrafts = (finalFramePrompts
    && ((finalFramePrompts.first || "").trim() || (finalFramePrompts.last || "").trim()))
    ? { first: (finalFramePrompts.first || "").trim(), last: (finalFramePrompts.last || "").trim() }
    : null;
  const useFinalDraft = !!finalDraft || !!finalFrameDrafts;
    // 入参 prompt 是原始请求值（不改）；编译链会在下文按 Profile 重写 → 另起可变局部承接。
    let prompt = promptIn;
    // 重试参数快照 = 本对象（默认值已落定、按名取用）：失败槽「重新生成」按钮按名重调，
    // 不再按签名序存数组、更不用魔术下标翻 source。prompt 存**原始入参**（重证时重编译）。
    const retrySnapshot: IllustrationSubmit = {
      prompt: promptIn, motion, actors, messageId, slotId, sceneSpec, turnId, source,
      eventVideoMode, firstFrameDesc, lastFrameDesc, prevTailDesc, lastFrameUrl,
      videoPrompt, videoParams, transition, transitionVideoPrompt, transitionVideoParams,
      videoOnly, videoBaseUrl, videoBaseSlotId,
      // 第 74 刀：桥视频的「上一张画面」两件套随快照带走 ⇒ 视频槽的「重新生成」既认得
      // 上一张槽（可以重等有界链），也带着当时已经取到的地址（不用再等一次）。
      bridgePrevSlotId, bridgeVideo, bridgePrevImageUrl,
      // 第 100 刀：对白时间轴随快照带走 ⇒ 视频槽「重新生成」仍按同一份时间轴提交。
      videoDialogue,
      // 2026-11-09 分镜序列字段随快照带走 ⇒ 视频槽「重新生成」仍认同一镜。
      shotSequenceId, shotIndex, shotTotal, shotType, shotDurationS, imageKey,
      incomingShotIndex, incomingShotType,
      // 第 134 刀：通道随快照带走 ⇒「重新生成」仍走用户选的那条通道，不被悄悄切回 ComfyUI。
      imageChannel, videoChannel,
      shotReferenceForm, shotReferenceFormSource, shotSceneReference,
      shotImageReferences, shotCharacterReferences, shotCharacterRefs, shotMissingCharacterRefs,
    };
    const failSlot = (stage: string, error: string) =>
      discardFailedIllustration(messageId, slotId, stage, error, "", retrySnapshot);
    // 阶段标记（2026-10-19）：claim→failed 之间原本是观测黑洞（实锤卡 7 分 47 秒、
    // 后端 trace 零事件）。四个节点各报一条，fire-and-forget，绝不阻断出图。
    const stageStart = new Map<string, number>();
    const mark = (
      stage: "claim" | "compile" | "upload" | "submit",
      status: "start" | "ok" | "error",
      detail = "",
    ) => {
      if (status === "start") stageStart.set(stage, Date.now());
      const elapsed = status === "start" ? undefined : Date.now() - (stageStart.get(stage) || Date.now());
      void reportIllustrationStage({
        threadId, repoId: repo?.id || threadId, turnId, messageId, slotId,
        stage, status, detail, elapsedMs: elapsed,
      }).catch(() => undefined);
    };
    const preset = settings.mediaInsert?.[repo?.id || ""];
    if (!preset) { failSlot("configuration", "当前作品没有配置自动插画模板"); return; }
    if (source === "automatic") {
      // 防抖快照可能尚未把 pending 槽落库，认领在快照里找不到槽会返回 False。
      // 2026-08-31 晚实锤「新的任务请求没有生图」：认领失败曾静默 return → 槽永远
      // pending、无 submitted/failed 可查。现在刷新快照后重试一次，仍失败就把槽
      // 标记为失败（可见 + 可重新生成），绝不再静默。
      await saveSnapshot(threadId, messagesRef.current).catch(() => undefined);
      let claim = { claimed: false };
      for (let attempt = 0; attempt < 2; attempt += 1) {
        try {
          claim = await claimIllustrationSubmission({ threadId, messageId, slotId });
          if (claim.claimed) break;
        } catch (error) {
          failSlot("submission_claim", error instanceof Error ? error.message : "自动插画提交认领失败");
          return;
        }
        if (attempt === 0) {
          await new Promise((resolve) => setTimeout(resolve, 400));
          await saveSnapshot(threadId, messagesRef.current).catch(() => undefined);
        }
      }
      if (!claim.claimed) {
        failSlot("submission_claim", "自动插画提交认领失败（槽位未就绪或已被认领）");
        return;
      }
    }
    mark("claim", "ok");
    if (!prompt.trim() && !sceneSpec?.narrative?.trim()) {
      failSlot("prompt", "剧情出图提示词为空");
      return;
    }
    // V1.5/B1：事件 videoMode 优先，其次 preset.videoMode，缺省 climax
    const videoMode = resolveVideoMode(preset, eventVideoMode);
    // 2026-11-09 全局模式分镜序列：shots + shotSequenceId ⇒ 本槽=锚点图，
    // 出图后按 shotType 挂 `:video`（本锚点出镜）/ `:move`（上一锚点 move 进入本锚点）。
    const isShotSequence = videoMode === "shots" && !!shotSequenceId;
    // V1.5/B3（R4）：firstlast 楼层触发不看视频成稿；climax 认「后端是否编排出视频提示词」
    // （2026-10-31 改口：motion 词表闸会压掉后端已经编出的成稿，且压掉时界面毫无提示）
    const useVideo = resolveVideoTemplateChoice(preset, videoMode, videoPrompt);
    // 第 59 刀（视频连续化）＋第 74 刀（2026-10-31 多批次）：段桥 = firstlast + 后端只下发
    // 转场提示词（无正片提示词）⇒ 该槽 = 段桥：主槽按普通图出（本锚点画面），视频走下方
    // bridgeVideoChain；衔接不上（取不到上一张成图）⇒ 退高潮延续（本图当首帧）。
    const isSegmentBridge = !isShotSequence && isSegmentBridgeEvent({
      useVideo, videoMode, videoPrompt, transitionVideoPrompt,
    });
    // 2026-11-12 用户定案：按「生成能力」预配模板。后端逐镜下发 image_mode/video_mode，
    // 前端只做映射；未配置对应槽时回落 legacy 模板（仍然出图，不静默失败）。
    const imageTemplateChoice = resolveIllustrationTemplateId(preset, sceneSpec);
    const videoTemplateChoice = resolveVideoTemplateId(preset, sceneSpec);
    const primaryImageTemplateId = imageTemplateChoice.id || preset.templateId;
    // V1.6/P5+（2026-08-28 用户拍板）：首尾帧是独立图片模式——只配图片模板即生效；
    // 视频模式跟随该选项推导，有视频模板才追加视频任务。
    // 第 74 刀加两条缺席条件：① 段桥**不再自己重画「上一张画面」**（那一格的成图已由批次里
    // 前一条事件产出，重画既多烧一次出图又对不上「前面的图片」这句原话）；② `videoOnly`
    // 那次递归提交（桥视频本身）不能进帧循环——它的两帧图早已备好，再跑会给自己再生两张帧图。
    const useFirstlastImages = videoMode === "firstlast" && !!primaryImageTemplateId && !videoOnly && !isSegmentBridge;
    // 高潮点「一张图 → 一个视频」（2026-10-31 用户定案）：主槽出**图**，出图成功后把这张图
    // 当首帧提交视频，落进图片正下方的 `:video` 副槽——两个槽各带自己的重试快照，图片提示词
    // 与视频提示词都能单独「重新生成」（此前主槽被视频占用：既没出图，失败槽也只写着「插画」，
    // 视频无从重试）。
    const climaxVideoChain = useVideo && videoMode === "climax"
      && !isSegmentBridge && !videoOnly;
    // 第 74 刀：段桥的视频改走与高潮两段链同构的形态——主槽出图，图正下方挂视频槽。两支的
    // 差别只在双帧来源（高潮＝本图当首帧；段桥＝图片1 上一张画面的成图、图片2 本槽成图，
    // 逐字对齐用户口径「前面的图片放首帧后面的图片放尾帧生成视频」）。
    // `isSegmentBridge` 只在**自动那次提交**为真：递归提交视频时 videoPrompt 已带上转场成稿，
    // 判据自然失效 ⇒ 不会给自己再套一层链。
    const bridgeVideoChain = isSegmentBridge;
    // 全局分镜：锚点那次提交只出图，视频由 `video_only` 递归（本镜/进入运镜）提交。
    // 试跑时图片槽立即失败、递归永远到不了 ⇒ 视频柱一次都不出现。这里把「本镜带视频
    // 提示词」也纳入试跑视频槽的建立条件（2026-11-23 用户实锤：试跑只有图片栏）。
    const shotVideoChain = useVideo && videoMode === "shots" && !videoOnly
      && !!videoPrompt;
    const trialVideoChain = climaxVideoChain || bridgeVideoChain || shotVideoChain;
    // shots：锚点那次提交只出图；只有 videoOnly 递归（本镜/进入运镜）才提交视频模板。
    // 第 139 刀：image_mode 是后端逐镜下发的能力合同（第 134 刀）——非 videoOnly 且
    // image_mode=text2img 必须按图提交。否则旧分镜图槽 retryArgs 缺 shotSequenceId 时
    // （存档恢复/重试快照），一绑视频模板整批塌缩成主视频提交，拿旧图当首帧上传 400。
    const isText2imgShot = sceneSpec?.image_mode === "text2img";
    const mainIsVideo = sceneLinked || (useVideo && (
      videoOnly || (!isShotSequence && !isSegmentBridge && !climaxVideoChain && !isText2imgShot)
    ));
    if (mainIsVideo) {
      // 建槽（illustrate_request）时还不知道本次出图还是出视频 ⇒ 楼层文案此前一律写「插画」，
      // 视频槽生成中/失败显示「插画生成中…／插画生成失败」（2026-10-31 实锤）。决策落定即标注。
      setMessages((current) => markMediaSlotKind(current, messageId, slotId, "video"));
    }
    // 第 134 刀：本次提交走云端还是 ComfyUI。真源＝后端逐镜标记（用户显式关槽），
    // 缺省＝ComfyUI ⇒ 下方所有既有段落逐字节不变。云端路径不碰 ComfyUI（不上传、不探活）。
    const cloudChannel = (mainIsVideo ? videoChannel : imageChannel) === "cloud";
    let chosenId = cloudChannel ? "" : (mainIsVideo ? videoTemplateChoice.id : imageTemplateChoice.id);
    let tpl = chosenId ? templates.find((t) => t.id === chosenId) : undefined;
    if (!cloudChannel) {
      if (!chosenId) {
        failSlot("configuration", "当前图/视频模式没有配置工作流模板");
        return;
      }
      if (!tpl) {
        failSlot("configuration", "已保存的工作流模板不存在，请重新选择模板");
        return;
      }
    }
    const requestedReferenceImage = !mainIsVideo && shotReferenceForm === "cloud"
      && sceneSpec?.image_mode === "img2img";
    let referenceImageMode = requestedReferenceImage && !!shotSceneReference?.image_path;
    if (requestedReferenceImage && !referenceImageMode) {
      console.warn("[auto-illustration] 本镜场景参考图未就绪，图片阶段回落文生图", slotId);
    }
    if (referenceImageMode && !cloudChannel && tpl
      && !imageTemplateCapabilities(tpl).some((capability) => capability === "img2img" || capability === "reference")) {
      console.warn("[auto-illustration] 图片模板没有 img2img/reference 槽，参考物料不提交", chosenId);
      const referenceFallback = resolveIllustrationTemplateId(preset, { ...sceneSpec, image_mode: "reference" });
      const referenceTemplate = templates.find((t) => t.id === referenceFallback.id);
      if (referenceTemplate && imageTemplateCapabilities(referenceTemplate).includes("reference")) {
        chosenId = referenceTemplate.id;
        tpl = referenceTemplate;
      } else {
        const fallback = resolveIllustrationTemplateId(preset, { ...sceneSpec, image_mode: "text2img" });
        chosenId = fallback.id;
        const fallbackTemplate = templates.find((t) => t.id === chosenId);
        if (!fallbackTemplate) {
          failSlot("configuration", "图片模板不支持 img2img/reference，且没有可回落的文生图模板");
          return;
        }
        tpl = fallbackTemplate;
        referenceImageMode = false;
      }
    }
    const exposed = tpl?.exposed || [];
    const imageTemplateUsesImg2img = imageTemplateCapabilities(tpl).includes("img2img");
    const imageReferenceMaterials = (shotCharacterReferences.length
      ? shotCharacterReferences
      : shotImageReferences.filter((material) => material.kind === "character"))
      .filter((material) => material.status !== "failed" && !!material.image_path);
    // 地址簿按模态解析到具体机台（未配路由时与 settings.comfyuiUrl 同值）：
    // 帧任务/尾帧图都是图片模板 ⇒ 图片机台；主提交与转场沿用主模板所属模态。
    // 多机台池（2026-11-09）：图片/视频各自从池里选当前队列最短的一台；
    // 探测缓存 10s，未探测/全离线回退池内第一台（失败可见，不阻断）。
    const comfyImageUrl = pickComfyHostFor(settings, "image");
    const comfyVideoUrl = pickComfyHostFor(settings, "video");
    const comfyMainUrl = mainIsVideo ? comfyVideoUrl : comfyImageUrl;
    // ⑥ 按高潮真实角色挑 LoRA/底图。single 命中时串联角色 LoRA，无命中才回退风格；
    // multi 固定加载默认风格并叠加全部在场角色 LoRA。旧 preset.loraName 只作风格兼容值。
    const knownActorNames = preset.appearanceSource === "character_card"
      ? cardNames : Object.keys(preset.characterLoras || {});
    const resolvedActors = resolveIllustrationActors(
      actors, sceneSpec?.subjects, knownActorNames,
    );
    const workflowMedia = illustrationWorkflowMedia(preset, resolvedActors, cardNames);
    const { loraName, loraWeight, baseImage, referenceImages: workflowReferenceImages, characterLora } = workflowMedia;
    const loras = sceneLinked ? [] : workflowMedia.loras;
    const shotText2img = isShotSequence && !mainIsVideo && sceneSpec?.image_mode === "text2img";
    const shotImageInputs = planShotImageReferenceInputs(
      shotSceneReference?.image_path || "",
      imageReferenceMaterials.map((material) => material.image_path),
      imageTemplateUsesImg2img,
    );
    let imageReferencesForUse = referenceImageMode
      ? shotImageInputs.referenceImages
      : shotText2img ? [] : workflowReferenceImages;
    // 角色 LoRA 生图：主角名 = 首个配置了角色 LoRA 的在场角色（后端据此做
    // 「角色_轮次_序号」可读命名；非角色 LoRA/兜底风格留空 → 时间戳命名）
    const characterLoraActor = characterLora
      ? (resolvedActors.find((name) => preset.characterLoras?.[name]?.loraName) || "")
      : "";
    const loraConfigurationError = sceneLinked ? "" : illustrationLoraConfigurationError(preset, workflowMedia);
    if (loraConfigurationError) {
      failSlot("configuration", loraConfigurationError);
      return;
    }
    // V1.1 视频首帧底图：优先取「已完成插画」（本槽 > 最近一次），否则回退用户手动指定；
    // 模板无图像口 → 纯文生视频（resolveVideoBaseImage 返回 undefined 且不拦截）。
    // M2.1：ref 版本同时返回底图来源槽引用，视频入库时记录 derived_from。
    // 高潮两段链的主槽是**普通图**⇒ 不参与反查（否则会把上一楼层成图当底图做图生图，
    // 图片口径被悄悄改掉）；底图只由 `videoOnly` 那次提交使用（= 本槽刚出的成图）。
    // 2026-11-08 真机实锤：videoOnly 的首帧优先用**仓库副本**（归档链写进作品目录的那张，
    // 槽位 url 即 local-view 盘读地址）；ComfyUI `/view` 只作兜底——本机 8188 一停，
    // /view 直接 502（「首帧底图上传 ComfyUI 失败」），而仓库那份字节还在。
    // 未归档（自动链出图后立刻提视频）时槽位还没 ready ⇒ 回退 videoBaseUrl，行为不变。
    const persistedBaseUrl = videoOnly && videoBaseSlotId
      ? resolveReadySlotImageUrl(messagesRef.current, messageId, videoBaseSlotId)
      : "";
    const videoBaseRef = videoOnly && videoBaseSlotId
      ? {
          url: persistedBaseUrl || videoBaseUrl,
          sourceMessageId: messageId, sourceSlotId: videoBaseSlotId,
        }
      : useVideo && mainIsVideo
        ? tpl
          ? resolveVideoBaseImageRef({
              tpl, messageId, slotId,
              messages: messagesRef.current,
              manualBaseImage: baseImage || undefined,
            })
          : undefined
        : undefined;
    // V1.5/W2 首帧复用（坑C：有图前提）：transition=reuse 且反查到上尾帧图 → 首帧底图用
    // 上尾帧图（视觉延续）。无尾帧图资产 → reuse 作废，维持原路径（独立生成首帧）。
    // 仅 firstlast 消费（climax 无首帧复用）；reuse 之外（regenerate/ambiguous/空）不复用。
    const baseImageForUse = videoOnly
      ? (videoBaseRef?.url || videoBaseUrl)
      : resolveTransitionBaseImage({
          videoMode, transition, messages: messagesRef.current,
          fallback: videoBaseRef?.url ?? baseImage,
        }) || (mainIsVideo ? "" : shotText2img
          ? ""
          : referenceImageMode
            ? shotImageInputs.baseImage
            : workflowReferenceImages[0] || "");
    let negativePrompt = preset.negativePrompt?.trim() || sceneSpec?.negative_prompt || "";
    // LoRA 触发词查表与机械前置（对齐 /a 编排 lora_inject 思路）：主图与首尾帧图共用。
    // 生效 LoRA 的触发词必须逐字精确（大脑会漏写/改写 → LoRA 不生效却看不出），按文件名查触发词表
    // 前置到正向提示词；已在提示词里出现的词不重复注入（大小写不敏感）。查表失败硬失败（配置问题要暴露）。
    let loraTriggerItems: Awaited<ReturnType<typeof listLoras>>["items"] = [];
    if (loras.length) {
      try {
        loraTriggerItems = (await listLoras()).items || [];
        for (const lora of loras) {
          const metadata = resolveLoraPromptMetadata(loraTriggerItems, lora.name);
          if (!metadata.found) {
            throw new Error(`实际加载的 LoRA 没有精确元数据记录：${lora.name}`);
          }
        }
      } catch (error) {
        failSlot(
          "lora_metadata",
          error instanceof Error ? error.message : "LoRA触发词与建议提示词读取失败",
        );
        return;
      }
    }
    const withLoraTriggers = (text: string): string => (
      applyLoraTriggerWords(text, promptProfile, loras, loraTriggerItems)
    );
    // V1.6/P5+：首尾帧独立图片模式跳过高潮 Profile 渲染（帧提示词在生成循环内走同一 Profile 编译链单独编译）。
    // videoOnly（高潮两段链的视频那次提交）同样跳过：视频提示词由后端编译好随事件带来，
    // 再走一遍图片 Profile 编译只会把它改写成正图片段（入参 prompt 已是 videoPrompt 原文）。
    if (!useFirstlastImages && !videoOnly) {
    if (finalDraft) {
      // 2026-10-18 成稿直送（用户定案）：试跑成稿已含 quality 行/风格句/LoRA 触发词
      // ⇒ 逐字采用，跳过整条编译链（storedProfile/genProfilePrompt/anima 收尾/触发词前置）。
      // ⚠ 副作用：负面提示词取当前预设值（成稿快照不存 negative）——已知边界。
      prompt = finalDraft;
    } else {
    // 重新生成（manual）必须重编译：重试快照里的 profile_prompt 是当初链路的产物——
    // 编译链升级（措辞收敛/预设瘦身/LoRA 绑定修正）后旧成稿不会自愈，复用=永远提交污染提示词
    //（2026-08-30 用户实锤：重试反复提交带旧措辞的成稿）。automatic 路径仍复用 produce 已编译结果。
    const storedProfile = sceneSpec?.profile_prompt;
    const storedProfileUsable = !!storedProfile
      && sceneSpec.profile === promptProfile
      && source !== "manual";
    if (storedProfileUsable && sceneSpec) {
      prompt = storedProfile;
    } else if (sceneSpec) {
      try {
        const rendered = await genProfilePrompt(
          promptProfile,
          {
            ...sceneSpec, actors: resolvedActors, character_lora: characterLora,
            repo_id: repo?.id || "", thread_id: repo?.id || "", turn_id: turnId,
          },
          { ...chat, proxyUrl: modelProxies.chatProxyUrl },
          {
            presetDir: settings.presetDir,
            presetName: settings.activePresetName,
            userName: effectivePersona.name,
          },
        );
        prompt = rendered.prompt;
        negativePrompt = preset.negativePrompt?.trim() || rendered.negative_prompt || negativePrompt;
      } catch (error) {
        failSlot(
          "prompt_profile",
          error instanceof Error ? error.message : "智能提示词生成失败",
        );
        return;
      }
    }
    if (!prompt.trim()) {
      // 2026-10-20 用户实锤「之前从没出现过提示词为空」。后端 generate 实测拒答也回退
      // 647~795 字（永不为空）⇒ 空值只可能来自前端三个分支之一。把分支证据写进错误
      // 文案，下次一眼能判是「sceneSpec 丢了」「storedProfile 是空串」还是「编译返回空」。
      failSlot(
        "prompt_profile",
        `智能提示词结果为空（sceneSpec=${sceneSpec ? "有" : "无"}`
        + ` storedProfile=${sceneSpec?.profile_prompt ? "有" : "无"}`
        + ` source=${source} profile=${promptProfile}）`,
      );
      return;
    }
    if (promptProfile === "anima_tags") {
      prompt = replacePromptQualityLine(
        prompt, preset.qualityPrompt || "", sceneSpec?.rating || "sfw",
      );
      prompt = ensureAnimaIllustrationStyle(
        prompt, loras.some((lora) => !lora.character),
      );
    }
    prompt = withLoraTriggers(prompt);
    }
    }
    // V1.6/P5+（2026-08-29 用户拍板）：首尾帧提示词与高潮点生图完全同构——后端
    // /ai/prompt/profile/frames 先做「时点提取」（首/尾各自时点的英文结构化 action/visual_facts，
    // 帧描述走 @(…)@ 防拦截保护），再逐帧走同一 Profile 编译器（同一校验/带因重写/兜底），
    // 一次调用出两帧成品。触发词由 withLoraTriggers 统一前置。
    // 2026-08-29 验收「生成垃圾图」实锤：编译失败时把中文帧描述原文当正向提示词提交
    // （首帧正向只有 8 字符对白「儿子听娘的。」）——中文原文永远不是合法 Krea2 提示词，
    // 这里禁止静默降级：编译失败必须显式失败（失败槽可见、可重新生成），绝不提交原文。
    const frameCompiled: Partial<Record<"first" | "last", string>> = {};
    const compileFramePrompt = (frame: "first" | "last", frameDesc: string): string => {
      // 2026-10-18 成稿直送：快照带该帧成稿 ⇒ 逐字采用（已含触发词，不再前置）
      const draft = finalFrameDrafts?.[frame];
      if (draft) return draft;
      const compiled = frameCompiled[frame];
      if (!compiled || !compiled.trim()) {
        throw new Error(
          `帧提示词编译失败（${frame === "first" ? "首" : "尾"}帧），已阻止把中文原文直接提交给 ComfyUI`,
        );
      }
      return withLoraTriggers(compiled);
    };
    // 试跑（只生成提示词）：编译链**一字不改**照跑，但全程不碰 ComfyUI ——
    // 状态检查/底图上传/首尾帧提交/转场提交/正片提交/轮询全部短路，成稿改走
    // reportIllustrationSubmission 进 trace（promptId 空 = 未提交），供审查比对。
    // 2026-10-18：快照带成稿（useFinalDraft）时**不短路**——显式「重新生成」要用
    // 成稿出图，试跑开关只拦自动链（见上方 useFinalDraft 注释）。
    // 槽位在这里立刻落「试跑」终态：**可见、可重新生成、绝不悬挂**。后续若真的编译失败，
    // 同一条 failSlot 会再跑一次：客户端由 markMediaSlotFailed 覆写成真实错误，服务端那条槽
    // 已被第一次落定标记为 failed 并释放认领 ⇒ 第二次 persist_illustration_failure 覆写同一条
    // ⇒ 终态永远反映最后一次尝试的真实结果，不会拿「试跑」盖住真错误。
    // 第 88 刀：这里必须走 failSlot（=discardFailedIllustration）而不是只改本地消息——
    // 自动链已在碰 ComfyUI 前认领了服务端槽，试跑又不提交（promptId 空 ⇒ 后端
    // bind_media_slot_prompt 直接 return False），失败通道是**唯一**能清认领的杠杆；
    // 不清则服务端把认领槽当「已提交在途」回位进会话，楼层永久画「插画生成中…」。
    // 第 137 刀：清认领不再靠删槽——服务端改标记 failed，布局属主留在前端。
    const promptOnly = settings.promptOnlyGeneration === true && !useFinalDraft;
    if (promptOnly) {
      failSlot("prompt_only", mainIsVideo ? PROMPT_ONLY_VIDEO_NOTE : PROMPT_ONLY_NOTE);
    }
    // 底图需先上传到 ComfyUI input 目录，取回可供 LoadImage 引用的文件名
    let uploadedImage = "";
    let mainImageUploadFailed = false;
    // 视频输出宽高 = 首帧底图真实像素尺寸（2026-10-31 用户定案「图片的宽高要和视频的宽高一致」）：
    // 顺手量刚取到的那份字节（不二次请求），提交时覆盖模板里分辨率选择器的连线。
    // 量不到（无 createImageBitmap／解码失败／模板没有图像口）⇒ 不写这两键，交回模板默认。
    let videoSize: { width: number; height: number } | undefined;
    const needsImage = exposed.some((f) => workflowFieldBinding(f) === "base_image");
    // 第 100 刀：Ref2VA 的「图片1」按图位置推断成 first_frame_image（不再是 base_image）。
    // videoOnly 递归（高潮两段链）与段桥都由这里把首帧搬到视频机；firstlast 主链真正的图片1
    // 由帧循环产出（或 reuse 上尾帧图），不走这个上传段——否则会拿反查到的旧图冒充首帧。
    const needsFrameImage = exposed.some((f) => workflowFieldBinding(f) === "first_frame_image");
    // 只有模板真的暴露宽高槽时才值得再取一次字节量尺寸（否则量了也没处写）。
    const needsVideoSize = mainIsVideo && exposed.some((f) => {
      const binding = workflowFieldBinding(f);
      return binding === "video_width" || binding === "video_height";
    });
    const midShotReference = mainIsVideo && videoMode === "shots" && sceneSpec?.reference_frame_only === true;
    const uploadMainImage = !cloudChannel && !sceneLinked && !midShotReference
      && (needsImage || (needsFrameImage && !useFirstlastImages));
    // V1.1 视频分支：模板声明图像口但拿不到底图 → 拦截（不空图提交图生视频工作流）
    if (useVideo && uploadMainImage && !baseImageForUse) {
      failSlot("image_required", "视频模板需要首帧底图，但当前没有可用的已完成插画，请先出图或用预设指定底图");
      return;
    }
    if (!promptOnly && uploadMainImage && baseImageForUse) {
      mark("upload", "start", baseImageForUse);
      // 2026-11-08 真机：仓库副本上传在远端一次抖动中 19s 后失败，同一请求随后 3/3 在 0.5s 内成功。
      // 取图 4xx（404 等）是确定性错误不重试；网络错误 / 5xx / 上传失败最多再试两次。
      let uploadError: Error | undefined;
      let uploaded = false;
      for (let attempt = 0; attempt < 3 && !uploaded; attempt += 1) {
        try {
          // 底图可能已是 local-view/http 地址（已完成插画），只有裸路径才包 localViewUrl。
          const baseSource = resolveBaseImageSource(baseImageForUse);
          const resp = await fetch(baseSource.needsWrap ? localViewUrl(baseSource.source) : baseSource.source);
          if (!resp.ok) {
            const error = new Error(`底图读取失败：HTTP ${resp.status}`);
            if (resp.status < 500) throw Object.assign(error, { fatal: true });
            throw error;
          }
          const blob = await resp.blob();
          if (mainIsVideo) videoSize = alignSizeForVideoNode(await imagePixelSizeFromBlob(blob));
          const file = new File([blob], baseSource.filename, { type: blob.type || "image/png" });
          uploadedImage = (await uploadImage(file, comfyMainUrl)).name;
          uploaded = true;
        } catch (error) {
          uploadError = error instanceof Error ? error : new Error(String(error));
          if ((error as { fatal?: boolean }).fatal) break;
          if (attempt < 2) {
            await new Promise((resolve) => setTimeout(resolve, attempt === 0 ? 300 : 900));
          }
        }
      }
      if (uploaded) mark("upload", "ok");
      else {
        mainImageUploadFailed = true;
        if (useVideo) {
          // 底图上传失败：图片分支退化为纯文生图；视频分支按文档终态失败（不重试乘法）
          const detail = (uploadError?.message || "").slice(0, 120);
          failSlot("upload", detail ? `首帧底图上传 ComfyUI 失败：${detail}` : "首帧底图上传 ComfyUI 失败");
          return;
        }
      }
    }
    if (referenceImageMode && !cloudChannel) {
      const supportsImageReferences = exposed.some((field) => {
        const binding = workflowFieldBinding(field);
        return binding === "reference_image" || binding === "reference_image_files"
          || /^reference_image_\d+$/.test(binding);
      });
      if (mainImageUploadFailed) {
        imageReferencesForUse = [];
      } else if (!promptOnly && supportsImageReferences && imageReferencesForUse.length) {
        const uploadedReferences: string[] = [];
        const uploadedSources = new Set<string>();
        for (const source of imageReferencesForUse) {
          if (uploadedSources.has(source)) continue;
          try {
            const refSource = resolveBaseImageSource(source);
            const resp = await fetch(refSource.needsWrap ? localViewUrl(refSource.source) : refSource.source);
            if (!resp.ok) throw new Error(`参考物料读取失败：HTTP ${resp.status}`);
            const blob = await resp.blob();
            const file = new File([blob], refSource.filename, { type: blob.type || "image/png" });
            uploadedReferences.push((await uploadImage(file, comfyMainUrl)).name);
            uploadedSources.add(source);
          } catch (error) {
            console.warn("[auto-illustration] 图片参考物料上传失败，其后的参考图整组不提交", error);
            break;
          }
        }
        imageReferencesForUse = uploadedReferences;
      } else if (imageReferencesForUse.length) {
        imageReferencesForUse = [];
        if (!promptOnly && !supportsImageReferences) {
          console.warn("[auto-illustration] 图片模板没有参考图槽，场景图和角色状态图不提交");
        }
      }
    }
    // V1.5/B3 firstlast 双帧：事件携带尾帧图（lastFrameUrl）→ 上传为 last_frame_image；
    // 上传失败/无尾帧图 → 降级为首帧单图提交（后端 firstlast 缺尾帧有 warning，不挂死槽）。
    let uploadedLastFrameImage = "";
    if (!promptOnly && useVideo && videoMode === "firstlast" && lastFrameUrl) {
      try {
        const lastSource = resolveBaseImageSource(lastFrameUrl);
        const resp = await fetch(lastSource.needsWrap ? localViewUrl(lastSource.source) : lastSource.source);
        if (!resp.ok) throw new Error(`尾帧图读取失败：HTTP ${resp.status}`);
        const blob = await resp.blob();
        const file = new File([blob], lastSource.filename, { type: blob.type || "image/png" });
        uploadedLastFrameImage = (await uploadImage(file, comfyVideoUrl)).name;
      } catch {
        uploadedLastFrameImage = "";
      }
    }
    // 第 74 刀（2026-10-31 首尾帧多批次）：段桥视频的**双帧**——图片1=上一张画面的成图（起点）、
    // 图片2=本槽成图（终点），逐字对齐用户口径「前面的图片放首帧后面的图片放尾帧生成视频」。
    // 两张都是**图片机**的产物、视频在**视频机**上跑 ⇒ 上一张必须按字节经后端代理取回再上传到
    // 视频机 input（与帧循环同款跨机搬运）；本张若已由底图段传过（uploadedImage）直接复用，
    // 不重复上传。取不到/传不上 ⇒ 两帧同图 = 「高潮片段延续」（第 59 刀定案的降级），绝不空图提交。
    let bridgePrevInput = "";
    let bridgeOwnInput = uploadedImage;
    if (!promptOnly && bridgeVideo && !cloudChannel) {
      const uploadToVideoMachine = (ref: string) => {
        const source = resolveBaseImageSource(ref);
        return uploadRemoteImageToInput(
          source.needsWrap ? localViewUrl(source.source) : source.source, comfyVideoUrl,
        );
      };
      if (!bridgeOwnInput && videoBaseUrl) {
        bridgeOwnInput = await uploadToVideoMachine(videoBaseUrl).catch((error) => {
          console.warn("[auto-video] 桥视频本帧上传失败", error);
          return "";
        });
      }
      if (bridgePrevImageUrl) {
        bridgePrevInput = await uploadToVideoMachine(bridgePrevImageUrl).catch((error) => {
          console.warn("[auto-video] 桥视频上一帧上传失败，退高潮片段延续", error);
          return "";
        });
      }
    }
    // 第 94 刀（2026-11-06 用户定案）：首尾帧视频改「参考生成」——图片1/2 是在首尾帧槽，
    // 图片3、4、5… 是在场角色底图（按角色出场顺序）。后端不知道前端选中的模板有没有参考槽，
    // 所以由这里按模板绑定面自检：有槽才上传填值；没槽/缺底图都明确告警，绝不假装交出去了
    //（视频照样出，但视频模型仍只能猜外貌——面板在保存前已把这两类风险摆在明面上）。
    const shotReferenceGeneration = mainIsVideo && videoMode === "shots" && (sceneLinked || shotReferenceForm === "cloud");
    const shotReferencePlan = planShotReferenceImages(shotCharacterRefs);
    const referencePlan: {
      refs: { name: string; source: string; image_index?: number }[];
      missing: string[];
    } = videoMode === "firstlast"
      ? planFirstlastReferenceImages(resolvedActors, characterBaseImages)
      : shotReferenceGeneration
        ? { refs: shotReferencePlan.refs, missing: [...shotMissingCharacterRefs, ...shotReferencePlan.missing] }
        : { refs: [], missing: [] };
    const supportsReferences = cloudChannel || exposed.some((field) => {
      const binding = workflowFieldBinding(field);
      return binding === "reference_image" || binding === "reference_image_files"
        || /^reference_image_\d+$/.test(binding);
    });
    const hasFirstReferenceSlot = exposed.some((field) => ["reference_image", "reference_image_files", "reference_image_1"]
      .includes(workflowFieldBinding(field)));
    const sceneImage = shotSceneReference?.status !== "failed" ? shotSceneReference?.image_path || "" : "";
    if (sceneLinked && !promptOnly && !sceneImage) {
      failSlot("image_required", "场景图尚未就绪，请检查场景参考图生成后重新发起场景联动");
      return;
    }
    if (sceneLinked && shotReferencePlan.missing.length) {
      failSlot("configuration", "场景联动角色图的编号或地址有缺项，视频未提交");
      return;
    }
    if (sceneLinked && !cloudChannel) {
      const bindings = new Set(exposed.map(workflowFieldBinding));
      const bulk = bindings.has("reference_image_files");
      const genericSlots = exposed.filter((field) => workflowFieldBinding(field) === "reference_image").length;
      const missing = shotReferencePlan.refs.some((ref) =>
        !bulk && ref.image_index > genericSlots && !bindings.has(`reference_image_${ref.image_index}`));
      if (!hasFirstReferenceSlot || needsImage || needsFrameImage || bindings.has("last_frame_image") || missing) {
        failSlot("configuration", "场景联动需要能接收这组参考图的工作流，图片1用于场景");
        return;
      }
    }
    if (midShotReference && !cloudChannel && (needsImage || needsFrameImage || !hasFirstReferenceSlot)) {
      failSlot("configuration", "本镜图片取自视频中段，需要只使用参考图槽的视频模板");
      return;
    }
    const shotFrameInReferences = mainIsVideo && videoMode === "shots" && !cloudChannel && !uploadMainImage
      && (shotReferenceGeneration || hasFirstReferenceSlot);
    const referenceGeneration = mainIsVideo && (videoMode === "firstlast" || shotReferenceGeneration || shotFrameInReferences);
    if (shotFrameInReferences && !supportsReferences) {
      failSlot("configuration", "视频模板没有首帧槽或参考图槽，无法提供本镜分镜图");
      return;
    }
    if (shotFrameInReferences && !sceneLinked && !baseImageForUse) {
      failSlot("image_required", "本镜分镜图尚未就绪，视频未提交");
      return;
    }
    // 第 100 刀：Ref2VA 的参考音频槽（音频1、2、3…＝ref_audio_0..2）。没有槽 ⇒ 对白录音
    // 无处可挂，绝不能把引用 `<Audio 1>` 的对白块塞进提示词（模型会等一条不存在的音轨）。
    const supportsReferenceAudio = exposed.some((field) => {
      const binding = workflowFieldBinding(field);
      return binding === "reference_audio" || /^reference_audio_\d+$/.test(binding);
    });
    let referenceImages: string[] = [];
    let successfulReferenceIndexes = shotReferenceGeneration
      ? cloudChannel
        ? [1, ...shotReferencePlan.refs.map((ref) => ref.image_index)]
        : uploadedImage ? [1] : []
      : [];
    if (referenceGeneration && referencePlan.refs.length && !supportsReferences && !shotFrameInReferences) {
      console.warn(
        "[auto-video] 视频模板没有参考图槽（reference_image / reference_image_files），角色参考图不会生效",
        referencePlan.refs.map((ref) => ref.name),
      );
    }
    if (referenceGeneration && supportsReferences && !promptOnly && !cloudChannel) {
      const uploadItems = [
        ...(shotFrameInReferences
          ? [{ name: sceneLinked ? "场景图" : "本镜分镜图", source: sceneLinked ? sceneImage : baseImageForUse, image_index: 1 }]
          : []),
        ...referencePlan.refs.map((ref, index) => ({
          name: ref.name,
          source: ref.source,
          image_index: ref.image_index ?? index + (videoMode === "firstlast" ? 3 : 2),
        })),
      ];
      const uploadedSources = new Set<string>();
      for (const ref of uploadItems) {
        if (uploadedSources.has(ref.source)) {
          successfulReferenceIndexes.push(ref.image_index);
          continue;
        }
        try {
          const refSource = resolveBaseImageSource(ref.source);
          const resp = await fetch(refSource.needsWrap ? localViewUrl(refSource.source) : refSource.source);
          if (!resp.ok) throw new Error(`参考底图读取失败：HTTP ${resp.status}`);
          const blob = await resp.blob();
          if (ref.image_index === 1 && !sceneLinked) videoSize = alignSizeForVideoNode(await imagePixelSizeFromBlob(blob));
          const file = new File([blob], refSource.filename, { type: blob.type || "image/png" });
          referenceImages.push((await uploadImage(file, comfyMainUrl)).name);
          uploadedSources.add(ref.source);
          successfulReferenceIndexes.push(ref.image_index);
        } catch (error) {
          // 失败位置之后的整组不提交，禁止后图前移顶替已声明的图片编号。
          console.warn("[auto-video] 角色参考底图上传失败，其后的参考图整组不提交", ref.name, error);
          if (sceneLinked) {
            failSlot("upload", `${ref.name}参考图上传失败，视频未提交`);
            return;
          }
          if (ref.image_index === 1) {
            failSlot("upload", "本镜分镜图上传 ComfyUI 失败，视频未提交");
            return;
          }
          break;
        }
      }
    }
    if (referenceGeneration && referencePlan.missing.length) {
      console.warn(
        "[auto-video] 以下在场角色没有底图，参考生成只能靠模型猜外貌",
        referencePlan.missing,
      );
    }
    // 按 exposed 的隐藏 binding 组 values；提交 key 始终是“节点id.原字段名”。
    const latentSize = latentSizeFor(
      sceneSpec?.aspect_ratio || "2:3",
      preset.latentLongEdge === 2048 || preset.latentLongEdge === 4096
        ? preset.latentLongEdge : 1024,
    );
    // V1.5/B2：prevTailDesc 兜底——事件没带时反查最近一条已完成视频槽的尾帧描述
    const prevTailDescForUse = prevTailDesc
      || resolvePrevTailDesc(messagesRef.current)?.lastFrameDesc || "";
    // V1.6/P5 首尾帧顺序链：先出首尾帧图（图片模板生图），双图 ready 再提视频。
    // 决策 A（2026-08-26 拍板）：首尾帧生图复用 preset.templateId，prompt=事件
    // firstFrameDesc/lastFrameDesc；reuse 免首帧生图（W2 已把上尾帧图复用为底图）；
    // 尾帧有事件图直接用。首帧生图失败 → 明确失败（视频必有首帧）；尾帧生图失败 →
    // 降级首帧单图（不挂死，后端 firstlast 缺尾帧有 warning）。
    let frameFirstImage = bridgeVideo ? (bridgePrevInput || bridgeOwnInput) : uploadedImage;
    let frameLastImage = bridgeVideo ? bridgeOwnInput : uploadedLastFrameImage;
    let firstFrameGenerated = false; // W3：首帧是否独立生图成功（决定要不要发转场任务）
    let frameFirstPromptId = "";
    let frameLastPromptId = "";
    // 2026-10-18 试跑期收集的双帧成稿（成稿直送富化主槽快照用；非试跑留空）
    let frameFirstDraft = "";
    let frameLastDraft = "";
    // 编译后帧提示词：提交 ComfyUI 用它，回填入库/上报 trace 必须同源（2026-08-29 验收：
    // 资产库显示帧描述原文的根因=入库链传了 firstFrameDesc/lastFrameDesc 原文）。
    let frameFirstPrompt = "";
    let frameLastPrompt = "";
    let frameFirstValueKeys: string[] = [];
    let frameLastValueKeys: string[] = [];
    let frameFirstMedia: ReturnType<typeof illustrationWorkflowMedia> | undefined;
    let frameLastMedia: ReturnType<typeof illustrationWorkflowMedia> | undefined;
    if (useFirstlastImages) {
      const frameTpl = templates.find((t) => t.id === primaryImageTemplateId);
      if (!frameTpl) {
        failSlot("configuration", "firstlast 首尾帧生图需要配置图片工作流模板");
        return;
      }
      const plan = planFirstlastFrameTasks({
        transition,
        prevTailUrl: resolvePrevTailDesc(messagesRef.current)?.lastFrameUrl,
        // 第 59 刀：段桥只做**首帧**（上一张画面）——尾帧 = 本锚点画面 = 主槽自己的图
        //（标准图提交），不重复生成。
        lastFrameDesc: isSegmentBridge ? "" : lastFrameDesc,
        firstFrameDesc, lastFrameUrl,
      });
      if (useVideo && !plan.canGenerateVideo) {
        failSlot("image_required", "firstlast 视频需要首帧图：既无上尾帧图可复用，也无首帧画面描述可生成");
        return;
      }
      if (!useVideo && !plan.tasks.length) {
        failSlot("image_required", "首尾帧生图缺少画面：既无上尾帧图可复用，也无首帧/尾帧画面描述");
        return;
      }
      // 第 100 刀：reuse 首帧（上尾帧图）是现成图，不在帧循环里——Ref2VA 的「图片1」
      // 仍要上传到视频机并把真实尺寸量给视频宽高（模板有 base_image 时上传段已办过，不重复）。
      const reuseFirstFrame = plan.tasks.some((task) => task.frame === "first" && task.kind === "reuse");
      if (mainIsVideo && reuseFirstFrame && needsFrameImage && !frameFirstImage && baseImageForUse) {
        try {
          const reuseSource = resolveBaseImageSource(baseImageForUse);
          const resp = await fetch(
            reuseSource.needsWrap ? localViewUrl(reuseSource.source) : reuseSource.source,
          );
          if (!resp.ok) throw new Error(`首帧底图读取失败：HTTP ${resp.status}`);
          const blob = await resp.blob();
          videoSize = alignSizeForVideoNode(await imagePixelSizeFromBlob(blob));
          const file = new File([blob], reuseSource.filename, { type: blob.type || "image/png" });
          frameFirstImage = (await uploadImage(file, comfyMainUrl)).name;
        } catch (error) {
          console.warn("[auto-video] reuse 首帧图上传失败，视频将缺少图片1", error);
        }
      }
      // 逐帧 LoRA（2026-08-30 用户反馈实锤：首帧画面是谢若冰、尾帧是星织恋，
      // 却整单都挂了状态栏在场角色的 LoRA）。一轮请求只解析一次 actors，但首/尾帧
      // 画面可能各是不同角色——按帧描述原文逐帧命中已配置角色；未命中回退请求级 actors。
      const frameMediaFor = (desc: string) => {
        const hits = knownActorNames.filter((name) => name && desc.includes(name));
        return illustrationWorkflowMedia(preset, hits.length ? hits : resolvedActors, cardNames);
      };
      const buildFrameValues = (desc: string, media = workflowMedia) => firstlastFrameValues(
        frameTpl.exposed, desc,
        {
          negativePrompt: preset.negativePrompt,
          loraName: media.loraName,
          loraWeight: media.loraWeight,
          baseImage: media.baseImage,
        },
        latentSize,
      );
      // 帧提示词同构编译：一次调用出两帧成品（时点提取+同一 Profile 编译器）。
      // 2026-10-18：快照带双帧成稿 ⇒ 跳过 LLM 编译（compileFramePrompt 逐字采用）。
      if (sceneSpec && !finalFrameDrafts) {
        const frameDescs: { first?: string; last?: string } = {};
        for (const task of plan.tasks) {
          if (task.kind === "generate") frameDescs[task.frame] = task.desc;
        }
        if (frameDescs.first || frameDescs.last) {
          mark("compile", "start", "frames");
          try {
            const compiled = await genFramePrompts(
              promptProfile,
              {
                ...sceneSpec, actors: resolvedActors, character_lora: characterLora,
                repo_id: repo?.id || "", thread_id: repo?.id || "", turn_id: turnId,
              },
              frameDescs,
              { ...chat, proxyUrl: modelProxies.chatProxyUrl },
              {
                presetDir: settings.presetDir,
                presetName: settings.activePresetName,
                userName: effectivePersona.name,
              },
            );
            for (const frame of ["first", "last"] as const) {
              const item = compiled.frames[frame];
              if (item?.prompt?.trim()) frameCompiled[frame] = item.prompt;
            }
            mark("compile", "ok", "frames");
          } catch (error) {
            mark("compile", "error", error instanceof Error ? error.message : "frames");
            console.warn("[auto-video] 帧提示词同构编译失败，降级帧描述原文", error);
          }
        }
      }
      for (const task of plan.tasks) {
        if (task.kind === "reuse" || task.kind === "existing") continue; // 现成图已在上传段处理
        const isFirst = task.frame === "first";
        try {
          const framePrompt = compileFramePrompt(task.frame, task.desc);
          const frameMedia = frameMediaFor(task.desc);
          const frameLoras = frameMedia.loras.map(({ name, weight }) => ({ name, weight }));
          const frameValues = buildFrameValues(framePrompt, frameMedia);
          if (promptOnly) {
            // 试跑：该帧提示词照常编译并上报 trace，但不提交 ComfyUI。
            // `frameFirstPromptId` 保持空 ⇒ 下游槽位回填/转场/正片一并短路（无悬挂槽）。
            // 2026-10-18：收集成稿，循环结束后富化主槽快照（finalFramePrompts）。
            if (isFirst) frameFirstDraft = framePrompt; else frameLastDraft = framePrompt;
            void reportIllustrationSubmission({
              threadId, repoId: repo?.id || threadId, turnId, messageId,
              slotId: `${slotId}${isFirst ? ":first" : ":last"}`,
              templateId: primaryImageTemplateId, promptId: "", prompt: framePrompt, promptProfile,
              loraName: frameMedia.loraName, loraWeight: frameMedia.loraWeight,
              latentWidth: latentSize.width, latentHeight: latentSize.height,
              loraMode: preset.loraMode || "single",
              loraNames: frameLoras.map((item) => item.name),
              valueKeys: Object.keys(frameValues).sort(), source,
            }).catch(() => undefined);
            continue;
          }
          const recordIds = (res: { prompt_id: string }) => {
            if (isFirst) { frameFirstPromptId = res.prompt_id; frameFirstPrompt = framePrompt; frameFirstValueKeys = Object.keys(frameValues).sort(); frameFirstMedia = frameMedia; }
            else { frameLastPromptId = res.prompt_id; frameLastPrompt = framePrompt; frameLastValueKeys = Object.keys(frameValues).sort(); frameLastMedia = frameMedia; }
          };
          const runOnce = async (): Promise<{ prompt_id: string }> => {
            const res = await submitWorkflow(
              primaryImageTemplateId, frameValues, comfyImageUrl,
              framePrompt, frameLoras, preset.loraMode || "single",
            );
            const pid = res.prompt_id;
            if (!pid) throw new Error("ComfyUI 没有返回任务 ID");
            recordIds({ prompt_id: pid });
            return { prompt_id: pid };
          };
          // 提交异常（空回执/超时/服务端拒绝）时任务可能已被 ComfyUI 接收：不得无 ID 中断或自动重提，
          // 直接交给外层失败槽，由用户手动重新生成（P6.1）。
          let r = await runOnce();
          let outcome = await pollWorkflowResult(r.prompt_id, comfyImageUrl, "image");
          if (outcome.kind === "stalled") {
            // 卡死自愈（2026-08-29 用户需求）：队列无节点运转 → 删除坏死任务（清队列+中断），
            // 自动重新提交一次；再卡死才按失败处理。上限 1 次防循环。
            await interruptComfy(comfyImageUrl, r.prompt_id).catch(() => undefined);
            r = await runOnce();
            outcome = await pollWorkflowResult(r.prompt_id, comfyImageUrl, "image");
          }
          if (outcome.kind !== "complete" || !outcome.result.images[0]) {
            throw new Error(outcome.kind === "failed" || outcome.kind === "stalled"
              ? outcome.error : "生图未产出图像");
          }
          const outputImg = outcome.result.images[0];
          // 帧图由**图片机**产出、由**视频机**引用（正片首尾帧 / 段桥转场的「图片1」）。
          // 两台同一台 ⇒ 沿用原路（产物图挪进本机 input）；不同机 ⇒ 这个名字在视频机上不存在，
          // 必须把字节经后端代理取回、再上传到视频机的 input，否则正片/转场取不到首尾帧。
          const inputName = useVideo && !sameComfyUrl(comfyImageUrl, comfyVideoUrl)
            ? await uploadRemoteImageToInput(viewUrl(outputImg, comfyImageUrl), comfyVideoUrl)
            : await moveComfyOutputToInput(outputImg, comfyImageUrl);
          // 第 100 刀：视频宽高必须等于真正的图片1（这一帧刚生成的首帧），
          // 而不是事件里反查到的旧底图。量不到就保留模板默认，绝不猜。
          if (isFirst && needsVideoSize) {
            try {
              const resp = await fetch(viewUrl(outputImg, comfyImageUrl));
              if (resp.ok) {
                videoSize = alignSizeForVideoNode(await imagePixelSizeFromBlob(await resp.blob()));
              }
            } catch (error) {
              console.warn("[auto-video] 首帧尺寸测量失败，视频宽高保留模板默认", error);
            }
          }
          if (isFirst) { frameFirstImage = inputName; firstFrameGenerated = true; }
          else frameLastImage = inputName;
        } catch (error) {
          const message = error instanceof Error ? error.message : "首尾帧生图失败";
          if (isFirst) { failSlot("frame_gen", `首帧生图失败：${message}`); return; }
          // 尾帧生图失败：视频模式降级首帧单图（视频还能出，不挂死）；独立图片模式尾帧=楼层
          // 唯一新画面，静默降级会让主槽 pending 悬挂（刷新后变孤儿槽被清理，用户完全无感
          // ——2026-08-29 验收「什么图片都没有」实锤），必须显式失败。
          if (!useVideo) { failSlot("frame_gen", `尾帧生图失败：${message}`); return; }
          console.warn("[auto-video] 尾帧生图失败，降级首帧单图", { message });
        }
      }
      // 2026-10-18 成稿直送：试跑模式下把双帧成稿写进主槽快照 ⇒「重新生成」逐字提交
      // 两帧（首尾帧图片模式不进主提交块，主槽无 finalPrompt，成稿只在这里富化）。
      // 与 314 行的早期标记同 stage/同文案 ⇒ 槽位视觉不变，仅快照多带成稿。
      if (promptOnly && (frameFirstDraft || frameLastDraft)) {
        setMessages((current) => markMediaSlotFailed(
          current, messageId, slotId, "prompt_only",
          mainIsVideo ? PROMPT_ONLY_VIDEO_NOTE : PROMPT_ONLY_NOTE,
          { ...retrySnapshot, finalFramePrompts: { first: frameFirstDraft, last: frameLastDraft } },
        ));
      }
      // V1.6/P5+ 独立图片模式回填（2026-08-28 拍板）：双帧图经 pollResult 走既有回填+入库全链。
      // useVideo 时主槽留给视频正片（避免同槽双 pollResult 竞态），双帧图走 :first/:last 副槽；
      // 仅图片模式时主槽=本楼层新画面（layout.main），尾帧新图进 :last。
      const layout = firstlastSlotLayout(plan);
      if (layout) {
        const lastSlotId = `${slotId}:last`;
        const frameTarget = (sid: string) => ({ messageId, slotId: sid, background: true as const });
        // 逐帧重生成快照（2026-09-22 补）：帧路径此前 `pollResult` 第 2/3 参传 `[]`/`undefined`，
        // 槽位因此**没有 regeneration** ⇒ 帧卡上的「重新生图」走 legacy 兜底（按资产库提示词
        // 提交一张**普通插画**：模板/逐帧 LoRA/尺寸全不是那一帧的，即「换成不同档的图」），
        // 「重新生图（含提示词）」也无从预填。材料本就齐全（framePrompt + frameMedia +
        // buildFrameValues 同输入同输出），这里按帧补齐，与主路径（高潮点）对齐。
        const frameOutputNodeIds = frameTpl.primary_output_node_id ? [frameTpl.primary_output_node_id] : [];
        const frameRegenSnapshot = (
          framePrompt: string,
          media: ReturnType<typeof illustrationWorkflowMedia> | undefined,
        ) => templateRegenerationSnapshot(
          primaryImageTemplateId,
          buildFrameValues(framePrompt, media ?? workflowMedia),
          comfyImageUrl,
          frameOutputNodeIds,
          framePrompt,
          (media ?? workflowMedia).loras.map(({ name, weight }) => ({ name, weight })),
          preset.loraMode || "single",
        );
        const reportFrame = (
          promptId: string, sid: string, framePrompt: string, keys: string[],
          media: ReturnType<typeof illustrationWorkflowMedia> = workflowMedia,
        ) => {
          void reportIllustrationSubmission({
            threadId, repoId: repo?.id || threadId, turnId, messageId, slotId: sid,
            templateId: primaryImageTemplateId, promptId, prompt: framePrompt, promptProfile,
            loraName: media.loraName, loraWeight: media.loraWeight,
            latentWidth: latentSize.width, latentHeight: latentSize.height,
            loraMode: preset.loraMode || "single",
            loraNames: media.loras.map(({ name }) => name),
            valueKeys: keys,
            source,
          }).catch(() => undefined);
        };
        if (useVideo) {
          // 视频模式：主槽=正片（C 段提交），双帧图入 :first/:last 副槽（reuse 首帧复用上楼图，无新图不建槽）
          if (layout.main === "first_prompt" && frameFirstPromptId) {
            // 第 34 刀：首帧图固定落在**正文第一段下方**（`at: "start"`）；尾帧图（:last）仍落末段末。
            setMessages((current) => appendImageSlot(current, messageId, `${slotId}:first`, frameFirstPrompt, "start"));
            pollResult(frameFirstPromptId, frameOutputNodeIds, frameRegenSnapshot(frameFirstPrompt, frameFirstMedia), frameTarget(`${slotId}:first`), frameFirstPrompt, "image");
            reportFrame(frameFirstPromptId, `${slotId}:first`, frameFirstPrompt, frameFirstValueKeys, frameFirstMedia);
          }
          if (frameLastPromptId) {
            setMessages((current) => appendImageSlot(current, messageId, lastSlotId, frameLastPrompt));
            pollResult(frameLastPromptId, frameOutputNodeIds, frameRegenSnapshot(frameLastPrompt, frameLastMedia), frameTarget(lastSlotId), frameLastPrompt, "image");
            reportFrame(frameLastPromptId, lastSlotId, frameLastPrompt, frameLastValueKeys, frameLastMedia);
          }
        } else {
          // 独立图片模式：主槽=本楼层新画面，尾帧新图进 :last
          if (layout.main === "first_prompt" && frameFirstPromptId) {
            pollResult(frameFirstPromptId, frameOutputNodeIds, frameRegenSnapshot(frameFirstPrompt, frameFirstMedia), frameTarget(slotId), frameFirstPrompt, "image");
            reportFrame(frameFirstPromptId, slotId, frameFirstPrompt, frameFirstValueKeys, frameFirstMedia);
          } else if (layout.main === "last_prompt" && frameLastPromptId) {
            pollResult(frameLastPromptId, frameOutputNodeIds, frameRegenSnapshot(frameLastPrompt, frameLastMedia), frameTarget(slotId), frameLastPrompt, "image");
            reportFrame(frameLastPromptId, slotId, frameLastPrompt, frameLastValueKeys, frameLastMedia);
          } else if (layout.main === "last_frame_url" && lastFrameUrl) {
            setMessages((current) => resolveMediaSlot(current, messageId, slotId, lastFrameUrl, "image"));
          } else if (layout.main === "prev_tail_url") {
            const url = resolvePrevTailDesc(messagesRef.current)?.lastFrameUrl;
            if (url) setMessages((current) => resolveMediaSlot(current, messageId, slotId, url, "image"));
          }
          if (layout.lastSlot && frameLastPromptId) {
            // 2026-09-22 修复：本分支曾传 lastFrameDesc（中文原文）⇒ 资产库显示帧描述原文
            // 而非编译后提示词（2026-08-29 同类修复只补了视频分支，这里漏了）。三处必须与
            // 实际提交 ComfyUI 的 frameLastPrompt 同源，且 media 同源（逐帧 LoRA）。
            setMessages((current) => appendImageSlot(current, messageId, lastSlotId, frameLastPrompt));
            pollResult(frameLastPromptId, frameOutputNodeIds, frameRegenSnapshot(frameLastPrompt, frameLastMedia), frameTarget(lastSlotId), frameLastPrompt, "image");
            reportFrame(frameLastPromptId, lastSlotId, frameLastPrompt, frameLastValueKeys, frameLastMedia);
          }
        }
      }
    }
    // W3 转场任务（2 任务排队）：firstlast + 首帧独立生成（非 reuse）+ 后端下发转场提示词 →
    // 先提交转场视频（图片1=上尾帧、图片2=当前首帧），正片随后提交（ComfyUI 队列顺序执行）。
    // 坑F：无上尾帧图 → 降级文字转场（不拦截）；转场失败/提交失败 → 不挂死正片（仅槽位标失败）。
    // 第 74 刀：段桥不再走这里——它的视频改挂在本槽图片正下方（bridgeVideoChain），判据
    // `firstFrameGenerated` 天然把它挡在门外（段桥已不进帧循环），这里只服务**主槽正片**的跨楼层转场。
    if (!promptOnly && useVideo && videoMode === "firstlast" && transition !== "reuse"
        && transitionVideoPrompt && firstFrameGenerated) {
      const transitionSlotId = `${slotId}:transition`;
      const prevTailRef = resolvePrevTailDesc(messagesRef.current);
      let prevTailInput = "";
      if (prevTailRef?.lastFrameUrl) {
        try {
          // 同底图归一口径：上尾帧可能已是 local-view/data: 地址，只有裸路径才包装。
          const prevTailSource = resolveBaseImageSource(prevTailRef.lastFrameUrl);
          prevTailInput = await uploadRemoteImageToInput(
            prevTailSource.needsWrap ? localViewUrl(prevTailSource.source) : prevTailSource.source,
            comfyVideoUrl,
          );
        } catch (error) {
          console.warn("[auto-video] 上尾帧图上传失败，转场降级文字转场", error);
        }
      }
      setMessages((current) => appendTransitionSlot(
        current, messageId, transitionSlotId, transitionVideoPrompt, transitionVideoParams,
      ));
      const transitionValues = transitionVideoValues(
        exposed, transitionVideoPrompt,
        { negativePrompt: preset.negativePrompt, loraName, loraWeight },
        latentSize,
        {
          transitionDurationHint: preset.transitionDurationHint,
          camera: preset.videoCamera,
          prevTailDesc: prevTailDescForUse,
          firstFrameDesc,
          prevTailImage: prevTailInput || undefined,
          firstFrameImage: frameFirstImage,
          referenceImages,
        },
      );
      try {
        const rt = await submitWorkflow(
          preset.videoTemplateId!, transitionValues, comfyVideoUrl,
          transitionVideoPrompt, loras.map(({ name, weight }) => ({ name, weight })),
          preset.loraMode || "single",
        );
        if (rt.prompt_id) {
          setMessages((current) => bindMediaSlotPrompt(
            current, messageId, transitionSlotId, rt.prompt_id!,
          ));
          const transitionOutputNodeIds = tpl?.primary_output_node_id
            ? [tpl?.primary_output_node_id] : [];
          pollResult(rt.prompt_id, transitionOutputNodeIds, undefined,
            { messageId, slotId: transitionSlotId, background: true as const },
            transitionVideoPrompt, "video", undefined, comfyVideoUrl);
        }
      } catch (error) {
        discardFailedIllustration(messageId, transitionSlotId, "transition",
          error instanceof Error ? error.message : "转场视频提交失败");
        console.warn("[auto-video] 转场视频提交失败，正片照常", error);
      }
    }
    // 高潮两段链的视频副槽（图片正下方）：主槽出图 → 本函数等成图 → 用成图当首帧提视频。
    // 单独 try/catch：视频侧任何失败只标坏**视频槽**，绝不回头把已成功的图片槽判失败。
    const videoSlotId = `${slotId}:video`;
    const moveSlotId = `${slotId}:move`;
    const shotMeta: ShotSlotMeta | undefined = isShotSequence
      ? { shotSequenceId, shotIndex, shotTotal, shotType, shotPhase: "outgoing" }
      : undefined;
    const incomingMeta: ShotSlotMeta | undefined = isShotSequence && incomingShotIndex !== undefined
      ? { shotSequenceId, shotIndex: incomingShotIndex, shotTotal, shotType: "move", shotPhase: "incoming" }
      : undefined;
    const chainClimaxVideo = async (
      imagePromptId: string, targetSlotId = videoSlotId, knownImageUrl = "",
    ) => {
      setMessages((current) => appendVideoSlotAfter(
        current, messageId, targetSlotId, slotId, videoPrompt, videoParams, shotMeta,
      ));
      try {
        // 第 134 刀：云端通道的成图地址已同步拿到 ⇒ 跳过 ComfyUI 轮询。
        // 空串（ComfyUI 路径）⇒ 下方轮询逐字节不变。
        let imageUrl = knownImageUrl;
        if (!imageUrl) {
          // 与首尾帧帧循环同款：先自行轮询拿到成图文件名（pollResult 那条只管回填/入库）。
          const outcome = await pollWorkflowResult(imagePromptId, comfyImageUrl, "image");
          const outputImg = outcome.kind === "complete" ? outcome.result.images?.[0] : undefined;
          if (!outputImg) {
            throw new Error(outcome.kind === "failed" || outcome.kind === "stalled"
              ? outcome.error : "首帧图未产出，视频未提交");
          }
          imageUrl = viewUrl(outputImg, comfyImageUrl);
        }
        await submitIllustration({
          ...retrySnapshot,
          slotId: targetSlotId,
          // 视频提示词逐字用事件带来的成稿（后端 video_prompt 编译，不再过图片 Profile）。
          prompt: videoPrompt || prompt,
          videoPrompt,
          videoOnly: true,
          eventVideoMode: videoMode,
          videoBaseUrl: imageUrl,
          videoBaseSlotId: slotId,
          // 副槽由本链创建，不能再走自动认领（claim 只认后端发过的槽）。
          source: "manual",
        });
      } catch (error) {
        setMessages((current) => markMediaSlotFailed(
          current, messageId, targetSlotId, "video_chain",
          error instanceof Error ? error.message : "视频提交链失败",
          // 首帧都没出来 ⇒ 视频槽的「重新生成」= 整条链重跑（图回主槽、视频回本槽）。
          retrySnapshot,
        ));
      }
    };
    // 第 74 刀（2026-10-31 用户定案「前面的图片放首帧后面的图片放尾帧生成视频」）：段桥视频副槽。
    // 与高潮两段链同构（主槽出本锚点画面的图 → 图正下方挂视频槽），差别只在双帧来源：
    // 图片1＝**上一张画面的成图**（后端按正文序标注的 bridgePrevSlotId）、图片2＝本槽成图。
    // 上一张与本张分属两条独立链（多批事件逐条 fire-and-forget）⇒ 完成先后不保证，故先做
    // **有界等待**；本楼层没有前一张（该桥排在主图之前）⇒ 退回**上一楼层的尾帧成图**，
    // 与后端 `_wb_bridge_chain` 的起点回退同源；再取不到 ⇒ 交空串、退「高潮片段延续」
    //（两帧同本图，第 59 刀定案）：既不空图提交，也绝不让视频槽永远 pending。
    const chainBridgeVideo = async (
      imagePromptId: string, targetSlotId = videoSlotId, knownImageUrl = "",
    ) => {
      setMessages((current) => appendVideoSlotAfter(
        current, messageId, targetSlotId, slotId, transitionVideoPrompt, transitionVideoParams,
        incomingMeta,
      ));
      try {
        // 第 134 刀：云端通道已同步拿到本画面成图 ⇒ 跳过 ComfyUI 轮询（空串＝原路）。
        let imageUrl = knownImageUrl;
        if (!imageUrl) {
          const outcome = await pollWorkflowResult(imagePromptId, comfyImageUrl, "image");
          const outputImg = outcome.kind === "complete" ? outcome.result.images?.[0] : undefined;
          if (!outputImg) {
            throw new Error(outcome.kind === "failed" || outcome.kind === "stalled"
              ? outcome.error : "本画面成图未产出，衔接视频未提交");
          }
          imageUrl = viewUrl(outputImg, comfyImageUrl);
        }
        // 读槽位走 setMessages 的函数式更新（返回同一数组 ⇒ React 直接 bail out，不触发渲染）：
        // messagesRef 要等下一次渲染才同步，而这里是异步循环，必须拿最新状态。
        const readSlotMedia = (sid: string) => {
          let latest = messagesRef.current;
          setMessages((current) => { latest = current; return current; });
          return findMediaSlotState(latest, messageId, sid);
        };
        const prevImageUrl = bridgePrevSlotId
          ? await waitForSlotMedia(readSlotMedia, bridgePrevSlotId)
          : (resolvePrevTailDesc(messagesRef.current)?.lastFrameUrl || "");
        await submitIllustration({
          ...retrySnapshot,
          slotId: targetSlotId,
          // 提示词逐字用事件带来的转场成稿（后端 mode="transition"/"shot_move" 编译）。
          prompt: transitionVideoPrompt || prompt,
          videoPrompt: transitionVideoPrompt,
          videoParams: transitionVideoParams || videoParams,
          videoOnly: true,
          bridgeVideo: true,
          bridgePrevImageUrl: prevImageUrl,
          eventVideoMode: videoMode,
          videoBaseUrl: imageUrl,
          // 入库的 derived_from 记本槽图（= 终点帧，也是视频所在那一格正上方的图）。
          videoBaseSlotId: slotId,
          // 副槽由本链创建，不能再走自动认领（claim 只认后端发过的槽）。
          source: "manual",
        });
      } catch (error) {
        setMessages((current) => markMediaSlotFailed(
          current, messageId, targetSlotId, "video_chain",
          error instanceof Error ? error.message : "衔接视频提交链失败",
          retrySnapshot,
        ));
      }
    };
    // 第 100 刀（用户口径：拼接完的音频作为剧情内的角色对话音频上传）：把本轮 TTS 分条
    // 按顺序拼成整条、上传到视频机 input，作 Ref2VA 的参考音轨。只在正片视频 + 模板真的
    // 暴露参考音频槽时准备；等待有界，失败一律交空串 ⇒ 不带音频提交，提示词里也绝不
    // 出现引用不存在音轨的 `<Audio 1>` 对白块。
    let referenceAudioName = "";
    if (mainIsVideo && videoDialogue && supportsReferenceAudio && !promptOnly && !cloudChannel) {
      if (threadId === "home") {
        console.warn("[auto-video] 首页草稿区没有会话快照，参考音频无法拼接");
      } else {
        referenceAudioName = await prepareDialogueAudio(
          {
            readParts: () => messagesRef.current.find((item) => item.id === messageId)?.parts || [],
            mergeMerged: async (force) => {
              const res = await mergeAudio({ threadId, messageId, force });
              return res.ok ? res.url || "" : "";
            },
            fetchBlob: async (url) => {
              const resp = await fetch(url);
              if (!resp.ok) throw new Error(`对白音频读取失败：HTTP ${resp.status}`);
              return resp.blob();
            },
            upload: async (blob, filename) => {
              const file = new File([blob], filename, { type: blob.type || "audio/flac" });
              return (await uploadImage(file, comfyMainUrl)).name;
            },
            warn: (message, detail) => console.warn(`[auto-video] ${message}`, detail),
          },
          dialogueAudioJobs,
          `${threadId}:${messageId}:${comfyMainUrl}`,
        );
      }
    } else if (mainIsVideo && videoDialogue && !supportsReferenceAudio && !promptOnly) {
      console.warn("[auto-video] 视频模板没有参考音频槽（reference_audio），对白录音不会生效");
    }
    // V1.6/P5+：首尾帧独立图片模式（无视频）不出高潮主图/正片——双帧图已回填，主槽语义已被占用。
    if (!(useFirstlastImages && !useVideo)) {
    // 第 100 刀：对白块只在参考音频真的上传成功后才追加（否则引用不存在的音轨）。
    const dialogueBlock = referenceAudioName && videoDialogue?.text ? videoDialogue.text : "";
    let effectiveVideoPrompt = mainIsVideo && videoPrompt ? videoPrompt : "";
    if (shotReferenceGeneration && !sceneLinked && !promptOnly && !cloudChannel) {
      effectiveVideoPrompt = trimShotRoleReferencePrompt(effectiveVideoPrompt, successfulReferenceIndexes);
    }
    if (effectiveVideoPrompt && dialogueBlock) effectiveVideoPrompt = `${effectiveVideoPrompt}\n\n${dialogueBlock}`;
    // Ref2VA 的提示词常挂在通用 prompt 槽（节点自己的 prompt 字段）而非 video_prompt
    // ⇒ 视频成稿（含对白时间轴）必须写进 prompt，否则视频模型读到的是插图提示词。
    const videoPromptBound = exposed.some((f) => workflowFieldBinding(f) === "video_prompt");
    const submittedPrompt = mainIsVideo ? (effectiveVideoPrompt || prompt) : prompt;
    const values = illustrationTemplateValues(exposed, {
      prompt: mainIsVideo && !videoPromptBound ? submittedPrompt : prompt, negativePrompt, loraName, loraWeight, baseImage: uploadedImage,
      latentSize,
      // 时长：用户显式预设 > 后端按剧情判定的秒数（2026-10-31）；都无则保留模板默认。
      // 段桥（第 74 刀）改按**转场**时长口径（与 W3 转场块同一 preset.transitionDurationHint 优先）。
      videoDuration: mainIsVideo
        ? ((bridgeVideo && preset.transitionDurationHint) || resolveVideoDuration(preset, videoParams))
        : undefined,
      videoCamera: mainIsVideo ? preset.videoCamera : undefined,
      // V1.5/B1 视频模式 + 首尾帧描述：有值才传（模板无 exposed binding 时自然忽略）
      // 第 59 刀：段桥的主槽=普通图（本锚点画面）⇒ 视频字段全部不传
      videoMode: mainIsVideo ? videoMode : undefined,
      firstFrameDesc: mainIsVideo && firstFrameDesc ? firstFrameDesc : undefined,
      lastFrameDesc: mainIsVideo && lastFrameDesc ? lastFrameDesc : undefined,
      prevTailDesc: mainIsVideo && prevTailDescForUse ? prevTailDescForUse : undefined,
      lastFrameUrl: mainIsVideo && lastFrameUrl ? lastFrameUrl : undefined,
      // V1.5/B3 双帧图：V1.6/P5 首尾帧顺序链后，首帧=生成的图（兜底底图），尾帧=生成的图（兜底事件图）
      firstFrameImage: useVideo && frameFirstImage ? frameFirstImage : undefined,
      lastFrameImage: useVideo && frameLastImage ? frameLastImage : undefined,
      // V1.5 默认开放：后端编译的 climax 视频提示词（仅视频分支注入；无模板时仍留在槽位供测试核对）
      videoPrompt: mainIsVideo && effectiveVideoPrompt ? effectiveVideoPrompt : undefined,
      // 视频输出宽高 = 刚量到的首帧真实尺寸（仅视频提交；图片模板没有这两键，自然忽略）
      videoSize: mainIsVideo ? videoSize : undefined,
      // 第 94 刀：图片3、4、5… = 在场角色参考图（仅有参考槽的视频模板消费）。
      // 2026-11-12：图片模板（AIO Identity Edit）也消费 REF Image 1/2；图片分支传角色底图，
      // 模板没有 reference_image_* 时 illustrationTemplateValues 自然忽略。
      referenceImages: mainIsVideo
        ? (referenceGeneration ? referenceImages : undefined)
        : imageReferencesForUse,
      // 第 100 刀：音频1、2、3… = 本轮对白录音（拼好的整条），仅有参考音频槽的模板消费
      referenceAudios: referenceAudioName ? [referenceAudioName] : undefined,
    });
    try {
      // V1.1 红线：视频模板 LoRA 不自动接线（loader 结构各异），只认模板自身暴露字段；
      // 图片分支维持既有 loraStack 注入合同。第 59 刀：段桥主槽=普通图 ⇒ 图片 LoRA 照常。
      const loraStack = mainIsVideo ? [] : loras.map(({ name, weight }) => ({ name, weight }));
      const loraMode = mainIsVideo ? "none" : (preset.loraMode || "single");
      // 两段链视频副槽的成稿与参数：高潮＝正片成稿（video_prompt）、段桥＝转场成稿
      //（transition_video_prompt）。第 74 刀：试跑面必须两支都摆出来，否则审查只看得到图。
      // 全局分镜：本镜正片在 `video_prompt`，进入运镜在 `transition_video_prompt` ⇒ 优先正片。
      const chainVideoPrompt = climaxVideoChain
        ? videoPrompt
        : bridgeVideoChain ? transitionVideoPrompt : (videoPrompt || transitionVideoPrompt);
      const chainVideoParams = climaxVideoChain
        ? videoParams
        : bridgeVideoChain ? transitionVideoParams : (videoParams || transitionVideoParams);
      if (promptOnly) {
        // 试跑：主图/正片（含 video 分支）的成稿上报 trace，不查 ComfyUI、不提交、不轮询。
        // 2026-10-18 成稿直送：把编译成稿写进槽位快照 ⇒「重新生成」逐字提交 ComfyUI
        // （首尾帧图片模式不进此块——主槽无成稿，双帧成稿在帧循环末尾富化）。
        setMessages((current) => markMediaSlotFailed(
          current, messageId, slotId, "prompt_only",
          mainIsVideo ? PROMPT_ONLY_VIDEO_NOTE : PROMPT_ONLY_NOTE,
          { ...retrySnapshot, finalPrompt: submittedPrompt },
        ));
        if (trialVideoChain) {
          // 试跑也要把视频槽摆出来（就在图片正下方）：带**主槽同一份**成稿快照 ⇒
          // 点它的「重新生成」= 用成稿出图 → 图成后照常接视频。
          // 视频提示词本就从事件逐字带来（不经 Profile 编译），无需另存成稿。
          // 第 150 刀审计：shots 也走这条（此前只有 climax/bridge ⇒ 试跑没有视频栏）。
          setMessages((current) => appendVideoSlotAfter(
            current, messageId, videoSlotId, slotId, chainVideoPrompt, chainVideoParams,
            shotMeta,
          ));
          setMessages((current) => markMediaSlotFailed(
            current, messageId, videoSlotId, "prompt_only", PROMPT_ONLY_VIDEO_NOTE,
            { ...retrySnapshot, finalPrompt: prompt },
          ));
        }
        void reportIllustrationSubmission({
          threadId, repoId: repo?.id || threadId, turnId, messageId, slotId,
          templateId: chosenId, promptId: "", prompt: submittedPrompt, promptProfile,
          loraName, loraWeight, latentWidth: latentSize.width, latentHeight: latentSize.height,
          loraMode, loraNames: loraStack.map((item) => item.name),
          valueKeys: Object.keys(values).sort(),
          source,
        }).catch(() => undefined);
        if (trialVideoChain) {
          // 视频提示词也上报 trace（promptId 空=未提交）：试跑的产出必须**图片与视频两条都有**，
          // 否则审查界面只看得到图片成稿，视频成稿无处核对（2026-10-31 用户需求原话）。
          void reportIllustrationSubmission({
            threadId, repoId: repo?.id || threadId, turnId, messageId, slotId: videoSlotId,
            templateId: preset.videoTemplateId || "", promptId: "", prompt: chainVideoPrompt, promptProfile,
            loraName, loraWeight, latentWidth: latentSize.width, latentHeight: latentSize.height,
            loraMode: "none", loraNames: [],
            valueKeys: [],
            source,
          }).catch(() => undefined);
        }
        return;
      }
      if (cloudChannel) {
        // 第 134 刀：该槽被用户显式关闭 ComfyUI 模板 ⇒ 改走设置里的云端模型。
        // 整段不碰 ComfyUI（不探活、不上传、不提交）；地址同步拿到 ⇒ 直接回填槽位。
        // ⛔ 缺模型绝不静默回落 ComfyUI——那是无视用户的显式选择。
        const cloudModel = mainIsVideo ? videoModel : genModel;
        if (!cloudModel?.baseUrl || !cloudModel.modelName) {
          failSlot("configuration", mainIsVideo
            ? "已关闭 ComfyUI 视频模板，但设置里没有可用的云端视频模型（设置 → 视频模型）"
            : "已关闭 ComfyUI 图片模板，但设置里没有可用的云端生图模型（设置 → 生图模型）");
          return;
        }
        mark("submit", "start");
        const persist = {
          threadId, repoId: repo?.id || threadId, outputDir: settings.outputDir,
          // 带槽位 ⇒ 后端原位回填**已认领**的槽；只 append 新消息会让刷新后复活「生成中」。
          target: { messageId, slotId },
        };
        let cloudUrl = "";
        let cloudId = "";
        let cloudRegeneration: RegenerationSnapshot | undefined;
        let slotResolved = true;
        if (mainIsVideo) {
          const cloudVideoBase = sceneLinked ? sceneImage : videoBaseRef?.url || videoBaseUrl;
          if (videoMode === "shots" && !cloudVideoBase) {
            failSlot("image_required", "本镜分镜图尚未就绪，视频未提交");
            return;
          }
          const cloudVideoImages = cloudVideoBase ? [cloudVideoBase] : [];
          if (shotReferenceGeneration) {
            cloudVideoImages.push(...referencePlan.refs.map((ref) => ref.source));
          }
          const rec = await generateVideo({
            prompt: submittedPrompt, images: cloudVideoImages,
            model: cloudModel, proxyUrl: modelProxies.videoProxyUrl, size,
          }, persist);
          cloudUrl = rec.url; cloudId = rec.id; slotResolved = rec.slot_resolved !== false;
        } else {
          const cloudImageReferences = referenceImageMode && shotSceneReference?.image_path
            ? [shotSceneReference.image_path, ...imageReferenceMaterials.map((material) => material.image_path)]
            : [];
          const snapshot: AiImageRegeneration = {
            kind: "ai-image", prompt: submittedPrompt, images: cloudImageReferences, size, quality: imageQuality,
            model: { baseUrl: cloudModel.baseUrl, modelName: cloudModel.modelName },
          };
          const rec = await regenerateImage(snapshot, {
            apiKey: cloudModel.apiKey, proxyUrl: modelProxies.genProxyUrl,
          }, { ...persist, embed: embedModel, embedProxyUrl: modelProxies.embedProxyUrl });
          cloudUrl = rec.url; cloudId = rec.id; slotResolved = rec.slot_resolved !== false;
          cloudRegeneration = rec.regeneration || snapshot;
        }
        mark("submit", "ok", cloudModel.modelName);
        if (!slotResolved) {
          console.warn("[auto-illustration] 云端产物已落盘，但服务端槽位回填未命中", messageId, slotId);
        }
        setMessages((current) => resolveMediaSlot(
          current, messageId, slotId, cloudUrl, mainIsVideo ? "video" : "image",
          cloudRegeneration, cloudId,
        ));
        // 成稿照报 trace（promptId 空＝没提交 ComfyUI，templateId 空＝没用模板）：
        // 审查面要能看到云端这一轮的实际成稿，不能因为换了通道就从 trace 里消失。
        void reportIllustrationSubmission({
          threadId, repoId: repo?.id || threadId, turnId, messageId, slotId,
          templateId: "", promptId: "", prompt: submittedPrompt, promptProfile,
          loraName, loraWeight, latentWidth: latentSize.width, latentHeight: latentSize.height,
          loraMode, loraNames: loraStack.map((item) => item.name),
          valueKeys: [], source,
        }).catch(() => undefined);
        if (!mainIsVideo && isShotSequence && useVideo && !videoOnly) {
          // 与 ComfyUI 路径同一套槽序（成片序）：进入本锚点的 move 先建槽，再建本锚点 outgoing。
          // 成图地址已在手 ⇒ 传 knownImageUrl，副槽不再去轮询 ComfyUI。
          if (incomingShotType === "move" && transitionVideoPrompt) {
            void chainBridgeVideo("", moveSlotId, cloudUrl);
          }
          if (videoPrompt && (shotType === "establish" || shotType === "cut" || shotType === "move" || shotType === "move_single")) {
            void chainClimaxVideo("", videoSlotId, cloudUrl);
          }
        }
        return;
      }
      // submit 计时段含 ComfyUI 探活 + 队列等待：这段正是历史上「卡 4 分钟」的嫌疑区。
      mark("submit", "start");
      // ComfyUI 没启动时不丢任务：与拍设定妆共用同一条等待队列，启动后继续提交。
      const ready = await ensureComfyReady(comfyMainUrl, { timeoutMs: 10 * 60 * 1000 });
      if (!ready) {
        failSlot("comfyui_status", "ComfyUI 启动超时，任务未提交");
        return;
      }
      const r = await enqueueSubmitTo(comfyMainUrl, () => submitWorkflow(
        chosenId, values, comfyMainUrl, submittedPrompt, loraStack, loraMode,
      ));
      mark("submit", "ok", chosenId);
      if (r.prompt_id) {
        void reportIllustrationSubmission({
          threadId, repoId: repo?.id || threadId, turnId, messageId, slotId,
          templateId: chosenId, promptId: r.prompt_id, prompt: submittedPrompt, promptProfile,
          loraName, loraWeight, latentWidth: latentSize.width, latentHeight: latentSize.height,
          loraMode, loraNames: loraStack.map((item) => item.name),
          valueKeys: Object.keys(values).sort(),
          source,
        }).catch(() => undefined);
        const outputNodeIds = tpl?.primary_output_node_id ? [tpl?.primary_output_node_id] : [];
        const target = { messageId, slotId, background: true as const };
        const regeneration = templateRegenerationSnapshot(
          chosenId, values, comfyMainUrl, outputNodeIds, submittedPrompt, loraStack, loraMode,
          characterLoraActor,
        );
        setMessages((current) => bindMediaSlotPrompt(current, messageId, slotId, r.prompt_id!));
        const baseSlotRef = mainIsVideo && videoBaseRef?.sourceMessageId && videoBaseRef?.sourceSlotId
          ? { messageId: videoBaseRef.sourceMessageId, slotId: videoBaseRef.sourceSlotId }
          : undefined;
        pollResult(r.prompt_id, outputNodeIds, regeneration, target, submittedPrompt, mainIsVideo ? "video" : "image", baseSlotRef);
        if (climaxVideoChain) void chainClimaxVideo(r.prompt_id!);
        if (bridgeVideoChain) void chainBridgeVideo(r.prompt_id!);
        if (isShotSequence && useVideo && !videoOnly) {
          // 进入本锚点的 move 先建槽（图片1=上一锚点成图、图片2=本槽成图），
          // 再建本锚点 outgoing 槽（图片1=本槽成图）；槽序=成片序。
          if (incomingShotType === "move" && transitionVideoPrompt) {
            void chainBridgeVideo(r.prompt_id!, moveSlotId);
          }
          if (videoPrompt && (shotType === "establish" || shotType === "cut" || shotType === "move" || shotType === "move_single")) {
            void chainClimaxVideo(r.prompt_id!, videoSlotId);
          }
        }
      } else {
        failSlot("submit", "ComfyUI 没有返回任务 ID");
      }
    } catch (error) {
      failSlot("submit", error instanceof Error ? error.message : "自动插画提交失败");
    }
    }
  };
  return { submitIllustration };
}
