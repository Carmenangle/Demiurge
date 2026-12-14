import { FileText, X } from "lucide-react";
import { TrustBadge } from "./TrustBadge";
import { renderMarkdown } from "../../lib/renderMarkdown";
import { useLocalSkillsConfig } from "../../lib/useLocalSkillsConfig";

// 存储属主是 data/agent_knowledge/*.md 文件，卡只读；注入模式与常驻名单随管理面放在技能扩展。
// 数据编排（列表/配置/保存/查看）在 lib/useLocalSkillsConfig——本组件只负责展示（2026-11-18 收口）。
export function LocalSkillsSection() {
  const {
    knowledge, knowledgeDoc, kcfg, kcfgSaving, kcfgError,
    setMode, toggleAlwaysDoc, openKnowledge, closeKnowledge,
  } = useLocalSkillsConfig();

  return (
    <div className="settings-subsection">
      <h4>本地技能</h4>
      <p className="field-hint" style={{ marginTop: 4 }}>
        保存在 data/agent_knowledge/ 的技能文档：带 frontmatter（skill）的按下方注入模式以 skills 身份装载，
        无头的普通知识文档每次会话常驻注入。正文与 frontmatter 以 .md 文件为属主，此处只读；「查看」可预览全文。
      </p>
      <div className="theme-options" style={{ marginTop: 10 }}>
        <button
          type="button"
          className={kcfg.mode === "smart" ? "is-active" : ""}
          disabled={kcfgSaving}
          onClick={() => setMode("smart")}
          style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: 2, textAlign: "left" }}
        >
          <span className="knowledge-mode-card-title">smart</span>
          <span className="knowledge-mode-card-sub">按需装载（默认 · 推荐）</span>
        </button>
        <button
          type="button"
          className={kcfg.mode === "always" ? "is-active" : ""}
          disabled={kcfgSaving}
          onClick={() => setMode("always")}
          style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: 2, textAlign: "left" }}
        >
          <span className="knowledge-mode-card-title">always</span>
          <span className="knowledge-mode-card-sub">全量常驻（老行为）</span>
        </button>
        {kcfgSaving && <span className="field-hint" style={{ alignSelf: "center" }}>保存中…</span>}
        {kcfgError && <span className="field-hint" style={{ color: "#d23b3b", alignSelf: "center" }}>保存失败：{kcfgError}</span>}
      </div>
      <p className="field-hint" style={{ marginTop: 6 }}>
        {kcfg.mode === "smart"
          ? "smart：技能文档不再整篇常驻，会话只注入「技能名 → 触发描述」目录，模型命中对应场景时自动调用 knowledge.load_doc 按需拉全文执行——省上下文、多份规范互不干扰。勾选下方文档「常驻」可让个别关键技能回退为每次会话全量注入。"
          : "always：所有文档每次会话全量注入并强制遵循（老行为；受单次最多 4 份、每份 2 万字符上限约束）。"}
      </p>
      {knowledge.length === 0 ? (
        <p className="field-hint" style={{ marginTop: 8 }}>
          还没有本地技能文档。把 .md 放入 data/agent_knowledge/，重新打开设置即可看到。
        </p>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
          {knowledge.map((k) => {
            const isSkill = Boolean(k.skill);
            const pinned = kcfg.always_docs.includes(k.name);
            return (
              <div className="image-model-card" key={k.file} style={{ padding: "8px 10px" }}>
                <div className="row-head">
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <strong>{k.name}</strong>
                    <span className="field-hint" style={{ marginLeft: 8 }}>
                      {k.file} · {(k.size / 1024).toFixed(1)} KB · {new Date(k.mtime).toLocaleString()}
                      {k.truncated ? " · 超出预览上限" : ""}
                    </span>
                  </div>
                  <div style={{ display: "flex", gap: 8, alignItems: "center", flexShrink: 0 }}>
                    <span
                      style={{
                        fontSize: 11, padding: "1px 7px", borderRadius: 999,
                        border: `1px solid ${isSkill ? "var(--accent)" : "var(--text-muted)"}`,
                        color: isSkill ? "var(--accent)" : "var(--text-muted)",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {isSkill ? `技能 · ${k.skill}` : "普通知识"}
                    </span>
                    <TrustBadge trust="user_managed" source="本地技能文档（data/agent_knowledge）" />
                    {isSkill && kcfg.mode === "smart" && (
                      <label style={{ display: "flex", alignItems: "center", gap: 4, fontWeight: 400, cursor: "pointer", whiteSpace: "nowrap" }}>
                        <input
                          type="checkbox"
                          checked={pinned}
                          disabled={kcfgSaving}
                          onChange={(e) => toggleAlwaysDoc(k.name, e.target.checked)}
                          title="smart 模式下强制每次会话常驻注入全文"
                        />
                        常驻
                      </label>
                    )}
                    <button className="btn" onClick={() => void openKnowledge(k.name)}>
                      <FileText size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />查看
                    </button>
                  </div>
                </div>
                {isSkill && k.whenToUse && (
                  <p className="field-hint" style={{ margin: "4px 0 0" }}>触发：{k.whenToUse}</p>
                )}
                {isSkill && (k.tools?.length || 0) > 0 && (
                  <p className="field-hint" style={{ margin: "2px 0 0" }}>
                    工具：{k.tools!.join("、")}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}
      {knowledgeDoc && (
        <div className="modal-mask">
          <div className="modal" style={{ width: "min(780px, 94vw)" }} onClick={(e) => e.stopPropagation()}>
            <h3 style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
              <span style={{ minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {knowledgeDoc.name}
              </span>
              <button className="icon-btn" title="关闭" onClick={closeKnowledge}>
                <X size={16} />
              </button>
            </h3>
            <div
              className="guide-doc"
              style={{ maxHeight: "58vh", overflowY: "auto", fontSize: 14, lineHeight: 1.7 }}
              dangerouslySetInnerHTML={{ __html: renderMarkdown(knowledgeDoc.content) }}
            />
            {knowledgeDoc.truncated && (
              <p className="field-hint" style={{ marginTop: 8 }}>
                正文超过单文档注入/预览上限（2 万字符），仅展示前半部分。
              </p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}