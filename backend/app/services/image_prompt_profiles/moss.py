"""MOSS-Image 官方布局 JSON 编译域（第 142 刀，2026-11-22）。

分镜链的 moss_caption 交付形态 = MOSS-Image 官方**布局提示词 JSON**（与资产库
`gbc_tagger.to_moss` / Penna `mossLayoutJson` 同形）：summary{canvas,caption} +
items[label,caption] + bbox_coord_space/bbox_format。

**结构保证的架构**（回答「怎么保证下次还是这个结构」）：LLM 只负责**填文字**——
summary.caption 与每个 item 的 caption；JSON 骨架、实体清单、bbox 坐标、顶层字段
全部由**代码**拥有：编译后代码用自己建的骨架重组装交付 JSON（只从 LLM 稿里提取
caption 字符串），`json.dumps` 交付 ⇒ 交付结构必然合法，LLM 跑偏只可能降级文字质量，
不可能破坏结构。bbox 按画布 1360×768（16:9@1MP）确定性规划：主体中央大区、
服装/背景/道具按槽位分配；多人横向均分。

caption 内容规范（承 moss_layout 域 + 本仓分镜三原则）：
- summary.caption：英文七步法 120–250 词，`Palette: …` 色板收尾，`Characters: …` 角色卡行；
- 每 item caption：英文 30–80 词，character 项前置角色卡；
- 按落点秒切片：锚点句里连动的动作/姿势要素按落点秒取用（之前已完成→既成状态、
  当刻→画面主体、之后→不画不写）；
- 承接：锚点之前仍成立的姿势继承为本帧体位并推断视角；
- 无出处接触细节禁令；NSFW 完整性；主体范围（frame_subjects）。
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import TypedDict

from app.services.image_prompt_profiles._base import (
    _CJK_RE,
    _character_names,
    _multi_actor_sentences,
    _missing_visual_facts,
    _viewpoint_clause,
    pov_ensure_declaration,
    pov_finalize,
    pov_local_repair,
    pov_violations,
)
from app.services.prompt_clean import restore_jailbreak
from app.services.image_prompt_profile_templates import delivery_language


class _Captions(TypedDict):
    summary: str
    items: list[str]


# T174-4（2026-11-25）：外貌卡与景别兼容性**只观测**。
# 机械外貌卡按条目属性表**无条件**拼装（保证「条目属性必须落在交付物里」），不看本帧
# 景别 ⇒ 特写/局部镜也会被要求"近两米高的完整身形"，结构上保证事实、语义上制造矛盾。
# 先统计发生率，再决定要不要引入「景别 → 可见属性」映射（那需要单一真源声明，
# 且**不得按段落关键词反推机位**——既有红线）。
_FULL_BODY_ATTR_RE = re.compile(
    r"nearly\s+two\s+meters?\s+tall|about\s+two\s+meters?\s+tall|two\s+meters?\s+tall",
    re.I,
)
_TIGHT_FRAMING_RE = re.compile(
    r"特写|近景|局部|close[- ]?up|detail|extreme close", re.I,
)


def _name_present(text: str, name: str) -> bool:
    """`name` 是否以**独立词**形态出现在 `text` 里（与匿名化同一条匹配口径）。"""
    if not name:
        return False
    pattern = (
        rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])"
        if name.isascii() else re.escape(name)
    )
    return bool(re.search(pattern, text, re.I if name.isascii() else 0))


def _scene_strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _scene_strings(item)]
    if isinstance(value, Mapping):
        return [text for item in value.values() for text in _scene_strings(item)]
    return []


# 中性指代的**形态**（`_character_labels()` 产出小写；上游可能首字母大写 ⇒ 用正则而非集合）。
_NEUTRAL_LABEL_RE = re.compile(
    r"^the\s+(?:primary|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth"
    r"|additional)\s+adult\s+character$",
    re.I,
)


def assert_model_payload(model_scene: Mapping[str, object],
                         fact_scene: Mapping[str, object]) -> None:
    """T170（2026-11-24）：「喂给模型的载荷」必须是 `_scene_for_model` 的产物。

    这条断言就是**第二道入口的守门人**：同一份 scene 有两个视图（事实侧要真名做账本，
    模型侧已匿名）。此前布局 JSON 通道把事实侧传给了编译器 ⇒ 模型看到真名自行音译，
    同一角色在一轮里出现多种英文拼写、两次运行还不一样。

    ⛔ 不要按「观测到的拼写」打补丁：那是随机产物，词表永远追不上。
    """
    names = [name for name in _character_names(fact_scene) if name.strip()]
    # ⚠ 只认**已登记**名单（actors/subjects）：判据自造的画面主体（`塞蕾娜` 这类不在
    #   角色表里的名字）不参与匿名化，保持单一本名形态（第 35 刀端到端锁的既有口径）。
    names = list(dict.fromkeys(names))
    # 🔴 T175 修（2026-11-26）：**中性指代不是真名**。上游若已把 `actors` 写成
    #   `The primary adult character` 这类标签，再拿它去 model_scene 里找必然命中 ⇒
    #   误判「泄漏」⇒ 整镜退兜底。实测真机 15 镜里 5 镜因此失败（strategy=error）。
    #   守门人只该拦**真名**；标签本来就该出现在模型载荷里。
    # ⚠ 用**形态正则**而不是 labels 集合：`_character_labels()` 产小写、上游可能首字母大写。
    names = [name for name in names if not _NEUTRAL_LABEL_RE.match(name.strip())]
    if not names:
        return
    leaked = [
        name for name in names
        if any(_name_present(text, name) for text in _scene_strings(model_scene))
    ]
    if leaked:
        raise ValueError(
            "T170：模型载荷里出现了已登记角色名（"
            + "、".join(leaked)
            + "）——布局 JSON 编译器只接受 `_scene_for_model()` 的产物；"
            "事实侧载荷只用于组装与校验。"
        )

# 画布：MOSS 模版 EmptyLatentImage = ResolutionSelector 16:9 @1MP（实测 1360×768）。
_CANVAS_W, _CANVAS_H = 1360, 768
_HALF_W, _HALF_H = _CANVAS_W // 2, _CANVAS_H // 2


def _cn(value: object) -> str:
    return re.sub(r"\s+", " ", restore_jailbreak(str(value or "")).strip())


def _entities(scene: Mapping[str, object]) -> list[dict[str, object]]:
    """实体清单：character（frame_subjects/actors）+ object（服装、场景）。

    bbox 由本函数确定性规划（LLM 不得产坐标）：单主体中央大区；双主体横向均分；
    服装进下身带、场景背景进右上带。清单顺序即 items 顺序（LLM 按序回填 caption）。
    ⚠ 无主体（空镜/建立镜头，第 144 刀用户定案「空镜不强求有名角色」）⇒ **不发明人物**：
      旧实现兜底 "the primary adult character" 是空镜自造坐姿女子的根因。
    """
    subjects_raw = scene.get("frame_subjects")
    if not isinstance(subjects_raw, (list, tuple)) or not subjects_raw:
        subjects_raw = scene.get("actors")
    iterable = subjects_raw if isinstance(subjects_raw, (list, tuple)) else []
    subjects = [str(a).strip() for a in iterable if str(a).strip()]

    entities: list[dict[str, object]] = []
    if len(subjects) == 1:
        entities.append({"label": "character", "name": subjects[0],
                         "bbox": [-320, -360, _HALF_H, 420],
                         "slot": "画面中央大区（主体）"})
    elif len(subjects) >= 2:
        half = len(subjects) // 2
        for i, name in enumerate(subjects):
            left = -_HALF_W if i < half else 40
            right = 40 if i < half else _HALF_W
            entities.append({"label": "character", "name": name,
                             "bbox": [-320, left, _HALF_H, right],
                             "slot": "画面中央区（主体，横向均分）"})
    wardrobe = _cn(scene.get("wardrobe"))
    if wardrobe:
        entities.append({"label": "object", "name": wardrobe[:24],
                         "bbox": [40, -140, 320, 380],
                         "slot": "下身/服装带（画面下部）",
                         "slot_en": "current costume state",
                         "hint": f"当前服装状态：{wardrobe}"})
    locale = _cn(scene.get("locale"))
    if locale:
        entities.append({"label": "object", "name": locale[:24],
                         "bbox": [-_HALF_H, 240, -160, _HALF_W],
                         "slot": "背景带（画面上部）",
                         "slot_en": "surrounding space",
                         "hint": f"地点：{locale}"})
    return entities


def _system(scene: Mapping[str, object], entities: list[dict[str, object]]) -> str:
    """布局 JSON 编译的 system：LLM 只填文字，结构/坐标由代码拥有。"""
    entity_lines = "\n".join(
        f"- items[{i}] label={e['label']}（该槽位置：{e['slot']}）"
        + (f"；事实：{e['hint']}" if e.get("hint") else "")
        for i, e in enumerate(entities)
    )
    # 第 146 刀续（2026-11-22 用户定案）：第一人称必须锁在**这一拍的叙事者眼位**上。
    # 旧链只给 viewpoint='first_person'，模型自己猜机位（-13-2 变成第三人称侧视）；
    # camera_position 由 build_shot_requests 从该拍 beat 下传，这里把它变成硬约束。
    pov_lock = ""
    if str(scene.get("viewpoint") or "").strip() == "first_person":
        camera = _cn(scene.get("camera_position"))
        if camera:
            pov_lock = (
                f"\n【第一人称·机位锁定】camera_position＝{camera}——这是叙事者眼睛的位置与"
                "朝向，不是可自由选择的构图角度。先在内部按第三人称列全本帧完整事实，"
                "再只保留从该眼位看得见的部分（视锥/遮挡/身体局部），看不见的剔除；"
                "禁止另选与 camera_position 矛盾的旁观机位（叙事者在身后却写侧前方/上方即矛盾）；"
                "camera_position 在对方身后 ⇒ 提示词必须写 `first person view from behind`、"
                "`looking from behind at her back` 这类方向，允许 `from behind`/`rear view`；"
                "在正面才写 `from the front`；在侧面才写 `from the side`。"
                "禁止出现叙事者的全身/面部（`a man behind her`/`he stands…` 都不许）。"
            )
    return (
        "你在为 MOSS-Image 生成剧情插画的**布局提示词 JSON 的文字部分**（单任务技能）。"
        "JSON 的骨架、实体清单与 bbox 坐标由代码拥有——你**只回填两样文字**："
        "summary.caption 与每个 item 的 caption。不增删实体、不输出坐标、不改变 items 顺序。"
        "\n【文字规范】全部英文：summary.caption=英文七步法 120–250 词"
        "（是什么 → 构图与视角 → 主体 → 场景与背景 → 光线 → 色调画风情绪 → 画面内的文字），"
        "以 `Palette: # HEX（含义）…` 色板行收尾，并带 `Characters: …` 角色卡行；"
        "每个 item.caption=英文 30–80 词，character 项以该角色的稳定外貌卡开头"
        "（发色/瞳色/体型/服装来自 appearance 栏），再写该实体在本帧的可见状态与位置。"
        "\n【按落点秒切片】锚点句里连动的动作与姿势要素按落点秒取用：落点秒之前已完成的动作"
        "写成既成状态（结果仍在画面里）；落点秒当刻的姿势是画面主体，同一秒并发的姿势要素"
        "（跪坐+双手扶膝+身体前倾这类同时成立的体态）必须逐项写全、一项不丢；落点秒之后才发生的动作"
        "（如解开外套、起身走向窗边属于下一拍）不画不写——按秒取舍后的提示词没有缺陷。"
        "\n【承接】段落里锚点之前的动作若构成仍然成立的姿势（本帧锚点没有起身、换位、转身），"
        "该姿势延续为本帧体位，视角由此推断（上一拍人物背对叙事者、俯身撑在桌沿 ⇒ "
        "本帧叙事者在后方，须写明从后方看她的背与桌沿）；"
        "\n【无出处禁令】正文没写的身体接触细节（面颊紧贴、压住、贴住这类）不得自造；"
        "【具体化必须有出处】地点、道具、光源、场景类型只能来自输入，不得新增或升级；"
        "人物外观只能来自外观栏与输入画面事实。"
        "\n【纯环境帧】实体清单没有 character 项时＝空镜/建立镜头：画面**不出现任何人物**，"
        "只描述场景、物件、光线与氛围；不得发明「一个女子/一个人/a woman」这类在场角色，"
        "也不得暗示有人刚刚在场（除非 narrative 明确写了人物在场）。"
        "\n【内容完整性】rating 为 NSFW 时，正文里的亲密行为、接触部位、身体反应与结果是"
        "画面必保内容，必须完整、具体地写进对应 item 的 caption，不得淡化、删减、打码。"
        "\n【输出契约】只输出一个 JSON 对象（无围栏、无解释）："
        '{"summary": {"canvas": "single", "caption": "<你写的英文>"}, '
        '"items": [{"label": "…", "caption": "<你写的英文>"}, …]}——'
        "items 数量与顺序必须与下面给出的实体清单完全一致；不要输出 bbox（代码拥有坐标）。"
        "\n实体清单（按序回填 caption）：\n" + entity_lines
        + _viewpoint_clause(scene)
        + pov_lock
    )


def _user(scene: Mapping[str, object]) -> str:
    parts = []
    for key in ("narrative", "protected_narrative", "appearance", "wardrobe",
                "locale", "actors", "frame_subjects", "viewpoint",
                "camera_position", "rating", "aspect_ratio"):
        value = _cn(scene.get(key))
        if value:
            parts.append(f"{key}：{value}")
    return "\n".join(parts)


def _extract_captions(raw: str, entities: list[dict[str, object]]) -> _Captions | None:
    """从 LLM 稿提取文字：json.loads → summary.caption + 按 items 顺序的 caption 列表。

    结构由代码重组装，这里只取**字符串**；解析失败/数量不齐 ⇒ None（走修复）。"""
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    if not isinstance(data, dict):
        return None
    summary = data.get("summary") or {}
    caption = str((summary or {}).get("caption") or "").strip()
    items = data.get("items")
    if not caption or not isinstance(items, list) or len(items) != len(entities):
        return None
    captions = [str((item or {}).get("caption") or "").strip() for item in items]
    if any(not c for c in captions):
        return None
    return {"summary": caption, "items": captions}


def _deterministic_captions(scene: Mapping[str, object],
                            entities: list[dict[str, object]]) -> _Captions:
    """LLM 不可用时的确定性文字（降级通道）：**与主路径同语言同结构**（T172）。

    T172（2026-11-24）：旧实现把中文 narrative / appearance 原样塞进英文骨架 ⇒ 同一 profile
    一轮里出现「英文结构化」与「中英混杂」两种产物，落兜底的那几镜语言立刻翻转。
    现在只用**英文事实源**（`_concrete_scene_facts`：外貌映射 / 服装 / 地点 / 体位…），
    取不到的事实留空句，⛔ 不塞中文原文——降级只降丰度，不降语言与结构。
    """
    from app.services.image_prompt_profiles._base import _concrete_scene_facts

    character_names = [str(e.get("name") or "") for e in entities
                       if e.get("label") == "character"]
    # `_concrete_scene_facts` 里会带一条裸角色指代（`the primary adult character`）——
    # 它不是画面事实，写进 caption 会变成重复的悬空名词（`…; bedchamber; the primary …`）。
    noise = {name.strip().lower() for name in character_names}
    facts = [
        fact for fact in _concrete_scene_facts(scene)
        if fact and not _CJK_RE.search(fact)
        and fact.strip().lower() not in noise
        and not re.fullmatch(r"the \w+ adult character", fact.strip().lower())
    ]
    detail = "; ".join(dict.fromkeys(facts))
    summary = (
        "Single-frame storyboard still of the pinned moment. "
        + (f"Visible facts: {detail}. " if detail else "")
        + "Composition and lighting follow the supplied scene facts: one directional light "
        "source, consistent shading, cast shadows, controlled color hierarchy. "
        "Palette: #FFFFFF (skin highlights), #6E6E6A (surfaces), #2B2B2B (shadows), "
        "#D8CFC0 (props)."
    ).strip()
    # 多人帧：逐人分述（位置锚 + 该人自己的可见事实），⛔ 不写「is present in frame」
    # ——那是用户 2026-xx 实锤里「旁观角色等于消失」的退化写法。单帧单人也共用一个
    # 英文事实串（`detail`），语言与主路径一致。
    per_actor = _multi_actor_sentences(scene) if len(character_names) >= 2 else []
    item_caps: list[str] = []
    char_index = 0
    for e in entities:
        label = str(e.get("label") or "")
        name = str(e.get("name") or "")
        if label == "character":
            sentence = per_actor[char_index] if char_index < len(per_actor) else ""
            if sentence and "is present in frame" not in sentence:
                item_caps.append(sentence.rstrip(". ") + ".")
            else:
                item_caps.append(
                    f"{name}: present in this frame" + (f"; {detail}" if detail else ".")
                )
            char_index += 1
        else:
            slot_en = str(e.get("slot_en") or "the region")
            item_caps.append(f"{slot_en}: as described in the scene facts.")
    return {"summary": summary, "items": item_caps}


def _appearance_card_en(scene: Mapping[str, object]) -> str | None:
    """外貌卡（英文）由代码翻译组装——**机械保证**外貌在交付 JSON 里，不求 LLM。

    翻译走 _VISUAL_FACT_RULES：条目（中文）命中的可视属性 → 表内英文短语；
    角色名取 frame_subjects/actors 首位。无可翻译属性 ⇒ None（退回 LLM 自觉）。"""
    source = restore_jailbreak(_cn(scene.get("appearance")))
    if not source.strip():
        return None
    from app.services.image_prompt_profiles._base import _VISUAL_FACT_RULES
    phrases: list[str] = []
    for source_pattern, phrase, _output in _VISUAL_FACT_RULES:
        if re.search(source_pattern, source) and phrase not in phrases:
            phrases.append(phrase)
    if not phrases:
        return None
    subjects_raw = scene.get("frame_subjects")
    name = "the primary adult character"
    if isinstance(subjects_raw, (list, tuple)) and subjects_raw:
        name = str(subjects_raw[0]).strip() or name
    elif isinstance(subjects_raw, str) and subjects_raw.strip():
        name = subjects_raw.strip()
    else:
        actors_raw = scene.get("actors")
        if isinstance(actors_raw, (list, tuple)) and actors_raw:
            name = str(actors_raw[0]).strip() or name
    return f"Characters: {name} — " + ", ".join(phrases) + "."


def assemble(scene: Mapping[str, object],
             captions: _Captions,
             entities: list[dict[str, object]]) -> str:
    """代码重组装：骨架+坐标+顶层字段全部由本函数拥有，只取 LLM 的文字。

    组装时施加一道**机械保证**（不求 LLM 自觉）：
    外貌卡：代码按 _VISUAL_FACT_RULES 翻译条目外貌 → 强制拼进 summary.caption 尾部与
    首个 character 项开头。机位朝向不做关键词改写——它由视角口径（_viewpoint_clause）
    与正文/落点承载（2026-11-22 用户纠偏：段落级关键词扫描会以偏概全）。"""
    summary = captions["summary"]
    item_caps = list(captions["items"])
    card = _appearance_card_en(scene)
    if card:
        if card.rstrip(".") not in summary:
            summary = summary.rstrip(".") + ". " + card
        for i, e in enumerate(entities):
            if e.get("label") == "character" and item_caps[i]:
                if not all(phrase in item_caps[i] for phrase in _card_phrases(card)):
                    item_caps[i] = card + " " + item_caps[i]
                break
    # T170（2026-11-24）：指称形态由**代码**保证唯一——每个 character 项的 caption 必须
    # 含它自己的模型侧标签（`the primary adult character` 这类中性指代）。模型偶尔改写成
    # 「short black hair, adult male…」这类描述式指称 ⇒ 同一轮里同一角色出现多种形态，
    # 下游无法判断是不是同一个人。这里缺则前置标签（不改写句子），已有则逐字不动。
    for i, e in enumerate(entities):
        if e.get("label") != "character":
            continue
        label = str(e.get("name") or "").strip()
        caption = item_caps[i] if i < len(item_caps) else ""
        # 只有 ASCII 标签才前置：判据自造的未登记名字（中文）不得被塞进英文稿。
        if label and label.isascii() and label.lower() not in caption.lower():
            item_caps[i] = f"{label}: {caption}".strip()
    out = {
        "summary": {"canvas": "single", "caption": summary},
        "items": [
            {"label": e["label"], "caption": item_caps[i], "bbox": e["bbox"]}
            for i, e in enumerate(entities)
        ],
        "bbox_coord_space": "abs_centralized",
        "bbox_format": "yxyx",
    }
    # 第 144 刀审核闸（2026-11-22 用户定案「先审核再提交」）：条目权威=暗黄色长发，
    # 成稿不得残留冲突发色——LLM 自创的 black/jet-black hair 与外貌卡并存时，
    # 模型渲染黑黄随机（真机实锤）。提交前机械统一为条目色（零 LLM 成本）。
    # ⚠ T172（2026-11-24）校正：旧实现**无条件**把 `black hair` 改成 `dark yellow hair`，
    #   条目本来就是黑发的角色也被染黄，而且与 `_visual_fact_errors`（期望
    #   `glossy jet-black hair` 逐字在场）自相矛盾 ⇒ 英文成稿永远过不了自己的外貌闸。
    #   现在只看**条目原文**：条目写暗黄且没写黑/漆黑才统一；其余一律不动（单一事实源）。
    source_hair = restore_jailbreak(_cn(scene.get("appearance")))
    hair_override = ""
    if "暗黄" in source_hair and not re.search(r"漆黑|黑发|黑色|乌黑", source_hair):
        hair_override = "dark yellow hair"
    summary_obj = out["summary"]
    if isinstance(summary_obj, dict):
        cap = summary_obj.get("caption")
        if isinstance(cap, str) and hair_override:
            summary_obj["caption"] = re.sub(
                r"(jet-black|black) hair", hair_override, cap)
    items_obj = out["items"]
    if isinstance(items_obj, list):
        for it in items_obj:
            if isinstance(it, dict) and isinstance(it.get("caption"), str) and hair_override:
                it["caption"] = re.sub(
                    r"(jet-black|black) hair", hair_override, it["caption"])
    return json.dumps(out, ensure_ascii=False)


def _card_phrases(card: str) -> list[str]:
    """从外貌卡提取英文短语（判重用）。"""
    body = card.split("—", 1)[-1].rstrip(".").strip()
    return [p.strip() for p in body.split(",") if p.strip()]


def _pov_clean_captions(scene: Mapping[str, object],
                        captions: _Captions) -> _Captions:
    """第 147 刀：布局 JSON 的成稿级 POV 处理（幂等；非第一人称 ⇒ 原样）。

    布局通道不经过 `_render._errors`，所以这里逐段：剔矛盾机位短语 → 补 POV 声明。
    只动封闭词表命中的短语，不改写句子、不发明机位（用户 2026-11-22 已否决反推机位）。
    """
    if str(scene.get("viewpoint") or "").strip() != "first_person":
        return captions
    # 声明只加在 summary 上：item caption 描述的是**局部区域**，逐条加 POV 前缀既重复
    # 又会让区域描述失真（真机 MOSS 布局每个 item 是一个 bbox 区域的文字）。
    return {
        "summary": pov_ensure_declaration(
            pov_local_repair(captions["summary"], scene), scene),
        "items": [pov_local_repair(caption, scene) for caption in captions["items"]],
    }


def generate_layout(profile: str,
                    *,
                    model_scene: Mapping[str, object],
                    fact_scene: Mapping[str, object],
                    generate_text,
                    diagnostics: dict[str, object] | None = None,
                    allow_repair: bool = True,
                    preset_wrap=None) -> str:
    """moss_caption 的布局 JSON 编译入口（替代散文流）。

    T170（2026-11-24）：两个载荷**必须分开传**，且都是关键字实参（防止按位置传错）：
    · `model_scene` = `_scene_for_model()` 的产物（已匿名化/已摘叙事者/已去结构化侧信道）
      —— 只有它进 system/user，模型看到的每个角色指称都来自这一份；
    · `fact_scene` = `_scene_for_facts()` 的产物（含真名）—— 只用于字段账本、事实验收与
      NSFW 覆盖统计，**不进模型 prompt**。入口第一件事就是断言模型侧不带真名。

    preset_wrap(system)->str：防拦截预设包装（调用方注入；None=本机模型不套）。
    流程：骨架 → LLM 填文字 → 解析提取 → 代码重组装 → 校验（结构由构造保证，
    只验文字质量）→ 不合格带错重写一次 → 仍不行落确定性文字（结构不空）。
    """
    assert_model_payload(model_scene, fact_scene)
    report = diagnostics if diagnostics is not None else {}
    report.clear()
    report.update({"strategy": "direct", "mode": "layout_json"})
    entities = _entities(model_scene)
    system = _system(model_scene, entities)
    if preset_wrap is not None:
        try:
            system = preset_wrap(system)
        except Exception:  # noqa: BLE001 预设组装失败不阻断
            pass
    user = _user(model_scene)
    raw = generate_text(system, user)
    captions = _extract_captions(raw, entities)
    if captions is None:
        report["first_errors"] = ["LLM 稿不可解析或实体数不齐"]
        if allow_repair:
            repair = (
                f"{user}\n\n上次输出未通过：必须输出与实体清单数量一致的 JSON 对象"
                "（summary.caption + items[].caption），不要 bbox、不要围栏、不要解释。"
                f"\n上次输出：{raw[:800]}"
            )
            raw2 = generate_text(system, repair)
            captions = _extract_captions(raw2, entities)
            report["repair_attempted"] = True
    if captions is None:
        captions = _deterministic_captions(model_scene, entities)
        report["strategy"] = "fallback"
    # 第 147 刀（2026-11-22 用户定案「所有提示词模版都要能套第一人称」）：
    # 布局 JSON 通道不经过 `_render._errors`，成稿级 POV 审计在这里落一次 ——
    # ① 确定性剔除与眼位矛盾的机位短语、补正向 POV 声明（`_pov_clean_captions`）；
    # ② 仍留 `the camera…` 这类第三方镜头元语言 ⇒ 带错重写一次（与外貌修复同一通道）。
    captions = _pov_clean_captions(model_scene, captions)
    pov_found = pov_violations(
        profile, captions["summary"] + " " + " ".join(captions["items"]), fact_scene)
    # T174-2（2026-11-25）：观测**无条件**落盘，重写仍只在 `allow_repair` 时做。
    # 生产走 `allow_repair=False`（`agency_scene_comfy` 逐镜链）；旧实现把 `pov_found`
    # 写在重写分支里 ⇒ 违规被检出后静默丢弃，trace 里永远看不到它在发生。
    # 红线：报告字段不在所有返回路径上赋值，它就不是观测，是谎言。
    if pov_found:
        report["pov_found"] = list(pov_found)
    if pov_found and allow_repair:
        repair = (
            f"{user}\n\n上次输出的机位与第一人称视角矛盾：{'；'.join(pov_found)}。"
            "镜头就是叙事者本人的眼睛，只能写从这个眼位看得见的东西；"
            "summary 与每个 character 项的 caption 都要以 `First-person view` 开头，"
            "不得出现 the camera／from behind／side view／from above 这类外部机位描述。"
            f"\n上次输出：{raw[:800]}"
        )
        raw3 = generate_text(system, repair)
        captions3 = _extract_captions(raw3, entities)
        if captions3 is not None:
            captions = _pov_clean_captions(model_scene, captions3)
            report["pov_repaired"] = True
    # 条目映射的英文事实闸（2026-11-22 接既有底层逻辑）：条目中文外貌经
    # _VISUAL_FACT_RULES 映射的英文短语必须在成稿里落实；缺失 ⇒ 带清单修复重写一次。
    # 仍缺也不致命——assemble 的外貌卡机械前置保证条目属性必然在交付 JSON 里。
    concat = captions["summary"] + " " + " ".join(captions["items"])
    missing = _missing_visual_facts(concat, fact_scene)
    if missing:
        report["appearance_missing"] = list(missing)
        if allow_repair:
            repair = (
                f"{user}\n\n上次输出未落实条目外貌：{'；'.join(missing)}。"
                "请把这些属性逐字写进 summary 或对应 item 的 caption（英文），其余内容不变。"
                f"\n上次输出：{raw[:800]}"
            )
            raw2 = generate_text(system, repair)
            captions2 = _extract_captions(raw2, entities)
            if captions2 is not None:
                captions = captions2
                report["appearance_repaired"] = True
    out = pov_finalize(assemble(model_scene, captions, entities), fact_scene)
    report["prompt_chars"] = len(out)
    # T172 补（2026-11-25）：交付语言由 `PROFILE_DELIVERY` 单一真源声明，本通道必须
    # 同口径执行。此前只删掉了「必须中文」的旧判据，却没有补「必须英文」的新判据
    # ⇒ LLM 偶发在 `Palette:` 之类位置写中文注释时**没有任何观测**（真机实测 1/13 镜）。
    # 只观测不重写：中文注释不影响画面语义，为此多花一次 LLM 往返不划算。
    if delivery_language(profile) == "en" and _CJK_RE.search(out):
        report["cjk_chars"] = len(_CJK_RE.findall(out))
    # T174-4：外貌卡含全身属性、而本帧景别是局部/特写 ⇒ 记一次（只观测，不改稿）。
    framing_text = str(
        model_scene.get("shot_framing") or model_scene.get("composition") or ""
    )
    if _TIGHT_FRAMING_RE.search(framing_text) and _FULL_BODY_ATTR_RE.search(out):
        report["appearance_framing_conflict"] = framing_text[:60]
    # 第 163 刀（T9）：NSFW 完整性**只观测**——正文写了的行为组，成稿还剩几组。
    # 第 167 刀：`coverage()` 默认只算 **state 档**（图片能表达的定格事实）；过程动作归视频链。
    # ⚠ 只在 nsfw 帧统计；不判死、不触发 repair、不改 `out`。
    # ⚠ 这里是 **moss 的早返回分支**（`_render.generate` 走不到它尾部那句赋值），所以
    #   report 必须在这里写；散文路径在 `_render.generate` 里另写一次同名字段。
    if str(fact_scene.get("rating") or "").strip().lower() == "nsfw":
        from app.services import nsfw_coverage
        report["nsfw_coverage"] = nsfw_coverage.coverage(
            str(fact_scene.get("narrative") or ""), out)
    return out
