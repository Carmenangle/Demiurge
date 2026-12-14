import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Folder, Plus } from "lucide-react";
import { PageShell, EmptyState } from "../components/layout/PageShell";
import { ConfirmModal, PromptModal } from "../components/Modal";
import { AssetFolderCards } from "../components/AssetFolderCards";
import { useRepos } from "../stores/repos";
import { resolvedEmbedModel, useSettings } from "../stores/settings";
import { type Generation } from "../api/ai/rag";
import { RepoGallery, type GenWithRepo } from "../components/RepoGallery";
import {
  createAssetGroup, deleteAssetGroup, listAssetFolders, listAssetGroups,
  moveAssetsToGroup, renameAssetGroup,
  type AssetFolderSummary, type AssetGroupSummary,
} from "../api/ai";
import {
  childFolderCards, childGroupCards, groupAncestorPath, groupFolderCards, repoFolderCards,
  repoGroupCards, mergeSameDirNames, sortFolderCards, type FolderCard,
} from "../lib/assetFolders";
import { focusToScope, type FocusScope } from "../lib/assetFocus";
import { repoChoicesFromRepos } from "../lib/repoPickTree";

// 资产库：全站聚合 + 文件夹式导航（2026-11-16）。
//
// 组织形态＝「仓库 → 小仓库 → 图」的默认树 + 用户自建「组」：
// - 根目录是顶层仓库文件夹与组文件夹（卡片左上角显示张数、封面取里面最新一张），
//   **文件夹下面直接接图片网格**（用户定案：首页也可以有图片，不是纯卡片页）；
// - 点进仓库文件夹看小仓库文件夹 + 直属图；点进组看子组文件夹 + 组内图；
// - 组中组可无限嵌套（组的 parent_id）；删中间层时子组上升到上一层，不陪葬；
// - 组是**虚拟文件夹**（转移而非复制）：删组/移出组，图回到所属仓库文件夹；
// - 没有任何产出的仓库默认不出现（空仓库不占位置）。
// ⚠ 2026-10-18 用户定案：上网素材**不并入本页**——素材归「上网素材」页管（文件/
// provenance/市场搜索）；其 RAG 资产记录仍在合成库 `repo_web-materials`（source=
// web/pixiv/danbooru），留作后续「上网素材页接检索」时复用，不进本聚合列表。

type Scope = FocusScope;   // 落点判定纯函数 focusToScope 在 lib/assetFocus（2026-11-18 归位）

type Dialog =
  | { kind: "new"; parentId: string; repoId?: string }
  | { kind: "rename"; card: FolderCard }
  | { kind: "delete"; card: FolderCard }
  | null;

export function AssetsView({ onSendToChat, onSendAsRecipe, onBatchSendToCanvas, focusAsset, onConsumeFocus }: {
  /** 传完整生成记录（此前只传 image_url ⇒ 溯源元数据在发送链路上丢失） */
  onSendToChat: (g: GenWithRepo) => void;
  onSendAsRecipe?: (g: GenWithRepo) => void;
  onBatchSendToCanvas?: (items: GenWithRepo[]) => void;
  /** 首页资产卡深链焦点（2026-11-18，一次性）：挂载即落组/作品 scope，并把资产交给画廊开详情弹窗 */
  focusAsset?: Generation | null;
  onConsumeFocus?: () => void;
}) {
  const { repos } = useRepos();
  const { settings } = useSettings();
  // embed 是派生对象：内联构造会让每次父级重渲染都换引用，下游 RepoGallery 的刷新 effect
  // 跟着重拉列表并闪骨架格（2026-11-16 用户报障：0 素材也时不时闪空格子）。
  const embed = useMemo(() => resolvedEmbedModel(settings), [settings]);
  const repoIds = useMemo(() => repos.map((r) => r.id), [repos]);
  const repoNames = useMemo(
    () => Object.fromEntries(repos.map((r) => [r.id, r.name])), [repos]);
  // 导入弹层的层级树：仓库 → 小仓库（父级/最近使用由 repoPickTree 组织）
  const repoChoices = useMemo(() => repoChoicesFromRepos(repos), [repos]);
  const repoSignature = repoIds.join(",");

  // 首页深链焦点：scope 与待打开的资产都在首帧取值（渲染期一次性），导航即落组/作品视图，不闪根目录
  const [scope, setScope] = useState<Scope>(() => focusToScope(focusAsset));
  const [focusGen, setFocusGen] = useState<Generation | null>(() => focusAsset ?? null);
  const [folders, setFolders] = useState<Record<string, AssetFolderSummary>>({});
  const [groups, setGroups] = useState<AssetGroupSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [dialog, setDialog] = useState<Dialog>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ msg: string; error?: boolean } | null>(null);
  const noteTimer = useRef<number | null>(null);

  const showNote = useCallback((msg: string, error = false) => {
    setNote({ msg, error });
    if (noteTimer.current) window.clearTimeout(noteTimer.current);
    noteTimer.current = window.setTimeout(() => setNote(null), error ? 6000 : 3000);
  }, []);
  useEffect(() => () => { if (noteTimer.current) window.clearTimeout(noteTimer.current); }, []);

  // 文件夹摘要 + 组列表（后端一次聚合：张数 + 最新封面）。出图后刷新封面/张数。
  const reload = useCallback(async () => {
    if (!repoSignature) { setLoading(false); return; }
    try {
      const [folderRes, groupRes] = await Promise.all([
        listAssetFolders(repoSignature.split(",")),
        listAssetGroups(),
      ]);
      setFolders(folderRes.items || {});
      setGroups(groupRes.items || []);
    } catch {
      // 后端离线/接口异常：保留上一次的卡片，不把整个资产库打成错误页
    } finally {
      setLoading(false);
    }
  }, [repoSignature]);

  useEffect(() => { setLoading(true); }, []);
  // 后台导入/归组不会发前端事件（例如一批跑完但页面没重挂）：切目录、切回窗口时补拉一次，
  // 免得父页面卡片停在旧张数（2026-11-16 用户报障：组里已 538，父页面还画着 400）。
  const scopeSig = scope.kind === "group" ? `g:${scope.groupId}`
    : scope.kind === "repo" ? `r:${scope.repoId}` : "root";
  useEffect(() => { void reload(); }, [reload, scopeSig]);
  useEffect(() => {
    const onFocus = () => { void reload(); };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [reload]);
  useEffect(() => {
    let timer = 0;
    const onSaved = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => { void reload(); }, 700);
    };
    window.addEventListener("laf-generation-saved", onSaved);
    return () => { window.clearTimeout(timer); window.removeEventListener("laf-generation-saved", onSaved); };
  }, [reload]);

  // 组被删/改名后当前 scope 可能已失效：回根目录，别停在空视图里
  useEffect(() => {
    if (loading || scope.kind !== "group") return;
    if (!groups.some((g) => g.id === scope.groupId)) setScope({ kind: "root" });
  }, [groups, loading, scope]);

  // 深链焦点在挂载后到达（理论上只发生在已在资产库页时）：落 scope 并交给画廊，随即清空 App 的一次性状态
  useEffect(() => {
    if (!focusAsset) return;
    setScope(focusToScope(focusAsset));
    setFocusGen(focusAsset);
    onConsumeFocus?.();
  }, [focusAsset, onConsumeFocus]);

  // 根目录＝顶层仓库卡 + 归属根目录的组卡；同目录同名才合并（2026-12-02 用户语义：
  // 「同一文件夹目录下不会有两个同名文件夹」，跨目录同名互不相干）。
  const rootCards = useMemo(
    () => sortFolderCards(mergeSameDirNames(
      repoFolderCards(repos, folders),
      groupFolderCards(groups, repoIds),
    )),
    [repos, folders, groups, repoIds]);

  const repoScope = scope.kind === "repo" || scope.kind === "repoGroup"
    ? repos.find((r) => r.id === scope.repoId) : undefined;
  const parentRepo = repoScope?.parentId ? repos.find((r) => r.id === repoScope.parentId) : undefined;
  const groupScope = scope.kind === "group" || scope.kind === "repoGroup"
    ? groups.find((g) => g.id === scope.groupId) : undefined;
  // 仓库视图的卡片区：直属子仓库 + 归属本仓库的顶层组（2026-11-25）。
  // 组卡带「组」标签、右上角可改名/删组；点进去是组视图（组内图可来自任意仓库）。
  const repoFolderAndGroups = useMemo(
    () => (scope.kind === "repo"
      // 同目录同名合并（2026-12-02）：本仓库视图里「子文件夹」与「挂在本仓库的组」同名 ⇒ 合成一张卡
      ? sortFolderCards(mergeSameDirNames(
        childFolderCards(repos, scope.repoId, folders),
        repoGroupCards(groups, scope.repoId, repoIds),
      ))
      : []),
    [repos, folders, groups, scope, repoIds]);
  const childGroups = useMemo(
    () => (scope.kind === "group" ? sortFolderCards(childGroupCards(groups, scope.groupId)) : []),
    [groups, scope]);

  const openFolder = (card: FolderCard) => {
    // 同目录同名合并卡：进 union 视图（子仓库未归组图 + 同名组图同屏）
    if (card.kind === "repo" && card.mergedGroupId) {
      setScope({ kind: "repoGroup", repoId: card.id, groupId: card.mergedGroupId });
      return;
    }
    setScope(card.kind === "repo" ? { kind: "repo", repoId: card.id } : { kind: "group", groupId: card.id });
  };

  // 新建组：根目录/仓库视图/组内新建、以及图片网格「批量转移到组」共用同一条链路（唯一写入口）。
  // repoId 非空＝挂在那个仓库视图下（如「anima / 素材」）；子组忽略它、由后端继承父组归属。
  const createGroup = useCallback(async (
    name: string, parentId = "", repoId = "",
  ): Promise<AssetGroupSummary | null> => {
    try {
      const r = await createAssetGroup(name, parentId, repoId);
      await reload();
      showNote(`已新建组「${r.group.name}」${repoId && !parentId ? "（在本仓库下）" : ""}`);
      return r.group;
    } catch (e) {
      showNote(`新建组失败：${(e as Error).message}`, true);
      return null;
    }
  }, [reload, showNote]);

  const moveToGroup = useCallback(async (ids: string[], groupId: string) => {
    const r = await moveAssetsToGroup(ids, groupId);
    await reload();
    return r.moved;
  }, [reload]);

  const doRenameGroup = async (name: string) => {
    if (!dialog || dialog.kind !== "rename") return;
    setBusy(true);
    try {
      await renameAssetGroup(dialog.card.id, name);
      setDialog(null);
      await reload();
      showNote(`组已重命名为「${name}」`);
    } catch (e) {
      showNote(`重命名失败：${(e as Error).message}`, true);
    } finally {
      setBusy(false);
    }
  };

  const doDeleteGroup = async () => {
    if (!dialog || dialog.kind !== "delete") return;
    setBusy(true);
    try {
      const r = await deleteAssetGroup(dialog.card.id);
      if (scope.kind === "group" && scope.groupId === dialog.card.id) setScope({ kind: "root" });
      setDialog(null);
      await reload();
      const extra = r.reparented ? `，${r.reparented} 个子组移到上一层` : "";
      showNote(`已删除组「${dialog.card.name}」，${r.released} 张图回到所属仓库文件夹${extra}`);
    } catch (e) {
      showNote(`删除组失败：${(e as Error).message}`, true);
    } finally {
      setBusy(false);
    }
  };

  const crumbs: { label: string; onClick?: () => void }[] = [{ label: "资产库", onClick: () => setScope({ kind: "root" }) }];
  if (scope.kind === "group") {
    const path = groupAncestorPath(groups, scope.groupId);
    // 归属仓库在组路径之前（资产库 / anima / 素材）：组挂在仓库下时，面包屑要能一级点回仓库
    const top = path[0];
    const homeRepo = top && !top.parent_id && top.repo_id
      ? repos.find((r) => r.id === top.repo_id) : undefined;
    if (homeRepo) {
      crumbs.push({ label: homeRepo.name, onClick: () => setScope({ kind: "repo", repoId: homeRepo.id }) });
    }
    path.forEach((group, i) => crumbs.push({
      label: group.name,
      onClick: i < path.length - 1 ? () => setScope({ kind: "group", groupId: group.id }) : undefined,
    }));
    if (path.length === 0) crumbs.push({ label: "组" });
  }
  if (scope.kind === "repo" || scope.kind === "repoGroup") {
    if (parentRepo) {
      crumbs.push({ label: parentRepo.name, onClick: () => setScope({ kind: "repo", repoId: parentRepo.id }) });
    }
    if (scope.kind === "repoGroup") {
      // 合并视图：文件夹名已代表「子文件夹 + 同名组」，不再重复追加组名
      crumbs.push({ label: repoScope?.name || groupScope?.name || "文件夹",
        onClick: () => setScope({ kind: "repo", repoId: scope.repoId }) });
    } else {
      crumbs.push({ label: repoScope?.name || "仓库" });
    }
  }

  // 深链焦点消费回调（稳定引用：RepoGallery 的打开 effect 以它为依赖，别让它每次渲染换身份）
  const releaseFocus = useCallback(() => setFocusGen(null), []);

  const gallery = (props: {
    repoIds: string[]; groupId?: string; groupName?: string; ungroupedOnly?: boolean;
    newGroupRepoId?: string;
    /** 同目录同名合并视图（2026-12-02）：显示「未归组图 + 这些组内的图」的并集 */
    includeGroupIds?: string[];
  }) => (
    <RepoGallery
      repoIds={props.repoIds}
      embed={embed}
      repoNames={repoNames}
      repoChoices={repoChoices}
      hideTitle
      enhanced
      onSendToChat={onSendToChat}
      onSendAsRecipe={onSendAsRecipe}
      onBatchSendToCanvas={onBatchSendToCanvas}
      groupId={props.groupId}
      groupName={props.groupName}
      ungroupedOnly={props.ungroupedOnly}
      includeGroupIds={props.includeGroupIds}
      newGroupRepoId={props.newGroupRepoId}
      assetGroups={groups}
      onMoveToGroup={moveToGroup}
      onCreateGroup={createGroup}
      focusGen={focusGen}
      onFocusOpened={releaseFocus}
    />
  );

  return (
    <PageShell
      title={<>生成内容<span className="page-title-hint">资产库</span></>}
      actions={scope.kind === "root" ? (
        <button className="btn primary" onClick={() => setDialog({ kind: "new", parentId: "" })}
          title="新建组：把不同仓库/小仓库的图收进一个虚拟文件夹（图仍在原处，可随时移出）">
          <Plus size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />新建组
        </button>
      ) : scope.kind === "group" ? (
        <button className="btn primary" onClick={() => setDialog({ kind: "new", parentId: scope.groupId })}
          title="在这个组里新建子组（组中组，可无限嵌套；组只是分类，不落盘）">
          <Plus size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />新建子组
        </button>
      ) : scope.kind === "repo" ? (
        <button className="btn primary"
          onClick={() => setDialog({ kind: "new", parentId: "", repoId: scope.repoId })}
          title="在这个仓库下新建组：组卡会出现在本文件夹里（可随时改名/删除；组只是分类，不落盘）">
          <Plus size={14} style={{ verticalAlign: "-2px", marginRight: 4 }} />新建组
        </button>
      ) : undefined}
    >
      {/* 空态只看真实仓库（repoIds 即全部真实仓库） */}
      {repos.length === 0 ? (
        <EmptyState>还没有任何仓库，生成的图片会自动出现在这里。</EmptyState>
      ) : (
        <>
          {note && (
            <div className={`asset-note ${note.error ? "is-error" : ""}`} role="status">{note.msg}</div>
          )}
          {scope.kind !== "root" && (
            <div className="asset-crumbs">
              {crumbs.map((crumb, i) => (
                <span key={`${crumb.label}-${i}`} className="asset-crumb-item">
                  {i > 0 && <span className="asset-crumb-sep">/</span>}
                  {crumb.onClick && i < crumbs.length - 1 ? (
                    <button className="asset-crumb" onClick={crumb.onClick}>{crumb.label}</button>
                  ) : (
                    <span className="asset-crumb-current"><Folder size={13} />{crumb.label}</span>
                  )}
                </span>
              ))}
              <span className="asset-crumb-hint">
                {scope.kind === "group"
                  ? "组：虚拟文件夹，可无限嵌套子组；删组/移出组都不删图"
                  : scope.kind === "repoGroup"
                    ? "合并视图：同一目录下同名的文件夹与组合为一张，这里显示全部图"
                    : "文件夹：张数不含已转移到组的图"}
              </span>
            </div>
          )}
          {/* 首页＝文件夹卡片 + 图片网格（用户定案：首页也可以有图片，工具栏常驻）。
              网格画「全部图片」（含已归组的图），文件夹卡片只算文件夹里的张数。 */}
          {scope.kind === "root" && (
            <>
              {rootCards.length > 0 && (
                <>
                  <div className="asset-section-title">文件夹（{rootCards.length}）</div>
                  <AssetFolderCards
                    cards={rootCards}
                    loading={loading}
                    onOpen={openFolder}
                    onNewGroup={() => setDialog({ kind: "new", parentId: "" })}
                    onRenameGroup={(card) => setDialog({ kind: "rename", card })}
                    onDeleteGroup={(card) => setDialog({ kind: "delete", card })}
                  />
                  <div className="asset-section-title">全部图片（含已归组的图）</div>
                </>
              )}
              {gallery({ repoIds })}
            </>
          )}
          {scope.kind === "repo" && (
            <>
              {repoFolderAndGroups.length > 0 && (
                <>
                  <div className="asset-section-title">子文件夹与组（{repoFolderAndGroups.length}）</div>
                  <AssetFolderCards cards={repoFolderAndGroups} onOpen={openFolder}
                    onRenameGroup={(card) => setDialog({ kind: "rename", card })}
                    onDeleteGroup={(card) => setDialog({ kind: "delete", card })}
                    onNewGroup={() => setDialog({ kind: "new", parentId: "", repoId: scope.repoId })} />
                </>
              )}
              {gallery({ repoIds: [scope.repoId], ungroupedOnly: true, newGroupRepoId: scope.repoId })}
            </>
          )}
          {scope.kind === "repoGroup" && (
            // 同目录同名合并视图（2026-12-02）：子文件夹未归组图 + 同名组图同屏（如 Anima/角色甲 4+6=10 张）
            gallery({
              repoIds: [scope.repoId],
              includeGroupIds: [scope.groupId],
              newGroupRepoId: scope.repoId,
            })
          )}
          {scope.kind === "group" && (
            <>
              {childGroups.length > 0 && (
                <>
                  <div className="asset-section-title">子组（{childGroups.length}）</div>
                  <AssetFolderCards cards={childGroups} onOpen={openFolder}
                    onRenameGroup={(card) => setDialog({ kind: "rename", card })}
                    onDeleteGroup={(card) => setDialog({ kind: "delete", card })}
                    onNewGroup={() => setDialog({ kind: "new", parentId: scope.groupId })}
                    newLabel="新建子组" />
                </>
              )}
              {gallery({ repoIds, groupId: scope.groupId, groupName: groupScope?.name || "" })}
            </>
          )}
        </>
      )}

      {/* 组名输入（新建/重命名共用 PromptModal；空名由 PromptModal 自身拦下） */}
      {dialog?.kind === "new" && (
        <PromptModal
          title={dialog.parentId
            ? "新建子组（组中组）"
            : dialog.repoId ? "新建组（挂在当前仓库下）" : "新建组（资产库虚拟文件夹）"}
          confirmText="创建"
          defaultValue="" onCancel={() => setDialog(null)}
          onConfirm={(value) => {
            const parentId = dialog.parentId;
            const repoId = dialog.repoId || "";
            setDialog(null);
            void createGroup(value, parentId, repoId);
          }} />
      )}
      {dialog?.kind === "rename" && (
        <PromptModal title={`重命名组「${dialog.card.name}」`} confirmText="保存"
          defaultValue={dialog.card.name} onCancel={() => setDialog(null)}
          onConfirm={(value) => { void doRenameGroup(value); }} />
      )}
      {dialog?.kind === "delete" && (
        <ConfirmModal
          title={`删除组「${dialog.card.name}」？`}
          message="只删除分组关系，不删图片文件：组里的图回到各自所属的仓库文件夹，子组移到上一层（不会被一起删除）。"
          confirmText="删除组" danger busy={busy}
          onCancel={() => setDialog(null)} onConfirm={() => { void doDeleteGroup(); }} />
      )}
    </PageShell>
  );
}
