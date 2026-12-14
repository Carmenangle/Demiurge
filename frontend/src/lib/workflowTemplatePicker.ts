import { useCallback, useMemo, useState } from "react";
import type { Template } from "../api/workflows";

const KEY = "laf_recent_workflow_templates";
const RECENT_LIMIT = 5;

interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

export function loadRecentTemplateIds(storage: StorageLike): string[] {
  try {
    const value = JSON.parse(storage.getItem(KEY) || "[]");
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

export function nextRecentTemplateIds(current: string[], id: string): string[] {
  return [id, ...current.filter((item) => item !== id)].slice(0, RECENT_LIMIT);
}

export function filterWorkflowTemplates(templates: Template[], query: string, recentIds: string[]) {
  const normalized = query.trim().toLowerCase();
  const filtered = normalized
    ? templates.filter((template) =>
        template.name.toLowerCase().includes(normalized)
        || (template.description || "").toLowerCase().includes(normalized),
      )
    : templates;
  const filteredIds = new Set(filtered.map((template) => template.id));
  const byId = new Map(templates.map((template) => [template.id, template]));
  const recent = recentIds
    .map((id) => byId.get(id))
    .filter((template): template is Template => !!template && filteredIds.has(template.id));
  const recentSet = new Set(recent.map((template) => template.id));
  return {
    recent,
    normal: filtered.filter((template) => !recentSet.has(template.id)),
    count: filtered.length,
  };
}

// /w 对话框右上角「刷新」的可测内核：只认本次 fetch 的结果，失败保留旧列表（可重试），
// 成功才把新列表交回调用方。UI 只负责把 ok 反映成提示，不改列表真源。
// fetcher 与 commit 都注入，避免为测一个按钮去渲染整个 ChatView。
export async function templateRefreshState(
  fetcher: () => Promise<{ items: Template[] }>,
  current: Template[],
  commit: (next: Template[]) => void,
): Promise<{ ok: boolean }> {
  try {
    const result = await fetcher();
    if (!Array.isArray(result?.items)) return { ok: false };
    commit(result.items);
    return { ok: true };
  } catch {
    // 拉取失败：原样写回 current（=保留旧列表），用户可再点一次刷新
    commit(current);
    return { ok: false };
  }
}

export function useWorkflowTemplatePicker(templates: Template[], storage: StorageLike = localStorage) {
  const [query, setQuery] = useState("");
  const [recentIds, setRecentIds] = useState<string[]>(() => loadRecentTemplateIds(storage));
  const groups = useMemo(
    () => filterWorkflowTemplates(templates, query, recentIds),
    [templates, query, recentIds],
  );
  const remember = useCallback((id: string) => {
    setRecentIds((current) => {
      const next = nextRecentTemplateIds(current, id);
      try { storage.setItem(KEY, JSON.stringify(next)); } catch { /* ignore */ }
      return next;
    });
  }, [storage]);

  return { query, setQuery, remember, ...groups };
}
