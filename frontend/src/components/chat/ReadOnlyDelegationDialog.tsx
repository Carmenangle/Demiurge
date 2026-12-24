import { useEffect, useRef, useState } from "react";
import { Bot } from "lucide-react";
import type { Agent } from "../../api/agents";
import type { ReadOnlyAgentInvocation } from "../../api/ai/agentInvocation";
import { useT } from "../../lib/i18n";
import { ORCHESTRATOR_AGENT_ID, useReadOnlyDelegation } from "../../lib/useReadOnlyDelegation";

type Props = Pick<ReadOnlyAgentInvocation, "chat" | "outputLang" | "uiLang"> & {
  agents: Pick<Agent, "id" | "name">[];
  onClose: () => void;
};

export function ReadOnlyDelegationButton({ onClick }: { onClick: () => void }) {
  const { t } = useT();
  return (
    <button type="button" className="btn icon-only" onClick={onClick} title={t("只读委派")} aria-label={t("只读委派")}>
      <Bot size={15} />
      <span className="head-tool-text">{t("委派")}</span>
    </button>
  );
}

export function ReadOnlyDelegationDialog({ agents, chat, outputLang, uiLang, onClose }: Props) {
  const { t } = useT();
  const dialog = useRef<HTMLDialogElement>(null);
  const [selectedAgentId, setAgentId] = useState<string | null>(null);
  const agentId = selectedAgentId ?? agents[0]?.id ?? "";
  const [task, setTask] = useState("");
  const { busy, result, status, statusText, detail, progress, partialResult, start, stop } =
    useReadOnlyDelegation({ chat, outputLang, uiLang });

  useEffect(() => { dialog.current?.showModal(); }, []);

  return (
    <dialog ref={dialog} className="modal readonly-delegation-dialog" aria-labelledby="readonly-delegation-title"
      onCancel={(event) => { event.preventDefault(); onClose(); }}>
      <header className="readonly-delegation-header">
        <h3 id="readonly-delegation-title">{t("只读委派")}</h3>
        <button className="btn" onClick={onClose}>{t("关闭")}</button>
      </header>
      <div className="readonly-delegation-body">
        <p className="field-hint">{chat.modelName ? t("对话模型 {model}", { model: chat.modelName }) : t("请先选择对话模型")}</p>
        <form onSubmit={(event) => { event.preventDefault(); start(agentId, task); }}>
          <label className="field">{t("智能体")}
            <select value={agentId} onChange={(event) => setAgentId(event.target.value)} disabled={busy}>
              {!agentId && <option value="" disabled>{t("请选择委派方式")}</option>}
              {agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name || t("未命名")}</option>)}
              <option value={ORCHESTRATOR_AGENT_ID}>{t("自动分工")}</option>
            </select>
          </label>
          {agentId === ORCHESTRATOR_AGENT_ID && <p className="field-hint">{t("使用当前对话模型处理只读文本。最多 3 个任务，最多 2 个并行，最坏需要 13 次模型调用。")}</p>}
          <label className="field">{t("任务和参考文本")}
            <textarea rows={5} value={task} onChange={(event) => setTask(event.target.value)} disabled={busy} />
          </label>
          {statusText && <p role="status" data-status={status}>
            {statusText}
            {(progress || detail) && <><br />{progress || detail}</>}
          </p>}
          {result && <label className="field">{t("结果")}<textarea rows={7} readOnly value={result} /></label>}
          {partialResult && <label className="field">{t("已审核的部分结果")}<textarea rows={7} readOnly value={partialResult} /></label>}
          <div className="modal-actions">
            {busy ? <button key="stop" className="btn" type="button" onClick={stop}>{t("停止")}</button> : (
              <button key="start" className="btn primary" type="submit" disabled={!agentId || !task.trim() || !chat.modelName}>{t("开始委派")}</button>
            )}
          </div>
        </form>
      </div>
    </dialog>
  );
}
