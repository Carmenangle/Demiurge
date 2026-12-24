import { useState } from "react";
import { ChevronDown, ChevronRight, Trash2 } from "lucide-react";
import type { RecipeInfo } from "../../lib/planTaskActivity";

// 展示折叠阈值（纯展示口径）：重放分类由后端列表带出，前端不重算 recipe_match 的判定。
const PREVIEW_CHARS = 100;

function paramText(value: unknown): string {
  return typeof value === "string" ? value : (JSON.stringify(value) ?? String(value));
}

const pillStyle = (color: string) => ({
  fontSize: 11, padding: "1px 7px", borderRadius: 999,
  border: `1px solid ${color}`, color, whiteSpace: "nowrap" as const,
});

interface Props {
  recipe: RecipeInfo;
  onKeep: (id: string) => void;
  onRemove: (id: string) => void;
}

// 固化配方卡：配方本质是打包好的工具序列，保留/重放前必须能看见里面装了什么。
// 步骤清单默认折叠；长文本参数二级折叠（截断预览 + 展开全文）。
export function RecipePresetCard({ recipe: r, onKeep, onRemove }: Props) {
  const [open, setOpen] = useState(false);
  const [expandedParams, setExpandedParams] = useState<ReadonlySet<string>>(new Set());
  const steps = r.plan?.steps ?? [];
  const approval = new Set(r.plan?.approval_required ?? []);
  const draft = (r.status || "saved") === "draft";

  const toggleParam = (key: string) =>
    setExpandedParams((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key); else next.add(key);
      return next;
    });

  return (
    <div className="image-model-card" style={{ padding: "8px 10px" }}>
      <div className="row-head">
        <div style={{ flex: 1, minWidth: 0 }}>
          <strong>{r.name}</strong>
          <span className="field-hint" style={{ marginLeft: 8 }}>
            {draft ? "草稿" : "已保留"}
            {r.origin === "fabric" ? " · 自由循环固化" : " · 计划固化"}
            {steps.length > 0 ? ` · ${steps.length} 步` : ""}
          </span>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center", flexShrink: 0 }}>
          {r.replay_safety === "hard" && (
            <span style={pillStyle("var(--accent)")} title="只使用当前作品数据和已登记的机械选项">
              可整条重放
            </span>
          )}
          {r.replay_safety === "skeleton" && (
            <span style={pillStyle("var(--text-muted)")} title="不直接执行旧参数；只参考步骤，按本次素材重新编排">
              仅骨架复用
            </span>
          )}
          {draft && (
            <button className="btn" onClick={() => onKeep(r.id)}>保留</button>
          )}
          <button className="icon-btn" style={{ background: "#d23b3b" }} title="删除这条固化流程" onClick={() => onRemove(r.id)}>
            <Trash2 size={14} />
          </button>
        </div>
      </div>
      {r.intent && <p className="field-hint" style={{ margin: "4px 0 0" }}>意图：{r.intent}</p>}
      {steps.length > 0 && (
        <>
          <button className="cmd-chip" style={{ marginTop: 6, display: "inline-flex", alignItems: "center", gap: 4 }} onClick={() => setOpen(!open)}>
            {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            {open ? "收起步骤" : "展开步骤"}
          </button>
          {open && (
            <ol style={{ margin: "6px 0 0", paddingLeft: 18, display: "flex", flexDirection: "column", gap: 6 }}>
              {steps.map((s, i) => (
                <li key={`${s.operation}-${i}`} style={{ fontSize: 12 }}>
                  <code>{s.operation}</code>
                  {approval.has(s.operation) && (
                    <span className="field-hint" style={{ marginLeft: 6 }} title="durable/expensive：approval 模式下执行前需批准">
                      需审批
                    </span>
                  )}
                  {Object.entries(s.params ?? {}).map(([k, v]) => {
                    const text = paramText(v);
                    const pk = `${i}:${k}`;
                    const long = text.length > PREVIEW_CHARS;
                    const expanded = expandedParams.has(pk);
                    return (
                      <div key={pk} style={{ margin: "2px 0 0", color: "var(--text-muted)" }}>
                        <span>{k}=</span>
                        {long && !expanded && (
                          <>
                            <span style={{ wordBreak: "break-all" }}>{text.slice(0, PREVIEW_CHARS)}…（共 {text.length} 字）</span>
                            <button className="cmd-chip" style={{ marginLeft: 6 }} onClick={() => toggleParam(pk)}>展开全文</button>
                          </>
                        )}
                        {long && expanded && (
                          <>
                            <button className="cmd-chip" onClick={() => toggleParam(pk)}>收起全文</button>
                            <pre style={{
                              whiteSpace: "pre-wrap", wordBreak: "break-all",
                              maxHeight: 240, overflowY: "auto", margin: "4px 0 0", padding: 6,
                              background: "var(--surface-2)", border: "1px solid var(--border)", borderRadius: 6,
                            }}>{text}</pre>
                          </>
                        )}
                        {!long && <span style={{ wordBreak: "break-all" }}>{text}</span>}
                      </div>
                    );
                  })}
                </li>
              ))}
            </ol>
          )}
        </>
      )}
    </div>
  );
}
