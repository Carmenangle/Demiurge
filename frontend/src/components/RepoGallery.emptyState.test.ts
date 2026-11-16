// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

// 2026-10-26 手机端「生成内容」空态：整条工具栏（含「同步体检」）挂在 items.length > 0 上，
// 于是「图已在磁盘、索引里没有」这台设备上最常见的坏状态，页面上一个自救入口都没有。
// 2026-10-29 同一个门控的第二例：切到本来就没有资产的「视频／音频」分类，工具栏连同分类
// 按钮一起消失，用户被锁在空态里回不去 ⇒ 门控拆掉，工具栏常驻。
// 这里按 JSX 区间锁，不做全文 grep——按钮写在工具栏里也算 grep 命中，等于没锁。

const src = readFileSync("src/components/RepoGallery.tsx", "utf-8").replace(/\r\n/g, "\n");

function emptyStateBlock(): string {
  const start = src.indexOf("items.length === 0 ? (");
  expect(start, "找不到空态分支（items.length === 0）").toBeGreaterThanOrEqual(0);
  const end = src.indexOf(") : filtered.length === 0 ? (", start);
  expect(end, "空态分支结构变了（后面的 filtered 分支没找到）").toBeGreaterThan(start);
  return src.slice(start, end);
}

describe("资产库空态必须可自救", () => {
  it("空态分支里有「同步体检」入口，且只在 enhanced（资产库总页）出现", () => {
    const block = emptyStateBlock();
    expect(block).toContain("enhanced &&");
    expect(block).toContain("setShowSync(true)");
    expect(block).toContain("同步体检");
  });

  it("空态文案跟着媒体分类走——视频/音频分类下不能说「还没有生成记录」", () => {
    expect(emptyStateBlock()).toContain("MEDIA_KIND_LABEL[mediaFilter]");
  });

  it("工具栏只按 enhanced 门控，不再挂 items.length（否则空分类把分类按钮自己吃掉）", () => {
    const at = src.indexOf('<div className="asset-toolbar-sticky">');
    expect(at, "找不到资产库工具栏").toBeGreaterThanOrEqual(0);
    const guard = src.slice(src.lastIndexOf("{enhanced", at), at);
    expect(guard.trim()).toBe("{enhanced && (");
    expect(src).not.toContain("items.length > 0 && (");
  });

  it("媒体分类分段控件在工具栏里（常驻才切得回来）", () => {
    const at = src.indexOf('<div className="asset-toolbar-sticky">');
    const seg = src.indexOf('aria-label="媒体类型"');
    expect(seg).toBeGreaterThan(at);
    expect(seg).toBeLessThan(src.indexOf("第二行 · 筛选与维护"));
  });
});

// 2026-11-16 用户报障：生成内容页即使 0 张素材，也会时不时闪出一排正方形空占位格又消失。
// 根因＝骨架屏挂在裸 `loading` 上，而 `loading` 在同一作用域的每次后台刷新也会翻转；
// 触发源是 RepoGallery 刷新 effect 依赖了 `embed` 对象身份（AssetsView 内联构造，每次
// 父级重渲染都是新引用）＋空库 800ms 重试再闪一次。
describe("空库不许反复闪骨架格", () => {
  it("骨架屏只在作用域/筛选真正变化后的首次取数出现", () => {
    expect(src).toContain("const viewSig = `${key}|${mediaFilter}`");
    expect(src).toContain('const [loadedSig, setLoadedSig] = useState("")');
    expect(src).toContain("setLoadedSig(viewSig)");
    expect(src).toContain("{loading && loadedSig !== viewSig ? (");
    expect(src).not.toContain("{loading ? (");
  });

  it("embed 用内容签名进依赖——父级重渲染不再触发重拉", () => {
    expect(src).toContain("const embedKey = JSON.stringify(embed)");
    expect(src).toContain("}, [key, embedKey, fullyLoaded]");
    expect(src).toContain("}, [semanticMode, tagQuery, key, embedKey]");
    expect(src).not.toContain("}, [key, embed, fullyLoaded]");
  });

  it("AssetsView 传下来的 embed 用 useMemo 稳定引用", () => {
    const view = readFileSync("src/views/PlaceholderViews.tsx", "utf-8").replace(/\r\n/g, "\n");
    expect(view).toContain("const embed = useMemo(() => resolvedEmbedModel(settings), [settings])");
  });
});

// 2026-11-16 用户报障：组视图已经是 538 张，父页面「炼丹素材」的组卡片还写着 400 张。
// 后端 /rag/asset-groups/list 是实时聚合（无缓存），400 只是页面没刷新——后台导入/归组
// 不产生前端事件。修法：切目录（scope 变化）与窗口重新获得焦点时补拉一次摘要。
describe("组卡片张数跟着后台变化补拉", () => {
  const view = readFileSync("src/views/PlaceholderViews.tsx", "utf-8").replace(/\r\n/g, "\n");

  it("切目录补拉文件夹/组摘要", () => {
    expect(view).toContain('const scopeSig = scope.kind === "group" ? `g:${scope.groupId}`');
    expect(view).toContain("useEffect(() => { void reload(); }, [reload, scopeSig])");
  });

  it("窗口重新获得焦点也补拉（切出去看导入进度再切回来）", () => {
    expect(view).toContain('window.addEventListener("focus", onFocus)');
  });
});
