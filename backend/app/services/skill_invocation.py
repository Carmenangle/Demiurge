"""技能斜杠调用（2026-11-17）：`/技能名 + 任务内容` → 零 LLM 确定性装载。

像其他 harness 一样显式调用技能：前缀 `/token` 解析 → 匹配固化技能库
（agent_knowledge 带 skill frontmatter 的文档）或已启用技能扩展（skills.json）→
命中则把技能全文预装载进 fabric 上下文、声明工具解锁进能力面，剩余文本作为任务输入。

两条 fail-safe 红线（与「路由界限」误判方向一致）：
- 未命中 / 歧义（多个候选）→ None，放行原文交常规路由，**绝不吞掉路径样文本**
  （`/foo/bar`、`D:/x`、`http://…` 都不构成调用）；
- 只认显式名字匹配，不做语义猜测——确定性是斜杠调用相对语义触发的全部价值。

纯逻辑模块：匹配只读 agent_knowledge.list_docs / skills_store.load_skills，
不依赖 ctx；plan 路由可用性由 supervisor 侧夹（命中≠一定放行）。
"""
from __future__ import annotations

import re

# token 不含空白/斜杠/反斜杠/冒号（半角+全角）：避免把路径、盘符、URL 当技能名。
# 分隔符接受空白或全角冒号（中文用户常打 `/技能名：内容`）；rest 可空。
_SLASH_RE = re.compile(r"^/([^\s/\\:：]+)(?:[\s：]+([\s\S]*))?$")


def parse(text: str) -> tuple[str, str] | None:
    """拆 `/token` + rest。非斜杠前缀 / 路径样文本 → None；rest 缺省为空串。"""
    m = _SLASH_RE.match(str(text or "").strip())
    if not m:
        return None
    return m.group(1), (m.group(2) or "").strip()


def _candidates() -> list[dict]:
    """可调用技能候选：固化技能文档（带 skill 头）+ 已启用技能扩展（含纯提示词）。

    显式调用是用户意图，故扩展技能不限契约技能——纯提示词技能也能被 `/名字` 装载。
    每个候选 keys 为小写名字集合（固化＝文件主名+skill slug；扩展＝name+id）。
    """
    from app.services import agent_knowledge, skills_store

    out: list[dict] = []
    for doc in agent_knowledge.list_docs():
        slug = str(doc.get("skill") or "").strip()
        if not slug:
            continue  # 无 skill 头＝普通常驻知识，不是可调用技能
        stem = str(doc.get("name") or "").strip()
        keys = {k.lower() for k in (stem, slug) if k}
        if not keys:
            continue
        out.append({"keys": keys, "source": "knowledge", "name": stem, "skill": slug,
                    "label": stem or slug, "tools": list(doc.get("tools") or [])})
    for s in skills_store.load_skills():
        if not s.get("enabled"):
            continue
        sid = str(s.get("id") or "").strip()
        sname = str(s.get("name") or "").strip()
        keys = {k.lower() for k in (sname, sid) if k}
        if not keys:
            continue
        out.append({"keys": keys, "source": "extension", "name": sid or sname,
                    "label": sname or sid, "tools": list(s.get("tools") or [])})
    return out


def _match(token: str, candidates: list[dict]) -> dict | None:
    """先精确（大小写不敏感），唯一命中才用；否则退唯一前缀命中。多义/零命中 → None。"""
    t = token.lower()
    exact = [c for c in candidates if t in c["keys"]]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    prefix = [c for c in candidates if any(k.startswith(t) for k in c["keys"])]
    return prefix[0] if len(prefix) == 1 else None


def resolve(text: str) -> dict | None:
    """解析并匹配技能调用。命中返回 slim 标记（本地知识技能附现有 skill ID）；否则 None。

    标记不含正文（正文由 load_body 按 source+name 现读）——便于随 checkpoint 持久化，
    续跑时只凭它恢复能力面解锁，不必把技能全文塞进断点。
    """
    parsed = parse(text)
    if parsed is None:
        return None
    token, rest = parsed
    if not token:
        return None
    hit = _match(token, _candidates())
    if hit is None:
        return None
    return {"source": hit["source"], "name": hit["name"], "label": hit["label"],
            "tools": hit["tools"], "rest": rest, **({"skill": hit["skill"]} if hit.get("skill") else {})}


def load_body(invoked: dict) -> str:
    """按标记现读技能正文：固化＝read_doc 去头正文；扩展＝prompt_fragment。读失败回空串。"""
    source = str(invoked.get("source") or "")
    name = str(invoked.get("name") or "")
    if not name:
        return ""
    if source == "knowledge":
        from app.services import agent_knowledge
        try:
            return str(agent_knowledge.read_doc(name).get("content") or "")
        except (FileNotFoundError, ValueError, OSError):
            return ""
    if source == "extension":
        from app.services import skills_store
        for s in skills_store.load_skills():
            if s.get("id") == name or s.get("name") == name:
                return str(s.get("prompt_fragment") or "")
    return ""
