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
    expect(src).toContain("findSiblingGroup(assetGroups, parentId, name)");
    expect(src).toContain("target = await onCreateGroup(name, parentId)");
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

  it("单仓库直达；组视图唯一仓库直达；拖拽按默认仓库直达并归组", () => {
    expect(src).toContain("if (repoIds.length === 1) { void runImport(repoIds[0], batch); return; }");
    expect(src).toContain('const groupRepo = memberRepos.length === 1 ? memberRepos[0] : "";');
    expect(src).toContain("if (viaDrop) { void runImport(fallback, batch); return; }");
    expect(src).toContain("const fallback = defaultImportRepo(importChoices, memberRepos);");
  });

  it("导入弹层是层级树：可展开/收起；底部有「导入当前组」并显示存放路径", () => {
    expect(src).toContain("repoPickTree(importChoices)");
    expect(src).toContain("setPickExpanded((prev) => {");
    expect(src).toContain("if (next.has(node.id)) next.delete(node.id); else next.add(node.id);");
    expect(src).toContain('aria-expanded={node.children.length > 0 ? expanded : undefined}');
    expect(src).toContain('{importing ? "导入中…" : groupId ? "导入当前组" : "导入"}');
    expect(src).toContain("{pickTargetLabel ? ` · 存入 ${pickTargetLabel}` : \"\"}");
    expect(src).toContain("导入到哪个作品？");
  });

  it("详情面板展示提取出的生成参数与负面提示词，来源标本地导入", () => {
    expect(src).toContain("const genMeta = active?.sourceMeta?.generation;");
    expect(src).toContain('label="采样器"');
    expect(src).toContain('label="采样步数"');
    expect(src).toContain("负面提示词（从文件元信息提取）");
    expect(src).toContain('active.source === "import" ? "本地导入"');
    expect(src).toContain("active.sourceMeta?.originalName");
  });
});
