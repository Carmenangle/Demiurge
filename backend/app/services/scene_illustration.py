"""剧情插画纯逻辑：触发判定 + 组装 SceneRequest + renderer 注册表（0 I/O、0 LLM，全单测）。

设计见 ARCHITECTURE.md「剧情能动性引擎」支柱 3 + 「明确不做的」。核心立场：
**触发是状态驱动的规则，不是导演 Agent**——好感度跨档 / user_agency 失控 / 每 N 段兜底 / 用户显式。
本模块只判「该不该出图」和「出图 prompt 是什么」，**不拥有出图管线**：真正生成由 renderer
插件（ComfyUI 复用 workflow_submission，云侧复用 image_gen）承接，本模块只持有注册表（纯 dict）。

依赖方向（importlinter scene-illustration-purity 合同将强制）：本模块吃传入的**标量快照**
（好感度前后值、段落文本、core 外观、state 衣着/场景字段），跨档判定复用 `agency.crossed_tier`，
**不 import character_state / agent_graph / workflow_submission / image_gen**，因此可独立单测。
"""
from __future__ import annotations

import json
import re
import hashlib
import time
from difflib import SequenceMatcher
from dataclasses import dataclass, field
from typing import Callable, TypedDict

from app.services import agency, image_prompt_extract
from app.services import pose_facts as _pose_facts
from app.services.actor_names import same_actor_name as _same_actor_name

# 目标渲染格式（renderer 注册表的 key）
FMT_COMFY = "comfyui"
FMT_GPT_IMAGE = "gpt-image"

# 触发原因（可观测 trace 用；优先级由高到低）
TRIGGER_EXPLICIT = "用户显式"
TRIGGER_AGENCY_LOST = "主导权失控"
TRIGGER_CROSS_TIER = "好感度跨档"
TRIGGER_CADENCE = "每N段兜底"
TRIGGER_SCENE = "高潮场景"
TRIGGER_ENCOUNTER = "新角色登场"

# 触发出图的场景标签（scene_classify 的标签子集：高潮/情色是天然出图点）
_TRIGGER_SCENES = ("nsfw", "climax")
_ANCHOR_TRAILING_PUNCTUATION = frozenset("。！？!?…」』”’")
_FALLBACK_ANCHOR_TERMS = (
    (8, ("高潮", "绝顶", "射精", "决战", "最终战", "生死关头", "关键转折")),
    # 2026-09-18 走查实锤（nsfw_test.txt）：旧表只认「射精」这类**结果**词，而真实插入动作
    # （捅到了底 / 挺腰 / 推到底）全不在表 ⇒ 锚点落到收尾结果句，画面丢掉插入那一刻。
    # 与结果词同权，靠 fallback_illustration_anchor 的 (score, -index) 排序「同分取更早」
    # 优先落回动作瞬间。
    (8, ("捅到了底", "捅到底", "推到底", "一插到底", "顶到底", "挺腰", "贯穿到")),
    (5, ("剧烈", "颤抖", "痉挛", "抽插", "插入")),
    (6, ("仰卧", "压上肩", "腿架", "面对面", "火车便当", "69式", "骑乘位")),
    (5, ("失去平衡", "跪倒", "跌倒", "倒下")),
    (5, ("放下", "放在", "搁在", "递出", "取出", "留下")),
    (4, ("俯身", "抬手", "抬起", "平视", "对视", "凝视", "注视", "转身", "回眸")),
    (3, ("悬在", "伸手", "抓住", "拔剑", "跃起", "跪下", "拥入")),
    (3, ("喘息", "呻吟", "汗", "拥抱", "亲吻")),
    (3, ("匣子", "信物", "徽章")),
    (2, ("光", "影", "火焰", "雷", "鲜血", "长发", "眼眸", "瞳", "衣摆")),
)
# 2026-09-18 走查实锤（simple_test.txt）：「消失」是本表里唯一被大量用作**修辞**的词
# （关系消失 / 议论声消失 / 希望消失），把纯议论段刷成 +5 ⇒ 锚点跑到开篇（offset=72）。
# 它作为视觉动作的用法已被「淡出 / 隐没」等更具体的词覆盖，故退出该表。
_STATE_CHANGE_ACTION_TERMS = (
    "写下", "书写", "下令", "下达", "对折", "折叠", "化作", "变成",
    "飞出", "穿出", "送出", "发送", "掷出", "射出",
)
_STATIC_RESOLUTION_TERMS = (
    "靠回", "靠着", "静坐", "沉默", "目光", "凝视", "嘴角", "浅笑", "微笑", "余韵",
    "那旗", "旗仍然", "旗还在", "没倒", "没有倒下",
)
_OUTCOME_TERMS = (
    "开口", "说出", "答应", "承认", "拒绝", "交出", "取出", "打开", "开启", "碎裂",
    "停下", "求饶", "妥协", "命令", "回应", "结果", "终于",
)
# 「高潮结果」的体液名词族（`_VISIBLE_BODY_TERMS` 体液子集，**只收名词**）：判据锚点句自带这些词
# ⇔ 体液已经落在角色身上 ⇔ 这一帧本身就是**完成时**（2026-09-24 用户定案：「颜射完不就是完成时」）。
# ⚠ 刻意**不收**「射在／射完」这类动词：它们会命中**台词**（真机语料 `「等他射在你里头的时候，
#   会想我的。」`），把一句只有声音、没有画面的对白误升格成高潮结果帧。
_CLIMAX_RESULT_TERMS = ("精液", "白浊", "淫液", "爱液", "黏液")
# 「画面可见的躯体事实」：体液 + 裸露/身体部位。与 `_ACTION_CONTEXT_TERMS`（动作）、
# `_OUTCOME_TERMS`（结局）**正交** —— 这些是「看得见、但不是动作」的表层事实；
# 画面缺了它，就只剩「谁 + 什么姿态」，剧情状态（体液 / 裸露 / 身体状态）整体丢失。
# 用途＝`_visual_action_context` 的「上下文事实增益」分支（2026-09-19 用户判定
# nsfw_test.txt 单人段「状态丢失」后新增）：锚点句是**定格结果句**（句内无动作/
# 高潮/结果词，且含主体名 ⇒ 分支①②③全不命中）时，若**前文回扫窗口补得上**这类
# 事实则采用窗口；补不上（纯心理 / 议论段）则维持锚点单句 ⇒ 静态文戏零回归。
_VISIBLE_BODY_TERMS = (
    # 体液
    "精液", "淫液", "爱液", "黏液", "白浊", "汗水", "汗珠", "血迹",
    # 裸露 / 身体部位
    "赤裸", "全裸", "半裸", "一丝不挂", "乳房", "乳头", "小穴", "後庭", "后庭",
    "肛门", "肉棒", "阴茎", "性器", "臀部", "屁股", "大腿", "股间",
)
# 「定格句后向补叙收编」分支（2026-09-19，用户判定 L2 画面跑偏）的两个量：紧随段必须是
# **状态补叙**——不是台词（带引号）、不开启新动作/结局、不是场景边界、且是补叙量级的短段。
# 刻意**不用** `_VISIBLE_BODY_TERMS`（躯体词表对 SFW 场景不适用，且范围锁要求它单一使用点）。
_DIALOGUE_MARKS = ("\"", "“", "『", "「")
_FOLLOWUP_MAX_CHARS = 40


def _anchor_score(paragraph: str) -> int:
    visible = image_prompt_extract.restore_jailbreak(paragraph)
    score = sum(
        weight for weight, words in _FALLBACK_ANCHOR_TERMS
        if any(word in visible for word in words)
    )
    score += 5 * sum(word in visible for word in _STATE_CHANGE_ACTION_TERMS)
    if any(word in visible for word in _STATIC_RESOLUTION_TERMS):
        score -= 3
    if any(word in visible for word in ("前两次", "之前", "回想", "曾经")):
        score -= 4
    return score


@dataclass
class Trigger:
    """一次触发判定结果。fire=False 时 reason 为空串。"""
    fire: bool
    reason: str = ""


@dataclass
class SceneRequest:
    """组装好的插画请求，交给 renderer 套格式出图。本模块只造它、不执行它。"""
    prompt: str               # 场景描述（段落动作 + core外观 + state衣着/场景 拼成）
    actors: list[str] = field(default_factory=list)  # 在场角色名
    reason: str = ""          # 触发原因（trace）
    fmt: str = FMT_COMFY      # 目标渲染格式


def decide_trigger(
    *,
    explicit: bool = False,
    agency_lost: bool = False,
    tier_before: float | None = None,
    tier_after: float | None = None,
    thresholds: list[float] | None = None,
    turn: int = 0,
    cadence: int = 0,
    scene: str = "",
    character_encounter: bool = False,
) -> Trigger:
    """判本段该不该配图（纯规则，命中优先级最高的一条即返回）。

    优先级：显式 > 失控 > 高潮场景 > 跨档 > 每N段兜底。
    - explicit：用户本回合显式要图。
    - agency_lost：本回合世界 Agent 提案得手、用户短期失去主导（如被下药）——高潮点。
    - scene：场景分类判为 nsfw/climax（P2 场景分类器产出）——天然出图点。
    - 跨档：好感度从 tier_before 到 tier_after 越过档位边界（复用 `agency.crossed_tier`）。
    - 每N段：cadence>0 且 turn>0 且 turn % cadence == 0 时兜底出一张。
    全不命中 → fire=False。
    """
    if explicit:
        return Trigger(True, TRIGGER_EXPLICIT)
    if character_encounter:
        return Trigger(True, TRIGGER_ENCOUNTER)
    if agency_lost:
        return Trigger(True, TRIGGER_AGENCY_LOST)
    if scene in _TRIGGER_SCENES:
        return Trigger(True, TRIGGER_SCENE)
    if (tier_before is not None and tier_after is not None and thresholds
            and agency.crossed_tier(tier_before, tier_after, thresholds)):
        return Trigger(True, TRIGGER_CROSS_TIER)
    if cadence > 0 and turn > 0 and turn % cadence == 0:
        return Trigger(True, TRIGGER_CADENCE)
    return Trigger(False, "")


def encounter_illustration_context(
    text: str,
) -> tuple[str, str, list[str], dict[str, str]]:
    """提取新角色登场的插入锚点、完整视觉上下文、角色名与结构化事实。"""
    empty: tuple[str, str, list[str], dict[str, str]] = ("", "", [], {})
    source = re.sub(
        r"<think\b[^>]*>[\s\S]*?</think>\s*|<think\b[^>]*>[\s\S]*$",
        "", text or "", flags=re.I,
    )
    content = re.search(r"<content\b[^>]*>(.*?)</content>", source, re.I | re.S)
    body = content.group(1) if content else source
    encounter = re.search(r"<encounter\b[^>]*>(.*?)</encounter>", body, re.I | re.S)
    if not encounter:
        return empty
    facts = {
        match.group(1).strip().lower(): match.group(2).strip()
        for match in re.finditer(
            r"^\s*\[([A-Z_]+)\]\s*([^\r\n]+)", encounter.group(1), re.I | re.M,
        )
        if match.group(2).strip()
    }
    actor = re.split(r"[（(]", facts.get("who", ""), maxsplit=1)[0].strip()
    if not actor:
        return empty

    def visible_paragraphs(value: str) -> list[str]:
        return [
            part.strip()
            for part in re.split(r"(?:\r?\n){2,}", value)
            if part.strip() and not part.lstrip().startswith("<")
        ]

    before = visible_paragraphs(body[:encounter.start()])
    after = visible_paragraphs(body[encounter.end():])
    anchor = after[0] if after else (before[-1] if before else "")
    if not anchor:
        return empty
    fact_text = "；".join(
        f"{key.upper()}：{value}" for key, value in facts.items()
    )
    narrative_parts = [
        part.strip()
        for part in [before[-1] if before else "", fact_text, *after[:3]]
        if part.strip()
    ]
    narrative = "\n\n".join(narrative_parts)[:2500]
    return anchor, narrative, [actor], facts


def build_scene_request(
    *,
    paragraph: str,
    appearance: str = "",
    wardrobe: str = "",
    locale: str = "",
    actors: list[str] | None = None,
    reason: str = "",
    fmt: str = FMT_COMFY,
) -> SceneRequest:
    """从「段落动作 + core外观 + state衣着/场景」组装 SceneRequest（纯字符串拼装）。

    - paragraph：本段叙述里的动作/构图（临时，来自当前输出，不入 state）。
    - appearance：core 外观（视觉锚，来自卡文件，永不自动更）。
    - wardrobe/locale：state 的衣着/所在（随剧情走的动态字段）。
    非空片段按「动作 → 外观 → 衣着 → 场景」顺序用「，」连接；全空则 prompt 为空串。
    """
    parts = [s.strip() for s in (paragraph, appearance, wardrobe, locale) if s and s.strip()]
    return SceneRequest(
        prompt="，".join(parts),
        actors=list(actors or []),
        reason=reason,
        fmt=fmt,
    )


# 画幅判定词表（2026-10-19 重构）。分组按「景别 → 空间 → 姿态 → 人数」的优先级，
# 每组内最具体的先判：面部特写不该被「站立」抢走，全景也不该被「两人」抢走。
_ASPECT_CLOSE = ("面部特写", "脸部特写", "眼睛特写", "紧凑特写", "头像", "大头")
_ASPECT_WIDE = ("全景", "远景", "广角", "大远景")
_ASPECT_FULL = ("全身", "整个人", "换装", "展示身材", "展示服装")
_ASPECT_MEDIUM = ("半身", "上半身", "近景")
_ASPECT_STAND = ("站立", "站在", "跪", "跃起", "向上扬起", "纵向")
_ASPECT_SPACE_WIDE = ("战场", "群山", "天际线", "辽阔", "横跨", "旷野", "海面")
_ASPECT_SPACE_ROOM = ("建筑", "街道", "室内", "大厅", "广场", "走廊", "厅堂")
_ASPECT_POSE_HORIZONTAL = ("躺", "横卧", "长榻", "床上", "横向", "铺开")
_ASPECT_VERTICAL_TOWER = ("高塔", "坠落", "俯冲", "向上延伸", "垂直", "纵深高耸")
_ASPECT_MULTI = ("两人", "多人", "对峙", "隔着", "并肩", "围坐")


def infer_aspect_ratio(text: str, actors: list[str] | None = None) -> str:
    """主计划缺失时按**镜头尺度**选择画幅（2026-10-19 重构，原为关键词平铺短路）。

    为什么改成景别优先：画幅不只裁边，它**强制改变主体占画面的比例**——
    同一句提示词，1:1 出中景/特写，16:9 时模型必须补环境、主体被动变小。
    所以「景别」才是第一判据；人数只是「需要横向并置」的补充信号。

    旧实现的坑（用户实锤：最近 87 次提交里 79 次是 4:3）：
    `actor_count >= 2 or 两人/多人/对峙/…` 排在第二，几乎吃掉所有双人场景——
    但「两人并肩站立」该给 9:16/2:3、「两人对峙于辽阔战场」该给 16:9，
    全被压成中景双人的 4:3。
    """
    source = image_prompt_extract.restore_jailbreak(text or "")
    actor_count = len(list(dict.fromkeys(actors or [])))

    # ① 景别：直接决定主体在画面里的占比
    if any(word in source for word in _ASPECT_CLOSE):
        return "1:1"
    if any(word in source for word in _ASPECT_WIDE):
        return "16:9"
    if any(word in source for word in _ASPECT_FULL):
        return "9:16"
    if any(word in source for word in _ASPECT_MEDIUM):
        return "3:4"
    if any(word in source for word in _ASPECT_STAND):
        return "2:3"
    # ② 空间：宽度用来承载环境信息
    if any(word in source for word in _ASPECT_SPACE_WIDE):
        return "16:9"
    if any(word in source for word in _ASPECT_SPACE_ROOM):
        return "16:9"
    # ③ 姿态：横向铺陈与垂直纵深
    if any(word in source for word in _ASPECT_POSE_HORIZONTAL):
        return "3:2"
    if any(word in source for word in _ASPECT_VERTICAL_TOWER):
        return "9:16"
    # ④ 人数：**仅作补充**——多人才需要横向并置，且必须没有更强景别信号
    if actor_count >= 2 or any(word in source for word in _ASPECT_MULTI):
        return "4:3"
    return "3:4"


def fallback_illustration_anchor(text: str) -> str:
    """插画计划缺失时选出视觉高潮段，返回原文锚点。"""
    source = text or ""
    content = re.search(r"<content\b[^>]*>(.*?)</content>", source, re.I | re.S)
    if content:
        body = content.group(1)
    else:
        body, _ = image_prompt_extract.extract_illustration_plan(source)
        body = re.sub(r"<think\b[^>]*>[\s\S]*?</think>\s*", "", body, flags=re.I)
        body = re.sub(r"<(?:status|状态更新|表格更新)\b[\s\S]*$", "", body, flags=re.I)
    candidates = [part.strip() for part in re.split(r"(?:\r?\n){2,}", body) if part.strip()]
    scored: list[tuple[int, int, str]] = []
    for index, paragraph in enumerate(candidates):
        score = _anchor_score(paragraph)
        if score:
            scored.append((score, -index, paragraph))
    if not scored:
        return candidates[0] if candidates else ""
    # 2026-09-01 用户偏好：最高分段落落在正文末尾 20% 时，若存在分差 <=2 的前置段落，
    # 优先选前置——视觉高潮不该总落在收尾段（用户实锤：图又回到底部）。
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)  # 分高优先、同分取更早(-index)
    best_score = scored[0][0]
    best_index = -scored[0][1]
    chosen = scored[0][2]
    tail_threshold = max(1, int(len(candidates) * 0.8))
    if best_index >= tail_threshold:
        for score, neg_index, paragraph in scored:
            idx = -neg_index
            if idx < best_index and score >= best_score - 2:
                chosen = paragraph
                break
    return chosen


def first_frame_anchor_offset(text: str) -> int:
    """首尾帧模式的首帧锚点：正文第一段末尾。

    首帧画面是楼层开篇时刻，位置应在正文开始的第一段后——「视觉高潮纠偏」
    （resolve_illustration_anchor / illustration_anchor_offset 的末段兜底）是为主图
    设计的，会把开篇静态铺垫改判到高潮段，导致首帧落到中央/末尾
    （2026-08-29 用户验收问题①）。段落边界与 complete_sentence 语义对齐主函数。
    """
    source = text or ""
    content = re.search(r"<content\b[^>]*>(.*?)</content>", source, re.I | re.S)
    if content:
        start, end = content.start(1), content.end(1)
    else:
        tail = re.search(r"(?:\r?\n){2,}\s*<(?:status|状态更新|表格更新)\b", source, re.I)
        start, end = 0, tail.start() if tail else len(source)
    body = source[start:end]
    for match in re.finditer(r"\S(?:.*?\S)?(?=(?:\r?\n){2,}|\s*\Z)", body, re.S):
        if match.group(0).lstrip().startswith("<"):
            continue
        offset = start + match.end()
        while offset < end and source[offset] in _ANCHOR_TRAILING_PUNCTUATION:
            offset += 1
        return offset
    return end


def resolve_illustration_anchor(
    text: str, requested_anchor: str = "", *, respect_scene_boundary: bool = True,
) -> str:
    """纠正模型误选的静态收束或低强度结尾钩子，保证插画仍落在视觉高潮。

    `respect_scene_boundary`（2026-10-31）：跨时间跳转那道闸**只在有显式意图帧要保护时**
    才成立——`plan["anchor"]` / `anchor_override` 是模型或调用方**点名要画**的那一幕，
    拿旧时段高潮去覆盖它是错的。缺计划兜底路径（`missing_plan_fallback` /
    `local_scene_fallback` / `first_story_reply`）没有任何计划要保护，锚点只是判据档
    LLM 的一次选点，此时这道闸会连纠偏一起压住。默认 `True` 保持旧行为。
    """
    requested = image_prompt_extract.restore_jailbreak(requested_anchor or "").strip()
    fallback = image_prompt_extract.restore_jailbreak(
        fallback_illustration_anchor(text),
    ).strip()
    if not requested or not fallback:
        return requested or fallback
    requested_excerpt = illustration_scene_excerpt(text, requested)
    fallback_score = _anchor_score(fallback)
    requested_score = _anchor_score(requested)
    crosses_scene_boundary = respect_scene_boundary and _anchors_cross_scene_boundary(
        text, fallback, requested,
    )
    requested_is_action_outcome = (
        any(word in requested for word in _OUTCOME_TERMS)
        and sum(word in requested_excerpt for word in _ACTION_CONTEXT_TERMS) >= 2
    )
    # 高潮结果帧（2026-09-24 用户定案）：判据挑中的这一句本身在写**体液已经落在角色身上**
    # 时，这一帧就是「完成时」——它既不是「静态收束」也不是「低强度结尾钩子」，而是视觉
    # 高潮本身，仲裁机不得推翻它。
    # 真机（轮 `9cbce6c528cd`）：判据挑中「她仰面躺在枕上，那股白浊顺着人中往下淌…」
    # （`_anchor_score`=**0**），被兜底段「亥时的第二记钟磬…把剑谱**搁在**案角…借窗纸**光**」
    # （=**7**，全靠「搁在」+5／「光」+2 两个陈设词）以 7 ≥ 0+3 推翻 ⇒ 交付稿从用户要的
    # 「那张满是白浊的脸＋还压在她颊边蹭的肉棒」变成「她一个人侧卧、背对镜头、
    # 外半边让得更敞」。用户口径：颜射完即完成时。
    # ⚠ 两道收紧，缺一不可：
    #   ① 兜底段**本身也是**高潮结果帧时不动 —— 两帧同等，保留旧行为（语料实测可少 53 帧翻转）；
    #   ② 仍要求 `requested_excerpt` 命中 ≥2 个动作语境词（与上面那条豁免同形，防孤立体液词）。
    # ⚠ **不动 3 分门槛、不动 `_FALLBACK_ANCHOR_TERMS` 打分表**（红线）。
    requested_is_climax_result = (
        any(word in requested for word in _CLIMAX_RESULT_TERMS)
        and not any(word in fallback for word in _CLIMAX_RESULT_TERMS)
        and sum(word in requested_excerpt for word in _ACTION_CONTEXT_TERMS) >= 2
    )
    if (not crosses_scene_boundary
            and not requested_is_action_outcome and not requested_is_climax_result
            and fallback != requested_excerpt
            and fallback_score >= requested_score + 3):
        return fallback
    visual_action_terms = (*_STATE_CHANGE_ACTION_TERMS, *_POSE_CONTEXT_TERMS, "高潮", "痉挛", "抽插", "插入")
    fallback_has_action = any(word in fallback for word in visual_action_terms)
    requested_has_action = any(word in requested for word in visual_action_terms)
    requested_is_static = any(word in requested for word in _STATIC_RESOLUTION_TERMS)
    # ② 也要给同一条豁免：颜射定格句常带 `_STATIC_RESOLUTION_TERMS` 里的「嘴角」（「白浊挂在
    # 嘴角」），而句内没有任何姿态/动作词 ⇒ 上面那个 `requested_has_action` 兜不住，只能靠本豁免。
    if (not crosses_scene_boundary
            and not requested_is_action_outcome and not requested_is_climax_result
            and fallback_has_action and requested_is_static and not requested_has_action):
        return fallback
    return requested


# 时间跳转标记（＝场景边界）的**唯一**尺：半角连字符串 / 全角破折号串 / `* * *` 都算。
# 选点覆盖闸（`_anchors_cross_scene_boundary`）与取材扩窗（`_is_action_context_boundary`）
# 必须共用它——真机实锤（2026-11-01，turn `9a1ecaae`）：正文用全角 `———` 分时段，而扩窗那道
# 只认半角 `---`，于是底图钉在跳转后的卧室捧戒指特写、取材窗口却把跳转前的厨房高潮一起装进来，
# 视频动作链按「正文里最重的动作」起笔 ⇒ 图在卧室、分镜在厨房，首帧与文本互斥。
_SCENE_JUMP_CORE = r"---+|——+|――+|─{2,}|\*\s*\*\s*\*"
# 整段就是跳转标记（取材扩窗用：段落已 strip）。
_SCENE_JUMP_LINE_RE = re.compile(rf"\s*(?:{_SCENE_JUMP_CORE})\s*")
# 跨段搜索用（锚点之间的原文，逐行整行匹配才算跳转，句中的「——」不算）。
_SCENE_JUMP_SPAN_RE = re.compile(rf"(?:^|\n)\s*(?:{_SCENE_JUMP_CORE})\s*(?:\n|$)")


def _anchors_cross_scene_boundary(text: str, first: str, second: str) -> bool:
    """显式计划位于时间跳转后的新场景时，禁止拿旧时段高潮覆盖。"""
    visible = image_prompt_extract.restore_jailbreak(text or "")
    left = visible.find(first)
    right = visible.find(second)
    if left < 0 or right < 0 or left == right:
        return False
    between = visible[min(left, right):max(left, right)]
    return bool(_SCENE_JUMP_SPAN_RE.search(between))


def illustration_scene_excerpt(
    text: str, requested_anchor: str = "", *, subjects: list[str] | None = None,
    expand_context: bool = True,
) -> str:
    """提取锚点所在高潮段作为 Profile 内容真源，避免重传整篇回复。

    提取路径三级（顺序固定，**不可互换**）：
      ① `needle in paragraph` 逐字命中 ⇒ 该段即锚点段；
      ② **段落相似度兜底**（`_ANCHOR_NEEDLE_MATCH_RATIO`，与判据层回退同源）⇒ 取最相似段；
         没有它，「判据输出被改写 ⇒ 判据层回退成真实段落 ⇒ 取材层又拿改写原文去比」这条
         链路会在第二段就断掉（改写文与真实段落相似度常低于逐字命中阈值）—— 2026-09-18 实锤；
      ③ 词表档锚点 → 末段。`subjects` 只影响①/②选出的**那一段**怎么扩窗，不影响选址。

    `subjects` ＝本帧主体名集合（判据档用判据 `subjects`；词表档用在场角色全集）。
    锚点句**不含其中任何名字** ⇒ 该句自身不可能是画面（台词 / 内心独白 / 拟声），
    向前取到场景边界窗口；`subjects=None / []` ⇒ 该分支不触发（A′ 零回归前提）。
    真源：`docs/illustration-window-handoff-2026-09-18.md` §7.3。
    """
    source = text or ""
    content = re.search(r"<content\b[^>]*>(.*?)</content>", source, re.I | re.S)
    body = content.group(1) if content else re.sub(
        r"(?:\r?\n){2,}\s*<(?:status|状态更新|表格更新)\b[\s\S]*$", "", source,
        flags=re.I,
    )
    visible = image_prompt_extract.restore_jailbreak(body)
    paragraphs = [
        part.strip() for part in re.split(r"(?:\r?\n){2,}", visible)
        if part.strip() and not part.lstrip().startswith("<")
        and not _is_non_narrative_placeholder(part)
    ]
    if not paragraphs:
        return visible.strip()[-2500:]
    needle = image_prompt_extract.restore_jailbreak(requested_anchor or "").strip()
    # 第 140 刀：分镜锚点常被截断成省略号收尾（「我把她的腰抓稳……」）。尾部省略号不是
    # 正文，会让逐字命中失败 ⇒ 短锚点对长段相似度够不上 0.6 ⇒ 退回 fallback_illustration_anchor
    # 选到无关视觉高潮段（镜47 实锤：抓腰锚点定位到牵引绳后拉段，成图与剧情无关）。剥掉尾部
    # 截断省略号后逐字命中回到锚点原段（剥尾部截断省略号，露出逐字正文句）。
    needle = re.sub(r"(?:…{1,2}|\.{3})\s*$", "", needle).strip()
    if needle:
        for index, paragraph in enumerate(paragraphs):
            if needle in paragraph:
                if not expand_context:
                    # 分镜：只要锚点所在那一段；回扫动作链会把后续镜拉回场景起点。
                    return paragraph
                return _visual_action_context(paragraphs, index, subjects=subjects)
        normalized_needle = re.sub(r"\s+", "", needle)
        scored = [
            (
                SequenceMatcher(
                    None,
                    _ANCHOR_MATCH_STRIP_RE.sub("", normalized_needle),
                    _ANCHOR_MATCH_STRIP_RE.sub("", paragraph),
                ).ratio(),
                index,
            )
            for index, paragraph in enumerate(paragraphs)
        ]
        best_score, best_index = max(scored, key=lambda item: (item[0], -item[1]))
        if best_score < _ANCHOR_NEEDLE_MATCH_RATIO:
            # 相似度也够不上 ⇒ 不当「最相似」硬凑（那会把图插到无关段落），
            # 交给词表档兜底：宁可退回词表，也不认一个没证据的段落。
            fallback = image_prompt_extract.restore_jailbreak(
                fallback_illustration_anchor(source),
            ).strip()
            return (fallback or paragraphs[-1])[-2500:]
        if not expand_context:
            return paragraphs[best_index]
        return _visual_action_context(
            paragraphs, best_index, subjects=subjects,
        )
    fallback = image_prompt_extract.restore_jailbreak(
        fallback_illustration_anchor(source),
    ).strip()
    return (fallback or paragraphs[-1])[-2500:]


_POSE_CONTEXT_TERMS = (
    "仰卧", "躺", "趴", "跪", "俯身", "弯腰", "转向", "看向", "骑乘", "面对面", "背对",
    "侧卧", "双腿", "大腿", "腿压", "腿架", "弯曲", "蜷着", "分开", "打开",
    "肩膀", "抱离地面", "悬空", "锁链", "镣铐", "手腕", "玉碾", "牢门开",
    "火车便当", "69式",
)

_ACTION_CONTEXT_TERMS = (
    *_POSE_CONTEXT_TERMS,
    "抓", "握", "扣", "掐", "卡住", "压向", "推入", "推进", "进入",
    "插入", "抽插", "交媾", "做爱", "性交", "高潮", "痉挛", "颤抖",
    "取出", "放在", "磨", "摩擦", "撤", "抽回", "收回", "追过去", "往上顶",
)


# ═══════════════════════════════════════════════════════════════════════════════
# 「取最近时点」（2026-09-24 第 56 刀 · 用户定案）
#
# 用户原话：「有时候你看上下文实际会发现**高潮点片段的那个位置有不同的时点**，
#   前一段描述**肉棒在腰部**，下一段就描述**插入嘴巴**了，而我的建议就是
#   **高潮点选在离它最近的一个时点为准，不要两个都出现**，
#   这样会生成**多个器官肢体冲突**」。
#
# 真机形态（零 LLM 复算，`_tmp/probe_tp_conflict.py` → `_tmp/tp_conflict.txt`）：
#   turn `f926775566b0` 窗口 = 段 23..42，锚点段 42（「让它悬在她**唇边**…拇指压住下唇」），
#   而**前驱** 39/40/41 是「贴她**大腿外侧**」→「贴她**小腹、腰侧**」→「从她**小腹**一路往上拖，
#   过了**乳沟**」⇒ 一整条**向上攀爬**的路径，与锚点的「唇边」**不同时点**。
#   ⇒ 同一帧里同时出现「腰部接触」与「口部接触」＝ 用户说的**多个器官肢体冲突**。
#
# 判据（确定性）：把每段映射到**接触点高度带**；锚点段的带一旦确定，
#   **继续向前只能收同带或更高带**（沿路径继续上行），遇到**更低带**立即截断
#   —— 更低带＝更早的时点，应当丢弃。
# ⚠ 保守取向（宁漏勿错）：
#   ① 只对**近身接触帧**（锚点段自身带非空）生效 —— 风景/文戏帧锚点带为空 ⇒ 整条不介入，
#      逐字节等于旧行为；
#   ② 带的判定只认**部位词**（不含单字「面」，避免「布面/两面」误命中）；
#   ③ **同一段**里 F 与 L 并存（口交＋抬腿的定格）⇒ 该段**带保持不清** ⇒ 不截断（保真优先）；
#   ④ 截断只**丢更早的低带段**、从不丢锚点段，也不动 `_subject_scoped_backfill` 的方向。
# ═══════════════════════════════════════════════════════════════════════════════

# 接触点**高度带**（只认部位名词；⚠ 刻意**不含**单字「面」——真机
# 「案角压纸的镇石」「布面」「两面」会误命中，与 `_VIEW_FACE_CONTACT_RE` 同源的教训）。
# ⚠ 「膝/跪/骑/坐」这类**姿势**词不是接触点 ⇒ 不进表（真机段 42「膝跪在被里不压她，
#   让它悬在她**唇边**」里「膝」只是姿势、接触点在唇 ⇒ 必须判成 F，不能判成混合）。
# ⚠ 上半身带**不只「脸」**：胸/乳/肩/肋同属**腰线以上**，必须一并收进
#   （真机踩过：漏了「乳沟/乳尖/胸部」⇒ 攀爬链 40/41 被判成纯下半身、窗口塌成锚点单段）。
#   与 `_VIEW_FACE_CONTACT_RE`（取景收束那张表）**同源同理**。
# ⚠ **高频词陷阱（真机零 LLM 逐段复算，`turn 1339a9a2b586`）——裸单字一律不收**：
#   ·「头」→ 狐头/尽头/抬头/心头/石头                                  （命中 4 段，全是噪声）
#   ·「人中」→「两**人中**间那道被缝」（＝人/中间）                      （命中 1 段，纯误伤）
#   ·「口」→ 门口/出口；「牙」→ 月牙                                    （改收 口鼻/口腔/嘴角/牙龈）
#   ·「腹」→ 一腹；「脚」→ 脚步；「足」→ 满足/不足；「阴」→ 阴影/阴冷/阴天
#   ·「股」→ 一**股**雌香（**量词**！这是最严重的一条）
#   ⇒ 全部改成**双字/限定**写法，宁可漏（宁缺勿猜）。
_TP_FACE_RE = re.compile(
    r"(?:嘴|唇角|嘴角|唇|口鼻|口腔|舌|脸颊|侧脸|脸|鼻梁|鼻尖|鼻|下颌|下巴|"
    r"颈窝|脖子|颈部|颈|锁骨|胸|乳沟|乳尖|乳头|乳房|乳|肩|肋|咽喉|喉咙|喉|"
    r"颧|腮|鬓|牙龈|齿|眼罩)",
)
_TP_LOWER_RE = re.compile(
    r"(?:下体|私处|阴部|阴唇|阴阜|阴道|阴蒂|下阴|阴户|小穴|穴口|后庭|"
    r"臀部|臀|屁股|股间|股沟|大腿|小腿|膝弯|腿|"
    r"脚踝|脚背|脚趾|脚心|脚掌|双足|足尖|"
    r"小腹|腰腹|腹部|腹股沟|腰|髋|胯|裆)",
)
# ⚠ **器官名（肉棒/阳具/龟头/柱身）刻意不进表**：它们是**器官**、不是**高度** ——
#   一个段里出现器官不等于「接触点在腰以下」。真机踩过：把「肉棒」放进下半身带后，
#   整条攀爬链**几乎每段都同时命中上/下带**判成 `?` ⇒ 判据整体失效、
#   `turn 1339a9a2b586` 的窗口该收的 2500 字**一个字都没收**（应该收到 22 段）。
#   器官的**位置**由同段的高度名词（腰/腹/腿/唇/胸）表达，那才是带。
_TP_BAND_FACE = "F"
_TP_BAND_LOWER = "L"
_TP_BAND_UNCLEAR = "?"
_TP_BAND_NONE = "."

# 接触动作信号（第 56 刀）：**只有身体名词不算接触**——真机门禁实锤两例：
#   ·「散乱的华袍残片**垂在腰侧**」＝衣着位置，不是接触点；
#   ·「她侧卧在石板上，双手仍被锁链**拷在腰前**，**双腿弯曲分开**」＝体位，不是接触点。
# 若不加本闸，这两段会被判成「下半身时点」而**误截断**，既有的
# `test_高潮重定向保留被叙述桥段隔开的连续复合动作链` 与
# `test_时间跳转后的末尾揭示锚点不得被前一时段高潮覆盖` 当场翻红。
# ⚠ 刻意**不**复用 `_ACTION_CONTEXT_TERMS`：那张表含「转向/看向/分开/弯曲」等
#   **非接触**姿态词，用它当接触闸等于没闸。
_TP_CONTACT_RE = re.compile(
    r"(?:贴|抵|压|蹭|磨|含|插|送|顶|托|拨|扣|握|抓|搁|悬|凑|挤|舔|吮|吻|"
    r"擦|拖|滑|拢|揽|搂|伸|探|碰到|触|塞|吞|舐|咬|叼|抽送|抽插|推进|推入|进入)",
)


def _timepoint_band(paragraph: str) -> str:
    """单段的接触点**高度带**：`F`（腰线以上：口/面/颈/胸）／`L`（腰以下）／
    `?`（两者并存、带不清）／`.`（**非接触段** ⇒ 桥接，保留且不截断）。

    ⚠ 先过 `_TP_CONTACT_RE` 这道**接触闸**：没有接触动作的段一律判 `.`
    （身体名词可能只是衣着/体位描述）。见上方常量注释的两条真机实锤。
    """
    if not _TP_CONTACT_RE.search(paragraph or ""):
        return _TP_BAND_NONE
    face = bool(_TP_FACE_RE.search(paragraph or ""))
    lower = bool(_TP_LOWER_RE.search(paragraph or ""))
    if face and lower:
        return _TP_BAND_UNCLEAR
    if face:
        return _TP_BAND_FACE
    if lower:
        return _TP_BAND_LOWER
    # 有接触动作但段内没有高度带名词（例：「他俯身贴近她。」）⇒ 高度未知 ⇒ 判桥接。
    return _TP_BAND_NONE


def _timepoint_band_of_anchor(paragraph: str) -> str:
    """锚点段的带：`?` 与 `.` 一律**视为不介入**。

    ⚠ 真机实测（`_tmp/probe_tp_ab.py`）：三帧的锚点段**全部**含姿势词
    （段 42「**膝跪在被里**不压她，让它悬在她唇边」＝ F 接触 ＋ L 姿势）
    ⇒ 若把「同段并存」判成 `?` 并据此放弃，本机制会**整体空转**。
    ⇒ 锚点带改用**接触点优先**：先看 F、再看 L（口/面接触优先于腰下——因为
      「悬在她唇边」这种句子的**动作焦点**在面，膝盖只是跪姿）。
    返回 `F`／`L`／`""`（空＝不介入）。
    """
    if _TP_FACE_RE.search(paragraph or ""):
        return _TP_BAND_FACE
    if _TP_LOWER_RE.search(paragraph or ""):
        return _TP_BAND_LOWER
    return ""


def _tp_has_band(paragraph: str, band: str) -> bool:
    """该段是否含指定高度带（`F`／`L`）。⚠ `?`（同段并存）**同时**含 `F` 与 `L`。

    不能写成 `band in "?"`——字符串包含判定对 `?` 恒为假，会把并存段误判成「不含」
    而触发多余的截断（真机踩过：攀爬链 40/41 被判成更早时点、窗口塌成锚点单段）。
    """
    if band == _TP_BAND_FACE:
        return bool(_TP_FACE_RE.search(paragraph or ""))
    if band == _TP_BAND_LOWER:
        return bool(_TP_LOWER_RE.search(paragraph or ""))
    return False


def _nearest_timepoint_start(paragraphs: list[str], index: int, window_start: int) -> int:
    """把取材窗口起点从 `window_start` 收到**离锚点最近的那个时点**（第 56 刀）。

    **语义：找「本时点段的起点」**——不是「只留同带段」。
    锚点段所在的那一小段连续动作（同一个接触高度带）从哪开始，窗口就从哪开始；
    再往前的段属于**上一个时点**（另一处接触点）⇒ 丢弃。

    锚点带为空（无接触证据）⇒ **原样返回** `window_start`（不介入，零回归）。
    否则从锚点段向前逐段看：
      · 段带**空**（`.`）⇒ 桥接/非接触段 ⇒ 收进，继续向上；
      · 段带**不含锚点带**（锚点 F 而该段只有 L）⇒ **上一个时点** ⇒ **在它的后一段截断**；
      · 段带**含锚点带** ⇒ 同一时点 ⇒ 收进，继续向上。

    ⚠ 与「只留同带」的区别（真机 `turn f926775566b0`）：攀爬路径的段是
      `L`（大腿）→ `FL`（小腹/胸）→ `F`（乳沟）→ `FL`（唇边，锚点）——
      它们**逐段递增**、本就是**同一条动作链**，全部保留才对；
      真正该丢的是更早那条**不同**的接触（例：先「贴大腿外侧」一长段、中间隔一段，
      再跳到唇边）。本实现只做「跨带下降」那一次截断，因此攀爬链被完整保留。
    返回新的窗口起点（不截断则逐字返回 `window_start`）。
    """
    anchor_band = _timepoint_band_of_anchor(paragraphs[index]) if 0 <= index < len(paragraphs) else ""
    if not anchor_band:
        return window_start
    start = window_start
    for previous_index in range(index - 1, window_start - 1, -1):
        band = _timepoint_band(paragraphs[previous_index])
        if band == _TP_BAND_NONE:
            # 无接触部位词 ⇒ **桥接段**（环境/反应/姿势）⇒ 保留，且**不**中断上溯。
            # ⚠ 必须同步推进 `start`：只 `continue` 不改 `start` 会把尾部桥接段丢掉
            #   （真机门禁实锤：`test_高潮重定向保留体位动作链…` 里首段「她仰卧在冰冷石板上。」
            #   是**体位**事实、不是更早接触时点，却被误判成窗口外）。
            start = previous_index
            continue
        if _tp_has_band(paragraphs[previous_index], anchor_band):
            # 同一时点（含 `?` 并存段）⇒ 收进窗口，继续向上。
            start = previous_index
            continue
        # 该段不含锚点带（＝更早的时点）⇒ 从它的**后一段**起算，并停止上溯。
        start = previous_index + 1
        break
    return start

def _is_action_context_boundary(paragraph: str) -> bool:
    if _SCENE_JUMP_LINE_RE.fullmatch(paragraph or ""):
        return True
    if len(paragraph) <= 60 and re.match(
        r"^\s*[^，。！？!?]{1,24}(?:转身)?(?:离开|离场|退场|走出|退出)", paragraph,
    ):
        return True
    return bool(re.match(
        r"^\s*(?:与此同时|另一边|另一处|镜头转到|场景转到|"
        r"(?:随后|然后|最终|这时)?\s*(?:他|她|他们|她们|众人|两人)"
        r"\s*(?:转身)?(?:离开|离场|退场|走出|退出))",
        paragraph,
    ))


_NON_NARRATIVE_PLACEHOLDER_RE = re.compile(
    r"\s*(?:"
    r"(?:图片|图像|插画|插图|配图|封面|头像|视频|音频|文件|附件)?"
    r"(?:加载|生成|处理|渲染|上传|下载)(?:中|失败|完成|成功)"
    r"|loading"
    r")[.。…·\s!！?？~～]*",
    re.I,
)


def _is_non_narrative_placeholder(paragraph: str) -> bool:
    """UI 占位串（「图片加载中...」等）不是叙事，必须挡在取材窗口之外。

    2026-09-18 真机实锤（`backend/_probe_anchor_chain_samples.json`）：L3 有一轮判据
    **直接把它选成锚点**（段 222），另一轮扩窗把它带进窗口末尾。设计稿 §6.5 早已把
    「非叙事占位串无机械闸」记为遗留项，此处收口。**整段**是占位串才算，叙事里正常
    出现「图片加载」不受影响。
    """
    return bool(_NON_NARRATIVE_PLACEHOLDER_RE.fullmatch(paragraph or ""))


def _scene_boundary_start(paragraphs: list[str], index: int) -> int:
    """从 `index` 向前回退到**场景边界之后**的第一段（沿用生产 40 段上限）。

    原属分支 ①/② 的扩窗逻辑，逐字搬移为公用（纯搬移、行为不变）——A′ 的锚点档扩窗
    与高潮档走同一把尺，两处口径必须同源。
    """
    start = max(0, index - 40)
    for previous_index in range(index - 1, start - 1, -1):
        if _is_action_context_boundary(paragraphs[previous_index]):
            start = previous_index + 1
            break
    return start


def _action_context_scan_start(paragraphs: list[str], index: int) -> int:
    """从 `index` 向前回扫**动作链**起点（沿用生产口径：≤13 段、最多跨 2 段中性间隔）。

    原为 `_visual_action_context` 末条分支的内联循环；「上下文事实增益」分支要用同一把尺
    （两处口径必须同源），故逐字搬移为公用函数——**纯搬移，行为不变**。
    与 `_scene_boundary_start`（回退到场景边界）是两把不同的尺，按分支取用。
    """
    start = index
    neutral_gap = 0
    for previous_index in range(index - 1, max(-1, index - 13), -1):
        previous = paragraphs[previous_index]
        if _is_action_context_boundary(previous):
            break
        if any(term in previous for term in _ACTION_CONTEXT_TERMS):
            start = previous_index
            neutral_gap = 0
            continue
        neutral_gap += 1
        if neutral_gap > 2:
            break
        start = previous_index
    return start


# 定格句窗口的**事实下限**（2026-09-20 第 15 刀）。真机实锤：L1 窗口 28 字（`屁股翘得更高了。`
# ／`“哈啊……♡”`／`清夏偷瞄了我一眼。`）、L2 窗口 20 字，两者**都没有任何环境事实**
# ⇒ 三档只能整段编造场景（`bed`／`bookshelf`／`bedside lamp`／`candlelight`，原文全无）。
# 【事实边界】在「邻域本来就没有画面事实」时无从约束，故必须在**取材层**补足。
_MIN_WINDOW_CHARS = 120
_BACKFILL_MAX_SCAN = 8


def _subject_scoped_backfill(
    paragraphs: list[str], window_start: int, index: int, subjects: list[str] | None,
    anchor_text: str = "",
) -> int:
    """窗口低于事实下限时**向前补足同主体事实**，返回新的窗口起点（不扩则原样返回）。

    只收**点名了「锚点句里已出现的本帧主体」**的段落——这是「同主体」的**保守充分条件**。
    ⚠ 不能放宽成「点名了 `subjects` 里任何名字」：**词表档的 `subjects` 是「在场全集」**，
    那样等于「谁在场都算同主体」，会把旁观者段一并收进来（门禁实锤：词表档测试里
    「明澜把双手贴到墙上」被误收）。锚点句里出现过的主体才是这一帧的主语候选。
    遇到不含本帧主体名的段落立即停 ⇒ 不会卷入他人：L2 前邻域紧贴**罗瑟琳**心理段
    （「这个念头让罗瑟琳感到无比厌恶…」），实测第 1 段即停 ⇒ 窗口逐字维持旧值（零回归）。
    纯台词段（引号）跳过但不中止：它画不出来、又最可能带他人名，却是同一动作链里的常见间隔
    （L1 的 `“哈啊……♡”` 就夹在躯体事实与锚点之间）。
    """
    if not subjects:
        return window_start
    scoped = [name for name in subjects if name and name in (anchor_text or "")]
    if not scoped:
        return window_start
    start = window_start
    for offset in range(1, _BACKFILL_MAX_SCAN + 1):
        candidate = window_start - offset
        if candidate < 0:
            break
        paragraph = paragraphs[candidate]
        if any(mark in paragraph for mark in _DIALOGUE_MARKS):
            continue
        if not any(name in paragraph for name in scoped):
            break
        start = candidate
        if len("\n\n".join(paragraphs[start:index + 1])) >= _MIN_WINDOW_CHARS:
            break
    return start


def _visual_action_context(
    paragraphs: list[str], index: int, *, subjects: list[str] | None = None,
) -> str:
    """保留高潮前连续动作链；允许两段环境/反应桥接，禁止稀疏抽样丢动作。

    `subjects`（本帧主体名集合）只作用于 A′ 扩窗分支：锚点句**不含其中任何名字** ⇒ 该句自身
    不可能是画面（台词 / 内心独白 / 拟声）⇒ 向前取到场景边界窗口。`subjects=None/[]`
    时逐字维持旧行为。真源：`docs/illustration-window-handoff-2026-09-18.md` §7.3。

    「上下文事实增益」分支（2026-09-19 新增，用户判定 nsfw_test.txt 单人段「状态丢失」）：
    锚点句是**定格结果句**时（句内无动作/高潮/结果词、且**含**主体名 ⇒ 前三条分支全不命中），
    窗口原会退化成锚点单句，体液/身体状态整体丢失——实锤：「浑身无力的清夏靠在公告栏上。」
    ⇒ 窗口 14 字，而「我把肉棒抽了出来」「精液吧嗒吧嗒地滴落」「從小穴里吐出精液的样子」
    都在锚点前 1–4 段，全在窗外。此分支向前回扫（与末条分支同尺 `_action_context_scan_start`），
    **仅当窗口相对锚点句新增 `_VISIBLE_BODY_TERMS`** 时采用窗口；纯心理 / 议论段
    （回扫窗口只有「或许我一直如此孤独」这类）不带新增事实 ⇒ 维持单句，静态文戏零回归。

    「定格句后向补叙收编」分支（2026-09-19 新增，用户判定 L2 画面跑偏）：事实增益只认
    躯体事实 ⇒ SFW 定格句（「塞蕾娜正微笑着。」）**前文**没有躯体词、**后文**才有状态
    补叙时，窗口仍退化成单句（真机：锚点 8 字 + 紧随「一副心满意足的模样。」才是本主体
    的画面事实）。而此类句子的前邻域常是**另一主体**的心理/动作段（罗瑟琳段紧贴锚点，
    零 LLM 普查实锤），任何向前回扫的连续窗口都必然卷入他人 ⇒ 方向转向**后向**：
    紧随段是同主体状态    补叙（无动作/结局词、非台词、非场景边界、≤`_FOLLOWUP_MAX_CHARS`
    字）才收编，**只收紧邻一段**（最小可预期；多段收集等真机证据再议）。`subjects` 为空
    （词表档）时不触发，逐字维持旧行为。**只服务低信息量定格句**：锚点段已自带
    `_VISIBLE_BODY_TERMS` 躯体事实时画面信息量足够 ⇒ 不收（门禁实锤：否则 NSFW 动作帧
    会把无关环境静物「桌上的茶杯还冒着热气。」误收进窗口）。已知上界：无法判定紧随段
    主语是否属于其他在场者（在场全集不进本函数）——中文叙事惯例下定格句的紧随短段多为
    同主体状态补叙，台词段（最可能带他人名）已被引号条件排除。
    """
    # ⚠ 分支逻辑（含「锚点句自身含动作词/高潮词/结果词/主体名」那四条判据）
    #   全部搬进 `_visual_action_window_range`，本函数只做「算区间 → 取最近时点 → 落文本」。
    start, end, cap = _visual_action_window_range(paragraphs, index, subjects=subjects)
    # ⚠ 2026-09-24 第 56 刀「取最近时点」＝**单一收口**：所有分支算完窗口后，
    #   在这里统一按「离锚点最近的那个时点」收一次。压在收口处而不是逐分支接线，
    #   是因为逐分支接线漏过 6 条返回路径中的 4 条（真机门禁实锤：既有的
    #   「高潮重定向保留体位动作链」「时间跳转后的末尾揭示锚点」三条用例当场翻红）。
    start = _nearest_timepoint_start(paragraphs, index, start)
    return "\n\n".join(paragraphs[start:end + 1])[-cap:]


def _visual_action_window_range(
    paragraphs: list[str], index: int, *, subjects: list[str] | None = None,
) -> tuple[int, int, int]:
    """算出取材窗口的**段区间** `(start, end, cap)`——`cap` 是字符截断上限。

    本函数是 `_visual_action_context` 的**纯区间**形态：把原先分散在 6 条 `return` 上的
    `"\\n\\n".join(paragraphs[a:b])[-N:]` 统一成「返回下标 + 上限」，
    好让「取最近时点」（第 56 刀）等**收口型**收束能在**唯一一处**施加。
    ⇒ 语义与分支优先级**逐字未改**（纯搬移）。
    """
    selected = paragraphs[index]
    # 2026-09-18 走查实锤（nsfw_test.txt）：该结果句常被单独成段（实测 26 字），而扩展条件
    # 原不含「射精」⇒ 片段退化成单段，提示词编译拿不到任何动作链，无从贴合剧情。
    # 「射精」与「高潮」同属动作链末端结果，一并向前取回。
    if any(term in selected for term in ("高潮", "绝顶", "痉挛", "颤抖", "临界", "射精")):
        # 高潮结果通常位于动作链末端；向前取到真实场景边界，而不是只保留最后两段反应。
        return (_scene_boundary_start(paragraphs, index), index, 5000)
    if not any(term in selected for term in _ACTION_CONTEXT_TERMS):
        if any(term in selected for term in _OUTCOME_TERMS):
            # 结果句是前方动作链的结局；从当前场景边界连续取到结果句，
            # 保留中间反应与关键物件，不做会丢事实的稀疏抽样。
            return (_scene_boundary_start(paragraphs, index), index, 5000)
        if subjects and not any(name in selected for name in subjects):
            # A′ 取材（2026-09-18 用户拍板走 A′、否决 B）：锚点句不含本帧任何主体名
            # ⇒ 它不可能是画面，改成向前取到场景边界窗口。
            # ⚠ 已知边界（不是缺陷，是刻意的上界）：锚点句**含部分**主体名时不扩窗
            #   （如「她只掰开了一边」只提到两名主体之一）。按 §8.3，「多人同框全都在
            #   窗口内」的上界是**选点**，选点归判据 LLM；本机制只向前取材，故不额外扩窗。
            return (_scene_boundary_start(paragraphs, index), index, 5000)
        window_start = _action_context_scan_start(paragraphs, index)
        if window_start < index:
            window = "\n\n".join(paragraphs[window_start:index + 1])
            if any(
                term in window and term not in selected
                for term in _VISIBLE_BODY_TERMS
            ):
                start = _subject_scoped_backfill(paragraphs, window_start, index, subjects, selected)
                return (start, index, 2500)
        # 「定格句后向补叙收编」：事实增益（只认躯体事实）未采用时，向后看一段——
        # 紧随段是同主体状态补叙才收编。到达此处时 subjects 非空 ⇒ 锚点必含主体名
        # （不含主体名的已被 A′ 分支接走），故 subjects 为空（词表档）必不触发。
        # 前置「锚点段不含躯体事实」＝本分支只服务**低信息量定格句**（「塞蕾娜正微笑着。」）；
        # 锚点段已自带小穴/后庭等可见事实时画面信息量足够，后向短段更可能是无关环境静物
        # （全量门禁实锤：「桌上的茶杯还冒着热气。」被误收进 NSFW 动作帧）⇒ 不收。
        if subjects and not any(
            t in selected for t in _VISIBLE_BODY_TERMS
        ):
            follow = paragraphs[index + 1] if index + 1 < len(paragraphs) else ""
            if (follow and not _is_action_context_boundary(follow)
                    and not any(term in follow for term in _ACTION_CONTEXT_TERMS)
                    and not any(term in follow for term in _OUTCOME_TERMS)
                    and not any(mark in follow for mark in _DIALOGUE_MARKS)
                    and len(follow) <= _FOLLOWUP_MAX_CHARS):
                start = _subject_scoped_backfill(paragraphs, index, index, subjects, selected)
                return (start, index + 1, 2500)
        start = _subject_scoped_backfill(paragraphs, index, index, subjects, selected)
        return (start, index, 2500)
    # 末条分支：动作链回扫。
    return (_action_context_scan_start(paragraphs, index), index, 2500)


def protected_illustration_scene_excerpt(text: str, visible_excerpt: str) -> str:
    """找回与可见高潮段对应的原始防拦截正文，供独立 Profile 沿用当前预设。"""
    body = image_prompt_extract.protected_narrative_text(text)
    paragraphs = [
        part.strip() for part in re.split(r"(?:\r?\n){2,}", body)
        if part.strip() and not part.lstrip().startswith("<")
        and not _is_non_narrative_placeholder(part)
    ]
    if not paragraphs:
        return body[-2500:]
    visible_parts = [
        part.strip() for part in re.split(r"(?:\r?\n){2,}", visible_excerpt or "")
        if part.strip()
    ]
    matched_indices: list[int] = []
    search_from = 0
    for visible_part in visible_parts:
        target_part = re.sub(r"\s+", "", visible_part)
        for index in range(search_from, len(paragraphs)):
            restored = re.sub(
                r"\s+", "", image_prompt_extract.restore_jailbreak(paragraphs[index]),
            )
            if target_part == restored or target_part in restored or restored in target_part:
                matched_indices.append(index)
                search_from = index + 1
                break
    if matched_indices:
        return "\n\n".join(paragraphs[matched_indices[0]:matched_indices[-1] + 1])[-2500:]
    target = re.sub(r"\s+", "", visible_excerpt or "")
    for paragraph in paragraphs:
        if target and target in re.sub(
            r"\s+", "", image_prompt_extract.restore_jailbreak(paragraph),
        ):
            return paragraph[-2500:]
    best = max(
        paragraphs,
        key=lambda paragraph: SequenceMatcher(
            None, target,
            re.sub(r"\s+", "", image_prompt_extract.restore_jailbreak(paragraph)),
        ).ratio(),
    )
    return best[-2500:]


def snap_offset_to_paragraph_end(text: str, offset: int | None) -> int | None:
    """把「锚点句尾」偏移吸附到**所在段落的末尾**（第 58 刀，2026-09-24 用户口径）。

    用户原话：「首先,插入到段落下方,不是段落中间」—— 锚点句常在段落中间，按句尾插入
    会把一张图**切进段落中间**。吸附到段落边界（2+ 换行）后，图落在整段之下。
    `offset=None`（锚点定位失败）原样返回 None；越界钳到文本长度。
    """
    if offset is None:
        return None
    source = text or ""
    if offset < 0:
        return 0
    if offset >= len(source):
        return len(source)
    m = re.search(r"(?:\r?\n){2,}", source[offset:])
    return offset + m.start() if m else len(source)


class AnchorLocation(TypedDict):
    """锚点定位结果（第 167 刀 · C 三级定位的返回合同）。"""

    tier: str          # exact / fuzzy / fallback / missing / positional
    offset: int | None  # missing ⇒ None；其它档为正文偏移
    similarity: float  # 0..1（exact=1；fallback/missing=0）


def illustration_anchor_location(
    text: str,
    requested_anchor: str = "",
    *,
    allow_climax_fallback: bool = True,
    fuzzy_min_ratio: float = 0.6,
    fuzzy_scoring: str = "longest",
) -> AnchorLocation:
    """锚点定位的**分档**入口。

    - `exact`：逐字（含还原破甲标记后的逐字）命中；
    - `fuzzy`：段落相似度 ≥ `fuzzy_min_ratio`；`fuzzy_scoring="blocks"` 用
      「匹配块总长/锚点长度」，对「中间少两个字」这类近似复制更稳；
    - `fallback`：模糊失败后按视觉高潮评分选段（非分镜路径保留的历史行为）；
    - `missing`：`allow_climax_fallback=False` 且全不匹配 ⇒ 不产生 offset。

    默认参数下与历史 `illustration_anchor_offset` 逐字节一致。
    """
    source = text or ""
    content = re.search(r"<content\b[^>]*>(.*?)</content>", source, re.I | re.S)
    if content:
        start, end = content.start(1), content.end(1)
    else:
        tail = re.search(r"(?:\r?\n){2,}\s*<(?:status|状态更新|表格更新)\b", source, re.I)
        start, end = 0, tail.start() if tail else len(source)
    needle = (requested_anchor or "").strip()

    def located(tier: str, offset: int | None, similarity: float) -> AnchorLocation:
        return {
            "tier": tier,
            "offset": offset,
            "similarity": round(float(similarity), 4),
        }

    def complete_sentence(offset: int) -> int:
        while offset < end and source[offset] in _ANCHOR_TRAILING_PUNCTUATION:
            offset += 1
        return offset

    if needle:
        found = source.rfind(needle, start, end)
        if found >= start:
            return located("exact", complete_sentence(found + len(needle)), 1.0)
        visible, offsets = image_prompt_extract.restore_jailbreak_with_offsets(source[start:end])
        normalized_needle = image_prompt_extract.restore_jailbreak(needle)
        normalized_found = visible.rfind(normalized_needle)
        normalized_end = normalized_found + len(normalized_needle)
        if normalized_found >= 0 and normalized_end > 0:
            return located(
                "exact", complete_sentence(start + offsets[normalized_end - 1]), 1.0)

        def normalized(value: str) -> str:
            return re.sub(r"[\s，。！？!?、；;：:…'\"“”‘’（）()]", "", value)

        normalized_needle = normalized(normalized_needle)
        # (score, paragraph, 对齐跨度在 visible 里的结束位置)
        best: tuple[float, re.Match[str], int] | None = None
        for paragraph in re.finditer(r"\S(?:.*?\S)?(?=(?:\r?\n){2,}|\s*\Z)", visible, re.S):
            if paragraph.group(0).lstrip().startswith("<"):
                continue
            paragraph_text = normalized(paragraph.group(0))
            if not normalized_needle or not paragraph_text:
                continue
            matcher = SequenceMatcher(None, normalized_needle, paragraph_text)
            if fuzzy_scoring == "blocks":
                # 近似复制（中间删/改几个字）会把最长连续块截断；先取「首块起点→末块终点」
                # 的对齐跨度，再算整段相似度——既认得出只差两字，也不会把「命中一句、
                # 段落很长」误判成 1.0。偏移取**对齐跨度末尾**而非段尾：幽灵锚点才能
                # 落回被复制那一镜的同位（段尾会把近似复制推到无关位置）。
                blocks = matcher.get_matching_blocks()
                if len(blocks) < 2:
                    continue
                span_start = blocks[0].b
                span_end = blocks[-2].b + blocks[-2].size
                score = SequenceMatcher(
                    None, normalized_needle, paragraph_text[span_start:span_end],
                ).ratio()
                span_end_visible = paragraph.start() + span_end
            else:
                score = matcher.find_longest_match().size / len(normalized_needle)
                span_end_visible = paragraph.end()
            if score >= fuzzy_min_ratio and (best is None or score > best[0]):
                best = (score, paragraph, span_end_visible)
        if best is not None:
            span_end_visible = max(1, min(len(offsets), best[2]))
            return located(
                "fuzzy",
                complete_sentence(start + offsets[span_end_visible - 1]),
                best[0],
            )
        if allow_climax_fallback:
            # 非分镜路径（单图/高潮点）保留历史行为：模糊失败按视觉高潮选段。
            fallback = fallback_illustration_anchor(source)
            if fallback:
                found = source.rfind(fallback, start, end)
                if found >= start:
                    return located(
                        "fallback", complete_sentence(found + len(fallback)), 0.0)
        return located("missing", None, 0.0)
    body = source[start:end]
    matches = list(re.finditer(r"\S(?:.*?\S)?(?=(?:\r?\n){2,}|\s*\Z)", body, re.S))
    candidates = [match for match in matches if not match.group(0).lstrip().startswith("<")]
    # 2026-09-01 用户实锤：无锚点直接取末段 = 图插到底部。改评分选段，
    # 评分选不中才退回首段（而非末尾收束段）。
    fallback = fallback_illustration_anchor(source)
    if fallback:
        found = source.rfind(fallback, start, end)
        if found >= start:
            return located("fallback", complete_sentence(found + len(fallback)), 1.0)
    chosen = candidates[0] if candidates else (matches[0] if matches else None)
    if chosen is None:
        return located("positional", end, 1.0)
    anchor = start + chosen.end()
    while anchor > start and source[anchor - 1].isspace():
        anchor -= 1
    return located("positional", anchor, 1.0)


def illustration_anchor_offset(text: str, requested_anchor: str = "") -> int | None:
    """兼容入口：默认行为与历史逐字节一致（模糊 0.6 + 高潮段回退）。"""
    return illustration_anchor_location(text, requested_anchor)["offset"]


# ── 判据档：高潮点定位判据（用户态 prompt）的**输出解析与 evidence 校验** ──────────
# 分工（2026-09-18）：判据正文属主是 illustration_prompt_store（用户可改，只开放
# 「想让模型怎么想」）；**「程序怎么读」在本节**——字段名、宽容解析、逐字落文校验，
# 程序侧固定拼接、用户改不到（一改就是全链静默失败）。

# 单条锚点的字段。⚠ 2026-09-24 **第 57 刀**新增 `score`（多批生图的排序分）。
# 2026-11-09 新增 `shot_type` / `transition_desc`（全局模式分镜序列的镜头类型与运镜描述）；
# 同日「覆盖式分镜」再增 `framing` / `camera_motion` / `subject_motion` / `sound_cue`
# （景别、机位运动、主体运动、触发声/事件）——固定机位也必须写主体怎么动。
# `ANCHOR_INTENT_FIELDS` 保持为**单条**字段集：老代码与测试按「逐字段出现在合同正文里」
# 校验它（`test_判据合同…`）⇒ 加字段必须同时把该字段写进合同文本，否则那条锁会红。
ANCHOR_INTENT_FIELDS = (
    "anchor", "composition", "subjects", "reason", "score", "paragraphs",
    "shot_type", "transition_desc", "image_timing", "locale",
    "framing", "camera_position", "camera_motion", "subject_motion", "sound_cue",
    "video_beats",
    # 第 119 刀：判据直出的**英文可见事实短语**＝图片内容段事实主路径（词汇无关——
    # 判据写什么就有什么，中文→英文映射表降级为「判据没给事实时」的兜底）。
    # ⚠ 键名 `image_facts`：`visual_facts` 已被上游「未知专名物件」契约占用
    #   （[{kind, fact, evidence}]，deterministic fallback 的真源）——撞名会劫持它。
    "image_facts",
    # 第 149 刀：一帧之内「承重 / 朝向 / 双手在哪」的**结构化画面事实**（单一属主）。
    # 真机缺陷：正文「两只手撑到地上」+ 姿势合同「双手放在臀部上」同时进 prompt。
    # 判据在这里给画面坐标（英文枚举），下游只消费 `pose_facts` 模块的翻译层。
    "pose_facts",
)
# 顶层键：判据一次输出**一整个列表**（多批生图的地基，第 57 刀）。
ANCHOR_INTENTS_KEY = "anchors"
# 覆盖式分镜的**关键帧**硬上限：每个关键帧只出一张图，近景写进该帧的 video_beats。
# 2026-11-09 用户口径「文章说了什么就拍了什么」：长正文不能只取 8 帧，抬到 12 帧；
# 仍按正文序覆盖，不做分数裁剪。
STORYBOARD_MAX_SHOTS = 12

# 只读输出合同：由 anchor_intent_system() 拼在用户判据之后，前端只读展示。
# 字段名从 ANCHOR_INTENT_FIELDS 生成，防两处漂移。
#
# ⚠ 2026-09-24 **第 57 刀**：合同由**单锚点**改为**锚点数组**（多批生图的前置）。
#   两条零回归锁：
#     ① 纯声明、不含实现细节；`viewpoint` 等既有条款一律不动；
#     ② **解析层同时兼容旧单条形态**（见 `parse_anchor_intents`）⇒ 用户手上那份旧判据
#        即使仍按单锚点输出，也逐字节维持旧行为（A/B 只改「一次问几个」）。
#   成本：合同变长约 120 字，但判据只调一次（**不增加调用次数** —— 一次问清全部锚点）。
ANCHOR_INTENT_CONTRACT = (
    "字段固定为 " + "、".join(ANCHOR_INTENT_FIELDS) + "，只输出严格 JSON，"
    "不要 markdown 代码块、不要任何解释文字，字符串一律用英文半角双引号：\n"
    '{"anchors": [{"anchor": "...", "composition": "...", "subjects": ["..."], '
    '"reason": "...", "score": 0, "paragraphs": [0], "shot_type": "establish|cut|move|move_single", '
    '"transition_desc": "", "image_timing": "start|mid|end", "locale": "", "framing": "", '
    '"camera_position": "", "camera_motion": "", '
    '"subject_motion": "", "sound_cue": "", "video_beats": ['
    '{"duration_s": 3, "cut": false, "framing": "", "camera_position": "", "camera_motion": "", '
    '"subject_motion": "", "description": "", "video_action": "", "source": "", "sound_cue": "", '
    '"viewpoint": "pov|observer"}], '
    '"image_facts": ["a visible detail in the reference frame"], '
    '"pose_facts": {"support": "knees|lying|standing|sitting", "facing": '
    '"away_from_viewer|toward_viewer|side_view", "hands": [{"owner": "subject|narrator", '
    '"relation": "behind_body|on_floor|in_front|at_side|holding", '
    '"target": "own_buttocks|own_stockings|own_thighs|partner|floor", '
    '"action": "supporting|tearing|gripping|touching|reaching"}]}}]}\n'
    "· **image_facts 必填（英文可见事实，图片内容段的事实主路径）**：每条锚点 3–8 条英文短语，"
    "只写**画面里看得到**的姿势/动作/衣物/道具/身体状态（如 `kneeling on all fours`、"
    "`milk squirting from the breast`、`the wedding gown bunched up around her waist`、"
    "`a leather collar around her neck`），逐条 ≤12 词、动词短语优先；"
    "⛔ 只写英文——写不出就不写该条，不得编造、不得写中文。"
    "**这一条是编译层判断「这张图能否承载后面几拍」的唯一依据**（缺席时只能按近景合并，"
    "镜头会被拆得比实际需要更碎），所以每条锚点都必须给，且要写到道具/服装/关键部位一级；\n"
    "· **pose_facts（本帧的姿势方位事实，判据直出）**：写这一帧的**承重** `support`、"
    "**朝向** `facing`（以镜头为坐标：`away_from_viewer`＝背对镜头）与**每只手在哪** "
    "`hands`（`owner`＝subject 角色本人 / narrator 镜头角色；`relation`＝手**相对角色自己"
    "身体**的位置，不是相对镜头；`target`＝手接触什么；`action`＝手在做什么）。"
    "**`target` 与 `relation` 必须自洽**：`target=floor`（手在支撑面上，床面/床单/地板都算）"
    "⇒ `relation` 只能是 `on_floor`；`target=own_buttocks` ⇒ 只能是 `behind_body`。"
    "两者不一致时编译层以 `target` 为准（接触面比方位更可靠，地板就是地板），"
    "但你必须一次写对——`relation` 判错会让整幅画面的方向反过来。"
    "⚠ 只写本帧正文确认存在的，"
    "拿不准就留空 `{}`——空对象＝旧行为。⛔ 不得与 image_facts 自相矛盾；"
    "正文写「双手撑地」但这一帧其实是膝部承重、双手在身后做事时，"
    "必须写 `support`＝真实承重部位、双手 `relation`＝`behind_body`——"
    "图片编译、正文仲裁与视频链都以本字段为唯一事实源；\n"
    "· anchors：本段剧情的**关键帧清单**（按自然段逐段覆盖，数量随段落数，**不设 12 上限**），"
    "按正文先后排列（**不要**按分数排序）。"
    "每个关键帧只生成**一张图**；同一角色/场景的多个近景（手/胸/背/腰/脚）**不要再单独出图**，"
    "写进该关键帧的 video_beats，用同一张图生成一支多镜头视频。"
    "必须覆盖：开场环境、人物入场、关键动作、结尾；一个可画的时刻都没有就输出 [];\n"
    "· **覆盖账本 `paragraphs`**：每个关键帧必须写它覆盖的自然段号（输入里的 `[段 N]`），"
    "例如 `[0,1]`；**所有自然段必须至少被一个关键帧覆盖**。纯对白段可以写进相邻关键帧的"
    " video_beats，但段号仍要列进该帧的 `paragraphs`，并在 beats 写口型。"
    "⛔ 单个关键帧最多覆盖 4 个自然段、最多 4 拍；超过 4 段或 4 拍必须拆成多个关键帧。\n"
    "· **逐段覆盖（文章说了什么就拍什么）**：按自然段顺序，每个有画面/动作/环境/时间变化的"
    "段落都必须落到某一关键帧或其 video_beats，**不得跳段**；环境与时间推进句（如「半个下午"
    "过去，四周比先前安静」「收工时天边刚起暗色」）必须成为 establish 或写进相邻帧的"
    " beats（环境/光线变化），不能只留在正文里；\n"
    "· **对白必须拍说话动作**：即使不生成音频、sound_cue 留空，也要在 video_beats 写清"
    "「开口 / 嘴唇开合 / 侧脸口型 / 喉部动作」等可拍动作，**不能省略说话动作**；\n"
    "· **细节不丢**：正文写到的动作、道具、视线、光线、时间变化按顺序写进 beats；"
    "不要用抽象情绪替代可拍细节（「她很紧张」⇒ 写「指尖攥紧裙摆、呼吸变浅」）；\n"
    "· **anchor 必须是画面动作句**：不能拿纯对白/引号内台词当 anchor；"
    "对白只写进 beats 的口型（开口/嘴唇开合）；\n"
    "· **video_beats.source 必填**：逐字摘录该拍所属正文窗口的原文（含标点、不含换行，不超过 40 字）；"
    "不得改写、翻译或概括。找不到逐字出处时留空，程序按旧数据兼容观测；\n"
    "· **直白镜头语言**：beats 写可见的光线/位置/动作，不照抄拟人/比喻"
    "（「晨光爬上树冠」⇒「晨光照在树冠上」）；每段 beats 只写本镜时间窗口内的画面，"
    "不得把其他段落的对话/动作塞进来；\n"
    "· **图片1是本镜第 1 段的起始画面**：anchor 与图片描述写第 1 段开始时的构图/动作；"
    "若只能提供中段/尾帧画面，`image_timing` 必须写 mid/end，并在第 1 段说明图片之前发生什么；\n"
    "· **环境/时间变化单独成镜**：场景、通道、天色、光线等环境变化要成为 establish 关键帧，"
    "或由上一镜的尾段承载；⛔ 不要把环境塞进人物关键帧的第 0 段、人物动作写在后面——"
    "这样首帧图与视频开头对不上；\n"
    "· **每帧写 `locale`**：该镜所在地点，**只能取自本镜正文实际写出的空间**（与 scene_anchor 同源）；"
    "⛔ 不得照抄示例场景，⛔ 不得由题材/动作/道具关键词推断出正文没写的地点"
    "（正文写「书房」就写书房，不因动作是「读书」就推断成「图书馆」）；**不要沿用结尾场景**；"
    "正文没有明确空间就留空，缺失时下游回落全局 locale；\n"
    "· **每一拍必须写 `camera_position`**：机位方位 + 高度（左/右/前/后、平视/俯视/仰视，"
    "中文自由文本），固定机位也要写；`camera_motion` 只写运动方式，两者不得互相替代。"
    "**POV 的 `camera_position` 必须由叙事者当前身体位置推导**：先在心里定他此刻在她身后/"
    "身下/面前/侧面（站/跪/坐/躺、眼高），再写他从那里看出去的方向与高度；"
    "正文写「从身后/后入/贴着背」⇒ 只能是「她身后·俯视/平视」，不得写「侧前方」；"
    "只有正文写面对面才写正面。⛔ 不得为了构图好看另选一个旁观机位再冠以「叙事者视线」；\n"
    "· **身体部位必须带归属**：镜头角色（第一人称叙事者）写「镜头角色的XX」，"
    "其他角色写「角色名的XX」；⛔ 不得只写「柱身/胸/手/腰」这类没有归属的部位名；\n"
    "· **动作流程完整**：连续动作（进门→放下物件→走近→坐下→摊开）按顺序写进 beats，"
    "第 1 段从流程起点开始，不得只留下半段；原文写「凑过去看」用推近/跟移，"
    "不要改成硬切到特写；\n"
    "· **性描写段落不得跳过**：按接触/动作分段给关键帧或 beats，保持逐段覆盖；"
    "可以含蓄构图，但不允许整段消失；\n"
    "· **第一帧必须是 establish（环境空镜）**：先交代空间与氛围（场景、道具、光线、"
    "群演/宠物在做什么），此时主要人物可以不出现；不要用人物特写开场;\n"
    "· **人物入场帧＝全身像关键帧**：video_beats 里按时间写「0–3s 沿通道向前走 → "
    "3–6s 硬切到她肩头俯拍 → …」；近景只用这一张全身图，不另生图。"
    "只有正文明确写到镜头连续穿过空间时才用 move / move_single；\n"
    "· anchor：原文中逐字出现的一句话（含标点、不含换行），必须能在正文里原样找到——"
    "归一化比对时忽略空白与各类引号，但**不做模糊匹配**，找不到即**该条**作废"
    "（其余条目照常采用）；\n"
    "· composition：特写 / 中景 / 全身 / 双人同框 / 多人同框 / 远景 / 环境空镜；\n"
    "· subjects：关键帧画面上应出现的主要角色名；establish 可只写群演/宠物，没有人物就写 [];\n"
    "· reason：一句话说明为什么选这里（不超过 40 字）；\n"
    "· score：0–100 的整数，这一帧对读者的价值有多大（越大越该出图）。"
    "同一段剧情里各关键帧的分数必须**彼此可比**——不要都给同一个数。\n"
    "· shot_type：关键帧之间的衔接类型。establish＝环境空镜；cut＝本关键帧单图延伸，下一关键帧"
    "硬切进入；move＝本关键帧到下一关键帧的双图运镜（下一帧必须存在、同场景、"
    "transition_desc 非空）；move_single＝本关键帧单图运镜（transition_desc 必填）。"
    "拿不准就写 cut，宁硬切不乱晃。\n"
    "· transition_desc：move / move_single 必填；establish 若机位在动也必填。≤200 字。\n"
    "· framing / camera_motion / subject_motion / sound_cue：关键帧级别的默认景别、机位运动、"
    "主体运动与触发声；若该帧有 video_beats，以 beats 内字段为准。"
    "subject_motion **固定机位也必须写**（走路、呼吸起伏、胸口随步伐起伏…）。\n"
    "· **video_beats**：本关键帧视频内部的时间轴，1–4 段；每段："
    "`duration_s`（该段秒数，1–8，合计 5–15s）、`cut`（true＝本段开头硬切到新机位，"
    "false＝延续上一段）、`framing`（景别/角度）、`camera_motion`（机位怎么动）、"
    "`subject_motion`（主体怎么动，固定机位也必须有）、`description`（该段画面内容/过渡）、"
    "`sound_cue`（触发声/事件，可空）、`viewpoint`（pov＝镜头就是叙事者本人的眼睛，"
    "只能拍他所在位置看得到的东西，camera_position 只写「叙事者视线·角度」，不得出现他的全身；"
    "observer＝第三人称旁观机位，可以写「她右后方/床尾/贴地」这类叙事者不在的位置，"
    "叙事者不出现在画面里；拿不准就看这一段机位是不是叙事者本人站的位置）。\n"
    "· **video_action（每拍可选，T179）**：**给视频生成模型的执行指令**——"
    "写「谁 / 身体的哪个部位 / 做什么动作 / 可见结果是什么」，用直白的物理描述；"
    "⛔ 不得使用比喻、借代或文学修辞（例如不得用器物/容器的隐喻指代身体部位）。"
    "**本要求只约束本字段的取值**：`anchor`、`description`、`subject_motion` 等既有字段的写法"
    "**不受此条影响**，该用文学表达的地方照旧。留空＝视频时间分镜沿用 `description`；"
    "写了就不与 `description` 拼进同一段（视频模型收到两份描述会二选一，更容易丢动作）。\n"
    "⛔ **每段必须写成可拍画面，不是剧情摘要**：`description` 写 60–120 字可见画面"
    "（环境/道具、光线方向、背景活动、与上一段或图片1的连续性），"
    "`subject_motion` 写「起始姿态 → 动作 → 终点」，`camera_position` 写「机位在哪 + 朝哪 + 高度」；"
    "不许只写「她向前走」「气氛安静」「她停下」这种没有画面信息的短句。\n"
    "⛔ **只扩写原文已有的事实**：不得新增原文没有的天气、光源方向、道具、颜色、数量；"
    "原文说「新抄的名单」就不能写成「泛黄的名单」，原文没写光从哪来就只写「午后日光」"
    "或「室内光」，不编造「从右侧斜射」。\n"
    "⛔ **图片所在拍的第一句写「起帧对齐图片1：<图片里的姿态>」**，再写这一段怎么动；"
    "不能让图片那一拍从另一个姿态开始（图片是站定，就不能从「从画面深处走来」开始）。\n"
    "⛔ **示例只演示字段格式与密度，严禁照抄示例的场景/道具/人物/动作/光线**：`locale` 只能取自"
    "本镜正文实际写出的空间，每段 `description`/`subject_motion`/`camera_position` 的事实必须从"
    "**本镜 `locale` 与正文**读取，"
    "不得沿用示例或其他镜的场景；主体当前姿态以本镜正文与图片1为准（站定/坐定/跪定/躺定），"
    "不得把别的镜的行走/环境开场套进来。非入场镜的第 0 段必须「起帧对齐图片1」写图片里的当前姿态，"
    "环境空镜单独成 establish 镜（见上），不塞进人物镜第 0 段。\n"
    "示例（两拍，纯格式占位模板；尖括号 <…> 是占位符，必须按本镜正文与图片1填写，"
    "⛔ 不得照抄占位文字、不得引入正文没有的场景/道具/光线）：\n"
    "  {\"duration_s\":3,\"cut\":false,\"framing\":\"中景，主体占画面中段偏右\","
    "\"camera_position\":\"<场景>侧前方·平视（机位在主体右侧一步，眼高约1.6m，朝其上半身）\","
    "\"camera_motion\":\"固定机位\","
    "\"subject_motion\":\"起帧对齐图片1：<起始姿态>→<动作>→<终点，按本镜正文与图片1>\","
    "\"description\":\"起帧对齐图片1：<本镜可见画面，60–120字：环境/道具、光线、背景活动、"
    "与图片1的连续性，全部按正文>\","
    "\"video_action\":\"<谁/身体哪个部位/做什么动作/可见结果，直白物理描述，按正文>\","
    "\"sound_cue\":\"<触发声，可空>\",\"viewpoint\":\"observer\"}\n"
    "  {\"duration_s\":3,\"cut\":true,\"framing\":\"特写，<主体局部>占画面下半\","
    "\"camera_position\":\"<场景>上方·俯视（机位在主体正上方，略高于其平面）\","
    "\"camera_motion\":\"缓慢推近\","
    "\"subject_motion\":\"<该局部的动作过程，按本镜正文>\","
    "\"description\":\"硬切到<局部>特写；<该局部可见画面，60–120字，按正文>；背景虚化\","
    "\"video_action\":\"<该局部的执行指令：部位/动作/可见结果，直白物理描述，按正文>\","
    "\"sound_cue\":\"<触发声，可空>\",\"viewpoint\":\"observer\"}\n"
    "（以上字段名与 anchor 校验规则是程序解析合同，不由判据决定；判定不合规时本次锚点"
    "回退中文词表，不会中断出图；shot_type 缺失/非法按 cut 处理。）"
)

_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>[\s\S]*?</think>", re.I)
_ANCHOR_INTENT_JSON_RE = re.compile(r"\{[\s\S]*\}")
# 第 57 刀：判据可能直接吐**裸数组**。⚠ 不能用 `\{[\s\S]*\}` 加 `\[[\s\S]*\]` 各试一遍 ——
# 贪婪的 `\{…\}` 会把裸数组里**第一个对象**当成整块（真机测试实锤：`[{"a":1},{"b":2}]`
# 只解析出 1 条）。⇒ 取**起点更靠前**的那个容器，才能正确切出外层。
_ANCHOR_INTENT_JSON_ARRAY_RE = re.compile(r"\[[\s\S]*\]")
_ANCHOR_INTENT_FULLWIDTH_QUOTES = str.maketrans({"\u201c": '"', "\u201d": '"'})
# evidence 归一化比对：忽略空白与中英标点/引号。刻意是 `illustration_anchor_offset`
# 那套的**超集**（多收半角 `, .`）——模型逐字引用时经常把全角顿号/句号换成半角，
# 而定位插入点与判定 evidence 的容错诉求相反：前者宁可模糊也要给出位置，后者必须
# 逐字认账，所以这里放宽容错面、但绝不放宽到模糊匹配。
_ANCHOR_MATCH_STRIP_RE = re.compile(r"[\s，。,.！？!?、；;：:…'\"“”‘’（）()「」『』【】《》〈〉]")

# 锚点「够不够像」的统一阈值：判据层回退（`_anchor_intent_recover`）与取材层选址
# （`illustration_scene_excerpt` 的相似度兜底）**共用同一个数**——两处口径必须同源，
# 否则会出现「判据层说找到了、取材层换一段」的分叉。定在 0.6 是实测：真实造词锚点
# 与目标真实段落 ratio≈0.727（L3 留样），而无关段落 ≤0.26（同上），阈值落中间有余量。
# 与 `illustration_anchor_offset` 的段落兜底同值（那里用的是 longest-match 口径，更严）。
_ANCHOR_NEEDLE_MATCH_RATIO = 0.6


STORYBOARD_JUDGE_OVERRIDE = (
    "\n\n【分镜模式覆盖（优先于上文判据）】\n"
    "本模式不是「选一张高潮图」，上文判据中与以下冲突的排除项一律不适用：\n"
    "· 「带引号的成句对白只有声音、没有画面」不成立：对白必须拍说话动作"
    "（开口 / 嘴唇开合 / 口型），可以只写口型、不写声音；\n"
    "· 「动作只取收束的一瞬」不成立：动作过程按「进门→放下物件→走近→坐下→摊开」的顺序"
    "分段，不得只留下半段；原文写「凑过去看」用推近/跟移，不要硬切到特写；\n"
    "· 环境/时间推进句（四周安静、天边起暗色）必须单独成 establish 镜或写进相邻帧 beats；\n"
    "· 性描写段落不得跳过，按接触/动作分段给关键帧或 beats；\n"
    "· 图片1选本镜信息最足的一拍；中段用 image_timing=at 和逐字 image_source 定位，保留之前的拍。\n"
)


# 生成型分镜的任务序言（第 113 刀自 probe_shot_plan 下沉，生产 shots 模式同源）。
# 拼在用户判据与输出合同**之前**：先确立「编剧逐段覆盖」身份，再给判定规则。
STORYBOARD_GENERATION_PREAMBLE = (
    "【分镜编剧任务】\n"
    "你现在以本作品编剧/导演的身份工作，不是在挑一张「高潮图」。\n"
    "先按空间和连续动作划分视频，逐段核对正文覆盖。动作、画内说话、环境变化和性描写都可进入 video_beats。"
    "每支视频一张参考图，选最能交代关键信息的一拍，可以是中段切入的新构图；单支至多覆盖 4 个自然段和 4 拍。\n"
    "所有镜头描述用直白可视语言：拟人/比喻转成可见的光线、位置、动作"
    "（「晨光爬上树冠」→「晨光照在树冠上」），不要照抄文学化句子；"
    "每段 beats 只写本镜时间窗口内的画面，不得把其他段落的对话/动作塞进来；"
    "anchor 必须是画面动作句，不能是纯对白。\n"
    "身体部位必须带归属：镜头角色写「镜头角色的XX」，其他角色写「角色名的XX」；"
    "不得只写「柱身/胸/手/腰」这类裸部位名。\n"
    "只输出严格 JSON（格式见最后的输出合同），不要写解释或正文续写。\n\n"
)

_STORYBOARD_VIEWPOINT_CONTRACT = (
    '逐拍决定画面视角。默认 observer（第三人称旁观）。主角不在场、主角在画面中、或要揭示主角看不到的信息时，用 observer。'
    '只有正文明确展开主角眼中可见的画面，且镜头确实从主角眼位看出去时，用 pov；pov_source 逐字摘自本拍 source，须含主角和其视线动作。'
    '例如主角抬眼后，重点若是读清眼前的字，就从眼位拍字，不再把抬眼或主角本人写进该拍。'
    '叙述用「我」、主角在场、情绪描写或只听见声音都不能单独证明 POV。回到旁观或转入主角眼睛时明确切镜。\n'
)

_STORYBOARD_PRESENTATION_CONTRACT = (
    "【镜头呈现】先找本段使后续成立的事实（约定、触发、发现、结果），再决定观众何时看见或听见。"
    "开头和结局都要落到实际拍，不能只在 paragraphs 写段号。每拍用 source 的逐字原文定位，"
    "camera_position 写镜头相对地标的位置及朝向，camera_motion 才写固定、跟拍或推近。"
    "video_action 写可见动作和结果，focus 写一个必须看清的对象及当前可见状态，普通动作可留空。\n"
    "每拍的机位和重点写短语，动作优先一句短句，source 只摘足以定位的连续原文。\n"
    "交代空间先同框给主体、通路和去向。连续动作优先保留触发与结果同框，"
    "遮挡后才发生的发现留到越过遮挡，再切给被发现的对象。"
    "文字、信号和状态差别需要辨认时给足景别和停留，前后保持共同参照。"
    "陪人物发现可用明确眼位，其余旁观。普通段落不反复加特写、慢放或反应。\n"
    "叙述诗、比喻、预兆和对白提及的往事或设想不直接成为正在发生的镜头。"
    "把这些句子的段号归给相邻事件；描写现实环境的段落将可见陈设放进相邻拍。"
    "对白拍当下的说话者或听者，交代会改变后续行动的意思，禁止把复述当作再演一次。\n"
)

SCENE_LINKED_CLIP_CONTRACT = (
    '【场景联动】你为已有房间图和角色状态图安排视频。只输出 JSON，每支视频一个 anchor。\n'
    '{"anchors":[{"anchor":"开场原文","clip_end":"结束原文","paragraphs":[0],"locale":"具体房间",'
    '"shot_type":"cut","framing":"中景","transition_desc":"","subjects":["人物姓名"],'
    '"image_timing":"scene","video_beats":[{"duration_s":3,"cut":false,"framing":"中景",'
    '"camera_position":"地标附近，朝向目标","camera_motion":"固定机位","video_action":"","focus":"","source":"本拍原文","locale":"",'
    '"sound_cue":"","viewpoint":"observer","pov_source":"",'
    '"wardrobe":[{"actor":"人物姓名","outfit":"白色婚纱","evidence":"人物姓名穿着白色婚纱入场"}]}]}]}\n'
    '按实际空间和连续时间划段。室内、门槛或遮挡内外分别使用各自的地点图。'
    '先确定独立取景的最小空间，再切视频。大地点用「上级场所/当前空间」命名；同一洞窟的外侧、入口通道、深处石室也分开。'
    '每支的 locale 写开场实际所处空间。若一支跨了空间，在切到新空间的那一拍写 locale，'
    'source 必须逐字包含到达或显示该空间的证据。普通换机位沿用原空间，locale 可留空。返回原地复用原地点名。'
    '同房间连续动作在同一支用最多四拍写完。paragraphs 列出覆盖的自然段号。'
    'anchor、clip_end 与每拍 source 从本段原文逐字摘录，最后一拍覆盖 clip_end。'
    'subjects 列出整支视频里可见的人物。每拍写清从房间哪个位置往哪里拍，景别和移动方式，'
    '人物相对门、家具或道具的位置，以及人物或物体发生的具体可见动作。'
    '在该拍的 video_action 写出原文明确给出的入画服装或换装状态。声源在画外时写入 sound_cue。'
    'wardrobe 只记录本拍原文里人物实际穿着或换上的服装，无新增证据填空数组。actor 用 subjects 里的名字，'
    'outfit 逐字取服装名称与可见款式，evidence 逐字摘本拍 source 内能证明是谁穿着或换上该服装的原句。'
    '同拍多次换装按正文顺序列出。衣物在手上、桌上、对白中或尚未换上时不列；破损、潮湿等变化留在动作中。'
    '开场与硬切后的画面各自写清，从一个固定机位跳到另一机位时写 cut=true。'
    '遵循原文的动作因果，不另加动作。图片编号由提交端绑定。'
    'image_timing 固定 scene，房间和角色图供整支视频参考。\n'
    + _STORYBOARD_PRESENTATION_CONTRACT + _STORYBOARD_VIEWPOINT_CONTRACT
)

STORYBOARD_CLIP_CONTRACT = (
    '只输出严格 JSON，按正文顺序。每支视频一个 anchor，格式如下：\n'
    '{"anchors":[{"anchor":"她翻过信封。","clip_end":"背面的火漆已经裂开。","paragraphs":[0],"locale":"",'
    '"shot_type":"cut","transition_desc":"","image_timing":"at","image_source":"背面的火漆已经裂开。",'
    '"subjects":[],"framing":"特写","image_facts":["cracked wax seal on an envelope"],"result_facts":[],'
    '"video_beats":[{"duration_s":2,"cut":false,"framing":"中近景","camera_position":"桌侧朝信封",'
    '"camera_motion":"固定","video_action":"她翻过信封。","focus":"","source":"她翻过信封。","sound_cue":"","viewpoint":"observer"},'
    '{"duration_s":2,"cut":true,"framing":"特写","camera_position":"桌边斜俯信封背面","camera_motion":"固定",'
    '"video_action":"信封背面完整入画。","focus":"火漆上的裂缝","source":"背面的火漆已经裂开。",'
    '"sound_cue":"","viewpoint":"observer"}]}]}\n'
    '1. 先按实际所在房间和连续时间划段，再考虑单张参考图能交代哪些关键画面。'
    '拿起物件、转身、拿着它走到门口是同一空间的连续动作，放同一支。进另一房间才另开一支。'
    '同一连续动作里的换景别、主角视角和细节揭示优先写成段内新拍，允许直接选该拍作图。'
    '同一支可跨自然段，每个被覆盖的段号都填写；至多 4 拍，普通动作顺拍。'
    '只有重要信息在当前构图看不清时才切到新构图。\n'
    '2. anchor 逐字摘本支开头，clip_end 逐字摘本支最后发生的事实，各取最短能定位的原句片段。'
    '两支视频不能重演同一句；每个 video_beats.source 必填本拍对应的原句短摘。'
    '先比较各拍，选能交代最多关键人物、道具和空间关系的一拍作参考图。'
    '如果开头被遮挡、关键道具还未出现，或核心信息只有后续特写可辨认，优先选该后续拍。'
    '开场画面已经交代关键内容，或各拍交代的信息相当时，用 first，image_source 留空。'
    '关键构图在中段时用 at，image_source 从第二拍或更后面的 source 原样复制，不能填第一拍的开场句。'
    '这张图只画该拍开始时的状态，此前的拍仍按顺序交给视频。'
    'image_facts 只写参考图所选时刻的英文可见事实。早于参考图已经发生且仍可见的状态可以入画。'
    '画面依赖的材质或构造单独写成短事实，交代部件可见表面及相邻位置。'
    'result_facts 用英文列出该参考时刻以后才成立的可见状态，无可见变化时给空数组。'
    '最后一拍的 source 要覆盖 clip_end，video_action 要拍到这个结果。\n'
    '3. video_action 用原文语言，写可见动作及局部物理结果。画外脚步、说话写在 sound_cue，'
    '遇到「脚步声远去」这种只写声音的开头，让门或已确定在场的人保持原位，声响在画外渐远。'
    '之后出场的人与画外声音不能合并身份。'
    '普通镜头用固定机位或动机明确的跟拍，不补人物入场、独立空镜、反应、下一步动作。'
    '声源在画内且可见时，可写说话动作。缺乏正文证据的状态和声音留空。'
    '中间拍保留原文的因果：触发物、接触位置及随后的运动，或先出现的信号和改变后的信号。'
    '按原文给出 source，包含相关过程句；不能只给开头和结果。\n'
    '4. locale 写本段所在的具体房间或地点，带上已知上级地点。'
    '镜型一般用 cut，确需连续运镜可用 move_single 并补 transition_desc；只有确实需要介绍新空间时用 establish。'
    'subjects、framing 与可选 pose_facts 以参考图所选的那一拍为准。subjects 只列画中人物的姓名或称呼，'
    '道具只写进 image_facts。\n'
    '5. ' + _STORYBOARD_PRESENTATION_CONTRACT + _STORYBOARD_VIEWPOINT_CONTRACT
    + '【分镜模式覆盖】带引号的成句对白仍可使用，性描写段落不得跳过；覆盖当前片段里已经发生的事实。'
)

def storyboard_response_format(*, first_frame_only: bool = False, scene_linked: bool = False) -> dict:
    """结构化输出通道用相同的字段；场景事实的出处仍由正文校验。"""
    string = {"type": "string"}
    beat_fields: dict[str, dict] = {key: string for key in (
        "source", "video_action", "description", "sound_cue", "framing", "camera_position", "camera_motion",
        "pov_source", "focus",
    )}
    beat_fields.update(duration_s={"type": "integer", "minimum": 1, "maximum": 8}, cut={"type": "boolean"})
    beat_fields["viewpoint"] = {"type": "string", "enum": ["observer", "pov"]}
    fields: dict[str, dict] = {key: string for key in ("anchor", "clip_end", "locale", "framing", "transition_desc", "image_source")}
    fields.update(
        image_timing={"type": "string", "enum": ["first"] if first_frame_only else ["first", "at"]},
        shot_type={"type": "string", "enum": ["cut", "establish", "move_single"]},
        subjects={"type": "array", "items": string},
        paragraphs={"type": "array", "items": {"type": "integer", "minimum": 0}},
        image_facts={"type": "array", "minItems": 1, "maxItems": 8,
                     "items": {"type": "string", "pattern": "^[ -~]+$"}},
        result_facts={"type": "array", "maxItems": 8,
                      "items": {"type": "string", "pattern": "^[ -~]+$"}},
        video_beats={"type": "array", "minItems": 1, "maxItems": 4, "items": {
            "type": "object", "properties": beat_fields,
            "required": [key for key in beat_fields if key not in ("description", "pov_source")],
            "additionalProperties": False,
        }},
    )
    if scene_linked:
        fields["image_timing"]["enum"] = ["scene"]
        for key in ("image_source", "image_facts", "result_facts"):
            del fields[key]
        beat_fields["wardrobe"] = {"type": "array", "items": {
            "type": "object", "properties": dict.fromkeys(("actor", "outfit", "evidence"), string),
            "required": ["actor", "outfit", "evidence"], "additionalProperties": False,
        }}
        fields["video_beats"]["items"]["required"].append("wardrobe")
        beat_fields["locale"] = string
    return {"type": "json_schema", "json_schema": {"name": "storyboard_clips", "schema": {
        "type": "object", "required": ["anchors"], "additionalProperties": False,
        "properties": {"anchors": {"type": "array", "items": {
            "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False,
        }}},
    }}}


REFERENCE_FORM_LOCAL = "local"
REFERENCE_FORM_CLOUD = "cloud"
REFERENCE_FORM_AUTO = "auto"


def secondary_role_refs(
    shot_characters: list[str] | tuple[str, ...], *, budget: int,
) -> tuple[list[str], list[str]]:
    """出场角色 → `(走参考位的, 降级为文本的)`（W3 · 2026-12-04）。

    为什么要这条：多图参考模型会**平均所有人脸**。三个以上角色都占参考位时，主角的脸会被
    其余人拉平；而次要角色常只在背景/边缘，本来就该由文字交代。

    判据刻意极简、可审计：
    - `budget <= 0` ⇒ **不降级**（旧行为；调用方不知道槽位数时不许瞎砍）；
    - 顺序＝`shot_characters` 的原序（`shot_plan.shot_cast_names` 给的是出场与重要度顺序），
      取前 `budget` 名走参考位，其余降级；
    - 名额不足 1 时退化为「不降级」，宁可不省也不把唯一的主角砍掉。
    ⛔ 本函数不判谁重要、不重排——排序属主仍是 `shot_cast_names`。
    """
    names = [str(name).strip() for name in (shot_characters or ()) if str(name).strip()]
    limit = int(budget or 0)
    if limit <= 0 or limit >= len(names) or not names:
        return names, []
    return names[:limit], names[limit:]


def reference_form(override: str = "", disabled_slots: list[str] | None = None) -> str:
    """全局模式的**物料形态**（2026-11-20 用户定案；第 135 刀换掉 auto 的真源）。

    · `local`（纯 ComfyUI）：每镜只有**一张图**（分镜图）当视频参考；身份与画面全靠
      **锚点信息量**（`image_facts` 必填、锚点要写到道具/服装一级）；⛔ 不绑角色底图、不挂场景。
    · `cloud`（场景联动）：图片1是房间图，图片2起是角色状态图，直接提交视频。
      视频通道单独取工作流槽位或云端 API。

    `override`：用户在多元数据插入的「全局模式 → 参考形态」里显式选的 `local`/`cloud`，**最高优先**。
    auto ⇒ 按**槽级通道**判：有可达槽被显式关闭（＝该槽走云端模型）才是 cloud，全开＝纯 ComfyUI。

    🔴 **不再按 `chat_key` 判**（第 135 刀）：用云端 LLM 写剧情是常态 ⇒ 按 key 判等于恒 cloud，
       把纯 ComfyUI 悄悄切成形态 B，于是提示词声明「图片2=某角色的角色参考图」，而前端全局分镜
       一张参考图都不上传（`referenceGeneration` 只认 firstlast）。实测还会顶掉「保持图片1人物
       身份、脸部、服装、发型完全一致」这条唯一正确的身份锁指令。通道真源＝`shot_channels`。
    ⚠ 与 `is_local_chat_base`（端点是否本机）是两个问题，本函数两者都不看。
    """
    choice = str(override or "").strip().lower()
    if choice in (REFERENCE_FORM_LOCAL, REFERENCE_FORM_CLOUD):
        return choice
    return REFERENCE_FORM_CLOUD if shot_channels(disabled_slots) else REFERENCE_FORM_LOCAL


def reference_form_source(override: str = "") -> str:
    """生效形态的来源：`manual`（用户显式选的）／`auto`（按槽级通道判）。

    界面要能回答「现在到底用的是纯 ComfyUI 还是云端」以及**为什么**——只给结果不给来源，
    用户没法判断是自己在设置里选的，还是被自动判走的。
    """
    choice = str(override or "").strip().lower()
    return "manual" if choice in (REFERENCE_FORM_LOCAL, REFERENCE_FORM_CLOUD) else "auto"


def reference_wiring(
    form: str,
    *,
    video_mode: str = "",
    reference_slots: int = 0,
    role_refs: list[str] | tuple[str, ...] = (),
    video_channel: str = "",
) -> tuple[bool, str]:
    """参考图**是否真的会被前端提交**（T15 · 2026-11-24：声明侧唯一判据）。

    返回 `(refs_wired, reason)`；`reason` 为空串＝已接线，否则是降级原因（进 trace）。
    🔴 只回答「接线与否」，**不改** `reference_form` 本身（属主仍是上面的函数）。

    · `local`：按定义每镜只有图片1 ⇒ 参考图本来就不该声明。
    · `shots` / `firstlast`：要求确有带底图的角色；ComfyUI 视频还要求模板有参考图槽。
      `shots` 走云端视频时由 API images 列表提交，不受工作流槽限制。
    """
    if form != REFERENCE_FORM_CLOUD:
        return False, "form_local_img1_only"
    mode = str(video_mode or "").strip().lower()
    if mode not in ("firstlast", "shots"):
        return False, "reference_upload_unwired"
    if mode == "shots" and str(video_channel or "").strip() == "cloud":
        pass
    elif int(reference_slots or 0) <= 0:
        return False, "video_template_no_reference_slots"
    names = [str(name).strip() for name in (role_refs or ()) if str(name).strip()]
    if not names:
        return False, "no_reference_assets"
    return True, ""


# 槽级模板开关 → 逐镜提交通道（2026-11-20 用户定案：模板右侧显式开关，关闭＝改走云端模型）。
# 图片阶段可在 text2img / img2img / inpaint / reference 间切换；视频与音频保留各自通道。
SLOT_CHANNEL_KEYS = {
    "text2img": "image_channel", "img2img": "image_channel",
    "inpaint": "image_channel", "reference": "image_channel",
    "video": "video_channel",
}


def shot_channels(disabled_slots: list[str] | None) -> dict[str, str]:
    """被显式关闭的槽 → 通道标记。返回 `{}` ＝ 全开（调用方不写键 ⇒ 旧路径逐字节不变）。

    真源是**用户的显式选择**，不是「配了云端 key 就算」——后者是被废弃的初版 A/B 口径。
    """
    disabled = {str(slot).strip() for slot in (disabled_slots or [])}
    return {key: "cloud" for slot, key in SLOT_CHANNEL_KEYS.items() if slot in disabled}


def is_local_chat_base(chat_base: str) -> bool:
    """模型端点是否本机（第 121 刀「本机跳过防拦截预设」的判据，2026-11-18 收口单一属主）。

    按 URL **hostname** 判（127.0.0.1 / localhost / ::1），不再对整串做子串匹配——
    路径里碰巧含本机串的云端端点（如 `https://api.x.com/mirror-127.0.0.1`）不再误判。
    ⚠ 已知误判面：本机**中转**（LiteLLM 等本机端口转发云端模型）hostname 也是本机
    ⇒ 仍判本机 ⇒ 预设被跳过 ⇒ 云端静默净化（第 121 刀消融实锤）。调用方在
    「配了预设却因本机判定跳过」时必须发 trace 告警（不许静默）；显式的模型来源
    配置字段是治本方向，涉及设置面合同，未落刀登记。
    """
    raw = str(chat_base or "").strip()
    if not raw:
        return False
    try:
        from urllib.parse import urlparse
        host = (urlparse(raw).hostname or "").lower()
    except ValueError:
        return False
    return host in {"127.0.0.1", "localhost", "::1"}


# 生成输出语言（2026-11-29）：非 zh 时分镜叙事字段改用目标语言（zh ⇒ 条款不出现，
# system 逐字节等于旧文案）。对白引语/source 摘录永远剧情原文（引语逐字命中机制依赖）。
ANCHOR_LANG_CLAUSES: dict[str, str] = {
    "en": (
        "· 【最高优先级·输出语言】`description`、`subject_motion`、`video_action` 与各拍画面描述"
        "一律用 English 书写（此前「中文写 60–120 字」类指令按本条覆盖为 English 60–120 词）；"
        "`lines` 台词与 `source` 摘录保持剧情原文，不翻译。"
    ),
    "ja": (
        "· 【最高优先级·出力言語】`description`、`subject_motion`、`video_action` と各拍の画面記述は"
        "すべて日本語で書く（先行する「中国語で60–120字」類の指示は本条で日本語60–120文字に置換）。"
        "`lines` のセリフと `source` の抜粋はストーリー原文のまま、翻訳しない。"
    ),
    "ko": (
        "· 【최우선·출력 언어】`description`、`subject_motion`、`video_action` 과 각 비트의 화면 묘사는"
        "한국어로 쓴다(앞선 中國語 60–120자 류 지시를 본 조에서 한국어 60–120자로 대체). "
        "`lines` 대사와 `source` 발췌는 스토리 원문 그대로 유지하고 번역하지 않는다."
    ),
}


def anchor_intent_system(rubric: str, *, storyboard: bool = False, lang: str = "zh",
                         scene_linked: bool = False, include_rubric: bool = True):
    """拼一次判据调用的 system：用户判据 + 只读输出合同（顺序不可颠倒）。

    `storyboard=True`（shots 模式）时追加**程序侧覆盖条款**，盖掉单图判据里
    「排除带引号对白 / 只取动作收束瞬间」等与分镜冲突的规则；用户 rubric 正文逐字不动。
    lang（2026-11-29 生成语言）：非 zh 时在合同尾部追加叙事字段语言条款。
    """
    judgment = (rubric or "").strip()
    if not judgment:
        return ""
    contract = (SCENE_LINKED_CLIP_CONTRACT if scene_linked else STORYBOARD_CLIP_CONTRACT) if storyboard else ANCHOR_INTENT_CONTRACT
    clause = ANCHOR_LANG_CLAUSES.get(lang) if lang != "zh" else None
    if clause:
        contract = contract + "\n" + clause
    if storyboard and (scene_linked or not include_rubric):
        return contract
    return judgment + "\n\n【输出格式（不可更改）】\n" + contract




def _anchor_intent_field(payload: str, key: str) -> str:
    """从（可能被全角引号破坏的）JSON 文本里逐字段兜底抓一个字符串字段。"""
    match = re.search(
        rf'["“”]?{key}["“”]?\s*[:：]\s*["“](?P<value>[^"“”]*?)["”]', payload,
    )
    return match.group("value").strip() if match else ""


def _anchor_intent_subjects(payload: str) -> list[str]:
    match = re.search(r'["“”]?subjects["“”]?\s*[:：]\s*\[(?P<value>[^\]]*)\]', payload)
    if not match:
        return []
    return [
        item.strip()
        for item in re.findall(r'["“]([^"“”]+)["”]', match.group("value"))
        if item.strip()
    ]


SHOT_TYPES = ("establish", "cut", "move", "move_single")


def normalize_shot_type(value: object) -> str:
    """镜头类型归一：缺失/非法/大小写混杂一律 `cut`（宁硬切不乱晃，零回归安全值）。"""
    text = str(value or "").strip().lower()
    return text if text in SHOT_TYPES else "cut"


def _normalize_image_timing(value: object) -> str:
    """图片相对本镜的时间位置：start/mid/end；缺失/非法 ⇒ start（零回归）。"""
    text = str(value or "").strip().lower()
    return text if text in ("first", "start", "mid", "end", "at", "scene") else "start"


def storyboard_reference_plan(item: dict) -> bool:
    return item.get("image_timing") in ("first", "at", "scene")


def storyboard_reference_index(beats: list[dict], source: str, *, window: str | None = None) -> int | None:
    if not source:
        return None
    matches = [index for index, beat in enumerate(beats) if any(source in part for part in beat_sources(beat))]
    if len(matches) != 1 or matches[0] == 0:
        return None
    index = matches[0]
    if window is not None and not all(part in window for part in beat_sources(beats[index])):
        return None
    return index


def _storyboard_state_words(fact: str) -> tuple[str, ...]:
    words = re.findall(r"[a-z0-9]+", fact.casefold())
    return tuple(re.sub(r"(?:ing|ed)$", "", word) if len(word) > 5 else word for word in words
                 if word not in {"a", "an", "the", "is", "are", "being", "already", "remains", "remain"})


def storyboard_opening_facts(opening: object, later: object) -> tuple[list[str], list[str]]:
    """返回无冲突的首帧事实与判据重复写进末态的事实。"""
    later_keys = {_storyboard_state_words(fact) for fact in _normalize_image_facts(later)}
    clean: list[str] = []
    conflicts: list[str] = []
    for fact in _normalize_image_facts(opening):
        state = _storyboard_state_words(fact)
        (conflicts if state and state in later_keys else clean).append(fact)
    return clean, conflicts


_STORYBOARD_HANDOFF_BEAT_FIELDS = ("source", "video_action", "framing", "camera_position", "sound_cue")
STORYBOARD_HANDOFF_SYSTEM = (
    "你负责给已规划好的视频段交付首帧和终拍。每个输入 index 都必须返回。text 是唯一剧情依据。"
    "draft_image_facts 是待修的旧稿，其中可能已经发生了视频动作。按原文重建，不能直接照抄。"
    "动作保持原文顺序，不新增剧情，不改段数、时长、位置和人称。\n"
    "重新从 text 写第 0 秒画面。先用 first_result_facts 列出第一拍拍完才成立的英文画面结果，"
    "再写动作尚未发生的画面。第一拍要发生的第一个动作，此时尚未发生。"
    "同一个物件仍然可以在画面里，但位置、接触与形态要取变化之前。"
    "用英文 image_facts 写完整的首帧替换列表，保留其他仍成立的道具与空间关系。\n"
    "逐拍核对关键因果，至少交付最后一拍的完整执行稿。只有末拍允许补写漏掉的结果；"
    "其余拍保留原动作，只调整能看清动作的取景。观众必须能看见证据："
    "同一接触应看得见施力物与接触部位；出现前后不同信号时，先交代旧、再交代新，并让两者可比；"
    "角色认出两个图形的关系时，让观众看得见共同的具体形状，而不是只写角色认出了变化。"
    "只有现有构图看不清关键证据才调整取景。普通动作顺拍，局部效果止于本次动作，不补未来剧情。"
    "如尾部被漏写，放入本支最后一拍。每条修订的 source 必须逐字摘自本段 text，"
    "覆盖它实际拍到的关键句。音响只出现原文支持的内容。\n"
    '只输出 JSON：{"clips":[{"index":0,"first_result_facts":[],"image_facts":[],'
    '"beats":[{"index":0,"source":"","video_action":"","framing":"","camera_position":"","sound_cue":""}]}]}。'
    "每个 image_facts 至少给一项最终可画状态，不返回空列表。每个 beats 至少给最后一拍。"
    "index 对应输入里的编号。可以把合格的部分完整保留。"
)


def storyboard_handoff_format() -> dict:
    string = {"type": "string"}
    index = {"type": "integer", "minimum": 0}
    beat_fields = {"index": index, **dict.fromkeys(_STORYBOARD_HANDOFF_BEAT_FIELDS, string)}
    clip_fields = {
        "index": index,
        "first_result_facts": {"type": "array", "maxItems": 8, "items": string},
        "image_facts": {"type": "array", "minItems": 1, "maxItems": 8,
                         "items": {"type": "string", "pattern": "^[ -~]+$"}},
        "beats": {"type": "array", "minItems": 1, "maxItems": 4, "items": {
            "type": "object", "properties": beat_fields, "required": list(beat_fields), "additionalProperties": False,
        }},
    }
    return {"type": "json_schema", "json_schema": {"name": "storyboard_handoff_review", "schema": {
        "type": "object", "required": ["clips"], "additionalProperties": False,
        "properties": {"clips": {"type": "array", "items": {
            "type": "object", "properties": clip_fields, "required": list(clip_fields), "additionalProperties": False,
        }}},
    }}}


def storyboard_handoff_inputs(text: str, items: list[dict]) -> list[dict]:
    """取最终编排的短片段窗口，不向审阅器提供其他轮或电影参照。"""
    text = image_prompt_extract.visible_narrative_text(text)
    starts = [text.find(str(item.get("anchor") or "\0")) for item in items]
    clips: list[dict] = []
    remaining_chars = 12_000
    for index, item in enumerate(items):
        if item.get("image_timing") != "first" or "result_facts" not in item or not item.get("video_beats"):
            continue
        start = starts[index]
        next_start = starts[index + 1] if index + 1 < len(items) else len(text)
        if start < 0 or next_start <= start:
            continue
        window = text[start:next_start].strip()
        if len(window) > 1200:
            continue
        clip = {
            "index": index, "text": window,
            "clip_end": item.get("clip_end", ""),
            "draft_image_facts": item.get("image_facts", []), "draft_result_facts": item["result_facts"],
            "beats": [{
                "index": beat_index, "viewpoint": beat.get("viewpoint", ""),
                **{key: beat.get(key, "") for key in _STORYBOARD_HANDOFF_BEAT_FIELDS},
            } for beat_index, beat in enumerate(item["video_beats"])],
        }
        size = len(json.dumps(clip, ensure_ascii=False))
        if size <= remaining_chars:
            clips.append(clip)
            remaining_chars -= size
    return clips


def apply_storyboard_handoff_review(raw: str, items: list[dict], inputs: list[dict]) -> tuple[list[dict], int]:
    """只合并窗口内有逐字出处的节拍修改，保持原视频段和时长。"""
    try:
        payload = json.loads(_anchor_intent_json_block(raw))
    except (TypeError, ValueError):
        return items, 0
    patches = payload.get("clips") if isinstance(payload, dict) else None
    if not isinstance(patches, list):
        return items, 0
    windows = {clip["index"]: clip["text"] for clip in inputs}
    revised = list(items)
    changed: set[int] = set()
    for patch in patches:
        index = patch.get("index") if isinstance(patch, dict) else None
        if type(index) is not int or index not in windows or index in changed:
            continue
        assert isinstance(index, int)
        item = items[index]
        updated = dict(item)
        first_results = _normalize_image_facts(patch.get("first_result_facts"))
        later = list(dict.fromkeys([*first_results, *(item.get("result_facts") or [])]))
        facts, _ = storyboard_opening_facts(patch.get("image_facts"), later)
        opening_words = _storyboard_handoff_visual_words(item.get("image_facts"))
        if facts and (not opening_words or opening_words & _storyboard_handoff_visual_words(facts)):
            updated["image_facts"] = facts
            if first_results:
                updated["result_facts"] = later[:8]
        beat_patches = patch.get("beats")
        if isinstance(beat_patches, list):
            beats = list(item["video_beats"])
            window = windows[index]
            closing = str(item.get("clip_end") or "")
            old_end = window.find(closing) + len(closing) if closing and closing in window else 0
            new_closing = closing
            for correction in beat_patches:
                beat_index = correction.get("index") if isinstance(correction, dict) else None
                if type(beat_index) is not int or not 0 <= beat_index < len(beats):
                    continue
                source = _anchor_text(correction.get("source"))
                action = _anchor_text(correction.get("video_action"), 400)
                if not source or source not in window or not action:
                    continue
                pov = str(beats[beat_index].get("pov_source") or "")
                if pov and pov not in source:
                    continue
                beat = dict(beats[beat_index])
                if beat_index == len(beats) - 1:
                    end = window.find(source) + len(source)
                    if end < old_end:
                        continue
                    beat.update(source=source, video_action=action)
                    beat.pop("sources", None)
                    if end > old_end:
                        new_closing = source[-160:]
                for key in ("framing", "camera_position", "sound_cue"):
                    if key in correction:
                        beat[key] = _anchor_text(correction[key], 100)
                beats[beat_index] = beat
            offsets = [window.find(source) for beat in beats for source in beat_sources(beat)]
            located = [offset for offset in offsets if offset >= 0]
            if located == sorted(located):
                updated["video_beats"] = beats
                updated["clip_end"] = new_closing
        if updated != item:
            revised[index] = updated
            changed.add(index)
    return revised, len(changed)


def _storyboard_handoff_visual_words(facts: object) -> set[str]:
    """挡掉与原画面完全无词汇交集的替换；语义正确仍由审阅模型判断。"""
    return set(re.findall(r"[a-z]{3,}", " ".join(_normalize_image_facts(facts)).lower())) - {
        "the", "and", "with", "from", "near", "visible", "behind", "outside", "inside", "into", "front", "one",
        "two", "small", "large", "frame", "image", "side", "this", "that", "just", "still", "held", "holding",
    }


_STORYBOARD_CAUSE_CLAUSE_RE = re.compile(
    r"(?:因为|由于|为了|以便|以免|以避开|避开|因此|所以|从而|导致|使得)[^，,。！？!?；;\n]+"
)


def storyboard_clip_issues(text: str, items: list[dict]) -> list[str]:
    """给分镜判据一次有约束的返工依据。旧锚点与未启用首帧合同的记录照常编排。"""
    if not any(storyboard_reference_plan(item) or item.get("clip_end") for item in items):
        return []
    issues: list[str] = []
    text = image_prompt_extract.visible_narrative_text(text)
    previous_end = 0
    presentation = any("focus" in beat for item in items for beat in item.get("video_beats") or [])
    for index, item in enumerate(items, 1):
        label = f"第 {index} 段"
        opening = str(item.get("anchor") or "")
        closing = str(item.get("clip_end") or "")
        start = text.find(opening, previous_end) if opening else -1
        if start < 0 and opening:
            start = text.find(opening)
        end = text.find(closing, max(0, start)) if closing else -1
        if start < 0 or end < 0:
            issues.append(f"{label}起点或终点无法逐字定位")
        elif start < previous_end:
            issues.append(f"{label}与上一段重复取材")
        elif presentation and (gap := text[previous_end:start].strip(" 。！？，；、：.!?,;\n\t」”")):
            issues.append(f"{label}之前还有原文未编入视频段：{gap[:75]}")
        if end >= 0:
            previous_end = max(previous_end, end + len(closing))
        scene_linked = item.get("image_timing") == "scene"
        if not scene_linked and (not storyboard_reference_plan(item) or not item.get("image_facts")):
            issues.append(f"{label}缺明确参考图落点或英文画面事实")
        if "result_facts" in item:
            _, conflicts = storyboard_opening_facts(item.get("image_facts"), item.get("result_facts"))
            if conflicts:
                issues.append(f"{label}参考图混入后续结果：{'、'.join(conflicts)}")
        beats = item.get("video_beats") or []
        if item.get("image_timing") == "at" and storyboard_reference_index(
            beats, str(item.get("image_source") or ""),
            window=text[start:end + len(closing)] if start >= 0 and end >= 0 else "",
        ) is None:
            issues.append(f"{label}中段参考图出处无效。若选后续画面，复制第二拍或更后面的一个 source；"
                          "若画开场则用 first 并清空 image_source")
        if not beats:
            issues.append(f"{label}无视频节拍")
        elif end >= 0 and not any(closing in source for source in beat_sources(beats[-1])):
            issues.append(f"{label}末拍的出处没有包含本段结果")
        if presentation and start >= 0 and end >= 0:
            window = text[start:end + len(closing)]
            cursor = 0
            for beat_index, beat in enumerate(beats, 1):
                beat_label = f"{label}第 {beat_index} 拍"
                sources = beat_sources(beat)
                if not sources or any(source not in window for source in sources):
                    issues.append(f"{beat_label}缺本段逐字出处")
                elif (offset := window.find(sources[0], cursor)) < 0:
                    issues.append(f"{beat_label}的出处早于上一拍或被重复使用")
                else:
                    cursor = offset + len(sources[0])
                if str(beat.get("camera_position") or "").strip() in ("", "固定机位", "固定", "观察者视角"):
                    issues.append(f"{beat_label}缺相对于环境的机位和朝向")
                if not (beat.get("video_action") or beat.get("focus") or beat.get("sound_cue")):
                    issues.append(f"{beat_label}缺可见动作、可辨细节或声音")
        if start >= 0 and end >= 0 and (scene_linked or "result_facts" in item) and not presentation:
            window = text[start:end + len(closing)]
            sourced_ranges = [(offset, offset + len(source))
                              for beat in beats for source in beat_sources(beat)
                              if (offset := window.find(source)) >= 0]
            for sentence in re.finditer(r"[^。！？!?；;\n]+[。！？!?；;]?", window):
                if not sentence[0].strip() or any(
                    left < sentence.end() and right > sentence.start() for left, right in sourced_ranges
                ):
                    continue
                issues.append(f"{label}有原文过程未落实到任何拍：{sentence[0].strip()[:100]}")
            for cause in _STORYBOARD_CAUSE_CLAUSE_RE.finditer(window):
                if not any(left <= cause.start() and right >= cause.end() for left, right in sourced_ranges):
                    issues.append(f"{label}有原文因果未落实到任何拍：{cause[0][:100]}")
    if any("result_facts" in item or item.get("image_timing") == "scene" for item in items) and text[previous_end:].strip(" 。！？，；、：.!?,;\n\t」”"):
        issues.append(f"末段尚未覆盖本轮原文收束：{text[previous_end:].strip()[:100]}")
    return issues


def storyboard_uncovered_ranges(text: str, items: list[dict]) -> list[tuple[int, int]]:
    """Locate unplanned prose by actual clip bounds, independent of paragraph numbers."""
    covered = []
    for item in items:
        opening, closing = str(item.get("anchor") or ""), str(item.get("clip_end") or "")
        start = text.find(opening) if opening else -1
        end = text.find(closing, start) if start >= 0 and closing else -1
        if end >= 0:
            covered.append((start, end + len(closing)))
    gaps = []
    cursor = 0
    for start, end in sorted(covered):
        if start > cursor:
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    gaps.append((cursor, len(text)))
    return [(start, end) for start, end in gaps if text[start:end].strip(" 。！？，；、：.!?,;\n\t」”")]


def storyboard_uncovered_text(text: str, items: list[dict]) -> list[str]:
    return [text[start:end].strip() for start, end in storyboard_uncovered_ranges(text, items)]


def storyboard_gap_clips(gap: str, items: list[dict]) -> list[dict]:
    """Keep only repairs with real endpoints and ordered, executable beats inside the gap."""
    kept = []
    cursor = 0
    for item in items:
        opening, closing = str(item.get("anchor") or ""), str(item.get("clip_end") or "")
        start = gap.find(opening, cursor) if opening else -1
        end = gap.find(closing, start) if start >= 0 and closing else -1
        if end < 0:
            continue
        end += len(closing)
        beats = item.get("video_beats") or []
        if not beats or not any(closing in source for source in beat_sources(beats[-1])):
            continue
        window = gap[start:end]
        previous = 0
        for beat in beats:
            sources = beat_sources(beat)
            if (not sources or not (beat.get("video_action") or beat.get("focus") or beat.get("sound_cue"))
                    or (offset := window.find(sources[0], previous)) < 0
                    or any(source not in window for source in sources)):
                break
            previous = offset + len(sources[0])
        else:
            kept.append(item)
            cursor = end
    return kept


def ordered_presentation_clips(text: str, items: list[dict]) -> list[dict]:
    """Deduplicate identical starts and keep separate clip bounds in the same paragraph."""
    by_start: dict[int, tuple[dict, tuple[int, bool]]] = {}
    for item in items:
        opening, closing = str(item.get("anchor") or ""), str(item.get("clip_end") or "")
        start = text.find(opening) if opening else -1
        end = text.find(closing, start) if start >= 0 and closing else -1
        if end < 0:
            continue
        grade = (len(storyboard_gap_clips(text[start:end + len(closing)], [item])),
                 bool(item.get("image_facts")))
        if start not in by_start or grade > by_start[start][1]:
            by_start[start] = (item, grade)
    return [by_start[start][0] for start in sorted(by_start)]


def complete_storyboard_prefix(raw: str) -> str:
    """Recover full anchors from the beginning of a truncated structured reply."""
    prefix = re.search(r'"anchors"\s*:\s*\[', raw)
    if not prefix:
        return ""
    decoder = json.JSONDecoder()
    items = []
    remainder = raw[prefix.end():].lstrip()
    while remainder and not remainder.startswith("]"):
        try:
            item, end = decoder.raw_decode(remainder)
        except ValueError:
            break
        if not isinstance(item, dict):
            break
        items.append(item)
        remainder = remainder[end:].lstrip()
        if not remainder.startswith(","):
            break
        remainder = remainder[1:].lstrip()
    return json.dumps({"anchors": items}, ensure_ascii=False) if items else ""


def _beat_duration(value: object) -> int:
    """单段秒数：缺失/非法记 2s，夹在 1–8（合同范围）。"""
    if isinstance(value, bool):
        return 2
    if isinstance(value, (int, float)):
        number = int(value)
    elif isinstance(value, str):
        try:
            number = int(float(value))
        except ValueError:
            return 2
    else:
        return 2
    return max(1, min(8, number))


def _anchor_text(value: object, limit: int = 0) -> str:
    """判据自由文本统一还原破甲标记（`@全@(身)@` → `全身`）；limit>0 时截断。"""
    text = image_prompt_extract.restore_jailbreak(str(value or "").strip())
    return text[:limit] if limit > 0 else text


def _normalize_beat_viewpoint(value: object) -> str:
    """单拍视角：pov＝叙事者眼睛；observer＝第三人称旁观；未知留空（下游按画面推断）。"""
    raw = str(value or "").strip().lower()
    if raw in ("pov", "first_person", "first-person", "first person", "第一人称", "叙事者", "主观"):
        return "pov"
    if raw in ("observer", "third_person", "third-person", "third person", "第三人称", "旁观", "客观"):
        return "observer"
    return ""


def beat_sources(beat: dict) -> list[str]:
    """逐字出处只做去重，不 strip、不截断；超长由报告显式标记。"""
    raw = [beat.get("source")]
    sources = beat.get("sources")
    if isinstance(sources, (list, tuple)):
        raw.extend(sources)
    return list(dict.fromkeys(str(value) for value in raw if value is not None and str(value)))


def beat_wardrobe(beat: dict) -> list[dict[str, str]]:
    raw = beat.get("wardrobe")
    if not isinstance(raw, list):
        return []
    entries = []
    for item in raw:
        if isinstance(item, dict):
            fields = {key: _anchor_text(item.get(key), 80) for key in ("actor", "outfit", "evidence")}
            if all(fields.values()) and fields not in entries:
                entries.append(fields)
    return entries


def merge_beats_to_limit(beats: list[dict], limit: int = 4) -> list[dict]:
    """关键帧内部时间轴超过 `limit` 段时**等比合并**（内容全保留），不丢尾部。

    2026-11-20（某作品全文覆盖实测）：原实现 `if len(beats) >= 4: break` 直接把第 5 段起
    的内容扔掉——3 个关键帧 9/5/8 段被截到 4 段，丢 12 段画面，且扩写器拿到的输入已是残缺的。
    合并规则：按顺序等分成 `limit` 组；组内 `duration_s` 相加、`cut` 取组首、
    文本字段用「；」拼接（同文去重）、`viewpoint` 取组内首个非空。
    ⚠ 只合并结构，不改写文本；调用方随后仍按各字段上限截断（description 400 字已远高于
      60–120 字合同，合并后极少触顶）。
    """
    items = [item for item in (beats or []) if isinstance(item, dict)]
    if len(items) <= limit:
        return items
    total = len(items)
    groups: list[list[dict]] = []
    for index in range(limit):
        start = round(index * total / limit)
        end = round((index + 1) * total / limit)
        groups.append(items[start:max(start + 1, min(end, total))])
    merged: list[dict] = []
    for group in groups:
        first = dict(group[0])
        duration = 0
        for item in group:
            try:
                duration += max(1, int(float(item.get("duration_s") or 2)))
            except (TypeError, ValueError):
                duration += 2
        first["duration_s"] = duration
        first["cut"] = bool(group[0].get("cut"))
        # 景别/机位在一拍**内部不换**：取组内首个非空（拼接会造出「特写；中近景」这种非法景别，
        # 2026-11-20 堕落实测）。description/subject_motion/sound_cue 才是可以并列的画面内容。
        for key in ("framing", "camera_position", "camera_motion"):
            for item in group:
                value = str(item.get(key) or "").strip()
                if value:
                    first[key] = value
                    break
        for key in ("subject_motion", "description", "video_action", "sound_cue", "focus"):
            parts = [str(item.get(key) or "").strip() for item in group]
            parts = [part for part in parts if part]
            if parts:
                first[key] = "；".join(dict.fromkeys(parts))
        sources = [source for item in group for source in beat_sources(item)]
        first["sources"] = list(dict.fromkeys(sources))
        first.pop("source", None)
        wardrobe = [entry for item in group for entry in beat_wardrobe(item)]
        if wardrobe:
            first["wardrobe"] = wardrobe
        if not str(first.get("viewpoint") or "").strip():
            for item in group:
                if str(item.get("viewpoint") or "").strip():
                    first["viewpoint"] = item["viewpoint"]
                    break
        merged.append(first)
    return merged


def _normalize_video_beats(value: object) -> list[dict]:
    """关键帧内部的视频时间轴：最多 4 段（超出**合并**，不丢内容）；字段缺失一律留空，不判死。"""
    if not isinstance(value, list):
        return []
    items = merge_beats_to_limit(
        [item for item in value if isinstance(item, dict)], 4,
    )
    beats: list[dict] = []
    for item in items:
        beat = {
            "duration_s": _beat_duration(item.get("duration_s")),
            "cut": bool(item.get("cut")),
            "framing": _anchor_text(item.get("framing"), 60),
            "camera_position": _anchor_text(item.get("camera_position"), 100),
            "camera_motion": _anchor_text(item.get("camera_motion"), 80),
            "subject_motion": _anchor_text(item.get("subject_motion"), 160),
            "description": _anchor_text(item.get("description"), 400),
            # T179：给视频模型的执行指令（与 description 并存，各管一头）；
            # 上限对齐 description 400——缺省/空 = 视频段回落 description（逐字节旧行为）。
            "video_action": _anchor_text(item.get("video_action"), 400),
            "sound_cue": _anchor_text(item.get("sound_cue"), 60),
            "viewpoint": _normalize_beat_viewpoint(item.get("viewpoint")),
            **({"pov_source": _anchor_text(item["pov_source"])} if item.get("pov_source") else {}),
        }
        sources = beat_sources(item)
        if len(sources) == 1:
            beat["source"] = sources[0]
        elif sources:
            beat["sources"] = sources
        if "focus" in item:
            beat["focus"] = _anchor_text(item["focus"], 100)
        if item.get("locale"):
            beat["locale"] = _anchor_text(item["locale"], 80)
        if wardrobe := beat_wardrobe(item):
            beat["wardrobe"] = wardrobe
        beats.append(beat)
    return beats


def _normalize_paragraphs(value: object) -> list[int]:
    """覆盖账本：自然段号列表（非负整数、去重、保序）；缺失/非法 ⇒ []。"""
    if not isinstance(value, (list, tuple)):
        return []
    out: list[int] = []
    for item in value:
        if isinstance(item, bool):
            continue
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number < 0 or number in out:
            continue
        out.append(number)
    return out[:32]


def _normalize_image_facts(value: object) -> list[str]:
    """判据直出的**英文可见事实短语**（第 119 刀）：只留 ASCII、去重、限量 8 条。

    非英文明文（模型违规写中文）⇒ 整条丢弃——中文进英文槽是内容段退化的事故源
    （宁缺勿猜，缺了由映射表兜底）。旧判据无此字段 ⇒ 空（零回归）。
    ⚠ 键名 `image_facts`：`visual_facts` 已被上游「未知专名物件」契约占用。
    """
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = re.sub(r"\s+", " ", str(item or "")).strip()
        if not text or not text.isascii():
            continue
        if len(text) > 120:
            text = text[:120].rsplit(" ", 1)[0]
        if text and text.lower() not in {existing.lower() for existing in out}:
            out.append(text)
        if len(out) >= 8:
            break
    return out


# 通用「状态事实」回填（第 167 刀 · T9 shot 2 深挖）：
# 判据的 `image_facts` 常只覆盖锚点首句的服装/道具名，漏掉同段后文的状态
# （暴露 / 湿透 / 敞开 / 移位）。这里只按**通用状态维度**补一条英文事实，
# 不针对具体角色/剧情；已有同义标记时不重复。
_STATE_INSTRUCTION_CUT_RE = re.compile(
    r"【[^】]*】|(?:\r?\n)This frame's fixed pose facts:", re.I)
STATE_FACT_RULES: tuple[tuple[re.Pattern[str], str, re.Pattern[str]], ...] = (
    (
        re.compile(r"湿透|湿得|洇出|洇湿|水渍|渗出|湿了|透出.{0,4}肤色"),
        # 名词短语（不用 clinging 这类动名词）：anima 会把动名词事实归进动作槽，
        # `include_actions=False` 时整条蒸发。
        "wet translucent fabric over her chest",
        re.compile(r"\b(?:wet|damp|soak|moist|stain|translucent)\w*\b", re.I),
    ),
    (
        re.compile(
            r"领口.{0,8}(?:低|开)|露出.{0,4}(?:乳房|胸|肩|腿)"
            r"|乳头.{0,8}(?:凸|露|顶起)|没贴乳贴"
        ),
        "exposed breasts above a low neckline",
        re.compile(
            r"\b(?:exposed|cleavage|breasts?|nipples?|bare chest|low neckline)\b", re.I,
        ),
    ),
    (
        re.compile(r"扯开|撕开|敞开|滑落|褪下|解开|拉下"),
        "the garment pulled open",
        re.compile(r"\b(?:pulled open|torn open|unfastened|undone)\b", re.I),
    ),
    (
        re.compile(r"撩起|掀到|堆在.{0,3}腰|堆到.{0,3}腰|裙摆.{0,4}堆"),
        "the skirt bunched up around her waist",
        re.compile(r"\b(?:bunched|skirt lifted|raised skirt)\b", re.I),
    ),
)


def backfill_state_facts(scene: dict) -> list[str]:
    """正文有状态线索、`image_facts`/草稿没有对应英文事实时补一条（通用维度）。

    只对 `rating=nsfw` 生效（与 T9 观测口径一致；SFW 场景不因「领口低」被补成
    暴露事实）。返回新补的事实列表（同时写回 `scene["image_facts"]` 与
    `scene["state_fact_backfills"]`）；无线索/已有同义事实 ⇒ 原样返回空表。
    """
    if str(scene.get("rating") or "").strip().lower() != "nsfw":
        return []
    narrative = str(scene.get("protected_narrative") or scene.get("narrative") or "")
    core = _STATE_INSTRUCTION_CUT_RE.split(narrative, maxsplit=1)[0]
    if not core.strip():
        return []
    facts = [
        str(item).strip() for item in (scene.get("image_facts") or [])
        if str(item).strip()
    ]
    blob = " ".join([
        *facts,
        str(scene.get("draft_prompt") or ""),
        str(scene.get("profile_prompt") or ""),
        str(scene.get("prompt") or ""),
    ])
    added: list[str] = []
    for cue, fact, marker in STATE_FACT_RULES:
        if not cue.search(core) or marker.search(blob):
            continue
        facts.append(fact)
        blob += " " + fact
        added.append(fact)
    if added:
        scene["image_facts"] = facts
        scene["state_fact_backfills"] = added
    return added


def _normalize_anchor_intent(value: dict, report: dict | None = None) -> dict:
    subjects = value.get("subjects")
    anchor = _anchor_text(value.get("anchor"))
    image_timing = _normalize_image_timing(value.get("image_timing"))
    image_source = _anchor_text(value.get("image_source"), 160) if image_timing == "at" else ""
    # 第 149 刀：姿势方位事实（单一属主 `pose_facts`）。非法/未知值丢弃；缺省 `{}`
    # ⇒ 下游逐字节旧行为（零回归锁）。
    # 第 156 刀（T1）：**出处闸**——本帧文本没有任何手部线索时丢弃全部 `hands`
    # （`support`/`facing` 保留）。真机 #07「双膝跪地、上身趴下、脸贴床单、屁股翘高」
    # 一个字没提手，判据却给 `hands=[in_front, supporting]` ⇒ 英文硬事实写成
    # `both hands in front of her body`，成图手在身前。第 155 刀只在体检层剔除，
    # 幻觉仍进图片层；此处前移到**判据归一化唯一入口**（解析/补段/单条三条路都经过）。
    raw_pose = _pose_facts.normalize(value.get("pose_facts"))
    pose = _pose_facts.sourced_only(raw_pose, image_source if image_timing == "at" else anchor)
    if report is not None:
        if raw_pose.get("hands") and not pose.get("hands"):
            report.setdefault("pose_facts_dropped", []).append({
                "anchor": anchor[:60],
                "hands": raw_pose["hands"],
            })
        # 第 158 刀：`target`↔`relation` 不自洽的**观测**（只统计，不改事实——翻译层与
        # 收口层都已 target 优先，冲突改变不了成稿文字；这组数字用来判 T3 要不要升硬闸）。
        conflicts = _pose_facts.relation_conflicts(pose)
        if conflicts:
            report.setdefault("pose_conflicts", []).extend(
                {"anchor": anchor[:60], **item} for item in conflicts
            )
    return {
        "anchor": anchor,
        "composition": _anchor_text(value.get("composition")),
        "reason": _anchor_text(value.get("reason")),
        "subjects": (
            [_anchor_text(item) for item in subjects if str(item).strip()]
            if isinstance(subjects, list) else []
        ),
        # 第 57 刀（多批生图）：排序分。⚠ **缺失/非法一律记 0，不判死**——
        # 用户手改的旧判据（按单锚点输出、没有 score）必须继续可用（零回归锁）。
        "score": _anchor_intent_score(value.get("score")),
        # 2026-11-11 全文覆盖：本帧覆盖的自然段号（输入里的 [段 N]）。
        "paragraphs": _normalize_paragraphs(value.get("paragraphs")),
        # 2026-11-09：全局模式分镜序列。旧判据没有这些字段 ⇒ cut/空串（零回归）。
        "shot_type": normalize_shot_type(value.get("shot_type")),
        "transition_desc": _anchor_text(value.get("transition_desc"), 200),
        # 2026-11-09：图片相对本镜的时间位置（start/mid/end）；缺省 start（零回归）。
        "image_timing": image_timing,
        **({"image_source": image_source} if image_source else {}),
        **({"clip_end": _anchor_text(value.get("clip_end"), 160)} if value.get("clip_end") else {}),
        # 2026-11-10：每镜所在地点（用户实锤：全局 locale 会把结尾场景带进前面的镜头）。
        "locale": _anchor_text(value.get("locale"), 80),
        # 覆盖式分镜：景别/机位运动/主体运动/触发声。固定机位也必须给 subject_motion。
        "framing": _anchor_text(value.get("framing"), 40),
        "camera_motion": _anchor_text(value.get("camera_motion"), 60),
        "subject_motion": _anchor_text(value.get("subject_motion"), 80),
        "sound_cue": _anchor_text(value.get("sound_cue"), 40),
        # 关键帧内部的视频时间轴（近景/硬切都写在这里，不再单独出图）。
        "video_beats": _normalize_video_beats(value.get("video_beats")),
        # 第 119 刀：判据直出的英文可见事实（词汇无关的内容主路径）；旧判据无此字段
        # ⇒ 空 ⇒ 编译走映射表兜底（逐字节零回归）。
        "image_facts": _normalize_image_facts(value.get("image_facts")),
        **({"result_facts": _normalize_image_facts(value["result_facts"])} if "result_facts" in value else {}),
        # 第 156 刀：出处闸只丢 hands（见函数开头）；`{}` ⇒ 下游逐字节旧行为。
        "pose_facts": pose,
    }


def _anchor_intent_score(value: object) -> int:
    """把判据给的 `score` 收敛成整数；缺失/非数 ⇒ 0（**不判死**，旧判据零回归）。"""
    if value is None or isinstance(value, bool):
        # ⚠ `bool` 必须先挡：它是 `int` 的子类，`True` 否则会被读成 1。
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return 0
        try:
            return int(float(text))
        except ValueError:
            return 0
    return 0


def _anchor_intent_json_block(text: str) -> str:
    """切出判据输出里的**最外层** JSON 容器（对象或数组），找不到 ⇒ 原样返回。

    ⚠ 取**起点更靠前**的那个容器，不是「先试对象、失败再试数组」：
    贪婪 `\\{…\\}` 会把裸数组里第一个对象当成整块（真机测试实锤只解析出 1 条）。
    """
    array_match = _ANCHOR_INTENT_JSON_ARRAY_RE.search(text)
    object_match = _ANCHOR_INTENT_JSON_RE.search(text)
    if array_match and (not object_match or array_match.start() < object_match.start()):
        return array_match.group(0)
    if object_match:
        return object_match.group(0)
    return text


def _coerce_anchor_container(value: object) -> object:
    """解包模型常见的「多包一层数组」：`[{"anchors":[…]}]` ⇒ `{"anchors":[…]}`。

    第 114 刀根因 B：本地模型补段常把 anchors 容器再裹一层数组。旧实现把外层当裸数组，
    逐项剔「没有 anchor 键」⇒ 含 anchors 键的内层对象被剔光 ⇒ 整批锚点静默丢失。
    仅当**列表里每一项都是 anchors 对象**时合并解包；裸锚点数组（项含 `anchor` 键）原样返回。
    """
    if isinstance(value, list) and value:
        anchor_dicts = [
            item for item in value
            if isinstance(item, dict) and isinstance(item.get(ANCHOR_INTENTS_KEY), list)
        ]
        if len(anchor_dicts) == len(value):
            merged: list = []
            for item in anchor_dicts:
                merged.extend(item[ANCHOR_INTENTS_KEY])
            return {ANCHOR_INTENTS_KEY: merged}
    return value


def _repair_anchor_json(text: str) -> str:
    """修复本地模型补段的 JSON 尾括号错误（**只在 json.loads 失败后**兜底用）。

    第 114 刀根因 B：模型常吐 `[{"anchors":[…]}]}`（尾部多余 `}`，甚至用 `}` 误闭外层数组）
    ⇒ json.loads 失败 ⇒ 旧实现退到单锚点正则兜底，静默只留第 1 条。这里**优先定位内层
    `{"anchors":…}` 容器**（绕开被写坏的外层数组），按字符串感知的括号平衡切到首个 depth=0
    闭合，丢弃尾部多余括号。合法 JSON 不会走到这里（零回归）。
    """
    container = re.search(r'\{\s*"' + ANCHOR_INTENTS_KEY + r'"\s*:', text)
    start = container.start() if container else next(
        (i for i, char in enumerate(text) if char in "[{"), -1,
    )
    if start < 0:
        return text
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return text[start:]


def parse_anchor_intents(raw: str, report: dict | None = None) -> list[dict]:
    """宽容解析判据输出为**锚点列表**（第 57 刀 · 多批生图的地基）。

    兼容三种形态（真机都可能出现，缺一即静默退化到词表档）：
      ① **新形态** `{"anchors": [ {...}, ... ]}` —— 合同规定的形态；
      ② **旧形态** `{"anchor": ...}`（单条）⇒ 包装成**单元素列表**、`score=0`
         ⇒ **老判据逐字节维持旧行为**（零回归锁，与 `parse_anchor_intent` 同一口径）；
      ③ 裸数组 `[ {...}, ... ]`。
    逐条剔掉「anchor 为空」的项（合同允许某条 evidence 不过时只废该条）；
    整表为空、或三级解析全失败 ⇒ `[]`（调用方退回词表档）。

    `report`（可选，第 156 刀）：逐条累加 `pose_facts_dropped`（出处闸丢弃的手部事实），
    供调用方一次性写进 trace——**纯观测**，不影响返回值。
    """
    text = _THINK_BLOCK_RE.sub(" ", raw or "").strip()
    text = re.sub(r"^```(?:json|text)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text).strip()
    payload = _anchor_intent_json_block(text)
    candidates = [payload, payload.translate(_ANCHOR_INTENT_FULLWIDTH_QUOTES)]
    # 第 114 刀根因 B：json.loads 失败时先修复模型常见的尾括号错误再试，绝不静默退单条。
    # ⚠ 用完整 text 而非 payload：_anchor_intent_json_block 的数组正则会剥掉尾部多余括号，
    #   连带截掉 anchors 容器的闭合 }，使 payload 不平衡；完整 text 才能正确平衡切回内层容器。
    repaired = _repair_anchor_json(text)
    if repaired != payload:
        candidates += [repaired, repaired.translate(_ANCHOR_INTENT_FULLWIDTH_QUOTES)]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        value = _coerce_anchor_container(value)
        if isinstance(value, dict) and isinstance(value.get(ANCHOR_INTENTS_KEY), list):
            # ① 新形态：显式列表 ⇒ 剔掉「没给出 anchor」的项（合同允许单条作废）。
            return [
                _normalize_anchor_intent(item, report)
                for item in value[ANCHOR_INTENTS_KEY]
                if isinstance(item, dict) and str(item.get("anchor") or "").strip()
            ]
        if isinstance(value, list):
            # ③ 裸数组：同上。
            return [
                _normalize_anchor_intent(item, report)
                for item in value
                if isinstance(item, dict) and str(item.get("anchor") or "").strip()
            ]
        if isinstance(value, dict):
            # ② **旧形态（单条）**：⚠ 逐字保留改造前行为 —— 即使四个字段全空也返回该条
            #   （旧实现就是 `return _normalize_anchor_intent(value)`）。
            #   调用方 `resolve_anchor_intent` 会因 `anchor` 为空而走「无锚点」分支，
            #   但 `detail` 非空这件事实会进 trace（`invalid` 的 `parsed=True`）⇒ 不可丢。
            return [_normalize_anchor_intent(value, report)]
        return []
    # 三级兜底：逐字段正则抓取（沿用旧实现，只服务**单条**形态 ——
    # 多锚点形态在两级 `loads` 都失败时不做正则硬凑，宁可退回词表档）。
    fields = {
        "anchor": _anchor_intent_field(payload, "anchor"),
        "composition": _anchor_intent_field(payload, "composition"),
        "reason": _anchor_intent_field(payload, "reason"),
        "subjects": _anchor_intent_subjects(payload),
        "score": _anchor_intent_score(_anchor_intent_field(payload, "score")),
        # 正则兜底不解析数组；覆盖账本缺失即空（调用方按 anchor 落段兜底）。
        "paragraphs": [],
        "shot_type": normalize_shot_type(_anchor_intent_field(payload, "shot_type")),
        "transition_desc": _anchor_intent_field(payload, "transition_desc")[:200],
        "framing": _anchor_intent_field(payload, "framing")[:40],
        "camera_motion": _anchor_intent_field(payload, "camera_motion")[:60],
        "subject_motion": _anchor_intent_field(payload, "subject_motion")[:80],
        "sound_cue": _anchor_intent_field(payload, "sound_cue")[:40],
        # 正则兜底不解析嵌套数组（多段视频在 JSON 正常时已解析）；缺失即空。
        "video_beats": [],
        # 第 119 刀：正则兜底不产英文事实（映射表兜底路径，逐字节旧行为）。
        "image_facts": [],
        # 第 149 刀：正则兜底不解析嵌套对象；缺失即空（零回归）。
        "pose_facts": {},
    }
    if not (fields["anchor"] or fields["composition"] or fields["subjects"]):
        return []
    return [fields]


def paragraph_coverage(text: str, items: list[dict]) -> dict:
    """覆盖账本审计：自然段 → 关键帧覆盖情况。

    - 优先读每个关键帧的 `paragraphs`（判据合同要求）；
    - 旧稿没有账本时，按 `anchor` 逐字落在哪一段兜底（只认锚点句，不做模糊匹配）；
    - 返回 `total` / `covered` / `gaps` / `ratio` / `ledger_missing`。
    纯对白段如果被写进相邻帧 beats，必须由判据把段号列进该帧 `paragraphs`，否则算缺口。
    """
    paragraphs = [
        part.strip() for part in re.split(r"\n\s*\n", text or "") if part.strip()
    ]
    total = len(paragraphs)
    covered: set[int] = set()
    ledger_missing = 0
    for item in items or []:
        if not isinstance(item, dict):
            continue
        numbers = _normalize_paragraphs(item.get("paragraphs"))
        if numbers:
            covered.update(number for number in numbers if 0 <= number < total)
            continue
        ledger_missing += 1
        raw = str(item.get("anchor") or "").strip()
        if not raw:
            continue
        for index, paragraph in enumerate(paragraphs):
            if raw in paragraph:
                covered.add(index)
                break
    gaps = [index for index in range(total) if index not in covered]
    return {
        "total": total,
        "covered": total - len(gaps),
        "gaps": gaps,
        "ratio": round((total - len(gaps)) / total, 4) if total else 1.0,
        "ledger_missing": ledger_missing,
    }


def coverage_anchor_intents(
    items: list[dict], max_shots: int = STORYBOARD_MAX_SHOTS,
) -> list[dict]:
    """覆盖式分镜取镜：**按正文序保留首尾 + 等距抽样**，不按分数裁剪。

    `max_shots <= 0` ⇒ **不抽样、全部保留**（全文逐段覆盖模式；判据自己按
    `paragraphs` 账本决定镜头数）。只有显式给正上限时才抽样，且首尾必留。
    """
    if not items:
        return []
    try:
        count = int(max_shots)
    except (TypeError, ValueError):
        count = STORYBOARD_MAX_SHOTS
    if count <= 0:
        return list(items)
    if len(items) <= count:
        return list(items)
    if count == 1:
        return [items[0]]
    step = (len(items) - 1) / (count - 1)
    picked = {0, len(items) - 1}
    for index in range(1, count - 1):
        picked.add(round(index * step))
    return [item for index, item in enumerate(items) if index in picked]


def numbered_paragraphs(text: str) -> str:
    """按空行给自然段编号，供生成型分镜逐段覆盖（模型输出时能对齐段号）。"""
    parts = [part.strip() for part in re.split(r"\n\s*\n", text or "") if part.strip()]
    return "\n\n".join(f"[段 {index}]\n{part}" for index, part in enumerate(parts))


def infer_anchor_paragraphs(text: str, item: dict) -> dict:
    """判据漏写 `paragraphs` 时，用 anchor 逐字落段兜底（只认逐字命中）。

    段号口径与 `paragraph_coverage` 同源（过滤空段后的下标），两处不得分叉。
    """
    if item.get("paragraphs"):
        return item
    anchor = str(item.get("anchor") or "").strip()
    if not anchor:
        return item
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text or "") if part.strip()]
    for index, paragraph in enumerate(paragraphs):
        if anchor in paragraph:
            item["paragraphs"] = [index]
            break
    return item


def coverage_gap_batches(
    text: str, items: list[dict], *, size: int = 8, limit: int = 4,
) -> tuple[list[list[int]], dict]:
    """按覆盖账本找未覆盖段，切成连续批次（每批 ≤ size 段，每轮 ≤ limit 批）。"""
    coverage = paragraph_coverage(text, items)
    gaps = list(coverage.get("gaps") or [])
    if not gaps:
        return [], coverage
    batches: list[list[int]] = []
    current: list[int] = []
    for index in gaps:
        if current and (index != current[-1] + 1 or len(current) >= size):
            batches.append(current)
            current = []
        current.append(index)
    if current:
        batches.append(current)
    return batches[:limit], coverage


def storyboard_checkpoint(
    text: str, items: list[dict], *, gap_passes: int = 0, added: int = 0,
) -> dict:
    """断点快照：锚点＋覆盖账本＋正文指纹。

    `anchors` 键与探针 `--anchors` 输入同形 ⇒ 中断产物可直接编译成部分分镜。
    续跑前必须 `load_storyboard_checkpoint` 校验正文指纹，防把别文的锚点接进来。
    """
    return {
        "text_sha1": hashlib.sha1((text or "").encode("utf-8")).hexdigest(),
        "anchors": [dict(item) for item in items],
        "coverage": paragraph_coverage(text, items),
        "gap_passes": int(gap_passes),
        "added": int(added),
    }


def load_storyboard_checkpoint(text: str, data: object) -> dict | None:
    """校验断点：正文指纹不符 / 结构不对 ⇒ None（调用方据此走全新生成）。"""
    if not isinstance(data, dict):
        return None
    if data.get("text_sha1") != hashlib.sha1((text or "").encode("utf-8")).hexdigest():
        return None
    if not isinstance(data.get("anchors"), list):
        return None
    return data


def fill_storyboard_gaps(
    text: str,
    items: list[dict],
    *,
    chat: Callable[[str], str],
    viewpoint_hint: str = "",
    max_rounds: int = 6,
    batch_size: int = 8,
    batch_limit: int = 4,
    budget_seconds: float | None = None,
    checkpoint: Callable[[dict], None] | None = None,
    resume: dict | None = None,
    report: dict | None = None,
) -> tuple[list[dict], dict]:
    """覆盖账本补段循环（生成型分镜专用；chat 由调用方注入，本层不发网络请求）。

    每轮按 `paragraphs` 账本找缺口段 → 切连续批次 → 只对缺口段再生成并合并；
    一轮无新增即停，最多 `max_rounds` 轮（有界，绝不空烧）。`budget_seconds` 给**总
    墙钟**再上一道（2026-11-18：轮×批×单判据超时叠出来最坏 ~2h，同 thread 的排队
    消息会一直让位重试——批间超预算即停，已产出批次保留，`diag["budget_stop"]` 如实
    记录；None＝不设总预算，保持旧行为）。
    返回（按正文位置排序、重编 `original_index` 的锚点表, 诊断）。
    ⚠ 残余缺口不藏：`diag["coverage"]["gaps"]` 如实返回，由调用方显式告警。

    断点落盘：`checkpoint` 注入时，入口／每批合并后／终态各回调一次快照
    （锚点＋覆盖账本＋正文指纹），中断也有部分产出。`resume` 传回上次快照且
    正文指纹相符 ⇒ 跳过已覆盖段、轮次上界继续计数；不符则当全新生成。
    """
    restored = load_storyboard_checkpoint(text, resume) if resume is not None else None
    resumed = restored is not None
    if restored is not None:
        items = [dict(item) for item in restored["anchors"]]
        gap_passes = int(restored.get("gap_passes") or 0)
        added_total = int(restored.get("added") or 0)
    else:
        items = list(items)
        gap_passes = 0
        added_total = 0
    for item in items:
        infer_anchor_paragraphs(text, item)
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text or "") if part.strip()]

    def _save() -> None:
        if checkpoint is not None:
            checkpoint(storyboard_checkpoint(
                text, items, gap_passes=gap_passes, added=added_total,
            ))

    _save()  # 入口落盘：首遍锚点立即有盘上副本。
    deadline = (time.monotonic() + float(budget_seconds)) \
        if budget_seconds and float(budget_seconds) > 0 else None
    budget_stop: dict | None = None
    for _ in range(max(0, max_rounds - gap_passes)):
        batches, _coverage = coverage_gap_batches(
            text, items, size=batch_size, limit=batch_limit,
        )
        if not batches:
            break
        added = 0
        for group in batches:
            if deadline is not None and time.monotonic() > deadline:
                budget_stop = {
                    "elapsed_seconds": round(time.monotonic()
                                             - (deadline - float(budget_seconds or 0)), 1),
                    "gap_passes": gap_passes, "added": added_total,
                }
                break
            gap_text = "\n\n".join(
                f"[段 {index}]\n{paragraphs[index]}" for index in group
            )
            gap_user = "\n\n".join(part for part in (
                viewpoint_hint,
                f"只补以下自然段（段号 {group[0]}–{group[-1]}）的分镜："
                "每段至少一个关键帧或写进相邻关键帧的 video_beats；"
                "每个关键帧必须写 `paragraphs`（只列你覆盖的段号）；"
                "不要重复已有锚点；只输出 anchors JSON。",
                gap_text,
            ) if part)
            new_items = dedupe_anchor_intents(
                parse_anchor_intents(chat(gap_user) or "", report), text,
            )
            for item in new_items:
                infer_anchor_paragraphs(text, item)
            if new_items:
                items = dedupe_anchor_intents(items + new_items, text)
                added += len(new_items)
            _save()  # 每批落盘：中断只丢当前批，已完成批次都在盘上。
        if budget_stop is not None:
            break  # 预算用尽：本轮作废（未跑的批不计入轮次），带产出退出。
        gap_passes += 1
        added_total += added
        if added == 0:
            break
    items.sort(key=lambda item: (
        text.find(str(item.get("anchor") or ""))
        if text.find(str(item.get("anchor") or "")) >= 0 else len(text)
    ))
    items = [dict(item, original_index=index) for index, item in enumerate(items)]
    _save()  # 终态落盘（排序＋重编号后）。
    diag: dict = {
        "gap_passes": gap_passes,
        "added": added_total,
        "coverage": paragraph_coverage(text, items),
        "resumed": resumed,
    }
    if budget_stop is not None:
        diag["budget_stop"] = budget_stop
    return items, diag


def select_anchor_intents(items: list[dict], count: int) -> list[dict]:
    """按**分数降序**取前 `count` 条；同分取**正文更早**（保序稳定，第 57 刀）。

    `count <= 0` ⇒ 全部（「上限不限制」的口径：数量 ≥ 锚点数就是全部出图）。
    ⚠ **本函数不做 0 分过滤**：旧单锚点形态被 `parse_anchor_intents` 有意包装成
    `score=0`（零回归锁）⇒ 「显式 0 分不生成」是**多批选择层**的规则，
    落在 agent_agency 的调用侧（对判据新形态的多锚点列表过滤），不落在这里。
    ⚠ 返回**按正文原序**排列（图要跟剧情位置走，不是按分数排）——
       本函数只决定「选哪几条」，不决定「摆哪几处（`offset`）」。
    """
    if not items:
        return []
    if count <= 0 or count >= len(items):
        return list(items)
    ranked = sorted(
        enumerate(items),
        key=lambda pair: (-int(pair[1].get("score") or 0), pair[0]),
    )
    chosen = {index for index, _ in ranked[:count]}
    return [item for index, item in enumerate(items) if index in chosen]


# T173（2026-11-24）：机位 ⊆ 视角的**可校验约束**。
# 第一人称下镜头＝叙事者的眼睛：机位必须能由叙事者身体位置推导。旧链里机位字段来自
# 任意一拍、视角字段来自整镜，二者无人对账 ⇒ 矛盾只在成图时暴露。
_CAMERA_META_RE = re.compile(r"镜头\s*(?:位于|在|处于|摆在)|the camera\b", re.I)
_NARRATOR_SELF_WORDS = ("叙事者", "我")


def first_person_camera_conflict(camera_position: object, viewpoint: object) -> str:
    """机位与视角矛盾 ⇒ 返回原因串（空串＝可由叙事者眼位推导/不适用）。

    宁缺勿猜：判不了就不判（返回空），⛔ 不在这里反推一个「合理机位」写回去。
    """
    if str(viewpoint or "").strip() != "first_person":
        return ""
    text = str(camera_position or "").strip()
    if not text:
        return ""
    if _CAMERA_META_RE.search(text):
        return "机位写成第三方观察者（`镜头在/位于…`），第一人称镜头就是叙事者的眼睛"
    for self_word in _NARRATOR_SELF_WORDS:
        if re.search(rf"{self_word}\s*的?\s*(?:正?后方|背后|身后)", text):
            return f"机位落在{self_word}身后——第一人称不能从自己背后看自己"
    return ""


def _is_environment_anchor(item: dict) -> bool:
    """开场环境镜（establish 或标了环境/空镜的构图）——不参与去重合并。"""
    if normalize_shot_type(item.get("shot_type")) == "establish":
        return True
    composition = str(item.get("composition") or "")
    return "环境" in composition or "空镜" in composition


def merge_paragraph_ledger(target: dict, source: dict) -> None:
    """合并覆盖账本：被去重/被近景合并掉的关键帧，段号不能跟着消失。"""
    merged = sorted(set(
        _normalize_paragraphs(target.get("paragraphs"))
        + _normalize_paragraphs(source.get("paragraphs"))
    ))
    if merged:
        target["paragraphs"] = merged


def _merge_identical_anchors(items: list[dict]) -> list[dict]:
    """第 117 刀：归一化锚点文本完全相同 ⇒ 必并（与带无关）。

    分数高者留下；同分保留**已保留的**（＝正文更早）。段落账本双向并档
    （`merge_paragraph_ledger`）——被并掉的锚点段号不能跟着消失。
    归一化＝`_ANCHOR_MATCH_STRIP_RE`（第 117 刀起含引号/括号类 ⇒ 「」胶连前缀
    不再妨碍同一性判定）。
    """
    merged: list[dict] = []
    index_by_needle: dict[str, int] = {}
    for item in items:
        needle = _ANCHOR_MATCH_STRIP_RE.sub("", str(item.get("anchor") or "").strip())
        if not needle:
            merged.append(item)
            continue
        hit = index_by_needle.get(needle)
        if hit is None:
            index_by_needle[needle] = len(merged)
            merged.append(item)
            continue
        kept = merged[hit]
        if int(item.get("score") or 0) > int(kept.get("score") or 0):
            merge_paragraph_ledger(item, kept)
            merged[hit] = item
        else:
            merge_paragraph_ledger(kept, item)
    return merged


def dedupe_anchor_intents(items: list[dict], text: str) -> list[dict]:
    """把**同一处高潮**的重复锚点合并成一条（第 57 刀 · 多批生图去重）。

    判据一次列出「所有值得配图的时刻」后，常会把**同一次接触**拆成几条
    （前一段「在腰间」、后一段「插进嘴里」——正是用户 56 刀点名的那种时点错位）。
    若不去重，多批生图会把**同一处**画好几张、位置还挤在一起。

    **判据（用户定案，2026-09-24）：高度带 + 相邻段落。**
      · 同一条锚点的段落由 `anchor` 逐字在正文里定位（归一化后比对，忽略空白与标点）；
      · 两条锚点**高度带相同**（复用 56 刀 `_timepoint_band`：`F`／`L`）**且**其段落
        **相邻或重叠**（候选间隔 ≤ `_ANCHOR_DEDUPE_MAX_GAP` 段）⇒ 判为**同一处**，合并；
      · 合并后**保留 `score` 更高**的那条；同分保留**正文更早**的那条（保序稳定）；
      · 高度带为空（`.`／`?`，无接触证据）**不参与合并**——没证据就不猜，宁可多出一张；
      · 段落定位失败（`anchor` 找不到或在原文重复出现）**不参与合并**（同上，宁缺勿猜）。

    ⚠ **不做传递闭包**：只与「已保留的最近一条」比。§ 逐条比 ⇒ a~b~c 不会把 a 与 c 并掉，
      避免一次长链误吞整段剧情的锚点。
    返回**保持正文原序**的列表（图要跟剧情位置走，不按分数排）。
    """
    if len(items) <= 1:
        return list(items)
    # 稳健性：调用方理论上只传 `_normalize_anchor_intent` 的产物，但本函数是**公开面**，
    # 非字典项一律原样保留、不参与合并（绝不因脏项抛异常）。
    items = [item if isinstance(item, dict) else {"anchor": "", "score": 0} for item in items]
    # 第 117 刀（2026-11-15 用户实锤「一段话重复镜头生成多次」）：**文本同一性 lane**——
    # 归一化后完全相同的锚点必并（带状 lane 只认 NSFW 高潮带 ⇒ SFW 段的同文重复
    # （同句异景别、」胶连前缀）全部逃逸 ⇒ 同一段话重复出镜：堕落镜4≈5／10≈11）。
    # 同分保留正文更早者；账本并档（merge_paragraph_ledger）不丢段落覆盖。
    items = _merge_identical_anchors(items)
    paragraphs = [part for part in _ANCHOR_PARAGRAPH_SPLIT_RE.split(text or "") if part.strip()]
    located = [_locate_anchor_paragraph(paragraphs, str(item.get("anchor") or "")) for item in items]
    bands = [
        _timepoint_band(paragraphs[where]) if where is not None else ""
        for where in located
    ]
    kept: list[dict] = []
    kept_where: list[int | None] = []
    kept_band: list[str] = []
    for item, where, band in zip(items, located, bands):
        # 环境空镜/开场建立镜不参与「同一处高潮」合并：它与同段落的人物镜是**两个镜头**
        # （真机实锤 2026-11-09：开场远景与人物入场同段且同带 ⇒ 被吞掉，分镜直接丢开场）。
        environment = _is_environment_anchor(item)
        merge_into = None if environment else _dedupe_merge_target(
            where=where, band=band, kept_where=kept_where, kept_band=kept_band,
        )
        if merge_into is None:
            kept.append(item)
            kept_where.append(None if environment else where)  # None ⇒ 永不参与后续合并
            kept_band.append("" if environment else band)
            continue
        # 同一处 ⇒ 分数高者留下；同分保留**已保留的**（＝正文更早）。
        if int(item.get("score") or 0) > int(kept[merge_into].get("score") or 0):
            merge_paragraph_ledger(item, kept[merge_into])
            kept[merge_into] = item
            kept_where[merge_into] = where
            kept_band[merge_into] = band
        else:
            merge_paragraph_ledger(kept[merge_into], item)
    return kept


# 判为「同一处高潮」的最大**段落间隔**（§ 与 `_ANCHOR_DEDUPE_MAX_GAP` 同名的局部副本）。
# 1 表示「相邻或重叠」（判据的 `0 <= 段落号差 - 1 <= gap`）；留 1 段余量不更宽。
_ANCHOR_DEDUPE_MAX_GAP = 1


def _dedupe_merge_target(
    *, where: int | None, band: str,
    kept_where: list[int | None], kept_band: list[str],
) -> int | None:
    """该锚点该并进哪条已保留的（无 ⇒ `None`）。规则见 `dedupe_anchor_intents`。"""
    if where is None or band not in (_TP_BAND_FACE, _TP_BAND_LOWER):
        return None
    for index in range(len(kept_where) - 1, -1, -1):
        other_where = kept_where[index]
        if other_where is None or kept_band[index] != band:
            continue
        if abs(where - other_where) <= _ANCHOR_DEDUPE_MAX_GAP:
            return index
        # 已保留的是正文更早的 ⇒ 更早的都对不上时不必再往前找（后方的只会更远）。
        if other_where < where:
            return None
    return None


def _locate_anchor_paragraph(paragraphs: list[str], anchor: str) -> int | None:
    """`anchor` 落在第几段（0 起）。**唯一命中**才返回段号，否则 `None`。

    用与 `anchor_evidence_in_text` 同源的归一化（`_ANCHOR_MATCH_STRIP_RE`）：
    忽略空白与标点，但不做模糊匹配。
    ⚠ 只在**唯一**命中时定位：同一句话在正文里出现两次 ⇒ 段位有歧义 ⇒ 不参与去重
      （宁缺勿猜——并错一处比多出一张图的代价大）。
    """
    needle = _ANCHOR_MATCH_STRIP_RE.sub("", str(anchor or "").strip())
    if not needle:
        return None
    hits = [
        index for index, paragraph in enumerate(paragraphs)
        if needle and needle in _ANCHOR_MATCH_STRIP_RE.sub("", paragraph)
    ]
    return hits[0] if len(hits) == 1 else None


def illustration_anchor_neighbours(
    text: str, anchor: str, intents: list[dict],
) -> tuple[str, str]:
    """本锚点在**正文序**里的前后邻居锚点句（多批次视频用它把动作切成「这一段」）。

    派发 N 张高潮图时，落在同一时段的两个锚点拿到的取材窗口**几乎相同** ⇒ N 支视频
    重复演同一段动作（白花 N 次提取 LLM ＋ N 支片）。邻居句给出「上一格 → 本格 →
    下一格」的叙事区间：第 k 张只演自己那一格往下的延伸，不吞掉后一张的画面。

    段位定位复用 `dedupe_anchor_intents` 那把尺（`_locate_anchor_paragraph`：**唯一**命中
    才算数——找不到或正文里重复出现 ⇒ 该侧给空串，宁缺勿猜）。
    单批次 / 本锚点定位失败 ⇒ `("", "")`，调用方不写区间块 ⇒ 逐字维持现行为。
    """
    paragraphs = [
        part for part in _ANCHOR_PARAGRAPH_SPLIT_RE.split(text or "") if part.strip()
    ]
    if not paragraphs:
        return "", ""

    def locate(value: str) -> int | None:
        return _locate_anchor_paragraph(paragraphs, value)

    current = locate(anchor)
    if current is None:
        return "", ""
    ranked: list[tuple[int, str]] = []
    seen: set[int] = {current}
    for item in intents or []:
        raw = str(item.get("anchor") or "").strip() if isinstance(item, dict) else ""
        where = locate(raw)
        if where is None or where in seen:
            continue
        seen.add(where)
        ranked.append((where, raw))
    prev_anchor = ""
    next_anchor = ""
    for where, raw in sorted(ranked):        # 正文序升序
        if where < current:
            prev_anchor = raw               # 反复覆盖 ⇒ 留下最靠近本格的那一条
        elif not next_anchor:
            next_anchor = raw              # 第一处晚于本格的
    return prev_anchor, next_anchor


def parse_anchor_intent(raw: str, report: dict | None = None) -> dict | None:
    """宽容解析判据输出，返回**单条**锚点（第 57 刀后＝「分最高」的那条）。

    保留本函数是**兼容老调用方与既有测试**（`resolve_anchor_intent` 也走它）：
      ① 旧形态（单条 `{"anchor": …}`）⇒ 只有一个元素 ⇒ **逐字节等于改造前**（零回归锁）；
      ② 新形态（数组）⇒ 取 `score` 最大者、同分取**正文更早**者
         —— 即「出图数 = 1」时的口径（用户定案：数量 < 高潮点数 ⇒ 按分从高到低）。
    空/无效 ⇒ `None`（调用方退回词表档，与改造前一致）。
    `report`（可选）透传给 `parse_anchor_intents`，收「出处闸丢弃」观测（第 156 刀）。
    """
    items = parse_anchor_intents(raw, report)
    if not items:
        return None
    picked = select_anchor_intents(items, 1)
    return picked[0] if picked else None


def anchor_evidence_in_text(text: str, anchor: str) -> bool:
    """判据 anchor 的 evidence 校验：归一化后必须逐字落在正文。

    `text` 传**已剥离控制块的可见正文**（调用方负责，见 `_wb_comfy_scene_target` 的
    `clean`），故此处不重复抽 body。刻意不做模糊匹配——模糊匹配会让「模型编一句
    看起来像原文的话」也通过，判定档就失去意义（对照 `illustration_anchor_offset`
    是给"定位插入点"用的，那里模糊匹配是合理兜底，这里不是）。
    """
    visible = image_prompt_extract.restore_jailbreak(text or "")
    needle = image_prompt_extract.restore_jailbreak(anchor or "").strip()
    if not needle or not visible:
        return False
    if needle in visible:
        return True
    return (
        _ANCHOR_MATCH_STRIP_RE.sub("", needle)
        in _ANCHOR_MATCH_STRIP_RE.sub("", visible)
    )


_ANCHOR_PARAGRAPH_SPLIT_RE = re.compile(r"(?:\r?\n)+")


def _anchor_intent_recover(text: str, anchor: str) -> str:
    """锚点句逐字不在正文时，回退到**最相似的真实段落**（保留模型的位置意图）。

    真机实证（2026-09-18，生产模型 `deepseek-v4-flash-0731` P 档 3 次采样）：模型**想对了
    但写了原文没有的句子**——①「两人都用双手大大掰开了自己的臀缝，把小穴和后庭一同献了
    上来。」原文无此句；②「**两人**同时献上小穴和后庭…」原文是「**两侧**同时献上…」。
    旧行为是逐字闸判无效 ⇒ 整轮退回中文词表档 ⇒ 落到靠后的**单人插入戏**（1/3 失效，
    正是用户抱怨的「高潮点总是靠后的单人戏段」）。

    **为什么保留位置意图是安全的**：锚点句本身**不作为画面来源**——画面始终来自取材窗口
    （`illustration_scene_excerpt`）。锚点只回答「插在哪附近」。所以模型那句被改写的话，
    其**位置意图**仍然有效，只需换成一个**逐字可查证的真实段落**。

    **为什么不放行幻觉**：回退结果必须是**原文里的完整段落**（逐字可定位），且相似度
    达不到 `_ANCHOR_NEEDLE_MATCH_RATIO` 就返回空串 ⇒ 调用方照旧走词表档。
    `anchor_evidence_in_text` 仍是**审查函数**（结论不变），本函数是它下方的一层补救。

    **通用性**：只看相似度，不依赖任何场景词、不区分单人/多人（特征测试各锁一条）。
    """
    visible = image_prompt_extract.restore_jailbreak(text or "")
    needle = image_prompt_extract.restore_jailbreak(anchor or "").strip()
    if not visible or not needle:
        return ""
    normalized_needle = _ANCHOR_MATCH_STRIP_RE.sub("", needle)
    if not normalized_needle:
        return ""
    best: tuple[float, str] | None = None
    for raw_part in _ANCHOR_PARAGRAPH_SPLIT_RE.split(visible):
        part = raw_part.strip()
        if not part or part.lstrip().startswith("<"):
            continue
        normalized_part = _ANCHOR_MATCH_STRIP_RE.sub("", part)
        if not normalized_part:
            continue
        score = SequenceMatcher(None, normalized_needle, normalized_part).ratio()
        if score >= _ANCHOR_NEEDLE_MATCH_RATIO and (best is None or score > best[0]):
            best = (score, part)
    return best[1] if best else ""


def _anchor_intent_first_paragraph(anchor: str) -> str:
    """把跨段锚点收敛到**首个非空段**——锚点必须是能定位的一段连续原文。

    2026-09-18 三段固定文本实锤（simple_test）：「塞蕾娜正微笑着。\\n\\n一副心满意足的模样。」
    —— evidence 校验因为**归一化剥空白**而放行，但下游 `illustration_anchor_offset` 是
    「破甲还原后逐字匹配，命中不了才退回评分兜底」，跨段串命中不了 ⇒ 退回中文词表同款评分
    ⇒ 插入点被拉到正文 45% 处，而模型认出的那句话其实在 99.6% 处 ⇒ **判据白判**。
    收敛到首段后逐字可定位，且结果仍是「已通过 evidence 校验那串」的子串（校验结论不变）。
    """
    for part in _ANCHOR_PARAGRAPH_SPLIT_RE.split(anchor or ""):
        stripped = part.strip()
        if stripped:
            return stripped
    return ""


def resolve_anchor_intent(
    text: str, raw: str, report: dict | None = None,
) -> tuple[str, dict]:
    """判据链收口：解析 → 段内收敛 → evidence 校验 →（造词时）相似段落回退 → (anchor, 明细)。

    校验不过时**先尝试回退**（`_anchor_intent_recover`：把模型的位置意图落回一个逐字可查证
    的真实段落，2026-09-18 第六刀），回退也拿不到才返回 `("", 明细或 {})` 走词表兜底。
    明细里的 `anchor` 是**实际采用**的锚点；跨段被收敛时另带 `anchor_raw` 保留模型原话（Trace 用），
    造词回退时另带 `anchor_recovered` 标记（True）以示「这句是系统回退来的、不是模型原话」。
    """
    parsed = parse_anchor_intent(raw, report)
    if not parsed:
        return "", {}
    raw_anchor = parsed["anchor"]
    anchor = _anchor_intent_first_paragraph(raw_anchor)
    if anchor != (raw_anchor or "").strip():
        parsed["anchor_raw"] = raw_anchor
    if not anchor:
        return "", parsed
    if not anchor_evidence_in_text(text, anchor):
        # 造词回退：模型位置意图保留，锚点换成最相似的真实段落（通用规则，见函数 docstring）。
        recovered = _anchor_intent_recover(text, anchor)
        if not recovered:
            return "", parsed
        parsed.setdefault("anchor_raw", raw_anchor)
        parsed["anchor_recovered"] = True
        anchor = recovered
    parsed["anchor"] = anchor
    return anchor, parsed


# 叙事者/主角别名（与 `character_state._PROTAGONIST_OWNERS` **同源**，2026-09-01 用户定案：
# 「第一人称的『我』不是剧情角色」）。本模块按分层约定**不 import character_state**
# （见模块 docstring）⇒ 用等值锁测试防漂移（`test_叙事者别名集与角色状态表同源`）。
# 这些别名常被 LLM 当角色名写进判据 `subjects` ⇒ 会被当成画面里的一个人。
_NARRATOR_ALIASES = frozenset({
    "主角", "我", "我们", "你", "您", "玩家", "宿主", "用户", "user", "player",
    # 第 115 刀（2026-11-14 用户实锤）：判据把元语言写进 subjects（「叙事者」「镜头角色」）
    # ⇒ 不剔就把叙事者本人当成画面主体（第一人称工作里叙事者全出镜）。这两个词与
    # `narrator`/`camera` 同属元语言（`video_prompt` 同一口径），永远不是可画人物。
    "叙事者", "镜头角色",
})
_FIRST_PERSON_RE = re.compile(r"我(?:们)?")


VIEWPOINT_MODES = ("first_person", "third_person")


_THIRD_PERSON_RE = re.compile(r"他(?:们)?|她(?:们)?|它(?:们)?")


def _viewpoint_of_paragraph(para: str, known: list[str] | None) -> str:
    """单段判定：`first_person` / `third_person` / `""`（**无信号**）。

    ⚠ 2026-09-20 真机实锤的坑：只判「锚点段有没有『我』」会把第一人称叙事的帧判成第三人称
    （三份语料全是第一人称，但判据抽到的锚点是拟声词/心理句/触感句，句中都没有「我」）。
    ⇒ 改成**有第三人称正向证据才算第三人称**（第三人称代词、或角色表点名），否则**无信号**，
    由调用方落到「默认第一人称」（用户 2026-09-20 定案）。
    """
    if _FIRST_PERSON_RE.search(para):
        return "first_person"
    if _THIRD_PERSON_RE.search(para):
        return "third_person"
    if any(name and name in para for name in (known or [])):
        return "third_person"
    return ""


def _frame_viewpoint_auto(
    anchor: str, narrative: str, known: list[str] | None = None,
) -> tuple[str, str]:
    """自动判定 + 判定依据（`anchor` / `narrative` / `default`）。"""
    para = _anchor_intent_first_paragraph(
        image_prompt_extract.restore_jailbreak(anchor or ""),
    )
    if para:
        # 锚点段就是这一帧。第三人称叙事里出现的「我」多半是对白 ⇒ 先看锚点段。
        mode = _viewpoint_of_paragraph(para, known)
        if mode:
            return mode, "anchor"
    fallback = _anchor_intent_first_paragraph(
        image_prompt_extract.restore_jailbreak(narrative or ""),
    )
    if fallback:
        mode = _viewpoint_of_paragraph(fallback, known)
        if mode:
            return mode, "narrative"
    # 2026-09-20 用户定案：自动判定拿不到信号时**默认第一人称**。
    return "first_person", "default"


def frame_viewpoint(
    anchor: str, narrative: str = "", *, override: str = "", known: list[str] | None = None,
) -> str:
    """画面人称（生图模式）：`first_person`（叙事者不占画面）/ `third_person`（主人公算一个）。

    2026-09-19 用户定案「人称口径」的机械等价物，2026-09-20 显式化为一等字段。
    三层（2026-09-20 用户定案「默认第一人称 + 手选优先」）：
    1. `override` 是合法档位 ⇒ **手选优先**（用户明确指定就听用户的）；
    2. 锚点段含第一人称标记 ⇒ `first_person`；锚点段取不到 ⇒ 退回正文首段；
    3. 两者都取不到（无信号）⇒ **默认第一人称**。
    ⚠ 只按**锚点段**判，不拿全文判：第三人称叙事里出现的「我」多半是对白。
    ⚠ 段内判定是「**有第三人称正向证据才算第三人称**」（第三人称代词 / `known` 角色表点名），
    否则无信号 ⇒ 默认第一人称。真机实锤：只判「锚点段有没有我」会把第一人称叙事的帧判成第三人称。
    """
    if override in VIEWPOINT_MODES:
        return override
    return _frame_viewpoint_auto(anchor, narrative, known)[0]


def frame_viewpoint_detail(
    anchor: str, narrative: str = "", *, override: str = "", known: list[str] | None = None,
) -> dict:
    """`frame_viewpoint` 的**可审计**版本：返回判定结果、依据、以及手选与自动的冲突。

    冲突留痕（用户 2026-09-20 定案「手选优先 + 冲突留痕」）：`conflict` 为真表示
    用户手选与自动判定不一致，实际采用了手选值。
    """
    auto, source = _frame_viewpoint_auto(anchor, narrative, known)
    manual = override if override in VIEWPOINT_MODES else ""
    return {
        "viewpoint": manual or auto,
        "auto": auto,
        "source": "override" if manual else source,
        "conflict": bool(manual and manual != auto),
    }


@dataclass
class ViewpointScope:
    """人称单一真源（第 51 刀）：算一次、写 `scene_spec`、6 处消费点一律消费，禁止各自重判。

    `mode` ＝ 画面人称（`first_person`/`third_person`）；`narrator` ＝ 叙事者姓名；
    `narrator_source` ＝ 姓名来路（`user_name`/`protagonist_table`/`worldbook`/`""`）；
    `detail` ＝ `frame_viewpoint_detail` 原样（供审计与 `illustration.request` 补记）。
    """

    mode: str = ""
    narrator: str = ""
    narrator_source: str = ""
    detail: dict = field(default_factory=dict)


def viewpoint_scope(
    anchor: str, known: list[str], *,
    override: str = "", narrator: str = "", narrator_source: str = "",
) -> ViewpointScope:
    """人称单一真源接缝（第 51 刀）。

    `mode` 由 `frame_viewpoint_detail` 算一次（手选优先 + 自动档，冲突留痕）；
    `narrator`／`narrator_source` 由上游三段读取（`worldbook_store.repo_protagonist_name`）
    算好传进来。下游 6 处消费点一律消费本结果，**不得再调 `frame_viewpoint` 自判**（＝D1）。
    """
    detail = frame_viewpoint_detail(anchor, known=known, override=override)
    return ViewpointScope(
        mode=detail.get("viewpoint") or "",
        narrator=str(narrator or "").strip(),
        narrator_source=str(narrator_source or "").strip(),
        detail=detail,
    )


def filter_anchor_subjects(
    subjects: list[str], anchor: str, known: list[str], *, narrator: str = "",
    viewpoint: str = "",
) -> list[str]:
    """判据档 subjects 机械后滤——「人称口径」（2026-09-19 用户定案）的机械等价物。

    第一人称 ⇒ 叙事者「我」不占画面；第三人称 ⇒ 主人公算。一律按**画面主体数**判。
    改判据 rubric 措辞已到天花板（v12/v13/v12.1 三轮真机实验：加措辞≈0 收益甚至污染
    L2）⇒ 走机械路径。三步**固定顺序**：

    1. **名字吸附**：判据漏写后缀/用简称时（真机实锤：L3 输出「泰宇」、角色表是
       「泰宇老师」），若该名是角色表某名字的子串且**唯一**命中 ⇒ 吸附为全名。
       只做**补全方向**（不变短——反向会把判据给的全名截断，信息单向丢失）；
       exact 命中先行短路；命中多于一个（歧义）⇒ 保留原样不猜。
    2. **滤叙事者/主角**：叙事者不占画面。必须在收敛**之前**滤——否则锚点句里
       第一人称的「我」字会把 subjects 收敛成只剩「我」。
       ⚠ 2026-09-20 收紧（用户实锤「因为有主角被误判为多人」）：原先只滤**字面**「我」，
       叙事者被写成别名（`你/玩家/主角/宿主…`）或**本名**时剔不掉 ⇒ 被算成画面里的一个人
       ⇒ 多人契约误触发。现在滤 `_NARRATOR_ALIASES` 全集；`narrator`（主角本名，
       调用方传 `ctx["user_name"]`）**只在第一人称**下滤——第三人称叙事里主人公算一个。
       ⚠ **第 42 刀·B（2026-09-22）**：上述「滤主角本名」依赖 `narrator` 非空，而 `narrator`
       来自用户设置的人设名 ⇒ **设置为空时整条判据空转**（真机事故：手选第一人称，判据
       `subjects=["洛渊","沈映澜"]` 里叙事者洛渊没被剔 ⇒ 契约按两人成稿 ⇒ 主人公入画）。
       故第一人称下**再收一道**：把 ∉ `known`（＝已配置角色卡，画面主体的身份真源）的名字
       一律剔出画面主体；**剔空则回退原名单**（不剔），`known` 为空则空转。
    3. **锚点句点名收敛**：判据锚点是定格句、画面主体就在句里点名（九格
       `_chain_full.json` 实测）。锚点段（破甲还原后取首段，与仲裁机同口径）与
       subjects 交集非空 ⇒ 收敛为交集（L1 叙事者自动出局 / L2 特写帧不卷他人）；
       交集为空 ⇒ 不动（L3 真多人帧，锚点用「两人」代称时不点名 ⇒ 保留全部）。

    `known` 为空时①自然空转；`subjects` 为空（词表档）原样返回 ⇒ 零回归前提。
    `narrator` 缺省空串 ⇒ 逐字节等于旧行为（锁测试）。
    `viewpoint`（第 51 刀）缺省空串 ⇒ 退回内部 `frame_viewpoint` 自判（零回归旧行为）；
    传 `first_person` / `third_person` 时**直接消费上游单一真源**、不再自判（修 D1）；
    值已含手选优先（上游 `frame_viewpoint_detail` 已把手选 override 合并进 mode）。
    """
    names = [str(s).strip() for s in (subjects or []) if str(s).strip()]
    if not names:
        return []
    known_names = [str(k).strip() for k in (known or []) if str(k).strip()]
    known_set = set(known_names)
    resolved: list[str] = []
    for name in names:
        if name in known_set:
            resolved.append(name)  # 已是角色表全名，精确短路
            continue
        hits = [k for k in known_names if name in k]  # 只补全（name ⊂ 全名）
        resolved.append(hits[0] if len(hits) == 1 else name)
    # 第 51 刀（2026-09-22 用户定案「人称单一真源」）：`viewpoint` 由上游唯一接缝
    # `viewpoint_scope` 算好传入，本函数**不再调 `frame_viewpoint` 自判**（修 D1）。
    # `viewpoint` 缺省空串 ⇒ 退回内部 `frame_viewpoint` 自判（零回归旧行为）。
    first_person = (
        (viewpoint == "first_person")
        if str(viewpoint or "").strip()
        else frame_viewpoint(anchor, known=known_names) == "first_person"
    )
    drop = set(_NARRATOR_ALIASES)
    if first_person:
        protagonist = str(narrator).strip()
        if protagonist:
            drop.add(protagonist)
    resolved = [name for name in resolved if name not in drop]
    resolved = list(dict.fromkeys(resolved))  # 吸附后可能撞名，去重保序
    # 第 42 刀·B（2026-09-22 用户实锤「第一人称下主人公仍在画面内」）：叙事者还会以**本名**
    # 出现在判据 `subjects` 里，而他**不是已配置角色卡**（本名来自用户人设，不在 `known`）
    # ⇒ 第 37 刀那条「滤主角本名」在 `narrator` 为空时抓不到他（`user_name` 未配置即空）。
    # 画面主体的身份真源是**已配置角色卡**：第一人称下 ∉ `known` 的名字一律不占画面主体，
    # 否则他会占掉一个主体名额 ⇒ 多人契约误触发 ⇒ 模型照着「两人」把主人公画进画面
    # （真机事故：女主服装被绑到主人公身上、女主变裸体）。
    # ⚠ 剔空则**整体回退**（不剔）：某帧画面里真的没有角色卡人物时，不得把主体数算成 0。
    # ⚠ `known` 为空 ⇒ 整段空转（老调用方零回归）。
    if first_person and known_set:
        known_only = [name for name in resolved if name in known_set]
        if known_only:
            resolved = known_only
    if not resolved:
        return []
    anchor_para = _anchor_intent_first_paragraph(
        image_prompt_extract.restore_jailbreak(anchor or ""),
    )
    if anchor_para:
        named = [name for name in resolved if name in anchor_para]
        if named:
            return named
    return resolved


# ── renderer 注册表：纯 dict，注册/查询无 I/O；concrete 渲染器（有 I/O）在别处注册进来 ──

# ── 角色事实三源融合（第 36 刀 · 2026-09-21 用户定案）─────────────────────────
# 用户口径：**剧情表现 > 表格补充 > 角色条目** —— 剧情＝实际最新、表格＝上轮信息、
# 条目＝最开始设定；三者是**融合**而不是二选一（重复或冲突的内容本身就是剧情演进：
# 丝袜被撕开／兔女郎装版／婚纱装）。本模块只做「**表格补充 ＋ 角色条目**」这一层的融合；
# 剧情那一层在 `image_prompt_profiles._evidenced_visual_facts`／`visual_facts`，不在此处。
# 零 LLM、纯文本、确定性（可被 raw 钉死回放验证）。
_APPEARANCE_HEAD_RE = re.compile(r"^\s*([^\s：:【]+)\s*[：:]")
_APPEARANCE_LABEL_RE = re.compile(r"【([^】]{1,8})】")
_APPEARANCE_CLAUSE_RE = re.compile(r"[；;。，,]")
_APPEARANCE_CLAUSE_NORM_RE = re.compile(r"[\s，,、。；;：:·「」『』“”\"'（）()\[\]—\-]+")
_APPEARANCE_TRIM = "；;，,。 \n\t"
# 表格里的**空值占位**（真机数据实测：陆莹纱的「穿着打扮」列写的字面就是「未提及」）。
# 这不是「禁词表」而是**空值忽略表**：占位符不代表事实，并入会把「未提及」当外貌写进提示词
# ⇒ 按「表格无该值」处理（与「完全无描述 ⇒ 只说一个男人/女人」同一口径：宁缺勿编）。
_APPEARANCE_PLACEHOLDER_RE = re.compile(
    r"^(?:未提及|未提到|未描写|未设定|未给出|未知|不详|暂无|待补|待定|无|没有|不适用|"
    r"n/?a|none|null|unset|unknown)$",
    re.IGNORECASE,
)


def _is_placeholder_value(text: str) -> bool:
    """表格单元格是不是**空值占位**（`未提及` / `—` / `-` / `无` …）⇒ 不当事实用。"""
    key = _appearance_clause_key(text)
    if not key:
        return True
    return bool(_APPEARANCE_PLACEHOLDER_RE.match(key))


# **单槽位属性**：同一时刻只可能有一个取值 ⇒ 跨来源时必须先做「同物筛查」，
# 不同物（婚纱 vs 兔女郎装）**只能按优先级覆盖，绝不能并存**——
# 2026-09-21 用户当场点出：「剧情的兔女郎服饰和上个表格的婚纱两个 tag 可能同时存在，
# 即服装被你兼容了」。外貌／身材是**可叠加属性**（发色＋五官＋体型各自独立）⇒ 照旧融合。
_APPEARANCE_EXCLUSIVE_LABELS = frozenset({"穿着", "服装", "着装", "打扮", "衣着"})
_APPEARANCE_SHARED_MIN_CHARS = 3


def _appearance_shared_subject(left: str, right: str) -> bool:
    """两段文本是否在讲**同一件东西**（共享 ≥3 个连续字符）。

    只服务**单槽位属性**的互斥筛查：同物 ⇒「同一套服装的不同状态」（`宗主仙裙` vs
    `宗主仙裙半褪后重新拢好` 共享 4 字）⇒ 可融合；不同物 ⇒ 互斥 ⇒ 按优先级覆盖。
    ⚠ 这是**筛查不是语义理解**：同色不同款（`黑色长裙` vs `白色长裙`）共享不足 3 字 ⇒
    判互斥 ⇒ 覆盖（与用户口径「表格补充 > 角色条目」同向，且**宁可少写不并存**）。
    """
    left_key = _appearance_clause_key(left)
    right_key = _appearance_clause_key(right)
    size = _APPEARANCE_SHARED_MIN_CHARS
    if len(left_key) < size or len(right_key) < size:
        return False
    grams = {left_key[i:i + size] for i in range(len(left_key) - size + 1)}
    return any(
        right_key[i:i + size] in grams for i in range(len(right_key) - size + 1)
    )


def _appearance_clauses(text: str) -> list[str]:
    """按分句切（`；;。，,`）、去首尾空白、丢空串。只用于判重，不改写原文。"""
    return [
        part.strip() for part in _APPEARANCE_CLAUSE_RE.split(str(text or ""))
        if part.strip()
    ]


# ── 固定外貌＝条目权威（第 116 刀 · 2026-11-15 用户定案）──────────────────────
# 「正文 > 表格 > 条目」只约束**服装与状态**；固定外貌（发色/瞳色/身高等身份属性）
# 以**条目**为权威真源——剧情真改了外貌（染发等）走条目更新，条目与表格随之一致；
# 表格与条目同属性不同值＝表格错误更新，不得带偏下游 ⇒ 融合时剔除表格分句。
# 条目没写的属性 ⇒ 表格照旧补充（第 36 刀语义不变）。数据驱动：新身份属性往
# `_IDENTITY_DOMAIN_NOUNS` 加一组即可。
_IDENTITY_DOMAIN_NOUNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("发", ("长发", "短发", "卷发", "马尾", "发丝")),
    ("瞳", ("眼睛", "瞳孔", "眸")),
    ("身高", ("身高",)),
    ("体型", ("巨乳", "蜂腰", "肥臀")),
)
_IDENTITY_VALUE_RE = re.compile(
    r"暗黄|金黄|浅黄|银白|乌黑|漆黑|雪白|纯白|银发|银|金发|金|黑|白|灰|红|蓝|粉|棕|栗|紫|绿|"
    r"[0-9一二三四五六七八九十]+(?:\.[0-9]+)?\s*(?:米|cm|CM)"
)


def _identity_domain(clause: str) -> str:
    """分句所属的身份属性域（发/瞳/身高/体型）；不属于任何域 ⇒ 空串。"""
    value = str(clause or "")
    for domain, nouns in _IDENTITY_DOMAIN_NOUNS:
        if any(noun in value for noun in nouns):
            return domain
    return ""


def _identity_value(clause: str, domain: str) -> str:
    """身份属性的**值词**（发色色词/身高数值）；提取不到 ⇒ 空串（视为无值）。"""
    value = str(clause or "")
    if domain == "身高":
        hit = re.search(r"[0-9一二三四五六七八九十]+(?:\.[0-9]+)?\s*(?:米|cm|CM)", value)
        return hit.group(0) if hit else ""
    hit = _IDENTITY_VALUE_RE.search(value)
    return hit.group(0) if hit else ""


def _identity_conflicts_with_entry(entry_block: str, clause: str) -> bool:
    """表格分句是否与条目块**同身份属性不同值**（＝表格错误更新，剔）。

    同域同值/同域无值/条目没该域 ⇒ False（重复由既有判重剔，无值是补充）。
    """
    domain = _identity_domain(clause)
    if not domain:
        return False
    clause_value = _identity_value(clause, domain)
    if not clause_value:
        return False
    for existing in _appearance_clauses(entry_block):
        if _identity_domain(existing) != domain:
            continue
        existing_value = _identity_value(existing, domain)
        if existing_value and existing_value != clause_value:
            return True
    return False


def _appearance_clause_key(text: str) -> str:
    """分句归一化键：去掉空白与中英标点 ⇒ 只比字面内容（判「完全重复」用）。"""
    return _APPEARANCE_CLAUSE_NORM_RE.sub("", str(text or "")).strip()


def _appearance_label_spans(text: str) -> list[tuple[str, int, int]]:
    """返回 `[(桶名, 内容起, 内容止)]`——桶名＝`【…】`里的标签（如 `外貌`／`身材`／`穿着`）。

    文本没有【】标记 ⇒ **空表**（该块当一个未标桶处理）。
    """
    hits = list(_APPEARANCE_LABEL_RE.finditer(str(text or "")))
    spans: list[tuple[str, int, int]] = []
    for index, hit in enumerate(hits):
        end = hits[index + 1].start() if index + 1 < len(hits) else len(text)
        spans.append((hit.group(1), hit.end(), end))
    return spans


def _table_appearance_facts(tables) -> dict[str, list[tuple[str, str]]]:
    """从通用表读「外貌特征」「穿着打扮」两列 ⇒ `{姓名: [(桶名, 值), ...]}`（零 LLM）。

    只这两列；**不读状态列**（在场状态等另有其路，见 `agent_retrieval._repo_table_absent_actors`）。
    同名列后出现的表覆盖前面的表（与旧实现一致）。
    """
    if isinstance(tables, dict):
        tables = tables.get("tables") or []
    rows_by_actor: dict[str, list[tuple[str, str]]] = {}
    for table in tables or []:
        if not isinstance(table, dict):
            continue
        cols = table.get("columns") or []
        if "姓名" not in cols:
            continue
        name_idx = cols.index("姓名")
        appearance_idx = cols.index("外貌特征") if "外貌特征" in cols else None
        wardrobe_idx = cols.index("穿着打扮") if "穿着打扮" in cols else None
        for row in (table.get("rows") or []):
            if not isinstance(row, list) or len(row) <= name_idx:
                continue
            name = str(row[name_idx]).strip()
            if not name:
                continue
            facts: list[tuple[str, str]] = []
            if appearance_idx is not None and len(row) > appearance_idx:
                value = str(row[appearance_idx]).strip()
                if value and not _is_placeholder_value(value):
                    facts.append(("外貌", value))
            if wardrobe_idx is not None and len(row) > wardrobe_idx:
                value = str(row[wardrobe_idx]).strip()
                if value and not _is_placeholder_value(value):
                    facts.append(("穿着", value))
            if facts:
                rows_by_actor[name] = facts
    return rows_by_actor


def _merge_table_into_block(block: str, facts: list[tuple[str, str]]) -> str:
    """把表格事实并入条目块：**条目在前、表格在后**；归一化后完全重复的分句不重写。

    `facts` ＝ `[(桶名, 分句串), ...]`。桶名已存在 ⇒ 追加进该桶（**最新状态落在最后**，
    与既有「剧情正文／wardrobe 的当前状态优先」同一读法）；桶名不存在 ⇒ 在块尾新起一个桶。
    表格式里带的分句在条目里已逐字（归一化后）出现 ⇒ **整条不写**（不重复、不改写条目原文）。
    ⚠ **单槽位属性（穿着）先做同物筛查**：两侧共享 ≥3 连续字 ⇒ 同一套服装的不同状态 ⇒ 融合；
    **不共享 ⇒ 互斥 ⇒ 表格整体覆盖**（绝不并存两套服装）。
    无任何新增 ⇒ 返回**原串对象**（`is` 相同，调用方据此保留逐字节原样）。
    """
    additions: list[tuple[str, str]] = []
    out = block
    for label, content in facts:
        fresh = [c for c in _appearance_clauses(content) if _appearance_clause_key(c)]
        if not fresh:
            continue
        span = next(
            (item for item in _appearance_label_spans(out) if item[0] == label), None,
        )
        if span is None:
            additions.append((label, "；".join(fresh)))
            continue
        existing_text = out[span[1]:span[2]]
        if label in _APPEARANCE_EXCLUSIVE_LABELS and not _appearance_shared_subject(
            existing_text, content,
        ):
            # ⚠ 单槽位属性（穿着）× 两侧**不同物** ⇒ 互斥：按优先级让表格**覆盖**，
            # 旧的整套丢掉（婚纱／兔女郎装这类不可能同时在身上）。
            # ⚠ 桶内尾随的**换行必须留下**——条目是整卡正文，`【穿着】…\n【绑定世界书】…`，
            # 吞掉换行会把下一个标签粘在穿着内容里（真机实测过）。
            kept_tail = existing_text[len(existing_text.rstrip(" \n\t\r")):]
            out = out[:span[1]] + "；".join(fresh) + kept_tail + out[span[2]:]
            continue
        existing = {
            _appearance_clause_key(clause)
            for clause in _appearance_clauses(existing_text)
        }
        new_clauses = [
            clause for clause in fresh
            if _appearance_clause_key(clause) not in existing
            # 第 116 刀：固定外貌＝条目权威——表格分句与条目块同身份属性不同值
            # ⇒ 表格错误更新，剔（对照整个条目块，不只看本桶）。
            and not _identity_conflicts_with_entry(block, clause)
        ]
        if not new_clauses:
            continue
        body = out[span[1]:span[2]]
        kept = body.rstrip(_APPEARANCE_TRIM)
        trailing = body[len(kept):]
        joiner = "；" if kept and not kept.endswith(("；", "，", ";", ",")) else ""
        out = (
            out[:span[1]] + kept + joiner + "；".join(new_clauses)
            + trailing + out[span[2]:]
        )
    if additions:
        tail = "；".join(f"【{label}】{content}" for label, content in additions)
        base = out.rstrip()
        joiner = "；" if base and not base.endswith(("；", "，", ";", ",")) else ""
        out = (base + joiner + tail) if base else tail
    return out if out != block else block


def _rewrite_actor_block(text: str, name: str, facts: list[tuple[str, str]]) -> str:
    """把 `name` 的段落（行首 `名字：` 起，到下一个段落头为止）与表格事实融合。

    没有该角色的段落 ⇒ 原样返回（调用方再决定要不要新起一行）。
    """
    lines = text.split("\n")
    start = None
    for index, line in enumerate(lines):
        match = _APPEARANCE_HEAD_RE.match(line)
        if match and match.group(1).strip() == name:
            start = index
            break
    if start is None:
        return text
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if _APPEARANCE_HEAD_RE.match(lines[index]):
            end = index
            break
    block = "\n".join(lines[start:end])
    merged = _merge_table_into_block(block, facts)
    if merged is block or merged == block:
        return text
    return "\n".join([*lines[:start], *merged.split("\n"), *lines[end:]])


def actor_appearance_sources(appearance: str, actors: list[str], tables) -> dict[str, str]:
    """逐角色报外观事实来源（零 LLM、确定性）：`entry` / `table` / `merged` / `none`。

    `merged` ＝ 条目段与表格行**都**为该角色贡献了事实（＝第 36 刀融合的生效面）。
    判据是**段落头**（行首 `名字：`）与表格「姓名」列；第 115 刀补**名字吸附**同口径
    （行头/行名是 actor 的唯一超集，如「腓特烈」→「腓特烈大帝」，与
    `supplement_actor_table_appearance` 的行名吸附一致），否则诊断把已生效的
    采集误报成 `none`。供 run_trace／探针做确定性诊断。
    """
    table_names = set(_table_appearance_facts(tables))

    def _table_hit(name: str) -> bool:
        if name in table_names:
            return True
        hits = [row for row in table_names if name in row]
        return len(hits) == 1

    sources: dict[str, str] = {}
    for actor in actors or []:
        name = str(actor).strip()
        if not name:
            continue
        in_entry = False
        for line in str(appearance or "").split("\n"):
            match = _APPEARANCE_HEAD_RE.match(line)
            if not match:
                continue
            head = match.group(1).strip()
            # 精确命中，或超集吸附（「腓特烈」⊂ 行头「腓特烈大帝」；补全方向单向）。
            if head == name or (name in head and len(head) > len(name)):
                in_entry = True
                break
        in_table = _table_hit(name)
        sources[name] = (
            "merged" if in_entry and in_table
            else "entry" if in_entry
            else "table" if in_table
            else "none"
        )
    return sources


def refresh_entry_appearance(scene_spec, actors, *, output_dir: str, repo_id: str) -> None:
    """编译前强制重取条目权威外貌（第 143 刀续 · 2026-11-22）。

    重试链的 sceneSpec 是**烤进 retryArgs 的旧值**——其 appearance 可能是表格旧 digest
    （黑色长发），条目权威（暗黄色长发）从未进过编译。此函数按 actor **现取**
    条目【外貌】段（repo_visual_profiles 按角色名查询），重建 appearance：
    `名字：【外貌】{条目权威段}；【穿着】{原穿着}`——基础外貌=条目权威；
    服装状态保留原值（剧情+表格）。就地改 scene_spec；条目取不到 ⇒ 不动（零回归）。"""
    old = str(scene_spec.get("appearance") or "")
    lines = old.split("\n") if old.strip() else []
    changed = False
    for actor in actors or []:
        name = str(actor).strip()
        if not name:
            continue
        try:
            from app.services import worldbook_store
            fetched = worldbook_store.repo_visual_profiles(output_dir, repo_id, name)
        except Exception:  # noqa: BLE001 [EXC-保留] 权威重取失败保留旧 appearance
            continue
        if not fetched.strip():
            continue
        entry_line = ""
        for line in fetched.split("\n"):
            if "【外貌】" in line:
                entry_line = line.strip()
                break
        if not entry_line:
            continue
        base_m = re.search(r"【外貌】([^【]{0,400})", entry_line)
        if not base_m:
            continue
        base = base_m.group(1).strip().replace("{{user}}", "主角")
        wear = ""
        for line in lines:
            hm = re.match(r"^\s*([^\s：:]+)\s*[：:]", line)
            if hm and _same_actor_name(hm.group(1).strip(), name):
                wm = re.search(r"【穿着】([^【]{0,200})", line)
                if wm:
                    wear = wm.group(1).strip()
        rebuilt = f"{name}：【外貌】{base}" + (f"；【穿着】{wear}" if wear else "")
        replaced = False
        for i, line in enumerate(lines):
            hm = re.match(r"^\s*([^\s：:]+)\s*[：:]", line)
            if hm and _same_actor_name(hm.group(1).strip(), name):
                lines[i] = rebuilt
                replaced = True
                break
        if not replaced:
            lines.append(rebuilt)
        changed = True
    if changed:
        scene_spec["appearance"] = "\n".join(lines)


def supplement_entry_base_appearance(
    appearance: str, actors: list[str], *, output_dir: str, repo_id: str, tables,
):
    """条目【外貌】段兜底补取 + 基础外貌权威裁决（第 143 刀 · 2026-11-22 用户定案）。

    用户口径：**外貌基础信息（发色/发型/眼睛颜色/身材）取条目**；服装状态取剧情和表格。
    实锤断链：正文轮的视觉锚（`ctx["_illustration_visual_profiles"]`）可能为空
    （query 未命中/预算被吃/时机），分镜组装时条目层空手 ⇒ `appearance_sources=table`
    ⇒ 表格旧值（黑色长发）顶掉条目权威值（暗黄色长发）⇒ 外貌丢失 10+ 次。

    ① 对每个 actor：现有 appearance 里没有其（含超集名）带【外貌】的段落头
       ⇒ 按 actor 名查 `repo_visual_profiles` 补取条目【外貌】段追加
       （实测「腓特烈」查询稳定命中「腓特烈大帝」条目 197 字符权威外貌段）。
    ② 条目【外貌】在场 ⇒ 该 actor 行的表格「外貌特征」贡献剔除（基础外貌=条目权威，
       表格旧值黑长发 vs 条目暗黄长发的冲突不再进编译）；「穿着打扮」列照旧
       （服装状态=剧情+表格）。返回 (appearance, tables)——tables 为剔除后的副本。
    ⚠ 取数失败/条目缺失 ⇒ 原样返回（表格兜底照旧，宁缺勿编不变）。"""
    if not actors:
        return (appearance or "").strip(), tables
    entry_covered: list[str] = []
    heads: set[str] = set()
    for line in (appearance or "").split("\n"):
        match = _APPEARANCE_HEAD_RE.match(line)
        if match:
            heads.add(match.group(1).strip())
    missing: list[str] = []
    for actor in actors:
        name = str(actor).strip()
        if not name:
            continue
        if any(_same_actor_name(head, name) for head in heads):
            entry_covered.append(name)
            continue
        missing.append(name)
    added: list[str] = []
    if missing:
        try:
            from app.services import worldbook_store
            for name in missing:
                fetched = worldbook_store.repo_visual_profiles(
                    output_dir, repo_id, name)
                if fetched.strip():
                    added.append(fetched)
        except Exception:  # noqa: BLE001 [EXC-保留] 条目兜底失败不阻断（表格兜底照旧）
            return (appearance or "").strip(), tables
    if not added:
        return (appearance or "").strip(), tables
    merged = ((appearance or "").rstrip() + "\n" + "\n".join(added)).strip()
    # ② 基础外貌权威裁决：条目【外貌】在场 ⇒ 表格「外貌特征」列对该 actor 剔除。
    covered_names = list(entry_covered)
    for fetched_block in added:
        for line in fetched_block.split("\n"):
            match = _APPEARANCE_HEAD_RE.match(line)
            if match:
                covered_names.append(match.group(1).strip())
    stripped_tables = _strip_table_base_appearance(tables, covered_names)
    return merged, stripped_tables


def _strip_table_base_appearance(tables, covered_names: list[str]):
    """表格副本：条目已覆盖 actor 的「外貌特征」单元清空（穿着打扮列保留）。

    深拷贝受影响的表，不改调用方原结构；无「外貌特征」列的表原样返回。"""
    if not covered_names:
        return tables
    raw_tables = tables.get("tables") if isinstance(tables, dict) else tables
    if not isinstance(raw_tables, list):
        return tables
    out_tables = []
    changed = False
    for table in raw_tables:
        if not isinstance(table, dict):
            out_tables.append(table)
            continue
        columns = table.get("columns") or []
        col_names = [c.get("name") if isinstance(c, dict) else c for c in columns]
        if "外貌特征" not in col_names or "姓名" not in col_names:
            out_tables.append(table)
            continue
        name_idx = col_names.index("姓名")
        app_idx = col_names.index("外貌特征")
        new_rows = []
        hit = False
        for row in table.get("rows") or []:
            cells = row.get("cells") if isinstance(row, dict) else row
            if not isinstance(cells, list) or name_idx >= len(cells):
                new_rows.append(row)
                continue
            row_name = str(cells[name_idx] or "").strip()
            if not any(_same_actor_name(row_name, n) or _same_actor_name(n, row_name)
                       for n in covered_names):
                new_rows.append(row)
                continue
            hit = True
            new_cells = list(cells)
            new_cells[app_idx] = ""
            new_rows.append({**row, "cells": new_cells} if isinstance(row, dict) else new_cells)
        if hit:
            changed = True
            out_tables.append({**table, "rows": new_rows})
        else:
            out_tables.append(table)
    if not changed:
        return tables
    if isinstance(tables, dict):
        return {**tables, "tables": out_tables}
    return out_tables


def supplement_actor_table_appearance(
    appearance: str, actors: list[str], tables,
) -> str:
    """把通用表的「外貌特征／穿着打扮」与既有外观资料**融合**（第 36 刀）。

    用户 2026-09-21 定案：**剧情表现 > 表格补充 > 角色条目**。原先只在「条目没点名该角色」
    时补表格（实为「条目 > 表格」，与口径相反）；现在**两边都有也融合**：
    ① 条目有该角色段 ⇒ 表格分句**并入同一属性桶**（条目在前、表格在后；完全重复的不重写）；
    ② 条目没有、只有表格 ⇒ 仍按旧形态**新起一行** `名字：【外貌】…；【穿着】…`；
    ③ 没表 / 表里没这个角色 / 主体为空 ⇒ **原样返回**（零回归）。

    2026-08-31 实锤的另一半原因仍在：星织恋↔角色卡·绮柔 条目名失配 ⇒ 条目整段缺粮，
    靠表格兜底。只读该两列，不做任何 LLM 判定。
    """
    if not actors:
        return appearance or ""
    rows_by_actor = _table_appearance_facts(tables)
    if not rows_by_actor:
        return (appearance or "").strip()

    def _resolve_row(actor: str):
        """表格行名字吸附：精确命中先行；否则唯一子串命中吸附为全名。

        与 `filter_anchor_subjects` 的名字吸附同口径（只补全方向：actor ⊂ 行名，
        如状态稿的「腓特烈」吸到重要角色表「腓特烈大帝」行）；命中多于一个（歧义）
        ⇒ 不猜，返回空。第 115 刀前精确不中即放弃 ⇒ 采集对简称/状态稿名静默失灵。
        """
        if actor in rows_by_actor:
            return actor
        hits = [row for row in rows_by_actor if actor in row]
        return hits[0] if len(hits) == 1 else ""

    out = (appearance or "").strip()
    for actor in actors:
        name = str(actor).strip()
        if not name:
            continue
        row_name = _resolve_row(name)
        facts = rows_by_actor.get(row_name) if row_name else None
        if not facts:
            continue
        # 第 138 刀：名字吸附命中行名后，块重写与「已点名」判定都用**行名**——
        # 传短名会让 `_rewrite_actor_block` 的块头精确匹配落空 ⇒ 条目段在场时
        # 表格静默不融合（第 116 刀条目权威对子串名角色整体失效）。
        merged = _rewrite_actor_block(out, row_name, facts)
        if merged != out:
            out = merged
            continue
        if row_name not in out:  # 条目没这个角色 ⇒ 新起一行（旧形态，逐字节不变）
            facts_text = "；".join(f"【{label}】{content}" for label, content in facts)
            out = (out + "\n" if out else "") + name + "：" + facts_text
    return out


# ── 主人公性别（零 LLM，2026-09-20）───────────────────────────────────────────
# 本模块只负责**两件不碰条目正文的事**：① 通用表「性别」列读取（`gender_from_tables`）；
# ② 把到手性别作为画面事实注入外观段（`supplement_protagonist_gender`）。
# ⚠ 条目正文的性别**文本解析器**（`gender_from_text`）属主是 `worldbook_store`：
# importlinter `roleplay-agency-stack` 里本模块与 `character_state` 同层，而链路
# `character_state → repo_meta → character_store → worldbook_store` 又必须经过
# worldbook_store —— 它一旦反向 import 本模块即成同层依赖违规（2026-09-20 lint-imports 实测
# BROKEN）。故解析器随条目正文属主下沉，本模块不再持有它。
GENDER_FEMALE = "女"
GENDER_MALE = "男"


def gender_from_tables(tables, name: str) -> str:
    """从通用表（主角信息表 / 重要角色表 / 角色状态表）的「性别」列取某人性别（零 LLM）。

    只在世界书条目解析不到时作兜底（调用方定序）。取不到（无表 / 无该列 / 无该行 / 空值）⇒ `""`。
    只做**规范化**（含「女」⇒女、含「男」⇒男），不改写原值语义。
    """
    target = str(name or "").strip()
    if not target:
        return ""
    if isinstance(tables, dict):
        tables = tables.get("tables") or []
    for table in tables or []:
        if not isinstance(table, dict):
            continue
        cols = table.get("columns") or []
        if "姓名" not in cols or "性别" not in cols:
            continue
        name_idx = cols.index("姓名")
        gender_idx = cols.index("性别")
        for row in (table.get("rows") or []):
            if not isinstance(row, list) or len(row) <= max(name_idx, gender_idx):
                continue
            if str(row[name_idx]).strip() != target:
                continue
            raw = str(row[gender_idx]).strip()
            if "女" in raw:
                return GENDER_FEMALE
            if "男" in raw:
                return GENDER_MALE
            if raw:
                return raw
    return ""


def supplement_protagonist_gender(
    appearance: str, actors: list[str], protagonist: str, gender: str,
    *, viewpoint: str = "",
) -> str:
    """把**主人公性别**作为画面事实补进外观段（零 LLM，纯函数）。

    用户 2026-09-20 定案：只对主人公生效，且只作事实注入（不机械拼硬标签）。
    四重短路保证「取不到 ⇒ 逐字节不动」：
    ① `gender` 为空 ⇒ 原样返回（宁缺勿猜）；
    ② `viewpoint == "first_person"` ⇒ 原样返回（**第 37 刀**：第一人称下主人公＝镜头本身、
       不占画面 ⇒ 把他的性别当画面事实注入，会让模型在 `2girls` 之外多写 `1boy`）；
    ③ 主人公不在本帧主体里（未入画）⇒ 原样返回；
    ④ 外观段已含 `【性别】X` ⇒ 原样返回（幂等）。
    主人公已在外观段里 ⇒ 在**它那一行**追加；否则另起一行 `名字：【性别】X`。
    ⚠ 缺省 `viewpoint=""` ⇒ 逐字节等于旧行为（老调用方零回归）。
    """
    name = str(protagonist or "").strip()
    value = str(gender or "").strip()
    out = (appearance or "").strip()
    if not name or not value:
        return appearance or ""
    if str(viewpoint or "").strip() == "first_person":
        return appearance or ""
    if name not in [str(actor).strip() for actor in (actors or [])]:
        return appearance or ""
    fact = f"【性别】{value}"
    if fact in out:
        return appearance or ""
    lines = out.splitlines()
    for index, line in enumerate(lines):
        if name in line:
            lines[index] = f"{line.rstrip()}；{fact}"
            return "\n".join(lines)
    return (out + "\n" if out else "") + f"{name}：{fact}"



Renderer = Callable[[SceneRequest], str]  # 吃 SceneRequest，返回图片地址（url 或 data URI）
_RENDERERS: dict[str, Renderer] = {}


def register_renderer(fmt: str, fn: Renderer) -> None:
    """注册一个渲染器。新增图像格式 = 在这里登记一项，不改触发/组装逻辑。"""
    _RENDERERS[fmt] = fn


def get_renderer(fmt: str) -> Renderer | None:
    """取渲染器；未注册返回 None（调用方决定降级或跳过出图）。"""
    return _RENDERERS.get(fmt)


def available_formats() -> list[str]:
    """已注册的渲染格式（供前端选择/前端能力探测）。"""
    return sorted(_RENDERERS)
