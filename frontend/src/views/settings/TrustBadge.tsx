// 三层信任徽章（2026-11-17 第④刀）：本地技能 / 技能扩展 / MCP 服务器统一展示口径。
// external_unreviewed = 外部来源未审核（Smithery 等）；其余按本地用户管理展示。
// 视觉沿用设置页 pill 徽章语言（同本地技能卡的「技能/普通知识」chip）。
export function TrustBadge({ trust, source }: { trust?: string; source?: string }) {
  const external = trust === "external_unreviewed";
  const color = external ? "#d97706" : "var(--text-muted)";
  return (
    <span
      title={source ? `来源：${source}` : undefined}
      style={{
        fontSize: 11, padding: "1px 7px", borderRadius: 999,
        border: `1px solid ${color}`, color, whiteSpace: "nowrap",
        background: external ? "rgba(245, 158, 11, 0.12)" : "transparent",
      }}
    >
      {external ? "外部 · 未审核" : "本地 · 用户管理"}
    </span>
  );
}