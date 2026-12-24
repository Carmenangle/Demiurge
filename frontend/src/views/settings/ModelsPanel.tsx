import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  Database, Eye, HardDrive, ListChecks, Plus, Search, Trash2, X,
} from "lucide-react";
import type { PanelProps } from "./GeneralPanel";
import {
  chatModelSource, modelDisplayName, remoteModelSource, OLLAMA_DEFAULT_BASE_URL,
  activeEmbedPreset, activeVlmPreset, addEmbedPreset, addVlmPreset,
  embedPresetName, removeEmbedPreset, removeVlmPreset, renameEmbedPreset, renameVlmPreset,
  normalizeChatModelCatalog,
  selectEmbedPreset, selectVlmPreset, vlmPresetName, withEmbedPatch, withVlmPatch,
  type AudioModel, type ChatModel, type ChatModelSource, type ImageModel, type VideoModel, type EmbedModel, type VlmModel,
} from "../../stores/settings";
import { groupCatalogEntries } from "../../lib/pluginChannelGroups";
import { discoverProviderModels } from "../../api/aiProviders";
import { filterModelNames } from "../../lib/modelSearch";
import { probeModel, type ModelProbeKind, type ModelProbeResult } from "../../api/modelProbe";
import { globalProxyAddress, resolveEndpointProxy } from "../../lib/modelProxy";
import { ProbeResultView } from "../../components/ModelProbeResultView";
import { OllamaModelPicker } from "../../components/OllamaModelPicker";
import { LocalGgufImport } from "../../components/LocalGgufImport";
import {
  applyChatLocalImport, applyVlmLocalImport, newChatModel, switchEmbedSource, switchVlmSource, videoDirectorCards,
} from "../../lib/modelSources";
import { useT } from "../../lib/i18n";
import { MOBILE_PROFILE, remoteActiveOnce, showLocalDesktopSettings } from "../../lib/mobileProfile";
// 服务商视图（2026-12-01「一家一家」）：派生分组 + 卡组件。
import {
  applyProviderPatch, findMergeCandidates, groupByProvider, mergeProviders,
  type ProviderGroup, type ProviderGroupModel, type ProviderModelRef,
} from "../../lib/providerGroups";
import type { ModelKind } from "../../lib/modelKind";
import { ProviderCard } from "./ProviderCard";
import { loadMobileLocalModels } from "../../api/mobileRemote";
import { LoopbackFix } from "./ModelLoopbackFix";

// 三档来源（2026-10-30）：云端 API / 本机 Ollama / 本地模型文件。三者的字段与默认值互不混用。
type RemoteSource = "api" | "ollama";
type SourceTab = RemoteSource | "local";

const EMBED_API_PRESETS = [
  { name: "智谱 云端", baseUrl: "https://open.bigmodel.cn/api/paas/v4", modelName: "embedding-3" },
  { name: "OpenAI 云端", baseUrl: "https://api.openai.com/v1", modelName: "text-embedding-3-small" },
];
const VLM_API_PRESETS = [
  { name: "智谱 GLM-4V", baseUrl: "https://open.bigmodel.cn/api/paas/v4", modelName: "glm-4v-flash" },
  { name: "OpenAI GPT-4o", baseUrl: "https://api.openai.com/v1", modelName: "gpt-4o" },
];
const EMBED_OLLAMA_MODELS = ["qwen3-embedding:latest"];
const VLM_OLLAMA_MODELS = ["qwen3vl:8b", "gemma4:latest"];

type CardModel = {
  id?: string;
  displayName?: string;
  source?: ChatModelSource;
  apiKey: string;
  baseUrl: string;
  modelName: string;
  /** 渠道卡内的模型目录（仅 chat 使用；见 `normalizeChatModelCatalog`）。 */
  models?: ChatModel["models"];
  providerProfile?: ChatModel["providerProfile"];
  proxyMode?: ChatModel["proxyMode"];
  proxyUrl?: string;
  ggufPath?: string;
  mmprojPath?: string;
  ollamaName?: string;
  supportsCustomSize?: boolean;
};

// 一张「模型卡」：来源不同，展示的必填项不同；API 卡保持原有全部字段（折叠在高级配置里）。
function ModelCard({ model, kind, source, onChange, onRemove, customSizeSupported, onCustomSizeSupport, globalProxyUrl, globalProxyEnabled, lanIp = "" }: {
  model: CardModel;
  kind: Exclude<ModelProbeKind, "embedding-local" | "reranker-local" | "chat-local" | "vlm-local">;
  source?: ChatModelSource;
  onChange: (patch: Partial<ChatModel>) => void;
  onRemove: () => void;
  customSizeSupported?: boolean;
  onCustomSizeSupport?: (enabled: boolean) => void;
  globalProxyUrl: string;
  globalProxyEnabled: boolean;
  /** 联机时手机的局域网地址（回环地址一键替换用）；空＝不提供替换。 */
  lanIp?: string;
}) {
  const [models, setModels] = useState<string[]>([]);
  /**
   * 最近一次「读取列表」拿到的显示名 / 渠道归属（2026-12-03）。
   *
   * 号池网关的模型 `id` 是内部代号（`smodel` / `dfmodel`），
   * `labels[id]` 才是厂家真名（`Sonus` / `DeepSeek-Flash`）。
   * **只用于显示与分组**：加进目录、发给上游的永远是 `id`。
   */
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [channels, setChannels] = useState<Record<string, string>>({});
  const [modelQuery, setModelQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [probe, setProbe] = useState<{ testing?: boolean; result?: ModelProbeResult }>({});

  const isChat = kind === "chat";
  const chatSource = isChat ? (source || chatModelSource(model)) : undefined;
  const isOllama = chatSource === "ollama";
  const isLocal = chatSource === "local";

  const discover = async () => {
    if (!model.baseUrl) { setErr("请先填 API URL"); return; }
    setLoading(true); setErr("");
    try {
      const r = await discoverProviderModels(model.baseUrl, model.apiKey);
      if (r.ok) {
        setModels(r.models);
        // 显示名与渠道（2026-12-03）：后端从上游 `name`/`label` 提取。
        // 缺席就是空对象 —— 此时前端退回 id，行为与以前一致。
        const nextLabels = r.labels || {};
        const nextChannels = r.channels || {};
        setLabels(nextLabels);
        setChannels(nextChannels);
        setModelQuery("");
        // 🔴 **回填已有目录条目的显示名**（2026-12-04 用户第三次报障）。
        //
        // 用户之前把 `dfmodel` 加进过目录，那条记录里 `label` 是空的 ——
        // `id` 一直没变，所以**光修后端不会让老条目变好**：
        // 它只会让"新加的"条目带上名字，老的继续显示代号。
        // 用户看到的还是 `dfmodel`，于是认为"又没修好"。
        //
        // 这里在每次读到列表时，给目录里缺 label 的条目补上，
        // 让历史数据也能自愈。只补**缺的**，不覆盖用户自己设过的名字。
        const catalog = model.models || [];
        const patched = catalog.map((entry) => {
          const upstreamLabel = nextLabels[entry.id];
          const upstreamChannel = nextChannels[entry.id];
          const next = { ...entry };
          if (!next.label && upstreamLabel) next.label = upstreamLabel;
          if (!next.channel && upstreamChannel) next.channel = upstreamChannel;
          return next;
        });
        const changed = patched.some((entry, index) =>
          entry.label !== catalog[index]?.label
          || entry.channel !== catalog[index]?.channel);
        if (changed) {
          onChange(normalizeChatModelCatalog({ ...model, models: patched }));
        }
      }
      else setErr(r.error || "读取失败");
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setLoading(false);
    }
  };
  const filteredModels = filterModelNames(models, modelQuery);

  /**
   * 渠道目录的两个动作（仅 chat）：加/删模型条目。
   *
   * 两条都必须同时维护 `models`（目录）与 `modelName`（当前选中）——对话链只读 `modelName`，
   * 两者一旦脱节，表现就是"目录里有但用不了"或"用的模型不在目录里"。
   * 统一走 `normalizeChatModelCatalog` 收口，避免第三处再写一份同样的拼接逻辑。
   */
  const addCatalogEntry = (modelId: string) => {
    // 🔴 `id` 永远是模型真名（调用键）；`label`/`channel` 只是显示用的附加信息。
    // 早先这里只写 `{ id }`，于是目录里显示的就是 `dfmodel` 这种内部代号，
    // 而用户明明是从「DeepSeek-Flash」这一项点进来的（2026-12-03 报障）。
    const entry: { id: string; label?: string; channel?: string } = { id: modelId };
    const label = labels[modelId];
    if (label && label !== modelId) entry.label = label;
    const channel = channels[modelId];
    if (channel) entry.channel = channel;
    const entries = [...(model.models || []), entry];
    onChange(normalizeChatModelCatalog({ ...model, models: entries, modelName: modelId }));
  };
  const removeCatalogEntry = (modelId: string) => {
    const entries = (model.models || []).filter((entry) => entry.id !== modelId);
    // 删掉的是当前模型 ⇒ 落到目录里剩下的第一个（可能为空，此时 modelName 也清空）。
    const nextName = modelId === model.modelName ? (entries[0]?.id || "") : model.modelName;
    onChange(normalizeChatModelCatalog({ ...model, models: entries, modelName: nextName }));
  };

  const test = async () => {
    setProbe({ testing: true });
    try {
      const result = await probeModel({
        kind,
        baseUrl: model.baseUrl,
        apiKey: model.apiKey,
        modelName: model.modelName,
        proxyUrl: resolveEndpointProxy(model.baseUrl, model.proxyMode, globalProxyUrl, globalProxyEnabled),
      });
      setProbe({ result });
    } catch (error) {
      setProbe({ result: { status: "error", message: (error as Error).message, billable: false } });
    }
  };

  return (
    <div className="image-model-card"
      // 给上层「服务商视图」一个跳转锚点：点模型 → 滚到这里编辑细节。
      id={`model-card-${kind}-${(model as { id?: string }).id ?? ""}`}>
      <div className="row-head">
        <div className="model-card-title">
          <strong>{modelDisplayName(model)}</strong>
          {isChat && (
            <span className={`model-source-chip ${chatSource}`}>
              {chatSource === "api" ? "云端 API" : chatSource === "ollama" ? "本机 Ollama" : "本地 GGUF"}
            </span>
          )}
        </div>
        <button className="icon-btn" style={{ background: "#d23b3b" }} onClick={onRemove}>
          <Trash2 size={14} />
        </button>
      </div>
      <div className="model-card-summary">
        <span>{model.modelName || (isLocal ? "未导入" : "未填写模型名称")}</span>
        <span>{isLocal
          ? (model.ggufPath?.trim() ? "本地文件已选" : "未选择文件")
          : model.baseUrl ? "接口已填写" : "接口未填写"}</span>
      </div>

      {isLocal && (
        <>
          <LocalGgufImport
            ggufPath={model.ggufPath}
            mmprojPath={model.mmprojPath}
            ollamaName={model.ollamaName}
            useVision={false}
            onPatch={(patch) => onChange(patch)}
            onImported={(name) => onChange(applyChatLocalImport(model, name))}
          />
          <p className="field-hint">
            当前使用：<strong>本机 Ollama</strong>（{model.baseUrl || OLLAMA_DEFAULT_BASE_URL}）
            {model.modelName ? `，模型 ${model.modelName}` : "；导入成功后自动填入模型名"}。
          </p>
        </>
      )}

      {isOllama && (
        <OllamaModelPicker
          baseUrl={model.baseUrl}
          modelName={model.modelName}
          apiKey={model.apiKey || "ollama"}
          capability="completion"
          urlExtra={<LoopbackFix baseUrl={model.baseUrl} lanIp={lanIp} onPick={(url) => onChange({ baseUrl: url })} />}
          onPatch={(patch) => onChange({ ...patch, source: "ollama", apiKey: "ollama", proxyMode: "off" })}
        />
      )}

      {isChat && !isOllama && !isLocal && (
        <details className="model-advanced">
          <summary>高级配置</summary>
          <div className="model-advanced-body">
            <div className="field">
              <label>显示名称</label>
              <input
                value={model.displayName || ""}
                onChange={(e) => onChange({ displayName: e.target.value })}
                placeholder={model.modelName ? `例如：${model.modelName} · 4K令牌` : "例如：GPT Image 2 · 4K令牌"}
              />
              <p className="field-hint">仅用于界面区分，不会作为模型参数发送。</p>
            </div>
            <div className="field">
              <label>API URL</label>
              <input value={model.baseUrl} onChange={(e) => onChange({ baseUrl: e.target.value })} placeholder="https://api.openai.com/v1" />
              <LoopbackFix baseUrl={model.baseUrl} lanIp={lanIp} onPick={(url) => onChange({ baseUrl: url })} />
            </div>
            <div className="field">
              <label>API Key</label>
              <input type="password" value={model.apiKey} onChange={(e) => onChange({ apiKey: e.target.value })} />
            </div>
            <div className="field">
              <label>连接代理</label>
              <select value={model.proxyMode || "inherit"} onChange={(e) => onChange({ proxyMode: e.target.value as "on" | "off" | "inherit" })}>
                <option value="on">使用代理</option>
                <option value="off">直连</option>
                <option value="inherit">继承全局</option>
              </select>
              <p className="field-hint">使用代理：始终使用全局代理地址；继承全局：跟随全局代理开关。</p>
            </div>
            <div className="field">
              <label>API 模型目录</label>
              <div style={{ display: "flex", gap: 6 }}>
                <input value={model.modelName} onChange={(e) => onChange({ modelName: e.target.value })} placeholder="gpt-4o" style={{ flex: 1 }} />
                <button className="btn" onClick={discover} disabled={loading} title="从该供应商读取可用模型列表">
                  <ListChecks size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                  {loading ? "读取中…" : "读取列表"}
                </button>
              </div>
              {/* 渠道卡（2026-11-29 用户定案 A）：一个 key+url 下可挂多个模型。选中即「加入目录并切为当前」，
                  不覆盖上一个——XD Pool 这类池子同渠道十几个模型，覆盖会逼用户一遍遍重拉。
                  带 channel 的条目按渠道分组显示（M3 第二段）：同模型不同渠道时分组才明确。 */}
              {(model.models?.length ?? 0) > 0 && (
                <div className="model-catalog" style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 4 }}>
                  {groupCatalogEntries(model.models || []).map((segment) => (
                    <div key={segment.key} style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                      {segment.key && (
                        <span className="field-hint" style={{ opacity: 0.75, minWidth: 96 }}>{segment.key}：</span>
                      )}
                      {segment.entries.map((entry) => {
                        const active = entry.id === model.modelName;
                        return (
                          <span
                            key={entry.id}
                            style={{
                              display: "inline-flex", alignItems: "center", gap: 2,
                              border: "1px solid var(--line, #3a3a44)", borderRadius: 6,
                              padding: "1px 4px", opacity: active ? 1 : 0.72,
                            }}
                          >
                            <button
                              type="button"
                              className="btn"
                              style={{ padding: "0 4px", border: "none", background: "transparent", fontWeight: active ? 700 : 400 }}
                              onClick={() => onChange({ modelName: entry.id })}
                              title={active ? "当前使用" : `切换到这个模型${entry.channel ? `（${entry.channel}）` : ""}`}
                            >
                              {entry.label || entry.id}
                            </button>
                            <button
                              type="button"
                              className="btn"
                              style={{ padding: "0 2px", border: "none", background: "transparent" }}
                              onClick={() => removeCatalogEntry(entry.id)}
                              title="从目录移除"
                              aria-label={`从目录移除 ${entry.id}`}
                            >
                              <X size={12} />
                            </button>
                          </span>
                        );
                      })}
                    </div>
                  ))}
                </div>
              )}
              {err && <p className="field-hint" style={{ color: "#d23b3b" }}>{err}</p>}
              {models.length > 0 && (
                <div className="model-list-picker">
                  <div className="model-list-tools">
                    <div className="model-list-search">
                      <Search size={14} aria-hidden="true" />
                      <input
                        value={modelQuery}
                        onChange={(e) => setModelQuery(e.target.value)}
                        placeholder="搜索模型名称…"
                        aria-label="搜索模型名称"
                      />
                      {modelQuery && (
                        <button type="button" onClick={() => setModelQuery("")} title="清空搜索" aria-label="清空模型搜索">
                          <X size={14} />
                        </button>
                      )}
                    </div>
                    <span>{filteredModels.length}/{models.length}</span>
                  </div>
                  <select
                    value=""
                    onChange={(e) => { if (e.target.value) addCatalogEntry(e.target.value); }}
                  >
                    <option value="">
                      {filteredModels.length > 0 ? "— 添加到目录 —" : "— 没有匹配的模型 —"}
                    </option>
                    {filteredModels.map((m) => (
                      // 显示名给人看，`value` 仍是 id（发给上游的是它）。
                      // 两者不同时把 id 也标出来，用户排查时不用猜。
                      <option key={m} value={m}>
                        {labels[m] && labels[m] !== m ? `${labels[m]}（${m}）` : m}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>
            <div className="field">
              <label>Provider Profile</label>
              <select value={model.providerProfile || "openai_compatible"}
                onChange={(e) => onChange({ providerProfile: e.target.value as ChatModel["providerProfile"] })}>
                <option value="openai_compatible">OpenAI 兼容</option>
                <option value="claude_compatible">Claude 兼容</option>
              </select>
              <p className="field-hint">
                按接口协议选择，不按模型名称选择；OpenAI 兼容代理即使运行 Claude 模型也选 OpenAI 兼容。
              </p>
            </div>
          </div>
        </details>
      )}

      {isOllama && (
        <details className="model-advanced">
          <summary>更多设置</summary>
          <div className="model-advanced-body">
            <div className="field">
              <label>显示名称</label>
              <input
                value={model.displayName || ""}
                onChange={(e) => onChange({ displayName: e.target.value })}
                placeholder={model.modelName || "仅用于界面区分"}
              />
            </div>
            <div className="field">
              <label>连接代理</label>
              <select value={model.proxyMode || "off"} onChange={(e) => onChange({ proxyMode: e.target.value as "on" | "off" | "inherit" })}>
                <option value="off">直连</option>
                <option value="on">使用代理</option>
                <option value="inherit">继承全局</option>
              </select>
              <p className="field-hint">Ollama 在本机时请保持直连；回环地址无论如何都不会走全局代理。</p>
            </div>
          </div>
        </details>
      )}

      {isLocal && (
        <details className="model-advanced">
          <summary>更多设置</summary>
          <div className="model-advanced-body">
            <div className="field">
              <label>显示名称</label>
              <input
                value={model.displayName || ""}
                onChange={(e) => onChange({ displayName: e.target.value })}
                placeholder={model.modelName || "仅用于界面区分"}
              />
            </div>
            <div className="field">
              <label>Ollama 服务地址</label>
              <input
                value={model.baseUrl}
                onChange={(e) => onChange({ baseUrl: e.target.value })}
                placeholder={OLLAMA_DEFAULT_BASE_URL}
              />
            </div>
          </div>
        </details>
      )}

      {isLocal ? (
        <div className="model-test-row">
          <button className="btn" type="button" onClick={test} disabled={probe.testing || !model.modelName}>
            {probe.testing ? "测试中…" : "测试模型"}
          </button>
          {!model.modelName && <span className="field-hint">导入到 Ollama 后即可测试。</span>}
          {probe.result && <ProbeResultView result={probe.result} />}
        </div>
      ) : (
        <div className="model-test-row">
          <button className="btn" type="button" onClick={test} disabled={probe.testing}>
            {probe.testing ? "测试中…" : "测试模型"}
          </button>
          {probe.result && <ProbeResultView result={probe.result} />}
        </div>
      )}

      {!isChat && (
        <details className="model-advanced">
          <summary>高级配置</summary>
          <div className="model-advanced-body">
            <div className="field">
              <label>显示名称</label>
              <input
                value={model.displayName || ""}
                onChange={(e) => onChange({ displayName: e.target.value })}
                placeholder={model.modelName ? `例如：${model.modelName} · 4K令牌` : "例如：GPT Image 2 · 4K令牌"}
              />
              <p className="field-hint">仅用于界面区分，不会作为模型参数发送。</p>
            </div>
            <div className="field">
              <label>API URL</label>
              <input value={model.baseUrl} onChange={(e) => onChange({ baseUrl: e.target.value })} placeholder="https://api.openai.com/v1" />
              <LoopbackFix baseUrl={model.baseUrl} lanIp={lanIp} onPick={(url) => onChange({ baseUrl: url })} />
            </div>
            <div className="field">
              <label>API Key</label>
              <input type="password" value={model.apiKey} onChange={(e) => onChange({ apiKey: e.target.value })} />
            </div>
            <div className="field">
              <label>连接代理</label>
              <select value={model.proxyMode || "inherit"} onChange={(e) => onChange({ proxyMode: e.target.value as "on" | "off" | "inherit" })}>
                <option value="on">使用代理</option>
                <option value="off">直连</option>
                <option value="inherit">继承全局</option>
              </select>
              <p className="field-hint">使用代理：始终使用全局代理地址；继承全局：跟随全局代理开关。</p>
            </div>
            <div className="field">
              <label>API 模型名称</label>
              <div style={{ display: "flex", gap: 6 }}>
                <input value={model.modelName} onChange={(e) => onChange({ modelName: e.target.value })} placeholder="gpt-4o" style={{ flex: 1 }} />
                <button className="btn" onClick={discover} disabled={loading} title="从该供应商读取可用模型列表">
                  <ListChecks size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                  {loading ? "读取中…" : "读取列表"}
                </button>
              </div>
              {err && <p className="field-hint" style={{ color: "#d23b3b" }}>{err}</p>}
              {models.length > 0 && (
                <div className="model-list-picker">
                  <div className="model-list-tools">
                    <div className="model-list-search">
                      <Search size={14} aria-hidden="true" />
                      <input
                        value={modelQuery}
                        onChange={(e) => setModelQuery(e.target.value)}
                        placeholder="搜索模型名称…"
                        aria-label="搜索模型名称"
                      />
                      {modelQuery && (
                        <button type="button" onClick={() => setModelQuery("")} title="清空搜索" aria-label="清空模型搜索">
                          <X size={14} />
                        </button>
                      )}
                    </div>
                    <span>{filteredModels.length}/{models.length}</span>
                  </div>
                  <select
                    value=""
                    onChange={(e) => { if (e.target.value) onChange({ modelName: e.target.value }); }}
                  >
                    <option value="">
                      {filteredModels.length > 0 ? "— 选择模型 —" : "— 没有匹配的模型 —"}
                    </option>
                    {filteredModels.map((m) => <option key={m} value={m}>{m}</option>)}
                  </select>
                </div>
              )}
            </div>
            {onCustomSizeSupport && (
              <label className="model-capability-toggle">
                <input
                  type="checkbox"
                  checked={customSizeSupported === true}
                  onChange={(event) => onCustomSizeSupport(event.target.checked)}
                />
                <span>上游支持任意图片尺寸</span>
              </label>
            )}
          </div>
        </details>
      )}
    </div>
  );
}

function CapabilityTitle({ icon, title, count, configured }: {
  icon: ReactNode; title: string; count: number; configured: boolean;
}) {
  return <div className="model-capability-title">
    <span className="model-capability-icon">{icon}</span>
    <span><strong>{title}</strong><small>{count ? `${count} 个配置` : "尚未配置"}</small></span>
    <span className={`model-capability-status ${configured ? "ready" : "idle"}`}>
      {configured ? "已配置" : "待配置"}
    </span>
  </div>;
}

function SourceTabs({ label, value, onChange }: {
  label: string; value: SourceTab; onChange: (next: SourceTab) => void;
}) {
  const items: { id: SourceTab; text: string }[] = [
    { id: "api", text: "API" },
    { id: "ollama", text: "Ollama" },
    { id: "local", text: "本地模型" },
  ];
  return (
    <div className="embedding-mode-tabs" role="group" aria-label={label}>
      {items.map((item) => (
        <button
          key={item.id}
          type="button"
          className={`btn${value === item.id ? " primary is-selected" : ""}`}
          aria-pressed={value === item.id}
          onClick={() => onChange(item.id)}
        >{item.text}</button>
      ))}
    </div>
  );
}

// 模型存档条（2026-11-07）：一档「为主」参与运行，其余存档只在切换时灌入单字段。
// 至少保留一档——删空会让「当前用哪个」无解。
function PresetBar({ label, options, activeId, onSelect, onAdd, onRemove }: {
  label: string;
  options: { id: string; name: string }[];
  activeId?: string;
  onSelect: (id: string) => void;
  onAdd: () => void;
  onRemove: () => void;
}) {
  return (
    <div className="model-preset-bar" role="group" aria-label={label}>
      <label>模型存档</label>
      <select
        value={activeId || ""}
        aria-label={`${label}·选择`}
        onChange={(e) => onSelect(e.target.value)}
      >
        {options.length === 0 && <option value="">（未建档）</option>}
        {options.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
      </select>
      <button className="btn" type="button" onClick={onAdd}>+ 新增存档</button>
      <button
        className="btn"
        type="button"
        onClick={onRemove}
        disabled={options.length <= 1}
        title={options.length <= 1 ? "至少保留一个存档" : "删除当前存档"}
      >删除</button>
    </div>
  );
}

function VideoDirectorSettings({ draft, setDraft }: PanelProps) {
  const { t } = useT();
  const cards = videoDirectorCards(draft.chatModels);
  const modelId = draft.videoDirectorModel ?? "";
  return (
    <div className="settings-section">
      <h3>{t("视频导演")}</h3>
      <label className="field">
        {t("视频导演模型")}
        <select value={modelId} aria-label={t("视频导演模型")} aria-describedby="video-director-model-hint"
          onChange={(event) => {
            const id = event.target.value;
            setDraft((current) => ({ ...current, videoDirectorModel: id }));
          }}>
          <option value="">{t("关闭（默认）")}</option>
          {modelId && !cards.some((card) => card.id === modelId) && (
            <option value={modelId} disabled>{t("所选对话模型卡不可用")}</option>
          )}
          {cards.map((card) => <option key={card.id} value={card.id}>{modelDisplayName(card) || card.id}</option>)}
        </select>
      </label>
      <p className="field-hint" id="video-director-model-hint">
        {t("全局分镜默认关闭。启用后，导演模型每段正文调用一次，沿用所选对话模型卡的配置。")}
      </p>
      <label className="field">
        {t("视频导演执行格式")}
        <select value={draft.videoDirectorProfile ?? ""} aria-label={t("视频导演执行格式")}
          aria-describedby="video-director-profile-hint" onChange={(event) => {
            const profile = event.target.value === "kling_4_5" ? "kling_4_5" : "";
            setDraft((current) => ({ ...current, videoDirectorProfile: profile }));
          }}>
          <option value="">{t("默认格式")}</option>
          <option value="kling_4_5">{t("可灵 4.5")}</option>
        </select>
      </label>
      <p className="field-hint" id="video-director-profile-hint">{t("可灵 4.5 格式适用于单首帧视频。")}</p>
    </div>
  );
}

export function ModelsPanel({ draft, setDraft }: PanelProps) {
  const [embedProbe, setEmbedProbe] = useState<{ testing?: boolean; result?: ModelProbeResult }>({});
  const [rerankerProbe, setRerankerProbe] = useState<{ testing?: boolean; result?: ModelProbeResult }>({});

  // 联机手机：提示模型设置归手机，并取手机局域网地址用于回环地址一键替换
  const [remotePeer, setRemotePeer] = useState(false);
  const [lanIp, setLanIp] = useState("");
  useEffect(() => {
    if (!MOBILE_PROFILE) return;
    let alive = true;
    void remoteActiveOnce().then((active) => {
      if (!alive || !active) return;
      setRemotePeer(true);
      loadMobileLocalModels()
        .then((state) => { if (alive) setLanIp(state.lan_ip || ""); })
        .catch(() => { /* 取不到就不提供一键替换 */ });
    });
    return () => { alive = false; };
  }, []);
  const setEmbed = (patch: Partial<EmbedModel>) =>
    setDraft((d) => withEmbedPatch(d, patch));

  const addChatModel = (source: ChatModelSource) =>
    setDraft((d) => ({ ...d, chatModels: [...d.chatModels, newChatModel(source)] }));
  const updateChatModel = (id: string, patch: Partial<ChatModel>) =>
    setDraft((d) => ({ ...d, chatModels: d.chatModels.map((m) => (m.id === id ? { ...m, ...patch } : m)) }));
  const removeChatModel = (id: string) =>
    setDraft((d) => ({ ...d, chatModels: d.chatModels.filter((m) => m.id !== id), activeChatModelId: d.activeChatModelId === id ? undefined : d.activeChatModelId }));

  // 生图 / 视频 / 音频只有"删除"还需要保留：新增与编辑已改由服务商卡
  // 的「+ 生图 / + 视频 / + 音频」和就地编辑接管（2026-12-01 精简）。
  const removeImageModel = (id: string) =>
    setDraft((d) => ({ ...d, imageModels: d.imageModels.filter((m) => m.id !== id), activeImageModelId: d.activeImageModelId === id ? undefined : d.activeImageModelId }));

  const removeVideoModel = (id: string) =>
    setDraft((d) => ({ ...d, videoModels: (d.videoModels || []).filter((m) => m.id !== id), activeVideoModelId: d.activeVideoModelId === id ? undefined : d.activeVideoModelId }));

  // 音频模型（2026-12-01 新增）：与视频同构。
  const removeAudioModel = (id: string) =>
    setDraft((d) => ({ ...d, audioModels: (d.audioModels || []).filter((m) => m.id !== id), activeAudioModelId: d.activeAudioModelId === id ? undefined : d.activeAudioModelId }));

  // ── 服务商视图（2026-12-01「一家一家」） ──────────────────────────────
  //
  // 🔴 这里做的是**派生视图**：仍写回 chatModels/imageModels/videoModels/
  // audioModels 四套数组，存储结构不变 —— 所有读它们的地方（ChatView、
  // 群聊、智能体）零改动。见 `lib/providerGroups.ts` 的模块文档。
  const providerGroups = useMemo(() => groupByProvider({
    chatModels: draft.chatModels as unknown as ProviderModelRef[],
    imageModels: draft.imageModels as unknown as ProviderModelRef[],
    videoModels: (draft.videoModels || []) as unknown as ProviderModelRef[],
    audioModels: (draft.audioModels || []) as unknown as ProviderModelRef[],
  }), [draft.chatModels, draft.imageModels, draft.videoModels, draft.audioModels]);

  //: 本地模型（Ollama / GGUF）—— 设置里单独一区，云端模型的 URL/Key
  //: 那套对它们不适用（2026-12-01 精简：只留服务商/本地/视觉大模型/Embedding）。
  const localChatModels = draft.chatModels.filter((model) => {
    const source = chatModelSource(model);
    return source === "local" || source === "ollama";
  });

  /** 改一家的 URL/Key/名字 → 同步到它名下所有模型。 */
  const patchProvider = (group: ProviderGroup, patch: {
    baseUrl?: string; apiKey?: string; customName?: string;
  }) => {
    setDraft((d) => applyProviderPatch(d, group, patch));
  };

  /** 删掉一家 → 连同名下所有模型。 */
  const removeProvider = (group: ProviderGroup) => {
    const ids = new Set(group.models.map((m) => `${m.slot}:${m.sourceId || m.id}`));
    setDraft((d) => {
      const keep = (slot: string, list: { id?: string }[] | undefined) =>
        (list || []).filter((m) => !ids.has(`${slot}:${m.id}`));
      return {
        ...d,
        chatModels: keep("chat", d.chatModels) as ChatModel[],
        imageModels: keep("image", d.imageModels) as ImageModel[],
        videoModels: keep("video", d.videoModels) as VideoModel[],
        audioModels: keep("audio", d.audioModels) as AudioModel[],
      };
    });
  };

  /** 删一家里的某个模型。 */
  const removeProviderModel = (model: ProviderGroupModel) => {
    const sourceId = model.sourceId || model.id;
    if (model.catalogId && model.slot === "chat") {
      setDraft((d) => ({
        ...d,
        chatModels: d.chatModels.map((card) => card.id !== sourceId ? card
          : normalizeChatModelCatalog({
            ...card,
            models: (card.models || []).filter((entry) => entry.id !== model.catalogId),
          })),
      }));
      return;
    }
    if (model.slot === "chat") removeChatModel(sourceId);
    else if (model.slot === "image") removeImageModel(sourceId);
    else if (model.slot === "video") removeVideoModel(sourceId);
    else removeAudioModel(sourceId);
  };

  /** 给一家加一个某类别的模型（继承这家的 URL 与 Key）。 */
  const addProviderModel = (group: ProviderGroup, kind: ModelKind) => {
    const base = {
      id: crypto.randomUUID(),
      apiKey: group.apiKey,
      baseUrl: group.baseUrl,
      modelName: "新模型",
      proxyMode: "inherit" as const,
    };
    setDraft((d) => {
      if (kind === "image") return { ...d, imageModels: [...d.imageModels, base] };
      if (kind === "video") return { ...d, videoModels: [...(d.videoModels || []), base] };
      if (kind === "audio") return { ...d, audioModels: [...(d.audioModels || []), base] };
      // vision/ppt/embedding 都进对话数组（chat 是通用入口）。
      return { ...d, chatModels: [...d.chatModels, { ...base, source: "api" as ChatModelSource }] };
    });
  };

  /** 新增一家空白服务商（先给一个空对话模型占位，用户填 URL/Key 后再生效）。 */
  const addBlankProvider = () => {
    setDraft((d) => ({
      ...d,
      chatModels: [...d.chatModels, {
        id: crypto.randomUUID(), apiKey: "", baseUrl: "",
        modelName: "新模型", proxyMode: "inherit" as const, source: "api" as ChatModelSource,
      }],
    }));
  };

  /**
   * 点模型 → 展开服务商卡里的编辑区。
   *
   * 2026-12-01 精简后，「生图/视频/音频」三个能力区已删除，
   * 所以这里**没有"下方卡片"可跳**了 —— 编辑改成就地展开
   * （展开状态由 `ProviderCard` 自己管）。这个回调保留为语义占位。
   */
  const jumpToModel = (_model: ProviderGroupModel) => {
    // 就地编辑在 ProviderCard 内完成；这里暂时不需要动作。
  };

  /**
   * 就地改某个模型的细节（2026-12-01）。
   *
   * 为什么现在必须有：删掉那三个能力区后，卡片里的「模型名」和
   * 「生图自定义尺寸开关」就没有别的入口了。不在这里补上就是
   * **功能丢失**，不是版面简化。
   */
  const patchModel = (model: ProviderGroupModel, patch: Record<string, unknown>) => {
    setDraft((d) => {
      const sourceId = model.sourceId || model.id;
      if (model.catalogId && model.slot === "chat") {
        return {
          ...d,
          chatModels: d.chatModels.map((card) => {
            if (card.id !== sourceId) return card;
            const nextCatalog = (card.models || []).map((entry) => entry.id === model.catalogId
              ? { ...entry, ...(patch.modelName ? { id: String(patch.modelName) } : {}),
                  ...(patch.displayName !== undefined ? { label: String(patch.displayName) } : {}) }
              : entry);
            const nextCurrent = patch.modelName ? String(patch.modelName) : card.modelName;
            return normalizeChatModelCatalog({ ...card, modelName: nextCurrent, models: nextCatalog });
          }),
        };
      }
      const apply = (list: { id?: string }[] | undefined) =>
        (list || []).map((one) => (one.id === sourceId ? { ...one, ...patch } : one));
      if (model.slot === "chat") return { ...d, chatModels: apply(d.chatModels) as ChatModel[] };
      if (model.slot === "image") return { ...d, imageModels: apply(d.imageModels) as ImageModel[] };
      if (model.slot === "video") return { ...d, videoModels: apply(d.videoModels) as VideoModel[] };
      return { ...d, audioModels: apply(d.audioModels) as AudioModel[] };
    });
  };

  /**
   * 合并候选（2026-12-01 用户要求）。
   *
   * 用户把 `https://gateway.example.com/` 改成 `https://gateway.example.com/v1` 时，
   * 若另一家 Key 相同就提示合并 —— **Key 不同绝不提示**
   * （用户明确说不同 Key 可能调不了对方的模型）。
   */
  const mergeCandidatesOf = (group: ProviderGroup): ProviderGroup | null => {
    const found = findMergeCandidates(providerGroups, group.key);
    return found.length ? found[0].source : null;
  };

  /** 真的合并：把另一家的模型并到这家。 */
  const mergeInto = (target: ProviderGroup, source: ProviderGroup) => {
    setDraft((d) => {
      // 四套数组类型不同（`ChatModel` 的 id 可空、`ImageModel` 不可），
      // 所以分开调各自那次，避免联合返回类型漏到 Settings 上。
      const chat = mergeProviders(
        { chatModels: d.chatModels, imageModels: [], videoModels: [], audioModels: [] },
        source, target).chatModels;
      const image = mergeProviders(
        { chatModels: [], imageModels: d.imageModels, videoModels: [], audioModels: [] },
        source, target).imageModels;
      const video = mergeProviders(
        { chatModels: [], imageModels: [], videoModels: d.videoModels || [], audioModels: [] },
        source, target).videoModels;
      const audio = mergeProviders(
        { chatModels: [], imageModels: [], videoModels: [], audioModels: d.audioModels || [] },
        source, target).audioModels;
      return {
        ...d,
        chatModels: chat, imageModels: image, videoModels: video, audioModels: audio,
      };
    });
  };

  const testEmbed = async () => {
    setEmbedProbe({ testing: true });
    try {
      const result = await probeModel(draft.embedModel.mode === "local"
        ? { kind: "embedding-local", modelDir: draft.embedModel.modelDir }
        : { kind: "embedding", baseUrl: draft.embedModel.baseUrl, apiKey: draft.embedModel.apiKey,
            modelName: draft.embedModel.modelName,
            proxyUrl: resolveEndpointProxy(
              draft.embedModel.baseUrl, draft.embedModel.proxyMode,
              globalProxyAddress(draft), draft.proxyEnabled,
            ) });
      setEmbedProbe({ result });
    } catch (error) {
      setEmbedProbe({ result: { status: "error", message: (error as Error).message, billable: false } });
    }
  };

  const testReranker = async () => {
    setRerankerProbe({ testing: true });
    try {
      const result = await probeModel({ kind: "reranker-local", modelDir: draft.embedModel.rerankerDir });
      setRerankerProbe({ result });
    } catch (error) {
      setRerankerProbe({ result: { status: "error", message: (error as Error).message, billable: false } });
    }
  };

  const embedSource = remoteModelSource(draft.embedModel);
  const embedTab: SourceTab = draft.embedModel.mode === "local" ? "local" : embedSource;
  const setEmbedTab = (tab: SourceTab) => {
    if (tab === "local") { setEmbed({ mode: "local" }); return; }
    setEmbed(switchEmbedSource(draft.embedModel, tab));
  };

  const embedProvider = (() => {
    if (draft.embedModel.mode === "local") return "本地模型文件";
    if (embedSource === "ollama") return "本机 Ollama";
    const u = (draft.embedModel.baseUrl || "").toLowerCase();
    if (u.includes("bigmodel.cn")) return "云端智谱";
    if (u.includes("openai.com")) return "云端 OpenAI";
    if (!u.trim()) return "未配置";
    return "自定义 / 中转";
  })();

  const setVlm = (patch: Partial<VlmModel>) =>
    setDraft((d) => withVlmPatch(d, patch));

  const [vlmProbe, setVlmProbe] = useState<{ testing?: boolean; result?: ModelProbeResult }>({});

  const testVlm = async () => {
    setVlmProbe({ testing: true });
    try {
      const result = await probeModel(draft.vlmModel.mode === "local"
        ? { kind: "vlm-local", ggufPath: draft.vlmModel.ggufPath }
        : {
            kind: "vlm",
            baseUrl: draft.vlmModel.baseUrl,
            apiKey: draft.vlmModel.apiKey,
            modelName: draft.vlmModel.modelName,
            proxyUrl: resolveEndpointProxy(
              draft.vlmModel.baseUrl, draft.vlmModel.proxyMode,
              globalProxyAddress(draft), draft.proxyEnabled,
            ),
          });
      setVlmProbe({ result });
    } catch (error) {
      setVlmProbe({ result: { status: "error", message: (error as Error).message, billable: false } });
    }
  };

  const vlmSource = remoteModelSource(draft.vlmModel);
  const vlmTab: SourceTab = draft.vlmModel.mode === "local" ? "local" : vlmSource;
  const setVlmTab = (tab: SourceTab) => {
    if (tab === "local") { setVlm({ mode: "local" }); return; }
    setVlm(switchVlmSource(draft.vlmModel, tab));
  };

  const vlmProvider = (() => {
    if (draft.vlmModel.mode === "local") return "本地模型（GGUF，导入 Ollama）";
    if (vlmSource === "ollama") return "本机 Ollama";
    const u = (draft.vlmModel.baseUrl || "").toLowerCase();
    if (u.includes("bigmodel.cn")) return "云端智谱";
    if (u.includes("openai.com")) return "云端 OpenAI";
    if (!u.trim()) return "未配置";
    return "自定义 / 中转";
  })();

  const vlmPresets = draft.vlmPresets || [];
  const activeVlm = activeVlmPreset(draft);
  const embedPresets = draft.embedPresets || [];
  const activeEmbed = activeEmbedPreset(draft);

  return (
    <>
      {remotePeer && (
        <div className="settings-section" style={{ marginBottom: 12 }}>
          <p className="field-hint" style={{ margin: 0 }}>
            <strong>联机中：这里的模型设置只存手机。</strong>
            手机上的对话 / 生图 / 视频 / RAG 都用这份配置（随请求交给电脑执行），电脑自己的模型配置不受影响；
            Embedding 没填可用配置时会自动改用电脑的嵌入设置。
            地址里的回环地址由执行端（电脑）解释：127.0.0.1 指电脑自己；模型服务跑在手机上时，
            点地址下方的「用这个地址」换成手机局域网地址。
          </p>
        </div>
      )}
    <div className="model-capability-grid">
      <p className="field-hint model-probe-notice">
        模型测试只做无计费连接/模型目录探测；不会调用聊天、Embedding、图片或视频生成。填写本地目录时会执行一次本地最小推理。
      </p>
      {showLocalDesktopSettings(window.location) && <VideoDirectorSettings draft={draft} setDraft={setDraft} />}

      {/* ══ 服务商视图（2026-12-01 用户要求「一家一家的格式」）══════════════
          以前同一个服务商要在对话/生图/视频三处各填一遍 URL+Key，
          改地址得改三处。上面这个视图按 `(URL, Key)` 聚成一家，
          改一处同步到名下所有模型。

          下方保留原来的「按能力」分区作为**高级模式**：
          Ollama / 本地 GGUF / 嵌入模型这些有专属字段的配置放那里更合适，
          硬塞进服务商卡反而更乱。 */}
      <div className="settings-section">
        <div className="model-capability-head">
          <CapabilityTitle
            icon={<Database size={18} />}
            title="服务商"
            count={providerGroups.length}
            configured={providerGroups.some((g) => Boolean(g.baseUrl && g.models.length))}
          />
          <button className="btn" onClick={addBlankProvider}>
            <Plus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />添加服务商
          </button>
        </div>
        <p className="field-hint" style={{ marginTop: 8 }}>
          一家（一个 URL + Key）可以挂多个模型，每家的地址与密钥<strong>只填一次</strong>。
          每个模型旁边标了它的类别（对话 / 生图 / 视频 / 音频 / PPT），
          类别会先按模型名自动识别，也可以手动改。
        </p>
        <div style={{ marginTop: 12 }}>
          {providerGroups.length === 0 && (
            <p className="field-hint">还没有服务商，点右上角「添加服务商」，或在下方按能力添加。</p>
          )}
          {providerGroups.map((group) => {
            const mergeSource = mergeCandidatesOf(group);
            return (
            <ProviderCard
              key={group.models[0]?.sourceId || group.models[0]?.id || group.key}
              group={group}
              lanIp={lanIp}
              mergeHint={mergeSource
                ? `这个地址和「${mergeSource.name}」等价（且 Key 相同），`
                  + `要把它的 ${mergeSource.models.length} 个模型一并合并过来吗？`
                : null}
              onMerge={mergeSource ? () => mergeInto(group, mergeSource) : undefined}
              onPatchProvider={(patch) => patchProvider(group, patch)}
              onRemoveProvider={() => removeProvider(group)}
              onEditModel={(model) => jumpToModel(model)}
              onPatchModel={(model, patch) => patchModel(model, patch)}
              onRemoveModel={(model) => removeProviderModel(model)}
              onAddModel={(kind) => addProviderModel(group, kind)}
            />
            );
          })}
        </div>
      </div>

      {/* ══ 本地模型（2026-12-01 用户要求精简设置结构）══════════════════════
          原来这里是「对话 / 生图 / 视频 / 音频」四个独立能力区。
          用户原话：

          > 设置模型中的服务商其实可以把对话,生图,视频,音频等添加渠道都不用了,
          > 只需要服务商,本地模型,视觉大模型,Embedding 这四个就可以了

          道理是对的：**云端模型都在「服务商」里配**（一家一个 URL+Key，
          卡内挂多类别模型），下面再按能力各列一遍是重复的。
          而本地模型（Ollama / GGUF）没有 URL+Key 那套，塞进服务商卡反而别扭 ——
          所以单独一区。

          🔴 只列 `source` 为 `local` / `ollama` 的对话模型；
          云端（`api`）的那些已经在服务商视图里，这里不再重复。 */}
      <div className="settings-section model-capability-card">
        <div className="model-capability-head">
          <CapabilityTitle
            icon={<HardDrive size={18} />}
            title="本地模型"
            count={localChatModels.length}
            configured={localChatModels.some((model) => Boolean(model.modelName))}
          />
          <div className="model-add-group">
            <button className="btn" onClick={() => addChatModel("api")}>
              <Plus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />API
            </button>
            <button className="btn" onClick={() => addChatModel("ollama")}>
              <Plus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />Ollama
            </button>
            <button className="btn" onClick={() => addChatModel("local")}>
              <Plus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />本地模型
            </button>
          </div>
        </div>
        <p className="field-hint" style={{ marginTop: 8 }}>
          跑在本机的模型：<strong>Ollama</strong>（已装好直接用）或
          <strong>本地 GGUF</strong>（导入本机 Ollama）。不需要 URL 与密钥。
          云端模型请在上方「服务商」里配。
        </p>
        <div style={{ marginTop: 12 }}>
          {localChatModels.length === 0 && (
            <p className="field-hint">
              还没有本地模型。云端（API）模型请在上方「服务商」里添加。
            </p>
          )}
          {localChatModels.map((m) => (
            <ModelCard
              key={m.id}
              model={m}
              kind="chat"
              source={chatModelSource(m)}
              onChange={(p) => updateChatModel(m.id!, p)}
              onRemove={() => removeChatModel(m.id!)}
              globalProxyUrl={globalProxyAddress(draft)}
              globalProxyEnabled={draft.proxyEnabled}
              lanIp={lanIp}
            />
          ))}
        </div>
      </div>

      {/* 生图 / 视频 / 音频 区已移除（2026-12-01 用户要求精简）：
          这三类云端模型现在统一在「服务商」卡里按类别添加 ——
          一家的 URL/Key 只填一次，卡内挂多类别模型。
          再按能力各列一遍是重复的。 */}

      {/* 视觉大模型（Visual CI 验收） */}
      <div className="settings-section model-capability-card">
        <div className="model-capability-head">
          <CapabilityTitle icon={<Eye size={18} />} title="视觉大模型" count={vlmPresets.length}
            configured={draft.vlmModel.mode === "local"
              // 本地 GGUF 光有路径还不够——必须先「导入 Ollama」拿到 ollamaName 才真能用，
              // 否则会误显示「已配置」而实际调不动（2026-10-18 用户实锤）。
              ? Boolean(draft.vlmModel.ggufPath && draft.vlmModel.ollamaName)
              : Boolean(draft.vlmModel.baseUrl && draft.vlmModel.modelName)} />
        </div>
        <p className="field-hint" style={{ margin: "0 0 10px" }}>
          用于 Visual CI 自动验收插画（检查人物/动作/场景/噪点）。来源三选一：<strong>云端 API</strong>、
          <strong>本机 Ollama</strong>、<strong>本地模型（GGUF）</strong>——本地文件会导入本机 Ollama 运行，全程不走云。
        </p>
        <PresetBar
          label="视觉大模型存档"
          options={vlmPresets.map((p) => ({ id: p.id, name: vlmPresetName(p) }))}
          activeId={activeVlm?.id}
          onSelect={(id) => setDraft((d) => selectVlmPreset(d, id))}
          onAdd={() => setDraft(addVlmPreset)}
          onRemove={() => { if (activeVlm) setDraft((d) => removeVlmPreset(d, activeVlm.id)); }}
        />
        <SourceTabs label="视觉大模型来源" value={vlmTab} onChange={setVlmTab} />
        <details className="model-advanced embedding-advanced">
          <summary>连接与模型配置</summary>
          <div className="model-advanced-body">
            {activeVlm && (
              <div className="field">
                <label>存档名称</label>
                <input
                  value={activeVlm.name}
                  onChange={(e) => setDraft((d) => renameVlmPreset(d, activeVlm.id, e.target.value))}
                  placeholder="例如：云端 GLM-4V / 本机 Qwen3-VL"
                />
                <p className="field-hint">选中的存档就是「为主」：Visual CI 验收与 GBC 打标都用它。</p>
              </div>
            )}
            {vlmTab === "api" && <>
              <div style={{ display: "flex", gap: 8, marginBottom: 10, flexWrap: "wrap" }}>
                {VLM_API_PRESETS.map((p) => (
                  <button key={p.name} className="btn" onClick={() => setVlm({ mode: "remote", source: "api", baseUrl: p.baseUrl, modelName: p.modelName, apiKey: "", proxyMode: "inherit" })}>{p.name}</button>
                ))}
              </div>
              <p style={{ fontSize: 12, margin: "0 0 10px" }}>当前使用：<strong>{vlmProvider}</strong></p>
              <div className="field"><label>API URL</label><input value={draft.vlmModel.baseUrl} onChange={(e) => setVlm({ baseUrl: e.target.value })} placeholder="https://open.bigmodel.cn/api/paas/v4" />
                <LoopbackFix baseUrl={draft.vlmModel.baseUrl} lanIp={lanIp} onPick={(url) => setVlm({ baseUrl: url })} />
              </div>
              <div className="field"><label>API Key</label><input type="password" value={draft.vlmModel.apiKey} onChange={(e) => setVlm({ apiKey: e.target.value })} /></div>
              <div className="field">
                <label>连接代理</label>
                <select value={draft.vlmModel.proxyMode || "inherit"} onChange={(e) => setVlm({ proxyMode: e.target.value as "on" | "off" | "inherit" })}>
                  <option value="on">使用代理</option>
                  <option value="off">直连</option>
                  <option value="inherit">继承全局</option>
                </select>
              </div>
              <div className="field"><label>模型名称</label><input value={draft.vlmModel.modelName} onChange={(e) => setVlm({ modelName: e.target.value })} placeholder="glm-4v-flash / gpt-4o" /></div>
            </>}
            {vlmTab === "ollama" && <>
              <p style={{ fontSize: 12, margin: "0 0 10px" }}>当前使用：<strong>{vlmProvider}</strong></p>
              <OllamaModelPicker
                baseUrl={draft.vlmModel.baseUrl}
                modelName={draft.vlmModel.modelName}
                apiKey={draft.vlmModel.apiKey || "ollama"}
                presets={VLM_OLLAMA_MODELS}
                capability="vision"
                urlExtra={<LoopbackFix baseUrl={draft.vlmModel.baseUrl} lanIp={lanIp} onPick={(url) => setVlm({ baseUrl: url })} />}
                onPatch={(patch) => setVlm({ mode: "remote", source: "ollama", apiKey: "ollama", proxyMode: "off", ...patch })}
              />
            </>}
            {vlmTab === "local" && <>
              <LocalGgufImport
                ggufPath={draft.vlmModel.ggufPath}
                mmprojPath={draft.vlmModel.mmprojPath}
                ollamaName={draft.vlmModel.ollamaName}
                useVision
                onPatch={(patch) => setVlm(patch)}
                onImported={(name) => setVlm(applyVlmLocalImport(name))}
              />
              <p className="field-hint" style={{ marginTop: 6 }}>
                「本地模型」只是 GGUF 文件入口：导入成功后会自动切到 Ollama 档并填好模型名，之后保存即可使用。
              </p>
            </>}
            {vlmTab !== "local" && (
              <div className="model-test-row">
                <button className="btn" type="button" onClick={testVlm} disabled={vlmProbe.testing}>
                  {vlmProbe.testing ? "检测中…" : "测试视觉模型"}
                </button>
                {vlmProbe.result && <ProbeResultView result={vlmProbe.result} />}
              </div>
            )}
          </div>
        </details>
      </div>

      {/* 嵌入模型 */}
      <div className="settings-section model-capability-card">
        <div className="model-capability-head">
          <CapabilityTitle icon={<Database size={18} />} title="Embedding" count={embedPresets.length}
            configured={draft.embedModel.mode === "local" ? Boolean(draft.embedModel.modelDir) : Boolean(draft.embedModel.baseUrl && draft.embedModel.modelName)} />
        </div>
        <p className="field-hint" style={{ margin: "0 0 10px" }}>
          用于把仓库资料/生成历史向量化检索。来源三选一：<strong>云端 API</strong>（智谱 embedding-3 / OpenAI text-embedding-3）、
          <strong>本机 Ollama</strong>（如 qwen3-embedding）、<strong>本地模型文件</strong>（SentenceTransformer 目录）。
        </p>
        <PresetBar
          label="嵌入模型存档"
          options={embedPresets.map((p) => ({ id: p.id, name: embedPresetName(p) }))}
          activeId={activeEmbed?.id}
          onSelect={(id) => setDraft((d) => selectEmbedPreset(d, id))}
          onAdd={() => setDraft(addEmbedPreset)}
          onRemove={() => { if (activeEmbed) setDraft((d) => removeEmbedPreset(d, activeEmbed.id)); }}
        />
        <SourceTabs label="嵌入模型来源" value={embedTab} onChange={setEmbedTab} />
        <details className="model-advanced embedding-advanced">
          <summary>连接、模型目录与 Reranker 高级配置</summary>
          <div className="model-advanced-body">
            {activeEmbed && (
              <div className="field">
                <label>存档名称</label>
                <input
                  value={activeEmbed.name}
                  onChange={(e) => setDraft((d) => renameEmbedPreset(d, activeEmbed.id, e.target.value))}
                  placeholder="例如：云端 embedding-3 / 本机 qwen3-embedding"
                />
                <p className="field-hint">选中的存档就是「为主」：RAG 检索与知识库都用它。</p>
              </div>
            )}
            {embedTab === "api" && <>
              <div style={{ display: "flex", gap: 8, marginBottom: 10, flexWrap: "wrap" }}>
                {EMBED_API_PRESETS.map((p) => (
                  <button key={p.name} className="btn" onClick={() => setEmbed({ mode: "remote", source: "api", baseUrl: p.baseUrl, modelName: p.modelName, apiKey: "", proxyMode: "inherit" })}>{p.name}</button>
                ))}
              </div>
              <p style={{ fontSize: 12, margin: "0 0 10px" }}>当前使用：<strong>{embedProvider}</strong></p>
              <div className="field"><label>API URL</label><input value={draft.embedModel.baseUrl} onChange={(e) => setEmbed({ baseUrl: e.target.value })} placeholder="https://open.bigmodel.cn/api/paas/v4" />
                <LoopbackFix baseUrl={draft.embedModel.baseUrl} lanIp={lanIp} onPick={(url) => setEmbed({ baseUrl: url })} />
              </div>
              <div className="field"><label>API Key</label><input type="password" value={draft.embedModel.apiKey} onChange={(e) => setEmbed({ apiKey: e.target.value })} /></div>
              <div className="field">
                <label>连接代理</label>
                <select value={draft.embedModel.proxyMode || "inherit"} onChange={(e) => setEmbed({ proxyMode: e.target.value as "on" | "off" | "inherit" })}>
                  <option value="on">使用代理</option>
                  <option value="off">直连</option>
                  <option value="inherit">继承全局</option>
                </select>
              </div>
              <div className="field"><label>模型名称</label><input value={draft.embedModel.modelName} onChange={(e) => setEmbed({ modelName: e.target.value })} placeholder="embedding-3" /></div>
            </>}
            {embedTab === "ollama" && <>
              <p style={{ fontSize: 12, margin: "0 0 10px" }}>当前使用：<strong>{embedProvider}</strong></p>
              <OllamaModelPicker
                baseUrl={draft.embedModel.baseUrl}
                modelName={draft.embedModel.modelName}
                apiKey={draft.embedModel.apiKey || "ollama"}
                presets={EMBED_OLLAMA_MODELS}
                capability="embedding"
                urlExtra={<LoopbackFix baseUrl={draft.embedModel.baseUrl} lanIp={lanIp} onPick={(url) => setEmbed({ baseUrl: url })} />}
                onPatch={(patch) => setEmbed({ mode: "remote", source: "ollama", apiKey: "ollama", proxyMode: "off", ...patch })}
              />
            </>}
            {embedTab === "local" && (
              <div className="field">
                <label>本地嵌入模型文件夹</label>
                <input
                  value={draft.embedModel.modelDir || ""}
                  onChange={(e) => setEmbed({ modelDir: e.target.value })}
                  placeholder="项目目录\\backend\\data\\models\\embedding"
                />
                <p className="field-hint">本地模型文件直接由后端加载（SentenceTransformer 目录），不会调用上方 API 配置。</p>
              </div>
            )}
            <div className="model-test-row">
              <button className="btn" type="button" onClick={testEmbed} disabled={embedProbe.testing}>
                {embedProbe.testing ? "测试中…" : "测试嵌入模型"}
              </button>
              {embedProbe.result && <ProbeResultView result={embedProbe.result} />}
            </div>
            <div className="field">
              <label>Reranker 模型文件夹（可选）</label>
              <input
                value={draft.embedModel.rerankerDir || ""}
                onChange={(e) => setEmbed({ rerankerDir: e.target.value })}
                placeholder="完整 RAG 版留空使用内置模型；源码版填写本机模型目录"
              />
              <p className="field-hint">填写已下载的 Cross-Encoder 模型目录，推荐 Qwen3-Reranker-0.6B；模型不随 GitHub 发布包提供，首次使用需安装本地 RAG 可选依赖。NVIDIA 显卡需安装 CUDA 版 PyTorch，否则仅验证文件并自动回退混合检索。</p>
            </div>
            <div className="model-test-row">
              <button className="btn" type="button" onClick={testReranker} disabled={rerankerProbe.testing}>
                {rerankerProbe.testing ? "测试中…" : "测试 Reranker"}
              </button>
              {rerankerProbe.result && <ProbeResultView result={rerankerProbe.result} />}
            </div>
          </div>
        </details>
      </div>
    </div>
    </>
  );
}
