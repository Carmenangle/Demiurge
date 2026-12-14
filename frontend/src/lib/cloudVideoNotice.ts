// T13（2026-11-24）：云端视频通道只接收一张图（按首帧/参考图使用）。
// move 镜在 ComfyUI 本地路径消费「首帧 + 尾帧」，到云端会静默退化为「从首帧出发的连续运动」。
// 本模块只做**本轮聚合提示**：同一分镜序列里所有走云端的 move 镜合成一条，绝不逐镜刷屏
//（一条 10 镜的片子常有 3–4 个 move 镜，逐镜提示会变成噪音）。
// ⚠ T13-TEMP：云端通道支持双帧（provider 的 role/type 结构化参数落地）后，
//   删除本模块、`CloudVideoToast` 与 useChatSession 的调用点。
import type { VideoMode } from "./illustrationMedia";

/** 一轮（一个分镜序列）的提交累计：总镜数、已见锚点、走云端的 move 镜数。 */
export interface CloudMoveRound {
  total: number;
  seen: Set<number>;
  moves: number;
}

export interface CloudMoveShotInput {
  /** `${botId}:${shotSequenceId}`；无分镜序列时传空串（本提示不适用）。 */
  roundKey: string;
  shotIndex?: number;
  shotTotal?: number;
  incomingShotType?: string;
  hasTransitionPrompt: boolean;
  /** 本镜视频通道（"cloud" 才聚合）；键名刻意不用 videoChannel，避免与提交对象接线锁混淆。 */
  channel?: string;
  videoMode: VideoMode | string;
  /** 视频模板已配置（未配置时不会提交视频，退化也无从发生）。 */
  videoTemplateConfigured: boolean;
}

/** 聚合文案（用户 2026-11-24 定稿口径：一条说清「几个 move / 不支持双帧 / 已按首帧提交」）。 */
export function cloudMoveWarning(count: number): string {
  return `本轮 ${count} 个 move 镜走云端，双帧语义不支持（已按首帧单图提交）`;
}

/**
 * 记录一镜的提交事实；当本序列的锚点已全部到达时返回**唯一一条**提示（否则 null）。
 * 判定条件与 `useIllustrationChain` 云端分支一致：move 镜只有在
 * `videoChannel=cloud` 且带过渡成稿时才会按首帧单图提交。
 */
export function noteCloudMoveShot(
  rounds: Map<string, CloudMoveRound>,
  input: CloudMoveShotInput,
): string | null {
  if (input.videoMode !== "shots" || !input.roundKey) return null;
  const round = rounds.get(input.roundKey)
    || { total: 0, seen: new Set<number>(), moves: 0 };
  round.total = Math.max(round.total, Number(input.shotTotal) || 0);
  if (typeof input.shotIndex === "number" && Number.isFinite(input.shotIndex)) {
    round.seen.add(input.shotIndex);
  }
  if (input.channel === "cloud" && input.incomingShotType === "move"
    && input.hasTransitionPrompt && input.videoTemplateConfigured) {
    round.moves += 1;
  }
  if (round.total > 0 && round.seen.size >= round.total) {
    rounds.delete(input.roundKey);
    return round.moves > 0 ? cloudMoveWarning(round.moves) : null;
  }
  rounds.set(input.roundKey, round);
  return null;
}
