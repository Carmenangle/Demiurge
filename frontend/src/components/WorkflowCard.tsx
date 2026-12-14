import { useEffect, useRef, useState } from "react";
import { Sparkles, Workflow } from "lucide-react";
import { getTemplateRaw } from "../api/workflows";
import { comfyStatus } from "../api/comfyui";
import type { ChatMessage } from "../types/chat";
import { fmtOpResults } from "../lib/opResults";
import { lockUrl, workflowNodeTypes, postToFrame, isLafMessageFromStrict } from "../lib/lafLock";
import {
  canonicalWorkflowDraft, preservesWorkflowTopology,
} from "../lib/workflowDraft";
import { listLoras } from "../api/loras";
import { ConfirmModal } from "./Modal";
import {
  buildWorkflowLoraProposal, workflowLoraNames, type WorkflowLoraProposal,
} from "../lib/workflowLoraData";
import { captureWorkflowApiPrompt } from "../lib/workflowCapture";
import { MOBILE_PROFILE } from "../lib/mobileProfile";
import {
  NODE_VERIFY_GAPS_MS, isNodeSizeFor, isSharedWorkflowGraph, isSoloNodeGraph,
} from "../lib/workflowNodeGuard";
import {
  canvasBlockerMessage, canvasBlockerShortLabel, diagnoseCanvasBlocker,
} from "../lib/workflowCanvasBlocker";

// 工作流卡：所选节点一次载入同一个真实 ComfyUI 画布调参，
// 「选择完毕」直接从该画布用原生 graphToPrompt 抓取完整 API prompt；「AI 编排」触发上层规划。
export function WorkflowCard({
  msg,
  comfyUrl,
  chatModel,
  onDraft,
  onDone,
  onReopen,
  onRun,
  onNotify,
  onOrchestrate,
  isBusy = false,
  uploading = false,
  autoConfirm = false,
  plain = false,
}: {
  msg: ChatMessage;
  comfyUrl: string;
  chatModel: { baseUrl: string; apiKey: string; modelName: string };
  onDraft: (draftGraph: unknown) => void;
  onDone: (draftGraph: unknown, capturedGraph: unknown) => void;
  onReopen: () => void;
  onRun: () => void;
  onNotify: (text: string) => void;
  onOrchestrate: () => void;
  isBusy?: boolean;
  uploading?: boolean;  // 工作流上传/提交阶段（点击后 → submitGraph 返回前）
  /** 画布工具卡「选择完毕」入口：模板载入完成后自动执行一次 handleDone（与对话模式卡片直接抓取对齐） */
  autoConfirm?: boolean;
  /** 纯节点模式（编辑器左栏用）：去掉对话消息形态（头像/标题/引导说明/AI编排按钮），只留节点+操作 */
  plain?: boolean;
}) {
  const wf = msg.workflow!;
  const [fullWorkflow, setFullWorkflow] = useState<any>(null); // 完整原始工作流
  const [nodeIds, setNodeIds] = useState<string[]>([]);        // 选中节点（按顺序）
  const [loadErr, setLoadErr] = useState("");
  const [canvasLoaded, setCanvasLoaded] = useState(false);
  // ComfyUI 是否连上（2026-11-30）：由 NodeCard 上报。没有它就无法区分
  // 「ComfyUI 挂了」与「画布在慢载」——而用户报的「模板都加载出来了却说没载入完成」
  // 正是这两者被混成一句话导致的。模板 JSON 来自后端，不依赖它。
  const [comfyReady, setComfyReady] = useState(false);
  const [canvasFailed, setCanvasFailed] = useState(false);
  const initialDraftRef = useRef(wf.draftGraph);
  const [busy, setBusy] = useState(false);
  const [pendingLora, setPendingLora] = useState<{
    draft: any;
    graph: any;
    proposal: WorkflowLoraProposal;
  } | null>(null);

  // 取模板原始工作流 + 已选节点顺序
  useEffect(() => {
    getTemplateRaw(wf.templateId)
      .then((r) => {
        setFullWorkflow(canonicalWorkflowDraft(r.workflow, initialDraftRef.current));
        setCanvasLoaded(false);
        setNodeIds(r.exposed_ids || []);
      })
      .catch((e) => setLoadErr((e as Error).message));
  }, [wf.templateId]);

  const allNodesLoaded = !!fullWorkflow && (MOBILE_PROFILE || canvasLoaded);
  // 归因：到底是什么在挡着写入（null = 可以写）。文案见 lib/workflowCanvasBlocker。
  const blocker = diagnoseCanvasBlocker({
    hasTemplate: !!fullWorkflow,
    nodeCount: nodeIds.length,
    comfyReady,
    canvasLoaded,
    canvasFailed,
    mobile: MOBILE_PROFILE,
  });
  const captureFrameWindow = () =>
    (document.getElementById(`laf-workflow-${msg.id}`) as HTMLIFrameElement | null)?.contentWindow;

  /**
   * 把 LoRA 数据存档的 ops 写进画布并抓取 API prompt（编排态直接套用，2026-11-30）。
   *
   * 由 `handleDone`（编排态，无确认框）与 `applySavedLoraData`（手动确认后）共用，
   * 避免两条路径各写一份、日后只改一边。成功返回新草稿与 prompt，失败返回 null
   * 并已通过 onNotify 说明原因（调用方不要再补一句，免得多说）。
   *
   * ⚠ 必须声明在 handleDone 之前：两者互相引用，用 const 定义在后者会造成
   * 暂时性死区（调用时机虽晚，但依赖顺序应当显式，别靠运气）。
   */
  const applyLoraDataNow = async (
    baseGraph: unknown,
    baseDraft: unknown,
    proposal: WorkflowLoraProposal,
  ): Promise<{ draft: unknown; prompt: unknown } | null> => {
    if (proposal.ops.length === 0) {
      return { draft: baseDraft, prompt: baseGraph };
    }
    try {
      const captured = await captureWorkflowApiPrompt({
        workflow: baseDraft as any, comfyUrl, ops: proposal.ops,
        frameWindow: captureFrameWindow(), reuseFrame: true,
      });
      if (!captured.prompt) {
        onNotify("LoRA 数据写入工作流失败，请重试；当前参数尚未覆盖。");
        return null;
      }
      if (!preservesWorkflowTopology(baseDraft as any, captured.workflow)) {
        onNotify("LoRA 写入返回了残缺画布，已保留完整工作流，请重试。");
        return null;
      }
      const finalDraft = captured.workflow || baseDraft;
      setFullWorkflow(finalDraft);
      onDraft(finalDraft);
      onNotify(
        `已套用 LoRA 数据：覆盖 ${proposal.weightChanges} 个权重，`
        + `更新 ${proposal.promptChanges} 个正向提示词输入。`,
      );
      return { draft: finalDraft, prompt: captured.prompt };
    } catch (error) {
      onNotify(`LoRA 数据写入失败：${(error as Error).message}`);
      return null;
    }
  };

  // 「选择完毕」：直接从同一个完整拓扑画布抓取最新参数与原生 API prompt。
  // 不在提交前重发 load，否则用户刚调好的 widget 与自定义节点状态会被模板覆盖。
  const handleDone = async (ops?: any[], planMsgId?: string) => {
    // 画布还没载入完就静默 return 会让用户以为卡死（2026-11-30 实锤：
    // 系统提示「正在写入共享画布并自动选择完毕…」后再无反馈）。
    // 更要紧的是**别把原因说错**：ComfyUI 没连上和画布在慢载是两码事，
    // 一律说「还没载入完成」会让用户对着"模板都显示出来了"干着急。
    if (!fullWorkflow || !allNodesLoaded) {
      onNotify(blocker
        ? canvasBlockerMessage(blocker, comfyUrl)
        : "工作流画布还没载入完成，已暂不抓取参数。请等画布节点全部出现后再点「选择完毕」。");
      return;
    }
    setBusy(true);
    // 抓取总超时兜底：requestFrameMessage(3s)/captureWorkflowApiPrompt(30s) 各有内建超时，
    // 但 listLoras() 等 apiGet 无超时——后端接口挂起或 iframe 异常会永久「抓取参数中」。
    // 60s 强制报错并释放 busy，绝不无限等待。
    const guard = setTimeout(() => {
      setBusy(false);
      onNotify("抓取参数超时（60 秒）。请确认 ComfyUI 正在运行、后端未卡死后重试。");
    }, 60000);
    try {
      // 同一个 live frame 里 apply_ops / graphToPrompt，节点参数、DOM widget 状态与连线一起捕获。
      // 自写转换器无法还原自定义 JS 节点的 widget 映射，所以原生转换失败就报错，绝不静默回退。
      const { prompt: apiPrompt, workflow: capturedDraft, opResults } = await captureWorkflowApiPrompt({
        workflow: fullWorkflow, comfyUrl, ops, frameWindow: captureFrameWindow(), reuseFrame: true,
      });
      if (!preservesWorkflowTopology(fullWorkflow, capturedDraft)) {
        onNotify("捕获到的画布拓扑不完整，已阻止其覆盖完整工作流。请重新点「选择完毕」。");
        return;
      }
      const finalDraft = capturedDraft;
      setFullWorkflow(finalDraft);
      onDraft(finalDraft);
      if (!apiPrompt) {
        onNotify("用 ComfyUI 原生转换工作流超时/失败，请确认节点画布已就绪后重试「选择完毕」。");
        return; // 不存、不标记完成，避免提交错误的手写转换结果
      }
      if (ops && ops.length) {
        const okN = (opResults || []).filter((r: any) => r.ok).length;
        onNotify(`AI 已写入 ${okN}/${ops.length} 个输入口：\n${fmtOpResults(opResults || [])}\n参数已确认，直接输入 /s 出图。`);
        // 真正写完了才回报给外层去把计划卡标成「已应用」（2026-11-30）。
        // 之前是派发请求时就打标记，导致「已应用」名不副实：卡片可能压根没接管。
        window.dispatchEvent(new CustomEvent("laf-plan-applied", {
          detail: { cardId: msg.id, planMsgId, okN, total: ops.length },
        }));
      }
      const selectedLoras = workflowLoraNames(apiPrompt);
      if (selectedLoras.length > 0) {
        try {
          const loraItems = (await listLoras()).items;
          const proposal = buildWorkflowLoraProposal(apiPrompt, loraItems);
          if (proposal) {
            // 🔴 编排态（带 ops）不弹框，直接套用（2026-11-30 用户拍板「直接应用就行」）。
            //
            // 旧行为：只要检测到 LoRA 存档就 setPendingLora 后 return，把「选择完毕」
            // 整个挂起，等用户点一个 portal 渲染的确认框。用户的 Krea2 流 lora_stack 挂了
            // 9 个 LoRA，几乎必然命中 ⇒ 卡片永不 onDone ⇒ 65 秒后只能看到那句
            // 「说明这张卡没有接管自动写入」的兜底文案，而弹框可能在视口外根本看不见。
            //
            // 语义上：用户点「应用到画布」已经是明确意图，LoRA 存档只是**补充增强**，
            // 不该反过来阻断用户已经要做的事。所以编排态下直接合并写入并如实回报；
            // 手动「选择完毕」（无 ops）仍保留确认框——那时用户没表达过任何写入意图，
            // 覆盖权重应当先问一句。
            if (ops && ops.length > 0) {
              const merged = await applyLoraDataNow(apiPrompt, finalDraft, proposal);
              if (!merged) return;   // applyLoraDataNow 已给出失败原因
              onDone(merged.draft, merged.prompt);
              return;
            }
            setPendingLora({ draft: finalDraft, graph: apiPrompt, proposal });
            return;
          }
          onNotify(`检测到 LoRA：${selectedLoras.join("、")}，但没有对应的 LoRA 数据保存记录，已保留当前参数。`);
        } catch (error) {
          onNotify(`检测到 LoRA，但读取 LoRA 数据保存失败，已保留当前参数：${(error as Error).message}`);
        }
      }
      onDone(finalDraft, apiPrompt);
    } catch (e) {
      onNotify(`抓取参数失败：${(e as Error).message}`);
    } finally {
      clearTimeout(guard);
      setBusy(false);
    }
  };

  // autoConfirm（画布工具卡「选择完毕」）：模板载入完成后自动执行一次 handleDone，防重复触发。
  const handleDoneRef = useRef(handleDone);
  handleDoneRef.current = handleDone;
  const autoFiredRef = useRef(false);
  useEffect(() => {
    if (!autoConfirm || !fullWorkflow || !allNodesLoaded || wf.done || busy) return;
    if (autoFiredRef.current) return;
    autoFiredRef.current = true;
    // 等一拍让 WorkflowCard 自身 state 稳定（nodeIds 等），再触发抓取
    const timer = setTimeout(() => handleDoneRef.current(), 200);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoConfirm, fullWorkflow, allNodesLoaded]);

  const keepCurrentLoraData = () => {
    const pending = pendingLora;
    setPendingLora(null);
    if (pending) onDone(pending.draft, pending.graph);
  };

  /**
   * 手动「选择完毕」路径下的 LoRA 确认（只有用户在弹框里点了「使用保存数据」才会到这）。
   * 编排态（带 ops）不走这里，见 handleDone 里的直接套用分支。
   */
  const applySavedLoraData = async () => {
    const pending = pendingLora;
    if (!pending) return;
    setBusy(true);
    try {
      const merged = await applyLoraDataNow(pending.graph, pending.draft, pending.proposal);
      setPendingLora(null);
      if (!merged) return;   // 失败原因已由 applyLoraDataNow 说明
      onDone(merged.draft, merged.prompt);
    } finally {
      setBusy(false);
    }
  };

  // 监听 App 层「应用计划后自动选择完毕」请求：仅响应针对本卡的事件。
  // detail.ops 为 AI 计划的输入口操作，在完整图帧载入后执行，再 graphToPrompt 抓参。
  useEffect(() => {
    const onFinish = (e: Event) => {
      const detail = (e as CustomEvent).detail as { cardId: string; ops?: any[]; planMsgId?: string };
      if (detail?.cardId !== msg.id) return;
      // 静默忽略是 2026-11-30 用户实锤的问题根源：系统已经提示「正在写入共享画布…」，
      // 但这里因为 done/busy/未载入 直接不响应，界面就永远停在提示上，看不出卡在哪。
      // 每种跳过原因都要如实说出来。
      if (wf.done) {
        onNotify("这张工作流卡已确认过（画布已关闭），自动写入只对未确认的卡生效。"
          + "请在计划卡上点「更改」重开画布，或直接输入 /s 出图。");
        return;
      }
      if (busy) {
        onNotify("画布正在忙（可能刚触发过一次抓取），请稍等再重试。");
        return;
      }
      if (!fullWorkflow || !allNodesLoaded) {
        onNotify(blocker
          ? canvasBlockerMessage(blocker, comfyUrl)
          : "工作流画布还没载入完成，无法自动写入。请等节点全部出现后重试，"
            + "或点工作流卡上的「选择完毕」。");
        return;
      }
      handleDone(detail.ops, detail.planMsgId);
    };
    window.addEventListener("laf-finish-card", onFinish);
    return () => window.removeEventListener("laf-finish-card", onFinish);
    // ⚠ comfyReady / canvasLoaded / nodeIds.length 必须进依赖：
    // onFinish 是闭包，里面用 blocker / allNodesLoaded 判定。少了它们，
    // 事件监听拿到的永远是首次挂载时的旧值（comfyReady=false），
    // 于是 ComfyUI 明明连上了仍被报「连不上」——2026-11-30 实测。
  }, [msg.id, wf.done, busy, fullWorkflow, nodeIds, comfyReady, canvasLoaded, canvasFailed]);

  return (
    <div className={plain ? "workflow-plain" : "msg-bot"}>
      {!plain && (
        <div className="bot-avatar">
          <Workflow size={18} />
        </div>
      )}
      <div className="bot-content" style={{ width: "100%" }}>
        {!plain && (
          <div style={{ marginBottom: 10 }}>
            <strong>工作流：{wf.templateName}</strong>
            {wf.done && <span style={{ color: "#3a9e5b", fontSize: 12, marginLeft: 8 }}>已确认</span>}
          </div>
        )}

        {loadErr ? (
          <p style={{ color: "#d9534f", fontSize: 13 }}>
            载入失败：{loadErr}（需先在「ComfyUI 节点面板」启动 ComfyUI）
          </p>
        ) : !fullWorkflow ? (
          <p style={{ color: "var(--text-muted)", fontSize: 13 }}>正在载入节点…</p>
        ) : nodeIds.length === 0 ? (
          <p style={{ color: "#c98a1a", fontSize: 13 }}>
            该模板没有选择任何节点。请回模板编辑页用「ComfyUI 界面模式」长按选择节点后保存。
          </p>
        ) : (
          <>
            <div style={{ display: wf.done ? "none" : undefined }}>
              <NodeCard
                cardId={msg.id}
                nodeId={nodeIds[0]}
                nodeIds={nodeIds}
                shared
                workflow={fullWorkflow}
                comfyUrl={comfyUrl}
                onLoadStateChange={(_, ready) => setCanvasLoaded(ready)}
                onComfyStateChange={(ready) => setComfyReady(ready)}
                onFailedChange={(failedNow) => setCanvasFailed(failedNow)}
              />
            </div>

            {/* 纯节点模式（plain）：不显示引导说明文字与 AI 编排按钮（编辑器右栏即 AI 编排） */}
            {!wf.done && !plain && (
              <p style={{ color: "var(--text-muted)", fontSize: 12, margin: "8px 0 0" }}>
                手动在画布调好后点「选择完毕」；或点「AI 编排」让 AI 读取这些节点的输入口、
                按你的需求列出填充计划（提示词写入提示词口、图片放进对应图像口），确认后写入画布。
              </p>
            )}
            {!wf.done && (
              <div style={{ marginTop: 10, display: "flex", gap: 8 }}>
                <button className="btn primary" disabled={busy || !allNodesLoaded} onClick={() => handleDone()}>
                  {busy ? "抓取参数中…" : allNodesLoaded ? "选择完毕" : "等待节点载入…"}
                </button>
                {!plain && (
                  <button className="btn" disabled={busy} onClick={onOrchestrate} title="让 AI 规划这些输入/输出口怎么填">
                    <Sparkles size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                    AI 编排
                  </button>
                )}
              </div>
            )}
            {/* 常驻的阻塞原因（2026-11-30）：按钮禁用时必须让用户看到**为什么**，
                而不是只显示「等待节点载入…」——那是 ComfyUI 未连接时最误导的一句。 */}
            {!wf.done && blocker && blocker !== "canvas-loading" && (
              <p style={{ fontSize: 12, color: "#c98a1a", margin: "6px 0 0", lineHeight: 1.5 }}>
                {blocker === "comfy-offline"
                  ? `ComfyUI 未连接${comfyUrl ? `（${comfyUrl}）` : ""}：模板已读到，但画布需要 ComfyUI 才能打开。`
                    + "启动 ComfyUI 后这里会自动恢复，无需重新发送编排。"
                  : `${canvasBlockerShortLabel(blocker)}：${canvasBlockerMessage(blocker, comfyUrl)}`}
              </p>
            )}
            {wf.done && (
              <div style={{ marginTop: 6 }}>
                <p style={{ color: "var(--text-muted)", fontSize: 13, marginBottom: 6 }}>
                  参数已确认。{plain ? "点「运转工作流」提交，或「更改」重新调参。" : "下一条输入 <code>/s</code> 启动工作流；也可让 AI 再改参。"}
                </p>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <button className="btn primary" disabled={uploading} onClick={onRun}>
                    {uploading ? "上传中…" : isBusy ? "加入队列运转" : "运转工作流"}
                  </button>
                  <button className="btn" onClick={onReopen}>更改</button>
                  {!plain && (
                    <button className="btn" onClick={onOrchestrate} title="让 AI 规划这些输入/输出口怎么填">
                      <Sparkles size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                      AI 编排
                    </button>
                  )}
                  {!plain && fullWorkflow && (
                    <button className="btn" title="复制当前工作流到 AI 搭工作流页并新建会话；不会自动改回当前对话卡片"
                      onClick={() => {
                        try { localStorage.setItem("laf_pending_build_graph", JSON.stringify(fullWorkflow)); } catch { /* 太大则忽略 */ }
                        window.location.hash = "#/ai-build";
                      }}>
                      复制到 AI 搭工作流页
                    </button>
                  )}
                </div>
              </div>
            )}
          </>
        )}
      </div>
      {pendingLora && (
        <ConfirmModal
          title="应用 LoRA 数据保存内容"
          message={`检测到已保存数据的 LoRA：${pendingLora.proposal.loraNames.join("、")}。使用后将覆盖 ${pendingLora.proposal.weightChanges} 个权重；${pendingLora.proposal.promptChanges > 0 ? `更新 ${pendingLora.proposal.promptChanges} 个正向 CLIP 文本，把触发词放在第一行、去重后的质量提示词放在第二行最前方` : "未定位到正向 CLIP 文本，因此不会修改提示词"}。`}
          confirmText="使用保存数据"
          cancelText="保留当前参数"
          busy={busy}
          closeOnBackdrop={false}
          portal
          overlayClassName="workflow-lora-modal-mask"
          onConfirm={applySavedLoraData}
          onCancel={keepCurrentLoraData}
        />
      )}
    </div>
  );
}
const LOAD_IDLE_TIMEOUT_MS = 240_000;
const LOAD_PROGRESS_TIMEOUT_MS = 30_000;
const READY_PING_INTERVAL_MS = 1_000;

type SharedFrame = { id: string; y: number; w: number; h: number };
type SharedLayout = { mode: "stacked"; width: number; height: number; frames: SharedFrame[]; missingIds?: string[] };

// NodeCard：WorkflowCard 使用 shared 单画布模式；画布工具卡仍使用 keepOnly 单节点模式。
export function NodeCard({
  cardId,
  nodeId,
  nodeIds,
  index = 0,
  workflow,
  comfyUrl,
  canLoad = true,
  shared = false,
  onLoadStateChange,
  onComfyStateChange,
  onFailedChange,
}: {
  cardId: string;
  nodeId: string;
  nodeIds?: readonly string[];
  index?: number;
  workflow: unknown;
  comfyUrl: string;
  canLoad?: boolean;
  shared?: boolean;
  onLoadStateChange?: (nodeId: string, ready: boolean) => void;
  /** ComfyUI 是否连上（2026-11-30）：让父卡区分「ComfyUI 挂了」与「画布载入中」。 */
  onComfyStateChange?: (ready: boolean) => void;
  /** 画布是否已判定失败：父卡据此给「重新载入」类提示而非「再等等」。 */
  onFailedChange?: (failed: boolean) => void;
}) {
  const ref = useRef<HTMLIFrameElement | null>(null);
  const workflowRef = useRef(workflow);
  workflowRef.current = workflow;
  const selectedIds = (nodeIds?.length ? nodeIds : [nodeId]).map(String);
  const selectedIdsKey = selectedIds.join(",");
  const frameId = shared ? `laf-workflow-${cardId}` : `laf-node-${cardId}-${nodeId}`;
  const loadStateCallbackRef = useRef(onLoadStateChange);
  loadStateCallbackRef.current = onLoadStateChange;
  const comfyStateCallbackRef = useRef(onComfyStateChange);
  comfyStateCallbackRef.current = onComfyStateChange;
  const failedCallbackRef = useRef(onFailedChange);
  failedCallbackRef.current = onFailedChange;
  const [loaded, setLoaded] = useState(false);
  const [ratio, setRatio] = useState<number | null>(null);
  const [sharedLayout, setSharedLayout] = useState<SharedLayout | null>(null);
  const [comfyReady, setComfyReady] = useState(false);
  const [remount, setRemount] = useState(0);
  const retryRef = useRef(0);
  const MAX_RETRY = 6;
  const loadedRef = useRef(false);
  // 冷启动可能数分钟：无进度 240s 才重挂；收到 boot 进度后按 30s 静默续期，避免反复销毁即将就绪的帧。
  const [loadTries, setLoadTries] = useState(0);
  const MAX_LOAD_TRIES = 3;
  const [failed, setFailed] = useState(false);
  // 内容校验失败导致的重挂次数上限（跨 effect 累计）：用尽则交手动重载按钮，杜绝无限重挂。
  const verifyRemountRef = useRef(0);
  const MAX_VERIFY_REMOUNT = 2;
  // 临时取证：收集帧内 boot 心跳/错误与文档加载态，失败态显示卡点（跨重挂累计，不重置）。
  const bootRef = useRef({ last: "无心跳", count: 0, errors: 0, onload: false, lastErr: "" });
  const frameUrl = lockUrl(comfyUrl, workflowNodeTypes(workflow));

  useEffect(() => {
    comfyStateCallbackRef.current?.(comfyReady);
  }, [comfyReady]);

  useEffect(() => {
    failedCallbackRef.current?.(failed);
  }, [failed]);

  useEffect(() => {
    if (MOBILE_PROFILE || comfyReady || !canLoad) return;   // 手机端不渲染 iframe，无需探测
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const poll = async () => {
      if (cancelled) return;
      try {
        const st = await comfyStatus(comfyUrl);
        if (st?.running) { if (!cancelled) setComfyReady(true); return; }
      } catch { /* 未响应 */ }
      if (!cancelled) timer = setTimeout(poll, 5000);
    };
    poll();
    return () => { cancelled = true; if (timer) clearTimeout(timer); };
  }, [comfyUrl, comfyReady, canLoad]);

  useEffect(() => {
    if (!comfyReady || !canLoad) return;
    retryRef.current = 0;
    loadedRef.current = false;
    setSharedLayout(null);
    let verifyTimer: ReturnType<typeof setTimeout> | null = null;
    let loadTimer: ReturnType<typeof setTimeout> | null = null;
    let loadSent = false;
    let verifyStep = 0;   // 已完成的复检次数（对应 NODE_VERIFY_GAPS_MS 下标）
    const post = (type: string, payload?: unknown) =>
      postToFrame(ref.current?.contentWindow, type, payload, comfyUrl);
    const sendLoad = (force = false) => {
      if ((loadedRef.current && !force) || (loadSent && !force)) return;
      loadSent = true;
      post("load", {
        workflow: workflowRef.current,
        exposedIds: shared ? selectedIds : [nodeId],
        shared,
      });
    };
    const armLoadTimeout = (delay: number) => {
      if (loadTimer) clearTimeout(loadTimer);
      loadTimer = setTimeout(() => {
        if (loadedRef.current) return;
        if (loadTries < MAX_LOAD_TRIES) {
          setLoadTries((n) => n + 1);
          setRemount((r) => r + 1);
        } else {
          setFailed(true);
          loadStateCallbackRef.current?.(nodeId, false);
        }
      }, delay);
    };
    // onLoad 与扩展 ready 都可能早于监听器；持续 ping 直到真正载入，不依赖单次握手。
    const pingTimer = setInterval(() => {
      if (!loadedRef.current) post("ping_ready");
    }, READY_PING_INTERVAL_MS);
    armLoadTimeout(LOAD_IDLE_TIMEOUT_MS);
    const scheduleVerify = (delay: number) => {
      verifyTimer = setTimeout(() => post("request_graph"), delay);
    };
    // 载入后持续复检：ComfyUI 的同源会话恢复可能迟到（兄弟 iframe 把裁剪后的单节点图
    // 写进 localStorage/IndexedDB，本帧恢复后画布变成别人的节点），只校验一次会被
    // 「先对后错」漏掉 —— 表现为「节点 3 · #20 的框里是节点 2 · #18，比例还是 #20 的」。
    const scheduleNextVerify = () => {
      verifyStep += 1;
      if (verifyStep < NODE_VERIFY_GAPS_MS.length) scheduleVerify(NODE_VERIFY_GAPS_MS[verifyStep]);
    };
    const onMsg = (ev: MessageEvent) => {
      if (!isLafMessageFromStrict(ev, ref.current?.contentWindow, comfyUrl)) return;
      const d = ev.data;
      if (d.type === "ready") {
        sendLoad();
      } else if (d.type === "loaded") {
        loadedRef.current = true;
        if (loadTimer) clearTimeout(loadTimer);
        clearInterval(pingTimer);
        setLoaded(true);
        loadStateCallbackRef.current?.(nodeId, true);
        verifyStep = 0;
        scheduleVerify(NODE_VERIFY_GAPS_MS[0]);
      } else if (d.type === "graph") {
        const requiredNodes = Array.isArray((workflowRef.current as any)?.nodes)
          ? (workflowRef.current as any).nodes
          : [];
        const valid = shared
          ? isSharedWorkflowGraph(d.payload, requiredNodes, selectedIds)
          : isSoloNodeGraph(d.payload, nodeId);
        if (valid) {
          scheduleNextVerify();
        } else {
          if (shared) {
            loadedRef.current = false;
            setLoaded(false);
            loadStateCallbackRef.current?.(nodeId, false);
          }
          if (retryRef.current < MAX_RETRY) {
            retryRef.current += 1;
            sendLoad(true);
            scheduleVerify(1500);
          } else if (verifyRemountRef.current < MAX_VERIFY_REMOUNT) {
            verifyRemountRef.current += 1;
            setRemount((r) => r + 1);
          } else {
            setFailed(true);   // 重挂也救不回来 → 交给用户手动重载
            loadStateCallbackRef.current?.(nodeId, false);
          }
        }
      } else if (d.type === "node_size") {
        // 尺寸也得是本节点的：污染前那次 node_size 已经设对比例，别被别人的尺寸改坏。
        if (!isNodeSizeFor(d.payload, nodeId)) return;
        const w = d.payload.w || 200;
        const h = d.payload.h || 120;
        setRatio(w / h);
      } else if (d.type === "shared_layout" && shared) {
        const layout = d.payload as SharedLayout;
        // 旧守卫要求 frames.length===selectedIds.length，某个节点解析失败时会把整份布局
        // 丢掉 → 只剩空画布。现在接受「已画出的框」并单列缺失节点：框数量 + 缺失数量
        // 对得上所选数就认，让能画的节点先显示，缺哪个也明确告知。
        const frameCount = Array.isArray(layout?.frames) ? layout.frames.length : 0;
        const missingCount = Array.isArray(layout?.missingIds) ? layout.missingIds.length : 0;
        if (layout?.mode === "stacked" && frameCount > 0 && frameCount + missingCount === selectedIds.length) {
          setSharedLayout(layout);
        }
      } else if (d.type === "boot") {
        // 临时取证：记录启动阶段心跳/错误，供失败态显示卡点（不影响载入逻辑）。
        // ⚠ ref 直改不触发重渲染：失败态那次渲染会带上当前值；failed 之后再到的
        // boot（如重挂期间的 vite:preloadError）不会刷新显示——取证 UI 允许。
        const p = d.payload || {};
        bootRef.current.last = String(p.stage || "?");
        bootRef.current.count += 1;
        if (p.stage === "error") {
          bootRef.current.errors += 1;
          bootRef.current.lastErr = String(p.message || p.src || "");
        }
        armLoadTimeout(LOAD_PROGRESS_TIMEOUT_MS);
      }
    };
    window.addEventListener("message", onMsg);
    return () => {
      if (verifyTimer) clearTimeout(verifyTimer);
      if (loadTimer) clearTimeout(loadTimer);
      clearInterval(pingTimer);
      window.removeEventListener("message", onMsg);
    };
  }, [nodeId, selectedIdsKey, shared, comfyUrl, remount, comfyReady, canLoad, loadTries]);

  useEffect(() => {
    const host = ref.current?.parentElement;
    if (!shared || !loaded || !host) return;
    const relayout = () => postToFrame(ref.current?.contentWindow, "request_shared_layout", undefined, comfyUrl);
    const observer = new ResizeObserver(relayout);
    observer.observe(host);
    return () => observer.disconnect();
  }, [shared, loaded, comfyUrl]);

  const frameStyle: React.CSSProperties = shared
    ? { height: sharedLayout?.height || 440, position: "relative" }
    : ratio ? { aspectRatio: String(ratio) } : { height: 220 };

  // 手机端收口：iframe 直连 ComfyUI，手机（联机回环地址 / 云端被 CSP 拦）都加载不到，
  // 原样渲染只会是一排白框。只留一行说明；生成与结果展示不走这里。
  if (MOBILE_PROFILE) {
    return (
      <div style={{ marginBottom: 10 }}>
        <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
          {shared
            ? `所选节点画布（${selectedIds.map((id) => `#${id}`).join("、")}）：手机端不显示节点画布，生成与出图不受影响`
            : `节点 ${index + 1} · #${nodeId}（手机端不显示节点画布，生成与出图不受影响）`}
        </div>
      </div>
    );
  }

  return (
    <div style={{ marginBottom: 10 }}>
      <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 4, display: "flex", flexWrap: "wrap", alignItems: "center", gap: "4px 8px" }}>
        <span>{shared ? `节点画布 · ${selectedIds.map((id) => `#${id}`).join("、")}` : `节点 ${index + 1} · #${nodeId}`}</span>
        {!shared && !canLoad && <span>等待前一个节点载入…</span>}
        {(shared || canLoad) && !comfyReady && <span>ComfyUI 未启动，等待中…</span>}
        {comfyReady && !loaded && !failed && <span>载入中…</span>}
        {shared && sharedLayout?.missingIds && sharedLayout.missingIds.length > 0 && (
          <span style={{ color: "#c98a1a", whiteSpace: "nowrap" }} title="这些节点在当前工作流里未找到，画布只显示已存在的节点">
            未载入 {sharedLayout.missingIds.map((id) => `#${id}`).join("、")}
          </span>
        )}
        {failed && (
          <>
            <button
              className="icon-btn"
              title="ComfyUI 页面加载超时或画布内容校验失败，点此重新载入"
              onClick={() => {
                setFailed(false); setLoaded(false); setLoadTries(0); setComfyReady(false);
                loadedRef.current = false;
                bootRef.current.onload = false;
                verifyRemountRef.current = 0;
                setRemount((r) => r + 1);
              }}
              style={{ color: "#c98a1a", whiteSpace: "nowrap", fontSize: 12, marginLeft: "auto" }}
            >
              ↻ 加载超时，重新载入
            </button>
            <span
              style={{ fontSize: 11, color: "var(--text-muted)", flexBasis: "100%", overflowWrap: "anywhere", lineHeight: 1.5 }}
              title="帧内启动阶段心跳（临时取证）"
            >
              诊断·{bootRef.current.last}·心跳×{bootRef.current.count}·错误×{bootRef.current.errors}·文档{bootRef.current.onload ? "已载" : "未载"}
              {bootRef.current.errors > 0 && bootRef.current.lastErr
                ? ` ↳ ${bootRef.current.lastErr.slice(0, 120)}`
                : ""}
            </span>
          </>
        )}
      </div>
      {comfyReady && (
        <div className={`lock-canvas${shared ? " workflow-node-viewports" : ""}`} style={frameStyle} data-shared-viewports={shared ? selectedIds.length : undefined}>
          <iframe
            key={remount}
            id={frameId}
            ref={ref}
            src={frameUrl}
            title={shared ? "所选节点工作流画布" : `节点 ${nodeId}`}
            className="lock-frame"
            onLoad={() => { bootRef.current.onload = true; }}
          />
          {shared && sharedLayout?.frames.map((viewport) => (
            <div
              key={viewport.id}
              data-node-viewport={viewport.id}
              aria-hidden="true"
              style={{
                position: "absolute", left: 0, top: viewport.y, width: "100%", height: viewport.h,
                border: "1px solid var(--border)", borderRadius: 10, pointerEvents: "none", boxSizing: "border-box", zIndex: 3,
              }}
            />
          ))}
        </div>
      )}
    </div>
  );
}
