// HomeLauncher.tsx — 创作平台首页（未选中仓库/作品时的落点）。
// 两态分叉：0 仓库 = 首跑三步引导（路径/模型/建仓，完成态实时检测）；
// 有仓库 = 工作台：继续创作（最近 10 个作品横滑）+ 资产管理（最近 10 条资产）+ 快捷管理。
// 2026-11-17 改版：仓库 chips 撤掉（新建仓库上移页头，仓库切换仍走顶栏选择器）；
// 继续创作只按 lastUsedAt 排序展示，生成产物封面只负责展示，资产区才按入库时间排序。
// 三入口卡是文档化入口（docs/guide/story.md）：首跑态保留大卡，老用户态降为快捷按钮。
import { ArrowRight, BookOpen, Check, ChevronLeft, ChevronRight, FolderPlus, SlidersHorizontal, Users } from "lucide-react";
import type { ReactNode } from "react";
import { type Generation } from "../api/ai/rag";
import { type Repo } from "../stores/repos";
import { activeChatModel, type Settings } from "../stores/settings";
import { formatLastUsed } from "../lib/repoPresentation";
import { useDragScroll } from "../lib/useDragScroll";
import { useHomeRecentAssets } from "../lib/useHomeRecentAssets";
import { PageShell } from "./layout/PageShell";
import { RepoCover } from "../views/repos/RepoViews";
import { HomeRecentAssets } from "./HomeRecentAssets";

export interface HomeLauncherProps {
  /** 仓库表是否已从后端/localStorage 恢复；未就绪前只渲染入口卡，避免首跑面板闪换。 */
  hydrated: boolean;
  /** 全量仓库表（大仓库+作品）：最近资产的查询范围与来源标签的数据源。 */
  repos: Repo[];
  topRepos: Repo[];
  recentWorks: Repo[];
  settings: Settings;
  coverOf: (repo: Repo) => string | undefined;
  onCharacterCards: () => void;
  onWorldbook: () => void;
  onPreset: () => void;
  onNewRepo: () => void;
  onOpenWork: (repoId: string, workId: string) => void;
  onBrowseWorks: () => void;
  onBrowseAssets: () => void;
  /** 资产卡点击（2026-11-18）：带资产生成记录深链——进对应组/作品界面并打开详情弹窗 */
  onOpenAsset: (gen: Generation) => void;
  onGuide: () => void;
  onSettings: (panel: string) => void;
}

function LauncherCards({ onCharacterCards, onWorldbook, onPreset }: {
  onCharacterCards: () => void;
  onWorldbook: () => void;
  onPreset: () => void;
}) {
  const cards = [
    {
      key: "character",
      title: "角色卡",
      desc: "角色卡源库：导入 / 预览 / 用卡新建作品",
      icon: <Users size={26} />,
      color: "#a855f7",
      onClick: onCharacterCards,
    },
    {
      key: "worldbook",
      title: "世界书",
      desc: "独立世界书与卡内嵌世界书，走 RAG 检索",
      icon: <BookOpen size={26} />,
      color: "#22c55e",
      onClick: onWorldbook,
    },
    {
      key: "preset",
      title: "预设",
      desc: "偏置预设：导入 / 查看 / 编辑 / 激活",
      icon: <SlidersHorizontal size={26} />,
      color: "#3b82f6",
      onClick: onPreset,
    },
  ];
  return (
    <div className="home-launcher-cards">
      {cards.map((c) => (
        <button
          key={c.key}
          type="button"
          className="home-launcher-card"
          onClick={c.onClick}
          title={c.desc}
        >
          <span className="home-launcher-icon" style={{ background: c.color }}>
            {c.icon}
          </span>
          <span className="home-launcher-name">{c.title}</span>
          <span className="home-launcher-desc">{c.desc}</span>
        </button>
      ))}
    </div>
  );
}

// 快捷管理：与 LauncherCards 同三入口的紧凑版（老用户工作台，降为按钮排一行）
function QuickEntries({ onCharacterCards, onWorldbook, onPreset }: {
  onCharacterCards: () => void;
  onWorldbook: () => void;
  onPreset: () => void;
}) {
  const entries = [
    { key: "character", title: "角色卡", icon: <Users size={15} />, color: "#a855f7", onClick: onCharacterCards },
    { key: "worldbook", title: "世界书", icon: <BookOpen size={15} />, color: "#22c55e", onClick: onWorldbook },
    { key: "preset", title: "预设", icon: <SlidersHorizontal size={15} />, color: "#3b82f6", onClick: onPreset },
  ];
  return (
    <div className="home-quick-row">
      {entries.map((e) => (
        <button key={e.key} type="button" className="home-quick-btn" onClick={e.onClick}
          title={`${e.title}管理`}>
          <span className="home-quick-icon" style={{ background: e.color }}>{e.icon}</span>
          {e.title}
        </button>
      ))}
    </div>
  );
}

// 继续创作横滑条：最近作品按 lastUsedAt 倒序（上限在 App 的 selectRecentWorks）。
// 拖动/箭头/触屏三种横滑方式见 useDragScroll；拖动超过阈值后抑制点击，不误进作品。
function RecentWorksRow({ works, topRepos, coverOf, onOpenWork, onBrowseWorks }: {
  works: Repo[];
  topRepos: Repo[];
  coverOf: (repo: Repo) => string | undefined;
  onOpenWork: (repoId: string, workId: string) => void;
  onBrowseWorks: () => void;
}) {
  const { attach, scrollByStep } = useDragScroll();
  const parentNameOf = (work: Repo) =>
    topRepos.find((repo) => repo.id === work.parentId)?.name ?? "仓库";
  return (
    <section className="home-section" aria-label="继续创作">
      <div className="home-section-head">
        <h3>继续创作</h3>
        <div className="home-section-tools">
          <button type="button" className="home-arrow-btn" aria-label="向左滚动最近作品"
            onClick={() => scrollByStep(-1)}>
            <ChevronLeft size={15} />
          </button>
          <button type="button" className="home-arrow-btn" aria-label="向右滚动最近作品"
            onClick={() => scrollByStep(1)}>
            <ChevronRight size={15} />
          </button>
          <button type="button" className="home-link-btn" onClick={onBrowseWorks}>
            全部作品<ArrowRight size={13} />
          </button>
        </div>
      </div>
      <div className="home-recent-row" ref={attach}>
        {works.map((work) => (
          <button
            key={work.id}
            type="button"
            className="home-recent-card"
            onClick={() => work.parentId && onOpenWork(work.parentId, work.id)}
            title={`进入「${work.name}」`}
          >
            <span className="home-recent-cover">
              <RepoCover src={coverOf(work)} name={work.name} />
            </span>
            <span className="home-recent-name">{work.name}</span>
            <span className="home-recent-meta">
              {parentNameOf(work)} · {formatLastUsed(work.lastUsedAt || 0)}
            </span>
          </button>
        ))}
      </div>
    </section>
  );
}

function SetupStep({ index, done, title, desc, children }: {
  index: number;
  done: boolean;
  title: string;
  desc: string;
  children: ReactNode;
}) {
  return (
    <li className={`home-step ${done ? "is-done" : ""}`}>
      <span className="home-step-badge" aria-hidden="true">
        {done ? <Check size={16} /> : index}
      </span>
      <span className="home-step-text">
        <span className="home-step-title">{title}</span>
        <span className="home-step-desc">{desc}</span>
      </span>
      <span className="home-step-actions">{children}</span>
    </li>
  );
}

export function HomeLauncher(props: HomeLauncherProps) {
  const { settings } = props;
  // 摘要数据源：仓库恢复完成且存在真实仓库才请求；空态/错误态在 HomeRecentAssets 区分
  const recentAssets = useHomeRecentAssets(
    props.repos, settings, props.hydrated && props.repos.length > 0,
  );
  const cards = (
    <LauncherCards
      onCharacterCards={props.onCharacterCards}
      onWorldbook={props.onWorldbook}
      onPreset={props.onPreset}
    />
  );

  // 恢复完成前不知道有没有仓库：先只给入口卡，避免「首跑引导 → 老用户首页」闪换。
  if (!props.hydrated) {
    return (
      <PageShell title="创作平台">
        <p className="field-hint home-launcher-tip">正在恢复仓库与作品…</p>
        {cards}
      </PageShell>
    );
  }

  if (props.topRepos.length === 0) {
    const pathsDone = Boolean(settings.outputDir && settings.characterDir);
    const modelDone = settings.chatModels.length > 0 && Boolean(activeChatModel(settings).modelName);
    return (
      <PageShell title="创作平台">
        <div className="home-hero">
          <h2>开始你的第一部作品</h2>
          <p>三步就位：配好路径与模型，创建仓库，再从角色卡或空白作品开始创作。</p>
        </div>
        <ol className="home-steps">
          <SetupStep index={1} done={pathsDone} title="配置仓库与素材路径"
            desc="生成的图片、会话记录与导入的素材，都落在你指定的文件夹里。">
            <button type="button" className="btn" onClick={() => props.onSettings("paths")}>
              {pathsDone ? "查看" : "去配置"}
            </button>
          </SetupStep>
          <SetupStep index={2} done={modelDone} title="配置对话模型"
            desc="云端 API、本机 Ollama 或本地模型任选其一，配好可点「测试模型」验证。">
            <button type="button" className="btn" onClick={() => props.onSettings("models")}>
              {modelDone ? "查看" : "去配置"}
            </button>
          </SetupStep>
          <SetupStep index={3} done={false} title="创建第一个仓库与作品"
            desc="仓库是作品的文件夹；作品可空白新建，也可以从角色卡一键创建。">
            <button type="button" className="btn primary" onClick={props.onNewRepo}>
              <FolderPlus size={15} />新建仓库
            </button>
            <button type="button" className="btn" onClick={props.onCharacterCards}>
              从角色卡创建
            </button>
          </SetupStep>
        </ol>
        <button type="button" className="home-guide-link" onClick={props.onGuide}>
          <BookOpen size={15} />新手指引 · 快速开始（图文全流程）
          <ArrowRight size={14} />
        </button>
        <h3 className="home-section-title">资产管理</h3>
        {cards}
      </PageShell>
    );
  }

  return (
    <PageShell
      title="创作平台"
      actions={
        <button type="button" className="btn" onClick={props.onNewRepo}>
          <FolderPlus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />新建仓库
        </button>
      }
    >
      <p className="field-hint home-launcher-tip">从最近作品继续创作，或查看各仓库最新资产。</p>
      {props.recentWorks.length > 0 && (
        <RecentWorksRow works={props.recentWorks} topRepos={props.topRepos}
          coverOf={props.coverOf} onOpenWork={props.onOpenWork}
          onBrowseWorks={props.onBrowseWorks} />
      )}
      <HomeRecentAssets state={recentAssets} onOpenAssets={props.onBrowseAssets}
        onOpenAsset={props.onOpenAsset} />
      <h3 className="home-section-title">快捷管理</h3>
      <QuickEntries
        onCharacterCards={props.onCharacterCards}
        onWorldbook={props.onWorldbook}
        onPreset={props.onPreset}
      />
      <div className="home-footer-links">
        <button type="button" className="home-link-btn" onClick={props.onGuide}>
          <BookOpen size={14} />新手指引
        </button>
      </div>
    </PageShell>
  );
}
