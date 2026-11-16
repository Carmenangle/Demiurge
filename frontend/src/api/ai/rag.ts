// RAG 知识库与资产库（原 api/ai.ts RAG 段，2026-10-24 按资源域拆分）：
// 入库（生成/文档）+ 列表/检索/结构化搜索 + 标签与快照 + 缩略图/视觉索引/描述 + 回收站 + 仓库同步对账 + 记录删改。
import { apiPost, apiUpload } from "../client";
import { ragEmbed, ragGbc, type Embed, type GbcWire, type VlmWire } from "./wire";

// 生图完成后把这次生成的提示词/标签/图片入全局 RAG 知识库
// template_name / model_name / lora_names：生成溯源元数据（可选，2026-10-16 补；
// 不传时后端存空串 ⇒ 资产库详情的「模板/模型/LoRA」不显示）
export function indexGeneration(
  threadId: string,
  data: {
    prompt?: string; tags?: string; image_url?: string;
    template_name?: string; model_name?: string; lora_names?: string;
  },
  embed: { baseUrl: string; apiKey: string; modelName: string },
) {
  return apiPost<{ ok: boolean }>("/rag/index-generation", {
    thread_id: threadId,
    prompt: data.prompt || "",
    tags: data.tags || "",
    image_url: data.image_url || "",
    template_name: data.template_name || "",
    model_name: data.model_name || "",
    lora_names: data.lora_names || "",
    ...ragEmbed(embed),
  });
}

// 手动上传参考资料入全局 RAG 知识库
export function indexDocument(
  threadId: string,
  text: string,
  title: string,
  embed: { baseUrl: string; apiKey: string; modelName: string },
) {
  return apiPost<{ ok: boolean; chunks: number }>("/rag/index-document", {
    thread_id: threadId,
    text,
    title,
    ...ragEmbed(embed),
  });
}

// ⑤ 批量导入参考资料（从导出 JSON 恢复 / 迁移仓库）
export function importDocuments(
  threadId: string,
  docs: { text: string; title: string }[],
  embed: { baseUrl: string; apiKey: string; modelName: string },
) {
  return apiPost<{ ok: boolean; documents: number; chunks: number }>("/rag/import-documents", {
    thread_id: threadId,
    docs,
    ...ragEmbed(embed),
  });
}

export interface RagDoc {
  id: string;
  content: string;
  kind: string;       // system | document | generation
  title: string;
  locked: boolean;    // 系统指令条目，不可删改
  image_url: string;
}

// 列出「系统库 + 本仓库库」所有条目（顺带幂等播种系统指令）
export function listDocs(repoId: string, embed: Embed) {
  return apiPost<{ items: RagDoc[] }>("/rag/list", {
    repo_id: repoId,
    ...ragEmbed(embed),
  });
}

export interface Generation {
  id: string;
  repo_id?: string;
  prompt: string;
  description?: string;
  image_url: string;
  tags: string[];
  /** 工作流生成元数据：模板名、主模型、LoRA（逗号分隔）。
      ⚠ 后端两个返回分支键名不一致：默认路径给 snake（`template_name`/`lora_names` 字符串），
      keyset 分页路径给 camel（`templateName`/`loraNames` 数组）⇒ 消费侧两个都要认。 */
  template_name?: string;
  model_name?: string;
  lora_names?: string;
  templateName?: string;
  modelName?: string;
  loraNames?: string[];
  created_at?: number;   // 入库毫秒时间戳（权威排序键；历史记录可能为 0/缺失）
  /** 标签快照（版本化反推，2026-10-17）：JSON 字符串 [{id,tags,model,label,at}] + 当前版 id */
  tag_snapshots?: string;
  active_tag_snapshot?: string;
  /** M2.1/M2.2：媒体类型（image|video），视频资产按 video 渲染/播放 */
  mediaType?: "image" | "video" | "audio";
  /** P0-2：缩略图派生层 URL（.thumbs/ 长边 512）；空则回落 image_url 原图 */
  thumbUrl?: string;
  /** M2.1：派生链弱引用（视频→首帧底图槽），只读展示不级联 */
  derivedFrom?: Array<{
    media_slot_ref?: { message_id: string; slot_id: string };
    asset_id?: string;
    turn_id?: string;
    kind?: string;
  }>;
  /** P2-1：素材资产来源（上网素材「落盘即资产记录」；generation 链为空/缺失） */
  source?: string;
  sourceUrl?: string;
  sourceMeta?: {
    author?: string;
    rating?: string;
    query?: string;
    provider?: string;
    size?: number;
    downloaded_at?: string;
    /** 本地导入（source="import"）：从文件内嵌元信息提取的提示词/生成参数 */
    generation?: {
      source?: string;             // comfyui | a1111 | text | container | comfyui-workflow
      negativePrompt?: string;
      params?: Record<string, string | number>;
    };
    originalName?: string;
    byteSize?: number;
    importedAt?: number;
  };
}

/** 资产库导入：把用户拖入/选中的图片·视频落盘到作品目录并提取内嵌元信息。
 *  同名 .txt 只在本批内配对（见后端 `/rag/assets/import`）：promptSidecars＝配到图的份数，
 *  sidecarMisses＝没找到同名图的 txt 份数。
 *  导入只做复制+记录，语义索引由后端后台队列补写；`duplicate`＝同名同字节文件已存在（复用原记录）。 */
export interface ImportAssetResult {
  item: Generation;
  duplicate: boolean;
  /** 原记录在回收站，这次重导把它恢复了可见 */
  revived?: boolean;
  promptFromSidecar?: boolean;
}

/** 同名（内容不同）冲突策略：ask＝交前端弹窗；overwrite＝原位覆盖；rename＝追加 _2/_3。
 *  同名同内容的文件永远静默跳过（按 sha1 去重），不走这里；异名同字节照常导入。 */
export type ImportConflictPolicy = "ask" | "overwrite" | "rename";

export interface ImportConflict {
  name: string;
  existingName: string;
}

export function importAssets(
  repoId: string, outputDir: string, files: File[], groupId = "",
  onConflict: ImportConflictPolicy = "rename",
) {
  const form = new FormData();
  form.append("repo_id", repoId);
  form.append("output_dir", outputDir);
  // 非空 ⇒ 服务端入库即归组：客户端超时/断开也不会留下「文件在、没进组」的半状态。
  form.append("group_id", groupId);
  form.append("on_conflict", onConflict);
  for (const file of files) form.append("files", file, file.name);
  // 视频可能数百 MB：给足 30 分钟。导入不再同步等嵌入，正常一批 100 张只需秒级。
  // 2026-11-16 真机：旧链路 10 分钟上限被 138 张的批跑穿（逐张嵌入），前端超时放弃
  // 而服务端照旧写完 ⇒ 那批漏归组。配合 importBatches 的 100/批。
  return apiUpload<{
    items: ImportAssetResult[];
    errors: { name: string; error: string }[];
    promptSidecars?: number;
    sidecarMisses?: number;
    duplicates?: number;
    /** 其中原在回收站、这次被显式恢复的条数（也计入 duplicates） */
    revived?: number;
    grouped?: number;
    /** 同名不同内容、策略=ask 时**没有导入**的文件（等前端弹窗决定） */
    conflicts?: ImportConflict[];
  }>("/rag/assets/import", form, 30 * 60 * 1000);
}

/**
 * 上网素材合成仓库 id（P2-1）——与后端 `rag_store.WEB_MATERIALS_REPO_ID` 同值。
 * 素材在 `outputDir/_web_materials/` 全局共享、不属于任何真实仓库 ⇒ 资产记录统一落
 * 这个作用域；资产库（AssetsView）把它并入 repoIds 聚合展示，标签统计/语义搜索/
 * 视觉索引/WD14 反推全链路复用。⚠ 它不是真仓库，不进仓库注册表/选择器。
 */
export const WEB_MATERIALS_REPO_ID = "web-materials";

// 列出生成记录（图片+提示词+标签），供仓库详情页图片网格
export function listGenerations(
  repoId: string | string[],
  embed: Embed,
  opts: {
    limit?: number; beforeTs?: number; offset?: number; mediaType?: string;
    /** 资产库组视图（2026-11-16）：非空 ⇒ 只看该组（后端不叠仓库范围） */
    groupId?: string;
    /** 仓库文件夹视图：只列未归组的图（与文件夹角标同口径） */
    ungrouped?: boolean;
  } = {},
) {
  // P0-1 分页：limit>0 时后端按 created_at 倒序截断并回 has_more + total。
  // - beforeTs：上一页末条 created_at（keyset，新增图不打乱已有页）
  // - offset：按偏移取（2026-10-19：分页条要「共 N 页」并直达任意页；只靠游标算不出总页数）
  // - mediaType：媒体类型**下推 SQL**（此前只在前端过滤已加载项 ⇒ 聚合页翻页不取更多）
  // 三者缺省=全量（旧行为）。传数组 ⇒ 后端多仓库合并分页（资产库聚合页）。
  const multi = Array.isArray(repoId);
  return apiPost<{ items: Generation[]; has_more?: boolean; total?: number }>("/rag/generations", {
    ...(multi ? { repo_ids: repoId } : { repo_id: repoId }),
    limit: opts.limit ?? 0,
    before_ts: opts.beforeTs ?? 0,
    offset: opts.offset ?? 0,
    media_type: opts.mediaType ?? "",
    group_id: opts.groupId ?? "",
    ungrouped: opts.ungrouped === true,
    ...ragEmbed(embed),
  });
}

// ── 资产库文件夹 / 组（2026-11-16）──────────────────────────────────────
// 默认树形：仓库 → 小仓库 → 图；组是用户自建的虚拟文件夹（转移，不是复制）。
// 两种摘要同形（count + latest），文件夹卡片与组卡片共用一套渲染。

/** 文件夹/组卡片的封面与张数。latest 为空＝里面还没有可当封面的图。 */
export interface AssetFolderLatest {
  url: string;
  thumbUrl: string;
  mediaType: string;
  created_at: number;
}
export interface AssetFolderSummary {
  count: number;
  /** 已转移到组的张数（文件夹里看不到它们；0 张时用来提示「图在组里」） */
  grouped?: number;
  latest: AssetFolderLatest | null;
}
export interface AssetGroupSummary extends AssetFolderSummary {
  id: string;
  name: string;
  /** 空＝顶层组；非空＝组中组（父组 id，任意层） */
  parent_id: string;
  created_at: number;
}

/** 每仓库摘要（未归组张数 + 最新封面）。repoIds 来自前端仓库注册表（唯一真源）。 */
export function listAssetFolders(repoIds: string[]) {
  return apiPost<{ items: Record<string, AssetFolderSummary> }>("/rag/asset-folders", {
    repo_ids: repoIds,
  });
}

export function listAssetGroups() {
  return apiPost<{ items: AssetGroupSummary[] }>("/rag/asset-groups/list", {});
}

/** 新建组；parentId 非空＝建在该组内（组中组，任意层）。 */
export function createAssetGroup(name: string, parentId = "") {
  return apiPost<{ group: AssetGroupSummary }>("/rag/asset-groups/create", {
    name, parent_id: parentId,
  });
}

export function renameAssetGroup(groupId: string, name: string) {
  return apiPost<{ ok: boolean; group_id: string; name: string }>("/rag/asset-groups/rename", {
    group_id: groupId, name,
  });
}

/** 删组只删分组关系：图回到所属仓库文件夹（不删文件、不删资产记录）；子组上升到父级。 */
export function deleteAssetGroup(groupId: string) {
  return apiPost<{ ok: boolean; released: number; reparented: number }>(
    "/rag/asset-groups/delete", { group_id: groupId },
  );
}

/** 批量转移：groupId 空＝移出组（回所属仓库文件夹）。一张图只属于一个组。 */
export function moveAssetsToGroup(assetIds: string[], groupId: string) {
  return apiPost<{ ok: boolean; moved: number; group_id: string }>("/rag/asset-groups/move", {
    asset_ids: assetIds, group_id: groupId,
  });
}

export function wd14Tag(id: string, repoId: string, embed: Embed) {
  // P0-3：WD14 本地反推打标（合并进 tags，不动原有）；模型未安装时后端 503 附下载指引
  return apiPost<{ ok: boolean; added: string[]; total: number }>("/rag/wd14-tag", {
    id,
    repo_id: repoId,
    ...ragEmbed(embed),
  });
}

// 可插拔打标器：列出可用模型（内置 WD14 家族 + 丢在 models/taggers/ 下的自定义）
export type TaggerInfo = { id: string; name: string; family: string; available: boolean; source: string };
export function listTaggers() {
  return apiPost<{ items: TaggerInfo[]; default: string }>("/rag/taggers", {});
}

// 按指定打标器反推（model 空＝默认）。结果已合并落库。
export function tagGeneration(model: string, id: string, repoId: string, embed: Embed) {
  return apiPost<{ ok: boolean; model: string; snapshot_id: string; tags: string[]; total: number }>(
    "/rag/tag", {
      id,
      repo_id: repoId,
      model,
      ...ragEmbed(embed),
    },
  );
}

// GBC 场景图（2026-11-06）：WD14 出标签，GBC 产出实体/关系图。
// 跑一次要几分钟（外部引擎 + SAM-3），所以图存在后端，详情面板按 id 取。
// 2026-11-07：MOSS 交付形/草稿形与归一化 Layout 不再交付，官方布局 JSON 是唯一出口。
export interface GbcMossItem { label: string; caption: string; bbox: number[]; name?: string }
export interface GbcMoss {
  summary: { canvas: string; caption: string };
  items: GbcMossItem[];
  bbox_coord_space: string;
  bbox_format: string;
  width?: number;
  height?: number;
}
export interface GbcOutline {
  entities: { name: string; caption: string }[];
  relations: string[];
  elapsed_s: number;
  moss_items: number;
}
export interface GbcTagResult {
  ok: boolean; model: string; snapshot_id: string; tags: string[]; total: number;
  outline: GbcOutline;
  elapsed_s: number; warning: string;
}
export function gbcTagAsset(
  id: string, repoId: string, gbc: GbcWire,
  vlm: { baseUrl: string; apiKey: string; modelName: string; proxyUrl?: string }, embed: Embed,
  /** 出标签的本地打标器（spec id 或家族名 `wd14` / `pixai`；空＝后端默认 WD14） */
  tagger = "",
) {
  // 种子描述由后端用本地打标器标签生成（物体/服装/配饰只认标签），前端不再传
  return apiPost<GbcTagResult>("/rag/gbc-tag", {
    id, repo_id: repoId, tagger, ...ragGbc(gbc, vlm), ...ragEmbed(embed),
  });
}
export interface SavedGbc {
  ok: boolean;
  /** 官方完整布局（style/cast/逐项描述；没生成过时后端回空对象） */
  moss_layout?: Partial<MossLayoutPayload>;
  outline?: GbcOutline;
  engine?: Record<string, unknown>;
  created_at?: number;
}
export function getGbcGraph(id: string) {
  return apiPost<SavedGbc>("/rag/gbc-graph", { id });
}

// MOSS 官方完整布局（2026-11-07）：视觉模型写 style / caption / lighting / 角色卡 /
// 逐项描述，实体名与 bbox 用 GBC 已存的那份。style 与角色卡按官方格式折进
// summary.caption（官方没有独立字段），角色卡再前置到对应 character 项。
export interface MossLayoutParts {
  style: string;
  caption: string;
  lighting: string;
  cast: { name: string; card: string }[];
  items: { name: string; caption: string }[];
}
export interface MossLayoutPayload {
  layout: GbcMoss;
  parts: MossLayoutParts;
  model?: string;
  elapsed_s?: number;
}
export interface MossLayoutResult extends MossLayoutPayload { ok: boolean }
export function generateMossLayout(
  id: string, vlm: { baseUrl: string; apiKey: string; modelName: string; proxyUrl?: string },
) {
  return apiPost<MossLayoutResult>("/rag/moss-layout", {
    id,
    vlm_base_url: vlm.baseUrl || "",
    vlm_api_key: vlm.apiKey || "",
    vlm_model: vlm.modelName || "",
    vlm_proxy: vlm.proxyUrl || "",
  });
}

// 标签快照（版本化）：每次反推存一版，可切换/删除
export type TagSnapshot = { id: string; tags: string[]; model: string; label: string; at: number };
export function listTagSnapshots(id: string, repoId: string, embed: Embed) {
  return apiPost<{ snapshots: TagSnapshot[]; active: string }>("/rag/tag-snapshots", {
    id, repo_id: repoId, ...ragEmbed(embed),
  });
}
export function activateTagSnapshot(id: string, repoId: string, snapshotId: string, embed: Embed) {
  return apiPost<{ ok: boolean }>("/rag/tag-snapshot/activate", {
    id, repo_id: repoId, snapshot_id: snapshotId, ...ragEmbed(embed),
  });
}
export function deleteTagSnapshot(id: string, repoId: string, snapshotId: string, embed: Embed) {
  return apiPost<{ ok: boolean }>("/rag/tag-snapshot/delete", {
    id, repo_id: repoId, snapshot_id: snapshotId, ...ragEmbed(embed),
  });
}

export function generateThumbs(repoIds: string | string[], embed: Embed) {
  // P0-2：为仓库历史资产补生成缩略图（.thumbs/ 派生层），返回 generated/skipped。
  // 2026-10-18：支持多仓库一次跑（repo_ids）⇒ 后端聚合成一个后台任务总进度。
  return apiPost<{ generated: number; skipped: number; job_id: string }>("/rag/generate-thumbs", {
    repo_ids: Array.isArray(repoIds) ? repoIds : [repoIds],
    ...ragEmbed(embed),
  });
}

export function searchGenerations(
  repoIds: string[], query: string, embed: Embed, k = 64, outputDir = "",
) {
  return apiPost<{ items: Generation[] }>("/rag/search-generations", {
    repo_ids: repoIds, query, k, output_dir: outputDir, ...ragEmbed(embed),
  });
}

export type VisualPreferenceReason =
  "character" | "action" | "composition" | "lighting" | "color" | "quality" | "other";

export function recordVisualPreference(
  outputDir: string, repoId: string, winnerId: string, loserId: string,
  reason: VisualPreferenceReason,
) {
  return apiPost<{ ok: boolean; winner_score: number; loser_score: number }>(
    "/rag/visual-preference",
    { output_dir: outputDir, repo_id: repoId, winner_id: winnerId, loser_id: loserId, reason },
  );
}

export function describeFromTags(id: string, repoId: string, embed: Embed) {
  // 已有标签 → TIPO 本地生成自然语描述（第 130 刀）；不重新打标、不花云端钱
  return apiPost<{
    ok: boolean; description: string; source: string; tags: number; model: string;
  }>("/rag/describe-from-tags", { id, repo_id: repoId, ...ragEmbed(embed) });
}

export function setGenerationDescription(
  id: string, repoId: string, description: string, embed: Embed,
) {
  return apiPost<{ ok: boolean }>("/rag/set-generation-description", {
    id, repo_id: repoId, description, ...ragEmbed(embed),
  });
}

export function indexVisualGenerations(
  repoIds: string | string[], embed: Embed, opts: { groupId?: string } = {},
) {
  // 2026-10-18：支持多仓库一次跑（repo_ids），后端登记为一个后台任务、面板显示 1/157 进度
  // groupId 非空 ⇒ 作用区间收到当前组 + 全部子组（组可跨仓库，后端按组成员反查仓库）
  return apiPost<{ ok: boolean; indexed: number; skipped: number; job_id: string }>(
    "/rag/index-visual-generations", {
      repo_ids: Array.isArray(repoIds) ? repoIds : [repoIds],
      group_id: opts.groupId ?? "",
      ...ragEmbed(embed),
    },
  );
}

export function describeMissingAssets(
  repoIds: string[], vlm: VlmWire, embed: Embed, hint = "",
  opts: { groupId?: string } = {},
) {
  // 2026-10-18：批量补视觉描述搬到后端做后台任务——原浏览器端实现只覆盖「已加载条目」、
  // 切页/刷新即断、且没有持久化进度。这里一次传全部 repo_ids ⇒ 面板显示 1/318 进度条。
  // groupId 非空 ⇒ 作用区间收到当前组 + 全部子组（用户定案：维护跟着所在组走）。
  return apiPost<{ ok: boolean; job_id: string; total: number }>("/rag/describe-missing", {
    repo_ids: repoIds, group_id: opts.groupId ?? "", vlm, hint, ...ragEmbed(embed),
  });
}

// 清理僵尸记录：指向本机留存图但磁盘文件已不存在的条目（手动删文件留下的裂图）。返回删除条数。
export function pruneGenerations(repoId: string, embed: Embed) {
  return apiPost<{ ok: boolean; removed: number }>("/rag/prune-generations", {
    repo_id: repoId,
    ...ragEmbed(embed),
  });
}

/** 孤儿仓库清理（2026-10-18）：把「有记录但不在注册表、也非合成 repo」的仓库也纳入 prune，
 *  只删磁盘文件已缺失的裂图记录。返回孤儿仓库列表与清理条数。 */
export function pruneOrphanRepos(embed: Embed) {
  return apiPost<{ orphan_repos: string[]; removed: number; per_repo: Record<string, number> }>(
    "/rag/prune-orphan-repos", { ...ragEmbed(embed) },
  );
}

// ===== 仓库同步（P3 ⑤，2026-10-18）：对账「注册表/磁盘/索引」三方 =====
export interface RepoSyncRepo {
  repo_id: string; name: string; folder_exists: boolean;
  disk: number; indexed: number; unindexed: string[]; missing: string[];
}
export interface RepoSyncReport {
  repos: RepoSyncRepo[]; orphan_index_repos: string[];
  total_unindexed: number; total_missing: number;
}

/** 同步体检（只读）：报告漂移，不改数据。 */
export function repoSyncReport(outputDir: string, embed: Embed) {
  return apiPost<RepoSyncReport>("/rag/repo-sync-report", {
    output_dir: outputDir, ...ragEmbed(embed),
  });
}

/** 同步修复（保守）：补录未入库文件 + 清理裂图/孤儿。 */
export function repoSyncFix(outputDir: string, embed: Embed) {
  return apiPost<{ indexed: number; pruned: number }>("/rag/repo-sync-fix", {
    output_dir: outputDir, ...ragEmbed(embed),
  });
}

// ===== P1-3 结构化搜索（FTS5 + asset_tags）＋ P1-2 回收站（2026-10-18） =====

/** 结构化搜索：tag 精确 AND + 自由文本（FTS5，中文子串 LIKE 兜底）。语义搜索另走 searchGenerations。 */
export function searchAssets(
  repoIds: string[],
  embed: Embed,
  opts: {
    q?: string; tags?: string[]; mediaType?: string; limit?: number; beforeTs?: number;
    /** 组视图内搜索（2026-11-16）：不叠仓库范围，结果不得漏到组外 */
    groupId?: string;
    ungrouped?: boolean;
  } = {},
) {
  return apiPost<{ items: Generation[]; has_more?: boolean }>("/rag/search-assets", {
    repo_ids: repoIds,
    q: opts.q ?? "",
    tags: opts.tags ?? [],
    media_type: opts.mediaType ?? "",
    limit: opts.limit ?? 0,
    before_ts: opts.beforeTs ?? 0,
    group_id: opts.groupId ?? "",
    ungrouped: opts.ungrouped === true,
    ...ragEmbed(embed),
  });
}

/** 回收站列表（软删除记录，按删除时间倒序）。 */
export function listTrash(repoIds: string[], embed: Embed) {
  return apiPost<{ items: Generation[] }>("/rag/assets/trash", {
    repo_ids: repoIds,
    ...ragEmbed(embed),
  });
}

/** 从回收站恢复（后端先重建向量成功再清 deleted_at）。 */
export function restoreAsset(id: string, repoId: string, embed: Embed) {
  return apiPost<{ ok: boolean; id?: string; already?: boolean }>("/rag/assets/restore", {
    id, repo_id: repoId, ...ragEmbed(embed),
  });
}

/** 彻底删除（只允许回收站内记录）。 */
export function purgeAsset(id: string, repoId: string, embed: Embed) {
  return apiPost<{ ok: boolean }>("/rag/assets/purge", {
    id, repo_id: repoId, ...ragEmbed(embed),
  });
}

/**
 * 两段式反推落库（2026-10-18）：第一段 tag 行 → 新标签快照；第二段描述 → 资产描述。
 * 视觉推理由前端发起（对话模型），后端只解析+落库（切分规则单一真源）。
 */
export function tagFromText(
  id: string,
  repoId: string,
  embed: Embed,
  text: string,
  opts: { model?: string; label?: string; saveDescription?: boolean } = {},
) {
  return apiPost<{
    ok: boolean; snapshot_id: string; tags: string[]; total: number;
    description: string; saved_description: boolean;
  }>("/rag/tag-text", {
    id,
    repo_id: repoId,
    text,
    model: opts.model ?? "",
    label: opts.label ?? "",
    save_description: opts.saveDescription ?? true,
    ...ragEmbed(embed),
  });
}

/** 清空回收站（repoIds 给范围；空数组＝全部仓库）。 */
export function clearTrash(repoIds: string[], embed: Embed) {
  return apiPost<{ removed: number }>("/rag/assets/trash-clear", {
    repo_ids: repoIds,
    ...ragEmbed(embed),
  });
}

// 聚合仓库集合的标签→图片数量（按量降序），供加标签/搜索的输入补全
export interface TagStat { tag: string; count: number; }
export function tagStats(repoIds: string[], embed: Embed) {
  return apiPost<{ items: TagStat[] }>("/rag/tag-stats", {
    repo_ids: repoIds,
    ...ragEmbed(embed),
  });
}

// 覆盖某资产条目的标签（手动增删 / AI 打标落库）
export function setTags(id: string, repoId: string, tags: string[], embed: Embed) {
  return apiPost<{ ok: boolean }>("/rag/set-tags", {
    id, repo_id: repoId, tags,
    ...ragEmbed(embed),
  });
}

// 删除单条（系统条目后端会拒绝）
export function deleteDoc(id: string, repoId: string, embed: Embed, removeFile = false) {
  return apiPost<{ ok: boolean }>("/rag/delete", {
    id, repo_id: repoId, remove_file: removeFile,
    ...ragEmbed(embed),
  });
}

// 编辑单条（系统条目后端会拒绝）
export function updateDoc(id: string, text: string, title: string, repoId: string, embed: Embed) {
  return apiPost<{ ok: boolean }>("/rag/update", {
    id, text, title, repo_id: repoId,
    ...ragEmbed(embed),
  });
}
