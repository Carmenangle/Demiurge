"""技能扩展端点：列表/保存/重绑 MCP 依赖。前端设置页「技能扩展」用。

2026-11-17 第③刀：schema 升级到固化库同款契约（whenToUse+tools+trust 来源），
Smithery 技能的 dependsServers 真实绑定（添加服务器+probe 生成 tools），不再只提示。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from app.services import mcp_capability, skills_store

router = APIRouter()


class Skill(BaseModel):
    id: str = ""
    name: str
    enabled: bool = True
    prompt_fragment: str = ""
    whenToUse: str = ""               # 触发场景（契约技能才进 fabric 目录）
    tools: list[str] = []             # 绑定的能力 op 名（含 mcp.<id>.<slug>）
    depends_servers: list[str] = []   # Smithery 依赖的服务器 qualifiedName（rebind 用）
    source: str = "local"
    trust: str = "user_managed"


@router.get("")
def list_skills() -> list[Skill]:
    return [Skill(**s) for s in skills_store.load_skills()]


@router.post("")
def save_skills(skills: list[Skill]) -> list[Skill]:
    saved = skills_store.save_skills([s.model_dump() for s in skills])
    return [Skill(**s) for s in saved]


# ===== Smithery 技能市场：浏览/一键添加 =====

def _skey() -> str:
    """Smithery Key 属主薄壳（2026-09-17 T6.3 与 mcp._smithery_key 一并收敛）。"""
    from app.services.repo_meta import setting_str_from_state
    return setting_str_from_state("smitheryKey")


@router.get("/smithery/search")
def smithery_search(q: str = "", page: int = 1, page_size: int = 20) -> dict:
    """搜索 Smithery 技能市场。registry 直连可达，不走代理。"""
    from app.services import smithery_client
    return smithery_client.search_skills(q, page, page_size, api_key=_skey())


class AddSkillRequest(BaseModel):
    namespace: str
    slug: str
    display_name: str = ""


@router.post("/smithery/add")
def smithery_add(req: AddSkillRequest) -> dict:
    """取技能详情的 prompt 存为本地技能，并**真实绑定**依赖的 MCP 服务器：
    服务器只添加不启用（trust=external_unreviewed），probe 取工具名生成 tools
    绑定；probe 失败如实报告（bindErrors），用户可日后启用服务器再点「重新绑定」。
    返回 {skills, dependsServers, addedServers, boundTools, bindErrors}。"""
    from app.services import smithery_client
    d = smithery_client.get_skill(req.namespace, req.slug, api_key=_skey())
    if not d.get("ok") or not d.get("skill"):
        return {"ok": False, "skills": [], "dependsServers": [], "addedServers": [],
                "boundTools": [], "bindErrors": [], "error": d.get("error", "获取技能失败")}
    sk = d["skill"]
    prompt = (sk.get("prompt") or "").strip()
    name = req.display_name or sk.get("displayName") or f"{req.namespace}/{req.slug}"
    if not prompt:
        return {"ok": False, "skills": [], "dependsServers": [], "addedServers": [],
                "boundTools": [], "bindErrors": [], "error": "该技能无提示词内容"}
    # 依赖的 MCP 服务器：字符串或对象列表都兼容，抽出 qualifiedName
    depends = []
    for s in (sk.get("servers") or []):
        if isinstance(s, str):
            depends.append(s)
        elif isinstance(s, dict):
            depends.append(s.get("qualifiedName") or s.get("displayName") or "")
    depends = [x for x in depends if x]
    bind = mcp_capability.bind_dependency_servers(depends, api_key=_skey())
    skills = skills_store.load_skills()
    skills.append({
        "name": name,
        "enabled": False,
        "prompt_fragment": prompt,
        "whenToUse": str(sk.get("description") or "").strip(),
        "tools": bind["tools"],
        "depends_servers": depends,
        "source": f"smithery:{req.namespace}/{req.slug}",
        "trust": "external_unreviewed",
    })
    saved = skills_store.save_skills(skills)
    return {"ok": True, "skills": saved, "dependsServers": depends,
            "addedServers": bind["servers"], "boundTools": bind["tools"],
            "bindErrors": bind["errors"], "error": ""}


class RebindRequest(BaseModel):
    skill_id: str


@router.post("/rebind")
def rebind_skills(req: RebindRequest) -> dict:
    """按技能的 depends_servers 重新探测并更新 tools 绑定（服务器须已配置；
    添加时 probe 失败/无 key 的场景，用户启用服务器后在此补齐）。"""
    skills = skills_store.load_skills()
    target = next((s for s in skills if str(s.get("id") or "") == req.skill_id), None)
    if target is None:
        return {"ok": False, "skills": skills, "boundTools": [], "bindErrors": [],
                "error": "技能不存在"}
    depends = [str(x) for x in (target.get("depends_servers") or []) if str(x).strip()]
    if not depends:
        return {"ok": False, "skills": skills, "boundTools": [], "bindErrors": [],
                "error": "该技能没有声明 MCP 依赖"}
    bind = mcp_capability.bind_dependency_servers(depends, api_key=_skey())
    merged = list(target.get("tools") or [])
    for op in bind["tools"]:
        if op not in merged:
            merged.append(op)
    target["tools"] = merged
    saved = skills_store.save_skills(skills)
    return {"ok": True, "skills": saved, "boundTools": bind["tools"],
            "bindErrors": bind["errors"], "error": ""}
