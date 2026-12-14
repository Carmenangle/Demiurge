import { lazy, Suspense, useEffect, useRef, useState } from "react";
import {
  WORK_MODES, type WorkMode,
  NAV_SECTIONS, type NavSection,
  SECTION_SUBNAV,
  parseRouteHash, buildSettingsHash, buildWorksBrowseHash, readWorkMode, normalizeBootHash,
  resolveActivityChatTarget,
} from "./lib/viewRouting";
import { useSettings, activeChatModel, resolvedEmbedModel, activeLiquidGlassWallpaper } from "./stores/settings";
import { overlayIdsOf, stripOverlaySegments, useOverlayRoute } from "./lib/overlayRoute";
import { liquidGlassCssVars, nextLiquidGlassWallpaper } from "./lib/liquidGlass";
import { usePluginEnabled } from "./lib/usePluginEnabled";
import { usePluginGatewaySync } from "./lib/usePluginGatewaySync";
import { LIQUID_GLASS_PLUGIN_ID } from "./lib/themePlugins";
import { LiquidGlassBackdrop } from "./components/LiquidGlassBackdrop";
import { watchMobileKeyboard } from "./lib/mobileViewport";
import { useRepos, type Repo } from "./stores/repos";
import {
  parseSelection, pickSelection, readLocalSelection, reconcileSelection,
  writeLocalSelection, type LastSelection,
} from "./lib/lastSelection";
import { getUserState } from "./api/userState";
import { pushSelection } from "./lib/userStateSync";
import { Lightbox } from "./components/Lightbox";
import { CloudVideoToast, RagToast } from "./components/RagToast";
import { ComfyStatusMonitor } from "./components/ComfyStatusMonitor";
import { MobileOnlineWatch } from "./components/MobileOnlineWatch";
import { ConfirmModal, PromptModal, AlertModal } from "./components/Modal";
import { RegexModal } from "./components/RegexModal";
import { PresetModal } from "./components/PresetModal";
import { BindRepoModal } from "./components/BindRepoModal";
import { fetchAgentRunning, listGenerations } from "./api/ai";
import { type Generation } from "./api/ai/rag";
import { deleteRepoFolder } from "./api/userState";
import { AppBody } from "./AppBody";
import { WORKS_ROOT_UNCONFIGURED_EVENT } from "./api/client";
import { recentWorks as selectRecentWorks } from "./lib/repoPresentation";
import { MOBILE_PROFILE } from "./lib/mobileProfile";
import { setUiLang, useT } from "./lib/i18n";
import { hasPendingComfyGeneration, hasServerPendingComfyGeneration } from "./lib/comfyBackgroundActivity";
import { installInternalAssetDragStamp } from "./lib/internalAssetDrag";
import {
  folderRemovalFailures, repoDeletionBlockReason, type FolderRemoval,
} from "./lib/repoDeletionGuard";

// 页面边界按需加载；应用壳、后台活动和快捷工具保持常驻。
const SupportWidget = lazy(() => import("./components/SupportWidget").then((m) => ({ default: m.SupportWidget })));
const QuickToolsWidget = lazy(() => import("./components/QuickToolsWidget").then((m) => ({ default: m.QuickToolsWidget })));
const LiquidGlassDock = lazy(() => import("./components/LiquidGlassDock").then((m) => ({ default: m.LiquidGlassDock })));

// 导航壳（重设计 v2）：左上 Demiurge▾ 常驻切三模式；返回键在 Demiurge 下方第一个（不顶掉 Demiurge）。
// 首页顶部 仓库▾+作品▾ 两级选择器；选作品后三种模式都进入该作品会话(ChatView)。
// 管理类三区钻入，左栏换「返回+子项」；设置在左下，走真实 SettingsView。
export function App() {
  const settingsStore = useSettings();
  const { settings } = settingsStore;
  const { t } = useT();
  const lg = settings.liquidGlass;
  // 深空液态玻璃由插件提供（2026-12-01）：插件没启用时主题与挂件都不出现。
  const liquidGlassPlugin = usePluginEnabled(LIQUID_GLASS_PLUGIN_ID);
  const liquidGlassOn = settings.theme === 'liquid-glass' && liquidGlassPlugin;
  // 号池等插件网关自动同步进对话模型（2026-12-01 用户要求「自动出现在对话模型里」）。
  // 放应用级而不是设置页：用户不开设置页也要能在对话框直接选到号池模型。
  usePluginGatewaySync(settings.chatModels, settingsStore.update);

  // 界面语言：设置真源 → i18n 运行时镜像（useT 订阅的模块状态）。
  useEffect(() => {
    setUiLang(settings.uiLang ?? "zh");
  }, [settings.uiLang]);

  // 液态玻璃的配色/透明度全部落到 CSS 变量；属性开关控制设置窗口与侧栏玻璃。
  useEffect(() => {
    const vars = liquidGlassCssVars(lg);
    const root = document.documentElement;
    for (const [key, value] of Object.entries(vars)) root.style.setProperty(key, value);
    root.dataset.lgSidebar = lg.sidebarGlass ? "on" : "off";
    root.dataset.lgSettings = lg.glassWindow ? "on" : "off";
  }, [lg]);

  // 手机键盘：visualViewport 塌陷 ⇒ html[data-kb-open]，CSS 收起底栏与会话头。
  useEffect(() => watchMobileKeyboard(), []);

  // 自动轮换：只在液态玻璃主题下运行，参数变化后从当前壁纸重新计时。
  const lgRef = useRef(lg);
  lgRef.current = lg;
  const updateLgRef = useRef(settingsStore.updateLiquidGlass);
  updateLgRef.current = settingsStore.updateLiquidGlass;
  useEffect(() => {
    if (settings.theme !== "liquid-glass" || !liquidGlassPlugin || !lg.rotationEnabled || lg.wallpapers.length < 2) return;
    // 用户主动关闭壁纸（activeId 为空）时不轮换，避免「关了又自己回来」。
    if (!lg.activeWallpaperId) return;
    const timer = window.setInterval(() => {
      updateLgRef.current({ activeWallpaperId: nextLiquidGlassWallpaper(lgRef.current) });
    }, lg.rotationInterval * 1000);
    return () => window.clearInterval(timer);
  }, [settings.theme, lg.rotationEnabled, lg.rotationInterval, lg.wallpapers.length, lg.activeWallpaperId]);
  const {
    repos, hydrated: reposHydrated, addRepo, addCardWork, addBranch, renameRepo, bindRepo, resolveBinding,
    updateRepo,
    setCover, setGeneratedCover, touchRepo,
    relocateOutputPath, coverOf, deleteRepo, childrenOf,
  } = useRepos();

  const [workMode, setWorkMode] = useState<WorkMode>("story");
  const [section, setSection] = useState<NavSection>("home");
  const [subView, setSubView] = useState<string | null>(null);
  const initialSelection = useState(readLocalSelection)[0];
  // 大仓库（顶部选择器）/小仓库（作品）：localStorage 先手恢复，后端 selection 启动后按时间戳校正。
  const [repoId, setRepoId] = useState<string | null>(initialSelection.repoId || null);
  const [workId, setWorkId] = useState<string | null>(initialSelection.workId || null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  /** 打开设置时要落的左侧导航项（空串 = 默认「外观」）。P15：未配置仓库文件夹的弹窗一键直达「路径与代理」。 */
  const [settingsSection, setSettingsSection] = useState<string>("");
  /** 作品根校验因「未配置仓库文件夹」被拒时的引导弹窗文案（P15）。 */
  const [worksRootAlert, setWorksRootAlert] = useState<string | null>(null);
  const [modeMenuOpen, setModeMenuOpen] = useState(false);

  // 上次选择的双份记忆：localStorage 立即生效；user_state.selection 负责跨 WebView2
  // 数据目录（桌面壳受限上下文会换目录）与跨浏览器恢复。
  const selectionRef = useRef({
    repoId: initialSelection.repoId,
    workId: initialSelection.workId,
  });
  const lastPersistedSelection = useRef({
    repoId: initialSelection.repoId,
    workId: initialSelection.workId,
  });
  const selectionLoadedRef = useRef(false);
  selectionRef.current = { repoId: repoId || "", workId: workId || "" };

  // 启动合并：本地与后端都读，savedAt 较新者胜。合并完成前不把本地旧值写回后端，
  // 否则每次启动都会用旧缓存压掉后端记录。
  useEffect(() => {
    let alive = true;
    getUserState()
      .then((state) => {
        if (!alive) return;
        const merged = pickSelection(readLocalSelection(), parseSelection(state.selection));
        selectionLoadedRef.current = true;
        if (merged.repoId !== selectionRef.current.repoId) setRepoId(merged.repoId || null);
        if (merged.workId !== selectionRef.current.workId) setWorkId(merged.workId || null);
        lastPersistedSelection.current = { repoId: merged.repoId, workId: merged.workId };
        writeLocalSelection(merged);
        pushSelection(merged);
      })
      .catch(() => { if (alive) selectionLoadedRef.current = true; });
    return () => { alive = false; };
  }, []);

  // 之后每次切换仓库/作品：落 localStorage + 镜像后端（空选择也写，代表用户主动回到首页）。
  useEffect(() => {
    if (!selectionLoadedRef.current) return;
    const nextRepo = repoId || "";
    const nextWork = workId || "";
    if (nextRepo === lastPersistedSelection.current.repoId
      && nextWork === lastPersistedSelection.current.workId) return;
    const selection: LastSelection = { repoId: nextRepo, workId: nextWork, savedAt: Date.now() };
    lastPersistedSelection.current = { repoId: nextRepo, workId: nextWork };
    writeLocalSelection(selection);
    pushSelection(selection);
  }, [repoId, workId]);

  // 仓库表就绪后按真实数据校正：作品/仓库被删时退回大仓库或首页，不卡在空页。
  useEffect(() => {
    if (!reposHydrated) return;
    const reconciled = reconcileSelection(
      { repoId: repoId || "", workId: workId || "", savedAt: 0 }, repos,
    );
    const nextRepo = reconciled?.repoId || "";
    const nextWork = reconciled?.workId || "";
    if (nextRepo !== (repoId || "")) setRepoId(nextRepo || null);
    if (nextWork !== (workId || "")) setWorkId(nextWork || null);
  }, [reposHydrated, repos, repoId, workId]);

  // 资产·作品 钻入时的浏览态（大仓库→小仓库两级），与顶部选择器解耦
  const [browseRepoId, setBrowseRepoId] = useState<string | null>(null);
  // 首页资产卡深链焦点（2026-11-18）：一次性；AssetsView 消费（落组/作品 scope + 开详情弹窗）后清空
  const [assetFocus, setAssetFocus] = useState<Generation | null>(null);
  // 仓库增删改弹窗
  const [creating, setCreating] = useState(false);
  const [creatingSubFor, setCreatingSubFor] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<Repo | null>(null);
  /** 后端明确拒绝文件夹改名时的可见提示（显示名已回滚）。 */
  const [renameAlert, setRenameAlert] = useState<string | null>(null);
  const [binding, setBinding] = useState<Repo | null>(null);
  const [deleting, setDeleting] = useState<Repo | null>(null);
  const [delBlocked, setDelBlocked] = useState<string | null>(null);
  const [nameErr, setNameErr] = useState<string | null>(null);
  const [marketSearch, setMarketSearch] = useState<string>("");
  const [regexOpen, setRegexOpen] = useState(false);  // 方法功能栏「正则」弹层（全局作用）
  const [presetOpen, setPresetOpen] = useState(false); // 方法功能栏「预设」弹层（仅剧情模式）

  // 仓库增删改与两类提示弹窗（#95）：开/关各记一段历史，手机返回键先关弹窗、再退页面。
  useOverlayRoute(creating ? "repo-create" : null, () => setCreating(false));
  useOverlayRoute(creatingSubFor ? "repo-create-sub" : null, () => setCreatingSubFor(null));
  useOverlayRoute(renaming ? "repo-rename" : null, () => setRenaming(null));
  useOverlayRoute(deleting ? "repo-delete" : null, () => setDeleting(null));
  useOverlayRoute(worksRootAlert ? "works-root-alert" : null, () => setWorksRootAlert(null));
  useOverlayRoute(delBlocked ? "delete-blocked" : null, () => setDelBlocked(null));
  useOverlayRoute(nameErr ? "name-error" : null, () => setNameErr(null));

  const topRepos = childrenOf(undefined);          // 顶层 = 大仓库
  const works = childrenOf(repoId ?? undefined);    // 选中大仓库下 = 作品
  const activeWorkRaw = workId ? repos.find((r) => r.id === workId) ?? null : null;
  // 把有效绑定（自身缺则继承父仓库）合并进传给对话的 repo，下游读 repo.cardName 等即拿解析值；id 不变不影响 threadId。
  const activeWork = activeWorkRaw ? { ...activeWorkRaw, ...resolveBinding(activeWorkRaw) } : null;
  const selectedRepo = repoId ? topRepos.find((repo) => repo.id === repoId) ?? null : null;
  const recentWorks = selectRecentWorks(repos);   // 上限在 repoPresentation（10）

  const selectRepo = (id: string | null) => {
    setRepoId(id);
    setWorkId(null);
    if (!id) return;
    const children = childrenOf(id);
    if (children.length === 1) {
      setWorkId(children[0].id);
      touchRepo(children[0].id);
    }
  };

  const selectWork = (id: string | null) => {
    setWorkId(id);
    if (id) touchRepo(id);
  };

  // 返回链：hash = #/section 或 #/section/sub 或 #/workMode 或 #/settings[/panel]。
  // 挂载时读一次负责「刷新后停留」，popstate/hashchange 负责「后退键真的回上一屏」——
  // 壳层返回键与浏览器后退只改 URL，不监听就等于按了没反应（2026-10-27 手机端实锤）。
  // 点击处仍是「先写 hash 再置状态」，这里同值 setState 被 React 短路，不构成回环。
  useEffect(() => {
    // 弹窗状态不由 hash 恢复（没有可回灌的弹窗状态）：开屏先摘掉残留的弹窗段，
    // 否则返回键会先吞掉一条「看着没反应」的记录。
    if (overlayIdsOf(window.location.hash).length > 0) {
      window.history.replaceState(window.history.state, "", stripOverlaySegments(window.location.hash));
    }
    const apply = () => {
      const route = parseRouteHash(window.location.hash);
      switch (route.kind) {
        case "mode":
          setWorkMode(route.mode);
          setSection("home");
          setSubView(null);
          setSettingsOpen(false);
          setBrowseRepoId(null);
          break;
        case "section":
          setSection(route.section);
          setSubView(route.subView);
          setBrowseRepoId(route.browseRepoId);
          setSettingsOpen(false);
          break;
        case "settings":
          setSettingsOpen(true);
          setSettingsSection(route.panel);
          break;
        case "home":
          setSection("home");
          setSubView(null);
          setSettingsOpen(false);
          setBrowseRepoId(null);
          break;
        default:
          break;
      }
    };
    apply();
    window.addEventListener("popstate", apply);
    window.addEventListener("hashchange", apply);
    return () => {
      window.removeEventListener("popstate", apply);
      window.removeEventListener("hashchange", apply);
    };
  }, []);

  // 未配置「仓库文件夹」→ 引导弹窗（P15：后端把作品根校验统一为「未配置即拒绝」，前端半场负责
  // 把这条拒绝变成「一句话 + 一键去配置」）。事件由 `api/client.ts` 的 parseResponse 广播，
  // 覆盖所有走作品根校验的端点（artifacts / characters / comfyui / scenario / ai / plans），
  // 所以不需要在每个调用点写 catch。
  useEffect(() => {
    const onUnconfigured = (e: Event) => {
      const message = (e as CustomEvent<{ message?: string }>).detail?.message || "";
      setWorksRootAlert(message || t("尚未配置「仓库文件夹」，请先在设置里填写后再试。"));
    };
    window.addEventListener(WORKS_ROOT_UNCONFIGURED_EVENT, onUnconfigured);
    return () => window.removeEventListener(WORKS_ROOT_UNCONFIGURED_EVENT, onUnconfigured);
  }, []);

  // 库内图片原生拖拽盖章(2026-11-18):dragstart 捕获阶段给 local-view 图加内部标记,
  // 让资产库整页投放区能认出「自家图」拒收(否则 WebView2 为图片拖拽合成的 File 会被
  // 当外部文件再导一遍 = 自己导入自己);拖到资源管理器照常复制。协议见 lib/internalAssetDrag.ts。
  useEffect(() => installInternalAssetDragStamp(), []);

  const goMode = (m: WorkMode) => {
    setWorkMode(m);
    setSection("home");
    setSettingsOpen(false);
    setModeMenuOpen(false);
    // 模式按作品记忆：每个作品记住自己的功能栏（剧情/多元生成/编辑）
    if (workId) { try { localStorage.setItem(`laf_mode_${workId}`, m); } catch {} }
    window.location.hash = `#/${m}`;
  };

  // 打开/切换作品时恢复该作品记忆的模式（无记录保持当前；新作品默认 story）。
  // 顶部 Demiurge 下拉主动切模式走 goMode，不受此影响。
  const lastModeWorkRef = useRef<string | null>(null);
  useEffect(() => {
    if (!workId || workId === lastModeWorkRef.current) return;
    lastModeWorkRef.current = workId;
    const mode = readWorkMode(workId);
    setWorkMode(mode);
    // 用户主动开作品已由 enterWork 自己写 hash；跑到这里只剩「开屏恢复」与「后端
    // 选择校正」。深链停在非首页时只换模式，不把用户从当前区拽回首页——现在有人监听
    // hash 了，写 hash 就是真跳转，改前那种「hash 被覆但画面不动」会当场破刷新停留。
    const route = parseRouteHash(window.location.hash);
    if (route.kind === "home" || route.kind === "mode") {
      setSection("home");
      setSettingsOpen(false);
      setSubView(null);
      normalizeBootHash(`#/${mode}`);
    }
  }, [workId]);

  const goSection = (s: NavSection) => {
    setSection(s);
    setSettingsOpen(false);
    if (s === "home") {
      setSubView(null);
      window.location.hash = `#/${workMode}`;
    } else {
      const first = SECTION_SUBNAV[s][0].id;
      setSubView(first);
      setBrowseRepoId(null);
      window.location.hash = `#/${s}/${first}`;
    }
  };

  // 进作品会话：状态与 hash 一起落，不再让 workId 副作用代写（那条只管开屏恢复/选择校正，
  // 深链时故意不跳页）。mode 取该作品记忆值，与改前行为一致。
  const enterWork = (rid: string | null, wid: string) => {
    const mode = readWorkMode(wid);
    setRepoId(rid);
    setWorkId(wid);
    setWorkMode(mode);
    setSection("home");
    setSettingsOpen(false);
    setSubView(null);
    window.location.hash = `#/${mode}`;
  };

  // 设置是整页路由（#/settings[/panel]）：手机返回键退得出设置，刷新停在设置。
  const openSettings = (panel: string) => {
    setSettingsSection(panel);
    setSettingsOpen(true);
    window.location.hash = buildSettingsHash(panel);
  };

  /** 资产·作品 两级下钻位进 hash，返回键才能一层层退回去。 */
  const browseWorksRepo = (id: string | null) => {
    setBrowseRepoId(id);
    window.location.hash = buildWorksBrowseHash(id);
  };

  const openBackgroundChat = (threadId: string) => {
    // 首页画布（未绑小仓库）没有可解析的会话目标，但它的出图同样进后台活动面板：
    // 点击应回首页，而不是像以前那样静默无反应（2026-10-19）。
    if (threadId === "home") {
      setWorkId(null);
      setSection("home");
      setSettingsOpen(false);
      setSubView(null);
      window.location.hash = `#/${workMode}`;
      return;
    }
    const target = resolveActivityChatTarget(repos, threadId);
    if (!target) return;
    enterWork(target.repoId, target.workId);
  };

  /** 后台活动里下载/节点/LoRA 条目 → 设置对应子视图。 */
  const openSettingsSubview = (subView: string) => {
    setSection("system");
    setSubView(subView);
    setSettingsOpen(false);
    setBrowseRepoId(null);
    window.location.hash = `#/system/${subView}`;
  };

  /** 资产详情深链（首页资产卡 / 后台活动反推 job 共用，2026-11-19）：先置一次性焦点再切区——
   *  AssetsView 挂载即落组/作品 scope 并开详情弹窗；hash 与 onGoSection 同链路，返回键可退回。 */
  const openAssetDetail = (gen: Generation) => {
    setAssetFocus(gen);
    setSection("assets");
    setSettingsOpen(false);
    setSubView("generations");
    setBrowseRepoId(null);
    window.location.hash = "#/assets/generations";
  };

  const drilledIn = section !== "home" && !settingsOpen;
  const currentModeLabel = WORK_MODES.find((m) => m.id === workMode)?.label ?? "";

  return (
    <div className="app">
      {/* 液态玻璃的全应用壁纸层；只在主题启用或设置页预览时挂载，避免其他主题后台解码视频。 */}
      {(liquidGlassOn || (settingsOpen && liquidGlassPlugin)) && (
        <LiquidGlassBackdrop lg={lg} wallpaper={activeLiquidGlassWallpaper(settings)} />
      )}
      <Lightbox />
      <RagToast />
      <CloudVideoToast />
      <aside className="app-nav sidebar">
        {/* 固定品牌（模式下拉已合并：顶栏功能栏即全部功能；#/generate、#/code 旧 hash 仍兼容解析） */}
        <div className="mode-dropdown brand-only">
          <span className="mode-trigger" style={{ cursor: "default" }}>Demiurge</span>
        </div>
        {drilledIn ? (
          <DrillNav
            section={section as Exclude<NavSection, "home">}
            subView={subView}
            onBack={() => goSection("home")}
            onPick={(id) => {
              setSubView(id);
              setBrowseRepoId(null);
              window.location.hash = `#/${section}/${id}`;
            }}
          />
        ) : (
          <SectionNav
            currentModeLabel={currentModeLabel}
            section={settingsOpen ? null : section}
            onSection={goSection}
          />
        )}
        <button
          type="button"
          className={`nav-item nav-settings ${settingsOpen ? "active" : ""}`}
          onClick={() => openSettings("")}
        >
          ⚙ {t("设置")}
        </button>
      </aside>

      <div className="app-main">
        <Topbar
          settingsOpen={settingsOpen}
          section={section}
          subView={subView}
          workMode={workMode}
          currentModeLabel={currentModeLabel}
          repos={topRepos}
          works={works}
          repoId={repoId}
          workId={workId}
          onRepo={selectRepo}
          onWork={selectWork}
          onOpenRegex={() => setRegexOpen(true)}
          onOpenPreset={() => setPresetOpen(true)}
          personas={(settings.userPersonas || []).map((p) => ({ id: p.id, name: p.name }))}
          activePersonaId={settings.activeUserPersonaId || ""}
          onPickPersona={(id) => settingsStore.update({ activeUserPersonaId: id || undefined })}
        />
        <ComfyStatusMonitor comfyuiUrl={settings.comfyuiUrl} />
        {/* 手机端的对应物：横幅在手机上被隐藏，改为「断了才弹」的联机检测弹窗（PC 构建内部空转）。 */}
        <MobileOnlineWatch />
        <main className="app-body main">
          <Suspense fallback={<div className="page-loading" role="status">{t("正在载入…")}</div>}>
            <AppBody
            settingsOpen={settingsOpen}
            settingsSection={settingsSection}
            section={section}
            subView={subView}
            workMode={workMode}
            activeWork={activeWork}
            selectedRepo={selectedRepo}
            recentWorks={recentWorks}
            topRepos={topRepos}
            repos={repos}
            reposHydrated={reposHydrated}
            settingsStore={settingsStore}
            settings={settings}
            relocateOutputPath={relocateOutputPath}
            setCover={setCover}
            setGeneratedCover={setGeneratedCover}
            updateRepo={updateRepo}
            childrenOf={childrenOf}
            coverOf={coverOf}
            browseRepoId={browseRepoId}
            setBrowseRepoId={browseWorksRepo}
            onNewRepo={() => setCreating(true)}
            onNewSub={(id) => setCreatingSubFor(id)}
            onRename={setRenaming}
            onBind={setBinding}
            onDelete={setDeleting}
            onOpenWork={(rid, wid) => { touchRepo(wid); enterWork(rid, wid); }}
            onClearRepo={() => { setRepoId(null); setWorkId(null); }}
            onSettingsSection={openSettings}
            onGoSection={(section, subView) => {
              setSection(section);
              setSettingsOpen(false);
              setSubView(subView);
              setBrowseRepoId(null);
              window.location.hash = `#/${section}/${subView}`;
            }}
            onOpenHomeAsset={openAssetDetail}
            assetFocus={assetFocus}
            onConsumeAssetFocus={() => setAssetFocus(null)}
            onOpenPreset={() => setPresetOpen(true)}
            addCardWork={addCardWork}
            addBranch={addBranch}
            marketSearch={marketSearch}
            setMarketSearch={setMarketSearch}
            />
          </Suspense>
        </main>
        {/* 右侧浮钮 Dock（2026-10-28）：玻璃控制台 / 快捷工具 / 后台活动固定顺序竖排，
            桌面（≥721px 鼠标）落在这条 56px 竖列里，页面各容器预留右侧安全区。
            手机沿用同一批浮钮（可拖动 / 长按隐藏），不再另设「工具」抽屉入口——
            2026-10-28 用户定案：抽屉没有额外作用，还难看。 */}
        <div className="app-dock">
          <Suspense fallback={null}>
            {liquidGlassOn && !settingsOpen && (
              <LiquidGlassDock lg={lg} update={settingsStore.updateLiquidGlass} />
            )}
            <QuickToolsWidget settings={settings} update={settingsStore.update} onOpenFull={() => {
              // 多功能工具是独立一级项（2026-11-24），不再从系统管理钻入
              setSection("tools");
              setSubView("all");
              setSettingsOpen(false);
              setBrowseRepoId(null);
              window.location.hash = "#/tools/all";
            }} />
            <SupportWidget
              chat={activeChatModel(settings)}
              embed={resolvedEmbedModel(settings)}
              repoId={workId || repoId || "home"}
              onOpenChat={openBackgroundChat}
              onOpenSettings={openSettingsSubview}
              onOpenAsset={openAssetDetail}
            />
          </Suspense>
        </div>
      </div>

      {worksRootAlert && (
        <AlertModal
          title={t("尚未配置「仓库文件夹」")}
          message={worksRootAlert}
          actions={[
            { label: t("稍后再说"), onClick: () => setWorksRootAlert(null) },
            {
              label: t("去配置"),
              primary: true,
              onClick: () => {
                // 直达「设置 → 路径与代理」；仓库文件夹为空时 PathsPanel 会自动定位并高亮该输入框
                setWorksRootAlert(null);
                openSettings("paths");
              },
            },
          ]}
          onClose={() => setWorksRootAlert(null)}
        />
      )}
      {creating && (
        <PromptModal
          title={t("新建仓库")}
          confirmText={t("创建")}
          onConfirm={(name) => {
            if (!addRepo(name)) { setNameErr(t("已有同名仓库，请换一个名字。")); return; }
            setCreating(false);
          }}
          onCancel={() => setCreating(false)}
        />
      )}
      {creatingSubFor && (
        <PromptModal
          title={t("新建作品（小仓库）")}
          confirmText={t("创建")}
          onConfirm={(name) => {
            if (!addRepo(name, creatingSubFor)) { setNameErr(t("该仓库下已有同名作品，请换一个名字。")); return; }
            setCreatingSubFor(null);
          }}
          onCancel={() => setCreatingSubFor(null)}
        />
      )}
      {renaming && (
        <PromptModal
          title={t("重命名")}
          defaultValue={renaming.name}
          confirmText={t("保存")}
          onConfirm={(name) => {
            if (!renameRepo(renaming.id, name, setRenameAlert)) { setNameErr(t("同层级已有同名，请换一个名字。")); return; }
            setRenaming(null);
          }}
          onCancel={() => setRenaming(null)}
        />
      )}
      {renameAlert && (
        <AlertModal
          title={t("改名未生效")}
          message={renameAlert}
          onClose={() => setRenameAlert(null)}
        />
      )}
      {binding && (
        <BindRepoModal
          repo={binding}
          characterDir={settings.characterDir}
          outputDir={settings.outputDir}
          worldbookDir={settings.worldbookDir}
          presetDir={settings.presetDir}
          personas={settings.userPersonas || []}
          onSave={(patch) => bindRepo(binding.id, patch)}
          onClose={() => setBinding(null)}
        />
      )}
      {deleting && (
        <ConfirmModal
          title={t("删除仓库")}
          message={t("确认删除「{name}」？此操作不可恢复。", { name: deleting.name })}
          confirmText={t("删除")}
          danger
          onConfirm={async () => {
            const target = deleting;
            setDeleting(null);
            const ids = [target.id, ...childrenOf(target.id).map((c) => c.id)];
            const blocked = await repoDeletionBlockReason(target.name, ids, {
              hasLocalPending: hasPendingComfyGeneration,
              hasServerPending: hasServerPendingComfyGeneration,
              isAgentRunning: async (id) => (await fetchAgentRunning(id)).running,
              hasAssets: async (id) => ((await listGenerations(id, resolvedEmbedModel(settings))).items || []).length > 0,
            });
            if (blocked) { setDelBlocked(blocked); return; }
            // 源库-作品解耦：删仓库只清作品自己的文件夹（快照卡/世界书/persona/会话/图），
            // 绝不碰源库角色卡与独立世界书（它们是可复用素材，供别的作品继续用）。父+子文件夹都清。
            if (settings.outputDir) {
              // 文件夹没删干净就保留仓库条目：删一半却把条目抹掉，会留下没人认领的孤儿文件夹
              // （deleted=false 且 error 为空是「文件夹本来就不存在」，那不算失败）。
              const removals: FolderRemoval[] = [];
              for (const r of [target, ...childrenOf(target.id)]) {
                try {
                  const res = await deleteRepoFolder({ repo_id: r.id, name: r.name, output_dir: settings.outputDir });
                  removals.push({ name: r.name, error: res.error });
                } catch (error) {
                  removals.push({ name: r.name, error: (error as Error).message });
                }
              }
              const failed = folderRemovalFailures(removals);
              if (failed.length) {
                setDelBlocked(t("作品文件夹没能删干净，仓库条目已保留，可稍后重试：{failed}", { failed: failed.join(t("；")) }));
                return;
              }
            }
            deleteRepo(target.id);
            if (browseRepoId === target.id) setBrowseRepoId(null);
            if (repoId === target.id) { setRepoId(null); setWorkId(null); }
            if (workId === target.id) setWorkId(null);
          }}
          onCancel={() => setDeleting(null)}
        />
      )}
      {delBlocked && (
        <ConfirmModal title={t("无法删除仓库")} message={delBlocked} confirmText={t("知道了")}
          onConfirm={() => setDelBlocked(null)} onCancel={() => setDelBlocked(null)} />
      )}
      {nameErr && (
        <ConfirmModal title={t("名字不可用")} message={nameErr} confirmText={t("知道了")}
          onConfirm={() => setNameErr(null)} onCancel={() => setNameErr(null)} />
      )}
      {regexOpen && (
        <RegexModal
          cardName={activeWork?.cardName}
          characterDir={settings.characterDir}
          presetName={settings.activePresetName}
          presetDir={settings.presetDir}
          onClose={() => setRegexOpen(false)}
        />
      )}
      {presetOpen && (
        <PresetModal
          base={settings.presetDir}
          activeName={settings.activePresetName}
          onSelectActive={(name) => settingsStore.update({ activePresetName: name })}
          onClose={() => setPresetOpen(false)}
        />
      )}
    </div>
  );
}

function ModeDropdown(props: {
  workMode: WorkMode;
  open: boolean;
  setOpen: (v: boolean) => void;
  onMode: (m: WorkMode) => void;
}) {
  const { t } = useT();
  return (
    <div className="mode-dropdown">
      <button type="button" className="mode-trigger" onClick={() => props.setOpen(!props.open)}>
        Demiurge <span className="caret">▾</span>
      </button>
      {props.open && (
        <ul className="mode-menu">
          {WORK_MODES.map((m) => (
            <li key={m.id}>
              <button type="button" onClick={() => props.onMode(m.id)}>
                <span className="mode-name">{t(m.label)}</span>
                <span className="mode-hint">{t(m.hint)}</span>
                {m.id === props.workMode && <span className="check">✓</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function SectionNav(props: {
  currentModeLabel: string;
  section: NavSection | null;
  onSection: (s: NavSection) => void;
}) {
  const { t } = useT();
  return (
    <nav className="nav-sections">
      {NAV_SECTIONS.map((s) => (
        <button
          key={s.id}
          type="button"
          className={`nav-item ${s.id === props.section ? "active" : ""}`}
          onClick={() => props.onSection(s.id)}
        >
          {s.id === "home" ? t("创作平台") : t(s.label)}
        </button>
      ))}
    </nav>
  );
}

function DrillNav(props: {
  section: Exclude<NavSection, "home">;
  subView: string | null;
  onBack: () => void;
  onPick: (id: string) => void;
}) {
  const { t } = useT();
  return (
    <nav className="nav-sections drill">
      <button type="button" className="nav-item nav-back" onClick={props.onBack}>‹ {t("返回")}</button>
      {(SECTION_SUBNAV[props.section] ?? []).map((item) => (
        <button
          key={item.id}
          type="button"
          className={`nav-item ${item.id === props.subView ? "active" : ""}`}
          onClick={() => props.onPick(item.id)}
        >
          {t(item.label)}
        </button>
      ))}
    </nav>
  );
}

function Topbar(props: {
  settingsOpen: boolean;
  section: NavSection;
  subView: string | null;
  workMode: WorkMode;
  currentModeLabel: string;
  repos: Repo[];
  works: Repo[];
  repoId: string | null;
  workId: string | null;
  onRepo: (id: string | null) => void;
  onWork: (id: string | null) => void;
  onOpenRegex: () => void;
  onOpenPreset: () => void;
  personas: { id: string; name: string }[];
  activePersonaId: string;
  onPickPersona: (id: string) => void;
}) {
  const { t } = useT();
  // topbar-settings：手机端整条隐藏（底栏「设置」已表明位置，这条标题白占 ~52px）
  if (props.settingsOpen) return <header className="app-topbar topbar-settings"><span className="topbar-title">{t("设置")}</span></header>;
  if (props.section === "home") {
    return (
      <header className="app-topbar topbar-home">
        <span className="topbar-title">{t("创作")}</span>
        <label className="repo-picker">
          {t("仓库")}
          <select value={props.repoId ?? ""} onChange={(e) => props.onRepo(e.target.value || null)}>
            <option value="">{t("（选仓库）")}</option>
            {props.repos.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
          </select>
        </label>
        <label className="repo-picker">
          {t("作品")}
          <select value={props.workId ?? ""} onChange={(e) => props.onWork(e.target.value || null)} disabled={!props.repoId}>
            <option value="">{t("（选作品）")}</option>
            {props.works.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </label>
        {/* 用户角色切换（作品选择器右侧，仅剧情模式）：切当前扮演的「我是谁」，空=不注入（{{user}} 回退「我」） */}
        {props.workMode === "story" && (
          <label className="repo-picker">
            {t("我")}
            <select value={props.activePersonaId} onChange={(e) => props.onPickPersona(e.target.value)} title={t("切换用户角色（填 {{user}}）")}>
              <option value="">{t("（默认：我）")}</option>
              {props.personas.map((p) => <option key={p.id} value={p.id}>{p.name || t("（未命名）")}</option>)}
            </select>
          </label>
        )}
        {/* 方法功能栏（仓库/作品右侧）：正则全局作用常驻；预设仅剧情模式显示 */}
        <div className="topbar-methods" style={{ marginLeft: "auto", display: "flex", gap: 8 }}>
          {props.workMode === "story" && (
            <button type="button" className="btn" onClick={props.onOpenPreset} title={t("偏置预设（导入/查看/编辑/激活，仅剧情模式）")}>{t("预设")}</button>
          )}
          <button type="button" className="btn" onClick={props.onOpenRegex} title={t("全局正则（隐藏/压缩输出、改写输入等）")}>{t("正则")}</button>
        </div>
      </header>
    );
  }
  const subLabel = props.subView
    ? (SECTION_SUBNAV[props.section]?.find((s) => s.id === props.subView)?.label ?? "")
    : "";
  const secLabel = NAV_SECTIONS.find((s) => s.id === props.section)?.label ?? "";
  // P1-2（2026-10-28 真机审查）：手机端钻取页顶栏写「资产管理 · 角色卡」，正文紧跟同一个
  // H1「角色卡」⇒ 同屏两句重复标题，白占一行。手机端顶栏只留上级栏目名（面包屑），
  // 页面名由正文 H1 独占；桌面宽度够，维持「栏目 · 子页」原样。
  return <header className="app-topbar"><span className="topbar-title">{t(secLabel)}{subLabel && !MOBILE_PROFILE ? ` · ${t(subLabel)}` : ""}</span></header>;
}
