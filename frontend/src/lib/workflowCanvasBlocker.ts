// 工作流卡「为什么写不进画布」的归因（2026-11-30 用户实锤）。
//
// ## 用户报的到底是什么
//
// 「模板节点都加载出来了，但提示说无法应用到画布」。
//
// 这两件事在旧代码里被混成了**同一句话**：`handleDone` 开头
// `if (!fullWorkflow || !allNodesLoaded)` 一律回「工作流画布还没载入完成」。
// 但 `allNodesLoaded` 是两个完全不同的东西的合取：
//
//   fullWorkflow   ← 后端 `getTemplateRaw()` 给的模板 JSON（跟 ComfyUI 无关，永远能拿到）
//   canvasLoaded   ← iframe 里 ComfyUI 画布真的 ready 了（要 ComfyUI 活着）
//
// 于是最常见的那类故障——**ComfyUI 没启动 / 卡死 / 端口不对**——用户看到的是
// 「模板明明都显示出来了，怎么说没载入完成？」完全无从下手：该等？该重开？该查什么？
//
// ## 现在的口径
//
// 把「等一会儿就好」「去修 ComfyUI」「模板本身有问题」分成三种可执行结论，
// 每种都直接告诉用户**下一步做什么**。文案集中在这里，组件只负责展示。
//
// 零依赖纯函数：进 lib 而不是组件（架构合同：组件只展示）。

/** 各类阻塞原因。顺序即排查优先级（越靠前越是根因）。 */
export type CanvasBlocker =
  | "template-missing"   // 模板 JSON 没拿到（后端/模板本身问题）
  | "no-nodes"           // 模板没选节点（配置问题，去模板页选）
  | "comfy-offline"      // ComfyUI 探测不到（最常见的误报来源）
  | "canvas-loading"     // ComfyUI 活着，画布还在载入
  | "canvas-failed";     // 画布载入失败/校验反复失败

export interface CanvasState {
  /** 模板 JSON 是否已拿到 */
  hasTemplate: boolean;
  /** 模板选中的节点数 */
  nodeCount: number;
  /** ComfyUI 是否探测到在跑 */
  comfyReady: boolean;
  /** 画布 iframe 是否 ready */
  canvasLoaded: boolean;
  /** 画布是否已判定失败（重试耗尽） */
  canvasFailed?: boolean;
  /** 手机端：不渲染 iframe，不参与画布就绪判定 */
  mobile?: boolean;
}

/**
 * 归因：当前是什么在阻挡写入。返回 null 表示可以写入。
 *
 * ⚠ 顺序是有意的：**先判 ComfyUI 死活，再判画布进度**。
 * 否则 ComfyUI 挂着的时候仍会报「画布载入中」，那正是这次要消灭的误导。
 */
export function diagnoseCanvasBlocker(s: CanvasState): CanvasBlocker | null {
  if (!s.hasTemplate) return "template-missing";
  if (s.nodeCount === 0) return "no-nodes";
  if (s.mobile) return null;                       // 手机端不跑画布，直接放行
  if (s.canvasFailed) return "canvas-failed";
  if (!s.comfyReady) return "comfy-offline";       // ← 关键：先于「载入中」
  if (!s.canvasLoaded) return "canvas-loading";
  return null;
}

/** 每种原因的给用户的说法：说清「发生了什么 + 现在做什么」，不堆术语。 */
export function canvasBlockerMessage(blocker: CanvasBlocker, comfyUrl?: string): string {
  const where = comfyUrl ? `（当前地址：${comfyUrl}）` : "";
  switch (blocker) {
    case "template-missing":
      return "没读到这个工作流的模板内容，所以没法写入。请确认后端正常后重试；"
        + "若一直失败，回到「工作流模板」页重新保存一次该模板。";
    case "no-nodes":
      return "这个模板还没选任何可替换的节点，AI 不知道往哪儿写。"
        + "请到「工作流模板 → 编写能力描述」用「在画布选择节点」指定输入/输出节点后再来编排。";
    case "comfy-offline":
      return `读到了模板，但连不上 ComfyUI${where}。`
        + "所以画布起不来、参数也写不进去——注意这**不是**模板没加载好，也不是仓库/会话的问题。"
        + "请先启动 ComfyUI（或检查这个地址是否填错、端口是否被占），"
        + "连上后这张卡会自动开始载入画布，无需重新发送编排。";
    case "canvas-loading":
      return "ComfyUI 已连上，画布正在载入节点。等节点真正出现后再点一次即可"
        + "（首次启动 ComfyUI 时可能较慢；卡太久可以点节点区右上角的「↻ 重新载入」）。";
    case "canvas-failed":
      return "画布载入失败了（多次重试仍未成功）。请点节点区右上角的「↻ 重新载入」；"
        + "若反复失败，确认 ComfyUI 是否卡死或该工作流需要的自定义节点是否已安装。";
  }
}

/** 工作站卡在卡片上的短标签（用于按钮下方一行小字，比 toast 更常驻）。 */
export function canvasBlockerShortLabel(blocker: CanvasBlocker): string {
  switch (blocker) {
    case "template-missing": return "模板未读到";
    case "no-nodes": return "模板未选节点";
    case "comfy-offline": return "ComfyUI 未连接";
    case "canvas-loading": return "画布载入中";
    case "canvas-failed": return "画布载入失败";
  }
}
