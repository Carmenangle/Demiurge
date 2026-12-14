// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

// 2026-11-08 资产库导入：图片/视频可拖入（或从工具栏选择），落盘后把内嵌元信息
// （ComfyUI PNG / A1111 / EXIF / 视频容器标签）提取到提示词与生成参数。
// 按 JSX 区间锁关键接线，不做全文 grep——防止「写了但没接上」也绿。
const src = readFileSync("src/components/RepoGallery.tsx", "utf-8").replace(/\r\n/g, "\n");

describe("资产库导入（拖拽 + 选择）", () => {
  it("整页接收拖放：window 监听 + dragover preventDefault，drop 走 startImport（viaDrop）", () => {
    // 2026-11-16 用户报障：拖到组页面（面包屑/文件夹卡区域）没导进当前组。
    // 修法：监听从网格容器上移到 window，整页都是投放区，卸载即摘。
    expect(src).toContain('window.addEventListener("drop", onDrop)');
    expect(src).toContain('window.addEventListener("dragover", onDragOver)');
    expect(src).toContain("e.preventDefault();   // 必须");
    expect(src).toContain("startImportRef.current(Array.from(dt.files || []), true)");
    expect(src).not.toContain("dragHasFiles(e)");   // 旧容器级接线已移除
  });

  it("拖入文件夹时递归展开（Explorer 只给无扩展名的目录占位）", () => {
    // 2026-11-16 用户报障：把图片拖进组里蓝框亮了但什么都不发生。
    // 真因：拖目录时 dataTransfer.files 只有一个目录占位，被扩展名过滤整批丢掉。
    expect(src).toContain("const entries = droppedFileEntries(dt);");
    expect(src).toContain("!entries.some((entry) => entry.isDirectory)");
    expect(src).toContain("void folderDropRef.current(entries);");
    expect(src).toContain("const { files, capped } = await expandDroppedEntries([dir], dropKeep);");
    expect(src).toContain("里没有图片/视频文件（同名 .txt 可作提示词一起收）");
    // entry 只能在 drop 事件同步阶段取，异步阶段再取拿不到
    expect(src.indexOf("const entries = droppedFileEntries(dt);"))
      .toBeLessThan(src.indexOf("void folderDropRef.current(entries);"));
  });

  it("文件夹＝组：按文件夹名在当前位置建组并归入；同层同名复用（不堆重复组）", () => {
    // 2026-11-16 用户定案：「将文件夹拖进去＝创建个组，组下放那么多内容」
    // 组视图＝当前组的子组，根目录＝顶层组；文件仍落真实仓库，导完归入该组。
    expect(src).toContain('const parentId = groupId || "";');
    // 2026-11-25：顶层同名复用按归属仓库分区；新建时把当前仓库带下去（挂在 anima 下）
    expect(src).toContain("findSiblingGroup(assetGroups, parentId, name, newGroupRepoId)");
    expect(src).toContain("target = await onCreateGroup(name, parentId, newGroupRepoId || undefined)");
    expect(src).toContain("await runImportCore(repo, files, { groupId: target.id, groupName: target.name });");
    expect(src).toContain("for (const dir of dirs) await importFolderAsGroup(dir);");
    // 归组目标可覆盖：文件夹=组时归入新组，而不是当前组；散文件仍归当前组
    expect(src).toContain("const destGroupId = opts?.groupId ?? groupId;");
    expect(src).toContain("grouped = await onMoveToGroup(newIds, destGroupId);");
    // 整个投放（展开+建组+分批）共用一个 busy 窗口
    expect(src).toContain("dropBusyRef.current = true;");
    expect(src).toContain("setImporting(false);");
  });

  it("导入中再拖不静默吞掉；拖拽导入有开始反馈", () => {
    // 旧实现 `if (importing) return;` 是静默 no-op，用户看到的就是「什么都没发生」。
    expect(src).toContain("上一批还在导入，完成后再拖入或稍等片刻。");
    expect(src).toContain("正在导入 ${files.length} 个文件…");
  });

  it("大批量按媒体分批顺序导入，中断不回滚已导批次", () => {
    // 2026-11-16 用户报障：3000 图 + 3000 txt 单请求会撞 10 分钟超时且全程无进度。
    expect(src).toContain("planImportBatches(media, sidecars)");
    expect(src).toContain("正在分批导入 ${files.length} 个文件（共 ${plan.length} 批）…");
    expect(src).toContain("正在导入第 ${i + 1}/${plan.length} 批（已导入 ${ok} 个）…");
    expect(src).toContain("已导入 ${ok} 个${revivedNote}后中断");
    // 媒体与同名 txt 必须同批（后端只在单请求内配对 txt）
    expect(src).toContain("const sidecars = files.filter((f) => IMPORT_PROMPT_EXT.test(f.name));");
  });

  it("重拖回收站里的图＝显式恢复：单独计数并提示，不混进「已存在跳过」", () => {
    // 2026-11-16 用户报障：2793 被删后重拖整包却没回来（盘上有图、记录还在回收站）。
    expect(src).toContain("revived += r.revived ?? r.items.filter((it) => it.revived).length;");
    expect(src).toContain("const skippedDup = Math.max(0, duplicates - revived);");
    expect(src).toContain("恢复 ${revived} 个原在回收站的文件");
    // 去重口径＝同名同字节：异名同字节照常导入，不再有「异名同图并进了谁」的对子回执
    expect(src).not.toContain("duplicatePairs");
  });

  it("同名不同内容暂停并四选一；覆盖/另存副本只重发冲突子集", () => {
    // 2026-11-16 用户定案：覆盖是不可逆操作，必须由用户选择，绝不自动做；
    // 内容相同的文件由服务端按 sha1 静默跳过，不会进这个弹窗。
    expect(src).toContain('destGroupId || "", "ask");');
    expect(src).toContain("const names = r.conflicts.map((c) => c.name);");
    expect(src).toContain("const choice = await askConflictChoice(names);");
    expect(src).toContain('if (choice === "cancel") { cancelled = true; break; }');
    expect(src).toContain('if (choice === "skip") { conflictsSkipped += names.length; continue; }');
    expect(src).toContain("pickConflictFiles(plan[i], names)");
    expect(src).toContain("取消导入");
    expect(src).toContain("另存副本（_2）");
    expect(src).toContain("覆盖＝用这次拖入的文件替换库里的同名文件");
  });

  it("超大拖放在遮罩上给替代路径；大批量不逐 item 探测 entry", () => {
    // 2026-11-16：3000/6000 个文件拖进来时鼠标显示禁止（WebView2 直接拒收投放）。
    expect(src).toContain("检测到 {dragCount} 个文件");
    expect(src).toContain("请改拖它们所在的文件夹");
    expect(src).toContain("ENTRY_PROBE_MAX_ITEMS");
    expect(src).toContain("dt.items.length > ENTRY_PROBE_MAX_ITEMS) return null");
  });

  it("工具栏有导入入口，文件选择器多选且收图片/视频与同名 txt", () => {
    expect(src).toContain('type="file" multiple accept="image/*,video/*,.txt,text/plain"');
    expect(src).toContain("importInputRef.current?.click()");
    expect(src).toContain('{importing ? "导入中…" : "导入"}');
  });

  it("单仓库无组直达；有组时按钮路径弹选择器；组视图唯一仓库直达；拖拽按默认仓库直达并归组", () => {
    expect(src).toContain('if (repoIds.length === 1 && (viaDrop || !importChoices.some((c) => c.kind === "group"))) {');
    expect(src).toContain('const groupRepo = memberRepos.length === 1 ? memberRepos[0] : "";');
    expect(src).toContain("if (viaDrop) { void runImport(fallback, batch); return; }");
    expect(src).toContain("const fallback = defaultImportRepo(importChoices, memberRepos);");
  });

  it("导入弹层是层级树：可展开/收起；底部有「导入当前组」并显示存放路径", () => {
    expect(src).toContain("repoPickTree(importChoices)");
    expect(src).toContain("setPickExpanded((prev) => {");
    expect(src).toContain("if (next.has(node.id)) next.delete(node.id); else next.add(node.id);");
    expect(src).toContain('aria-expanded={node.children.length > 0 ? expanded : undefined}');
    expect(src).toContain('{importing ? "导入中…" : pickGroup ? "导入并归组" : groupId ? "导入当前组" : "导入"}');
    expect(src).toContain(': pickTargetLabel ? ` · 存入 ${pickTargetLabel}` : ""}');
    expect(src).toContain("导入到哪个作品/组？");
  });

  it("选择树含自建组：选组解析物理仓库并导完归组，底栏披露存放与归组", () => {
    // 2026-11-18 用户报障：拖文件夹建的组（炼丹素材/厚涂精致）不在导入选项里。
    // 组与仓库混排进树；组是虚拟文件夹，物理存放按最近使用仓库解析（同拖拽进组口径）。
    expect(src).toContain("groupChoicesFromGroups(assetGroups)");
    expect(src).toContain('c.id === pickTarget && c.kind === "group"');
    expect(src).toContain("void runImport(pickGroupRepo, files, { groupId: pickGroup.id, groupName: pickGroup.name });");
    expect(src).toContain('→ 归入「${pickTargetLabel}」');
    expect(src).toContain("没有可用的作品仓库：请先创建一个作品再导入。");
  });

  it("选组/拖文件夹导入优先存回组已有图所在仓库，不认最近使用仓库堆跨仓库副本", () => {
    // 2026-11-20 用户报障：厚涂精致的 600 张在「原创」，重拖想覆盖 txt 却存进最近使用的
    // 「另一仓库」；去重只扫目标文件夹 ⇒ 扫不到原创那份 ⇒ 组内同名两份（600→824）。
    // 修法：组摘要带成员仓库 repo_ids，选组/拖拽/父组视图拖文件夹四个解析点都优先认它。
    expect(src).toContain("const groupRepoIds = (gid: string): string[] =>");
    expect(src).toContain("defaultImportRepo(importChoices, pickGroup.repoIds ?? [])");
    expect(src).toContain("...groupRepoIds(groupId),");
    expect(src).toContain("const targetRepos = (target.repo_ids ?? []).filter((id) => repoIds.includes(id));");
    expect(src).toContain("const repo = targetRepos.length ? defaultImportRepo(importChoices, targetRepos) : baseRepo;");
  });

  it("详情面板展示提取出的生成参数与负面提示词，来源标本地导入", () => {
    expect(src).toContain("const genMeta = active?.sourceMeta?.generation;");
    expect(src).toContain('label="采样器"');
    expect(src).toContain('label="采样步数"');
    expect(src).toContain("负面提示词（从文件元信息提取）");
    expect(src).toContain('active.source === "import" ? "本地导入"');
    expect(src).toContain("active.sourceMeta?.originalName");
  });

  it("库内图片拖回资产库自己：不亮投放遮罩、不触发导入（自己导入自己修复）", () => {
    // 2026-11-18 用户截图报障：详情大图长按拖动（原生拖拽，拖到资源管理器＝复制的
    // 保留功能），WebView2 为图片拖拽合成 File，types 含 Files → 整页遮罩亮起，
    // 松手走导入链多出一份资产（异名绕过同名同字节去重）。
    // 修法：dragstart 已给 local-view 图盖内部标记（lib/internalAssetDrag.ts），
    // hasFiles 门禁排除自家拖拽 → 不 preventDefault，浏览器默认「不可投放」，
    // 松手回弹零导入；外部文件拖入照常导入。
    expect(src).toContain('import { isInternalAssetDrag } from "../lib/internalAssetDrag";');
    expect(src).toContain('includes("Files") && !isInternalAssetDrag(e)');
  });
});
