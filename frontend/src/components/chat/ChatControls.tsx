import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { MoreHorizontal, Ratio } from "lucide-react";
// 类别徽章（2026-12-01 用户要求「在对应模型的旁边标好类别」）。
import { KIND_ALIASES, KIND_LABELS, type ModelKind } from "../../lib/modelKind";
import {
  ASPECTS, CUSTOM_SIZE_MAX, CUSTOM_SIZE_MIN, IMAGE_QUALITIES, IMAGE_SIZE_STEP, RES_TIERS,
  resolveImageSize, type ImageQuality,
} from "../../lib/viewRouting";
import { useMobileViewport } from "../../lib/useMobileViewport";

function useDismissibleMenu() {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const mobile = useMobileViewport();

  useLayoutEffect(() => {
    const root = rootRef.current;
    if (!open || !mobile || !root) return;
    const viewport = window.visualViewport;
    const updateBounds = () => {
      const anchor = root.getBoundingClientRect();
      const left = (viewport?.offsetLeft ?? 0) + 8;
      const right = left + (viewport?.width ?? window.innerWidth) - 16;
      const top = Math.max(viewport?.offsetTop ?? 0, root.closest(".app-body")?.getBoundingClientRect().top ?? 0);
      const width = Math.min(240, Math.max(0, right - left));
      const x = Math.max(left, Math.min(anchor.left, right - width));
      root.style.setProperty("--chat-menu-width", `${width}px`);
      root.style.setProperty("--chat-menu-left", `${x - anchor.left}px`);
      root.style.setProperty("--chat-menu-height", `${Math.max(0, anchor.top - top - 14)}px`);
    };
    updateBounds();
    window.addEventListener("resize", updateBounds);
    window.addEventListener("scroll", updateBounds, true);
    viewport?.addEventListener("resize", updateBounds);
    viewport?.addEventListener("scroll", updateBounds);
    return () => {
      window.removeEventListener("resize", updateBounds);
      window.removeEventListener("scroll", updateBounds, true);
      viewport?.removeEventListener("resize", updateBounds);
      viewport?.removeEventListener("scroll", updateBounds);
      for (const name of ["width", "left", "height"]) root.style.removeProperty(`--chat-menu-${name}`);
    };
  }, [open, mobile]);

  useEffect(() => {
    if (!open) return;
    const closeOutside = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", closeOutside, true);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOutside, true);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [open]);

  return { open, setOpen, rootRef };
}

export function ChatExtraControls({ children }: { children: ReactNode }) {
  const { open, setOpen, rootRef } = useDismissibleMenu();
  const panelId = useId();
  return (
    <div className="chat-extra-controls" ref={rootRef}>
      <button type="button" className="icon-btn chat-extra-toggle" aria-label="更多输入工具"
        aria-expanded={open} aria-controls={panelId} onClick={() => setOpen(!open)}>
        <MoreHorizontal size={18} />
      </button>
      <div id={panelId} className={`chat-extra-panel${open ? " open" : ""}`}>
        {children}
      </div>
    </div>
  );
}

// 对话框模型切换器：一个图标按钮，hover 显示当前模型名，点击弹小菜单切换。
// items 为 {id,name} 列表；空列表时禁用并提示去设置配置。
//
// 2026-12-01：支持**按渠道分组**（用户要求「用对应渠道去分组」）。
// 分组用 `groups` 传；不传就走原来的平铺列表（老调用点不受影响）。
export type ModelSwitcherGroup = {
  title: string;
  subtitle?: string;
  /** `vision` 为 true 时在名字左侧标「视觉」（2026-12-01 用户要求）。 */
  items: { id: string; name: string; vision?: boolean }[];
};

export function ModelSwitcher({
  icon,
  label,
  items,
  groups,
  activeId,
  emptyHint,
  onPick,
  usageHint,
}: {
  icon: React.ReactNode;
  label: string;
  items: { id: string; name: string; vision?: boolean }[];
  /** 按渠道分组的视图。给了就优先用它，忽略 `items` 的平铺顺序。 */
  groups?: ModelSwitcherGroup[];
  activeId: string;
  emptyHint: string;
  onPick: (id: string) => void;
  usageHint?: string;
}) {
  const { open, setOpen, rootRef } = useDismissibleMenu();
  const allItems = groups?.length
    ? groups.flatMap((group) => group.items)
    : items;
  const current = allItems.find((i) => i.id === activeId) || allItems[0];
  const title = current ? `${label}：${current.name}` : emptyHint;
  const renderItem = (i: { id: string; name: string; vision?: boolean }) => (
    <button
      key={i.id}
      type="button"
      className={`model-switch-item ${i.id === (current?.id || "") ? "active" : ""}`}
      onClick={() => { onPick(i.id); setOpen(false); }}
    >
      {/* 🔴 只标「视觉」，不再标"对话"（2026-12-01 用户要求）。
          理由：这个选择器本身就是"选对话模型"，每条都写「对话」是纯噪声；
          而"能不能看图"才是需要一眼看出的差异信息。
          位置也按用户要求放在**名字左侧**。 */}
      {i.vision ? (
        <span
          title="这个模型能读图（视觉输入）"
          style={{
            fontSize: 10, marginRight: 6, padding: "0 5px", borderRadius: 4,
            border: "1px solid rgba(140,190,120,0.45)",
            background: "rgba(140,190,120,0.16)",
            color: "#b4d8a0", verticalAlign: "middle",
          }}
        >视觉</span>
      ) : null}
      {i.name}
    </button>
  );
  return (
    <div ref={rootRef} className="model-switch" style={{ position: "relative" }}>
      <button
        type="button"
        className="icon-btn model-switch-btn"
        title={usageHint && current ? `${title}\n${usageHint}` : title}
        aria-label={label}
        aria-expanded={open}
        onClick={() => allItems.length && setOpen((v) => !v)}
        disabled={allItems.length === 0}
      >
        {icon}
      </button>
      {open && allItems.length > 0 && (
        <div className="model-switch-menu">
          <div className="model-switch-head">{label}</div>
          {usageHint && <div className="model-switch-group">{usageHint}</div>}
          {/* 只有一个分组时不显示分组标题：单组还加标题是纯噪声。 */}
          {groups && groups.length > 1
            ? groups.map((group) => (
              <div key={group.title}>
                <div
                  className="model-switch-group"
                  title={group.subtitle || group.title}
                >
                  {group.title}
                </div>
                {group.items.map(renderItem)}
              </div>
            ))
            : allItems.map(renderItem)}
        </div>
      )}
    </div>
  );
}

// 生图尺寸选择器：比例 + 分辨率档，样式对齐 ModelSwitcher。
export function SizeSwitcher({
  aspect, resTier, quality, qualitySupported,
  customEnabled, customWidth, customHeight, customSizeSupported,
  onPick, onCustomChange,
}: {
  aspect: string;
  resTier: string;
  quality: ImageQuality;
  qualitySupported: boolean;
  customEnabled: boolean;
  customWidth: number;
  customHeight: number;
  customSizeSupported: boolean;
  onPick: (aspect: string, resTier: string, quality: ImageQuality) => void;
  onCustomChange: (enabled: boolean, width: number, height: number) => void;
}) {
  const { open, setOpen, rootRef } = useDismissibleMenu();
  const [widthText, setWidthText] = useState(String(customWidth));
  const [heightText, setHeightText] = useState(String(customHeight));
  useEffect(() => setWidthText(String(customWidth)), [customWidth]);
  useEffect(() => setHeightText(String(customHeight)), [customHeight]);
  const qualityText = qualitySupported ? IMAGE_QUALITIES[quality] : "当前模型不发送";
  const resolved = resolveImageSize(
    aspect, resTier, customEnabled, customWidth, customHeight, customSizeSupported,
  );
  const commitCustom = () => onCustomChange(true, Number(widthText), Number(heightText));
  return (
    <div ref={rootRef} className="model-switch" style={{ position: "relative" }}>
      <button
        type="button"
        className="icon-btn model-switch-btn"
        title={`生图尺寸：${customEnabled ? `自定义 ${customWidth}x${customHeight}` : `${aspect} · ${resTier}`}（发送 ${resolved.size}）· 质量：${qualityText}`}
        onClick={() => setOpen((v) => !v)}
      >
        <Ratio size={18} />
      </button>
      {open && (
        <div className="model-switch-menu">
          <div className="model-switch-head">画面比例</div>
          {ASPECTS.map((a) => (
            <button
              key={a}
              type="button"
              className={`model-switch-item ${!customEnabled && a === aspect ? "active" : ""}`}
              onClick={() => { onCustomChange(false, customWidth, customHeight); onPick(a, resTier, quality); }}
            >
              {a}
            </button>
          ))}
          <button
            type="button"
            className={`model-switch-item ${customEnabled ? "active" : ""}`}
            onClick={() => onCustomChange(true, customWidth, customHeight)}
          >
            自定义尺寸
          </button>
          {customEnabled ? (
            <>
              <div className="custom-size-inputs">
                <input
                  type="number"
                  min={CUSTOM_SIZE_MIN}
                  max={CUSTOM_SIZE_MAX}
                  step={IMAGE_SIZE_STEP}
                  value={widthText}
                  aria-label="自定义图片宽度"
                  onChange={(event) => setWidthText(event.target.value)}
                  onBlur={commitCustom}
                />
                <span>×</span>
                <input
                  type="number"
                  min={CUSTOM_SIZE_MIN}
                  max={CUSTOM_SIZE_MAX}
                  step={IMAGE_SIZE_STEP}
                  value={heightText}
                  aria-label="自定义图片高度"
                  onChange={(event) => setHeightText(event.target.value)}
                  onBlur={commitCustom}
                />
              </div>
              <div className="model-switch-note">
                {customSizeSupported
                  ? `直接发送 ${resolved.size}`
                  : `当前上游未声明任意尺寸，将按最近的 ${resolved.aspect} · ${resolved.resTier} 发送 ${resolved.size}`}
              </div>
            </>
          ) : (
            <>
              <div className="model-switch-head" style={{ marginTop: 6 }}>分辨率</div>
              {Object.keys(RES_TIERS).map((t) => (
                <button
                  key={t}
                  type="button"
                  className={`model-switch-item ${t === resTier ? "active" : ""}`}
                  onClick={() => onPick(aspect, t, quality)}
                >
                  {t}
                </button>
              ))}
            </>
          )}
          <div className="model-switch-head" style={{ marginTop: 6 }}>生成质量</div>
          {Object.entries(IMAGE_QUALITIES).map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={`model-switch-item ${value === quality ? "active" : ""}`}
              disabled={!qualitySupported}
              onClick={() => onPick(aspect, resTier, value as ImageQuality)}
            >
              {label}
            </button>
          ))}
          {!qualitySupported && (
            <div className="model-switch-note">当前模型不支持，发送请求时会省略 quality</div>
          )}
        </div>
      )}
    </div>
  );
}
