"""场景卡（scene_card）：从正文场景窗口确定性提取空间构图信息（2026-11-12）。

目标不是写一句场景提示词，而是先把「这个场景里有什么、各在哪、光从哪来、机位怎么站」
抽成可审计的结构，再交给文生图生成**空场景环境图**。本模块纯函数、0 LLM：
- 只认正文里写出的建筑/陈设/方位/光线/颜色；
- 没有方位的固定物标 `unspecified`，不猜；
- 机位缺失时给 establishing shot 默认值并标 `inferred`；
- `build_scene_prompt` 使用斜俯全景；按用途补充的布景与正文事实分别编写。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Sequence

_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")

# 地点类型：先匹配长词，避免「礼堂」被「厅」抢走。
_SPACE_TYPES: tuple[tuple[str, str], ...] = (
    ("洞内", "natural rock cave"), ("岩洞", "natural rock cave"), ("石洞", "natural rock cave"),
    ("洞天", "natural rock cave"), ("石窟", "natural rock cave"), ("洞穴", "natural rock cave"),
    ("洞窟", "natural rock cave"), ("石室", "stone chamber"), ("石房", "stone chamber"),
    ("瀑布", "outdoor waterfall and rocky terrain"), ("山脚", "outdoor mountain foothills"),
    ("山林", "forested outdoor terrain"), ("河岸", "outdoor riverbank"),
    ("旧仓库", "warehouse"), ("仓库", "warehouse"), ("礼堂", "ceremony hall"),
    ("教堂", "chapel"), ("卧室", "bedroom"), ("房间", "room"),
    ("庭院回廊", "courtyard with a covered walkway"), ("庭院", "courtyard"),
    ("走廊", "corridor"), ("过道", "corridor"),
    ("花园", "garden"), ("街巷", "alley"), ("街道", "street"),
    ("车厢", "train carriage"), ("船舱", "ship cabin"), ("办公室", "office"),
    ("教室", "classroom"), ("酒吧", "bar"), ("淋浴间", "shower room"),
    ("浴室", "bathroom"), ("卫生间", "bathroom"), ("盥洗室", "bathroom"),
    ("主卧", "primary bedroom"), ("次卧", "secondary bedroom"),
    ("客厅", "living room"), ("书房", "study"), ("餐厅", "dining room"),
    ("厨房", "kitchen"), ("大厅", "hall"), ("地下室", "basement"),
    ("阁楼", "attic"), ("码头", "dock"), ("车站", "station"),
    ("沙丘", "desert dunes"), ("沙漠", "desert"), ("海面", "open sea"),
    ("战壕", "outdoor trench"),
)

# 建筑固定结构。
_ARCHITECTURE: tuple[tuple[str, str], ...] = (
    ("侧门", "side door"), ("门框", "door frame"), ("木门", "wooden door"),
    ("大门", "main door"), ("门口", "doorway"), ("拱门", "archway"),
    ("窗户", "window"), ("窗", "window"), ("墙壁", "wall"), ("墙", "wall"),
    ("岩壁", "rock wall"), ("石壁", "rock wall"), ("山崖", "cliff face"),
    ("房梁", "ceiling beam"), ("横梁", "beam"), ("柱子", "pillar"),
    ("台阶", "steps"), ("木阶", "steps"), ("楼梯", "staircase"), ("地板", "floor"),
    ("天花板", "ceiling"), ("帷幔", "drapery"), ("窗帘", "curtain"),
    ("吊灯", "chandelier"), ("壁灯", "wall lamp"), ("烛台", "candlestick"),
    ("栏杆", "railing"), ("梯子", "ladder"), ("壁炉", "fireplace"),
    ("布面隔板", "fabric cubicle partitions"), ("荧光灯", "fluorescent ceiling lights"),
)

# 可移动但固定摆位的陈设/道具。
_FIXED_PROPS: tuple[tuple[str, str], ...] = (
    ("半圆形镜面", "large upright semicircular glass display"),
    ("透明隔面", "full-height upright transparent partition"),
    ("救生艇", "lifeboat with a long open hull and visible interior"),
    ("临时救生筏", "small makeshift flotation raft"), ("木筏", "flat wooden raft"),
    ("铁板桥", "iron plate footbridge"), ("石床", "stone bed"), ("石凳", "stone seats"),
    ("石碣", "upright stone tablet"), ("石碗", "stone bowls"), ("石盆", "stone basins"),
    ("樽罍", "ceramic vessels"), ("石案", "stone worktable"),
    ("石灶", "stone hearth"), ("锅灶", "hearth"), ("格子间", "cubicles"), ("工位", "workstations"),
    ("显示器", "computer monitors"), ("键盘", "keyboards"), ("滚轮椅", "rolling office chairs"),
    ("账单", "paper bills"), ("便签", "sticky notes"), ("文件架", "document trays"),
    ("木板台", "wooden platform"), ("台子", "platform"), ("高台", "platform"), ("舞台", "stage"),
    ("红毯", "red carpet"), ("地毯", "carpet"), ("长桌", "long table"),
    ("桌子", "table"), ("床头柜", "nightstand"), ("柜子", "cabinet"),
    ("铜水盆", "copper water basins"),
    ("床", "bed"), ("镜子", "mirror"), ("花桶", "flower bucket"),
    ("花篮", "flower basket"), ("长椅", "bench"), ("十字架", "cross"),
    ("祭坛", "altar"), ("蜡烛", "candles"), ("白纱", "white drapery"),
    ("花环", "flower garland"), ("屏风", "folding screen"),
    ("玻璃隔断", "glass partition"), ("花洒", "showerhead"), ("浴缸", "bathtub"),
    ("洗手台", "washbasin"), ("炉灶", "stove"), ("灶台", "stove"),
    ("水槽", "sink"), ("橱柜", "kitchen cabinet"), ("冰箱", "refrigerator"),
)

# 方位：长词优先。
_POSITIONS: tuple[tuple[str, str], ...] = (
    ("左侧", "left"), ("左边", "left"), ("左方", "left"), ("左面", "left"),
    ("右侧", "right"), ("右边", "right"), ("右方", "right"), ("右面", "right"),
    ("正当中", "center"), ("中央", "center"), ("中间", "center"), ("正中", "center"),
    ("尽头", "back"), ("深处", "back"), ("门口", "entrance"),
    ("入口", "entrance"), ("门前", "entrance"), ("窗边", "window side"),
    ("窗前", "window side"), ("墙角", "corner"), ("上方", "upper area"),
    ("顶部", "upper area"), ("顶上", "upper area"), ("下方", "lower area"),
    ("地面", "lower area"), ("脚下", "lower area"), ("两侧", "both sides"),
    ("对面", "opposite"), ("前面", "foreground"), ("前方", "foreground"),
    ("面前", "foreground"), ("后面", "background"), ("后方", "background"),
    ("背后", "background"),
)

_LIGHT_SOURCES: tuple[tuple[str, str], ...] = (
    ("吊灯", "chandelier"), ("烛光", "candlelight"), ("蜡烛", "candles"),
    ("月光", "moonlight"), ("阳光", "sunlight"), ("晨光", "morning light"),
    ("夕阳", "sunset light"), ("窗光", "window light"), ("灯光", "lamplight"),
    ("火光", "firelight"), ("霓虹", "neon"), ("灯笼", "lanterns"),
)
_LIGHT_QUALITY: tuple[tuple[str, str], ...] = (
    ("柔和", "soft"), ("刺眼", "harsh"), ("昏暗", "dim"), ("明亮", "bright"),
    ("朦胧", "hazy"), ("阴冷", "cold"), ("温暖", "warm"), ("斑驳", "dappled"),
)
_TIMES: tuple[tuple[str, str], ...] = (
    ("清晨", "dawn"), ("早晨", "morning"), ("正午", "noon"), ("午后", "afternoon"),
    ("黄昏", "dusk"), ("傍晚", "evening"), ("夜晚", "night"), ("深夜", "late night"),
    ("凌晨", "early morning"),
)
_WEATHERS: tuple[tuple[str, str], ...] = (
    ("雨", "rain"), ("雪", "snow"), ("雾", "fog"), ("风", "wind"),
    ("晴", "clear"), ("阴", "overcast"),
)
_PALETTE: tuple[tuple[str, str], ...] = (
    ("红", "red"), ("白", "white"), ("黑", "black"), ("金", "gold"),
    ("银", "silver"), ("灰", "gray"), ("蓝", "blue"), ("绿", "green"),
    ("紫", "purple"), ("粉", "pink"), ("棕", "brown"), ("木色", "wood tone"),
)

_CAMERA_SIZE: tuple[tuple[str, str], ...] = (
    ("大远景", "extreme wide"), ("远景", "wide"), ("全景", "wide"),
    ("广角", "wide"), ("中景", "medium"), ("近景", "close-up"),
    ("特写", "close-up"), ("大特写", "extreme close-up"),
)
_CAMERA_ANGLE: tuple[tuple[str, str], ...] = (
    ("俯拍", "high angle"), ("俯视", "high angle"), ("仰拍", "low angle"),
    ("仰视", "low angle"), ("平视", "eye level"), ("过肩", "over-the-shoulder"),
    ("第一人称", "POV"), ("pov", "POV"),
)
_LIGHT_DIRECTION: tuple[tuple[str, str], ...] = (
    ("从左", "from the left"), ("从右", "from the right"),
    ("从上方", "from above"), ("从门口", "from the doorway"),
    ("从缝里", "from the curtain gap"), ("从窗帘", "from the curtain"),
    ("从窗户", "from the window"), ("逆光", "backlit"), ("侧光", "side light"),
    ("顶光", "top light"), ("底光", "underlight"),
)

# 建筑/陈设的表面状态：只认同一分句里写出的状态词（「木门被拆掉了一半」）。
_CONDITION_CUES: tuple[tuple[str, str], ...] = (
    ("拆掉了一半", "half-dismantled with missing planks"),
    ("拆了一半", "half-dismantled with missing planks"),
    ("拆掉", "half-dismantled with missing planks"),
    ("被拆", "half-dismantled with missing planks"),
    ("破损", "damaged"),
    ("破旧", "worn"),
    ("半掩", "ajar"),
    ("虚掩", "ajar"),
    ("敞开", "wide open"),
    ("打开", "open"),
    ("开着", "open"),
    ("紧闭", "closed"),
    ("关着", "closed"),
    ("剩下的", "remaining"),
)

# 门类建筑自带「入口」语义：正文不写方位时不必标 unspecified。
_DOOR_ITEMS = {"wooden door", "main door", "doorway", "archway", "side door"}
# 路径类物件才允许跨逗号找「铺到/通向」的目标。
_PATH_CUES = ("红毯", "地毯", "台阶", "楼梯", "走廊", "过道", "通道")
_LANDMARK_MARKER = "同场景地标："

_ROOM_TYPES = {
    "bedroom", "primary bedroom", "secondary bedroom", "shower room", "bathroom", "living room", "study", "dining room",
    "kitchen", "corridor", "office", "classroom", "hall", "basement", "attic",
}
_ROOM_NAMES = {name: kind for name, kind in _SPACE_TYPES if kind in _ROOM_TYPES}
_ROOM_LABELS = "|".join(sorted(_ROOM_NAMES, key=len, reverse=True))
_ROOM_LOCALE_RE = re.compile(rf"(?P<site>.*?)(?P<room>{_ROOM_LABELS})(?:里面|内部|里|内|中)?$")
_ROOM_THRESHOLD_RE = re.compile(rf"(?:{_ROOM_LABELS})(?:门口|门边|门前|门外)$")
_ROOM_EVIDENCE_RE = re.compile(
    rf"(?:进入|进了|走进|走入|来到|回到|走到|步入|到了|去了|在|于)"
    rf"\s*(?P<arrival>{_ROOM_LABELS})(?!门外|外|方向)"
    rf"|(?P<setting>{_ROOM_LABELS})(?:里|内|中)(?!外)"
)
_ROOM_CONTINUATION_LOCALES = {"", "室内", "屋内", "房间", "房间内", "房间里", "屋里", "原地", "同一地点"}
_ROOM_TRANSIENT_RE = re.compile(r"^(?:另一间|另一处|另一个|隔壁|这里|那里)")
_RESIDENCE_RE = re.compile(r"(?:家|住宅|住所|住处|公寓|别墅|宅邸)$")
_ROOM_DIALOGUE_RE = re.compile(r"[「『“][\s\S]*?[」』”]")
_ROOM_SITE_IN_PROSE_RE = re.compile(
    r"(?:^|[。；;，,\n：:]|走进|来到|回到|进入|在)\s*"
    r"(?P<site>[\w]{1,12}?(?:家|住宅|住所|住处|公寓|别墅|宅邸))(?:里)?的$"
)


def _room_site(label: str) -> str:
    return re.sub(r"(?:住宅|住所|住处)$", "", label.strip(" /／>＞·的"))


def resolve_scene_locale(locale: str, evidence: str, previous: str, *, require_room_evidence: bool = False) -> str:
    """用本镜地点和原文落到最小房间，省略地点的续镜才沿用前镜。"""
    label = unicodedata.normalize("NFKC", locale).strip()
    inherited = _ROOM_LOCALE_RE.fullmatch(previous)
    prior_site = inherited["site"] if inherited else previous if _RESIDENCE_RE.search(previous) else ""
    named = _ROOM_LOCALE_RE.fullmatch(label)
    evidence = _ROOM_DIALOGUE_RE.sub(lambda match: " " * len(match[0]), evidence)
    observed = next(reversed(list(_ROOM_EVIDENCE_RE.finditer(evidence))), None)
    if require_room_evidence:
        threshold = _ROOM_THRESHOLD_RE.search(label)
        cue = named["room"] if named else threshold[0] if threshold else ""
        if cue and cue not in evidence and cue not in previous:
            label, named = "", None
    if observed and (named or label in _ROOM_CONTINUATION_LOCALES or _RESIDENCE_RE.search(label)):
        site_match = _ROOM_SITE_IN_PROSE_RE.search(evidence[:observed.start()])
        observed_site = site_match["site"] if site_match else ""
        labelled_site = named["site"] if named else label if _RESIDENCE_RE.search(label) else ""
        site = _room_site(labelled_site or observed_site or prior_site)
        return "/".join(filter(None, (site, observed["arrival"] or observed["setting"])))
    if named:
        site = _room_site(named["site"] or prior_site)
        return "/".join(filter(None, (site, named["room"])))
    if label in _ROOM_CONTINUATION_LOCALES:
        return previous
    if inherited and _room_site(label) == _room_site(inherited["site"]):
        return previous
    return label


def scene_location_identity(locale: str) -> str:
    """地点身份与回合内的镜头序号分离，保留场所和房间限定词。"""
    label = unicodedata.normalize("NFKC", locale).strip().casefold()
    if label in _ROOM_CONTINUATION_LOCALES or _ROOM_TRANSIENT_RE.search(label) or _RESIDENCE_RE.search(label):
        return ""
    room = _ROOM_LOCALE_RE.fullmatch(label)
    if room:
        return "/".join(filter(None, (_room_site(room["site"]), room["room"])))
    return label


def room_entry_offset(evidence: str, locale: str) -> int | None:
    """返回正文中新房间的定场句起点，用于裁开同一段中的两个场景。"""
    room = _ROOM_LOCALE_RE.fullmatch(locale)
    if room is None:
        return None
    prose = _ROOM_DIALOGUE_RE.sub(lambda match: " " * len(match[0]), evidence)
    for match in reversed(list(_ROOM_EVIDENCE_RE.finditer(prose))):
        if (match["arrival"] or match["setting"]) == room["room"]:
            return max(prose.rfind(mark, 0, match.start()) for mark in "。！？!?；;\n") + 1
    return None


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT_RE.split(text or "") if part.strip()]


def without_scene_dialogue(text: str) -> str:
    """场景图使用观察到的空间，保留换行以区分环境段落。"""
    return _ROOM_DIALOGUE_RE.sub(" ", text)


def _first_match(text: str, table: Iterable[tuple[str, str]]) -> str:
    for cue, value in table:
        if cue in text:
            return value
    return ""


def _matches(text: str, table: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(cue, value) for cue, value in table if cue in text]


_CLAUSE_MARKS = "，,。；;"


def _clause_bounds(sentence: str, index: int) -> tuple[int, int]:
    clause_start = max((sentence.rfind(mark, 0, index) for mark in _CLAUSE_MARKS),
                       default=-1) + 1
    ends = [sentence.find(mark, index) for mark in _CLAUSE_MARKS]
    ends = [pos for pos in ends if pos >= 0]
    return clause_start, min(ends, default=len(sentence))


def _nearest_position(sentence: str, index: int) -> str:
    """只在本分句里找方位。

    跨逗号取「最近」会把 `门框缠着白纱，红毯铺到中央的台子` 里的白纱也判成
    center——方位描述只约束它所在的那一个分句，跨句就是猜。
    """
    clause_start, clause_end = _clause_bounds(sentence, index)
    clause = sentence[clause_start:clause_end]
    best = ""
    best_distance = 10**9
    for cue, value in _POSITIONS:
        start = clause.find(cue)
        while start >= 0:
            distance = abs(start - (index - clause_start))
            if distance < best_distance:
                best, best_distance = value, distance
            start = clause.find(cue, start + 1)
    return best


def _relation_position(sentence: str, cue: str) -> str:
    """`从 X 到 Y` / `X 铺到 Y` / `X 通向 Y` 这类关系句。

    路径类（红毯/台阶…）允许中间隔逗号：「红毯是借的，边角磨得发白，一直铺到中央台子」；
    其他物件仍要求关系词紧跟本分句，否则「木门…红毯铺到台子」会把红毯的走向
    错记到木门上。
    """
    start = sentence.find(cue)
    if start < 0:
        return ""
    tail = sentence[start + len(cue):start + len(cue) + 40]
    if cue in _PATH_CUES:
        hit = re.search(r"(?:铺到|通向|延伸到|一直到)([^，。；]{1,20})", tail)
    else:
        hit = re.search(r"^[^，。；]{0,12}?(?:通向|延伸到)([^，。；]{1,20})", tail)
    if hit is None:
        return ""
    target = hit.group(1).strip()
    if cue in ("红毯", "地毯"):
        origin = re.match(r"(?:是)?从([^，。；]{1,16}?)(?:一直)?(?:铺到|通向|延伸到|一直到)", tail)
        if origin and "门" in origin.group(1):
            origin_label = _first_match(origin.group(1), _ARCHITECTURE) or "entrance"
            if any(mark in target for mark in ("台阶", "木阶")) and _first_match(target, _FIXED_PROPS) == "platform":
                place = "central platform" if _nearest_position(target, 0) == "center" else "platform"
                return f"from the {origin_label} to the steps of the {place}"
    target_prop = _first_match(target, _FIXED_PROPS) or _first_match(target, _ARCHITECTURE)
    if target_prop == "platform" and "木板" in target:
        target_prop = "wooden platform"
    target_space = _first_match(target, _SPACE_TYPES)
    target_en = target_prop or target_space or target[:16]
    if not target_en:
        return ""
    if target_en in ("platform", "wooden platform", "stage"):
        head = sentence[:start]
        from_entrance = any(mark in head for mark in ("门前", "门口", "入口", "门边"))
        target_position = _nearest_position(target, 0)
        if from_entrance and target_position == "center":
            return f"from entrance to center ({target_en})"
        if target_position:
            return f"leading to {target_position} ({target_en})"
        return f"leading to {target_en}"
    return f"leading to {target_en}"


def _scan_entries(sentence: str, table: Iterable[tuple[str, str]]) -> list[tuple[str, str, int]]:
    """单句里按「长词优先、跨词不重叠」取命中。

    `木板台子` 同时含 `木板台` 与 `台子`；不压重叠会把同一件陈设写成两条
    （wooden platform + platform），提示词里就出现两个台子。
    """
    taken: list[tuple[int, int]] = []
    hits: list[tuple[str, str, int]] = []
    for cue, english in sorted(table, key=lambda pair: len(pair[0]), reverse=True):
        start = sentence.find(cue)
        if start < 0:
            continue
        end = start + len(cue)
        if any(start < used_end and used_start < end for used_start, used_end in taken):
            continue
        taken.append((start, end))
        hits.append((cue, english, start))
    return hits


def _condition_for(sentence: str, start: int) -> str:
    """取物件所在分句里的状态词（破损/半掩/敞开…），跨分句不认。"""
    clause_start, clause_end = _clause_bounds(sentence, start)
    return _first_match(sentence[clause_start:clause_end], _CONDITION_CUES)


_RELATIVE_SUFFIX = (
    ("左侧", "to the left of"), ("左边", "to the left of"),
    ("右侧", "to the right of"), ("右边", "to the right of"),
    ("下方", "beneath"), ("下面", "beneath"), ("下", "beneath"),
    ("上方", "above"), ("上面", "on top of"), ("上", "on top of"),
    ("后面", "behind"), ("前面", "in front of"), ("正对面", "opposite"), ("对面", "opposite"),
    ("旁边", "beside"), ("旁", "beside"), ("边", "beside"),
)
_GEOGRAPHIC_REFERENCES = (
    ("岩壁", "rock wall"), ("石壁", "rock wall"), ("崖", "cliff face"), ("案", "worktable"),
    ("岩缝", "rock fissure"), ("石缝", "rock fissure"), ("石窍", "rock fissure"),
)
_REFERENCE_ITEMS = sorted(
    (*_ARCHITECTURE, *_FIXED_PROPS, *_GEOGRAPHIC_REFERENCES), key=lambda pair: -len(pair[0]),
)
_BESIDE_PREFIX = re.compile(r"^(?:紧贴|贴着|靠着|靠在|紧靠|紧挨|挨着|傍|靠)(?:那张|那面|这面)?")
_FACING_PREFIX = re.compile(r"^(?:正对着?|面对着?|朝向)")
_POSITION_PREFIX = re.compile(r"^(?:放|摆|立|设|位于|就在)?在?")
_POSSESSION_SUFFIX = re.compile(r"(?:摆着|放着|立着|摆有|放有|有|设有|是一|搁着)(?:一[件只把张块座排对组])?$")
_POSITIONED_OBJECT = ("摆着", "放着", "立着", "摆有", "放有", "有", "设有", "是一", "搁着")


def _object_relative_position(clause: str, cue: str, start: int) -> str:
    """Resolve a position against the physical object named in the same clause."""
    before, after = clause[:start], clause[start + len(cue):]
    attached = _BESIDE_PREFIX.match(after)
    facing = _FACING_PREFIX.match(after)
    following = _POSITION_PREFIX.sub("", after, count=1)
    possession = _POSSESSION_SUFFIX.search(before)
    preceding = before[:possession.start()] if possession else ""
    for reference, label in _REFERENCE_ITEMS:
        if reference == cue:
            continue
        if attached and after.startswith(reference, attached.end()):
            return f"against the {label}"
        if facing and after.startswith(reference, facing.end()):
            return f"facing the {label}"
        for suffix, preposition in _RELATIVE_SUFFIX:
            target = reference + suffix
            if (following.startswith(target) and following[len(target):len(target) + 1] not in ("左", "右", "上", "下")
                    or preceding.endswith(target)):
                return f"{preposition} the {label}"
    return ""


def _entry(sentence: str, cue: str, english: str, kind: str, start: int) -> dict:
    left, right = _clause_bounds(sentence, start)
    clause = sentence[left:right]
    position = _relation_position(sentence, cue) or _object_relative_position(clause, cue, start - left)
    tail = sentence[start + len(cue):right]
    is_reference = any(tail.startswith(suffix) and tail[len(suffix):].startswith(_POSITIONED_OBJECT)
                       for suffix, _ in _RELATIVE_SUFFIX)
    if not position and not is_reference:
        position = _nearest_position(sentence, start)
    if (english in _DOOR_ITEMS and position == "center"
            and re.search(r"从(?:那扇|这扇|该扇)?$", sentence[:start])):
        position = "entrance"
    if not position and kind == "architecture" and english in _DOOR_ITEMS:
        position = "entrance"
    return {
        "item": english,
        "kind": kind,
        "position": position or "unspecified",
        "condition": "" if english == "wall" else _condition_for(sentence, start),
        "evidence": sentence[:100],
    }


def _merge_entries(entries: list[dict]) -> list[dict]:
    # 同场景同时出现「台子」与「木板台」时按更具体的木质台合并，避免提示词里
    # 出现两个台子。
    has_wooden_platform = any(entry["item"] == "wooden platform" for entry in entries)
    merged: dict[str, dict] = {}
    for entry in entries:
        if has_wooden_platform and entry["item"] == "platform":
            entry = {**entry, "item": "wooden platform"}
        key = str(entry["item"])
        previous = merged.get(key)
        if previous is None:
            merged[key] = entry
            continue
        old = str(previous.get("position") or "unspecified")
        new = str(entry.get("position") or "unspecified")
        if new != "unspecified" and new not in old:
            previous["position"] = f"{old}; {new}" if old != "unspecified" else new
        if len(str(entry.get("evidence") or "")) > len(str(previous.get("evidence") or "")):
            previous["evidence"] = entry["evidence"]
        condition = str(entry.get("condition") or "")
        old_condition = str(previous.get("condition") or "")
        if condition and condition not in old_condition:
            previous["condition"] = f"{old_condition}; {condition}" if old_condition else condition
    return list(merged.values())


_ACTOR_SPLIT_RE = re.compile(r"[、,，;；/]")
_ACTOR_NOTE_RE = re.compile(r"[（(][^）)]*[）)]")
_PRESENT_MARKER = "[在场]"


def _actors_present(
    window: str, known_actors: Sequence[str] = (), scene_subjects: Sequence[str] = (),
) -> list[str]:
    """本场**出场角色集**（第 162 刀 · T4 唯一的新增事实）。

    三个证据源，全部**限本场景**（⛔ 不用全局 roster——每场都一样就是「场景锚卡死」同款错误）：

    1. `scene_subjects`：本场景**各镜判据直出的 `subjects` 并集**。真机正文里人物多写成
       「她」「我」，窗口文本里根本没有名字 ⇒ 只靠窗口扫名会**全空**；判据的 `subjects`
       是逐帧、指名、场景内的证据，最可靠。
    2. `known_actors` 里**在窗口正文出现**的名字（同 `filter_anchor_subjects` 的姓名口径）。
    3. 窗口内的 `[在场]` 括注（状态块名单；先剥「（白色婚纱）」这类括注再按分隔符切）。

    ⚠ **边界（宁缺勿猜）**：只以代词出现的人（#08「她的背」）**不算在场**——按名字判会漏人，
    但按代词判会把「他/她」误配到任意角色。没有证据 ⇒ 空 list，不猜。
    """
    names: list[str] = []
    for name in scene_subjects:
        text = str(name or "").strip()
        if text and text not in names:
            names.append(text)
    for actor in known_actors:
        text = str(actor or "").strip()
        if text and text in window and text not in names:
            names.append(text)
    for match in re.finditer(re.escape(_PRESENT_MARKER) + r"([^\n]*)", window):
        # 先剥括注（「甲（白色婚纱、丝袜）」里的顿号不是分隔符），再按分隔符切。
        line = _ACTOR_NOTE_RE.sub("", match.group(1))
        for part in _ACTOR_SPLIT_RE.split(line):
            text = part.strip(" 　。；;、")
            if text and text not in names:
                names.append(text)
    return names


def extract_scene_card(
    window: str, *, scene_key: str = "", locale: str = "", framing: str = "",
    known_actors: Sequence[str] = (), scene_subjects: Sequence[str] = (),
    room_scoped: bool = False,
) -> dict:
    """从场景窗口抽 scene_card（确定性；无证据的项留空/标 inferred）。

    **主从关系（⛔ 别造第二个真源）**：`scene_anchor`（字符串）是给提示词的**交付形态**，
    本卡片是它的**解析产物**——同一份场景事实的两面。字符串改了本卡片会跟着变，
    所以**禁止为了卡片好看去改字符串**（`；同场景地标：` 尾巴是被反向解析的）。
    """
    landmarks: list[str] = []
    if _LANDMARK_MARKER in window:
        # `scene_anchor` 末尾拼的是「同场景地标：木门框、木板台…」，那是召回提示，
        # 不是本段事实：当成正文会把每个地标都写成无证据的 unspecified 条目。
        window, _, tail = window.partition(_LANDMARK_MARKER)
        landmarks = [
            part.strip(" 。；;、") for part in re.split(r"[、,，;；]", tail)
            if part.strip(" 。；;、")
        ]
        window = window.rstrip(" ；;、")
    sentences = _sentences(window)
    architecture: list[dict] = []
    fixed_props: list[dict] = []
    lighting_sources: list[str] = []
    light_quality = ""
    time_of_day = ""
    weather = ""
    palette: list[str] = []
    light_direction = ""

    for sentence in sentences:
        for cue, english, start in _scan_entries(sentence, _ARCHITECTURE):
            architecture.append(_entry(sentence, cue, english, "architecture", start))
        for cue, english, start in _scan_entries(sentence, _FIXED_PROPS):
            if english == "platform":
                clause_start, clause_end = _clause_bounds(sentence, start)
                if "木板" in sentence[clause_start:clause_end]:
                    english = "wooden platform"
            fixed_props.append(_entry(sentence, cue, english, "fixed_prop", start))
        for cue, english in _LIGHT_SOURCES:
            if cue in sentence and english not in lighting_sources:
                lighting_sources.append(english)
        light_quality = light_quality or _first_match(sentence, _LIGHT_QUALITY)
        time_of_day = time_of_day or _first_match(sentence, _TIMES)
        weather = weather or _first_match(sentence, _WEATHERS)
        light_direction = light_direction or _first_match(sentence, _LIGHT_DIRECTION)
        for cue, english in _PALETTE:
            if english in palette:
                continue
            for match in re.finditer(cue, sentence):
                clause_start, clause_end = _clause_bounds(sentence, match.start())
                clause = sentence[clause_start:clause_end]
                # 颜色只在建筑/陈设分句里算环境色：「粉色项圈」不能把整间卧室染成粉色。
                if (any(cue_name in clause for cue_name, _ in _ARCHITECTURE)
                        or any(cue_name in clause for cue_name, _ in _FIXED_PROPS)):
                    palette.append(english)
                    break

    # 同场景地标是同场景其他镜提到的固定物（如「侧门」只出现在入场镜）：
    # 只收进建筑/陈设已知表，不把「台前」「走廊」这类方位/区域词当物件。
    for landmark in landmarks:
        for cue, english, start in _scan_entries(landmark, _ARCHITECTURE):
            architecture.append(_entry(landmark, cue, english, "architecture", start))
        for cue, english, start in _scan_entries(landmark, _FIXED_PROPS):
            fixed_props.append(_entry(landmark, cue, english, "fixed_prop", start))

    architecture = _merge_entries(architecture)
    fixed_props = _merge_entries(fixed_props)
    all_props = [*architecture, *fixed_props]
    prop_items = {str(entry["item"]) for entry in all_props}
    has_platform = bool(prop_items & {"wooden platform", "platform", "stage"})

    layout: dict[str, str] = {}
    layout_keys = ("left", "right", "center", "back", "entrance", "foreground", "background")
    # 精确方位优先：「木板台在中央」应占住 center，而不是被「红毯从门口铺到中央」
    # 这种跨越式描述先抢走。
    for entry in all_props:
        position = str(entry.get("position") or "")
        if position in layout_keys and position not in layout:
            layout[position] = str(entry["item"])
    camera_size = _first_match(framing, _CAMERA_SIZE) or "wide"
    camera_angle = _first_match(framing, _CAMERA_ANGLE) or "eye level"
    inferred: list[str] = []
    if not _first_match(framing, _CAMERA_SIZE) and not _first_match(framing, _CAMERA_ANGLE):
        inferred.append("camera")
    if has_platform and not any(cue in window for cue in ("台阶", "阶梯", "踏步", "拾级")):
        # 正文写「用木板垫高的台子」但没写怎么上去：出图必须给台阶，否则红毯会悬空。
        inferred.append("platform_steps")

    room = _ROOM_LOCALE_RE.fullmatch(locale) if room_scoped else None
    space_type = _ROOM_NAMES[room["room"]] if room else _first_match(locale, _SPACE_TYPES) or _first_match(window, _SPACE_TYPES)
    missing: list[str] = []
    if not space_type:
        missing.append("space_type")
    if not architecture:
        missing.append("architecture")
    if not fixed_props:
        missing.append("fixed_props")
    if not (lighting_sources or light_quality or light_direction or time_of_day):
        missing.append("lighting")
    if not palette:
        missing.append("palette")
    if "camera" in inferred:
        missing.append("camera")
    if not (lighting_sources or light_quality or time_of_day or light_direction):
        # 正文完全没写光：不编造具体光源，但出图必须有可用照明，标成 inferred。
        inferred.append("lighting")

    do_not_change = list(dict.fromkeys([
        str(entry["item"]) for entry in all_props
    ] + landmarks))
    overview = _office_overview(window[:1200]) if space_type == "office" else {}
    return {
        "scene_key": scene_key,
        "locale": locale.strip(),
        "window": window[:1200],
        "extractor": "rules",
        "space_type": space_type,
        **({"overview": overview} if overview else {}),
        **({"whole_residence_only": True} if room_scoped and not space_type and _RESIDENCE_RE.search(locale) else {}),
        "architecture": architecture,
        "fixed_props": fixed_props,
        "layout": layout,
        "relations": [],
        "lighting": {
            "sources": lighting_sources,
            "direction": light_direction,
            "quality": light_quality,
            "time": time_of_day,
            "weather": weather,
        },
        "palette": palette,
        "camera": {
            "shot_size": camera_size,
            "height": "eye level",
            "angle": camera_angle,
            "depth": "deep",
        },
        "landmarks": landmarks,
        "actors_present": _actors_present(window, known_actors, scene_subjects),
        "do_not_change": do_not_change,
        "missing": missing,
        "inferred": inferred,
    }


# 家具补足可见细节：只写 bed/nightstand 时，广角图容易把床省掉或画成空房。
_ITEM_DETAILS: dict[str, str] = {
    "iron plate footbridge": "iron plate footbridge with a flat deck made from dark gray metal plates",
    "bed": "bed with pillows and blanket",
    "nightstand": "nightstand beside the bed",
    "curtain": "window curtains",
    "wooden platform": "raised wooden platform",
    "red carpet": "red carpet",
    "white drapery": "white drapery",
    "ladder": "wooden ladder",
    "beam": "wooden ceiling beams",
    "door frame": "door frame",
    "wooden door": "wooden door",
    "side door": "side door",
    "table": "table",
    "mirror": "mirror",
    "candles": "candles",
}


_OUTDOOR_SPACE_WORDS = (
    "courtyard", "garden", "street", "alley", "dock", "station", "yard", "field",
    "forest", "beach", "shore", "square", "plaza", "bridge", "outdoor", "desert", "open sea",
)

_REFERENCE_POSITIONS = {
    "left": "on the left side", "right": "on the right side", "center": "at the center",
    "entrance": "at the entrance", "back": "at the back", "foreground": "in the foreground",
    "background": "in the background",
}

SET_DRESSING_LIMIT = 5
SCENE_REFERENCE_TILT_DEGREES = 20
SCENE_OVERVIEW_FIELDS = ("extent", "arrangement", "use", "view")

_OFFICE_OVERVIEW_CUES = (
    ("extent", r"(?:占据)?整层(?:开阔)?楼面|整层办公室|整层办公区|整片开放办公区",
     "full open-plan office floor, surrounding office visible beyond the featured workstation"),
    ("arrangement", r"(?:密集的)?(?:成排|几排|多排|两排)(?:相连的)?(?:格子间|工位|隔板)",
     "rows of distinct work bays receding from foreground to background"),
    ("use", r"(?:堆叠的账单|各有滚轮椅|不同程度地摆着便签|桌面各有不同)",
     "show occupied-looking vacant workstations with visibly varied everyday desk arrangements"),
)


def _office_overview(window: str) -> dict[str, dict[str, str]]:
    """词表兜底仍须保住办公室的可证范围和重复单元。"""
    prose = without_scene_dialogue(window)
    overview = {
        key: {"text": description, "cue": match[0]}
        for key, pattern, description in _OFFICE_OVERVIEW_CUES
        if (match := re.search(pattern, prose))
    }
    if route := re.search(r"(?:工位|隔板)之间有一条(?:长)?过道", prose):
        overview["arrangement"] = {
            "text": "repeating rows of partitioned workstations on both sides of a continuous main aisle",
            "cue": route[0],
        }
    return overview
_WEDDING_CUE_RE = re.compile(r"婚礼|婚宴|结婚典礼|成婚典礼|\bwedding\b", re.I)
_WEDDING_FLOWERS_RE = re.compile(r"鮮花|鲜花|花束|花篮|花环|花饰|\bflowers?\b|\bfloral\b|\bbouquet", re.I)
_WEDDING_HANGINGS_RE = re.compile(r"挂饰|挂幔|彩带|白纱|帷幔|\bgarland|\bdraper|\bbunting|\bribbon", re.I)
_NO_DRESSING_RE = re.compile(
    r"(?:没有|无|不设|不挂|未摆|撤掉|取消|禁止|不得)[^。！？；\n]{0,12}"
    r"(?:鲜花|花束|花篮|花环|挂饰|挂幔|彩带|白纱|帷幔|装饰|布置)"
)


def _scene_set_dressing(card: dict) -> list[str]:
    """用独立的布景补全丰富画面，正文卡片仍保留原始地理关系。"""
    additions = [
        str(item.get("text") or "").strip()
        for item in (card.get("set_dressing") or [])
        if isinstance(item, dict) and str(item.get("text") or "").strip()
    ]
    window = without_scene_dialogue(str(card.get("window") or ""))
    context = f"{card.get('locale') or ''}\n{window}"
    if _NO_DRESSING_RE.search(context):
        return []
    if _WEDDING_CUE_RE.search(context):
        details = " ".join([context, *additions])
        if not _WEDDING_FLOWERS_RE.search(details):
            additions.append("small wedding floral arrangements at the edges of the venue")
        if not _WEDDING_HANGINGS_RE.search(details):
            additions.append("light wedding fabric hangings along the venue perimeter")
    return list(dict.fromkeys(additions))[:SET_DRESSING_LIMIT]


def _reference_position(position: str) -> str:
    if not position or position == "unspecified":
        return ""
    return ", ".join(
        _REFERENCE_POSITIONS.get(part, part if part.startswith(
            ("from ", "leading to ", "on ", "in ", "near ", "behind ", "inside ", "against ",
             "along ", "beneath ", "to ", "at ", "next to ", "beside ", "under ", "above ", "opposite ",
             "below ", "between ", "across ", "over ", "within ", "facing ", "in front of ", "underneath ",
             "surrounded by "),
        ) else f"at {part}") for part in (piece.strip() for piece in position.split(";")) if part
    )


def spatial_layout(card: dict, *, include_positions: bool = True) -> list[str]:
    """Shared geography for the environment image and its video reference."""
    details = []
    for item in card.get("relations") or []:
        details.append(str((item.get("text") if isinstance(item, dict) else item) or "").strip())
    for entry in [*(card.get("architecture") or []), *(card.get("fixed_props") or [])]:
        label = str(entry.get("item") or "")
        position = str(entry.get("position") or "")
        if label and (include_positions or position.startswith(("from ", "leading to "))):
            if placement := _reference_position(position):
                if label in _DOOR_ITEMS and position == "entrance":
                    placement = "in the wall at the entrance"
                details.append(f"{label} {placement}")
    return list(dict.fromkeys(detail for detail in details if detail))


def apply_space_context(card: dict, space: dict) -> None:
    """Use the planned enclosure to disambiguate local objects from the surrounding setting."""
    kind = space.get("kind")
    lexical = str(card.get("space_type") or "")
    if kind == "cave":
        card["space_type"] = "natural rock cave"
    elif kind == "outdoor" and not any(word in lexical.lower() for word in _OUTDOOR_SPACE_WORDS):
        card["space_type"] = "outdoor setting"
    elif kind == "indoor" and (not lexical or any(word in lexical.lower() for word in _OUTDOOR_SPACE_WORDS)):
        card["space_type"] = "interior space"
    if space.get("landmarks"):
        card["space_brief"] = space["landmarks"]


def build_scene_prompt(card: dict, *, style: str = "") -> str:
    """把 scene_card 拼成**空场景**文生图提示词（不写人物/动作）。"""
    space_type = str(card.get("space_type") or "").strip()
    is_outdoor = any(word in space_type.lower() for word in _OUTDOOR_SPACE_WORDS)
    # 只禁人物，不禁家具：「empty scene」会被模型理解成空房间（真机实锤：卧室只剩床头柜）。
    parts: list[str] = [
        "unpopulated scene" if is_outdoor or not space_type else "unpopulated interior",
        "no people",
        "no characters",
    ]
    if space_type:
        parts.append(space_type)
    overview = card.get("overview") or {}
    view = overview.get("view") if isinstance(overview, dict) else None
    camera_direction = str(view.get("text") or "").strip() if isinstance(view, dict) else ""
    if isinstance(overview, dict):
        for key in ("extent", "arrangement", "use"):
            field = overview.get(key)
            if isinstance(field, dict) and (text := str(field.get("text") or "").strip()):
                parts.append(text)
    if geography := spatial_layout(card):
        parts.append("fixed spatial layout: " + "; ".join(geography))
    if brief := str(card.get("space_brief") or "").strip():
        parts.append(brief)
    parts.append(
        "single elevated oblique panorama, camera positioned above the scene and tilted down "
        f"approximately {SCENE_REFERENCE_TILT_DEGREES} degrees below horizontal, "
        "real full-scale location, look diagonally across the full space "
        "so the ground plan and vertical structures are visible together"
    )
    if camera_direction:
        parts.append(camera_direction)
    if card.get("location_identity") and _ROOM_LOCALE_RE.fullmatch(str(card.get("locale") or "")):
        parts.append("one room only, show its full interior")
    inventory: list[str] = []
    for entry in [*(card.get("architecture") or []), *(card.get("fixed_props") or [])]:
        item = str(entry.get("item") or "").strip()
        position = str(entry.get("position") or "").strip()
        condition = str(entry.get("condition") or "").strip()
        if not item:
            continue
        label = _ITEM_DETAILS.get(item, item)
        if condition and "half-dismantled" in condition.lower() and "door" in item.lower():
            # 「wooden door」是强概念，模型会补成完好门；换成「只剩半扇门的破门洞」。
            label = "broken doorway with half a wooden door leaf"
        if condition:
            label = f"{label} ({condition})"
        if "half-withered" in condition.lower():
            label += " with sparse withered leaves and one side bare"
        render_position = _reference_position(position)
        if not is_outdoor and position == "entrance" and "door" in item.lower():
            render_position = "in the wall at the entrance"
        inventory.append(f"{label} {render_position}".strip())
    if inventory:
        # 清单前置：广角提示词太长时，先出现家具名才不会被稀释掉。
        parts.append("room contents: " + ", ".join(inventory))
        if card.get("fixed_props"):
            parts.append("keep every listed item visible")
        else:
            parts.append("every listed architectural element visible")
    # 稀疏正文里模型补的通用结构（混凝土地面/钢梁/池沿…）要紧跟清单，否则会丢细节。
    inferred_details = [
        str(item).strip() for item in (card.get("inferred") or [])
        if str(item).strip()
        and str(item).strip() not in {"camera", "lighting", "platform_steps"}
        and "light" not in str(item).lower()
        and "daylight" not in str(item).lower()
    ]
    if inferred_details:
        parts.append("inferred environment details: " + ", ".join(inferred_details))
    # 先给构图的地理事实，再让可选陈设占用它们之外的空间。
    if is_outdoor:
        parts.append("wide-angle exterior panorama showing the full relevant terrain and its boundaries")
    elif space_type == "natural rock cave":
        parts.append(
            "wide-angle view showing the naturally formed rock floor and walls, "
            "visible passages and their changes in elevation"
        )
    elif not space_type:
        parts.append("wide-angle view preserving the stated landmarks and boundaries")
    elif not camera_direction:
        parts.append(
            "wide-angle interior panorama from high near a room corner, showing the full floor, adjacent walls, "
            "wall openings and furniture placement in one view"
        )
    layout = card.get("layout") or {}
    layout_labels = {
        "entrance": "entrance area", "center": "central area", "left": "left side",
        "right": "right side", "back": "back area", "foreground": "foreground",
        "midground": "midground", "background": "background", "upper": "upper area",
        "lower": "lower area",
    }
    for key, label in layout_labels.items():
        value = str(layout.get(key) or "").strip()
        if value:
            parts.append(f"{label}: {value}")
    parts.append(
        "keep all described landmarks and both endpoints of each route visible together, "
        "preserve the stated relative positions, connections and level changes"
    )
    for entry in card.get("fixed_props") or []:
        item = str(entry.get("item") or "")
        position = str(entry.get("position") or "")
        if "carpet" in item and position.startswith("from ") and " to " in position:
            parts.append(f"one continuous run of {item} with exactly two ends: {position}")
    set_dressing = _scene_set_dressing(card)
    if set_dressing:
        parts.append(
            "supporting set dressing in unused space: " + "; ".join(set_dressing)
            + "; leave the established routes, steps, sightlines and landmarks clear"
        )
    lighting = card.get("lighting") or {}
    has_light = any(
        lighting.get(key) for key in ("sources", "direction", "quality", "time")
    )
    for key in ("sources", "quality", "time", "weather"):
        light_value = lighting.get(key)
        if isinstance(light_value, list):
            parts.extend(str(item) for item in light_value if item)
        elif light_value:
            parts.append(str(light_value))
    direction = str(lighting.get("direction") or "")
    if direction:
        parts.append(f"light {direction}" if direction.startswith("from ") else direction)
    if not has_light:
        # 场景卡已标 inferred=lighting：给一个中性照明，避免出图死黑/纯平光。
        parts.append("soft ambient lighting")
    parts.extend(str(item) for item in (card.get("palette") or []) if item)
    parts.append("deep focus across the entire set, 16:9 landscape composition")
    if style:
        parts.append(style)
    parts.append("coherent perspective, readable scene geography")
    return ", ".join(dict.fromkeys(part for part in parts if part))
