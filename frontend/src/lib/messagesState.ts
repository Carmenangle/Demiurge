// 消息流状态的单一属主（第 137 刀从 useChatSession 抽出）。
// React 的平值更新会整条替换更新队列的结果：生产里 applyStreamEvent 交平值、插画链/持久化交
// 函数式 updater，而 ref 只在渲染期同步 ⇒ 同批里排在平值前面的函数式标记被静默抹掉
// （真机 2026-11-20 22:38：插画链与流事件并发，claim 比 turn.completed 早 1.4 s）。
// 纪律：任何更新都从 ref 算并同步推进 ref；渲染期不再回写 ref（那会把 ref 拉回已提交的旧状态）。
import { useCallback, useRef, useState, type Dispatch, type SetStateAction } from "react";
import type { ChatMessage } from "../types/chat";

export interface MessagesState {
  messages: ChatMessage[];
  messagesRef: { current: ChatMessage[] };
  setMessages: Dispatch<SetStateAction<ChatMessage[]>>;
}

export function useMessagesState(): MessagesState {
  const [messages, setMessagesRaw] = useState<ChatMessage[]>([]);
  const messagesRef = useRef<ChatMessage[]>(messages);
  const setMessages = useCallback<Dispatch<SetStateAction<ChatMessage[]>>>((update) => {
    const next = typeof update === "function" ? update(messagesRef.current) : update;
    messagesRef.current = next;
    setMessagesRaw(next);
  }, []);
  return { messages, messagesRef, setMessages };
}