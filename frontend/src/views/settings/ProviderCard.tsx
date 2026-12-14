/**
 * 「一家一张卡」的服务商卡（2026-12-01 用户要求）。
 *
 * ## 用户原话
 *
 * > 设置的模型的整体框架要去整改，是像图三这样一家一家的格式去处理，
 * > 然后从每一家的 url 和配置的 key 获取选择模型
 * > （用户自己输入配置更新名称都可以）
 *
 * ## 这一层解决什么
 *
 * 以前同一个服务商在三四个区域各填一遍 URL/Key，改地址要改三处。
 * 这张卡把 URL/Key 提到**卡级**，改一次同步到名下所有模型
 * （同步逻辑在 `lib/providerGroups.ts` 的 `providerPatch`）。
 *
 * ## 类别标注
 *
 * 每个模型旁边标出类别（`对话` / `生图` / `视频` / `音频`…），
 * 并用 `title` 带上用户点名的英文别名（`conversations` / `drawing` / `music`）。
 */

import { useState } from "react";
import { ChevronDown, ChevronRight, Plus, Trash2 } from "lucide-react";

import { KIND_LABELS, type ModelKind } from "../../lib/modelKind";
import { kindTag, type ProviderGroup, type ProviderGroupModel } from "../../lib/providerGroups";
import { replaceLoopbackHost } from "../../lib/loopbackUrl";
import { ChatModelCatalog } from "./ChatModelCatalog";

/** 模型存放位置的中文名（不是类别 —— 类别看 `KindBadge`）。
 *
 * 为什么要它：同一个模型可能同时挂在"对话配置"和"生图配置"里
 * （数量/协议不同），标出来用户才知道删的是哪一条。 */
const SLOT_LABELS: Record<string, string> = {
  chat: "对话配置",
  image: "生图配置",
  video: "视频配置",
  audio: "音频配置",
};

/** 类别徽章的颜色（与面板其余部分的可读性一致）。 */
const KIND_TONE: Record<ModelKind, { bg: string; border: string; color: string }> = {
  chat: { bg: "rgba(120,150,255,0.16)", border: "rgba(120,150,255,0.42)", color: "#a8bcff" },
  vision: { bg: "rgba(140,190,120,0.16)", border: "rgba(140,190,120,0.42)", color: "#b4d8a0" },
  image: { bg: "rgba(200,140,220,0.16)", border: "rgba(200,140,220,0.42)", color: "#dcb0e8" },
  video: { bg: "rgba(224,150,90,0.16)", border: "rgba(224,150,90,0.42)", color: "#e8b98a" },
  audio: { bg: "rgba(90,200,200,0.16)", border: "rgba(90,200,200,0.42)", color: "#8fd8d8" },
  ppt: { bg: "rgba(220,190,90,0.16)", border: "rgba(220,190,90,0.42)", color: "#e3ce8a" },
  embedding: { bg: "rgba(160,160,180,0.16)", border: "rgba(160,160,180,0.42)", color: "#bcbccc" },
};

export function KindBadge({ kind }: { kind: ModelKind }) {
  const tone = KIND_TONE[kind] ?? KIND_TONE.chat;
  const { label, alias } = kindTag(kind);
  return (
    <span
      // title 里带英文别名：用户点名要 conversations/drawing/music 这些标识。
      title={`类别：${label}（${alias}）`}
      style={{
        fontSize: 11, lineHeight: 1.4, borderRadius: 6, padding: "1px 7px",
        background: tone.bg, border: `1px solid ${tone.border}`, color: tone.color,
        whiteSpace: "nowrap",
      }}
    >{label}</span>
  );
}

export type ProviderCardProps = {
  group: ProviderGroup;
  /** 改这一家的 URL / Key / 名字（同步到名下所有模型）。 */
  onPatchProvider: (patch: { baseUrl?: string; apiKey?: string; customName?: string }) => void;
  /** 删掉这一家（连同名下所有模型）。 */
  onRemoveProvider: () => void;
  /** 展开某个模型去编辑它的细节（模型名等）。 */
  onEditModel: (model: ProviderGroupModel) => void;
  /** 就地改某个模型的细节（模型名 / 显示名 / 生图自定义尺寸）。 */
  onPatchModel: (model: ProviderGroupModel, patch: Record<string, unknown>) => void;
  onRemoveModel: (model: ProviderGroupModel) => void;
  /** 给这家加一个某类别的模型。 */
  onAddModel: (kind: ModelKind) => void;
  /** 读取这一家的可用模型（用卡上的 URL+Key 去拉目录）。 */
  onDiscover?: () => void;
  discovering?: boolean;
  /** 联机手机的回环地址一键替换，透传给子控件。 */
  lanIp?: string;
  /**
   * 有可合并的同类端点时给出提示语（2026-12-01）。
   *
   * 返回 `null` 表示没有 —— 卡片不显示这条提示。
   * 判定在 `lib/providerGroups.findMergeCandidates`（要求地址等价**且 Key 相同**）。
   */
  mergeHint?: string | null;
  /** 用户点了「合并」。 */
  onMerge?: () => void;
};

export function ProviderCard({
  group, onPatchProvider, onRemoveProvider, onEditModel, onPatchModel, onRemoveModel,
  onAddModel, onDiscover, discovering, lanIp, mergeHint, onMerge,
}: ProviderCardProps) {
  const [open, setOpen] = useState(true);
  //: 当前展开编辑的模型 id（同时只展开一个，避免卡片变得很长）。
  const [editingId, setEditingId] = useState<string | null>(null);
  const lanUrl = lanIp ? replaceLoopbackHost(group.baseUrl, lanIp) : group.baseUrl;

  return (
    <div style={{
      border: "1px solid rgba(255,255,255,0.12)", borderRadius: 12,
      background: "rgba(255,255,255,0.03)", overflow: "hidden", marginBottom: 12,
    }}>
      {/* 卡头：名字 + 模型数 + 删除 */}
      <div style={{
        display: "flex", alignItems: "center", gap: 8, padding: "10px 14px",
        background: "rgba(255,255,255,0.04)",
      }}>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          title={open ? "收起" : "展开"}
          style={{
            background: "transparent", border: "none", color: "var(--text-muted)",
            cursor: "pointer", display: "flex", alignItems: "center", padding: 2,
          }}
        >
          {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
        </button>
        <input
          value={group.customName || ""}
          onChange={(event) => onPatchProvider({ customName: event.target.value })}
          placeholder={group.name}
          aria-label="服务商名称"
          style={{
            flex: 1, minWidth: 120, background: "transparent", border: "none",
            borderBottom: "1px dashed rgba(255,255,255,0.16)", color: "inherit",
            fontWeight: 600, fontSize: 14, padding: "2px 4px",
          }}
        />
        <span style={{
          fontSize: 11, color: "var(--text-muted)",
          background: "rgba(255,255,255,0.08)", borderRadius: 999, padding: "1px 8px",
        }}>{group.models.length}</span>
        <button
          type="button"
          onClick={onRemoveProvider}
          title="删除这家服务商（连同名下所有模型）"
          style={{
            background: "rgba(210,59,59,0.18)", border: "1px solid rgba(210,59,59,0.45)",
            color: "#e09090", borderRadius: 7, padding: "3px 8px", cursor: "pointer",
            display: "flex", alignItems: "center",
          }}
        ><Trash2 size={13} /></button>
      </div>

      {open && (
        <div style={{ padding: "12px 14px" }}>
          {/* 🔴 URL / Key 在**卡级**只出现一次 —— 这是"一家一家"的核心。
              改这里会同步到名下所有模型（`providerPatch`）。 */}
          <div style={{ display: "grid", gap: 8, gridTemplateColumns: "1fr 1fr" }}>
            <label style={{ display: "grid", gap: 3, fontSize: 12 }}>
              <span style={{ color: "var(--text-muted)" }}>API URL</span>
              <input
                value={group.baseUrl}
                onChange={(event) => onPatchProvider({ baseUrl: event.target.value })}
                placeholder="https://api.example.com/v1"
                aria-label="服务商 API URL"
              />
            </label>
            <label style={{ display: "grid", gap: 3, fontSize: 12 }}>
              <span style={{ color: "var(--text-muted)" }}>API Key</span>
              <input
                value={group.apiKey}
                onChange={(event) => onPatchProvider({ apiKey: event.target.value })}
                placeholder="sk-..."
                type="password"
                aria-label="服务商 API Key"
              />
            </label>
          </div>

          {lanIp && lanUrl !== group.baseUrl && (
            <p className="field-hint" style={{ marginTop: 6 }}>
              用手机本机服务时可换成 {lanUrl}。
              <button
                type="button"
                className="btn"
                style={{ marginLeft: 6 }}
                onClick={() => onPatchProvider({ baseUrl: lanUrl })}
              >换成 {lanIp}</button>
            </p>
          )}

          {/* 合并提示（2026-12-01）：用户把这个地址改成与另一家等价时出现。
              🔴 只在「地址等价**且 Key 相同**」时提示 —— Key 不同绝不提，
              因为不同 Key 可能调不了对方的模型（用户明确指出的风险）。 */}
          {mergeHint ? (
            <div style={{
              marginTop: 8, padding: "8px 10px", borderRadius: 8,
              background: "rgba(208,154,42,0.14)",
              border: "1px solid rgba(208,154,42,0.42)",
              color: "#e5bf74", fontSize: 12, lineHeight: 1.6,
            }}>
              {mergeHint}
              {onMerge && (
                <button
                  type="button"
                  className="btn"
                  style={{ marginLeft: 8 }}
                  onClick={onMerge}
                >一并合并</button>
              )}
            </div>
          ) : null}

          <div style={{
            display: "flex", alignItems: "center", gap: 8, marginTop: 12, flexWrap: "wrap",
          }}>
            <strong style={{ fontSize: 13 }}>模型</strong>
            {onDiscover && (
              <button type="button" className="btn" onClick={onDiscover} disabled={discovering}>
                {discovering ? "读取中…" : "重新获取模型"}
              </button>
            )}
            <span style={{ flex: 1 }} />
            {(["chat", "image", "video", "audio"] as ModelKind[]).map((kind) => (
              <button
                key={kind}
                type="button"
                className="btn"
                onClick={() => onAddModel(kind)}
                title={`加一个${KIND_LABELS[kind]}模型`}
              >
                <Plus size={13} style={{ verticalAlign: "-2px", marginRight: 3 }} />
                {KIND_LABELS[kind]}
              </button>
            ))}
          </div>

          <div style={{ marginTop: 10, display: "grid", gap: 6 }}>
            {group.models.length === 0 && (
              <p className="field-hint">这家还没有模型，用右边的按钮加一个。</p>
            )}
            {group.models.map((model) => (
              <div
                key={`${model.slot}:${model.id}`}
                style={{
                  padding: "7px 10px", borderRadius: 8,
                  background: "rgba(255,255,255,0.03)",
                  border: "1px solid rgba(255,255,255,0.07)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  {/* 类别徽章放最左：用户要求"在对应模型的旁边标好"。 */}
                  <KindBadge kind={model.kind} />
                  <span style={{ flex: 1, fontSize: 13 }}>
                    {model.displayName || model.modelName || "未命名模型"}
                    {model.displayName && model.modelName && (
                      <span style={{ color: "var(--text-muted)", fontSize: 11, marginLeft: 6 }}>
                        {model.modelName}
                      </span>
                    )}
                  </span>
                  {SLOT_LABELS[model.slot] ? (
                    <span style={{ fontSize: 10, color: "var(--text-muted)" }}>
                      {SLOT_LABELS[model.slot]}
                    </span>
                  ) : null}
                  <button
                    type="button"
                    // 展开/收起这个模型的编辑区（就地编辑，不跳到别处 ——
                    // 下方那些能力区已经删了，没有"别处"可跳）。
                    onClick={() => {
                      const next = editingId === model.id ? null : model.id;
                      setEditingId(next);
                      onEditModel(model);
                    }}
                    title="展开编辑这个模型"
                    style={{
                      background: "transparent", border: "none",
                      color: "var(--text-muted)", cursor: "pointer", padding: 2,
                      display: "flex", alignItems: "center",
                    }}
                  >{editingId === model.id ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</button>
                  <button
                    type="button"
                    onClick={() => onRemoveModel(model)}
                    title="删除这个模型"
                    style={{
                      background: "transparent", border: "none", color: "#c98080",
                      cursor: "pointer", padding: 2, display: "flex", alignItems: "center",
                    }}
                  ><Trash2 size={13} /></button>
                </div>

                {/* 🔴 就地编辑（2026-12-01）：删掉「生图/视频/音频」三个能力区后，
                    模型细节必须能在这里改 —— 否则模型名、生图的自定义尺寸
                    就再也没有入口了（那是真实的能力丢失，不是版面问题）。 */}
                {editingId === model.id && (
                  <div style={{ marginTop: 8, display: "grid", gap: 6 }}>
                    <label style={{ display: "grid", gap: 3, fontSize: 12 }}>
                      <span style={{ color: "var(--text-muted)" }}>模型名（发给上游的那个 id）</span>
                      <input
                        value={model.modelName}
                        onChange={(event) => onPatchModel(model, {
                          modelName: event.target.value,
                        })}
                        placeholder="例如 gpt-image-2"
                        aria-label="模型名"
                      />
                    </label>
                    {model.slot === "chat" && (
                      <label>
                        Provider Profile
                        <select value={model.providerProfile || "openai_compatible"}
                          onChange={(event) => onPatchModel(model, { providerProfile: event.target.value })}>
                          <option value="openai_compatible">OpenAI 兼容</option>
                          <option value="claude_compatible">Claude 兼容</option>
                        </select>
                      </label>
                    )}
                    {model.slot === "chat" && (
                      <ChatModelCatalog models={model.models} modelName={model.modelName}
                        onChange={(patch) => onPatchModel(model, patch)} />
                    )}
                    <label style={{ display: "grid", gap: 3, fontSize: 12 }}>
                      <span style={{ color: "var(--text-muted)" }}>显示名（留空则用模型名）</span>
                      <input
                        value={model.displayName || ""}
                        onChange={(event) => onPatchModel(model, {
                          displayName: event.target.value,
                        })}
                        placeholder="给人看的名字"
                        aria-label="显示名"
                      />
                    </label>
                    {/* 生图模型才有这个开关：能否用自定义宽高。 */}
                    {model.kind === "image" && (
                      <label style={{
                        display: "flex", alignItems: "center", gap: 6, fontSize: 12,
                        color: "var(--text-muted)",
                      }}>
                        <input
                          type="checkbox"
                          checked={model.supportsCustomSize === true}
                          onChange={(event) => onPatchModel(model, {
                            supportsCustomSize: event.target.checked,
                          })}
                        />
                        支持自定义尺寸（不勾则用预设比例）
                      </label>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
