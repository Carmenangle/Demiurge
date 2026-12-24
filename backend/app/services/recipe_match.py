"""固化流程复用匹配 + 事前固化询问判定（2026-09-10）。

零 LLM、零 token：纯本地文本比对，供 plan 节点在**启动自由循环之前**回答一个
问题——「这次的请求，在已保留的固化流程清单里有没有同类？」

设计取向刻意偏保守：**宁可漏问，不可多问**。
- 误判「已有」→ 少问一次，无害（下次同请求仍会在 done 时拿到草稿卡）；
- 误判「没有」→ **每一条**同类请求都被打断一次，是噪声，且与「省 token」的初衷相悖。

中文没有分词器可用，所以用**字符 2-gram（shingle）+ 英文/数字词元**做集合、
Jaccard 算相似度。廉价但稳定。阈值取得高（默认 0.55），且样本过短
（< `_MIN_SHINGLES` 个 shingle）一律不判命中——短句的 Jaccard 极不稳定。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from app.services import capability_registry

# 相似度命中阈值：取高（宁可漏，不可多问）。
MATCH_THRESHOLD = 0.55
# 样本下限：shingle 太少的短句不参与判定（Jaccard 不稳定，易误命中）。
_MIN_SHINGLES = 6

_ASCII_RE = re.compile(r"[a-z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _shingles(text: str) -> set[str]:
    """关键词集合：英文/数字词元（小写） + 中文连续段切 2-gram。"""
    source = (text or "").lower()
    out: set[str] = set(_ASCII_RE.findall(source))
    for run in _CJK_RE.findall(source):
        if len(run) == 1:
            out.add(run)
            continue
        out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if not inter:
        return 0.0
    return inter / len(a | b)


def fingerprint(text: str) -> str:
    """意图指纹（shingle 集合排序后哈希）。

    用途：**同一个请求只打扰一次**——用户没有理会询问、又原样重发同一条指令时，
    闸门靠指纹认出「已经问过」，直接放行去跑，不再重复弹问。
    """
    items = sorted(_shingles(text))
    joined = "|".join(items)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:16]


def is_solidifiable(judge_text: str) -> bool:
    """这一轮是否属于「值得固化」的交付类任务。

    只认文档/卡/世界书交付与显式自建工具两类——与固化产出的实际来源一致
    （只有这两类轨迹会带上 durable/expensive 步骤）。日常对话、批量生图不打扰。
    """
    from app.services import plan_compiler
    source = (judge_text or "").strip()
    if not source:
        return False
    return bool(plan_compiler.is_doc_delegation_intent(source)
                or plan_compiler.wants_tooling_intent(source))


# 技能触发匹配：whenToUse 是场景描述，与用户原话（如「用 skills 按模板批量重绘」）
# 措辞差异极大，纯字符 Jaccard 只有 0.03 量级——不可用。改用「技能 id 词元信号 +
# 中文别名」的关键词判据（零 LLM、可解释）。仍要求话术带 skills/skill 或足够长的意图，
# 且命中具体技能关键词，短句「帮我看看」不会误命中。
_SKILL_SIGNAL = re.compile(r"skills?|技能", re.I)
# 技能 id 词元 → 中文别名（用户话术里更可能出现的说法）。键是 id 里必含的英文词元。
_SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "batch-image": ("批量", "重绘", "生图", "出图", "蒙版", "模板"),
    "novel-to-collection": ("小说", "合集卡", "条目化"),
    "st-migration": ("st", "sillytavern", "角色卡", "世界书", "预设"),
    "context-merge": ("合并", "设定", "上下文", "纪要"),
    "prompt-spec": ("提示词", "外貌", "服装", "一致性"),
}


def match_skill(intent_text: str) -> dict[str, str] | None:
    """本轮意图是否命中了现成的契约技能（固化知识库 / 本地技能）。

    命中返回 `{"name": 技能显示名, "skill": kebab id}`，未命中返回 None。
    用途：`_pc_ask_recipe_offer` 在弹「要不要固化流程」之前先查这里——
    已有技能能覆盖的场景不该被当成「没有同类、要自己造一条流程」（2026-12-04 用户实锤）。

    判据（零 LLM）：话术须含 skills/skill/技能 通用信号，且命中某个技能的
    id 词元或中文别名；命中多个取别名覆盖最多者。技能目录读取失败只返回 None。
    """
    source = str(intent_text or "")
    if not _SKILL_SIGNAL.search(source):
        return None
    low = source.lower()
    from app.services import agent_knowledge, skills_store
    candidates: list[dict[str, str]] = []
    for doc in agent_knowledge.list_docs():
        sid = str(doc.get("skill") or "").strip()
        if sid:
            candidates.append({"name": str(doc.get("name") or sid), "skill": sid})
    for s in skills_store.enabled_contract_skills():
        sid = str(s.get("id") or "").strip()
        if sid:
            candidates.append({"name": str(s.get("name") or sid), "skill": sid})
    best: dict[str, str] | None = None
    best_hits = 0
    for c in candidates:
        sid = c["skill"].lower()
        # id 里的英文词元直接出现（如 batch / image）
        tokens = [t for t in re.findall(r"[a-z]{3,}", sid) if not t.isdigit()
                  and t not in ("curing", "design", "discussion")]
        hits = sum(1 for t in tokens if t in low)
        # 中文别名
        for key, aliases in _SKILL_ALIASES.items():
            if all(part in sid for part in key.split("-")):
                hits += sum(1 for a in aliases if a in low)
        if hits > best_hits:
            best_hits = hits
            best = c
    if best is not None and best_hits > 0:
        return {"name": best["name"], "skill": best["skill"]}
    return None


# 只登记可从当前作品重新取材的机械步骤；未知步骤及新增参数默认不可整条重放。
# 与工具注册分开：工具可调用或无需模型，并不表示它可以携带上次素材重放。
_REPLAY_OPTIONS: dict[str, frozenset[str]] = {
    "character.embed_worldbook": frozenset(),
    "workspace.export_to_library": frozenset(),
    "worldbook.check_density": frozenset(("min_role_chars", "min_mech_chars", "min_event_chars")),
    "narrative.read_chronicle": frozenset(("limit", "layer")),
}


def valid_replay_options(operation: str, params: dict) -> bool:
    """非环境参数只允许已登记的数值选项，不接受正文、旧素材路径或旧任务回执。"""
    options = _REPLAY_OPTIONS.get(operation)
    return options is not None and all(key in options and type(value) is int for key, value in params.items())


def replay_safety(recipe: dict[str, Any]) -> str:
    """配方分类：所有步骤均已登记且只用环境参数/机械选项，才允许整条重放。"""
    plan = recipe.get("plan") if isinstance(recipe, dict) else None
    steps = plan.get("steps") if isinstance(plan, dict) else None
    if not isinstance(steps, list) or not steps:
        return "skeleton"
    for step in steps:
        if not isinstance(step, dict) or step.get("inputs_from") not in (None, []):
            return "skeleton"
        operation = step.get("operation")
        params = step.get("params", {})
        if not isinstance(operation, str) or not isinstance(params, dict):
            return "skeleton"
        env = capability_registry.env_injected_params(operation)
        if not valid_replay_options(operation, {k: v for k, v in params.items() if k not in env}):
            return "skeleton"
    return "hard"


def similar_recipe(judge_text: str, recipes: dict[str, dict] | None = None,
                   threshold: float = MATCH_THRESHOLD) -> tuple[dict[str, Any] | None, float]:
    """在**已保留（saved）**的固化流程里找与本轮请求同类的一条。

    返回 `(命中的配方, 相似度)`；未命中时第一个元素为 None，第二个是最高的相似度
    （供 trace / 排障用）。

    只看 `saved`：草稿尚未经用户确认，既不该拦截用户走新流程，也不该被硬重放。
    """
    if recipes is None:
        from app.services import plan_tasks
        try:
            recipes = plan_tasks.list_recipes()
        except Exception:  # noqa: BLE001 - 清单不可用时不拦截对话
            return None, 0.0
    want = _shingles(judge_text)
    if len(want) < _MIN_SHINGLES:
        return None, 0.0
    best: dict[str, Any] | None = None
    best_score = 0.0
    for recipe in (recipes or {}).values():
        if not isinstance(recipe, dict):
            continue
        if str(recipe.get("status") or "saved") != "saved":
            continue
        have = _shingles(str(recipe.get("intent") or recipe.get("name") or ""))
        if len(have) < _MIN_SHINGLES:
            continue
        score = _jaccard(want, have)
        if score > best_score:
            best, best_score = recipe, score
    if best is not None and best_score >= threshold:
        return best, best_score
    return None, best_score
