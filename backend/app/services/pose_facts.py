"""pose_facts：一帧之内「承重 / 朝向 / 双手在哪」的结构化画面事实（单一属主）。

2026-11-23 用户定案（第 149 刀，A 方案）。真机缺陷：同一件事（手在哪）有三个属主、
三套坐标系——正文（中文叙事、角色相对坐标）、判据（中文分句）、图片编译（英文名词
短语），中间没有结构化层、也没有仲裁者。正文写「两只手撑到地上」，姿势合同写
「双手放在臀部上」，两句同时进 prompt 且原文在前 ⇒ 模型按叙事先验选手撑地，下一拍
「从背后掰开丝袜」必然断裂。

判定 LLM 直接输出画面坐标的 pose_facts（contract 见 `scene_illustration`），下游只消费
这一个事实源；本模块是唯一的翻译层，消费面：
  · 出处闸：`sourced_only` 在判据归一化处丢弃**本帧文本无线索**的 `hands`（第 156 刀），
    词表 `HAND_CUE_RE` 与体检层 `shot_audit` 共用同一份（单一属主）；
  · 图片编译：`hard_fact_groups` 翻成带方位的英文硬事实（narrative/protected 与字段账本）；
  · 成稿收口：`strip_conflicts` 剔掉与事实冲突的机位/支撑短语（`pose_finalize`）；
  · 正文仲裁：`arbitrate_text` 把与事实矛盾的中文分句改写掉，不让原文原样进 prompt；
  · 视频链：`narrator_limb_facts` 把叙事者的手并入 narrator_limbs 同一通道。

schema（所有键可选；非法/未知值丢弃，宁缺勿猜）：
  {"support": "knees|lying|standing|sitting",
   "facing": "away_from_viewer|toward_viewer|side_view",
   "hands": [{"owner": "subject|narrator",
              "relation": "behind_body|on_floor|in_front|at_side|holding",
              "target": "own_buttocks|own_stockings|own_thighs|partner|floor",
              "action": "supporting|tearing|gripping|touching|reaching"}]}
"""
from __future__ import annotations

import re
from collections.abc import Mapping

SUPPORTS: tuple[str, ...] = ("knees", "lying", "standing", "sitting")
FACINGS: tuple[str, ...] = ("away_from_viewer", "toward_viewer", "side_view")
OWNERS: tuple[str, ...] = ("subject", "narrator")
RELATIONS: tuple[str, ...] = (
    "behind_body", "on_floor", "in_front", "at_side", "holding",
)
TARGETS: tuple[str, ...] = (
    "own_buttocks", "own_stockings", "own_thighs", "partner", "floor",
)
ACTIONS: tuple[str, ...] = (
    "supporting", "tearing", "gripping", "touching", "reaching",
)

# 判据是中文模型：合同要求英文枚举，但实际会写同义英文或偶发中文。只收**近义闭集**，
# 不做模糊匹配——未知值一律丢弃（宁缺勿猜），避免把「跪在床边」猜成别的承重。
_SUPPORT_SYNONYMS = {
    "kneel": "knees", "kneeling": "knees", "on_knees": "knees",
    "all_fours": "knees", "hands_and_knees": "knees", "跪": "knees", "跪着": "knees",
    "lie": "lying", "lying_down": "lying", "prone": "lying", "supine": "lying",
    "躺": "lying", "躺着": "lying", "趴": "lying",
    "stand": "standing", "standing_up": "standing", "站": "standing", "站着": "standing",
    "sit": "sitting", "seated": "sitting", "坐": "sitting", "坐着": "sitting",
}
_FACING_SYNONYMS = {
    "away": "away_from_viewer", "facing_away": "away_from_viewer",
    "back_to_viewer": "away_from_viewer", "back_toward_viewer": "away_from_viewer",
    "back_towards_viewer": "away_from_viewer", "away_from_camera": "away_from_viewer",
    "背对": "away_from_viewer", "背对着镜头": "away_from_viewer",
    "toward": "toward_viewer", "towards": "toward_viewer",
    "facing_viewer": "toward_viewer", "toward_camera": "toward_viewer",
    "facing_camera": "toward_viewer", "front": "toward_viewer",
    "面向": "toward_viewer", "面朝镜头": "toward_viewer",
    "side": "side_view", "profile": "side_view", "sideways": "side_view",
    "侧面": "side_view",
}
_RELATION_SYNONYMS = {
    "behind": "behind_body", "behind_back": "behind_body",
    "behind_her": "behind_body", "背后": "behind_body", "身后": "behind_body",
    "floor": "on_floor", "on_the_floor": "on_floor", "ground": "on_floor",
    "on_the_ground": "on_floor", "撑地": "on_floor", "在地面": "on_floor",
    "front": "in_front", "in_front_of_body": "in_front", "身前": "in_front",
    "at_sides": "at_side", "side": "at_side", "身侧": "at_side",
    "hold": "holding", "holds": "holding", "holding_onto": "holding",
}
_TARGET_SYNONYMS = {
    "buttocks": "own_buttocks", "own_butt": "own_buttocks", "ass": "own_buttocks",
    "hips": "own_buttocks", "臀部": "own_buttocks",
    "stockings": "own_stockings", "tights": "own_stockings", "丝袜": "own_stockings",
    "thighs": "own_thighs", "大腿": "own_thighs",
    "partner_body": "partner", "partner's_body": "partner", "对方": "partner",
    "ground": "floor", "the_floor": "floor", "地面": "floor",
}
_ACTION_SYNONYMS = {
    "support": "supporting", "bracing": "supporting", "撑": "supporting",
    "tear": "tearing", "ripping": "tearing", "撕": "tearing",
    "grip": "gripping", "grabbing": "gripping", "抓": "gripping",
    "touch": "touching", "抚摸": "touching",
    "reach": "reaching", "伸出": "reaching",
}


def _canonical(value: object, allowed: tuple[str, ...],
               synonyms: Mapping[str, str]) -> str:
    text = re.sub(r"[\s\-]+", "_", str(value or "").strip().lower())
    if not text:
        return ""
    if text in synonyms:
        return synonyms[text]
    return text if text in allowed else ""


def normalize(value: object) -> dict:
    """把判据/上游给的值收敛成规范枚举；非法/未知 ⇒ 丢弃；空 ⇒ `{}`。

    幂等：`normalize(normalize(x)) == normalize(x)`。下游只认本函数产出的形状，
    不再各自猜同义词（一条口径一个属主）。
    """
    if not isinstance(value, Mapping):
        return {}
    out: dict = {}
    support = _canonical(value.get("support"), SUPPORTS, _SUPPORT_SYNONYMS)
    if support:
        out["support"] = support
    facing = _canonical(value.get("facing"), FACINGS, _FACING_SYNONYMS)
    if facing:
        out["facing"] = facing
    raw_hands = value.get("hands")
    hands: list[dict] = []
    seen: set[tuple[str, str, str, str]] = set()
    if isinstance(raw_hands, list):
        for item in raw_hands[:4]:
            if not isinstance(item, Mapping):
                continue
            owner = _canonical(item.get("owner"), OWNERS, {}) or "subject"
            relation = _canonical(item.get("relation"), RELATIONS, _RELATION_SYNONYMS)
            target = _canonical(item.get("target"), TARGETS, _TARGET_SYNONYMS)
            action = _canonical(item.get("action"), ACTIONS, _ACTION_SYNONYMS)
            if not (relation or target or action):
                continue
            key = (owner, relation, target, action)
            if key in seen:
                continue
            seen.add(key)
            entry = {"owner": owner}
            if relation:
                entry["relation"] = relation
            if target:
                entry["target"] = target
            if action:
                entry["action"] = action
            hands.append(entry)
    if hands:
        out["hands"] = hands
    return out


def subject_hands(facts: object) -> list[dict]:
    data = normalize(facts)
    return [dict(item) for item in data.get("hands") or []
            if item.get("owner") != "narrator"]


def narrator_hands(facts: object) -> list[dict]:
    data = normalize(facts)
    return [dict(item) for item in data.get("hands") or []
            if item.get("owner") == "narrator"]


# ── 出处闸：判据会不会凭空补「手」（第 156 刀 · T1）───────────────────────────
# 真机 #07：正文「她转过去，双膝跪地，上身趴下去，脸贴在床单上，屁股翘得高高的」
# **一个字没提手**，判据却输出 `hands=[{relation: in_front, action: supporting}]`
# ⇒ 英文硬事实写成 `both hands in front of her body`，成图手在身前，并被视频契约
# 「首帧逐字复现图片1」定格成时间起点。第 155 刀只在体检层剔除（`POSE_FACT_UNSOURCED`），
# 判据的幻觉仍会进图片层；本条把同一个闸下沉到判据归一化处（治本）。
#
# ⚠ 词表**只在这里维护**（判据层与体检层共用同一份）：宁可多收词、少丢真实手部事实。
#   必须覆盖**手部动词**（拿/提/扣/推/拉…）——否则「我把项圈拿起来，绕到她颈后扣上」
#   这种明显用手、却没写「手」字的句子会被误判无出处（真机 #06）。
HAND_CUE_RE = re.compile(
    r"手|指|掌|腕|臂|撑|扶|抓|握|按|抱|搂|掰|撕|"
    r"拿|提|戴|扣|推|拉|套|摸|碰|拍|打|解|系|掀|递|接|端|举|挥|捞|扯|拽"
)


def hands_sourced(facts: object, text: str) -> bool:
    """`hands` 有没有**本帧文本出处**；没有 hands ⇒ `True`（无事实＝无需出处）。

    只回答「这段文本里有没有任何手的线索」，**不判断手是谁的、在哪**——那属于
    `relation`/`target` 的校准（T2）。⚠ 词表故意宽：`裙撑`/`撑开` 这类非手部动作
    会被判成「有出处」而保留一条幻觉，这是刻意取舍（误丢真实手部事实代价更高）。
    """
    data = normalize(facts)
    if not data.get("hands"):
        return True
    return bool(HAND_CUE_RE.search(str(text or "")))


def sourced_only(facts: object, text: str) -> dict:
    """出处闸：本帧文本没有任何手部线索 ⇒ 丢弃**全部** `hands`。

    `support`/`facing` 一律保留——承重与朝向常有明确画面依据（「双膝跪地」「背对镜头」），
    只有手最容易凭空补出来。丢弃后结果若为 `{}`，与「判据没给」逐字节等价（下游零回归）。
    """
    data = normalize(facts)
    if hands_sourced(data, text):
        return data
    return {key: value for key, value in data.items() if key != "hands"}


# ── target↔relation 兼容表：只统计，不改输出（第 158 刀 · 原 T2-3 降级为观测）───
# 翻译层（`_subject_hand_phrase`）与收口层（`conflict_patterns`）都已做到「target 优先」
# ⇒ 冲突**再也不会改变成稿文字**，兼容表已没有兜底价值。但「判据把 relation 判错」的
# 真实比例仍值得看（它决定 T3 要不要把体检升成硬闸）⇒ 只在归一化收口记一条观测：
# 不建第三张表、不改任何输出。
_TARGET_RELATIONS: dict[str, frozenset[str]] = {
    "floor": frozenset({"on_floor"}),
    "own_buttocks": frozenset({"behind_body"}),
}
# 三档语义（2026-11-23 用户定案）：**统计口径必须能直接拿去论证「要不要升硬闸」**，
# 所以不能把「代码故意放过的组合」也标成冲突——否则算出「判据判错率」时混进已知代价，
# 比例偏高会把 T3 的决策带偏。
#   · tolerated＝与合同字面冲突，但代码**明确允许**（整句剔除代价更高：同一个句子里
#     可能还有正确的 `gripping the sheet`）⇒ 已知代价，不是缺陷；
#   · hard＝真冲突且**已被代码纠正**（翻译层按 target 走、收口层剔掉错描述）；
#   · soft＝可疑但无法机械判定（见 `_SOFT_RELATION_PAIRS`）。
_TOLERATED_TARGETS = frozenset({"floor"})
# 软观测（**不硬判**）：手明确在对方身上、却写在「自己身体后方」。真机 #09「坐着被抱起」
# 判成 `partner/behind_body`——只有「对方恰在她背后」时才成立，正文没写就大概率是判错，
# 但也可能真（从背后环抱），所以只记不改。
_SOFT_RELATION_PAIRS = frozenset({("partner", "behind_body")})


def relation_conflicts(facts: object) -> list[dict]:
    """`target` 与 `relation` 不自洽的手部条目（**只统计，不改事实**）。

    返回 `[{"pair": "floor/in_front", "action": "gripping", "kind": "tolerated"}]`。
    `kind` 三档见模块内注释：**只有 `hard` 的比率**可以用来论证「把体检升成硬闸」，
    `tolerated` 是已知代价、`soft` 是待观察——三者混在一起算会得出偏高的假比例。
    """
    out: list[dict] = []
    for hand in subject_hands(facts):
        target = str(hand.get("target") or "")
        relation = str(hand.get("relation") or "")
        if not target or not relation:
            continue
        allowed = _TARGET_RELATIONS.get(target)
        if allowed is not None and relation not in allowed:
            kind = "tolerated" if target in _TOLERATED_TARGETS else "hard"
        elif (target, relation) in _SOFT_RELATION_PAIRS:
            kind = "soft"
        else:
            continue
        out.append({
            "pair": f"{target}/{relation}",
            "action": str(hand.get("action") or ""),
            "kind": kind,
        })
    return out


_SUPPORT_PHRASES = {
    "knees": "kneeling",
    "lying": "lying down",
    "standing": "standing",
    "sitting": "sitting",
}
_FACING_PHRASES = {
    "away_from_viewer": "her back toward the viewer",
    "toward_viewer": "facing the viewer",
    "side_view": "seen from the side",
}


# 第 157 刀（T2-1）：`target=floor` 的英文事实按 `action` 分流。`target` 说的是**手接触
# 什么**（这个画面里可靠），`relation` 说的是**手相对身体在哪**（判据常判错）——
# 真机 #08「手指抓进床单里」判据给 `target=floor` + `relation=in_front`，旧翻译让 relation
# 先说话 ⇒ `both hands in front of her body`，成图手在身前。**地板就是地板**：target 一旦
# 指明接触面，就不再让 relation 改写方向。
_FLOOR_HAND_PHRASES = {
    "tearing": "both hands tearing at the bedding",
    "gripping": "both hands gripping the sheet",
    "reaching": "both hands reaching down to the floor",
}
_FLOOR_HAND_PHRASE = "both hands pressed to the floor"


def _subject_hand_phrase(hand: Mapping[str, str]) -> str:
    relation = str(hand.get("relation") or "")
    target = str(hand.get("target") or "")
    action = str(hand.get("action") or "")
    if action == "tearing" and target == "own_stockings":
        return ("both hands behind her, tearing her stockings"
                if relation == "behind_body" else "both hands tearing her stockings")
    if target == "own_buttocks":
        return ("both hands behind her on her own buttocks"
                if relation == "behind_body" else "both hands on her own buttocks")
    if target == "own_stockings":
        return ("both hands behind her on her own stockings"
                if relation == "behind_body" else "both hands on her own stockings")
    if target == "own_thighs":
        return ("both hands behind her on her own thighs"
                if relation == "behind_body" else "both hands on her own thighs")
    # 第 157 刀：`target` 分支全部**排在 relation 之前**（五个枚举值都有了归属），
    # 于是 `relation` 只在没有 `target` 时才说话 —— 判据把 relation 判错也改不了画面事实。
    if target == "floor":
        return _FLOOR_HAND_PHRASES.get(action, _FLOOR_HAND_PHRASE)
    if target == "partner":
        return ("both hands reaching for the partner"
                if action == "reaching" else "both hands on the partner")
    if relation == "on_floor":
        return "both hands on the floor"
    if relation == "in_front":
        return "both hands in front of her body"
    if relation == "at_side":
        return "hands at her sides"
    if relation == "behind_body":
        return "both hands behind her body"
    return ""


def hard_fact_groups(facts: object) -> tuple[list[str], list[str]]:
    """(视觉/状态事实, 动作事实) 的英文硬事实短语。

    动作槽只收**施动部位先行**的短语（`both hands …`）——与字段账本的
    `_ACTION_FACT_LEAD_RE` 同形，补全时才会落进 tags 行而不是 `depicted with` 名词槽。
    叙事者的手不进图片账本（走 `narrator_limb_facts` 的视频通道）。
    """
    data = normalize(facts)
    visual: list[str] = []
    actions: list[str] = []
    support = str(data.get("support") or "")
    if support in _SUPPORT_PHRASES:
        visual.append(_SUPPORT_PHRASES[support])
    facing = str(data.get("facing") or "")
    if facing in _FACING_PHRASES:
        visual.append(_FACING_PHRASES[facing])
    for hand in subject_hands(data):
        phrase = _subject_hand_phrase(hand)
        if phrase and phrase not in actions:
            actions.append(phrase)
    return visual, actions


_POSE_FRAME_LEAD = "This frame's fixed pose facts: "


def hard_fact_sentence(facts: object) -> str:
    """narrative/protected 的英文硬事实句；无事实 ⇒ 空串（零回归）。"""
    visual, actions = hard_fact_groups(facts)
    parts = [*visual, *actions]
    if not parts:
        return ""
    return _POSE_FRAME_LEAD + "; ".join(dict.fromkeys(parts)) + "."


def narrator_limb_facts(facts: object) -> list[str]:
    """叙事者（镜头角色）入画的肢体事实；供视频 `narrator_limbs` 通道消费。

    措辞与图片侧第 65 刀的 `lower frame edge` 限定同源 ⇒ `frame_limb_facts` / `_pov_limb_phrase`
    能按既有规则识别方向，不另造一套「画框边缘」写法。
    """
    out: list[str] = []
    verb_map = {
        "tearing": "tearing",
        "gripping": "gripping",
        "touching": "touching",
        "reaching": "reaching",
        "supporting": "bracing",
    }
    obj_map = {
        "own_buttocks": " her buttocks",
        "own_stockings": " her stockings",
        "own_thighs": " her thighs",
        "partner": " her",
        "floor": " the floor",
    }
    place_map = {
        "behind_body": " from behind",
        "in_front": " from the front",
        "at_side": " at her side",
    }
    for hand in narrator_hands(facts):
        verb = verb_map.get(str(hand.get("action") or ""), "reaching")
        obj = obj_map.get(str(hand.get("target") or ""), " her")
        place = place_map.get(str(hand.get("relation") or ""), "")
        phrase = f"a pair of hands entering from the lower frame edge, {verb}{obj}{place}"
        if phrase not in out:
            out.append(phrase)
    return out


# ── 成稿收口：剔掉与 pose_facts 冲突的英文机位/支撑短语 ──────────────────────
_FACING_AWAY_CONFLICTS: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.I) for p in (
    r"\bfacing (?:the )?(?:viewer|camera)\b",
    r"\bfront(?:al)? view\b",
    r"\bviewed from (?:the )?front\b",
    r"\bfrom the front\b",
    r"\bface-on\b",
))
_FACING_TOWARD_CONFLICTS: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.I) for p in (
    r"\b(?:her|his|the subject's) back (?:toward|to|towards) the (?:viewer|camera)\b",
    r"\bfrom behind\b",
    r"\bback view\b",
    r"\brear view\b",
    r"\bseen from behind\b",
))
_HANDS_OFF_FLOOR_CONFLICTS: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.I) for p in (
    r"\bhands? and knees\b",
    r"\bon all fours\b",
    r"\bboth (?:palms?|hands?) (?:pressed |planted |flat )?on the (?:floor|ground|bed)\b",
    r"\b(?:palms?|hands?) (?:pressed |planted |flat )?on the (?:floor|ground)\b",
    r"\bpropped (?:up )?on (?:her|his) (?:hands|palms)\b",
    r"\bhands supporting (?:her|his) (?:own )?weight\b",
))
_HANDS_BEHIND_CONFLICTS: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.I) for p in (
    r"\bhands? (?:placed |tucked |clasped |folded )?behind (?:her|his) (?:back|body)\b",
))
_HANDS_IN_FRONT_CONFLICTS: tuple[re.Pattern[str], ...] = tuple(re.compile(p, re.I) for p in (
    r"\bhands? (?:placed |resting )?in front of (?:her|his) body\b",
    r"\bhands? (?:placed )?in front\b",
))


def conflict_patterns(facts: object) -> list[re.Pattern[str]]:
    """本帧需要从英文成稿里剔掉的短语模式；无事实/无矛盾方向 ⇒ 空表。

    第 158 刀（T2-4）：**收口层与翻译层同序——`target` 先说话**。旧实现只看
    `relation`，于是 `target=floor` 的帧（#08 抓床单）会把模型写对的 `on all fours`／
    `both palms on the floor` 剔掉——**翻译出错误英文**和**删掉正确英文**是同一个病的两半。
    判据矩阵（`target` 列 × 三类短语）：

    | target | 贴地表述 | 手在身前 | 手在身后 |
    |---|---|---|---|
    | `floor` | 保留（手就在支撑面） | 剔 | 剔 |
    | `own_buttocks` | 剔 | 剔（臀在身后，身前必错） | 保留 |
    | `own_stockings`／`own_thighs` | 剔 | 看 `relation` | 看 `relation` |
    | `partner` | 剔 | 保留（伸手接触对方是常态） | 剔 |
    | 无 target | 看 `relation`（旧行为） | 看 `relation` | 看 `relation` |

    ⚠ 没有任何手部事实（`hands` 为空）⇒ **一条手部模式都不加**：无事实时剔任何短语都是猜。
    """
    data = normalize(facts)
    patterns: list[re.Pattern[str]] = []
    facing = str(data.get("facing") or "")
    if facing == "away_from_viewer":
        patterns.extend(_FACING_AWAY_CONFLICTS)
    elif facing == "toward_viewer":
        patterns.extend(_FACING_TOWARD_CONFLICTS)
    hands = subject_hands(data)
    relations = {str(hand.get("relation") or "") for hand in hands} - {""}
    targets = {str(hand.get("target") or "") for hand in hands} - {""}
    if relations or targets:
        # 贴地：`target=floor` 或任一 `relation=on_floor` ⇒ 手就在支撑面上，表述是事实。
        # ⚠ `_HANDS_OFF_FLOOR_CONFLICTS` 里含 `\bon all fours\b`／`\bhands? and knees\b`
        #   ——那是整体姿势而非手部方向，`target=floor` 时完全正当（本次要保住的头号样本）。
        if "floor" not in targets and "on_floor" not in relations:
            patterns.extend(_HANDS_OFF_FLOOR_CONFLICTS)
        # 手在身前/身后：`own_buttocks` 本身就在身体后方，`partner` 则在身体前方。
        if "behind_body" in relations or "own_buttocks" in targets:
            patterns.extend(_HANDS_IN_FRONT_CONFLICTS)
        else:
            patterns.extend(_HANDS_BEHIND_CONFLICTS)
    return patterns


def _drop_conflicting_tags(line: str, patterns: list[re.Pattern[str]]) -> str:
    tags = [tag.strip() for tag in line.split(",")]
    kept = [
        tag for tag in tags
        if tag and not any(pattern.search(tag) for pattern in patterns)
    ]
    if len(kept) == len([tag for tag in tags if tag]):
        return line
    return ", ".join(kept)


def _drop_conflicting_sentences(line: str, patterns: list[re.Pattern[str]]) -> str:
    """散文行按**整句**剔（不做短语删除）：短语级删除会留下
    `She is with.` 这类残句；整句删掉后缺的事实由字段账本补回。
    """
    parts = re.split(r"(?<=[.!?。！？])\s*", line)
    kept = [
        part for part in parts
        if part and not any(pattern.search(part) for pattern in patterns)
    ]
    return "".join(kept).strip()


def _visible_chars(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def strip_conflicts(text: str, facts: object) -> str:
    """从**已成稿的英文提示词**里剔掉与 pose_facts 冲突的短语（空/JSON/第三人称不清）。

    - JSON 结构由各 profile 的域守卫负责（与 `pov_finalize` 同口径），这里一律不动；
    - 首行是 tag 行（≥3 个逗号且无句号）⇒ 按 tag 整条剔；其余行按**整句**剔
      （短语级删除会留下 `She is with.` 这类残句）；
    - **残稿保护**：整行/整稿被剔空，或可见字符少于原文 20% ⇒ 回退原串
      （冲突事实由 `arbitrate_text` 在正文层先解决；成稿这里只是最后一道网）。
    """
    if not text or not str(text).strip():
        return text
    if str(text).lstrip().startswith("{"):
        return text
    patterns = conflict_patterns(facts)
    if not patterns:
        return text
    lines = str(text).splitlines()
    if not lines:
        return text
    head = lines[0]
    out_lines: list[str] = []
    tag_like = head.count(",") >= 3 and "." not in head
    if tag_like:
        new_head = _drop_conflicting_tags(head, patterns)
        if new_head.strip():
            out_lines.append(new_head)
    else:
        new_head = _drop_conflicting_sentences(head, patterns)
        if new_head.strip():
            out_lines.append(new_head)
    for line in lines[1:]:
        new_line = _drop_conflicting_sentences(line, patterns)
        if new_line.strip():
            out_lines.append(new_line)
    if not out_lines:
        return text
    result = "\n".join(out_lines)
    if _visible_chars(result) < max(1, int(_visible_chars(text) * 0.2)):
        return text
    return result


# ── 正文仲裁：与 pose_facts 矛盾的中文分句改写，不让原文原样进 prompt ────────
_FLOOR_HANDS_ZH: tuple[re.Pattern[str], ...] = tuple(re.compile(p) for p in (
    r"(?:双|两)只?手[^，。；！？!?\n]{0,6}(?:撑|按|扶|支)[^，。；！？!?\n]{0,4}"
    r"(?:地|地板|地面|床面|床板|榻|床上)",
    r"(?:手掌|掌心)[^，。；！？!?\n]{0,6}(?:撑|按|贴)[^，。；！？!?\n]{0,4}"
    r"(?:地|地板|地面|床)",
    r"四肢着地",
    r"跪趴着",
    r"(?:双|两)手?\s*和\s*(?:双)?膝",
))
_BEHIND_HANDS_ZH: tuple[re.Pattern[str], ...] = tuple(re.compile(p) for p in (
    r"(?:双|两)只?手[^，。；！？!?\n]{0,8}(?:背在身后|背到身后|背在背后|放在背后|藏在背后)",
))
_IN_FRONT_HANDS_ZH: tuple[re.Pattern[str], ...] = tuple(re.compile(p) for p in (
    r"(?:双|两)只?手[^，。；！？!?\n]{0,6}(?:放在|按在|撑在|扶在)[^，。；！？!?\n]{0,4}"
    r"(?:身前|面前|前方)",
))


def chinese_hands_clause(facts: object) -> str:
    """与 pose_facts 等价的**中文**手部事实短句；无可用事实 ⇒ 空串。

    用作矛盾分句的替换体——只换那一个分句，不删除整句（删掉会留下语法空洞）。

    ⚠ 第 157 刀（T2-1）：判定顺序与英文 `_subject_hand_phrase` **逐条对齐**——
    `target`（手接触什么）先说话，`relation`（相对身体的方向）只在没有 `target` 时
    才决定方向。否则中文出口会写出英文已经修掉的方向错误（真机 #08：`target=floor`
    却写「双手放在身前」），而中文叙事正是模型读得最多的那段载荷。
    """
    for hand in subject_hands(facts):
        relation = str(hand.get("relation") or "")
        target = str(hand.get("target") or "")
        if target == "own_stockings":
            return ("双手留在身后抓着自己的丝袜" if relation == "behind_body"
                    else "双手抓着自己的丝袜")
        if target == "own_buttocks":
            return ("双手留在身后按在自己的臀部上" if relation == "behind_body"
                    else "双手按在自己的臀部上")
        if target == "own_thighs":
            return ("双手留在身后贴着自己的大腿" if relation == "behind_body"
                    else "双手贴着自己的大腿")
        if target == "floor":
            return "双手按在身下"
        if target == "partner":
            return "双手按在对方身上"
        if relation == "behind_body":
            return "双手留在身后"
        if relation == "on_floor":
            return "双手撑在地面上"
        if relation == "in_front":
            return "双手放在身前"
        if relation == "at_side":
            return "双手垂在身侧"
    return ""


def _arbitration_patterns(facts: object) -> list[re.Pattern[str]]:
    relations = {
        str(hand.get("relation") or "") for hand in subject_hands(facts)
    } - {""}
    targets = {
        str(hand.get("target") or "") for hand in subject_hands(facts)
    } - {""}
    patterns: list[re.Pattern[str]] = []
    # 第 157 刀：`target=floor` ⇒ 手就在支撑面上，原文「撑地/按床」是**事实**不是矛盾
    # （真机 #08「手指抓进床单里」）⇒ 不再加「撑地」反向模式去改写它。
    if "floor" not in targets and (
        "behind_body" in relations or "in_front" in relations or "at_side" in relations
    ):
        patterns.extend(_FLOOR_HANDS_ZH)
    if relations - {"behind_body"}:
        patterns.extend(_BEHIND_HANDS_ZH)
    if relations - {"in_front"}:
        patterns.extend(_IN_FRONT_HANDS_ZH)
    return patterns


def arbitrate_text(text: str, facts: object, report: dict | None = None) -> str:
    """把正文里与 pose_facts 矛盾的分句**改写成事实短句**（第 149 刀仲裁者）。

    - 只改含矛盾的中文分句；其余字符逐字保留；
    - 同一事实短句已在文中 ⇒ 直接删掉矛盾分句（避免重复）；
    - 残稿保护：改写后可见字符少于原文一半 ⇒ 回退原串并记 `reverted`。
    报告（可选）：`{"rewritten": [...原文分句], "reverted": bool}`，供 trace 观测。
    """
    if not text or not str(text).strip():
        return text
    facts_data = normalize(facts)
    if not facts_data:
        return text
    rewrite = chinese_hands_clause(facts_data)
    patterns = _arbitration_patterns(facts_data)
    if not rewrite or not patterns:
        return text
    rewritten: list[str] = []
    sentences = re.split(r"(?<=[。！？!?\n])", str(text))
    out_sentences: list[str] = []
    for sentence in sentences:
        clauses = re.split(r"(?<=[，,；;])", sentence)
        kept: list[str] = []
        for clause in clauses:
            if clause and any(pattern.search(clause) for pattern in patterns):
                punctuation = re.search(r"[，,；;。！？!?\n]*$", clause)
                tail = punctuation.group(0) if punctuation else ""
                rewritten.append(clause.strip())
                replacement = rewrite + tail
                if any(item.strip("，,；;。！？!?\n") == rewrite for item in kept):
                    continue
                kept.append(replacement)
                continue
            kept.append(clause)
        out_sentences.append("".join(kept))
    result = "".join(out_sentences)
    if report is not None:
        report["rewritten"] = rewritten
    if _visible_chars(result) < max(1, int(_visible_chars(text) * 0.5)):
        if report is not None:
            report["reverted"] = True
        return text
    return result