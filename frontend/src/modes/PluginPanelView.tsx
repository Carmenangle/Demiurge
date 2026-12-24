import { useEffect, useState } from "react";
import type { CSSProperties } from "react";

import type { PanelWidget, PluginPanel } from "../types";
import { channelAccent, channelLogo } from "../lib/channelLogos";

/**
 * 声明式面板渲染器（v0.4/v0.5）：把插件交出的**数据**渲染成界面。
 *
 * 这是"插件前端零任意 JS"这条红线的兑现方式——插件只说"我要一个统计条、一个分组列表、
 * 一排按钮"，长什么样由这里决定。
 *
 * 三条实现约定：
 *
 * 1. **每个控件都必须能安全处理坏数据**：后端已把未知控件降级成 `hint`、未知动作剔除，
 *    但字段类型仍可能不对（插件手写的 JSON）。这里一律做防御性读取，**绝不因为一条数据
 *    让整页白屏**——那会让用户以为插件坏了。
 * 2. **动作按钮只发 id，不认识就不渲染**：`onAction` 由调用方实现，本组件不猜语义。
 * 3. **视觉为一屏可扫**：统计条大字、列表紧凑、卡片等宽网格。所有面板都包在
 *    `.plugin-panel` 里——**必须有实体背景**：Demiurge 背景是壁纸，裸文字直接飘着看不清
 *    （2026-11-30 用户实锤"一坨狗屎"，根因就是这里没做容器）。
 */

type Props = {
  panel: PluginPanel;
  /** 点击动作按钮。`busyAction` 非空时该按钮显示进行中并禁用。 */
  onAction?: (action: string) => void;
  busyAction?: string;
  /** 卡片开关（v0.7）：带上条目本身，由调用方决定怎么发。 */
  onToggle?: (item: { id?: string; title: string; action?: string; toggle?: boolean }) => void;
  /** 行内按钮（v0.8）：如"登录某个渠道"。 */
  onRowAction?: (item: {
    id: string; label: string; action?: string;
    actionTone?: string; actionConfirm?: string; quota?: string;
  }) => void;
  /** 分组级批量动作（2026-12-01）：一键领取 / 一键启用停用。 */
  onGroupAction?: (action: string, group: string) => void;
  busyId?: string;
};

const TONE_COLOR: Record<string, string> = {  muted: "var(--text-muted)",
  warn: "#d09a2a",
  danger: "#e05a5a",
  ok: "#3fbf7f",
};

function toneStyle(tone?: string): { color?: string } {
  return tone && TONE_COLOR[tone] ? { color: TONE_COLOR[tone] } : {};
}

/** 行内小按钮（检测 / 删除）。共用尺寸，避免每处手抄一遍。 */
const ROW_BTN: React.CSSProperties = {
  flex: "0 0 auto", padding: "4px 12px", borderRadius: 7, fontSize: 12,
  cursor: "pointer", minWidth: 50, minHeight: 24,
  border: "1px solid rgba(255,255,255,0.16)",
  background: "rgba(255,255,255,0.06)",
  color: "var(--text-muted)",
};

/** 分组标题栏上的批量按钮（一键领取 / 一键启用 / 一键停用）。 */
const GROUP_BTN: React.CSSProperties = {
  padding: "3px 10px", borderRadius: 7, fontSize: 11, cursor: "pointer",
  border: "1px solid rgba(120,150,255,0.45)",
  background: "rgba(120,150,255,0.16)",
  color: "#c8d4ff",
};

/** 组级项：普通按钮，或代理下拉（2026-12-06）。 */
type GroupProxyItem = {
  action: string; label: string; hint?: string; tone?: string;
  kind?: "select";
  value?: string;
  options?: { value: string; label: string }[];
};

/** 渠道组标题栏上的代理下拉：选中即 `onPick(action, value)`。 */
function GroupProxySelect({ item, group, onPick, busy }: {
  item: GroupProxyItem;
  group: string;
  onPick?: (action: string, value: string) => void;
  busy?: boolean;
}) {
  // 后端每次刷新都会带新的 value；group key 变化（面板重挂）时也要同步。
  const [draft, setDraft] = useState(String(item.value ?? ""));
  useEffect(() => setDraft(String(item.value ?? "")), [item.value, group]);
  const options = Array.isArray(item.options) ? item.options : [];
  return (
    <select
      aria-label={item.label || "上游连接方式"}
      title={item.hint || "直连 / 继承全局 / 指定代理"}
      value={draft}
      disabled={!onPick || busy}
      onClick={(e) => e.stopPropagation()}
      onChange={(e) => {
        const value = e.target.value;
        setDraft(value);
        if (item.action && onPick) onPick(item.action, value);
      }}
      style={GROUP_BTN}
    >
      {options.map((o) => (
        <option key={o.value} value={o.value}>{o.label}</option>
      ))}
    </select>
  );
}


/**
 * 渠道图标配色：按 id 哈希取一个稳定色相（v0.6）。
 *
 * 为什么哈希而不是查表：插件会接几十个渠道，硬编码颜色表必然漏；同 id 永远取到同一颜色
 * （确定性），用户能靠颜色认渠道。饱和度/亮度压在同一档，保证深色面板上都清楚。
 */
const ICON_HUES = [214, 268, 340, 12, 34, 96, 168, 190, 232, 300];
function iconColor(seed: string): { bg: string; fg: string } {
  let hash = 0;
  for (let i = 0; i < seed.length; i += 1) hash = (hash * 31 + seed.charCodeAt(i)) % 9973;
  const hue = ICON_HUES[hash % ICON_HUES.length];
  return { bg: `hsla(${hue}, 62%, 52%, 0.22)`, fg: `hsl(${hue}, 80%, 76%)` };
}


/** `#RRGGBB` -> `rgba(r,g,b,a)`。用于把渠道强调色做成半透明底。 */
function hexToRgba(hex: string, alpha: number): string {
  const clean = (hex || "").replace("#", "").trim();
  if (clean.length !== 6) return `rgba(255,255,255,${alpha})`;
  const r = parseInt(clean.slice(0, 2), 16);
  const g = parseInt(clean.slice(2, 4), 16);
  const b = parseInt(clean.slice(4, 6), 16);
  if ([r, g, b].some((v) => Number.isNaN(v))) return `rgba(255,255,255,${alpha})`;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

/** 状态点：绿=可用 / 黄=冷却 / 红=失效 / 灰=停用。 */
function StatusDot({ tone }: { tone?: string }) {
  const color = TONE_COLOR[tone || "ok"] || TONE_COLOR.ok;
  return (
    <span style={{
      width: 8, height: 8, borderRadius: 999, flex: "0 0 auto",
      background: color, boxShadow: `0 0 6px ${color}`,
    }} />
  );
}

/** 细进度条：DSH 那种账号积分进度（v0.6）。`value` 是 0..1。 */
/**
 * 渠道图标：优先用真 logo（`channelLogos` 里内联的 base64），没有再退回首字母方块。
 *
 * `icons` 字段存的是渠道 id（如 `codearts`）。真 logo 来自 DSH 插件那套 CHANNEL_ICONS，
 * 见 `lib/channelLogos.ts`——取不到就兜底，接新渠道也不会显示成空白。
 */
function ChannelIcon({ id, fallback }: { id: string; fallback?: string }) {
  const logo = channelLogo(id);
  if (logo) {
    return (
      <img
        src={logo}
        alt=""
        style={{
          width: 26, height: 26, borderRadius: 7, flex: "0 0 auto",
          objectFit: "contain", background: "rgba(255,255,255,0.06)",
        }}
      />
    );
  }
  const accent = channelAccent(id);
  const { bg, fg } = accent
    ? { bg: hexToRgba(accent, 0.22), fg: accent }
    : iconColor(id || (fallback ?? ""));
  return (
    <span style={{
      width: 26, height: 26, borderRadius: 7, flex: "0 0 auto",
      display: "grid", placeItems: "center", fontSize: 10, fontWeight: 700,
      background: bg, color: fg,
    }}>
      {String(fallback ?? id ?? "").slice(0, 2).toUpperCase()}
    </span>
  );
}

function ProgressBar({ value }: { value: number }) {
  const pct = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 0));
  return (
    <div style={{
      height: 3, borderRadius: 999, background: "rgba(255,255,255,0.10)",
      overflow: "hidden", marginTop: 8,
    }}>
      <div style={{
        width: `${Math.round(pct * 100)}%`, height: "100%",
        background: "linear-gradient(90deg, #3fbf7f, #6fd8a4)",
      }} />
    </div>
  );
}

/** 顶部统计条：大数值 + 小标签，卡片化。
 *  列数按**可用宽度**收敛（2026-12-06 真机）：写死 `repeat(4, 1fr)` 时 370px 手机上每张卡
 *  内容宽只剩 27px，「当前可接请求」被挤成逐字竖排。列数继续由 `cols` 决定（桌面等价原样），
 *  手机段在 styles.css 里把 `.plugin-stats` 改成 flex 流式（每张 basis 130px ⇒ 2×2）。 */
function StatsWidget({ items }: { items: { label: string; value: string; hint?: string; tone?: string }[] }) {
  const cols = Math.min(Math.max(items.length, 1), 4);
  return (
    <div
      className="plugin-stats"
      style={{ "--plugin-stat-cols": cols } as CSSProperties}
    >
      {items.map((item, index) => (
        <div key={`${item.label}-${index}`} style={{
          position: "relative",
          background: "linear-gradient(180deg, rgba(255,255,255,0.06), rgba(255,255,255,0.025))",
          border: "1px solid rgba(255,255,255,0.10)",
          borderRadius: 12,
          padding: "16px 18px 14px",
          minWidth: 0,
          overflow: "hidden",
        }}>
          <span style={{
            position: "absolute", left: 0, top: 0, bottom: 0, width: 3,
            background: item.tone ? (TONE_COLOR[item.tone] || TONE_COLOR.ok) : "rgba(120,150,255,0.75)",
          }} />
          <div style={{
            fontSize: 12, color: "var(--text-muted)", marginBottom: 6,
            letterSpacing: 0.2,
          }}>{String(item.label ?? "")}</div>
          <div style={{
            fontSize: 30, fontWeight: 700, lineHeight: 1.05,
            fontVariantNumeric: "tabular-nums",
            ...toneStyle(item.tone),
          }}>
            {String(item.value ?? "")}
          </div>
          {item.hint ? (
            <div style={{
              fontSize: 11, color: "var(--text-muted)", marginTop: 6, opacity: 0.85,
            }}>{String(item.hint)}</div>
          ) : null}
        </div>
      ))}
    </div>
  );
}

/** 行内按钮文案：动作不同、用户要做的事也不同，不能一律写"登录"（P0-3）。
 *
 * `item` 可选：插件可以在条目上带 `actionLabel` 覆盖默认文案
 * （如账号行的"删除"），这是 2026-12-01 加账号删除按钮时补的。
 *
 * 🔴 **`actionLabel: ""` 表示"不要这个按钮"**，不是"用默认文案"。
 * 2026-12-01 的 bug：模型行的 `actionLabel` 是空串（因为它已有 checkbox，
 * 不需要额外按钮），而这里用 `if (item?.actionLabel)` 判断真假值，
 * 空串为 falsy 就漏到兜底 `return "登录"` ——
 * 于是每个模型旁边都长出了一个"登录"按钮。
 * 现在调用方会跳过空串，这里也把"空串 = 无按钮"写死成契约。
 */
function rowActionLabel(action?: string, item?: { actionLabel?: string }): string {
  if (typeof item?.actionLabel === "string") return item.actionLabel;
  if (action === "channel.paste") return "粘贴凭据";
  if (action === "account.delete") return "删除";
  if (action === "account.probe") return "检测";
  if (action === "account.refresh") return "续期";
  if (action === "gateway.toggle_model") return "启用/停用";
  return "登录";
}

/** 分组列表：一栏一栏的"已登录/未登录"那种，每组一张卡。 */
function ListWidget({ groups, unresolved, onRowAction, onGroupAction, busyId }: {
  groups: {
    title: string; count?: number;
    items: {
      id: string; label: string; hint?: string; tone?: string; icons?: string; action?: string;
      /** 行内按钮文案 / 视觉权重 / 二次确认语（2026-12-01，账号删除用）。 */
      actionLabel?: string; actionTone?: string; actionConfirm?: string;
      /** 额度文案（2026-12-01）。空串 = 该渠道不支持或查不到，**不显示 0**。 */
      quota?: string;
      quota_supported?: boolean;
      /** 查询失败的原因（tooltip 用）。有值但 `quota` 为空时显示"查不到"。 */
      quota_error?: string;
      /** 是否显示「检测」按钮 + 它的文案。 */
      probe?: boolean; probeLabel?: string;
      /** 模型启用状态（2026-12-01）：有值就渲染成方框打勾。 */
      checkbox?: boolean;
      /** 方框被点时要发的动作（模型行没有 `action`，只靠这个）。 */
      checkboxAction?: string;
      /** 凭据健康（2026-12-01）：`invalid`（重登）/ `expired`（可续期）/ `unknown`。 */
      health?: string; healthDetail?: string;
      /** 是否给续期按钮 + 文案 + 不能续期的原因。 */
      refresh?: boolean; refreshLabel?: string; refreshReason?: string;
      /** 行级领取（2026-12-03）：渠道支持领取时每个号都能单独领。 */
      claim?: boolean; claimLabel?: string; claimReason?: string;
      /** 行级「优先」（2026-12-03）：把该号排到渠道最前面。
       *  `alreadyFirst` 为真时仍渲染但禁用（灰掉比消失好）。 */
      priority?: number; priorityLabel?: string; alreadyFirst?: boolean;
      /** 对端凭据库里已没有这个号（重新登录后旧凭据作废），只标记不自动删。 */
      orphaned?: boolean; orphanReason?: string;
    }[];
    /** 分组级批量动作（2026-12-01）：一键领取 / 一键启用停用。 */
    groupAction?: string; groupActionLabel?: string; groupActionHint?: string;
    /** 分组级按钮列表（2026-12-01）：`[{action, label, tone?, hint?}]`，顺序即界面顺序。 */
    groupActions?: { action: string; label: string; tone?: string; hint?: string }[];
    bulkEnable?: string; bulkDisable?: string;
    /** 🔴 真实渠道 id（2026-12-01）。**不能拿 `title` 当 channel 用**：
     * `title` 是显示名（"TRAE"），channel 是 `"trae"` —— 大小写不匹配会
     * 让批量操作报"没有 TRAE 的账号"，看起来像点了没反应。 */
    channel?: string;
    /** 可折叠（2026-12-01）：模型清单动辄几十条，默认收起省空间。 */
    collapsible?: boolean;
    /** 默认是否展开（配合 `collapsible`）。 */
    defaultOpen?: boolean;
    /** 「刷新模型」动作（2026-12-01）：重新向上游拉一次模型目录。 */
    refreshModels?: string; refreshModelsLabel?: string; refreshModelsHint?: string;
  }[];
  unresolved?: string;
  /** 行内按钮（v0.8）：像"登录"这种针对单个渠道的动作。 */
  onRowAction?: (item: {
    id: string; label: string; action?: string;
    actionTone?: string; actionConfirm?: string;
    quota?: string;
    /** 模型方框的当前状态（只有 checkbox 行会带）。 */
    checkbox?: boolean;
  }) => void;
  /** 分组级动作（2026-12-01）：第二个参数是**渠道 id**（不是显示名）。 */
  onGroupAction?: (action: string, channel: string) => void;
  busyId?: string;
}) {
  // 每个分组的展开状态。用 `${title}#${index}` 做键：
  // 同一个面板里可能有同名分组（不同渠道恰好同名），加 index 才唯一。
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  const groupKey = (title: string, index: number) => `${title}#${index}`;
  if ((!groups || groups.length === 0) && unresolved) {
    return (
      <p style={{ fontSize: 13, color: "var(--text-muted)", margin: "8px 0" }}>
        数据源没取到内容（{unresolved}）——插件进程可能没启动。
      </p>
    );
  }
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      {groups.map((group, gi) => {
        // 不可折叠的分组永远展开；可折叠的按用户状态（默认用 `defaultOpen`）。
        const key = groupKey(group.title, gi);
        const groupId = group.channel || group.title;
        const groupBusy = busyId === `group:${groupId}`;
        const expanded = group.collapsible
          ? (openGroups[key] ?? Boolean(group.defaultOpen))
          : true;
        return (
        <div key={`${group.title}-${gi}`} style={{
          background: "rgba(255,255,255,0.03)",
          border: "1px solid rgba(255,255,255,0.09)",
          borderRadius: 12,
          overflow: "hidden",
        }}>
          <div className="plugin-list-group-header" style={{
            display: "flex", justifyContent: "space-between", alignItems: "center",
            padding: "10px 16px", gap: 8,
            background: "rgba(255,255,255,0.04)",
            borderBottom: expanded ? "1px solid rgba(255,255,255,0.07)" : "none",
            // 可折叠时整条标题可点（大热区比小三角好点）。
            cursor: group.collapsible ? "pointer" : "default",
            userSelect: "none",
          }}
            onClick={group.collapsible
              ? () => setOpenGroups((current) => ({ ...current, [key]: !expanded }))
              : undefined}
          >
            <span style={{ fontSize: 13, fontWeight: 600, display: "inline-flex", alignItems: "center", gap: 6 }}>
              {/* 折叠箭头：不止是装饰，它表明"这里可以点开"。 */}
              {group.collapsible ? (
                <span style={{
                  display: "inline-block", fontSize: 10, color: "var(--text-muted)",
                  transform: expanded ? "rotate(90deg)" : "rotate(0deg)",
                  transition: "transform 120ms ease",
                }}>▶</span>
              ) : null}
              {String(group.title ?? "")}
            </span>
            <div className="plugin-list-group-controls" style={{ display: "flex", alignItems: "center", gap: 6 }}>
              {/* 分组级按钮（2026-12-01 用户要求）：数组形态，
                  顺序即界面顺序 —— 「刷新凭证」在「一键领取」左侧。
                  早先只支持单个 `groupAction`，放不下两个按钮。 */}
              {(group.groupActions && group.groupActions.length > 0
                ? group.groupActions.map((one) => (
                  // 🔴 代理下拉（2026-12-06）：`kind:"select"` 的组项渲染成
                  //   <select> 而不是按钮，放在「刷新凭证 / 一键领取」旁边。
                  (one as { kind?: string }).kind === "select" ? (
                    <GroupProxySelect
                      key={one.action}
                      item={one as GroupProxyItem}
                      group={group.channel || group.title!}
                      onPick={onGroupAction}
                      busy={groupBusy}
                    />
                  ) : (
                  <button
                    key={one.action}
                    type="button"
                    disabled={!onGroupAction || groupBusy}
                    onClick={(event) => {
                      event.stopPropagation();
                      onGroupAction?.(one.action, group.channel || group.title!);
                    }}
                    title={one.hint || one.action}
                    style={
                      // `tone` 只影响字色：主要动作（一键领取）用绿色，
                      // 次要动作（刷新凭证）保持中性，避免两个都抢眼。
                      one.tone === "ok"
                        ? { ...GROUP_BTN, color: "#3fbf7f", borderColor: "rgba(63,191,127,0.4)" }
                        : GROUP_BTN
                    }
                  >
                    {groupBusy ? "进行中…" : one.label}
                  </button>
                  )
                ))
                : null)}
              {/* 兼容旧的单按钮形态（插件还没升级时仍能显示）。 */}
              {!group.groupActions && group.groupAction ? (
                <button
                  type="button"
                  disabled={!onGroupAction || groupBusy}
                  // 阻止冒泡：否则点按钮会同时把分组折叠掉。
                  onClick={(event) => {
                    event.stopPropagation();
                    onGroupAction?.(group.groupAction!, group.channel || group.title!);
                  }}
                  title={group.groupActionHint || group.groupAction}
                  style={GROUP_BTN}
                >
                  {groupBusy
                    ? "进行中…" : (group.groupActionLabel || "一键领取")}
                </button>
              ) : null}
              {/* 🔴 「刷新模型」放在「一键启用」左侧（用户指定的位置）。
                  放在最左是因为它是"重新拉取数据"的元操作，
                  逻辑上先于"对这些模型做什么"。 */}
              {group.refreshModels ? (
                <button
                  type="button"
                  disabled={!onGroupAction || busyId === `refresh:${groupId}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    onGroupAction?.(group.refreshModels!, group.channel || group.title!);
                  }}
                  title={group.refreshModelsHint || "重新拉取该渠道的模型列表"}
                  style={GROUP_BTN}
                >
                  {busyId === `refresh:${groupId}`
                    ? "刷新中…" : (group.refreshModelsLabel || "刷新模型")}
                </button>
              ) : null}
              {group.bulkEnable ? (
                <>
                  <button
                    type="button"
                    disabled={!onGroupAction || groupBusy}
                    onClick={(event) => {
                      event.stopPropagation();
                      onGroupAction?.(group.bulkEnable!, group.channel || group.title!);
                    }}
                    title={`启用 ${group.title} 的全部模型`}
                    style={GROUP_BTN}
                  >一键启用</button>
                  <button
                    type="button"
                    disabled={!onGroupAction || groupBusy}
                    onClick={(event) => {
                      event.stopPropagation();
                      onGroupAction?.(group.bulkDisable!, group.channel || group.title!);
                    }}
                    title={`停用 ${group.title} 的全部模型`}
                    // 🔴 这里原本是 `opacity: 0.82` —— 本意"次要动作"，
                    // 但 0.82 在深色底上看起来就是**禁用态**，
                    // 用户以为按钮点不动（2026-12-01 报障）。
                    // 改成与启用同权重、用暖色区分"这是收的动作"。
                    style={{
                      ...GROUP_BTN,
                      border: "1px solid rgba(224,150,90,0.45)",
                      background: "rgba(224,150,90,0.14)",
                      color: "#e8b98a",
                    }}
                  >一键停用</button>
                </>
              ) : null}
              {group.count != null ? (
                <span style={{
                  fontSize: 11, color: "var(--text-muted)",
                  background: "rgba(255,255,255,0.08)", borderRadius: 999, padding: "1px 8px",
                }}>{String(group.count)}</span>
              ) : null}
            </div>
          </div>
          {/* 收起时不渲染内容：几十个模型全渲染一遍（即使 display:none）
              在低端机上也会卡。 */}
          {!expanded ? null : (
          <div>
            {(group.items || []).map((item, ii) => (
              <div key={`${item.id}-${ii}`} className="plugin-list-row" style={{
                display: "flex", alignItems: "center", gap: 10,
                padding: "9px 16px",
                borderTop: ii === 0 ? "none" : "1px solid rgba(255,255,255,0.05)",
              }}>
                {item.icons ? (
                  <ChannelIcon id={String(item.icons)} fallback={String(item.label ?? "")} />
                ) : null}
                {item.tone ? <StatusDot tone={item.tone} /> : null}
                <span className="plugin-list-label" style={{ fontSize: 13, ...toneStyle(item.tone) }}>{String(item.label ?? "")}</span>
                {item.hint ? (
                  <span className="plugin-list-hint" style={{
                    fontSize: 11, color: "var(--text-muted)",
                    background: "rgba(255,255,255,0.06)", borderRadius: 6, padding: "1px 7px",
                  }}>
                    {String(item.hint)}
                  </span>
                ) : null}
                {/* 额度（2026-12-01 用户要求）：查不到时显示原因，
                    **不显示 0** —— 「0 额度」和「查不到」是两件事。 */}
                {item.quota ? (
                  <span
                    className="plugin-list-quota"
                    title={item.quota_supported === false ? "该渠道不支持额度查询" : "当前剩余额度"}
                    style={{
                      fontSize: 11, borderRadius: 6, padding: "1px 7px",
                      background: item.quota_supported === false
                        ? "rgba(255,255,255,0.05)" : "rgba(240,200,80,0.16)",
                      border: item.quota_supported === false
                        ? "1px solid rgba(255,255,255,0.08)" : "1px solid rgba(240,200,80,0.40)",
                      color: item.quota_supported === false ? "var(--text-muted)" : "#f0c850",
                    }}
                  >{item.quota}</span>
                ) : item.quota_error ? (
                  /* 支持查询但这次失败：说清原因，别只留一片空白
                     （用户分不清"没查过"和"查失败"）。 */
                  <span title={item.quota_error} style={{
                    fontSize: 11, borderRadius: 6, padding: "1px 7px",
                    background: "rgba(224,90,90,0.12)",
                    border: "1px solid rgba(224,90,90,0.35)",
                    color: "#e09090",
                  }}>额度查不到</span>
                ) : null}
                {/* 检测按钮（2026-12-01）：探测该账号的模型现在能不能用。 */}
                {item.probe ? (
                  <button
                    type="button"
                    disabled={!onRowAction || busyId === `probe:${item.id}`}
                    onClick={() => onRowAction?.({
                      id: item.id, label: String(item.label ?? ""),
                      action: "account.probe",
                    })}
                    title="探测该账号的模型现在是否可用（会消耗少量额度）"
                    style={ROW_BTN}
                  >
                    {busyId === `probe:${item.id}` ? "检测中…" : (item.probeLabel || "检测")}
                  </button>
                ) : null}
                {/* 优先按钮（2026-12-03）：把这个号排到该渠道最前面。
                    对齐 xdpool 的账号行按钮集（测试 / 优先 / 刷新凭据 / 删除）。
                    `alreadyFirst` 为真时仍显示但禁用 —— 灰掉比消失好，
                    消失会让用户以为"这个渠道不支持优先"。 */}
                {item.priorityLabel !== undefined ? (
                  <button
                    type="button"
                    disabled={!onRowAction || item.alreadyFirst === true
                      || busyId === `priority:${item.id}`}
                    onClick={() => onRowAction?.({
                      id: item.id, label: String(item.label ?? ""),
                      action: "account.priority",
                    })}
                    title={item.alreadyFirst
                      ? "已经是该渠道的首选账号" : "把这个账号排到该渠道最前面"}
                    style={{
                      ...ROW_BTN,
                      opacity: item.alreadyFirst ? 0.45 : 1,
                    }}
                  >
                    {busyId === `priority:${item.id}` ? "设置中…" : (item.priorityLabel || "优先")}
                  </button>
                ) : null}
                {/* 行级领取（2026-12-03）：渠道支持领取时每个号都能单独领。
                    文案按渠道语义走（Loomy 是「初始化今日额度」），
                    与分组标题栏的批量按钮同一套 `claim_kind_label`。 */}
                {item.claim ? (
                  <button
                    type="button"
                    disabled={!onRowAction || busyId === `claim:${item.id}`}
                    onClick={() => onRowAction?.({
                      id: item.id, label: String(item.label ?? ""),
                      action: "account.claim",
                    })}
                    title={`向该账号${item.claimLabel || "领取额度"}`}
                    style={ROW_BTN}
                  >
                    {busyId === `claim:${item.id}` ? "领取中…" : (item.claimLabel || "领取")}
                  </button>
                ) : null}
                {/* 续期按钮（2026-12-01）：只在**可续期**时出现。
                    不能续期时插件给 `refreshReason`，鼠标悬停能看到原因，
                    好过给一个点了没反应的灰按钮。 */}
                {item.refresh ? (
                  <button
                    type="button"
                    disabled={!onRowAction || busyId === `refresh:${item.id}`}
                    onClick={() => onRowAction?.({
                      id: item.id, label: String(item.label ?? ""),
                      action: "account.refresh",
                    })}
                    title="用 refresh_token 换新的 access_token（不需要重新登录）"
                    style={ROW_BTN}
                  >
                    {busyId === `refresh:${item.id}` ? "续期中…" : (item.refreshLabel || "刷新凭据")}
                  </button>
                ) : null}
                {/* 凭据状态徽章：失效/过期要看得出区别 ——
                    过期可以续期，失效只能重登。 */}
                {item.health && item.health !== "ok" ? (
                  <span
                    title={item.healthDetail || item.refreshReason || ""}
                    style={{
                      fontSize: 11, borderRadius: 6, padding: "1px 7px",
                      background: item.health === "invalid"
                        ? "rgba(224,90,90,0.20)" : "rgba(208,154,42,0.18)",
                      border: `1px solid ${item.health === "invalid"
                        ? "rgba(224,90,90,0.55)" : "rgba(208,154,42,0.45)"}`,
                      color: item.health === "invalid" ? "#f0a0a0" : "#e5bf74",
                    }}
                  >{item.health === "invalid" ? "凭据失效"
                    : item.health === "expired" ? "凭据过期"
                    : item.health === "rejected" ? "访问令牌被拒"
                    : "未验证"}</span>
                ) : null}
                {/* 方框打勾（2026-12-01 用户要求"直接的方框打勾表示开关"）。
                    不用按钮而用 checkbox：开关就该长得像开关。 */}
                {item.checkbox !== undefined ? (
                  <label
                    title={item.checkbox ? "已启用，点击停用" : "已停用，点击启用"}
                    style={{
                      marginLeft: 8, display: "inline-flex", alignItems: "center",
                      gap: 6, cursor: onRowAction ? "pointer" : "default",
                      fontSize: 11, color: "var(--text-muted)",
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={item.checkbox}
                      disabled={!onRowAction || busyId === item.id}
                      // 🔴 用插件给的 `checkboxAction`，**不要**回落到
                      // `item.action` —— 模型行没有 `action`（那会多出按钮），
                      // 而写死 `"gateway.toggle_model"` 又没人分派，
                      // 结果就是"打勾点不动"（2026-12-01 用户报障）。
                      onChange={() => onRowAction?.({
                        id: item.id, label: String(item.label ?? ""),
                        action: item.checkboxAction || "model.toggle",
                        // 把当前状态一并交出去：调用方据此算"切换成什么"，
                        // 不必反查面板数据结构（那既脆又难类型化）。
                        checkbox: item.checkbox,
                      })}
                      style={{ width: 15, height: 15, cursor: "inherit", accentColor: "#7a97ff" }}
                    />
                    {item.checkbox ? "启用" : "停用"}
                  </label>
                ) : null}
                {item.action ? (
                  <button
                    type="button"
                    disabled={!onRowAction || busyId === item.id}
                    // 把 `actionTone` / `actionConfirm` 一起交出去：调用方据此决定
                    // 视觉权重与二次确认。组件本身不弹确认框（它不做业务判断）。
                    onClick={() => onRowAction?.({
                      id: item.id,
                      label: String(item.label ?? ""),
                      action: item.action,
                      actionTone: item.actionTone,
                      actionConfirm: item.actionConfirm,
                      quota: item.quota,
                    })}
                    title={item.actionConfirm || item.action}
                    style={{
                      ...ROW_BTN,
                      border: item.actionTone === "danger"
                        ? "1px solid rgba(224,90,90,0.60)"
                        : "1px solid rgba(120,150,255,0.55)",
                      background: item.actionTone === "danger"
                        ? "rgba(224,90,90,0.18)"
                        : "rgba(120,150,255,0.20)",
                      color: item.actionTone === "danger" ? "#f0a0a0" : "#c8d4ff",
                    }}
                  >
                    {busyId === item.id ? "进行中…" : rowActionLabel(item.action, item)}
                  </button>
                ) : null}
              </div>
            ))}
          </div>
          )}
        </div>
        );
      })}
    </div>
  );
}

/** 卡片网格：账号卡 / 模型卡那种带徽标与多行的。 */
function CardsWidget({ items, groups, unresolved, onToggle, busyId }: {
  items: {
    id?: string; title: string; badge?: string; lines?: string; tone?: string;
    toggle?: boolean; progress?: number; action?: string;
    /** 模型卡专用（2026-12-01）：可不可用、免不免费。 */
    available?: boolean; free?: boolean;
    /** 该模型由哪些渠道提供（可能跨渠道同 id）。 */
    channels?: string[];
    /** 倍率串（`x0.15` / `x4.00`）；x0.00 即免费。 */
    rates?: string[];
  }[];
  /**
   * 分组形态（2026-12-01 用户要求「不同渠道的要区分开」）。
   *
   * 给了就按组渲染（每组一个标题栏），组内仍走同一套卡片渲染。
   * 注意：`items` 与 `groups` 二选一，同时有时以 `groups` 为准。
   */
  groups?: {
    title: string; channel?: string; count?: number; hint?: string;
    items: NonNullable<Parameters<typeof CardsWidget>[0]["items"]>;
  }[];
  unresolved?: string;
  onToggle?: (item: { id?: string; title: string; action?: string; toggle?: boolean }) => void;
  onRowAction?: (item: { id: string; label: string; action?: string }) => void;
  busyId?: string;
}) {
  const [showHidden, setShowHidden] = useState(false);

  /** 一组卡片的可用性筛选（可用 / 不可用分开，供折叠用）。 */
  const splitByAvailability = (list: typeof items) => {
    const has = list.some((item) => item.available !== undefined);
    if (!has) return { visible: list, hidden: [] as typeof items };
    return {
      visible: list.filter((item) => item.available !== false),
      hidden: list.filter((item) => item.available === false),
    };
  };

  const { visible, hidden } = splitByAvailability(items);
  const shown = showHidden ? [...visible, ...hidden] : visible;
  if ((!items || items.length === 0) && (!groups || groups.length === 0) && unresolved) {
    return (
      <p style={{ fontSize: 13, color: "var(--text-muted)", margin: "8px 0" }}>
        数据源没取到内容（{unresolved}）——插件进程可能没启动。
      </p>
    );
  }

  /** 渲染一组卡片（分组与不分组共用）。 */
  const renderCards = (list: typeof items) => (
    <div style={{
      display: "grid",
      gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))",
      gap: 12, marginTop: 4,
    }}>
      {list.map((item, index) => renderCard(item, index, onToggle, busyId))}
    </div>
  );

  // ── 分组形态（2026-12-01 用户要求「不同渠道的要区分开」）──
  if (groups && groups.length > 0) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        {groups.map((group) => {
          const split = splitByAvailability(group.items);
          const list = showHidden ? [...split.visible, ...split.hidden] : split.visible;
          return (
            <div key={`${group.title}-${group.channel ?? ""}`}>
              {/* 组标题：渠道名 + 数量 + 账号数 */}
              <div style={{
                display: "flex", alignItems: "center", gap: 8, margin: "0 0 6px",
                paddingBottom: 4, borderBottom: "1px solid rgba(255,255,255,0.10)",
              }}>
                <strong style={{ fontSize: 13 }}>{group.title}</strong>
                {group.count != null && (
                  <span style={{
                    fontSize: 11, color: "var(--text-muted)",
                    background: "rgba(255,255,255,0.08)",
                    borderRadius: 999, padding: "1px 8px",
                  }}>{group.count}</span>
                )}
                {group.hint && (
                  <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{group.hint}</span>
                )}
                {split.hidden.length > 0 && !showHidden && (
                  <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    · 另 {split.hidden.length} 个不可用
                  </span>
                )}
              </div>
              {list.length === 0 ? (
                <p className="field-hint" style={{ fontSize: 12, margin: 0 }}>
                  该渠道暂无可用模型。
                </p>
              ) : renderCards(list)}
            </div>
          );
        })}
      </div>
    );
  }

  return (
    <>
      {/* 不可用模型的折叠开关：默认收起（用户要"只展示可以用的"），
          但**数量要可见**——否则用户不知道有多少被藏起来了。 */}
      {hidden.length > 0 ? (
        <button
          type="button"
          onClick={() => setShowHidden((current) => !current)}
          style={{
            marginTop: 4, marginBottom: 2, padding: "3px 10px",
            fontSize: 11, borderRadius: 999, cursor: "pointer",
            border: "1px solid rgba(255,255,255,0.16)",
            background: "rgba(255,255,255,0.05)",
            color: "var(--text-muted)",
          }}
        >
          {showHidden
            ? `收起不可用的 ${hidden.length} 个`
            : `另有 ${hidden.length} 个当前不可用（点开查看原因）`}
        </button>
      ) : null}
      {renderCards(shown)}
    </>
  );
}

/** 单张卡片。抽出来是因为分组与不分组要共用同一套渲染。 */
function renderCard(
  item: {
    id?: string; title: string; badge?: string; lines?: string; tone?: string;
    toggle?: boolean; progress?: number; action?: string;
    available?: boolean; free?: boolean;
    channels?: string[]; rates?: string[];
  },
  index: number,
  onToggle?: (item: { id?: string; title: string; action?: string; toggle?: boolean }) => void,
  busyId?: string,
) {
  return (
    <div key={`${item.id ?? item.title}-${index}`} style={{
      background: "linear-gradient(180deg, rgba(255,255,255,0.06), rgba(255,255,255,0.03))",
      border: "1px solid rgba(255,255,255,0.10)",
          borderRadius: 12, padding: "14px 16px", minWidth: 0,
        }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
            {item.tone ? <StatusDot tone={item.tone} /> : null}
            <span style={{
              fontSize: 13, fontWeight: 600, overflow: "hidden",
              textOverflow: "ellipsis", whiteSpace: "nowrap",
            }}>
              {String(item.title ?? "")}
            </span>
            {item.badge ? (
              <span style={{
                marginLeft: "auto", flex: "0 0 auto",
                fontSize: 10, borderRadius: 999, padding: "2px 8px",
                background: item.tone === "ok" ? "rgba(63,191,127,0.16)" : "rgba(208,154,42,0.16)",
                border: `1px solid ${item.tone === "ok" ? "rgba(63,191,127,0.35)" : "rgba(208,154,42,0.35)"}`,
                color: item.tone === "ok" ? "#7fe0ab" : "#e5bf74",
              }}>{String(item.badge)}</span>
            ) : null}
            {/* 免费标：**不占额度**的模型要一眼看见。
                用金色而不是绿色——绿色已经表示"可用"，两者语义不同。 */}
            {item.free ? (
              <span style={{
                flex: "0 0 auto", fontSize: 10, borderRadius: 999,
                padding: "2px 8px", fontWeight: 700,
                background: "rgba(240,200,80,0.20)",
                border: "1px solid rgba(240,200,80,0.55)",
                color: "#f5d97a",
              }}>免费</span>
            ) : null}
            {/* 倍率（2026-12-01 用户要求）：`x0.15` = 消耗 0.15 倍额度。
                挑模型时这是最关键的数字之一 —— 早先只有"不可用"时才顺带提，
                可用时反而看不到。 */}
            {item.rates && item.rates.length > 0 ? (
              <span
                title="倍率：调用一次消耗多少倍额度（x0.00 即免费）"
                style={{
                  flex: "0 0 auto", fontSize: 10, borderRadius: 6,
                  padding: "2px 7px",
                  background: "rgba(120,150,255,0.14)",
                  border: "1px solid rgba(120,150,255,0.40)",
                  color: "#a8bcff",
                }}
              >{item.rates.join(" / ")}</span>
            ) : null}
            {item.toggle !== undefined ? (
              <button
                type="button"
                aria-pressed={item.toggle}
                aria-label={item.toggle ? "停用" : "启用"}
                disabled={!onToggle || busyId === (item.id ?? item.title)}
                onClick={() => onToggle?.(item)}
                style={{
                  flex: "0 0 auto", width: 30, height: 17, borderRadius: 999,
                  border: "none", padding: 0, position: "relative",
                  cursor: onToggle ? "pointer" : "default",
                  background: item.toggle ? "rgba(63,191,127,0.75)" : "rgba(255,255,255,0.18)",
                  transition: "background 120ms",
                }}
              >
                <span style={{
                  position: "absolute", top: 2, width: 13, height: 13,
                  borderRadius: 999, background: "#fff",
                  left: item.toggle ? 15 : 2,
                  transition: "left 120ms",
                }} />
              </button>
            ) : null}
          </div>
          {item.lines ? (
            <div style={{
              fontSize: 12, color: "var(--text-muted)", whiteSpace: "pre-wrap",
              lineHeight: 1.6, wordBreak: "break-word",
            }}>{String(item.lines)}</div>
          ) : null}
          {typeof item.progress === "number" ? <ProgressBar value={item.progress} /> : null}
        </div>
  );
}

/** 一排动作按钮。 */
function ActionsWidget({ items, onAction, busyAction }: {
  items: { id: string; label: string; action: string; tone?: string }[];
  onAction?: (action: string) => void;
  busyAction?: string;
}) {
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 10, marginBottom: 16 }}>
      {items.map((item) => {
        const busy = busyAction === item.action;
        const muted = item.tone === "muted";
        return (
          <button
            key={item.id}
            type="button"
            disabled={busy || !onAction}
            onClick={() => onAction?.(item.action)}
            title={item.action}
            style={{
              padding: "7px 16px", borderRadius: 9, fontSize: 13, cursor: busy ? "wait" : "pointer",
              border: "1px solid rgba(255,255,255,0.16)",
              background: muted ? "rgba(255,255,255,0.04)" : "rgba(120,150,255,0.16)",
              color: muted ? "var(--text-muted)" : "#c8d4ff",
              opacity: busy ? 0.6 : 1,
            }}
          >
            {busy ? "处理中…" : String(item.label ?? item.action)}
          </button>
        );
      })}
    </div>
  );
}

/** 等宽文本块（客户端配置那种），可一键复制。 */
function CodeWidget({ text, copy }: { text: string; copy?: boolean }) {
  return (
    <div style={{ position: "relative", marginTop: 6 }}>
      <pre style={{
        margin: 0, padding: "14px 16px", borderRadius: 12, overflowX: "auto",
        background: "rgba(0,0,0,0.35)", border: "1px solid rgba(255,255,255,0.09)",
        fontSize: 12, lineHeight: 1.6, whiteSpace: "pre-wrap", wordBreak: "break-all",
        fontFamily: "ui-monospace, Consolas, monospace", color: "#cfd6e6",
      }}>{text}</pre>
      {copy ? (
        <button
          type="button"
          onClick={() => { void navigator.clipboard?.writeText(text).catch(() => undefined); }}
          style={{
            position: "absolute", top: 10, right: 10, fontSize: 11, padding: "3px 10px",
            borderRadius: 7, cursor: "pointer",
            border: "1px solid rgba(255,255,255,0.16)",
            background: "rgba(255,255,255,0.06)", color: "var(--text-muted)",
          }}
        >
          复制
        </button>
      ) : null}
    </div>
  );
}

/** 下拉选择（2026-12-06 代理模式）：选中即把 value 交给 `onPick(action, value)`。
 *
 * 复用 `onGroupAction` 的双参数签名，避免为一个控件新增一整条 prop 链。
 * `value` 受控于后端返回的 widget.value（面板重新加载后能显示当前选择）。
 */
function SelectWidget({ widget, onPick, busy }: {
  widget: Extract<PanelWidget, { type: "select" }>;
  onPick?: (action: string, value: string) => void;
  busy?: boolean;
}) {
  const [draft, setDraft] = useState(String(widget.value ?? ""));
  const options = Array.isArray(widget.options) ? widget.options : [];
  const current = options.find((o) => o && o.value === draft);
  return (
    <div style={{ margin: "10px 0", display: "flex", flexDirection: "column", gap: 5 }}>
      {(widget.label || widget.hint) && (
        <div style={{ fontSize: 12, color: "var(--text-muted)" }}>
          {String(widget.label ?? "")}
          {widget.hint ? ` · ${String(widget.hint)}` : ""}
        </div>
      )}
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <select
          aria-label={String(widget.label ?? widget.id ?? "select")}
          value={draft}
          disabled={busy}
          onChange={(e) => {
            const value = e.target.value;
            setDraft(value);
            if (widget.action && onPick) onPick(widget.action, value);
          }}
          style={{
            padding: "5px 9px", borderRadius: 7, fontSize: 12,
            border: "1px solid rgba(255,255,255,0.18)",
            background: "rgba(255,255,255,0.06)", color: "var(--text)",
            cursor: busy ? "not-allowed" : "pointer", minWidth: 180,
          }}
        >
          {options.map((o, i) => (
            <option key={`${o?.value ?? i}`} value={String(o?.value ?? "")}>
              {String(o?.label ?? o?.value ?? "")}
            </option>
          ))}
        </select>
        {busy && <span style={{ fontSize: 11, color: "var(--text-muted)" }}>保存中…</span>}
        {!busy && current && (
          <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
            当前：{String(current.label)}
          </span>
        )}
      </div>
    </div>
  );
}

/** 单个控件的分派。未知类型降级成一行说明（后端也会拦，这里是第二道）。 */
function renderWidget(widget: PanelWidget, index: number, props: Props) {
  switch (widget.type) {
    case "stats":
      return <StatsWidget key={index} items={widget.items || []} />;
    case "list":
      return (
        <ListWidget key={index} groups={widget.groups || []} unresolved={widget.unresolved}
                    onRowAction={props.onRowAction} busyId={props.busyId}
                    onGroupAction={props.onGroupAction} />
      );
    case "cards":
      return (
        <CardsWidget key={index} items={widget.items || []}
                     groups={widget.groups} unresolved={widget.unresolved}
                     onToggle={props.onToggle} busyId={props.busyId} />
      );
    case "actions":
      return <ActionsWidget key={index} items={widget.items || []}
                            onAction={props.onAction} busyAction={props.busyAction} />;
    case "select":
      return (
        <SelectWidget key={index} widget={widget}
                      onPick={props.onGroupAction} busy={props.busyAction === widget.action} />
      );
    case "code":
      return <CodeWidget key={index} text={String(widget.text ?? "")} copy={widget.copy} />;
    case "hint":
      return (
        <p key={index} style={{
          margin: "10px 0", fontSize: 12, lineHeight: 1.6,
          color: "var(--text-muted)", ...toneStyle(widget.tone),
        }}>
          {String(widget.text ?? "")}
        </p>
      );
    case "divider":
      return (
        <hr key={index} style={{
          border: "none", borderTop: "1px solid rgba(255,255,255,0.07)", margin: "16px 0",
        }} />
      );
    default:
      return (
        <p key={index} style={{ margin: "10px 0", fontSize: 12, color: "var(--text-muted)" }}>
          （未识别的控件：{String((widget as { type?: string }).type ?? "?")}）
        </p>
      );
  }
}

export function PluginPanelView(props: Props) {
  return <div>{props.panel.widgets.map((widget, index) => renderWidget(widget, index, props))}</div>;
}

/** 多个面板 + 顶部的子页切换（对应 DSH 那种「账号池 / 网关 / 备份」）。 */
export function PluginPanelsView({
  panels, activeId, onPick, onAction, busyAction, onToggle, busyId, onRowAction,
  onGroupAction,
}: {
  panels: PluginPanel[];
  activeId: string;
  onPick: (id: string) => void;
  onAction?: (action: string) => void;
  busyAction?: string;
  onToggle?: (item: { id?: string; title: string; action?: string; toggle?: boolean }) => void;
  busyId?: string;
  onRowAction?: (item: {
    id: string; label: string; action?: string;
    actionTone?: string; actionConfirm?: string; quota?: string;
  }) => void;
  onGroupAction?: (action: string, group: string) => void;
}) {
  const active = panels.find((panel) => panel.id === activeId) ?? panels[0];
  if (!active) return null;
  return (
    /* 实体面板容器：Demiurge 背景是壁纸，没有这层底色文字会糊在画上。 */
    <div style={{
      background: "rgba(18, 18, 24, 0.72)",
      border: "1px solid rgba(255,255,255,0.10)",
      borderRadius: 16,
      padding: "20px 22px",
      backdropFilter: "blur(14px)",
      /* 内容限宽：宽屏下铺满会把每个卡里塞大把空白，信息反而更散。 */
      maxWidth: 1180,
    }}>
      {panels.length > 1 ? (
        <div style={{ display: "flex", gap: 6, marginBottom: 18, flexWrap: "wrap" }} role="tablist">
          {panels.map((panel) => {
            const on = panel.id === active.id;
            return (
              <button
                key={panel.id}
                role="tab"
                aria-selected={on}
                onClick={() => onPick(panel.id)}
                style={{
                  padding: "6px 16px", borderRadius: 9, fontSize: 13, cursor: "pointer",
                  border: on ? "1px solid rgba(120,150,255,0.5)" : "1px solid transparent",
                  background: on ? "rgba(120,150,255,0.18)" : "transparent",
                  color: on ? "#c8d4ff" : "var(--text-muted)",
                  fontWeight: on ? 600 : 400,
                }}
              >
                {panel.title}
              </button>
            );
          })}
        </div>
      ) : null}
      {/* 🔴 `onGroupAction` 必须逐层传下去（2026-12-01 用户报障
          「一键停用点了没反应，也没有按下的质感」）。

          根因就是这一行**漏了它**：`PluginPanelsView` 收到了 prop、
          `ListWidget` 也解构了它，中间这一跳却忘了往下给 ——
          于是按钮的 `disabled={!onGroupAction}` 恒为 true。

          那种按钮的欺骗性在于：`title` 仍然显示 tooltip，
          所以"看起来是好的"，只是点不动、也没有按下反馈。
          `tsc` 也不会报错（prop 是可选的）。 */}
      <PluginPanelView panel={active} onAction={onAction} busyAction={busyAction}
                       onToggle={onToggle} busyId={busyId} onRowAction={onRowAction}
                       onGroupAction={onGroupAction} />
    </div>
  );
}
