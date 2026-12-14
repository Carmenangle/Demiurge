import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Activity, X } from "lucide-react";
import { subscribeWorkflowBuildActivities, type WorkflowBuildActivity } from "../lib/workflowBuildActivity";
import { subscribeChatBackgroundActivities, type ChatBackgroundActivity } from "../lib/chatBackgroundActivity";
import {
  subscribeComfyBackgroundActivities, type ComfyActivityKind, type ComfyBackgroundActivity,
} from "../lib/comfyBackgroundActivity";
import { subscribeJobActivities, JOB_KIND_LABEL, jobTarget, type JobActivity } from "../lib/jobActivity";
import { type Generation } from "../api/ai/rag";
import { subscribeSubsystemActivities, type SubsystemActivity } from "../lib/subsystemActivity";
import {
  subscribePlanTaskActivities,
  visiblePlanActivities,
  type PlanTaskActivity,
} from "../lib/planTaskActivity";
import {
  announceFloatingPanel, subscribeFloatingPanels,
} from "../lib/floatingPanels";

const FAB_TOP_KEY = "laf_support_fab_top";
const STATUS_LABEL: Record<string, string> = {
  queued: "计划排队中", running: "计划执行中", awaiting_approval: "计划待审批",
  blocked: "计划受阻", done: "计划已完成", partial: "计划部分完成",
  error: "计划失败", cancelled: "计划已取消",
};
const FAB_HIDDEN_KEY = "laf_support_hidden";
// ComfyUI 在途任务标题：按媒体类型分流，视频任务不得再显示成「出图」。
const COMFY_ACTIVITY_LABEL: Record<ComfyActivityKind, string> = {
  image: "出图中",
  video: "出视频中",
  audio: "出音频中",
};

export function SupportWidget(props: {
  chat: unknown;
  embed: unknown;
  repoId: string;
  onOpenChat: (threadId: string) => void;
  /** 点击下载/节点/LoRA 活动时跳到设置对应子视图（models / node-manager / lora-data）。 */
  onOpenSettings?: (subView: string) => void;
  /** 点击反推/描述/场景图 job 时深链回该资产详情（2026-11-19；目标由前端 registerJobTarget 登记）。 */
  onOpenAsset?: (gen: Generation) => void;
}) {
  const [open, setOpen] = useState(false);
  const [activities, setActivities] = useState<WorkflowBuildActivity[]>([]);
  const [chatActivities, setChatActivities] = useState<ChatBackgroundActivity[]>([]);
  const [comfyActivities, setComfyActivities] = useState<ComfyBackgroundActivity[]>([]);
  const [planActivities, setPlanActivities] = useState<PlanTaskActivity[]>([]);
  const [jobActivities, setJobActivities] = useState<JobActivity[]>([]);
  const [subsystemActivities, setSubsystemActivities] = useState<SubsystemActivity[]>([]);
  const [fabTop, setFabTop] = useState<number>(() => {
    const value = Number(localStorage.getItem(FAB_TOP_KEY));
    // 快捷工具默认 innerHeight-148 ⇒ 后台活动再高 66px（56 高 + 10 间隙）。
    const fallback = window.innerHeight - 214;
    if (!Number.isFinite(value) || value <= 0) return fallback;
    // 旧默认 `innerHeight-80` 会被 CSS 钉在右下、与快捷工具重叠；一次性抬到快捷工具上方。
    if (Math.abs(value - (window.innerHeight - 80)) < 8) return fallback;
    // 两个浮标位置完全相同＝历史锁死/拖动残留，错开 66px，别叠成一个。
    const quickTop = Number(localStorage.getItem("laf_quick_tools_fab_top"));
    if (Number.isFinite(quickTop) && Math.abs(value - quickTop) < 8) {
      return Math.max(8, quickTop - 66);
    }
    return value;
  });
  const [hidden, setHidden] = useState(() => localStorage.getItem(FAB_HIDDEN_KEY) === "1");
  const dragRef = useRef<{ moved: boolean; startY: number; startTop: number } | null>(null);
  const longPressRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => subscribeWorkflowBuildActivities(setActivities), []);
  useEffect(() => subscribeChatBackgroundActivities(setChatActivities), []);
  useEffect(() => subscribeComfyBackgroundActivities(setComfyActivities), []);
  useEffect(() => subscribePlanTaskActivities(setPlanActivities), []);
  useEffect(() => subscribeJobActivities(setJobActivities), []);
  useEffect(() => subscribeSubsystemActivities(setSubsystemActivities), []);
  useEffect(() => { localStorage.setItem(FAB_TOP_KEY, String(fabTop)); }, [fabTop]);
  useEffect(() => { localStorage.setItem(FAB_HIDDEN_KEY, hidden ? "1" : "0"); }, [hidden]);
  useEffect(() => () => { if (longPressRef.current) clearTimeout(longPressRef.current); }, []);
  useEffect(() => subscribeFloatingPanels("support", () => setOpen(false)), []);

  const onFabPointerDown = (event: React.PointerEvent) => {
    (event.target as HTMLElement).setPointerCapture(event.pointerId);
    dragRef.current = { moved: false, startY: event.clientY, startTop: fabTop };
    longPressRef.current = setTimeout(() => {
      if (dragRef.current && !dragRef.current.moved) { setHidden(true); dragRef.current = null; }
    }, 600);
  };
  const onFabPointerMove = (event: React.PointerEvent) => {
    const drag = dragRef.current;
    if (!drag) return;
    const delta = event.clientY - drag.startY;
    if (Math.abs(delta) > 4) { drag.moved = true; if (longPressRef.current) clearTimeout(longPressRef.current); }
    setFabTop(Math.min(window.innerHeight - 64, Math.max(8, drag.startTop + delta)));
  };
  const onFabPointerUp = () => {
    if (longPressRef.current) clearTimeout(longPressRef.current);
    const drag = dragRef.current; dragRef.current = null;
    if (drag && !drag.moved) {
      announceFloatingPanel("support");
      setOpen(true);
    }
  };

  const running = activities.filter((item) => item.status === "queued" || item.status === "running");
  // 同一次对话的两个活动合并：对话生成中（编译计划）时，隐藏同会话的计划活动；
  // 生成结束（chat 活动消失）后，计划活动自然显示为「待审批/执行中」。
  const runningChatThreads = new Set(
    chatActivities.filter((c) => c.kind === "running").map((c) => c.threadId),
  );
  const visiblePlans = visiblePlanActivities(planActivities, runningChatThreads);
  const runningJobs = jobActivities.filter((j) => j.status === "running");
  const failedJobs = jobActivities.filter((j) => j.status === "failed");
  const total = running.length + chatActivities.length + comfyActivities.length
    + visiblePlans.length + runningJobs.length + failedJobs.length
    + subsystemActivities.length;
  const openRepoChat = (threadId: string) => { props.onOpenChat(threadId); setOpen(false); };
  const openSettings = (subView: string) => {
    if (!props.onOpenSettings) return;
    props.onOpenSettings(subView);
    setOpen(false);
  };
  if (hidden) return <button className="support-handle" title="显示后台活动" onClick={() => setHidden(false)}>&lt;&lt;&lt;</button>;
  if (!open) return (
    <button className="support-fab" title="后台活动（拖动可移动，长按隐藏）" style={{ top: fabTop, bottom: "auto" }}
      onPointerDown={onFabPointerDown} onPointerMove={onFabPointerMove} onPointerUp={onFabPointerUp}>
      <Activity className="support-fab-headset" size={24} />
      {total > 0 && <span className="support-activity-count">{total}</span>}
      <span className="support-fab-emblem" aria-hidden="true" />
    </button>
  );
  return createPortal(
    <div className="support-panel">
      <header><span>后台活动</span><button className="icon-btn" onClick={() => setOpen(false)}><X size={18} /></button></header>
      <div className="support-body">
        {total === 0 && <div className="support-msg bot">当前没有正在运行的后台对话。</div>}
        {comfyActivities.map((item) => (
          <button key={`comfy-${item.promptId}`} className="support-activity"
            onClick={() => openRepoChat(item.threadId)}>
            <strong>{COMFY_ACTIVITY_LABEL[item.kind]}</strong>
            <span>{item.label}</span>
          </button>
        ))}
        {[...runningJobs, ...failedJobs].map((job) => {
          const pct = job.total > 0 ? Math.min(100, Math.round((job.done / job.total) * 100)) : 0;
          const target = jobTarget(job.id);
          const clickable = !!target && !!props.onOpenAsset;
          return (
            <div key={`job-${job.id}`} className="support-activity"
              style={{ display: "block", textAlign: "left", cursor: clickable ? "pointer" : "default" }}
              title={clickable ? "点击打开该资产详情" : undefined}
              onClick={clickable ? () => { props.onOpenAsset?.(target as Generation); setOpen(false); } : undefined}>
              <strong>{JOB_KIND_LABEL[job.kind] ?? job.kind}</strong>
              <span>
                {job.label}
                {job.status === "failed"
                  ? `　失败：${job.error || "未知错误"}`
                  : `　${job.done}/${job.total}`}
                {/* 成功/失败拆分（批量描述常有单张失败，只看 X/N 判断不出还剩多少没补上） */}
                {job.detail ? `　${job.detail}` : ""}
              </span>
              {job.status === "running" && (
                <div title={`${pct}%`} style={{
                  marginTop: 6, height: 6, borderRadius: 3, overflow: "hidden",
                  background: "rgba(127,127,127,.25)",
                }}>
                  <div style={{
                    width: `${pct}%`, height: "100%", background: "#3b82f6",
                    transition: "width .3s ease",
                  }} />
                </div>
              )}
            </div>
          );
        })}
        {subsystemActivities.map((item) => {
          const clickable = Boolean(item.target || item.repo_id);
          return (
            <div key={`sub-${item.id}`} className="support-activity"
              style={{ display: "block", textAlign: "left", cursor: clickable ? "pointer" : "default" }}
              title={item.target ? "点击打开对应设置面板" : item.repo_id ? "点击回到对应会话" : ""}
              onClick={() => {
                if (item.target) openSettings(item.target);
                else if (item.repo_id) openRepoChat(item.repo_id);
              }}>
              <strong>{item.title}</strong>
              <span>
                {item.repoLabel ? `${item.repoLabel} · ` : ""}{item.label}
                {item.progress ? `　${item.progress}` : ""}
                {item.status === "failed" ? `　失败：${item.error || "未知错误"}` : ""}
              </span>
            </div>
          );
        })}
        {chatActivities.map((item) => (
          <button key={`chat-${item.taskId || item.threadId}`} className="support-activity"
            onClick={() => openRepoChat(item.threadId)}>
            <strong>
              {item.activity === "plan" ? "编排中" : item.kind === "running" ? "生成中" : "排队中"}
            </strong>
            <span>{item.label}{item.need ? `：${item.need}` : ""}</span>
          </button>
        ))}
        {visiblePlans.map((item) => (
          <div key={`plan-${item.id}`} className="support-activity"
            style={{ display: "block", textAlign: "left", cursor: "pointer" }}
            onClick={() => openRepoChat(item.repo_id)} title="点击回到对应会话">
            <strong>{STATUS_LABEL[item.status] ?? item.status}</strong>
            <span>{item.progress}：{item.intent}</span>
            {item.status === "awaiting_approval" && (
              <span style={{ display: "block", marginTop: 4, color: "#d23b3b", fontSize: 12 }}>
                ● 待批准——点击回到对话，在计划卡上点「批准执行」
              </span>
            )}
          </div>
        ))}
        {running.map((item) => (
          <button key={item.id} className="support-activity" onClick={() => { if (item.sessionId !== "draft") localStorage.setItem("laf_build_last_session", item.sessionId); window.location.hash = "#/ai-build"; setOpen(false); }}>
            <strong>{item.status === "running" ? "思考中" : "排队中"}</strong><span>{item.need}</span>
          </button>
        ))}
      </div>
    </div>,
    document.body,
  );
}
