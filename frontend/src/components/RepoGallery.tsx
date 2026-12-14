import { useEffect, useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { Check, ChevronDown, ExternalLink, Eye, FileText, Folder, Images, Music, Play, Plus, RotateCcw, Search, Send, Sparkles, Tag, Trash2, Upload, X } from "lucide-react";
import { activeVlmChat, vlmGapMessage, useSettings } from "../stores/settings";
import {
  listGenerations, deleteDoc, setTags, describeImage, tagStats, pruneGenerations, pruneOrphanRepos,
  repairMediaPaths,
  searchGenerations, setGenerationDescription, type Generation,
  indexVisualGenerations, recordVisualPreference, type VisualPreferenceReason,
  generateThumbs, listTaggers, tagGeneration, describeFromTags, listTagSnapshots, activateTagSnapshot,
  deleteTagSnapshot, tagPreflight,
  type TaggerInfo, type TagSnapshot,
  gbcTagAsset, getGbcGraph, generateMossLayout, vlmCapacity, type SavedGbc,
  listAssetSnapshots, activateFieldSnapshot, deleteFieldSnapshot,
  type AssetSnapshots, type FieldVersionState, type FieldSnapshotFieldName,
  // P1-3 结构化搜索（FTS5）＋ P1-2 回收站（2026-10-18）
  searchAssets, listTrash, restoreAsset, purgeAsset, clearTrash, tagFromText,
  describeMissingAssets, importAssets, reindexAssets,
  // 资产库组（2026-11-16）：批量「转移到组」的组列表与新建入口由上层持有（唯一真源）
  type AssetGroupSummary,
} from "../api/ai";
import { parseAssetQuery, removeTagFromQuery } from "../lib/assetQuery";
import { findSiblingGroup, groupDisplayPath } from "../lib/assetFolders";
import {
  defaultImportRepo, groupChoicesFromGroups, repoPickAncestors, repoPickPath, repoPickTree,
  type RepoChoice, type RepoPickNode,
} from "../lib/repoPickTree";
import { useOverlayRoute } from "../lib/overlayRoute";
import { distributeMasonry, masonryColumnCount } from "../lib/masonry";
import { shouldLoadMore } from "../lib/infiniteScroll";
import { subscribeJobActivities, registerJobTarget } from "../lib/jobActivity";
import { createJob, tickJob, finishJob } from "../api/jobs";
import { imageDataUri } from "../lib/imageData";
import { AI_TAG_PROMPT, fmtCreatedAt, LOCAL_TAG_MODES, seqOf, TAG_BUTTON_MODES, TAG_MODE_HINT, TAG_MODES, VISION_DESC_PROMPT, VLM_TWO_PARA_PROMPT, type TagMode } from "../lib/repoGalleryShared";

import { AlertModal, ConfirmModal } from "./Modal";
import { CopyButton } from "./CopyButton";
import { openLightbox } from "./Lightbox";
import { RepoSyncModal } from "./RepoSyncModal";
import { Pager } from "./Pager";
import { ToastLayer } from "./canvas/ToastLayer";
import type { ToastItem } from "./canvas/CanvasTypes";
import { DROP_MAX_FILES, expandDroppedEntries } from "../lib/dropExpand";
import { importStemKey, planImportBatches, syncOpenDetailFromReceipt } from "../lib/importBatches";
import { isInternalAssetDrag } from "../lib/internalAssetDrag";

// 合并展示时给每张图附带来源仓库 id（资产库按仓库名搜索用）
export type GenWithRepo = Generation & { repoId?: string };

// 导入支持的本机媒体扩展名（与后端 media_metadata 的 IMAGE_/VIDEO_SUFFIXES 对齐）
const IMPORT_MEDIA_EXT = /\.(png|jpe?g|webp|gif|bmp|avif|mp4|webm|mov|mkv|m4v|avi)$/i;
/** 与图片/视频同名的 .txt 作提示词（配对只在本批内按文件名做，不扫磁盘） */
const IMPORT_PROMPT_EXT = /\.txt$/i;

/** item 很多时不再逐个取 entry：大批量普通文件投放逐项调用 webkitGetAsEntry 会同步拖慢主线程，
 *  而文件夹投放（含多选文件夹）一般只有个位数 item。 */
const ENTRY_PROBE_MAX_ITEMS = 64;

/** 拖放里逐个 item 取 entry；只在 drop 事件同步阶段有效，监听器必须当场调用 */
function droppedFileEntries(dt: DataTransfer): FileSystemEntry[] | null {
  try {
    if (!dt.items || dt.items.length === 0 || dt.items.length > ENTRY_PROBE_MAX_ITEMS) return null;
    const entries = Array.from(dt.items)
      .filter((item) => item.kind === "file")
      .map((item) => item.webkitGetAsEntry?.() ?? null)
      .filter((entry): entry is FileSystemEntry => !!entry);
    return entries.length > 0 ? entries : null;
  } catch {
    return null;
  }
}

const dropKeep = (name: string) => IMPORT_MEDIA_EXT.test(name) || IMPORT_PROMPT_EXT.test(name);

/** 导入冲突弹窗的四个选项（2026-11-16 用户定案：覆盖必须由用户选择，绝不自动做） */
type ImportConflictChoice = "skip" | "overwrite" | "rename" | "cancel";

/** 冲突重发只带这些媒体 + 它们的同名 txt（同批其余文件已经导入成功，不重复上传） */
function pickConflictFiles(batch: File[], names: string[]): File[] {
  const media = new Set(names);
  const stems = new Set(names.map(importStemKey));
  return batch.filter((f) => (
    media.has(f.name)
    || (IMPORT_PROMPT_EXT.test(f.name) && stems.has(importStemKey(f.name)))
  ));
}

function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

/** 详情面板分区：小标题 + 上分隔线 + 留白（2026-10-16 加分层感；此前各段平铺成一坨）。 */
function DetailSection({ title, extra, children, first = false }: {
  title: string; extra?: ReactNode; children: ReactNode; first?: boolean;
}) {
  return (
    <div style={{
      marginTop: first ? 0 : 14,
      paddingTop: first ? 0 : 10,
      borderTop: first ? "none" : "1px solid var(--border)",
    }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
        <span style={{ fontSize: 11.5, color: "var(--text-muted)", letterSpacing: 0.4 }}>{title}</span>
        {extra != null && <span style={{ marginLeft: "auto", display: "flex", alignItems: "center" }}>{extra}</span>}
      </div>
      {children}
    </div>
  );
}

/** 两列键值行：左标签定宽灰字、右值自适应（比用全角空格凑对齐稳）。 */
function DetailKV({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div style={{ display: "flex", gap: 10, fontSize: 12.5, lineHeight: 1.9 }}>
      <span style={{ color: "var(--text-muted)", width: 58, flexShrink: 0 }}>{label}</span>
      <span style={{ flex: 1, minWidth: 0, wordBreak: "break-all" }}>{children}</span>
    </div>
  );
}


// 标签条里的胶囊下拉（2026-10-18 用户实拍：原生 select 白底高框、文字被截成
// 「v1·wd-si…」，和周围胶囊标签/小图标按钮格格不入）。改用同一套语言：
// 虚线胶囊（同 .tag-add）+ 浮层列表（同 .tag-menu），选中项打勾。
function TagPillSelect({
  label, title, options, value, onChange,
}: {
  label: string;
  title?: string;
  options: { value: string; label: string }[];
  value: string;
  onChange: (value: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLSpanElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);
  const active = options.find((o) => o.value === value);
  return (
    <span className="tag-pill-select" ref={ref} onClick={(e) => e.stopPropagation()}>
      <button type="button" className={`tag-pill ${open ? "open" : ""}`}
        title={title} aria-haspopup="listbox" aria-expanded={open}
        onClick={() => setOpen((v) => !v)}>
        <span className="tag-pill-label">{active?.label ?? label}</span>
        <ChevronDown size={11} className="tag-pill-caret" />
      </button>
      {open && (
        <div className="tag-pill-pop" role="listbox">
          {options.map((o) => (
            <button key={o.value} type="button" role="option" aria-selected={o.value === value}
              className={o.value === value ? "on" : ""}
              onClick={() => { onChange(o.value); setOpen(false); }}>
              <Check size={11} className="tag-pill-check"
                style={{ opacity: o.value === value ? 1 : 0 }} />
              {o.label}
            </button>
          ))}
        </div>
      )}
    </span>
  );
}

// 字段版本胶囊（2026-11-18）：提示词/视觉描述/GBC 场景图与标签快照同款交互——
// 胶囊下拉选版 + 删除当前版。label 展示 model/label 与生成时间，选中项打勾。
function FieldVersionPill({ state, title, onChange, onDelete }: {
  state: FieldVersionState;
  title: string;
  onChange: (snapshotId: string) => void;
  onDelete: (snapshotId: string) => void;
}) {
  const snaps = state.snapshots;
  const activeId = state.active || snaps[snaps.length - 1]?.id || "";
  const fmt = (at: number) => {
    const d = new Date((at || 0) * 1000);
    return Number.isNaN(d.getTime()) || !at ? ""
      : `${d.getMonth() + 1}-${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  };
  return (
    <>
      <TagPillSelect
        label={`版本 v${snaps.length}`}
        title={title}
        value={activeId}
        onChange={onChange}
        options={snaps.map((s, i) => ({
          value: s.id,
          label: `v${i + 1} · ${s.model || s.label || "记录"} · ${fmt(s.at)}`,
        }))}
      />
      <button className="tag-add" title="删除当前选中的版本（不可恢复；删当前版会回退到最后一版）"
        onClick={() => onDelete(activeId)}>
        <Trash2 size={11} />
      </button>
    </>
  );
}

// 单张图的标签编辑条：加/删标签、AI 打标、WD14 反推、按标签搜索。
function GalleryTags({
  g, tagging, onAdd, onRemove, onTag, mode, onMode, taggers, taggerModel, onTagger,
  onActivateSnapshot, onSearch, onAppendSearch, onClear, onDeleteSnapshot,
}: {
  g: Generation; tagging: boolean;
  onAdd: (t: string) => void; onRemove: (t: string) => void;
  /** 统一反推入口（按 mode 分派：wd14 / ai / vlm 两段式） */
  onTag: () => void;
  mode: string; onMode: (mode: string) => void;
  taggers: TaggerInfo[]; taggerModel: string; onTagger: (id: string) => void;
  onActivateSnapshot: (snapshotId: string) => void;
  onSearch: (t: string) => void; onAppendSearch: (t: string) => void; onClear: () => void;
  /** 删除当前选中的标签版本（整版删除）；不传则不显示删除入口 */
  onDeleteSnapshot?: (snapshotId: string) => void;
}) {
  const snaps: TagSnapshot[] = (() => {
    try {
      const arr = JSON.parse(g.tag_snapshots || "[]");
      return Array.isArray(arr) ? (arr as TagSnapshot[]) : [];
    } catch { return []; }
  })();
  const [adding, setAdding] = useState(false);
  const [val, setVal] = useState("");
  const [menuTag, setMenuTag] = useState<string | null>(null);  // 当前弹悬浮框的标签
  const rootRef = useRef<HTMLDivElement | null>(null);
  const commit = () => { if (val.trim()) onAdd(val.trim()); setVal(""); setAdding(false); };
  // 回车：存下当前标签后不关闭，清空并留在输入框，接着输下一个（连续加标签）
  const commitContinue = () => { if (val.trim()) onAdd(val.trim()); setVal(""); };

  // 点标签外部（含弹框外）关闭悬浮菜单
  useEffect(() => {
    if (!menuTag) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setMenuTag(null);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [menuTag]);

  return (
    <div className="gallery-tags" ref={rootRef} onClick={(e) => e.stopPropagation()}>
      {g.tags.map((t) => (
        <span key={t} className="tag-chip" style={{ position: "relative" }}>
          <span className="tag-chip-label" onClick={() => setMenuTag(menuTag === t ? null : t)}>{t}</span>
          <X size={11} className="tag-chip-x" onClick={() => onRemove(t)} />
          {menuTag === t && (
            <div className="tag-menu" onClick={(e) => e.stopPropagation()}>
              <button onClick={() => { onSearch(t); setMenuTag(null); }}>🔍 搜索此标签</button>
              <button onClick={() => { onAppendSearch(t); setMenuTag(null); }}>＋ 添加此标签</button>
            </div>
          )}
        </span>
      ))}
      {adding ? (
        <input
          autoFocus
          className="tag-input"
          value={val}
          onChange={(e) => setVal(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); commitContinue(); } if (e.key === "Escape") { setVal(""); setAdding(false); } }}
          placeholder="标签"
        />
      ) : (
        <button className="tag-add" title="加标签" onClick={() => setAdding(true)}>
          <Plus size={11} />
        </button>
      )}
      {/* 统一反推入口：一个按钮 + 模式选择（2026-10-18 用户定案，三个机制不再各占一键）。
          图标随模式变（#3：desc 模式不再与其他模式共用同一图标，避免误以为会出标签）。 */}
      <button className="tag-add" title={TAG_MODE_HINT[mode] ?? "反推打标"}
        disabled={tagging} onClick={onTag}>
        {tagging ? "…"
          : mode === "desc" || mode === "tipo" ? <FileText size={11} />
          : mode === "wd14" || mode === "pixai" ? <Tag size={11} />
          : mode === "ai" ? <Eye size={11} />
          : <Sparkles size={11} />}
      </button>
      <TagPillSelect
        label="反推模式"
        title={TAG_MODE_HINT[mode] ?? "反推模式"}
        value={mode}
        onChange={onMode}
        options={TAG_BUTTON_MODES}
      />
      {snaps.length > 0 && (
        <TagPillSelect
          label={`版本 v${snaps.length}`}
          title={`标签版本（每次反推存一版，共 ${snaps.length} 版；切换只换当前生效版，不丢旧版）`}
          value={g.active_tag_snapshot || snaps[snaps.length - 1].id}
          onChange={onActivateSnapshot}
          options={snaps.map((s, i) => ({
            value: s.id,
            label: `v${i + 1} · ${s.model || "tag"} · ${s.tags.length} 标签`,
          }))}
        />
      )}
      {/* 版本垃圾桶（2026-11-18）：删除**当前选中的整版快照**（标签/模型/时间一并移除），
          不是只删标签——先在版本下拉里选好要删的哪版再点。 */}
      {snaps.length > 0 && onDeleteSnapshot && (
        <button
          className="tag-add"
          title="删除当前选中的标签版本（整版删除，不可恢复）"
          onClick={() => onDeleteSnapshot(g.active_tag_snapshot || snaps[snaps.length - 1].id)}
        >
          <Trash2 size={11} />
        </button>
      )}
      {/* 打标模型选择：wd14/pixai 档只列本家族（GBC 已挪到面板按钮，复用上方标签快照） */}
      {(() => {
        const family = mode === "wd14" ? "wd14" : mode === "pixai" ? "pixai" : null;
        if (family === null) return null;
        const opts = taggers.filter((t) => t.available && t.family === family);
        if (opts.length < 2 || !taggerModel) return null;
        return (
          <TagPillSelect
            label="打标模型"
            title="反推打标模型"
            value={taggerModel}
            onChange={onTagger}
            options={opts.map((t) => ({ value: t.id, label: t.name }))}
          />
        );
      })()}
      {g.tags.length > 0 && (
        <button className="tag-add" title="清除全部标签" onClick={onClear}>
          <Trash2 size={11} />
        </button>
      )}
    </div>
  );
}

const MEDIA_KIND_LABEL = { all: "全部", image: "图片", video: "视频", audio: "音频" } as const;

// 仓库图片网格：拉取一组仓库的生成记录（图+提示词），点击看大图与生成参数。
// repoIds 传多个时合并展示（顶层仓库聚合自身 + 所有子仓库的图）。
// 支持：出图后自动刷新、超量折叠、删除资产索引（保留本机文件）。
//
// 2026-11-16 资产库改成文件夹式导航后，本组件同时承担「文件夹内的图片网格」：
// - groupId：组视图（后端按组成员过滤，不叠仓库范围）；
// - ungroupedOnly：仓库文件夹视图（只列未归组的图，与文件夹角标同口径）。
export function RepoGallery({
  repoIds, embed, repoNames, hideTitle, enhanced, onSendToChat, onSendAsRecipe, onBatchSendToCanvas,
  groupId = "", ungroupedOnly = false, includeGroupIds, assetGroups, onMoveToGroup, onCreateGroup,
  newGroupRepoId = "", repoChoices, groupName = "", focusGen, onFocusOpened,
}: {
  repoIds: string[];
  embed: ReturnType<typeof useSettings>["settings"]["embedModel"];
  repoNames?: Record<string, string>;
  hideTitle?: boolean;
  enhanced?: boolean;                          // 资产库页开：批量删除/标签统计排序/发送至对话
  onSendToChat?: (g: GenWithRepo) => void;     // 发送至对话框（仅图片，弹框选仓库由上层处理）
  onSendAsRecipe?: (g: GenWithRepo) => void;   // 发送至对话（完整配方：提示词+图片/参考图）
  onBatchSendToCanvas?: (items: GenWithRepo[]) => void;  // 批量发送至画布（选目标小仓库）
  /** 组视图：非空 ⇒ 只列该组成员（后端不叠仓库范围） */
  groupId?: string;
  /** 仓库文件夹视图：只列未归组资产（与文件夹角标同口径） */
  ungroupedOnly?: boolean;
  /** 同目录同名合并视图（2026-12-02）：与 ungroupedOnly 同时给 ⇒ 显示
   *  「该仓库未归组图 + 这些组内的图」的并集（前端两批查询合并，后端 group 作用是互斥的）。 */
  includeGroupIds?: string[];
  /** 可转移的目标组（上层统一拉取，避免两处各自缓存漂移） */
  assetGroups?: AssetGroupSummary[];
  /** 批量转移：返回实际移动张数（上层负责刷新文件夹摘要） */
  onMoveToGroup?: (ids: string[], groupId: string) => Promise<number>;
  /** 新建组并返回（转移弹层里「新建组并转移」用；失败返回 null）。
   *  parentId 非空＝建在该组内；repoId 非空＝挂在那个仓库视图下（仅顶层组生效） */
  onCreateGroup?: (
    name: string, parentId?: string, repoId?: string,
  ) => Promise<AssetGroupSummary | null>;
  /** 当前所在仓库（2026-11-25）：批量条「新建组并转移」把组挂到这个仓库下 */
  newGroupRepoId?: string;
  /** 导入目标仓库的层级（含 parentId / 最近使用）：有值时导入弹层按文件夹树展示 */
  repoChoices?: RepoChoice[];
  /** 当前组名：导入弹层标题与「导入当前组」说明用 */
  groupName?: string;
  /** 首页资产卡深链焦点（2026-11-18，一次性）：到达即打开该资产详情弹窗（不必等列表加载完） */
  focusGen?: Generation | null;
  /** 焦点已消费（弹窗已开）：上游清空一次性状态，避免后续 scope 切换重挂载时重复弹 */
  onFocusOpened?: () => void;
}) {
  const { settings } = useSettings();
  const [items, setItems] = useState<GenWithRepo[]>([]);
  const [loading, setLoading] = useState(true);
  const [active, setActive] = useState<GenWithRepo | null>(null);
  // 异步导入收尾要读「此刻开着的详情」：runImportCore 的闭包 active 可能是投放那一帧的旧值，
  // 用 ref 跟住最新，导入更新提示词后才能把新内容同步进正开着的弹窗（不必手动刷新）。
  const activeRef = useRef<GenWithRepo | null>(null);
  activeRef.current = active;
  // 素材详情开着就占一段历史：手机返回键先关详情，而不是退掉资产库（#95）。
  useOverlayRoute(active ? "asset-detail" : null, () => setActive(null));
  // 首页资产卡深链（2026-11-18）：焦点到达即开详情弹窗——直接用首页带过来的完整生成记录，
  // 不必等列表加载完（该资产可能是组里的旧图，不在第一页）；上游回调清空焦点，
  // 之后 scope 切换重挂载本画廊时 focusGen 已为 null，不会重复弹。
  useEffect(() => {
    if (!focusGen) return;
    setActive({ ...focusGen, repoId: focusGen.repo_id });
    onFocusOpened?.();
  }, [focusGen, onFocusOpened]);
  // 详情面板的图片实际像素尺寸（图片加载后读 naturalWidth/Height；与画布详情同款做法）
  const [detailImgSize, setDetailImgSize] = useState<{ w: number; h: number } | null>(null);
  const [page, setPage] = useState(1);
  const [deleting, setDeleting] = useState<Generation | null>(null);
  const [tagQuery, setTagQuery] = useState("");      // 标签/提示词搜索
  // 正在反推/描述/场景图的图 id 集合（2026-11-19：原单 id 只能锁一张——并发批量时其余在跑的图
  // 按钮仍可点、自动补 MOSS 布局只设 mossBusy 不设 tagging ⇒ 场景图按钮照样可点。改集合后逐张锁/逐张解，
  // 不在集合里的别的图不受影响、仍可点；排队沿用后端 FifoGate + batchConcurrency，不另造调度器）。
  const [taggingIds, setTaggingIds] = useState<Set<string>>(() => new Set());
  const markTagging = (id: string, on: boolean) => setTaggingIds((prev) => {
    const next = new Set(prev);
    if (on) next.add(id); else next.delete(id);
    return next;
  });
  // 可插拔打标器：可用模型列表 + 当前选择（默认取后端 default 且已安装的）
  const [taggers, setTaggers] = useState<TaggerInfo[]>([]);
  const [taggerModel, setTaggerModel] = useState("");
  // 反推模式（统一入口用）：vlm 两段式 / wd14 本地 / ai 视觉模型；存 localStorage 跨会话记住
  const [tagMode, setTagMode] = useState<string>(() => {
    try {
      const saved = localStorage.getItem("demiurge.tagMode");
      // 只对中央按钮可见档 sanitise：旧版持久化的 gbc/desc 已挪到面板按钮，回落 vlm
      return saved && TAG_BUTTON_MODES.some((m) => m.value === saved) ? saved : "vlm";
    } catch { return "vlm"; }
  });
  useEffect(() => {
    try { localStorage.setItem("demiurge.tagMode", tagMode); } catch { /* 隐私模式忽略 */ }
  }, [tagMode]);
  useEffect(() => {
    let alive = true;
    listTaggers().then((r) => {
      if (!alive) return;
      setTaggers(r.items);
      const chosen = r.items.find((t) => t.id === r.default && t.available)?.id
        || r.items.find((t) => t.available)?.id || "";
      setTaggerModel((cur) => cur || chosen);
    }).catch(() => { /* 后端未就绪时静默走默认 */ });
    return () => { alive = false; };
  }, []);
  // Toast 队列：非阻断状态提示（打标/删除/描述/索引等）用自动渐隐弹窗替代模态框。
  // 错误留更久（6s）：失败文案常带下一步怎么做（如「切本地视觉模型重跑」），2.2s 读不完。
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const toastIdRef = useRef(0);
  const showToast = useCallback((msg: string, kind: "info" | "error" | "success" = "info") => {
    const id = ++toastIdRef.current;
    setToasts((prev) => [...prev, { id, msg, kind }]);
    setTimeout(() => setToasts((prev) => prev.filter((t) => t.id !== id)), kind === "error" ? 6000 : 2200);
  }, []);
  const [selMode, setSelMode] = useState(false);     // 批量选择模式（增强页开）
  const [selected, setSelected] = useState<Set<string>>(new Set());  // 选中的图 id
  const [batchDel, setBatchDel] = useState(false);   // 批量删除确认
  // 2026-11-16 批量「转移到组」：弹层里列组（上层给）+ 新建组并转移。
  const [moveOpen, setMoveOpen] = useState(false);
  const [moveBusy, setMoveBusy] = useState(false);
  const [newGroupName, setNewGroupName] = useState("");
  const [newGroupRepo, setNewGroupRepo] = useState(newGroupRepoId);
  useEffect(() => { setNewGroupRepo(newGroupRepoId); }, [newGroupRepoId]);
  const moveRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!moveOpen) return;
    const onDown = (e: MouseEvent) => {
      if (moveRef.current && !moveRef.current.contains(e.target as Node)) setMoveOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMoveOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [moveOpen]);
  // 2026-10-18：浏览器侧检测到的裂图 id（缩略图与原图都加载失败）。
  // 后端「清理裂图」按磁盘/probe 判定，外部死链探测失败时会保守保留 ⇒
  // 这里以**渲染事实**兜底：工具栏出「删除 N 条裂图记录」，走既有批量删除确认。
  const [brokenIds, setBrokenIds] = useState<Set<string>>(new Set());
  // P1-3 结构化搜索（tag: 语法 ⇒ 服务端 FTS5）
  const [searching, setSearching] = useState(false);
  const [searchItems, setSearchItems] = useState<GenWithRepo[]>([]);
  // P1-2 回收站（软删除记录：恢复 / 彻底删除 / 清空）
  const [trashMode, setTrashMode] = useState(false);
  const [trashItems, setTrashItems] = useState<GenWithRepo[]>([]);
  const [trashLoading, setTrashLoading] = useState(false);
  const [purgeTarget, setPurgeTarget] = useState<GenWithRepo | null>(null);
  const [restoringId, setRestoringId] = useState("");
  const [clearConfirm, setClearConfirm] = useState(false);
  const [showTagCloud, setShowTagCloud] = useState(false);  // 标签统计面板
  // P1-6（2026-10-28）：维护类动作（同步体检/描述/索引/缩略图/清理裂图/孤儿仓库）
  // 从工具栏按钮流收进「维护」下拉，工具栏只留查找—筛选—维护三层。
  const [maintOpen, setMaintOpen] = useState(false);
  const maintRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!maintOpen) return;
    const onDown = (e: MouseEvent) => {
      if (!maintRef.current?.contains(e.target as Node)) setMaintOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMaintOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [maintOpen]);
  const [allTags, setAllTags] = useState<{ tag: string; count: number }[]>([]);  // 后端全量标签统计
  const [semanticMode, setSemanticMode] = useState(false);
  const [semanticItems, setSemanticItems] = useState<GenWithRepo[]>([]);
  // 批量视觉描述：提交给后端后只持有 job_id（2026-10-18）。
  // 原浏览器端循环跑有三个硬伤：只覆盖已加载条目、切页即断、没有持久化进度。
  const [describeJobId, setDescribeJobId] = useState("");
  const [visualIndexing, setVisualIndexing] = useState(false);
  const [semanticReindexing, setSemanticReindexing] = useState(false);   // 补语义索引（按需唤醒）
  const [thumbnailing, setThumbnailing] = useState(false);   // P0-2：补生成缩略图中
  // 切换详情对象时重置图片尺寸（读新图的 naturalWidth/Height）
  useEffect(() => { setDetailImgSize(null); }, [active]);

  // 详情参数键名归一：后端默认路径给 snake、keyset 分页路径给 camel（两套都要认，否则静默空）
  const dTemplate = active ? (active.templateName || active.template_name || "") : "";
  const dModel = active ? (active.modelName || active.model_name || "") : "";
  const dLoras = active
    ? (Array.isArray(active.loraNames) && active.loraNames.length > 0
      ? active.loraNames
      : (active.lora_names || "").split(",").map((s) => s.trim()).filter(Boolean))
    : [];
  // 本地导入提取的生成参数（source_meta.generation；非导入记录为 undefined）
  const genMeta = active?.sourceMeta?.generation;
  const genParams = genMeta?.params || {};
  const genParam = (key: string) => {
    const value = genParams[key];
    return value === undefined || value === null || value === "" ? "" : String(value);
  };

  const [preferenceBase, setPreferenceBase] = useState<GenWithRepo | null>(null);
  const [preferenceReason, setPreferenceReason] = useState<VisualPreferenceReason>("character");
  const [savingPreference, setSavingPreference] = useState(false);
  const [mediaFilter, setMediaFilter] = useState<"all" | "image" | "video" | "audio">("all");  // M2.2 媒体类型筛选（P2-2 补音频）
  const [hasMore, setHasMore] = useState(false);         // P0-1：分页模式是否还有下一页
  const [totalCount, setTotalCount] = useState(0);       // 命中总数（后端回；0=未知 ⇒ 退回虚拟页）
  const [loadMoreError, setLoadMoreError] = useState(""); // 翻页失败原因（无限滚动下否则「毫无反应」）
  const loadingMoreRef = useRef(false);                  // 并发翻页闸（见 loadMore 注释）
  const [loadingMore, setLoadingMore] = useState(false); // P0-1：正在加载下一页
  const [fullyLoaded, setFullyLoaded] = useState(false); // P0-1：已升级全量（搜索/筛选触发一次，sticky）
  const prevKeyRef = useRef("");                          // P0-1：检测切仓库（重置回分页浏览态）
  const PAGE_SIZE = 32; // 一行 8 个 × 四行
  const MAX_FETCH = 512;  // 单笔拉取上限（16 页）：跳远页链式补，别一笔打几万条
  // P0-1 分页浏览态（2026-10-18 扩到多仓库）：资产库页 + 未升级全量。
  // 多仓库走后端合并 keyset（repo_ids）⇒ 聚合页不再全量 dump（千图库首屏提速）。
  const browsing = enhanced && !fullyLoaded;

  // AI 打标专用对话模型（与生图主流程用的是同一处配置）
  // 图像描述/反推一律用「视觉大模型（VLM）」——不能用普通对话模型（云对话模型普遍拒识图，
  // 2026-10-18 用户实测「素材/资产生成描述后仍空」根因就在此：claude 经第三方代理拒答）。
  const vlmChat = activeVlmChat(settings);
  // GBC 场景图：按资产 id 缓存（跑一次几分钟，切详情/切模式不该重跑）。
  // 打开详情时按需取一次后端已存的那份；没跑过就是空。
  const [gbcGraphs, setGbcGraphs] = useState<Record<string, SavedGbc>>({});
  const activeGbc = active ? gbcGraphs[active.id] : undefined;
  // GBC 场景图 / 纯视觉描述都只对本机图片成立（视频/音频没有可反推的画面）。
  const activeIsImage = !!active && active.mediaType !== "video" && active.mediaType !== "audio";
  // 官方完整布局：GBC 打标成功后自动生成（用户定案只交付这份 JSON），
  // 生成一次要几十秒（视觉模型写五段文字），按资产记 busy/错误。
  const [mossBusy, setMossBusy] = useState<Record<string, boolean>>({});
  const [mossErrors, setMossErrors] = useState<Record<string, string>>({});
  // 官方布局在途请求的取消句柄（2026-11-19 真机）：删掉/切回场景图、或重跑 GBC 时旧请求
  // 已经注定写不进去（或会写到新图上），必须主动中断；否则 mossBusy 永远为真 ⇒
  // 「生成中…」不消失、场景图按钮 disabled，用户被锁死。
  const mossAbort = useRef<Record<string, AbortController>>({});
  const cancelMoss = (id: string) => {
    mossAbort.current[id]?.abort();
    delete mossAbort.current[id];
    setMossBusy((m) => (m[id] ? { ...m, [id]: false } : m));
    setMossErrors((m) => (m[id] ? { ...m, [id]: "" } : m));
  };
  // 兜底（2026-11-19 真机）：场景图被删/切到空版本后，在途的布局已注定写不进去
  // （后端 `save_layout` 是 `update … where asset_id`，行没了就是空操作），不能干等 300s 超时
  // ——只要当前资产的场景图从缓存里消失，就立刻中断。不依赖「删除按钮自己记得调 cancelMoss」，
  // 任何让 `gbcGraphs[id]` 变空的路径都会被这条接住。
  useEffect(() => {
    const id = active?.id;
    if (!id || !mossBusy[id] || gbcGraphs[id]) return;
    cancelMoss(id);
    // cancelMoss 每次渲染都是新函数，故意不入依赖：只在「忙 && 图没了」这一刻触发。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active?.id, gbcGraphs, mossBusy]);
  // 场景图按钮的锁：反推在跑（taggingIds）或官方布局在补（mossBusy，含打开老资产自动补生成）
  // 都算忙（2026-11-19 用户实锤的 bug，`taggingLock.test.tsx` 锁着）。布局卡死时靠
  // `cancelMoss` 把它解开——删/切场景图、重跑 GBC 都会调它，不是靠放开这个按钮。
  const gbcBusy = !!active && (taggingIds.has(active.id) || !!mossBusy[active.id]);

  // 自动生成官方布局：GBC 打标成功分支与「打开老资产」都走它。
  // 不弹 toast：批量打标逐张弹会刷屏，结果由调用方的汇总 / 面板错误区呈现。
  const genMossLayout = async (id: string): Promise<{ ok: boolean; elapsed_s?: number; error?: string }> => {
    if (!id || mossBusy[id]) return { ok: false, error: "正在生成" };
    if (!vlmChat) {
      const msg = vlmGapMessage(settings);
      setMossErrors((m) => ({ ...m, [id]: msg }));
      return { ok: false, error: msg };
    }
    setMossBusy((m) => ({ ...m, [id]: true }));
    setMossErrors((m) => ({ ...m, [id]: "" }));
    const controller = new AbortController();
    mossAbort.current[id] = controller;
    try {
      const r = await generateMossLayout(id, vlmChat, controller.signal);
      setGbcGraphs((m) => ({
        ...m,
        [id]: {
          ...(m[id] || { ok: true }),
          moss_layout: { layout: r.layout, parts: r.parts, model: r.model, elapsed_s: r.elapsed_s,
            scene: r.scene, audit: r.audit },
          layout_gap: [],
        },
      }));
      return { ok: true, elapsed_s: r.elapsed_s || 0 };
    } catch (e) {
      // 主动取消（删图/切版本/重跑 GBC）：不是失败，也不再回取存档——
      // 场景图可能已经没了，回取只会把旧布局重新塞回面板。
      if (controller.signal.aborted) return { ok: false, error: "已停止" };
      // 超时/断流 ≠ 没写成：后端会继续跑完再回存 `asset_gbc`（整链常擦过 300s 上限）
      // ⇒ 再取一次存档，有布局就按成功算，别把「已写好」报成「生成失败」。
      try {
        const saved = await getGbcGraph(id);
        if (saved.ok && saved.moss_layout?.layout) {
          setGbcGraphs((m) => ({ ...m, [id]: { ...(m[id] || { ok: true }), ...saved } }));
          setMossErrors((m) => ({ ...m, [id]: "" }));
          return { ok: true, elapsed_s: saved.moss_layout.elapsed_s || 0 };
        }
      } catch { /* 取不到存档就按原错误报 */ }
      const msg = e instanceof Error ? e.message : String(e);
      setMossErrors((m) => ({ ...m, [id]: msg }));
      return { ok: false, error: msg };
    } finally {
      if (mossAbort.current[id] === controller) delete mossAbort.current[id];
      setMossBusy((m) => ({ ...m, [id]: false }));
    }
  };

  useEffect(() => {
    const id = active?.id;
    if (!id || gbcGraphs[id]) return;
    let alive = true;
    void getGbcGraph(id)
      .then((saved) => {
        if (alive && saved.ok) setGbcGraphs((m) => ({ ...m, [id]: saved }));
      })
      .catch(() => { /* 没跑过 GBC / 后端未就绪：详情里不显示这一段 */ });
    return () => { alive = false; };
  }, [active?.id, gbcGraphs]);

  // 字段版本快照（2026-11-18）：打开详情时一次补拉标签 + 提示词/描述/GBC 场景图四个字段。
  // 标签部分 patch 进条目——修复「标签版本下拉只在本次会话打过标后才显示」的隐性缺口
  // （重开应用后老资产的 tag_snapshots 不在列表响应里，此前只有再打一次标才会出现）。
  const [assetSnaps, setAssetSnaps] = useState<Record<string, AssetSnapshots>>({});
  const activeSnaps = active ? assetSnaps[active.id] : undefined;
  useEffect(() => {
    const g = active;
    if (!g) return;
    const id = g.id;
    const repoId = (g as GenWithRepo).repoId || g.repo_id || repoIds[0];
    let alive = true;
    void listAssetSnapshots(id, repoId, embed)
      .then((bundle) => {
        if (!alive) return;
        setAssetSnaps((m) => ({ ...m, [id]: bundle }));
        const tags = bundle.tags;
        if (tags && tags.snapshots.length > 0) {
          patchItem(id, {
            tag_snapshots: JSON.stringify(tags.snapshots),
            active_tag_snapshot: tags.active,
          });
        }
      })
      .catch(() => { /* 后端离线：版本下拉不显示，详情主体不受影响 */ });
    return () => { alive = false; };
  }, [active?.id]);

  // 老资产 / 上次生成失败 / **布局残缺**：打开详情时补生成一次（重开详情可再试）。
  // 残缺判据来自后端 `/gbc-graph` 的 `layout_gap`：compose 会给每个实体各补一条 item，
  // 所以「有布局」不等于「写全了」——模型漏写的那些其实是 GBC 旧描述兜底（2026-11-18）。
  // ref 记住本次打开是否试过，避免批量打标更新其它资产时反复触发生成。
  const autoLayoutFor = useRef("");
  useEffect(() => {
    const id = active?.id;
    if (!id) { autoLayoutFor.current = ""; return; }
    const saved = gbcGraphs[id];
    if (!saved || autoLayoutFor.current === id) return;
    const complete = !!saved.moss_layout?.layout && !(saved.layout_gap?.length);
    if (!saved.ok || complete || (saved.outline?.entities.length ?? 0) === 0) {
      autoLayoutFor.current = id;
      return;
    }
    autoLayoutFor.current = id;
    void genMossLayout(id);
  }, [active?.id, gbcGraphs]);

  // 作用域签名：仓库集合 + 组/未归组过滤（2026-11-16）。切文件夹/切组必须重置分页态，
  // 否则会沿用上一个文件夹的 fullyLoaded 与页码，出现「新文件夹里只显示半页」。
  const key = [repoIds.join(","), groupId || "", ungroupedOnly ? "ungrouped" : "",
    (includeGroupIds || []).join(",")].join("|");
  const reposSet = repoIds;
  // embed 是设置派生的对象，父级每次重渲染都可能给新引用（内联 resolvedEmbedModel）。
  // 直接进依赖 ⇒ 任何父级状态变化都重拉列表 + 骨架屏闪一下（2026-11-16 用户报障：
  // 0 素材的组也会时不时闪出一排空格子）。依赖用内容签名，只有配置真变才重取。
  const embedKey = JSON.stringify(embed);
  // 「加载骨架」只属于作用域/筛选真正变化后的首次取数；同作用域的后台刷新保持现有画面，
  // 否则空库每次刷新都会先闪一排空格子再回到空态。
  const viewSig = `${key}|${mediaFilter}`;
  const [loadedSig, setLoadedSig] = useState("");
  // 作用域盖章（2026-11-19 用户实锤：进组/进文件夹偶发「共 0 条」+ 空组文案，刷新进入才好）。
  // refresh 捕获调用时的 viewSig；请求在途、空重试（800ms）、saved 延迟刷新（700ms）落地时
  // 若视图已切走，旧作用域的回执一律丢弃——否则旧文件夹（图全归了组 ⇒ ungrouped 视图为空）
  // 的 0 条会盖掉新组的列表。这些延迟链不随导航 effect 重跑而取消，故在 refresh 落地边界统一验章。
  const viewSigRef = useRef(viewSig);
  viewSigRef.current = viewSig;

  // P0-1 分页浏览态：资产库页 + 未升级全量。needFull=false 时首屏只拉一页。
  // 多仓库由后端合并 keyset（同一游标各库取 limit+1 后归并）⇒ 也不再全量。
  const needFull = !enhanced || fullyLoaded;

  // P1-3（2026-10-18）：`tag:xxx` 语法 ⇒ 服务端结构化搜索（FTS5 + asset_tags 精确 AND）。
  // 无 tag: 前缀时维持旧口径（自由文本/仓库名，走客户端过滤），不改变既有输入习惯。
  const structured = parseAssetQuery(tagQuery);
  const serverSearch = enhanced && !trashMode && structured.tags.length > 0;

  const refresh = (retryLeft = 1, full = needFull) => {
    const stamp = viewSig;
    let alive = true;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    // 视图已切走 ⇒ 这次刷新属于旧作用域，连 loading/请求都不发，直接作废
    if (stamp !== viewSigRef.current) return () => { alive = false; };
    setLoading(true);
    setBrokenIds(new Set());   // 2026-10-18：刷新/切仓库后旧裂图集合作废（防计数虚高）
    // 单仓库传字符串、多仓库传数组（后端走 list_generations_multi 合并分页）
    const scope: string | string[] = repoIds.length === 1 ? repoIds[0] : repoIds;
    // 媒体类型下推 SQL（2026-10-19）：total 与 items 同口径，分页条才是真页数
    const media = mediaFilter === "all" ? "" : mediaFilter;
    // 组/文件夹作用域（2026-11-16）：组视图不叠仓库范围，文件夹视图只列未归组
    const groupOpts = { groupId: groupId || "", ungrouped: ungroupedOnly === true };
    // 同目录同名合并视图（2026-12-02）：后端 group 作用域互斥（group_id 或 ungrouped），
    // 故前端分两批取（未归组 + 各组内），再按 id 合并去重。
    const unionGroups = (includeGroupIds || []).filter(Boolean);
    const dedupe = (lists: GenWithRepo[][]): GenWithRepo[] => {
      const seen = new Set<string>();
      const merged: GenWithRepo[] = [];
      for (const list of lists) for (const g of list) {
        if (!seen.has(g.id)) { seen.add(g.id); merged.push(g); }
      }
      return merged;
    };
    // ⚠ 分页元信息与 items 必须同批更新：hasMore 先翻转会让 effect 在「items 还是空」
    //   那一帧跑完一次然后早退（本轮「滚到底不加载」的真根因），故统一放到第二段 then。
    let pageMeta = { hasMore: false, total: 0 };
    const firstPage = () => {
      if (unionGroups.length > 0) {
        // union 视图一次取全（组内图 + 未归组图都不大，分页交给前端合并后一次性渲染）
        return Promise.all([
          listGenerations(scope, embed, { mediaType: media, groupId: "", ungrouped: true })
            .then((r) => (r.items || []).map((g) => ({ ...g, repoId: g.repo_id || repoIds[0] } as GenWithRepo)))
            .catch(() => [] as GenWithRepo[]),
          ...unionGroups.map((gid) => listGenerations(scope, embed, { mediaType: media, groupId: gid })
            .then((r) => (r.items || []).map((g) => ({ ...g, repoId: g.repo_id || repoIds[0] } as GenWithRepo)))
            .catch(() => [] as GenWithRepo[])),
        ]).then((lists) => {
          const merged = dedupe(lists);
          pageMeta = { hasMore: false, total: merged.length };
          return merged;
        });
      }
      return listGenerations(scope, embed, { limit: PAGE_SIZE, mediaType: media, ...groupOpts })
        .then((r) => {
          pageMeta = { hasMore: r.has_more === true, total: r.total ?? 0 };
          return (r.items || []).map((g) => ({ ...g, repoId: g.repo_id || repoIds[0] } as GenWithRepo));
        })
        .catch(() => { pageMeta = { hasMore: false, total: 0 }; return [] as GenWithRepo[]; });
    };
    // 组视图：组可跨仓库 ⇒ 一次多仓库合并取全（逐仓库拉 N 次没必要）
    const allPages = () => (groupId
      ? listGenerations(repoIds, embed, { mediaType: media, ...groupOpts })
        .then((r) => (r.items || []).map((g) => ({ ...g, repoId: g.repo_id || "" } as GenWithRepo)))
        .catch(() => [] as GenWithRepo[])
      : Promise.all(repoIds.map((id) =>
        listGenerations(id, embed, { mediaType: media, ...groupOpts })
          .then((r) => (r.items || []).map((g) => ({ ...g, repoId: id } as GenWithRepo)))
          .catch(() => [] as GenWithRepo[]),
      ))
        .then((lists) => {
          // 合并去重（按 id），保留来源仓库 id
          const seen = new Set<string>();
          const merged: GenWithRepo[] = [];
          for (const list of lists) for (const g of list) {
            if (!seen.has(g.id)) { seen.add(g.id); merged.push(g); }
          }
          return merged;
        }));
    (full ? allPages() : firstPage())
      .then((merged) => {
        if (!alive || stamp !== viewSigRef.current) return;   // 落地时再验章：请求在途时可能已导航
        setItems(merged);
        setLoadedSig(viewSig);   // 本作用域首屏已落地 ⇒ 后续刷新不再闪骨架格
        setHasMore(full ? false : pageMeta.hasMore);
        setTotalCount(full ? merged.length : pageMeta.total);
        // 全量标签统计（新增图/改标签后刷新时同步更新，供输入补全）
        if (enhanced) {
          tagStats(repoIds, embed).then((r) => { if (alive) setAllTags(r.items || []); }).catch(() => {});
        }
        // 首次读到空可能是 Chroma 写入尚未可见（刚出图/刚进仓库），短延迟重试一次兜底
        if (merged.length === 0 && retryLeft > 0) {
          retryTimer = setTimeout(() => { if (alive) refresh(retryLeft - 1, full); }, 800);
        }
      })
      .finally(() => { if (alive && stamp === viewSigRef.current) setLoading(false); });
    return () => { alive = false; if (retryTimer) clearTimeout(retryTimer); };
  };

  // ── 导入（2026-11-08）────────────────────────────────────────────────
  // 拖入 / 选择本地图片·视频 → 落盘到 <仓库文件夹>/<作品>/pictures|videos，
  // 并读取内嵌元信息（ComfyUI PNG / A1111 / EXIF / 视频容器标签）→ 提示词与生成参数。
  // 多仓库（资产库聚合页）先选目标作品；子仓库页只有一个仓库时直达。
  const importInputRef = useRef<HTMLInputElement | null>(null);
  const [dragActive, setDragActive] = useState(false);
  // 拖拽里的文件数（items.length，便宜）：上千个时系统/WebView2 可能直接拒收投放，
  // 在遮罩上给出可执行的替代路径（2026-11-16 用户报障：3000 图 + 3000 txt 拖入时鼠标变禁止）。
  const [dragCount, setDragCount] = useState(0);
  const [importing, setImporting] = useState(false);
  const [importPick, setImportPick] = useState<File[] | null>(null);
  // 导入弹层：按层级展开的仓库树 + 当前选中的真实存放仓库
  // （组是虚拟文件夹，文件必须落进某个真实仓库；选定后导完自动归组）。
  const [pickTarget, setPickTarget] = useState("");
  const [pickExpanded, setPickExpanded] = useState<Set<string>>(() => new Set());
  // 同名不同内容的导入冲突：分批导入暂停在这里，等用户四选一
  const [conflictAsk, setConflictAsk] = useState<{
    names: string[];
    resolve: (choice: ImportConflictChoice) => void;
  } | null>(null);
  const askConflictChoice = (names: string[]) => new Promise<ImportConflictChoice>((resolve) => {
    setConflictAsk({ names, resolve });
  });
  const resolveConflict = (choice: ImportConflictChoice) => {
    const pending = conflictAsk;
    setConflictAsk(null);
    pending?.resolve(choice);
  };

  // 选择树＝仓库树＋自建组树混排（2026-11-18 用户报障：拖文件夹建的组不在导入选项里）。
  // 组是虚拟文件夹：选中组时物理仓库按「最近使用」解析，导完归组（同拖拽进组口径）。
  const importChoices = useMemo<RepoChoice[]>(() => {
    const repos = repoChoices && repoChoices.length > 0
      ? repoChoices
      : repoIds.map((id) => ({ id, name: repoNames?.[id] || id }));
    return assetGroups && assetGroups.length > 0
      ? [...repos, ...groupChoicesFromGroups(assetGroups)]
      : repos;
  }, [repoChoices, repoIds, repoNames, assetGroups]);
  const importTree = useMemo(() => repoPickTree(importChoices), [importChoices]);
  const newGroupRepoChoices = useMemo<RepoChoice[]>(() => (
    repoChoices?.length ? repoChoices : repoIds.map((id) => ({
      id, name: repoNames?.[id] || id, kind: "repo" as const,
    }))
  ), [repoChoices, repoIds, repoNames]);
  const importPickRows = useMemo(() => {
    const rows: RepoPickNode[] = [];
    const walk = (nodes: RepoPickNode[]) => {
      for (const node of nodes) {
        rows.push(node);
        if (pickExpanded.has(node.id)) walk(node.children);
      }
    };
    walk(importTree);
    return rows;
  }, [importTree, pickExpanded]);
  const pickTargetLabel = useMemo(
    () => repoPickPath(importChoices, pickTarget).join(" / "),
    [importChoices, pickTarget],
  );
  const pickGroup = useMemo(
    () => importChoices.find((c) => c.id === pickTarget && c.kind === "group") || null,
    [importChoices, pickTarget],
  );
  // 组的成员仓库（组摘要真源，父组视图/未加载成员时也拿得到）；只认前端注册表里仍存在的仓库。
  const groupRepoIds = (gid: string): string[] =>
    (assetGroups?.find((g) => g.id === gid)?.repo_ids ?? []).filter((id) => repoIds.includes(id));
  // 选组导入的物理存放：优先组里已有图所在的仓库（最早成员优先），而不是最近使用仓库。
  // 否则「组的图在 A 仓库、重拖却存进 B 仓库」会绕过按文件夹的去重、堆出跨仓库重复副本。
  const pickGroupRepo = useMemo(
    () => (pickGroup ? defaultImportRepo(importChoices, pickGroup.repoIds ?? []) : ""),
    [importChoices, pickGroup],
  );

  // runImportCore 不切 importing：文件夹拖入要「整个投放期间保持 busy」（展开期间也不许再拖）。
  // 归组目标可由 opts 覆盖——文件夹=组时导完归入新建的组，而不是当前组。
  const runImportCore = async (
    targetRepo: string, files: File[], opts?: { groupId?: string; groupName?: string },
  ) => {
    const destGroupId = opts?.groupId ?? groupId;
    const destGroupName = opts?.groupName ?? groupName;
    // 大批量（3000 图 + 3000 同名 txt）单请求会撞 10 分钟超时且全程无进度 ⇒ 按媒体数分批顺序传。
    // 媒体与同名 txt 留在同一批（后端只在单请求内配对 txt，见 lib/importBatches）。
    const media = files.filter((f) => IMPORT_MEDIA_EXT.test(f.name));
    const sidecars = files.filter((f) => IMPORT_PROMPT_EXT.test(f.name));
    const plan = planImportBatches(media, sidecars);
    // 拖拽导入没有弹层遮住视线：先明确告知正在处理，大批量时不再像「什么都没发生」（2026-11-16 用户报障）。
    showToast(plan.length > 1
      ? `正在分批导入 ${files.length} 个文件（共 ${plan.length} 批）…`
      : `正在导入 ${files.length} 个文件…`);
    let ok = 0;
    let duplicates = 0;
    let revived = 0;
    let conflictsSkipped = 0;
    let failed = 0;
    let firstError = "";
    let promptSidecars = 0;
    let sidecarMisses = 0;
    let promptUpdated = 0;
    let aborted = "";
    let cancelled = false;
    const newIds: string[] = [];
    // 回执里的最新行（按 id，后批覆盖前批）：收尾用来同步正开着的详情弹窗。
    const receiptById = new Map<string, Generation>();
    const applyBatch = (r: Awaited<ReturnType<typeof importAssets>>) => {
      // 同字节已存在的文件不重复落盘：算「跳过」，不算这次导入了
      ok += r.items.filter((it) => !it.duplicate).length;
      duplicates += r.duplicates ?? r.items.filter((it) => it.duplicate).length;
      // 原在回收站的记录被这次重导恢复：单独计数，提示里跟「已存在跳过」区分开
      revived += r.revived ?? r.items.filter((it) => it.revived).length;
      failed += r.errors.length;
      if (!firstError && r.errors.length > 0) firstError = r.errors[0].error;
      promptSidecars += r.promptSidecars || 0;
      sidecarMisses += r.sidecarMisses || 0;
      // 图同字节、txt 不同 ⇒ 仅更新提示词（图没动）：单独计数，提示里跟「已存在跳过」区分开
      promptUpdated += r.promptUpdated ?? r.items.filter((it) => it.promptUpdated).length;
      // 重复项也要进组（它们可能是别的组/未归组里的老图）
      for (const entry of r.items) {
        newIds.push(entry.item.id);
        receiptById.set(entry.item.id, entry.item);
      }
    };
    try {
      for (let i = 0; i < plan.length; i += 1) {
        if (i > 0) showToast(`正在导入第 ${i + 1}/${plan.length} 批（已导入 ${ok} 个）…`);
        let r = await importAssets(
          targetRepo, settings.outputDir || "", plan[i], destGroupId || "", "ask");
        applyBatch(r);
        if (r.conflicts && r.conflicts.length > 0) {
          // 同名不同内容：暂停等用户四选一（内容相同的老图在前面已静默跳过，不会走到这里）
          const names = r.conflicts.map((c) => c.name);
          const choice = await askConflictChoice(names);
          if (choice === "cancel") { cancelled = true; break; }
          if (choice === "skip") { conflictsSkipped += names.length; continue; }
          // 覆盖/另存副本：只重发这些冲突媒体 + 它们的同名 txt，其余文件不重复上传
          const subset = pickConflictFiles(plan[i], names);
          if (subset.length > 0) {
            r = await importAssets(
              targetRepo, settings.outputDir || "", subset, destGroupId || "", choice);
            applyBatch(r);
          }
        }
      }
    } catch (e) {
      // 中途断网/超时：已导完的批次照常入账，不回滚、不重传
      aborted = (e as Error).message;
    }
    // 组是虚拟文件夹：文件照旧落进目标仓库，导完把这批新资产归入目标组
    // （归组失败不丢图：留在仓库文件夹里，只是没进组）。
    let grouped = 0;
    let moveError = "";
    if (newIds.length > 0 && destGroupId && onMoveToGroup) {
      try { grouped = await onMoveToGroup(newIds, destGroupId); }
      catch (e) { moveError = (e as Error).message; }
    }
    if (ok > 0 || duplicates > 0) refresh();
    // 详情弹窗正开着这次导入动过的资产：refresh 只重拉列表 items，已打开的 active 是独立快照，
    // 不在这里同步就会一直显示旧提示词（用户报障「没刷新前端就看不到更新」）。用回执里的新行
    // 覆盖弹窗内容，并重拉它的版本 bundle，让新「重拖更新」版立刻出现在版本下拉里。
    const open = activeRef.current;
    const { next, refreshId } = syncOpenDetailFromReceipt(open, receiptById);
    if (open && refreshId) {
      setActive(next);
      void refreshAssetSnaps(refreshId, open.repoId || open.repo_id || repoIds[0]);
    }
    const groupLabel = destGroupName ? `「${destGroupName}」` : "当前组";
    const groupNote = grouped > 0 ? `并归入${groupLabel}` : "";
    const destLabel = repoPickPath(importChoices, targetRepo).join(" / ")
      || repoNames?.[targetRepo] || targetRepo;
    const destNote = (destGroupId || importChoices.length > 1) && destLabel ? `（存入 ${destLabel}）` : "";
    const skippedDup = Math.max(0, duplicates - revived);
    const dupNote = skippedDup ? `，跳过 ${skippedDup} 个已存在` : "";
    const revivedNote = revived ? `，恢复 ${revived} 个原在回收站的文件` : "";
    const conflictNote = conflictsSkipped ? `，${conflictsSkipped} 个同名冲突已跳过` : "";
    const promptNote = promptSidecars ? `，${promptSidecars} 份同名提示词已写入` : "";
    const promptUpdatedNote = promptUpdated ? `，更新 ${promptUpdated} 条提示词` : "";
    const missNote = sidecarMisses ? `；${sidecarMisses} 个 txt 没配到同名图，已忽略` : "";
    if (cancelled) showToast(
      `已取消剩余导入：已导入 ${ok} 个${dupNote}${revivedNote}${promptUpdatedNote}${conflictNote}${groupNote}${destNote}`, "info");
    else if (aborted) showToast(ok > 0
      ? `已导入 ${ok} 个${revivedNote}后中断：${aborted}（后台可能仍在接收这一批，稍后刷新资产库核对）${destNote}`
      : `导入失败：${aborted}`, "error");
    else if (moveError) showToast(`已导入 ${ok} 个${revivedNote}${destNote}，但归入${groupLabel}失败：${moveError}`, "error");
    else if (ok === 0 && failed > 0) showToast(`导入失败：${firstError}`, "error");
    else if (ok === 0 && (duplicates > 0 || conflictsSkipped > 0)) showToast(
      skippedDup > 0
        ? `没有新文件：${skippedDup} 个与库里已存在的内容相同，已跳过${revivedNote}${promptUpdatedNote}${conflictNote}${groupNote}${destNote}`
        : `已恢复 ${revived} 个原在回收站的文件${promptUpdatedNote}${conflictNote}${groupNote}${destNote}`, "info");
    else if (failed > 0) showToast(`已导入 ${ok} 个${dupNote}${revivedNote}${promptUpdatedNote}${conflictNote}${groupNote}${promptNote}${missNote}${destNote}，${failed} 个失败：${firstError}`, "info");
    else showToast(`已导入 ${ok} 个文件${dupNote}${revivedNote}${promptUpdatedNote}${conflictNote}${groupNote}${promptNote}${missNote}${destNote}`, "success");
  };

  const runImport = async (targetRepo: string, files: File[], opts?: { groupId?: string; groupName?: string }) => {
    setImporting(true);
    try { await runImportCore(targetRepo, files, opts); } finally { setImporting(false); }
  };

  // 拖拽投放的目标仓库：组视图＝组内成员仓库唯一则用它、否则最近使用的仓库；
  // 根目录＝唯一仓库直达、多仓库走最近使用（投放不弹选择器，成败在最终 toast 里写明「存入 …」）。
  const resolveDropRepo = (): string => {
    const memberRepos = [...new Set([
      ...groupRepoIds(groupId),
      ...items.map((g) => g.repo_id).filter((id): id is string => !!id && repoIds.includes(id)),
    ])];
    if (groupId) {
      const groupRepo = memberRepos.length === 1 ? memberRepos[0] : "";
      if (groupRepo) return groupRepo;
    } else if (repoIds.length === 1) {
      return repoIds[0];
    }
    return defaultImportRepo(importChoices, memberRepos);
  };

  // 文件夹＝组（2026-11-16 用户定案）：拖入的每个文件夹在当前位置建同名组
  // （组视图＝子组，根目录＝顶层组），文件落进真实仓库后归入该组；同层同名组直接复用
  //（同一文件夹重拖/中断后续传不会堆出一串「文件夹 (2)」）。
  const importFolderAsGroup = async (dir: FileSystemDirectoryEntry) => {
    const name = (dir.name || "").trim() || "导入的文件夹";
    showToast(`正在读取文件夹「${name}」…`);
    const { files, capped } = await expandDroppedEntries([dir], dropKeep);
    if (files.filter((f) => IMPORT_MEDIA_EXT.test(f.name)).length === 0) {
      showToast(capped
        ? `文件夹「${name}」太大或没有图片/视频文件（单次上限 ${DROP_MAX_FILES} 个）。`
        : `文件夹「${name}」里没有图片/视频文件（同名 .txt 可作提示词一起收）。`, "error");
      return;
    }
    if (capped) showToast(`文件夹「${name}」内容较多：本次先收前 ${files.length} 个文件（上限 ${DROP_MAX_FILES} 个）。`, "info");
    const baseRepo = resolveDropRepo();
    if (!baseRepo) { showToast("没有可用的作品仓库：请先创建一个作品再导入。", "error"); return; }
    if (!onCreateGroup) {
      showToast(`当前页面不支持建组：文件夹「${name}」的内容直接导入，未建组。`, "info");
      await runImportCore(baseRepo, files);
      return;
    }
    const parentId = groupId || "";
    let target: AssetGroupSummary | null | undefined = assetGroups
      ? findSiblingGroup(assetGroups, parentId, name, newGroupRepoId)
      : undefined;
    if (!target) target = await onCreateGroup(name, parentId, newGroupRepoId || undefined);
    if (!target) { showToast(`没能建立组「${name}」：这批文件未导入（组名可能重复）。`, "error"); return; }
    // 复用已有组时存回该组已有图所在的仓库（父组视图下当前页加载不到成员，靠组摘要）；
    // 新建组（无成员）才回退到当前页/最近使用仓库。
    const targetRepos = (target.repo_ids ?? []).filter((id) => repoIds.includes(id));
    const repo = targetRepos.length ? defaultImportRepo(importChoices, targetRepos) : baseRepo;
    await runImportCore(repo, files, { groupId: target.id, groupName: target.name });
  };

  // 文件夹投放整段（展开 + 建组 + 分批导入）共用一个 busy 窗口：展开期间也不许再拖第二笔。
  const dropBusyRef = useRef(false);
  const folderDropRef = useRef<(entries: FileSystemEntry[]) => Promise<void>>(async () => {});
  const handleEntriesDrop = async (entries: FileSystemEntry[]) => {
    if (importing || dropBusyRef.current) {
      showToast("上一批还在导入，完成后再拖入或稍等片刻。", "info");
      return;
    }
    dropBusyRef.current = true;
    setImporting(true);
    try {
      const loose = entries.filter((entry) => !entry.isDirectory);
      const dirs = entries.filter((entry): entry is FileSystemDirectoryEntry => entry.isDirectory);
      if (loose.length > 0) {
        // 混合投放里的散文件：照旧走拖拽直达（文件进当前组/作品，不建组）
        showToast("正在读取拖入的文件…");
        const { files, capped } = await expandDroppedEntries(loose, dropKeep);
        if (files.length === 0) {
          showToast("拖入的文件里没有图片/视频（同名 .txt 可作提示词一起收）。", "error");
        } else {
          if (capped) showToast(`内容较多：本次先收前 ${files.length} 个文件（上限 ${DROP_MAX_FILES} 个）。`, "info");
          const repo = resolveDropRepo();
          if (!repo) showToast("没有可用的作品仓库：请先创建一个作品再导入。", "error");
          else await runImportCore(repo, files);
        }
      }
      for (const dir of dirs) await importFolderAsGroup(dir);
    } finally {
      dropBusyRef.current = false;
      setImporting(false);
    }
  };
  folderDropRef.current = handleEntriesDrop;

  const openImportPick = (files: File[], target: string) => {
    setImportPick(files);
    setPickTarget(target);
    // 默认选中项的小仓库祖先默认展开 ⇒ 一眼看到文件会存到哪
    setPickExpanded(new Set(repoPickAncestors(importChoices, target)));
  };

  // viaDrop：文件是直接拖到当前页面上的 ⇒ 用户意图就是「放进我正看的这个地方」，
  // 组视图里直接按默认目标仓库导入并归组，不再弹选择器（2026-11-16 用户报障）。
  const startImport = (files: File[], viaDrop = false) => {
    if (importing) {
      showToast("上一批还在导入，完成后再拖入或稍等片刻。", "info");
      return;
    }
    if (viaDrop) setImportPick(null);   // 拖拽投放＝重新给一批文件，旧的选择器不再适用
    const media = files.filter((f) => IMPORT_MEDIA_EXT.test(f.name));
    const sidecars = files.filter((f) => IMPORT_PROMPT_EXT.test(f.name));
    if (media.length === 0) {
      showToast(sidecars.length > 0
        ? ".txt 只作同名图片/视频的提示词：请把它们和媒体文件一起选中。"
        : "只支持图片（png/jpg/webp…）和视频（mp4/webm/mov…）文件。", "error");
      return;
    }
    const batch = [...media, ...sidecars];
    // 单仓库且无组＝直达；有组时按钮路径弹选择器（组也要能选），拖拽直达仍按定案不弹。
    if (repoIds.length === 1 && (viaDrop || !importChoices.some((c) => c.kind === "group"))) {
      void runImport(repoIds[0], batch); return;
    }
    // 组是虚拟文件夹：媒体仍落进真实仓库。优先级：
    // 组内已加载图所属仓库唯一 ⇒ 就是它；否则最近使用的仓库（拖拽直达也用它）。
    const memberRepos = [...new Set([
      ...groupRepoIds(groupId),
      ...items.map((g) => g.repo_id).filter((id): id is string => !!id && repoIds.includes(id)),
    ])];
    const fallback = defaultImportRepo(importChoices, memberRepos);
    if (groupId) {
      const groupRepo = memberRepos.length === 1 ? memberRepos[0] : "";
      if (groupRepo) { void runImport(groupRepo, batch); return; }
      if (!fallback) { showToast("没有可用的作品仓库：请先创建一个作品再导入。", "error"); return; }
      if (viaDrop) { void runImport(fallback, batch); return; }
      openImportPick(batch, fallback);
      return;
    }
    if (!fallback) { showToast("没有可用的作品仓库：请先创建一个作品再导入。", "error"); return; }
    openImportPick(batch, fallback);
  };

  // 整页接收文件投放（2026-11-16）：此前只挂在图片网格容器上，拖到面包屑/文件夹卡区域
  // 就落到浏览器默认行为（文件被当导航打开），导入永远不触发。资产库是独立页面，
  // 监听挂 window、卸载即摘；非文件拖拽（选区/文字）一律不拦。
  const startImportRef = useRef(startImport);
  startImportRef.current = startImport;
  useEffect(() => {
    let depth = 0;
    // ⚠ 库内图片的原生拖拽(详情大图长按拖动)也带 Files——WebView2 会为图片拖拽合成
    //   File,落回自家投放区就「自己导入自己」(2026-11-18 用户截图报障)。dragstart
    //   已给 local-view 图盖内部标记(lib/internalAssetDrag.ts),这里据此拒收:不亮
    //   遮罩、不 preventDefault → 浏览器默认「不可投放」,松手回弹零导入;拖到资源
    //   管理器照常复制,外部文件拖入照常导入。
    const hasFiles = (e: DragEvent) =>
      Array.from(e.dataTransfer?.types || []).includes("Files") && !isInternalAssetDrag(e);
    const onDragEnter = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      setDragActive(true);
      // items.length 只是计数，不碰 files/entry（那才贵）
      setDragCount(e.dataTransfer?.items?.length || 0);
    };
    const onDragOver = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();   // 必须：不拦截的话浏览器会把文件当成页面导航
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    };
    const onDragLeave = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) { setDragActive(false); setDragCount(0); }
    };
    const onDrop = (e: DragEvent) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      setDragActive(false);
      setDragCount(0);
      const dt = e.dataTransfer;
      if (!dt) return;
      // ⚠ webkitGetAsEntry 只在事件同步阶段有效：目录条目必须在监听器里先取出，
      // 递归展开（可能上千文件）放异步做。拖目录时 files 里只有一个没有扩展名的
      // 目录占位，不做展开会被媒体扩展名过滤整批丢掉（2026-11-16 用户报障）。
      const entries = droppedFileEntries(dt);
      if (!entries || !entries.some((entry) => entry.isDirectory)) {
        startImportRef.current(Array.from(dt.files || []), true);
        return;
      }
      // 文件夹＝组（2026-11-16 用户定案）：每个文件夹在当前位置建同名组再导入。
      void folderDropRef.current(entries);
    };
    window.addEventListener("dragenter", onDragEnter);
    window.addEventListener("dragover", onDragOver);
    window.addEventListener("dragleave", onDragLeave);
    window.addEventListener("drop", onDrop);
    return () => {
      window.removeEventListener("dragenter", onDragEnter);
      window.removeEventListener("dragover", onDragOver);
      window.removeEventListener("dragleave", onDragLeave);
      window.removeEventListener("drop", onDrop);
    };
  }, [showToast]);

  // 加载下一页 / 直达第 N 页：用 **offset 区间取**（2026-10-19）。
  // 旧实现只走 keyset 游标 ⇒ 前端永远算不出总页数，也只能一页页顺序翻（用户实锤）。
  // 现在 items 始终是「从头累积的前缀」，所以：offset = items.length。
  // ⚠ 单笔有上限（MAX_FETCH）：跳远页若一笔打「目标页*32 − 已加载」，5000 图库跳末页
  //   就是一笔 16 万条的请求。改成链式分段补，界面仍是「加载中…」直到到位。
  // nextPage：加载成功后停留的页码。
  // ⚠ loadingMore 用 ref 双保险：滚动回调可能在同一帧触发多次，
  //   React state 还没刷出来，纯靠 state 判重会并发发起两笔相同 offset 的请求。
  const loadMore = async (nextPage?: number) => {
    // 结构化搜索 / 回收站一次取全，不分页
    if (serverSearch || trashMode) return;
    if (loadingMoreRef.current || items.length === 0) return;
    const wantPage = nextPage ?? (page + 1);
    const target = Math.max(PAGE_SIZE, wantPage * PAGE_SIZE);   // 目标累积条数
    if (totalCount > 0 && items.length >= totalCount) { setHasMore(false); return; }
    if (totalCount === 0 && !hasMore) return;
    loadingMoreRef.current = true;
    setLoadingMore(true);
    try {
      const scope: string | string[] = repoIds.length === 1 ? repoIds[0] : repoIds;
      const media = mediaFilter === "all" ? "" : mediaFilter;
      const groupOpts = { groupId: groupId || "", ungrouped: ungroupedOnly === true };
      const batch: GenWithRepo[] = [];
      let loaded = items.length;
      let more = hasMore;
      let total = totalCount;
      while (loaded < target && more) {
        const take = Math.min(MAX_FETCH, target - loaded);
        const r = await listGenerations(scope, embed, { limit: take, offset: loaded, mediaType: media, ...groupOpts });
        const got = (r.items || []).map((g) => ({ ...g, repoId: g.repo_id || repoIds[0] } as GenWithRepo));
        batch.push(...got);
        loaded += got.length;
        more = r.has_more === true;
        if (typeof r.total === "number" && r.total > 0) total = r.total;
        if (got.length === 0) break;   // 兜底：空响应别死循环
      }
      // 去重：offset 分页期间若有新图插到最前，会与已加载项重叠（keyset 不会）
      setItems((prev) => {
        const seen = new Set(prev.map((g) => g.id));
        return [...prev, ...batch.filter((g) => !seen.has(g.id))];
      });
      setHasMore(more);
      setTotalCount(total);
      setPage(wantPage);
      setLoadMoreError("");
    } catch (e) {
      // 别静默吞：翻页失败在无限滚动下等于「滚到底毫无反应」，用户无从判断
      setLoadMoreError((e as Error)?.message || "加载失败");
    }
    finally { loadingMoreRef.current = false; setLoadingMore(false); }
    // 等一帧让 React 把新 items 提交进 DOM：跳页的调用方（loadMore(n).then(scrollToPage)）
    // 要能量到刚加载出来的项，否则目标节点还不存在 ⇒ 静默不滚动。
    await new Promise((resolve) => requestAnimationFrame(() => resolve(null)));
  };

  // ── 无限滚动（2026-10-19）────────────────────────────────────────────
  // ⚠ 不用 IntersectionObserver：本应用滚动发生在 `.app-body`（overflow:auto）这层
  //   内层容器，IO 的 root 默认是视口，跨嵌套滚动 + 祖先裁剪时回调可能永不触发
  //   （用户实锤：滚到最下方毫无反应）。改为直接量哨兵到视口底的距离。
  //   scroll 事件不冒泡，但对 window 用 capture=true 能收到所有内层容器的滚动。
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const lastAutoRef = useRef(0);   // 自动加载节流：失败/连续触发时别把请求打爆
  // 显式跳页的时间窗（毫秒时间戳）：窗口内自动加载链一律让位，避免「点 11 跳 2」
  const suppressAutoRef = useRef(0);
  const jumpRetryRef = useRef(0);  // 跳页遇到在途加载时的重试计数（有界，防无限排自己）
  useEffect(() => {
    if (!browsing || !hasMore) return;
    let raf = 0;
    let timer = 0;
    const check = () => {
      raf = 0;
      const el = sentinelRef.current;
      if (!el || loadingMoreRef.current) return;
      if (loadMoreError) return;                              // 失败态交给用户点重试
      // 显式跳页进行中：自动链必须让位（2026-10-19 用户实锤「点 11 却跳到 2」）
      if (Date.now() < suppressAutoRef.current) return;
      const since = Date.now() - lastAutoRef.current;
      if (since < 800) {
        // 刚加载过：等节流窗口过去再量一次（内容仍不足一屏时要能继续续加载）
        timer = window.setTimeout(check, 800 - since + 20);
        return;
      }
      const rect = el.getBoundingClientRect();
      const vh = window.innerHeight || document.documentElement.clientHeight || 0;
      if (!shouldLoadMore(rect.top, vh, 600)) return;
      lastAutoRef.current = Date.now();
      void loadMore(page + 1);
    };
    const onScroll = () => { if (!raf) raf = requestAnimationFrame(check); };
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onScroll);
    // 挂载/换页/追加后先量一次：内容不足一屏时不必等用户滚动就继续续加载
    timer = window.setTimeout(check, 0);
    return () => {
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onScroll);
      window.clearTimeout(timer);
      if (raf) cancelAnimationFrame(raf);
    };
    // ⚠ items.length 必须在 deps 里：首帧 effect 会在「hasMore 已翻转、items 还没到」
    //   那一刻跑完，此时哨兵尚未渲染（items=0 走空态分支）⇒ 一次早退后再不重跑。
    //   这是本轮「滚到底毫无反应」的真根因（埋点实测 hasEl=false / itemLen=0）。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [browsing, hasMore, loadingMore, page, loadMoreError, items.length]);

  // ── 跳页（输入框 / 末页）──────────────────────────────────────────────
  // 有 offset 支持后不再需要「升级全量」：目标页没加载就从当前前缀末尾一次取到那里
  // （limit = 目标页*32 − 已加载数），代价只是一笔请求；加载完滚到该页第一张。
  //
  // ⚠ 落位不能用 scrollIntoView({behavior:"smooth"})（2026-11-07 用户实锤：点末页停在半路）。
  //   平滑动画的目标偏移在调用那一刻算定；一次跳远页会新挂几百个格子，图片 onLoad 后
  //   瀑布流按真实宽高比重排，页面高度从 ~5.6k 拉到 ~17k ⇒ 动画跑完仍停在旧偏移
  //   （实测 3098/14050，停在 4 页附近，锚点实际在 10994）。
  //   也不能只按固定时间窗逐帧跟随：主线程在挂载/解码图片时被压住，实测 1.5s 只跑了 8 帧，
  //   窗口一关布局接着变 ⇒ 仍差 3000~7000px。改为「按活动跟随」：网格高度变化或实际挪了
  //   滚动位置都重新对齐，2.5s 无活动收工（硬上限 8s）；用户一操作立刻让位。
  const jumpTimerRef = useRef(0);
  const pendingJumpRef = useRef(0);
  const scrollParentOf = (el: Element | null): HTMLElement | null => {
    for (let p = el?.parentElement ?? null; p; p = p.parentElement) {
      const oy = getComputedStyle(p).overflowY;
      if ((oy === "auto" || oy === "scroll" || oy === "overlay") && p.scrollHeight > p.clientHeight) {
        return p as HTMLElement;
      }
    }
    return (document.scrollingElement as HTMLElement | null) ?? null;
  };
  const alignPageTop = (n: number): number => {   // 返回实际移动像素（0＝本来就在位/已夹到底）
    const anchors = document.querySelectorAll<HTMLElement>(`[data-gal-page="${n}"]`);
    if (anchors.length === 0) return 0;
    const scroller = scrollParentOf(anchors[0]);
    if (!scroller) return 0;
    const before = scroller.scrollTop;
    // 第 1 页＝回到页面真顶部（含工具栏与「共 N 条」），不是「第一行贴到吸顶栏下」
    if (n === 1) { scroller.scrollTop = 0; return Math.abs(scroller.scrollTop - before); }
    // 瀑布流是**列优先** DOM：第 n 页的格子分散在多列，取最靠上的那个当页首
    let top = Infinity;
    anchors.forEach((el) => { const t = el.getBoundingClientRect().top; if (t < top) top = t; });
    // 吸顶工具条会盖住容器顶部：对齐时让出它的高度，否则页首第一行被压在栏下
    const bar = document.querySelector<HTMLElement>(".asset-toolbar-sticky");
    const delta = top - scroller.getBoundingClientRect().top - (bar ? bar.offsetHeight : 0);
    if (Math.abs(delta) > 1) scroller.scrollTop = before + delta;
    return Math.abs(scroller.scrollTop - before);   // 夹到 0/底部时按实际位移算
  };
  const stopJump = () => {
    pendingJumpRef.current = 0;
    if (jumpTimerRef.current) { window.clearTimeout(jumpTimerRef.current); jumpTimerRef.current = 0; }
  };
  const scrollToPage = (n: number) => {
    stopJump();
    pendingJumpRef.current = n;
    alignPageTop(n);
    // ⚠ 只盯「网格高度」不够：瀑布流在列间重排时可以总高不变却把页首挪走（实测差 186px）。
    //   所以高度变化 **或** 实际挪了滚动位置都算活动；2.5s 无活动收工，硬上限 8s。
    const startedAt = Date.now();
    let lastActivity = startedAt;
    let lastHeight = -1;
    const tick = () => {
      jumpTimerRef.current = 0;
      if (pendingJumpRef.current !== n) return;
      const grid = document.querySelector<HTMLElement>(".gallery-masonry");
      const height = grid ? Math.round(grid.getBoundingClientRect().height) : -1;
      let active = height !== lastHeight;
      lastHeight = height;
      if (alignPageTop(n) > 1) active = true;
      const now = Date.now();
      if (active) lastActivity = now;
      if (now - lastActivity > 2500 || now - startedAt > 8000) { pendingJumpRef.current = 0; return; }
      jumpTimerRef.current = window.setTimeout(tick, 120);
    };
    jumpTimerRef.current = window.setTimeout(tick, 120);
  };
  // 用户一操作就放弃跟随，别和手动滚动抢位置
  useEffect(() => {
    const stop = () => {
      pendingJumpRef.current = 0;
      if (jumpTimerRef.current) { window.clearTimeout(jumpTimerRef.current); jumpTimerRef.current = 0; }
    };
    window.addEventListener("wheel", stop, { passive: true });
    window.addEventListener("touchstart", stop, { passive: true });
    window.addEventListener("pointerdown", stop);
    window.addEventListener("keydown", stop);
    return () => {
      window.removeEventListener("wheel", stop);
      window.removeEventListener("touchstart", stop);
      window.removeEventListener("pointerdown", stop);
      window.removeEventListener("keydown", stop);
      if (jumpTimerRef.current) window.clearTimeout(jumpTimerRef.current);
    };
  }, []);
  const jumpToPage = (target: number | "last") => {
    const last = Math.max(1, pagerCount);
    const n = target === "last" ? last : Math.max(1, Math.min(last, Math.floor(target) || 1));
    if (n * PAGE_SIZE <= items.length) { jumpRetryRef.current = 0; setPage(n); scrollToPage(n); return; }   // 已加载
    if (clientFiltering) { setPage(Math.min(n, pageCount)); scrollToPage(Math.min(n, pageCount)); return; }
    // 全部已加载时 loadMore 会早退（没有更多可取）⇒ 页码与落位都要在这里直接落定
    if (totalCount > 0 && items.length >= totalCount) { jumpRetryRef.current = 0; setPage(n); scrollToPage(n); return; }
    // ⚠ 2026-10-19 用户实锤：「点 11 页却先跳到 2 页，要再点一次才行」。
    //   根因＝自动加载链正在跑时 `loadingMoreRef` 为 true，`loadMore(n)` 被并发闸
    //   提前 return ⇒ 这次跳页请求**静默丢失**，随后自动链把页码一级级爬上去。
    //   两件防护：① 跳页期间压住自动链（suppressAutoRef）；
    //             ② 若已有加载在途，等它落地再重发跳页（有界重试，别无限排自己）。
    suppressAutoRef.current = Date.now() + 4000;
    if (loadingMoreRef.current) {
      if (jumpRetryRef.current < 50) {
        jumpRetryRef.current += 1;
        window.setTimeout(() => jumpToPage(n), 120);
      }
      return;
    }
    jumpRetryRef.current = 0;
    void loadMore(n).then(() => scrollToPage(n));
  };

  useEffect(() => {
    let cancel: (() => void) | undefined;
    if (prevKeyRef.current !== key) {
      // 切仓库：重置回分页浏览态（强制一页，不沿用上一个仓库的 fullyLoaded）
      prevKeyRef.current = key;
      setFullyLoaded(false);
      setPage(1);
      setHasMore(false);
      setTotalCount(0);
      setLoadMoreError("");
      cancel = refresh(1, false);
    } else {
      cancel = refresh();
    }
    // 出图后（finalize 入库落定后派发）若属于本组仓库则刷新。
    // 延迟一拍 + 二次刷新兜底：Chroma 写入到可检索有轻微延迟，避免刷太早读不到新图。
    // 延迟定时器进 cleanup：导航后清掉，不让旧作用域的延迟刷新落地（落地边界另有 viewSig 验章）。
    let savedTimer: ReturnType<typeof setTimeout> | null = null;
    const onSaved = (e: Event) => {
      const rid = (e as CustomEvent).detail as string;
      if (!reposSet.includes(rid)) return;
      refresh();
      if (savedTimer) clearTimeout(savedTimer);
      savedTimer = setTimeout(() => refresh(), 700);
    };
    window.addEventListener("laf-generation-saved", onSaved);
    return () => {
      cancel?.();
      if (savedTimer) clearTimeout(savedTimer);
      window.removeEventListener("laf-generation-saved", onSaved);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, embedKey, fullyLoaded]);

  // 自由文本/语义模式一旦启用，本组仓库升级全量加载（sticky：不清回分页，
  // 避免用户逐字输入时在全量/分页间抖动）。多仓库与嵌入画廊本就全量，无需升级。
  // ⚠ 媒体类型**不在**此列：它已下推 SQL（list_generations.media_type），
  //    分页照样能取 ⇒ 不再需要为它升级全量（聚合页也能正常翻页）。
  useEffect(() => {
    const filtering = !!tagQuery.trim() || semanticMode;
    if (enhanced && !serverSearch && repoIds.length === 1 && filtering) setFullyLoaded(true);
  }, [tagQuery, semanticMode, enhanced, repoIds.length, serverSearch]);

  // 媒体类型切换 ⇒ 从第一页重取（服务端筛选，旧列表作废）。
  // 不这么做的话，切到「视频」后 items 还是之前那批图片，翻页只会往后追加。
  useEffect(() => {
    if (serverSearch || trashMode) return;   // 结构化搜索/回收站各自的重取链已覆盖
    setPage(1);
    setItems([]);
    setHasMore(false);
    setTotalCount(0);
    setLoadMoreError("");
    const cancel = refresh(1, fullyLoaded);
    return cancel;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mediaFilter]);

  // P1-3：结构化搜索（tag: 语法）——服务端 FTS5 + asset_tags 精确 AND，千图库不走全量 dump。
  // 一次取全量匹配（SQL 单查询，1000 图级 ~10ms）⇒ 搜索结果不分页，避免与浏览分页语义打架。
  useEffect(() => {
    if (!serverSearch) { setSearchItems([]); return; }
    let alive = true;
    setSearching(true);
    const timer = setTimeout(() => {
      searchAssets(repoIds, embed, {
        q: structured.text, tags: structured.tags,
        mediaType: mediaFilter === "all" ? "" : mediaFilter, limit: 0,
        // 文件夹/组视图内搜索：结果不得漏到视图外（组内搜「solo」不该出现组外的图）
        groupId: groupId || "", ungrouped: ungroupedOnly === true,
      })
        .then((r) => {
          if (!alive) return;
          setSearchItems((r.items || []).map((g) => ({ ...g, repoId: g.repo_id || repoIds[0] } as GenWithRepo)));
        })
        .catch((e) => { if (alive) { setSearchItems([]); showToast(`搜索失败：${(e as Error).message}`, "error"); } })
        .finally(() => { if (alive) setSearching(false); });
    }, 220);
    return () => { alive = false; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [serverSearch, tagQuery, mediaFilter, key]);

  // 退出结构化搜索：回到常规浏览（重新拉一页，避免停在搜索结果）
  const prevSearchRef = useRef(serverSearch);
  useEffect(() => {
    if (prevSearchRef.current === serverSearch) return;
    prevSearchRef.current = serverSearch;
    if (!serverSearch) refresh(1, needFull);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [serverSearch]);

  // 详情弹窗键盘导航（P3 ③，2026-10-18）：Esc 关闭；←/→ 在当前结果集里切上一张/下一张
  // （正对「审 150 张挑图」：开一张、方向键过片、顺手打标/删，手不离键盘）。
  // 结果集用 ref 持最新（filtered 定义在本 effect 之后，避免前向引用＋免得每渲染重订阅）；
  // 输入框内的方向键留给光标移动，不触发翻页。
  const navListRef = useRef<Generation[]>([]);
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      // 全屏 Lightbox 开着时它是最上层：Esc/方向键都交给它，别连带关掉/切走底层详情弹窗
      // （否则点图看大图后按 Esc 会一口气关两层、直接飞回网格）。
      if (document.querySelector(".lightbox-mask")) return;
      if (e.key === "Escape") { setActive(null); return; }
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
      const list = navListRef.current;
      const idx = list.findIndex((g) => g.id === active.id);
      if (idx < 0) return;
      const next = idx + (e.key === "ArrowRight" ? 1 : -1);
      if (next < 0 || next >= list.length) return;
      e.preventDefault();
      setActive(list[next]);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active]);

  // 哪个仓库的库要删这条：repoIds 里逐个尝试（删错库会 no-op）。这里用第一个，
  // 因 image_url 全局唯一，delete_doc 会在系统库+该仓库库定位 id；多仓库时用所属仓库。
  // 删一条：优先用图自带 repoId，回退遍历各仓库库
  const deleteOne = async (g: GenWithRepo, removeFile = false) => {
    const tryIds = g.repoId ? [g.repoId, ...repoIds] : repoIds;
    for (const rid of tryIds) {
      try { await deleteDoc(g.id, rid, embed, removeFile); return; }
      catch { /* 该库没有则试下一个 */ }
    }
  };
  const doDelete = async (g: GenWithRepo) => {
    const removeFile = settings.galleryRemoveFile === true;
    await deleteOne(g, removeFile);
    setDeleting(null);
    setItems((prev) => prev.filter((x) => x.id !== g.id));
    if (removeFile) showToast("已删除资产记录及本机图片文件", "success");
    else showToast("已删除资产记录（本机文件保留）", "success");
  };

  // 批量删除选中项
  const doBatchDelete = async () => {
    setBatchDel(false);
    const ids = new Set(selected);
    const targets = items.filter((x) => ids.has(x.id));
    const removeFile = settings.galleryRemoveFile === true;
    for (const g of targets) await deleteOne(g, removeFile);
    setItems((prev) => prev.filter((x) => !ids.has(x.id)));
    setBrokenIds((prev) => {
      const next = new Set(prev);
      for (const id of ids) next.delete(id);   // 删掉的裂图记录从计数集合里摘掉
      return next;
    });
    setSelected(new Set());
    setSelMode(false);
    if (removeFile) showToast(`已删除 ${targets.length} 条资产记录及本机图片文件`, "success");
    else showToast(`已删除 ${targets.length} 条资产记录（本机文件保留）`, "success");
  };
  const toggleSel = (id: string) =>
    setSelected((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });

  // 清理裂图：删除指向本机图但磁盘文件已不存在的僵尸记录（多因手动删文件留下）。逐仓库清后刷新。
  // 请求失败的仓库单独计failed：不能把后端异常伪装成「没有发现裂图记录」。
  const [pruning, setPruning] = useState(false);
  const doPrune = async () => {
    setPruning(true);
    try {
      let total = 0;
      let failed = 0;
      for (const id of repoIds) {
        try { total += (await pruneGenerations(id, embed)).removed; } catch { failed += 1; }
      }
      if (failed > 0 && total > 0) showToast(`已清理 ${total} 条裂图记录；另有 ${failed} 个仓库请求失败。`, "error");
      else if (failed > 0) showToast(`清理失败：${failed} 个仓库请求出错，请确认后端已启动后重试。`, "error");
      else showToast(total > 0 ? `已清理 ${total} 条裂图记录（磁盘文件已不存在）。` : "没有发现裂图记录。", total > 0 ? "success" : "info");
      refresh();
    } finally { setPruning(false); }
  };

  // 校正路径（2026-11-29）：早期错误导入留下「少一层 pictures」的记录 ⇒ 清理裂图判「文件还在」
  // 一条不删，local-view 却按原路径 404（用户看到「点清理没反应 + 满屏裂图」）。先 dry-run 报数，
  // 用户确认后再真改；不删文件、不动提示词/标签。
  const [repairing, setRepairing] = useState(false);
  const doRepairPaths = async () => {
    setRepairing(true);
    try {
      const preview = await repairMediaPaths(repoIds, embed, true);
      if (!preview.repaired) {
        showToast("没有发现路径需要校正的记录。", "info");
        return;
      }
      const ok = window.confirm(
        `发现 ${preview.repaired} 条记录的文件实际在 pictures/ 子目录里、记录却指向了上一级\n`
        + `（错误导入留下的路径），这正是「清理裂图没反应 + 列表满屏裂图」的原因。\n\n`
        + `现在把它们校正到真实路径？只改记录，不删文件、不动提示词与标签。`,
      );
      if (!ok) return;
      const r = await repairMediaPaths(repoIds, embed, false);
      showToast(
        r.skipped > 0
          ? `已校正 ${r.repaired} 条路径；${r.skipped} 条因新路径已有记录而跳过。`
          : `已校正 ${r.repaired} 条路径，裂图应已恢复。`,
        r.repaired > 0 ? "success" : "info",
      );
      refresh();
    } catch (e) {
      showToast(`路径校正失败：${(e as Error).message}`, "error");
    } finally { setRepairing(false); }
  };

  // 孤儿仓库清理（2026-10-18）：把「有记录但不在注册表、也非合成 repo」的仓库也纳入 prune
  // （此前 doPrune 只扫注册仓库 ⇒ 删了文件夹/丢了注册的仓库，其裂图记录永远清不掉、搜索里冒幽灵）。
  const [orphanPruning, setOrphanPruning] = useState(false);
  const doOrphanPrune = async () => {
    setOrphanPruning(true);
    try {
      const r = await pruneOrphanRepos(embed);
      if (r.orphan_repos.length === 0) {
        showToast("没有孤儿仓库（所有有记录的仓库都在注册表内）。", "info");
      } else {
        showToast(
          r.removed > 0
            ? `发现 ${r.orphan_repos.length} 个孤儿仓库，清理了 ${r.removed} 条失效记录。`
            : `发现 ${r.orphan_repos.length} 个孤儿仓库，但无失效记录可清（文件都还在）。`,
          r.removed > 0 ? "success" : "info",
        );
      }
      refresh();
    } catch (e) {
      showToast(`孤儿仓库清理失败：${(e as Error).message}`, "error");
    } finally { setOrphanPruning(false); }
  };

  // ===== 仓库同步（P3 ⑤，2026-10-18）：只读体检 + 一键修复 =====
  const [showSync, setShowSync] = useState(false);

  // ===== P1-2 回收站（2026-10-18）=====
  const loadTrash = async () => {
    setTrashLoading(true);
    try {
      const r = await listTrash(repoIds, embed);
      setTrashItems((r.items || []).map((g) => ({ ...g, repoId: g.repo_id || repoIds[0] } as GenWithRepo)));
    } catch (e) {
      showToast(`回收站加载失败：${(e as Error).message}`, "error");
    } finally { setTrashLoading(false); }
  };
  useEffect(() => {
    if (!trashMode) { setTrashItems([]); return; }
    void loadTrash();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trashMode, key]);

  const doRestore = async (g: GenWithRepo) => {
    const rid = g.repoId || g.repo_id || repoIds[0];
    setRestoringId(g.id);
    try {
      await restoreAsset(g.id, rid, embed);
      showToast("已恢复到资产库", "success");
      await loadTrash();
      refresh();
    } catch (e) {
      showToast(`恢复失败：${(e as Error).message}`, "error");
    } finally { setRestoringId(""); }
  };
  const doPurge = async (g: GenWithRepo) => {
    const rid = g.repoId || g.repo_id || repoIds[0];
    setPurgeTarget(null);
    try {
      await purgeAsset(g.id, rid, embed);
      showToast("已彻底删除（不可恢复）", "success");
    } catch (e) {
      showToast(`彻底删除失败：${(e as Error).message}`, "error");
    }
    await loadTrash();
  };
  const doClearTrash = async () => {
    setClearConfirm(false);
    try {
      const r = await clearTrash(repoIds, embed);
      showToast(`已清空回收站（${r.removed} 条）`, "success");
    } catch (e) {
      showToast(`清空失败：${(e as Error).message}`, "error");
    }
    await loadTrash();
  };

  // 标签统计：整合所有图的标签，按出现数目降序（供标签云排序/筛选）
  // 标签统计：enhanced 用后端全量 allTags；否则本地聚合当前 items。统一 [标签,数目] 按量降序。
  const tagCounts: [string, number][] = enhanced && allTags.length > 0
    ? allTags.map((s) => [s.tag, s.count] as [string, number])
    : (() => {
        const m = new Map<string, number>();
        for (const g of items) for (const t of g.tags) m.set(t, (m.get(t) || 0) + 1);
        return [...m.entries()].sort((a, b) => b[1] - a[1]);
      })();

  // 更新某图标签：先乐观改本地，再落库（失败回滚）
  const saveTags = async (g: Generation, tags: string[]) => {
    const prev = g.tags;
    setItems((arr) => arr.map((x) => (x.id === g.id ? { ...x, tags } : x)));
    setActive((a) => (a && a.id === g.id ? { ...a, tags } : a));  // 大图弹窗同步
    for (const rid of repoIds) {
      try { await setTags(g.id, rid, tags, embed); return; } catch { /* 试下一个库 */ }
    }
    setItems((arr) => arr.map((x) => (x.id === g.id ? { ...x, tags: prev } : x)));  // 全失败回滚
    setActive((a) => (a && a.id === g.id ? { ...a, tags: prev } : a));
  };
  const addTag = (g: Generation, t: string) => {
    const v = t.trim();
    if (!v || g.tags.includes(v)) return;
    saveTags(g, [...g.tags, v]);
  };
  const removeTag = (g: Generation, t: string) => saveTags(g, g.tags.filter((x) => x !== t));

  // 删除当前选中的标签版本（整版删除：该版的标签/模型/时间一并移除）。
  // 删的是当前版时后端自动回退到最后一版（全删则清空标签）；展示取**回退后的当前版**。
  const removeSnapshot = async (g: Generation, snapshotId: string) => {
    const repoId = (g as GenWithRepo).repoId || g.repo_id || repoIds[0];
    try {
      await deleteTagSnapshot(g.id, repoId, snapshotId, embed);
      const snaps = await refreshSnapshots(g.id, repoId);
      patchItem(g.id, {
        tags: snaps?.snapshots.find((s) => s.id === snaps.active)?.tags ?? [],
        ...(snaps ? { tag_snapshots: JSON.stringify(snaps.snapshots), active_tag_snapshot: snaps.active } : {}),
      });
      showToast("已删除该标签版本（整版）。", "success");
    } catch (e) {
      showToast(`删除标签版本失败：${(e as Error).message}`, "error");
    }
  };

  // AI 打标：分析图片本身提取标签（始终反推图片），结果追加到现有标签。人工点才触发。
  // 注意：g.image_url 是后端本地代理地址(127.0.0.1)，外部视觉模型访问不到，必须先取回转 dataURI 再喂模型。
  // 旧的「AI 打标」独立入口已并入统一反推（runTag 的 ai 分支）——2026-10-18 用户定案

  // 反推打标（版本化）：每次打标存一版快照，可切换；不合并旧版（2026-10-17 用户定案）
  const refreshSnapshots = async (id: string, repoId: string) => {
    try { return await listTagSnapshots(id, repoId, embed); } catch { return null; }
  };
  const patchItem = (id: string, patch: Partial<Generation>) => {
    setItems((arr) => arr.map((x) => (x.id === id ? { ...x, ...patch } : x)));
    setActive((a) => (a && a.id === id ? { ...a, ...patch } : a));
  };

  // 字段版本 bundle 重拉（打标/描述/GBC 跑完后调，让版本下拉立刻出现新的一版）
  const refreshAssetSnaps = async (id: string, repoId: string) => {
    try {
      const bundle = await listAssetSnapshots(id, repoId, embed);
      setAssetSnaps((m) => ({ ...m, [id]: bundle }));
      return bundle;
    } catch { return null; }
  };

  // 反推模式 → 面板用的短标签（单图 job 的 label 用它）
  const tagModeLabel = (mode: string) =>
    TAG_MODES.find((m) => m.value === mode)?.label ?? mode;

  // 当前模式实际生效的打标器：wd14 / pixai 只在本家族里挑（模式与家族一一对应），
  // gbc 用下拉里选中的那个（任意家族）。找不到返回空串 ⇒ 后端按默认打标器走。
  const taggerForMode = useCallback((mode: string) => {
    const usable = taggers.filter((t) => t.available);
    const family = mode === "wd14" ? "wd14" : mode === "pixai" ? "pixai" : "";
    const pool = family ? usable.filter((t) => t.family === family) : usable;
    return pool.find((t) => t.id === taggerModel)?.id || pool[0]?.id || "";
  }, [taggers, taggerModel]);

  // 单张反推核心（不碰 UI 态）：返回 {ok, summary}。批量/单图都走它。
  // 2026-10-19：拆出来是为了让「单图」和「批量所选」共用同一份逻辑 + 都能登记 job。
  // keepActive（批量「新建快照并存」）：新快照只入库、已有当前版保持生效 ⇒ 列表展示
  // 一律取**当前生效版**的标签（并存时＝旧版，普通时＝刚生成的新版）。
  const reverseOne = async (g: Generation, mode: string, keepActive = false) => {
    const repoId = (g as GenWithRepo).repoId || g.repo_id || repoIds[0];
    if (mode === "tipo") {
      // 第 130 刀：已有标签 → TIPO → 自然语文段（不重新打标、不碰场景图、不花钱）
      const r = await describeFromTags(g.id, repoId, embed);
      patchItem(g.id, { description: r.description });
      return {
        ok: true,
        summary: `TIPO 文段（${r.tags} 个标签）：${r.description.slice(0, 40)}…`,
      };
    }
    if (mode === "wd14" || mode === "pixai") {
      // 打标器按模式家族解析成具体 spec id（后端同样认家族名 `wd14`/`pixai`，双保险）
      const result = await tagGeneration(taggerForMode(mode), g.id, repoId, embed, keepActive);
      const snaps = await refreshSnapshots(g.id, repoId);
      patchItem(g.id, {
        tags: snaps?.snapshots.find((s) => s.id === snaps.active)?.tags ?? result.tags,
        ...(snaps ? { tag_snapshots: JSON.stringify(snaps.snapshots), active_tag_snapshot: snaps.active } : {}),
      });
      return { ok: true, summary: `${result.total} 个标签（第 ${snaps?.snapshots.length ?? 1} 版）` };
    }
    if (mode === "gbc") {
      const gbc = settings.gbc;
      if (!gbc?.exePath?.trim() || !gbc.sam3Dir?.trim() || !gbc.embedDir?.trim()) {
        showToast("GBC 引擎未配置：请到「设置 → 路径 → GBC 场景图引擎」填 gbc.exe 与两份权重目录。", "error");
        return { ok: false, summary: "GBC 引擎未配置" };
      }
      if (!vlmChat) { showToast(vlmGapMessage(settings), "error"); return { ok: false, summary: "未配置视觉模型" }; }
      // 重跑场景图前先停掉在途的官方布局：旧请求读的是旧图，跑完还会把旧布局写回面板
      cancelMoss(g.id);
      // 复用上方已有标签快照（2026-11-18 用户定案「GBC 复用现有标签」）：后端拿当前标签
      // 当物体真源只跑 GBC 构图，不重新打标、不新建标签快照 ⇒ 这里不动 tags/版本，只更新场景图。
      const result = await gbcTagAsset(g.id, repoId, gbc, vlmChat, embed, taggerForMode(mode), keepActive, true);
      setGbcGraphs((m) => ({
        ...m,
        [g.id]: { ok: true, outline: result.outline, engine: { vlm_model: vlmChat.modelName } },
      }));
      // 用户定案：GBC 打标完直接出官方布局 JSON（唯一交付物），不再给按钮。
      const layout = await genMossLayout(g.id);
      const base = `复用现有标签 · ${result.outline.entities.length} 物体 / `
        + `${result.outline.relations.length} 条关系（${Math.round(result.elapsed_s)}s）`
        + (result.warning ? `；${result.warning}` : "");
      if (!layout.ok) {
        return {
          ok: false,
          summary: `${base}；官方布局生成失败：${layout.error}（重新打开详情会自动重试）`,
        };
      }
      return { ok: true, summary: `${base}；官方布局已生成（${Math.round(layout.elapsed_s || 0)}s）` };
    }
    if (!vlmChat) { showToast(vlmGapMessage(settings), "error"); return { ok: false, summary: "未配置视觉模型" }; }
    const imgForModel = await imageDataUri(g.image_url);
    // 纯描述模式：只写描述，不产标签、不动快照
    if (mode === "desc") {
      const r = await describeImage([imgForModel], vlmChat!, VISION_DESC_PROMPT);
      const desc = (r.prompt || "").trim();
      if (!desc) return { ok: false, summary: "模型未返回描述（可能不支持视觉）" };
      await setGenerationDescription(g.id, repoId, desc, embed, { model: vlmChat?.modelName || "" });
      patchItem(g.id, { description: desc });
      return { ok: true, summary: "已写回视觉描述" };
    }
    const prompt = mode === "vlm" ? VLM_TWO_PARA_PROMPT : AI_TAG_PROMPT;
    const r = await describeImage([imgForModel], vlmChat!, prompt);
    const text = (r.prompt || "").trim();
    if (!text) return { ok: false, summary: "模型未返回内容（可能不支持视觉）" };
    const saved = await tagFromText(g.id, repoId, embed, text, {
      model: mode,
      label: mode === "vlm" ? "两段式" : "视觉打标",
      saveDescription: mode === "vlm",
      keepActive,
    });
    const snaps = await refreshSnapshots(g.id, repoId);
    patchItem(g.id, {
      tags: snaps?.snapshots.find((s) => s.id === snaps.active)?.tags ?? saved.tags,
      ...(saved.description ? { description: saved.description } : {}),
      ...(snaps ? { tag_snapshots: JSON.stringify(snaps.snapshots), active_tag_snapshot: snaps.active } : {}),
    });
    return {
      ok: true,
      summary: saved.saved_description
        ? `${saved.total} 个标签＋描述（第 ${snaps?.snapshots.length ?? 1} 版）`
        : `${saved.total} 个标签（第 ${snaps?.snapshots.length ?? 1} 版）`,
    };
  };

  // 反推一批（并发按机器能力，见 batchConcurrency）：登记 job ⇒ 面板显示 X/N；逐张失败不中断其余。
  // 单图也走这条（total=1），保证「后台活动」对反推不再瞎眼（2026-10-19 用户实锤）。
  // keepActive（批量「新建快照并存」）：透传到各打标端点——已有当前版时新快照只入库。
  //: 吃视觉大模型的模式：并发要按「这台机器装得下几份模型」算；本地打标器（wd14/pixai/tipo）
  //: 不进 VLM，维持 3 并发不受影响（2026-11-18 用户定案「智能判断，别互相挤」）。
  const VLM_BATCH_MODES = new Set(["gbc", "vlm", "ai", "desc"]);
  const batchConcurrency = async (mode: string): Promise<number> => {
    if (!VLM_BATCH_MODES.has(mode) || !vlmChat) return 3;
    try {
      const cap = await vlmCapacity(vlmChat);
      return Math.max(1, Math.min(3, cap.concurrency || 1));
    } catch {
      // 探测失败按单并发：宁可慢一轮，不许几个请求挤同一张卡把它拖死
      return 1;
    }
  };

  const runReverseBatch = async (
    targets: Generation[], mode: string, opts: { keepActive?: boolean } = {},
  ) => {
    if (targets.length === 0) return;
    if (!vlmChat && !LOCAL_TAG_MODES.includes(mode)) { showToast(vlmGapMessage(settings), "error"); return; }
    // 启动即标记全部目标为忙：堵住 createJob/容量探测两段 await 窗口（否则这期间按钮仍可点、可重复提交）。
    // 不在本批里的别的图不受影响、仍可点；逐张完成后在 worker finally 里各自解锁。
    targets.forEach((g) => markTagging(g.id, true));
    const labelOf = (g: Generation) => g.prompt?.slice(0, 12) || g.id.slice(0, 8);
    let jobId = "";
    try {
      const created = await createJob("tag_infer",
        targets.length > 1 ? `反推标签（${targets.length} 张）` : `反推标签 · ${tagModeLabel(mode)}`,
        targets.length);
      jobId = created.job_id;
      // 登记目标资产：「后台活动」点这条 job 即深链回该图详情（单图＝那张；批量＝首张）。
      registerJobTarget(jobId, targets[0]);
      // 并发按机器能力定：本机 8 GB 卡 + 4.6 GB 模型 ⇒ 后端会回 1（逐张跑，不互相挤）
      const conc = await batchConcurrency(mode);
      const queue = [...targets];
      let ok = 0; let failed = 0;
      const errs: string[] = [];   // 汇总失败原因，收尾一次性提示（逐张弹会刷屏）
      const worker = async () => {
        while (queue.length > 0) {
          const g = queue.shift();
          if (!g) return;
    try {
      const r = await reverseOne(g, mode, opts.keepActive === true);
      if (r.ok) {
        ok += 1;
        // 版本 bundle 重拉：新的一版快照（标签/描述/GBC 场景图）立刻进版本下拉
        const rid = (g as GenWithRepo).repoId || g.repo_id || repoIds[0];
        void refreshAssetSnaps(g.id, rid);
      }
      else { failed += 1; errs.push(`「${labelOf(g)}」：${r.summary}`); }
          } catch (e) {
            failed += 1;
            errs.push(`「${labelOf(g)}」：${(e as Error).message}`);
          } finally {
            markTagging(g.id, false);   // 逐张解锁：集合按 id 删，不会擦掉并发里别人那张的转圈
            await tickJob(jobId);
          }
        }
      };
      await Promise.all(Array.from({ length: Math.min(conc, targets.length) }, () => worker()));
      const detail = `成功 ${ok} / 失败 ${failed}`
        + (targets.length > 1 ? `（并发 ${conc}）` : "");
      await finishJob(jobId, "done", { detail });
      const head = errs.length > 0 ? `${detail}；首条失败：${errs[0]}` : detail;
      const copyHint = mode === "gbc" ? "复制官方布局 JSON" : "复制标签 / 复制提示词";
      showToast(targets.length > 1
        ? `批量反推完成（${head}）——详情里可「${copyHint}」。`
        : errs.length === 0 ? `反推完成：1 张——详情里可「${copyHint}」。` : `反推失败：${errs[0]}`,
        failed === targets.length ? "error" : "success");
    } catch (e) {
      if (jobId) { await finishJob(jobId, "failed", { error: (e as Error).message }); }
      showToast(`反推失败：${(e as Error).message}`, "error");
    } finally {
      targets.forEach((g) => markTagging(g.id, false));   // 兜底：早退/异常路径也解锁（逐张已解过，幂等）
    }
  };

  const runTag = (g: Generation) => void runReverseBatch([g], tagMode);

  // 当前模式的快照 model 值（与后端 add_tag_snapshot 的 model 同源）：wd14/pixai＝打标器
  // spec id、gbc＝"gbc"、vlm/ai＝模式名；desc/tipo 不产快照 ⇒ 空串（无预检、无弹窗）。
  const tagMethodModel = (mode: string) =>
    mode === "gbc" ? "gbc"
      : mode === "vlm" || mode === "ai" ? mode
        : mode === "wd14" || mode === "pixai" ? taggerForMode(mode)
          : "";

  // 批量打标冲突弹窗（2026-11-18 用户定案）：所选里已有「同方式」快照 ⇒ 问跳过还是覆盖；
  // 不同方式的旧快照不在预检结果里 ⇒ 重打就是再存一版新快照，不打扰。
  const [tagDupAsk, setTagDupAsk] = useState<
    { targets: GenWithRepo[]; already: string[]; mode: string } | null>(null);

  const runTagDupResolution = (resolution: "skip" | "overwrite" | "coexist") => {
    const ask = tagDupAsk;
    setTagDupAsk(null);
    if (!ask) return;
    const skip = new Set(ask.already);
    const targets = resolution === "skip"
      ? ask.targets.filter((g) => !skip.has(g.id))
      : ask.targets;
    if (targets.length === 0) { showToast("所选全部已用此方式打过标，没有要打的图。", "error"); return; }
    // 并存：重打全部，但已打过标的新快照只入库、旧版保持生效（首次打标照常激活）
    void runReverseBatch(targets, ask.mode, { keepActive: resolution === "coexist" });
  };

  // 批量反推所选（按当前模式；wd14/ai/vlm/desc 四种都支持）
  const runTagBatch = () => {
    const ids = new Set(selected);
    const targets = items.filter((g) => ids.has(g.id));
    if (targets.length === 0) { showToast("请先选择要反推的图片。", "error"); return; }
    const method = tagMethodModel(tagMode);
    if (!method) { void runReverseBatch(targets, tagMode); return; }
    void (async () => {
      let already: string[] = [];
      try {
        already = (await tagPreflight(targets.map((g) => g.id), method)).tagged || [];
      } catch { /* 预检失败不拦批量：按覆盖走 */ }
      if (already.length > 0) setTagDupAsk({ targets, already, mode: tagMode });
      else void runReverseBatch(targets, tagMode);
    })();
  };

  // ── 批量转移到组（2026-11-16）────────────────────────────────────────
  // 组是虚拟文件夹：移动而非复制（一张图只在一个组里）。目标组为空＝移出组，
  // 图回到所属仓库文件夹。移动成功要刷新两处：本视图列表 + 上层文件夹摘要。
  const groupNameOf = (id: string) => assetGroups?.find((g) => g.id === id)?.name || "组";
  const groupPathOf = (id: string) => (
    groupDisplayPath(assetGroups || [], newGroupRepoChoices, id).join(" / ") || groupNameOf(id)
  );
  const runMove = async (targetGroupId: string, targetPath?: string) => {
    if (!onMoveToGroup || selected.size === 0) return;
    const ids = [...selected];
    setMoveBusy(true);
    try {
      const moved = await onMoveToGroup(ids, targetGroupId);
      setSelected(new Set());
      setSelMode(false);
      setMoveOpen(false);
      refresh();
      showToast(targetGroupId
        ? `已把 ${moved} 张转移到组「${targetPath || groupPathOf(targetGroupId)}」`
        : `已把 ${moved} 张移出组（回到所属仓库文件夹）`, "success");
    } catch (e) {
      showToast(`转移失败：${(e as Error).message}`, "error");
    } finally {
      setMoveBusy(false);
    }
  };
  const doMoveToGroup = async (targetGroupId: string) => {
    if (moveBusy) return;
    await runMove(targetGroupId);
  };
  const createGroupAndMove = async () => {
    const name = newGroupName.trim();
    if (!name || !onCreateGroup || moveBusy) return;
    let created: AssetGroupSummary | null = null;
    try {
      // 组视图里新建 ⇒ 子组（父组＝当前组）；仓库视图里新建 ⇒ 顶层组（归属＝所选仓库）
      created = await onCreateGroup(name, groupId || undefined, groupId ? undefined : newGroupRepo || undefined);
    } catch {
      created = null;
    }
    if (!created) { showToast("新建组失败：组名可能重复或为空。", "error"); return; }
    setNewGroupName("");
    const createdPath = groupDisplayPath(
      [...(assetGroups || []).filter((group) => group.id !== created.id), created],
      newGroupRepoChoices,
      created.id,
    ).join(" / ") || created.name;
    await runMove(created.id, createdPath);
  };

  // 切换标签版本快照：**乐观更新**——后端要重嵌入整条文档（实测 ≈1.6s），
  // 不能挡 UI；失败再回滚（2026-10-18 用户反馈「切个快照要 3.5s」）。
  const activateSnapshot = async (g: Generation, snapshotId: string) => {
    const repoId = (g as GenWithRepo).repoId || g.repo_id || repoIds[0];
    const snaps: TagSnapshot[] = (() => {
      try {
        const arr = JSON.parse(g.tag_snapshots || "[]");
        return Array.isArray(arr) ? (arr as TagSnapshot[]) : [];
      } catch { return []; }
    })();
    const target = snaps.find((s) => s.id === snapshotId);
    const prev = { tags: g.tags, active: g.active_tag_snapshot };
    patchItem(g.id, {
      ...(target ? { tags: target.tags } : {}),
      active_tag_snapshot: snapshotId,
    });
    try {
      await activateTagSnapshot(g.id, repoId, snapshotId, embed);
      showToast("已切换到该标签版本（语义索引后台更新）。", "success");
    } catch (e) {
      patchItem(g.id, { tags: prev.tags, active_tag_snapshot: prev.active });
      showToast(`切换版本失败：${(e as Error).message}`, "error");
    }
  };

  // 字段版本切换（2026-11-18）：乐观更新 + 失败回滚，语义同 activateSnapshot——
  // 描述/提示词切版后端要重嵌/重索引，不能挡 UI。gbc_scene 的 value 是详情面板
  // 同构的视图（outline/布局已由后端按该版算好）⇒ 直接替换 GBC 缓存。
  const activateField = async (g: Generation, field: FieldSnapshotFieldName, snapshotId: string) => {
    const repoId = (g as GenWithRepo).repoId || g.repo_id || repoIds[0];
    const state = assetSnaps[g.id]?.[field];
    if (!state) return;
    const target = state.snapshots.find((s) => s.id === snapshotId);
    const prev = {
      state,
      gbc: field === "gbc_scene" ? gbcGraphs[g.id] : undefined,
      fieldValue: field === "prompt" ? g.prompt : g.description,
    };
    const asText = (v: unknown) => (typeof v === "string" ? v : "");
    const asView = (v: unknown) => (v && typeof v === "object" ? (v as SavedGbc) : undefined);
    setAssetSnaps((m) => ({
      ...m,
      [g.id]: { ...m[g.id], [field]: { snapshots: state.snapshots, active: snapshotId } },
    }));
    if (field === "gbc_scene" && target && asView(target.value)) {
      // 切到另一版场景图：在途布局要么写到旧图、要么和新图对不上 ⇒ 先中断
      cancelMoss(g.id);
      setGbcGraphs((mm) => ({ ...mm, [g.id]: asView(target.value)! }));
    } else if (field === "prompt") {
      patchItem(g.id, { prompt: asText(target?.value) });
    } else if (field === "description") {
      patchItem(g.id, { description: asText(target?.value) });
    }
    try {
      const r = await activateFieldSnapshot(g.id, repoId, field, snapshotId, embed);
      setAssetSnaps((m) => ({
        ...m,
        [g.id]: { ...m[g.id], [field]: { snapshots: r.snapshots, active: r.active } },
      }));
      if (field === "gbc_scene" && asView(r.value)) {
        setGbcGraphs((mm) => ({ ...mm, [g.id]: asView(r.value)! }));
        autoLayoutFor.current = "";   // 切到的版本没存布局 ⇒ 允许自动补一次
      } else if (field === "prompt") {
        patchItem(g.id, { prompt: asText(r.value) });
      } else if (field === "description") {
        patchItem(g.id, { description: asText(r.value) });
      }
      showToast("已切换到该版本。", "success");
    } catch (e) {
      setAssetSnaps((m) => ({ ...m, [g.id]: { ...m[g.id], [field]: prev.state } }));
      if (field === "gbc_scene" && prev.gbc) setGbcGraphs((mm) => ({ ...mm, [g.id]: prev.gbc! }));
      else if (field === "prompt") patchItem(g.id, { prompt: prev.fieldValue ?? "" });
      else if (field === "description") patchItem(g.id, { description: prev.fieldValue ?? "" });
      showToast(`切换版本失败：${(e as Error).message}`, "error");
    }
  };

  // 删字段版本：以后端返回为准（删当前版回退最后一版且值跟着走；全删则 GBC 段消失）
  const removeFieldSnapshot = async (g: Generation, field: FieldSnapshotFieldName, snapshotId: string) => {
    const repoId = (g as GenWithRepo).repoId || g.repo_id || repoIds[0];
    try {
      const r = await deleteFieldSnapshot(g.id, repoId, field, snapshotId, embed);
      setAssetSnaps((m) => ({
        ...m,
        [g.id]: { ...m[g.id], [field]: { snapshots: r.snapshots, active: r.active } },
      }));
      const asView = (v: unknown) => (v && typeof v === "object" ? (v as SavedGbc) : undefined);
      if (field === "gbc_scene") {
        // 删版本 / 删空场景图：在途布局已经注定写不进去（行没了）或会写回刚删的图
        // ⇒ 必须中断并把「生成中」清掉，否则按钮永久 disabled（2026-11-19 真机）。
        cancelMoss(g.id);
        const view = asView(r.value);
        if (view) setGbcGraphs((mm) => ({ ...mm, [g.id]: view }));
        else setGbcGraphs((mm) => { const { [g.id]: _gone, ...rest } = mm; return rest; });
        autoLayoutFor.current = "";   // 回退后的版本没存布局 ⇒ 允许自动补一次
      } else if (field === "prompt") {
        patchItem(g.id, { prompt: typeof r.value === "string" ? r.value : "" });
      } else if (field === "description") {
        patchItem(g.id, { description: typeof r.value === "string" ? r.value : "" });
      }
      showToast("已删除该版本。", "success");
    } catch (e) {
      showToast(`删除版本失败：${(e as Error).message}`, "error");
    }
  };

  // 批量补视觉描述：提交给后端做后台任务（覆盖**当前视图的全部仓库**，不看已加载页）。
  // 在「资产库」首页点 ⇒ repoIds 是全部仓库 ⇒ 等价于全库补；在子仓库页点 ⇒ 只补该仓库；
  // 在组视图点 ⇒ 作用区间收到当前组 + 全部子组（后端按组成员反查，不叠仓库范围）。
  const describeMissing = async () => {
    if (!vlmChat) { showToast(vlmGapMessage(settings), "error"); return; }
    try {
      const r = await describeMissingAssets(repoIds, {
        base_url: vlmChat.baseUrl, api_key: vlmChat.apiKey,
        model: vlmChat.modelName, proxy: vlmChat.proxyUrl || "",
      }, embed, "", { groupId: groupId || "" });
      if (!r.total) { showToast("当前范围内所有资产已有视觉描述。", "success"); return; }
      setDescribeJobId(r.job_id);
      showToast(`已提交后台任务：为 ${r.total} 张资产补视觉描述（进度见左下「后台活动」）。`, "success");
    } catch (e) {
      showToast(`提交失败：${(e as Error).message}`, "error");
    }
  };

  // 视觉描述任务：运行中**节流增量刷新**（4s 一次），跑完再整刷一次。
  // 2026-10-18 用户实锤：只在收尾刷新 ⇒ 面板显示 192/307 时第一页仍全是「无描述」，
  // 因为网格停留在页面加载时的快照。后端处理顺序＝created_at desc＝前端首页顺序，
  // 所以边跑边刷就能看到描述逐张出现。
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  useEffect(() => {
    if (!describeJobId) return;
    let lastAt = 0;
    return subscribeJobActivities((list) => {
      const job = list.find((j) => j.id === describeJobId);
      if (!job) return;
      if (job.status === "running") {
        const now = Date.now();
        if (now - lastAt < 4000) return;   // 节流：全量刷新别把 UI 拖死
        lastAt = now;
        refreshRef.current();
        return;
      }
      setDescribeJobId("");
      refreshRef.current();
      const label = job.status === "cancelled" ? "已取消"
        : job.status === "failed" ? `失败：${job.error || "未知"}` : "完成";
      showToast(`视觉描述任务${label}（${job.done}/${job.total}）${job.detail ? `　${job.detail}` : ""}`,
        job.status === "failed" ? "error" : "success");
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [describeJobId]);

  const buildVisualIndex = async () => {
    setVisualIndexing(true);
    try {
      // 一次传全部 repo_ids ⇒ 后端登记为一个后台任务，进度在「后台活动」面板显示 1/157
      // 组视图再带 groupId ⇒ 只索引当前组 + 全部子组的图
      const result = await indexVisualGenerations(repoIds, embed, { groupId: groupId || "" });
      showToast(`视觉索引完成：${result.indexed} 张（只建搜索向量、不含描述；要描述请点「自动描述缺失资产」）。`, "success");
    } catch (error) {
      showToast(`视觉索引失败：${(error as Error).message}`, "error");
    } finally {
      setVisualIndexing(false);
    }
  };

  // 补语义索引：只唤醒后台补齐线程，不在请求里嵌入。嵌入配置填错整批失败后，
  // worker 会指数退避（封顶 10 分钟）——改好配置点这里立刻开跑，不必再导入一个文件。
  const reindexSemantic = async () => {
    setSemanticReindexing(true);
    try {
      const result = await reindexAssets();
      showToast(result.pending > 0
        ? `已唤醒语义索引补齐：${result.pending} 条待补，进度看「后台活动」。`
        : "语义索引已是最新：没有待补的资产。", "success");
    } catch (error) {
      showToast(`补语义索引失败：${(error as Error).message}`, "error");
    } finally {
      setSemanticReindexing(false);
    }
  };

  // P0-2：历史资产补生成缩略图（本机静态图；远程/裂图跳过）。幂等，可重复跑。
  const buildThumbs = async () => {
    setThumbnailing(true);
    try {
      // 一次传全部 repo_ids ⇒ 后端聚合为一个后台任务，进度在「后台活动」面板显示 X/N
      const result = await generateThumbs(repoIds, embed);
      showToast(`缩略图补生成完成：${result.generated} 张，跳过 ${result.skipped} 张远程或缺失图片。`, "success");
      refresh();  // 刷新让 thumb_url_if_ready 兜底发现的 URL 立即生效
    } catch (error) {
      showToast(`缩略图补生成失败：${(error as Error).message}`, "error");
    } finally {
      setThumbnailing(false);
    }
  };

  const preferActive = async () => {
    if (!active || !preferenceBase || active.id === preferenceBase.id) return;
    const repoId = active.repoId || active.repo_id || repoIds[0];
    const baseRepoId = preferenceBase.repoId || preferenceBase.repo_id || repoIds[0];
    if (repoId !== baseRepoId) {
      showToast("偏好比较必须来自同一个作品，避免不同仓库审美串线。", "error");
      return;
    }
    setSavingPreference(true);
    try {
      await recordVisualPreference(
        settings.outputDir || "", repoId, active.id, preferenceBase.id, preferenceReason,
      );
      setPreferenceBase(active);
      showToast("偏好已记录；语义搜索结果会按本作品的选择历史重排，不会自动修改 LoRA。 ", "success");
    } catch (error) {
      showToast(`记录偏好失败：${(error as Error).message}`, "error");
    } finally {
      setSavingPreference(false);
    }
  };

  // 语义检索走 Chroma hybrid：它不认识「组」也不认识「未归组」⇒ 进组/文件夹视图时
  // 强制退回普通搜索（否则开关还亮着，结果却混进视图外的图，比没有更糟）。
  useEffect(() => {
    if (groupId || ungroupedOnly) setSemanticMode(false);
  }, [groupId, ungroupedOnly]);

  useEffect(() => {
    if (!semanticMode || !tagQuery.trim()) { setSemanticItems([]); return; }
    let alive = true;
    const timer = setTimeout(() => {
      searchGenerations(repoIds, tagQuery.trim(), embed, 64, settings.outputDir || "")
        .then((result) => {
          if (!alive) return;
          setSemanticItems((result.items || []).map((g) => ({
            ...g, repoId: g.repo_id || repoIds[0],
          })));
        })
        .catch((error) => { if (alive) showToast(`语义搜索失败：${(error as Error).message}`, "error"); });
    }, 250);
    return () => { alive = false; clearTimeout(timer); };
  }, [semanticMode, tagQuery, key, embedKey]);

  // 标签/提示词搜索：多关键词（空格/逗号/分号分隔），全部命中才显示（AND）。纯前端过滤。
  // 资产库模式额外支持按仓库名搜索：命中仓库名则显示该仓库全部图。
  const terms = tagQuery.toLowerCase().split(/[\s,，;；]+/).filter(Boolean);
  // P1-3：结构化搜索（tag: 语法）与服务端语义搜索都直接吃服务端结果；否则本地 items
  const sourceItems = serverSearch ? searchItems
    : semanticMode && terms.length > 0 ? semanticItems : items;
  const filteredBase = serverSearch || (semanticMode && terms.length > 0)
    ? sourceItems
    : terms.length === 0 ? sourceItems : sourceItems.filter((g) => {
        const repoName = (repoNames?.[(g as GenWithRepo).repoId || ""] || "").toLowerCase();
        const hay = [g.prompt.toLowerCase(), (g.description || "").toLowerCase(),
          ...g.tags.map((t) => t.toLowerCase()), repoName];
        return terms.every((term) => hay.some((h) => h.includes(term)));
      });
  // M2.2 媒体类型筛选（图片/视频/音频）：**已下推 SQL**（2026-10-19）。
  // 旧实现是前端过滤已加载项 ⇒ 聚合页筛「视频」后翻页不会为筛选结果取更多
  // （滚动一直加载却看不到新内容）。现在 list_generations 带 media_type，
  // total 与 items 同口径 ⇒ 分页条页数也准。此处不再本地二次过滤。
  const filtered = filteredBase;
  // 详情弹窗键盘导航用的「当前结果集」：每次渲染后同步进 ref（键盘 ←/→ 在这份列表里切）。
  useEffect(() => { navListRef.current = filtered; });
  // 分页浏览态：后端已按 created_at 倒序返回，不再本地重排（重排会打乱已按页追加的顺序）
  const orderKey = (g: Generation) => g.created_at || seqOf(g.image_url);
  const sorted = serverSearch ? filtered
    : semanticMode && terms.length > 0
      ? filtered
      : browsing ? filtered
        : [...filtered].sort((a, b) => orderKey(b) - orderKey(a));
  // 结构化搜索 / 回收站：一次取全、不分页（搜索走 SQL 单查询；回收站量小）
  const pageCount = (serverSearch || trashMode) ? 1
    : Math.max(1, Math.ceil(sorted.length / PAGE_SIZE));
  // 客户端筛选（自由文本/语义）时，total 是「未筛选」的总数 ⇒ 不能拿来算页数，
  // 否则会出现「共 N 页但内容只有一页」的假页。此时退回已加载页模型。
  // ⚠ 媒体类型不算：它已下推 SQL，total 与 items 同口径，页数照样准。
  const clientFiltering = !!tagQuery.trim() || semanticMode;
  // 总页数优先用后端给的 total（2026-10-19：只靠游标算不出总页数 ⇒ 用户看到「共 2 页」
  // 却明明有五六页）。total=0（未知/向量库回退）才退回「已加载页 + 虚拟下一页」。
  const useServerTotal = !serverSearch && !trashMode && browsing && totalCount > 0 && !clientFiltering;
  const pagerCount = (serverSearch || trashMode)
    ? pageCount
    : useServerTotal
      ? Math.max(1, Math.ceil(totalCount / PAGE_SIZE))
      : (browsing && hasMore && !clientFiltering ? pageCount + 1 : pageCount);
  // 页码：分页浏览态＝「已加载/当前跳到的页」（由 loadMore/jumpToPage 驱动，确定性）；
  // 全量/搜索态按页切。
  // ⚠ 不做「跟随视口反推页码」：平滑滚动 + 瀑布流重排（宽高比量到后会重新分配列）
  //   会让反推结果抖动，实测点「末页」会先显示 10 再跳回 2——比不跟随更糟。
  const curPage = Math.min(pagerCount, Math.max(1, page));
  // 分页浏览态**连续渲染全部已加载项**（2026-10-19）：切成单页会让「滚动加载」变成
  // 视图跳到下一页而不是往下延伸（用户要的是 danbooru 市场那种连续延伸）。
  const shown = trashMode ? trashItems
    : serverSearch ? sorted
      : browsing ? sorted
        : sorted.slice((curPage - 1) * PAGE_SIZE, curPage * PAGE_SIZE);
  // 项 id → 全局序号（用于「跳到第 N 页」定位到该页第一张）
  const idxOf = useMemo(() => {
    const m = new Map<string, number>();
    sorted.forEach((g, i) => m.set(g.id, i));
    return m;
  }, [sorted]);

  // ── 瀑布流：JS 均列（2026-10-19 替掉 CSS columns）──────────────────────
  // CSS columns 的硬伤：阅读顺序变成列优先 + 列底参差（暗色素材/超宽图混排时一排排空隙）。
  // 这里按「当前最矮的列」投放 ⇒ 列底齐平；宽高比在 img onLoad 时回填
  // （未知按 1 估，量到后批量重排一次）。
  const ratioRef = useRef<Map<string, number>>(new Map());
  const ratioTimer = useRef<number | null>(null);
  const [gridEl, setGridEl] = useState<HTMLDivElement | null>(null);
  const [colCount, setColCount] = useState(6);
  const [ratioTick, setRatioTick] = useState(0);
  useEffect(() => () => { if (ratioTimer.current) window.clearTimeout(ratioTimer.current); }, []);
  // 列数跟随容器宽度。⚠ 必须挂在「节点真的出现」上（回调 ref → state）：
  // 瀑布流只在 items>0 时渲染，挂载首帧拿不到节点，`[]` 依赖的 effect 早已跑完并 return，
  // 观察器永不接管 ⇒ 手机一直停在初始 6 列（390px 下每格 ~50px）。2026-10-27 真机反馈「图被压得很小」的真根因。
  useEffect(() => {
    if (!gridEl || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const n = masonryColumnCount(entries[0]?.contentRect.width ?? 0);
      setColCount((prev) => (prev === n ? prev : n));
    });
    ro.observe(gridEl);
    return () => ro.disconnect();
  }, [gridEl]);
  const noteRatio = (id: string, ratio: number) => {
    if (!(ratio > 0) || ratioRef.current.get(id) === ratio) return;
    ratioRef.current.set(id, ratio);
    if (ratioTimer.current) return;   // 60ms 内的多次 onLoad 合并成一次重排
    ratioTimer.current = window.setTimeout(() => {
      ratioTimer.current = null;
      setRatioTick((t) => t + 1);
    }, 60);
  };
  const masonryCols = useMemo(
    () => distributeMasonry(shown, colCount, (g) => {
      const measured = ratioRef.current.get(g.id);
      if (measured) return measured;
      // 视频/音频单元格是固定 16:9 的占位（CSS aspect-ratio），没有 <img> 可量 ⇒ 直接给已知比例，
      // 否则会按 1（方形）估高，列底立刻参差（本轮「空隙」类问题的同一个病根）。
      // 有封面的视频走 <img> ⇒ 量到的就是视频真实宽高比（2026-10-31：9:16 不再被排成 16:9）。
      if (g.mediaType === "audio" || (g.mediaType === "video" && !g.thumbUrl)) return 16 / 9;
      return 0;
    }),
    // ratioTick：图片量到真实宽高比后重排
    [shown, colCount, ratioTick],
  );

  // 搜索框标签补全：取当前输入最后一段(分隔符后)为前缀，从标签统计里匹配，按图片数降序
  const lastSeg = tagQuery.split(/[,，;；]/).pop()?.trim().toLowerCase() || "";
  const tagSuggest = lastSeg && enhanced
    ? tagCounts.filter(([t]) => t.toLowerCase().includes(lastSeg)).slice(0, 8)
    : [];
  // 选中补全：替换最后一段为选中标签，末尾补分隔符方便接着输
  const pickSuggest = (tag: string) => {
    const head = tagQuery.replace(/[^,，;；]*$/, "");
    setTagQuery(head + tag + "，");
    setPage(1);
  };

  const maintBusy = !!describeJobId || visualIndexing || semanticReindexing || thumbnailing || pruning || orphanPruning;
  // 结果计数：服务端给了 total 且没有客户端筛选时用 total（无限滚动下已加载 < 总数）；
  // 搜索/回收站/客户端筛选的结果集在内存里，直接数 sorted。
  const matchTotal = trashMode ? trashItems.length
    : (!serverSearch && !clientFiltering && totalCount > 0) ? totalCount : sorted.length;
  const filterBits = [
    trashMode ? "回收站" : "",
    mediaFilter !== "all" ? MEDIA_KIND_LABEL[mediaFilter] : "",
    structured.tags.length ? `标签 ${structured.tags.map((t) => `#${t}`).join(" ")}` : "",
    semanticMode ? "语义搜索" : "",
  ].filter(Boolean);

  return (
    <div style={{ marginTop: hideTitle ? 0 : 28 }}>
      <input ref={importInputRef} type="file" multiple accept="image/*,video/*,.txt,text/plain"
        style={{ display: "none" }}
        onChange={(e) => {
          const files = Array.from(e.target.files || []);
          e.target.value = "";   // 同一个文件再次选择也要能触发 onChange
          startImport(files);
        }} />
      {!hideTitle && <h3 style={{ margin: "4px 0 12px", fontSize: 15 }}>生成内容</h3>}
      {/* P1-3：已选标签 chips（tag: 语法解析结果，点 ✕ 移除该项） */}
      {structured.tags.length > 0 && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center", marginBottom: 10 }}>
          <span style={{ fontSize: 12, color: "var(--text-muted)" }}>标签筛选：</span>
          {structured.tags.map((t) => (
            <button key={t} className="tag-cloud-chip" title="移除该标签"
              onClick={() => { setTagQuery(removeTagFromQuery(tagQuery, t)); setPage(1); }}>
              {t} ✕
            </button>
          ))}
          {searching && <span style={{ fontSize: 12, color: "var(--text-muted)" }}>搜索中…</span>}
        </div>
      )}
      {/* 工具栏常驻：曾经挂在 items.length > 0 上，于是切到「视频／音频」这种本来就没有
          资产的分类时整条工具栏（含分类按钮本身）一起消失，用户被锁在空态里回不去
          （2026-10-29 实锤）。空列表的可自救入口由空态自带，不由工具栏的显隐来兜。 */}
      {enhanced && (
        <div className="asset-toolbar-sticky">
          <div className="page-toolbar asset-toolbar">
            {/* 第一行 · 查找：弹性搜索框 / 全部·图片·视频·音频分段 / 语义搜索 */}
            <div className="asset-toolbar-row asset-toolbar-find">
              <div className="asset-search">
                <Search size={14} className="asset-search-icon" />
                <input
                  className="asset-search-input"
                  placeholder={semanticMode ? "按画面语义搜索，例如：雨夜里穿红裙的角色…"
                    : repoNames ? "按标签或仓库名搜索（tag:xxx 精确标签筛）…" : "按标签搜索（回车确认一个标签后自动补「，」接着输下一个）…"}
                  value={tagQuery}
                  onChange={(e) => { setTagQuery(e.target.value); setPage(1); }}
                  onKeyDown={(e) => {
                    // 回车确认当前标签：末尾补「，」分隔，方便接着输下一个（已是分隔符结尾则不重复补）
                    if (e.key === "Enter" && !semanticMode) {
                      e.preventDefault();
                      setTagQuery((q) => (q.trim() && !/[,，;；]\s*$/.test(q) ? q.trimEnd() + "，" : q));
                    }
                  }}
                />
                {tagSuggest.length > 0 && (
                  <div className="tag-suggest-pop">
                    {tagSuggest.map(([t, n]) => (
                      <button key={t} className="tag-suggest-item" onMouseDown={(e) => { e.preventDefault(); pickSuggest(t); }}>
                        <span>{t}</span>
                        <span className="tag-suggest-count">{n}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="asset-seg" role="group" aria-label="媒体类型">
                {(["all", "image", "video", "audio"] as const).map((m) => (
                  <button
                    key={m}
                    className={`btn ${mediaFilter === m ? "primary" : ""}`}
                    aria-pressed={mediaFilter === m}
                    onClick={() => { setMediaFilter(m); setPage(1); }}
                  >
                    {m === "all" ? "全部" : m === "image" ? "图片" : m === "video" ? "视频" : "音频"}
                  </button>
                ))}
              </div>
              <button className={`btn ${semanticMode ? "primary" : ""}`} aria-pressed={semanticMode}
                disabled={!!groupId || ungroupedOnly}
                title={groupId || ungroupedOnly
                  ? "语义搜索走向量库、不认识组/文件夹范围 ⇒ 在文件夹/组视图里请用标签与关键词搜索"
                  : "按画面语义检索（向量库）"}
                onClick={() => { setSemanticMode((value) => !value); setPage(1); }}>
                {semanticMode ? "语义搜索：开" : "语义搜索"}
              </button>
            </div>
            {/* 第二行 · 筛选与维护：导入 / 批量选择 / 标签统计 / 回收站 / 维护菜单 */}
            <div className="asset-toolbar-row asset-toolbar-manage">
              <button className="btn" disabled={importing}
                onClick={() => importInputRef.current?.click()}
                title={groupId
                  ? "导入本地图片/视频到所选作品，导入后自动归入当前组；可与同名 .txt 一起选中，txt 内容作该图的提示词"
                  : "导入本地图片/视频：也可以直接把文件拖进本页。可与同名 .txt 一起选中（txt 内容作该图的提示词）；文件会存进所选作品的 pictures/videos 文件夹，并尝试读取其中的提示词、模型与生成参数"}>
                <Upload size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                {importing ? "导入中…" : "导入"}
              </button>
              <button className="btn" onClick={() => { setSelMode((v) => !v); setSelected(new Set()); }}>
                {selMode ? "退出多选" : "批量选择"}
              </button>
              {selMode && (
                <>
                  <button className="btn danger" disabled={selected.size === 0} onClick={() => setBatchDel(true)}>
                    <Trash2 size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />删除所选（{selected.size}）
                  </button>
                  {onBatchSendToCanvas && (
                    <button className="btn" disabled={selected.size === 0}
                      onClick={() => {
                        const ids = new Set(selected);
                        onBatchSendToCanvas(items.filter((g) => ids.has(g.id)));
                      }}>
                      <Send size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />发送至画布（{selected.size}）
                    </button>
                  )}
                  <button className="btn" disabled={selected.size === 0} onClick={runTagBatch}
                    title={`按当前反推模式（${tagModeLabel(tagMode)}）反推选中的图片；并发 3，进度显示在右下「后台活动」`}>
                    <Tag size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />反推所选（{selected.size}）
                  </button>
                  {/* 2026-11-16 转移到组：组是虚拟文件夹（移动而非复制），移出即回所属仓库 */}
                  {onMoveToGroup && (
                    <div className="asset-move" ref={moveRef}>
                      <button className="btn" disabled={selected.size === 0 || moveBusy}
                        aria-haspopup="menu" aria-expanded={moveOpen}
                        onClick={() => setMoveOpen((v) => !v)}
                        title="把选中的图转移到资产库的组（虚拟文件夹）。图不复制、文件位置不变；移出组就回到所属仓库文件夹">
                        <Folder size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                        {moveBusy ? "转移中…" : `转移到组（${selected.size}）`}
                      </button>
                      {moveOpen && (
                        <div className="asset-move-menu" role="menu" aria-label="转移到组">
                          {groupId && (
                            <button role="menuitem" disabled={moveBusy}
                              onClick={() => void doMoveToGroup("")}>
                              <RotateCcw size={13} />移出组（回所属仓库文件夹）
                            </button>
                          )}
                          {(assetGroups || []).filter((g) => g.id !== groupId).map((g) => (
                            <button key={g.id} role="menuitem" disabled={moveBusy}
                              onClick={() => void doMoveToGroup(g.id)}>
                              <Folder size={13} />
                              {/* 组中组：菜单显示完整仓库/组路径，重名子组不会认错 */}
                              <span className="asset-move-name" title={groupPathOf(g.id)}>
                                {groupPathOf(g.id)}
                              </span>
                              <span className="asset-move-count">{g.count}</span>
                            </button>
                          ))}
                          {(assetGroups || []).length === 0 && !groupId && (
                            <div className="asset-move-hint">还没有组，直接在下面建一个。</div>
                          )}
                          {onCreateGroup && (
                            <div className="asset-move-new">
                              {!groupId && (
                                <select
                                  aria-label="新组归属仓库"
                                  value={newGroupRepo}
                                  disabled={moveBusy}
                                  title="选择组卡显示在哪个仓库下；组内图片仍可来自任意仓库"
                                  onChange={(e) => setNewGroupRepo(e.target.value)}
                                >
                                  <option value="">资产库根目录</option>
                                  {(newGroupRepoChoices).map((repo) => (
                                    <option key={repo.id} value={repo.id}>
                                      {repoPickPath(newGroupRepoChoices, repo.id).join(" / ") || repo.name}
                                    </option>
                                  ))}
                                </select>
                              )}
                              <input
                                value={newGroupName}
                                placeholder={groupId ? "新建子组并转移…" : "新建组并转移…"}
                                onChange={(e) => setNewGroupName(e.target.value)}
                                onKeyDown={(e) => { if (e.key === "Enter") void createGroupAndMove(); }}
                              />
                              <button className="btn" disabled={!newGroupName.trim() || moveBusy}
                                onClick={() => void createGroupAndMove()}>
                                新建
                              </button>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                  <button className="btn" onClick={() => setSelected(new Set(shown.map((g) => g.id)))}>选本页</button>
                  <button className="btn" disabled={selected.size === 0} onClick={() => setSelected(new Set())}>清除</button>
                </>
              )}
              <button className="btn" onClick={() => setShowTagCloud((v) => !v)}>
                标签统计（{tagCounts.length}）
              </button>
              {items.some((g) => brokenIds.has(g.id)) && (
                <button className="btn danger"
                  onClick={() => { setSelected(new Set(brokenIds)); setBatchDel(true); }}
                  title="删除当前列表中**浏览器检测到**的裂图记录（缩略图与原图都加载失败，如云端过期直链）；走批量删除确认，本机文件按设置处理">
                  <Trash2 size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                  删除 {items.filter((g) => brokenIds.has(g.id)).length} 条裂图记录
                </button>
              )}
              {/* P1-2 回收站（2026-10-18）：删除改软删，回收站里可恢复 / 彻底删除 / 清空 */}
              <button className={`btn ${trashMode ? "primary" : ""}`} aria-pressed={trashMode}
                onClick={() => { setTrashMode((v) => !v); setSelMode(false); setSelected(new Set()); }}
                title="回收站：删除的资产先放这里，可恢复或彻底删除">
                <RotateCcw size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                {trashMode ? "退出回收站" : "回收站"}
              </button>
              {trashMode && trashItems.length > 0 && (
                <button className="btn danger" onClick={() => setClearConfirm(true)}>
                  <Trash2 size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />清空回收站（{trashItems.length}）
                </button>
              )}
              <div className="asset-maint" ref={maintRef}>
                <button className="btn" aria-haspopup="menu" aria-expanded={maintOpen}
                  onClick={() => setMaintOpen((v) => !v)}
                  title="维护：同步体检 / 自动描述 / 视觉索引 / 补语义索引 / 补缩略图 / 清理裂图 / 清理孤儿仓库">
                  维护{maintBusy ? "（进行中）" : ""}
                  <ChevronDown size={14} style={{ verticalAlign: "-2px", marginLeft: 4 }} />
                </button>
                {maintOpen && (
                  <div className="asset-maint-menu" role="menu" aria-label="资产库维护">
                    <button role="menuitem" onClick={() => { setMaintOpen(false); setShowSync(true); }}
                      title="仓库同步体检：对账「注册表/磁盘/索引」三方——补录丢进文件夹但没入库的文件、清理磁盘已没了的裂图/孤儿">
                      同步体检
                    </button>
                    <button role="menuitem" disabled={describeJobId !== ""}
                      onClick={() => { setMaintOpen(false); void describeMissing(); }}
                      title="用视觉模型并发描述【当前视图】内缺描述的图片——不看已加载页、后端跑、切页也不中断。首页＝全库；子仓库页＝该仓库；组视图＝当前组（含子组）">
                      {describeJobId ? "自动描述缺失资产（进行中）" : "自动描述缺失资产"}
                    </button>
                    <button role="menuitem" disabled={visualIndexing}
                      onClick={() => { setMaintOpen(false); buildVisualIndex(); }}
                      title="把图片画面编码成向量，供「语义搜索按图匹配」用——不生成描述文字。组视图只索引当前组（含子组）的图。要生成描述请点「自动描述缺失资产」">
                      {visualIndexing ? "构建视觉索引（进行中）" : "构建视觉索引"}
                    </button>
                    <button role="menuitem" disabled={semanticReindexing}
                      onClick={() => { setMaintOpen(false); void reindexSemantic(); }}
                      title="把提示词/标签/描述编码成文本向量（走设置里的嵌入模型），供语义搜索用。平时后台自动补；嵌入配置改好后点这里立刻开跑，不用等退避。全库范围，与「构建视觉索引」是两条链">
                      {semanticReindexing ? "补语义索引（进行中）" : "补语义索引"}
                    </button>
                    <button role="menuitem" disabled={thumbnailing}
                      onClick={() => { setMaintOpen(false); buildThumbs(); }}
                      title="为本仓库历史图片补生成缩略图（长边 512，网格加载更快；新图入库时已自动生成）">
                      {thumbnailing ? "补缩略图（进行中）" : "补缩略图"}
                    </button>
                    <button role="menuitem" disabled={pruning}
                      onClick={() => { setMaintOpen(false); doPrune(); }}
                      title="删除指向本机图但磁盘文件已不存在的裂图记录（多因手动删文件留下）">
                      {pruning ? "清理裂图（进行中）" : "清理裂图"}
                    </button>
                    <button role="menuitem" disabled={repairing}
                      onClick={() => { setMaintOpen(false); doRepairPaths(); }}
                      title="校正「文件在 pictures/ 子目录、记录却指向上一级」的错误导入记录——这类记录清理裂图清不掉、列表却一直裂图">
                      {repairing ? "校正路径（进行中）" : "校正图片路径"}
                    </button>
                    <button role="menuitem" disabled={orphanPruning}
                      onClick={() => { setMaintOpen(false); doOrphanPrune(); }}
                      title="清理「孤儿仓库」的失效记录：有资产记录但已不在仓库注册表里的仓库（如删了文件夹），其裂图记录平时扫不到，这里统一清掉">
                      {orphanPruning ? "清理孤儿仓库（进行中）" : "清理孤儿仓库"}
                    </button>
                  </div>
                )}
              </div>
            </div>
          </div>
          {/* 结果计数 / 筛选摘要 */}
          <div className="asset-summary">
            <span>共 {matchTotal} 条</span>
            {shown.length !== matchTotal && <span>已显示 {shown.length} 条</span>}
            {filterBits.length > 0 && <span className="asset-summary-filter">筛选：{filterBits.join(" · ")}</span>}
            {searching && <span>搜索中…</span>}
          </div>
        </div>
      )}
      {enhanced && showTagCloud && (
        <div className="tag-cloud">
          {tagCounts.length === 0 ? (
            <span style={{ color: "var(--text-muted)", fontSize: 13 }}>还没有任何标签。</span>
          ) : tagCounts.map(([t, n]) => (
            <button key={t} className="tag-cloud-chip"
              title={`点击筛选「${t}」（${n} 张）`}
              onClick={() => { setTagQuery(t); setPage(1); }}>
              {t} <span className="tag-cloud-num">{n}</span>
            </button>
          ))}
        </div>
      )}
      {/* P1-2：回收站空态 */}
      {trashMode && !trashLoading && trashItems.length === 0 && (
        <div style={{ color: "var(--text-muted)", fontSize: 13, margin: "10px 0" }}>回收站是空的。</div>
      )}
      {loading && loadedSig !== viewSig ? (
        <div className="gallery-grid">
          {Array.from({ length: 8 }).map((_, i) => (
            <div key={i} className="gallery-cell skeleton" style={{ aspectRatio: "1 / 1" }} />
          ))}
        </div>
      ) : items.length === 0 ? (
        <div className="empty-state">
          <Images size={32} strokeWidth={1.4} style={{ opacity: 0.5 }} />
          <p style={{ margin: 0 }}>
            {mediaFilter === "all"
              ? (groupId
                ? "这个组里还没有图片：进仓库文件夹勾选图片，用批量选择里的「转移到组」收进来。"
                : ungroupedOnly
                  ? "这个文件夹里还没有直属图片。子仓库的图要点进上面的子文件夹看；已转移到组的图也不在这里。"
                  : "还没有生成记录。出图后会自动出现在这里。")
              : `${MEDIA_KIND_LABEL[mediaFilter]}还没有资产。用上方「全部／图片」切换查看其它内容。`}
          </p>
          {/* 空态自带「同步体检」：离线同步过来的仓库最容易撞到这里——文件已在磁盘、索引里没有。
              2026-10-26 手机端实锤时工具栏还挂在 items.length > 0 上，这里是唯一出口；
              2026-10-29 工具栏改常驻后仍保留，省得让用户去右上角菜单里找。
              组视图不显示：组是分类，跟「索引没跟上」无关。 */}
          {enhanced && !groupId && (
            <>
              <p style={{ margin: 0, fontSize: 12.5 }}>资产已在文件夹里、这里却为空＝索引没跟上，可对账补录。</p>
              <button className="btn" onClick={() => setShowSync(true)}
                title="对账「注册表/磁盘/索引」——补录丢进文件夹但没入库的文件、清理磁盘已没了的裂图/孤儿">
                同步体检
              </button>
            </>
          )}
        </div>
      ) : filtered.length === 0 ? (
        <div className="empty-state">
          <Search size={30} strokeWidth={1.4} style={{ opacity: 0.5 }} />
          <p style={{ margin: 0 }}>没有匹配「{tagQuery}」的图片。</p>
        </div>
      ) : (
        <>
          {/* JS 均列瀑布流：外层 flex 行 + 每列一个纵向 flex。
              单元格内容与旧实现完全一致（不裁剪、保留 hover 操作/角标/裂图回退）。 */}
          <div className="gallery-masonry" ref={setGridEl}>
            {masonryCols.map((col, ci) => (
              <div className="gallery-masonry-col" key={ci}>
                {col.map((g) => (
                  <div key={g.id} data-gal-page={Math.floor((idxOf.get(g.id) ?? 0) / PAGE_SIZE) + 1}
                    className={`gallery-cell ${selMode && selected.has(g.id) ? "sel" : ""}`} title={g.prompt}>
                {g.mediaType === "audio" || (g.mediaType === "video" && !g.thumbUrl) ? (
                  <div className="gallery-video-cell" onClick={() => selMode ? toggleSel(g.id) : setActive(g)}>
                    <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", color: "var(--text-muted)", gap: 6 }}>
                      {g.mediaType === "video" ? <Play size={22} /> : <Music size={22} />}
                      {g.mediaType === "video" ? "视频" : "音频"}
                    </div>
                    <span className="gallery-media-badge">{g.mediaType === "video" ? "🎬" : "🎵"}</span>
                  </div>
                ) : (
                  <img src={g.thumbUrl || g.image_url} alt="生成图" loading="lazy"
                    onClick={() => { if (trashMode) return; selMode ? toggleSel(g.id) : setActive(g); }}
                    style={trashMode ? { cursor: "default", opacity: 0.75 } : undefined}
                    onLoad={(e) => {
                      // 量到真实宽高比 ⇒ 回填供均列重排（60ms 批量合并，避免每张都重渲）
                      noteRatio(g.id, e.currentTarget.naturalWidth / e.currentTarget.naturalHeight);
                      // 2026-11-29：撤掉未加载态的兜底高度（见 styles.css .gallery-cell img），
                      // 否则超宽图会被 120px 垫高、留一条空档。
                      e.currentTarget.classList.add("is-loaded");
                    }}
                    onError={(e) => {
                      // 2026-10-18 裂图修复：缩略图坏 ⇒ 回退原图；原图也坏 ⇒ 记为裂图
                      // （此前网格无回退，陈旧 thumb_url / 云端死链直接显示破图图标）
                      const el = e.currentTarget;
                      // 视频封面坏了不能回退成 <img src=mp4>：渲染不出，还会被误记成裂图
                      if (el.dataset.fb !== "1" && g.thumbUrl && g.image_url && g.mediaType !== "video") {
                        el.dataset.fb = "1";
                        el.src = g.image_url;
                        return;
                      }
                      setBrokenIds((s) => (s.has(g.id) ? s : new Set(s).add(g.id)));
                      el.style.opacity = "0.15";
                    }} />
                )}
                {g.mediaType === "video" && g.thumbUrl && (
                  <span className="gallery-media-badge">🎬</span>
                )}
                {g.mediaType === "video" && !selMode && (
                  <span className="gallery-media-tag" title="视频资产（点击播放）">视频</span>
                )}
                {trashMode ? (
                  <>
                    <button className="gallery-send-recipe" title={restoringId === g.id ? "恢复中…" : "恢复（回到资产库）"}
                      disabled={restoringId === g.id}
                      onClick={(e) => { e.stopPropagation(); void doRestore(g); }}>
                      <RotateCcw size={13} />
                    </button>
                    <button className="gallery-del" title="彻底删除（不可恢复）"
                      onClick={(e) => { e.stopPropagation(); setPurgeTarget(g); }}>
                      <Trash2 size={14} />
                    </button>
                  </>
                ) : selMode ? (
                  <span className={`gallery-check ${selected.has(g.id) ? "on" : ""}`}>
                    {selected.has(g.id) && <Check size={14} />}
                  </span>
                ) : (
                  <>
                    {enhanced && onSendAsRecipe && (
                      <button className="gallery-send-recipe" title="发送至对话（完整配方：提示词+图片/参考图）"
                        onClick={(e) => { e.stopPropagation(); onSendAsRecipe(g); }}>
                        <Send size={13} />
                      </button>
                    )}
                    {enhanced && onSendToChat && (
                      <button className="gallery-send" title="发送至对话框（仅图片）"
                        onClick={(e) => { e.stopPropagation(); onSendToChat(g); }}>
                        <Send size={13} />
                      </button>
                    )}
                    <button className="gallery-del" title="从资产库删除（保留本机文件）"
                      onClick={(e) => { e.stopPropagation(); setDeleting(g); }}>
                      <Trash2 size={14} />
                    </button>
                  </>
                )}
                  </div>
                ))}
              </div>
            ))}
          </div>
          {/* 无限滚动哨兵：分页浏览态才有；滚到距底 600px 触发 loadMore */}
          {browsing && hasMore && <div ref={sentinelRef} style={{ height: 1 }} aria-hidden />}
          {browsing && hasMore && (
            <div style={{ textAlign: "center", color: "var(--text-muted)", fontSize: 12, padding: "6px 0 2px" }}>
              {loadMoreError ? (
                <button className="btn" style={{ fontSize: 12, padding: "3px 10px" }}
                  onClick={() => { setLoadMoreError(""); void loadMore(page + 1); }}>
                  加载失败（{loadMoreError}）—— 点此重试
                </button>
              ) : loadingMore ? "正在加载下一页…" : "向下滚动自动加载更多"}
            </div>
          )}
          {/* 分页条吸底常驻：无限滚动下内容会一直变长，留在内容底部等于要滚到最后一页
              才能跳页（用户实锤）。见 styles.css .pager-dock。 */}
          <div className="pager-dock">
            <Pager page={curPage} pageCount={pagerCount}
              onPage={(n) => jumpToPage(n)}
              onFirst={() => jumpToPage(1)}
              onLast={() => jumpToPage("last")}
              always />
            {loadingMore && (
              <span style={{ fontSize: 12, color: "var(--text-muted)" }}>加载中…</span>
            )}
          </div>
        </>
      )}
      {deleting && (
        <ConfirmModal
          title="删除生成图"
          message={settings.galleryRemoveFile
            ? "确认从资产库删除这条记录？本机图片文件也将一并删除。"
            : "确认从资产库删除这条记录？本机图片文件会保留。"
          }
          confirmText="删除"
          danger
          onConfirm={() => doDelete(deleting)}
          onCancel={() => setDeleting(null)}
        />
      )}
      {batchDel && (
        <ConfirmModal
          title="批量删除"
          message={settings.galleryRemoveFile
            ? `确认从资产库删除选中的 ${selected.size} 条记录？本机图片文件也将一并删除。`
            : `确认从资产库删除选中的 ${selected.size} 条记录？本机图片文件会保留。`
          }
          confirmText="删除"
          danger
          onConfirm={doBatchDelete}
          onCancel={() => setBatchDel(false)}
        />
      )}
      {/* 批量打标冲突（2026-11-18）：所选里有同方式快照 ⇒ 问跳过还是覆盖；不同方式直接新快照不拦 */}
      {tagDupAsk && (
        <AlertModal
          title="批量打标"
          message={`已选 ${tagDupAsk.targets.length} 张，其中 ${tagDupAsk.already.length} 张`
            + `已用「${tagModeLabel(tagDupAsk.mode)}」打过标（同一方式重打会新增一版快照）。`}
          actions={[
            {
              label: `跳过已打标（打 ${tagDupAsk.targets.length - tagDupAsk.already.length} 张）`,
              onClick: () => runTagDupResolution("skip"),
            },
            {
              label: "新建快照并存（旧版保持生效）",
              onClick: () => runTagDupResolution("coexist"),
            },
            {
              label: `全部覆盖（重打 ${tagDupAsk.targets.length} 张）`,
              onClick: () => runTagDupResolution("overwrite"),
              primary: true,
            },
            { label: "取消", onClick: () => setTagDupAsk(null) },
          ]}
          onClose={() => setTagDupAsk(null)}
        />
      )}
      {/* P1-2 回收站：彻底删除 / 清空都要二次确认（不可恢复） */}
      {purgeTarget && (
        <ConfirmModal
          title="彻底删除"
          message="确认彻底删除这条资产记录？此操作不可恢复。"
          confirmText="彻底删除"
          danger
          onConfirm={() => void doPurge(purgeTarget)}
          onCancel={() => setPurgeTarget(null)}
        />
      )}
      {clearConfirm && (
        <ConfirmModal
          title="清空回收站"
          message={`确认清空回收站里的 ${trashItems.length} 条记录？此操作不可恢复。`}
          confirmText="清空"
          danger
          onConfirm={() => void doClearTrash()}
          onCancel={() => setClearConfirm(false)}
        />
      )}
      {showSync && (
        <RepoSyncModal
          outputDir={settings.outputDir || ""}
          embed={embed}
          onClose={() => setShowSync(false)}
          onFixed={() => refresh()}
        />
      )}
      {active && (
        <div className="modal-mask">
          <div className="modal asset-detail-modal" style={{
            maxWidth: 1060, width: "95vw", maxHeight: "90vh",
            display: "flex", flexDirection: "column",
            // ⚠ 必须覆盖 `.modal` 基线的 `overflow-y: auto`：外层滚动会吃掉高度约束，
            // 内层右栏拿不到确定高度 ⇒ 右栏不滚、底部按钮被内容穿过（2026-10-16 实机截图）
            overflow: "hidden",
          }} onClick={(e) => e.stopPropagation()}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
              <h3 style={{ margin: 0 }}>生成详情</h3>
              <button className="icon-btn" style={{ background: "transparent", color: "var(--text)" }} onClick={() => setActive(null)}>
                <X size={18} />
              </button>
            </div>
            {/* 左图右信息（2026-10-16 重排，对齐画布模式 `CanvasDetailPanel` 的结构）
                ⚠ 不要 flexWrap：换行会让容器高度需求翻倍 ⇒ 撑破 maxHeight、右栏失去滚动
                ⚠ 手机上由 `.asset-detail-body` 切成上下堆叠（390px 左右分栏会把图压到 ~190px） */}
            <div className="asset-detail-body" style={{ flex: 1, minHeight: 0, display: "flex", gap: 14, overflow: "hidden" }}>
              {/* 左：完整图片 / 视频（点击进共享 Lightbox 全屏） */}
              <div style={{ flex: "0 0 52%", minWidth: 0, minHeight: 0, display: "flex", flexDirection: "column", gap: 8 }}>
                <div style={{
                  flex: 1, minHeight: 0, display: "flex", alignItems: "center",
                  justifyContent: "center", background: "var(--surface-2)",
                  borderRadius: 10, overflow: "hidden",
                }}>
                  {active.mediaType === "video" ? (
                    <video src={active.image_url} controls style={{ maxWidth: "100%", maxHeight: "100%", background: "#000" }} />
                  ) : active.mediaType === "audio" ? (
                    // P2-2 音频：内嵌播放器（与视频同构；音频没有「画面」，居中一个播放条即可）
                    <audio src={active.image_url} controls style={{ width: "100%", maxWidth: 480 }} />
                  ) : (
                    // 保持 P0-2 契约「详情取原图」（质量优先）；原图不可用时（云端图未落盘/
                    // 被清理）onError 回退本机缩略图 —— 否则出现空白框（2026-10-16 实机截图）
                    <img src={active.image_url} alt="大图" title="点击全屏查看（滚轮缩放）"
                      onClick={() => openLightbox(active.image_url)}
                      onLoad={(e) => {
                        const el = e.currentTarget;
                        if (el.naturalWidth > 0) setDetailImgSize({ w: el.naturalWidth, h: el.naturalHeight });
                      }}
                      onError={(e) => {
                        const el = e.currentTarget;
                        const fallback = active.thumbUrl || "";
                        if (fallback && el.dataset.fb !== "1") {
                          el.dataset.fb = "1";
                          el.src = fallback;
                        }
                      }}
                      style={{
                        maxWidth: "100%", maxHeight: "100%", objectFit: "contain", cursor: "zoom-in",
                        // 2026-11-29：加载完成前没有内在尺寸会塌成 0（同网格那条的孪生病），
                        // 给个最小占位，量到真实尺寸后由 maxWidth/maxHeight 接管。
                        minWidth: 160, minHeight: 120,
                      }} />
                  )}
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexShrink: 0, fontSize: 12, color: "var(--text-muted)" }}>
                  <span title={active.image_url} style={{
                    overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap", maxWidth: 260,
                  }}>
                    {decodeURIComponent((active.image_url || "").split("?")[0].split("/").pop() || "")}
                  </span>
                  <a className="img-tool" href={active.image_url} target="_blank" rel="noreferrer">
                    <ExternalLink size={14} /> 查看原图
                  </a>
                  {(() => {
                    const i = filtered.findIndex((g) => g.id === active.id);
                    return i >= 0
                      ? <span title="← / → 切换上一张/下一张，Esc 关闭">第 {i + 1} / {filtered.length} 张（← → 切换）</span>
                      : null;
                  })()}
                  {active.mediaType === "video" && <span>🎬 视频资产（首帧底图派生链见右）</span>}
                  {active.mediaType === "audio" && <span>🎵 音频资产</span>}
                </div>
              </div>
              {/* 右：生成信息（可滚动；flex-basis 0 才不会被内容顶开） */}
              <div style={{ flex: "1 1 0%", minWidth: 0, minHeight: 0, overflowY: "auto", paddingRight: 4 }}>
              <DetailSection title="生成参数" first>
                {dTemplate && (
                  <DetailKV label="模板">
                    <span style={{ color: "var(--primary, #3b82f6)", fontWeight: 500 }}>{dTemplate}</span>
                  </DetailKV>
                )}
                {dModel && (
                  <DetailKV label="模型"><span style={{ fontFamily: "monospace" }}>{dModel}</span></DetailKV>
                )}
                {dLoras.length > 0 && (
                  <DetailKV label="LoRA">
                    <span style={{ display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
                      {dLoras.map((n) => (
                        <span key={n} style={{
                          padding: "1px 6px", borderRadius: 3,
                          background: "rgba(127,127,127,0.16)",
                        }}>{n}</span>
                      ))}
                    </span>
                  </DetailKV>
                )}
                {active.mediaType === "video" ? (
                  <DetailKV label="尺寸">
                    {genParam("width") && genParam("height")
                      ? `${genParam("width")} × ${genParam("height")}`
                      : "视频"}
                  </DetailKV>
                ) : detailImgSize ? (
                  <DetailKV label="尺寸">{detailImgSize.w} × {detailImgSize.h}</DetailKV>
                ) : null}
                {genParam("sampler") && (
                  <DetailKV label="采样器"><span style={{ fontFamily: "monospace" }}>{genParam("sampler")}</span></DetailKV>
                )}
                {genParam("steps") && <DetailKV label="采样步数">{genParam("steps")}</DetailKV>}
                {genParam("cfg") && <DetailKV label="CFG">{genParam("cfg")}</DetailKV>}
                {genParam("seed") && <DetailKV label="种子"><span style={{ fontFamily: "monospace" }}>{genParam("seed")}</span></DetailKV>}
                {genParam("scheduler") && <DetailKV label="调度器">{genParam("scheduler")}</DetailKV>}
                {genParam("denoise") && <DetailKV label="降噪">{genParam("denoise")}</DetailKV>}
                {genParam("fps") && <DetailKV label="帧率">{genParam("fps")} fps</DetailKV>}
                {genParam("durationSeconds") && (
                  <DetailKV label="时长">{genParam("durationSeconds")} 秒</DetailKV>
                )}
                {(genParam("modelHash") || genParam("vae")) && (
                  <DetailKV label="校验">
                    {[genParam("modelHash") && `模型 ${genParam("modelHash")}`,
                      genParam("vae") && `VAE ${genParam("vae")}`].filter(Boolean).join(" · ")}
                  </DetailKV>
                )}
                {fmtCreatedAt(active.created_at) && (
                  <DetailKV label={active.source === "import" ? "导入时间" : "生成时间"}>
                    {fmtCreatedAt(active.created_at)}
                  </DetailKV>
                )}
                {(active.repoId || "") && (
                  <DetailKV label="作品">
                    {(repoNames && active.repoId ? repoNames[active.repoId] : "") || active.repoId}
                  </DetailKV>
                )}
              </DetailSection>
              {/* P2-1：素材资产来源（上网素材入库即资产记录；generation 链无此段）
                  2026-11-08：本地导入（source=import）同样在此展示原文件名/大小/元信息格式 */}
              {active.source ? (
                <DetailSection title="来源">
                  <DetailKV label="渠道">
                    {active.source === "web" ? "联网素材"
                      : active.source === "import" ? "本地导入"
                        : active.source}
                  </DetailKV>
                  {active.sourceMeta?.originalName && (
                    <DetailKV label="原文件">{active.sourceMeta.originalName}</DetailKV>
                  )}
                  {typeof active.sourceMeta?.byteSize === "number" && (
                    <DetailKV label="大小">{fmtBytes(active.sourceMeta.byteSize)}</DetailKV>
                  )}
                  {genMeta?.source && (
                    <DetailKV label="元信息">
                      {({
                        comfyui: "ComfyUI 工作流", a1111: "A1111 / Forge", text: "提示词文本",
                        container: "视频容器标签", "comfyui-workflow": "ComfyUI 界面工作流（未反解）",
                      } as Record<string, string>)[genMeta.source] || genMeta.source}
                    </DetailKV>
                  )}
                  {active.sourceMeta?.author && (
                    <DetailKV label="作者">{active.sourceMeta.author}</DetailKV>
                  )}
                  {active.sourceMeta?.rating && (
                    <DetailKV label="评级">{active.sourceMeta.rating}</DetailKV>
                  )}
                  {active.sourceMeta?.query && (
                    <DetailKV label="搜索词">{active.sourceMeta.query}</DetailKV>
                  )}
                  {active.sourceUrl && (
                    <DetailKV label="来源页">
                      <a href={active.sourceUrl} target="_blank" rel="noreferrer"
                        style={{ color: "var(--primary, #3b82f6)", wordBreak: "break-all" }}>
                        {active.sourceUrl}
                      </a>
                    </DetailKV>
                  )}
                </DetailSection>
              ) : null}
              {active.derivedFrom?.length ? (
                <DetailSection title="派生来源">
                  <div style={{ fontSize: 12, color: "var(--text-muted)", lineHeight: 1.6, marginBottom: 4 }}>
                    只读展示，删除来源不影响本条
                  </div>
                  {active.derivedFrom.map((d, i) => {
                    const slot = d.media_slot_ref;
                    const label = slot
                      ? `本作品对话中的插画槽（消息 ${slot.message_id.slice(0, 8)}… · 槽 ${slot.slot_id}）`
                      : (d.asset_id ? `资产 ${d.asset_id}` : "来源已删除");
                    return (
                      <div key={i} style={{ background: "rgba(127,127,127,0.1)", borderRadius: 6, padding: "4px 8px", marginBottom: 4 }}>
                        <span style={{ color: "var(--text)" }}>首帧底图</span> ← {label}
                        {d.kind ? <span style={{ opacity: 0.7 }}> · {d.kind}</span> : null}
                      </div>
                    );
                  })}
                </DetailSection>
              ) : null}
              <DetailSection
                title="提示词"
                extra={(
                  <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    {activeSnaps?.prompt && activeSnaps.prompt.snapshots.length > 0 && (
                      <FieldVersionPill
                        state={activeSnaps.prompt}
                        title={`提示词版本（共 ${activeSnaps.prompt.snapshots.length} 版；切换只换当前生效版，旧版随时可切回）`}
                        onChange={(sid) => void activateField(active, "prompt", sid)}
                        onDelete={(sid) => void removeFieldSnapshot(active, "prompt", sid)}
                      />
                    )}
                    {active.prompt ? <CopyButton text={active.prompt} className="img-tool" /> : null}
                  </span>
                )}
              >
                <div style={{ fontSize: 13, lineHeight: 1.6, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                  {active.prompt || "（无提示词记录）"}
                </div>
                {genMeta?.negativePrompt && (
                  <div style={{ marginTop: 10 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                      <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>负面提示词（从文件元信息提取）</span>
                      <CopyButton text={genMeta.negativePrompt} className="img-tool" />
                    </div>
                    <div style={{ fontSize: 12.5, lineHeight: 1.6, whiteSpace: "pre-wrap", wordBreak: "break-word", color: "var(--text-muted)" }}>
                      {genMeta.negativePrompt}
                    </div>
                  </div>
                )}
              </DetailSection>
              <DetailSection
                title="视觉描述"
                extra={(
                  <>
                    {activeSnaps?.description && activeSnaps.description.snapshots.length > 0 && (
                      <FieldVersionPill
                        state={activeSnaps.description}
                        title={`描述版本（共 ${activeSnaps.description.snapshots.length} 版；每次反推存一版，切换只换当前生效版）`}
                        onChange={(sid) => void activateField(active, "description", sid)}
                        onDelete={(sid) => void removeFieldSnapshot(active, "description", sid)}
                      />
                    )}
                    {activeIsImage && (
                      <button className="tag-pill" style={{ marginLeft: 6 }}
                        disabled={taggingIds.has(active.id)}
                        title={TAG_MODE_HINT.desc}
                        onClick={() => void runReverseBatch([active], "desc")}>
                        <span className="tag-pill-label">
                          {taggingIds.has(active.id) ? "生成中…" : active.description ? "重写描述" : "写描述"}
                        </span>
                      </button>
                    )}
                  </>
                )}
              >
                {active.description
                  ? (
                    <>
                      <div style={{ fontSize: 13, lineHeight: 1.6 }}>{active.description}</div>
                      {/* 2026-10-18：描述/标签都补一键复制（用户反馈此前无处可复制） */}
                      <div style={{ marginTop: 6 }}>
                        <CopyButton text={active.description} label="复制描述" className="btn" />
                      </div>
                    </>
                  )
                  : (
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      {activeIsImage
                        ? "还没有视觉描述——点右上角「写描述」即可生成（只写描述，不碰标签）。"
                        : "还没有视觉描述。"}
                    </div>
                  )}
              </DetailSection>
              <DetailSection title="标签">
                <GalleryTags
                  g={active}
                  tagging={taggingIds.has(active.id)}
                  onAdd={(t) => addTag(active, t)}
                  onRemove={(t) => removeTag(active, t)}
                  onTag={() => runTag(active)}
                  mode={tagMode}
                  onMode={setTagMode}
                  taggers={taggers}
                  taggerModel={taggerForMode(tagMode)}
                  onTagger={setTaggerModel}
                  onActivateSnapshot={(sid) => activateSnapshot(active, sid)}
                  onDeleteSnapshot={(sid) => void removeSnapshot(active, sid)}
                  onSearch={(t) => { setTagQuery(`${t}，`); setPage(1); setActive(null); }}
                  onAppendSearch={(t) => {
                    // 追加到已有搜索词，末尾自带「，」方便继续加下一个标签
                    setTagQuery((q) => (q.trim() ? `${q.trim().replace(/[,，;；]\s*$/, "")}，${t}，` : `${t}，`));
                    setPage(1);
                    setActive(null);
                  }}
                  onClear={() => saveTags(active, [])}
                />
                {/* 一键复制：标签（逗号+空格）；以及「两段式」＝标签行＋空行＋描述段，
                    直接可贴进 ComfyUI 提示词框（就是你最初要的形态，2026-10-18 闭环） */}
                <div style={{ marginTop: 6, display: "flex", gap: 6, flexWrap: "wrap" }}>
                  <CopyButton text={active.tags.join(", ")} label="复制标签" className="btn" />
                  {(active.tags.length > 0 || active.description) && (
                    <CopyButton
                      text={[active.tags.join(", "), active.description].filter(Boolean).join("\n\n")}
                      label="复制提示词（两段式）"
                      className="btn"
                    />
                  )}
                </div>
              </DetailSection>
              {activeIsImage && ((activeGbc?.ok && activeGbc.outline) || active.tags.length > 0) && (
                <DetailSection
                  title="GBC 场景图"
                  extra={(
                    <>
                      {activeSnaps?.gbc_scene && activeSnaps.gbc_scene.snapshots.length > 0 && (
                        <FieldVersionPill
                          state={activeSnaps.gbc_scene}
                          title={`场景图版本（共 ${activeSnaps.gbc_scene.snapshots.length} 版；每次重跑存一版，切换连官方布局一起回到该版）`}
                          onChange={(sid) => void activateField(active, "gbc_scene", sid)}
                          onDelete={(sid) => void removeFieldSnapshot(active, "gbc_scene", sid)}
                        />
                      )}
                      {/* 生成按钮挪到面板标题旁（2026-11-18 拆按钮）：复用上方已有标签快照，
                          不重新打标、不新建标签版本；无标签时后端会提示先打标。 */}
                      <button className="tag-pill" style={{ marginLeft: 6 }}
                        disabled={gbcBusy}
                        title={TAG_MODE_HINT.gbc}
                        onClick={() => void runReverseBatch([active], "gbc")}>
                        <span className="tag-pill-label">
                          {gbcBusy ? "生成中…"
                            : activeGbc?.ok && activeGbc.outline ? "重跑场景图" : "生成场景图"}
                        </span>
                      </button>
                    </>
                  )}
                >
                  {activeGbc?.ok && activeGbc.outline ? (
                    <>
                      <div style={{ fontSize: 12, lineHeight: 1.7 }}>
                        {activeGbc.outline.entities.map((e) => (
                          <div key={e.name}>
                            <strong>{e.name}</strong>{e.caption ? `：${e.caption}` : ""}
                          </div>
                        ))}
                        {activeGbc.outline.relations.map((r, i) => (
                          <div key={`rel-${i}`} style={{ color: "var(--text-muted)", marginTop: 2 }}>{r}</div>
                        ))}
                        {activeGbc.outline.entities.length === 0 && (
                          <div style={{ color: "var(--text-muted)" }}>
                            这张图没有解析出物体（可换一段场景描述重跑）。
                          </div>
                        )}
                      </div>
                      <div style={{ marginTop: 6, display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        {activeGbc.moss_layout?.layout && (
                          <CopyButton
                            text={JSON.stringify(activeGbc.moss_layout.layout, null, 2)}
                            label="复制官方布局 JSON"
                            className="btn"
                          />
                        )}
                        {!activeGbc.moss_layout?.layout && mossBusy[active.id] && (
                          <span className="field-hint">官方布局生成中…</span>
                        )}
                      </div>
                      {activeGbc.moss_layout?.layout && (
                        <p className="field-hint" style={{ marginTop: 4 }}>
                          官方布局 bbox 以原图中心为原点（y 在前）；MOSS 出图尺寸必须等于原图，否则框会整体偏移。
                        </p>
                      )}
                      {mossErrors[active.id] && (
                        <p className="field-hint" style={{ marginTop: 4, color: "var(--danger, #d33)" }}>
                          {mossErrors[active.id]}（重新打开详情会自动重试）
                        </p>
                      )}
                      {activeGbc.moss_layout?.layout && activeGbc.moss_layout.parts && (
                        <div style={{ marginTop: 6, fontSize: 12, lineHeight: 1.7 }}>
                          <div><strong>Style</strong>：{activeGbc.moss_layout.parts.style}</div>
                          {activeGbc.moss_layout.parts.cast.length > 0 && (
                            <div style={{ marginTop: 2 }}>
                              <strong>角色卡</strong>
                              {activeGbc.moss_layout.parts.cast.map((c) => (
                                <div key={c.name} style={{ color: "var(--text-muted)" }}>{c.name}：{c.card}</div>
                              ))}
                            </div>
                          )}
                          <div style={{ marginTop: 2 }}>
                            <strong>逐项描述</strong>
                            {activeGbc.moss_layout.parts.items.map((it, i) => (
                              <div key={`${it.name}-${i}`} style={{ color: "var(--text-muted)" }}>
                                {it.name}：{it.caption}
                              </div>
                            ))}
                          </div>
                          <div style={{ marginTop: 2, color: "var(--text-muted)" }}>
                            由 {activeGbc.moss_layout.model || "视觉模型"} 生成
                            {activeGbc.moss_layout.elapsed_s
                              ? `（${Math.round(activeGbc.moss_layout.elapsed_s)}s）` : ""}；
                            style 与角色卡已折进 summary.caption（官方格式没有独立字段）。
                          </div>
                        </div>
                      )}
                      {activeGbc.moss_layout?.audit?.warnings && activeGbc.moss_layout.audit.warnings.length > 0 && (
                        <div style={{ marginTop: 6, fontSize: 12, lineHeight: 1.7 }}>
                          <strong>画面审计</strong>
                          <span style={{ color: "var(--text-muted)" }}>（标签与画面对账，建议补标签）</span>
                          {activeGbc.moss_layout.audit.warnings.map((w, i) => (
                            <div key={`audit-${i}`} style={{ color: "var(--warning, #c80)" }}>{w}</div>
                          ))}
                        </div>
                      )}
                    </>
                  ) : (
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      还没有场景图——点右上角「生成场景图」，复用上方已有标签产出实体/关系图与官方布局 JSON（不重新打标、不新建标签版本）。
                    </div>
                  )}
                </DetailSection>
              )}
              {enhanced && (
                <DetailSection title="偏好比较">
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  {!preferenceBase || preferenceBase.id === active.id ? (
                    <button className="btn" onClick={() => setPreferenceBase(
                      preferenceBase?.id === active.id ? null : active,
                    )}>
                      {preferenceBase?.id === active.id ? "取消比较基准" : "作为偏好比较基准"}
                    </button>
                  ) : (
                    <>
                      <select value={preferenceReason}
                        onChange={(event) => setPreferenceReason(event.target.value as VisualPreferenceReason)}>
                        <option value="character">人物更像</option>
                        <option value="action">动作更准确</option>
                        <option value="composition">构图更好</option>
                        <option value="lighting">光影更好</option>
                        <option value="color">色彩更符合</option>
                        <option value="quality">画质更好</option>
                        <option value="other">其他</option>
                      </select>
                      <button className="btn" disabled={savingPreference} onClick={preferActive}>
                        {savingPreference ? "记录中…" : "比基准图更喜欢这张"}
                      </button>
                    </>
                  )}
                </div>
                </DetailSection>
              )}
              </div>
            </div>
            {/* 底部操作条：与画布详情 / 上网素材详情统一 */}
            <div className="modal-actions" style={{ flexShrink: 0 }}>
              {enhanced && onSendToChat && (
                <button className="btn" onClick={() => { onSendToChat(active); setActive(null); }}>
                  <Send size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />发送至对话框
                </button>
              )}
              {enhanced && onSendAsRecipe && (
                <button className="btn" onClick={() => { onSendAsRecipe(active); setActive(null); }}>
                  <Send size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />发送至对话
                </button>
              )}
              <button className="btn primary" style={{ marginLeft: "auto" }} onClick={() => setActive(null)}>关闭</button>
            </div>
          </div>
        </div>
      )}
      {dragActive && (
        <div className="asset-drop-overlay" aria-hidden>
          <Upload size={30} />
          <div>{groupId
            ? `松开即导入：文件归入${groupName ? `「${groupName}」` : "当前组"}；文件夹会在组内建同名子组`
            : repoIds.length === 1
              ? `松开即导入：文件存入${repoNames?.[repoIds[0]] || "本作品"}；文件夹会建同名组`
              : "松开即导入：文件夹会建同名组；散文件下一步选存放作品"}</div>
          <div style={{ fontSize: 12.5, opacity: 0.8 }}>
            图片 / 视频，也可直接拖文件夹；可带同名 .txt（作提示词）；会尝试读取文件里的提示词与生成参数
          </div>
          {dragCount > 800 && (
            <div style={{ fontSize: 12.5, color: "#ffd166" }}>
              检测到 {dragCount} 个文件：这么大的拖放可能被系统直接拒收（鼠标显示禁止）。
              请改拖它们所在的文件夹，或点「导入」用文件选择器。
            </div>
          )}
        </div>
      )}
      {importPick && (
        <div className="modal-mask" onClick={() => setImportPick(null)}>
          <div className="modal" style={{ maxWidth: 480 }} onClick={(e) => e.stopPropagation()}>
            <h3 style={{ marginTop: 0 }}>
              {groupId ? `导入到${groupName ? `「${groupName}」` : "当前组"}` : "导入到哪个作品/组？"}
            </h3>
            <div style={{ fontSize: 12.5, color: "var(--text-muted)", marginBottom: 10 }}>
              点仓库/组展开，再点收起；文件存进真实仓库，选组则导完归入该组
              {groupId ? "（不选组归入当前组）" : ""}。
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 4, maxHeight: 320, overflowY: "auto" }}>
              {importPickRows.map((node) => {
                const expanded = pickExpanded.has(node.id);
                return (
                  <button key={node.id} className={`btn ${pickTarget === node.id ? "primary" : ""}`}
                    style={{ justifyContent: "flex-start", paddingLeft: 10 + node.depth * 18 }}
                    aria-expanded={node.children.length > 0 ? expanded : undefined}
                    title={repoPickPath(importChoices, node.id).join(" / ")}
                    onClick={() => {
                      setPickTarget(node.id);
                      if (node.children.length === 0) return;
                      setPickExpanded((prev) => {
                        const next = new Set(prev);
                        if (next.has(node.id)) next.delete(node.id); else next.add(node.id);
                        return next;
                      });
                    }}>
                    <span style={{ width: 16, display: "inline-flex", justifyContent: "center", flex: "none" }}>
                      {node.children.length > 0 && (
                        <ChevronDown size={14}
                          style={{ transform: expanded ? "none" : "rotate(-90deg)", transition: "transform .12s" }} />
                      )}
                    </span>
                    <Folder size={14} style={{ marginRight: 6, flex: "none" }} />
                    <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {node.name}
                    </span>
                    {node.kind === "group" ? (
                      <span style={{ marginLeft: 6, fontSize: 11, opacity: 0.7 }}>组</span>
                    ) : node.depth > 0 ? (
                      <span style={{ marginLeft: 6, fontSize: 11, opacity: 0.7 }}>小仓库</span>
                    ) : null}
                  </button>
                );
              })}
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 12, flexWrap: "wrap" }}>
              <span style={{ fontSize: 12, color: "var(--text-muted)", flex: "1 1 200px", minWidth: 0 }}>
                共 {importPick.length} 个文件
                {pickGroup
                  ? ` · 存入 ${repoPickPath(importChoices, pickGroupRepo).join(" / ") || "真实仓库"} → 归入「${pickTargetLabel}」`
                  : pickTargetLabel ? ` · 存入 ${pickTargetLabel}` : ""}
                {groupId && !pickGroup ? ` → 归入${groupName ? `「${groupName}」` : "当前组"}` : ""}
              </span>
              <button className="btn" onClick={() => setImportPick(null)}>取消</button>
              <button className="btn primary" disabled={!pickTarget || importing}
                onClick={() => {
                  const files = importPick;
                  setImportPick(null);
                  if (pickGroup) {
                    if (!pickGroupRepo) {
                      showToast("没有可用的作品仓库：请先创建一个作品再导入。", "error");
                      return;
                    }
                    void runImport(pickGroupRepo, files, { groupId: pickGroup.id, groupName: pickGroup.name });
                    return;
                  }
                  void runImport(pickTarget, files);
                }}>
                {importing ? "导入中…" : pickGroup ? "导入并归组" : groupId ? "导入当前组" : "导入"}
              </button>
            </div>
          </div>
        </div>
      )}
      {conflictAsk && (
        <div className="modal-mask">
          <div className="modal" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()}>
            <h3 style={{ marginTop: 0 }}>有 {conflictAsk.names.length} 个同名文件内容不同</h3>
            <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>
              这些文件在库里已有同名文件，但内容不一样。你想怎么处理？
              <div style={{ marginTop: 6, maxHeight: 130, overflowY: "auto", wordBreak: "break-all", fontSize: 11.5 }}>
                {conflictAsk.names.slice(0, 10).map((n) => <div key={n}>{n}</div>)}
                {conflictAsk.names.length > 10 && <div>…等 {conflictAsk.names.length} 个</div>}
              </div>
            </div>
            <div className="modal-actions" style={{ flexWrap: "wrap" }}>
              <button className="btn" onClick={() => resolveConflict("cancel")}>取消导入</button>
              <button className="btn" onClick={() => resolveConflict("rename")}>另存副本（_2）</button>
              <button className="btn" onClick={() => resolveConflict("overwrite")}>覆盖</button>
              <button className="btn primary" onClick={() => resolveConflict("skip")}>跳过</button>
            </div>
            <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 8 }}>
              覆盖＝用这次拖入的文件替换库里的同名文件（提示词与向量一起刷新）；
              跳过＝保留库里已有文件；另存副本＝新文件改名 _2/_3 另存一份；
              取消＝已导入的保留，剩余批次不再导入。
            </div>
          </div>
        </div>
      )}
      <ToastLayer toasts={toasts} position="fixed" />
    </div>
  );
}
