import { useEffect, useRef, useState } from "react";
import { ImagePlus, Monitor } from "lucide-react";
import { chatBgRenderOpacity, type Settings, type Theme } from "../../stores/settings";
import { useT } from "../../lib/i18n";
import { localViewUrl } from "../../api/comfyui";
import { uploadChatBg } from "../../api/userState";
import { listPlugins } from "../../api/plugins";
import { LIQUID_GLASS_PLUGIN_ID } from "../../lib/themePlugins";

// 各面板共享：接收 draft 与 setDraft，直接改草稿态（保存由 SettingsView 顶层统一处理）
export interface PanelProps {
  draft: Settings;
  setDraft: React.Dispatch<React.SetStateAction<Settings>>;
}

// 主题登记两处之一（另一处=store 的 ManualTheme/MANUAL_THEMES）：label/description 为中文
// 原文键，渲染时经 t() 翻译；枚举与归一规则不在本文件。
//
// 🔴 2026-12-01：`liquid-glass` 改为**插件提供的主题**，不在常量表里 ——
// 用户要求「原本设置主题只有五个，打开了插件才能看到深空液态玻璃」。
// 它的可见性由 `availableThemes(插件是否启用)` 决定（见 lib/themePlugins.ts）。
const THEMES: { value: Exclude<Theme, "system">; label: string; description: string; colors: string[] }[] = [
  { value: "bright", label: "瓷白矢车菊", description: "瓷白与矢车菊蓝", colors: ["#f8f7fa", "#647dcb"] },
  { value: "night", label: "乌青暗金", description: "乌青黑与低亮暗金", colors: ["#1B2523", "#B49552"] },
  { value: "eye-care", label: "象牙鼠尾草", description: "暖象牙与鼠尾草绿", colors: ["#FAF7EA", "#6F7F5D"] },
  { value: "green", label: "群青翡翠", description: "群青与翡翠", colors: ["#e9f5e9", "#395932"] },
  { value: "gray", label: "暖烟灰胭脂", description: "暖烟灰与深胭脂", colors: ["#e3dede", "#a63f4f"] },
];

/** 插件提供的主题：只有插件启用时才出现在列表里。 */
const PLUGIN_THEME_OPTIONS: {
  value: Exclude<Theme, "system">; label: string; description: string; colors: string[];
}[] = [
  {
    value: "liquid-glass", label: "深空液态玻璃",
    description: "独立壁纸、自由配色与玻璃控制台",
    colors: ["#0a1024", "#8fb4ff", "#63e0d4"],
  },
];

/** 按插件状态拼出实际可选的主题。 */
export function themeOptions(liquidGlassEnabled: boolean) {
  return liquidGlassEnabled ? [...THEMES, ...PLUGIN_THEME_OPTIONS] : [...THEMES];
}

export function GeneralPanel({ draft, setDraft }: PanelProps) {
  const { t } = useT();
  // 🔴 深空液态玻璃是**插件提供的主题**（2026-12-01 用户定案）：
  // 插件没启用时主题列表只有原生五个。
  //
  // 这里直接读插件状态而不是再造一个 `settings.xxxEnabled` 开关 ——
  // 两份真源必然漂移。`lib/themePlugins.ts` 与后端 `builtin_plugins/liquid_glass.py`
  // 用同一个 id。
  const [liquidGlassEnabled, setLiquidGlassEnabled] = useState(false);
  useEffect(() => {
    let alive = true;
    listPlugins()
      .then((plugins) => {
        if (!alive) return;
        const target = plugins.find((one) => one.id === LIQUID_GLASS_PLUGIN_ID);
        // 只有在**装好且已启用**时才算可用；failed/incompatible 都不算。
        setLiquidGlassEnabled(Boolean(target && target.state === "enabled"));
      })
      .catch(() => { /* 读不到就按未启用处理，退回原生五主题 */ });
    return () => { alive = false; };
  }, []);
  const bg = draft.chatBgPath || "";
  const opacity = draft.chatBgOpacity ?? 0.15;
  const fit = draft.chatBgFit ?? "cover";
  const scale = draft.chatBgScale ?? 1;
  const posX = draft.chatBgPosX ?? 50;
  const posY = draft.chatBgPosY ?? 50;
  const set = (patch: Partial<Settings>) => setDraft((d) => ({ ...d, ...patch }));
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);

  const onPickFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";  // 允许重复选同一文件
    if (!f) return;
    setUploading(true);
    try {
      const r = await uploadChatBg(f);
      if (r.ok) set({ chatBgPath: r.path });
    } catch { /* 忽略，用户可手填路径 */ }
    finally { setUploading(false); }
  };

  // 预览与实际渲染共用的背景样式（所见即所得）
  const bgStyle: React.CSSProperties = {
    backgroundImage: bg ? `url(${localViewUrl(bg)})` : undefined,
    backgroundSize: fit === "cover" ? `${scale * 100}%` : "contain",
    backgroundPosition: `${posX}% ${posY}%`,
    backgroundRepeat: "no-repeat",
    opacity: chatBgRenderOpacity(draft.theme, opacity),
  };

  return (
    <>
      <div className="settings-section">
        <h4>{t("主题")}</h4>
        <div className="theme-picker">
          {themeOptions(liquidGlassEnabled).map((th) => (
            <button
              key={th.value}
              className={draft.theme === th.value ? "theme-choice active" : "theme-choice"}
              onClick={() => setDraft((d) => ({ ...d, theme: th.value }))}
              aria-pressed={draft.theme === th.value}
            >
              <span className="theme-swatches" aria-hidden="true">
                {th.colors.map((color) => <span key={color} style={{ background: color }} />)}
              </span>
              <span className="theme-choice-copy">
                <strong>{t(th.label)}</strong>
                <small>{t(th.description)}</small>
              </span>
            </button>
          ))}
        </div>
        <button
          className={draft.theme === "system" ? "theme-system active" : "theme-system"}
          onClick={() => setDraft((d) => ({ ...d, theme: "system" }))}
          aria-pressed={draft.theme === "system"}
        >
          <Monitor size={16} />
          <span><strong>{t("跟随系统")}</strong><small>{t("系统亮色使用瓷白矢车菊，暗色使用乌青暗金")}</small></span>
        </button>
      </div>

      {draft.theme === "liquid-glass" ? (
        <div className="settings-section">
          <h4>{t("液态玻璃控制台")}</h4>
          <p className="field-hint" style={{ margin: "0 0 12px" }}>
            {t("液态玻璃是独立主题：配色、玻璃、壁纸与全部效果都在右侧拉绳控制台里调。先点下方「保存」，回到主界面后向左拉（或点击）屏幕右侧的拉绳即可打开。")}
          </p>
        </div>
      ) : (
      <div className="settings-section">
        <h4>{t("对话背景")}</h4>
        <p className="field-hint" style={{ margin: "0 0 12px" }}>
          {t("给小仓库对话窗设置背景图（填本地图片完整路径）。可调填充方式、缩放、位置、透明度，实时预览。")}
        </p>
        <div className="field">
          <label>{t("背景图路径")}</label>
          <div className="background-path-row">
            <input
              value={bg}
              onChange={(e) => set({ chatBgPath: e.target.value })}
              placeholder={t("D:\\images\\bg.png（填路径或点右侧导入）")}
              style={{ flex: 1 }}
            />
            <button className="btn" onClick={() => fileRef.current?.click()} disabled={uploading} style={{ whiteSpace: "nowrap" }}>
              <ImagePlus size={15} style={{ verticalAlign: "-2px", marginRight: 4 }} />{uploading ? t("导入中…") : t("导入照片")}
            </button>
            <input ref={fileRef} type="file" accept="image/*" style={{ display: "none" }} onChange={onPickFile} />
          </div>
        </div>
        {bg && (
          <>
            <div className="field">
              <label>{t("填充方式")}</label>
              <div className="theme-options">
                <button className={fit === "cover" ? "active" : ""} onClick={() => set({ chatBgFit: "cover" })}>{t("铺满裁剪")}</button>
                <button className={fit === "contain" ? "active" : ""} onClick={() => set({ chatBgFit: "contain" })}>{t("完整显示")}</button>
              </div>
            </div>
            {fit === "cover" && (
              <div className="field">
                <label>{t("缩放：{percent}%", { percent: Math.round(scale * 100) })}</label>
                <input type="range" min={0.5} max={2} step={0.05} value={scale} onChange={(e) => set({ chatBgScale: Number(e.target.value) })} />
              </div>
            )}
            <div className="field">
              <label>{t("水平位置：{percent}%", { percent: posX })}</label>
              <input type="range" min={0} max={100} step={1} value={posX} onChange={(e) => set({ chatBgPosX: Number(e.target.value) })} />
            </div>
            <div className="field">
              <label>{t("垂直位置：{percent}%", { percent: posY })}</label>
              <input type="range" min={0} max={100} step={1} value={posY} onChange={(e) => set({ chatBgPosY: Number(e.target.value) })} />
            </div>
            <div className="field">
              <label>{t("透明度：{percent}%", { percent: Math.round(opacity * 100) })}</label>
              <input type="range" min={0} max={1} step={0.05} value={opacity} onChange={(e) => set({ chatBgOpacity: Number(e.target.value) })} />
            </div>
            <div className="field">
              <label>{t("预览")}</label>
              <div style={{ position: "relative", height: 200, borderRadius: 10, overflow: "hidden", border: "1px solid var(--border)", background: "var(--bg)" }}>
                <div style={{ position: "absolute", inset: 0, ...bgStyle }} />
                <div style={{ position: "relative", padding: 12, fontSize: 13, color: "var(--text-muted)" }}>{t("对话文字示意…")}</div>
              </div>
            </div>
            <button className="btn" onClick={() => set({ chatBgPath: "" })}>{t("清除背景")}</button>
          </>
        )}
      </div>
      )}
    </>
  );
}
