import { useEffect, useState } from "react";
import { Palette, FolderCog, BrainCircuit, Sparkles, Blocks, Puzzle, KeyRound, Bot, Settings2, ArrowLeftRight, Package } from "lucide-react";
import { useRef } from "react";
import { applyTheme, exportSettings, importSettings, type Settings } from "../../stores/settings";
import { setUiLang, useT } from "../../lib/i18n";
import { registerComfyHost, saveComfyConfig, unregisterComfyHost } from "../../api/comfyui";
import { diffComfyHosts } from "../../lib/comfyMachines";
import { syncMobileComfyHost } from "../../lib/mobileProfile";
import {
  auditOutputPath, migrateOutputPath, type OutputPathAudit,
} from "../../api/assets";
import { AlertModal, ConfirmModal } from "../../components/Modal";
import { GeneralPanel } from "./GeneralPanel";
import { PathsPanel } from "./PathsPanel";
import { ModelsPanel } from "./ModelsPanel";
import { StylePanel } from "./StylePanel";
import { McpPanel } from "./McpPanel";
import { SkillsPanel } from "./SkillsPanel";
import { PluginsPanel } from "./PluginsPanel";
import { configuredModelTiers } from "../../lib/pluginTiers";
import { isProviderAlreadyAdded, mergeProviderModels, pluginProviderToChatModel } from "../../lib/pluginProviderCard";
import { getPluginGatewayKey } from "../../api/plugins";
import type { PluginProvider } from "../../types";
import { TokensPanel } from "./TokensPanel";
import { AgentPanel } from "./AgentPanel";
import { MiscPanel } from "./MiscPanel";
import { DeviceSyncPanel } from "./DeviceSyncPanel";

interface Props {
  settings: Settings;
  update: (patch: Partial<Settings>) => void;
  /** 打开时要落的左侧导航项 id（空串/未识别 = 默认「外观」）。P15：未配置仓库文件夹的引导弹窗直达「paths」。 */
  initialSection?: string;
  /** 小节切换回写路由（#/settings/<panel>）；缺省时只改本页状态。返回键退小节靠它。 */
  onSectionChange?: (panel: string) => void;
  onOutputPathMigrated?: (oldDir: string, newDir: string) => void;
}

// 左侧导航项：分组 + 图标。id 对应右侧渲染的面板。label/group 为中文原文键，渲染时经 t() 翻译。
type NavId = "general" | "agent" | "paths" | "misc" | "sync" | "models" | "style" | "mcp" | "skills" | "plugins" | "tokens";
const NAV: { group: string; items: { id: NavId; label: string; icon: typeof Palette }[] }[] = [
  { group: "常规", items: [
    { id: "general", label: "外观", icon: Palette },
    { id: "agent", label: "智能体", icon: Bot },
    { id: "paths", label: "路径与代理", icon: FolderCog },
    { id: "misc", label: "通用", icon: Settings2 },
    { id: "sync", label: "离线资源同步", icon: ArrowLeftRight },
  ] },
  { group: "模型与服务", items: [
    { id: "models", label: "模型", icon: BrainCircuit },
    { id: "style", label: "提示词模版", icon: Sparkles },
  ] },
  { group: "扩展", items: [
    { id: "mcp", label: "MCP 服务器", icon: Blocks },
    { id: "skills", label: "技能扩展", icon: Puzzle },
    { id: "plugins", label: "插件", icon: Package },
  ] },
  { group: "凭证", items: [
    { id: "tokens", label: "下载令牌", icon: KeyRound },
  ] },
];

function sizeText(bytes: number) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function isNavId(value: string | undefined): value is NavId {
  return NAV.some((g) => g.items.some((item) => item.id === value));
}

export function SettingsView({ settings, update, initialSection, onSectionChange, onOutputPathMigrated }: Props) {
  const { t } = useT();
  // 草稿：编辑都改这里，保存才写回，取消则丢弃（与原 Modal 一致）
  const [draft, setDraft] = useState<Settings>(settings);

  /**
   * 插件页「添加到对话模型」：把 `provider_endpoint` 降级成一张标准 api 卡。
   *
   * 不新增模型来源、不改对话链——只是往 `draft.chatModels` 追加一条普通卡，
   * 用户复核后照常点保存。重复添加在这里再挡一次（按钮本身也会置灰）。
   *
   * 🔴 **建卡时要把网关口令填上**（2026-12-04 用户报「模型能选就是用不了」）：
   * 早先 `pluginProviderToChatModel` 把 `apiKey` 写死为空串
   * （"插件拿不到密钥"的安全设计），但号池网关的 `/v1/*` 要求网关 key。
   * 结果是「探测模型」能过（它走核心代取口令）、真发对话却
   * `401 网关 key 无效` —— 用户完全想不到是卡上少了 key。
   *
   * 核心只对**回环网关**返回口令（外部网关返回空串，仍需用户自己填）。
   */
  const handleAddPluginProvider = (provider: PluginProvider) => {
    if (isProviderAlreadyAdded(draft.chatModels, provider.base_url)) return;
    const card = pluginProviderToChatModel(provider, crypto.randomUUID());
    // 先建卡（用户立刻能看到），再异步补 key：取不到就保持空串，
    // **不阻塞也不假装成功**。
    setDraft((current) => ({
      ...current,
      chatModels: [...current.chatModels, card],
      activeChatModelId: card.id,
    }));
    if (card.apiKey) return;
    void getPluginGatewayKey(card.baseUrl)
      .then((result) => {
        const key = (result?.key || "").trim();
        if (!key) return;
        setDraft((current) => ({
          ...current,
          chatModels: current.chatModels.map((item) =>
            item.id === card.id ? { ...item, apiKey: key } : item),
        }));
      })
      .catch(() => {
        // 取不到就保持空串：用户仍可手动填，不弹错误打断建卡流程。
      });
  };

  /**
   * 探测到的模型列表灌进**该网关已存在的那张卡**的目录（渠道卡，定案 A）。
   *
   * 找不到卡就什么都不做（用户还没「添加到对话模型」）——不偷偷替用户建卡。
   */
  const handleAdoptProviderModels = (provider: PluginProvider, models: string[]) => {
    const wanted = (provider.base_url || "").trim().replace(/\/+$/, "").toLowerCase();
    setDraft((current) => ({
      ...current,
      chatModels: current.chatModels.map((card) =>
        (card.baseUrl || "").trim().replace(/\/+$/, "").toLowerCase() === wanted
          ? mergeProviderModels(card, models)
          : card),
    }));
  };
  // 初始面板：P15 引导弹窗可指定「paths」直达；未指定或值非法时退回「外观」（与改前一致）
  const [active, setActive] = useState<NavId>(() =>
    isNavId(initialSection) ? initialSection : "general");
  // 小节现在也是路由（#/settings/<panel>）：返回键/前进把 initialSection 改回去时，
  // 本页必须跟着换面板，否则「退了一格但画面不动」——正是这次要修的病。
  useEffect(() => {
    if (isNavId(initialSection)) setActive(initialSection);
  }, [initialSection]);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [pathReview, setPathReview] = useState<{
    audit: OutputPathAudit;
    next: Settings;
    oldDir: string;
    newDir: string;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [exportKeys, setExportKeys] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const onImportFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";  // 允许重复选同一文件
    if (!file) return;
    try {
      const next = importSettings(await file.text());
      setDraft(next);  // 回填草稿：用户可复核后再点保存
    } catch (reason) {
      setError(t("导入失败：{msg}", { msg: (reason as Error).message }));
    }
  };

  const onExport = () => {
    const json = exportSettings(settings, exportKeys);
    const blob = new Blob([json], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `demiurge-settings${exportKeys ? "-with-keys" : ""}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  // 主题与语言在设置页即时预览；未保存离开时恢复当前已保存值。
  useEffect(() => {
    applyTheme(draft.theme);
    return () => applyTheme(settings.theme);
  }, [draft.theme, settings.theme]);
  useEffect(() => {
    setUiLang(draft.uiLang ?? "zh");
    return () => setUiLang(settings.uiLang ?? "zh");
  }, [draft.uiLang, settings.uiLang]);

  // 保存后同步后端（尽力而为，失败不打断保存）：① 配置文件落盘 + 默认地址进白名单；
  // ② 地址簿额外机台的增减与白名单对账。失败合成一条提示——否则用户只会在提交生成时
  // 撞见「不在允许范围内」。
  const syncComfyHosts = (prev: Settings, next: Settings) => {
    const { added, removed } = diffComfyHosts(prev, next);
    void (async () => {
      const problems: string[] = [];
      try {
        const res = await saveComfyConfig(next.comfyuiPath, next.comfyuiUrl, next.comfyuiPython);
        if (res.register_error) problems.push(t("默认地址：{msg}", { msg: res.register_error }));
      } catch { /* 配置落盘失败不影响下面的白名单对账 */ }
      for (const url of added) {
        try {
          await registerComfyHost(url);
        } catch (reason) {
          problems.push(t("{url}：{msg}", { url, msg: (reason as Error).message }));
          break;  // 通常是格式或上限问题，后面的多半同样失败，不再连打
        }
      }
      for (const url of removed) await unregisterComfyHost(url).catch(() => {});
      if (problems.length > 0) {
        setError(t("设置已保存，但 ComfyUI 地址没能全部登记进白名单（走这些地址生成会被拒绝，请修正后重新保存）：{problems}", { problems: problems.join(t("；")) }));
      }
    })();
  };

  const commitSave = (next: Settings, migrated?: { oldDir: string; newDir: string }) => {
    if (migrated) onOutputPathMigrated?.(migrated.oldDir, migrated.newDir);
    update(next);
    syncComfyHosts(settings, next);
    syncMobileComfyHost(next.comfyuiUrl);  // 手机端联机：登记 PC 主机进后端白名单（PC 构建直通）
    setSaved(true);
    setTimeout(() => setSaved(false), 1800);
  };

  const onSave = async () => {
    if (busy) return;
    const oldDir = settings.outputDir.trim();
    const newDir = draft.outputDir.trim();
    if (oldDir === newDir) {
      commitSave(draft);
      return;
    }
    if (!oldDir) {
      commitSave(draft);
      return;
    }
    setBusy(true);
    try {
      const audit = await auditOutputPath(oldDir, newDir);
      if (!audit.changed) {
        commitSave(draft);
        return;
      }
      if (audit.file_count === 0) {
        // 无可迁移文件（作品文件夹为空/不存在）。仅当还有裂图记录才拦截，否则直接切换。
        if (audit.asset_count === 0 && audit.missing_count > 0) {
          setError(t("旧路径下没有可迁移的文件，并有 {count} 条裂图记录。请先在资产库清理缺失记录。", { count: audit.missing_count }));
        } else {
          commitSave(draft);
        }
        return;
      }
      if (audit.conflict_count > 0) {
        setError(t("新路径中有 {count} 个同名但内容不同的文件。为避免覆盖，已取消保存，请更换目录或处理冲突。", { count: audit.conflict_count }));
        return;
      }
      setPathReview({ audit, next: { ...draft }, oldDir, newDir });
    } catch (reason) {
      setError(t("输出路径审查失败：{msg}", { msg: (reason as Error).message }));
    } finally {
      setBusy(false);
    }
  };

  const confirmMigration = async () => {
    if (!pathReview || busy) return;
    setBusy(true);
    try {
      const result = await migrateOutputPath(pathReview.oldDir, pathReview.newDir);
      const migrated = { oldDir: pathReview.oldDir, newDir: pathReview.newDir };
      const next = pathReview.next;
      setPathReview(null);
      commitSave(next, migrated);
      if (result.delete_failures > 0) {
        setError(t("资产已迁移且引用已更新，但有 {count} 个旧文件未能删除，可稍后手动清理。", { count: result.delete_failures }));
      }
    } catch (reason) {
      setPathReview(null);
      setError(t("资产迁移失败，输出路径未保存：{msg}", { msg: (reason as Error).message }));
    } finally {
      setBusy(false);
    }
  };

  const dirty = JSON.stringify(draft) !== JSON.stringify(settings);
  const selectSection = (id: NavId) => {
    setActive(id);
    onSectionChange?.(id);
  };

  return (
    <div className="settings-page">
      <label className="settings-portrait-picker">
        <span>{t("设置")}</span>
        <select value={active} onChange={(event) => {
          const id = event.currentTarget.value;
          if (isNavId(id)) selectSection(id);
        }}>
          {NAV.map((g) => (
            <optgroup label={t(g.group)} key={g.group}>
              {g.items.map((it) => <option value={it.id} key={it.id}>{t(it.label)}</option>)}
            </optgroup>
          ))}
        </select>
      </label>
      <aside className="settings-nav">
        {NAV.map((g) => (
          <div className="settings-nav-group" key={g.group}>
            <div className="settings-nav-title">{t(g.group)}</div>
            {g.items.map((it) => (
              <button
                key={it.id}
                className={active === it.id ? "settings-nav-item active" : "settings-nav-item"}
                aria-current={active === it.id ? "page" : undefined}
                onClick={() => selectSection(it.id)}
              >
                <it.icon size={16} /> {t(it.label)}
              </button>
            ))}
          </div>
        ))}
      </aside>

      <div className="settings-content">
        <div className="settings-content-body">
          {active === "general" && <GeneralPanel draft={draft} setDraft={setDraft} />}
          {active === "agent" && <AgentPanel draft={draft} setDraft={setDraft} />}
          {active === "paths" && <PathsPanel draft={draft} setDraft={setDraft} />}
          {active === "models" && <ModelsPanel draft={draft} setDraft={setDraft} />}
          {active === "style" && <StylePanel draft={draft} setDraft={setDraft} />}
          {active === "mcp" && <McpPanel />}
          {active === "skills" && <SkillsPanel />}
          {active === "plugins" && (
            <PluginsPanel
              configuredModels={configuredModelTiers(draft)}
              existingChatModels={draft.chatModels}
              onAddProvider={handleAddPluginProvider}
              onAdoptProviderModels={handleAdoptProviderModels}
            />
          )}
          {active === "tokens" && <TokensPanel draft={draft} setDraft={setDraft} />}
          {active === "misc" && <MiscPanel draft={draft} setDraft={setDraft} />}
          {active === "sync" && <DeviceSyncPanel />}
        </div>
        <div className="settings-footer">
          {active !== "sync" && (
            <>
              <label className="settings-export-opt" title={t("勾选后导出文件包含 API 密钥与下载令牌明文，请仅在可信环境保存")}>
                <input type="checkbox" checked={exportKeys} onChange={(e) => setExportKeys(e.target.checked)} />
                {t("保留密钥")}
              </label>
              <button className="btn" onClick={onExport} title={t("仅导出设置为 JSON 文件，不含角色卡/世界书/预设等资源")}>{t("导出设置")}</button>
              <button className="btn" onClick={() => fileRef.current?.click()} title={t("仅从 JSON 文件回填设置（回填到草稿，需再点保存）")}>{t("导入设置")}</button>
              <input ref={fileRef} type="file" accept="application/json,.json" hidden onChange={onImportFile} />
            </>
          )}
          {dirty && <span className="settings-dirty">{t("有未保存的更改")}</span>}
          {saved && <span className="settings-saved">{t("已保存")}</span>}
          <button className="btn" disabled={!dirty || busy} onClick={onSave}>
            {busy && !pathReview ? t("审查中…") : t("保存")}
          </button>
        </div>
      </div>
      {pathReview && (
        <ConfirmModal
          title={t("迁移资产库图片？")}
          message={t("旧路径下有 {assets} 条资产记录，共 {files} 个可迁移文件（{size}）。切换路径前将完整复制到新目录，并同步资产库、对话记录和仓库封面。", {
            assets: pathReview.audit.asset_count,
            files: pathReview.audit.file_count,
            size: sizeText(pathReview.audit.total_bytes),
          }) + (pathReview.audit.missing_count > 0
            ? t("另有 {count} 个文件已经缺失，将保留原记录并跳过。", { count: pathReview.audit.missing_count })
            : "")}
          confirmText={t("迁移并保存")}
          busy={busy}
          onConfirm={confirmMigration}
          onCancel={() => setPathReview(null)}
        />
      )}
      {error && <AlertModal title={t("设置操作未完成")} message={error} onClose={() => setError(null)} />}
    </div>
  );
}
