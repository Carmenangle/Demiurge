import { getTemplateRaw, type Template } from "../api/workflows";
import { useEffect } from "react";
import { startWorkflowPortsTask, workflowPorts, type PortOp } from "../api/ai";
import { recallPlanImages, rememberPlanImages } from "./workflowPlanImages";
import { isPlanDeleted, rememberPlanTask } from "./workflowPlanTaskRegistry";
import { watchPlanTask } from "./workflowPlanWatcher";
import { uploadImage } from "../api/comfyui";
import type { RichContent } from "../components/RichInput";
import type { ChatMessage } from "../types/chat";
import { fmtOpResults } from "./opResults";
import { isLafMessageFromStrict, postToFrame } from "./lafLock";
import { walkModelChain } from "./modelChain";

type Chat = { baseUrl: string; apiKey: string; modelName: string; proxyUrl?: string };

export const WORKFLOW_PLANNING_PLACEHOLDER = "正在编排工作流输入口…";
export const WORKFLOW_PLANNING_INTERRUPTED_TEXT = "编排已中断（后端重启或页面刷新）。请重新发送编排要求，或点击工作流卡的「AI 编排」重试。";
/** 切页面回来的过渡态：任务仍在后台跑，如实说明而不是谎称中断。 */
export const WORKFLOW_PLANNING_RESUMING_TEXT = "编排仍在后台进行，切回后会自动显示结果…";

// 把占位改写成「已中断」——**只用于确知任务已死**的场合（进程重启、任务查不到）。
// 2026-11-29 教训：原实现在每次会话加载时无条件调用它，用户只是切了个标签页
//（组件卸载 → 重新挂载）就被判成「编排已中断」，而请求其实还在后端跑。
// 现在只有 task 接口明确 404（进程重启/超龄）或后端不在跑时才走这里。
export function recoverInterruptedWorkflowPlans(messages: ChatMessage[]): ChatMessage[] {
  let recovered: ChatMessage[] | null = null;
  messages.forEach((message, index) => {
    if (message.text !== WORKFLOW_PLANNING_PLACEHOLDER) return;
    recovered ??= [...messages];
    recovered[index] = { ...message, text: WORKFLOW_PLANNING_INTERRUPTED_TEXT };
  });
  return recovered ?? messages;
}

/**
 * 加载时的编排占位处理：区分「后台仍在跑」与「确已中断」。
 *
 * - probe(messageId) 返回 "running" ⇒ 保持/改成 RESUMING 文案，并交由调用方继续轮询；
 * - 返回 "gone" ⇒ 改写成中断文案（真死了）；
 * - 未提供 probe（如 home 草稿区同步路径）⇒ 维持旧行为（中断），因为那种链路确实没有后台。
 *
 * 同步签名保持向后兼容：不带 probe 时等价于旧的 `recoverInterruptedWorkflowPlans`。
 */
export function reconcileWorkflowPlans(
  messages: ChatMessage[],
  probe?: (messageId: string) => "running" | "gone",
): ChatMessage[] {
  let next: ChatMessage[] | null = null;
  messages.forEach((message, index) => {
    if (message.text !== WORKFLOW_PLANNING_PLACEHOLDER) return;
    const verdict = probe ? probe(message.id) : "gone";
    if (verdict === "running") {
      next ??= [...messages];
      // 占位正文保持机器可识别的原文，改写只影响展示层无法区分——
      // 因此这里**不改 text**，由 UI 侧按运行中正常渲染「正在编排…」。
      return;
    }
    next ??= [...messages];
    next[index] = { ...message, text: WORKFLOW_PLANNING_INTERRUPTED_TEXT };
  });
  return next ?? messages;
}

// 常见 ComfyUI 节点的 widget 顺序 → 真实 widget 名（UI 格式 widgets_values 无名，据此对齐）。
// 仅用于未确认卡从 raw.workflow 解析；apply 按名匹配，故名字须与 ComfyUI 一致。
const WIDGET_NAMES: Record<string, string[]> = {
  EmptyLatentImage: ["width", "height", "batch_size"],
  EmptySD3LatentImage: ["width", "height", "batch_size"],
  CLIPTextEncode: ["text"],
  KSampler: ["seed", "control_after_generate", "steps", "cfg", "sampler_name", "scheduler", "denoise"],
  KSamplerAdvanced: ["add_noise", "noise_seed", "control_after_generate", "steps", "cfg",
    "sampler_name", "scheduler", "start_at_step", "end_at_step", "return_with_leftover_noise"],
  CheckpointLoaderSimple: ["ckpt_name"],
  UNETLoader: ["unet_name", "weight_dtype"],
  VAELoader: ["vae_name"],
  CLIPLoader: ["clip_name", "type", "device"],
  LoraLoader: ["lora_name", "strength_model", "strength_clip"],
  // 只吃 MODEL 不吃 CLIP 的 LoRA 加载器，UNET 工作流里很常见（用户的 Krea2 流就是这个）。
  // 漏了它的话 lora_name 会退化成 widget_0，改模型时按名匹配就找不到。
  LoraLoaderModelOnly: ["lora_name", "strength_model"],
  UnetLoaderGGUF: ["unet_name"],
  CLIPLoaderGGUF: ["clip_name", "type"],
  SaveImage: ["filename_prefix"],
  LatentUpscale: ["upscale_method", "width", "height", "crop"],
};

export interface OrchestrationDeps {
  messages: ChatMessage[];
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>;
  templates: Template[];
  chat: Chat;
  comfyuiUrl: string;
  executionUrl?: string;
  /** 会话 id：后台编排任务归属。为空（home 草稿区）时退回同步等待。 */
  threadId?: string;
  imageStyle?: string;  // 用户选的提示词风格 ""/sd/gpt/banana，透传给 workflowPorts
  styleTemplate?: string;  // 选中的自定义风格存档内容（非空时优先）
  repoId?: string;      // 小仓库 id，后端据此取该仓库的当前色彩约束
  pushBot: (text: string) => void;
  /** 临时提示（2026-11-30）：进度/成功类反馈走这里，不占对话上下文。 */
  onNotify?: (msg: string, kind?: "info" | "error" | "success") => void;
  runFreeText: (t: string, content?: RichContent, skipUserMsg?: boolean, userMsgId?: string) => void;
  /**
   * 直接提交这张工作流卡出图（2026-11-30 用户拍板：AI 编排默认直接执行，不要手动 /s）。
   *
   * 语义：用户走 `/a` 编排 = 明确要出图。写完参数就直接提交，
   * 不再要求他再打一条 `/s`——多一步只会让人以为「应用完了就没了」。
   * 由 useChatSession 注入（它持有 submitGraph 与轮询链），本模块不直接发请求。
   */
  runWorkflowNow?: (cardId: string, executionUrl: string) => void | Promise<void>;
}

// 工作流输入口编排：读节点结构 → AI 出计划 → 写画布/capturedGraph。
// 从 ChatView 抽出，通过 deps 拿到消息列表、模板、对话模型与回退对话能力。
// 对外只暴露 findWorkflowCardByName / planWorkflowOps / applyWorkflowOps / ignoreWorkflowOps。
// 从 capturedGraph(API格式 {id:{class_type,inputs}}) 提取选中节点的输入结构，供 AI 改参。
// 连线输入的 [srcId,slot] → 记 source_node_id，并把该上游源节点也纳入（neighbor:"upstream"），
// 使 AI 能改选中节点左侧接线的内容（如 latent 尺寸改上游 EmptyLatentImage 的 width/height）。
// 提到模块级是为了可单测（原先是 hook 内闭包，schema 形状只能靠人读）。
export function schemaFromCapturedGraph(graph: any, nodeIds: string[]): unknown[] {
  const out: unknown[] = [];
  const seen = new Set<string>();
  const upstreamIds = new Set<string>();
  const nodeSchema = (id: string, node: any, neighbor?: string) => {
    const inputs: any[] = [];
    const widgets: any[] = [];
    for (const [name, v] of Object.entries(node.inputs || {})) {
      if (Array.isArray(v)) {
        const srcId = String(v[0]);
        inputs.push({ name, type: "", connected: true, source_type: "", source_node_id: srcId });
        if (!neighbor) upstreamIds.add(srcId);   // 只跟随选中节点一层上游，邻居不再外扩
      } else {
        widgets.push({ name, type: typeof v, value: v });
      }
    }
    return { id: String(id), type: node.class_type || "", title: "", ...(neighbor ? { neighbor } : {}), inputs, widgets };
  };
  for (const id of nodeIds) {
    const node = graph?.[id];
    if (!node) continue;
    seen.add(String(id));
    out.push(nodeSchema(String(id), node));
  }
  // 补进直接上游源节点（去重，跳过已在选中集里的）
  for (const srcId of upstreamIds) {
    if (seen.has(srcId)) continue;
    const node = graph?.[srcId];
    if (!node) continue;
    seen.add(srcId);
    out.push(nodeSchema(srcId, node, "upstream"));
  }
  // 沿 MODEL 连线补齐整条模型链（理由同 schemaFromRawWorkflow 里的说明）
  const pool = Object.entries(graph || {}).map(([id, n]: [string, any]) => ({
    id: String(id),
    type: String(n?.class_type || ""),
    inputs: Object.entries(n?.inputs || {})
      .filter(([, v]) => Array.isArray(v))
      .map(([name, v]: [string, any]) => ({
        name, source_node_id: String(v[0]),
      })),
  }));
  for (const s of out as { id: string; type: string }[]) {
    if (!/sampler/i.test(s.type)) continue;
    for (const link of walkModelChain(pool, s.id)) {
      if (seen.has(link.id)) continue;
      const node = graph?.[link.id];
      if (!node) continue;
      seen.add(link.id);
      out.push(nodeSchema(link.id, node, "model-chain"));
    }
  }
  return out;
}

// 从模板完整工作流提取选中节点 + 直接上游的 schema（未确认卡用）。兼容两种格式：
// API 格式（{id:{class_type,inputs}}）直接复用 schemaFromCapturedGraph；
// UI 格式（{nodes:[{id,type,inputs:[{name,link}],widgets_values}], links:[[id,srcId,srcSlot,dstId,dstSlot,type]]}）
// 在此解析：连线从 links 反查上游源节点 id，widget 值从 widgets_values 按序取（够 AI 判断即可）。
export function schemaFromRawWorkflow(workflow: any, nodeIds: string[]): unknown[] {
  if (!workflow || typeof workflow !== "object") return [];
  // API 格式：顶层无 nodes 数组，值含 class_type
  if (!Array.isArray(workflow.nodes)) {
    return schemaFromCapturedGraph(workflow, nodeIds);
  }
  // UI 格式
  const byId = new Map<string, any>();
  for (const n of workflow.nodes) if (n && n.id != null) byId.set(String(n.id), n);
  // link_id -> 上游源节点 id
  const linkSrc = new Map<number, string>();
  for (const l of workflow.links || []) {
    if (Array.isArray(l) && l.length >= 5) linkSrc.set(l[0], String(l[1]));
  }
  const out: unknown[] = [];
  const seen = new Set<string>();
  const upstreamIds = new Set<string>();
  const nodeSchema = (n: any, neighbor?: string) => {
    const inputs: any[] = [];
    for (const inp of n.inputs || []) {
      const connected = inp.link != null;
      const srcId = connected ? (linkSrc.get(inp.link) || "") : "";
      inputs.push({
        name: inp.name || "",
        type: typeof inp.type === "string" ? inp.type : String(inp.type || ""),
        connected, source_type: "", source_node_id: srcId,
      });
      if (!neighbor && srcId) upstreamIds.add(srcId);
    }
    // UI 格式 widgets_values 是无名数组，必须还原成真实 widget 名（apply 时按名匹配）。
    //
    // 🔴 优先用节点自带的 inputs[].widget.name（2026-11-30 用户实锤）：
    // UI 工作流里每个"带 widget 的输入"都会在 inputs 里留一条
    // `{name:"value", widget:{name:"value"}, link:null}`，这就是 widget 真名。
    // 原先只查 WIDGET_NAMES 手工表，表里没有的节点（PrimitiveStringMultiline、
    // ResolutionPreset、以及一切自定义节点）统统退化成 widget_0/widget_1 ——
    // 而模板 exposed 里配的、AI 被要求写的，都是真名（如 168 的 `value`）。
    // 结果：AI 规划出 `{node_id:"168", input:"value"}`，画布按 `value` 找不到
    // 就整条写不进去，用户看到「AI 已写入 0/1 个输入口」——正是 krea2 全能流的现象。
    // 手工表只作**兜底**（老工作流可能没带 widget 元数据）。
    const widgetMetaNames: string[] = [];
    for (const inp of n.inputs || []) {
      const w = inp?.widget;
      if (w && typeof w === "object" && typeof w.name === "string" && w.name) {
        widgetMetaNames.push(w.name);
      }
    }
    const wvals = Array.isArray(n.widgets_values) ? n.widgets_values : [];
    const nodeType = String(n.type || n.comfyClass || "");
    // ⚠ 元数据名字**不能按顺序硬配** widgets_values。真实数据里两种偏差都存在：
    //  ① 元数据多于值（ResolutionSelector：4 个名 / 3 个值 —— preview 不写进 values）
    //  ② 值多于元数据（LoraManager：2 个名 / 3 个值 —— 有对象槽没有对应名单）
    // 硬配会整体错位，把 A 的值标成 B 的名字 —— **写错口比写不进去更糟**。
    //
    // 采用的条件：元数据名是值的**子集**（每个名都能在第 i 个值上找到对应）。
    // 具体做法是逐位配对，只在该位确实存在值时才消费一个名字；
    // 名多于值 ⇒ 尾部名字多余，不影响前面的位；值多于名 ⇒ 多出的位回落 widget_N。
    const metaQueue = [...widgetMetaNames];
    const nextMetaName = (): string | undefined => metaQueue.shift();
    // 元数据明显多出（如 4 名 / 3 值）时无法判断缺的是哪一个，整体不采用（写错口比写不进去更糟）。
    const metaUsable = widgetMetaNames.length <= wvals.length;
    // 动态槽 LoRA 组节点（rgthree Power Lora Loader）的槽是对象条目，其余节点一概不要对象
    // （只有 LoRA 节点靠它认触发词，别把别家的对象参数也塞给模型）。
    // 只留真槽（带字符串 lora）：空对象与 header widget 对模型是纯噪音。
    const keepsObjectWidgets = /lora/i.test(nodeType);
    const isLoraSlot = (value: unknown) => (
      !!value && typeof value === "object" && !Array.isArray(value)
      && typeof (value as { lora?: unknown }).lora === "string"
    );
    // ⚠ 必须**先过滤再命名**：map 时命中元数据与过滤是两遍，
    // 若边 map 边 shift，被过滤掉的对象/列表槽也会吃掉一个名字，
    // 导致提示词被标成 loras（2026-11-30 实测踩到）。
    const kept: { i: number; value: unknown }[] = [];
    wvals.forEach((v: unknown, i: number) => {
      if (["string", "number", "boolean"].includes(typeof v)
          || (keepsObjectWidgets && isLoraSlot(v))) {
        kept.push({ i, value: v });
      }
    });
    const widgets = kept.map(({ i, value }) => ({
      name: (metaUsable ? nextMetaName() : undefined)
        || WIDGET_NAMES[nodeType]?.[i] || `widget_${i}`,
      type: typeof value,
      value,
    }));
    // mode 只带非 0 值：bypass/mute 的 LoRA 不该被注触发词（后端据它跳过）
    return { id: String(n.id), type: nodeType,
      title: n.title || "", ...(neighbor ? { neighbor } : {}),
      ...(n.mode ? { mode: n.mode } : {}), inputs, widgets };
  };
  for (const id of nodeIds) {
    const n = byId.get(String(id));
    if (!n) continue;
    seen.add(String(id));
    out.push(nodeSchema(n));
  }
  for (const srcId of upstreamIds) {
    if (seen.has(srcId)) continue;
    const n = byId.get(srcId);
    if (!n) continue;
    seen.add(srcId);
    out.push(nodeSchema(n, "upstream"));
  }
  // 再沿 MODEL 连线把整条模型链补齐。只带一跳的话，
  // KSampler → LoraLoaderModelOnly → UNETLoader 这种链里 AI 看不到 UNETLoader，
  // 用户说「换模型」它只能往 lora_name 写。只顺 MODEL 走，不做全图遍历（整图可能上百节点）。
  const pool = [...byId.values()].map((n: any) => ({
    id: String(n.id),
    type: String(n.type || n.comfyClass || ""),
    inputs: (n.inputs || []).map((inp: any) => ({
      name: inp?.name || "",
      source_node_id: inp?.link != null ? (linkSrc.get(inp.link) || "") : "",
    })),
  }));
  for (const s of out as { id: string; type: string }[]) {
    if (!/sampler/i.test(s.type)) continue;
    for (const link of walkModelChain(pool, s.id)) {
      if (seen.has(link.id)) continue;
      const raw = byId.get(link.id);
      if (!raw) continue;
      seen.add(link.id);
      out.push(nodeSchema(raw, "model-chain"));
    }
  }
  return out;
}

/**
 * 「应用后卡片没接管」的 65 秒兜底提示，按 planMsgId 登记取消函数（2026-11-30）。
 *
 * 卡片真的写入成功时会派发 `laf-plan-applied`，监听里据此取消兜底；
 * 否则兜底提示会在成功之后才弹出，把已完成的操作说成失败——用户实锤过这个误导。
 *
 * 放模块级而不是 useRef：超时回调与事件监听跨越不同渲染，且同一 planMsgId
 * 在组件重挂载后仍要能被取消。
 */
const pendingApplyFallbacks = new Map<string, () => void>();

export function useWorkflowOrchestration(deps: OrchestrationDeps) {
  const { messages, setMessages, templates, chat, comfyuiUrl, imageStyle, styleTemplate, repoId, pushBot, onNotify, runFreeText, runWorkflowNow } = deps;

  /**
   * 临时提示：进度/成功类反馈不占对话上下文（2026-11-30 用户拍板）。
   * 没有 onNotify 时退回 pushBot——宁可占上下文，也不能让反馈静默消失。
   */
  const notify = (text: string, kind?: "info" | "error" | "success") => {
    if (onNotify) onNotify(text, kind);
    else pushBot(text);
  };

  // 按 /a 后的文本找工作流卡：文本以某卡的模板名开头即匹配（其后为编排需求）。
  // 返回卡与命中的模板名，供剥离出需求部分。文本为空则取最近一张有编排能力的卡（matchedName=""）。
  const findWorkflowCardByName = (rest: string): { card: ChatMessage; matchedName: string } | null => {
    const orchable = (m: ChatMessage) => {
      if (!m.workflow) return false;
      const tpl = templates.find((t) => t.id === m.workflow!.templateId);
      if (!tpl) return false;
      return (tpl.input_node_ids?.length || 0) > 0 || (tpl.output_node_ids?.length || 0) > 0
        || !!tpl.prompt_node_id || !!tpl.image_node_id;
    };
    if (!rest) {
      const latest = [...messages].reverse().find((m) => m.workflow);
      if (!latest) return null;
      return orchable(latest)
        ? { card: latest, matchedName: "" }
        : { card: null as any, matchedName: "__unconfigured__" };
    }
    // 名字对上了但模板没配编排节点 → 记下来，供上层给出准确提示（而非误报"没找到"）。
    let nameMatchedButNotConfigured = false;
    for (let i = messages.length - 1; i >= 0; i--) {
      const m = messages[i];
      if (!m.workflow) continue;
      const tn = m.workflow.templateName || "";
      const nameHit = !rest || (tn && rest.startsWith(tn));
      if (!orchable(m)) {
        if (nameHit) nameMatchedButNotConfigured = true;
        continue;
      }
      if (nameHit) return { card: m, matchedName: tn };          // 以模板名开头
    }
    return nameMatchedButNotConfigured ? { card: null as any, matchedName: "__unconfigured__" } : null;
  };

  // 向工作流卡的共享画布发消息并等指定类型回复；兼容旧的单节点 iframe。
  const askNodeFrame = <T,>(cardId: string, nodeId: string, send: object, expectType: string, ms = 4000) =>
    new Promise<T | null>((resolve) => {
      const frame = (document.getElementById(`laf-workflow-${cardId}`)
        || document.getElementById(`laf-node-${cardId}-${nodeId}`)) as HTMLIFrameElement | null;
      if (!frame?.contentWindow) return resolve(null);
      let done = false;
      const onMsg = (ev: MessageEvent) => {
        if (!isLafMessageFromStrict(ev, frame.contentWindow, comfyuiUrl, expectType)) return;
        done = true;
        window.removeEventListener("message", onMsg);
        resolve(ev.data.payload as T);
      };
      window.addEventListener("message", onMsg);
      postToFrame(frame.contentWindow, (send as any).type, (send as any).payload, comfyuiUrl);
      setTimeout(() => { if (!done) { window.removeEventListener("message", onMsg); resolve(null); } }, ms);
    });

  // dataURI/URL → File，供上传到 ComfyUI input
  const srcToFile = async (src: string, name: string): Promise<File> => {
    const resp = await fetch(src);
    const blob = await resp.blob();
    const ext = (blob.type.split("/")[1] || "png").split("+")[0];
    return new File([blob], `${name}.${ext}`, { type: blob.type || "image/png" });
  };

  // 规划工作流输入口填充：收集该卡节点结构 → 后端后台跑 AI 规划 → 结果写回快照。
  // force=false 时先让 AI 判断意图，非编排（普通问答/修饰词/翻译）自动回退到 AI 对话。
  //
  // 2026-11-29 改后台化：原实现是 `await workflowPorts(...)` 后由本组件 setMessages 落计划卡。
  // 这个 Promise 绑在 ChatView 实例上——用户切到别的页面（组件卸载 + dispatch reset）后
  // 结果回来没人接，重新挂载时 `recoverInterruptedWorkflowPlans` 再把占位判成「已中断」。
  // 现在交给 `services/workflow_plan_task` 在服务端跑，结果直接写进快照那条占位消息；
  // 前端切回来按普通快照恢复就能看到计划卡。与 `abortRef`「导航离开保持后台运行」的
  // 既有约定一致。
  const planWorkflowOps = async (card: ChatMessage, text: string, content: RichContent, force: boolean) => {
    const images = content.images || [];
    // 立即 push 用户气泡（意图判定是异步 AI 调用，之前不 push 会让回车后界面无反应、
    // 直到判定返回才和回复一起冒出）。后续所有分支都复用这个 id，绝不重复 push。
    const userMsgId = crypto.randomUUID();
    const pendingMsgId = crypto.randomUUID();
    setMessages((m) => [...m,
      { id: userMsgId, role: "user", text, parts: content.parts },
      { id: pendingMsgId, role: "assistant", text: WORKFLOW_PLANNING_PLACEHOLDER },
    ]);
    // 🔴 用户在编排途中删掉了这张占位/计划卡 → 迟到的一切结果都丢弃。
    // 挡在这里而不是每个回调各挡一次：onDone / onFailed / onGone / 同步分支
    // 全都汇流到 settlePending，一处设防就够，也不会有新加分支忘记挡。
    const settlePending = (message: ChatMessage | null) => {
      if (isPlanDeleted(pendingMsgId)) return;
      setMessages((m) => m.flatMap((item) => {
        if (item.id !== pendingMsgId) return [item];
        return message ? [message] : [];
      }));
    };
    const fallbackToChat = () => {
      settlePending(null);
      runFreeText(text, content, true, userMsgId);  // 用户气泡已 push
    };
    let raw;
    try { raw = await getTemplateRaw(card.workflow!.templateId); }
    catch (e) {
      if (force) {
        settlePending({ id: pendingMsgId, role: "assistant", text: `读取工作流模板失败：${(e as Error).message}` });
        return;
      }
      return fallbackToChat();
    }
    const nodeIds: string[] = raw.exposed_ids || [];
    if (nodeIds.length === 0) {
      if (force) {
        settlePending({ id: pendingMsgId, role: "assistant", text: "这个工作流还没配置可替换的输入节点，无法写入编译后的提示词。请先到工作流模板选择输入节点。" });
        return;
      }
      return fallbackToChat();
    }
    // 读节点结构：已确认卡从 capturedGraph（完整 API 图）；未确认卡从模板完整工作流 raw.workflow。
    // 共享画布虽保留完整拓扑，但 AI 编排仍需稳定真源，避免载入中的瞬时状态影响规划。
    let schemas: unknown[] = [];
    if (card.workflow!.done && card.workflow!.capturedGraph) {
      schemas = schemaFromCapturedGraph(card.workflow!.capturedGraph, nodeIds);
    } else {
      schemas = schemaFromRawWorkflow(raw.workflow, nodeIds);
    }
    if (schemas.length === 0) {
      // 读不到结构：force 时提示重试；否则退回对话（不打扰）。用户气泡已 push，只补 bot。
      if (force) {
        settlePending({ id: pendingMsgId, role: "assistant", text: "没能读到节点结构（画布可能还在载入）。请稍等画布载入完成后再点「AI 编排」。" });
        return;
      }
      return fallbackToChat();
    }
    const modelName = guessModelName(raw.workflow);

    // 非 force 模式要先由 AI 判定「这句是不是编排意图」，那一步必须同步等结果
    //（判定为非编排就要立刻转普通对话，转交后台后再回退会重复产消息）。
    if (!force) {
      let plan;
      try {
        plan = await workflowPorts(text, images.length, schemas, modelName, chat, false, imageStyle || "", styleTemplate || "", repoId || "");
      } catch {
        return fallbackToChat();  // 判定阶段出错 → 退回对话
      }
      if (plan.is_orchestration === false) return fallbackToChat();
      // 判定是编排 → 再走后台执行（与 force 分支同一条路）。
    }

    // force（或非 force 已判定要编排）：交后端后台任务，立刻返回，不等 LLM。
    // 结果由后端写进快照的 pendingMsgId，前端切回来按快照恢复即可。
    const threadId = deps.threadId || "";
    if (!threadId) {
      // 没有会话 id 就无法后台化（home 草稿区等）——退回同步等待，保住既有行为。
      let plan;
      try {
        plan = await workflowPorts(text, images.length, schemas, modelName, chat, force, imageStyle || "", styleTemplate || "", repoId || "");
      } catch (e) {
        settlePending({ id: pendingMsgId, role: "assistant", text: `规划失败：${(e as Error).message}` });
        return;
      }
      if ((plan.ops || []).length === 0) {
        settlePending({ id: pendingMsgId, role: "assistant", text: "规划没有生成可应用的节点参数，已停止；请补充要写入工作流的内容后重试。" });
        return;
      }
      settlePending({
        id: pendingMsgId, role: "assistant", text: "",
        portsPlan: { cardId: card.id, summary: plan.summary || "", ops: plan.ops || [], images, status: "pending" },
      });
      return;
    }

    try {
      const started = await startWorkflowPortsTask(
        threadId, pendingMsgId, text, images.length, schemas, modelName, chat,
        // 后台一律 force：非 force 的「是不是编排意图」已在上面同步判定过，
        // 再让后端判一次可能前后不一致（明明要编排却被判成闲聊）。
        true, imageStyle || "", styleTemplate || "", repoId || "", card.id,
      );
      // 记下 task_id 与工作流卡 id：切页面回来时据此查任务死活、重建计划卡。
      rememberPlanTask(pendingMsgId, started.task_id, card.id);
      // 图片随计划卡走：后端写快照带不上图源，存本地供 apply 时上传 ComfyUI。
      rememberPlanImages(threadId, pendingMsgId, images);

      // 🔴 必须盯结果（第一轮漏了这步）：只提交不等待的话，后端跑完只写进快照，
      // 当前页面的 messages 没人更新 ⇒ 用户不切页面就永远卡在「正在编排…」。
      // 页面关着时回调无效也没关系，结果已在快照里，切回来照样恢复。
      const stopWatch = watchPlanTask(started.task_id, {
        onDone: (plan) => {
          stopWatch();
          if ((plan.ops || []).length === 0) {
            // 🔴 必须把模型自己的解释带给用户（2026-11-30 实锤：只给一句笼统提示，
            // 用户无从判断到底是「需求没写清」还是「这个工作流没有可写的口」——
            // 而模型其实把原因写在 summary 里，旧代码把它整个丢弃了）。
            const why = (plan.summary || "").trim();
            settlePending({
              id: pendingMsgId, role: "assistant",
              text: why
                ? `AI 没有生成可应用的节点参数。\n\n它的说明：${why}\n\n`
                  + "如果这说明不符合你的预期，请检查：① 该工作流是否已指定「输入/输出节点」；"
                  + "② 需求里有没有明确要改哪个参数（如提示词、seed、宽高）。"
                : "规划没有生成可应用的节点参数，已停止；请补充要写入工作流的内容后重试。",
            });
            return;
          }
          settlePending({
            id: pendingMsgId, role: "assistant", text: "",
            portsPlan: {
              cardId: card.id, summary: plan.summary || "",
              ops: plan.ops || [], images, status: "pending",
            },
          });
        },
        onFailed: (error) => {
          stopWatch();
          settlePending({ id: pendingMsgId, role: "assistant", text: `规划失败：${error}` });
        },
        onGone: () => {
          stopWatch();
          settlePending({ id: pendingMsgId, role: "assistant", text: WORKFLOW_PLANNING_INTERRUPTED_TEXT });
        },
      });
    } catch (e) {
      settlePending({ id: pendingMsgId, role: "assistant", text: `规划失败：${(e as Error).message}` });
    }
  };

  // 从工作流 JSON 里猜 checkpoint/模型名（用于提示词风格）
  const guessModelName = (wf: any): string => {
    const nodes = wf?.nodes;
    if (!Array.isArray(nodes)) return "";
    for (const n of nodes) {
      const t = String(n.type || "");
      if (/Checkpoint|UNETLoader|Loader/i.test(t) && Array.isArray(n.widgets_values)) {
        const s = n.widgets_values.find((v: unknown) => typeof v === "string" && /\.(safetensors|ckpt|gguf|sft)$/i.test(v));
        if (s) return s;
      }
    }
    return "";
  };

  // 应用一条编排计划：未确认卡→写画布后自动「选择完毕」；已确认卡→直接改 capturedGraph。
  //
  // 可重入（2026-11-30）：同一计划卡允许反复点「（重新）应用到画布」。卡片标「已应用」
  // 只代表外层派发过，不等于真的写进去了；失败时用户应当能原地重试，而不必重打需求。
  const applyWorkflowOps = async (
    planMsgId: string, { submitAfterApply = true, executionUrl = deps.executionUrl ?? comfyuiUrl } = {},
  ): Promise<boolean> => {
    const planMsg = messages.find((m) => m.id === planMsgId);
    const plan = planMsg?.portsPlan;
    if (!plan) return false;
    const card = messages.find((m) => m.id === plan.cardId);
    if (!card?.workflow) { pushBot("目标工作流卡不存在。"); return false; }

    // 重试前先取消上一轮的兜底提示，避免两次失败各弹一次、或成功后仍弹。
    pendingApplyFallbacks.get(planMsgId)?.();
    pendingApplyFallbacks.delete(planMsgId);

    if (card.workflow.done) {
      return applyOpsToCaptured(planMsgId, plan, card, executionUrl, submitAfterApply);
    }
    await applyOpsToCanvas(planMsgId, plan, card);
    return true;
  };

  // 未确认卡：上传图 → 构造 ops → 直接写入共享画布并自动「选择完毕」。
  // 不重载画布，用户已调好的参数与自定义节点状态不会被模板覆盖。
  const applyOpsToCanvas = async (
    planMsgId: string,
    plan: NonNullable<ChatMessage["portsPlan"]>,
    card: ChatMessage,
  ) => {
    // 先上传需要用图的 op（set_image，或 kind=image 的 replace_output），换成 ComfyUI 文件名
    const uploaded: Record<number, string> = {};
    const needsImage = (op: PortOp) =>
      op.action === "set_image" || (op.action === "replace_output" && op.kind === "image");
    for (const op of plan.ops) {
      if (needsImage(op) && op.image_index && !uploaded[op.image_index]) {
        const src = plan.images[op.image_index - 1];
        if (!src) continue;
        try {
          const file = await srcToFile(src, `laf_${Date.now()}_${op.image_index}`);
          const up = await uploadImage(file, comfyuiUrl);
          uploaded[op.image_index] = up.name;
        } catch (e) {
          pushBot(`图${op.image_index} 上传失败：${(e as Error).message}`);
        }
      }
    }
    // 构造扁平 ops（已带 value / image_name），交给本卡在共享画布执行
    const ops = plan.ops.map((op) => {
      const o: any = { node_id: String(op.node_id), input: op.input, action: op.action };
      if (op.action === "set_widget") o.value = op.value;
      if (op.action === "set_image") o.image_name = uploaded[op.image_index || 0] || "";
      if (op.action === "replace_output") {
        o.output = op.output;
        o.kind = op.kind;
        if (op.kind === "image") o.image_name = uploaded[op.image_index || 0] || "";
        else o.value = op.value;
      }
      return o;
    });
    // 🔴 不能在这里就打「已应用」（2026-11-30 用户实锤）。
    //
    // 这行原先在派发事件**之前**执行，于是计划卡上永远显示「已应用」——
    // 哪怕卡片根本没接管、参数压根没写进画布。用户看到「已应用」再去后台活动
    // 找生成任务，自然什么都找不到，以为是提交失败。
    //
    // 真相是：真正的写入发生在卡片里（handleDone → apply_ops → graphToPrompt），
    // 只有那条链路走完、由卡片回调 onDone 才算数。所以这里**只提示进行中**，
    // 「已应用」延后到卡片真的成败之后再打（见 markPlanApplied 的调用点）。
    notify("正在写入共享画布并自动「选择完毕」（抓取参数、关闭画布省显存）…");
    // 触发本卡 handleDone(ops)：共享画布 apply_ops → graphToPrompt → 关闭画布。
    //
    // 事件是「发了就完」，没有任何回执。卡片真的接管了会走 `laf-plan-applied`
    // 回执（见下方 markPlanApplied 的监听），超时兜底必须能被它取消——
    // 否则卡片明明写成功了，65 秒后仍会冒出「说明这张卡没有接管自动写入」，
    // 把已经成功的操作说成失败（2026-11-30 用户实锤）。
    window.dispatchEvent(new CustomEvent("laf-finish-card", {
      detail: { cardId: card.id, ops, planMsgId },
    }));
    const fallbackTimer = window.setTimeout(() => {
      // 成功回执迟迟不来才提示。回执到达时会 clearTimeout，此函数不会执行。
      // 走 toast 而不是 pushBot：它同样是"说过就过期"的状态反馈，不该占对话上下文
      // （2026-11-30 用户拍板）。卡片上也会同时露出重试入口，用户不必回头翻这句话。
      notify(
        "这张卡没有接管自动写入（画布未载入完 / 已确认过 / 画布正忙 / LoRA 确认框未处理）。"
        + "点计划卡上的「重新应用到画布」或工作流卡的「选择完毕」后输入 /s。",
        "error",
      );
    }, 65_000);
    pendingApplyFallbacks.set(planMsgId, () => window.clearTimeout(fallbackTimer));
  };

  // 已确认卡：画布已关，直接改 capturedGraph(API格式)。仅支持改 widget 标量；
  // set_image 在已确认态无法新建节点连线 → 退化为改其上游 LoadImage 的 image，失败则提示重开画布。
  const applyOpsToCaptured = async (
    planMsgId: string,
    plan: NonNullable<ChatMessage["portsPlan"]>,
    card: ChatMessage,
    executionUrl: string,
    submitAfterApply: boolean,
  ): Promise<boolean> => {
    const graph: any = JSON.parse(JSON.stringify(card.workflow!.capturedGraph));
    const results: any[] = [];
    const uploaded: Record<number, string> = {};
    for (const op of plan.ops) {
      const r: any = { node_id: String(op.node_id), input: op.input, ok: false, msg: "" };
      const node = graph[String(op.node_id)];
      if (!node) { r.msg = "节点不存在于已确认工作流"; results.push(r); continue; }
      if (op.action === "set_widget") {
        // 🔴 capturedGraph 必须是 API 格式（{id: {class_type, inputs}}）才改 inputs。
        // 若拿到的是 UI 格式（有 nodes 数组 / widgets_values），改 inputs 不会影响出图——
        // 那是「计划卡显示已更新、出图还是原值」的另一种现场（2026-11-30 排查）。
        if (!node.inputs || typeof node.inputs !== "object") {
          node.inputs = {};
        }
        node.inputs[op.input] = op.value;
        // UI 格式兜底：同名 widget 的位置也一并改写，避免两处数据打架。
        const wv = node.widgets_values;
        if (Array.isArray(wv) && wv.length > 0) {
          const idx = Array.isArray(node.inputs_order)
            ? node.inputs_order.indexOf(op.input) : -1;
          if (idx >= 0 && idx < wv.length) wv[idx] = op.value;
        }
        r.ok = true;
      } else if (op.action === "set_image") {
        // 上传图
        let name = uploaded[op.image_index || 0];
        if (!name && op.image_index) {
          const src = plan.images[op.image_index - 1];
          if (src) {
            try {
              const file = await srcToFile(src, `laf_${Date.now()}_${op.image_index}`);
              name = (await uploadImage(file, executionUrl)).name;
              uploaded[op.image_index] = name;
            } catch (e) { r.msg = `图上传失败：${(e as Error).message}`; results.push(r); continue; }
          }
        }
        if (!name) {
          r.msg = "参考图缺失，未写入输入节点";
          results.push(r);
          continue;
        }
        const cur = node.inputs[op.input];
        if (Array.isArray(cur) && graph[cur[0]]?.class_type === "LoadImage") {
          // 该口连着 LoadImage → 改它的 image 文件名
          graph[cur[0]].inputs.image = name;
          r.ok = true;
        } else {
          r.msg = "该口未连 LoadImage，已确认态无法新建节点，请点「更改」重开画布处理";
        }
      } else if (op.action === "replace_output") {
        // 输出口替换需新建源节点并重接下游连线，已确认态(画布已关)做不了 → 提示重开画布
        r.input = op.output || op.input;
        r.msg = "输出口替换需在画布执行，请点「更改」重开画布后再让我处理";
      } else {
        r.msg = "未知动作";
      }
      results.push(r);
    }
    // 写回 capturedGraph
    setMessages((ms) =>
      ms.map((m) =>
        m.id === card.id && m.workflow
          ? { ...m, workflow: { ...m.workflow, capturedGraph: graph } }
          : m,
      ),
    );
    markPlanApplied(planMsgId);
    // 已确认卡是同步写入，不经过 laf-plan-applied 回执，这里直接取消兜底提示。
    pendingApplyFallbacks.get(planMsgId)?.();
    pendingApplyFallbacks.delete(planMsgId);
    const okN = results.filter((r) => r.ok).length;
    const allOk = results.every((r) => r.ok);
    // 编排写完就**直接提交出图**（2026-11-30 用户拍板）。
    //
    // 用户的预期是「AI 编排 = 输入参数 + 提交执行」，不该再手动打一条 /s。
    // 只在全部 op 成功时才自动跑：部分失败时提交等于用错误参数出图。
    if (allOk && !submitAfterApply) {
      notify(`已更新参数 ${okN}/${results.length} 项，正在提交执行…`);
    } else if (allOk && runWorkflowNow) {
      notify(`已更新参数 ${okN}/${results.length} 项，正在提交执行…`);
      // 等一拍再提交：setMessages 的图要先进 state，runWorkflow 读的才是新图
      // （这正是本模块与 useChatSession 之间那个"提交旧图"事故的同源风险，别重犯）。
      window.setTimeout(() => { void runWorkflowNow(card.id, executionUrl); }, 0);
    } else {
      // 走到这里的两种情形都要说清下一步：
      // ① 有 op 失败 ⇒ 没自动跑，修好后手动 /s；
      // ② 全部成功但没注入 runWorkflowNow（老调用方/独立测试）⇒ 提示手动 /s 补上这一步。
      const tail = allOk
        ? "\n直接输入 /s 提交，改动会和未修改节点一起出图。"
        : "\n有项目未写入，已暂停自动出图；修复后可直接输入 /s 提交。";
      notify(`已更新参数 ${okN}/${results.length} 项（已确认工作流）：\n${fmtOpResults(results)}${tail}`);
    }
    return allOk;
  };

  const markPlanApplied = (planMsgId: string) =>
    setMessages((ms) =>
      ms.map((m) =>
        m.id === planMsgId && m.portsPlan
          ? { ...m, portsPlan: { ...m.portsPlan, status: "applied" } }
          : m,
      ),
    );

  // 卡片真的写进画布后才把计划卡标「已应用」（2026-11-30）。
  // 之前是「点应用就标记」，卡片没接管时也会显示已应用，名不副实。
  //
  // 这里同时**取消 65 秒兜底提示**：既然卡片已经回报写入成功，就不该再过一会儿
  // 冒出「说明这张卡没有接管自动写入」把成功的操作说成失败。
  useEffect(() => {
    const onApplied = (e: Event) => {
      const detail = (e as CustomEvent).detail as { planMsgId?: string };
      if (!detail?.planMsgId) return;
      pendingApplyFallbacks.get(detail.planMsgId)?.();
      pendingApplyFallbacks.delete(detail.planMsgId);
      markPlanApplied(detail.planMsgId);
    };
    window.addEventListener("laf-plan-applied", onApplied);
    return () => window.removeEventListener("laf-plan-applied", onApplied);
    // markPlanApplied 内部只用 setMessages，稳定引用由 useMessagesState 保证
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const ignoreWorkflowOps = (planMsgId: string) =>
    setMessages((ms) =>
      ms.map((m) =>
        m.id === planMsgId && m.portsPlan
          ? { ...m, portsPlan: { ...m.portsPlan, status: "ignored" } }
          : m,
      ),
    );

  // 执行前编辑某条 op 的文本值（如把 AI 加工的中文提示词改成 Anima 英文结构）。
  // 只改 message state 里的 ops.value；apply 读的就是它，天然按编辑后的值执行。
  const editWorkflowOp = (planMsgId: string, opIndex: number, newValue: string) =>
    setMessages((ms) =>
      ms.map((m) => {
        if (m.id !== planMsgId || !m.portsPlan) return m;
        const ops = m.portsPlan.ops.map((op, i) => (i === opIndex ? { ...op, value: newValue } : op));
        return { ...m, portsPlan: { ...m.portsPlan, ops } };
      }),
    );

  return { findWorkflowCardByName, planWorkflowOps, applyWorkflowOps, ignoreWorkflowOps, editWorkflowOp };
}
