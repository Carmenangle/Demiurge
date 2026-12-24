import type { FinalizedMessage } from "../api/comfyui";
import type { ChatStreamEvent, VideoParams } from "../api/chatStreamProtocol";
import type { ChatMessage, MsgPart, PromptApproval, RegenerationSnapshot, RouteChoice } from "../types/chat";
import { resolvePrevTailDesc } from "./chatGeneration";
import { firstParagraphEnd, firstlastMainOffset } from "./illustrationMedia";

const SLOT_STATUS_RANK: Record<string, number> = { pending: 0, failed: 1, ready: 2 };

const slotRank = (part: MsgPart): number => SLOT_STATUS_RANK[part.status || "pending"] ?? 0;

/**
 * 快照覆盖合并（第 137 刀 (E)）：槽位状态单调不退、客户端已知的槽只增不删。
 *
 * 真机 2026-11-21 12:01 实锤：turn.completed 后 `startAgentRecovery` 的快照 GET 在
 * failSlot 落地前取、响应在落地后到（浏览器 6 连接上限下排队数百 ms）⇒ 旧 parts 整条
 * 替换把两个刚标记的 failed 打回 pending，而对端 server 同时刻已 17 槽全 failed。
 * 旧实现还有同族风险：快照缺的槽会被整条替换并掉（「15 槽只剩 13」）。
 *
 * 逐槽（按 slotId）合并：快照状态更高阶时用快照（pending→failed→ready 可推进），
 * 更低阶或同阶有本地字段时保留本地（重试快照/真实错误不丢）；快照没有的槽追加在尾部。
 * 已知边界：本地正在重试的 pending 槽（resetMediaSlotForRetry）会被旧快照的 failed
 * 打回 failed，属短暂显示态——重试链收尾的 resolve/failSlot 会再次落定，不丢数据。
 */
export function mergeSnapshotParts(localParts: MsgPart[], incomingParts: MsgPart[]): MsgPart[] {
  const localBySlot = new Map<string, MsgPart>();
  for (const part of localParts) {
    if (part?.slotId) localBySlot.set(part.slotId, part);
  }
  const incomingSlots = new Set<string>();
  const merged = incomingParts.map((part) => {
    if (!part?.slotId) return part;
    incomingSlots.add(part.slotId);
    const local = localBySlot.get(part.slotId);
    if (!local) return part;
    const incomingRank = slotRank(part);
    const localRank = slotRank(local);
    if (incomingRank > localRank) return part;
    if (incomingRank === localRank) return { ...local, ...part };
    return local;
  });
  for (const part of localParts) {
    if (part?.slotId && !incomingSlots.has(part.slotId)) merged.push(part);
  }
  return merged;
}

export function upsertMessages(current: ChatMessage[], incoming: ChatMessage[]): ChatMessage[] {
  const next = [...current];
  for (const message of incoming) {
    const index = next.findIndex((item) => item.id === message.id);
    if (index >= 0) {
      const merged = { ...next[index], ...message };
      if (Array.isArray(message.parts)) {
        merged.parts = mergeSnapshotParts(next[index].parts || [], message.parts);
      }
      next[index] = merged;
    } else next.push(message);
  }
  return next;
}

// 计划采集产物实时上屏（2026-09-04）：只把服务端新增 id 的消息按服务端顺序追加，
// 绝不覆盖本地已有消息——避免把流式中/已编辑的正文回退成服务端旧值。
// 无新增时返回原数组引用（调用方可跳过 setState 重渲染）。
export function appendUnknownMessages(current: ChatMessage[], incoming: ChatMessage[]): ChatMessage[] {
  const known = new Set(current.map((m) => m.id));
  const added = incoming.filter((m) => !known.has(m.id));
  return added.length === 0 ? current : [...current, ...added];
}

// 计划采集「逐张上屏」的画布/资产桥（2026-09-09 江瑶 14 套实锤）：后端每采一张就写一条
// plan_collect 图片消息 + 入 RAG。本会话轮询把消息逐条上屏时，需要知道「哪些是这一轮新到
// 的产物」→ 派发 laf-generation-saved 让画布/资产网格即时刷新（此前缺桥 → 产物不出画布、
// 不进资产库直到计划全部完成）。
// 返回本轮首次上屏的 assistant 图片/视频消息，并把 items 全部 id 记入 seenIds 去重：
// 同一条消息只触发一次刷新事件（重入/重复轮询不风暴）。
export function pickFreshAssistantMedia(
  items: ChatMessage[], seenIds: Set<string>,
): ChatMessage[] {
  const added = items.filter((message) => !seenIds.has(message.id));
  for (const message of added) seenIds.add(message.id);
  return added.filter((message) =>
    message.role === "assistant" && Boolean(message.image || message.video));
}

export function workflowMessages(messages: FinalizedMessage[]): ChatMessage[] {
  return messages.map((message) => ({ ...message }));
}

export function agentImageMessage(
  url: string,
  id?: string,
  regeneration?: RegenerationSnapshot,
): ChatMessage {
  return {
    id: id || crypto.randomUUID(),
    role: "assistant",
    text: "",
    image: url,
    ...(regeneration ? { regeneration } : {}),
  };
}

export function agentVideoMessage(url: string, id?: string): ChatMessage {
  return { id: id || crypto.randomUUID(), role: "assistant", text: "", video: url };
}

export function inspirationMessage(card: {
  id?: string;
  title: string;
  content: string;
  sources: { title: string; url: string }[];
  images?: Array<{ thumb_url: string; full_url: string; source_url: string; width?: number; height?: number; title?: string }>;
  selected?: string[];
}): ChatMessage {
  return {
    id: card.id || crypto.randomUUID(),
    role: "assistant",
    text: "",
    inspiration: {
      title: card.title,
      content: card.content,
      sources: card.sources || [],
      images: card.images || [],
      selected: card.selected || [],
    },
  };
}

export function applyPromptApproval(
  current: ChatMessage[],
  approval: PromptApproval,
): ChatMessage[] {
  return current.map((message) =>
    message.id === approval.messageId || message.promptApproval?.id === approval.id
      ? { ...message, promptApproval: approval }
      : message,
  );
}

export function applyRouteChoice(
  current: ChatMessage[],
  routeChoice: RouteChoice,
): ChatMessage[] {
  return current.map((message) =>
    message.id === routeChoice.messageId || message.routeChoice?.id === routeChoice.id
      ? { ...message, routeChoice }
      : message,
  );
}

function appendDelta(message: ChatMessage, text: string): ChatMessage {
  if (!message.parts?.length) return { ...message, text: message.text + text };
  const parts = [...message.parts];
  const tail = parts[parts.length - 1];
  if (tail?.type === "text") parts[parts.length - 1] = { ...tail, text: (tail.text || "") + text };
  else parts.push({ type: "text", text });
  return { ...message, text: message.text + text, parts };
}

/** 执行过程行上限：重试循环等极端场景下防内存膨胀（超出丢最旧）。 */
const AGENT_TRACE_MAX = 400;

function appendAgentTrace(message: ChatMessage, line: string, detail?: string): ChatMessage {
  const lines = [...(message.agentTrace || []), { text: line, ...(detail ? { detail } : {}) }];
  if (lines.length > AGENT_TRACE_MAX) lines.splice(0, lines.length - AGENT_TRACE_MAX);
  return { ...message, agentTrace: lines };
}

/**
 * 按字符 offset 把媒体槽切进 `parts`（保留已有槽与顺序；offset 超出文本则 append）。
 *
 * 抽成独立函数（第 34 刀）：高潮点走 `appendMediaSlot`、首尾帧副槽走 `appendImageSlot`，
 * 两处都要「按 offset 切开文本段」这一段**逐字相同**的逻辑。
 */
function insertSlotAtOffset(
  existing: MsgPart[], text: string, slot: MsgPart, offset: number,
): MsgPart[] {
  const index = Math.max(0, Math.min(text.length, Math.round(offset)));
  // parts 已存在（多插画/图文混排）时同样按 offset 定位插入，保留已有槽与顺序：
  // 遍历文本段累计长度，把新槽切进 offset 落在的那一段；offset 超出文本才 append。
  const parts: MsgPart[] = [];
  let consumed = 0;
  let inserted = false;
  for (const part of existing) {
    if (part.type === "text") {
      const start = consumed;
      const end = consumed + (part.text || "").length;
      if (!inserted && index >= start && index <= end) {
        const cut = index - start;
        const before = (part.text || "").slice(0, cut);
        const after = (part.text || "").slice(cut);
        // 第 59 刀：切口两侧**不注入换行** —— 注入会让文本段变长，后续槽的 offset 在
        // 被注水的坐标系里逐个前移 ⇒ 切进句子中间（真机实锤：9 槽里第 4 槽早 3 字，
        // "还带了一层[图]薄汗。"把句子劈成两半）；注入的 \n 还随 parts 落库并回灌
        // 上下文（promptHistory 的 parts 兜底路径），教坏模型断行。图片块由渲染层
        // 成块展示，无需文本换行配合；后端 offset 已吸附段落边界 ⇒ 切口即段落尾。
        if (before) parts.push({ ...part, text: before });
        parts.push(slot);
        if (after) parts.push({ ...part, text: after });
        inserted = true;
      } else {
        parts.push(part);
      }
      consumed = end;
    } else {
      parts.push(part);
    }
  }
  if (!inserted) parts.push(slot);
  return parts;
}

export interface ShotSlotMeta {
  kind?: "video";
  shotSequenceId?: string;
  shotIndex?: number;
  shotTotal?: number;
  shotType?: "establish" | "cut" | "move" | "move_single";
  imageKey?: string;
  shotPhase?: "incoming" | "outgoing";
  merged?: boolean;
}

function appendMediaSlot(
  message: ChatMessage, slotId: string, offset?: number,
  lastFrameDesc?: string, videoPrompt?: string, videoParams?: VideoParams,
  lastFrameUrl?: string, meta?: ShotSlotMeta,
): ChatMessage {
  const existing = message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []);
  if (existing.some((part) => part.slotId === slotId)) return message;
  const slot = { type: "media-slot" as const, slotId, status: "pending" as const,
    ...(lastFrameDesc ? { lastFrameDesc } : {}),
    ...(lastFrameUrl ? { lastFrameUrl } : {}),
    ...(videoPrompt ? { videoPrompt } : {}),
    ...(videoParams ? { videoParams } : {}),
    ...(meta || {}) };
  if (typeof offset === "number") {
    return { ...message, parts: insertSlotAtOffset(existing, message.text, slot, offset) };
  }
  return {
    ...message,
    parts: [...existing, slot],
  };
}

export function appendTransitionSlot(
  current: ChatMessage[], messageId: string, slotId: string,
  videoPrompt?: string, videoParams?: VideoParams,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const existing = message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []);
    if (existing.some((part) => part.slotId === slotId)) return message;
    return {
      ...message,
      parts: [...existing, {
        type: "media-slot" as const, slotId, status: "pending" as const, kind: "video" as const,
        ...(videoPrompt ? { videoPrompt } : {}),
        ...(videoParams ? { videoParams } : {}),
      }],
    };
  });
}

/**
 * 首尾帧副槽（V1.6/P5+）：追加 pending 图片槽并保留正文。
 *
 * `at`（第 34 刀，用户规格「首帧图在第一段下方、尾帧图在最后一段下方」）：
 * - `"end"`（默认）＝末尾追加，**逐字节沿用旧行为**（末段末）；
 * - `"start"`＝按 `firstParagraphEnd(message.text)` 切进首段之后（`:first` 首帧图用）。
 */
export function appendImageSlot(
  current: ChatMessage[], messageId: string, slotId: string, prompt?: string,
  at: "start" | "end" = "end",
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const existing = message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []);
    if (existing.some((part) => part.slotId === slotId)) return message;
    const slot = {
      type: "media-slot" as const, slotId, status: "pending" as const, kind: "image" as const,
      ...(prompt ? { videoPrompt: prompt } : {}),
    };
    return {
      ...message,
      parts: at === "start"
        ? insertSlotAtOffset(existing, message.text, slot, firstParagraphEnd(message.text))
        : [...existing, slot],
    };
  });
}

/**
 * 高潮点视频副槽（2026-10-31 用户定案「对应视频的槽位就在图片下方就行」）：
 * 把视频槽插进**主图槽的紧后方**，不是消息末尾——锚点段后面可能还有正文尾段。
 * 找不到主图槽（异常态）才退回末尾，绝不丢槽。
 */
export function appendVideoSlotAfter(
  current: ChatMessage[], messageId: string, slotId: string, afterSlotId: string,
  videoPrompt?: string, videoParams?: VideoParams, meta?: ShotSlotMeta,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const parts = message.parts
      || (message.text ? [{ type: "text" as const, text: message.text }] : []);
    if (parts.some((part) => part.slotId === slotId)) return message;
    const slot = {
      type: "media-slot" as const, slotId, status: "pending" as const, kind: "video" as const,
      ...(videoPrompt ? { videoPrompt } : {}),
      ...(videoParams ? { videoParams } : {}),
      ...(meta || {}),
    };
    const anchor = parts.findIndex((part) => part.slotId === afterSlotId);
    if (anchor < 0) return { ...message, parts: [...parts, slot] };
    return {
      ...message,
      parts: [...parts.slice(0, anchor + 1), slot, ...parts.slice(anchor + 1)],
    };
  });
}

/**
 * 主槽媒体类型标注：建槽（`illustrate_request`）时还不知道本次出图还是出视频
 * （由插画链按 smartVideo+后端视频成稿+模板判定），楼层文案此前一律写「插画」——
 * 视频槽失败时显示「插画生成失败」，用户以为少了个视频槽（2026-10-31 实锤）。
 * 链上决策落定后调用本函数标注，生成中/失败文案与重试提示随之对齐。
 */
export function markMediaSlotKind(
  current: ChatMessage[], messageId: string, slotId: string,
  kind: "image" | "video" | "audio",
): ChatMessage[] {
  return current.map((message) => message.id !== messageId ? message : {
    ...message,
    parts: (message.parts || []).map((part) =>
      part.type === "media-slot" && part.slotId === slotId ? { ...part, kind } : part),
  });
}

/**
 * 插画槽失败标记（2026-08-29 用户需求）：不再删除槽位，而是保留为 failed 态并附错误信息
 * 与重试参数快照——楼层上显示失败原因与「重新生成」按钮。
 *
 * retryArgs 是**不透明快照**（2026-09-14 架构审计 C7）：生产者决定形状、消费方按名取用。
 * 此前约定为「按 submitIllustration 签名序的数组」，消费侧要用魔术下标（`args[7]`）翻字段——
 * 这里不再对它做任何形状假设（只判有无）。
 */
export function markMediaSlotFailed(
  current: ChatMessage[], messageId: string, slotId: string,
  stage: string, error: string, retryArgs?: unknown,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const parts = message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []);
    const indexes = parts.reduce<number[]>((out, part, index) => {
      if (part.slotId === slotId) out.push(index);
      return out;
    }, []);
    // 同一 slotId 已有**成图/成片**：保留成品，不再用失败态覆盖它，也不追加重复槽。
    // 真机实锤（2026-11-23）：试跑失败 part 与上一轮 ready image part 同 slotId 并存
    // ⇒ 楼层出现「图片 + 同一锚点的试跑失败槽」两个连续槽，且失败槽没有 retryArgs，
    // 「编辑提示词」消失、「重新生成」点了没反应。成品优先是唯一正确的合并方向。
    const ready = indexes.find((index) => {
      const part = parts[index];
      return part.type === "image" || part.type === "video" || part.type === "audio"
        || (part.type === "media-slot" && part.status === "ready");
    });
    if (ready !== undefined) {
      // 已有成品：失败态不再覆盖/追加；若历史遗留里同槽还有重复 part，顺手清掉。
      const deduped = parts.filter((part, index) => index === ready || part.slotId !== slotId);
      return deduped.length === parts.length ? message : { ...message, parts: deduped };
    }
    // 第 137 刀：槽还没进布局时**补一条 failed 槽**，不再静默 return。插画链与流事件
    // 并发（真机：claim 比 turn.completed 早 1.4 s），标记可能先于插槽落地；旧实现把
    // 这次失败整个吞掉 ⇒ 楼层永久「插画生成中…」或什么都没有，且无从重试。
    if (!indexes.length) {
      return { ...message, parts: [...parts, {
        type: "media-slot" as const, slotId, status: "failed" as const,
        kind: "image" as const, error: `[${stage}] ${error}`,
        ...(retryArgs != null ? { retryArgs } : {}),
      }] };
    }
    const index = indexes[0];
    const next = [...parts];
    const existingRetry = (next[index] as { retryArgs?: unknown }).retryArgs;
    next[index] = {
      ...next[index],
      status: "failed" as const,
      kind: (next[index].kind ?? "image") as "image" | "audio" | "video",
      error: `[${stage}] ${error}`,
      // 没有新快照时保留已有快照（晚到的失败不得把「编辑/重新生成」的依据抹掉）。
      ...(retryArgs != null
        ? { retryArgs }
        : existingRetry !== undefined ? { retryArgs: existingRetry } : {}),
    };
    // 兼容已经产生的重复槽：只保留合并后的这一条，其余同 slotId 的重复项清掉。
    const deduped = next.filter((part, partIndex) => (
      partIndex === index || !indexes.includes(partIndex)
    ));
    return { ...message, parts: deduped };
  });
}

// 「编辑提示词」读取/回写失败槽快照的提示词字段。
// 槽位快照是不透明对象（插画为 IllustrationSubmit），这里只碰提示词相关键，不解释其它字段。
type RetryPromptFields = {
  finalPrompt?: unknown;
  prompt?: unknown;
  videoPrompt?: unknown;
  transitionVideoPrompt?: unknown;
};

function retryText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/** 失败槽当前应展示/可编辑的提示词：图片槽优先编译成稿，视频槽优先视频成稿。 */
export function retryPromptText(part: MsgPart): string {
  const snapshot = (part.retryArgs && typeof part.retryArgs === "object")
    ? part.retryArgs as RetryPromptFields
    : {};
  if (part.kind === "video") {
    return retryText(part.videoPrompt)
      || retryText(snapshot.videoPrompt)
      || retryText(snapshot.transitionVideoPrompt);
  }
  return retryText(snapshot.finalPrompt) || retryText(snapshot.prompt);
}

/**
 * 「编辑提示词」：把用户改过的提示词写回失败槽的重试快照。
 *
 * - 图片槽：试跑槽带 `finalPrompt`（编译成稿）⇒ 覆盖成稿；普通失败槽没有成稿 ⇒ 覆盖原始
 *   `prompt`，重试仍走编译链（模板/Profile 升级能生效）。
 * - 视频槽：只覆盖视频成稿那一键。转场/段桥槽的真源是 `transitionVideoPrompt`，按当前
 *   展示的文案认领字段；绝不误改主图成稿（它还要给视频生成首帧图）。
 */
export function overrideRetryPrompt(
  retryArgs: unknown,
  shownPrompt: string,
  editedPrompt: string,
  kind: MsgPart["kind"],
): unknown {
  const edited = retryText(editedPrompt);
  if (!edited || !retryArgs || typeof retryArgs !== "object" || Array.isArray(retryArgs)) {
    return retryArgs;
  }
  const next = { ...(retryArgs as RetryPromptFields) };
  if (kind === "video") {
    const shown = retryText(shownPrompt);
    const video = retryText(next.videoPrompt);
    const transition = retryText(next.transitionVideoPrompt);
    if (transition && (!video || transition === shown)) {
      next.transitionVideoPrompt = edited;
    } else {
      next.videoPrompt = edited;
    }
    return next;
  }
  if (retryText(next.finalPrompt)) {
    next.finalPrompt = edited;
  } else {
    next.prompt = edited;
  }
  return next;
}

/** 「编辑提示词」后的重试参数：无改写时原样返回快照，保持既有重试语义。 */
export function retryArgsWithPrompt<T>(
  snapshot: T,
  part: MsgPart,
  editedPrompt?: string,
): T {
  return ((editedPrompt || "").trim()
    ? overrideRetryPrompt(snapshot, retryPromptText(part), editedPrompt || "", part.kind || "image")
    : snapshot) as T;
}

/**
 * 失败槽「重新生成」即时反馈（2026-08-30 用户反馈「点了没反应」实锤）：
 * 重试链路要走帧编译+提交（秒级），期间槽位必须先回到 pending 并清掉旧错误，
 * 否则槽位停在 failed、错误文字逐字不变（如 ComfyUI 未启动时反复重试），用户无从感知重试已发生。
 * retryArgs 保留在槽位上：重试再次失败时 markMediaSlotFailed 会带新错误+原快照，按钮仍在。
 */
export function resetMediaSlotForRetry(
  current: ChatMessage[], messageId: string, slotId: string,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    return {
      ...message,
      parts: (message.parts || []).map((part) =>
        part.type === "media-slot" && part.slotId === slotId && part.status === "failed"
          ? { ...part, status: "pending" as const, error: undefined }
          : part),
    };
  });
}

/** 音频对白槽：末尾追加 pending 槽并保留正文（纯文本消息先转成 text part，避免正文被槽位顶掉）。 */
export function appendAudioSlot(
  current: ChatMessage[],
  messageId: string,
  slotId: string,
  speaker: string,
  seq: number,
  total: number,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const existing = message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []);
    if (existing.some((part) => part.slotId === slotId)) return message;
    return {
      ...message,
      parts: [...existing, {
        type: "media-slot" as const, slotId, status: "pending" as const,
        kind: "audio" as const, speaker, seq, total,
      }],
    };
  });
}

export function resolveMediaSlot(
  current: ChatMessage[], messageId: string, slotId: string, url: string,
  mediaType: "image" | "video" | "audio" = "image", regeneration?: RegenerationSnapshot,
  generationId?: string,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const base = message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []);
    const parts = [...base];
    const index = parts.findIndex((part) =>
      (part.type === "media-slot" || part.type === "image" || part.type === "video" || part.type === "audio")
        && part.slotId === slotId);
    const part = index >= 0 ? parts[index] : undefined;
    const resolved = {
      type: mediaType, url, slotId, status: "ready" as const,
      // 音频分条元数据（角色名/序号/媒体类型提示）随槽位保留，供气泡与画布楼层按角色分条展示
      ...(part?.type === "media-slot" && part.kind === "audio" ? {
        kind: part.kind,
        ...(part.speaker ? { speaker: part.speaker } : {}),
        ...(part.seq !== undefined ? { seq: part.seq } : {}),
        ...(part.total !== undefined ? { total: part.total } : {}),
      } : {}),
      // V1.5/B1：视频槽尾帧描述保留，供下一楼层 resolvePrevTailDesc 反查衔接
      ...(part?.lastFrameDesc ? { lastFrameDesc: part.lastFrameDesc } : {}),
      // V1.5/F3：尾帧图地址保留，供转场视频 image 输入反查（坑F）
      ...(part?.lastFrameUrl ? { lastFrameUrl: part.lastFrameUrl } : {}),
      // V1.5 默认开放：climax 视频提示词随槽位保留（无视频模板/模型也展示，供测试核对）
      ...(part?.videoPrompt ? { videoPrompt: part.videoPrompt } : {}),
      // V1.5 默认开放：结构化视频参数随槽位保留（供测试核对参数是否上传）
      ...(part?.videoParams ? { videoParams: part.videoParams } : {}),
      // 2026-11-09 分镜序列：顺序/归属随槽位保留，成片合并按 shotIndex 排序。
      ...(part?.shotSequenceId ? { shotSequenceId: part.shotSequenceId } : {}),
      ...(part?.shotIndex !== undefined ? { shotIndex: part.shotIndex } : {}),
      ...(part?.shotTotal !== undefined ? { shotTotal: part.shotTotal } : {}),
      ...(part?.shotType ? { shotType: part.shotType } : {}),
      ...(part?.imageKey ? { imageKey: part.imageKey } : {}),
      ...(part?.shotPhase ? { shotPhase: part.shotPhase } : {}),
      ...(part?.merged ? { merged: part.merged } : {}),
      ...(regeneration ? { regeneration } : {}),
      ...(generationId ? { generationId } : {}),
    };
    if (index >= 0) parts[index] = resolved;
    else parts.push(resolved);  // 槽意外丢失也补插，绝不让已生成的图成为孤儿
    return { ...message, parts };
  });
}

/** 2026-11-09 分镜成片槽：pending/failed 都落末尾；成功后由 resolveMergedVideoSlot 复用同槽。 */
export function appendMergedVideoSlot(
  current: ChatMessage[], messageId: string, slotId: string, sequenceId: string,
  status: "pending" | "failed" = "pending", error?: string,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const parts = message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []);
    const index = parts.findIndex((part) => part.slotId === slotId);
    const base: MsgPart = {
      type: "media-slot", slotId, kind: "video", status,
      shotSequenceId: sequenceId, merged: true,
      ...(error ? { error } : {}),
    };
    if (index >= 0) {
      const next = [...parts];
      next[index] = { ...next[index], ...base, ...(error ? { error } : {}) };
      return { ...message, parts: next };
    }
    return { ...message, parts: [...parts, base] };
  });
}

export function resolveMergedVideoSlot(
  current: ChatMessage[], messageId: string, slotId: string,
  sequenceId: string, url: string,
): ChatMessage[] {
  return resolveMediaSlot(current, messageId, slotId, url, "video").map((message) => {
    if (message.id !== messageId) return message;
    return {
      ...message,
      parts: (message.parts || []).map((part) => part.slotId === slotId
        ? { ...part, shotSequenceId: sequenceId, merged: true }
        : part),
    };
  });
}

export function bindMediaSlotPrompt(
  current: ChatMessage[], messageId: string, slotId: string, promptId: string,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    const parts = [...(message.parts || (message.text ? [{ type: "text" as const, text: message.text }] : []))];
    const index = parts.findIndex((part) => part.type === "media-slot" && part.slotId === slotId);
    if (index >= 0) {
      parts[index] = { ...parts[index], promptId };
    } else {
      // 槽意外丢失时补建 pending 槽（占位卡片），等 pollResult 完成后 resolveMediaSlot
      // 补插结果——2026-08-31 深夜实锤：槽丢失导致生成图成孤儿不插入对话。
      parts.push({ type: "media-slot", slotId, status: "pending", kind: "image", promptId });
    }
    return { ...message, parts };
  });
}

export function dropMediaSlot(
  current: ChatMessage[], messageId: string, slotId: string,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId || !message.parts?.length) return message;
    const parts: MsgPart[] = [];
    for (const part of message.parts) {
      if (part.type === "media-slot" && part.slotId === slotId) continue;
      const previous = parts[parts.length - 1];
      if (part.type === "text" && previous?.type === "text") {
        previous.text = (previous.text || "") + (part.text || "");
      } else if (part.type !== "text" || part.text) {
        parts.push({ ...part });
      }
    }
    return { ...message, parts: parts.length ? parts : undefined };
  });
}

export function failMediaSlot(
  current: ChatMessage[], messageId: string, slotId: string, error: string,
): ChatMessage[] {
  return current.map((message) => message.id !== messageId ? message : {
    ...message,
    parts: (message.parts || []).map((part) =>
      part.type === "media-slot" && part.slotId === slotId
        ? { ...part, status: "failed" as const, error, promptId: undefined }
        : part),
  });
}

/** 槽位是否已有成品（图片/视频/音频 part，或 ready 的 media-slot）。 */
function isReadyMediaPart(part: MsgPart): boolean {
  if (part.type === "image" || part.type === "video" || part.type === "audio") return true;
  return part.type === "media-slot" && part.status === "ready";
}

/**
 * 同一 slotId 只留一条槽（2026-11-23 用户实锤）。
 *
 * 真机：同一锚点的 ready 成图 part 与 prompt_only 失败槽并存 ⇒ 楼层连续两个图片槽，
 * 且失败槽没有 retryArgs（「编辑提示词」消失、「重新生成」点了没反应）。
 * 合并方向与后端 chat_snapshot._dedupe_slot_parts 一致：成品优先；都不是成品时
 * 保留带 retryArgs/error 的那份。无重复时返回原数组（调用方按引用判是否有改动）。
 */
export function dedupeSlotParts(current: ChatMessage[]): ChatMessage[] {
  let changed = false;
  const next = current.map((message) => {
    const parts = message.parts;
    if (!parts || parts.length < 2) return message;
    let touched = false;
    const out: MsgPart[] = [];
    const indexBySlot = new Map<string, number>();
    for (const part of parts) {
      const slotId = part.slotId;
      if (!slotId) { out.push(part); continue; }
      const at = indexBySlot.get(slotId);
      if (at === undefined) {
        indexBySlot.set(slotId, out.length);
        out.push(part);
        continue;
      }
      const previous = out[at];
      const partReady = isReadyMediaPart(part);
      const prevReady = isReadyMediaPart(previous);
      if (partReady && !prevReady) {
        out[at] = part;
        touched = true;
        continue;
      }
      if (partReady || prevReady) {
        touched = true;   // 已有成品 ⇒ 同槽的失败/重复槽直接丢掉
        continue;
      }
      out[at] = {
        ...previous,
        ...(part.retryArgs && !previous.retryArgs ? { retryArgs: part.retryArgs } : {}),
        ...(part.error && !previous.error ? { error: part.error } : {}),
      };
      touched = true;
    }
    return touched ? { ...message, parts: out } : message;
  });
  if (next.some((message, index) => message !== current[index])) changed = true;
  return changed ? next : current;
}

export function pruneUnsubmittedMediaSlots(current: ChatMessage[]): {
  messages: ChatMessage[];
  removed: { messageId: string; slotId: string }[];
} {
  // 先去重（同槽成品优先），再清未提交 pending：重复的 pending 不该被当成孤儿上报。
  const deduped = dedupeSlotParts(current);
  const removed = deduped.flatMap((message) => (message.parts || [])
    .filter((part) => part.type === "media-slot" && part.status === "pending"
      && !part.promptId && !!part.slotId)
    .map((part) => ({ messageId: message.id, slotId: part.slotId! })));
  const messages = removed.reduce(
    (items, item) => dropMediaSlot(items, item.messageId, item.slotId), deduped,
  );
  return { messages, removed };
}

export function restoreSubmittedMediaSlots(
  current: ChatMessage[], pending: readonly {
    prompt_id: string;
    createdAt?: number;
    target?: { messageId: string; slotId: string; background?: true };
  }[],
): ChatMessage[] {
  return pending.reduce((messages, item) => item.target
    ? bindMediaSlotPrompt(
      messages, item.target.messageId, item.target.slotId, item.prompt_id,
    )
    : messages, current);
}

// 停止/中断落标记（2026-09-04 收口）：半成品文本补「（已打断）」后缀——它是下一轮后端
// _resume_interrupted_messages 触发「从断点续写」的识别信号。前端内存态消息是跨轮续写
// 的第一输入源（roleplay 下一轮 ctx.history 优先取前端上传的可见历史），停止后不加标记
// 则下一轮永远匹配不到续写、观感=从头再来。
// 标记文本须与后端一致（chat_snapshot.INTERRUPT_MARKER；前端无共享常量层，字面对齐）。
const INTERRUPT_MARKER = "（已打断）";
const STOP_MARKER = "（已停止生成）";

export function applyInterruptedStop(
  current: ChatMessage[], messageId: string,
): ChatMessage[] {
  return current.map((message) => {
    if (message.id !== messageId) return message;
    // 顶层媒体卡（工作流出图/视频/音频气泡）不补正文标记
    if (message.image || message.video || message.audio) return message;
    const text = message.text || "";
    if (text.endsWith(INTERRUPT_MARKER) || text.endsWith(STOP_MARKER)) return message;
    // 有半成品正文 → 补「（已打断）」供下轮断点续写；无可续内容 → 沿用「（已停止生成）」提示
    return text.trim()
      ? { ...message, text: text + INTERRUPT_MARKER }
      : { ...message, text: STOP_MARKER };
  });
}

/**
 * 插画槽落点上下文（第 34 刀）：由调用方按**前端解析出的**视频模式传入。
 *
 * 为什么必须在外面解析：`event.videoMode === "firstlast"` 本身就等价于「前端已预设视频模板」
 * ——后端只在 `comfy_video` 开时才回填 `video_mode`（`useChatSession.comfyVideo` ↔ 插画链
 * `useVideo`，同一个 `preset.videoTemplateId`）。而「独立图片模式」（选了首尾帧、但没配视频
 * 模板）**不会**带回 `video_mode`，事件里再也找不到任何首尾帧痕迹 ⇒ reducer 无从分辨，
 * 只能退回高潮锚点。故由调用方（`useChatSession`，能拿到 preset）用与插画链**同一套纯函数**
 * 解析后告知，不在 reducer 里凭字段猜。
 */
export interface SlotPlacement {
  /** 本楼层是否首尾帧模式（`resolveVideoMode` 结果）。false/缺省 ⇒ 高潮点，落点逐字不变。 */
  firstlast: boolean;
}

type IllustrateRequestEvent = Extract<ChatStreamEvent, { type: "illustrate_request" }>;

/**
 * 首尾帧主槽落点（第 34 刀）：首尾帧＝**固定落点**（用户规格「第一张图在第一段下方、
 * 最后一张图在最后一段下方」），前端按正文自算（零 wire 改动）；高潮点则逐字沿用
 * 后端下发的 `event.offset`（anchor_offset）。
 *
 * `video` 判据取 `event.videoMode === "firstlast"`：该字段在场 ⇔ 前端配了视频模板
 * （`useVideo === true`）⇔ 主槽装的是**正片**（帧图走 `:first`/`:last` 副槽）⇒ 落末段末。
 * 独立图片模式下主槽装本楼层新画面（首帧图 ⇒ 首段末；尾帧图/上尾帧延续 ⇒ 末段末）。
 */
function firstlastMainSlotOffset(
  message: ChatMessage,
  event: IllustrateRequestEvent,
  current: ChatMessage[],
  placement?: SlotPlacement,
): number | undefined {
  const firstlast = placement?.firstlast ?? event.videoMode === "firstlast";
  if (!firstlast) return event.offset;
  // 第 74 刀（2026-10-31 多批次）：批次图（`batch_index>0`，即第 2 张起）**一律**落自己的
  // 锚点。第 34 刀的固定落点是为「一个楼层两帧画面」设计的（首段末＋末段末），
  // N 张批次图套上去会全叠在同一处 ⇒ 用户看到的仍是「一张挤一张」。
  if ((event.batchIndex ?? 0) > 0) return event.offset;
  return firstlastMainOffset({
    transition: event.transition,
    prevTailUrl: resolvePrevTailDesc(current)?.lastFrameUrl,
    firstFrameDesc: event.firstFrameDesc,
    lastFrameDesc: event.lastFrameDesc,
    lastFrameUrl: event.lastFrameUrl,
    video: event.videoMode === "firstlast",
    text: message.text,
  });
}

export function reduceChatStreamEvent(
  current: ChatMessage[],
  botId: string,
  event: ChatStreamEvent,
  placement?: SlotPlacement,
): ChatMessage[] {
  switch (event.type) {
    case "trace":
      // 非流式 agent 过程行（智能编造/计划编译思考、工具、步骤、重试）进独立
      // 「执行过程」面板，不污染最终正文；replace 后保留，供完成后回看（2026-09-03）。
      return current.map((message) => message.id === botId
        ? appendAgentTrace(message, event.text, event.detail)
        : message);
    case "delta":
      return current.map((message) => message.id === botId
        ? appendDelta(message, event.text)
        : message);
    case "thinking":
      // 思考全公开（2026-08-31 晚）：think 增量进 thinking 字段（思考面板展示），
      // 正文 text 不受影响；replace 时保留，供完成后回看。
      return current.map((message) => message.id === botId
        ? { ...message, thinking: `${message.thinking ?? ""}${event.text}` }
        : message);
    case "replace":
      // 成功完整生成 → 清除流式思考面板（2026-08-31 深夜用户定案：成功就不留
      // 思考过程，失败才保留供诊断）。最终正文里的 <think> 由渲染层隐藏。
      // agentTrace（执行过程）刻意保留：非流式 agent 完成后仍可回看（2026-09-03）。
      return current.map((message) => message.id === botId
        ? { ...message, text: event.text, parts: undefined, thinking: undefined }
        : message);
    case "route":
      return current.map((message) => message.id === botId
        ? { ...message, route: event.route }
        : message);
    case "image":
      return upsertMessages(current, [agentImageMessage(event.url, event.id, event.regeneration)]);
    case "video":
      return upsertMessages(current, [agentVideoMessage(event.url, event.id)]);
    case "inspiration":
      return upsertMessages(current, [inspirationMessage(event.card)]);
    case "approval":
      return applyPromptApproval(current, event.approval);
    case "route_choice":
      return applyRouteChoice(current, event.choice);
    case "artifacts":
      // 2026-09-08：fabric 交付物元数据（主卡/世界书）挂到当前 assistant 消息，
      // replace 之后到达也能叠加；消息随快照持久化，历史回放保留产物卡。
      return current.map((message) => message.id === botId
        ? { ...message, artifacts: [...(message.artifacts || []), ...event.items] }
        : message);
    case "error":
      // 2026-10-23：流中断（网络波动/后端重启）时常已有部分正文——此前 error 只在
      // text 为空时展示，半途断流被静默吞掉（用户看到正文「莫名其妙没了结尾」）。
      // 现在无论有无正文都留痕：空文本照旧整条替换，有正文则追加警示块。
      return current.map((message) => message.id === botId
        ? { ...message, text: message.text
            ? `${message.text}\n\n⚠ ${event.message}`
            : `对话失败：${event.message}` }
        : message);
    case "illustrate_request":
      return current.map((message) => message.id === botId
        ? appendMediaSlot(
            message,
            event.id || crypto.randomUUID(),
            // 第 34 刀：首尾帧＝**固定落点**（用户规格「第一张图在第一段下方、最后一张图
            // 在最后一段下方」），前端自算、零 wire；高潮点逐字不动 —— 仍用后端 anchor_offset。
            firstlastMainSlotOffset(message, event, current, placement),
            event.lastFrameDesc, event.videoPrompt, event.videoParams, event.lastFrameUrl,
            event.shotSequenceId ? {
              shotSequenceId: event.shotSequenceId,
              shotIndex: event.shotIndex,
              shotTotal: event.shotTotal,
              shotType: event.shotType,
              imageKey: event.imageKey,
              ...(event.sceneSpec?.scene_linked === true ? { kind: "video" as const } : {}),
            } : undefined,
          )
        : message);
    case "audio_request":
      // 音频对白配音不入气泡流：由 useChatSession 逐角色提交 IndexTTS，完成后聚合到剧情楼层。
      return current;
    case "chat_messages":
      // 2026-11-09 聊天/群聊：由 ChatRoomView 直接消费并追加带 speaker 的气泡；
      // 剧情会话引擎不感知该事件（保持 current 引用，不触发额外渲染）。
      return current;
    case "media_request":
      // 2026-11-10 聊天室自发媒体：由 ChatRoomView 在聊天流结束后走 generate/video；
      // 剧情会话引擎不感知（保持引用，不触发额外渲染）。
      return current;
    case "rag_status":
      // RAG 创建状态不入气泡流：由 useChatSession 派发右下角轻提示。
      return current;
    case "interrupted":
      // 服务端确认中断（含未走停止按钮的断流路径）：半成品补「（已打断）」标记，
      // 供下一轮 roleplay 命中断点续写；空文本标「（已停止生成）」（幂等防双标）。
      return applyInterruptedStop(current, botId);
  }
}
