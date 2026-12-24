"""Resolve scene-linked outfits from the original prose behind each beat."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.services import character_state_card, scene_card, scene_illustration, wardrobe_catalog

_CLAUSE_RE = re.compile(r"[^，,。！？!?；;\n]+")
_CHANGE = r"换上了?|换成了?|换回了?|换好了?|换了|改穿了?|换穿了?|穿上了?|穿回了?"
_REMOVE = r"脱下了?|脱掉了?|卸下了?|褪下了?"
_CHANGE_RE = re.compile(_CHANGE)
_REMOVE_RE = re.compile(_REMOVE)
_WEAR_RE = re.compile(f"{_CHANGE}|{_REMOVE}|穿着|身穿|身着|身披|只穿|穿了|一身|一袭")
_UNREALIZED_RE = re.compile(r"没|未|不曾|想|打算|准备|试图|就要|还要|如果|若是|本该|回忆|曾经|当年")
_OTHER_WEARER_RE = re.compile(r"看见|看到|看着|望着|见到|注视|帮|替|让|给")
_COMPLETED_RE = re.compile(r"(?:早已|已经|已然|已|刚换好)$")
_OUTFIT_TERMS = sorted(
    set(character_state_card._TEXT_CLOTHING_CUES) | set(wardrobe_catalog.WARDROBE_MAIN_TERMS),
    key=lambda term: (-len(term), term),
)
_CLASSIFIER_RE = re.compile(r"^(?:一|两|那|这)?[件套身条袭]")
_OUTFIT_RE = re.compile(
    r"(?P<name>[\w·]{0,18}?(?:"
    + "|".join(re.escape(term) for term in _OUTFIT_TERMS if len(term) > 1)
    + r"))"
)


@dataclass
class Clip:
    scene: str
    text: str
    cast: list[str]
    beats: list[dict]


def _owner(prefix: str, cast: list[str], narrator: str) -> str:
    prefix = prefix.strip()
    if _UNREALIZED_RE.search(prefix):
        return ""
    named = [name for name in cast if name in prefix]
    if len(named) == 1:
        name = named[0]
        return "" if _OTHER_WEARER_RE.search(prefix.split(name, 1)[1]) else name
    if prefix.startswith("我") and narrator in cast and not named:
        return narrator
    if len(cast) == 1 and not _OTHER_WEARER_RE.search(prefix) and (
        not prefix or re.fullmatch(r"(?:随后|接着|然后|此时)?(?:她|他)(?:又|仍|已经|刚|随即)?", prefix)
    ):
        return cast[0]
    return ""


def _events(prose: str, beat: dict, cast: list[str], narrator: str) -> list[tuple[str, str, bool]]:
    """Get wearer, outfit label and whether it begins during the beat."""
    events = []
    facts = scene_illustration.beat_wardrobe(beat)
    for clause_match in _CLAUSE_RE.finditer(prose):
        clause = clause_match.group()
        predicates: list[re.Match[str]] = []
        for predicate in _WEAR_RE.finditer(clause):
            if predicate.group() not in ("一身", "一袭") or not predicates or predicate.start() > predicates[-1].end():
                predicates.append(predicate)
        actor = ""
        for index, predicate in enumerate(predicates):
            if index == 0:
                actor = _owner(clause[:predicate.start()], cast, narrator)
            if not actor:
                continue
            end = predicates[index + 1].start() if index + 1 < len(predicates) else len(clause)
            raw_tail = clause[predicate.end():end].lstrip()
            tail = _CLASSIFIER_RE.sub("", raw_tail, count=1)
            fallback = _OUTFIT_RE.match(tail)
            if _REMOVE_RE.fullmatch(predicate.group()):
                if fallback:
                    events.append((actor, "", True))
                continue
            # 接受判据提取的完整短语，逐字核对穿着动作、实际归属和服装名称。
            supported = {
                fact["outfit"] for fact in facts
                if fact["actor"] == actor and fact["evidence"] in prose
                and tail.startswith(fact["outfit"])
                and predicate.group() + raw_tail[:len(raw_tail) - len(tail) + len(fact["outfit"])] in fact["evidence"]
            }
            outfit = fallback.group("name") if fallback else ""
            if len(supported) == 1:
                outfit = next(iter(supported))
            if outfit:
                change = bool(_CHANGE_RE.fullmatch(predicate.group()))
                completed = _COMPLETED_RE.search(clause[:predicate.start()]) or predicate.group().startswith("换好")
                events.append((actor, outfit, change and not completed))
    return events


def _outfit_label(known: list[str], outfit: str) -> str:
    """An unqualified garment can refer to one established outfit of that kind."""
    if outfit in known:
        return outfit
    kind = wardrobe_catalog.wardrobe_key(outfit)
    if outfit == kind:
        matches = [label for label in known if wardrobe_catalog.wardrobe_key(label) == kind]
        if matches:
            return matches[0] if len(matches) == 1 else ""
    known.append(outfit)
    return outfit


def _beat_prose(clip: Clip) -> list[str]:
    """Locate excerpts in order, restoring the beginning of the first matched clause."""
    body = scene_card.without_scene_dialogue(clip.text)
    windows = []
    cursor = 0
    for beat in clip.beats:
        first = None
        end = cursor
        for raw in scene_illustration.beat_sources(beat):
            source = scene_card.without_scene_dialogue(raw).strip()
            start = body.find(source, end) if source else -1
            if start >= 0:
                if first is None:
                    first = start
                end = start + len(source)
        if first is None:
            windows.append("")
            continue
        clause_start = max(body.rfind(mark, cursor, first) for mark in "，,。！？!?；;\n") + 1
        windows.append(body[max(cursor, clause_start):end])
        cursor = end
    return windows


def plan(clips: list[Clip], *, narrator: str) -> dict[str, dict[str, list[str]]]:
    """Annotate beats and collect the outfits they reference in first-use order per scene."""
    known: dict[str, list[str]] = {}
    current: dict[str, str] = {}
    inventories: dict[str, dict[str, list[str]]] = {}
    for clip in clips:
        inventory = inventories.setdefault(clip.scene, {})
        for beat, prose in zip(clip.beats, _beat_prose(clip), strict=True):
            excluded = set(clip.cast) if "空镜" in str(beat.get("framing") or "") else set()
            if beat.get("viewpoint") == "pov":
                excluded.add(narrator)
            uses: dict[str, list[dict[str, str]]] = {
                actor: [{"outfit": current[actor], "phase": "start"}]
                for actor in clip.cast if actor in current
                and (len(clip.cast) == 1 or actor in prose)
            }
            observed = set()
            for actor, outfit, transition in _events(prose, beat, clip.cast, narrator):
                label = _outfit_label(known.setdefault(actor, []), outfit) if outfit else ""
                if not label:
                    current.pop(actor, None)
                    continue
                previous = current.get(actor)
                current[actor] = label
                entries = uses.setdefault(actor, [])
                if transition and label != previous:
                    entries.append({"outfit": label, "phase": "after_change"})
                elif actor not in observed:
                    uses[actor] = [{"outfit": label, "phase": "start"}]
                elif label != previous:
                    entries.append({"outfit": label, "phase": "later"})
                observed.add(actor)
            uses = {actor: entries for actor, entries in uses.items() if actor not in excluded}
            for actor, entries in uses.items():
                labels = inventory.setdefault(actor, [])
                for entry in entries:
                    if entry["outfit"] not in labels:
                        labels.append(entry["outfit"])
            beat["wardrobe_refs"] = [{"name": name, "uses": entries} for name, entries in uses.items()]
    return inventories
