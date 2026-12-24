import { useEffect, useRef, useState } from "react";
import { cancelAgent, multiAgent } from "../api/ai/agent";
import type { ReadOnlyAgentInvocation } from "../api/ai/agentInvocation";
import { useT } from "./i18n";

type ModelOptions = Pick<ReadOnlyAgentInvocation, "chat" | "outputLang" | "uiLang">;
export const ORCHESTRATOR_AGENT_ID = "builtin:orchestrator";

const receipts = {
  "delegation.succeeded": "succeeded",
  "delegation.legacy_text": "legacy_text",
  "delegation.failed": "failed",
  "delegation.blocked": "blocked",
  "delegation.pending": "pending",
  "delegation.running": "running",
  "delegation.cancelled": "cancelled",
  "delegation.interrupted": "interrupted",
} as const;
type ReceiptStatus = typeof receipts[keyof typeof receipts];

const captions: Record<ReceiptStatus, string> = {
  succeeded: "已完成", legacy_text: "收到旧格式文本，尚未审核",
  failed: "委派失败", blocked: "委派受阻", pending: "回执仍处于待处理状态",
  running: "回执仍处于运行状态", cancelled: "已停止", interrupted: "委派中断",
};

type State = {
  status: ReceiptStatus | "idle";
  busy: boolean;
  result: string;
  detail: string;
  progress: string;
  partialResult: string;
};
type ActiveRun = { threadId: string; abort?: () => void };
const initialState: State = { status: "idle", busy: false, result: "", detail: "", progress: "", partialResult: "" };

export function useReadOnlyDelegation(model: ModelOptions) {
  const { t } = useT();
  const active = useRef<ActiveRun | null>(null);
  const [state, setState] = useState(initialState);
  const statusText = state.busy ? t("执行中…") : state.status === "idle" ? "" : t(captions[state.status]);

  function cancelActive() {
    const run = active.current;
    if (!run) return;
    active.current = null;
    run.abort?.();
    void cancelAgent(run.threadId).catch(() => undefined);
  }

  useEffect(() => cancelActive, []);

  function start(agentId: string, task: string) {
    if (active.current || !task.trim() || !agentId || !model.chat.modelName) return;
    const threadId = `delegate-${crypto.randomUUID().replace(/-/g, "")}`;
    const run: ActiveRun = { threadId };
    active.current = run;
    setState({ ...initialState, busy: true, status: "running" });
    let receipt: { status: ReceiptStatus; text: string } | undefined;
    let result = "";
    const reviewedParts: string[] = [];
    let signal: "error" | "interrupted" | undefined;
    run.abort = multiAgent({ ...model, readOnlyDelegate: true, threadId, agentId, message: task.trim() }, {
      onEvent(event) {
        if (active.current !== run) return;
        if (event.type === "trace") {
          if (agentId === ORCHESTRATOR_AGENT_ID && event.detail === "delegation.progress") {
            setState((current) => ({ ...current, progress: event.text }));
          } else if (agentId === ORCHESTRATOR_AGENT_ID && event.detail === "delegation.partial_result") {
            if (event.text.trim()) reviewedParts.push(event.text);
          } else if (event.detail && Object.prototype.hasOwnProperty.call(receipts, event.detail)) {
            receipt = { status: receipts[event.detail as keyof typeof receipts], text: event.text };
          }
        } else if (event.type === "replace") {
          result = event.text;
        } else if (event.type === "error" || event.type === "interrupted") {
          signal = event.type;
        }
      },
      onDone(error, failure) {
        if (active.current !== run) return;
        active.current = null;
        if (failure?.kind === "http") {
          const detail = failure.status === 400 && typeof error === "string" ? error : "";
          setState({ ...initialState, status: "failed", detail });
        } else if (failure?.kind === "interrupted" || !receipt) {
          const status = !failure && signal === "error" ? "failed" : "interrupted";
          setState({ ...initialState, status });
        } else if (receipt.status === "succeeded" || receipt.status === "legacy_text") {
          if (result.trim() && !signal) {
            setState({ ...initialState, status: receipt.status, result });
          } else {
            setState({ ...initialState, status: signal === "error" ? "failed" : "interrupted" });
          }
        } else {
          setState({ ...initialState, status: receipt.status,
            detail: receipt.status === "cancelled" ? "" : receipt.text,
            partialResult: receipt.status === "failed" || receipt.status === "blocked" ? reviewedParts.join("\n\n") : "" });
        }
      },
    });
  }

  function stop() {
    if (!active.current) return;
    cancelActive();
    setState({ ...initialState, status: "cancelled" });
  }

  return { ...state, statusText, start, stop };
}
