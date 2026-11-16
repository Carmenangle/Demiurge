// 资产库文件夹卡片（2026-11-16）：仓库 / 小仓库 / 自建组统一成「文件夹」。
//
// 和「上网素材」的多页文件夹卡对齐的三点：左上角显示张数、点进去看里面的图、
// 封面取**里面最新的一张**。刻意不同的是**不裁成正方体**：封面按图片自身宽高比
// 走均列瀑布流（与下方图片网格同一套列宽/断点），否则 9:16 的图被裁成方块，
// 封面就只剩中间一条，认不出是哪张。
import { useEffect, useRef, useState } from "react";
import { Folder, MoreHorizontal, Pencil, Plus, Trash2 } from "lucide-react";
import { distributeMasonry, masonryColumnCount } from "../lib/masonry";
import type { FolderCard } from "../lib/assetFolders";

/** 无封面占位的高度比（4:3，文件夹卡不至于占满一列）。 */
const EMPTY_RATIO = 4 / 3;

export function AssetFolderCards({
  cards, loading = false, emptyText, onOpen, onRenameGroup, onDeleteGroup, onNewGroup,
  newLabel = "新建组",
}: {
  cards: FolderCard[];
  loading?: boolean;
  emptyText?: string;
  onOpen: (card: FolderCard) => void;
  onRenameGroup?: (card: FolderCard) => void;
  onDeleteGroup?: (card: FolderCard) => void;
  onNewGroup?: () => void;
  /** 末尾「新建」卡片文案：根目录「新建组」，组内「新建子组」。 */
  newLabel?: string;
}) {
  // 宽高比：封面图 onLoad 量到后回填，60ms 内的多次 onLoad 合并成一次重排
  const ratioRef = useRef<Map<string, number>>(new Map());
  const ratioTimer = useRef<number | null>(null);
  const [gridEl, setGridEl] = useState<HTMLDivElement | null>(null);
  const [colCount, setColCount] = useState(6);
  const [tick, setTick] = useState(0);
  const [failed, setFailed] = useState<Set<string>>(new Set());
  const [menuId, setMenuId] = useState("");
  const menuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => () => { if (ratioTimer.current) window.clearTimeout(ratioTimer.current); }, []);
  useEffect(() => { setFailed(new Set()); }, [cards]);
  // 列数跟随容器宽度（与图片网格同断点：手机 2 列，否则 3/4/6）
  useEffect(() => {
    if (!gridEl || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver((entries) => {
      const n = masonryColumnCount(entries[0]?.contentRect.width ?? 0);
      setColCount((prev) => (prev === n ? prev : n));
    });
    ro.observe(gridEl);
    return () => ro.disconnect();
  }, [gridEl]);
  // 菜单点外面关闭（Esc 也关）
  useEffect(() => {
    if (!menuId) return;
    const onDown = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuId("");
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMenuId(""); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [menuId]);

  const noteRatio = (key: string, ratio: number) => {
    if (!(ratio > 0) || ratioRef.current.get(key) === ratio) return;
    ratioRef.current.set(key, ratio);
    if (ratioTimer.current) return;
    ratioTimer.current = window.setTimeout(() => {
      ratioTimer.current = null;
      setTick((t) => t + 1);
    }, 60);
  };

  const hasCover = (card: FolderCard) => {
    const latest = card.latest;
    if (!latest || failed.has(card.id)) return false;
    // 视频没缩略图 ⇒ <img src=mp4> 渲染不出（破图），按无封面处理
    if (latest.mediaType !== "image" && !latest.thumbUrl) return false;
    return !!(latest.thumbUrl || latest.url);
  };

  const items = [...cards, ...(onNewGroup ? [{ kind: "new" as const }] : [])];
  const cols = distributeMasonry(items, colCount, (item) => {
    if (item.kind === "new") return EMPTY_RATIO;
    if (!hasCover(item)) return EMPTY_RATIO;
    return ratioRef.current.get(item.id) || 0;
  });

  if (loading && cards.length === 0) {
    return (
      <div className="gallery-grid">
        {Array.from({ length: 8 }).map((_, i) => (
          <div key={i} className="gallery-cell skeleton" style={{ aspectRatio: "1 / 1" }} />
        ))}
      </div>
    );
  }

  return (
    <>
      {cards.length === 0 && emptyText && (
        <div className="empty-state" style={{ padding: "24px 0" }}>
          <Folder size={30} strokeWidth={1.4} style={{ opacity: 0.5 }} />
          <p style={{ margin: 0 }}>{emptyText}</p>
        </div>
      )}
      <div className="asset-folder-masonry" ref={setGridEl}>
        {cols.map((col, ci) => (
          <div className="asset-folder-col" key={ci}>
            {col.map((item) => item.kind === "new" ? (
              <button key="__new-group" className="asset-folder-new" onClick={onNewGroup}
                title={`${newLabel}：把不同仓库/小仓库的图收进一个虚拟文件夹（图仍在原仓库，可随时移出）`}>
                <Plus size={18} />
                <span>{newLabel}</span>
              </button>
            ) : (
              <div
                key={`${item.kind}:${item.id}`}
                className="asset-folder-cell"
                role="button"
                tabIndex={0}
                title={`${item.name}（${item.count} 张${item.grouped ? `，另有 ${item.grouped} 张在组里` : ""}）${item.kind === "group" ? " · 自建组" : ""}`}
                onClick={() => onOpen(item)}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(item); } }}
              >
                {hasCover(item) ? (
                  <img
                    src={item.latest!.thumbUrl || item.latest!.url}
                    alt=""
                    loading="lazy"
                    onLoad={(e) => {
                      const el = e.currentTarget;
                      noteRatio(item.id, el.naturalWidth / el.naturalHeight);
                    }}
                    onError={() => setFailed((prev) => new Set(prev).add(item.id))}
                  />
                ) : (
                  <div className="asset-folder-empty">
                    <Folder size={26} strokeWidth={1.3} />
                    <span>{item.count > 0 ? "封面生成中" : item.kind === "group" ? "空组" : "空文件夹"}</span>
                  </div>
                )}
                {/* 左上角张数（用户定案：对齐上网素材多页文件夹卡）。
                    0 张但有图在组里 ⇒ 明说是「在组」，别让人以为图没了。 */}
                <span className="asset-folder-count">
                  <Folder size={12} /> {item.count} 张
                  {item.count === 0 && item.grouped ? `（${item.grouped} 在组）` : ""}
                </span>
                {/* 组卡片右上角「⋯」：重命名 / 删除组（删组只删分组，图回仓库） */}
                {item.kind === "group" && (onRenameGroup || onDeleteGroup) && (
                  <div className="asset-folder-more" ref={menuId === item.id ? menuRef : null}>
                    <button
                      className="asset-folder-more-btn"
                      title="组操作"
                      aria-haspopup="menu"
                      aria-expanded={menuId === item.id}
                      onClick={(e) => {
                        e.stopPropagation();
                        setMenuId((cur) => (cur === item.id ? "" : item.id));
                      }}
                    >
                      <MoreHorizontal size={15} />
                    </button>
                    {menuId === item.id && (
                      <div className="asset-folder-menu" role="menu" aria-label={`${item.name} 组操作`}>
                        {onRenameGroup && (
                          <button role="menuitem"
                            onClick={(e) => { e.stopPropagation(); setMenuId(""); onRenameGroup(item); }}>
                            <Pencil size={14} />重命名
                          </button>
                        )}
                        {onDeleteGroup && (
                          <button role="menuitem" className="danger"
                            onClick={(e) => { e.stopPropagation(); setMenuId(""); onDeleteGroup(item); }}>
                            <Trash2 size={14} />删除组
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}
                <div className="asset-folder-name">
                  <Folder size={12} />
                  <span>{item.name}</span>
                  {item.kind === "group" && <span className="asset-folder-tag">组</span>}
                </div>
              </div>
            ))}
          </div>
        ))}
      </div>
    </>
  );
}
