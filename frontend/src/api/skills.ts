import { apiGet, apiPost } from "./client";

// 技能扩展：纯提示词技能注入对话；带契约（whenToUse/tools）的技能另进
// 智能编造按需装载目录（skill.load），tools 绑定随装载解锁（审批合同不变）。
export interface Skill {
  id: string;
  name: string;
  enabled: boolean;
  prompt_fragment: string;
  whenToUse?: string;          // 触发场景（契约技能才进 fabric 目录）
  tools?: string[];            // 绑定的能力 op 名（含 mcp.<服务器id>.<工具名>）
  depends_servers?: string[];  // Smithery 依赖的服务器 qualifiedName（重新绑定用）
  source?: string;
  trust?: string;              // user_managed | external_unreviewed
}

export function listSkills() {
  return apiGet<Skill[]>("/skills");
}

export function saveSkills(skills: Skill[]) {
  return apiPost<Skill[]>("/skills", skills);
}

// ===== Smithery 技能市场 =====
export interface SmitherySkill {
  namespace: string;
  slug: string;
  displayName: string;
  description: string;
  categories?: string[];
  verified?: boolean;
  totalActivations?: number;
  servers?: unknown[];
}

export function searchSmitherySkills(q: string, page = 1, pageSize = 20) {
  return apiGet<{ ok: boolean; skills: SmitherySkill[]; pagination: object; error: string }>(
    `/skills/smithery/search?q=${encodeURIComponent(q)}&page=${page}&page_size=${pageSize}`,
  );
}

// 一键添加：取 prompt 存为本地技能，并真实绑定依赖的 MCP 服务器（只添加不启用）。
export interface SmitheryAddResult {
  ok: boolean;
  skills: Skill[];
  dependsServers: string[];
  addedServers: { id: string; name: string; enabled: boolean; created: boolean }[];
  boundTools: string[];
  bindErrors: string[];
  error: string;
}

export function addSmitherySkill(namespace: string, slug: string, display_name = "") {
  return apiPost<SmitheryAddResult>("/skills/smithery/add", { namespace, slug, display_name });
}

// 重新绑定：按技能的 depends_servers 重新探测并补齐 tools（服务器启用后补齐绑定用）
export function rebindSkill(skill_id: string) {
  return apiPost<{ ok: boolean; skills: Skill[]; boundTools: string[]; bindErrors: string[]; error: string }>(
    "/skills/rebind", { skill_id },
  );
}