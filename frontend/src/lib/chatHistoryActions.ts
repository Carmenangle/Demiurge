import type { MutableRefObject } from "react";
import { editMessageRemote, saveSnapshot, sealMemory } from "../api/ai";
import type { RichContent } from "../components/RichInput";
import type { ChatMessage, MsgPart } from "../types/chat";
import { prepareConversationRegeneration } from "./chatGeneration";
import type { ConversationHistoryRuntime } from "./conversationHistoryRuntime";
import { deletedMessageTombstones } from "./deletedMessageTombstones";
import { nextStoryTurnNo, sealTurnsOf } from "./storyTurn";
import { WORKFLOW_PLANNING_PLACEHOLDER } from "./workflowOrchestration";
import { markPlanDeleted } from "./workflowPlanTaskRegistry";

interface ChatHistoryActionsDeps {
  threadId: string;
  chatKey: string;
  memory: Omit<Parameters<typeof sealMemory>[0], "turns" | "mode">;
  historyRuntime: ConversationHistoryRuntime;
  messagesRef: MutableRefObject<ChatMessage[]>;
  agentBusyRef: MutableRefObject<boolean>;
  activeThreadRef: MutableRefObject<string>;
  rewindingThreadRef: MutableRefObject<string | null>;
  atBottomRef: MutableRefObject<boolean>;
  isGenerating: boolean;
  blocksResend: () => boolean;
  onNotify?: (text: string, kind: "info" | "error") => void;
  pushBot: (text: string) => void;
  askConfirm: (message: string) => Promise<boolean>;
  dispatchSend: (content: RichContent) => void;
  runFreeText: (
    text: string,
    content: RichContent,
    skipUserMsg: boolean,
    userMsgId: string,
    history: readonly ChatMessage[],
    storyTurn: number,
  ) => void;
}

export function createChatHistoryActions({
  threadId, chatKey, memory, historyRuntime, messagesRef,
  agentBusyRef, activeThreadRef, rewindingThreadRef, atBottomRef,
  isGenerating, blocksResend, onNotify, pushBot, askConfirm, dispatchSend, runFreeText,
}: ChatHistoryActionsDeps) {
  // M1 记忆封口（2026-09-06 用户定案）：删除/重生成回合的派生记忆级联封口——
  // 「当前会话展示内容就是完整的记忆与上下文」。封口失败不阻断操作（降级为旧行为）。
  const sealTurns = async (removed: readonly ChatMessage[], mode: "delete" | "regenerate" = "delete") => {
    const turns = sealTurnsOf(removed);
    if (turns.length === 0) return;
    try {
      const result = await sealMemory({
        ...memory,
        turns,
        mode,
      });
      if (result.state_incomplete?.length) {
        // M1 审计 #2：这些字段的审计已截断，无法证明精确还原（保守保留现值）
        console.warn("[memory-seal] 以下状态字段无法精确回滚（审计窗口截断）：",
          result.state_incomplete);
      }
    } catch (err) {
      console.warn("[memory-seal] 记忆封口失败（不影响删除/重生成本身）", err);
    }
  };

  const resendEditedMessage = async (id: string, content: RichContent): Promise<boolean> => {
    if (rewindingThreadRef.current !== null) return false;
    if (agentBusyRef.current || blocksResend()) {
      onNotify?.("请等当前回复和排队消息结束后再编辑重发", "info");
      return false;
    }
    const current = messagesRef.current;
    const index = current.findIndex((message) => message.id === id && message.role === "user");
    if (index < 0) {
      onNotify?.("原消息已经不在会话里，请取消编辑后重新发送", "error");
      return false;
    }
    const retained = current.slice(0, index);
    const removed = current.slice(index);
    rewindingThreadRef.current = threadId;
    try {
      if (threadId !== "home") {
        try {
          const result = await saveSnapshot(threadId, retained);
          if (!result.ok || !result.saved) throw new Error("snapshot rejected");
        } catch {
          onNotify?.("保存编辑回退失败，草稿已保留，请重试", "error");
          return false;
        }
      }
      for (const message of removed) {
        recordDiscardedMessage(message);
      }
      if (activeThreadRef.current === threadId) {
        historyRuntime.replace(retained, threadId === "home");
        if (threadId !== "home") {
          try { localStorage.setItem(chatKey, JSON.stringify(retained)); } catch { /* ignore quota */ }
        }
      }
      await sealTurns(removed);
      if (activeThreadRef.current !== threadId) return false;
      atBottomRef.current = true;
      dispatchSend(content);
      return true;
    } finally {
      rewindingThreadRef.current = null;
    }
  };

  const regenerateMessage = async (messageId: string) => {
    if (isGenerating) return;
    const replay = prepareConversationRegeneration(messagesRef.current, messageId);
    if (!replay) return;
    const discardedMessages = messagesRef.current.slice(replay.retained.length);
    const discarded = discardedMessages.length;
    if (discarded > 1 && !await askConfirm(`重新生成将删除此消息后的 ${discarded} 条消息，是否继续？`)) {
      return;
    }
    // M1 记忆封口：被丢弃楼层的派生记忆（纪要/事实/状态）按回合级联封口，
    // 旧结果不再影响重新生成；同回合重写（回合号持久化，不倒退）。
    await sealTurns(discardedMessages, "regenerate");
    const reusedTurn = sealTurnsOf(discardedMessages)[0]
      ?? nextStoryTurnNo(replay.history);
    historyRuntime.replace(replay.retained);
    atBottomRef.current = true;
    runFreeText(
      replay.content.text.trim(), replay.content, true, messageId, replay.history,
      reusedTurn,
    );
  };

  // ===== ④ AI 消息就地编辑 =====
  // 改 text；若有 parts 则按「槽前文本尾部锚」在新文本中重定位媒体槽（保留图片相对位置）。
  // 旧实现把全部媒体槽无条件下挪到消息末尾——图片还在生成中时点编辑保存，图片就漂到
  // 消息尾部、不在原来段落下方（2026-09-12 用户实锤）。
  const editMessage = (id: string, text: string) => {
    let edited: ChatMessage | null = null;
    historyRuntime.replace(messagesRef.current.map((m) => {
      if (m.id !== id) return m;
      if (m.parts && m.parts.length > 0) {
        const slots = m.parts.filter((p) => p.type !== "text");
        if (slots.length === 0) {
          return { ...m, text, parts: text ? [{ type: "text" as const, text }] : [] };
        }
        // 为每个槽计算新文本中的插入点：取该槽之前累计文本的尾部片段（40/24/12 字逐级缩短）
        // 在新文本中向后搜索；找不到锚的槽按原顺序追加到末尾（退化为旧行为，不丢槽）。
        const positioned: { slot: typeof slots[number]; at: number }[] = [];
        const fallback: typeof slots[number][] = [];
        let accText = "";
        for (const p of m.parts) {
          if (p.type === "text") {
            accText = (accText + (p.text || "")).slice(-64);
            continue;
          }
          const tail = accText.replace(/\s+$/g, "");
          let at = -1;
          for (const size of [40, 24, 12]) {
            const probe = tail.slice(-size);
            if (probe.length < 6) continue;
            const idx = text.indexOf(probe);
            if (idx >= 0) { at = idx + probe.length; break; }
          }
          if (at >= 0 && at <= text.length) positioned.push({ slot: p, at });
          else fallback.push(p);
        }
        positioned.sort((a, b) => a.at - b.at);
        const parts: MsgPart[] = [];
        let cursor = 0;
        for (const { slot, at } of positioned) {
          const cut = Math.max(cursor, Math.min(text.length, at));
          if (cut > cursor) parts.push({ type: "text" as const, text: text.slice(cursor, cut) });
          parts.push(slot);
          cursor = cut;
        }
        if (cursor < text.length) parts.push({ type: "text" as const, text: text.slice(cursor) });
        for (const slot of fallback) parts.push(slot);
        if (parts.length === 0 && text) parts.push({ type: "text" as const, text });
        edited = { ...m, text, parts };
        return edited;
      }
      edited = { ...m, text };
      return edited;
    }));
    // 编辑原子落库（2026-09-13 实锤：只靠全量快照保存，静默失败后下一轮生成会把
    // 编辑打回——用户删掉的「（正文到此…）」在新生成后重新出现）。失败必须可见。
    if (edited) {
      editMessageRemote(threadId, edited)
        .then((r) => {
          if (!r.ok || !r.updated) throw new Error(r.updated ? "rejected" : "message not found");
        })
        .catch(() => {
          pushBot("⚠️ 编辑保存失败：本轮修改只在本机生效，重新生成后可能被旧内容覆盖。请重试编辑或检查后端连接。");
        });
    }
  };

  const recordDiscardedMessage = (message: ChatMessage) => {
    if (message.portsPlan || message.text === WORKFLOW_PLANNING_PLACEHOLDER) markPlanDeleted(message.id);
    deletedMessageTombstones.record(threadId, message.id);
  };

  // 删除单条消息（用户/AI 均可）。立即更新 ref + 后端快照；下次请求同时显式上传该可见历史。
  // ★ 记录墓碑：删除落库与 agent 恢复轮询/快照回灌存在竞态，回灌路径须过滤墓碑防复活。
  const deleteMessage = (id: string) => {
    // M1 记忆封口：被删 AI 楼层的派生记忆按回合级联封口（等效记忆清除，失败不阻断删除）
    const removed = messagesRef.current.find((m) => m.id === id);
    if (removed && agentBusyRef.current && sealTurnsOf([removed]).length > 0
        && !window.confirm("生成任务进行中：现在删除无法立即封口该楼层的记忆（后台任务收尾可能把旧结果写回）。确定继续？")) {
      return;
    }
    if (removed) {
      void sealTurns([removed]);
      recordDiscardedMessage(removed);
    } else {
      deletedMessageTombstones.record(threadId, id);
    }
    historyRuntime.deleteMessage(id);
  };

  return { editMessage, deleteMessage, resendEditedMessage, regenerateMessage };
}
