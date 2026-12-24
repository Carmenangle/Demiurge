// api/ai 门面与拆分形态锁（2026-10-24 按资源域拆分）。
// 真实失败路径：拆分后域模块漏导出 / 门面漏 re-export / 域模块反向依赖视图层——
// 消费方（41 个文件）在编译期或运行期才炸。这里三层锁：
// ① 源码扫描：域模块 export 符号全集 ≡ 预期清单（漏一个即红，含 type/interface）；
// ② 门面形态：ai.ts 已删除、index.ts 纯 re-export（无函数体）、域清单与 re-export 一一对应；
// ③ 分层：域模块禁止 import views/components（api 层不得反向依赖视图层）。
// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync, statSync } from "node:fs";
import { describe, expect, it } from "vitest";
import * as facade from "./ai";

const AI_DIR = new URL("./ai/", import.meta.url);
const readAi = (rel: string) => readFileSync(new URL(rel, AI_DIR), "utf8");

/** 预期符号全集（按域分组；与各域模块 export 一一对应，新增域/符号必须同步登记）。 */
const EXPECTED: Record<string, string[]> = {
  "wire.ts": [
    "POLL_TIMEOUT_MS", "Embed", "Chat", "ChatCfg", "VlmWire", "GbcWire",
    "chatBody", "ragEmbed", "ragGbc", "sseEmbed",
  ],
  "attachments.ts": ["FileAttachmentMeta", "uploadAttachment", "attachmentUrl"],
  "prompts.ts": [
    "GenPromptResult", "genPrompt", "describeImage", "translateText", "DescribeResult",
    "describeWorkflow", "polishDescription", "genProfilePrompt", "FramePromptItem",
    "genFramePrompts", "getProfilePromptDefaults", "PortraitPromptResult", "genPortraitPrompt",
    "extractKeywords",
  ],
  "workflowPorts.ts": [
    "PortOp", "PortsPlan", "workflowPorts",
    // 2026-11-29 后台编排：切页面不再中断
    "startWorkflowPortsTask", "WorkflowPortsTask", "fetchWorkflowPortsTask",
    // 2026-11-29 补：编排也要进后台活动面板
    "RunningWorkflowPlan", "fetchRunningWorkflowPlans",
  ],
  "inspiration.ts": ["Inspiration", "fetchInspiration", "selectInspiration", "proxyImageUrl"],
  "chatSession.ts": [
    "ChatTurn", "MemorySealResult", "sealMemory", "fetchHistory", "clearCache",
    "compactHistory", "saveSnapshot", "fetchSnapshot", "editMessageRemote", "chatAppend",
    "exportSnapshot", "importSnapshot",
    "ChatArchiveEntry", "fetchChatArchives", "restoreChatArchive", "deleteChatArchive",
  ],
  "agent.ts": [
    "multiAgent", "chatInitiative", "ChatInitiativeResult", "chatInitiativeScan",
    "ChatInitiativeScanItem", "ChatInitiativeScanResult",
    "chatFollowup", "ChatFollowupResult", "chatReaction", "ChatReactionResult", "markChatRead", "fetchChatReadState", "regenerateImage",
    "generateVideo",
    "fetchAgentRunning", "cancelAgent", "fetchRunningChatThreads",
    "CharacterRosterMember", "CharacterRosterCandidate", "CharacterRosterResult",
    "CharacterRosterRequest", "fetchCharacterRoster",
  ],
  "agentInvocation.ts": ["AgentInvocation", "ReadOnlyAgentInvocation", "agentInvocationBody", "resolveOutputLangWire"],
  "chatQueue.ts": [
    "ChatQueueStatus", "ChatQueueTask", "enqueueChatQueueTask", "listChatQueueTasks",
    "cancelChatQueueTask",
  ],
  "illustrationTelemetry.ts": [
    "reportIllustrationFailure", "claimIllustrationSubmission", "reportIllustrationStage",
    "reportIllustrationSubmission", "reportAudioSubmission", "ensureAudioSlot",
  ],
  "build.ts": [
    "syncNodes", "SyncProgress", "syncProgress", "nodeStats", "NodePackItem", "NodePackDetail",
    "listNodePacks", "getNodePack", "updateNodePackContent", "BuildResult", "BuildTurn",
    "buildWorkflow", "buildModule", "buildDirect", "buildPlan", "saveWorkflow", "Skeleton",
    "listSkeletons", "skeletonGraph", "BuildSessionMeta", "BuildSessionFull", "listBuildSessions",
    "getBuildSession", "saveBuildSession", "deleteBuildSession", "WorkflowBuildTaskStatus",
    "WorkflowBuildTask", "enqueueWorkflowBuildTask", "listWorkflowBuildTasks",
    "cancelWorkflowBuildTask",
  ],
  "rag.ts": [
    "indexGeneration", "indexDocument", "importDocuments", "ImportAssetResult", "ImportConflict",
    "ImportConflictPolicy", "importAssets",
    "RagDoc", "listDocs", "Generation",
    "WEB_MATERIALS_REPO_ID", "listGenerations", "wd14Tag", "TaggerInfo", "listTaggers",
    "tagGeneration", "TagSnapshot", "listTagSnapshots", "activateTagSnapshot", "deleteTagSnapshot",
    "tagPreflight",
    // 2026-11-18 字段版本快照（提示词/视觉描述/GBC 场景图，与标签快照同构）
    "FieldSnapshotValue", "FieldSnapshot", "FieldVersionState", "AssetSnapshots",
    "FieldSnapshotFieldName", "listAssetSnapshots", "FieldSnapshotResult",
    "activateFieldSnapshot", "deleteFieldSnapshot",
    "generateThumbs", "searchGenerations", "VisualPreferenceReason", "recordVisualPreference",
    "setGenerationDescription", "describeFromTags", "indexVisualGenerations", "describeMissingAssets",
    // 2026-11-19 维护「补语义索引」：只唤醒文本向量补齐（与 indexVisualGenerations 是两条链）
    "reindexAssets",
    "pruneGenerations", "pruneOrphanRepos", "repairMediaPaths", "RepoSyncRepo", "RepoSyncReport", "repoSyncReport",
    "repoSyncFix", "searchAssets", "listTrash", "restoreAsset", "purgeAsset", "tagFromText",
    "clearTrash", "TagStat", "tagStats", "setTags", "deleteDoc", "updateDoc",
    "GbcMossItem", "GbcMoss", "GbcOutline", "GbcTagResult", "SavedGbc",
    "gbcTagAsset", "getGbcGraph",
    "MossLayoutParts", "MossLayoutPayload", "MossLayoutResult", "generateMossLayout",
    // 2026-11-18 并发容量探测（批量打标的并发上限唯一真源）
    "VlmCapacity", "vlmCapacity",
    // 2026-11-16 资产库文件夹与组（§D/05 3.13）
    "AssetFolderLatest", "AssetFolderSummary", "AssetGroupSummary", "listAssetFolders",
    "listAssetGroups", "createAssetGroup", "renameAssetGroup", "deleteAssetGroup",
    "moveAssetsToGroup",
  ],
  "webMaterials.ts": [
    "WebMaterial", "listWebMaterials", "WebMaterialSearchItem", "searchWebMaterials", "PixivUser",
    "pixivFollowing", "pixivPages", "favoriteWebMaterial", "marketImageProxyUrl",
    "saveWebMaterial", "saveWebSeries", "deleteWebMaterial", "openWebMaterialFolder", "InspirationCardImage",
    "InspirationCardAsset", "saveInspirationCard", "listInspirationCards", "getInspirationCard",
    "updateInspirationCard", "deleteInspirationCard", "ReferenceImage", "listReferenceImages",
    "ensureWebMaterialIndex",
  ],
  "support.ts": ["supportStream"],
};

/** 从模块源码提取 export 符号名（type/interface/const/function/async function/let）。 */
function exportedSymbols(src: string): string[] {
  const names: string[] = [];
  const re = /export\s+(?:async\s+)?(?:type|interface|const|function|let)\s+([A-Za-z_$][\w$]*)/g;
  for (const m of src.matchAll(re)) names.push(m[1]);
  return names;
}

describe("api/ai 拆分形态锁", () => {
  it("旧单文件已删除，目录门面在位", () => {
    expect(() => statSync(new URL("./ai.ts", import.meta.url))).toThrow();  // 相对本文件＝src/api/ai.ts
    expect(statSync(AI_DIR).isDirectory()).toBe(true);
  });

  it("域模块 export 符号全集 ≡ 预期清单（漏导出/误删/私化即红）", () => {
    for (const [file, expected] of Object.entries(EXPECTED)) {
      const src = readAi(file);
      expect(exportedSymbols(src).sort(), file).toEqual([...expected].sort());
    }
  });

  it("门面是纯 re-export：逐域 export *，无函数体/常量定义", () => {
    const src = readAi("index.ts");
    const reexports = [...src.matchAll(/export \* from "\.\/([\w]+)";/g)].map((m) => `${m[1]}.ts`);
    expect(reexports.sort()).toEqual(Object.keys(EXPECTED).sort());
    // 除 re-export 行外只允许注释；出现 function/const/type 定义即门面被污染
    const code = src.replace(/\/\/[^\n]*/g, "").trim();
    expect(code).not.toMatch(/\b(function|const|let|interface)\b/);
  });

  it("域模块禁止反向依赖视图层（api → views/components 即红）", () => {
    for (const file of Object.keys(EXPECTED)) {
      const src = readAi(file);
      expect(src, file).not.toMatch(/from\s+"(\.\.\/)+(views|components)\//);
    }
  });

  it("运行时门面暴露的值符号与预期一致（re-export 漏项即红）", () => {
    const values = Object.values(EXPECTED).flat().filter((name) => {
      // 类型符号在运行时不可见；值符号必须出现在门面命名空间
      return name in (facade as unknown as Record<string, unknown>);
    });
    // 反向校验：预期里的每个「非类型」符号都能从门面取到
    const typeNames = new Set([
      "Embed", "Chat", "ChatCfg", "VlmWire", "GbcWire", "FileAttachmentMeta", "GenPromptResult",
      "DescribeResult", "FramePromptItem", "PortraitPromptResult", "PortOp", "PortsPlan",
      "Inspiration", "ChatTurn",
      "MemorySealResult", "AgentInvocation", "ReadOnlyAgentInvocation", "ChatQueueStatus", "ChatQueueTask", "SyncProgress",
      "NodePackItem", "NodePackDetail", "BuildResult", "BuildTurn", "Skeleton",
      "BuildSessionMeta", "BuildSessionFull", "WorkflowBuildTaskStatus", "WorkflowBuildTask",
      "RagDoc", "Generation", "ImportAssetResult", "ImportConflict", "ImportConflictPolicy", "TaggerInfo", "TagSnapshot", "TagStat", "VisualPreferenceReason",
      "FieldSnapshotValue", "FieldSnapshot", "FieldVersionState", "AssetSnapshots",
      "FieldSnapshotFieldName", "FieldSnapshotResult",
      "RepoSyncRepo", "RepoSyncReport", "WebMaterial", "WebMaterialSearchItem", "PixivUser",
      "InspirationCardImage", "InspirationCardAsset", "ReferenceImage", "ChatArchiveEntry",
      "GbcMossItem", "GbcMoss", "GbcOutline", "GbcTagResult", "SavedGbc",
      "MossLayoutParts", "MossLayoutPayload", "MossLayoutResult", "ChatInitiativeResult",
      "VlmCapacity",
      "AssetFolderLatest", "AssetFolderSummary", "AssetGroupSummary",
      "ChatInitiativeScanItem", "ChatInitiativeScanResult", "ChatFollowupResult",
      "ChatReactionResult",
      "CharacterRosterMember", "CharacterRosterCandidate", "CharacterRosterResult",
      "CharacterRosterRequest",
      // 2026-11-29 后台编排：纯类型（运行时不存在，只在源码全集里登记）
      "WorkflowPortsTask", "RunningWorkflowPlan",
    ]);
    const expectedValues = Object.values(EXPECTED).flat().filter((n) => !typeNames.has(n));
    expect(values.sort()).toEqual([...expectedValues].sort());
  });
});
