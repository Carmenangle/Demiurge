"""缺失节点包的联网仓库推荐（市场搜不到时的兜底）。

真实失败路径：AI 搭工作流输出了本机没装、市场清单里也没有的节点包，
用户此前只能自己去找 GitHub 地址。这里钉住：
- 搜索结果里的 git 地址必须归一成 install-tracked 能直接消费的 HTTPS 仓库根地址
  （.git 后缀 / 尾斜杠 / blob 子路径 / www 前缀都要收口），非白名单主机一律拒；
- 伪装主机（github.com.evil.com）、非仓库路径（github.com/topics/…）不得入选；
- 摘要里内嵌的仓库地址也要能提取；同仓库去重；
- 排序：仓库名命中节点名的排前；有相关候选时丢弃零分候选；整批零命中＝该源失败
  （返回空以触发 ddg 回落），不拿 ComfyUI 主仓库充数（真机实锤的放松查询陷阱）；
- bing-cn 搜不到可用候选时回落 ddg（moegirl 是 ACG 百科，不参与仓库搜索）；
- 路由边界：空/超长节点名 400。
"""
import pytest

from app.services import node_repo_search as nrs
from app.services import web_search as ws


# ── URL 归一 / 安全边界 ──────────────────────────────────────

@pytest.mark.parametrize("raw, want", [
    ("https://github.com/acme/ComfyUI-Example.git", "https://github.com/acme/ComfyUI-Example"),
    ("https://github.com/acme/ComfyUI-Example/", "https://github.com/acme/ComfyUI-Example"),
    ("https://github.com/acme/ComfyUI-Example/blob/main/README.md",
     "https://github.com/acme/ComfyUI-Example"),
    ("https://www.github.com/acme/ComfyUI-Example", "https://github.com/acme/ComfyUI-Example"),
    ("https://gitlab.com/group/sub/ComfyUI-Example/-/tree/main",
     "https://gitlab.com/group/sub/ComfyUI-Example"),
    ("https://bitbucket.org/acme/example.git", "https://bitbucket.org/acme/example"),
])
def test_normalize_repo_url_收口到仓库根(raw, want):
    assert nrs.normalize_repo_url(raw) == want


@pytest.mark.parametrize("raw", [
    "http://github.com/acme/x",                      # 非 HTTPS（install_target 同口径）
    "https://evil.com/acme/x",                       # 非白名单主机
    "https://github.com.evil.com/acme/x",            # 伪装主机（后缀拼接）
    "https://github.com@evil.com/acme/x",            # 内嵌凭据式伪装
    "https://github.com/topics/comfyui",             # 非仓库路径（topics 不是 owner）
    "https://github.com/orgs/comfyui",               # 组织页不是仓库
    "https://github.com/acme",                       # 缺 repo 段
    "https://github.com/acme/..",                    # 越界目录名
    "https://github.com/search?q=comfyui",           # 搜索页
    "",
])
def test_normalize_repo_url_拒绝不可安装地址(raw):
    assert nrs.normalize_repo_url(raw) == ""


def test_白名单属主是node_update():
    """主机白名单只有一份（安装校验属主），推荐侧不得另立名单。"""
    from app.services import node_update
    assert nrs.GIT_HOSTS is node_update.GIT_HOSTS


# ── 候选提取 / 排序 ──────────────────────────────────────────

def test_提取摘要内嵌地址并去重():
    results = [
        {"title": "ComfyUI upscale 合集", "snippet": "推荐 https://github.com/acme/ComfyUI-Upscale 和 https://github.com/acme/ComfyUI-Upscale.git",
         "url": "https://blog.example.com/post"},
        {"title": "ComfyUI-Upscale", "snippet": "官方仓库", "url": "https://github.com/acme/ComfyUI-Upscale"},
    ]
    cands = nrs.repo_candidates("Upscale", results)
    urls = [c["url"] for c in cands]
    assert urls == ["https://github.com/acme/ComfyUI-Upscale"]  # 同仓库（含 .git 变体）只留一条
    # 结果页 URL 本身就是仓库时，标题用该结果标题（优于 owner/repo 兜底名）
    assert cands[0]["title"] == "ComfyUI-Upscale"


def test_仓库名命中节点名的排前():
    results = [
        {"title": "某博客", "snippet": "how to upscale images in comfyui",
         "url": "https://github.com/other/SomeRepo"},
        {"title": "ComfyUI-ImageUpscaleWithModel", "snippet": "model upscale",
         "url": "https://github.com/acme/ComfyUI-ImageUpscaleWithModel"},
    ]
    cands = nrs.repo_candidates("ImageUpscaleWithModel", results)
    assert cands[0]["url"] == "https://github.com/acme/ComfyUI-ImageUpscaleWithModel"


def test_有相关候选时丢弃零分候选():
    results = [
        {"title": "ComfyUI-ImageUpscaleWithModel", "snippet": "", "url": "https://github.com/acme/ComfyUI-ImageUpscaleWithModel"},
        {"title": "无关仓库", "snippet": "做饭教程", "url": "https://github.com/other/cooking"},
    ]
    cands = nrs.repo_candidates("ImageUpscaleWithModel", results)
    assert [c["url"] for c in cands] == ["https://github.com/acme/ComfyUI-ImageUpscaleWithModel"]


def test_整批无节点名命中返回空():
    """Bing 对生僻节点名会放松到 ComfyUI 主仓库（真机实锤）：零命中必须判空，
    等同该源失败以触发回落，而不是把主仓库当「相关推荐」给用户。"""
    results = [
        {"title": "GitHub - Comfy-Org/ComfyUI", "snippet": "The most powerful and modular AI engine",
         "url": "https://github.com/Comfy-Org/ComfyUI"},
        {"title": "仓库B", "snippet": "摘要B", "url": "https://github.com/b/repo-b"},
    ]
    assert nrs.repo_candidates("ZzzUnknownNode", results) == []
    assert nrs.repo_candidates("UltimateSDUpscale", results) == []


def test_候选数量封顶():
    results = [{"title": f"ComfyUI-Tool{i}", "snippet": "", "url": f"https://github.com/acme/ComfyUI-Tool{i}"}
               for i in range(12)]
    cands = nrs.repo_candidates("Tool", results, max_candidates=6)
    assert len(cands) == 6


def test_非git结果不产候选():
    results = [{"title": "必应", "snippet": "搜索引擎", "url": "https://cn.bing.com/search?q=x"}]
    assert nrs.repo_candidates("Anything", results) == []


# ── 搜索链 / 入参 ────────────────────────────────────────────

def test_search_repos_查询词与关闭散文过滤(monkeypatch):
    """节点名是 camelCase 专名，散文相关性过滤会把精确同名仓库误杀（token 对不上），
    必须关掉 web_search 内置过滤、由本服务的 git 域判据接管。"""
    seen = {}

    def fake_search(query, max_results=6, proxy="", provider=None, filter_relevance=True):
        seen.update(query=query, max_results=max_results, proxy=proxy,
                    provider=provider, filter_relevance=filter_relevance)
        return [{"title": "ComfyUI-Zzz", "snippet": "", "url": "https://github.com/acme/ComfyUI-Zzz"}]

    monkeypatch.setattr(ws, "web_search", fake_search)
    out = nrs.search_repos("Zzz", proxy="http://127.0.0.1:7897")
    assert seen["query"] == '"Zzz" ComfyUI custom node github'  # 节点名加引号前置（防 Bing 放松）
    assert seen["proxy"] == "http://127.0.0.1:7897"
    assert seen["filter_relevance"] is False
    assert seen["provider"] == "bing-cn"          # 显式源，链路由本服务控制
    assert out["provider"] == "bing-cn"
    assert out["candidates"][0]["url"] == "https://github.com/acme/ComfyUI-Zzz"


def test_bing无候选时回落ddg(monkeypatch):
    calls = []

    def fake_search(query, max_results=6, proxy="", provider=None, filter_relevance=True):
        calls.append(provider)
        if provider == "bing-cn":
            return [{"title": "无关", "snippet": "", "url": "https://cn.bing.com/"}]
        return [{"title": "ComfyUI-Zzz", "snippet": "", "url": "https://github.com/acme/ComfyUI-Zzz"}]

    monkeypatch.setattr(ws, "web_search", fake_search)
    out = nrs.search_repos("Zzz")
    assert calls == ["bing-cn", "ddg"]            # moegirl 是 ACG 百科，不参与
    assert out["provider"] == "ddg"
    assert len(out["candidates"]) == 1


def test_两源都无候选返回空(monkeypatch):
    monkeypatch.setattr(ws, "web_search", lambda *a, **k: [])
    out = nrs.search_repos("Zzz")
    assert out["candidates"] == []
    assert out["query"] == '"Zzz" ComfyUI custom node github'


def test_bing放松到主仓库时回落ddg(monkeypatch):
    """真机实锤路径：bing-cn 有结果但全是零命中的 ComfyUI 主仓库 → 必须继续试 ddg。"""
    calls = []

    def fake_search(query, max_results=6, proxy="", provider=None, filter_relevance=True):
        calls.append(provider)
        if provider == "bing-cn":
            return [{"title": "GitHub - Comfy-Org/ComfyUI", "snippet": "modular AI engine",
                     "url": "https://github.com/Comfy-Org/ComfyUI"}]
        return [{"title": "ComfyUI_UltimateSDUpscale", "snippet": "upscale",
                 "url": "https://github.com/ssitu/ComfyUI_UltimateSDUpscale"}]

    monkeypatch.setattr(ws, "web_search", fake_search)
    out = nrs.search_repos("UltimateSDUpscale")
    assert calls == ["bing-cn", "ddg"]
    assert out["provider"] == "ddg"
    assert out["candidates"][0]["url"] == "https://github.com/ssitu/ComfyUI_UltimateSDUpscale"


def test_空节点名不发起搜索(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("空节点名不应发起联网搜索")
    monkeypatch.setattr(ws, "web_search", boom)
    assert nrs.search_repos("   ")["candidates"] == []


# ── 路由边界 ─────────────────────────────────────────────────

def test_路由拒绝空或超长节点名():
    from fastapi import HTTPException
    from app.routers import node_manager
    for bad in ("", "   ", "x" * 121):
        with pytest.raises(HTTPException) as ei:
            node_manager.search_repos(node=bad)
        assert ei.value.status_code == 400


def test_路由透传strip后的节点名与代理(monkeypatch):
    from app.routers import node_manager
    seen = {}

    def fake(node, proxy=""):
        seen.update(node=node, proxy=proxy)
        return {"query": f"ComfyUI {node} github", "candidates": [], "provider": ""}

    monkeypatch.setattr(nrs, "search_repos", fake)
    out = node_manager.search_repos(node="  Zzz  ", proxy="http://127.0.0.1:7897")
    assert seen == {"node": "Zzz", "proxy": "http://127.0.0.1:7897"}
    assert out["candidates"] == []