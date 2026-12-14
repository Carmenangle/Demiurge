"""缺失节点包的联网仓库推荐（市场搜不到时的兜底）。

AI 搭工作流的节点知识只来自本机已装节点（node_index RAG）；市场（ComfyUI-Manager
清单）也没有的包，此前只能让用户自己去找 GitHub 地址。本服务用既有 web_search 搜
「ComfyUI <节点名> github」，从结果里提取 git 仓库候选，归一成 install-tracked
可直接消费的 HTTPS 仓库根地址。

边界：
- 只推荐候选，不安装。安装属主仍是 node_update.start_install（主机白名单 / 依赖
  预检 / 敏感依赖确认都在那里），本模块的主机白名单直接复用 node_update.GIT_HOSTS，
  不另立一份。
- 散文相关性过滤（web_search.filter_relevant）对 camelCase 节点名会误杀精确同名
  仓库（token 对不上），故关闭它、由本服务的 git 域判据（仓库名/摘要词命中）接管。
- 搜索源只用 bing-cn（国内直连）→ ddg（需代理）；moegirl 是 ACG 百科站内搜，
  不含 git 仓库，不参与。
"""
import re
from urllib.parse import urlparse

from app.services import web_search as ws
from app.services.node_update import GIT_HOSTS

# 仓库根之后的子资源路径段：截断到这里为止（owner/repo 保留，gitlab 子组也保留）。
# 只在第 3 段起生效——第 2 段是 repo 名本身，叫 "tree" 的仓库不能被误截。
_SUBPATH_MARKERS = {
    "blob", "tree", "raw", "issues", "pulls", "wiki", "releases", "tags", "commits",
    "compare", "actions", "packages", "projects", "discussions", "security", "pulse",
    "graphs", "network", "dependencies", "dependabot", "settings", "stargazers",
    "forks", "watchers", "branches", "milestones", "labels", "-", "activity",
    "codespaces", "deployments", "environments", "attestations", "blame", "history",
}
# 首段不是 owner 的站内路径（topics/orgs/…），整条不是仓库地址。
_NON_OWNER_SEGMENTS = {
    "topics", "orgs", "organizations", "explore", "marketplace", "settings",
    "notifications", "login", "join", "about", "pricing", "features", "apps",
    "sponsors", "collections", "events", "codespaces", "account", "users",
    "sessions", "site", "security", "enterprise", "trending", "readme", "gist",
    "new", "signup", "contact", "team", "mobile", "copilot", "education",
    "solutions", "open-source", "search", "dashboard", "stars", "repositories",
}
_GENERIC_TOKENS = {"comfyui", "comfy", "ui", "node", "nodes", "custom"}
_PROVIDERS = ("bing-cn", "ddg")
_TRAIL_PUNCT = ".,;:!?。，；：！？、"

_HOST_ALT = "|".join(re.escape(h) for h in sorted(GIT_HOSTS))
_URL_RE = re.compile(r"https?://(?:www\.)?(?:" + _HOST_ALT + r")/[^\s\"'<>()\[\]{}]+", re.I)
_CAMEL_RE = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
    r"|(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])")
_SEG_RE = re.compile(r"[A-Za-z0-9_.-]+")


def normalize_repo_url(raw: str) -> str:
    """把搜索结果里的 git 地址归一成仓库根 HTTPS 地址；不可安装/非仓库返回 ""。

    收口：.git 后缀、尾斜杠、www 前缀、blob/tree 等子路径、gitlab 子组（/-/ 之前）。
    拒绝：非 HTTPS、非白名单主机、伪装主机（github.com.evil.com / 内嵌凭据）、
    站内非仓库路径（topics/orgs/search）、越界目录名。与 install_target 同口径。
    """
    s = (raw or "").strip()
    if not s.lower().startswith("https://"):
        return ""
    parsed = urlparse(s)
    if parsed.username or parsed.password or parsed.port:
        return ""
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in GIT_HOSTS:
        return ""
    kept: list[str] = []
    for i, seg in enumerate(p for p in parsed.path.split("/") if p):
        if i >= 2 and seg.lower() in _SUBPATH_MARKERS:
            break
        kept.append(seg)
    if len(kept) < 2 or kept[0].lower() in _NON_OWNER_SEGMENTS:
        return ""
    if kept[1].lower().endswith(".git"):
        kept[1] = kept[1][:-4]
    if any(seg in {".", ".."} or not _SEG_RE.fullmatch(seg) for seg in kept):
        return ""
    return f"https://{host}/{'/'.join(kept)}"


def _words(text: str) -> list[str]:
    """camelCase / 下划线 / 连字符拆词（小写），供节点名↔仓库名命中判据。"""
    s = re.sub(r"[_\-.]+", " ", text or "")
    s = _CAMEL_RE.sub(" ", s)
    return [w.lower() for w in re.findall(r"[A-Za-z0-9]+", s) if len(w) >= 2]


def _name_tokens(node: str) -> set[str]:
    return {w for w in _words(node) if w not in _GENERIC_TOKENS}


def _repo_label(url: str) -> str:
    return url.split("//", 1)[-1].split("/", 1)[-1]


def _hits(tokens: set[str], cand: dict) -> int:
    """节点名命中量：仓库名命中权重 3，标题/摘要命中权重 1。

    comfy 域加成不参与「是否相关」判定——否则 Bing 放松查询返回的 ComfyUI 主仓库
    （对任何节点名都零命中）会靠 comfy 加成混成「相关推荐」（2026-11-17 真机实锤）。
    """
    repo_tokens = set(_words(urlparse(cand["url"]).path))
    ctx_tokens = set(_words(f"{cand['title']} {cand['snippet']}"))
    return 3 * len(tokens & repo_tokens) + len(tokens & ctx_tokens)


def _comfy_bonus(cand: dict) -> int:
    repo_tokens = set(_words(urlparse(cand["url"]).path))
    ctx_tokens = set(_words(f"{cand['title']} {cand['snippet']}"))
    return 1 if ({"comfyui", "comfy"} & (repo_tokens | ctx_tokens)) else 0


def repo_candidates(node: str, results: list[dict], max_candidates: int = 6) -> list[dict]:
    """从 web_search 结果提取 git 仓库候选：归一 → 去重 → 节点名命中排序 → 封顶。

    结果页 URL 本身就是仓库时用该结果标题；仅摘要内嵌的地址用 owner/repo 兜底名，
    之后若有结果页直接命中同仓库则升级标题。
    整批无节点名命中 → 返回空（等同该源失败，search_repos 据此回落下一源），
    不拿 ComfyUI 主仓库之类零命中结果充数。
    """
    tokens = _name_tokens(node)
    found: dict[str, dict] = {}
    order: list[str] = []

    def register(url: str, title: str, snippet: str, from_url: bool) -> None:
        if url not in found:
            found[url] = {"title": title, "url": url, "snippet": snippet[:200],
                          "_fallback": not from_url}
            order.append(url)
        elif from_url and found[url]["_fallback"]:
            found[url].update(title=title, snippet=snippet[:200], _fallback=False)

    for r in results:
        title = str(r.get("title") or "")
        snippet = str(r.get("snippet") or "")
        own = normalize_repo_url(str(r.get("url") or ""))
        if own:
            register(own, title or _repo_label(own), snippet, from_url=True)
        for text in (title, snippet):
            for m in _URL_RE.findall(text):
                u = normalize_repo_url(m.rstrip(_TRAIL_PUNCT))
                if u and u != own:
                    register(u, _repo_label(u), snippet, from_url=False)

    cands = [found[u] for u in order]
    for c in cands:
        c["_hits"] = _hits(tokens, c)
        c["_comfy"] = _comfy_bonus(c)
    cands = [c for c in cands if c["_hits"] > 0]
    cands.sort(key=lambda c: (-c["_hits"], -c["_comfy"]))  # 稳定排序：同分保持结果原序
    return [{"title": c["title"], "url": c["url"], "snippet": c["snippet"]}
            for c in cands[:max_candidates]]


def search_repos(node: str, proxy: str = "", max_candidates: int = 6) -> dict:
    """联网搜缺失节点包的 git 仓库候选。返回 {query, candidates, provider}。

    查询词把节点名**加引号前置**（2026-11-17 真机实验定案）：ComfyUI 前置时
    Bing CN 对生僻节点名静默放松到 ComfyUI 主仓库；引号强制精确匹配才命中真实仓库。
    bing-cn 无可用候选（含「有结果但零命中/提取不出 git 地址」）时回落 ddg；
    两源都无 → candidates 为空，前端提示用户手动找地址粘贴安装。
    """
    name = (node or "").strip()
    if not name:
        return {"query": "", "candidates": [], "provider": ""}
    query = f'"{name}" ComfyUI custom node github'
    for provider in _PROVIDERS:
        results = ws.web_search(query, max_results=8, proxy=proxy,
                                provider=provider, filter_relevance=False)
        cands = repo_candidates(name, results, max_candidates=max_candidates)
        if cands:
            return {"query": query, "candidates": cands, "provider": provider}
    return {"query": query, "candidates": [], "provider": ""}