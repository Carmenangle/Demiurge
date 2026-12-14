import { useEffect, useState } from "react";
import { Plus, Trash2, Save, AlertTriangle } from "lucide-react";
import { listAgents, saveAgents, defaultPrompt, DEFAULT_TOOLS, type Agent, type AgentTools } from "../../api/agents";
import { listMcpServers, type McpServer } from "../../api/mcp";
import { listSkills, type Skill } from "../../api/skills";
import { deleteRecipe, keepRecipe, listRecipes, type RecipeInfo } from "../../lib/planTaskActivity";
import type { PanelProps } from "./GeneralPanel";
import { normalizeContextBudgets, DEFAULT_COMPACT_TRIGGER_PCT, DEFAULT_SELFHEAL_ATTEMPTS, DEFAULT_PRESET_SAMPLING } from "../../stores/settings";
import { BuiltinAgentsSection } from "./BuiltinAgentsSection";
import { ProseStyleSection } from "./ProseStyleSection";
import { RecipePresetCard } from "./RecipePresetCard";

const TOOL_LABELS: { key: keyof AgentTools; label: string }[] = [
  { key: "generate_image", label: "文生图" },
  { key: "generate_video", label: "文生视频" },
  { key: "image_to_image", label: "图生图" },
  { key: "analyze_image", label: "反推提示词" },
  { key: "search_inspiration", label: "联网找灵感" },
];

// 多 Agent 预设管理：列表 + 编辑（人设/记忆/请求参数/工具开关）。
// 独立于 settings 草稿（存后端 data/agents.json），点保存整体写回。
export function AgentPanel({ draft, setDraft }: PanelProps) {
  const [agents, setAgents] = useState<Agent[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [defPrompt, setDefPrompt] = useState("");
  const [mcpList, setMcpList] = useState<McpServer[]>([]);   // 可选的 MCP 服务器
  const [skillList, setSkillList] = useState<Skill[]>([]);   // 可选的技能
  const [recipes, setRecipes] = useState<RecipeInfo[]>([]);  // 固化流程预设（计划配方）

  useEffect(() => {
    Promise.all([listAgents(), defaultPrompt()])
      .then(([a, d]) => { setAgents(a); setDefPrompt(d.prompt); })
      .catch(() => {})
      .finally(() => setLoading(false));
    listMcpServers().then((m) => setMcpList(m.filter((x) => x.enabled))).catch(() => {});
    listSkills().then((s) => setSkillList(s.filter((x) => x.enabled))).catch(() => {});
    listRecipes()
      .then((m) => setRecipes(Object.values(m || {}).sort((a, b) => (b.created_at || 0) - (a.created_at || 0))))
      .catch(() => {});
  }, []);

  const refreshRecipes = () =>
    listRecipes()
      .then((m) => setRecipes(Object.values(m || {}).sort((a, b) => (b.created_at || 0) - (a.created_at || 0))))
      .catch(() => {});
  const keepRecipePreset = async (id: string) => {
    try { await keepRecipe(id); } catch { /* 保留失败：刷新回到真实状态 */ }
    refreshRecipes();
  };
  const removeRecipePreset = async (id: string) => {
    try { await deleteRecipe(id); } catch { /* 已不存在视为删除成功 */ }
    refreshRecipes();
  };

  // 新建 Agent 默认带普通对话优先、显式意图才调用工具的内置规则
  const add = () =>
    setAgents((s) => [...s, {
      id: crypto.randomUUID(),
      name: "新智能体",
      systemPrompt: defPrompt,
      memory: "", temperature: null, topP: null, maxTokens: null,
      tools: { ...DEFAULT_TOOLS }, mcpServerIds: [], skillIds: [],
      isDefault: false, enabled: true,
    }]);
  const upd = (id: string, patch: Partial<Agent>) =>
    setAgents((s) => s.map((x) => (x.id === id ? { ...x, ...patch } : x)));
  const updTool = (id: string, key: keyof AgentTools, val: boolean) =>
    setAgents((s) => s.map((x) => (x.id === id ? { ...x, tools: { ...x.tools, [key]: val } } : x)));
  // 勾选/取消某 Agent 的 MCP 服务器或技能（在其 id 列表里增删）
  const toggleId = (id: string, field: "mcpServerIds" | "skillIds", val: string) =>
    setAgents((s) => s.map((x) => {
      if (x.id !== id) return x;
      const list = x[field] || [];
      return { ...x, [field]: list.includes(val) ? list.filter((v) => v !== val) : [...list, val] };
    }));
  const del = (id: string) => setAgents((s) => s.filter((x) => x.id !== id));

  const save = async () => {
    setSaving(true);
    try {
      const r = await saveAgents(agents);
      setAgents(r);
      setSaved(true);
      setTimeout(() => setSaved(false), 1800);
    } finally {
      setSaving(false);
    }
  };

  // APPEND_AGENT_RENDER
  if (loading) return <div className="settings-section"><p className="field-hint">加载中…</p></div>;

  return (
    <div className="settings-section">
      <div className="settings-subsection">
        <label style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <input
            type="checkbox"
            checked={draft.streamOutput}
            onChange={(e) => setDraft((current) => ({ ...current, streamOutput: e.target.checked }))}
          />
          流式输出智能体回复
        </label>
        <p className="field-hint" style={{ marginTop: 6 }}>
          开启后，模型生成的正文会实时显示；关闭时等待完整回复后一次显示。
        </p>
      </div>
        <div className="settings-subsection">
          <label style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <input
              type="checkbox"
              checked={draft.agentAccessMode === "full"}
              onChange={(e) => setDraft((current) => ({
                ...current,
                agentAccessMode: e.target.checked ? "full" : "approval",
              }))}
            />
            智能编造 Agent 完全访问（full）
          </label>
          <p className="field-hint" style={{ marginTop: 6 }}>
            默认「允许后访问」：写文件、烧 GPU、越域读取需逐项审批。开启「完全访问」后免逐项审批自动执行，但 GPU/LLM 配额与路径域校验照旧，全程留审计日志。
          </p>
        </div>
      <div className="settings-subsection">
        <h4>固化流程预设（智能编造）</h4>
        <p className="field-hint" style={{ marginTop: 4 }}>
          自由循环成功跑通的流程会先存为草稿，在对话里点「保留」（或在此处保留）后进入清单；
          之后对话里出现同类目标时优先整条重放，省去逐步探索的 token（durable/expensive 步骤照常走审批与配额）。
          点「展开步骤」可查看每步工具与参数；「可整条重放」才会被硬重放，「仅骨架复用」只借结构、内容按本次素材重新生成。
        </p>
        {recipes.length === 0 ? (
          <p className="field-hint" style={{ marginTop: 8 }}>
            还没有固化流程预设。让智能编造完整跑通一次任务，会自动固化为草稿；需在对话或此处点「保留」才进入此清单（当前没有任何已保留记录，属正常空态）。
          </p>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 8 }}>
            {recipes.map((r) => (
              <RecipePresetCard
                key={r.id}
                recipe={r}
                onKeep={(id) => void keepRecipePreset(id)}
                onRemove={(id) => void removeRecipePreset(id)}
              />
            ))}
          </div>
        )}
      </div>
      <div className="settings-subsection">
        <h4>智能体参数预设</h4>
        <p className="field-hint" style={{ marginTop: 0 }}>
          2026-09-04 设置整合：温度/采样/输入输出上限的权威来源统一在 settings，预设（preset JSON）不再管理这些字段。
          默认值取自 GrayWill-0.46-demiurge.json 基线；保存写回 <code>user_state.json</code>，全局生效。
        </p>
        <h5 style={{ marginTop: 12, marginBottom: 6, fontSize: 13, color: "var(--text-muted)" }}>上下文预算</h5>
        <div className="field-row">
          <div className="field">
            <label>提醒压缩 tokens</label>
            <input
              type="number"
              min={1000}
              max={draft.contextMaxTokens > 0 ? draft.contextMaxTokens - 1000 : undefined}
              step={1000}
              value={draft.contextReminderTokens}
              onChange={(e) => {
                const budgets = normalizeContextBudgets(Number(e.target.value), draft.contextMaxTokens);
                setDraft((current) => ({
                  ...current,
                  contextReminderTokens: budgets.reminder,
                  contextMaxTokens: budgets.max,
                }));
              }}
            />
          </div>
          <div className="field">
            <label>历史上下文上限 tokens（0=无限）</label>
            <input
              type="number"
              min={0}
              max={200000}
              step={1000}
              value={draft.contextMaxTokens}
              onChange={(e) => {
                const budgets = normalizeContextBudgets(draft.contextReminderTokens, Number(e.target.value));
                setDraft((current) => ({
                  ...current,
                  contextReminderTokens: budgets.reminder,
                  contextMaxTokens: budgets.max,
                }));
              }}
            />
          </div>
          <div className="field">
            <label>压缩触发百分比（0=关闭）</label>
            <input
              type="number"
              min={0}
              max={100}
              step={5}
              value={draft.compactTriggerPct}
              onChange={(e) => {
                const n = Number(e.target.value);
                const safe = Number.isFinite(n)
                  ? Math.min(100, Math.max(0, Math.round(n)))
                  : DEFAULT_COMPACT_TRIGGER_PCT;
                setDraft((current) => ({ ...current, compactTriggerPct: safe }));
              }}
            />
          </div>
          <div className="field">
            <label>截断自愈次数（0=不自愈）</label>
            <input
              type="number"
              min={0}
              max={5}
              step={1}
              value={draft.selfhealAttempts}
              onChange={(e) => {
                const n = Number(e.target.value);
                const safe = Number.isFinite(n) ? Math.min(5, Math.max(0, Math.round(n))) : DEFAULT_SELFHEAL_ATTEMPTS;
                setDraft((current) => ({ ...current, selfhealAttempts: safe }));
              }}
            />
          </div>
        </div>
        <p className="field-hint">
          token 数为跨模型估算值。提醒值必须低于上限；上限只约束历史消息，本轮输入、系统提示和模型输出另行占用上下文。
          上限填 0 表示「无上限」：历史全量入上下文不裁剪（仍受模型窗口钳制，不会失控）。
          有效历史预算 = min(上限, 模型输入窗口 − 输出预留)（窗口/预留取下方采样参数的 openaiMaxContext/openaiMaxTokens）。
          历史占用达到有效预算的「压缩触发百分比」时自动压缩：更早对话由 LLM 压成结构化摘要，近期原文保留（对齐市面 /compact；
          压缩失败自动退回机械裁剪，不丢历史）。2026-09-11 起「上下文条数」已废弃移除，上下文长度由 token 预算唯一决定。
        </p>

        <h5 style={{ marginTop: 14, marginBottom: 6, fontSize: 13, color: "var(--text-muted)" }}>采样参数</h5>
        <div className="field-row">
          <div className="field">
            <label>温度（0~2）</label>
            <input
              type="number"
              min={0}
              max={2}
              step={0.05}
              value={draft.presetSampling.temperature}
              onChange={(e) => {
                const n = Number(e.target.value);
                const next = Number.isFinite(n) ? n : DEFAULT_PRESET_SAMPLING.temperature;
                setDraft((current) => ({
                  ...current,
                  presetSampling: { ...current.presetSampling, temperature: Math.min(2, Math.max(0, next)) },
                }));
              }}
            />
          </div>
          <div className="field">
            <label>top_p（0~1）</label>
            <input
              type="number"
              min={0}
              max={1}
              step={0.01}
              value={draft.presetSampling.topP}
              onChange={(e) => {
                const n = Number(e.target.value);
                const next = Number.isFinite(n) ? n : DEFAULT_PRESET_SAMPLING.topP;
                setDraft((current) => ({
                  ...current,
                  presetSampling: { ...current.presetSampling, topP: Math.min(1, Math.max(0, next)) },
                }));
              }}
            />
          </div>
          <div className="field">
            <label>top_k（≥1）</label>
            <input
              type="number"
              min={1}
              step={1}
              value={draft.presetSampling.topK}
              onChange={(e) => {
                const n = Number(e.target.value);
                const safe = Number.isFinite(n) ? Math.max(1, Math.round(n)) : DEFAULT_PRESET_SAMPLING.topK;
                setDraft((current) => ({ ...current, presetSampling: { ...current.presetSampling, topK: safe } }));
              }}
            />
          </div>
          <div className="field">
            <label>频率惩罚 frequency_penalty（-2~2）</label>
            <input
              type="number"
              min={-2}
              max={2}
              step={0.1}
              value={draft.presetSampling.frequencyPenalty}
              onChange={(e) => {
                const n = Number(e.target.value);
                const next = Number.isFinite(n) ? n : DEFAULT_PRESET_SAMPLING.frequencyPenalty;
                setDraft((current) => ({
                  ...current,
                  presetSampling: { ...current.presetSampling, frequencyPenalty: Math.min(2, Math.max(-2, next)) },
                }));
              }}
            />
          </div>
          <div className="field">
            <label>重复惩罚 presence_penalty（-2~2）</label>
            <input
              type="number"
              min={-2}
              max={2}
              step={0.1}
              value={draft.presetSampling.presencePenalty}
              onChange={(e) => {
                const n = Number(e.target.value);
                const next = Number.isFinite(n) ? n : DEFAULT_PRESET_SAMPLING.presencePenalty;
                setDraft((current) => ({
                  ...current,
                  presetSampling: { ...current.presetSampling, presencePenalty: Math.min(2, Math.max(-2, next)) },
                }));
              }}
            />
          </div>
        </div>

        <h5 style={{ marginTop: 14, marginBottom: 6, fontSize: 13, color: "var(--text-muted)" }}>输入与输出上限</h5>
        <div className="field-row">
          <div className="field">
            <label>上下文窗口 openai_max_context（tokens）</label>
            <input
              type="number"
              min={1000}
              step={1000}
              value={draft.presetSampling.openaiMaxContext}
              onChange={(e) => {
                const n = Number(e.target.value);
                const safe = Number.isFinite(n) ? Math.max(1000, Math.round(n)) : DEFAULT_PRESET_SAMPLING.openaiMaxContext;
                setDraft((current) => ({ ...current, presetSampling: { ...current.presetSampling, openaiMaxContext: safe } }));
              }}
            />
          </div>
          <div className="field">
            <label>单次输出 openai_max_tokens（tokens，受 cap_min 收敛到模型上限）</label>
            <input
              type="number"
              min={256}
              step={1000}
              value={draft.presetSampling.openaiMaxTokens}
              onChange={(e) => {
                const n = Number(e.target.value);
                const safe = Number.isFinite(n) ? Math.max(256, Math.round(n)) : DEFAULT_PRESET_SAMPLING.openaiMaxTokens;
                setDraft((current) => ({ ...current, presetSampling: { ...current.presetSampling, openaiMaxTokens: safe } }));
              }}
            />
          </div>
        </div>
        <p className="field-hint">
          采样参数透传给所有 chat 端点（roleplay / world / curator / answer）。openai_max_tokens
          仍受后端 <code>llm.cap_max_tokens</code> 收敛（min 语义）：请求上限 &gt; 模型上限按模型来，
          未登记模型不钳；GrayWill 600000 → deepseek-v4-flash 393216 由 cap_min 兜底。
        </p>
      </div>
      <BuiltinAgentsSection />
      <ProseStyleSection />
      <div className="settings-actions-head" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 16 }}>
        <h4 style={{ margin: 0 }}>自定义智能体（Agent 预设）</h4>
        <div style={{ display: "flex", gap: 8 }}>
          <button className="btn" onClick={add}><Plus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />新建</button>
          <button className="btn primary" onClick={save} disabled={saving}>
            <Save size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />{saving ? "保存中…" : "保存智能体"}
          </button>
        </div>
      </div>
      <p className="field-hint" style={{ marginTop: 8 }}>
        创建多个智能体预设，对话时在左下角切换。新建智能体默认进行普通对话，仅在明确执行意图下调用图片、视频或外部工具。改动需点「保存」。
        {saved && <span className="settings-saved" style={{ marginLeft: 8 }}>已保存</span>}
      </p>
      <div style={{ marginTop: 12 }}>
        {agents.length === 0 && <p className="field-hint">还没有自定义智能体（当前对话用内置默认行为）。点「新建」创建一个。</p>}
        {agents.map((a) => (
          <div className="image-model-card" key={a.id}>
            <div className="row-head">
              <label style={{ display: "flex", alignItems: "center", gap: 6, flex: 1 }}>
                <input type="checkbox" checked={a.enabled} onChange={(e) => upd(a.id, { enabled: e.target.checked })} />
                <input value={a.name} onChange={(e) => upd(a.id, { name: e.target.value })} placeholder="智能体名称" style={{ fontWeight: 600, flex: 1 }} />
              </label>
              <button className="icon-btn" style={{ background: "#d23b3b" }} onClick={() => del(a.id)}><Trash2 size={14} /></button>
            </div>
            <div className="field">
              <label>系统提示词（人设/行为）</label>
              <textarea
                value={a.systemPrompt}
                onChange={(e) => upd(a.id, { systemPrompt: e.target.value })}
                placeholder="定义这个智能体的角色、语气、行为规则…"
                rows={6}
                style={{ width: "100%", resize: "vertical" }}
              />
              <p className="field-hint" style={{ marginTop: 4 }}>
                <AlertTriangle size={12} style={{ verticalAlign: "-2px", marginRight: 3 }} />
                系统提示词包含工具调用边界；大幅改动可能导致工具误调用。
              </p>
            </div>
            <div className="field">
              <label>长期记忆（可选）</label>
              <textarea value={a.memory} onChange={(e) => upd(a.id, { memory: e.target.value })} placeholder="关于用户的偏好/背景，会一直提供给这个智能体" rows={2} style={{ width: "100%", resize: "vertical" }} />
            </div>
            <div className="field">
              <label>本地工具</label>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
                {TOOL_LABELS.map((t) => (
                  <label key={t.key} style={{ display: "flex", alignItems: "center", gap: 4, fontWeight: 400 }}>
                    <input type="checkbox" checked={a.tools[t.key]} onChange={(e) => updTool(a.id, t.key, e.target.checked)} />
                    {t.label}
                  </label>
                ))}
              </div>
            </div>
            <div className="field">
              <label>MCP 服务器（勾选此智能体可调用的）</label>
              {mcpList.length === 0 ? (
                <p className="field-hint">还没有 MCP 服务器。去「扩展 → MCP 服务器」添加。</p>
              ) : (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
                  {mcpList.map((m) => (
                    <label key={m.id} style={{ display: "flex", alignItems: "center", gap: 4, fontWeight: 400 }}>
                      <input type="checkbox" checked={(a.mcpServerIds || []).includes(m.id)} onChange={() => toggleId(a.id, "mcpServerIds", m.id)} />
                      {m.name}
                    </label>
                  ))}
                </div>
              )}
            </div>
            <div className="field">
              <label>技能扩展（勾选此智能体启用的）</label>
              {skillList.length === 0 ? (
                <p className="field-hint">还没有技能。去「扩展 → 技能扩展」添加。</p>
              ) : (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
                  {skillList.map((s) => (
                    <label key={s.id} style={{ display: "flex", alignItems: "center", gap: 4, fontWeight: 400 }}>
                      <input type="checkbox" checked={(a.skillIds || []).includes(s.id)} onChange={() => toggleId(a.id, "skillIds", s.id)} />
                      {s.name}
                    </label>
                  ))}
                </div>
              )}
            </div>
            <div className="field">
              <label>请求参数（可选，留空用默认）</label>
              <div style={{ display: "flex", gap: 10 }}>
                <input type="number" step="0.1" min="0" max="2" value={a.temperature ?? ""} onChange={(e) => upd(a.id, { temperature: e.target.value === "" ? null : Number(e.target.value) })} placeholder="温度 (0~2)" />
                <input type="number" step="1" min="1" value={a.maxTokens ?? ""} onChange={(e) => upd(a.id, { maxTokens: e.target.value === "" ? null : Number(e.target.value) })} placeholder="最大 tokens" />
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
