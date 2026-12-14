import { useEffect, useRef, useState } from "react";
import { ArrowLeftRight, ArrowDownUp, ChevronLeft, ChevronRight, Download, ImagePlus, Trash2 } from "lucide-react";
import { PageShell, StateHint } from "../../components/layout/PageShell";
import { composeCollage, fileToDataUri } from "../../api/tools";
import { moveItem, shiftItem } from "../../lib/collageOrder";

// 拼图：把多张图按「缩略图列表的顺序」横向或竖向拼成一张。
// 顺序是唯一真源 —— 列表第 1 项就是成品最左/最上那张，拖拽与 ←→ 都只改这个数组。
const MAX_ITEMS = 12;   // 与后端 image_collage.MAX_IMAGES 对齐

type Direction = "horizontal" | "vertical";
type Align = "start" | "center" | "end";
type ScaleMode = "auto" | "custom" | "none";

interface Item {
  id: string;
  name: string;
  src: string;          // data URI
  width: number;
  height: number;
}

let idSeq = 0;
const nextId = () => `collage-${++idSeq}`;

// 读原始尺寸：上传时就要显示，也用来给「自动统一长边」一个预期
function readSize(src: string): Promise<{ width: number; height: number }> {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve({ width: img.naturalWidth, height: img.naturalHeight });
    img.onerror = () => reject(new Error("无法读取这张图片的尺寸"));
    img.src = src;
  });
}

export function CollageTab({ onBack }: { onBack: () => void }) {
  const [items, setItems] = useState<Item[]>([]);
  const [direction, setDirection] = useState<Direction>("horizontal");
  const [gap, setGap] = useState(0);
  const [margin, setMargin] = useState(0);
  const [transparent, setTransparent] = useState(true);
  const [bgColor, setBgColor] = useState("#ffffff");
  const [align, setAlign] = useState<Align>("center");
  const [scaleMode, setScaleMode] = useState<ScaleMode>("auto");
  const [customSide, setCustomSide] = useState(1024);
  const [format, setFormat] = useState("png");
  const [quality, setQuality] = useState(92);

  const [result, setResult] = useState<{ image: string; width: number; height: number; bytes: number } | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [dragFrom, setDragFrom] = useState<number | null>(null);
  const [over, setOver] = useState(false);

  const fileRef = useRef<HTMLInputElement | null>(null);
  // 请求序号：参数连续变化会连发几次，只有最后一次的响应能落到预览上
  const reqRef = useRef(0);

  const targetSize = scaleMode === "auto" ? 0 : scaleMode === "none" ? -1 : Math.max(1, Math.round(customSide));

  const takeFiles = async (files: FileList | File[] | null) => {
    const picked = Array.from(files ?? []).filter((f) => f.type.startsWith("image/"));
    if (picked.length === 0) return;
    setBusy("正在读取图片…");
    setError("");
    try {
      const added: Item[] = [];
      for (const file of picked.slice(0, MAX_ITEMS)) {
        const src = await fileToDataUri(file);
        const size = await readSize(src);
        added.push({ id: nextId(), name: file.name, src, ...size });
      }
      const room = Math.max(0, MAX_ITEMS - items.length);
      if (added.length > room) setError(`最多 ${MAX_ITEMS} 张，多出的已忽略。`);
      if (room > 0) setItems([...items, ...added.slice(0, room)]);
      setBusy("");
    } catch (e) {
      setBusy("");
      setError(`读取失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  // 参数或顺序一变就自动重拼（防抖合并连续拖动），这样「一边调一边看」
  useEffect(() => {
    if (items.length < 2) {
      reqRef.current += 1;   // 让在途响应作废，避免旧结果盖回空态
      setResult(null);
      setBusy("");
      return;
    }
    const seq = ++reqRef.current;
    const timer = setTimeout(() => {
      setBusy("正在拼接…");
      setError("");
      composeCollage(items.map((it) => it.src), {
        direction,
        gap,
        margin,
        background: transparent ? "" : bgColor,
        align,
        targetSize,
        format,
        quality,
      })
        .then((r) => {
          if (seq !== reqRef.current) return;
          setResult(r);
          setBusy("");
        })
        .catch((e: unknown) => {
          if (seq !== reqRef.current) return;
          setResult(null);
          setBusy("");
          setError(`拼接失败：${e instanceof Error ? e.message : String(e)}`);
        });
    }, 350);
    return () => clearTimeout(timer);
  }, [items, direction, gap, margin, transparent, bgColor, align, targetSize, format, quality]);

  const ext = format === "jpeg" ? "jpg" : format;
  const clearAll = () => {
    setItems([]);
    setResult(null);
    setError("");
  };

  return (
    <PageShell
      title="拼图"
      back={onBack}
      actions={
        result && (
          <a className="btn" href={result.image}
             download={`collage-${result.width}x${result.height}.${ext}`}>
            <Download size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />
            下载
          </a>
        )
      }
    >
      <p style={{ color: "var(--text-muted)", fontSize: 12, marginTop: 0 }}>
        多张图按缩略图顺序拼成一张：横向统一高度、竖向统一宽度，等比缩放不拉伸。
        顺序在预览下方调整（拖拽或 ← →），改完自动重拼。
      </p>

      {busy && <p style={{ fontSize: 13, color: "var(--text-muted)" }}>{busy}</p>}
      {error && <p style={{ fontSize: 13, color: "#d9534f" }}>{error}</p>}

      <div className="tool-split">
        <div className="tool-pane">
          <span className="tool-pane-title">图片与参数</span>

          <div
            className={`tool-drop${over ? " tool-drop-over" : ""}`}
            onClick={() => fileRef.current?.click()}
            onDragOver={(e) => { e.preventDefault(); setOver(true); }}
            onDragLeave={() => setOver(false)}
            onDrop={(e) => {
              e.preventDefault();
              setOver(false);
              void takeFiles(e.dataTransfer.files);
            }}
            onPaste={(e) => {
              const files = Array.from(e.clipboardData.files);
              if (files.length > 0) void takeFiles(files);
            }}
            tabIndex={0}
            role="button"
            aria-label="选择图片"
          >
            <ImagePlus size={22} />
            <span>点这里选图片（可多选），或直接拖进来 / 粘贴</span>
            <input
              ref={fileRef}
              type="file"
              accept="image/*"
              multiple
              style={{ display: "none" }}
              onChange={(e) => { void takeFiles(e.target.files); e.target.value = ""; }}
            />
          </div>

          <div className="tool-row">
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>方向</span>
            {/* 包一层：.tool-pane .tool-row > .btn 会把直接子按钮拉成通栏，方向键并排更好按 */}
            <div className="collage-dir">
              <button
                className={`btn${direction === "horizontal" ? " active" : ""}`}
                onClick={() => setDirection("horizontal")}
              >
                <ArrowLeftRight size={13} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                横向
              </button>
              <button
                className={`btn${direction === "vertical" ? " active" : ""}`}
                onClick={() => setDirection("vertical")}
              >
                <ArrowDownUp size={13} style={{ verticalAlign: "-2px", marginRight: 4 }} />
                竖向
              </button>
            </div>
          </div>

          <div className="tool-row">
            <label>间隔 px
              <input type="number" min={0} max={4000} value={gap}
                onChange={(e) => setGap(Math.min(4000, Math.max(0, Number(e.target.value) || 0)))} />
              <small>相邻两张之间的空隙</small>
            </label>
            <label>留边 px
              <input type="number" min={0} max={4000} value={margin}
                onChange={(e) => setMargin(Math.min(4000, Math.max(0, Number(e.target.value) || 0)))} />
              <small>四周外留白</small>
            </label>
          </div>

          <div className="tool-row">
            <label>统一长边
              <select value={scaleMode} onChange={(e) => setScaleMode(e.target.value as ScaleMode)}>
                <option value="auto">自动（取最大）</option>
                <option value="custom">指定像素</option>
                <option value="none">不缩放</option>
              </select>
              <small>{direction === "horizontal" ? "统一的是高度" : "统一的是宽度"}</small>
            </label>
            {scaleMode === "custom" && (
              <label>像素
                <input type="number" min={16} max={32768} value={customSide}
                  onChange={(e) => setCustomSide(Math.min(32768, Math.max(16, Number(e.target.value) || 16)))} />
              </label>
            )}
            {scaleMode === "none" && (
              <label>对齐
                <select value={align} onChange={(e) => setAlign(e.target.value as Align)}>
                  <option value="start">起始边</option>
                  <option value="center">居中</option>
                  <option value="end">结束边</option>
                </select>
              </label>
            )}
          </div>

          <div className="tool-row">
            <label className="tool-check">
              <input type="checkbox" checked={transparent}
                onChange={(e) => setTransparent(e.target.checked)} />
              透明底
            </label>
            {!transparent && (
              <label>背景色
                <input type="color" value={bgColor}
                  onChange={(e) => setBgColor(e.target.value)} />
              </label>
            )}
            <label>格式
              <select value={format} onChange={(e) => setFormat(e.target.value)}>
                <option value="png">PNG（无损/可透明）</option>
                <option value="jpeg">JPEG</option>
                <option value="webp">WebP</option>
              </select>
            </label>
            {format !== "png" && (
              <label>质量
                <input type="number" min={1} max={100} value={quality}
                  onChange={(e) => setQuality(Math.min(100, Math.max(1, Number(e.target.value) || 92)))} />
              </label>
            )}
          </div>

          <div className="tool-row">
            <button className="btn" onClick={clearAll} disabled={items.length === 0}>
              <Trash2 size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />
              清空
            </button>
            <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
              {items.length}/{MAX_ITEMS} 张
            </span>
          </div>
        </div>

        <div className="tool-pane-plain">
          <div className="tool-window">
            <div className="tool-window-head">
              <strong>拼接结果</strong>
              <span>
                {result
                  ? `${result.width}×${result.height} · ${(result.bytes / 1024).toFixed(0)} KB`
                  : "—"}
              </span>
            </div>
            <div className="tool-window-body">
              {result
                ? <img src={result.image} alt="拼接结果" className="tool-sheet" />
                : <span className="tool-window-empty">
                    {items.length < 2 ? "至少选两张图片。" : "改完参数会自动重拼。"}
                  </span>}
            </div>
          </div>

          {items.length > 0 && (
            <>
              <span className="tool-label">
                顺序（拖拽卡片，或用 ← → 调整；序号即拼接顺序）
              </span>
              <div className="tool-frames">
                {items.map((it, i) => (
                  <div
                    key={it.id}
                    className={`tool-frame collage-frame${dragFrom === i ? " is-drag" : ""}`}
                    draggable
                    onDragStart={(e) => {
                      setDragFrom(i);
                      e.dataTransfer.effectAllowed = "move";
                      // Firefox 必须写点数据，否则 dragstart 不生效
                      e.dataTransfer.setData("text/plain", it.id);
                    }}
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={(e) => {
                      e.preventDefault();
                      if (dragFrom !== null) setItems((prev) => moveItem(prev, dragFrom, i));
                      setDragFrom(null);
                    }}
                    onDragEnd={() => setDragFrom(null)}
                    title={`${it.name} · ${it.width}×${it.height}`}
                  >
                    <img src={it.src} alt={it.name} />
                    <span>{i + 1}. {it.name}</span>
                    <div className="collage-frame-actions">
                      <button
                        type="button"
                        onClick={() => setItems((prev) => shiftItem(prev, i, -1))}
                        disabled={i === 0}
                        title="前移一位"
                      >
                        <ChevronLeft size={12} />
                      </button>
                      <button
                        type="button"
                        onClick={() => setItems((prev) => shiftItem(prev, i, 1))}
                        disabled={i === items.length - 1}
                        title="后移一位"
                      >
                        <ChevronRight size={12} />
                      </button>
                      <button
                        type="button"
                        className="danger"
                        onClick={() => setItems((prev) => prev.filter((x) => x.id !== it.id))}
                        title="移除这一张"
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      </div>
      {items.length === 0 && !busy && <StateHint>选两张以上图片开始。</StateHint>}
    </PageShell>
  );
}
