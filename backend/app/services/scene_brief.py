"""整图视觉描述（scene brief）：一次全图 VLM 调用，产出"整场在发生什么"。

为什么需要它（2026-11-18）：GBC 是**对象优先**的链路——实体来自标签、每个实体只看自己的
裁剪框、提示词还明令「不得引用画面其他元素」。于是"谁碰谁、观者的身体从哪入画、哪里被裁切、
发生什么事"这类**没有实体可挂**的事实，全链没有任何载体。

🔴 两条硬规矩（都是真机踩出来的）：
1. **不给它看标签**。第一版把 tags 写进 query，模型照着 `sex_from_behind` 描述成"从后面"，
   而原图是面对镜头的胸交——视觉观察一旦被标签污染，就等于又复制了一份标签。
   现在它只看图；标签对账改在 `classify()` 里用代码做（确定性）。
2. **产物只进文字层**：`unlisted` / `absent` 只用于提示与告警，永不产生实体、不产生坐标。

失败策略：任何异常返回 None，调用方降级回纯标签提示，不阻断主链。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.services import llm as _llm, vlm_batch

SYSTEM = (
    "你是插画的整图观察员。只看这张图，输出一个 JSON 对象，只写**实际可见**的内容，"
    "不推测画外、不补设定、不写质量词与画风词。不要假设图里应该有谁——只写你真的看见的。\n"
    "字段（键固定，值一律英文）：\n"
    "scene：一句话说清这是什么场面（几个人、各自在哪、在做什么、身体朝向谁）。\n"
    "actors：画面里的人物，每项 {\"who\": 人物名词(girl/boy/man/woman…), "
    "\"where\": 用九宫格写位置(top-left/top-right/center/bottom-left/bottom-right…), "
    "\"doing\": 动作与朝向（面向镜头还是背对）, "
    "\"partial\": 只入局部时写清露出的是哪个部位(hip/thigh/hand…)，全身入画写 \"\"}。"
    "只写能看见的人——**哪怕只露出一块胯或一条大腿，只要它属于另一个人，就要单独列一条**，"
    "不要并进画面主体的描述里。\n"
    "pov_body：属于**观者（镜头角色）**的身体部件，每项 {\"part\": 部件, \"side\": 从画面哪一侧"
    "入画, \"owner\": \"viewer\"}。只有确实看到观者身体时才写。\n"
    "contact：身体接触，每项 {\"a\": 部件, \"b\": 部件, \"verb\": 动作, "
    "\"where\": 在画面哪个方位}，例如 "
    "{\"a\": \"hips\", \"b\": \"hips\", \"verb\": \"pressed against\", "
    "\"where\": \"bottom-left\"}。\n"
    "occlusion：被画面边缘裁掉或被他物遮住的部分。\n"
    "objects：画面里看得见的**具体物体**（服饰/道具/家具，最多 12 条），不要列颜色、发型、"
    "表情、光线、肤色这类属性。\n"
    "只输出一个 JSON 对象，不要 Markdown 代码块、不要解释。"
)

_MAX_OBJECTS = 12
_GENERIC_PERSON_WORDS = frozenset({"person", "people", "human", "humans"})
_PERSON_GROUPS = (
    frozenset({"girl", "girls", "woman", "women", "female", "lady"}),
    frozenset({"boy", "boys", "man", "men", "male", "guy"}),
    frozenset({"child", "children"}),
    _GENERIC_PERSON_WORDS,
)
_PERSON_WORDS: frozenset[str] = frozenset().union(*_PERSON_GROUPS)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _norm(name: object) -> str:
    return re.sub(r"[\s-]+", "_", str(name).strip().lower())


def _phrase(text: str) -> str:
    """标签/短语 → 可比较的自然词形（去括号限定、下划线转空格、压空白）。"""
    value = re.sub(r"\s*\(.*?\)", "", str(text).replace("_", " ")).strip().lower()
    return re.sub(r"\s+", " ", value)


def _covers(phrase: str, text: str) -> bool:
    """phrase 是否出现在 text 里（整词）。"""
    return bool(phrase) and bool(re.search(r"\b" + re.escape(phrase) + r"\b", text, re.I))


def parse(raw: str) -> dict | None:
    """模型输出 → 原始 scene（不含标签对账）；取不到 JSON 返回 None。"""
    text = _text(raw)
    if not text:
        return None
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    actors: list[dict] = []
    for entry in data.get("actors") or []:
        if not isinstance(entry, dict):
            continue
        who = _text(entry.get("who"))
        if who:
            actors.append({"who": who, "where": _text(entry.get("where")),
                           "doing": _text(entry.get("doing")),
                           "partial": _text(entry.get("partial"))})
    contacts: list[dict] = []
    for entry in data.get("contact") or []:
        if not isinstance(entry, dict):
            continue
        a, b = _text(entry.get("a")), _text(entry.get("b"))
        if a and b:
            contacts.append({"a": a, "b": b, "verb": _text(entry.get("verb")),
                             "where": _text(entry.get("where"))})
    pov: list[dict] = []
    for entry in data.get("pov_body") or []:
        if not isinstance(entry, dict):
            continue
        part = _text(entry.get("part"))
        if part:
            pov.append({"part": part, "side": _text(entry.get("side")), "owner": "viewer"})
    objects = [item for item in (_text(v) for v in data.get("objects") or [])
               if item][:_MAX_OBJECTS]
    scene = {
        "scene": _text(data.get("scene")),
        "actors": actors,
        "pov_body": pov,
        "contact": contacts,
        "occlusion": [t for t in (_text(v) for v in data.get("occlusion") or []) if t],
        "objects": objects,
    }
    if not any(scene[key] for key in ("scene", "actors", "pov_body", "contact", "objects")):
        return None
    return scene


def classify(scene: dict | None, tags: object) -> dict | None:
    """视觉观察 × 标签 → 对账结果（确定性，不让模型自己比）。

    - `unlisted`：画面上看见、但标签里没有的具体物体 ⇒ 标签漏了（建议补标签）
    - `absent`：标签里有、但画面里没有任何 actor 对应的人物 ⇒ 画面里看不到（别硬写）
    """
    if not scene:
        return None
    phrases = [_phrase(tag) for tag in tags] if isinstance(tags, (list, tuple)) else []
    phrases = [p for p in phrases if p]
    unlisted = [obj for obj in scene.get("objects") or []
                if not any(_covers(_phrase(obj), phrase) or _covers(phrase, _phrase(obj))
                           for phrase in phrases)]
    actor_text = " ".join(_phrase(actor["who"]) for actor in scene.get("actors") or [])
    absent: list[str] = []
    for tag in tags if isinstance(tags, (list, tuple)) else []:
        name = _norm(tag)
        name = re.sub(r"^\d+\+?", "", name)
        name = re.sub(r"^multiple_", "", name)
        base = name.rstrip("s") or name
        if base not in _PERSON_WORDS:
            continue
        aliases = next(group for group in _PERSON_GROUPS if base in group)
        # 缺席告警不判断年龄或身份；泛称人物也不足以证明某类人物不在场。
        aliases = (_PERSON_WORDS if base in _GENERIC_PERSON_WORDS
                   else aliases | _GENERIC_PERSON_WORDS)
        if not any(_covers(alias, actor_text) for alias in aliases):
            absent.append(base)
    out = dict(scene)
    out["unlisted"] = unlisted[:_MAX_OBJECTS]
    out["absent"] = list(dict.fromkeys(absent))
    return out


def describe(image_path: Path | str, *, base_url: str, api_key: str,
             model: str, proxy: str = "") -> dict | None:
    """跑一次整图观察（**只给图，不给标签**）；任何失败返回 None。"""
    from langchain_core.messages import HumanMessage, SystemMessage

    data_uri = vlm_batch.file_to_datauri(image_path)
    if not data_uri:
        return None
    try:
        chat = _llm.build_model(base_url, api_key, model, 0.2, False,
                                proxy=proxy, max_tokens=900)
        resp = chat.invoke([SystemMessage(content=SYSTEM), HumanMessage(content=[
            {"type": "text", "text": "请输出 JSON。"},
            {"type": "image_url", "image_url": {"url": data_uri}},
        ])])
    except Exception:  # noqa: BLE001 [EXC-留痕] 整图观察是增强项，失败必须降级而不是阻断
        return None
    return parse(_llm.flatten_content(resp.content))


def render(scene: dict) -> str:
    """scene → digest 里的一段中文说明（英文事实原样保留，便于模型直接抄词）。"""
    lines: list[str] = []
    if scene.get("scene"):
        lines.append("场面：" + scene["scene"])
    for actor in scene.get("actors") or []:
        parts = [actor.get("where"), actor.get("doing")]
        if actor.get("partial"):
            parts.append("局部入画：" + actor["partial"])
        lines.append(f"人物 {actor['who']}：" + "；".join(p for p in parts if p))
    for body in scene.get("pov_body") or []:
        side = f"（从{body['side']}入画）" if body.get("side") else ""
        lines.append(f"观者身体：{body['part']}{side}，归属观者本人")
    for contact in scene.get("contact") or []:
        where = f"（{contact['where']}）" if contact.get("where") else ""
        lines.append(f"接触：{contact['a']} — {contact['verb']} — {contact['b']}{where}")
    for occl in scene.get("occlusion") or []:
        lines.append("裁切/遮挡：" + occl)
    return "\n".join(lines)
