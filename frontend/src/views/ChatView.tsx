import { useCallback, useEffect, useMemo, useRef, useState, lazy, Suspense } from "react";
import { ensureChatActivityWatch } from "../lib/chatBackgroundActivity";
import { configureComfyAutoStart } from "../lib/comfyReadiness";
import { usePluginModelLabels } from "../lib/pluginProviderCard";
import { ReadOnlyDelegationButton, ReadOnlyDelegationDialog } from "../components/chat/ReadOnlyDelegationDialog";
import {
  ArrowDown,
  Boxes,
  Bot,
  Clapperboard,
  CornerDownRight,
  GitCompareArrows,
  Image as ImageIcon,
  Table,
  MessagesSquare,
  MessageCircle,
  Archive,
  Palette,
  PanelRight,
  Pencil,
  RefreshCw,
  Send,
  Sparkles,
  Film,
  Server,
  // 音频生成按钮的图标（2026-12-01 用户要求新增 music 选项）。
  AudioLines,
  GripHorizontal,
  Trash2,
  Download,
  Upload,
  X,
  Minimize2,
  MessageSquarePlus,
  Plus,
  FileText, MoreHorizontal, History } from "lucide-react";
import { type Repo, type RepoBinding } from "../stores/repos";
import { type WorkMode } from "../lib/viewRouting";
import { modelDisplayName, resolvedEmbedModel, useSettings, activeUserPersona, OLLAMA_DEFAULT_BASE_URL, type MediaInsertPreset } from "../stores/settings";
import {
  entryValue, expandChatModelCards, groupChatModels, parseEntryValue,
} from "../lib/modelGrouping";
// 类别识别（2026-12-01）：在每个模型条目旁边标出它属于哪一类。
import { canReadImages } from "../lib/modelKind";
import { effectiveGlobalProxyUrl, globalProxyAddress, resolveEndpointProxy } from "../lib/modelProxy";
import { ChatArchiveModal } from "../components/ChatArchiveModal";
import { KnowledgeModal } from "../components/KnowledgeModal";
import { NarrativeCiPanel } from "../components/chat/NarrativeCiPanel";
import { ChatCacheClearDialog } from "../components/chat/ChatCacheClearDialog";
import { TableModal } from "../components/TableModal";
import { RichInput, type RichContent, type RichInputHandle } from "../components/RichInput";
import { WorkflowCard } from "../components/WorkflowCard";
const CanvasStageFlow = lazy(() => import("./CanvasStageFlow").then((m) => ({ default: m.CanvasStageFlow })));
import { globalPendingToolCreates, canvasBridge } from "../components/canvas/shared";
import { useChatSession } from "../lib/useChatSession";
import { addWfRun, dropWfRun, upsertWfRun } from "../lib/wfRunList";
import { deletedMessageTombstones } from "../lib/deletedMessageTombstones";
import { inspirationToAttachment, consumePendingInspirationAttachments, CHAT_INSPIRATION_EVENT } from "../lib/inspirationInsert";
import { ConfirmModal } from "../components/Modal";
import { MobileCanvasNotice } from "../components/MobileCanvasNotice";
import { MOBILE_PROFILE } from "../lib/mobileProfile";
import { MaskEditorModal, type MaskEditorResult } from "../components/MaskEditorModal";
import { MediaInsertModal } from "../components/MediaInsertModal";
import { PromptTemplateModal } from "../components/PromptTemplateModal";
import {
  createPromptTemplate, listPromptTemplates,
  type PromptTemplate,
} from "../api/ai/promptTemplates";
import { templateSelectorOptions } from "../lib/promptTemplates";
import { subscribePlanTaskActivities, approvePlanTask, cancelPlanTask, type PlanTaskActivity } from "../lib/planTaskActivity";
import { UserMessage, AssistantMessage, InspirationCard, PortsPlanCard } from "../components/chat/ChatMessages";
import { ChatRoomView } from "../components/chat/ChatRoomView";
import { chatRoomThreadId, type ChatRoomMode } from "../lib/chatRoom";
import { addUnread, getUnread, subscribeUnread } from "../lib/chatRoomUnread";
import { ChatExtraControls, ModelSwitcher, SizeSwitcher } from "../components/chat/ChatControls";
import { useMobileViewport } from "../lib/useMobileViewport";
import { comfyStatus, startComfy, localViewUrl } from "../api/comfyui";
import { listAgents, type Agent } from "../api/agents";
import { listTemplates, type Template } from "../api/workflows";
import {
  indexDocument, proxyImageUrl, compactHistory, clearCache as clearCacheThread,
  fetchCharacterRoster, type CharacterRosterResult,
} from "../api/ai";
import { resolveImageSize, supportsImageQuality } from "../lib/viewRouting";
import { canChooseCreativeComfyMachine, DEFAULT_MACHINE_ID, listMachines, resolveComfyUrl, resolveCreativeComfyMachine } from "../lib/comfyMachines";
import { useGenerationPreferences } from "../lib/generationPreferences";
import { useWorkflowTemplatePicker, templateRefreshState } from "../lib/workflowTemplatePicker";
import { useResizableChatInput } from "../lib/useResizableChatInput";
import { assistantAvatarState } from "../lib/assistantAvatar";
import { resolveCharacterPortrait } from "../lib/characterPortrait";
import { useChatPresentationAssets } from "../lib/useChatPresentationAssets";
import { useChatUnreadTracker } from "../lib/useChatUnreadTracker";
import { useChatTransfer } from "../lib/useChatTransfer";
import { getRuntime, threadKey } from "../lib/workflowGenerationRuntime";
import { pendingRunLabel } from "../lib/canvasWorkflowRun";

export function ChatView({
  repo,
  settings,
  update,
  presets,
  setCover,
  setGeneratedCover,
  updateRepo,
  onBack,
  initialImage,
  onImageConsumed,
  onBranch,
  workMode = "story",
}: {
  repo?: Repo;
  settings: ReturnType<typeof useSettings>["settings"];
  update: ReturnType<typeof useSettings>["update"];
  presets: Pick<ReturnType<typeof useSettings>, "addStylePreset" | "updateStylePreset" | "removeStylePreset">;
  setCover: (id: string, cover: string) => void;
  setGeneratedCover: (id: string, cover: string) => void;
  /** 仓库字段补丁（合集卡角色名册覆盖等）。 */
  updateRepo?: (patch: Partial<Repo>) => void;
  onBack?: () => void;
  initialImage?: string | null;              // 从资产库「发送至对话」带来的图，挂载后插入输入框
  onImageConsumed?: () => void;
  onBranch?: (binding: Partial<RepoBinding>, msgs: unknown[], isLatest: boolean) => void;
  workMode?: WorkMode;   // 决定输入框提示文案（三模式各异）
}) {
  const streamRef = useRef<HTMLDivElement | null>(null);   // 对话滚动容器
  const atBottomRef = useRef(true);                        // 用户当前是否贴在底部（决定是否自动跟随）
  const richRef = useRef<RichInputHandle | null>(null);
  const chatInput = useResizableChatInput();
  // 显示层正则（markdownOnly）：全局脚本 + 当前卡内嵌脚本里的显示档，渲染 AI 正文前隐藏/压缩 <think> 等区块
  const cardNames = repo?.cardNames?.length ? repo.cardNames : (repo?.cardName ? [repo.cardName] : []);
  const cardName = repo?.openingCardName || repo?.cardName || cardNames[0] || "";
  const mediaInsertOn = Boolean(settings.mediaInsert?.[repo?.id || ""]?.templateId);
  const characterDir = settings.characterDir || "";
  // 合集卡角色名册（2026-11-10）：作品只绑一张「作品名卡」时，聊天/群聊/多元数据插入的
  // 角色来自世界书条目；后端识别 + 仓库 characterRoster 覆盖，前端只消费同一份结果。
  const [chatRoster, setChatRoster] = useState<CharacterRosterResult | null>(null);
  const [chatRosterRefreshKey, setChatRosterRefreshKey] = useState(0);
  // 后台活动轮询跨剧情/私聊模式常驻：私聊生成中切走，跑完后仍能补未读红点。
  useEffect(() => { ensureChatActivityWatch(); }, []);
  // ComfyUI 未启动时，拍摄/定妆任务统一排队；能自动拉起就自动拉起。
  useEffect(() => {
    configureComfyAutoStart(settings.comfyuiPath || "", settings.comfyuiPython || "");
  }, [settings.comfyuiPath, settings.comfyuiPython]);
  const chatRosterNames = chatRoster?.source === "worldbook" && chatRoster.members.length
    ? chatRoster.members : cardNames;
  useEffect(() => {
    if (!repo?.id) {
      setChatRoster(null);
      return;
    }
    let alive = true;
    fetchCharacterRoster({
      repoId: repo.id,
      outputDir: settings.outputDir || "",
      characterDir,
      cardName: repo.cardName || "",
      cardNames,
      openingCardName: repo.openingCardName || "",
      worldbookDir: settings.worldbookDir || "",
      worldbookName: repo.worldbookName || "",
      interactionMode: "chat",
    }).then((result) => {
      if (alive) setChatRoster(result);
    }).catch(() => {
      // 后端离线/名册读失败：回退绑定卡，聊天室仍可用。
      if (alive) setChatRoster({
        source: "cards", members: cardNames, entries: [], candidates: [],
        fallback_card: repo.cardName || cardNames[0] || "",
      });
    });
    return () => { alive = false; };
  }, [
    repo?.id, repo?.cardName, repo?.openingCardName, repo?.worldbookName,
    repo?.characterRoster, settings.characterDir, settings.outputDir, settings.worldbookDir,
    chatRosterRefreshKey,
  ]); // eslint-disable-line react-hooks/exhaustive-deps
  // 仓库绑定预设优先于全局设置
  const resolvedPresetName = repo?.presetName || settings.activePresetName;
  const { displayRegex, characterPortraits } = useChatPresentationAssets(
    cardNames, characterDir, settings.outputDir, repo?.id || "",
    settings.presetDir, resolvedPresetName,
  );
  // 三模式输入框提示各异
  const isMobileViewport = useMobileViewport();
  // 手机端占位只留一句动作提示；完整用法（Enter 发送、粘贴图片、拖入文件）在「新手引导 → 剧情扮演 → 开始剧情对话」。
  const inputPlaceholder = isMobileViewport
    ? {
      story: "输入剧情、行动或对话…",
      generate: "描述画面、贴图改图，或直接提问…",
      code: "描述要创建或检查的内容…",
    }[workMode]
    : {
      story: "推进剧情、描写行动或对话；剧情高潮点会自动生成插画内嵌。Enter 发送，图片用上方 + 添加或直接粘贴，文本文件（md/txt 等）可拖进输入框供 Agent 参考",
      generate: "说出你想要的：描述画面直接生图、贴图让它反推或改图、提问绘画；/w 可选专业工作流。Enter 发送，图片用上方 + 添加或直接粘贴，文本文件（md/txt 等）可拖进输入框供 Agent 参考",
      code: "创建或检查角色卡、编写作品脚本、读取当前作品文件排错。Enter 发送",
    }[workMode];
  // 显示层宏：{{char}}→角色卡名、{{user}}→选中人设名(缺省「我」)。传给消息组件在渲染处统一替换。
  // useMemo 稳定引用，避免每次渲染新建对象打破消息组件 memo。
  const personaName = activeUserPersona(settings).name || "";
  const embed = resolvedEmbedModel(settings);
  const chatMacros = useMemo(() => ({ char: cardName, user: personaName }), [cardName, personaName]);
  // 资产库带图进来：挂载后插入输入框一次
  useEffect(() => {
    if (initialImage) {
      richRef.current?.insertImage(initialImage);
      richRef.current?.focus();
      onImageConsumed?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialImage]);
  const [hasText, setHasText] = useState(false);  // 输入框是否有可发送内容（文本或图片，驱动发送按钮）
  // 待审批计划卡（2026-09-06）：刷新页面后消息里的 [[plan:]] 任务卡丢失，这里订阅
  // 后端 /plans 轮询，把当前作品（repo.id）的 awaiting_approval 计划恢复为对话内任务卡。
  const [pendingPlan, setPendingPlan] = useState<PlanTaskActivity | null>(null);
  useEffect(() => {
    const repoId = repo?.id ?? "";
    if (!repoId) { setPendingPlan(null); return; }
    const unsub = subscribePlanTaskActivities((items) => {
      const mine = items.find((t) => t.status === "awaiting_approval" && t.repo_id === repoId);
      setPendingPlan(mine ?? null);
    });
    return unsub;
  }, [repo?.id]);
  const [maskEditorUrl, setMaskEditorUrl] = useState<string | null>(null);
  // 对话线 id = 仓库 id（首页用 "home"）：后端按此落盘多轮记忆与 RAG 知识库。
  // P17（2026-09-15）：改走 `threadKey` 单点推导（与 runtime/画布/弹窗共用同一键，禁止各自 `|| "home"`）。
  const threadId = threadKey(repo?.id);
  const [creativeMachineId, setCreativeMachineId] = useState(DEFAULT_MACHINE_ID);

  const [modelId, setModelId] = useState(
    settings.activeImageModelId || settings.imageModels[0]?.id || "",
  );
  // 当前选中的对话模型（智能体大脑 + 反推）
  const [chatModelId, setChatModelId] = useState(
    settings.activeChatModelId || settings.chatModels[0]?.id || "",
  );
  const pickerChatModels = usePluginModelLabels(settings.chatModels);
  // 当前卡里选中的模型名（2026-12-01）：选择器摊开后是「卡 + 模型」两级，
  // 高亮要用两者一起算，否则同卡内换模型后高亮不会跟着走。
  const activeChatModelName = (
    settings.chatModels.find((one) => one.id === chatModelId) || settings.chatModels[0]
  )?.modelName || "";
  const generationPreferences = useGenerationPreferences(threadId);
  const [showPromptTemplates, setShowPromptTemplates] = useState(false);  // 提示词模版工作台弹窗
  const [promptTemplateItems, setPromptTemplateItems] = useState<PromptTemplate[]>([]);
  const [promptTemplateBuiltins, setPromptTemplateBuiltins] = useState<PromptTemplate[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);  // 多 Agent 列表（对话切换用）
  useEffect(() => { listAgents().then((a) => setAgents(a.filter((x) => x.enabled))).catch(() => {}); }, []);
  const activeChat = settings.chatModels.find((m) => m.id === chatModelId) || settings.chatModels[0];
  // 本地/Ollama 卡可能只存了模型名：地址兜底到本机 Ollama；回环端点强制直连（与视觉/嵌入同口径）。
  const chatLocalServer = activeChat?.source === "ollama" || activeChat?.source === "local";
  const chatBaseUrl = chatLocalServer
    ? (activeChat?.baseUrl || OLLAMA_DEFAULT_BASE_URL)
    : (activeChat?.baseUrl || "");
  const chat = {
    baseUrl: chatBaseUrl,
    apiKey: activeChat?.apiKey || (chatLocalServer ? "ollama" : ""),
    modelName: activeChat?.modelName || "",
    providerProfile: activeChat?.providerProfile || "openai_compatible",
    proxyMode: activeChat?.proxyMode,
    proxyUrl: resolveEndpointProxy(chatBaseUrl, activeChat?.proxyMode, globalProxyAddress(settings), settings.proxyEnabled),
  };
  // 当前选中的生图模型（底部下拉），传给 agent 的生图工具
  const gm = settings.imageModels.find((m) => m.id === modelId) || settings.imageModels[0];
  const genModel = { baseUrl: gm?.baseUrl || "", apiKey: gm?.apiKey || "", modelName: gm?.modelName || "", proxyMode: gm?.proxyMode };
  const resolvedImageSize = resolveImageSize(
    generationPreferences.aspect,
    generationPreferences.resTier,
    generationPreferences.customEnabled,
    generationPreferences.customWidth,
    generationPreferences.customHeight,
    gm?.supportsCustomSize === true,
  );
  // 当前视频模型（videoModels）：选中的或第一个，传给 agent 的视频工具
  const vm = (settings.videoModels || []).find((m) => m.id === settings.activeVideoModelId) || (settings.videoModels || [])[0];
  const videoModel = { baseUrl: vm?.baseUrl || "", apiKey: vm?.apiKey || "", modelName: vm?.modelName || "", proxyMode: vm?.proxyMode };
  // 当前音频模型（audioModels，2026-12-01 新增）：选中的或第一个。
  const am = (settings.audioModels || []).find((m) => m.id === settings.activeAudioModelId) || (settings.audioModels || [])[0];
  // ComfyUI 节点面板
  const [showComfy, setShowComfy] = useState(false);
  const [comfyRunning, setComfyRunning] = useState(false);
  const [comfyMsg, setComfyMsg] = useState("");
  // Toast 队列：系统消息（LoRA 应用、ComfyUI 提交、报错等）自动消失悬浮窗。
  // 停留时间随内容长度自适应（2026-11-30）：多行明细如「已更新参数 1/1 项」若也 2.2s
  // 就消失，用户根本读不完——但它又不该因此重回对话流占上下文。
  const [toasts, setToasts] = useState<Array<{ id: number; msg: string; kind: "info" | "error" | "success" }>>([]);
  const toastIdRef = useRef(0);
  const showToast = useCallback((msg: string, kind: "info" | "error" | "success" = "info") => {
    const id = ++toastIdRef.current;
    setToasts((prev) => [...prev, { id, msg, kind }]);
    const lines = msg.split("\n").length;
    // 基线 2.2s；每多一行加 0.9s；上限 9s（再长就是该进对话的内容了）
    const ttl = Math.min(9000, 2200 + Math.max(0, lines - 1) * 900);
    setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), ttl);
  }, []);
  // 工作流工具卡：ChatView 始终挂载，兜底监听 laf-canvas-workflow-tool，
  // 避免 Canvas 未挂载时事件丢失（Canvas 是 lazy 加载的）。
  // ★ 仅在画布未挂载时写入 globalPendingToolCreates：画布挂载时事件由画布自身监听消费，
  //   若这里也写入会在「切走再切回画布」时 splice 消费残留 → 出现重复工具卡。
  useEffect(() => {
    const onTool = (e: Event) => {
      const detail = (e as CustomEvent).detail as {
        templateId?: string; templateName?: string; estimatedNodeCount?: number;
      } | undefined;
      const templateId = (detail?.templateId || "").trim();
      const templateName = (detail?.templateName || "").trim() || "工作流模板";
      if (!templateId) return;
      if (canvasBridge.canvasMounted) return;
      const cnt = Number(detail?.estimatedNodeCount) || 0;
      // 5a 唯一性：兜底队列里同模板不重复 push（画布挂载后由画布侧再做完整去重）
      if (globalPendingToolCreates.some((p) => p.templateId === templateId)) return;
      globalPendingToolCreates.push({
        id: `wftool-${templateId}`, // 与画布投影同稳定 id：消费后不重复建卡
        templateId, templateName, estimatedNodeCount: cnt,
      });
    };
    window.addEventListener("laf-canvas-workflow-tool", onTool);
    return () => window.removeEventListener("laf-canvas-workflow-tool", onTool);
  }, []);
  // 内容视图切换（对话/画布）：画布=生成内容节点化浏览；功能栏/输入栏恒定（所有模式可用）。
  // 默认对话视图，手动切画布后按作品记忆（laf_view_<workId>）。
  const [contentView, setContentView] = useState<"chat" | "canvas">(() => {
    try {
      const saved = localStorage.getItem(`laf_view_${repo?.id || ""}`);
      if (saved === "canvas" || saved === "chat") return saved;
    } catch { /* ignore */ }
    return "chat";
  });
  const canChooseExecution = canChooseCreativeComfyMachine(workMode, !!cardName, contentView === "canvas");
  const executionMachine = resolveCreativeComfyMachine(settings, canChooseExecution ? creativeMachineId : undefined);
  const workflowExecutionUrl = canChooseExecution ? executionMachine.url : undefined;
  // 对话滚动位置记忆：切画布时 chat-stream 条件渲染卸载会丢 scrollTop，
  // 切回时恢复到离开前的位置（贴底则保持贴底跟随语义）。2026-09-17 用户反馈。
  const chatScrollMemRef = useRef<{ top: number; atBottom: boolean } | null>(null);
  const switchContentView = (v: "chat" | "canvas") => {
    if (v === "canvas" && streamRef.current) {
      chatScrollMemRef.current = { top: streamRef.current.scrollTop, atBottom: atBottomRef.current };
    }
    setContentView(v);
    try { if (repo?.id) localStorage.setItem(`laf_view_${repo.id}`, v); } catch { /* ignore */ }
    if (v === "chat" && chatScrollMemRef.current) {
      // 恢复：rAF 等重挂载渲染，再加两次延时校正（图片异步加载会改变内容高度）
      const restore = () => {
        const mem = chatScrollMemRef.current;
        const el = streamRef.current;
        if (!mem || !el) return;
        el.scrollTop = mem.atBottom ? el.scrollHeight : mem.top;
      };
      requestAnimationFrame(restore);
      const t1 = setTimeout(restore, 300);
      const t2 = setTimeout(restore, 900);
      setTimeout(() => { clearTimeout(t1); clearTimeout(t2); }, 1000);
    }
  };
  // 画布模式下输入栏折叠为悬浮小球（默认折叠最大化画布空间；点小球展开，左下角按钮收起）
  const [canvasInputFolded, setCanvasInputFolded] = useState(true);
  // 素材库「插入输入框」跨大区通道消费：ChatView 挂载时先取走缓存，之后每次收到通知增量消费。
  // 画布/对话模式共用同一个 RichInput，因此切回后无论停在画布还是对话，灵感卡都进同一输入框。
  useEffect(() => {
    const drain = () => {
      const cards = consumePendingInspirationAttachments();
      if (cards.length === 0) return;
      for (const card of cards) richRef.current?.insertInspirationCard(card);
      setCanvasInputFolded(false);  // 画布模式展开输入栏，让用户看到插入的灵感卡
    };
    drain();  // 挂载时消费（可能素材库推送时本组件未挂载）
    window.addEventListener(CHAT_INSPIRATION_EVENT, drain);
    return () => window.removeEventListener(CHAT_INSPIRATION_EVENT, drain);
  }, []);
  // 小球可上下拖动（对标快捷工具/后台活动浮标）：top 持久化，pointer capture 区分点击/拖动
  const FAB_TOP_KEY = "laf_canvas_input_fab_top";
  const [canvasFabTop, setCanvasFabTop] = useState(() => {
    try {
      const value = Number(localStorage.getItem(FAB_TOP_KEY));
      return Number.isFinite(value) && value > 0 ? value : window.innerHeight - 80;
    } catch { return window.innerHeight - 80; }
  });
  useEffect(() => {
    try { localStorage.setItem(FAB_TOP_KEY, String(canvasFabTop)); } catch { /* ignore */ }
  }, [canvasFabTop]);
  const canvasFabDragRef = useRef<{ moved: boolean; startY: number; startTop: number } | null>(null);
  const onCanvasFabPointerDown = (event: React.PointerEvent) => {
    (event.target as HTMLElement).setPointerCapture(event.pointerId);
    canvasFabDragRef.current = { moved: false, startY: event.clientY, startTop: canvasFabTop };
  };
  const onCanvasFabPointerMove = (event: React.PointerEvent) => {
    const drag = canvasFabDragRef.current;
    if (!drag) return;
    const delta = event.clientY - drag.startY;
    if (Math.abs(delta) > 4) drag.moved = true;
    setCanvasFabTop(Math.min(window.innerHeight - 64, Math.max(8, drag.startTop + delta)));
  };
  const onCanvasFabPointerUp = () => {
    const drag = canvasFabDragRef.current;
    canvasFabDragRef.current = null;
    if (drag && !drag.moved) setCanvasInputFolded(false);  // 未拖动 → 点击展开输入栏
  };
  // 画布工作流运转任务：对话框下方进度条（与画布「生成中」占位节点同源事件驱动）
  const [canvasWfRuns, setCanvasWfRuns] = useState<Array<{
    id: string; templateName: string; progress: number | null; node?: string;
  }>>(() => getRuntime(threadId).list()
    .filter((item) => item.runId)
    .map((item) => ({
      id: item.runId!,
      // 标签走 `pendingRunLabel`：`pending.prompt` 自 2026-09-15（C4-A Step 3/4）起存的是真实提示词
      // （归档要用），直接当标签会显示一长串提示词 ⇒ 改从 regeneration 快照取模板名。
      templateName: pendingRunLabel(item),
      progress: null,
    })));
  useEffect(() => {
    const onRun = (e: Event) => {
      const d = (e as CustomEvent).detail as { runId?: string; templateName?: string } | undefined;
      if (!d?.runId) return;
      // 列表增删收归单一属主 `lib/wfRunList`（P12）：本组件只管「新项长什么样」
      setCanvasWfRuns((prev) => addWfRun(prev, d.runId!, () => ({
        id: d.runId!, templateName: d.templateName || "工作流", progress: null,
      })));
    };
    const onProg = (e: Event) => {
      const d = (e as CustomEvent).detail as { taskId?: string; progress?: number | null; node?: string; nodeLabel?: string; templateName?: string } | undefined;
      if (!d?.taskId) return;
      const nodeLabel = d.nodeLabel || d.node;   // 优先 class_type 标签（对齐对话模式），裸 id 兜底
      // upsert：编辑器弹窗路径只发 progress 事件（不发 run），进度条同样要出现
      setCanvasWfRuns((prev) => upsertWfRun(
        prev, d.taskId!,
        (r) => ({
          ...r,
          progress: d.progress !== undefined ? d.progress : r.progress,
          node: nodeLabel !== undefined ? nodeLabel : r.node,
          templateName: d.templateName || r.templateName,
        }),
        () => ({
          id: d.taskId!,
          templateName: d.templateName || "工作流",
          progress: d.progress !== undefined ? d.progress : null,
          node: nodeLabel || undefined,
        }),
      ));
    };
    const onDone = (e: Event) => {
      const d = (e as CustomEvent).detail as { taskId?: string } | undefined;
      if (!d?.taskId) return;
      setCanvasWfRuns((prev) => dropWfRun(prev, d.taskId!));
    };
    window.addEventListener("laf-canvas-wf-run", onRun);
    window.addEventListener("laf-canvas-wf-progress", onProg);
    window.addEventListener("laf-canvas-wf-done", onDone);
    return () => {
      window.removeEventListener("laf-canvas-wf-run", onRun);
      window.removeEventListener("laf-canvas-wf-progress", onProg);
      window.removeEventListener("laf-canvas-wf-done", onDone);
    };
  }, []);
  // 画布视图的输入栏提交：直接复用对话模式的完整发送链路（useChatSession.send）。
  // 画布视图输入栏与对话模式对话框完全同源（均走 useChatSession.send）：
  // 用户消息、调度主管委派、专家执行、产出全部进入同一会话（对话模式可见）。
  // 画布上的「生成中」占位节点由 CanvasStageFlow 依据 streamingId + messages 投影，
  // 表面同步显示委派过程行；生命周期跟随对话流，切走再切回不丢失。
  // 工作流模板与 /w 选择浮层
  const [templates, setTemplates] = useState<Template[]>([]);
  const [showPicker, setShowPicker] = useState(false);
  const templatePicker = useWorkflowTemplatePicker(templates);
  // 知识库：手动参考资料入库弹窗
  const [showKnowledge, setShowKnowledge] = useState(false);
  const [showDelegation, setShowDelegation] = useState(false);
  const [indexingDoc, setIndexingDoc] = useState(false);
  const [showArchives, setShowArchives] = useState(false);
  // 多 Agent（Supervisor/LangGraph）已成为唯一模式：自由文本走 /multi-agent，复用同一生命周期。
  // 单 agent 对外入口已下线（其大脑降级为多 Agent 的 tool_agent 专家节点，承接 MCP/工具串联）。

  // 对话区交互模式（2026-11-09）：剧情 / 私聊 / 群聊。提前声明，顶部维护动作要按当前线程分流。
  const [interactionMode, setInteractionMode] = useState<"story" | ChatRoomMode>("story");
  // 私聊每个角色独立线程（2026-11-10）：ChatRoomView 上报当前角色，顶部维护/未读都按它算。
  const [chatActiveSpeaker, setChatActiveSpeaker] = useState("");
  useEffect(() => {
    if (!chatRosterNames.length) {
      setChatActiveSpeaker("");
      return;
    }
    setChatActiveSpeaker((prev) => (chatRosterNames.includes(prev) ? prev : chatRosterNames[0]));
  }, [chatRosterNames.join("\u0000")]); // eslint-disable-line react-hooks/exhaustive-deps
  const chatThreadId = repo
    ? (interactionMode === "group_chat"
      ? chatRoomThreadId(repo.id, "group_chat")
      : (chatRoster?.member_threads?.[chatActiveSpeaker]
        || chatRoomThreadId(repo.id, "chat", interactionMode === "chat" ? chatActiveSpeaker : "")))
    : "";
  const [chatRoomRefreshKey, setChatRoomRefreshKey] = useState(0);
  const [chatMaintenanceBusy, setChatMaintenanceBusy] = useState(false);
  const [chatRoomBusy, setChatRoomBusy] = useState(false);
  const reloadChatRoom = useCallback(async () => {
    deletedMessageTombstones.clear(chatThreadId);
    setChatRoomRefreshKey((key) => key + 1);
  }, [chatThreadId]);
  const {
    snapshotFileRef: chatSnapshotFileRef,
    handleExportChat: exportChatRoom,
    handleImportChatFile: importChatRoomFile,
  } = useChatTransfer(
    chatThreadId || "home__chat", repo?.name || "会话", reloadChatRoom, showToast,
  );
  const compactChatRoom = useCallback(async () => {
    if (!chatThreadId) return;
    setChatMaintenanceBusy(true);
    try {
      await compactHistory(chatThreadId, chat, embed);
      await reloadChatRoom();
      showToast("聊天室上下文已压缩");
    } catch (err) {
      showToast(`聊天室压缩失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setChatMaintenanceBusy(false);
    }
  }, [chatThreadId, chat, embed, reloadChatRoom, showToast]);
  const clearChatRoom = useCallback(async () => {
    if (!chatThreadId) return;
    if (!window.confirm("清空聊天室记录？剧情对话不受影响。")) return;
    setChatMaintenanceBusy(true);
    try {
      // output_dir 留空：只清聊天室快照/附件，不碰作品共用的 reference 参考图。
      await clearCacheThread(chatThreadId, "");
      await reloadChatRoom();
      showToast("聊天室记录已清空");
    } catch (err) {
      showToast(`清空聊天室失败：${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setChatMaintenanceBusy(false);
    }
  }, [chatThreadId, reloadChatRoom, showToast]);
  // 私聊未读 = 所有角色线程之和（每个角色一条独立线）；群聊仍是一条线。
  const privateChatThreads = useMemo(
    () => chatRosterNames.map((name) => (
      chatRoster?.member_threads?.[name] || chatRoomThreadId(repo?.id, "chat", name)
    )),
    [repo?.id, chatRoster, chatRosterNames.join("\u0000")], // eslint-disable-line react-hooks/exhaustive-deps
  );
  const privateChatThreadKey = privateChatThreads.join("|");
  const groupChatThreadId = repo ? chatRoomThreadId(repo.id, "group_chat") : "";
  const [chatModeUnread, setChatModeUnread] = useState(() => ({
    private: privateChatThreads.reduce((sum, id) => sum + getUnread(id).total, 0),
    group: getUnread(groupChatThreadId).total,
  }));
  useEffect(() => {
    const update = () => setChatModeUnread({
      private: privateChatThreads.reduce((sum, id) => sum + getUnread(id).total, 0),
      group: getUnread(groupChatThreadId).total,
    });
    update();
    return subscribeUnread(update);
  }, [privateChatThreadKey, groupChatThreadId]); // eslint-disable-line react-hooks/exhaustive-deps
  const switchInteractionMode = (next: "story" | ChatRoomMode) => {
    // 切走时还在生成：后端会继续跑完，先记一条未读，回来能看到小红点。
    if (interactionMode !== "story" && interactionMode !== next && chatRoomBusy) {
      addUnread(chatThreadId, interactionMode === "chat" ? chatActiveSpeaker : "", 1);
    }
    // 进入聊天/群聊时重拉名册：带上各角色快照最新 mtime，头像按新→旧排序。
    if (next !== "story") setChatRosterRefreshKey((key) => key + 1);
    setInteractionMode(next);
  };

  // 聊天会话引擎：messages/生成生命周期/持久化/编排全部集中在 useChatSession（见 lib/useChatSession）。
  const {
    messages, streamingId, wfRunning, uploadingWf, slowWatchPromptId, wfProgress, wfNode, queued, regeneratingIds,
    send, runCommand, pushBot,
    retryIllustration,
    actOnPromptApproval, actOnRouteChoice, regenerateResult,
    pickTemplate, runWorkflow, updateCardDraft, markCardDone, markCardReopen,
    applyWorkflowOps, ignoreWorkflowOps, editWorkflowOp,
    stopGenerating, stopSlotGeneration, guideQueued, cancelQueued,
    confirmReq, compact, compacting, contextReminder, dismissContextReminder,
    clearHome, clearCache, clearingCache, clearCacheError, dismissClearCacheError, reloadFromSnapshot,
    editMessage, deleteMessage, regenerateMessage, resendEditedMessage, createCheckpoint, messagesUpTo,
    mergeAudioTracks, finalizeWorkflowRun,
  } = useChatSession({
    repo, settings, setGeneratedCover, chat, genModel, videoModel, workMode, workflowExecutionUrl,
    size: resolvedImageSize.size,
    imageQuality: generationPreferences.quality, templates, setShowPicker, atBottomRef,
    promptTemplates: promptTemplateItems,
    onNotify: showToast,
  });
  const {
    unreadAgentIds, onStreamScroll, syncUnreadAgentMessages, jumpToFirstUnreadAgentMessage,
  } = useChatUnreadTracker(threadId, messages, streamRef, atBottomRef);
  // 导入会话 = 显式以后端为真源：回读前清墓碑，允许同 id 内容随导入回灌。
  const reloadFromSnapshotRef = useRef(reloadFromSnapshot);
  reloadFromSnapshotRef.current = reloadFromSnapshot;
  const reloadAfterImport = useCallback(() => {
    deletedMessageTombstones.clear(threadId);
    return reloadFromSnapshotRef.current();
  }, [threadId]);
  const {
    snapshotFileRef, handleExportChat, handleImportChatFile,
  } = useChatTransfer(threadId, repo?.name || "会话", reloadAfterImport, pushBot);

  const pickTemplateAndRemember = (t: Template) => {
    templatePicker.remember(t.id);
    templatePicker.setQuery("");
    // 画布工具卡事件统一由 useChatSession.pickTemplate 派发（/w 命令与选择器共用），
    // 这里不再重复派发——否则两路径同时触发时画布侧 5a 去重会弹「已在画布上」toast 干扰。
    pickTemplate(t);
  };

  // 稳定回调：让 memo 的消息组件在流式/进度刷新时跳过重渲染。
  // 依赖 hook 返回的函数(runCommand)会每渲染变引用，用 latest-ref 兜住，回调本身保持稳定。
  const runCommandRef = useRef(runCommand);
  runCommandRef.current = runCommand;
  const retryIllustrationRef = useRef(retryIllustration);
  retryIllustrationRef.current = retryIllustration;
  const regenerateResultRef = useRef(regenerateResult);
  regenerateResultRef.current = regenerateResult;
  const promptApprovalRef = useRef(actOnPromptApproval);
  promptApprovalRef.current = actOnPromptApproval;
  const routeChoiceRef = useRef(actOnRouteChoice);
  routeChoiceRef.current = actOnRouteChoice;
  const setCoverRef = useRef(setCover);
  setCoverRef.current = setCover;
  const repoIdRef = useRef(repo?.id);
  repoIdRef.current = repo?.id;

  const handleAddToChat = useCallback((url: string) => richRef.current?.insertImage(url), []);
  const [editingSource, setEditingSource] = useState<{ threadId: string; messageId: string } | null>(null);
  const [submittingEdit, setSubmittingEdit] = useState(false);
  const handleEditMessage = useCallback((content: RichContent, sourceId?: string) => {
    richRef.current?.replaceContent(content);
    setEditingSource(sourceId ? { threadId, messageId: sourceId } : null);
  }, [threadId]);
  const handleComposerSubmit = (content: RichContent) => {
    if (editingSource?.threadId !== threadId) return send(content);
    setSubmittingEdit(true);
    return resendEditedMessage(editingSource.messageId, content).then((accepted) => {
      if (accepted) setEditingSource((current) => current === editingSource ? null : current);
      return accepted;
    }).finally(() => setSubmittingEdit(false));
  };
  const handleSendImage = useCallback((url: string) => {
    richRef.current?.insertImage(url);
    richRef.current?.focus();
  }, []);
  const handleMaskImage = useCallback((url: string) => setMaskEditorUrl(url), []);
  const handleMaskComplete = useCallback((result: MaskEditorResult) => {
    richRef.current?.insertMaskedImage(result);
    richRef.current?.focus();
    setMaskEditorUrl(null);
  }, []);
  const handleRunCommand = useCallback((cmd: string) => runCommandRef.current(cmd), []);
  const handleRegenerate = useCallback(
    (messageId: string, slotId?: string) => regenerateResultRef.current(messageId, slotId),
    [],
  );
  // 「重新生图（含提示词）」：把用户编辑后的提示词一并交给重生成（用于反复调提示词）。
  const handleRegenerateWithPrompt = useCallback(
    (messageId: string, slotId: string, prompt: string) =>
      regenerateResultRef.current(messageId, slotId, prompt),
    [],
  );
  const stopSlotGenerationRef = useRef(stopSlotGeneration);
  stopSlotGenerationRef.current = stopSlotGeneration;
  const handleCancelGeneration = useCallback(
    (messageId: string, slotId: string) => void stopSlotGenerationRef.current(messageId, slotId),
    [],
  );
  const handlePromptApproval = useCallback(
    (...args: Parameters<typeof actOnPromptApproval>) => promptApprovalRef.current(...args),
    [],
  );
  const handleRouteChoice = useCallback(
    (...args: Parameters<typeof actOnRouteChoice>) => routeChoiceRef.current(...args),
    [],
  );
  // ④ AI 消息：编辑 / 检查点 / 分支（回调用 latest-ref 兜住，保持 memo 稳定）
  const editMessageRef = useRef(editMessage);
  editMessageRef.current = editMessage;
  const createCheckpointRef = useRef(createCheckpoint);
  createCheckpointRef.current = createCheckpoint;
  const messagesUpToRef = useRef(messagesUpTo);
  messagesUpToRef.current = messagesUpTo;
  const messageCountRef = useRef(messages.length);
  messageCountRef.current = messages.length;
  const onBranchRef = useRef(onBranch);
  onBranchRef.current = onBranch;
  const repoBindingRef = useRef<Partial<RepoBinding>>({});
  repoBindingRef.current = {
    cardName, cardNames, openingCardName: cardName,
    worldbookName: repo?.worldbookName || "", personaId: repo?.personaId || "",
  };
  const deleteMessageRef = useRef(deleteMessage);
  deleteMessageRef.current = deleteMessage;
  const regenerateMessageRef = useRef(regenerateMessage);
  regenerateMessageRef.current = regenerateMessage;
  const handleEditAssistant = useCallback((id: string, text: string) => editMessageRef.current(id, text), []);
  const handleDeleteMessage = useCallback((id: string) => {
    if (window.confirm("删除这条消息？")) deleteMessageRef.current(id);
  }, []);
  const handleRegenerateMessage = useCallback(
    (id: string) => void regenerateMessageRef.current(id),
    [],
  );
  const handleCreateCheckpoint = useCallback((id: string) => createCheckpointRef.current(id), []);
  const handleBranch = useCallback((id: string) => {
    if (!onBranchRef.current) return;
    const selected = messagesUpToRef.current(id);
    onBranchRef.current(repoBindingRef.current, selected, selected.length === messageCountRef.current);
  }, []);
  const [showTables, setShowTables] = useState(false);
  // 手机端会话工具浮层（≤720px 时功能按钮组收进浮标；桌面 display:contents 布局不变）
  const [headToolsOpen, setHeadToolsOpen] = useState(false);
  const [cacheClearOpen, setCacheClearOpen] = useState(false);
  const chatHeadRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!isMobileViewport || !headToolsOpen) return;
    const onOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !chatHeadRef.current?.contains(event.target)) setHeadToolsOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setHeadToolsOpen(false);
    };
    window.addEventListener("pointerdown", onOutside);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("pointerdown", onOutside);
      window.removeEventListener("keydown", onKey);
    };
  }, [headToolsOpen, isMobileViewport]);
  // 对话区交互模式（2026-11-09）：剧情 / 私聊 / 群聊共用原本的对话界面，不用弹窗。
  const [showMediaInsert, setShowMediaInsert] = useState(false);
  // 关掉多元数据弹窗后定妆才完成：先暂存结果，弹小窗让用户确认插入，再自动定位到该角色行。
  const [pendingPortrait, setPendingPortrait] = useState<{
    preset: MediaInsertPreset; name: string;
  } | null>(null);
  const [mediaInsertFocus, setMediaInsertFocus] = useState("");
  // 暂存结果首次打开面板时用它当 preset：不依赖设置存储的异步落定，角色行一定带新底图。
  const [mediaInsertPresetOverride, setMediaInsertPresetOverride] = useState<MediaInsertPreset | null>(null);
  const mediaInsertOpenRef = useRef(false);
  useEffect(() => { mediaInsertOpenRef.current = showMediaInsert; }, [showMediaInsert]);
  const [chatDragOver, setChatDragOver] = useState(false);  // 拖拽文件到对话页面：显示高亮反馈（图片/媒体/任意文件都会进 RichInput）
  const handleSetCover = useCallback((url: string) => {
    const id = repoIdRef.current;
    if (id) setCoverRef.current(id, url);
  }, []);
  const hasRepo = !!repo;
  // 保存多元数据插入预设：`close=false` 专供一键定妆成功后的即时落盘——
  // 底图已产出就不能再等一次手点「保存」（2026-11-07 埃吉尔底图只留在磁盘、预设里没有）。
  const applyMediaInsertPreset = (preset: MediaInsertPreset, close: boolean) => {
    const key = repo?.id || "";
    update({
      illustrate: true,
      mediaInsert: { ...(settings.mediaInsert || {}), [key]: preset },
    });
    if (close) setShowMediaInsert(false);
  };

  const submitDocument = (title: string, text: string) => {
    setIndexingDoc(true);
    indexDocument(threadId, text, title, resolvedEmbedModel(settings))
      .then((r) => {
        setShowKnowledge(false);
        pushBot(`已入库 ${r.chunks} 条参考资料，后续对话会自动检索引用。`);
      })
      .catch((e) => pushBot(`参考资料入库失败：${(e as Error).message}`))
      .finally(() => setIndexingDoc(false));
  };

  // /w 浮层右上角刷新：模板在别处保存后这里能即时跟上，不必重开对话。
  // 刷新内核走纯函数 templateRefreshState：失败保留旧列表，用户可重试。
  const reloadTemplates = useCallback(async () => {
    const state = await templateRefreshState(listTemplates, templates, setTemplates);
    if (!state.ok) pushBot("刷新模板列表失败，请稍后重试。");
  }, [templates, pushBot]);
  useEffect(() => {
    void templateRefreshState(listTemplates, [], setTemplates);
  }, []);

  // 提示词模版（2026-10-25）：内置只读 + 我的模版；工作台/选择器共用同一份。
  const reloadPromptTemplates = useCallback(() => {
    return listPromptTemplates()
      .then((r) => { setPromptTemplateItems(r.items); setPromptTemplateBuiltins(r.builtins); })
      .catch(() => {});
  }, []);
  // 语言变化 ⇒ builtin 模版投影重取（后端按 user_state 语言出稿）
  const langKey = (settings.uiLang ?? "zh") + "/" + (settings.genLang ?? "follow");
  useEffect(() => { void reloadPromptTemplates(); }, [reloadPromptTemplates, langKey]);

  // 旧「生图风格存档」一次性迁移（2026-10-25）：内容原样搬进自定义模版的追加段，
  // 选中关系跟着搬；失败保留旧数据下轮再试（不丢用户资产）。
  // ⚠ ref 闸：update 身份随渲染变化，异步窗口内重入会建出重复模版——先置闸再跑。
  const migrateAttempted = useRef(false);
  useEffect(() => {
    if (settings.promptTemplatesMigrated || migrateAttempted.current) return;
    const legacy = settings.stylePresets || [];
    migrateAttempted.current = true;
    if (!legacy.length) {
      update({ promptTemplatesMigrated: true });
      return;
    }
    let alive = true;
    (async () => {
      try {
        const { builtins } = await listPromptTemplates("anima_tags");
        const systemText = builtins.find((b) => b.kind === "anima_tags")?.system_text || "";
        const mapping: Record<string, string> = {};
        for (const p of legacy) {
          const created = await createPromptTemplate({
            kind: "anima_tags",
            name: p.name || "旧风格存档",
            system_text: systemText,
            extra_instructions: p.content || "",
          });
          mapping[p.id] = created.id;
        }
        if (!alive) return;
        const patch: Record<string, unknown> = {
          promptTemplatesMigrated: true,
          stylePresets: [],
          imageStyle: "",
        };
        const old = settings.imageStyle || "";
        if (old.startsWith("preset:") && mapping[old.slice("preset:".length)]) {
          patch.promptTemplateId = `custom:${mapping[old.slice("preset:".length)]}`;
        }
        update(patch);
        void reloadPromptTemplates();
      } catch {
        // 后端不可用/写入失败：保留旧数据与旧 UI 语义，下次进入再试
      }
    })();
    return () => { alive = false; };
  }, [settings.promptTemplatesMigrated, settings.stylePresets, settings.imageStyle, update, reloadPromptTemplates]);

  // 面板打开时轮询 ComfyUI 状态
  useEffect(() => {
    if (!showComfy) return;
    let alive = true;
    const check = async () => {
      try {
        const s = await comfyStatus(settings.comfyuiUrl);
        if (alive) setComfyRunning(s.running);
      } catch {
        if (alive) setComfyRunning(false);
      }
    };
    check();
    const t = setInterval(check, 3000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [showComfy, settings.comfyuiUrl]);

  const onStartComfy = async () => {
    if (!settings.comfyuiPath) {
      setComfyMsg("请先在「设置 → 路径」填写 ComfyUI 目录。");
      return;
    }
    setComfyMsg("正在启动 ComfyUI（首次较慢）…");
    try {
      const r = await startComfy(
        settings.comfyuiPath, settings.comfyuiUrl, settings.comfyuiPython,
      );
      setComfyMsg(r.message);
    } catch (e) {
      setComfyMsg(`启动失败：${(e as Error).message}`);
    }
  };

  // 对话页面拖拽文件→ RichInput.addFile（图片→图片栏、视频/音频→媒体栏、其他→通用文件栏）。
  // 与 RichInput 内部 onDropFiles 二选一：RichInput 在自己的容器上 stopPropagation，这里只接管从消息列表等
  // 空白区域冒上来的 drop；不会重复处理（拖到输入框区域走 RichInput 内部路径）。
  const onChatDropFiles = (e: React.DragEvent) => {
    const files = Array.from(e.dataTransfer?.files || []);
    if (!files.length) return;
    e.preventDefault();
    setChatDragOver(false);
    void (async () => {
      for (const f of files) {
        try { await richRef.current?.addFile(f); }
        catch { /* addFile 内部失败时走 onNotify 提示（RichInput 通过 props 上抛） */
          showToast(`「${f.name}」导入失败：未知错误`, "error");
        }
      }
    })();
  };
  const onChatDragOver = (e: React.DragEvent) => {
    if (e.dataTransfer?.types?.includes("Files")) {
      e.preventDefault();
      if (!chatDragOver) setChatDragOver(true);
    }
  };
  const onChatDragLeave = (e: React.DragEvent) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setChatDragOver(false);
  };

  return (
    <div
      className="chat-view"
      onDrop={onChatDropFiles}
      onDragOver={onChatDragOver}
      onDragLeave={onChatDragLeave}
    >
      {/* 拖拽文件到对话页面（非输入框区）时显示的高亮遮罩 */}
      {chatDragOver && (
        <div
          aria-hidden
          style={{
            position: "fixed", inset: 0, zIndex: 50, pointerEvents: "none",
            background: "rgba(60, 120, 240, 0.10)",
            border: "2px dashed rgba(60, 120, 240, 0.55)",
            borderRadius: 12,
            display: "flex", alignItems: "center", justifyContent: "center",
            color: "rgba(60, 120, 240, 0.95)", fontSize: 18, fontWeight: 600,
          }}
        >
          放开把文件加到对话（图片 / 媒体 / 任意文档）
        </div>
      )}
      <div className="chat-view-head" ref={chatHeadRef}>
        {onBack && <button className="back-btn" onClick={onBack}>← 返回</button>}
        <h1>{repo?.name ?? "想生成什么？"}</h1>
        {!repo ? (
          // 首页(home)=临时草稿区：刷新按钮清空当前草稿（内容本就随页面刷新自动清空，这里手动清一次）。
          <button
            className="btn"
            style={{ marginLeft: "auto" }}
            onClick={clearHome}
            disabled={!!streamingId || wfRunning || messages.length === 0}
            title="清空首页草稿（首页内容不留存，刷新页面也会自动清空）"
          >
            <RefreshCw size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />
            刷新
          </button>
        ) : (
          <>
            {/* 三组化（2026-10-28 P1-5）：工作方式 / 生成开关 / 会话维护。
                宽屏（≥1280px）关键项「图标＋短文字」，1280 以下退回纯图标；激活色只给真正的开启态。 */}
            <div className={`head-tools${headToolsOpen ? " open" : ""}`} onClick={(event) => {
              if (isMobileViewport && event.target instanceof Element && event.target.closest("button:not(:disabled)")) {
                setHeadToolsOpen(false);
              }
            }}>
            <div className="head-tool-group" style={{ marginLeft: "auto" }} role="group" aria-label="工作方式">
            {/* 对话/画布视图切换（功能栏同款 icon-only，-><- 图标） */}
            <button
              className="btn icon-only head-tool-labeled"
              onClick={() => switchContentView(contentView === "canvas" ? "chat" : "canvas")}
              title={contentView === "canvas"
                ? "当前为画布视图，点击切回对话"
                : "当前为对话视图，点击切换画布（节点化浏览生成记录）"}
            >
              <GitCompareArrows size={15} />
              <span className="head-tool-text">{contentView === "canvas" ? "对话" : "画布"}</span>
            </button>
            {cardName && (
              <div className="interaction-mode-tabs" role="group" aria-label="对话模式">
                <button
                  type="button"
                  className={interactionMode === "story" ? "active" : ""}
                  onClick={() => switchInteractionMode("story")}
                  title="剧情模式：推进剧情、触发状态与自动插画"
                >
                  剧情
                </button>
                <button
                  type="button"
                  className={interactionMode === "chat" ? "active" : ""}
                  onClick={() => switchInteractionMode("chat")}
                  title="私聊：通用 Agent 套角色人设，可问答/创作/生图/检索"
                >
                  <MessageCircle size={13} /> 私聊
                  {chatModeUnread.private > 0 && <span className="mode-unread-dot" />}
                </button>
                <button
                  type="button"
                  className={interactionMode === "group_chat" ? "active" : ""}
                  onClick={() => switchInteractionMode("group_chat")}
                  disabled={chatRosterNames.length < 2}
                  title={chatRosterNames.length < 2
                    ? "群聊至少需要两个角色（可绑多张角色卡，或让世界书识别出角色条目）"
                    : "群聊：按节奏挑人回应，角色间可互相接话；明确生图/检索/计划仍走专家"}
                >
                  <MessagesSquare size={13} /> 群聊
                  {chatModeUnread.group > 0 && <span className="mode-unread-dot" />}
                </button>
              </div>
            )}
            {cardName && (
              <button
                className="btn icon-only"
                onClick={() => setShowTables(true)}
                title="数据表：好感度/态度接状态引擎、往事纪要接 RAG（可编辑），及背包/技能/任务/角色等通用表（AI 每轮自动填，可手动改）"
              >
                <Table size={15} />
                <span className="head-tool-text">数据表</span>
              </button>
            )}
            <button
              className="btn icon-only"
              onClick={() => setShowKnowledge(true)}
              title="知识库：录入角色设定、画风说明等，AI 对话自动检索"
            >
              <Boxes size={15} />
              <span className="head-tool-text">知识库</span>
            </button>
            <button
              className={`btn icon-only ${showComfy ? "primary is-selected" : ""}`}
              aria-pressed={showComfy}
              onClick={() => setShowComfy((s) => !s)}
              title="ComfyUI 节点面板"
            >
              <PanelRight size={15} />
              <span className="head-tool-text">节点面板</span>
            </button>
            </div>
            {cardName && (
            <div className="head-tool-group" role="group" aria-label="生成开关">
            <button
              className={`btn icon-only head-tool-labeled ${settings.illustrate ? "primary" : ""}`}
              aria-pressed={settings.illustrate}
              onClick={() => update({ illustrate: !settings.illustrate })}
              title={`剧情自动生成${settings.illustrate ? "（开）" : "（关）"}：开启后在剧情高潮点（好感度跨档/失控/每段兜底）按多元数据插入勾选的类型自动生成图片/视频/音频。异步后台进行，可在右侧徽记查看进度`}
            >
              <ImageIcon size={15} />
              <span className="head-tool-text">自动插画</span>
            </button>
            <button
              className={`btn icon-only head-tool-labeled ${settings.promptOnlyGeneration ? "primary" : ""}`}
              aria-pressed={settings.promptOnlyGeneration}
              onClick={() => update({ promptOnlyGeneration: !settings.promptOnlyGeneration })}
              title={`试跑（只生成提示词）${settings.promptOnlyGeneration ? "（开）" : "（关）"}：开后提示词照常完整编译，但不提交 ComfyUI——图片与视频都不出图，成稿只落 trace 供审查（ illustration.submitted ），用于批量对照提示词`}
            >
              <FileText size={15} />
              <span className="head-tool-text">试跑</span>
            </button>
            <button
              className={`btn icon-only head-tool-labeled ${mediaInsertOn ? "primary" : ""}`}
              aria-pressed={mediaInsertOn}
              onClick={() => {
                setMediaInsertFocus("");
                setMediaInsertPresetOverride(null);
                setShowMediaInsert(true);
              }}
              title={`多元数据插入${mediaInsertOn ? "（开）" : "（关）"}：勾选随剧情自动生成的内容类型（图片/视频/音频），并分别预设 ComfyUI 工作流模板 + 按角色参数（LoRA/底图/参考音轨）。保存预设会自动开启剧情自动生成`}
            >
              <Clapperboard size={15} />
              <span className="head-tool-text">多元数据</span>
            </button>
            </div>
            )}
            {/* 会话维护组：宽屏扁平铺开，窄屏收进「更多」浮层（压缩/诊断/导入导出/清除） */}
            <div className="head-tool-group head-tools-more" role="group" aria-label="会话维护">
            <ReadOnlyDelegationButton onClick={() => setShowDelegation(true)} />
            <button
              className="btn icon-only"
              onClick={() => {
                if (interactionMode === "story") compact();
                else void compactChatRoom();
              }}
              disabled={interactionMode === "story"
                ? (compacting || !!streamingId || wfRunning)
                : (chatMaintenanceBusy || chatRoomBusy)}
              title={interactionMode === "story"
                ? "压缩上下文：总结从第一条到最后一条的完整会话，并保留最后成果图；不受普通 Agent 最近 6+6 条读取范围限制"
                : "压缩聊天室上下文：只压缩当前私聊/群聊的完整会话，不影响剧情对话"}
            >
              <Archive size={15} />
              <span className="head-tool-text">压缩</span>
            </button>
            {/* Narrative CI：剧情一致性诊断（非阻断，图标 + 待处置徽标，点击展开浮层） */}
            {repo && <NarrativeCiPanel key={`${repo.id}:${settings.outputDir}`} outputDir={settings.outputDir} repoId={repo.id} />}
            <button
              className="btn icon-only"
              onClick={() => {
                if (interactionMode === "story") void handleExportChat();
                else void exportChatRoom();
              }}
              title={interactionMode === "story"
                ? "导出会话：把本作品的完整会话记录导出为 JSON（备份或搬到别处）"
                : "导出聊天室会话：只导出当前私聊/群聊记录"}
            >
              <Download size={15} />
              <span className="head-tool-text">导出</span>
            </button>
            <button
              className="btn icon-only"
              onClick={() => (interactionMode === "story"
                ? snapshotFileRef
                : chatSnapshotFileRef).current?.click()}
              disabled={interactionMode === "story"
                ? (compacting || !!streamingId)
                : (chatMaintenanceBusy || chatRoomBusy)}
              title={interactionMode === "story"
                ? "导入会话：导入 JSON 会话记录，整体覆盖本作品当前会话"
                : "导入聊天室会话：只覆盖当前私聊/群聊记录"}
            >
              <Upload size={15} />
              <span className="head-tool-text">导入</span>
            </button>
            <input
              ref={snapshotFileRef} type="file" accept="application/json,.json"
              hidden onChange={handleImportChatFile}
            />
            <input
              ref={chatSnapshotFileRef} type="file" accept="application/json,.json"
              hidden onChange={importChatRoomFile}
            />
            <button
              className="btn icon-only"
              onClick={() => {
                if (interactionMode === "story") setCacheClearOpen(true);
                else void clearChatRoom();
              }}
              disabled={interactionMode === "story"
                ? (compacting || clearingCache || !!streamingId)
                : (chatMaintenanceBusy || chatRoomBusy)}
              title={interactionMode === "story"
                ? "清除缓存：清空当前对话内容并删除本仓库上传的参考图（reference 文件夹）；资产库与知识库保留"
                : "清空聊天室记录：只清当前聊天室的快照/附件，不碰剧情对话和作品参考图"}
            >
              <Trash2 size={15} />
              <span className="head-tool-text">{interactionMode === "story" ? "清缓存" : "清空"}</span>
            </button>
            <button
              className="btn icon-only"
              onClick={() => setShowArchives(true)}
              disabled={interactionMode === "story"
                ? (compacting || !!streamingId)
                : (chatMaintenanceBusy || chatRoomBusy)}
              title={interactionMode === "story"
                ? "恢复对话：清除缓存／压缩／清除对话之前的完整会话都会自动归档，挑一份整条覆盖回来（资产库与知识库不受影响）"
                : "恢复聊天室：从当前私聊/群聊的归档里挑一份覆盖回来"}
            >
              <History size={15} />
              <span className="head-tool-text">恢复</span>
            </button>
            </div>
            </div>
          </>
        )}
        <button
          className="btn icon-only head-tools-toggle"
          aria-expanded={headToolsOpen}
          title="会话工具（压缩/数据表/自动生成/导入导出等）"
          onClick={() => setHeadToolsOpen((s) => !s)}
        >
          <MoreHorizontal size={16} />
        </button>
      </div>

      {pendingPlan && (
        <div className="pending-plan-card">
          <div className="pending-plan-info">
            <strong>计划待审批</strong>
            <span className="pending-plan-intent">{pendingPlan.intent}</span>
            <span className="pending-plan-progress">{pendingPlan.progress}</span>
          </div>
          <div className="pending-plan-actions">
            <button
              className="btn"
              onClick={async () => {
                try {
                  await approvePlanTask(pendingPlan.id);
                  setPendingPlan(null);
                } catch (e) {
                  console.error("批准失败", e);
                }
              }}
            >
              批准执行
            </button>
            <button
              className="btn danger"
              onClick={async () => {
                try {
                  await cancelPlanTask(pendingPlan.id);
                  setPendingPlan(null);
                } catch (e) {
                  console.error("取消失败", e);
                }
              }}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {interactionMode !== "story" && repo ? (
        <div className="chat-layout">
          <div className="chat-col">
            <ChatRoomView
              repo={repo}
              settings={settings}
              chat={chat}
              gen={genModel}
              video={videoModel}
              embed={embed}
              templates={templates}
              mode={interactionMode}
              roster={chatRoster}
              onRefreshRoster={() => setChatRosterRefreshKey((key) => key + 1)}
              onActiveSpeakerChange={setChatActiveSpeaker}
              updateRepo={updateRepo}
              refreshToken={chatRoomRefreshKey}
              onBusyChange={setChatRoomBusy}
              onCompactContext={compactChatRoom}
              compactBusy={chatMaintenanceBusy}
            />
          </div>
        </div>
      ) : (
      <div className="chat-layout">
        <div className="chat-col">
          {contentView === "canvas" ? (
            <Suspense fallback={<div className="chat-stream" style={{ display: "flex", alignItems: "center", justifyContent: "center", height: "100%", color: "var(--text-muted)" }}>加载画布…</div>}>
              <CanvasStageFlow
                repo={repo}
                settings={settings}
                workflowExecutionUrl={workflowExecutionUrl}
                messages={messages}
                displayRegex={displayRegex}
                onGenerated={() => void reloadFromSnapshot()}
                onFinalizeWorkflow={finalizeWorkflowRun}
                onDeleteMessage={(id) => deleteMessage(id)}
                onSelectActivePreset={(name) => update({ activePresetName: name })}
                streamingId={streamingId}
                onDraftSubmit={(prompt) => {
                  send({ parts: [{ type: "text", text: prompt }], text: prompt, images: [] });
                }}
                onInsertInspiration={(card) => {
                  // 右键灵感卡「插入对话」→ 输入框图片栏 9:16 卡片；发送时封面图走原始 URL、文本带灵感卡语义
                  richRef.current?.insertInspirationCard({
                    id: card.id, title: card.title, content: card.content,
                    imageUrl: card.imageUrl, sourceUrl: card.sourceUrl || card.imageUrl,
                  });
                  setCanvasInputFolded(false); // 展开输入栏，让用户看到插入的灵感卡
                }}
              />
            </Suspense>
          ) : (
          <div
            className="chat-stream"
            ref={streamRef}
            onScroll={onStreamScroll}
            onLoadCapture={() => requestAnimationFrame(syncUnreadAgentMessages)}
          >
            {settings.chatBgPath && (
              <div
                className="chat-bg"
                style={{
                  backgroundImage: `url(${localViewUrl(settings.chatBgPath)})`,
                  backgroundSize: (settings.chatBgFit ?? "cover") === "cover"
                    ? `${(settings.chatBgScale ?? 1) * 100}%`
                    : "contain",
                  backgroundPosition: `${settings.chatBgPosX ?? 50}% ${settings.chatBgPosY ?? 50}%`,
                  backgroundRepeat: "no-repeat",
                  opacity: settings.chatBgOpacity ?? 0.15,
                }}
              />
            )}
            {messages.map((m, mIdx) => (
              <div className="chat-message-anchor" data-message-id={m.id} key={m.id}>
              {m.role === "user" ? (
                <UserMessage
                  msg={m} macros={chatMacros} onAddToChat={handleAddToChat}
                  onEdit={handleEditMessage} onDelete={handleDeleteMessage}
                  onRegenerate={handleRegenerateMessage}
                  regenerationDisabled={!!streamingId || wfRunning}
                />
              ) : m.workflow ? (
                <WorkflowCard
                  msg={m}
                  comfyUrl={settings.comfyuiUrl}
                  chatModel={chat}
                  isBusy={!!streamingId || wfRunning || uploadingWf}
                  uploading={!!uploadingWf}
                  onDraft={(draft) => updateCardDraft(m.id, draft)}
                  onDone={(draft, captured) => markCardDone(m.id, draft, captured)}
                  onReopen={() => markCardReopen(m.id)}
                  onRun={() => runWorkflow(m.id)}
                  onNotify={showToast}
                  onOrchestrate={() => {
                    setCanvasInputFolded(false);
                    richRef.current?.insertText(`/a ${m.workflow!.templateName} `);
                    showToast("已填入编排命令，请补充需求后按 Enter 发送");
                  }}
                />
              ) : m.portsPlan ? (
                <PortsPlanCard
                  plan={m.portsPlan}
                  onApply={() => applyWorkflowOps(m.id)}
                  onIgnore={() => ignoreWorkflowOps(m.id)}
                  onEditOp={(opIndex, value) => editWorkflowOp(m.id, opIndex, value)}
                  onDelete={() => handleDeleteMessage(m.id)}
                />
              ) : m.inspiration ? (
                <InspirationCard
                  data={m.inspiration}
                  threadId={threadId}
                  messageId={m.id}
                  proxyUrl={effectiveGlobalProxyUrl(settings)}
                  outputDir={settings.outputDir}
                  onNotify={showToast}
                  onInsert={(text, card, manualSelected) => {
                    if (card) {
                      // 手动勾选优先（2026-09-14 实锤：自动预勾竖图混入 → 手点 1 张插 3 张）；
                      // 无手动勾选走原整卡路径（封面显示走 proxy 防盗链、发送走原始 URL）。
                      const selected = (manualSelected || []).filter(Boolean);
                      if (selected.length > 0) {
                        // 勾选图逐张进图片栏（一个个插入，可单独删/拖排序）：
                        // **只插图**——不带灵感卡文本语义（用户实锤「多插入了文段内容」）。
                        for (const u of selected) richRef.current?.insertImage(u);
                      } else {
                        const att = inspirationToAttachment(card);
                        const imgProxy = effectiveGlobalProxyUrl(settings);
                        if (att.sourceUrl && imgProxy) {
                          att.imageUrl = proxyImageUrl(att.sourceUrl, imgProxy);
                        }
                        richRef.current?.insertInspirationCard(att);
                      }
                    } else {
                      richRef.current?.insertText(text);
                    }
                  }}
                  onSentToCanvas={() => switchContentView("canvas")}
                />
              ) : (
                <AssistantMessage
                  msg={m}
                  streaming={m.id === streamingId}
                  avatarState={assistantAvatarState(m, m.id === streamingId)}
                  portrait={resolveCharacterPortrait(
                    m.text || "", cardNames, cardName, characterPortraits,
                    messages.slice(Math.max(0, mIdx - 2), mIdx)
                      .map((item) => item.text || "").filter(Boolean).join("\n"),
                  )}
                  displayRegex={displayRegex}
                  depth={messages.length - 1 - mIdx}
                  macros={chatMacros}
                  onRunCommand={handleRunCommand}
                  onSendImage={handleSendImage}
                  onMaskImage={handleMaskImage}
                  onSetCover={hasRepo ? handleSetCover : undefined}
                  onPromptApproval={handlePromptApproval}
                  onRouteChoice={handleRouteChoice}
                  onFabricApprove={(ok, mode) => send({
                    text: mode === "continue"
                      ? "继续补写当前作品的合集卡：基于已有卡纲和已落盘条目，先读 _prep/charfacts 对应素材提取原文细节，把不达标条目扩充到角色 1800 / 机制 800 / 世界 700 / NSFW 400 字以上，禁止重写短版覆盖已有内容。"
                      : (ok ? "批准" : "取消"),
                    parts: [{ type: "text" as const, text: mode === "continue"
                      ? "继续补写当前作品的合集卡：基于已有卡纲和已落盘条目，先读 _prep/charfacts 对应素材提取原文细节，把不达标条目扩充到角色 1800 / 机制 800 / 世界 700 / NSFW 400 字以上，禁止重写短版覆盖已有内容。"
                      : (ok ? "批准" : "取消") }],
                    images: [],
                  })}
                  onRegenerate={handleRegenerate}
                  onRegenerateWithPrompt={handleRegenerateWithPrompt}
                  onCancelGeneration={handleCancelGeneration}
                  onRetryIllustration={retryIllustration}
                  regenerating={regeneratingIds.has(m.id)}
                  onEdit={handleEditAssistant}
                  onDelete={handleDeleteMessage}
                  onCreateCheckpoint={hasRepo ? handleCreateCheckpoint : undefined}
                  onBranch={hasRepo && repo?.parentId && onBranch ? handleBranch : undefined}
                  onMergeAudio={mergeAudioTracks}
                  visualCiRepoId={repo?.id}
                  visualCiOutputDir={settings.outputDir}
                />
              )}
              <span className="chat-message-end" data-message-end={m.id} aria-hidden="true" />
              </div>
            ))}
          {/* Toast 悬浮层：多行明细（含换行）用 multi 样式，左对齐并停留更久 */}
          {toasts.length > 0 && (
            <div className="canvas-toast-container">
              {toasts.map((t) => (
                <div
                  key={t.id}
                  className={`canvas-toast ${t.kind === "info" ? "" : t.kind}${t.msg.includes("\n") ? " multi" : ""}`}
                >
                  {t.msg}
                </div>
              ))}
            </div>
          )}
          </div>
          )}

          {maskEditorUrl && (
            <MaskEditorModal
              imageUrl={maskEditorUrl}
              onCancel={() => setMaskEditorUrl(null)}
              onComplete={handleMaskComplete}
            />
          )}

          <div className={`chat-input-wrap${contentView === "canvas" && canvasInputFolded ? " is-canvas-folded" : ""}`}>
            {/* 画布模式：输入栏左下角「收起为悬浮小球」 */}
            {contentView === "canvas" && !canvasInputFolded && (
              <button
                className="chat-input-collapse"
                type="button"
                title="收起为悬浮小球（点击右下角小球恢复）"
                onClick={() => setCanvasInputFolded(true)}
              >
                <Minimize2 size={13} />
                收为小球
              </button>
            )}
            {contextReminder && (
              <div className="context-reminder" role="status">
                <Archive size={16} />
                <span>
                  当前上下文约 {contextReminder.tokens.toLocaleString()} tokens，建议压缩以降低调用成本并保持前后约束清晰。
                </span>
                <button
                  className="btn"
                  disabled={compacting || !!streamingId || wfRunning}
                  onClick={compact}
                >
                  {compacting ? "压缩中…" : "压缩上下文"}
                </button>
                <button
                  className="icon-btn"
                  title="本轮稍后提醒"
                  onClick={dismissContextReminder}
                >
                  <X size={15} />
                </button>
              </div>
            )}
            {showPicker && (
              <div className="tpl-picker">
                <div className="tpl-picker-head">
                  <span>选择工作流模板</span>
                  <div style={{ display: "flex", alignItems: "center", gap: 2 }}>
                    <button
                      className="icon-btn"
                      title="刷新模板列表"
                      aria-label="刷新模板列表"
                      style={{ background: "transparent", color: "var(--text)" }}
                      onClick={() => { void reloadTemplates(); }}
                    >
                      <RefreshCw size={14} />
                    </button>
                    <button
                      className="icon-btn"
                      style={{ background: "transparent", color: "var(--text)" }}
                      onClick={() => setShowPicker(false)}
                    >
                      <X size={15} />
                    </button>
                  </div>
                </div>
                {templates.length === 0 ? (
                  <p style={{ color: "var(--text-muted)", fontSize: 13, padding: "8px 12px" }}>
                    还没有模板，去「工作流模板」里创建并保存。
                  </p>
                ) : (
                  <>
                    <input
                      className="tpl-search"
                      autoFocus
                      value={templatePicker.query}
                      onChange={(e) => templatePicker.setQuery(e.target.value)}
                      placeholder="搜索模板名称…"
                    />
                    {templatePicker.count === 0 ? (
                      <p style={{ color: "var(--text-muted)", fontSize: 13, padding: "8px 12px" }}>
                        没有匹配「{templatePicker.query}」的模板。
                      </p>
                    ) : (
                      <>
                        {templatePicker.recent.length > 0 && (
                          <>
                            <div className="tpl-group-label">最近使用</div>
                            {templatePicker.recent.map((t) => (
                              <button
                                key={t.id}
                                className="tpl-item"
                                onClick={() => pickTemplateAndRemember(t)}
                              >
                                <strong>{t.name}</strong>
                                <span style={{ color: "var(--text-muted)", fontSize: 12 }}>
                                  {t.exposed.length} 个字段
                                </span>
                              </button>
                            ))}
                          </>
                        )}
                        {templatePicker.recent.length > 0 && templatePicker.normal.length > 0 && (
                          <div className="tpl-group-label">全部模板</div>
                        )}
                        {templatePicker.normal.map((t) => (
                          <button
                            key={t.id}
                            className="tpl-item"
                            onClick={() => pickTemplateAndRemember(t)}
                          >
                            <strong>{t.name}</strong>
                            <span style={{ color: "var(--text-muted)", fontSize: 12 }}>
                              {t.exposed.length} 个字段
                            </span>
                          </button>
                        ))}
                      </>
                    )}
                  </>
                )}
              </div>
            )}
          <div className="chat-input-bar">
            {unreadAgentIds.length > 0 && (
              <button
                className="chat-new-message-btn"
                type="button"
                title="跳到第一条新消息"
                aria-label="跳到第一条新消息"
                onClick={jumpToFirstUnreadAgentMessage}
              >
                <ArrowDown size={20} />
              </button>
            )}
            <div
              className="chat-input-resize-handle"
              role="separator"
              aria-label="调整输入框高度"
              aria-orientation="horizontal"
              aria-valuemin={72}
              aria-valuemax={360}
              aria-valuenow={chatInput.height}
              tabIndex={0}
              title="上下拖动调整输入框高度；双击恢复默认"
              onMouseDown={(e) => {
                e.preventDefault();
                chatInput.beginResize(e.clientY);
              }}
              onDoubleClick={chatInput.resetHeight}
              onKeyDown={(e) => {
                if (chatInput.resizeByKey(e.key)) e.preventDefault();
              }}
            >
              <GripHorizontal size={18} />
            </div>
        {queued.length > 0 && (
          <div className="queue-strip">
            {queued.map((q) => (
              <div className="queue-row" key={q.id}>
                <CornerDownRight size={14} className="queue-row-icon" />
                <span className="queue-row-text" title={q.text || "（图片）"}>
                  {q.text || "（图片）"}
                </span>
                <button
                  className="queue-row-btn"
                  title="打断当前生成，让 AI 结合已生成内容继续处理这条（生图/工作流会先确认后果）"
                  onClick={() => guideQueued(q.id)}
                >
                  <CornerDownRight size={13} /> 引导
                </button>
                <button
                  className="queue-row-edit"
                  title="移回输入框编辑"
                  aria-label="编辑排队消息"
                  onClick={() => {
                    setEditingSource(null);
                    richRef.current?.replaceContent(q.content);
                    cancelQueued(q.id);
                  }}
                >
                  <Pencil size={13} />
                </button>
                <button className="queue-row-del" title="删除这条排队消息" onClick={() => cancelQueued(q.id)}>
                  <Trash2 size={13} />
                </button>
              </div>
            ))}
          </div>
        )}
        {editingSource?.threadId === threadId && (
          <div className="queue-row">
            <span className="queue-row-text">{submittingEdit ? "正在保存编辑" : "发送后撤回原消息及其后的对话"}</span>
            <button className="queue-row-del" type="button" aria-label="取消编辑" title="取消编辑"
              disabled={submittingEdit}
              onClick={() => {
                setEditingSource(null);
                richRef.current?.replaceContent({ parts: [], text: "", images: [] });
              }}>
              <X size={14} />
            </button>
          </div>
        )}
        <RichInput
          key={threadId}
          ref={richRef}
          height={chatInput.height}
          threadId={threadId}
          onSubmit={handleComposerSubmit}
          onCanSubmitChange={setHasText}
          onNotify={showToast}
          templateNames={templates.map((t) => t.name)}
          placeholder={contentView === "canvas"
            ? (streamingId ? "生成中…" : "输入提示词，为图生图 / 文生图 / 加参考图…")
            : inputPlaceholder}
        />
        <div className="chat-actions">
          {/* 上传入口：附件空态不再常驻一整行，收进操作条最左 */}
          <button
            className="btn icon-only chat-upload-btn"
            type="button"
            aria-label="插入文件"
            title="插入图片或文件（也可直接粘贴或拖进输入框）"
            onClick={() => richRef.current?.openFilePicker()}
          >
            <Plus size={18} />
          </button>
          {/* 画布工作流运转进度条（展开态）：与对话模式一致，嵌入工具栏行、
              位于模型切换器等功能按钮左侧（margin-right:auto 占满左侧空余）。
              折叠为小球时由 wrap 外的 .canvas-wf-runs 浮条兜底显示。 */}
          {contentView === "canvas" && !canvasInputFolded && canvasWfRuns.length > 0 && (
            <div className="canvas-wf-runs canvas-wf-runs-inline">
              {canvasWfRuns.map((r) => (
                <div key={r.id} className="wf-progress-wrap" style={{ maxWidth: "none", width: "100%" }}>
                  <div className="wf-progress" title={r.progress != null ? `工作流进度 ${r.progress}%` : "工作流运转中（排队/初始化）"}>
                    <div className="wf-progress-bar" style={{ width: `${r.progress ?? 0}%` }} />
                    <span className="wf-progress-txt">{r.progress != null ? `${r.progress}%` : "运转中…"}</span>
                  </div>
                  <span className="wf-progress-node" title="当前执行节点，若长时间不变可能卡住">
                    {r.node ? `节点 ${r.node} · ` : ""}{r.templateName}
                  </span>
                </div>
              ))}
            </div>
          )}
          <ModelSwitcher
            icon={<MessagesSquare size={18} />}
            label="对话模型"
            // 🔴 把渠道卡摊开成"每模型一项"（2026-12-01 用户报障）：
            // 号池一张卡挂多个模型，早先在选择器里只显示一个卡名，
            // 用户根本选不到里面的具体模型。
            items={expandChatModelCards(pickerChatModels).map((m) => ({
              id: m.id ? entryValue(m.id, m.modelName) : m.modelName,
              name: m.name,
              // 只标「视觉」：这个选择器本身就是选对话模型，
              // 每条再标「对话」是噪声；能不能看图才是需要一眼看到的差异。
              vision: canReadImages(m.modelName, {
                kind: (m as { kind?: string }).kind,
                supportsImage: (m as { supportsImage?: boolean }).supportsImage,
              }),
            }))}
            // 🔴 按渠道分组（2026-12-01 用户要求）：
            // 「地址一致但模型名不一致的帮忙放在一起」——分组规则见
            // `lib/modelGrouping.ts` 的文档。先摊开再分组，
            // 否则组里仍然只有一个卡名。
            groups={groupChatModels(expandChatModelCards(pickerChatModels)).map((group) => ({
              title: group.title,
              subtitle: group.subtitle,
              items: group.items.map((m) => ({
                id: m.id ? entryValue(m.id, m.modelName) : m.modelName,
                name: m.name,
                vision: canReadImages(m.modelName, {
                  kind: (m as { kind?: string }).kind,
                  supportsImage: (m as { supportsImage?: boolean }).supportsImage,
                }),
              })),
            }))}
            activeId={chatModelId
              // 当前选中的是"卡 + 模型"；没摊开时退回卡 id。
              ? entryValue(chatModelId, activeChatModelName)
              : ""}
            emptyHint="未配置对话模型（去设置添加）"
            onPick={(value) => {
              // 取值形如 `卡片id::模型名`：既要切卡，也要切卡内当前模型。
              const { cardId, modelName } = parseEntryValue(value);
              setChatModelId(cardId);
              if (modelName) {
                // 卡内换模型 = 改这张卡的 `modelName`（对话链只读它）。
                update({
                  activeChatModelId: cardId,
                  chatModels: settings.chatModels.map((one) =>
                    one.id === cardId ? { ...one, modelName } : one),
                });
              } else {
                update({ activeChatModelId: cardId });
              }
            }}
          />
          <ModelSwitcher
            icon={<Sparkles size={18} />}
            label="生图模型"
            items={settings.imageModels.map((m) => ({ id: m.id, name: modelDisplayName(m) }))}
            activeId={modelId}
            emptyHint="未配置生图模型（去设置添加）"
            onPick={(id) => { setModelId(id); update({ activeImageModelId: id }); }}
          />
          <ChatExtraControls>
          {/* 🔴 生成音频（2026-12-01 用户要求）：
              位置明确要求「生图和生成视频按钮的中间」。
              以前没有这一类，`audioModels` 是这次新加的设置项。 */}
          <ModelSwitcher
            icon={<AudioLines size={18} />}
            label="音频模型"
            items={(settings.audioModels || []).map((m) => ({ id: m.id, name: modelDisplayName(m) }))}
            activeId={am?.id || ""}
            emptyHint="未配置音频模型（去设置添加）"
            onPick={(id) => update({ activeAudioModelId: id })}
          />
          <ModelSwitcher
            icon={<Film size={18} />}
            label="视频模型"
            items={(settings.videoModels || []).map((m) => ({ id: m.id, name: modelDisplayName(m) }))}
            activeId={vm?.id || ""}
            emptyHint="未配置视频模型（去设置添加）"
            onPick={(id) => update({ activeVideoModelId: id })}
          />
          {canChooseExecution && (
            <ModelSwitcher
              icon={<Server size={18} />}
              label="执行机台"
              items={listMachines(settings).filter(({ url }) => !!url).map(({ id, name }) => ({
                id, name: id === DEFAULT_MACHINE_ID ? "跟随默认机台" : name,
              }))}
              activeId={executionMachine.id}
              emptyHint="未配置 ComfyUI 机台（去设置的路径与代理添加）"
              usageHint="只切换后续工作流的执行地址；画布留在原机。远程机需有工作流用到的模型、节点与输入文件。"
              onPick={setCreativeMachineId}
            />
          )}
          <SizeSwitcher
            aspect={generationPreferences.aspect}
            resTier={generationPreferences.resTier}
            quality={generationPreferences.quality}
            qualitySupported={supportsImageQuality(genModel.modelName)}
            customEnabled={generationPreferences.customEnabled}
            customWidth={generationPreferences.customWidth}
            customHeight={generationPreferences.customHeight}
            customSizeSupported={gm?.supportsCustomSize === true}
            onPick={generationPreferences.update}
            onCustomChange={generationPreferences.updateCustom}
          />
          <ModelSwitcher
            icon={<Palette size={18} />}
            label="提示词模版"
            items={[
              { id: "none", name: "不启用（原样直出）" },
              ...templateSelectorOptions(promptTemplateBuiltins, promptTemplateItems, "image")
                .map((o) => ({ id: o.id, name: o.builtin ? `${o.name}（默认）` : o.name })),
              { id: "__manage__", name: "＋ 管理提示词模版…" },
            ]}
            activeId={settings.promptTemplateId || "none"}
            emptyHint="提示词模版"
            onPick={(id) => {
              if (id === "__manage__") { setShowPromptTemplates(true); return; }
              update({ promptTemplateId: id === "none" ? "" : id });
            }}
          />
          {agents.length > 0 && (
            <ModelSwitcher
              icon={<Bot size={18} />}
              label="智能体"
              items={[
                { id: "none", name: "默认（内置）" },
                ...agents.map((a) => ({ id: a.id, name: a.name || "未命名" })),
              ]}
              activeId={settings.activeAgentId || "none"}
              emptyHint="智能体"
              onPick={(id) => update({ activeAgentId: id === "none" ? "" : id })}
            />
          )}
          </ChatExtraControls>
          {(streamingId || wfRunning || !!slowWatchPromptId) ? (
            <>
              {(wfRunning || !!slowWatchPromptId) && wfProgress !== null && (
                <div className="wf-progress-wrap">
                  <div className="wf-progress" title={`工作流进度 ${wfProgress}%`}>
                    <div className="wf-progress-bar" style={{ width: `${wfProgress}%` }} />
                    <span className="wf-progress-txt">{wfProgress}%</span>
                  </div>
                  {wfNode && <span className="wf-progress-node" title="当前执行节点，若长时间不变可能卡住">{wfNode}</span>}
                </div>
              )}
              {/* Agent 生成中会进入消息队列；只有 ComfyUI 运行时则直接开始下一轮对话。 */}
              <button
                className="btn primary chat-send-btn"
                title={streamingId ? "加入消息队列，当前 Agent 完成后按序处理" : "发送下一轮对话；ComfyUI 继续在后台运行"}
                onClick={() => richRef.current?.submit()}
                disabled={!hasText || submittingEdit}
              >
                <Send size={16} style={{ marginRight: 6, verticalAlign: "-2px" }} />
                <span>发送</span>
              </button>
              <button className="btn danger chat-stop-btn" title="仅停止当前生成，不发送" onClick={stopGenerating}>
                <X size={16} style={{ marginRight: 6, verticalAlign: "-2px" }} />
                停止
              </button>
            </>
          ) : (
            <button className="btn primary chat-send-btn" onClick={() => richRef.current?.submit()} disabled={!hasText || submittingEdit}>
              <Send size={16} style={{ marginRight: 6, verticalAlign: "-2px" }} />
              <span>发送</span>
            </button>
          )}
        </div>
      </div>
      {/* 画布工作流运转进度条（折叠为小球兜底）：独立于 chat-input-wrap（wrap display:none 会吞掉内部元素）。
          展开态进度条已嵌入 chat-actions 工具栏行（功能按钮左侧），与对话模式一致；
          仅当输入栏折叠为小球时才在底部显示独立浮条，任务结束自动消失。 */}
      {contentView === "canvas" && canvasInputFolded && canvasWfRuns.length > 0 && (
        <div className="canvas-wf-runs">
          {canvasWfRuns.map((r) => (
            <div key={r.id} className="wf-progress-wrap" style={{ maxWidth: "none", width: "100%" }}>
              <div className="wf-progress" title={r.progress != null ? `工作流进度 ${r.progress}%` : "工作流运转中（排队/初始化）"}>
                <div className="wf-progress-bar" style={{ width: `${r.progress ?? 0}%` }} />
                <span className="wf-progress-txt">{r.progress != null ? `${r.progress}%` : "运转中…"}</span>
              </div>
              <span className="wf-progress-node" title="当前执行节点，若长时间不变可能卡住">
                {r.node ? `节点 ${r.node} · ` : ""}{r.templateName}
              </span>
            </div>
          ))}
        </div>
      )}
      </div>
      {/* 画布模式悬浮小球：输入栏折叠为圆球的入口（点击恢复输入栏原位）。
          注意必须放在 chat-input-wrap 之外——wrap 折叠时 display:none 会连小球一起隐藏。
          对标快捷工具/后台活动：可上下拖动（pointer capture），拖动位置持久化。 */}
      {contentView === "canvas" && canvasInputFolded && (
        <button
          className="canvas-input-fab"
          type="button"
          title="展开对话框（画布输入，拖动可移动）"
          style={{ top: canvasFabTop, bottom: "auto" }}
          onPointerDown={onCanvasFabPointerDown}
          onPointerMove={onCanvasFabPointerMove}
          onPointerUp={onCanvasFabPointerUp}
        >
          <MessageSquarePlus size={22} />
        </button>
      )}
        </div>

        {showComfy && (
          <div className="comfy-panel">
            <div className="comfy-panel-head">
              <strong>ComfyUI 节点面板</strong>
              <button
                className="icon-btn"
                style={{ background: "transparent", color: "var(--text)" }}
                onClick={() => setShowComfy(false)}
              >
                <X size={16} />
              </button>
            </div>
            {MOBILE_PROFILE ? (
              // 手机端收口：iframe 只会白屏，「启动 ComfyUI」也是 PC 独占端点（远端 403）。
              <MobileCanvasNotice
                title="ComfyUI 节点面板（手机端不提供画布）"
                hint="节点面板要直连 ComfyUI 页面；手机上无论联机同库还是云端地址都连不到，故不渲染画布。"
                onClose={() => setShowComfy(false)}
                closeLabel="返回对话"
              />
            ) : comfyRunning ? (
              <iframe className="comfy-frame" src={settings.comfyuiUrl} title="ComfyUI" />
            ) : (
              <div className="comfy-empty">
                <p style={{ color: "var(--text-muted)" }}>
                  ComfyUI 未运行。复杂节点（如 D 站画廊）需在原生界面里选图操作。
                </p>
                <button className="btn primary" onClick={onStartComfy}>
                  启动 ComfyUI
                </button>
                {comfyMsg && <p style={{ color: "var(--text-muted)", fontSize: 13 }}>{comfyMsg}</p>}
              </div>
            )}
          </div>
        )}
      </div>
      )}

      {showTables && (
        <TableModal
          outputDir={settings.outputDir}
          repoId={threadId}
          cardName={cardName}
          chat={chat}
          onClose={() => setShowTables(false)}
        />
      )}
      {showKnowledge && (
        <KnowledgeModal
          repoName={repo?.name ?? "首页"}
          repoId={threadId}
          busy={indexingDoc}
          embed={resolvedEmbedModel(settings)}
          onSubmit={submitDocument}
          onClose={() => setShowKnowledge(false)}
        />
      )}
      {showDelegation && (
        <ReadOnlyDelegationDialog agents={agents} chat={chat} outputLang={settings.genLang}
          uiLang={settings.uiLang} onClose={() => setShowDelegation(false)} />
      )}
      {showArchives && (
        <ChatArchiveModal
          threadId={interactionMode === "story" ? threadId : chatThreadId}
          onRestored={interactionMode === "story" ? reloadAfterImport : reloadChatRoom}
          onNotify={showToast}
          onClose={() => setShowArchives(false)}
        />
      )}
      {confirmReq && (
        <ConfirmModal
          title="确认操作"
          message={confirmReq.message}
          confirmText="确认"
          danger
          onConfirm={() => confirmReq.resolve(true)}
          onCancel={() => confirmReq.resolve(false)}
        />
      )}
      {(cacheClearOpen || clearCacheError) && (
        <ChatCacheClearDialog
          workName={repo?.name || "当前作品"}
          mobile={isMobileViewport}
          busy={clearingCache}
          error={clearCacheError}
          onConfirm={() => void clearCache().then((cleared) => {
            setCacheClearOpen(false);
            if (cleared) showToast("缓存已清除", "success");
          })}
          onClose={() => {
            setCacheClearOpen(false);
            dismissClearCacheError();
          }}
        />
      )}
      {showPromptTemplates && (
        <PromptTemplateModal
          builtins={promptTemplateBuiltins}
          customs={promptTemplateItems}
          onChanged={reloadPromptTemplates}
          onClose={() => setShowPromptTemplates(false)}
        />
      )}
      {pendingPortrait && (
        <ConfirmModal
          title="底图生成完毕"
          message={`「${pendingPortrait.name}」的底图已生成，是否插入对应角色配置处？`
            + "确认后会打开多元数据插入并定位到该角色，点「保存」即可。"}
          confirmText="插入并去保存"
          onConfirm={() => {
            setMediaInsertPresetOverride(pendingPortrait.preset);
            setMediaInsertFocus(pendingPortrait.name);
            setShowMediaInsert(true);
            setPendingPortrait(null);
          }}
          onCancel={() => setPendingPortrait(null)}
        />
      )}
      {showMediaInsert && (
        <MediaInsertModal
          templates={templates}
          cardName={repo?.cardName || ""}
          cardNames={cardNames}
          modelsDir={settings.modelsDir || (settings.comfyuiPath ? `${settings.comfyuiPath}/models` : "")}
          repoId={repo?.id || ""}
          outputDir={settings.outputDir || ""}
          // 合集卡：角色行从世界书名册自动补全，用户不必逐个手输名字。
          rosterNames={chatRoster?.source === "worldbook" ? chatRoster.members : []}
          preset={mediaInsertPresetOverride ?? settings.mediaInsert?.[repo?.id || ""]}
          focusCharacter={mediaInsertFocus}
          portraitRuntime={{
            chat,
            comfyUrl: resolveComfyUrl(settings, "image"),
            presetDir: settings.presetDir || "",
            presetName: resolvedPresetName || "",
            userName: (repo?.personaId
              && (settings.userPersonas || []).find((p) => p.id === repo.personaId)?.name)
              || personaName,  // 与 useChatSession 的 effectivePersona 同口径：仓库绑定人设优先
            embed,
          }}
          promptTemplateBuiltins={promptTemplateBuiltins}
          promptTemplateItems={promptTemplateItems} styleLoraGroups={settings.styleLoraGroups || []} onStyleLoraGroupsChange={(groups) => update({ styleLoraGroups: groups })}
          onPersist={(preset) => {
            // 面板开着才即时落盘；面板关着时由 onPortraitReady 暂存并弹确认窗。
            if (mediaInsertOpenRef.current) applyMediaInsertPreset(preset, false);
          }}
          onPortraitReady={(name, preset) => {
            if (!mediaInsertOpenRef.current) setPendingPortrait({ preset, name });
          }}
          onSave={(preset) => {
            mediaInsertOpenRef.current = false;
            applyMediaInsertPreset(preset, true);
            setMediaInsertPresetOverride(null);
            setMediaInsertFocus("");
          }}
          onClose={() => {
            // 同步置位：关闭后极短时间内完成的定妆也必须走「确认插入」，不能抢跑自动落盘。
            mediaInsertOpenRef.current = false;
            setShowMediaInsert(false);
            setMediaInsertPresetOverride(null);
            setMediaInsertFocus("");
          }}
        />
      )}
    </div>
  );
}
