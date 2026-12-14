"""技能扩展（Skills）持久化：读写 data/skills.json。

结构：[{id, name, enabled, prompt_fragment, whenToUse, tools, depends_servers,
source, trust}]。两条消费路径（2026-11-17 第③刀升级到固化库同款契约）：
- 纯提示词技能（无 whenToUse/tools）：启用后拼进对话智能体 system_prompt（老行为）；
- 契约技能（whenToUse 或 tools 非空）：另进 fabric/编译目录注入，命中触发场景经
  skill.load 按需装载，tools 声明的已注册能力（含 MCP 受控能力）随结果解锁。
   unlocked≠免批：执行闸（审批/路径域）合同不变。
落盘模式交 `<json_file_store>` 统一。
"""
from __future__ import annotations

from pathlib import Path

from app.config import DATA_DIR
from app.services import instruction_provenance, json_file_store


def _path() -> Path:
    return DATA_DIR / "skills.json"


def load_skills() -> list[dict]:
    return json_file_store.read_list(_path(), errors=json_file_store.ERRORS_STANDARD)


def save_skills(skills: list[dict]) -> list[dict]:
    """整体覆盖写，为缺 id 的项补 id。返回落盘后的列表。"""
    return json_file_store.write_list(_path(), skills)


def enabled_prompt_fragments() -> list[str]:
    """返回所有已启用技能的提示词片段（供 agent 拼进 system_prompt）。"""
    out = []
    for s in load_skills():
        if s.get("enabled") and (s.get("prompt_fragment") or "").strip():
            out.append(instruction_provenance.wrap(
                f"技能：{str(s.get('name') or s.get('id') or '未命名')}",
                s["prompt_fragment"],
            ))
    return out


def enabled_contract_skills() -> list[dict]:
    """已启用且带契约（whenToUse 或 tools 非空）的技能——供 fabric/编译目录注入。

    纯提示词技能（无契约）不进 fabric 目录，仍只走对话 system_prompt 注入。
    """
    out = []
    for s in load_skills():
        if not s.get("enabled"):
            continue
        if str(s.get("whenToUse") or "").strip() or (s.get("tools") or []):
            out.append(s)
    return out


def fragments_by_ids(skill_ids: list[str]) -> list[str]:
    """按技能 id 列表返回提示词片段（供多 Agent 选择性启用；仍要求该技能本身 enabled）。"""
    if not skill_ids:
        return []
    idset = set(skill_ids)
    out = []
    for s in load_skills():
        if s.get("id") in idset and s.get("enabled") and (s.get("prompt_fragment") or "").strip():
            out.append(instruction_provenance.wrap(
                f"技能：{str(s.get('name') or s.get('id') or '未命名')}",
                s["prompt_fragment"],
            ))
    return out
