"""Read the story's spaces before asking for the shots inside each one."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import re

from app.services import scene_card, scene_illustration, structured_output

_BOUNDARY = re.compile(r'「[^」]*」|『[^』]*』|“[^”]*”|"[^"\n]*"|[，,。！？!?；;\n]+')
_STRING = {"type": "string"}
_INDEX = {"type": "integer", "minimum": 0}

SPACES_SYSTEM = (
    "你是美术勘景员。通读小说片段，列出去重的实地场景图清单，每处只列一次。"
    "一处空间要有独立的地面或通路以及能定义范围的墙、门、地形或遮挡。"
    "门外的等候区、遮挡后的入口通道、通道尽头的主要房间可能是三处。"
    "即使正文只展示深处陈设，也要判断陈设所在的独立空间。石桌、碑、床、灶和景别都不是独立空间，"
    "把同一室内的物件合列。地下水或隔着墙看到的景物是空间特征，只有镜头和动作实际进入那里才另列。"
    "台词里的远处、设想、预兆或复述不另建布景。返回也不重复列。同一空间没有离开就不重分。"
    "地点名用真实可拍的小地点，避免只写整个庄园、整座山或某处内部。"
    "只输出一个 JSON 对象，places 数组的每条有 locale（地点名）和 landmarks（正文里的地标）。未披露地点可用空名称。"
)

_REVIEW_PLACES = (
    "复核未排镜的空场景清单。逐个检查正文中的跨越、入口和连续通路，找有没有独立连接区被归进了前后的房间。"
    "当入口两边各有自己的地面、局部活动和视线时，分别列图；有过门或有桥道连接两个活动区时，"
    "检查中间的过渡空间是否也需要独立取景。镜头方向、同一室的石碑与家具不另建空间。"
    "保留已经明确的空间，不增加对白里提及的地点。只回 JSON，places 数组，"
    "每个元素有 locale（已有地点名或补入的实体空间名）、kind（outdoor、cave、indoor、unknown）和 "
    "landmarks（只描述该空间的英语短语）。若在岩洞内仍能看到外面水幕，当前空间的 kind 是 cave。"
)
VISITS_SYSTEM = (
    "输入是去重的实地场景清单与编号原文。按故事顺序，只标人物实际所在或正在展示的空间改变。"
    "在进出门、穿过遮挡、离开通路抵达另一活动区域时切换。动作起跳或跨过边界从出发侧拍，"
    "下一处从越过后的第一个可见事实开始。只靠近道具或改变机位时保持所处空间。"
    "人物回来和原来等候的人对话，沿用出发侧的同一个 place；台词复述某处时保持说话者所在处。"
    "全段覆盖，从 0 开始。只能用清单给出的 place 数字，所有列出的地方至少出现一次。"
    "结束前从后往前检查：有没有返回、原路出去、与等候的人会合、再一次进去。"
    "这些访问要重复使用原编号，不能用第一次进入一直覆盖到结局。"
    "只输出一个 JSON 对象，spaces 数组每个元素有 start（该处第一条正文的整数编号）和 place（清单里的整数编号）。"
)

@dataclass(frozen=True)
class Unit:
    start: int
    end: int


@dataclass(frozen=True)
class Visit:
    start: int
    end: int
    locale: str
    kind: str
    landmarks: str


def units(text: str) -> list[Unit]:
    """Number exact source slices at clause boundaries without cutting quoted speech."""
    result = []
    cursor = 0
    boundaries = [match.end() for match in _BOUNDARY.finditer(text) if match[0][0] not in '「『“"']
    for end in [*boundaries, len(text)]:
        if text[cursor:end].strip():
            result.append(Unit(cursor, end))
        cursor = end
    return result


def numbered(text: str, source: list[Unit], start: int, end: int) -> str:
    return "\n".join(f"[{i}] {text[source[i].start:source[i].end].strip()}" for i in range(start, end))


def _schema(name: str, key: str, row: dict) -> dict:
    return {"type": "json_schema", "json_schema": {"name": name, "schema": {
        "type": "object", "properties": {key: {"type": "array", "items": row}},
        "required": [key], "additionalProperties": False,
    }}}


PLACES_FORMAT = _schema("story_places", "places", {
    "type": "object", "properties": {"locale": _STRING, "landmarks": _STRING},
    "required": ["locale", "landmarks"], "additionalProperties": False,
})
REVIEW_PLACES_FORMAT = _schema("review_story_places", "places", {
    "type": "object", "properties": {"locale": _STRING, "landmarks": _STRING,
                                     "kind": {"type": "string", "enum": ["outdoor", "cave", "indoor", "unknown"]}},
    "required": ["locale", "landmarks", "kind"], "additionalProperties": False,
})
VISITS_FORMAT = _schema("story_spaces", "spaces", {
    "type": "object", "properties": {"start": _INDEX, "place": _INDEX},
    "required": ["start", "place"], "additionalProperties": False,
})


def _places(raw: str) -> list[dict[str, str]]:
    data = structured_output.parse_object(raw).get("places")
    if not isinstance(data, list) or not data:
        raise ValueError("缺少实地场景清单")
    places: dict[str, dict[str, str]] = {}
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("locale"), str):
            raise ValueError("实地场景名称无效")
        locale = item["locale"].strip()[:80]
        key = scene_card.scene_location_identity(locale)
        if key not in places:
            brief = str(item.get("landmarks") or "").strip()
            kind = str(item.get("kind") or "")
            places[key] = {"locale": locale, "landmarks": brief[:260] if brief.isascii() else "",
                           "kind": kind if kind in ("outdoor", "cave", "indoor") else "unknown"}
    return list(places.values())


def visits(raw: str, count: int, places: list[dict[str, str]]) -> list[Visit]:
    data = structured_output.parse_object(raw).get("spaces")
    if not isinstance(data, list) or not data:
        raise ValueError("缺少空间清单")
    starts: list[int] = []
    ordered: list[int] = []
    used: set[int] = set()
    for item in data:
        start = item.get("start") if isinstance(item, dict) else None
        place = item.get("place") if isinstance(item, dict) else None
        if (type(start) is not int or not 0 <= start < count or type(place) is not int or not 0 <= place < len(places)
                or (starts and start <= starts[-1])):
            raise ValueError("空间边界编号无效")
        used.add(place)
        if ordered and place == ordered[-1]:
            continue
        starts.append(start)
        ordered.append(place)
    if starts[0] != 0:
        raise ValueError("空间清单缺少开头")
    if unused := set(range(len(places))) - used:
        raise ValueError("到访清单缺少这些编号：" + "、".join(f"{i} {places[i]['locale']}" for i in sorted(unused)))
    return [Visit(start, end, **places[place])
            for start, end, place in zip(starts, [*starts[1:], count], ordered, strict=True)]


def beat_format() -> dict:
    fields = scene_illustration.storyboard_response_format(scene_linked=True)["json_schema"]["schema"]
    existing = fields["properties"]["anchors"]["items"]["properties"]["video_beats"]["items"]["properties"]
    properties = {key: value for key, value in existing.items() if key not in ("source", "locale")}
    properties.update(start=_INDEX, subjects={"type": "array", "items": _STRING})
    layout = _schema("scene_space_beats", "beats", {
        "type": "object", "properties": properties,
        "required": ["start", "subjects", "duration_s", "cut", "framing", "camera_position",
                     "camera_motion", "video_action", "sound_cue", "viewpoint", "focus", "wardrobe"],
        "additionalProperties": False,
    })
    layout["json_schema"]["schema"]["properties"]["beats"].update(minItems=1, maxItems=4)
    return layout


def _make_clips(text: str, source: list[Unit], visit: Visit, raw: str) -> list[dict]:
    data = structured_output.parse_object(raw).get("beats")
    if not isinstance(data, list) or not data:
        raise ValueError("缺少空间内节拍")
    by_index: dict[int, dict] = {}
    for beat in data:
        if not isinstance(beat, dict) or not str(beat.get("video_action") or "").strip():
            continue
        index = beat.get("start")
        if type(index) is not int or not visit.start <= index < visit.end:
            raise ValueError("节拍编号越界")
        if index in by_index and by_index[index] != beat:
            raise ValueError("同一正文编号分配了不同的节拍")
        by_index[index] = beat
    if visit.start not in by_index:
        raise ValueError("节拍缺少开头")
    indices = sorted(by_index)
    clips: list[dict] = []
    groups: list[list[tuple[int, int, dict, list[str]]]] = [[]]
    seconds = 0
    for start, end in zip(indices, [*indices[1:], visit.end], strict=True):
        raw_beat = by_index[start]
        begin, finish = source[start].start, source[end - 1].end
        beat = scene_illustration._normalize_video_beats([raw_beat])[0]
        beat["source"] = text[begin:finish].strip()
        beat.pop("sources", None)
        beat.pop("locale", None)
        cast = raw_beat.get("subjects")
        subjects = [name.strip() for name in cast if isinstance(name, str) and name.strip()] if isinstance(cast, list) else []
        if groups[-1] and (len(groups[-1]) == 4 or seconds + beat["duration_s"] > 15):
            groups.append([])
            seconds = 0
        groups[-1].append((begin, finish, beat, subjects))
        seconds += beat["duration_s"]
    for group in groups:
        begin, finish = group[0][0], group[-1][1]
        window = text[begin:finish].strip()
        anchor, closing = window[:36].rstrip(), window[-36:].lstrip()
        offset = text.index(anchor, begin, finish) + len(anchor)
        clips.append({
            "anchor": anchor, "anchor_offset": offset, "clip_end": closing,
            "scene_source_span": (begin, finish), "locale": visit.locale, "image_timing": "scene",
            "scene_space": {"kind": visit.kind, "landmarks": visit.landmarks},
            "shot_type": "cut", "framing": group[0][2]["framing"], "video_beats": [part[2] for part in group],
            "subjects": list(dict.fromkeys(name for part in group for name in part[3])),
        })
    return clips


def plan(
    text: str, *, context: str, camera_rules: str,
    chat: Callable[[str, str, dict, int], str],
    on_spaces: Callable[[list[Visit]], None],
) -> list[dict]:
    source = units(text)
    if not source:
        return []
    inventory_user = numbered(text, source, 0, len(source))
    raw_places = chat(SPACES_SYSTEM, inventory_user, PLACES_FORMAT, 1600)
    places = _places(raw_places)
    reviewed_places = chat(_REVIEW_PLACES, f"{inventory_user}\n\n待复核空间\n{raw_places}", REVIEW_PLACES_FORMAT, 1600)
    refined_places = _places(reviewed_places)
    if len(refined_places) >= len(places):
        places = refined_places
    place_list = "\n".join(f"{i} {place['locale']} · {place['landmarks']}" for i, place in enumerate(places))
    route_user = f"空间清单\n{place_list}\n\n编号原文\n{inventory_user}"
    try:
        route = chat(VISITS_SYSTEM, route_user, VISITS_FORMAT, 1800)
        inventory = visits(route, len(source), places)
    except ValueError as exc:
        route = chat(VISITS_SYSTEM, f"{route_user}\n上次未通过：{exc}", VISITS_FORMAT, 1800)
        inventory = visits(route, len(source), places)
    if len(places) > 1:
        # 校对整段移动顺序，空间 ID 仍来自第一步。对白中的地点不改变镜头位置。
        reviewed_route = chat(
            VISITS_SYSTEM + "这次校对已有路线。专查每次离开、返回原来人群和重新进入。"
            "校对末段的行动发生在哪里，避免整段尾部都沿用第一次进去的位置。输出完整路线。",
            f"{route_user}\n\n待校对路线\n{route}", VISITS_FORMAT, 1800,
        )
        inventory = visits(reviewed_route, len(source), places)
    on_spaces(inventory)
    contract = (
        "当前场景已经由勘景确定。只为这个空间排镜，保持事件和说话顺序。"
        "只返回 {\"beats\":[{\"start\":编号,\"subjects\":[\"名字\"],...}]}。"
        "start 对应本空间正文编号，第一拍为提供的首编号，后续 start 递增；最后一拍必须演到本空间末尾。"
        "每个编号至多一次。最多出 4 拍，重复描述合并进同一拍，禁止输出逐句流水账和占位拍。"
        "每拍 1–8 秒。subjects 是该拍实际可见的人物，画环境可留空。"
        "不用抄原文或重写地点。关键对白写明说话者和一句可听的短台词。"
        "wardrobe 无证据时用空数组，确有变化时附本拍原句。只拍当前地点能看到或听到的事情。"
    )
    layout = beat_format()
    clips = []
    for visit in inventory:
        user = f"{context}\n当前空间：{visit.locale or '正文未命名'}\n{numbered(text, source, visit.start, visit.end)}"
        try:
            beats = _make_clips(text, source, visit, chat(contract + camera_rules, user, layout, 3000))
        except ValueError as exc:
            retry = f"{user}\n上次未通过：{exc}。按给定首编号和本段内容输出。"
            beats = _make_clips(text, source, visit, chat(contract + camera_rules, retry, layout, 3000))
        clips.extend(beats)
    return clips
