import { useEffect, useState } from "react";
import {
  listAgentKnowledge, readAgentKnowledge, getKnowledgeConfig, saveKnowledgeConfig,
  type KnowledgeDoc, type KnowledgeDocContent, type KnowledgeConfig,
} from "../api/agents";

/** 注入模式配置的归一（后端字段缺省/乱值一律落回合法形态；纯函数）。 */
export function normalizeKnowledgeConfig(c: Partial<KnowledgeConfig> | null | undefined): KnowledgeConfig {
  return {
    mode: c?.mode === "always" ? "always" : "smart",
    always_docs: Array.isArray(c?.always_docs) ? [...(c as KnowledgeConfig).always_docs] : [],
  };
}

/**
 * 本地技能（data/agent_knowledge/*.md）管理面的数据编排（2026-11-18 从
 * LocalSkillsSection 组件抽进 lib——合同：状态与编排在 lib，组件只展示）。
 * 存储属主是 .md 文件，卡只读；注入模式与常驻名单走 /agents/knowledge/config。
 */
export function useLocalSkillsConfig() {
  const [knowledge, setKnowledge] = useState<KnowledgeDoc[]>([]);
  const [knowledgeDoc, setKnowledgeDoc] = useState<KnowledgeDocContent | null>(null);
  const [kcfg, setKcfg] = useState<KnowledgeConfig>({ mode: "smart", always_docs: [] });
  const [kcfgSaving, setKcfgSaving] = useState(false);
  const [kcfgError, setKcfgError] = useState("");

  useEffect(() => {
    listAgentKnowledge()
      .then((list) => setKnowledge([...list].sort((a, b) => b.mtime - a.mtime)))
      .catch(() => {});
    getKnowledgeConfig()
      .then((c) => setKcfg(normalizeKnowledgeConfig(c)))
      .catch(() => {});
  }, []);

  const applyKcfg = (next: KnowledgeConfig) => {
    setKcfgSaving(true);
    setKcfgError("");
    saveKnowledgeConfig(next)
      .then((r) => setKcfg(normalizeKnowledgeConfig(r)))
      .catch((e: unknown) => setKcfgError(e instanceof Error ? e.message : String(e)))
      .finally(() => setKcfgSaving(false));
  };
  const setMode = (mode: "smart" | "always") => applyKcfg({ ...kcfg, mode });
  const toggleAlwaysDoc = (name: string, pinned: boolean) => {
    const set = new Set(kcfg.always_docs);
    if (pinned) set.add(name); else set.delete(name);
    applyKcfg({ ...kcfg, always_docs: [...set] });
  };
  const openKnowledge = async (name: string) => {
    try {
      const doc = await readAgentKnowledge(name);
      setKnowledgeDoc(doc);
    } catch { /* 读取失败：保持关闭 */ }
  };
  const closeKnowledge = () => setKnowledgeDoc(null);

  return {
    knowledge, knowledgeDoc, kcfg, kcfgSaving, kcfgError,
    setMode, toggleAlwaysDoc, openKnowledge, closeKnowledge,
  };
}
