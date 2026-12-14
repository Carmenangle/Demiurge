// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const gallery = readFileSync(new URL("../components/RepoGallery.tsx", import.meta.url), "utf8");
// 2026-10-24 RepoGallery 第一刀：反推模式表/VLM prompt/纯 helper 外移 lib/repoGalleryShared——符号断言随属主改指
const galleryShared = readFileSync(new URL("./repoGalleryShared.ts", import.meta.url), "utf8");
const assetsView = readFileSync(new URL("../views/PlaceholderViews.tsx", import.meta.url), "utf8");
// 2026-10-24 api/ai 按资源域拆分：本组锁的 rag 资产合同现居 ai/rag.ts（门面 api/ai 仍全量 re-export）。
const ragApi = readFileSync(new URL("../api/ai/rag.ts", import.meta.url), "utf8");
const styles = readFileSync(new URL("../styles.css", import.meta.url), "utf8");
const indexHtml = readFileSync(new URL("../../index.html", import.meta.url), "utf8");
const view = readFileSync(new URL("../views/WebMaterialsView.tsx", import.meta.url), "utf8");
// 2026-11-07：素材反推五档收进 lib/webMaterialTagging + 详情面板
const materialTagging = readFileSync(new URL("./webMaterialTagging.ts", import.meta.url), "utf8");
const materialDetail = readFileSync(new URL("../components/WebMaterialDetailModal.tsx", import.meta.url), "utf8");
const settings = readFileSync(new URL("../stores/settings.ts", import.meta.url), "utf8");
const syncModal = readFileSync(new URL("../components/RepoSyncModal.tsx", import.meta.url), "utf8");
const supportWidget = readFileSync(new URL("../components/SupportWidget.tsx", import.meta.url), "utf8");
const jobActivity = readFileSync(new URL("./jobActivity.ts", import.meta.url), "utf8");
const jobsApi = readFileSync(new URL("../api/jobs.ts", import.meta.url), "utf8");
const pager = readFileSync(new URL("../components/Pager.tsx", import.meta.url), "utf8");
const masonry = readFileSync(new URL("./masonry.ts", import.meta.url), "utf8");

describe("资产库删除与恢复合同", () => {
  it("删除资产记录时保留本机图片", () => {
    expect(gallery).toContain("deleteDoc(g.id, rid, embed, removeFile)");
    expect(gallery).toContain("本机图片文件会保留");
  });

  it("资产页不得扫描本机目录自动恢复已删除记录", () => {
    expect(assetsView).not.toContain("syncExistingGenerations");
    expect(assetsView).not.toContain("sync-generations");
  });

  it("视觉描述只更新资产索引，语义搜索走 generation 专用端点", () => {
    expect(gallery).toContain("setGenerationDescription");
    expect(gallery).toContain("searchGenerations");
    expect(gallery).toContain("indexVisualGenerations");
    expect(gallery).not.toContain("appendMessage");
  });

  it("发送至对话框（仅图片）与发送至对话（完整配方）两个按钮并存且走 chatAppend", () => {
    // 修复后的 AppBody 不再传空函数：AssetsView 接收两个动作
    expect(assetsView).toContain("onSendToChat");
    expect(assetsView).toContain("onSendAsRecipe");
    // RepoGallery 两个按钮：gallery-send（对话框）+ gallery-send-recipe（对话）
    expect(gallery).toContain("gallery-send-recipe");
    expect(gallery).toContain("发送至对话框");
    expect(gallery).toContain("发送至对话");
    // 发送动作由上层（AppBody）通过 chatAppend 落盘，RepoGallery 本身不直接调用
    expect(gallery).not.toContain("chatAppend");
  });

  it("发送至对话按钮仅在提供 onSendAsRecipe 时显示（向后兼容）", () => {
    expect(gallery).toContain("enhanced && onSendAsRecipe &&");
    expect(gallery).toContain("enhanced && onSendToChat &&");
  });
});

describe("P0-1 资产列表 keyset 分页（RepoGallery 契约）", () => {
  it("消费后端 has_more，翻页游标用列表末条 created_at（beforeTs）", () => {
    expect(gallery).toContain("has_more === true");
    // 2026-10-19：翻页改 offset 区间取（keyset 游标算不出总页数、也只能顺序翻）
    expect(gallery).toContain("offset: loaded");
    expect(gallery).toContain("loadMore");
  });

  it("分页在资产库（单/多仓库）都启用；搜索/筛选触发一次全量（sticky）", () => {
    // 2026-10-18：多仓库改走后端合并 keyset ⇒ 不再按仓库数强制全量
    expect(gallery).toContain("const needFull = !enhanced || fullyLoaded;");
    // 2026-10-19：媒体类型下推 SQL ⇒ 不再为它升级全量（聚合页也能正常翻页）
    expect(gallery).toContain("const filtering = !!tagQuery.trim() || semanticMode;");
  });

  it("切仓库重置回分页浏览态（不沿用上一个仓库的 fullyLoaded）", () => {
    expect(gallery).toContain("prevKeyRef.current !== key");
    expect(gallery).toContain("cancel = refresh(1, false);");
  });

  // 2026-10-18 改口径：批量描述搬到**后端后台任务**，直接读库筛选，与前端分页/已加载页解耦
  // （旧实现在浏览器里循环 items ⇒ 只覆盖已加载页，且切页即断）。
  it("自动描述不再依赖已加载页（不再有 pendingDescribe 升级全量那段）", () => {
    expect(gallery).not.toContain("pendingDescribe");
    expect(gallery).not.toContain("runDescribeMissing");
    expect(gallery).toContain("describeMissingAssets(repoIds");
  });
});

describe("P0-2 缩略图派生层（RepoGallery 契约）", () => {
  it("网格优先缩略图，无 thumbUrl 回落原图", () => {
    expect(gallery).toContain("src={g.thumbUrl || g.image_url}");
  });

  it("详情弹窗仍取原图（thumbUrl 只用于网格）", () => {
    expect(gallery).toContain("<img src={active.image_url}");
  });

  it("工具栏提供补缩略图入口（新图入库时已自动生成，此为历史补生成）", () => {
    expect(gallery).toContain("buildThumbs");
    expect(gallery).toContain("补缩略图");
  });
});

describe("P0-3 本地反推打标（RepoGallery 契约）", () => {
  it("本地打标作为统一入口的两个模式存在（WD14 / PixAI 并肩，2026-11-14）", () => {
    expect(galleryShared).toContain("WD14 本地（纯标签）");
    expect(galleryShared).toContain("PixAI 本地（纯标签·慢）");
    // 2026-10-19：wd14 从独立函数并入 reverseOne 的 mode 分支（单图/批量共用一份核心）
    expect(gallery).toContain('if (mode === "wd14" || mode === "pixai") {');
    // 2026-11-18 批量「新建快照并存」：keepActive 透传到打标端点（第 129 刀起）
    expect(gallery).toContain("await tagGeneration(taggerForMode(mode), g.id, repoId, embed, keepActive)");
  });

  it("反推打标走「快照」而非合并（2026-10-17 定案）：tags＝本次快照结果，另拉快照列表", () => {
    expect(gallery).toContain("await tagGeneration(taggerForMode(mode), g.id, repoId, embed, keepActive)");
    // 不合并旧标签：tags＝重拉快照列表的当前版（keepActive 并存时＝旧版）
    expect(gallery).toContain("tags: snaps?.snapshots.find((s) => s.id === snaps.active)?.tags ?? result.tags");
    expect(gallery).toContain("listTagSnapshots(id, repoId, embed)");    // 打标后刷新版本列表
    expect(gallery).toContain("activateSnapshot");                        // 版本可切换
  });

  it("GBC 复用现有标签跑场景图（2026-11-18 拆按钮）：reuseActive=true，打标器仍随选中模型", () => {
    expect(gallery).toContain(
      "await gbcTagAsset(g.id, repoId, gbc, vlmChat, embed, taggerForMode(mode), keepActive, true)");
    // 复用 ⇒ 不新建标签快照、不动上方 tags：摘要明说「复用现有标签」
    expect(gallery).toContain("复用现有标签 ·");
  });
});

describe("GBC/视觉描述生成按钮拆到面板标题旁（2026-11-18 用户定案「拆按钮＋复用标签」）", () => {
  it("中央反推下拉不再含 gbc/desc（挪到各自面板），完整目录仍供 label/hint 查", () => {
    expect(galleryShared).toContain("export const TAG_BUTTON_MODES");
    expect(galleryShared).toContain('TAG_MODES.filter((m) => m.value !== "gbc" && m.value !== "desc")');
    expect(gallery).toContain("options={TAG_BUTTON_MODES}");
    // 旧持久化的 gbc/desc 回落 vlm（只对中央可见档 sanitise）
    expect(gallery).toContain("TAG_BUTTON_MODES.some((m) => m.value === saved)");
  });

  it("GBC 面板标题旁有「生成场景图」按钮，有标签即可见（不必先跑过 GBC）、只对本机图片", () => {
    expect(gallery).toContain('onClick={() => void runReverseBatch([active], "gbc")}');
    expect(gallery).toContain("生成场景图");
    expect(gallery).toContain("重跑场景图");
    expect(gallery).toContain(
      "activeIsImage && ((activeGbc?.ok && activeGbc.outline) || active.tags.length > 0)");
  });

  it("视觉描述面板标题旁有「写描述」按钮（只写描述、不碰标签）", () => {
    expect(gallery).toContain('onClick={() => void runReverseBatch([active], "desc")}');
    expect(gallery).toContain("写描述");
    expect(gallery).toContain("重写描述");
  });

  it("生成按钮与标签胶囊同款 tag-pill（点击即触发非下拉）、不再是大 .btn，禁用态压淡", () => {
    // 字面 className="tag-pill" 仅这两个生成按钮（TagPillSelect 用模板串）⇒ 恰 2 处
    expect(gallery.split('className="tag-pill"').length - 1).toBe(2);
    expect(gallery).toContain('<span className="tag-pill-label">');
    expect(gallery).not.toContain('<button className="btn" style={{ marginLeft: 6 }}');
    expect(styles).toContain(".tag-pill:disabled");
  });

  it("rag.ts gbcTagAsset 透传 reuse_active（默认 false ⇒ 素材侧旧行为不变）", () => {
    expect(ragApi).toContain("reuseActive = false");
    expect(ragApi).toContain("reuse_active: reuseActive");
  });
});

describe("字段版本快照（提示词/视觉描述/GBC 场景图，2026-11-18）", () => {
  it("rag.ts 三端点 + 版本 bundle 类型（与标签快照同构的版本机制）", () => {
    expect(ragApi).toContain('"/rag/asset-snapshots"');            // 打开详情一次补拉四字段
    expect(ragApi).toContain('"/rag/field-snapshot/activate"');    // 切版（值副作用按字段分派）
    expect(ragApi).toContain('"/rag/field-snapshot/delete"');      // 删版（删当前版值跟着走）
    expect(ragApi).toContain("export type FieldVersionState");
    expect(ragApi).toContain("gbc_scene?: FieldVersionState;");
  });

  it("详情打开补拉版本 bundle，标签部分 patch 进条目（修复跨会话下拉不显示）", () => {
    expect(gallery).toContain(
      "const [assetSnaps, setAssetSnaps] = useState<Record<string, AssetSnapshots>>({});");
    expect(gallery).toContain("void listAssetSnapshots(id, repoId, embed)");
    expect(gallery).toContain("tag_snapshots: JSON.stringify(tags.snapshots)");
  });

  it("提示词/视觉描述/GBC 三 section 的 extra 槽挂版本 pill（有版本才显示）", () => {
    expect(gallery).toContain("function FieldVersionPill(");
    expect(gallery).toContain("activeSnaps?.prompt && activeSnaps.prompt.snapshots.length > 0");
    expect(gallery).toContain("activeSnaps?.description && activeSnaps.description.snapshots.length > 0");
    expect(gallery).toContain("activeSnaps?.gbc_scene && activeSnaps.gbc_scene.snapshots.length > 0");
    expect(gallery).toContain('activateField(active, "prompt", sid)');
    expect(gallery).toContain('activateField(active, "description", sid)');
    expect(gallery).toContain('activateField(active, "gbc_scene", sid)');
    expect(gallery).toContain('removeFieldSnapshot(active, "gbc_scene", sid)');
  });

  it("切版乐观更新 + 失败回滚；GBC 切版直接换详情缓存并允许自动补布局", () => {
    expect(gallery).toContain("patchItem(g.id, { prompt: asText(target?.value) })");     // 乐观
    expect(gallery).toContain('patchItem(g.id, { prompt: prev.fieldValue ?? "" })');     // 回滚
    expect(gallery).toContain("setGbcGraphs((mm) => ({ ...mm, [g.id]: asView(target.value)! }))");
    expect(gallery).toContain('autoLayoutFor.current = ""');
  });

  it("打标/描述/GBC 跑完重拉版本 bundle（新的一版立刻进版本下拉）", () => {
    expect(gallery).toContain("const refreshAssetSnaps = async (id: string, repoId: string)");
    expect(gallery).toContain("void refreshAssetSnaps(g.id, rid)");
  });
});

describe("P2-1 素材入库即资产记录（契约）", () => {
  it("Generation 契约带素材来源三字段（可选 ⇒ 兼容无来源的历史记录）", () => {
    expect(ragApi).toContain("source?: string;");
    expect(ragApi).toContain("sourceUrl?: string;");
    expect(ragApi).toContain("sourceMeta?: {");
  });

  it("合成仓库常量前后端同值（web-materials），且注明不進仓库选择器", () => {
    expect(ragApi).toContain('export const WEB_MATERIALS_REPO_ID = "web-materials";');
    expect(ragApi).toContain("WEB_MATERIALS_REPO_ID");
  });

  it("「生成内容」页只聚合真实仓库（上网素材不并入，2026-10-18 用户定案）", () => {
    // 素材 RAG 记录仍在合成库 repo_web-materials（留作上网素材页接检索时复用），
    // 但不进本聚合列表（用户实测：素材混在生成内容里造成混淆）
    expect(assetsView).not.toContain("WEB_MATERIALS_REPO_ID");
    expect(assetsView).not.toContain('[WEB_MATERIALS_REPO_ID]: "上网素材"');
  });

  it("空态判断基于真实仓库（repoIds 不含合成仓库）", () => {
    expect(assetsView).toContain("{repos.length === 0 ? (");
  });

  it("详情面板来源段：source 非空才渲染，渠道/作者/评级/搜索词/来源页", () => {
    expect(gallery).toContain("{active.source ? (");
    expect(gallery).toContain('<DetailSection title="来源">');
    expect(gallery).toContain("active.sourceMeta?.author");
    expect(gallery).toContain("active.sourceMeta?.rating");
    expect(gallery).toContain("active.sourceMeta?.query");
    expect(gallery).toContain("active.sourceUrl");
  });
});

describe("多仓库增量加载（2026-10-18）", () => {
  it("listGenerations 支持数组作用域（发 repo_ids 走后端合并分页）", () => {
    expect(ragApi).toContain("repo_ids: repoId");
    expect(ragApi).toContain("const multi = Array.isArray(repoId);");
  });

  it("资产库聚合页也走分页（不再按仓库数强制全量 dump）", () => {
    expect(gallery).toContain("const browsing = enhanced && !fullyLoaded;");
    expect(gallery).toContain("const needFull = !enhanced || fullyLoaded;");
    expect(gallery).toContain("repoIds.length === 1 ? repoIds[0] : repoIds");
    // 2026-10-19：媒体类型下推，首屏请求带 mediaType（total 与 items 同口径）
    // 2026-11-16：再叠文件夹/组作用域（groupOpts 展开，组视图不叠仓库范围）
    expect(gallery).toContain("listGenerations(scope, embed, { limit: PAGE_SIZE, mediaType: media, ...groupOpts })");
  });

  it("翻页不再限定单仓库（多仓库同样接续）", () => {
    expect(gallery).not.toContain("repoIds.length !== 1 || items.length === 0");
  });
});

describe("裂图清理（2026-10-18 用户实测：清理裂图后仍有破图）", () => {
  it("网格 img 有 onError 回退：缩略图坏→原图，原图也坏→记为裂图", () => {
    // 根因：网格此前无 onError（详情弹窗有）——陈旧 thumb_url / 云端死链直接显示破图图标
    expect(gallery).toContain('el.dataset.fb !== "1"');
    expect(gallery).toContain("setBrokenIds");
  });

  it("工具栏出浏览器侧裂图记录清理（复用既有批量删除确认，不新增删除路径）", () => {
    expect(gallery).toContain("条裂图记录");
    expect(gallery).toContain("setSelected(new Set(brokenIds))");
    expect(gallery).toContain("setBatchDel(true)");
  });

  it("刷新/切仓库重置裂图集合（防计数虚高）", () => {
    expect(gallery).toContain("setBrokenIds(new Set())");
  });
});

describe("标签条观感（2026-10-18 用户实拍：快照下拉与胶囊格格不入）", () => {
  it("快照/模型选择改成胶囊下拉（不再原生 select）", () => {
    expect(gallery).toContain("function TagPillSelect");
    expect(gallery).toContain("tag-pill-select");
    expect(gallery).not.toContain('<select className="tag-input"');
  });

  it("浮层列表有选中态与打勾（版本信息完整展示，不靠截断）", () => {
    expect(gallery).toContain("tag-pill-pop");
    expect(gallery).toContain("aria-selected");
    expect(gallery).toContain("标签");
  });

  it("× 平时压淡、悬停显形（与胶囊同一套观感）", () => {
    expect(styles).toContain(".tag-chip:hover .tag-chip-x");
    expect(styles).toContain(".tag-pill-pop");
  });
});

describe("统一反推入口（2026-10-18 用户定案：一套按钮 + 模式选择）", () => {
  it("只有一个反推按钮，模式用胶囊下拉选（含三种机制）", () => {
    expect(galleryShared).toContain("const TAG_MODES");
    expect(gallery).toContain('from "../lib/repoGalleryShared"');  // 组件经门面消费
    expect(galleryShared).toContain('label: "VLM 两段式（标签+描述）"');
    expect(galleryShared).toContain('label: "WD14 本地（纯标签）"');
    expect(galleryShared).toContain('label: "视觉模型（纯标签）"');
    expect(gallery).toContain("onTag={() => runTag(active)}");
    expect(gallery).not.toContain("onAiTag");
  });

  it("两段式提示词要求「空行分隔」两段（对齐 ComfyUI 反推动漫产物）", () => {
    expect(galleryShared).toContain("VLM_TWO_PARA_PROMPT");
    expect(galleryShared).toContain("严格输出两段");
    expect(galleryShared).toContain("@//画师名/");
  });

  it("两段式落库走 /rag/tag-text（标签快照 + 描述写回）", () => {
    expect(ragApi).toContain('"/rag/tag-text"');
    expect(gallery).toContain("tagFromText(g.id, repoId, embed, text");
    expect(gallery).toContain("saveDescription: mode === \"vlm\"");
  });
});

describe("应用图标（2026-10-18 用户实拍：标签页显示的是 ComfyUI 图标）", () => {
  it("index.html 显式声明自己的 favicon（不再回退到浏览器默认/缓存图标）", () => {
    expect(indexHtml).toContain('rel="icon"');
    expect(indexHtml).toContain("/demiurge-icon.png");
  });
});

describe("快照切换提速 / 复制 / 纯描述模式（2026-10-18 用户反馈）", () => {
  it("切换快照先乐观更新（后端要重嵌入 ≈1.6s，不能挡 UI），失败回滚", () => {
    expect(gallery).toContain("乐观更新");
    expect(gallery).toContain("const prev = { tags: g.tags, active: g.active_tag_snapshot };");
    expect(gallery).toContain("patchItem(g.id, { tags: prev.tags, active_tag_snapshot: prev.active })");
  });

  it("详情里标签/描述各有一键复制", () => {
    expect(gallery).toContain('label="复制标签"');
    expect(gallery).toContain('label="复制描述"');
    expect(gallery).toContain("CopyButton");
    // 两段式一键复制：标签行＋空行＋描述段，直接贴 ComfyUI 提示词（本功能闭环）
    expect(gallery).toContain('label="复制提示词（两段式）"');
  });

  it("反推模式增加「视觉描述（只写描述）」——只写描述、不动标签", () => {
    expect(galleryShared).toContain('value: "desc"');
    expect(gallery).toContain("VISION_DESC_PROMPT");
    expect(gallery).toContain("setGenerationDescription(g.id, repoId, desc");
  });
});

describe("图像描述/反推改用视觉大模型 VLM（2026-10-18 用户实测素材描述仍空）", () => {
  it("settings 提供 activeVlmChat：local→ollamaName、remote→baseUrl+modelName，未配置返 null", () => {
    expect(settings).toContain("export function activeVlmChat");
    expect(settings).toContain("vlm.mode === \"local\"");
    expect(settings).toContain("http://localhost:11434/v1");
    // 回环端点必须直连（不走全局代理），否则本地 Ollama describe 502
    expect(settings).toContain("resolveEndpointProxy(vlm.baseUrl, vlm.proxyMode");
    expect(settings).not.toContain("resolveModelProxy(vlm.proxyMode, globalProxyAddress(s), s.proxyEnabled),\n  };\n}\n\n/** activeVlmChat 返 null");
  });

  it("RepoGallery 描述/反推只用 vlmChat，普通对话模型不得喂图像", () => {
    expect(gallery).toContain("const vlmChat = activeVlmChat(settings);");
    expect(gallery).not.toMatch(/describeImage\([^)]*activeChatModel/);
    expect(gallery).toContain("describeImage([imgForModel], vlmChat!");
    expect(gallery).toContain("if (!vlmChat) { showToast(vlmGapMessage(settings), \"error\"); return; }");
  });

  it("WebMaterialsView 素材描述也改用 activeVlmChat", () => {
    expect(view).toContain("vlm: activeVlmChat(settings)");
    expect(view).toContain("flashNote(vlmGapMessage(settings), \"error\")");
    expect(view).not.toContain("activeChatModel(settings)");
  });
});

describe("反推按钮图标随模式变 + toast 引导（#3/#4，2026-10-18 用户定案补好4缺口）", () => {
  it("desc/本地(WD14·PixAI)/ai/vlm/tipo 各有图标，不再共用同一个", () => {
    expect(gallery).toContain('mode === "desc" || mode === "tipo" ? <FileText size={11} />');
    expect(gallery).toContain('mode === "wd14" || mode === "pixai" ? <Tag size={11} />');
    expect(gallery).toContain('mode === "ai" ? <Eye size={11} />');
    expect(gallery).toContain("<Sparkles size={11} />");
  });

  it("生成后 toast 指引去详情里复制（提升可发现性；GBC 模式只指引官方布局 JSON）", () => {
    expect(gallery).toContain(
      'const copyHint = mode === "gbc" ? "复制官方布局 JSON" : "复制标签 / 复制提示词";',
    );
    expect(gallery).toContain("详情里可「${copyHint}」");
    // 素材侧：结果摘要直接回显在详情，复制入口常驻（反推标签 / 官方布局 JSON）
    expect(view).toContain("flashNote(r.summary, \"success\")");
    expect(materialTagging).toContain("官方布局已生成");
    expect(materialDetail).toContain("复制官方布局 JSON");
  });
});

describe("VLM 缺口精准提示 vlmGapMessage（2026-10-18 用户配了本地 GGUF 却报未配置）", () => {
  it("本地模式没导入 Ollama / 没选文件 / 真没配，分别给不同指引", () => {
    expect(settings).toContain("export function vlmGapMessage");
    expect(settings).toContain("本地视觉模型（GGUF）还没导入 Ollama");
    expect(settings).toContain("本地视觉模型还没选 GGUF 文件");
  });

  it("三处调用点都用 vlmGapMessage 提示，而不是笼统的未配置", () => {
    expect(gallery).toContain("showToast(vlmGapMessage(settings), \"error\")");
    expect(view).toContain("flashNote(vlmGapMessage(settings), \"error\")");
    expect(gallery).not.toContain("未配置视觉大模型：请到「设置 → 模型」配置「视觉大模型（VLM）」后再反推/描述");
  });
});

describe("孤儿仓库清理（2026-10-18，建议顺序①）", () => {
  it("前端有 API + 工具栏按钮 + handler", () => {
    expect(ragApi).toContain('"/rag/prune-orphan-repos"');
    expect(ragApi).toContain("export function pruneOrphanRepos");
    expect(gallery).toContain("const doOrphanPrune = async () => {");
    expect(gallery).toContain("pruneOrphanRepos(embed)");
    expect(gallery).toContain("清理孤儿仓库");
    expect(gallery).toContain("没有孤儿仓库（所有有记录的仓库都在注册表内）");
  });
});

describe("P2-2 多媒体：音频入库/播放（2026-10-18 建议顺序②）", () => {
  it("Generation.mediaType 支持 audio", () => {
    expect(ragApi).toContain('mediaType?: "image" | "video" | "audio"');
  });

  it("媒体滤镜加「音频」档（全部/图片/视频/音频）", () => {
    expect(gallery).toContain('useState<"all" | "image" | "video" | "audio">("all")');
    expect(gallery).toContain('["all", "image", "video", "audio"]');
    expect(gallery).toContain('m === "video" ? "视频" : "音频"');
  });

  it("音频资产：网格单元格（🎵）+ 详情内嵌 audio 播放器（与视频同构）", () => {
    expect(gallery).toContain('g.mediaType === "audio" || (g.mediaType === "video" && !g.thumbUrl)');
    expect(gallery).toContain("<Music size={22} />");
    expect(gallery).toContain('active.mediaType === "audio" ? (');
    expect(gallery).toContain("<audio src={active.image_url} controls");
    expect(gallery).toContain("🎵 音频资产");
  });

  it("视频有封面时与图片同走 <img>，占位只留给无封面/音频（2026-10-31）", () => {
    // 封面的真实宽高比由 onLoad 量出 ⇒ 瀑布流不再按写死的 16:9 估高
    expect(gallery).toContain('if (g.mediaType === "audio" || (g.mediaType === "video" && !g.thumbUrl)) return 16 / 9;');
    // 角标在封面分支外补一份（占位分支内那份保持原样）
    expect(gallery).toContain('g.mediaType === "video" && g.thumbUrl && (');
    // 封面坏了不许回退成 <img src=mp4>
    expect(gallery).toContain("g.mediaType !== \"video\"");
  });
});

describe("P3 键盘导航（2026-10-18 建议顺序③：审 150 张挑图手不离键盘）", () => {
  it("详情弹窗：Esc 关闭 + ←/→ 在结果集里切上一张/下一张", () => {
    expect(gallery).toContain("const navListRef = useRef<Generation[]>([]);");
    expect(gallery).toContain('e.key !== "ArrowLeft" && e.key !== "ArrowRight"');
    expect(gallery).toContain("setActive(list[next])");
    expect(gallery).toContain('if (e.key === "Escape") { setActive(null); return; }');
  });

  it("输入框内的方向键不触发翻页（留给光标移动）", () => {
    expect(gallery).toContain('t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable');
  });

  it("结果集经 ref 同步（filtered 定义在 effect 之后，避免前向引用）", () => {
    expect(gallery).toContain("useEffect(() => { navListRef.current = filtered; });");
    // 层级守卫：全屏 Lightbox 开着时键盘交给它，别连带关掉底层弹窗
    expect(gallery).toContain('document.querySelector(".lightbox-mask")');
  });

  it("弹窗显示「第 X / Y 张（← → 切换）」位置提示", () => {
    expect(gallery).toContain("第 {i + 1} / {filtered.length} 张（← → 切换）");
  });
});

describe("P3 仓库同步（2026-10-18 建议顺序⑤：只读体检 + 一键修复）", () => {
  it("前端有 API（report/fix）+ 工具栏「同步体检」按钮 + 弹窗", () => {
    expect(ragApi).toContain('"/rag/repo-sync-report"');
    expect(ragApi).toContain('"/rag/repo-sync-fix"');
    expect(ragApi).toContain("export function repoSyncReport");
    expect(ragApi).toContain("export function repoSyncFix");
    expect(gallery).toContain("同步体检");
    expect(gallery).toContain("<RepoSyncModal");
  });

  it("弹窗先只读体检、再一键修复（不删磁盘、不覆盖已有索引、软删不重复补录）", () => {
    expect(syncModal).toContain("repoSyncReport(outputDir, embed)");
    expect(syncModal).toContain("repoSyncFix(outputDir, embed)");
    expect(syncModal).toContain("一键修复");
    expect(syncModal).toContain("不删你的磁盘文件、不覆盖已有索引");
  });
});

describe("批量描述：并发 + 实时进度 + 可暂停（2026-10-18 优化②）", () => {
  // 并发与容错下沉到后端 services/vlm_batch.py（ThreadPoolExecutor + 单张失败记数不中断）；
  // 前端只管提交 job 与收尾刷新，故此处不再断言浏览器端 worker 池。
  it("批量描述提交后端 job（切页/刷新不断），跑完自动刷新列表", () => {
    expect(gallery).toContain("const [describeJobId, setDescribeJobId] = useState(\"\")");
    expect(gallery).toContain("setDescribeJobId(r.job_id)");
    expect(ragApi).toContain('"/rag/describe-missing"');
    expect(gallery).toContain("subscribeJobActivities((list) => {");
    expect(jobActivity).toContain('vlm_describe: "视觉描述"');
  });

  // 2026-10-18 用户实锤：面板 192/307 时第一页仍全是「无描述」——只在收尾刷新，
  // 网格停在页面加载时的快照。运行中必须节流增量刷新。
  it("运行中节流刷新（否则面板进度与网格不一致）", () => {
    expect(gallery).toContain("if (job.status === \"running\") {");
    expect(gallery).toContain("if (now - lastAt < 4000) return;");
    expect(gallery).toContain("refreshRef.current();");
  });

  it("收尾显示成功/失败拆分（detail 字段贯通后端→面板→toast）", () => {
    expect(jobsApi).toContain("detail?: string;");
    expect(supportWidget).toContain("job.detail");
    expect(gallery).toContain("${job.detail ?");
  });
});

describe("统一后台任务进度（2026-10-18：视觉索引/补缩略图/同步 都要 X/N 进度条）", () => {
  it("后端 /jobs 轮询 + SupportWidget 面板渲染进度条", () => {
    // 轮询类接口必须带超时（后端挂起时否则 await 永不返回，轮询链静默断掉）
    expect(jobsApi).toContain('apiGet<{ jobs: JobInfo[] }>("/jobs", POLL_TIMEOUT_MS)');
    expect(jobsApi).toContain("const POLL_TIMEOUT_MS = 8000;");
    expect(jobActivity).toContain("export function subscribeJobActivities");
    expect(jobActivity).toContain("setInterval");
    expect(supportWidget).toContain("subscribeJobActivities(setJobActivities)");
    expect(supportWidget).toContain("job.done}/${job.total}");
    expect(supportWidget).toContain("width: `${pct}%`");
  });

  it("视觉索引/补缩略图一次传 repo_ids（聚合成一个总进度）", () => {
    // 2026-11-16：视觉索引按当前视图收窄——组视图传 groupId（只索引组内/子组），首页/仓库页传空
    expect(gallery).toContain('await indexVisualGenerations(repoIds, embed, { groupId: groupId || "" });');
    expect(gallery).toContain("await generateThumbs(repoIds, embed)");
    expect(gallery).not.toContain("for (const repoId of repoIds) {\n        const result = await indexVisualGenerations");
  });

  it("视觉描述按钮说明覆盖范围（资产库页＝全库，子仓库页＝该仓库，组视图＝该组）", () => {
    expect(gallery).toContain("当前视图的全部仓库");
    expect(gallery).toContain("首页＝全库；子仓库页＝该仓库；组视图＝当前组（含子组）");
  });

  // 2026-10-19 用户实锤：单图反推/视觉描述跑在浏览器里，没登记 job ⇒ 右侧「后台活动」
  // 什么都不显示。现在单图也走 createJob/tickJob/finishJob（total=1）。
  it("单图反推也登记 job（后台活动不再对反推瞎眼）", () => {
    expect(jobsApi).toContain("export function createJob(");
    expect(jobsApi).toContain("export function tickJob(");
    expect(jobsApi).toContain("export function finishJob(");
    expect(gallery).toContain('await createJob("tag_infer",');
    expect(gallery).toContain("await tickJob(jobId)");
    expect(gallery).toContain('await finishJob(jobId, "done", { detail })');
    // 单张也走同一条批量入口（total=1），保证行为一致
    expect(gallery).toContain("const runTag = (g: Generation) => void runReverseBatch([g], tagMode);");
  });

  it("批量反推所选（多选模式下新增入口，并发按机器能力 + X/N）", () => {
    expect(gallery).toContain("反推所选（{selected.size}）");
    expect(gallery).toContain("const runTagBatch = () => {");
    // 2026-11-18 用户定案：并发不再写死 3——吃 VLM 的模式按后端容量探测（本机常为 1），
    // 本地打标器（wd14/pixai/tipo）维持 3。
    expect(gallery).toContain("const batchConcurrency = async (mode: string)");
    expect(gallery).toContain("Math.min(conc, targets.length)");
    expect(gallery).toContain('const VLM_BATCH_MODES = new Set(["gbc", "vlm", "ai", "desc"]);');
    expect(gallery).toContain("`反推标签（${targets.length} 张）`");
  });

  // 2026-10-19 用户实锤：① 只能一页页点下一页，没有页码输入/末页；
  // ② CSS columns 瀑布流列底参差 ⇒ 一排排空隙（暗色素材/超宽图混排时明显）。
  it("无限滚动：滚到底自动加载下一页并延伸内容（哨兵 + IntersectionObserver）", () => {
    expect(gallery).toContain("const sentinelRef = useRef<HTMLDivElement | null>(null)");
    // ⚠ 刻意**不用** IntersectionObserver：滚动层是 .app-body 内层容器，
    //   IO 的 root 默认视口，跨嵌套滚动时回调可能不触发（用户实锤滚到底无反应）
    expect(gallery).not.toContain("new IntersectionObserver(");
    expect(gallery).toContain("window.addEventListener(\"scroll\", onScroll, true)");
    expect(gallery).toContain("shouldLoadMore(rect.top, vh, 600)");
    expect(gallery).toContain("void loadMore(page + 1)");
    // 翻页并发闸：同一帧多次回调不能发起两笔相同 offset 的请求
    expect(gallery).toContain("const loadingMoreRef = useRef(false);");
    expect(gallery).toContain("if (loadingMoreRef.current || items.length === 0) return;");
    expect(gallery).toContain("向下滚动自动加载更多");
  });

  it("分页条：首页/末页按钮 + 页码输入框（keyset 下跳远页先升级全量）", () => {
    expect(pager).toContain("ChevronsLeft");
    expect(pager).toContain("ChevronsRight");
    expect(pager).toContain("className=\"page-jump\"");
    expect(pager).toContain("if (e.key === \"Enter\") commit();");
    expect(gallery).toContain("onFirst={() => jumpToPage(1)}");
    expect(gallery).toContain("onLast={() => jumpToPage(\"last\")}");
    // 有 offset 后跳页只需一笔区间请求，不再「升级全量」；加载完滚到该页第一张
    expect(gallery).toContain("const jumpToPage = (target: number | \"last\") => {");
    expect(gallery).toContain("if (n * PAGE_SIZE <= items.length) { jumpRetryRef.current = 0; setPage(n); scrollToPage(n); return; }");
    // 2026-10-19 用户实锤「点 11 页却先跳到 2 页、要再点一次」：
    // 自动加载链在途时 loadingMoreRef=true，loadMore(n) 被并发闸提前 return ⇒
    // 显式跳页请求静默丢失。两件防护必须同时在位：
    //   ① 跳页期间压住自动链；② 有在途加载就等它落地再重发（有界重试）。
    expect(gallery).toContain("suppressAutoRef.current = Date.now() + 4000;");
    expect(gallery).toContain("window.setTimeout(() => jumpToPage(n), 120);");
    expect(gallery).toContain("if (jumpRetryRef.current < 50) {");
    expect(gallery).toContain("if (Date.now() < suppressAutoRef.current) return;");
    expect(gallery).toContain("void loadMore(n).then(() => scrollToPage(n));");
    expect(gallery).toContain("data-gal-page=");
    expect(gallery).not.toContain("setPendingJump(");
  });

  // 2026-11-07 用户实锤：点第 11 页（末页）页码高亮变了，内容区却没滚到对应位置。
  // 根因＝平滑 scrollIntoView 的目标偏移在调用那刻算定；跳远页新挂几百个格子后瀑布流
  // 按真实宽高比重排，页面拉长数倍 ⇒ 动画跑完仍停在旧偏移（实测停在 4 页附近）。
  it("跳页落位：即时对齐真实滚动容器并跟随重排（不用 smooth scrollIntoView）", () => {
    expect(gallery).not.toMatch(/\.scrollIntoView\(/);
    // 滚动容器从锚点祖先里找（.app-body overflow:auto），落位走 scrollTop
    expect(gallery).toContain("const scrollParentOf = (el: Element | null): HTMLElement | null =>");
    expect(gallery).toContain("const alignPageTop = (n: number): number =>");
    // 吸顶工具条盖住容器顶部：对齐要让出它的高度，否则页首第一行压在栏下
    expect(gallery).toContain('document.querySelector<HTMLElement>(".asset-toolbar-sticky")');
    // 第 1 页＝回到页面真顶部（含工具栏与「共 N 条」）
    expect(gallery).toContain("if (n === 1) { scroller.scrollTop = 0;");
    // 全部已加载时 loadMore 会早退（没有更多可取）⇒ 页码与落位必须在这里直接落定
    expect(gallery).toContain("if (totalCount > 0 && items.length >= totalCount) { jumpRetryRef.current = 0; setPage(n); scrollToPage(n); return; }");
    // 跟随窗口：网格高度变化 **或** 实际挪了滚动位置都算活动
    // （瀑布流列间重排可以总高不变却把页首挪走，实测差 186px）
    expect(gallery).toContain("if (alignPageTop(n) > 1) active = true;");
    expect(gallery).toContain("now - lastActivity > 2500 || now - startedAt > 8000");
    // 用户一操作立刻让位，别和手动滚动抢位置
    expect(gallery).toContain('window.addEventListener("wheel", stop, { passive: true });');
    expect(gallery).toContain('window.addEventListener("pointerdown", stop);');
  });

  // 2026-10-19：媒体类型筛选从「前端过滤已加载项」改为「下推 SQL」。
  // 旧实现的坑：聚合页筛「视频」后翻页不会为筛选结果取更多 ⇒ 滚动一直加载却看不到新内容；
  // 且 total 是未筛选的总数 ⇒ 分页条出现「共 10 页但内容只有一页」的假页。
  it("媒体类型筛选下推 SQL（切筛选重取第一页，total 与 items 同口径）", () => {
    expect(ragApi).toContain("media_type: opts.mediaType ?? \"\"");
    expect(gallery).toContain("listGenerations(scope, embed, { limit: take, offset: loaded, mediaType: media, ...groupOpts })");
    // 切筛选 ⇒ 旧列表作废、从第一页重取
    expect(gallery).toContain("}, [mediaFilter]);");
    expect(gallery).toContain("setItems([]);");
    // 不再本地二次过滤；clientFiltering 也不含媒体类型（否则页数被压回「已加载页」）
    expect(gallery).not.toContain("mediaFilter === \"all\" ? filteredBase");
    expect(gallery).toContain("const clientFiltering = !!tagQuery.trim() || semanticMode;");
  });

  it("跳远页链式分段补（单笔有上限，别一笔打几万条）", () => {
    expect(gallery).toContain("const MAX_FETCH = 512;");
    expect(gallery).toContain("while (loaded < target && more) {");
    expect(gallery).toContain("const take = Math.min(MAX_FETCH, target - loaded);");
    expect(gallery).toContain("if (got.length === 0) break;");
  });

  it("瀑布流改 JS 均列（CSS columns 列优先顺序 + 列底空隙）", () => {    // 算法本体抽到 lib/masonry.ts 并单测（列底齐平/不乱序/不丢项）
    expect(gallery).toContain("distributeMasonry(shown, colCount,");
    expect(gallery).toContain("const ratioRef = useRef<Map<string, number>>(new Map());");
    expect(gallery).toContain("className=\"gallery-masonry\"");
    expect(gallery).toContain("className=\"gallery-masonry-col\"");
    expect(gallery).toContain("noteRatio(g.id, e.currentTarget.naturalWidth / e.currentTarget.naturalHeight)");
    expect(gallery).not.toContain("<div className=\"gallery-grid\">\n            {shown.map(");
    expect(styles).toContain(".gallery-masonry { display: flex; gap: 12px; align-items: flex-start; }");
    expect(styles).toContain(".gallery-masonry-col .gallery-cell { margin: 0; }");
    expect(masonry).toContain("export function distributeMasonry");
  });
});

// ===== 资产库文件夹 / 组（2026-11-16）=====
// 用户定案：像「上网素材」的多页文件夹那样——左上角显示张数、点进去看图、
// 封面取里面最新一张且**不裁成正方体**；默认按「仓库 → 小仓库」分组；另可新建组
// （虚拟文件夹，不是仓库），批量选择里能「转移到组」。
describe("资产库文件夹与组（2026-11-16）", () => {
  const folderCards = readFileSync(new URL("../components/AssetFolderCards.tsx", import.meta.url), "utf8");
  const folderLib = readFileSync(new URL("./assetFolders.ts", import.meta.url), "utf8");

  it("文件夹卡片：左上角张数角标 + 封面用最新一张 + 不裁方（自然宽高比）", () => {
    expect(folderCards).toContain("asset-folder-count");
    expect(folderCards).toContain("<Folder size={12} /> {item.count} 张");
    expect(folderCards).toContain("src={item.latest!.thumbUrl || item.latest!.url}");
    expect(folderCards).toContain("noteRatio(item.id, el.naturalWidth / el.naturalHeight)");
    // 裁成正方体会把 9:16 的封面裁成中间一条 ⇒ 资产库文件夹卡必须 height:auto
    expect(styles).toContain(".asset-folder-cell img { width: 100%; height: auto; display: block; }");
    expect(styles).not.toContain(".asset-folder-cell img { width: 100%; height: 100%; object-fit: cover;");
  });

  it("点文件夹进入内部：仓库→小仓库折叠、组卡片点开看组内图", () => {
    expect(folderLib).toContain("export function repoFolderCards");
    expect(folderLib).toContain("export function childFolderCards");
    expect(folderLib).toContain("export function groupFolderCards");
    // 顶层仓库卡片的张数/封面包含子仓库（打开后是「小仓库 + 直属图」，数量要对得上）
    expect(folderLib).toContain("const ids = [repo.id, ...(children.get(repo.id) || []).map((child) => child.id)];");
    expect(assetsView).toContain("childFolderCards(repos, scope.repoId, folders)");
    expect(assetsView).toContain("const openFolder = (card: FolderCard)");
  });

  it("首页＝文件夹卡 + 全部图片（同一屏），工具栏功能不再因根目录而消失", () => {
    expect(assetsView).toContain("repoFolderCards(repos, folders)");
    expect(assetsView).toContain(
      "gallery({ repoIds: [scope.repoId], ungroupedOnly: true, newGroupRepoId: scope.repoId })");
    // 根目录直接渲染完整画廊（搜索/筛选/导入/批量/维护等工具栏都在里面）
    expect(assetsView).toContain('gallery({ repoIds })');
    // 旧的「全部资产」独立 scope 已取消（首页本身就是平铺图 + 文件夹卡）
    expect(assetsView).not.toContain('{ kind: "all" }');
    expect(assetsView).not.toContain('scope.kind === "all"');
    // 空仓库不占位：无产出且无归组图的仓库不出卡片
    expect(folderLib).toContain(".filter((card) => card.count + (card.grouped || 0) > 0);");
  });

  it("新建组（组不是仓库）：只写分组关系，不建仓库、不落盘", () => {
    expect(assetsView).toContain("createAssetGroup(name, parentId, repoId)");
    expect(assetsView).toContain("deleteAssetGroup(dialog.card.id)");
    expect(assetsView).toContain("只删除分组关系，不删图片文件");
    expect(ragApi).toContain('"/rag/asset-groups/create"');
    expect(ragApi).toContain('"/rag/asset-groups/delete"');
    // 组接口不得借道仓库创建
    expect(assetsView).not.toContain("addRepo(");
  });

  it("批量选择里有「转移到组」：含新建组并转移、移出组回仓库", () => {
    expect(gallery).toContain("转移到组（${selected.size}）");
    expect(gallery).toContain("onMoveToGroup");
    expect(gallery).toContain("移出组（回所属仓库文件夹）");
    expect(gallery).toContain("新建组并转移…");
    expect(gallery).toContain("await onMoveToGroup(ids, targetGroupId)");
    expect(ragApi).toContain('"/rag/asset-groups/move"');
  });

  it("组视图/文件夹视图把作用域下推后端（搜索也不出界），组视图导入自动归组", () => {
    expect(ragApi).toContain("group_id: opts.groupId ?? \"\"");
    expect(ragApi).toContain("ungrouped: opts.ungrouped === true");
    expect(gallery).toContain("const groupOpts = { groupId: groupId || \"\", ungrouped: ungroupedOnly === true };");
    expect(gallery).toContain("groupId: groupId || \"\", ungrouped: ungroupedOnly === true,");
    // 组视图可导入：文件仍落真实仓库（组内已加载图所属仓库唯一才自动，否则弹选择器），导完自动转移到当前组
    expect(gallery).toContain("grouped = await onMoveToGroup(newIds, destGroupId);");
    expect(gallery).toContain("const memberRepos = [...new Set(");
    expect(gallery).toContain("memberRepos.length === 1 ? memberRepos[0] : \"\"");
    expect(gallery).not.toContain("组只是分类、不落盘");
  });

  it("同名 txt 只在同一批内配对（不扫磁盘，重名随图改名）", () => {
    // 前端：.txt 进同一批上传，媒体为空时明确拒绝
    expect(gallery).toContain("const IMPORT_PROMPT_EXT = /\\.txt$/i;");
    expect(gallery).toContain("const batch = [...media, ...sidecars];");
    expect(gallery).toContain(".txt 只作同名图片/视频的提示词");
    // 契约：后端回配对/未配对份数，前端如实提示
    expect(ragApi).toContain("promptSidecars?: number;");
    expect(ragApi).toContain("sidecarMisses?: number;");
    expect(gallery).toContain("份同名提示词已写入");
    expect(gallery).toContain("个 txt 没配到同名图，已忽略");
  });

  it("重拖更新：图同字节、txt 不同 ⇒ 仅更新提示词，回执单独计数并提示（2026-11-20）", () => {
    expect(ragApi).toContain("promptUpdated?: number;");
    expect(ragApi).toContain("promptUpdated?: boolean;");
    expect(gallery).toContain("promptUpdated += r.promptUpdated ?? r.items.filter((it) => it.promptUpdated).length;");
    expect(gallery).toContain("更新 ${promptUpdated} 条提示词");
  });

  it("重拖更新后开着的详情弹窗即时同步，不必手动刷新前端（2026-11-20）", () => {
    // 纯逻辑属主在 lib/importBatches（可单测），组件只接线：refresh 只重拉列表 items，
    // 开着的 active 是独立快照，必须用回执新行同步 + 重拉版本 bundle 才看得到新提示词。
    expect(gallery).toContain("syncOpenDetailFromReceipt");
    expect(gallery).toContain("const receiptById = new Map<string, Generation>();");
    expect(gallery).toContain("receiptById.set(entry.item.id, entry.item);");
    expect(gallery).toContain("const { next, refreshId } = syncOpenDetailFromReceipt(open, receiptById);");
    expect(gallery).toContain("void refreshAssetSnaps(refreshId, open.repoId || open.repo_id || repoIds[0]);");
  });
});

// ===== 组中组 + 首页回归 + 维护作用域（2026-11-16 续）=====
// 用户三条定案：① 空仓库不占位；② 维护（补视觉描述/建视觉索引）跟着当前组走；
// ③ 首页本来就该是「文件夹卡 + 图片 + 全套工具栏」，组可无限套娃（组中组）。
describe("组中组与首页回归（2026-11-16 续）", () => {
  const folderCards = readFileSync(new URL("../components/AssetFolderCards.tsx", import.meta.url), "utf8");
  const folderLib = readFileSync(new URL("./assetFolders.ts", import.meta.url), "utf8");

  it("没有实际产出的仓库不出卡片（有归组图的仓库仍显示）", () => {
    expect(folderLib).toContain(".filter((card) => card.count + (card.grouped || 0) > 0);");
  });

  it("组中组：parent_id 一路传到后端，子组卡片与祖先面包屑都在", () => {
    // 契约字段 + 创建时带 parent_id（顶层组传空串）
    expect(ragApi).toContain("parent_id: string;");
    expect(ragApi).toContain("name, parent_id: parentId, repo_id: repoId,");
    expect(ragApi).toContain(
      'export function createAssetGroup(name: string, parentId = "", repoId = "")');
    // 纯逻辑：子组枚举（同层）+ 祖先路径（面包屑可逐级点回）
    expect(folderLib).toContain("export function childGroupCards");
    expect(folderLib).toContain("export function groupAncestorPath");
    // 视图：组视图里渲染子组卡 + 「新建子组」入口
    expect(assetsView).toContain("childGroupCards(groups, scope.groupId)");
    expect(assetsView).toContain("新建子组");
    expect(assetsView).toContain("子组（{childGroups.length}）");
    // 删组不级联删子组：子组上升到被删组的父级
    expect(assetsView).toContain("个子组移到上一层");
    expect(ragApi).toContain("reparented: number");
    // 「转移到组」菜单用完整仓库/组路径区分同名子组
    expect(gallery).toContain("groupDisplayPath(assetGroups || [], newGroupRepoChoices, id)");
  });

  it("维护作用域跟着当前组：补视觉描述 / 建视觉索引都传 groupId", () => {
    expect(ragApi).toContain("export function indexVisualGenerations(");
    expect(ragApi).toContain("export function describeMissingAssets(");
    // 后端按「当前组 + 全部子组」收窄（组成员可跨仓库，故不叠仓库范围）
    expect(ragApi).toContain("group_id: opts.groupId ?? \"\"");
    expect(gallery).toContain('describeMissingAssets(repoIds, {');
    expect(gallery).toContain('}, embed, "", { groupId: groupId || "" });');
    expect(gallery).toContain('indexVisualGenerations(repoIds, embed, { groupId: groupId || "" })');
    // 维护菜单里说清区间，别让人以为永远全库
    expect(gallery).toContain("组视图＝当前组（含子组）");
    expect(gallery).toContain("组视图只索引当前组（含子组）的图");
  });

  it("文件夹卡可复用为「新建子组」入口（文案参数化）", () => {
    expect(folderCards).toContain('newLabel = "新建组"');
    expect(folderCards).toContain("<span>{newLabel}</span>");
    expect(assetsView).toContain('newLabel="新建子组"');
  });

  // 2026-11-25 用户实锤：在 anima 里看不到新建组入口（仓库视图没接），且「转移到组→新建」
  // 建的组跑到资产库根目录、与当前仓库毫无关系。定案「挂在 anima 下」。
  it("组挂仓库：仓库视图能建组、组卡与子文件夹同区、面包屑带仓库", () => {
    // 纯逻辑：归属过滤 + 仓库视图组卡
    expect(folderLib).toContain("export function repoGroupCards");
    expect(folderLib).toContain("function groupHomeRepo");
    // 视图：repo 视图有常驻「新建组」+ 与子文件夹合并的卡片区
    expect(assetsView).toContain("repoGroupCards(groups, scope.repoId, repoIds)");
    expect(assetsView).toContain("子文件夹与组（{repoFolderAndGroups.length}）");
    expect(assetsView).toContain('{ kind: "new", parentId: "", repoId: scope.repoId }');
    expect(assetsView).toContain("newGroupRepoId: scope.repoId");
    // 面包屑：组挂在仓库下 ⇒ 仓库那一级可点回
    expect(assetsView).toContain("const homeRepo = top && !top.parent_id && top.repo_id");
    // 批量条「新建组并转移」带上当前组/当前仓库（不再一律建在根目录）
    expect(gallery).toContain(
      "onCreateGroup(name, groupId || undefined, groupId ? undefined : newGroupRepo || undefined)");
    // wire：repo_id 随 create 下发
    expect(ragApi).toContain("repo_id: repoId,");
  });
});

// 2026-11-19 用户实锤：嵌入槽填了聊天模型 ⇒ 语义索引 237 条整批 501；改好配置后
// 维护菜单里**原先没有**任何按需补语义索引的入口（「构建视觉索引」是另一条链、另一个模型）⇒ 补这一项。
describe("维护菜单「补语义索引」（按需唤醒文本向量补齐）", () => {
  it("前端有 API + handler + 菜单项 + 回执", () => {
    expect(ragApi).toContain('"/rag/reindex-assets"');
    expect(ragApi).toContain("export function reindexAssets");
    expect(gallery).toContain("const reindexSemantic = async () => {");
    expect(gallery).toContain("await reindexAssets()");
    expect(gallery).toContain("补语义索引");
    expect(gallery).toContain("已唤醒语义索引补齐");
    expect(gallery).toContain("语义索引已是最新：没有待补的资产。");
  });

  it("与「构建视觉索引」并存且各走各的端点（不许互相顶替）", () => {
    expect(gallery).toContain("构建视觉索引");
    expect(gallery).toContain("await indexVisualGenerations(repoIds, embed");
    expect(gallery).toContain("与「构建视觉索引」是两条链");
  });

  it("在途时菜单项禁用并计入维护忙状态", () => {
    expect(gallery).toContain("disabled={semanticReindexing}");
    expect(gallery).toContain("补语义索引（进行中）");
    expect(gallery).toMatch(/const maintBusy = .*semanticReindexing/);
  });
});
