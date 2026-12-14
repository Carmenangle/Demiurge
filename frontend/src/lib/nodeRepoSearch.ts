import { useState } from "react";
import { searchNodeRepos, type RepoCandidate } from "../api/nodeManager";

/**
 * 联网仓库候选的前端纯逻辑属主（2026-11-18 审计 P1-5/P2-2 收口）：
 * ① `safeGitUrl` 渲染前复检——候选/市场条目的 `<a href>` 不再单点依赖后端
 *    `normalize_repo_url`（后端仍是执行属主，这里是不合格即降级纯文本的第二道闸，
 *    `javascript:`/`data:` 直达 href 的面被关死；白名单镜像后端 `node_update.GIT_HOSTS`，
 *    改动须两侧同步）；② `useRepoSearch` 把搜索编排从 MarketTab 组件抽进 lib（合同：
 *    状态与纯逻辑不留在组件）。
 */

// 与后端 node_update.GIT_HOSTS 同口径的镜像（后端为准；前端只做渲染降级判定）。
const GIT_HOSTS = new Set(["github.com", "gitlab.com", "bitbucket.org"]);

export function safeGitUrl(url: string): string {
  const s = (url || "").trim();
  try {
    const u = new URL(s);
    if (u.protocol !== "https:" || u.username || u.password || u.port) return "";
    const host = u.hostname.toLowerCase().replace(/^www\./, "");
    if (!GIT_HOSTS.has(host)) return "";
    return `https://${host}${u.pathname.replace(/\/+$/, "")}`;
  } catch {
    return "";
  }
}

export interface RepoSearchState {
  hits: RepoCandidate[] | null;   // null=还没搜过
  busy: boolean;
  error: string;
  run: () => Promise<void>;
  reset: () => void;
}

export function useRepoSearch(term: string, proxy: string): RepoSearchState {
  const [hits, setHits] = useState<RepoCandidate[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async () => {
    const t = term.trim();
    if (!t || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await searchNodeRepos(t, proxy);
      // 后端已按白名单归一；前端复检兜底（safeGitUrl 不合格的候选直接丢弃）
      setHits((r.candidates || []).filter((c) => safeGitUrl(c.url) !== ""));
    } catch (e) {
      setHits(null);
      setError(`联网搜索失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  };

  const reset = () => {
    setHits(null);
    setError("");
  };

  return { hits, busy, error, run, reset };
}
