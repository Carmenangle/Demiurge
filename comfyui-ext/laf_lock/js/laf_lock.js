// Local AI Frontend - ComfyUI 只读锁定扩展
// 仅在 URL 带 ?laf_lock=1 时生效，避免影响正常使用 ComfyUI。
// 能力：载入指定工作流 → 单节点裁剪或单画布完整拓扑展示 → 锁定移动/连线/增删，
// 但保留 widget 交互、节点自定义右键菜单、缩放、拖视角。
import { app } from "../../scripts/app.js";

// ComfyUI 新版前端（0.42.0 / 前端包 1.5x）启动时会让 Vue Router 把地址改写成 "/#<clientId>"，
// location.search 里的 laf_lock/laf_full 在扩展模块执行前就被抹掉 ⇒ 扩展不进入受控模式、
// 父页面永远收不到 ready（现象：画布空白、左下角 N:0，且页面没有任何报错）。
// 导航条目里的初始 URL 不受 history.replaceState 影响，用它判定；location.search 仅作兜底。
function initialSearch() {
  try {
    const nav = performance.getEntriesByType("navigation")[0];
    if (nav && nav.name) return new URL(nav.name).search;
  } catch (e) { /* 老浏览器无 navigation timing → 退回当前地址 */ }
  return location.search;
}
const params = new URLSearchParams(initialSearch());
const LOCK = params.get("laf_lock") === "1";
// full 模式：AI 搭工作流页右侧画布用。保留 ComfyUI 全部原生功能（工具栏/增删节点/连线），
// 只额外挂 postMessage 协议供父页面写入整图(load)/读回画布(request_graph/request_api_prompt)。
// 与 LOCK 完全隔离：两个 URL 参数、两个扩展分支，锁定模式零改动，不影响生图链路。
const FULL = params.get("laf_full") === "1";

// ===== loadGraphData 互斥锁 =====
// ComfyUI 前端初始化会异步恢复上次工作流（loadPersistedWorkflow → app.loadGraphData(旧图)），
// 与 laf_lock 收到父页面 load 后的 app.loadGraphData(新图) 可能交叉：两个加载各自
// graph.clear() 再逐节点 add，交叉时 _nodes 里出现同 id 的两个节点对象（画布画出两个
// 相同的节点框），getNodeById 只映射一个（其余节点“丢失”）。包装 app.loadGraphData，
// 让任意时刻只有一个载图在跑，后到的排队，从根上消除交叉。
let loadGraphLock = Promise.resolve();
function installLoadGraphLock() {
  if (!app || app.__lafLoadGraphLocked) return;
  app.__lafLoadGraphLocked = true;
  const orig = app.loadGraphData.bind(app);
  app.loadGraphData = async function (...args) {
    const prev = loadGraphLock;
    let release;
    loadGraphLock = new Promise((r) => { release = r; });
    await prev.catch(() => {}); // 前一个失败/超时也继续
    try {
      return await orig(...args);
    } finally {
      release();
    }
  };
}
// 文件加载时 app 已由 import 注入，尽早装锁（幂等；setup 里还会再兜底一次）。
installLoadGraphLock();

// ===== LOCK 模式：禁止把裁剪后的单节点图写回共享存储（串节点事故的源头）=====
// 同源的所有 LOCK iframe（同一张卡的不同节点、同页其它卡、甚至别的浏览器标签）共用一份
// localStorage，而 ComfyUI 监听 graphChanged 自动保存草稿（见前端
// src/platform/workflow/persistence/base/storageKeys.ts）：
//   Comfy.Workflow.DraftIndex.v2:personal           —— 索引（localStorage）
//   Comfy.Workflow.Draft.v2:personal:<hash(path)>   —— 草稿内容（localStorage）
//   Comfy.Workflow.ActivePath:<clientId>            —— 指针（sessionStorage，按 clientId 分键）
// loadGraphData 建的临时工作流路径固定是 "Unsaved Workflow.json" → hash(path) 全帧相同
// → 所有节点帧写的是同一个键：A 帧把裁剪后只剩 #18 的图存进去，B 帧迟到恢复会话时读回来的
//   就是 #18（现象：「节点 3 · #20 的框里是节点 2 · #18，比例还是 #20 的」）。
// LOCK 画布是临时的（父页面每次都重发 load，不需要任何会话恢复），所以从源头掐断写入。
// 只拦 localStorage 的草稿键；sessionStorage 的指针按 clientId 分键，互不影响，不拦。
const DRAFT_KEY_RE = /^(comfy\.workflow\.|workflow(:|$))/i;
function installPersistenceBlocker() {
  try {
    if (typeof Storage === "undefined" || Storage.prototype.__lafNoPersist) return;
    Storage.prototype.__lafNoPersist = true;
    const origSet = Storage.prototype.setItem;
    Storage.prototype.setItem = function (key, value) {
      try {
        if (this === window.localStorage && typeof key === "string" && DRAFT_KEY_RE.test(key)) return;
      } catch (e) {}
      return origSet.apply(this, arguments);
    };
  } catch (e) {}
}

// 向父窗口发消息
function toParent(type, payload) {
  if (window.parent && window.parent !== window) {
    let messagePayload = payload;
    try {
      messagePayload = structuredClone(payload);
    } catch (e) {
      // 自定义节点可能返回 Vue reactive proxy，结构化克隆会拒绝，但协议本身是 JSON。
      messagePayload = JSON.parse(JSON.stringify(payload));
    }
    window.parent.postMessage({ source: "laf_lock", type, payload: messagePayload }, "*");
  }
}

// ===== 临时取证：启动阶段心跳 + 早期错误捕获 =====
// 真实 WebView2 里嵌入式画布偶发空白/N:0/加载超时，服务器却毫秒级健康。父页面只看到
// 笼统超时无法定因。这里在 ready 之前逐阶段回传心跳，并捕获 chunk 预载失败/未处理拒绝，
// 让父页面失败态能显示「应用没跑(无心跳) / 卡在某阶段 / vite:preloadError」。纯附加、不改行为。
function boot(stage, extra) {
  try {
    toParent("boot", Object.assign({ stage, t: Date.now(), mode: LOCK ? "lock" : (FULL ? "full" : "none") }, extra || {}));
  } catch (e) { /* 取证失败不阻断 */ }
}
try {
  window.addEventListener("vite:preloadError", (e) => boot("error", { src: "vite:preloadError", message: String((e && e.payload) || "").slice(0, 160) }));
  window.addEventListener("error", (e) => boot("error", { src: "window.error", message: String((e && e.message) || "").slice(0, 160) }));
  window.addEventListener("unhandledrejection", (e) => boot("error", { src: "unhandledrejection", message: String((e && e.reason && e.reason.message) || (e && e.reason) || "").slice(0, 160) }));
} catch (e) { /* 老浏览器无这些事件 */ }
boot("module:loaded");

// 序列化当前图为 ComfyUI 工作流 JSON（含用户改过的 widget 值）
function serialize() {
  try {
    return app.graph.serialize();
  } catch (e) {
    return null;
  }
}

// 收集指定节点的输入口结构（供 AI 判断各口放什么）：
// 每个口给出 name/type、是否已连线、连线来源节点类型；外加可填 widget（名/类型/当前值）。
// includeNeighbors=true 时：额外收进每个连线输入的【直接上游源节点】(neighbor:"upstream")
// 和每个输出口下游连到的【直接下游节点】(neighbor:"downstream")，使 AI 能改到
// 选中节点左侧接线所依赖的上游 widget（如 KSampler 的 latent 尺寸在上游 EmptyLatentImage、
// 正负条件在上游 CLIPTextEncode）。
function collectNodeSchema(nodeIds, includeNeighbors) {
  const ids = (nodeIds && nodeIds.length ? nodeIds : []).map(String);
  const out = [];
  const seen = new Set();
  const targets = ids.length
    ? ids.map((id) => app.graph.getNodeById(Number(id))).filter(Boolean)
    : (app.graph._nodes || []);
  const neighborNodes = [];  // {node, rel} 待补充的上/下游邻居
  for (const n of targets) {
    seen.add(String(n.id));
    const inputs = [];
    for (const inp of n.inputs || []) {
      let srcType = "";
      let srcId = "";
      if (inp.link != null && app.graph.links && app.graph.links[inp.link]) {
        const link = app.graph.links[inp.link];
        const src = app.graph.getNodeById(link.origin_id);
        srcType = src ? (src.type || src.comfyClass || "") : "";
        srcId = src ? String(src.id) : "";
        // 记直接上游源节点：AI 改「左侧接线」内容（latent 尺寸/提示词等）实为改上游 widget
        if (includeNeighbors && src) neighborNodes.push({ node: src, rel: "upstream" });
      }
      inputs.push({
        name: inp.name || "",
        type: typeof inp.type === "string" ? inp.type : String(inp.type || ""),
        connected: inp.link != null,
        source_type: srcType,
        source_node_id: srcId,   // 上游源节点 id，AI 改左侧接线内容时对该 id 出 set_widget
      });
    }
    const widgets = [];
    for (const w of n.widgets || []) {
      widgets.push({
        name: w.name || "",
        type: w.type || "",
        value: typeof w.value === "string" || typeof w.value === "number" || typeof w.value === "boolean"
          ? w.value : "",
      });
    }
    // 输出口（右侧接线）：name/type + 下游连接的 {node_id, input_name}，供 AI 判断
    // 替换该输出口需重接哪些下游口（输出替换 = 新建源节点顶替这些下游连线）。
    const outputs = [];
    for (const out_ of n.outputs || []) {
      const targets = [];
      for (const lid of out_.links || []) {
        const link = app.graph.links && app.graph.links[lid];
        if (!link) continue;
        const dst = app.graph.getNodeById(link.target_id);
        const dstInput = dst && dst.inputs && dst.inputs[link.target_slot];
        targets.push({
          node_id: String(link.target_id),
          node_type: dst ? (dst.type || dst.comfyClass || "") : "",
          input_name: dstInput ? (dstInput.name || "") : "",
        });
        if (includeNeighbors && dst) neighborNodes.push({ node: dst, rel: "downstream" });
      }
      outputs.push({
        name: out_.name || "",
        type: typeof out_.type === "string" ? out_.type : String(out_.type || ""),
        targets,
      });
    }
    out.push({
      id: String(n.id),
      type: n.type || n.comfyClass || "",
      title: n.title || "",
      mode: n.mode || 0,   // 0=正常 2=静音 4=绕过；后端据此跳过被绕过节点（bypass 的 LoRA 不注触发词）
      inputs,
      widgets,
      outputs,
    });
  }
  // 第二遍：补进直接上/下游邻居节点（只出自身 inputs/widgets/outputs，不再向外递归一层）。
  // 带 neighbor 标记供 AI 区分：AI 改选中节点的左侧接线内容时对 upstream 邻居出 set_widget。
  if (includeNeighbors) {
    for (const { node: nb, rel } of neighborNodes) {
      if (seen.has(String(nb.id))) continue;
      seen.add(String(nb.id));
      const inputs = (nb.inputs || []).map((inp) => ({
        name: inp.name || "",
        type: typeof inp.type === "string" ? inp.type : String(inp.type || ""),
        connected: inp.link != null,
      }));
      const widgets = (nb.widgets || []).map((w) => ({
        name: w.name || "",
        type: w.type || "",
        value: typeof w.value === "string" || typeof w.value === "number" || typeof w.value === "boolean"
          ? w.value : "",
      }));
      const outputs = (nb.outputs || []).map((o) => ({
        name: o.name || "",
        type: typeof o.type === "string" ? o.type : String(o.type || ""),
      }));
      out.push({
        id: String(nb.id),
        type: nb.type || nb.comfyClass || "",
        title: nb.title || "",
        mode: nb.mode || 0,
        neighbor: rel,   // "upstream" | "downstream"
        inputs,
        widgets,
        outputs,
      });
    }
  }
  return out;
}

// 在画布新建一个 LoadImage 节点并设其 image，返回节点（失败返回 null）
function makeLoadImage(imageName) {
  try {
    const node = LiteGraph.createNode("LoadImage");
    if (!node) return null;
    app.graph.add(node);
    // LoadImage 第一个 widget 即 image 文件名（combo），直接赋值上传得到的文件名
    const w = (node.widgets || []).find((x) => x.name === "image") || (node.widgets || [])[0];
    if (w) {
      // 把上传的文件名补进候选，避免 combo 校验把它丢掉
      if (Array.isArray(w.options?.values) && !w.options.values.includes(imageName)) {
        w.options.values.push(imageName);
      }
      w.value = imageName;
    }
    return node;
  } catch (e) {
    return null;
  }
}

// 新建一个输出 STRING 的文本源节点并设其文本，返回 {node, outIdx}（失败返回 null）。
// 不同环境的纯文本节点类名不一，按常见名依次尝试；都没有则返回 null（让上层提示人工处理）。
function makeTextNode(text) {
  const CANDS = ["PrimitiveString", "String", "Text", "CR Text", "ttN text",
                 "StringConstant", "PrimitiveNode"];
  for (const cls of CANDS) {
    let node;
    try { node = LiteGraph.createNode(cls); } catch (e) { node = null; }
    if (!node) continue;
    app.graph.add(node);
    // 找一个字符串型 widget 写入文本（widget 名常见 value/text/string）
    const w = (node.widgets || []).find((x) => /^(value|text|string)$/i.test(x.name || ""))
      || (node.widgets || [])[0];
    if (w) w.value = text;
    // 找 STRING 输出口
    let outIdx = (node.outputs || []).findIndex(
      (o) => String(o.type || "").toUpperCase() === "STRING");
    if (outIdx < 0) outIdx = (node.outputs || []).length ? 0 : -1;
    if (outIdx < 0) { app.graph.remove(node); continue; }
    return { node, outIdx };
  }
  return null;
}

// 按 AI 计划逐条改画布。每条 op：
//   {node_id, input, output, action, value, image_name, kind}
//   action: "set_widget"      → 把目标节点的 widget(input 名) 设为 value（文本/数值）
//           "set_image"       → 给目标节点的 input 图像口接入图（新建 LoadImage 设 image_name，
//                                顶替该口原有连线）；若 input 是 widget 而非连线口则直接设 widget
//           "replace_output"  → 替换目标节点 output 输出口：新建源节点(图→LoadImage / 文本→文本节点)，
//                                把该输出口原本连到的所有下游输入口改接到新源，使提供内容流入下游
function applyOps(ops) {
  const results = [];
  for (const op of ops) {
    const r = { node_id: String(op.node_id), input: op.input || "", action: op.action, ok: false, msg: "" };
    const n = app.graph.getNodeById(Number(op.node_id));
    if (!n) { r.msg = "节点不存在"; results.push(r); continue; }
    try {
      if (op.action === "set_widget") {
        const w = (n.widgets || []).find((x) => x.name === op.input);
        if (!w) { r.msg = "未找到该 widget"; results.push(r); continue; }
        w.value = op.value;
        // 🔴 改完 value 必须把改动推给 ComfyUI（2026-11-30 用户实锤：
        // 「AI 编排写进去的提示词没生效，出图还是原提示词」）。
        //
        // ComfyUI 的 widget 值有三处副本：① widget 对象自身的 value（决定 graphToPrompt
        // 序列化什么）；② DOM 上 textarea/input 的显示值；③ 节点的隐藏 input 缓存。
        // 只改 ① 时，后续任何一次「从 DOM 回读」或「按 inputs 重建」都会把旧值写回去；
        // 而且 LoraManager 这类把文本存在 hidden input 里的节点更是完全读不到新值。
        //
        // 顺序有讲究：先写隐藏 input（graphToPrompt 的真源），再走 ComfyUI 自己的
        // setWidgetValue（它会同步 DOM + 触发 widget 的 callback，例如把文本框内容
        // 转写到 hidden input —— 这是「编辑器里能看见但出图还是旧值」的关键一环）。
        try {
          const hidden = (n.inputs || []).find((i) => i.name === op.input);
          if (hidden && typeof op.value !== "object") hidden.value = op.value;
        } catch (e) { /* 隐藏 input 不存在就跳过，不阻断 */ }
        try {
          if (typeof n.setWidgetValue === "function") {
            n.setWidgetValue(op.input, op.value);
          } else if (typeof w.callback === "function") {
            w.callback(op.value, app.canvas, n, null, null);
          }
        } catch (e) {
          // callback 抛错不代表值没写上（有些节点 callback 依赖画布交互上下文），
          // 值已在 ① 里设过，仍算写入成功，但把异常记进结果便于排查。
          r.msg = `已写值但回调报错：${String((e && e.message) || e)}`;
        }
        // 让 LiteGraph 重绘该节点，避免界面仍显示旧文本让用户以为没改
        try {
          n.setDirtyCanvas?.(true, true);
          app.graph?.setDirtyCanvas?.(true, true);
        } catch (e) { /* 重绘失败不影响数据 */ }
        r.ok = true;
      } else if (op.action === "set_image") {
        // 先看 input 是不是连线口
        const slotIdx = (n.inputs || []).findIndex((i) => i.name === op.input);
        if (slotIdx >= 0) {
          const loader = makeLoadImage(op.image_name);
          if (!loader) { r.msg = "新建 LoadImage 失败"; results.push(r); continue; }
          // LoadImage 的 IMAGE 输出（找名为 IMAGE 的输出，否则第 0 个）
          let outIdx = (loader.outputs || []).findIndex((o) => (o.name || "").toUpperCase() === "IMAGE");
          if (outIdx < 0) outIdx = 0;
          loader.connect(outIdx, n, slotIdx); // connect 会自动顶掉该输入口原有连线
          r.ok = true;
        } else {
          // 不是连线口，退化为 widget 赋值（如 LoadImage 自身的 image combo widget）
          const w = (n.widgets || []).find((x) => x.name === op.input);
          if (w) {
            // image 是 combo widget：上传的新文件名必须先补进候选，否则 combo 校验/
            // graphToPrompt 会把不在候选里的值丢弃、回退到原图 → 最终仍用原图
            if (Array.isArray(w.options?.values) && !w.options.values.includes(op.image_name)) {
              w.options.values.push(op.image_name);
            }
            w.value = op.image_name;
            r.ok = true;
          } else r.msg = "该口既非图像连线口也非 widget";
        }
      } else if (op.action === "replace_output") {
        // 替换输出口：新建源节点，把该输出口原本连到的每个下游输入口改接到新源，
        // 顶替原连线，使你提供的图/文本随工作流流入下游。
        r.input = op.output || op.input || "";
        const outIdx = (n.outputs || []).findIndex((o) => o.name === r.input);
        if (outIdx < 0) { r.msg = "未找到该输出口"; results.push(r); continue; }
        const outPort = n.outputs[outIdx];
        // 收集下游连接 [{node, slot}]（在改动前快照，避免边改边遍历）
        const downstream = [];
        for (const lid of (outPort.links || []).slice()) {
          const link = app.graph.links && app.graph.links[lid];
          if (!link) continue;
          const dst = app.graph.getNodeById(link.target_id);
          if (dst) downstream.push({ node: dst, slot: link.target_slot });
        }
        if (downstream.length === 0) { r.msg = "该输出口未连接任何下游，无需替换"; results.push(r); continue; }
        // 按类型建源节点
        const isImage = (op.kind === "image") || !!op.image_name;
        let srcNode, srcOut;
        if (isImage) {
          const loader = makeLoadImage(op.image_name);
          if (!loader) { r.msg = "新建 LoadImage 失败"; results.push(r); continue; }
          srcNode = loader;
          srcOut = (loader.outputs || []).findIndex((o) => (o.name || "").toUpperCase() === "IMAGE");
          if (srcOut < 0) srcOut = 0;
        } else {
          const made = makeTextNode(op.value != null ? String(op.value) : "");
          if (!made) { r.msg = "环境无可用文本节点，请人工处理"; results.push(r); continue; }
          srcNode = made.node;
          srcOut = made.outIdx;
        }
        // 把新源接到每个下游输入口（connect 自动顶掉原连线）
        let okN = 0;
        for (const d of downstream) {
          try { if (srcNode.connect(srcOut, d.node, d.slot)) okN++; } catch (e) { /* skip */ }
        }
        r.ok = okN > 0;
        if (!r.ok) r.msg = "下游重接失败";
        else if (okN < downstream.length) r.msg = `已重接 ${okN}/${downstream.length} 个下游`;
      } else {
        r.msg = "未知 action";
      }
    } catch (e) {
      r.msg = String((e && e.message) || e);
    }
    results.push(r);
  }
  return results;
}

// 只保留 exposedIds 指定的节点，其余删除；清空连线（看不到连线情况）
function keepOnly(exposedIds) {
  if (!exposedIds || exposedIds.length === 0) return;
  const keep = new Set(exposedIds.map(String));
  const nodes = [...app.graph._nodes];
  for (const n of nodes) {
    if (!keep.has(String(n.id))) {
      app.graph.remove(n);
    }
  }
  // 清空所有连线（保留节点自身的输入输出槽作为"连线桩"，但不画线）
  if (app.graph.links) {
    for (const id of Object.keys(app.graph.links)) {
      delete app.graph.links[id];
    }
  }
  for (const n of app.graph._nodes) {
    if (n.inputs) for (const i of n.inputs) i.link = null;
    if (n.outputs) for (const o of n.outputs) o.links = null;
  }
  // 按 exposedIds 的顺序把保留的节点竖向排成一列（提取成单独节点列表的样子）
  const GAP = 40;
  let y = 0;
  for (const id of exposedIds.map(String)) {
    const n = app.graph.getNodeById(Number(id));
    if (!n) continue;
    n.pos = [0, y];
    const h = (n.size && n.size[1]) ? n.size[1] : 100;
    y += h + GAP;
  }
  // 删除所有组（彩色框）——它们不是节点，残留会让画面杂乱
  try {
    if (Array.isArray(app.graph._groups)) {
      for (const g of [...app.graph._groups]) {
        if (app.graph.remove) app.graph.remove(g);
      }
    }
    app.graph._groups = [];
  } catch (e) {}
  app.graph.setDirtyCanvas(true, true);
}

// 同一文档、同一 graph、N 个独立 LiteGraph 画布。每个画布只绘制自己的节点，
// 各自按满宽等比适配；不移动节点、不删连线，原生 graphToPrompt 仍捕获完整拓扑。
let sharedCanvases = [];
let sharedDrawTimer = null;
let sharedLayoutNodeIds = [];
let sharedLayoutKey = "";

function restoreCanvasPatch(canvas, key) {
  if (!canvas || !canvas.__laf_originals || !(key in canvas.__laf_originals)) return;
  canvas[key] = canvas.__laf_originals[key];
}

function destroySharedCanvases() {
  const primary = app && app.canvas;
  for (const widget of document.querySelectorAll(".dom-widget")) {
    const host = widget.parentElement;
    if (host && host.__laf_original_style !== undefined) {
      if (host.__laf_original_style) host.setAttribute("style", host.__laf_original_style);
      else host.removeAttribute("style");
      delete host.__laf_original_style;
    }
  }
  for (const canvas of sharedCanvases) {
    if (!canvas || canvas === primary) continue;
    try { canvas.unbindEvents?.(); } catch (e) {}
    try { canvas.graph?.detachCanvas(canvas); } catch (e) {}
    try { canvas.canvas?.remove(); } catch (e) {}
  }
  sharedCanvases = [];
  if (primary) {
    restoreCanvasPatch(primary, "computeVisibleNodes");
    restoreCanvasPatch(primary, "drawGroups");
    restoreCanvasPatch(primary, "onDrawForeground");
    restoreCanvasPatch(primary, "processContextMenu");
    delete primary.__laf_node_id;
    delete primary.__laf_locked;
    const el = primary.canvas;
    if (el && el.__laf_original_style !== undefined) {
      if (el.__laf_original_style) el.setAttribute("style", el.__laf_original_style);
      else el.removeAttribute("style");
    }
    const container = el && el.parentElement;
    if (container && container.__laf_original_style !== undefined) {
      if (container.__laf_original_style) container.setAttribute("style", container.__laf_original_style);
      else container.removeAttribute("style");
    }
    try { app.graph?.attachCanvas(primary); } catch (e) {}
  }
  sharedLayoutNodeIds = [];
  sharedLayoutKey = "";
}

function sharedCanvasList() {
  const primary = app && app.canvas;
  return primary ? [primary, ...sharedCanvases.filter((canvas) => canvas !== primary)] : sharedCanvases;
}

function prepareSharedCanvas(canvas, node, width, height, y) {
  const el = canvas.canvas;
  if (!el || !node) return;
  if (canvas === app.canvas && el.__laf_original_style === undefined) {
    el.__laf_original_style = el.getAttribute("style") || "";
  }
  if (!canvas.__laf_node_id) {
    canvas.__laf_originals = {
      computeVisibleNodes: canvas.computeVisibleNodes,
      drawGroups: canvas.drawGroups,
      onDrawForeground: canvas.onDrawForeground,
      processContextMenu: canvas.processContextMenu,
    };
    const computeVisibleNodes = canvas.computeVisibleNodes.bind(canvas);
    canvas.computeVisibleNodes = function (nodes, visible) {
      return computeVisibleNodes([node], visible);
    };
    canvas.drawGroups = () => {};
    if (canvas === app.canvas) {
      const foreground = canvas.__laf_originals.onDrawForeground;
      canvas.onDrawForeground = function (...args) {
        const result = foreground && foreground.apply(this, args);
        if (loadedShared) positionSharedDomWidgets();
        return result;
      };
    }
  }
  canvas.__laf_node_id = node.id;
  el.__laf_canvas_instance = canvas;
  el.dataset.lafNodeId = String(node.id);
  el.style.position = "absolute";
  el.style.left = "0";
  el.style.setProperty("top", `${y}px`, "important");
  el.style.width = `${width}px`;
  el.style.height = `${height}px`;
  el.style.display = "block";
  canvas.autoresize = false;
  canvas.links_render_mode = LiteGraph.HIDDEN_LINK;
  canvas.render_execution_order = false;
  canvas.show_info = false;
  canvas.resize(width, height);
  const nodeWidth = Number(node.size?.[0] || 200);
  const nodeHeight = Number(node.computedHeight || node.size?.[1] || 100) + 30;
  const pad = 12;
  const scale = Math.min((width - pad * 2) / nodeWidth, (height - pad * 2) / nodeHeight);
  const renderedWidth = nodeWidth * scale;
  const renderedHeight = nodeHeight * scale;
  const nodeX = Number(node.pos?.[0] || 0);
  const nodeY = Number(node.pos?.[1] || 0);
  canvas.ds.scale = scale;
  canvas.ds.offset[0] = (width - renderedWidth) / (2 * scale) - nodeX;
  canvas.ds.offset[1] = (height - renderedHeight) / (2 * scale) - nodeY + 30;
  canvas.setDirty(true, true);
  try { canvas.draw(true, true); } catch (e) {}
}

function arrangeSelectedNodes(exposedIds) {
  if (!Array.isArray(exposedIds) || exposedIds.length === 0 || !app.canvas) return;
  // 节点解析失败不能静默 filter(Boolean) 丢掉：那样 frames 少于所选数，父页面整份拒收
  // → 只剩空画布。改为显式收集缺失 id 并回传，让父页面保留已画出的框并标出缺哪个。
  const missingIds = [];
  const nodes = [];
  for (const id of exposedIds) {
    const node = app.graph.getNodeById(Number(id));
    if (node) nodes.push(node);
    else missingIds.push(String(id));
  }
  if (!nodes.length) {
    toParent("shared_layout", { mode: "stacked", width: 0, height: 0, frames: [], missingIds });
    return;
  }
  const primary = app.canvas;
  const container = primary.canvas.parentElement;
  if (container.__laf_original_style === undefined) container.__laf_original_style = container.getAttribute("style") || "";
  const width = container.clientWidth || primary.canvas.getBoundingClientRect().width;
  if (width < 50) return;
  const ids = nodes.map((node) => String(node.id));
  const layoutKey = JSON.stringify([width, nodes.map((node) => [
    node.id, node.size?.[0], node.size?.[1], node.computedHeight,
  ])]);
  if (layoutKey === sharedLayoutKey && sharedCanvasList().length === nodes.length) return;
  const reuse = sharedLayoutNodeIds.join("|") === ids.join("|")
    && sharedCanvasList().length === nodes.length
    && container.clientWidth === width;
  if (!reuse) destroySharedCanvases();
  const gap = 16;
  const frames = [];
  let y = 0;
  const canvases = reuse ? sharedCanvasList() : [primary];
  nodes.forEach((node, index) => {
    const nodeWidth = Number(node.size?.[0] || 200);
    const nodeHeight = Number(node.computedHeight || node.size?.[1] || 100) + 30;
    const height = Math.max(80, Math.round(width * nodeHeight / nodeWidth));
    let canvas = canvases[index];
    if (!canvas) {
      const el = document.createElement("canvas");
      el.className = "litegraph laf-node-canvas";
      container.appendChild(el);
      const Ctor = LiteGraph.LGraphCanvas || globalThis.LGraphCanvas;
      canvas = new Ctor(el, app.graph, { skip_render: true, skip_events: false });
      sharedCanvases.push(canvas);
      canvases.push(canvas);
    }
    prepareSharedCanvas(canvas, node, width, height, y);
    frames.push({ id: String(node.id), y, w: width, h: height });
    y += height + gap;
  });
  const height = Math.max(0, y - gap);
  container.style.setProperty("height", `${height}px`, "important");
  container.style.setProperty("overflow", "hidden", "important");
  try { app.graph.attachCanvas(primary); } catch (e) {}
  if (!sharedDrawTimer) {
    sharedDrawTimer = setInterval(() => {
      if (!loadedShared) return;
      for (const canvas of sharedCanvases) {
        if (canvas.dirty_canvas || canvas.dirty_bgcanvas) {
          try { canvas.draw(false, false); } catch (e) {}
        }
      }
      if (sharedLayoutNodeIds.length) arrangeSelectedNodes(sharedLayoutNodeIds);
      positionSharedDomWidgets();
    }, 50);
  }
  try { lockCanvas(); } catch (e) {}
  try { lockSharedViewport(); } catch (e) {}
  sharedLayoutNodeIds = ids;
  sharedLayoutKey = layoutKey;
  positionSharedDomWidgets();
  toParent("shared_layout", { mode: "stacked", width, height, frames, missingIds });
}

// PLACEHOLDER_LOCK

// 关闭多余的工作流标签页：每次 loadGraphData 都会新建一个 "Unsaved Workflow" 临时标签，
// watchdog 反复重载会让它们堆叠。这里在载入后只保留当前活动标签，关掉其余。
// 通过 Vue app(#vue-app) 拿到 Pinia 实例，再取 workspace store 的 workflow 子状态。
function getPinia() {
  try {
    const app2 = document.getElementById("vue-app")?.__vue_app__;
    if (!app2) return null;
    // 优先 globalProperties.$pinia
    const gp = app2.config?.globalProperties;
    if (gp?.$pinia?._s) return gp.$pinia;
    // 兜底：遍历 provides 找含 store map(_s) 的对象 = pinia 实例
    const provides = app2._context?.provides || {};
    for (const k of Reflect.ownKeys(provides)) {
      const v = provides[k];
      if (v && v._s instanceof Map) return v;
    }
  } catch (e) {}
  return null;
}

function getWorkflowStore() {
  const pinia = getPinia();
  if (!pinia) return null;
  try {
    const ws = pinia._s.get("workspace");
    const wf = ws?.workflow;
    if (wf && Array.isArray(wf.openWorkflows)) return wf;
    // 部分版本 workflow 是独立 store
    const direct = pinia._s.get("workflow");
    if (direct && Array.isArray(direct.openWorkflows)) return direct;
  } catch (e) {}
  return null;
}

async function closeExtraWorkflows() {
  const store = getWorkflowStore();
  if (!store) return; // 拿不到 store 就跳过
  try {
    const open = store.openWorkflows || [];
    const active = store.activeWorkflow;
    // store 层的 closeWorkflow 只收 1 个参数，直接移除标签、不弹未保存确认框
    for (const wf of [...open]) {
      if (wf === active) continue;
      try { await store.closeWorkflow(wf); } catch (e) {}
    }
  } catch (e) {}
}


// slot 菜单已由节点扩展创建；部分扩展仍以 undefined 继续创建结构菜单。
function callCanvasContextMenu(original, node, event) {
  const ContextMenu = LiteGraph.ContextMenu;
  LiteGraph.ContextMenu = function (values, options) {
    if (!Array.isArray(values)) return;
    return ContextMenu.apply(this, arguments);
  };
  try {
    return original(node, event);
  } finally {
    LiteGraph.ContextMenu = ContextMenu;
  }
}

// 锁定画布交互：禁止移动节点、连线、增删；保留 widget 点击、滚轮缩放、拖视角
function lockCanvas() {
  for (const c of sharedCanvasList()) {
    if (!c || c.__laf_locked) continue;
    c.__laf_locked = true;
    c.allow_dragnodes = false;        // 不能移动节点
    c.allow_reconnect_links = false;  // 不能改连线
    c.allow_searchbox = false;        // 双击不弹搜索建节点
    c.allow_interaction = true;       // 保留 widget 交互
    c.read_only = false;              // read_only 会连 widget 一起锁，故不开
    c.connections_width = c.connections_width || 3;
    // 新版 ComfyUI 在 pointerup 内直接调用 processContextMenu，不经过 DOM contextmenu；
    // 只在真实 widget 坐标放行，节点/画布空白的结构菜单在入口就结束。
    c.__laf_originals = c.__laf_originals || {};
    if (!("processContextMenu" in c.__laf_originals)) {
      c.__laf_originals.processContextMenu = c.processContextMenu;
    }
    const origContextMenu = c.__laf_originals.processContextMenu
      ? c.__laf_originals.processContextMenu.bind(c) : null;
    c.processContextMenu = function (node, event) {
      let onWidget = false;
      try {
        onWidget = !!event && isCanvasWidgetAtClient(event, c);
      } catch (e) {}
      if (origContextMenu && onWidget) return callCanvasContextMenu(origContextMenu, node, event);
    };
    // 屏蔽右键增删菜单
    c.getCanvasMenuOptions = () => [];
    c.getNodeMenuOptions = () => [];
    c.getExtraMenuOptions = () => [];
    // 屏蔽双击节点/画布弹出的搜索建节点
    c.processNodeDblClick = () => {};
    c.showSearchBox = () => {};
    c.showConnectionMenu = () => {};
    // 任何已发起的连线都立即丢弃（双保险）
    if ("connecting_links" in c) c.connecting_links = null;
    c.connecting_node = null;
    // 屏蔽 Delete / Backspace 删节点
    const origKey = c.processKey ? c.processKey.bind(c) : null;
    c.processKey = function (e) {
      if (e.type === "keydown" && (e.key === "Delete" || e.key === "Backspace")) {
        return; // 吞掉删除键
      }
      if (origKey) return origKey(e);
    };
  }
}

// 每个节点画布独立锁定：空白处平移或滚轮缩放不能破坏该框的节点适配。
function lockSharedViewport() {
  for (const canvas of sharedCanvasList()) {
  const el = canvas && canvas.canvas;
  if (!el) continue;
  if (el.__laf_shared_viewport) continue;
  el.__laf_shared_viewport = true;
  el.addEventListener("pointerdown", (event) => {
    if (!loadedShared) return;
    if (event.button === 0 && !isCanvasWidgetAtClient(event, canvas)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
  el.addEventListener("wheel", (event) => {
    if (!loadedShared) return;
    if (event.ctrlKey || event.metaKey) {
      event.stopImmediatePropagation();
      return;
    }
    if (!isCanvasWidgetAtClient(event, canvas)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, { passive: false, capture: true });
  }
}

// 隐藏 ComfyUI 自带的菜单栏/侧边栏/工作流标签页/任务队列/底部控件，让画布只剩节点
function hideChrome() {
  const css = `
    /* 画布容器提为全屏覆盖层，盖住一切 chrome（含 Crystools 监视器、Manager、任务队列、
       底部运行栏等浮层）。容器内的 D站画廊 DOM widget 会一起置顶，正常显示。 */
    .graph-canvas-container {
      position: fixed !important; inset: 0 !important;
      width: 100vw !important; height: 100vh !important;
      z-index: 2147483000 !important; margin: 0 !important;
    }
    .litegraph { inset: 0 !important; }
    /* 明确隐藏已知 chrome（稳定 id/class，最高优先级，防 z-index 极高的浮层）。
       #comfyui-body-top 是顶栏菜单/工作流标签页/Manager 的 Teleport 目标，隐藏它=隐藏整个顶栏。 */
    #comfyui-body-top, #comfyui-body-bottom, #comfyui-body-left, #comfyui-body-right,
    .comfyui-body-top, .comfyui-body-bottom, .comfyui-body-left, .comfyui-body-right,
    .comfy-menu, .side-tool-bar-container, .side-tool-bar-end,
    #crystools-root, .crystools-root, .crystools-monitors-root, .crystools-monitors-container,
    .comfyui-menu, .actionbar, .p-toolbar, .graph-canvas-menu,
    .comfyui-queue-button, .queue-button-group, .p-toast, .p-overlay {
      display: none !important;
      visibility: hidden !important;
      pointer-events: none !important;
    }
    /* widget 弹出层必须盖在画布覆盖层之上。combo widget（lora_name/ckpt_name 等）的下拉
       是 litegraph 的 ContextMenu，挂在 body 上、自身 z-index 只有 9999，而画布容器是
       2147483000 —— 不提上来就会藏到画布底下，表现为「点了没反应、选不了模型」。
       这里用 CSS 兜第一帧，MutationObserver 里的 promotePopup 兜后续动态挂载。 */
    .litecontextmenu, .litegraph.litecontextmenu, .litemenubar-panel,
    .p-autocomplete-overlay, .p-tooltip, .graphdialog, .comfy-modal,
    .aa-ui-popover, .aa-ui-context-menu, .aa-ui-dialog-backdrop {
      z-index: 2147483400 !important;
      visibility: visible !important;
      pointer-events: auto !important;
    }
    /* 不在这里写 display —— litegraph 自己会用内联样式开关菜单显隐，
       CSS 里 !important 写死会把「关闭菜单」也一起破坏。
       误隐藏的恢复交给 JS 的 promotePopup（它只清掉我们自己加的内联 none）。 */
    /* 长按选择进度环 */
    #laf-ring { position: fixed; width: 56px; height: 56px; margin: -28px 0 0 -28px;
      pointer-events: none; z-index: 2147483600; }
    #laf-ring circle { fill: none; stroke-width: 5; }
    #laf-ring .bg { stroke: rgba(255,255,255,.25); }
    #laf-ring .fg { stroke: #3b82f6; stroke-linecap: round;
      transform: rotate(-90deg); transform-origin: 28px 28px;
      transition: stroke-dashoffset linear; }
  `;
  const el = document.createElement("style");
  el.textContent = css;
  document.head.appendChild(el);
  isolateCanvas();
  // ComfyUI 的面板（任务队列、资源监视器、顶栏等）是异步挂载的，
  // 用 MutationObserver 持续把"画布祖先链以外的兄弟元素"隐藏，
  // 完全不依赖会变化的哈希 class 名。
  try {
    const obs = new MutationObserver(() => isolateCanvas());
    obs.observe(document.body, { childList: true, subtree: true });
  } catch (e) {}
}

// 结构化隔离：保留画布容器整棵子树（含 D站画廊等自定义节点的 DOM widget 覆盖层），
// 隐藏 ComfyUI 的 chrome（顶栏/标签页/侧边栏/底栏/任务队列/资源监视器等）。
// 关键：ComfyUI 的 chrome 组件都是 #graph-canvas-container 的【同级兄弟】（都在 #vue-app 下），
// 所以直接隐藏画布容器的所有兄弟即可，不靠猜 class。用 important 防止 Vue 重渲染覆盖。
// 弹出层白名单：这些是「节点自身要用」的浮层，不是 chrome，隐藏了会让 widget 没法操作。
// 典型受害者：combo widget（lora_name/ckpt_name 等）的下拉是 litegraph 的 ContextMenu，
// 挂在 document.body 上 —— 既会被 isolateCanvas 当成兄弟隐藏，
// 又因自身 z-index 只有 9999（画布容器是 2147483000）而藏到画布底下。两个都得治。
const POPUP_SELECTOR = [
  ".dom-widget",               // 自定义节点的 DOM widget 容器（可能直接挂在 body）
  ".lm-popover",                // LoRA Manager 的 Quick Picker／信息卡等 body 级浮层
  ".litecontextmenu",          // litegraph combo/右键菜单（模型下拉就是它）
  ".litegraph.litecontextmenu",
  ".litemenubar-panel",
  ".p-autocomplete-overlay",   // 新前端的自动完成下拉
  ".p-tooltip",
  ".graphdialog",              // litegraph 数值/文本输入弹窗（双击 widget 改值）
  ".comfy-modal",
  ".aa-ui-popover",            // Aaalice 分辨率预设等 DOM widget 的锚定弹层
  ".aa-ui-context-menu",       // Aaalice LoRA list 的 Add LoRA 等节点内部菜单
  ".aa-ui-dialog-backdrop",    // Aaalice 控件自己的对话框
].join(",");

const PROTECTED_INTERACTION_SELECTOR = [
  ".dom-widget", ".aa-control", ".aa-resolution-preset", ".aa-prompt-selector",
  ".aa-ui-popover", ".aa-ui-context-menu", ".aa-ui-dialog-backdrop",
  "input", "textarea", "select", "[contenteditable=\"true\"]",
].join(",");

function isPopupLayer(el) {
  try { return !!(el && el.matches && el.matches(POPUP_SELECTOR)); }
  catch (e) { return false; }
}

// 把弹出层提到画布容器之上，否则它在画布覆盖层底下，看不见也点不到
const POPUP_Z = "2147483400";
function promotePopup(el) {
  try {
    // 只在需要时写：MutationObserver 每次 DOM 变动都会走到这里，无条件写会白白触发样式重算
    if (el.style.getPropertyValue("z-index") !== POPUP_Z) {
      el.style.setProperty("z-index", POPUP_Z, "important");
    }
    // display:none 也可能是控件自主状态，只有带隔离标记才恢复。
    const isolated = el.__laf_isolated_display;
    if (isolated && el.style.getPropertyValue("display") === "none"
      && el.style.getPropertyPriority("display") === "important") {
      if (isolated.value) el.style.setProperty("display", isolated.value, isolated.priority);
      else el.style.removeProperty("display");
      delete el.__laf_isolated_display;
    }
  } catch (e) {}
}

// 全文档扫一遍弹出层并提权。比在 hideEl 里对每个兄弟做 querySelector 便宜得多
// （那会在每次 DOM 变动 × 每个兄弟上重复遍历子树），也能覆盖「弹出层挂在已隐藏容器里」
// 这种 hideEl 白名单救不回来的情况。
// DOM widget 的 Vue 可见性按单视口判定；共享视口下节点已移出它的可见集，
// 必须按所选节点的新坐标直接同步，否则控件仍停在旧节点位置且不可交互。
function positionSharedDomWidgets() {
  if (!loadedShared || !Array.isArray(loadedExposedIds)) return;
  const canvases = sharedCanvasList();
  const owned = new Set();
  loadedExposedIds.forEach((id, index) => {
    const c = canvases[index];
    const node = app.graph.getNodeById(Number(id));
    if (!c || !node || !Array.isArray(node.widgets)) return;
    const rect = c.canvas.getBoundingClientRect();
    for (const widget of node.widgets) {
      let el = null;
      try { el = widget.element && widget.element.closest(".dom-widget"); } catch (e) {}
      if (!el) continue;
      owned.add(el);
      const host = el.parentElement;
      if (host && host !== document.body) {
        if (host.__laf_original_style === undefined) host.__laf_original_style = host.getAttribute("style") || "";
        host.style.setProperty("position", "relative", "important");
        host.style.setProperty("z-index", POPUP_Z, "important");
      }
      const margin = Number(widget.margin || 0);
      const widgetWidth = Math.max(0, Number((widget.width ?? node.size?.[0]) || 0) - margin * 2);
      const widgetHeight = Math.max(0, Number(widget.computedHeight ?? 50) - margin * 2);
      const x = (node.pos[0] + c.ds.offset[0] + margin) * c.ds.scale + rect.left;
      const y = (node.pos[1] + c.ds.offset[1] + margin + Number(widget.y || 0)) * c.ds.scale + rect.top;
      el.style.setProperty("width", `${widgetWidth}px`, "important");
      el.style.setProperty("height", `${widgetHeight}px`, "important");
      el.style.display = "block";
      el.style.visibility = "visible";
      el.style.setProperty("left", `${x}px`, "important");
      el.style.setProperty("top", `${y}px`, "important");
      el.style.setProperty("transform", `scale(${c.ds.scale})`, "important");
      el.style.pointerEvents = "auto";
    }
  });
  for (const el of document.querySelectorAll(".dom-widget")) {
    if (!owned.has(el)) el.style.display = "none";
  }
}

function promoteAllPopups() {
  let list;
  try { list = document.querySelectorAll(POPUP_SELECTOR); }
  catch (e) { return; }
  // 不往祖先链上放开：实测 litegraph 的 ContextMenu 是 append 到 document.body
  // （见前端 api chunk 里的 `c.body.append(i)`），即画布容器的同级兄弟，
  // hideEl 的白名单已经能保住它。盲目放开祖先反而会把本该隐藏的 chrome 露出来。
  for (const el of list) promotePopup(el);
}

function hideEl(el) {
  if (!el || el.tagName === "STYLE" || el.tagName === "SCRIPT") return;
  if (el.id === "laf-ring") return;
  // widget 的下拉/输入弹窗不能隐藏，否则模型选不了
  if (isPopupLayer(el)) { promotePopup(el); return; }
  const display = el.style.getPropertyValue("display");
  const priority = el.style.getPropertyPriority("display");
  if (el.__laf_isolated_display && !(display === "none" && priority === "important")) {
    delete el.__laf_isolated_display;
  }
  if (!el.__laf_isolated_display) {
    el.__laf_isolated_display = { value: display, priority };
  }
  el.style.setProperty("display", "none", "important");
}

// 直接对“真实解析到的”画布容器元素套全屏覆盖样式（不靠猜 id/class 选择器，
// 这是之前 CSS 始终不生效的根因：容器是 #graph-canvas-container(id)，而 CSS 写的是 .类）。
function promoteCanvas(container) {
  if (!container) return;
  const s = container.style;
  s.setProperty("position", "fixed", "important");
  s.setProperty("inset", "0", "important");
  s.setProperty("left", "0", "important");
  s.setProperty("top", "0", "important");
  s.setProperty("width", "100vw", "important");
  s.setProperty("height", "100vh", "important");
  s.setProperty("margin", "0", "important");
  s.setProperty("z-index", "2147483000", "important");
}

function isolateCanvas() {
  const canvas =
    document.getElementById("graph-canvas") ||
    document.querySelector("canvas.litegraph") ||
    document.querySelector("canvas");
  if (!canvas) return;
  const container =
    canvas.closest(".graph-canvas-container") ||
    document.getElementById("graph-canvas-container") ||
    canvas.parentElement ||
    canvas;
  promoteCanvas(container);
  // 沿祖先链：每一层都隐藏"不含画布"的兄弟（chrome 都在这些兄弟里）。
  // 含画布的分支保留，使画布容器整棵子树（含 DOM widget）完整显示。
  let node = container;
  while (node && node.parentElement && node !== document.body) {
    const parent = node.parentElement;
    for (const sib of Array.from(parent.children)) {
      if (sib === node) continue;
      if (sib.contains(canvas)) continue; // 别误伤画布所在分支
      hideEl(sib);
    }
    node = parent;
  }
  // 隔离完再把 widget 弹出层放开并提到画布之上（顺序要在后面，否则又被上面这轮隐藏掉）
  promoteAllPopups();
}

// ===== 长按选择整个节点 =====
const PRESS_MS = 650;       // 长按时长
const MOVE_TOL = 6;         // 超过该位移视为拖视角，取消选择
const selectedIds = new Set();
let ring = null, pressTimer = null, pressNode = null, pressStart = null;
let selectEnabled = false;  // 仅编辑页（全量选节点模式）启用长按选择；对话页关闭

function makeRing() {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.id = "laf-ring";
  svg.setAttribute("viewBox", "0 0 56 56");
  const r = 24, C = 2 * Math.PI * r;
  const bg = document.createElementNS(NS, "circle");
  bg.setAttribute("class", "bg"); bg.setAttribute("cx", "28"); bg.setAttribute("cy", "28"); bg.setAttribute("r", r);
  const fg = document.createElementNS(NS, "circle");
  fg.setAttribute("class", "fg"); fg.setAttribute("cx", "28"); fg.setAttribute("cy", "28"); fg.setAttribute("r", r);
  fg.setAttribute("stroke-dasharray", String(C));
  fg.setAttribute("stroke-dashoffset", String(C));
  svg.appendChild(bg); svg.appendChild(fg);
  svg._fg = fg; svg._C = C;
  document.body.appendChild(svg);
  return svg;
}

function showRing(x, y) {
  if (!ring) ring = makeRing();
  ring.style.left = x + "px";
  ring.style.top = y + "px";
  ring.style.display = "block";
  const fg = ring._fg, C = ring._C;
  fg.style.transition = "none";
  fg.setAttribute("stroke-dashoffset", String(C));
  // 强制重排后再启动动画 → 进度环平滑填满
  void ring.getBoundingClientRect();
  fg.style.transition = `stroke-dashoffset ${PRESS_MS}ms linear`;
  fg.setAttribute("stroke-dashoffset", "0");
}

function hideRing() {
  if (ring) ring.style.display = "none";
}

function highlight(node, on) {
  if (on) {
    if (node.__laf_orig === undefined) node.__laf_orig = { c: node.color, b: node.bgcolor };
    node.color = "#1d4ed8";
    node.bgcolor = "#1e3a8a";
  } else if (node.__laf_orig) {
    node.color = node.__laf_orig.c;
    node.bgcolor = node.__laf_orig.b;
    delete node.__laf_orig;
  }
  app.graph.setDirtyCanvas(true, true);
}

function cancelPress() {
  if (pressTimer) { clearTimeout(pressTimer); pressTimer = null; }
  pressNode = null; pressStart = null;
  hideRing();
}

function commitSelect() {
  hideRing();
  const n = pressNode;
  pressTimer = null; pressNode = null; pressStart = null;
  if (!n) return;
  if (selectedIds.has(n.id)) return; // 已选过
  selectedIds.add(n.id);
  highlight(n, true);
  toParent("node_selected", { id: n.id, title: n.title || n.type || String(n.id), type: n.type || "" });
}

function canvasAtEvent(event) {
  const target = event && event.target;
  if (target && target.__laf_canvas_instance) return target.__laf_canvas_instance;
  return sharedCanvasList().find((canvas) => canvas && canvas.canvas === target) || app.canvas;
}

// 把客户端坐标换算到事件所在画布的图坐标
function clientToGraph(clientX, clientY, canvas = app.canvas) {
  const c = canvas;
  if (!c || !c.canvas) return null;
  const rect = c.canvas.getBoundingClientRect();
  const ds = c.ds || {};
  const scale = ds.scale || 1;
  const off = ds.offset || [0, 0];
  return [(clientX - rect.left) / scale - off[0], (clientY - rect.top) / scale - off[1]];
}

// 命中测试找到节点
function nodeAtClient(clientX, clientY, canvas = app.canvas) {
  const g = clientToGraph(clientX, clientY, canvas);
  if (!g) return null;
  return app.graph.getNodeOnPos ? app.graph.getNodeOnPos(g[0], g[1], app.graph._nodes) : null;
}

// 命中测试是否点在某个组的标题栏（拖标题会移动整组节点，需禁止）
function onGroupTitle(clientX, clientY, canvas = app.canvas) {
  const g = clientToGraph(clientX, clientY, canvas);
  if (!g) return false;
  const groups = (app.graph && app.graph._groups) || [];
  const fontSize = 24; // litegraph 组标题默认高度量级
  for (const grp of groups) {
    const b = grp._bounding || grp.bounding;
    if (!b) continue;
    const titleH = (grp.titleHeight || fontSize) + 4;
    // 标题栏 = 组顶部一条；点在组范围内且落在标题高度内即判定为标题拖拽
    if (g[0] >= b[0] && g[0] <= b[0] + b[2] && g[1] >= b[1] && g[1] <= b[1] + titleH) {
      return true;
    }
  }
  return false;
}

// 是否点在某节点的输入/输出槽上（用于阻止拖拽改连线，但放行 widget）
function isOnSlot(node, clientX, clientY, canvas = app.canvas) {
  if (!node || !node.getSlotInPosition) return false;
  const g = clientToGraph(clientX, clientY, canvas);
  if (!g) return false;
  try {
    return !!node.getSlotInPosition(g[0], g[1]);
  } catch (e) {
    return false;
  }
}

// 画布内绘制的 widget 也把事件目标报成 canvas，必须按坐标命中真实 widget；
// 否则 rgthree 的 LoRA 行菜单会和节点结构菜单一起被吞掉。
function isCanvasWidgetAtClient(event, canvas = canvasAtEvent(event)) {
  const node = nodeAtClient(event.clientX, event.clientY, canvas);
  if (!node || typeof node.getWidgetOnPos !== "function") return false;
  const g = clientToGraph(event.clientX, event.clientY, canvas);
  if (!g) return false;
  try {
    return !!node.getWidgetOnPos(g[0], g[1], true);
  } catch (e) {
    return false;
  }
}

// 只拦截画布/节点空白的结构右键与中键；DOM widget 和画布内 widget 菜单放行。
function shouldBlockCanvasButton(event, canvas) {
  if (!canvas || !event || (event.button !== 2 && event.button !== 1)) return false;
  const target = event.target;
  if (target !== canvas) {
    if (!target || typeof target.closest !== "function") return false;
    if (target.closest(PROTECTED_INTERACTION_SELECTOR)) return false;
    return false;
  }
  return event.button === 1 || !isCanvasWidgetAtClient(event);
}

// 画布内 widget 的右键动作在 pointerdown 已处理；随后的 contextmenu 只属于
// LiteGraph 结构菜单，必须拦住，否则 easy-use 等扩展会同时尝试创建结构菜单。
function shouldBlockContextMenu(event, canvas) {
  return !!canvas && !!event && event.target === canvas;
}

let guardsInstalled = false;
function installGlobalGuards() {
  if (guardsInstalled) return;
  guardsInstalled = true;
  const swallow = (e) => { e.preventDefault(); e.stopImmediatePropagation(); };
  const guard = (e) => {
    const canvas = canvasAtEvent(e);
    const blocked = e.type === "contextmenu" ? shouldBlockContextMenu(e, canvas && canvas.canvas) : shouldBlockCanvasButton(e, canvas && canvas.canvas);
    if (blocked) swallow(e);
  };
  document.addEventListener("contextmenu", guard, true);
  document.addEventListener("auxclick", guard, true);
  document.addEventListener("pointerdown", guard, true);
  document.addEventListener("mousedown", guard, true);
  document.addEventListener("pointerup", guard, true);
}

function bindLongPress() {
  installGlobalGuards();
  const el = app.canvas && app.canvas.canvas;
  if (!el || el.__laf_bound) return;
  el.__laf_bound = true;

  // 全部用「捕获阶段」处理：litegraph 自己的 pointerdown 在冒泡阶段会 stopImmediatePropagation，
  // 放冒泡阶段我们的选择逻辑永远收不到事件 → 长按选不中。捕获阶段先于 litegraph 执行。
  el.addEventListener(
    "pointerdown",
    (e) => {
      if (e.button === 2 || e.button === 1) {
        if (shouldBlockCanvasButton(e, el)) { e.preventDefault(); e.stopImmediatePropagation(); }
        return;
      }
      if (e.button !== 0) return;
      // 点在组标题栏 → 阻止拖动整组节点（会弄乱工作流）
      if (onGroupTitle(e.clientX, e.clientY)) { e.preventDefault(); e.stopImmediatePropagation(); return; }
      const node = nodeAtClient(e.clientX, e.clientY);
      if (node && isOnSlot(node, e.clientX, e.clientY)) {
        // 点在连线槽上 → 阻止 litegraph 发起连线（widget 不在槽上，照常可点）
        e.preventDefault(); e.stopImmediatePropagation(); return;
      }
      if (!node) return;            // 空白处：放行，litegraph 处理平移
      if (!selectEnabled) return;   // 对话页禁用长按选择（无进度环）
      pressNode = node;
      pressStart = { x: e.clientX, y: e.clientY };
      showRing(e.clientX, e.clientY);
      pressTimer = setTimeout(commitSelect, PRESS_MS);
    },
    true,
  );
  el.addEventListener(
    "pointermove",
    (e) => {
      if (!pressStart) return;
      const dx = e.clientX - pressStart.x, dy = e.clientY - pressStart.y;
      if (Math.hypot(dx, dy) > MOVE_TOL) cancelPress(); // 拖动 = 平移视角，取消选择
    },
    true,
  );
  window.addEventListener("pointerup", cancelPress, true);
  window.addEventListener("pointercancel", cancelPress, true);
}

// ===== 清除 ComfyUI 持久化会话，防止之前打开的大工作流在 iframe 加载时恢复 =====
async function clearComfyStorage() {
  try {
    // ① localStorage：清理工作流/画布状态的持久化缓存（不碰模型路径/设置/偏好）
    for (const key of Object.keys(localStorage)) {
      const lower = key.toLowerCase();
      if (lower.includes("workflow") || lower.includes("workspace")
        || key.startsWith("pinia-") || key.startsWith("localforage/")) {
        localStorage.removeItem(key);
      }
    }
    // ② sessionStorage：清理当前 tab 内的工作流快照
    try {
      const keys = [];
      for (let i = 0; i < sessionStorage.length; i++) {
        keys.push(sessionStorage.key(i));
      }
      for (const key of keys) {
        if (key) {
          const lower = key.toLowerCase();
          if (lower.includes("workflow") || lower.includes("workspace")) {
            sessionStorage.removeItem(key);
          }
        }
      }
    } catch (e) { /* sessionStorage 不可用 */ }
    // ③ IndexedDB：ComfyUI 新前端（Lit + Pinia + localforage/idb-keyval）会把工作流状态写入
    // IndexedDB，执行流程后（如用 Krea2 生图）写入更完整的运行态数据。必须清理掉，
    // 否则 localStorage 清空后 ComfyUI 仍从 IndexedDB 恢复出完整工作流。
    // 现在等删除完成再继续，避免 ComfyUI 初始化恢复流程与删除竞态。
    await _clearComfyIndexedDB();
  } catch (e) { /* 清理失败不阻断 */ }
}

function _clearComfyIndexedDB() {
  return new Promise((resolve) => {
    try {
      const request = indexedDB.databases ? indexedDB.databases() : null;
      if (request && typeof request.then === "function") {
        request.then((dbs) => {
          const jobs = [];
          for (const db of dbs) {
            if (!db.name) continue;
            const lower = db.name.toLowerCase();
            if (lower.includes("workflow") || lower.includes("workspace")
              || lower.includes("comfy") || lower.includes("localforage")
              || lower.includes("keyval")) {
              jobs.push(new Promise((res) => {
                try {
                  const del = indexedDB.deleteDatabase(db.name);
                  del.onsuccess = del.onerror = del.onblocked = () => res();
                } catch (e) { res(); }
              }));
            }
          }
          Promise.all(jobs).then(() => resolve());
        }).catch(() => resolve());
      } else {
        resolve();
      }
    } catch (e) { resolve(); }
  });
}

let watchdog = null;
let soloNode = null;       // 单节点模式下当前展示的节点
let resizeHooked = false;  // 是否已挂 resize 重新贴合
let loadedWorkflow = null; // 本 iframe 的拓扑真源；捕获前用于抵御会话恢复/其他画布污染
let loadedExposedIds = [];
let loadedShared = false;

let applyLoadRunning = false;
async function waitForCanvasStore() {
  // ComfyUI 在 app.setup() 返回后才写 canvasStore.canvas 和 window.app；提前载图会触发 getCanvas: canvas is null。
  while (window.app !== app) await new Promise((resolve) => setTimeout(resolve, 16));
}
async function applyLoad(workflow, exposedIds, shared = false) {
  // 防重入：watchdog 每 500ms 检查一次，若签名不一致会再次触发 applyLoad；而 loadGraphData
  // 已被互斥锁串行，多个 applyLoad 并发只会排队堆积同一次载图。已有载入在跑时直接跳过本次。
  if (applyLoadRunning) return;
  applyLoadRunning = true;
  try {
  await waitForCanvasStore();
  loadedWorkflow = workflow;
  loadedExposedIds = Array.isArray(exposedIds) ? [...exposedIds] : [];
  loadedShared = shared === true;
  // ② 载入目标工作流前再次清掉可能被恢复的残留——ComfyUI 部分插件在 graph.clear 后仍可能写回
  await clearComfyStorage();
  try { destroySharedCanvases(); } catch (e) {}
  try { app.graph.clear(); } catch (e) {}
  selectedIds.clear();
  // 载图：某些扩展(reroute 等)可能在 loadGraphData 内部抛/挂起，加超时兜底，
  // 避免整个 load 处理永不返回（父页面会一直等到 30s 超时）。graphToPrompt 只需图载入即可。
  const loadOnce = async () => {
    try { await app.loadGraphData(workflow, true, false); }
    catch (e) { await app.loadGraphData(workflow); }
  };
  try {
    await Promise.race([
      loadOnce(),
      new Promise((_, rej) => setTimeout(() => rej(new Error("loadGraphData timeout")), 12000)),
    ]);
  } catch (e) {
    console.error("[laf_lock] loadGraphData failed/timeout:", e);
  }
  // 以下均为外观/锁定处理，任一步抛错都不能影响 loaded 回传与后续 graphToPrompt
  // 完整拓扑模式不得 keepOnly：上游/下游节点与连线是原生 graphToPrompt 的必需输入。
  try {
    if (shared) arrangeSelectedNodes(exposedIds);
    else keepOnly(exposedIds);
  } catch (e) {}
  // exposedIds 为空=编辑页全量选节点模式→启用长按选择；提取/共享模式均禁用。
  selectEnabled = !(exposedIds && exposedIds.length);
  try { lockCanvas(); } catch (e) {}
  try { bindLongPress(); } catch (e) {}
  if (shared) lockSharedViewport();
  // 宽画布一次渲染多个节点视口；父页面用同一 iframe 的裁剪矩形呈现独立节点框。
  if (shared) {
    soloNode = null;
    const fitShared = () => {
      if (loadedShared) arrangeSelectedNodes(loadedExposedIds);
    };
    try { fitShared(); } catch (e) {}
    for (const ms of [120, 350, 700, 1200]) setTimeout(fitShared, ms);
    if (!resizeHooked) {
      resizeHooked = true;
      window.addEventListener("resize", () => setTimeout(fitShared, 50));
    }
  } else if (exposedIds && exposedIds.length === 1) {
    const n = app.graph.getNodeById(Number(exposedIds[0]));
    if (n) {
      soloNode = n;
      // DOM widget（如 D站画廊图片网格）是异步渲染的，节点高度会在渲染后变化。
      // 多次延迟重测并回传真实尺寸，确保父页面 iframe 比例最终对齐节点。
      try { measureAndReport(n); } catch (e) {}
      for (const ms of [150, 400, 800, 1500]) {
        setTimeout(() => { if (soloNode === n) { try { measureAndReport(n); } catch (e) {} } }, ms);
      }
      // iframe 尺寸被父页面按比例调整后会触发 resize，需重新贴合
      if (!resizeHooked) {
        resizeHooked = true;
        window.addEventListener("resize", () => {
          if (soloNode) setTimeout(() => fitNode(soloNode), 50);
        });
      }
    }
  } else {
    soloNode = null;
    // 首次打开时 iframe 刚插入 DOM，画布 getBoundingClientRect 可能还是 0/旧值，
    // 此时 fitAll 会按错误尺寸缩放 → 节点比例崩坏、视图错位（无法拖动）。
    // 立即 fit 一次，再延迟多次重试，等布局稳定后以正确尺寸重新贴合。
    try { fitAll(); } catch (e) {}
    for (const ms of [120, 350, 700, 1200]) {
      setTimeout(() => { if (!soloNode) { try { fitAll(); } catch (e) {} } }, ms);
    }
    // iframe 尺寸变化（父页面布局完成 / 窗口缩放）后重新贴合
    if (!resizeHooked) {
      resizeHooked = true;
      window.addEventListener("resize", () => {
        if (!soloNode) setTimeout(() => { try { fitAll(); } catch (e) {} }, 50);
      });
    }
  }
  // 关掉 loadGraphData 新建的多余 "Unsaved Workflow" 标签，只留当前；再隔离一次 chrome
  try { await closeExtraWorkflows(); } catch (e) {}
  try { isolateCanvas(); } catch (e) {}
  } finally {
    applyLoadRunning = false;
  }
}

// 测量单节点真实尺寸（含 DOM widget 撑开后的高度），重新贴合并回传给父页面
function measureAndReport(n) {
  if (!n) return;
  fitNode(n);
  const w = (n.size && n.size[0]) || 200;
  const h = ((n.size && n.size[1]) || 100) + 30; // +标题高度
  toParent("node_size", { id: n.id, w, h });
}

// 把视图精确对准单个节点，使其铺满画布（留少量边距）
function fitNode(n) {
  const c = app.canvas;
  if (!c || !c.ds || !c.canvas) return;
  const pad = 12;
  // 用 CSS 像素（getBoundingClientRect），不要用 canvas.width/height（含 devicePixelRatio
  // 倍率，Windows 125% 缩放下会偏大 → 节点放太大显示不全）
  const rect = c.canvas.getBoundingClientRect();
  const cw = rect.width || c.canvas.clientWidth || c.canvas.width;
  const ch = rect.height || c.canvas.clientHeight || c.canvas.height;
  const nw = (n.size && n.size[0]) || 200;
  const nh = ((n.size && n.size[1]) || 100) + 30; // 含标题
  const nx = n.pos ? n.pos[0] : 0;
  const ny = (n.pos ? n.pos[1] : 0) - 30;          // 标题在 pos 上方
  const scale = Math.min((cw - pad * 2) / nw, (ch - pad * 2) / nh);
  try {
    c.ds.scale = scale;
    // 让节点居中
    c.ds.offset[0] = (cw / scale - nw) / 2 - nx;
    c.ds.offset[1] = (ch / scale - nh) / 2 - ny;
    c.setDirty(true, true);
  } catch (e) {}
}

// 计算全图节点包围盒（版本无关）：ComfyUI 新版 graph.getBounding 可能不存在，
// 且 node.pos / node.size 可能是数组或 {0,1} 对象，统一用 [0]/[1] 属性访问。
// 返回 [minX, minY, maxX, maxY]；无节点或数值非法返回 null。
function graphBounds(onlyIds) {
  let nodes = app.graph && app.graph._nodes ? app.graph._nodes : [];
  if (Array.isArray(onlyIds) && onlyIds.length) {
    const keep = new Set(onlyIds.map(String));
    nodes = nodes.filter((n) => keep.has(String(n.id)));
  }
  if (nodes.length === 0) return null;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const n of nodes) {
    const x = Number(n.pos ? n.pos[0] : 0);
    const y = Number(n.pos ? n.pos[1] : 0);
    const w = Number(n.size ? n.size[0] : 200) || 200;
    const h = Number(n.size ? n.size[1] : 100) || 100;
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    minX = Math.min(minX, x);
    minY = Math.min(minY, y - 30); // 标题在 pos 上方，与 fitNode 对齐
    maxX = Math.max(maxX, x + w);
    maxY = Math.max(maxY, y + h);
  }
  if (!Number.isFinite(minX) || !Number.isFinite(maxX)) return null;
  return [minX, minY, maxX, maxY];
}

// 手动把整图收进视野（版本无关）：按 fitNode 同款公式设置 ds.scale / ds.offset 居中。
// 不依赖 c.fitViewToContent / graph.getBounding（ComfyUI v0.31 实测没有）。
function fitGraphToView(onlyIds) {
  const c = app.canvas;
  if (!c || !c.ds || !c.canvas || !app.graph) return false;
  const rect = c.canvas.getBoundingClientRect();
  const cw = rect.width || c.canvas.clientWidth || c.canvas.width;
  const ch = rect.height || c.canvas.clientHeight || c.canvas.height;
  if ((cw || 0) < 50 || (ch || 0) < 50) return false; // 布局未稳定，下一轮延迟再 fit
  const b = graphBounds(onlyIds);
  if (!b || b.length < 4) return false;
  const minX = b[0], minY = b[1], maxX = b[2], maxY = b[3];
  const gw = Math.max(1, maxX - minX);
  const gh = Math.max(1, maxY - minY);
  const pad = 20;
  const scale = Math.min((cw - pad * 2) / gw, (ch - pad * 2) / gh);
  if (!Number.isFinite(scale) || scale <= 0) return false;
  try {
    c.ds.scale = scale;
    c.ds.offset[0] = (cw / scale - gw) / 2 - minX;
    c.ds.offset[1] = (ch / scale - gh) / 2 - minY;
    c.setDirty(true, true);
    return true;
  } catch (e) {
    return false;
  }
}

// 缩放/平移使所有节点恰好可见
function fitAll(onlyIds) {
  const c = app.canvas;
  if (!c) return;
  // 画布尺寸未稳定（首次插入 DOM，rect 还是 0/极小）时不 fit，避免按错误尺寸缩放导致比例崩坏。
  if (c.canvas) {
    const rect = c.canvas.getBoundingClientRect();
    if ((rect.width || 0) < 50 || (rect.height || 0) < 50) return;
  }
  // 手动居中优先（版本无关、可验证）；失败再尝试原生 fitToBounds，最后只重绘兜底。
  if (fitGraphToView(onlyIds)) return;
  try {
    const b = graphBounds(onlyIds);
    if (b && c.ds && typeof c.ds.fitToBounds === "function") {
      // ds.fitToBounds 收 [x, y, width, height]
      c.ds.fitToBounds([b[0], b[1], Math.max(1, b[2] - b[0]), Math.max(1, b[3] - b[1])], { animate: false });
      return;
    }
    if (!onlyIds && typeof c.fitViewToContent === "function") { c.fitViewToContent(); return; }
  } catch (e) {}
  c.setDirty(true, true);
}

// 工作流内容签名：节点 id+类型 的有序串，用于判断当前画布是否就是我们指定的工作流。
// 比单纯比节点数更可靠（两个工作流节点数相同也能区分）。
function sigFromWorkflow(workflow, exposedIds, shared = false) {
  if (!workflow || !Array.isArray(workflow.nodes)) return "";
  let nodes = workflow.nodes;
  if (!shared && exposedIds && exposedIds.length) {
    const keep = new Set(exposedIds.map(String));
    nodes = nodes.filter((n) => keep.has(String(n.id)));
  }
  return nodes
    .map((n) => `${n.id}:${n.type || n.class_type || ""}`)
    .sort()
    .join("|");
}

function sigFromGraph() {
  const ns = app.graph && app.graph._nodes ? app.graph._nodes : [];
  return ns
    .map((n) => `${n.id}:${n.type || n.comfyClass || ""}`)
    .sort()
    .join("|");
}

function startWatchdog(workflow, exposedIds, shared = false) {
  if (watchdog) { clearInterval(watchdog); watchdog = null; }
  const targetSig = sigFromWorkflow(workflow, exposedIds, shared);
  if (!targetSig) return; // 无法生成签名则不守护
  let tries = 0;
  watchdog = setInterval(async () => {
    tries++;
    // 用户正在改 widget（下拉菜单/输入弹窗开着）→ 这一轮不重载。
    // 守护窗口有 8 秒，期间 applyLoad 会 graph.clear() 重载整图，
    // 正在选的模型会被连带丢掉 —— 表现为「选了没生效」。
    if (document.querySelector(POPUP_SELECTOR)) return;
    // 当前画布内容与目标工作流不一致 → 被 ComfyUI 会话恢复覆盖了 → 重新载入
    if (sigFromGraph() !== targetSig) {
      await applyLoad(workflow, exposedIds, shared);
    }
    // 守护窗口 ~30s（原 8s）：ComfyUI 的会话恢复来自同源 localStorage/IndexedDB，
    // 而兄弟 iframe（同卡其它节点、同页其它卡）也在往同一份存储写它们裁剪后的单节点图，
    // 恢复动作可能迟到 8s 之后才发生 —— 8s 窗口一过就被"先对后错"漏掉，
    // 表现为「节点 3 的框里是节点 2」。父页面另有 id 级复检兜底（workflowNodeGuard），
    // 这里延长窗口做第二道防线。
    if (tries >= 60) { clearInterval(watchdog); watchdog = null; }
  }, 500);
}

if (LOCK) {
  app.registerExtension({
    name: "LocalAIFrontend.Lock",
    async setup() {
      boot("setup:start");
      // ① 在 ComfyUI 初始化前先清掉上回会话残留的工作流，从源头消灭会话恢复覆盖
      installLoadGraphLock();
      installPersistenceBlocker();   // 先堵写，再清存量（否则清完又被自己写回去）
      boot("persist:blocked");
      boot("storage:clearing");
      await clearComfyStorage();
      boot("storage:cleared");
      hideChrome();
      installGlobalGuards();
      boot("guards:installed");
      // 收父窗口消息
      window.addEventListener("message", async (ev) => {
        const d = ev.data;
        if (!d || d.target !== "laf_lock") return;
        if (d.type === "ping_ready") {
          // 父页面没收到 ready（极少数竞态）→ 主动补回一次
          toParent("ready", {});
          return;
        }
        if (d.type === "request_shared_layout") {
          if (loadedShared) arrangeSelectedNodes(loadedExposedIds);
          return;
        }
        if (d.type === "load") {
          // payload: { workflow, exposedIds, shared }；shared=true 保留完整拓扑并同屏展示所选节点。
          // 大图载入可能在某扩展里抛异常，必须兜底——无论成败都回 loaded，否则父页面死等超时。
          const shared = d.payload.shared === true;
          try {
            await applyLoad(d.payload.workflow, d.payload.exposedIds, shared);
          } catch (e) {
            console.error("[laf_lock] applyLoad error:", e);
          }
          try { startWatchdog(d.payload.workflow, d.payload.exposedIds, shared); } catch (e) { /* ignore */ }
          toParent("loaded", { ok: true });
        } else if (d.type === "deselect") {
          // payload: { id } —— 从右侧列表移除某节点选择
          const n = app.graph.getNodeById(Number(d.payload.id));
          if (n) highlight(n, false);
          selectedIds.delete(Number(d.payload.id));
          selectedIds.delete(String(d.payload.id));
        } else if (d.type === "reselect") {
          // payload: { id } —— 重新进入画布时恢复已选节点高亮，并回传真实标题
          const n = app.graph.getNodeById(Number(d.payload.id));
          if (n) {
            selectedIds.add(n.id);
            highlight(n, true);
            toParent("node_title", { id: n.id, title: n.title || n.type || String(n.id) });
          }
        } else if (d.type === "request_graph") {
          toParent("graph", { workflow: serialize() });
        } else if (d.type === "request_api_prompt") {
          // 用 ComfyUI 自带的 graphToPrompt() 生成 API 格式（与原生“运行”完全一致，
          // 正确处理 bypass/reroute/widget 顺序/seed 控件/自定义节点 JS 映射，避免自写转换器出错被 /prompt 拒绝）
          try {
            const expected = sigFromWorkflow(loadedWorkflow, loadedExposedIds, loadedShared);
            if (expected && sigFromGraph() !== expected) {
              await applyLoad(loadedWorkflow, loadedExposedIds, loadedShared);
            }
            if (expected && sigFromGraph() !== expected) {
              throw new Error("工作流画布拓扑不完整");
            }
            // 等一拍让自定义节点 JS（如 D站画廊）重建隐藏 widget（selection_data）后再序列化。
            // 注意：隐藏 iframe 在屏幕外，requestAnimationFrame 会被浏览器冻结 → 不能用它等待，
            // 否则永远不返回、api_prompt 永不回传。用 setTimeout（后台 iframe 仍会触发）。
            await new Promise((r) => setTimeout(r, 400));
            const p = await app.graphToPrompt();
            toParent("api_prompt", { output: p.output, workflow: serialize(), ok: true });
          } catch (e) {
            toParent("api_prompt", { ok: false, error: String(e && e.message || e), workflow: serialize() });
          }
        } else if (d.type === "request_node") {
          // payload: { nodeId } —— 单节点卡：回传该节点的最新参数，供父页面合并进完整工作流
          const g = serialize();
          let node = null;
          if (g && Array.isArray(g.nodes)) {
            node = g.nodes.find((n) => String(n.id) === String(d.payload.nodeId)) || null;
          }
          toParent("node_values", { nodeId: d.payload.nodeId, node });
        } else if (d.type === "request_focus") {
          // payload: { nodeId } —— 多节点共享单页面：把视口对准指定节点（每张 NodeCard 取景），
          // 并回传真实尺寸（node_size）供父页面把该卡片框自适应成节点比例。
          const n = app.graph.getNodeById(Number(d.payload.nodeId));
          if (n) {
            soloNode = n; // 后续 resize 也保持对准该节点（切卡后由新 request_focus 更新）
            // 取消所有节点选中态——fitNode 后默认选中会显示蓝框干扰截图视觉
            try {
              if (app.canvas && typeof app.canvas.deselectNode === "function") {
                for (const nn of (app.graph._nodes || [])) app.canvas.deselectNode(nn);
              }
            } catch (e) {}
            try { fitNode(n); } catch (e) {}
            try { measureAndReport(n); } catch (e) {}
            // DOM widget（如画廊图片网格）异步渲染撑高节点 → 延迟重测贴合
            for (const ms of [150, 400, 800]) {
              setTimeout(() => { if (soloNode === n) { try { fitNode(n); } catch (e) {} } }, ms);
            }
          } else {
            toParent("node_size", { id: d.payload.nodeId, w: 200, h: 120 });
          }
        } else if (d.type === "request_thumb") {
          // payload: { nodeId } —— 在 ComfyUI 内部对当前画布截图并回传 dataURL
          // （父页面跨域时无法直接访问 iframe.contentWindow.app.canvas —— 让同源的 ComfyUI 自己做）
          try {
            // 截图前再 deselect 一次（fitNode 触发后可能又被高亮）
            try {
              if (app.canvas && typeof app.canvas.deselectNode === "function") {
                for (const nn of (app.graph._nodes || [])) app.canvas.deselectNode(nn);
              }
            } catch (e) {}
            const c = app && app.canvas && app.canvas.canvas;
            if (c && c.width > 0 && c.height > 0) {
              const dataUrl = c.toDataURL("image/png");
              toParent("thumb", { nodeId: d.payload.nodeId, dataUrl });
            } else {
              toParent("thumb", { nodeId: d.payload.nodeId, dataUrl: "" });
            }
          } catch (e) {
            toParent("thumb", { nodeId: d.payload.nodeId, dataUrl: "" });
          }
        } else if (d.type === "set_widget") {
          // payload: { nodeId, widgetName, value } —— AI 生成提示词注入
          const n = app.graph.getNodeById(Number(d.payload.nodeId));
          if (n && n.widgets) {
            const w = n.widgets.find((w) => w.name === d.payload.widgetName);
            if (w) {
              w.value = d.payload.value;
              app.graph.setDirtyCanvas(true, true);
            }
          }
          toParent("widget_set", { ok: !!n });
        } else if (d.type === "request_node_schema") {
          // payload: { nodeIds, includeNeighbors } —— 回传每个节点的输入口结构与可填 widget；
          // includeNeighbors 时附带直接上/下游邻居，供 AI 改左侧接线内容（改上游 widget）
          toParent("node_schema", { nodes: collectNodeSchema(d.payload.nodeIds, d.payload.includeNeighbors) });
        } else if (d.type === "apply_ops") {
          // payload: { ops:[{node_id,input,action,value,image_name}] } —— 按 AI 计划改画布
          const results = applyOps(d.payload.ops || []);
          app.graph.setDirtyCanvas(true, true);
          toParent("ops_applied", { results });
        }
      });
      boot("listener:attached");
      // 锁一次，载图后还会再锁
      lockCanvas();
      boot("canvas:locked");
      toParent("ready", {});
    },
    async nodeCreated() {
      // 任何时刻新建节点后都重新上锁（防止内部逻辑解锁）
      lockCanvas();
    },
  });
}

// 载入工作流：兼容两种格式。
// - UI 格式(有 nodes 数组)：走 app.loadGraphData；
// - API prompt 格式({id:{class_type,inputs}})：AI 搭建/骨架输出的是这种。不同 ComfyUI 版本载入
//   API 格式的入口不一(app.loadApiJson / workflowService.loadApiJson / loadGraphData 自动识别都可能)，
//   逐个尝试；全都没有则用 LiteGraph 手动反建节点+连线，不依赖任何版本特定方法。
function isApiPromptFormat(wf) {
  return wf && typeof wf === "object" && !Array.isArray(wf.nodes)
    && Object.values(wf).some((v) => v && typeof v === "object" && "class_type" in v);
}

// 用 LiteGraph 直接把 API prompt 反建成画布节点（版本无关兜底）。
function buildGraphFromApiPrompt(apiPrompt) {
  const LG = window.LiteGraph;
  if (!LG || typeof LG.createNode !== "function") {
    console.error("[laf] LiteGraph 不可用，无法手动反建 API 图");
    return;
  }
  app.graph.clear();
  const idMap = {};   // apiId -> LGraphNode
  // 先建所有节点并填 widget 值
  for (const [aid, def] of Object.entries(apiPrompt)) {
    if (!def || !def.class_type) continue;
    const node = LG.createNode(def.class_type);
    if (!node) { console.warn("[laf] 未知节点类型:", def.class_type); continue; }
    app.graph.add(node);
    idMap[aid] = node;
    // 铺开一点，避免全叠在原点
    const i = Object.keys(idMap).length;
    node.pos = [80 + (i % 6) * 240, 80 + Math.floor(i / 6) * 200];
    // 填 widget 字面值（非连线的 inputs）
    const inputs = def.inputs || {};
    for (const [name, val] of Object.entries(inputs)) {
      if (Array.isArray(val) && val.length === 2) continue; // 连线，稍后接
      const w = (node.widgets || []).find((w) => w.name === name);
      if (w) { try { w.value = val; } catch (e) {} }
    }
  }
  // 再接线：inputs 里 [上游apiId, 输出序号] → connect
  for (const [aid, def] of Object.entries(apiPrompt)) {
    const node = idMap[aid];
    if (!node) continue;
    const inputs = def.inputs || {};
    for (const [name, val] of Object.entries(inputs)) {
      if (!(Array.isArray(val) && val.length === 2)) continue;
      const up = idMap[String(val[0])];
      if (!up) continue;
      const inSlot = (node.inputs || []).findIndex((s) => s.name === name);
      if (inSlot < 0) continue;
      try { up.connect(Number(val[1]) || 0, node, inSlot); } catch (e) {}
    }
  }
  app.graph.setDirtyCanvas(true, true);
}

function graphNodeCount() {
  try { return (app.graph && app.graph._nodes ? app.graph._nodes.length : 0); } catch (e) { return 0; }
}

async function loadAnyFormat(workflow) {
  if (isApiPromptFormat(workflow)) {
    // 依次尝试原生入口（app.loadApiJson 在多数版本存在）
    try {
      if (typeof app.loadApiJson === "function") {
        await app.loadApiJson(workflow, "ai_workflow.json");
        // 某些版本 loadApiJson 会静默 no-op（不抛错但画布仍空）→ 转手动反建兜底
        if (graphNodeCount() > 0) return;
        console.warn("[laf] loadApiJson 未产出节点，转手动反建");
      }
    } catch (e) { console.warn("[laf] 原生 loadApiJson 失败，转手动反建:", e); }
    // 兜底：LiteGraph 手动反建（版本无关）
    buildGraphFromApiPrompt(workflow);
    return;
  }
  // UI 格式
  try { await app.loadGraphData(workflow, true, false); }
  catch (e) { await app.loadGraphData(workflow); }
}

// full 模式：完整功能 ComfyUI + 父页面双向同步（AI 搭工作流右侧画布）。
// 不 hideChrome、不 lockCanvas、不 installGlobalGuards —— 保留全部原生交互。
if (FULL) {
  // 是否已发生过 load：一旦父页面载入骨架/工作流，就停掉后续的"初始延迟清空"，
  // 否则初始 clear 序列(最长 1.8s)会把刚载入的骨架清掉 —— 表现为"节点先出现又消失"。
  let didLoad = false;
  app.registerExtension({
    name: "LocalAIFrontend.Full",
    async setup() {
      boot("full:setup:start");
      // ① 在 ComfyUI 初始化前先清掉上回会话残留（含 IndexedDB 中的执行后工作流）
      installLoadGraphLock();
      await clearComfyStorage();
      boot("full:storage:cleared");
      window.addEventListener("message", async (ev) => {
        const d = ev.data;
        if (!d || d.target !== "laf_lock") return;
        if (d.type === "ping_ready") {
          toParent("ready", {});
        } else if (d.type === "load") {
          didLoad = true;  // 之后不再自动清空
          // ② 载入前再清一次——ComfyUI 的初始清空序列可能在前几次 clear+close 后把旧会话重新保存
          await clearComfyStorage();
          // 载入整图（不裁剪、不锁定）；大图/扩展异常兜底，无论成败都回 loaded 防父页死等
          // 兼容 API prompt 格式（AI/骨架输出），用 loadAnyFormat 分流。
          try {
            app.graph.clear();
            await Promise.race([
              loadAnyFormat(d.payload.workflow),
              new Promise((_, rej) => setTimeout(() => rej(new Error("timeout")), 12000)),
            ]);
          } catch (e) {
            console.error("[laf_full] load error:", e);
          }
          // 画布刚刚载入了新工作流但可能停在旧滚动位置 → 延迟居中
          for (const ms of [100, 300, 700]) {
            setTimeout(() => { try { fitAll(); } catch (e) {} }, ms);
          }
          try { await closeExtraWorkflows(); } catch (e) {}  // 只留一个工作流标签，别堆叠
          toParent("loaded", { ok: true });
        } else if (d.type === "request_graph") {
          toParent("graph", { workflow: serialize() });
        } else if (d.type === "request_api_prompt") {
          // 与锁定模式一致：用 ComfyUI 自带 graphToPrompt() 生成 API 格式，处理自定义节点映射
          try {
            await new Promise((r) => setTimeout(r, 300));
            const p = await app.graphToPrompt();
            toParent("api_prompt", { output: p.output, workflow: serialize(), ok: true });
          } catch (e) {
            toParent("api_prompt", { ok: false, error: String(e), workflow: serialize() });
          }
        } else if (d.type === "clear_graph") {
          // 父页面请求清空画布（AI 搭工作流从空白起步）
          try { app.graph.clear(); app.graph.setDirtyCanvas(true, true); } catch (e) {}
          try { await closeExtraWorkflows(); } catch (e) {}  // 顺带只留一个标签
          toParent("cleared", { ok: true });
        }
      });
      // 初始清空：ComfyUI 会自动恢复上次会话/默认工作流，AI 搭流须从空白画布起步。
      // 恢复是异步的，单次 clear 会被随后的恢复覆盖 → 多次延迟清，覆盖恢复窗口。
      // 同时关掉恢复出来的多余工作流标签，保证右侧画布只有一个标签页。
      // 关键：一旦已发生 load（用户在这 1.8s 内选了骨架），立刻停手，别清掉刚载入的图。
      for (const ms of [0, 200, 500, 1000, 1800]) {
        setTimeout(() => {
          if (didLoad) return;  // 已载入骨架/工作流，不再自动清空
          try { app.graph.clear(); app.graph.setDirtyCanvas(true, true); } catch (e) {}
          closeExtraWorkflows().catch(() => {});
        }, ms);
      }
      boot("full:setup:done");
      toParent("ready", {});
    },
  });
}

