import { useEffect, useRef, useState } from "react";
import { useOverlayRoute } from "../lib/overlayRoute";
import { RotateCcw } from "lucide-react";
import { rawWorkflowByPath } from "../api/workflows";
import { lockUrl, postToFrame, isLafMessageFromStrict } from "../lib/lafLock";
import { MOBILE_PROFILE } from "../lib/mobileProfile";
import { MobileCanvasNotice } from "./MobileCanvasNotice";
import {
  applyNodePick, removeNodePick,
  type PickerNode, type PickerSelections,
} from "../lib/nodePickerGroups";

export interface NodePickerGroup {
  key: string;
  label: string;
  multi: boolean;
}

interface Props {
  title: string;            // 弹窗标题（整体）
  comfyUrl: string;
  sourcePath: string;       // 工作流原始文件路径
  nodeTypes?: readonly string[];
  groups: NodePickerGroup[];
  initialSelections?: PickerSelections;
  // 「完成」一次性提交所有组；「取消」丢弃
  onDone: (selections: PickerSelections) => void;
  onCancel: () => void;
}

// 在真实 ComfyUI 画布里长按选择节点；第 139 刀改批量模式：弹窗不关闭、按组累加，
// 一口气选完输入/输出/主输出再「完成」，不再每选一个就重载一次画布。
export function NodePickerModal({ title, comfyUrl, sourcePath, nodeTypes = [], groups, initialSelections, onDone, onCancel }: Props) {
  useOverlayRoute("node-picker", onCancel);
  const iframeRef = useRef<HTMLIFrameElement | null>(null);
  const [hint, setHint] = useState("");
  const [selections, setSelections] = useState<PickerSelections>(initialSelections || {});
  const [activeKey, setActiveKey] = useState<string>(groups[0]?.key || "");
  // 消息监听只在挂载/重新载入画布时注册：不能把 activeKey 加进它的依赖（会重跑握手、
  // 重置 ready 并误报「桥接未就绪」），所以它必须经 ref 读最新分组——否则闭包里永远是
  // 首组的 key，切到「主输出」再长按，节点仍被记进「替换输入节点」。
  const activeKeyRef = useRef(activeKey);
  useEffect(() => { activeKeyRef.current = activeKey; }, [activeKey]);
  // 递增即强制 iframe 卸载重建（手动「重新载入画布」兜底）
  const [reloadKey, setReloadKey] = useState(0);
  // 跨标签争用自愈（对齐 WorkflowTemplates 编辑页）：另开的 ComfyUI 标签会话恢复会把本画布覆盖成
  // 别的工作流，长按选到的就不是本模板的节点。载图后过恢复窗口校验——画布出现本模板之外的节点 id
  // 即被抢占，软重发 load 重试（不整帧重挂）；隐藏使节点变少属正常，用 id 子集判定不误触发。
  const rawRef = useRef<unknown>(null);
  const expectedIdsRef = useRef<Set<string>>(new Set());
  const retryRef = useRef(0);
  const verifyRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const MAX_RELOAD_RETRY = 6;
  const readySeenRef = useRef(false);

  useEffect(() => {
    retryRef.current = 0;
    readySeenRef.current = false;
    const post = (type: string, payload?: unknown) =>
      postToFrame(iframeRef.current?.contentWindow, type, payload, comfyUrl);
    const sendLoad = (wf: unknown) => post("load", { workflow: wf, exposedIds: [] });
    const scheduleVerify = (delay: number) => {
      verifyRef.current = setTimeout(() => post("request_graph"), delay);
    };
    const onMsg = async (ev: MessageEvent) => {
      if (!isLafMessageFromStrict(ev, iframeRef.current?.contentWindow, comfyUrl)) return;
      const d = ev.data;
      if (d.type === "ready") {
        readySeenRef.current = true;
        try {
          const r = await rawWorkflowByPath(sourcePath);
          rawRef.current = r.workflow;
          const n = (r.workflow as { nodes?: { id?: unknown }[] } | null)?.nodes;
          expectedIdsRef.current = new Set(Array.isArray(n) ? n.map((x) => String(x?.id)) : []);
          // exposedIds 空 = 全量节点模式，启用长按选择
          sendLoad(r.workflow);
        } catch (e) {
          setHint(`载入失败：${(e as Error).message}`);
        }
      } else if (d.type === "loaded") {
        scheduleVerify(2200); // 载图后校验画布是否被别的标签抢占成别的工作流
      } else if (d.type === "graph") {
        // 画布节点 id 都属于本模板=正常（隐藏使数目变少不影响）；出现外来节点=被抢占，软重发重试
        const expected = expectedIdsRef.current;
        const liveNodes = (d.payload?.workflow?.nodes ?? []) as { id?: unknown }[];
        const foreign = liveNodes.filter((x) => !expected.has(String(x?.id)));
        if (expected.size === 0 || (foreign.length === 0 && liveNodes.length > 0)) {
          setHint("");
        } else if (retryRef.current < MAX_RELOAD_RETRY) {
          retryRef.current += 1;
          if (rawRef.current) sendLoad(rawRef.current);
          scheduleVerify(900);
        } else {
          setHint(`画布被其他 ComfyUI 标签抢占（出现 ${foreign.length} 个非本模板节点）。请关掉其他 ComfyUI 标签后点「重新载入画布」。`);
        }
      } else if (d.type === "node_selected") {
        const node: PickerNode = { id: String(d.payload.id), title: d.payload.title || `#${d.payload.id}` };
        const group = groups.find((g) => g.key === activeKeyRef.current);
        if (!group) return;
        setSelections((prev) => {
          const list = prev[group.key] ?? [];
          const wasPicked = list.some((x) => x.id === node.id);
          // 已在组里的 id 再点一次＝取消选择（去掉画布高亮）
          if (wasPicked) {
            if (!group.multi) return prev;
            postToFrame(iframeRef.current?.contentWindow, "deselect", { id: node.id }, comfyUrl);
            return removeNodePick(prev, group.key, node.id);
          }
          // 单选组换人：旧节点必须从画布撤高亮。扩展的 selectedIds 是全局集合，
          // 不清掉会让旧节点保持高亮，且下次长按它时扩展认为「已选过」不再回 node_selected。
          if (!group.multi) {
            for (const stale of list) {
              postToFrame(iframeRef.current?.contentWindow, "deselect", { id: stale.id }, comfyUrl);
            }
          }
          return applyNodePick(prev, group.key, node, group.multi);
        });
      }
    };
    window.addEventListener("message", onMsg);
    // ready 竞态兜底：扩展在挂上监听前就发了 ready 的话，load 会永远发不出去，
    // 画布停在 ComfyUI 恢复的上次会话（只剩单个节点）。补问一次触发扩展回 ready。
    // 对齐 WorkflowTemplates.tsx / WorkflowCard.tsx 的既有做法。
    const ping = setInterval(() => {
      if (readySeenRef.current) { clearInterval(ping); return; }
      postToFrame(iframeRef.current?.contentWindow, "ping_ready", undefined, comfyUrl);
    }, 2000);
    // 扩展不回 ready 时旧逻辑无任何提示（弹窗永远空白）→ 超时给出可见结论。
    const bridgeTimeout = setTimeout(() => {
      if (readySeenRef.current) return;
      setHint("画布桥接未就绪：ComfyUI 页面已打开，但画布桥接扩展没有响应。请点「重新载入画布」；仍无效时重启 ComfyUI 后再试。");
    }, 60000);
    return () => {
      clearInterval(ping);
      clearTimeout(bridgeTimeout);
      if (verifyRef.current) clearTimeout(verifyRef.current);
      window.removeEventListener("message", onMsg);
    };
  }, [sourcePath, comfyUrl, reloadKey]);

  const activeGroup = groups.find((g) => g.key === activeKey) || groups[0];

  return (
    <div className="modal-mask" style={{ zIndex: 110 }}>
      <div className="modal" onClick={(e) => e.stopPropagation()} style={{ width: "min(900px, 94vw)" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <h3 style={{ margin: 0 }}>{title}</h3>
          <button
            className="btn"
            style={{ marginLeft: "auto" }}
            onClick={() => { setHint(""); setReloadKey((k) => k + 1); }}
            title="画布空白或载入了别的工作流时点这里，重新挂载画布并重载"
          >
            <RotateCcw size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />
            重新载入画布
          </button>
        </div>
        <p style={{ color: "var(--text-muted)", marginTop: 6, fontSize: 13 }}>
          切换下方分组后长按画布节点加入；选好的节点列在各分组里，全部选完点「完成」一次性提交，不用反复重载画布。
        </p>
        {hint && <p style={{ color: "#c98a1a", fontSize: 13 }}>{hint}</p>}

        {groups.length > 1 && (
          <div style={{ display: "flex", gap: 6, marginBottom: 6 }}>
            {groups.map((g) => {
              const count = (selections[g.key] ?? []).length;
              return (
                <button
                  key={g.key}
                  className="btn"
                  style={{
                    fontWeight: g.key === activeKey ? 700 : 400,
                    borderColor: g.key === activeKey ? "var(--accent)" : undefined,
                  }}
                  onClick={() => setActiveKey(g.key)}
                >
                  {g.label}{count > 0 ? `（${count}）` : ""}
                </button>
              );
            })}
          </div>
        )}

        <div className="lock-canvas" style={{ height: "min(56vh, 480px)" }}>
          {MOBILE_PROFILE ? (
            <MobileCanvasNotice
              title="选节点需要在电脑上操作"
              hint={`手机端不提供 ComfyUI 画布，无法长按选择${activeGroup?.label || "节点"}。`}
            />
          ) : (
            <iframe
              key={`${sourcePath}::${reloadKey}`}
              ref={iframeRef}
              src={lockUrl(comfyUrl, nodeTypes)}
              title="选择节点"
              className="lock-frame"
            />
          )}
        </div>

        {groups.map((g) => {
          const list = selections[g.key] ?? [];
          if (list.length === 0) return null;
          return (
            <div key={g.key} style={{ marginTop: 8 }}>
              <div style={{ color: "var(--text-muted)", fontSize: 12, marginBottom: 4 }}>{g.label}：</div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {list.map((node) => (
                  <button
                    key={node.id}
                    className="btn"
                    style={{ fontSize: 12 }}
                    title="点击移除"
                    onClick={() => {
                      setSelections((prev) => removeNodePick(prev, g.key, node.id));
                      postToFrame(iframeRef.current?.contentWindow, "deselect", { id: node.id }, comfyUrl);
                    }}
                  >
                    {node.title} ✕
                  </button>
                ))}
              </div>
            </div>
          );
        })}

        <div className="modal-actions" style={{ marginTop: 12 }}>
          <button className="btn" onClick={onCancel}>
            取消
          </button>
          <button className="btn primary" onClick={() => onDone(selections)}>
            完成
          </button>
        </div>
      </div>
    </div>
  );
}
