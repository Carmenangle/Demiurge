"""布局交付前的确定性对账（S1，2026-11-19）+ 方位改写（S1b，2026-11-19）。

`audit()` 只做**判定与留痕**：不调模型、不改文字、不产生实体与坐标，结果挂在
`payload["audit"]["checks"]`。`fix_positions()` 是本模块**唯一**的写操作：交付前把与框
相反的方位词改成框所在的那一格（几何是唯一真源），并把改了什么记进 `payload["audit"]["fixes"]`。
其余冲突（归属/身份）没有可判定的正确答案，仍只记录——不替模型编一个新答案。

为什么要这一层（0357 / 0319 真机实证）：
- 0357：整图观察只有 1 个 girl、`absent: boy`，caption 却写 "A male character … **His**
  right hand is touching her lower back"。同一份 payload 里两个来源互相打脸，之前没人判。
- 0319：两个人物都被观察写成 woman，caption 写成 boy + his；6 条 item 的方位词
  **6/6 与自己那条框相反**（5 条左右镜像）。模型会左右不分，这不是提示词能保证的。

三类结论分开记，对应「缺失不算冲突」的口径：
- `conflicts`：**同一事实两个来源明确矛盾**（观察判 absent 却写了该人物；方位词与自己的框相反）。
- `undetermined`：有「存在」证据但没有归属/方位证据（标签 hetero 只证明有第二个人，
  不证明那只手是他的；机位是 POV 也不证明手属于观者）。
- `unsupported`：标签与观察都找不到任何支撑的断言。

⚠ 边界：判定只认**结构化证据**（`scene.pov_body/contact/actors/absent`、bbox、标签词形）。
它不判断语义对错；方位改写只换方位词，不动句子其余部分，也不碰 caption 正文。
「丢掉无据的归属断言」不在本层——那会删掉标签支持的「有第二个人」，属于下一刀的决定。
"""
from __future__ import annotations

import re
from typing import TypedDict, cast


class Evidence(TypedDict):
    """一条归属断言能用到的结构化证据（全部来自观察 + 标签，不含模型文字）。"""

    actors: int
    pov_body: int
    contact: int
    male_actor: bool
    absent: list[str]
    tag_viewer: bool
    tag_male: bool


# 归属断言只看所有格：`facing (away from) the viewer` / `giving the viewer a view` 是机位描述，
# 不是观者身体入画（S0 审计里这类误判占 3/4）。
_RX_VIEWER = re.compile(
    r"\b(?:the )?viewer'?s\b(?!\s+(?:eye|eyes|gaze|view|attention|perspective)\b)"
    r"|\bfrom the (?:lower|bottom) (?:frame )?edge\b", re.I)
_RX_HIS = re.compile(r"\bhis\b|\bthe man'?s\b|\bman'?s\b", re.I)
_RX_MALE = re.compile(r"\b(man|men|boy|boys|male)\b", re.I)

# 画面九宫格的方位词。故意不认 "on the right side"：`a cup with a curved handle on the right
# side` 说的是物体自身的把手，不是画面位置（0009 的杯子被这条误判过）。
_POS_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, str]], ...] = (
    (re.compile(r"\b(top|upper)[- ]left\b|\bupper left\b", re.I), ("top", "left")),
    (re.compile(r"\b(top|upper)[- ]right\b|\bupper right\b", re.I), ("top", "right")),
    (re.compile(r"\b(bottom|lower)[- ]left\b|\blower left\b", re.I), ("bottom", "left")),
    (re.compile(r"\b(bottom|lower)[- ]right\b|\blower right\b", re.I), ("bottom", "right")),
)

_MALE_WORDS = frozenset({"man", "men", "boy", "boys", "male", "guy"})
_TAG_MALE = frozenset({"boy", "man", "male", "hetero", "1boy", "2boys", "multiple_boys"})
_MAX_ISSUES = 20

# ── 事件是否写漏（evidence → claims，2026-11-19 0357 真机） ─────────────
# 判据已上移到 `moss_layout.event_missing`（单一属主，`write` 的软纠正与这里共用）。
# 旧版把「对方」与「接触」混成一个正则，0357 第二次真机只写「另一个人的臀部可见」
# 即被判成已写 ⇒ 漏报；现在要求「对方存在 + 接触/动作」双证据。

# ── 朝向（2026-11-19）：标签是独立分类器，比整图观察可靠 ─────────────────
# `looking_back`＝身体背对、头转回来看。文字写「面朝观者/正面」就是写反了。
_BACK_TAGS = frozenset({"looking_back"})
_RX_FACE_CAMERA = re.compile(
    r"\bfacing (?:the )?(?:viewer|camera)\b|\bfacing forward\b|\bfront view\b"
    r"|\bfaces the (?:viewer|camera)\b", re.I)


def orientation_conflicts(payload: dict, tags: object) -> list[dict]:
    """标签说「回头看」，文字却写「面朝镜头」⇒ 朝向冲突。

    只认这一对：`looking_back` 与 `facing the viewer` 语义互斥（前者是背对+回头，后者是正面）。
    `facing away from the viewer` / `looking back over her shoulder` 都不算——它们是对的。
    反向（标签说正面、文字写背对）不做：`looking_at_viewer` 与 `looking_back` 可以同时成立
    （回头看镜头），按文字反推会误报。这条的不对称是刻意的。
    """
    names = [_norm(tag) for tag in tags] if isinstance(tags, (list, tuple)) else []
    if not any(name in _BACK_TAGS for name in names):
        return []
    layout = _as_dict(payload.get("layout"))
    summary = _as_dict(layout.get("summary"))
    items = _as_list(layout.get("items"))
    text = _text(summary.get("caption")) + " " + " ".join(
        _text(item.get("caption")) for item in items if isinstance(item, dict))
    match = _RX_FACE_CAMERA.search(text)
    if not match:
        return []
    return [{"kind": "orientation", "where": "caption",
             "detail": f"标签 looking_back（背对+回头），文字写 {match.group(0)}",
             "text": f"朝向冲突：标签是「背对+回头看」，文字写成「{match.group(0)}」"}]
#: 判左右/上下的分界：0.4 / 0.6 之间留出 20% 的「中间带」，落在带里一律不判，
#: 宁可不报也不要把「贴着中线」的框说成镜像。
_EDGE_LOW, _EDGE_HIGH = 0.4, 0.6


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _norm(name: object) -> str:
    return re.sub(r"[\s-]+", "_", str(name).strip().lower())


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list:
    return value if isinstance(value, list) else []


def scene_state(scene: dict | None) -> str:
    """整图观察三态。区分「调用失败」与「看了但没内容」——两者不能都读成"画面里没有"。"""
    if not isinstance(scene, dict):
        return "unavailable"
    if not scene:
        return "empty"
    return "available"


def _size_of(graph: dict) -> tuple[int, int]:
    raw = graph.get("img_size") or graph.get("size") or [0, 0]
    try:
        width, height = int(raw[0] or 0), int(raw[1] or 0)
    except (IndexError, TypeError, ValueError):
        return 0, 0
    return (width, height) if width > 0 and height > 0 else (0, 0)


def decode_bbox(box: object, size: tuple[int, int], fmt: str) -> list[float] | None:
    """交付形 `[top-h/2, left-w/2, bottom-h/2, right-w/2]`（yxyx、相对原图中心）→ 像素 `[l,t,r,b]`。

    与 `gbc_tagger.to_moss` 的换算互为逆运算；草稿形（`abs` + `xyxy`）直接返回。
    """
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return None
    width, height = size
    if not (width and height):
        return None
    try:
        first, second, third, fourth = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    if fmt == "xyxy":
        left, top, right, bottom = first, second, third, fourth
    else:
        top, left = first + height / 2, second + width / 2
        bottom, right = third + height / 2, fourth + width / 2
    if right <= left or bottom <= top:
        return None
    return [left, top, right, bottom]


def _cell(px: list[float], size: tuple[int, int]) -> tuple[str, str]:
    """框中心落在哪一格；落在中间带回空串（空串永远不参与判定）。"""
    width, height = size
    cx = (px[0] + px[2]) / 2 / width
    cy = (px[1] + px[3]) / 2 / height
    hor = "left" if cx < _EDGE_LOW else ("right" if cx > _EDGE_HIGH else "")
    ver = "top" if cy < _EDGE_LOW else ("bottom" if cy > _EDGE_HIGH else "")
    return ver, hor


def _mirror_words(text: str, words: tuple[str, ...]) -> str:
    """把方位词换成它的镜像（单趟完成：left↔right / top↔bottom / upper↔lower）。

    单趟是关键：分两次 `left→right` 再 `right→left` 会互相抵消。
    """
    mapping = {"left": "right", "right": "left", "top": "bottom", "bottom": "top",
               "upper": "lower", "lower": "upper"}

    def repl(match: re.Match[str]) -> str:
        word = match.group(0)
        target = mapping[word.lower()]
        return target.capitalize() if word[:1].isupper() else target

    return re.sub(r"\b(" + "|".join(words) + r")\b", repl, text, flags=re.I)


def _position_fixes(text: str, box: list[float], size: tuple[int, int]) -> list[tuple[int, int, str, str]]:
    """这条 caption 里需要改写的方位片段 → `[(start, end, 原文, 改写)]`（按位置倒序）。

    只改**与框相反的那一轴**：横向对就保留 top/bottom，纵向对就保留 left/right。
    框落在中间带时 `_cell` 给空串 ⇒ 不产生修复（宁可不改，也不要瞎改）。
    """
    ver, hor = _cell(box, size)
    found: dict[tuple[int, int], tuple[str, str]] = {}
    for pattern, (want_v, want_h) in _POS_PATTERNS:
        for match in pattern.finditer(text):
            span = match.group(0)
            new = span
            if want_h and hor and want_h != hor:
                new = _mirror_words(new, ("left", "right"))
            if want_v and ver and want_v != ver:
                new = _mirror_words(new, ("top", "bottom", "upper", "lower"))
            if new != span:
                found.setdefault((match.start(), match.end()), (span, new))
    return [(start, end, old, new)
            for (start, end), (old, new) in sorted(found.items(), reverse=True)]


def _apply_spans(text: str, spans: list[tuple[int, int, str, str]]) -> str:
    for start, end, _old, new in spans:  # 倒序替换，前面片段的偏移不失效
        text = text[:start] + new + text[end:]
    return text


def _is_fallback(caption: str, texts: object) -> bool:
    """这条 item 是不是 GBC 兜底稿（等于或结尾等于它）。兜底稿一律不改写。

    `layout_gap` 判「模型其实没写」用的就是这个等式：改掉兜底稿里的方位词，既可能凭空
    造出一个 gap（触发详情页反复自动重生成），也可能把真 gap 抹掉（残缺稿被当成完整）。
    """
    if not isinstance(texts, (list, tuple, set, frozenset)):
        return False
    return any(text and (caption == str(text) or caption.endswith(str(text))) for text in texts)


def fix_positions(payload: dict, graph: dict, *,
                  fallback_texts: object = ()) -> list[dict[str, str]]:
    """交付前把与框相反的方位词**改成框所在的那一格**（几何胜），返回改了什么。

    ⚠ 这是本模块唯一的**写操作**，只动 `layout.items[].caption` 与 `parts.items[].caption`
    里的方位片段：不改实体、不改坐标、不改归属、不动 caption 正文。理由：方位有唯一真源
    （SAM3 的框），而模型实测会左右不分（0319 六条 item 五条水平镜像）；这是能把错误
    确定性修掉的唯一一类冲突。归属类冲突没有可判定的正确答案，仍然只记录。

    `fallback_texts`：GBC 兜底稿集合（`moss_layout.fallback_captions`）。这些 item 不改——
    它们要被 `layout_gap` 判成「没写」以便重生成，改了就把判据弄坏。
    """
    layout = _as_dict(payload.get("layout"))
    items = _as_list(layout.get("items"))
    size = _size_of(graph)
    if not items or not (size[0] and size[1]):
        return []
    fmt = _text(layout.get("bbox_format"))
    parts_items = _as_list(_as_dict(payload.get("parts")).get("items"))
    fixes: list[dict[str, str]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        caption = _text(item.get("caption"))
        box = decode_bbox(item.get("bbox"), size, fmt)
        if not caption or box is None or _is_fallback(caption, fallback_texts):
            continue
        spans = _position_fixes(caption, box, size)
        if not spans:
            continue
        item["caption"] = _apply_spans(caption, spans)
        # parts 是前端展示用的同一份文字：不同步就会出现「面板写 left、交付写 right」
        if index < len(parts_items) and isinstance(parts_items[index], dict):
            mirror = _text(parts_items[index].get("caption"))
            mirror_spans = _position_fixes(mirror, box, size) if mirror else []
            if mirror_spans:
                parts_items[index]["caption"] = _apply_spans(mirror, mirror_spans)
        for _start, _end, old, new in spans:
            fixes.append({"kind": "position", "where": f"items[{index}]", "from": old, "to": new,
                          "text": f"items[{index}] 方位改写：{old} → {new}"})
    return fixes[:_MAX_ISSUES]


def position_conflicts(payload: dict, graph: dict,
                       fallback_texts: object = ()) -> list[dict[str, str]]:
    """item 里的方位词 vs 它自己那条框。同一份 payload 内部就能判，不需要看图。

    与 `fix_positions` 共用 `_position_fixes` 这一份规则：**冲突数恒等于可改写数**，
    不会出现「报了 6 条、改了 7 处」这种对不上的账。一条 caption 里两处方位的，
    算两条（那条 item 确实写错了两处）。

    `fallback_texts`（GBC 兜底稿）不参与：那些 item 由 `layout_gap` 判「模型没写」并触发
    重生成，这里再报一遍只是噪声，而且改了会弄坏 `layout_gap` 的等式判据。
    """
    layout = _as_dict(payload.get("layout"))
    items = _as_list(layout.get("items"))
    size = _size_of(graph)
    if not items or not (size[0] and size[1]):
        return []
    fmt = _text(layout.get("bbox_format"))
    out: list[dict[str, str]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        caption = _text(item.get("caption"))
        box = decode_bbox(item.get("bbox"), size, fmt)
        if not caption or box is None or _is_fallback(caption, fallback_texts):
            continue
        for _start, _end, old, new in sorted(_position_fixes(caption, box, size),
                                             key=lambda span: span[0]):
            out.append({"kind": "position", "where": f"items[{index}]",
                        "detail": f"文字写 {old}，按框应为 {new}",
                        "text": f"items[{index}] 方位与框矛盾：文字写 {old}，按框应为 {new}"})
    return out[:_MAX_ISSUES]


def _claims(text: str) -> dict[str, int]:
    return {"viewer": len(_RX_VIEWER.findall(text)), "his": len(_RX_HIS.findall(text)),
            "male": len(_RX_MALE.findall(text))}


def _absent(scene: dict, tags: object) -> list[str]:
    """缺席人物：**用同一份 tags 现算**，不信 payload 里那份快照。

    存量实测（2026-11-19）：`scene.absent` 是写入时进程的代码快照，换当前代码重算会不一样
    （`girl`/`woman` 等价口径是后加的）。对账层要是信快照，就会跟着旧告警一起误判。
    """
    if isinstance(tags, (list, tuple)) and tags:
        from app.services import scene_brief
        fresh = scene_brief.classify(scene, tags) or {}
        return [str(word).strip().lower() for word in fresh.get("absent") or []]
    return [str(word).strip().lower() for word in scene.get("absent") or []]


def _evidence(scene: dict, tags: object) -> Evidence:
    actors = _as_list(scene.get("actors"))
    who = " ".join(_text(actor.get("who")).lower() for actor in actors if isinstance(actor, dict))
    names = [_norm(tag) for tag in tags] if isinstance(tags, (list, tuple)) else []
    return {
        "actors": len(actors),
        "pov_body": len(scene.get("pov_body") or []),
        "contact": len(scene.get("contact") or []),
        "male_actor": any(word in who.split() for word in _MALE_WORDS),
        "absent": _absent(scene, tags),
        # 观者归属的标签级证据只有 pov_hands*；own_hands* 是「同一人的自身动作」
        # （moss_layout.pov_body_hint 已作区分，这里必须同口径，否则会把她的手记成观者的）。
        "tag_viewer": any(name.startswith("pov_hands") for name in names),
        "tag_male": any(name in _TAG_MALE or name.startswith("sex") for name in names),
    }


def attribution_issues(payload: dict, scene: dict | None,
                       tags: object) -> tuple[list[dict], list[dict]]:
    """caption/items 的归属断言 × 结构化证据 →（冲突, 缺口）。"""
    layout = _as_dict(payload.get("layout"))
    summary = _as_dict(layout.get("summary"))
    items = _as_list(layout.get("items"))
    caption = _text(summary.get("caption"))
    item_text = " ".join(_text(item.get("caption")) for item in items if isinstance(item, dict))
    claims = _claims(caption + " " + item_text)

    conflict: list[dict] = []
    gaps: list[dict] = []
    has_scene = scene is not None
    # 标签级证据不依赖观察：观察不可用时 `pov_hands` / `hetero` 仍然算数。
    evidence = _evidence(scene or {}, tags)
    if has_scene:
        for word in evidence["absent"]:  # 观察明确否认，文字却写了 ⇒ 身份/归属级冲突
            if word and re.search(r"\b" + re.escape(str(word)) + r"\b", caption + " " + item_text,
                                  re.I):
                conflict.append({"kind": "identity", "where": "caption",
                                 "detail": f"观察判 {word} absent，文字仍写 {word}",
                                 "text": f"观察判「{word}」不在画面里，文字仍写「{word}」"})

    if not any(claims.values()):
        return conflict[:_MAX_ISSUES], gaps
    if claims["viewer"]:
        if not (evidence["pov_body"] or evidence["tag_viewer"]):
            if has_scene:
                gaps.append({"kind": "unsupported", "where": "caption",
                             "detail": "观者身体断言没有 pov_body / pov_hands 支撑",
                             "text": "「观者的身体」没有证据：观察没看到观者肢体，标签也没有 pov_hands"})
            else:
                gaps.append({"kind": "unavailable", "where": "caption",
                             "detail": "观察不可用，观者身体无法判定",
                             "text": "整图观察不可用：观者身体无法判定，不能读成「没入画」"})
    if claims["his"] or claims["male"]:
        denied = has_scene and any(word in _MALE_WORDS for word in evidence["absent"])
        if denied:
            conflict.append({"kind": "attribution", "where": "caption",
                             "detail": "观察判男方缺席，文字仍写男性/他的",
                             "text": "男方归属无依据：观察判男方不在画面里，文字仍写「他的」"})
        elif not (evidence["male_actor"] or evidence["tag_male"]):
            if has_scene:
                gaps.append({"kind": "unsupported", "where": "caption",
                             "detail": "男性断言既无观察证据也无标签支撑",
                             "text": "「男方」既没被观察看到，标签里也没有男性"})
            else:
                gaps.append({"kind": "unavailable", "where": "caption",
                             "detail": "观察不可用，男性断言无法判定",
                             "text": "整图观察不可用：男方归属无法判定，不能读成「不在场」"})
        elif not (evidence["contact"] or evidence["pov_body"]):
            # 有第二个人，但没有任何接触/身体归属证据 ⇒ 归属保持未确定，这不是冲突。
            gaps.append({"kind": "undetermined", "where": "caption",
                         "detail": "男方存在但无 contact/pov_body，归属未定",
                         "text": "只证明有第二个人，没有接触或观者身体证据 ⇒ 归属未确定"})
    return conflict[:_MAX_ISSUES], gaps[:_MAX_ISSUES]


def event_gaps(payload: dict, tags: object) -> list[dict]:
    """标签点明的事件，文字里有没有写——evidence → claims 方向（2026-11-19）。

    与 `attribution_issues` 互补：那边查「写了但没依据」，这边查「有依据却没写」。
    0357 真机：标签 `sex_from_behind` + `cum_overflow` 全在，caption 却只写单人姿态，
    一个字没提对方和体液——这是最严重的一类偏科，而且不产生任何冲突信号。
    ⚠ 0357 第二次真机：只写「另一个人的臀部可见」仍然算漏写（没有动作与接触）⇒
    判据升级为「对方存在 + 接触/动作」双证据，见 `moss_layout.event_missing`。
    """
    from app.services import moss_layout

    layout = _as_dict(payload.get("layout"))
    summary = _as_dict(layout.get("summary"))
    items = _as_list(layout.get("items"))
    written = {
        "caption": _text(summary.get("caption")),
        "items": [{"caption": _text(item.get("caption"))}
                  for item in items if isinstance(item, dict)],
    }
    return [{"kind": problem["kind"], "where": "caption",
             "detail": problem["detail"], "text": problem["text"]}
            for problem in moss_layout.event_missing(written, tags)][:_MAX_ISSUES]


class _ContactSite(TypedDict):
    tag: str
    write: str
    must: str
    forbid: tuple[str, ...]


# ── 接触落点（2026-11-19，0353 真机）──────────────────────────────────────
# 标签 `penis_on_face` + 文字 "A pink, veiny penis is inserted into her mouth"：
# 同一事实的两个说法，方向明确。判定只认两件事——落点是否真的写了
# （`moss_layout._CONTACT_SITES` 的 `must` 判定式），以及禁止说法有没有出现。
# 都没有 ⇒ gap（漏写）；有禁止没有必须 ⇒ conflict。若禁止说法本身落在另一个命中标签的
# 「已写」区间里（多落点图，例如同时有 penis_on_face 与 cum_in_mouth），不算冲突。
def _forbidden_hit(low: str, word: str, spans: list[tuple[int, int]]) -> bool:
    """禁止说法是否出现在任一「已写落点」区间之外。"""
    start = 0
    while (pos := low.find(word, start)) >= 0:
        if not any(first <= pos < last for first, last in spans):
            return True
        start = pos + 1
    return False


def contact_site_issues(payload: dict, tags: object) -> tuple[list[dict], list[dict]]:
    """标签点明接触落点，文字却写在别处 ⇒（冲突, 缺口）。

    position / attribution / event 三类都查不到这类矛盾：方位只认框、归属只认证据、
    事件只认「有没有写」。0353 是「写了，但写错了地方」，必须单独有一类。
    """
    from app.services import moss_layout

    layout = _as_dict(payload.get("layout"))
    summary = _as_dict(layout.get("summary"))
    items = _as_list(layout.get("items"))
    text = _text(summary.get("caption")) + " " + " ".join(
        _text(item.get("caption")) for item in items if isinstance(item, dict))
    if not text.strip():
        return [], []
    sites = cast(list[_ContactSite], moss_layout.contact_sites(tags))
    if not sites:
        return [], []
    low = text.lower()
    spans: list[tuple[int, int]] = []
    written: set[str] = set()
    for site in sites:
        for found in re.finditer(site["must"], text, re.I):
            spans.append((found.start(), found.end()))
            written.add(site["tag"])
    conflicts: list[dict] = []
    gaps: list[dict] = []
    for site in sites:
        if site["tag"] in written:
            continue
        hit = next((word for word in site["forbid"]
                    if _forbidden_hit(low, word, spans)), "")
        if hit:
            conflicts.append({
                "kind": "contact_site", "where": "caption",
                "detail": f"标签 {site['tag']} 要求「{site['write']}」，文字写 {hit}",
                "text": f"接触落点冲突：标签说「{site['write']}」，文字写成「{hit}」"})
        else:
            gaps.append({
                "kind": "missing_contact_site", "where": "caption",
                "detail": f"标签 {site['tag']} 要求接触写在「{site['write']}」，文字没写",
                "text": f"接触落点缺失：标签要求「{site['write']}」，caption 没写清"})
    return conflicts[:_MAX_ISSUES], gaps[:_MAX_ISSUES]


def audit(payload: dict, graph: dict, *, tags: object = (),
          scene: dict | None = None, fallback_texts: object = ()) -> dict[str, object]:
    """一次对账：`payload`（compose 产物）× `graph`（GBC 场景图）× 整图观察。

    纯函数：不改入参、不写盘、不调模型；可对存量 payload 反复回放。
    `fallback_texts` 透传给 `position_conflicts`（兜底稿不参与方位判定）。
    """
    state = scene_state(scene)
    conflicts = position_conflicts(payload, graph, fallback_texts)
    attr_conflict, gaps = attribution_issues(payload, scene, tags)
    contact_conflict, contact_gap = contact_site_issues(payload, tags)
    gaps = [*gaps, *event_gaps(payload, tags), *contact_gap]
    # 不做跨 kind 去重：position 的 where 是 items[i]、归属类固定 caption，本来不会撞；
    # 同一条 item 的两处方位的必须各留一条，否则「报几条 = 改几处」对不上。
    merged: list[dict] = [*conflicts, *attr_conflict, *orientation_conflicts(payload, tags),
                          *contact_conflict]
    layout = _as_dict(payload.get("layout"))
    items = _as_list(layout.get("items"))
    summary = _as_dict(layout.get("summary"))
    item_text = " ".join(_text(item.get("caption")) for item in items if isinstance(item, dict))
    return {
        "scene": state,
        "conflicts": merged[:_MAX_ISSUES],
        "gaps": gaps,
        "checked": {
            "items": len(items),
            "position_words": sum(
                1 for item in items if isinstance(item, dict)
                and any(pattern.search(_text(item.get("caption"))) for pattern, _ in _POS_PATTERNS)),
            "claims": _claims(_text(summary.get("caption")) + " " + item_text),
        },
    }
