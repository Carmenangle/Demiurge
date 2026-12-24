// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ReadOnlyAgentInvocation } from "../api/ai/agentInvocation";
import { setUiLang } from "./i18n";
import { useReadOnlyDelegation } from "./useReadOnlyDelegation";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const chat = { baseUrl: "", apiKey: "", modelName: "local-test" };

function event(type: string, data: Record<string, string>) {
  return "data: " + JSON.stringify({ protocol: "laf-chat-stream", version: 1, type, data }) + "\n\n";
}

function receipt(status: string, text: string) {
  return event("trace", { detail: "delegation." + status, text });
}

const done = "data: [DONE]\n\n";

describe("read-only delegation over SSE", () => {
  let root: Root;
  let current: ReturnType<typeof useReadOnlyDelegation>;

  beforeEach(() => {
    root = createRoot(document.createElement("div"));
  });

  afterEach(async () => {
    await act(() => root.unmount());
    setUiLang("zh");
    vi.unstubAllGlobals();
  });

  async function start(
    response: () => Response | Promise<Response>,
    options: Pick<ReadOnlyAgentInvocation, "outputLang" | "uiLang"> = {},
    agentId = "review",
  ) {
    const fetch = vi.fn(async (_url: string, _init: RequestInit) => response());
    vi.stubGlobal("fetch", fetch);
    function Host() {
      current = useReadOnlyDelegation({ chat, ...options });
      return null;
    }
    await act(() => root.render(<Host />));
    await act(() => current.start(agentId, "Check this text."));
    return JSON.parse(String(fetch.mock.calls[0][1].body));
  }

  it.each([
    ["succeeded", "已完成", "审稿结果"],
    ["legacy_text", "收到旧格式文本，尚未审核", "审稿结果"],
    ["failed", "委派失败", ""],
    ["blocked", "委派受阻", ""],
    ["pending", "回执仍处于待处理状态", ""],
    ["running", "回执仍处于运行状态", ""],
    ["cancelled", "已停止", ""],
    ["interrupted", "委派中断", ""],
  ])("preserves %s through the invocation, decoder, and hook", async (outcome, label, result) => {
    const content = result ? event("replace", { text: result }) :
      outcome === "cancelled" || outcome === "interrupted" ? event("interrupted", {}) :
        event("error", { message: "详情" });
    await start(() => new Response(
      event("delta", { text: "原始回执" }) + receipt(outcome, "详情") + content + done,
    ));
    expect(current).toMatchObject({ busy: false, status: outcome, statusText: label, result });
    if (["failed", "blocked", "pending", "running", "interrupted"].includes(outcome)) {
      expect(current.detail).toBe("详情");
    }
  });

  it.each([
    event("replace", { text: "无状态的结果" }) + done,
    event("delta", { text: "未经校验的部分回执" }) + done,
    receipt("succeeded", "已完成") + done,
    receipt("succeeded", "已完成") + event("replace", { text: "提前断开的结果" }),
  ])("withholds unconfirmed content even if replace appeared", async (body) => {
    await start(() => new Response(body));
    expect(current).toMatchObject({ busy: false, status: "interrupted", result: "" });
  });

  it.each(["failed", "blocked"])("shows progress and preserves each reviewed partial result on %s", async (status) => {
    let stream!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({ start(controller) { stream = controller; } });
    const encoder = new TextEncoder();
    await start(() => new Response(body), {}, "builtin:orchestrator");
    await act(async () => {
      stream.enqueue(encoder.encode(receipt("progress", "已审核 1 项") + receipt("partial_result", "已审核的建议")));
    });
    expect(current).toMatchObject({ busy: true, progress: "已审核 1 项", partialResult: "", result: "" });

    await act(async () => {
      stream.enqueue(encoder.encode(receipt("partial_result", "已审核的摘要") + receipt(status, "有子任务未通过") +
        event("error", { message: "有子任务未通过" }) + done));
      stream.close();
    });
    expect(current).toMatchObject({ busy: false, status, detail: "有子任务未通过",
      partialResult: "已审核的建议\n\n已审核的摘要", result: "" });
  });

  it.each([
    receipt("failed", "提前断开"),
    receipt("cancelled", "停止") + event("interrupted", {}) + done,
    receipt("succeeded", "完成") + event("replace", { text: "完整结果" }) + done,
  ])("withholds partial results when the failure is unconfirmed or does not apply", async (tail) => {
    await start(() => new Response(receipt("partial_result", "已审核的建议") + tail), {}, "builtin:orchestrator");
    expect(current.partialResult).toBe("");
  });

  it.each([
    ["zh", "委派模型未返回结果。", "委派失败", "委派中断"],
    ["en", "The delegated model returned no result.", "Delegation failed", "Delegation interrupted"],
    ["ja", "委任先のモデルから結果が返りませんでした。", "委任に失敗しました", "委任が中断されました"],
    ["ko", "위임받은 모델이 결과를 반환하지 않았습니다.", "위임 실패", "위임 중단"],
  ] as const)("uses %s for status and keeps the backend text verbatim", async (uiLang, detail, failed, dropped) => {
    setUiLang(uiLang);
    const body = await start(() => new Response(receipt("failed", detail) + event("error", { message: detail }) + done), {
      outputLang: "ko", uiLang,
    });
    expect(body.output_lang).toBe("ko");
    expect(current).toMatchObject({ status: "failed", statusText: failed, detail });

    await start(() => Promise.reject(new TypeError("Failed to fetch")), { outputLang: "ko", uiLang });
    expect(current).toMatchObject({ status: "interrupted", statusText: dropped, detail: "" });
  });

  it("surfaces localized validation errors when using the UI language", async () => {
    setUiLang("en");
    const detail = "Select an enabled custom agent.";
    const body = await start(() => new Response(JSON.stringify({ detail }), { status: 400 }), {
      outputLang: "follow", uiLang: "en",
    });
    expect(body.output_lang).toBe("en");
    expect(current).toMatchObject({ status: "failed", statusText: "Delegation failed", detail });
  });
});
