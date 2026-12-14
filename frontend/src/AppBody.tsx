import { lazy, useState } from "react";
import { isPluginNavSection, type NavSection, type WorkMode } from "./lib/viewRouting";
import { configuredModelTiers } from "./lib/pluginTiers";
import { activeUserPersona, type useSettings } from "./stores/settings";
import { type Repo, type RepoBinding, type useRepos } from "./stores/repos";
import { type Generation } from "./api/ai/rag";
import { SectionPlaceholder } from "./modes/SectionPlaceholder";
import { PluginSectionView } from "./modes/PluginSectionView";
import { saveSnapshot, chatAppend, type InspirationCardAsset } from "./api/ai";
import { createScenarioSnapshot, forkScenarioSnapshot, listScenarioSnapshots } from "./api/scenario";
import { createScenarioBranch, branchChatState, branchMediaInsertPresets } from "./lib/scenarioBranchRuntime";
import { SendToChatModal, type SendPayload } from "./components/SendToChatModal";
import { pushInspirationsToCanvas, pushInspirationsToChat } from "./lib/inspirationInsert";
const SettingsView = lazy(() => import("./views/settings/SettingsView").then((m) => ({ default: m.SettingsView })));
const WorkflowTemplates = lazy(() => import("./pages/WorkflowTemplates").then((m) => ({ default: m.WorkflowTemplates })));
const ModelDownload = lazy(() => import("./pages/ModelDownload").then((m) => ({ default: m.ModelDownload })));
const CharacterCards = lazy(() => import("./pages/CharacterCards").then((m) => ({ default: m.CharacterCards })));
const WorldBook = lazy(() => import("./pages/WorldBook").then((m) => ({ default: m.WorldBook })));
const NodeIndexView = lazy(() => import("./views/NodeIndexView").then((m) => ({ default: m.NodeIndexView })));
const AIBuildView = lazy(() => import("./views/AIBuildView").then((m) => ({ default: m.AIBuildView })));
const NodeManagerView = lazy(() => import("./views/NodeManagerView").then((m) => ({ default: m.NodeManagerView })));
const LoraTriggersTab = lazy(() => import("./views/tools/LoraTriggersTab").then((m) => ({ default: m.LoraTriggersTab })));
const ToolsView = lazy(() => import("./views/ToolsView").then((m) => ({ default: m.ToolsView })));
const ReposView = lazy(() => import("./views/repos/RepoViews").then((m) => ({ default: m.ReposView })));
const RepoDetailView = lazy(() => import("./views/repos/RepoViews").then((m) => ({ default: m.RepoDetailView })));
const HomeLauncher = lazy(() => import("./components/HomeLauncher").then((m) => ({ default: m.HomeLauncher })));
const AssetsView = lazy(() => import("./views/PlaceholderViews").then((m) => ({ default: m.AssetsView })));
const WebMaterialsView = lazy(() => import("./views/WebMaterialsView").then((m) => ({ default: m.WebMaterialsView })));
const ChatView = lazy(() => import("./views/ChatView").then((m) => ({ default: m.ChatView })));
const NewcomerGuideView = lazy(() => import("./views/NewcomerGuideView").then((m) => ({ default: m.NewcomerGuideView })));

export interface AppBodyProps {
  settingsOpen: boolean;
  /** 打开设置时要落的左侧导航项 id（空串 = SettingsView 默认「外观」）。P15 引导弹窗用。 */
  settingsSection: string;
  /** 设置左侧导航切换：由 App 写进 #/settings/<panel>，返回键才退得出单个小节 */
  onSettingsSection: (panel: string) => void;
  section: NavSection;
  subView: string | null;
  workMode: WorkMode;
  activeWork: Repo | null;
  selectedRepo: Repo | null;
  recentWorks: Repo[];
  topRepos: Repo[];
  /** 全量仓库表（大仓库+作品）：首页最近资产的查询范围与来源标签数据源 */
  repos: Repo[];
  /** 仓库表恢复完成前首页不区分首跑/老用户，避免引导面板闪换。 */
  reposHydrated: boolean;
  settingsStore: ReturnType<typeof useSettings>;
  settings: ReturnType<typeof useSettings>["settings"];
  relocateOutputPath: ReturnType<typeof useRepos>["relocateOutputPath"];
  setCover: ReturnType<typeof useRepos>["setCover"];
  setGeneratedCover: ReturnType<typeof useRepos>["setGeneratedCover"];
  updateRepo: ReturnType<typeof useRepos>["updateRepo"];
  childrenOf: ReturnType<typeof useRepos>["childrenOf"];
  coverOf: ReturnType<typeof useRepos>["coverOf"];
  browseRepoId: string | null;
  setBrowseRepoId: (id: string | null) => void;
  onNewRepo: () => void;
  onNewSub: (id: string) => void;
  onRename: (repo: Repo) => void;
  onBind: (repo: Repo) => void;
  onDelete: (repo: Repo) => void;
  onOpenWork: (repoId: string, workId: string) => void;
  onClearRepo: () => void;
  /** 首页入口卡跳转：切到指定管理区子页（如 assets/character-cards） */
  onGoSection: (section: NavSection, subView: string) => void;
  /** 首页资产卡点击深链（2026-11-18）：置焦点并切到资产库；App 同时写 hash 让返回键可回首页 */
  onOpenHomeAsset: (gen: Generation) => void;
  /** 一次性的「打开该资产详情」焦点；AssetsView 消费（落 scope + 开弹窗）后由 App 清空 */
  assetFocus: Generation | null;
  onConsumeAssetFocus: () => void;
  /** 首页入口卡「预设」：打开偏置预设弹窗 */
  onOpenPreset: () => void;
  addCardWork: (cardName: string) => { parentId: string; childId: string };
  addBranch: (parentId: string, binding?: Partial<RepoBinding>, branchId?: string) => string;
  marketSearch: string;
  setMarketSearch: (query: string) => void;
}

export function AppBody(props: AppBodyProps) {
  const { settingsStore, settings } = props;
  // 发送至对话框/对话：弹仓库选框 → chatAppend 落盘到目标作品对话
  const [sendTarget, setSendTarget] = useState<{
    title: string;
    payload: SendPayload;
    insertInput?: boolean;                     // 灵感卡「插入输入框」模式（不落盘，push 到输入框）
    insertCards?: InspirationCardAsset[];      // 待插入输入框的灵感卡
  } | null>(null);
  const handleSendDone = (repo?: Repo) => {
    const target = sendTarget;
    setSendTarget(null);
    // 插入输入框模式：push 到全局缓存 + 跳转到目标作品（画布/对话共用输入框，挂载后消费）
    if (target?.insertInput && repo && target.insertCards) {
      const attachments = target.insertCards.map((c) => ({
        id: c.id,
        title: c.title,
        content: c.content,
        imageUrl: c.cover_url || "",
        sourceUrl: c.images?.[0]?.source_url || c.cover_url || "",
      }));
      pushInspirationsToChat(attachments);
      if (repo.parentId) props.onOpenWork(repo.parentId, repo.id);
    }
  };
  if (props.settingsOpen) {
    return <SettingsView settings={settings} update={settingsStore.update}
      initialSection={props.settingsSection} onSectionChange={props.onSettingsSection}
      onOutputPathMigrated={props.relocateOutputPath} />;
  }

  if (props.section === "home") {
    if (props.activeWork) {
      const activeWork = props.activeWork;
      // 画布/对话切换在 ChatView 内部管理（内容区切换，功能栏恒定）；所有模式统一渲染 ChatView
      return (
        <ChatView key={activeWork.id} repo={activeWork} workMode={props.workMode}
        settings={settings} update={settingsStore.update} presets={settingsStore}
        setCover={props.setCover} setGeneratedCover={props.setGeneratedCover}
        updateRepo={(patch) => props.updateRepo(activeWork.id, patch)}
        onBranch={async (binding, messages, isLatest) => {
          const parentId = activeWork.parentId;
          if (!parentId) return;
          try {
            const result = await createScenarioBranch({
              outputDir: settings.outputDir, sourceRepoId: activeWork.id, parentId,
              binding, messages, isLatest,
            }, {
              saveMessages: saveSnapshot,
              listSnapshots: listScenarioSnapshots,
              createSnapshot: createScenarioSnapshot,
              forkSnapshot: forkScenarioSnapshot,
              addBranch: props.addBranch,
              persistMessages: (repoId, value) => {
                try { localStorage.setItem(`laf_chat_${repoId}`, JSON.stringify(value)); } catch { /* 超额忽略 */ }
              },
              openWork: props.onOpenWork,
              newId: () => crypto.randomUUID(),
            });
            if (result.status === "missing_snapshot") {
              window.alert("该历史回合没有完整世界状态快照，已拒绝创建状态错位的分支。");
            } else if (result.status === "created") {
              // 分支延续源作品的多元数据插入设置与聊天展示状态；聊天/群聊记录由后端随分叉复制。
              const mediaInsert = branchMediaInsertPresets(
                settings.mediaInsert, activeWork.id, result.childId,
              );
              if (mediaInsert) settingsStore.update({ mediaInsert });
              const chatState = branchChatState(activeWork);
              if (Object.keys(chatState).length) props.updateRepo(result.childId, chatState);
            }
          } catch (error) {
            window.alert(`完整分支创建失败：${error instanceof Error ? error.message : String(error)}`);
          }
        }} />
      );
    }
    if (props.selectedRepo) {
      const selectedRepo = props.selectedRepo;
      return <RepoDetailView repo={selectedRepo} children={props.childrenOf(selectedRepo.id)}
        coverOf={props.coverOf} settings={settings} onBack={props.onClearRepo}
        onOpen={(work) => props.onOpenWork(selectedRepo.id, work.id)}
        onRename={props.onRename} onBind={props.onBind} onDelete={props.onDelete}
        onNewSub={() => props.onNewSub(selectedRepo.id)}
        onBrowseCards={() => props.onGoSection("assets", "character-cards")}
        onGeneratedCover={props.setGeneratedCover} />;
    }
    return <HomeLauncher
      hydrated={props.reposHydrated}
      repos={props.repos}
      topRepos={props.topRepos}
      recentWorks={props.recentWorks}
      settings={settings}
      coverOf={props.coverOf}
      onCharacterCards={() => props.onGoSection("assets", "character-cards")}
      onWorldbook={() => props.onGoSection("assets", "worldbook")}
      onPreset={props.onOpenPreset}
      onNewRepo={props.onNewRepo}
      onOpenWork={props.onOpenWork}
      onBrowseWorks={() => props.onGoSection("assets", "works")}
      onBrowseAssets={() => props.onGoSection("assets", "generations")}
      onOpenAsset={props.onOpenHomeAsset}
      onGuide={() => props.onGoSection("guide", "quick-start")}
      onSettings={props.onSettingsSection} />;
  }

  if (props.section === "assets") {
    if (props.subView === "works") {
      const browseRepo = props.browseRepoId
        ? props.childrenOf(undefined).find((repo) => repo.id === props.browseRepoId)
        : null;
      if (browseRepo) {
        return <RepoDetailView repo={browseRepo} children={props.childrenOf(browseRepo.id)}
          coverOf={props.coverOf} settings={settings} onBack={() => props.setBrowseRepoId(null)}
          onOpen={(repo) => repo.parentId
            ? props.onOpenWork(repo.parentId, repo.id)
            : props.setBrowseRepoId(repo.id)}
          onRename={props.onRename} onBind={props.onBind} onDelete={props.onDelete}
          onNewSub={() => props.onNewSub(browseRepo.id)}
          onBrowseCards={() => props.onGoSection("assets", "character-cards")}
          onGeneratedCover={props.setGeneratedCover} />;
      }
      return <ReposView repos={props.childrenOf(undefined)} title="作品仓库"
        coverOf={props.coverOf} onOpen={(repo) => props.setBrowseRepoId(repo.id)}
        onRename={props.onRename} onBind={props.onBind} onDelete={props.onDelete}
        onNew={props.onNewRepo} childrenOf={props.childrenOf} settings={settings}
        onGeneratedCover={props.setGeneratedCover} />;
    }
    if (props.subView === "generations") return (
      <>
        <AssetsView
          onSendToChat={(g) => setSendTarget({
            title: "发送至对话框",
            payload: {
              text: "", images: [g.image_url],
              // 溯源元数据随发送入库：资产库详情的「模板 / 模型 / LoRA」靠它
              templateName: g.templateName || g.template_name || "",
              modelName: g.modelName || g.model_name || "",
              loraNames: (Array.isArray(g.loraNames) && g.loraNames.length > 0)
                ? g.loraNames.join(", ") : (g.lora_names || ""),
            },
          })}
          onSendAsRecipe={(g) => {
            const recipe = [
              g.prompt ? `提示词：${g.prompt}` : "",
              g.description ? `描述：${g.description}` : "",
            ].filter(Boolean).join("\n");
            setSendTarget({
              title: "发送至对话",
              payload: {
                text: recipe, images: [g.image_url], prompt: g.prompt || "",
                templateName: g.templateName || g.template_name || "",
                modelName: g.modelName || g.model_name || "",
                loraNames: (Array.isArray(g.loraNames) && g.loraNames.length > 0)
                  ? g.loraNames.join(", ") : (g.lora_names || ""),
              },
            });
          }}
          onBatchSendToCanvas={(items) => setSendTarget({ title: "发送至画布", payload: { text: "", images: items.map((g) => g.image_url) } })}
          focusAsset={props.assetFocus}
          onConsumeFocus={props.onConsumeAssetFocus}
        />
        {sendTarget && (
          <SendToChatModal
            title={sendTarget.title}
            payload={sendTarget.payload}
            onDone={handleSendDone}
            onCancel={handleSendDone}
          />
        )}
      </>
    );
    if (props.subView === "web-materials") return (
      <>
        <WebMaterialsView
          outputDir={settings.outputDir}
          onSendToCanvas={(items) => setSendTarget({ title: "发送至画布", payload: { text: "", images: items.map((m) => m.url) } })}
          onSendToChat={(m) => setSendTarget({ title: "发送至对话框", payload: { text: "", images: [m.url] } })}
          onSendAsRecipe={(m) => {
            // 与资产库「发送至对话」同构：图 + 可读文本（素材没有提示词，用来源/标签/搜索词替代）
            const recipe = [
              m.provider ? `来源：${m.provider}` : "",
              m.source_url ? `来源页：${m.source_url}` : "",
              (m.tags || []).length ? `标签：${(m.tags || []).join(", ")}` : "",
              m.query ? `搜索词：${m.query}` : "",
            ].filter(Boolean).join("\n");
            setSendTarget({ title: "发送至对话", payload: { text: recipe, images: [m.url] } });
          }}
          // 2026-10-18：批量选择的两个发送入口（此前只有发送至画布）
          onBatchSendToChat={(items) => setSendTarget({
            title: "发送至对话框", payload: { text: "", images: items.map((m) => m.url) },
          })}
          onBatchSendAsRecipe={(items) => {
            const recipe = items.map((m, i) => [
              `#${i + 1}${m.title ? ` ${m.title}` : ""}`,
              m.provider ? `来源：${m.provider}` : "",
              m.source_url ? `来源页：${m.source_url}` : "",
              (m.tags || []).length ? `标签：${(m.tags || []).join(", ")}` : "",
              m.query ? `搜索词：${m.query}` : "",
            ].filter(Boolean).join("\n")).join("\n\n");
            setSendTarget({ title: "发送至对话", payload: { text: recipe, images: items.map((m) => m.url) } });
          }}
          onSendInspirationToChat={(cards) => {
            // 灵感卡「插入输入框」：选作品后 push 到该作品输入框（画布/对话共用），可继续编辑后发送
            setSendTarget({
              title: "插入输入框",
              payload: { text: "", images: [] },
              insertInput: true,
              insertCards: cards,
            });
          }}
          onSendInspirationToCanvas={(cards) => {
            // 灵感卡发送画布：走「缓存 + 通知」通道（画布未挂载也不丢，切到画布自动出现）
            pushInspirationsToCanvas(cards.map((c) => ({
              id: c.id, title: c.title, content: c.content,
              imageUrl: c.cover_url || "",
            })));
          }}
        />
        {sendTarget && (
          <SendToChatModal
            title={sendTarget.title}
            payload={sendTarget.payload}
            onDone={handleSendDone}
            onCancel={() => setSendTarget(null)}
            insertInput={sendTarget.insertInput}
          />
        )}
      </>
    );
    if (props.subView === "character-cards") {
      const persona = activeUserPersona(settings);
      return <CharacterCards characterDir={settings.characterDir} outputDir={settings.outputDir}
        worldbookDir={settings.worldbookDir} persona={{ name: persona.name, content: persona.content }}
        onOpenCard={(cardName) => {
          const { parentId, childId } = props.addCardWork(cardName);
          props.onOpenWork(parentId, childId);
        }} />;
    }
    if (props.subView === "worldbook") {
      return <WorldBook characterDir={settings.characterDir} worldbookDir={settings.worldbookDir} />;
    }
    return <SectionPlaceholder section={props.section} subView={props.subView} />;
  }

  if (props.section === "workflows") {
    if (props.subView === "templates") return <WorkflowTemplates settings={settings} />;
    if (props.subView === "ai-build") return <AIBuildView onInstallNode={props.setMarketSearch} />;
    if (props.subView === "node-index") return <NodeIndexView />;
  }
  if (props.section === "system") {
    if (props.subView === "models") return <ModelDownload settings={settings} />;
    if (props.subView === "lora-data") return <LoraTriggersTab />;
    if (props.subView === "node-manager") {
      return <NodeManagerView initialSearch={props.marketSearch}
        onSearchConsumed={() => props.setMarketSearch("")} />;
    }
  }
  // 多功能工具：独立一级区（系统管理下方、新手指引上方），子项只有「全部工具」总览。
  if (props.section === "tools") {
    return (
      <ToolsView
        repoId={props.activeWork?.id || "home"}
        settings={settings}
        update={settingsStore.update}
      />
    );
  }
  // 新手指引：独立一级区（最末一级）。左栏子项=引导章节，这里按子项渲染对应节
  if (props.section === "guide") {
    // 章节切换（正文里的 guide: 链接）也走 App 的 onGoSection：同步 subView + hash
    return <NewcomerGuideView activeId={props.subView} onGoSection={props.onGoSection} />;
  }
  // 插件栏目（M3）：插件在左侧导航拥有自己的入口，点进来是核心渲染的使用面。
  // 判定按「是否插件注入」而不是列举 id——插件栏目是运行期才知道的。
  if (isPluginNavSection(props.section)) {
    // 🔴 必须把**已配置的模型档位**传下去（2026-12-04 用户报障）。
    // 早先这里不传，`PluginSectionView` 内部拿空数组去查缺口，
    // 于是不管用户配没配，插件页都显示「还需要配置的模型档位：chat」——
    // 与设置页里的插件面板（传了真实档位、显示正常）自相矛盾。
    return <PluginSectionView
      section={props.section}
      configuredModels={configuredModelTiers(settings)} />;
  }
  return <SectionPlaceholder section={props.section} subView={props.subView} />;
}
