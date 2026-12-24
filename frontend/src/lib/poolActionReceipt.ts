export type PoolActionResult = {
  reason?: string;
  refreshed?: number;
  claimed?: number;
  skipped?: number;
  failed?: number;
  results?: { kind: string; ok: boolean; message: string }[];
};

export function poolActionReceipt(result: PoolActionResult, action: "refresh" | "claim"): string {
  const count = action === "refresh" ? result.refreshed : result.claimed;
  const detail = result.reason || result.results?.find((row) => !row.ok && row.message)?.message
    || result.results?.find((row) => ["already", "inactive", "unsupported", "no-refresh-token"].includes(row.kind)
      && row.message)?.message;
  if (count === undefined && result.skipped === undefined && result.failed === undefined) {
    return detail || "插件未返回操作结果";
  }
  return `${action === "refresh" ? "续期" : "领取"} ${count ?? 0} · 跳过 ${result.skipped ?? 0} · 失败 ${result.failed ?? 0}`
    + (detail ? `（${detail}）` : "");
}
