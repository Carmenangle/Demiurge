import { useEffect, useState } from "react";
import { Plus, Trash2, Save, Store, ChevronDown, ChevronRight, Link2 } from "lucide-react";
import { listSkills, saveSkills, rebindSkill, type Skill, type SmitheryAddResult } from "../../api/skills";
import { mergeSkillsDraft } from "../../lib/skillsDraftMerge";
import { SkillsBrowser } from "./SkillsBrowser";
import { TrustBadge } from "./TrustBadge";
import { LocalSkillsSection } from "./LocalSkillsSection";

// 技能扩展两组：本地技能（data/agent_knowledge/*.md，只读卡＋注入模式，见 LocalSkillsSection）
// 与扩展技能（skills.json，可编辑＋保存整体写回）。纯提示词技能启用后注入对话智能体；
// 带契约（触发场景/工具绑定）的技能另进智能编造按需装载目录，tools 随装载解锁（审批合同不变）。
export function SkillsPanel() {
  const [skills, setSkills] = useState<Skill[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [browsing, setBrowsing] = useState(false);   // Smithery 技能市场弹窗
  const [depNote, setDepNote] = useState("");         // 添加/重绑后的结果提示
  const [open, setOpen] = useState<Record<string, boolean>>({});  // 契约区默认折叠
  const [rebinding, setRebinding] = useState("");

  useEffect(() => {
    listSkills().then(setSkills).catch(() => {}).finally(() => setLoading(false));
  }, []);

  const add = () =>
    setSkills((s) => [...s, { id: crypto.randomUUID(), name: "新技能", enabled: true, prompt_fragment: "" }]);
  const upd = (id: string, patch: Partial<Skill>) =>
    setSkills((s) => s.map((x) => (x.id === id ? { ...x, ...patch } : x)));
  const del = (id: string) => setSkills((s) => s.filter((x) => x.id !== id));

  const save = async () => {
    setSaving(true);
    try {
      const r = await saveSkills(skills);
      setSkills(r);
      setSaved(true);
      setTimeout(() => setSaved(false), 1800);
    } finally {
      setSaving(false);
    }
  };

  const rebind = async (s: Skill) => {
    setRebinding(s.id);
    try {
      const r = await rebindSkill(s.id);
      if (r.ok) {
        // 按 id 合并（2026-11-18 审计 P1）：整表 setSkills(r.skills) 会把未保存的
        // 其它技能编辑无声抹掉；目标技能 tools 以后端为准，其余草稿为准。
        setSkills((cur) => mergeSkillsDraft(cur, r.skills, s.id));
        setDepNote(r.bindErrors.length > 0
          ? `「${s.name}」重新绑定：${r.boundTools.length} 个工具已绑定；部分依赖探测失败：${r.bindErrors.join("；")}`
          : `「${s.name}」重新绑定完成：${r.boundTools.length} 个 MCP 工具已写入工具绑定。`);
      } else {
        setDepNote(`「${s.name}」重新绑定失败：${r.error}`);
      }
    } catch (e) {
      setDepNote(`「${s.name}」重新绑定失败：${(e as Error).message}`);
    } finally {
      setRebinding("");
    }
  };

  const onAdded = (r: SmitheryAddResult, name: string) => {
    // 同上按 id 合并：新技能追加进草稿，未保存的既有编辑不丢。
    setSkills((cur) => mergeSkillsDraft(cur, r.skills));
    const parts = [`技能「${name}」已添加（未启用，请审核后勾选启用）。`];
    if (r.addedServers.length > 0) {
      parts.push(`依赖的 ${r.addedServers.length} 个 MCP 服务器已一并添加（未启用，请到「MCP 服务器」审核启用）。`);
    }
    if (r.boundTools.length > 0) {
      parts.push(`已绑定 ${r.boundTools.length} 个 MCP 工具，启用技能与服务器后按触发场景装载解锁。`);
    }
    if (r.bindErrors.length > 0) {
      parts.push(`部分依赖探测失败（${r.bindErrors.join("；")}），启用服务器后可点技能契约里的「重新绑定」补齐。`);
    }
    setDepNote(parts.join(""));
  };

  if (loading) return <div className="settings-section"><p className="field-hint">加载中…</p></div>;

  return (
    <div className="settings-section">
      <div className="settings-actions-head" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h4 style={{ margin: 0 }}>技能扩展</h4>
        <div style={{ display: "flex", gap: 8 }}>
          <button className="btn" onClick={() => setBrowsing(true)}><Store size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />Smithery 市场</button>
          <button className="btn" onClick={add}><Plus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />新建</button>
          <button className="btn primary" onClick={save} disabled={saving}>
            <Save size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />{saving ? "保存中…" : "保存"}
          </button>
        </div>
      </div>
      <LocalSkillsSection />
      <div className="settings-subsection">
      <h4>扩展技能</h4>
      <p className="field-hint" style={{ marginTop: 4 }}>
        技能是可开关的行为片段：纯提示词技能启用后注入对话智能体；填写「触发场景」或「工具绑定」后成为契约技能，
        另进智能编造的按需装载目录——命中场景自动装载全文并解锁绑定工具（审批与路径域合同不变）。改动需点「保存」。
        {saved && <span className="settings-saved" style={{ marginLeft: 8 }}>已保存</span>}
      </p>
      <div style={{ marginTop: 12 }}>
        {skills.length === 0 && <p className="field-hint">还没有技能，点击「新建」。</p>}
        {skills.map((s) => {
          const expanded = Boolean(open[s.id]);
          const deps = s.depends_servers || [];
          return (
            <div className="image-model-card" key={s.id}>
              <div className="row-head">
                <label style={{ display: "flex", alignItems: "center", gap: 6, flex: 1 }}>
                  <input type="checkbox" checked={s.enabled} onChange={(e) => upd(s.id, { enabled: e.target.checked })} />
                  <input value={s.name} onChange={(e) => upd(s.id, { name: e.target.value })} placeholder="技能名称" style={{ fontWeight: 600, flex: 1 }} />
                </label>
                <TrustBadge trust={s.trust} source={s.source} />
                <button className="icon-btn" style={{ background: "#d23b3b" }} onClick={() => del(s.id)}><Trash2 size={14} /></button>
              </div>
              <div className="field">
                <label>提示词片段（技能正文）</label>
                <textarea
                  value={s.prompt_fragment}
                  onChange={(e) => upd(s.id, { prompt_fragment: e.target.value })}
                  placeholder="例如：生图提示词里总是追加 masterpiece, best quality 等质量词"
                  rows={3}
                  style={{ width: "100%", resize: "vertical" }}
                />
              </div>
              <button
                className="btn"
                style={{ marginTop: 4 }}
                onClick={() => setOpen((o) => ({ ...o, [s.id]: !expanded }))}
              >
                {expanded ? <ChevronDown size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} /> : <ChevronRight size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />}
                技能契约（触发场景 / 工具绑定）{(s.tools?.length || 0) > 0 ? ` · ${s.tools!.length} 个工具` : ""}
              </button>
              {expanded && (
                <div style={{ marginTop: 8 }}>
                  <div className="field">
                    <label>触发场景（whenToUse）</label>
                    <input
                      value={s.whenToUse || ""}
                      onChange={(e) => upd(s.id, { whenToUse: e.target.value })}
                      placeholder="例如：用户要批量生图时。填写后本技能进入智能编造按需装载目录"
                      style={{ width: "100%" }}
                    />
                  </div>
                  <div className="field">
                    <label>工具绑定（每行一个能力 op 名）</label>
                    <textarea
                      value={(s.tools || []).join("\n")}
                      onChange={(e) => upd(s.id, { tools: e.target.value.split("\n").map((t) => t.trim()).filter(Boolean) })}
                      placeholder={"workflow.submit_batch\nmcp.<服务器id>.<工具名>（MCP 受控能力）"}
                      rows={3}
                      style={{ width: "100%", resize: "vertical", fontFamily: "monospace", fontSize: 12 }}
                    />
                    <p className="field-hint" style={{ margin: "4px 0 0" }}>
                      装载成功后按清单解锁进本轮可见面；未注册名被忽略，durable/expensive 工具仍需批准。
                    </p>
                  </div>
                  {deps.length > 0 && (
                    <div className="field">
                      <label>依赖的 MCP 服务器（Smithery）</label>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <span className="field-hint">{deps.join("、")}</span>
                        <button className="btn" onClick={() => void rebind(s)} disabled={rebinding === s.id}>
                          <Link2 size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                          {rebinding === s.id ? "绑定中…" : "重新绑定 MCP 工具"}
                        </button>
                      </div>
                      <p className="field-hint" style={{ margin: "4px 0 0" }}>
                        服务器只添加不启用；启用服务器后点此重新探测并补齐工具绑定。
                      </p>
                    </div>
                  )}
                  {s.source && s.source !== "local" && (
                    <p className="field-hint" style={{ margin: "4px 0 0" }}>来源：{s.source}</p>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {depNote && (
        <p className="field-hint" style={{ marginTop: 10, padding: "8px 12px", background: "var(--surface-2, rgba(128,128,128,0.1))", borderRadius: 8 }}>
          {depNote}
        </p>
      )}
      </div>
      {browsing && (
        <SkillsBrowser
          onClose={() => setBrowsing(false)}
          onAdded={onAdded}
        />
      )}
    </div>
  );
}
