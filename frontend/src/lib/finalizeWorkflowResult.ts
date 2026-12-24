import type { Dispatch, SetStateAction } from "react";
import type { ChatMessage } from "../types/chat";
import type { Settings } from "../stores/settings";
import { finalizeGeneration as persistWorkflowGeneration, type GenResult } from "../api/comfyui";
import { runVisualCiDiagnostic } from "../api/visualCi";
import { pickBestText, resolveGenerationPrompt } from "./chatGeneration";
import { resolveMediaSlot, upsertMessages, workflowMessages } from "./chatSessionEvents";
import { deletedMessageTombstones } from "./deletedMessageTombstones";
import { globalProxyAddress, resolveEndpointProxy } from "./modelProxy";
import { comfyRegenerationUrl } from "./regeneration";
import { durableFinalizeSucceeded, type PendingGeneration } from "./workflowGenerationRuntime";

type FinalizeDeps = {
  threadId: string;
  repo?: { id: string } | null;
  settings: Settings;
  embedModel: Parameters<typeof persistWorkflowGeneration>[0]["embed"];
  chat: Parameters<typeof persistWorkflowGeneration>[0]["chat"];
  characterBaseImages?: Record<string, string>;
  setGeneratedCover: (id: string, cover: string) => void;
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>;
  reloadFromSnapshot: () => void;
};

/** Archive one completed workflow result and update the owning conversation. */
export async function finalizeWorkflowResult(
  r: GenResult, pendingItem: PendingGeneration, deps: FinalizeDeps,
): Promise<boolean> {
  const {
    threadId, repo, settings, embedModel, chat, characterBaseImages, setGeneratedCover,
    setMessages, reloadFromSnapshot,
  } = deps;
  const best = pickBestText(r.texts);
  if ((r.images?.length || 0) === 0 && (r.videos?.length || 0) === 0
      && (r.audios?.length || 0) === 0 && !best) return false;
  const promptId = pendingItem.prompt_id;
  const owner = pendingItem.owner || {
    threadId, repoId: repo?.id || "home", outputDir: settings.outputDir,
  };
  const savedRegeneration = pendingItem?.regeneration;
  const target = pendingItem?.target;
  const generationPrompt = resolveGenerationPrompt(pendingItem?.prompt, savedRegeneration, best);
  const regeneration = savedRegeneration?.kind === "workflow" || savedRegeneration?.kind === "template"
    ? { ...savedRegeneration, prompt: generationPrompt }
    : savedRegeneration;
  // 归档要回**提交那台机**取产物（`pendingItem.comfyuiUrl` 为提交时固化）；
  // 旧 pending / 画布路径没有该字段 → 退回快照地址、再退回入口 0。
  const comfyuiUrl = pendingItem?.comfyuiUrl
    || comfyRegenerationUrl(regeneration) || settings.comfyuiUrl;
  const result = await persistWorkflowGeneration({
    threadId: owner.threadId,
    repoId: owner.repoId,
    promptId,
    prompt: generationPrompt,
    images: r.images || [],
    videos: r.videos || [],
    audios: r.audios || [],
    outputDir: owner.outputDir,
    comfyuiUrl,
    embed: embedModel,
    chat,
    regeneration,
    templateName: savedRegeneration?.kind === "workflow" ? savedRegeneration.templateName : undefined,
    modelName: savedRegeneration?.kind === "workflow" ? savedRegeneration.modelName : undefined,
    loraNames: savedRegeneration?.kind === "workflow"
      ? savedRegeneration.loraNames
      : savedRegeneration?.kind === "template"
        ? savedRegeneration.loras?.map((l) => l.name)
        : undefined,
    target,
    baseSlotRef: pendingItem.baseSlotRef,
  });
  if (result.already_finalized) {
    reloadFromSnapshot();
    return false;
  }
  if (!durableFinalizeSucceeded(result)) {
    throw new Error("生成已完成，但原图或会话槽尚未持久化，将自动重试归档");
  }
  if (target && result.target?.url) {
    const firstGen = result.images?.[0]?.message_id || "";
    setMessages((current) => resolveMediaSlot(
      current, target.messageId, target.slotId, result.target!.url,
      result.target!.media_type, regeneration, firstGen,
    ));
    // 新生成内容即新封面：图片与视频都算（视频在仓库卡静音动态播放）。
    if (["image", "video"].includes(result.target.media_type) && owner.repoId !== "home") {
      setGeneratedCover(owner.repoId, result.target.url);
    }
    // 自动插画落库后触发 Visual CI 验收诊断（非阻断，fire-and-forget）
    if (firstGen && result.target.media_type === "image" && owner.repoId !== "home") {
      // 角色回归参考图：取当前作品角色底图的第一张作为相似度基准（顾凝霜/苏映晚等）
      const referenceImageForCi =
        (Object.values(characterBaseImages || {}).find((url) => !!url) as string) || "";
      // VLM 用设置中的「视觉大模型」配置；未配置时跳过 VLM 检测（仅机械检查）
      const vlm = settings.vlmModel;
      const vlmConfig = vlm && (
        vlm.mode === "local"
          ? (vlm.ollamaName ? {
              base_url: "http://localhost:11434/v1",
              api_key: "ollama",
              model: vlm.ollamaName,
              proxy: "",
            } : null)
          : (vlm.baseUrl && vlm.modelName ? {
              base_url: vlm.baseUrl,
              api_key: vlm.apiKey || "",
              model: vlm.modelName,
              // 视觉大模型可选本机 Ollama：回环端点必须直连（与对话/嵌入同一口径）。
              proxy: resolveEndpointProxy(vlm.baseUrl, vlm.proxyMode, globalProxyAddress(settings), settings.proxyEnabled),
            } : null)
      );
      void runVisualCiDiagnostic({
        generationId: firstGen,
        repoId: owner.repoId,
        outputDir: owner.outputDir,
        turnId: "",
        // 关键：必须带图片 URL，VLM 才能读取生成图做语义审计
        generationRecord: {
          prompt: generationPrompt,
          url: result.target!.url,
          display_url: result.target!.url,
        },
        referenceImageUrl: referenceImageForCi,
        // 未配置视觉大模型时不传 chat → 后端跳过 VLM，仅机械 Trace 检查
        chat: vlmConfig || undefined,
      }).catch(() => undefined);
    }
    if (result.durable && result.images.some((image) => image.persisted || image.snapshotted)) {
      window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: owner.threadId }));
    }
    return true;
  }
  const blocks = workflowMessages(result.messages);
  // ★ 墓碑过滤：工作流回灌消息若曾被用户删除（如删除后同一 generation 重 finalize），不得复活
  setMessages((current) => upsertMessages(current, deletedMessageTombstones.filterDeleted(threadId, blocks)));
  const firstMedia = blocks.find((message) => message.image || message.video);
  if (firstMedia && owner.repoId !== "home") setGeneratedCover(owner.repoId, firstMedia.image || firstMedia.video || "");
  if (result.durable && result.images.some((image) => image.persisted || image.snapshotted)) {
    window.dispatchEvent(new CustomEvent("laf-generation-saved", { detail: owner.threadId }));
  }
  return blocks.length > 0;
}
