"""完成证据，不负责选路、审批或改变技能提示词。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.services import character_card, character_store, repo_meta, worldbook_store

_QUESTION = re.compile(r"[?？]|怎么|如何|能否|是否|只(?:看|讨论|检查|分析|预检)|(?:不要|无需|不用)(?:生成|创建|迁移|导入|写入|落盘)")
_ACT = r"制作|做成|转(?:成|为|换)|生成|创建|整理|更新|补写|完善|修改|迁移|导入|合并|汇总|整合|优化"
_ST = r"(?<![a-z0-9_])ST(?![a-z0-9_])|SillyTavern|酒馆"
_SKILL_CONTRACTS = {
    "curing-02-novel-to-collection": "collection",
    "curing-03-st-migration": "migration",
    "curing-04-context-merge": "document",
}
_CONTINUE = re.compile(r"^(?:请\s*)?(?:继续|接着)(?:执行|完成|处理|任务|补写|迁移)?[。！!\s]*$")
_ARTIFACT_EXTENSION = r"\.(?:py|js|jsx|ts|tsx|html|css|rs|go|java|cs|json|ya?ml|toml|md|txt|csv)(?![\w.])"
_WORKSPACE_FILE_RE = re.compile(
    r"^\s*(?:(?:请|帮我|麻烦你|直接)\s*)*"
    r"(?:(?:修改|更新|编辑|重写|创建|新建|写入)[^。！!？?\n]{0,90}" + _ARTIFACT_EXTENSION
    + r"|(?:把|将)[^。！!？?\n]{0,90}" + _ARTIFACT_EXTENSION
    + r"[^。！!？?\n]{0,48}(?:改|替换|更新|补写|追加)"
    + r"|(?:写一份|写一篇|写一个|编写|新建)[^。！!？?\n]{0,12}(?:文档|README|Markdown))",
    re.I,
)


def contract(intent: str, skill: str = "") -> str:
    """为明确的产物任务选择回执规则，依据本轮意图或选定的技能。"""
    workspace = "workspace_file" if not skill and _WORKSPACE_FILE_RE.match(intent) else ""
    if _QUESTION.search(intent):
        return workspace
    for clause in re.split(r"[。；;！!\n]", intent):
        if not re.search(_ACT, clause):
            continue
        if "设定总集" in clause and re.search(r"整理|生成|创建|合并|汇总|整合", clause):
            return "document"
        if re.search(r"合并|汇总|整合|整理成", clause) and re.search(r"文档|markdown|\.md\b", clause, re.I):
            return "document"
        if re.search(_ST, clause, re.I) and re.search(r"角色卡|世界书|PNG\b", clause, re.I):
            if re.search(r"迁移|转换|转为|转成", clause):
                return "migration"
            if "导入" in clause:
                return "import"
        if re.search(r"合集(?:角色)?卡", clause):
            return "collection"
    # 显式选择技能本身就是执行入口；用户可以只提供素材，不必重复交付动词。
    return _SKILL_CONTRACTS.get(skill, workspace)


def resumed_intent(intent: str, checkpoint: dict, skill: str = "") -> str:
    """只把明确的短续跑指令归回原任务；普通对话不继承旧交付目标。"""
    old_intent = str(checkpoint.get("intent") or "")
    old_skill = str((checkpoint.get("invoked_skill") or {}).get("skill") or "")
    if _CONTINUE.fullmatch(intent.strip()) and contract(old_intent, old_skill) and (not skill or skill == old_skill):
        return old_intent
    return intent


def can_resume(intent: str, checkpoint: dict, skill: str = "") -> bool:
    """明确交付不借用别的任务步骤；批准续跑仍使用断点原始任务。"""
    current = contract(intent, skill)
    old_intent = str(checkpoint.get("intent") or "")
    old_skill = str((checkpoint.get("invoked_skill") or {}).get("skill") or "")
    if not current and not contract(old_intent, old_skill):
        return True
    return resumed_intent(intent, checkpoint, skill).strip() == old_intent.strip() and (
        not skill or skill == old_skill)


def _file_in(value: Any, root: str | Path, *, filename: str = "", suffix: str = "",
             nonempty: bool = True) -> bool:
    if not isinstance(value, (str, Path)) or not value or not root:
        return False
    try:
        path = Path(value)
        resolved = path.resolve(strict=True)
        return (path.is_absolute() and resolved.is_relative_to(Path(root).resolve())
                and (not filename or resolved.name == filename)
                and (not suffix or resolved.suffix.lower() == suffix)
                and resolved.is_file() and (not nonempty or resolved.stat().st_size > 0))
    except (OSError, ValueError, RuntimeError):
        return False


def _read_card(file: Any, root: str) -> character_card.NormalizedCard | None:
    if not _file_in(file, root, filename=character_store.CARD_FILE):
        return None
    try:
        return character_card.parse_card_bytes(Path(file).read_bytes(), character_store.CARD_FILE)
    except (OSError, ValueError):
        return None


def missing(kind: str, steps: list[dict], output_dir: str, repo_id: str) -> str:
    receipts = [(s["tool"], s["result"]) for s in steps if s.get("ok") is True
                and s.get("tool") and isinstance(s.get("result"), dict)]
    if kind == "workspace_file":
        if any(op in ("file.write_text", "file.edit") and _file_in(result.get("path"), output_dir, nonempty=False)
               for op, result in receipts):
            return ""
        return "未核验到当前作品目录内的文件写入回执。"
    if kind == "document":
        if output_dir and repo_id:
            docs = repo_meta.repo_folder_path(output_dir, repo_id) / "docs"
            if any(op == "doc.create_repo" and isinstance(result.get("bytes"), int)
                   and result["bytes"] > 0 and _file_in(result.get("path"), docs, suffix=".md")
                   and _file_in(result.get("path"), output_dir)
                   for op, result in receipts):
                return ""
        return "未核验到本作品的非空合并文档及写入回执。"
    if kind == "migration":
        if output_dir and repo_id:
            snapshot = worldbook_store.repo_snapshot_path(output_dir, repo_id)
            snapshot_exists = _file_in(snapshot, output_dir)
            entries = _snapshot_entries(output_dir, repo_id) if snapshot_exists else None
            for op, result in receipts:
                if op != "character.migrate_mechanical" or not isinstance(result.get("lossless"), dict):
                    continue
                card = _read_card(result.get("card_path"), output_dir)
                if (result["lossless"].get("ok") is True and isinstance(result.get("entries"), int)
                        and result["entries"] > 0 and result.get("worldbook_path") == str(snapshot)
                        and snapshot_exists and card and card.has_worldbook
                        and isinstance(entries, list) and len(entries) == result["entries"]):
                    return ""
            # 润色/手动转写仍沿用技能现有的体检 → 写卡及作品世界书流程。
            if any(op == "character.migrate_scan" for op, _ in receipts) and _repo_book_written(
                    receipts, output_dir, repo_id) and _written_cards(receipts, output_dir):
                return ""
        return "未核验到本次迁移的角色卡、世界书快照及相应回执。"
    if kind == "import":
        root = repo_meta.setting_dir_from_state("characterDir")
        for op, result in receipts:
            if op == "character.import_source" and (receipt := _receipt_card(root, result)):
                _, imported = receipt
                if result.get("card_dir") == str(Path(root) / imported.name):
                    return ""
        return "未核验到角色卡导入回执及源库产物。"
    if kind == "collection":
        cards = _written_cards(receipts, output_dir)
        if any(card.has_worldbook for card in cards.values()):
            return ""
        # A 态可由本任务写入多张卡和作品世界书，不要求每张卡重复内嵌全部条目。
        if len(cards) >= 2 and _repo_book_written(receipts, output_dir, repo_id):
            return ""
        return "未核验到本次合集卡写入回执及内嵌世界书，或多卡与作品世界书快照。"
    return ""


def _written_cards(receipts: list[tuple[str, dict]], root: str) -> dict[Path, character_card.NormalizedCard]:
    cards = {}
    for op, result in receipts:
        if op == "character.upsert_repo" and (receipt := _receipt_card(root, result)):
            path, card = receipt
            cards[path] = card
    return cards


def _receipt_card(root: str, result: dict) -> tuple[Path, character_card.NormalizedCard] | None:
    name = result.get("name")
    if not root or not isinstance(name, str) or not name:
        return None
    # upsert 返回 CardSummary（folder 是目录名，不是绝对路径）；统一按存储属主解析。
    folder = character_store.card_dir(root, name)
    if (card := _read_card(folder / character_store.CARD_FILE, root)) and card.name == name:
        return folder, card
    return None


def _repo_book_written(receipts: list[tuple[str, dict]], root: str, repo_id: str) -> bool:
    return bool(root and repo_id and any(
        op == "worldbook.upsert_repo" and result.get("repo_id") == repo_id
        and isinstance(result.get("applied"), int) and result["applied"] > 0 for op, result in receipts)
        and _file_in(worldbook_store.repo_snapshot_path(root, repo_id), root)
        and _snapshot_entries(root, repo_id))


def _snapshot_entries(root: str, repo_id: str) -> Any:
    try:
        return (worldbook_store.read_repo_snapshot(root, repo_id) or {}).get("entries")
    except UnicodeError:
        return None
