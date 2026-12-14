// useHomeRecentAssets.ts — 首页「资产管理 / 最近新增」摘要数据源（2026-11-17）。
// 口径与资产库聚合页一致：useRepos 全量仓库 id（真实大仓库+作品），后端 created_at 倒序
// 合并分页取前 10；回收站（deleted）由后端排除，home 草稿与 web-materials 不在仓库表，
// 自然不进查询。禁止在前端扫描磁盘或按生成时间过滤作品——作品排序归 repoPresentation。
// 来源标签（2026-11-18）：归组资产组优先（后端 attach_group_paths 附 group_path），
// 未归组回落「父仓库 · 作品」。点击资产卡深链资产库对应组/作品界面并打开详情弹窗。
// 刷新触发：生成入库派发 `laf-generation-saved` ⇒ 600ms 防抖刷新；导入没有前端事件，
// 沿用 AssetsView 的窗口 focus 补拉。不加轮询。
// 过期响应丢弃：序列号比对，旧请求晚返回不覆盖新结果（验收项）。
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { listGenerations, type Generation } from "../api/ai/rag";
import { resolvedEmbedModel, type Settings } from "../stores/settings";
import { type Repo } from "../stores/repos";

export const HOME_RECENT_ASSET_LIMIT = 10;
export const RECENT_ASSETS_REFRESH_DEBOUNCE_MS = 600;

export interface HomeRecentAsset {
  gen: Generation;
  /** 来源标签：归组＝组路径「父组 · 组」（组优先，2026-11-18）；未归组＝直属仓库名 / 「父仓库 · 作品」 */
  sourceLabel: string;
}

export interface HomeRecentAssetsState {
  status: "loading" | "ready" | "error";
  items: HomeRecentAsset[];
  /** 错误态「重试」按钮用；事件触发的后台刷新走内部防抖，不经这里 */
  reload: () => void;
}

// 来源标签（2026-11-18 用户定案）：归组资产**组优先**——用户按组组织素材，图片虽落在
// 某仓库/作品文件夹，首页该认组（如「炼丹素材 · 厚涂精致」）；未归组才回落仓库·作品。
function sourceLabelOf(repoMap: Map<string, Repo>, gen: Generation): string {
  if (gen.group_path && gen.group_path.length > 0) return gen.group_path.join(" · ");
  if (!gen.repo_id) return "";
  const repo = repoMap.get(gen.repo_id);
  if (!repo) return "未知仓库";
  const parent = repo.parentId ? repoMap.get(repo.parentId) : undefined;
  return parent ? `${parent.name} · ${repo.name}` : repo.name;
}

export function useHomeRecentAssets(
  repos: readonly Repo[],
  settings: Settings,
  enabled: boolean,
): HomeRecentAssetsState {
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [items, setItems] = useState<HomeRecentAsset[]>([]);
  const seqRef = useRef(0);
  const debounceRef = useRef(0);
  const unmountedRef = useRef(false);

  // embed 是派生对象：内联构造会每次渲染换引用，effect 跟着重拉并闪骨架（与 AssetsView 同坑）
  const embed = useMemo(() => resolvedEmbedModel(settings), [settings]);
  const repoIds = useMemo(() => repos.map((r) => r.id), [repos]);

  const refresh = useCallback((background: boolean) => {
    if (!enabled || repoIds.length === 0) return;
    const seq = ++seqRef.current;
    if (!background) setStatus("loading");
    listGenerations(repoIds, embed, { limit: HOME_RECENT_ASSET_LIMIT })
      .then((r) => {
        if (unmountedRef.current || seq !== seqRef.current) return;
        const repoMap = new Map(repos.map((repo) => [repo.id, repo] as const));
        setItems((r.items || []).map((gen) => ({
          gen,
          sourceLabel: sourceLabelOf(repoMap, gen),
        })));
        setStatus("ready");
      })
      .catch(() => {
        if (unmountedRef.current || seq !== seqRef.current) return;
        // 后台刷新失败保留旧摘要（与资产库摘要失败不整页报错同哲学）；首载/重试失败才进错误态
        setStatus((prev) => (prev === "loading" ? "error" : prev));
      });
  }, [enabled, repoIds, embed, repos]);

  // 首载与仓库表/settings 变化重载；序列号保证慢响应不覆盖新结果
  useEffect(() => {
    unmountedRef.current = false;
    refresh(false);
    return () => { unmountedRef.current = true; };
  }, [refresh]);

  const scheduleRefresh = useCallback(() => {
    window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => refresh(true), RECENT_ASSETS_REFRESH_DEBOUNCE_MS);
  }, [refresh]);

  useEffect(() => {
    if (!enabled) return;
    const onSaved = () => scheduleRefresh();
    const onFocus = () => scheduleRefresh();
    window.addEventListener("laf-generation-saved", onSaved);
    window.addEventListener("focus", onFocus);
    return () => {
      window.clearTimeout(debounceRef.current);
      window.removeEventListener("laf-generation-saved", onSaved);
      window.removeEventListener("focus", onFocus);
    };
  }, [enabled, scheduleRefresh]);

  const reload = useCallback(() => refresh(false), [refresh]);
  return { status, items, reload };
}
