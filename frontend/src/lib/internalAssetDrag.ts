// 库内图片原生拖拽的内部标记协议(2026-11-18)。
//
// 背景:资产库的图片是裸 <img>(详情大图/缩略图/文件夹卡封面/首页最近资产),
// 保留浏览器原生拖拽 = 长按拖到资源管理器可以直接复制导出(有意保留的功能)。
// 但 WebView2 会为图片拖拽合成一个 File,资产库自己的整页投放区
// (RepoGallery 的 window 级监听,门禁 types.includes("Files"))把它当外部文件,
// 一松手就走导入链 → 「自己导入自己」多出一份资产(2026-11-18 用户截图报障)。
//
// 解法:dragstart 捕获阶段给 src 为 local-view 的 <img> 盖上自定义 MIME 标记,
// 投放区在 dragenter/dragover 阶段读 types 即可判定「这是自家图」→ 不亮遮罩、
// 不 preventDefault → 浏览器默认「不可投放」,松手回弹,零导入。
// 只 addData 不 preventDefault:拖到外部(资源管理器等)照常复制导出。
//
// 协议唯一属主 = 本文件;后端真源是 view_urls.LOCAL_VIEW_PATH
// (backend/app/services/view_urls.py),wire 为根相对形态(不烧 origin 进存档)。

/** 自定义拖拽标记 MIME(同文档拖拽全程可读;跨窗口拖拽不保证,本应用为单窗口)。 */
export const INTERNAL_ASSET_DRAG_TYPE = "application/x-demiurge-asset";

// 威胁模型说明(2026-11-18 审计 P3 登记):标记值是根相对 local-view URL(含
// path=<本机磁盘路径>)。同文档内 drop 端只读 types 不读值;但用户把图拖进**另一个
// 浏览器窗口/网页**并在那里松手时,目标页可在 drop 阶段 getData 读到该值 ⇒ 泄露
// 服务端口与盘符路径(需用户主动跨窗口拖拽,风险很低)。可接受;若将来要根治,把值
// 改成资产 id(前端可反查 URL),types 判定不受影响。

/** local-view 取图地址的特征段,与后端 view_urls.LOCAL_VIEW_PATH 对齐。 */
const LOCAL_VIEW_MARK = "/api/comfyui/local-view?path=";

/** 从 img src(绝对或根相对)提取根相对 local-view URL;非 local-view 返回 null。 */
export function localViewUrl(src: string): string | null {
  const i = src.indexOf(LOCAL_VIEW_MARK);
  return i < 0 ? null : src.slice(i);
}

/** dragstart 盖章:库内图片的原生拖拽加上内部标记(其余目标 no-op)。 */
export function stampInternalAssetDrag(e: DragEvent): void {
  const img = e.target;
  const src = img instanceof HTMLImageElement ? img.currentSrc || img.src : "";
  const url = src ? localViewUrl(src) : null;
  if (url) e.dataTransfer?.setData(INTERNAL_ASSET_DRAG_TYPE, url);
}

/** 该拖拽是否为库内图片的自家拖拽(dragenter/dragover/drop 阶段均可判,只看 types)。 */
export function isInternalAssetDrag(e: DragEvent): boolean {
  return Array.from(e.dataTransfer?.types || []).includes(INTERNAL_ASSET_DRAG_TYPE);
}

/** 全局安装 dragstart 盖章监听(捕获阶段,一次覆盖全部库内可拖图),返回清理函数。 */
export function installInternalAssetDragStamp(): () => void {
  const onDragStart = (e: DragEvent) => stampInternalAssetDrag(e);
  document.addEventListener("dragstart", onDragStart, true);
  return () => document.removeEventListener("dragstart", onDragStart, true);
}
