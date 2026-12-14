// @vitest-environment jsdom
// 第 137 刀：消息流状态的单一属主。真机取证（2026-11-20 22:38）证明插画链**与流事件并发**
// （claim 比 turn.completed 早 1.4 s），而生产里两种写口径混用：
//   · applyStreamEvent：从 messagesRef 算**平值** → 写 ref → setMessages(平值)
//   · 插画链/持久化：setMessages(**函数式** updater)
// 平值会整条替换 React 更新队列的结果 ⇒ 同一批里排在它前面的函数式标记被抹掉。
// 本网用**真** reducer 与**真** markMediaSlotFailed 复刻该交错，不复刻业务逻辑。
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import type { ChatMessage } from "../types/chat";
import { useMessagesState, type MessagesState } from "./messagesState";
import { markMediaSlotFailed, reduceChatStreamEvent } from "./chatSessionEvents";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

type StreamEvent = Parameters<typeof reduceChatStreamEvent>[2];
type Api = { readonly current: MessagesState };

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function mount(): Promise<Api> {
  const box: { current: MessagesState | null } = { current: null };
  function Probe() {
    box.current = useMessagesState();
    return null;
  }
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => { root!.render(createElement(Probe)); });
  return {
    get current() { return box.current!; },
  };
}

afterEach(async () => {
  if (root) { await act(async () => { root!.unmount(); }); root = null; }
  host?.remove();
  host = null;
});

const BOT = "bot";
const req = (id: string, offset: number): StreamEvent => ({
  type: "illustrate_request", id, offset, prompt: "p", motion: 0, actors: [],
});

/** 生产 applyStreamEvent 的逐字口径：从 ref 算平值 → 写 ref → setMessages(平值)。 */
function stream(api: Api, event: StreamEvent): void {
  const next = reduceChatStreamEvent(api.current.messagesRef.current, BOT, event);
  api.current.messagesRef.current = next;
  api.current.setMessages(next);
}

function slots(api: Api): ChatMessage["parts"] {
  return api.current.messages.find((m) => m.id === BOT)?.parts;
}

async function seed(api: Api, text: string): Promise<void> {
  await act(async () => {
    api.current.setMessages([{ id: BOT, role: "assistant", text }]);
  });
}

describe("useMessagesState（第 137 刀：平值与函数式更新不得互相抹掉）", () => {
  it("同一批：函数式失败标记 + 按 ref 算出的平值流更新 ⇒ 标记与槽都在", async () => {
    const api = await mount();
    await seed(api, "第一段。第二段。");
    await act(async () => { stream(api, req("s0", 4)); stream(api, req("s1", 8)); });

    await act(async () => {
      api.current.setMessages((cur) =>
        markMediaSlotFailed(cur, BOT, "s0", "prompt_only", "试跑", ["p"]));
      stream(api, req("s2", 8));
    });

    const parts = slots(api)!;
    const s0 = parts.find((p) => p.slotId === "s0");
    expect(s0).toBeDefined();                       // 有对象可判（防空断言）
    expect(s0!.status).toBe("failed");
    expect(s0!.error).toBe("[prompt_only] 试跑");
    expect(parts.filter((p) => p.type === "media-slot").map((p) => p.slotId).sort())
      .toEqual(["s0", "s1", "s2"]);
  });

  it("15 槽并发交错（真机形状）：逐槽认领即标记失败，同时流还在插后面的槽", async () => {
    const api = await mount();
    await seed(api, "甲。乙。丙。丁。戊。");
    await act(async () => {
      for (let i = 0; i < 15; i += 1) {
        stream(api, req(`s${i}`, i % 5));
        // 链在流还没结束时就开始落定（真机：claim 早于 turn.completed）
        api.current.setMessages((cur) =>
          markMediaSlotFailed(cur, BOT, `s${i}`, "prompt_only", "试跑", ["p", i]));
      }
    });
    const parts = slots(api)!;
    const media = parts.filter((p) => p.type === "media-slot");
    expect(media).toHaveLength(15);
    expect(media.every((p) => p.status === "failed")).toBe(true);
    expect(media.every((p) => Boolean(p.error))).toBe(true);
  });

  it("纯平值序列照旧：ref 与状态同步，槽按序累积", async () => {
    const api = await mount();
    await seed(api, "正文。");
    await act(async () => { stream(api, req("a", 2)); });
    await act(async () => { stream(api, req("b", 3)); });
    expect(api.current.messagesRef.current).toBe(api.current.messages);
    expect(slots(api)!.filter((p) => p.type === "media-slot").map((p) => p.slotId))
      .toEqual(["a", "b"]);
  });

  it("函数式 updater 拿到的 current 必须是最新状态（含同批前面的平值）", async () => {
    const api = await mount();
    await seed(api, "正文。");
    const seen: number[] = [];
    await act(async () => {
      stream(api, req("a", 2));
      api.current.setMessages((cur) => {
        seen.push(cur.find((m) => m.id === BOT)!.parts!.filter((p) => p.slotId).length);
        return cur;
      });
    });
    expect(seen).toEqual([1]);
  });
});