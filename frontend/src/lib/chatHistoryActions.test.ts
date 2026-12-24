import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { editMessageRemote, saveSnapshot, sealMemory } from "../api/ai";
import type { RichContent } from "../components/RichInput";
import type { ChatMessage, MsgPart } from "../types/chat";
import { createChatHistoryActions } from "./chatHistoryActions";
import { ConversationHistoryRuntime } from "./conversationHistoryRuntime";
import { deletedMessageTombstones } from "./deletedMessageTombstones";

vi.mock("../api/ai", () => ({
  editMessageRemote: vi.fn(),
  saveSnapshot: vi.fn(),
  sealMemory: vi.fn(),
}));

const threadId = "history-actions";
const chatKey = `laf_chat_${threadId}`;
const draft: RichContent = { text: "修订后", parts: [{ type: "text", text: "修订后" }], images: [] };
const retained: ChatMessage = { id: "a0", role: "assistant", text: "前情", turnNo: 2 };
const original: ChatMessage = { id: "u1", role: "user", text: "原文" };
const reply: ChatMessage = { id: "a1", role: "assistant", text: "旧回复", turnNo: 3 };
const history = [retained, original, reply];

function setup(initial = history) {
  const messagesRef = { current: initial };
  const activeThreadRef = { current: threadId };
  const rewindingThreadRef = { current: null as string | null };
  const atBottomRef = { current: false };
  const persist = vi.fn();
  const historyRuntime = new ConversationHistoryRuntime(threadId, localStorage);
  historyRuntime.bind({
    current: () => messagesRef.current,
    publish: (next) => { messagesRef.current = next; },
    persist,
  });
  const onNotify = vi.fn();
  const dispatchSend = vi.fn();
  const runFreeText = vi.fn();
  const actions = createChatHistoryActions({
    threadId, chatKey, historyRuntime, messagesRef, activeThreadRef, rewindingThreadRef, atBottomRef,
    memory: { outputDir: "", repoId: threadId, cardName: "", cardNames: [] },
    agentBusyRef: { current: false },
    isGenerating: false,
    blocksResend: () => false,
    onNotify, pushBot: vi.fn(), askConfirm: vi.fn(), dispatchSend, runFreeText,
  });
  return { ...actions, messagesRef, activeThreadRef, rewindingThreadRef, atBottomRef,
    persist, onNotify, dispatchSend, runFreeText };
}

beforeEach(() => {
  vi.resetAllMocks();
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
  deletedMessageTombstones.clear(threadId);
  vi.mocked(sealMemory).mockResolvedValue({
    chronicle_sealed: 0, facts_sealed: 0, state_undone: 0, state_incomplete: [], last_turn_rewound: false,
  });
});

afterEach(() => { vi.unstubAllGlobals(); });

describe("会话历史操作", () => {
  it("快照拒绝编辑回退时保留原历史和待发草稿，允许重试", async () => {
    const state = setup();
    vi.mocked(saveSnapshot)
      .mockResolvedValueOnce({ ok: true, saved: false })
      .mockResolvedValueOnce({ ok: true, saved: true });

    await expect(state.resendEditedMessage(original.id, draft)).resolves.toBe(false);
    expect(state.messagesRef.current).toEqual(history);
    expect(state.dispatchSend).not.toHaveBeenCalled();
    expect(sealMemory).not.toHaveBeenCalled();
    expect(state.onNotify).toHaveBeenCalledWith("保存编辑回退失败，草稿已保留，请重试", "error");
    expect(state.rewindingThreadRef.current).toBeNull();

    await expect(state.resendEditedMessage(original.id, draft)).resolves.toBe(true);
    expect(state.messagesRef.current).toEqual([retained]);
    expect(JSON.parse(localStorage.getItem(chatKey)!)).toEqual([retained]);
    expect(state.persist).not.toHaveBeenCalled();
    expect(deletedMessageTombstones.filterDeleted(threadId, history)).toEqual([retained]);
    expect(sealMemory).toHaveBeenCalledWith(expect.objectContaining({ turns: [3], mode: "delete" }));
    expect(state.atBottomRef.current).toBe(true);
    expect(state.dispatchSend).toHaveBeenCalledExactlyOnceWith(draft);
  });

  it("编辑回退等待快照时切换会话，旧回退不能覆盖新会话或重新发送", async () => {
    const state = setup();
    let acknowledgeSnapshot!: (result: Awaited<ReturnType<typeof saveSnapshot>>) => void;
    vi.mocked(saveSnapshot).mockImplementationOnce(() => new Promise((resolve) => {
      acknowledgeSnapshot = resolve;
    }));

    const resend = state.resendEditedMessage(original.id, draft);
    expect(saveSnapshot).toHaveBeenCalledExactlyOnceWith(threadId, [retained]);
    state.activeThreadRef.current = "another-thread";
    state.messagesRef.current = [{ id: "other", role: "user", text: "新会话" }];
    acknowledgeSnapshot({ ok: true, saved: true });

    await expect(resend).resolves.toBe(false);
    expect(state.messagesRef.current.map(({ id }) => id)).toEqual(["other"]);
    expect(localStorage.getItem(chatKey)).toBeNull();
    expect(state.dispatchSend).not.toHaveBeenCalled();
    expect(state.rewindingThreadRef.current).toBeNull();
  });

  it("就地编辑正文保留内嵌媒体位置，并向后端提交原消息 ID", () => {
    const slot: MsgPart = { type: "media-slot", slotId: "image-1", kind: "image", status: "pending" };
    const withSlot: ChatMessage = { ...reply, parts: [
      { type: "text", text: "保留这段正文到图前" }, slot, { type: "text", text: "旧结尾" },
    ] };
    const state = setup([withSlot]);
    vi.mocked(editMessageRemote).mockResolvedValue({ ok: true, updated: true });
    const expected = {
      ...reply,
      text: "保留这段正文到图前新结尾",
      parts: [{ type: "text", text: "保留这段正文到图前" }, slot, { type: "text", text: "新结尾" }],
    };

    state.editMessage(reply.id, expected.text);

    expect(state.messagesRef.current).toEqual([expected]);
    expect(editMessageRemote).toHaveBeenCalledExactlyOnceWith(threadId, expected);
  });

  it("删除旧回复记录墓碑，旧快照不能恢复该回复", () => {
    const state = setup();
    state.deleteMessage(reply.id);
    expect(state.messagesRef.current).toEqual([retained, original]);
    expect(deletedMessageTombstones.filterDeleted(threadId, history)).toEqual([retained, original]);
    expect(sealMemory).toHaveBeenCalledWith(expect.objectContaining({ turns: [3], mode: "delete" }));
  });

  it("正文重生成按原回合封口并复用回合号", async () => {
    const state = setup();
    await state.regenerateMessage(original.id);
    expect(state.messagesRef.current).toEqual([retained, original]);
    expect(sealMemory).toHaveBeenLastCalledWith(expect.objectContaining({ turns: [3], mode: "regenerate" }));
    expect(state.runFreeText).toHaveBeenCalledExactlyOnceWith(
      original.text, expect.objectContaining({ text: original.text }), true, original.id, [retained], 3,
    );
  });
});
