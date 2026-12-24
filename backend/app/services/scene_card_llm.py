"""LLM 场景卡抽取（2026-11-12）。

规则抽取 `scene_card.extract_scene_card` 只能覆盖词典里写到的物件；自由正文里的
结构、陈设、方位与关系必须靠对话模型补全。本模块把「场景窗口 + 规则基线」交给
模型，产出**可审计的结构化场景卡**：

- 内容：建筑结构 / 固定陈设 / 颜色 / 光线；
- 结构：空间类型、门窗墙面、地面与顶面；
- 排列：`layout` 分区 + `relations` 物件间关系（从哪到哪、谁靠着谁）。

防幻觉：每条建筑/陈设/关系都必须带正文逐字的 `evidence`；过不了证据
校验的条目直接丢弃。模型失败/JSON 非法时返回规则卡，不阻塞出图。
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable

from app.services.scene_card import SCENE_OVERVIEW_FIELDS, SCENE_REFERENCE_TILT_DEGREES

GenerateText = Callable[[str, str], str]

_SYSTEM = f"""\
你是影视美术指导，做一张可跨镜复用的空场景地理勘察图。以指定空间的当前正文为准。
输出纯 JSON。除 evidence 外用简洁英文。

按以下步骤取材：
1. 先填 overview，再列物件。每项给逐字 cue。extent 写到哪个边界、场地有多大，区别整片场地与动作发生的一角。
   arrangement 写重复单元数量或密度、空地和通道怎么围合。正文说成排、多个、空旷时要保留这个量级。
   固定物件具体位置只写进对应条目的 position 或 relations；overview 不重复分配位置。
   有多少排、多少米不清楚时，用可画的定性描述。use 写这个空间的用途如何体现于可见布置，例如正在使用的办公区纸堆、椅子和桌面布置各有差别。
   view 写唯一的机位位置和瞄准方向，例如 near the entrance jamb looking diagonally across the hearth and far wall。
   cue 摘同场地标。约 20 度俯角由程序提供。选择能同框看到两个路线端点、转折与关键陈设的一侧。拍摄用的前后景和场地固定方位分开。
   不确定的项留空。大空间里只描写一个动作物件时，物件仍放在原有整体空间里。剧情明确的留白保持原样。
2. 固定空间：architecture 列门窗、墙、地面、隔断、台阶等。fixed_props 列家具、装置和已经摆在场内的关键道具。
   item 把原文明写的数量、材质、颜色和形状保留下来。每件关键物的 position 说明它相对哪个固定参照物。
   例如 against the rock wall、on top of the worktable、beneath the deck。只有原文给出整个空间内的方位时才用 center 等区域。
   不要把陌生硬件泛称为 structure，写可画的形状、材质和辨认部位。大型玻璃隔面要交代直立方向与边缘，艇与筏分别写船体和筏面。
   condition 写图上可见且已成立的状态。人物、随身物、动作、对白、比喻和未发生的变化不入图。
3. 再核对 relations。涉及相对位置的写 subject、relation、reference，subject/reference 都给具体名称。
   relation 可用 against、on、beneath、above、beside、behind、opposite、left_of、right_of、inside、across、obscuring。
   路线用 text 写齐从哪里、经过什么、到哪里；遮挡要写明遮住什么。不要把相对某物的左右当成全场左右。
   沙坡和天然水道保留地形。区分到台阶与上高台、相邻与连接、隐藏与实际缺失。
   未知的主结构方位留空，不硬给入口、窗、门或既有家具分配左右，不改开闭状态。
4. 填 lighting。记录有证据的光源、来向、明暗、时段和天气；同一条 evidence 要支持这一组灯光事实。
   场景图用约 {SCENE_REFERENCE_TILT_DEGREES} 度向下的高位斜俯全景，同一画面容纳正文已披露的地形、房间边界、通路和陈设。
5. 填 set_dressing，给当前地点或用途补少量合理的材质、背景陈设和装饰。每条用 text 写可画内容与放置位置，
   cue 引用正文或地点名中能支持这种用途的短语。cue 只证明用途，不用假装正文写过补全的物件。
   例如正文写婚礼，允许在已有动线外侧放花束、在场地边缘挂布饰。现有红毯终点、门的位置、台阶和通行宽度服从正文。
   只在空余处补充，避开动线、门洞和关键物件，不补新的出入口、房间、台阶、路线、人物或剧情道具。
   正文明写简陋、空旷、没有或撤掉某件东西时，尊重这些描述。没有合适的补全时输出空列表。

evidence 或 cue 均复制正文中连续的原字，保留标点。不可用省略号连接两段或填地点标签。
architecture、fixed_props、relations 与 lighting 必须逐条附属于本房间的原文 evidence。只引用能证明该事实的文本。
补全内容只写在 set_dressing 内。无需复述规则卡已给出的通用机位。找不到出处的剧情事实留空。"""


_SCHEMA_HINT = {
    "space_type": {"text": "warehouse", "evidence": "正文逐字片段"},
    "overview": {key: {"text": "", "cue": ""} for key in SCENE_OVERVIEW_FIELDS},
    "architecture": [
        {"item": "wooden door", "position": "entrance",
         "condition": "half-dismantled with missing planks",
         "evidence": "正文逐字片段"},
    ],
    "fixed_props": [
        {"item": "raised wooden platform", "position": "center", "condition": "raised",
         "evidence": "正文逐字片段"},
    ],
    "relations": [
        {"subject": "stone hearth", "relation": "against", "reference": "rock wall", "evidence": "锅灶傍崖存火迹"},
        {"text": "the runner continues from the doorway over the stair treads to the upper landing",
         "evidence": "对应正文的逐字片段"},
    ],
    "lighting": {"sources": [], "direction": "", "quality": "", "time": "", "weather": "", "evidence": ""},
    "set_dressing": [{"text": "small floral arrangements outside the existing aisle", "cue": "婚礼"}],
}


def _evidence_ok(evidence: str, window: str) -> bool:
    """只接纳模型逐字摘取的场景正文。"""
    return len(evidence) >= 2 and evidence in window


def _direction_conflicts(text: str, evidence: str) -> bool:
    left = bool(re.search(r"\bleft\b", text, re.I))
    right = bool(re.search(r"\bright\b", text, re.I))
    return (left and "右" in evidence and "左" not in evidence
            or right and "左" in evidence and "右" not in evidence)


def _keep_explicit_count(item: str, evidence: str) -> str:
    """短证据只量化一件陈设时，把明写的数量留在名词短语上。"""
    if re.search(r"[，,。；;]", evidence) or re.match(
        r"(?i)^(?:the )?(?:\d+\b|one\b|two\b|three\b|four\b|five\b|six\b|seven\b|eight\b|nine\b|ten\b|a pair of\b)",
        item,
    ):
        return item
    quantities = re.findall(r"([一二两三四五六七八九十百千]+|\d+)\s*[只把张扇台面盏根条架个组]", evidence)
    if len(quantities) != 1:
        return item
    digits = dict(zip("二两三四五六七八九十", ("2", "2", "3", "4", "5", "6", "7", "8", "9", "10")))
    quantity = digits.get(quantities[0], quantities[0])
    return f"{quantity} {item}" if quantity.isascii() and quantity.isdecimal() else item


def _parse_json(raw: str) -> dict | None:
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _as_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _visual_text(value: object) -> str:
    text = _as_str(value)
    return text if text.isascii() else ""


_PHYSICAL_DIRECTION_CUES = (
    (r"\b(?:above|overhead|upper boundary|over the)\b", ("上方", "上面", "顶部", "顶上", "之上", "高于", "头顶")),
    (r"\b(?:beneath|underneath|below|under)\b", ("下方", "下面", "桥下", "底部", "下边", "之下", "底下", "脚下")),
)


def _unsupported_height(text: str, evidence: str) -> bool:
    return any(re.search(pattern, text, re.I) and not any(cue in evidence for cue in cues)
               for pattern, cues in _PHYSICAL_DIRECTION_CUES)


def _clean_entries(raw: object, window: str, *, kind: str) -> list[dict]:
    entries: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = _visual_text(item.get("item"))
        evidence = _as_str(item.get("evidence"))
        if not name or not _evidence_ok(evidence, window):
            continue
        position = _visual_text(item.get("position"))
        if _direction_conflicts(f"{name} {position}", evidence):
            continue
        if _unsupported_height(position, evidence):
            position = ""
        entries.append({
            "item": _keep_explicit_count(name, evidence),
            "kind": kind,
            "position": position or "unspecified",
            "condition": _visual_text(item.get("condition")),
            "evidence": evidence,
        })
    return entries


_POSITION_LINKS = {
    "against": "against", "on": "on", "beneath": "beneath", "above": "above",
    "beside": "beside", "behind": "behind", "opposite": "opposite",
    "left_of": "to the left of", "right_of": "to the right of", "inside": "inside", "across": "across",
    "obscuring": "obscuring",
}
_POSITION_SUBJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ,'-]{0,74}$")


def _clean_relations(raw: object, window: str) -> list[dict]:
    relations: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        evidence = _as_str(item.get("evidence"))
        subject, reference = _as_str(item.get("subject")), _as_str(item.get("reference"))
        relation = _as_str(item.get("relation"))
        if subject or reference or relation:
            link = _POSITION_LINKS.get(relation)
            if (not link or not _POSITION_SUBJECT.fullmatch(subject) or not _POSITION_SUBJECT.fullmatch(reference)
                    or subject.casefold() == reference.casefold()
                    or (relation == "left_of" and "左" not in evidence)
                    or (relation == "right_of" and "右" not in evidence)):
                continue
            text = f"{subject} {link} the {re.sub(r'^(?:the|a|an) ', '', reference, flags=re.I)}"
        else:
            text = _visual_text(item.get("text"))
        if (text and _evidence_ok(evidence, window) and not _direction_conflicts(text, evidence)
                and not _unsupported_height(text, evidence)):
            relations.append({"text": text, "evidence": evidence})
    return relations


_STRUCTURE = (
    r"(?:doors?|doorways?|entrances?|exits?|windows?|corridors?|rooms?|stairs?|staircases?|"
    r"steps?|platforms?|bridges?|walls?|carpets?|runners?|paths?|routes?|aisles?)"
)
_STRUCTURAL_DRESSING_RE = re.compile(
    rf"^(?:(?:a|an|the|new|additional|another|second|extra|wooden|stone|red|side|rear|closed)\s+)*{_STRUCTURE}\b"
    rf"|\b(?:relocat\w*|replac\w*|mov(?:e|es|ed|ing)|extend\w*)\b[^.;]{{0,48}}\b{_STRUCTURE}\b"
    r"|\b(?:block\w*|cover\w*|obstruct\w*)\s+(?:the\s+)?(?:doorway|path|route|aisle|steps|staircase)\b",
    re.I,
)


def _clean_set_dressing(raw: object, window: str, locale: str) -> list[dict]:
    from app.services.scene_card import SET_DRESSING_LIMIT

    additions: list[dict] = []
    seen: set[str] = set()
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        text, cue = _visual_text(entry.get("text")), _as_str(entry.get("cue"))
        if (not text or len(text) > 180 or _STRUCTURAL_DRESSING_RE.search(text)
                or not (_evidence_ok(cue, window) or _evidence_ok(cue, locale))):
            continue
        if text.casefold() not in seen:
            additions.append({"text": text, "cue": cue})
            seen.add(text.casefold())
        if len(additions) == SET_DRESSING_LIMIT:
            break
    return additions


def _clean_overview(raw: object, window: str, locale: str) -> dict[str, dict[str, str]]:
    if not isinstance(raw, dict):
        return {}
    overview = {}
    for key in SCENE_OVERVIEW_FIELDS:
        item = raw.get(key)
        if not isinstance(item, dict):
            continue
        text, cue = _visual_text(item.get("text")), _as_str(item.get("cue"))
        context = locale if key in ("use", "view") else ""
        repeated_rows = key == "arrangement" and re.search(r"\b(?:rows|banks|ranks) of\b", text, re.I)
        if repeated_rows and not any(mark in cue for mark in ("排", "列", "成行", "并列", "纵横")):
            continue
        if (text and len(text) <= 240 and (_evidence_ok(cue, window) or _evidence_ok(cue, context))
                and not _direction_conflicts(text, cue) and not _STRUCTURAL_DRESSING_RE.search(text)):
            overview[key] = {"text": text, "cue": cue}
    return overview


def _clean_layout(raw: object) -> dict[str, str]:
    allowed = {"left", "right", "center", "back", "entrance", "foreground", "background",
               "upper", "lower"}
    layout: dict[str, str] = {}
    for key, value in (raw if isinstance(raw, dict) else {}).items():
        name = _as_str(key)
        text = _as_str(value)
        if name in allowed and text:
            layout[name] = text
    return layout


def _clean_lighting(raw: object, fallback: dict) -> dict:
    result = dict(fallback or {})
    if not isinstance(raw, dict):
        return result
    sources = raw.get("sources")
    if isinstance(sources, list):
        result["sources"] = [
            source for item in sources
            if (source := _as_str(item.get("text") if isinstance(item, dict) else item))
            and source.lower() != "unspecified"
        ]
    for key in ("direction", "quality", "time", "weather"):
        value = _visual_text(raw.get(key))
        if value and value.lower() != "unspecified":
            result[key] = value
    return result


_SYNONYMS = {
    "gauze": "drapery",
    "drape": "drapery",
    "draperies": "drapery",
    "rug": "carpet",
    "mat": "carpet",
    "settee": "sofa",
    "couch": "sofa",
    "wardrobe": "closet",
    "doors": "door",
    "windows": "window",
    "archways": "archway",
    "basins": "basin",
    "buckets": "bucket",
    "shelves": "shelf",
}


def _tokens(text: str) -> set[str]:
    # 只去冠词：保留 wooden/raised 等限定词，否则「wooden door」会被误判成「side door」。
    stop = {"the", "a", "an"}
    return {
        _SYNONYMS.get(token, token)
        for token in re.split(r"[^a-z0-9]+", str(text or "").lower())
        if token and token not in stop
    }


def _same_item(left: str, right: str) -> bool:
    left_tokens, right_tokens = _tokens(left), _tokens(right)
    if not left_tokens or not right_tokens:
        return str(left).strip().lower() == str(right).strip().lower()
    return left_tokens <= right_tokens or right_tokens <= left_tokens


def _merge_condition(old: str, new: str) -> str:
    if not old:
        return new
    if not new or new in old:
        return old
    if old in new:
        return new
    return f"{old}; {new}"


def _merge_entries(primary: list[dict], secondary: list[dict]) -> list[dict]:
    merged = [dict(entry) for entry in primary]
    for entry in secondary:
        match = next(
            (item for item in merged if _same_item(item["item"], entry["item"])), None,
        )
        if match is None:
            merged.append(dict(entry))
            continue
        position = str(entry.get("position") or "")
        proposed = str(match.get("position") or "unspecified")
        sides = r"\b(?:left|right|center|central)\b"
        established_sides = set(re.findall(sides, position))
        model_sides = set(re.findall(sides, proposed))
        if position and position != "unspecified" and (
            proposed == "unspecified" or position.startswith("from ")
            or position.startswith(("against the ", "on top of the ", "beneath the ", "to the left of the ",
                                    "to the right of the ", "opposite the "))
            or (established_sides and model_sides and model_sides - established_sides)
        ):
            match["position"] = position
        match["condition"] = _merge_condition(
            str(match.get("condition") or ""), str(entry.get("condition") or ""),
        )
    return merged


def _merge_across_lists(architecture: list[dict], fixed_props: list[dict]) -> list[dict]:
    """同一物件同时被写进建筑和陈设时只留建筑表，避免梯子/门画两遍。"""
    props: list[dict] = []
    for prop in fixed_props:
        match = next(
            (item for item in architecture if _same_item(item["item"], prop["item"])), None,
        )
        if match is None:
            props.append(prop)
            continue
        match["condition"] = _merge_condition(
            str(match.get("condition") or ""), str(prop.get("condition") or ""),
        )
        if str(match.get("position") or "unspecified") == "unspecified":
            position = str(prop.get("position") or "")
            if position and position != "unspecified":
                match["position"] = position
    return props


def _dedupe_list(items: Iterable[object]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item or "").strip()
        key = re.sub(r"[\s_]+", " ", text.lower())
        if text and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _recompute_missing(card: dict) -> list[str]:
    missing: list[str] = []
    if not card.get("space_type"):
        missing.append("space_type")
    if not card.get("architecture"):
        missing.append("architecture")
    if not card.get("fixed_props"):
        missing.append("fixed_props")
    lighting = card.get("lighting") or {}
    if not (
        lighting.get("sources") or lighting.get("quality")
        or lighting.get("direction") or lighting.get("time")
    ):
        missing.append("lighting")
    if not card.get("palette"):
        missing.append("palette")
    for item in card.get("missing") or []:
        text = str(item or "").strip()
        low = text.lower()
        if not text:
            continue
        if low in {"space_type", "architecture", "fixed_props", "lighting", "palette"}:
            continue
        if "lighting" in low and "lighting" not in missing:
            continue
        if "palette" in low and "palette" not in missing:
            continue
        missing.append(text)
    return _dedupe_list(missing)


def _finalize(card: dict, *, extractor: str) -> dict:
    landmarks = [str(item) for item in (card.get("landmarks") or []) if str(item).strip()]
    items = [
        str(entry.get("item") or "").strip()
        for entry in [*(card.get("architecture") or []), *(card.get("fixed_props") or [])]
        if str(entry.get("item") or "").strip()
    ]
    card["do_not_change"] = list(dict.fromkeys([*items, *landmarks]))
    card["extractor"] = extractor
    return card


def enrich_scene_card(card: dict, *, generate_text: GenerateText) -> dict:
    """规则卡 → LLM 结构化卡（失败/证据不足时返回原规则卡）。"""
    from app.services.scene_card import without_scene_dialogue

    window = without_scene_dialogue(str(card.get("window") or "")).strip()
    if not window:
        return dict(card)
    baseline = {
        key: card.get(key)
        for key in (
            "space_type", "architecture", "fixed_props", "layout", "relations",
            "lighting", "palette", "camera", "missing", "inferred", "overview",
        )
    }
    user = "\n".join([
        f"场景键：{card.get('scene_key') or 'scene'}",
        f"地点：{card.get('locale') or '未注明'}",
        "",
        "正文：",
        window,
        "",
        "规则抽取基线（可补充/纠正；有证据的项不能删）：",
        json.dumps(baseline, ensure_ascii=False, indent=1),
        "",
        "输出 JSON 结构示例：",
        json.dumps(_SCHEMA_HINT, ensure_ascii=False, indent=1),
    ])
    try:
        raw = generate_text(_SYSTEM, user)
    except Exception:  # noqa: BLE001 [EXC-保留] 模型失败不能让出图链中断
        return dict(card)
    data = _parse_json(raw)
    if data is None:
        return dict(card)

    architecture = _clean_entries(data.get("architecture"), window, kind="architecture")
    fixed_props = _clean_entries(data.get("fixed_props"), window, kind="fixed_prop")
    relations = _clean_relations(data.get("relations"), window)
    lighting = data.get("lighting")
    if not isinstance(lighting, dict) or not _evidence_ok(_as_str(lighting.get("evidence")), window):
        lighting = {}
    locale = str(card.get("locale") or "")
    additions = _clean_set_dressing(data.get("set_dressing"), window, locale)
    overview = _clean_overview(data.get("overview"), window, locale)
    if not (architecture or fixed_props or relations or lighting.get("evidence") or additions or overview):
        return dict(card)

    enriched = dict(card)
    if overview:
        enriched["overview"] = {**(card.get("overview") or {}), **overview}
    if additions:
        enriched["set_dressing"] = additions
    location = data.get("space_type")
    if isinstance(location, dict) and not card.get("space_type") and _evidence_ok(
        _as_str(location.get("evidence")), window,
    ):
        enriched["space_type"] = _visual_text(location.get("text"))
    enriched["architecture"] = _merge_entries(
        architecture, [entry for entry in (card.get("architecture") or []) if isinstance(entry, dict)],
    )
    enriched["fixed_props"] = _merge_entries(
        fixed_props, [entry for entry in (card.get("fixed_props") or []) if isinstance(entry, dict)],
    )
    # 同一物件被模型同时写进建筑和陈设（梯子/门）时只留建筑表，避免画两遍。
    enriched["fixed_props"] = _merge_across_lists(
        enriched["architecture"], enriched["fixed_props"],
    )
    keyed_relations = {}
    for relation in [*(card.get("relations") or []), *relations]:
        description = _as_str(relation.get("text") if isinstance(relation, dict) else relation)
        if description:
            keyed_relations[description] = relation
    enriched["relations"] = list(keyed_relations.values())
    declared_layout = _clean_layout(data.get("layout"))
    evidenced_layout = {
        key: label for key, label in declared_layout.items()
        if any(entry["item"] == label and entry["position"] == key for entry in [*architecture, *fixed_props])
    }
    enriched["layout"] = {**(card.get("layout") or {}), **evidenced_layout}
    enriched["lighting"] = _clean_lighting(lighting, card.get("lighting") or {})
    enriched["missing"] = _recompute_missing(enriched)
    return _finalize(enriched, extractor="llm")


def enrich_scene_cards(cards: dict[str, dict], *, generate_text: GenerateText) -> dict[str, dict]:
    """逐场景富化；单场景失败只回退该场景的规则卡。"""
    enriched: dict[str, dict] = {}
    for key, card in (cards or {}).items():
        if not isinstance(card, dict):
            continue
        enriched[key] = enrich_scene_card(card, generate_text=generate_text)
    return enriched
