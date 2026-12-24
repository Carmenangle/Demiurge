"""视频导演计划与质量审计的纯逻辑层。

本模块只消费现有 ShotPlan / video_beats，不调用模型、不读存储、不改原计划。
它把现有字段收拢成可供审核智能体消费的稳定投影，并报告历史数据的降级情况。
"""
from __future__ import annotations

from collections import Counter
import json
import re
from dataclasses import dataclass, field, replace
from itertools import accumulate
from typing import Any, Sequence

from app.services import scene_card, scene_illustration, shot_plan, video_prompt
from app.services.actor_names import same_actor_name
from app.services.image_prompt_profiles import _scene_for_model
from app.services.image_prompt_profiles._base import (
    _appearance_segments,
    _character_labels,
    _replace_character_name,
    _subject_appearance_fact_groups,
)
from app.services.image_prompt_profiles.moss import assert_model_payload

_DIRECTOR_FIELDS: dict[str, dict[str, Any]] = {
    "shot_index": {"type": "integer", "minimum": 0},
    "beat_index": {"type": "integer", "minimum": 0},
    "sources": {"type": "array", "items": {"type": "string"}, "minItems": 1},
    "video_action": {"type": "string", "minLength": 1, "maxLength": 400},
    "visible_result": {"type": "string", "minLength": 1, "maxLength": 400},
    "environment": {"type": "string", "maxLength": 240},
    "continuity": {"type": "string", "maxLength": 120},
}
_JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", re.IGNORECASE | re.DOTALL)


_SCHEMA_DESCRIPTIONS = {
    "zh": {
        "video_action": "直白的可见物理动作，包含施动者、部位和对象",
        "visible_result": "动作后立即可见的状态或位置变化，不重复动作",
        "environment": "本拍可见且有据可查的地标、光线或空间关系。没有则为空",
        "continuity": "仅首拍，现有首帧可见的身份、当下衣着或空间锚点。无资料则为空",
    },
    "en": {
        "video_action": "A literal visible physical action with subject, body part and object",
        "visible_result": "The immediate visible state or position change, without repeating the action",
        "environment": "Grounded landmarks, lighting or spatial relations visible in this beat. Empty if absent",
        "continuity": "Opening beat only: visible identity, current wardrobe or spatial anchor. Empty if unsupported",
    },
    "ja": {
        "video_action": "主体、身体部位、対象を含む、目に見える物理的な動作",
        "visible_result": "動作直後に見える状態または位置の変化。動作の言い換えは禁止",
        "environment": "このビートで確認できる目印、照明、空間関係。根拠がなければ空欄",
        "continuity": "冒頭ビートのみ。初期画像に見える人物の外見、現在の衣装、空間の目印。根拠がなければ空欄",
    },
    "ko": {
        "video_action": "주체, 신체 부위와 대상을 포함한 명확한 물리적 동작",
        "visible_result": "동작 직후 보이는 상태 또는 위치 변화. 동작을 반복하지 않음",
        "environment": "이 비트에서 확인되는 지형물, 조명, 공간 관계. 근거가 없으면 비움",
        "continuity": "첫 비트만. 첫 프레임에서 보이는 외형, 현재 의상 또는 공간 단서. 근거가 없으면 비움",
    },
}


def director_response_format(beat_count: int, *, lang: str = "zh") -> dict[str, Any]:
    descriptions = _SCHEMA_DESCRIPTIONS.get(lang, _SCHEMA_DESCRIPTIONS["zh"])
    fields = {
        key: {**schema, **({"description": descriptions[key]} if key in descriptions else {})}
        for key, schema in _DIRECTOR_FIELDS.items()
    }
    return {
        "type": "json_schema",
        "json_schema": {"name": "video_director", "strict": True, "schema": {
            "type": "object",
            "required": ["beats"],
            "additionalProperties": False,
            "properties": {"beats": {
                "type": "array",
                "minItems": beat_count,
                "maxItems": beat_count,
                "items": {
                    "type": "object",
                    "properties": fields,
                    "required": list(_DIRECTOR_FIELDS),
                    "additionalProperties": False,
                },
            }},
        }},
    }


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate_director_field")
    return result


def _reject_json_constant(_: str) -> Any:
    raise ValueError("non_json_constant")


def _text(value: object) -> str:
    return str(value or "").strip()


def _normalized_director_text(value: str) -> str:
    return re.sub(r"[\s\u3000，,。.!！？?；;：:]", "", value).casefold()


def _director_anonymization_names(
    plan: VideoDirectorPlan, registered_names: Sequence[str],
) -> list[str]:
    """Return the one name list shared by model input and repair validation.

    Explicitly registered names are the character boundary.  ``subjects`` can contain
    landmarks or pronouns produced by upstream shot extraction, so they must not enlarge
    the anonymous-character ordinal list when a registration list is available.  The
    no-registration compatibility path keeps the historical subject projection used by
    older callers and tests.
    """
    explicit = list(dict.fromkeys(
        name.strip() for name in registered_names
        if isinstance(name, str) and name.strip()
    ))
    if explicit:
        names = explicit
    else:
        names = list(dict.fromkeys(
            subject.strip() for shot in plan.shots for subject in shot.subjects
            if isinstance(subject, str) and subject.strip()
        ))
    names.sort(key=len, reverse=True)
    return names


def _registered_name_map(
    plan: VideoDirectorPlan, registered_names: Sequence[str], *, shot_index: int | None = None,
) -> dict[str, str]:
    """Recreate the stable anonymous labels used for this director projection.

    Repair normalization is restricted to explicitly registered names visible in the
    same shot.  The optional shot filter does not change ordinal labels, it only limits
    which names may be normalized in that shot.
    """
    names = _director_anonymization_names(plan, registered_names)
    labels = dict(zip(names, _character_labels(len(names)), strict=False))
    allowed = {
        name.strip() for name in registered_names
        if isinstance(name, str) and name.strip()
    }
    if shot_index is not None:
        shot = next((item for item in plan.shots if item.shot_index == shot_index), None)
        visible = set(shot.subjects) if shot is not None else set()
        allowed &= visible
        # A shorter visible name can be a substring of another subject.  Without a
        # token boundary for CJK text, normalizing it would silently rename the other
        # subject, so ambiguous same-shot names stay strict and go to fallback.
        if any(
            left != right and (left in right or right in left)
            for left in allowed for right in visible if left != right
        ):
            allowed = set()
    return {name: labels[name] for name in allowed if name in labels}


def _anonymize_registered_text(text: str, name_map: dict[str, str]) -> str:
    if not isinstance(text, str):
        raise TypeError("director_text_must_be_string")
    result = text
    for name, label in name_map.items():
        result = _replace_character_name(result, name, label)
    return result


def _values(value: object) -> tuple[object, ...]:
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return ()


def _number(value: object, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        return int(float(value))
    except (ValueError, OverflowError):
        return default


def _offset(value: object) -> int | None:
    number = _number(value, -1)
    return number if number >= 0 else None


@dataclass(frozen=True)
class VideoDirectorBeat:
    """一个可执行视频节拍的只读投影。"""

    index: int
    duration_s: int
    cut: bool
    framing: str = ""
    camera_position: str = ""
    camera_motion: str = ""
    subject_motion: str = ""
    description: str = ""
    video_action: str = ""
    sound_cue: str = ""
    viewpoint: str = ""
    sources: tuple[str, ...] = ()
    focus: str = ""
    visible_result: str = ""
    environment: str = ""
    continuity: str = ""

    def _action(self) -> tuple[str, str]:
        return video_prompt._beat_action_text({"video_action": self.video_action, "description": self.description})

    @property
    def action_text(self) -> str:
        """视频执行槽的真实文本，遵守 T179 的 fallback 口径。"""
        return self._action()[0]

    @property
    def action_source(self) -> str:
        return self._action()[1]


@dataclass(frozen=True)
class ContinuityLock:
    """跨镜保持的身份、服装、道具、地点与屏幕方向事实。"""

    character_identity: tuple[str, ...] = ()
    wardrobe: tuple[str, ...] = ()
    prop_state: tuple[str, ...] = ()
    location_state: tuple[str, ...] = ()
    screen_direction: tuple[str, ...] = ()


@dataclass(frozen=True)
class DirectorState:
    """单镜开始/结束时可见的状态；只填有据可查的字段。"""

    location: str = ""
    subjects: tuple[str, ...] = ()
    character_identity: tuple[str, ...] = ()
    wardrobe: tuple[str, ...] = ()
    props: tuple[str, ...] = ()
    screen_direction: str = ""
    visible_result: str = ""
    origin: str = "missing"


@dataclass(frozen=True)
class VideoDirectorShot:
    """一个镜头的导演层投影。"""

    shot_index: int
    shot_type: str
    start_anchor: str
    end_anchor: str
    locale: str
    scene_key: str
    scene_anchor: str
    paragraphs: tuple[int, ...]
    image_key: str
    image_timing: str
    image_time_s: int
    subjects: tuple[str, ...]
    beats: tuple[VideoDirectorBeat, ...]
    duration_s: int = 0
    start_offset: int | None = None
    scope_end_offset: int | None = None
    image_source: str = ""
    start_state: DirectorState | None = None
    end_state: DirectorState | None = None


def _shot_report(shot: VideoDirectorShot) -> dict[str, Any]:
    """Expose the ledger and cast that were carried into the audit projection."""
    return {
        "shot_index": shot.shot_index,
        "shot_type": shot.shot_type,
        "paragraphs": list(shot.paragraphs),
        "subjects": list(shot.subjects),
        "beat_count": len(shot.beats),
    }


@dataclass(frozen=True)
class VideoDirectorPlan:
    """由现有 ShotPlan 映射出的稳定导演计划。"""

    sequence_id: str
    total_duration_s: int
    shots: tuple[VideoDirectorShot, ...]
    warnings: tuple[str, ...] = ()
    continuity_lock: ContinuityLock = field(default_factory=ContinuityLock)
    director_completion: tuple[tuple[int, int, tuple[str, ...]], ...] = ()


def _get(value: object, key: str, default: object = "") -> object:
    if isinstance(value, dict):
        return value.get(key, default)
    return getattr(value, key, default)


def _parse_state(value: object) -> DirectorState | None:
    if isinstance(value, DirectorState):
        return value
    if not isinstance(value, dict):
        return None
    return DirectorState(
        location=_text(value.get("location")),
        subjects=tuple(item for raw in _values(value.get("subjects")) if (item := _text(raw))),
        character_identity=tuple(
            item for raw in _values(value.get("character_identity")) if (item := _text(raw))
        ),
        wardrobe=tuple(item for raw in _values(value.get("wardrobe")) if (item := _text(raw))),
        props=tuple(item for raw in _values(value.get("props")) if (item := _text(raw))),
        screen_direction=_text(value.get("screen_direction")),
        visible_result=_text(value.get("visible_result")),
        origin=_text(value.get("origin")) or "source",
    )


def _normalize_beat(raw: dict[str, Any], index: int) -> VideoDirectorBeat:
    return VideoDirectorBeat(
        index=index,
        duration_s=max(1, _number(raw.get("duration_s") or 2, 2)),
        cut=bool(raw.get("cut")),
        framing=_text(raw.get("framing")),
        camera_position=_text(raw.get("camera_position")),
        camera_motion=_text(raw.get("camera_motion")),
        subject_motion=_text(raw.get("subject_motion")),
        description=_text(raw.get("description")),
        video_action=_text(raw.get("video_action")),
        sound_cue=_text(raw.get("sound_cue")),
        viewpoint=_text(raw.get("viewpoint")),
        sources=tuple(source for source in scene_illustration.beat_sources(raw) if source.strip()),
        focus=_text(raw.get("focus")),
        visible_result=_text(raw.get("visible_result")),
        environment=_text(raw.get("environment")),
        continuity=_text(raw.get("continuity")),
    )


def _normalize_shot(raw: object, index: int, anchor: object) -> VideoDirectorShot:
    if isinstance(raw, VideoDirectorShot):
        return raw
    raw_beats = _values(_get(raw, "video_beats", _get(raw, "shot_video_beats")))
    beats = tuple(_normalize_beat(item, beat_index)
                  for beat_index, item in enumerate(raw_beats) if isinstance(item, dict))
    start_anchor = _text(_get(raw, "start_anchor", _get(raw, "anchor")))
    start_offset = _offset(_get(raw, "start_offset"))
    hint_offset = _offset(_get(anchor, "anchor_offset"))
    same_anchor = bool(start_anchor and start_anchor == _text(_get(anchor, "anchor"))
                       and (hint_offset is None or start_offset == hint_offset))
    # 只从配对判据恢复段落、角色，防止错配正文中重复的锚点。
    ledger = (_get(anchor, "paragraphs") if same_anchor else ()) or _get(raw, "paragraphs")
    paragraphs = tuple(dict.fromkeys(
        number for item in _values(ledger) if (number := _offset(item)) is not None
    ))
    cast = _get(raw, "subjects", _get(raw, "characters", None))
    if cast is None and same_anchor:
        cast = _get(anchor, "subjects")
    subjects = tuple(dict.fromkeys(name for item in _values(cast) if (name := _text(item))))
    duration = sum(beat.duration_s for beat in beats)
    return VideoDirectorShot(
        shot_index=_number(_get(raw, "shot_index"), index),
        shot_type=_text(_get(raw, "shot_type")),
        start_anchor=start_anchor,
        end_anchor=_text(_get(raw, "end_anchor")),
        locale=_text(_get(raw, "locale", _get(raw, "shot_locale"))),
        scene_key=_text(_get(raw, "scene_key")),
        scene_anchor=_text(_get(raw, "scene_anchor")),
        paragraphs=paragraphs,
        image_key=_text(_get(raw, "image_key")),
        image_timing=_text(_get(raw, "image_timing", "start")) or "start",
        image_time_s=_number(_get(raw, "image_time_s", 0), -1),
        subjects=subjects,
        beats=beats,
        duration_s=_number(_get(raw, "duration_s"), duration),
        start_offset=start_offset,
        scope_end_offset=_offset(_get(raw, "scope_end_offset")),
        image_source=_text(_get(raw, "image_source")),
        start_state=_parse_state(_get(raw, "start_state", None)),
        end_state=_parse_state(_get(raw, "end_state", None)),
    )


def _screen_side(text: object) -> str:
    value = _text(text)
    if not value:
        return ""
    left = bool(re.search(r"左|(?<![a-z])left(?![a-z])", value, re.IGNORECASE))
    right = bool(re.search(r"右|(?<![a-z])right(?![a-z])", value, re.IGNORECASE))
    if left == right:
        return ""
    return "left" if left else "right"


def _scene_props(spec: dict[str, Any]) -> tuple[str, ...]:
    raw_facts = spec.get("scene_facts")
    facts: dict[str, Any] = raw_facts if isinstance(raw_facts, dict) else {}
    props: list[str] = []
    for raw in _values(facts.get("fixed_props")):
        if isinstance(raw, dict):
            item = _text(raw.get("item"))
            if not item:
                continue
            token = item
            position = _text(raw.get("position"))
            if position and position != "unspecified":
                token += f"@{position}"
            condition = _text(raw.get("condition"))
            if condition:
                token += f"({condition})"
            props.append(token)
        elif _text(raw):
            props.append(_text(raw))
    if not props:
        props.extend(_text(raw) for raw in _values(facts.get("landmarks")) if _text(raw))
    return tuple(dict.fromkeys(props))


def _state_entries(entries: tuple[str, ...]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for entry in entries:
        owner, separator, value = entry.partition("：")
        owner, value = owner.strip(), value.strip()
        if separator and owner and value:
            pairs.append((owner, value))
    return pairs


def _apply_director_context(
    shots: tuple[VideoDirectorShot, ...], scene_specs: Sequence[dict] | None,
) -> tuple[tuple[VideoDirectorShot, ...], ContinuityLock]:
    specs = list(scene_specs) if scene_specs is not None else []
    if len(specs) != len(shots):
        specs = [
            specs[index] if index < len(specs) and isinstance(specs[index], dict) else {}
            for index in range(len(shots))
        ]
    casts: list[tuple[str, ...]] = []
    for shot, spec in zip(shots, specs, strict=True):
        raw_cast = spec.get("director_cast", shot.subjects)
        cast = tuple(dict.fromkeys(_text(name) for name in _values(raw_cast) if _text(name)))
        casts.append(cast or shot.subjects)
    all_names = list(dict.fromkeys(name for cast in casts for name in cast))
    identity_lock: dict[str, str] = {}
    wardrobe_lock: dict[str, str] = {}
    prop_lock: dict[str, tuple[str, ...]] = {}
    location_lock: dict[str, str] = {}
    direction_lock: dict[str, str] = {}
    enriched: list[VideoDirectorShot] = []
    for shot, spec, cast in zip(shots, specs, casts, strict=True):
        characters = _director_characters(list(cast), all_names, spec)
        identities = tuple(
            f"{item['name']}：{'；'.join(item['appearance'])}"
            for item in characters if item.get("appearance")
        )
        wardrobe = tuple(
            f"{item['name']}：{item['wardrobe']}"
            for item in characters if item.get("wardrobe")
        )
        props = _scene_props(spec)
        raw_facts = spec.get("scene_facts")
        facts: dict[str, Any] = raw_facts if isinstance(raw_facts, dict) else {}
        location = _text(shot.locale or spec.get("locale") or facts.get("locale"))
        direction = ""
        for beat in shot.beats:
            direction = _screen_side(beat.camera_position)
            if direction:
                break
        if not direction:
            direction = _screen_side(spec.get("camera_position"))
        last_result = next(
            (beat.visible_result for beat in reversed(shot.beats) if beat.visible_result), "",
        )
        origin = "source" if any((
            location, cast, identities, wardrobe, props, direction, last_result,
        )) else "missing"
        derived_start = DirectorState(
            location=location, subjects=tuple(cast), character_identity=identities,
            wardrobe=wardrobe, props=props, screen_direction=direction,
            visible_result="", origin=origin,
        )
        start = shot.start_state or derived_start
        if shot.end_state is not None:
            end = shot.end_state
        elif shot.start_state is not None:
            end = replace(start, visible_result=start.visible_result or last_result)
        else:
            end = replace(derived_start, visible_result=last_result)
        enriched.append(replace(shot, start_state=start, end_state=end))
        group = shot.scene_key or "sequence"
        for owner, value in _state_entries(start.character_identity):
            identity_lock.setdefault(owner, value)
        for owner, value in _state_entries(start.wardrobe):
            wardrobe_lock.setdefault(owner, value)
        if start.props:
            prop_lock.setdefault(group, start.props)
        if start.location:
            location_lock.setdefault(group, start.location)
        if start.screen_direction:
            direction_lock.setdefault(group, start.screen_direction)
    lock = ContinuityLock(
        character_identity=tuple(f"{owner}：{value}" for owner, value in identity_lock.items()),
        wardrobe=tuple(f"{owner}：{value}" for owner, value in wardrobe_lock.items()),
        prop_state=tuple(
            f"{group}：{prop}" for group, props in prop_lock.items() for prop in props
        ),
        location_state=tuple(f"{group}：{value}" for group, value in location_lock.items()),
        screen_direction=tuple(f"{group}：{value}" for group, value in direction_lock.items()),
    )
    return tuple(enriched), lock


def from_shot_plan(
    plan: object, *, anchors: Sequence[dict] | None = None,
    scene_specs: Sequence[dict] | None = None,
) -> VideoDirectorPlan:
    """把 `ShotPlan` 或兼容字典映射为导演计划，不修改输入。"""
    if isinstance(plan, VideoDirectorPlan):
        return plan
    raw_shots = _values(_get(plan, "items", ()) or _get(plan, "shots", ()))
    hints = _values(_get(plan, "anchors")) if anchors is None else anchors
    shots = tuple(
        _normalize_shot(raw, index, hints[index] if len(hints) == len(raw_shots) else None)
        for index, raw in enumerate(raw_shots)
    )
    shots, lock = _apply_director_context(shots, scene_specs)
    sequence_id = _text(_get(plan, "sequence_id"))
    total_duration = _number(_get(plan, "total_duration_s"))
    if total_duration <= 0:
        total_duration = sum(shot.duration_s for shot in shots)
    warnings = tuple(
        _text(item) for item in _values(_get(plan, "warnings", ())) if _text(item)
    )
    return VideoDirectorPlan(sequence_id, total_duration, shots, warnings, lock)


def _ratio(done: int, total: int) -> float:
    return round(done / total, 4) if total else 0.0


def _continuity_report(shots: Sequence[VideoDirectorShot]) -> dict[str, Any]:
    scene_keys = Counter(shot.scene_key for shot in shots if shot.scene_key)
    repeated = {key for key, count in scene_keys.items() if count > 1}
    missing_anchor = sum(
        1 for shot in shots if shot.scene_key in repeated and not shot.scene_anchor
    )
    last_locale: dict[str, str] = {}
    locale_changes = 0
    for shot in shots:
        location = scene_card.scene_location_identity(shot.locale)
        if shot.scene_key and location:
            if last_locale.get(shot.scene_key, location) != location:
                locale_changes += 1
            last_locale[shot.scene_key] = location

    identity_locks: dict[str, str] = {}
    wardrobe_locks: dict[str, str] = {}
    prop_locks: dict[str, tuple[str, ...]] = {}
    location_locks: dict[str, str] = {}
    direction_locks: dict[str, str] = {}
    identity_conflicts = wardrobe_conflicts = prop_conflicts = 0
    location_conflicts = screen_direction_flips = 0
    details: list[dict[str, Any]] = []
    for shot in shots:
        state = shot.start_state or shot.end_state
        if state is None:
            continue
        group = shot.scene_key or "sequence"
        for owner, value in _state_entries(state.character_identity):
            expected = identity_locks.setdefault(owner, value)
            if _normalized_director_text(expected) != _normalized_director_text(value):
                identity_conflicts += 1
                details.append({
                    "code": "character_identity", "shot_index": shot.shot_index,
                    "subject": owner, "expected": expected, "actual": value,
                })
        for owner, value in _state_entries(state.wardrobe):
            expected = wardrobe_locks.setdefault(owner, value)
            if _normalized_director_text(expected) != _normalized_director_text(value):
                wardrobe_conflicts += 1
                details.append({
                    "code": "wardrobe", "shot_index": shot.shot_index,
                    "subject": owner, "expected": expected, "actual": value,
                })
        if state.props:
            locked_props = prop_locks.setdefault(group, state.props)
            if state.props != locked_props:
                prop_conflicts += 1
                details.append({
                    "code": "prop_state", "shot_index": shot.shot_index,
                    "expected": list(locked_props), "actual": list(state.props),
                })
        elif prop_locks.get(group):
            prop_conflicts += 1
            details.append({
                "code": "prop_state", "shot_index": shot.shot_index,
                "expected": list(prop_locks[group]), "actual": [],
            })
        if state.location:
            expected_location = location_locks.setdefault(group, state.location)
            if scene_card.scene_location_identity(expected_location) != scene_card.scene_location_identity(state.location):
                location_conflicts += 1
                details.append({
                    "code": "location", "shot_index": shot.shot_index,
                    "expected": expected_location, "actual": state.location,
                })
        if state.screen_direction:
            expected_side = direction_locks.setdefault(group, state.screen_direction)
            if expected_side != state.screen_direction:
                screen_direction_flips += 1
                details.append({
                    "code": "screen_direction", "shot_index": shot.shot_index,
                    "expected": expected_side, "actual": state.screen_direction,
                })
    review = bool(
        missing_anchor or locale_changes or identity_conflicts or wardrobe_conflicts
        or prop_conflicts or location_conflicts or screen_direction_flips
    )
    return {
        "scene_count": len(scene_keys),
        "repeated_scene_count": len(repeated),
        "missing_scene_anchor": missing_anchor,
        "same_scene_locale_changes": locale_changes,
        "identity_conflicts": identity_conflicts,
        "wardrobe_conflicts": wardrobe_conflicts,
        "prop_conflicts": prop_conflicts,
        "location_conflicts": location_conflicts,
        "screen_direction_flips": screen_direction_flips,
        "conflict_details": details,
        "status": "review" if review else "ok",
    }


def _source_checks(shot: VideoDirectorShot, text: str | None) -> list[tuple[str, str]]:
    """复用生产窗口命中判据，再核对命中出处能否按文字位置排列。"""
    if (not text or not text.strip() or shot.start_offset is None or shot.scope_end_offset is None
            or not 0 <= shot.start_offset <= shot.scope_end_offset <= len(text)):
        return [("unknown", "unchecked")] * len(shot.beats)
    item = shot_plan.ShotPlanItem(
        shot_index=shot.shot_index, shot_type=shot.shot_type, start_anchor=shot.start_anchor,
        end_anchor=shot.end_anchor, transition_desc="", duration_s=shot.duration_s,
        video_mode="", image_key=shot.image_key, end_image_key="",
        start_offset=shot.start_offset, scope_end_offset=shot.scope_end_offset,
        video_beats=[{"sources": beat.sources} for beat in shot.beats],
    )
    entries = shot_plan.beat_source_report(text, item)
    cursor = max(0, shot.start_offset - len(shot.start_anchor))
    results: list[tuple[str, str]] = []
    previous_sources: tuple[str, ...] = ()
    previous_verdict = ""
    for entry in entries:
        verdict = entry["verdict"]
        ordering = "unchecked"
        sources = tuple(str(check.get("source") or "") for check in entry["sources"])
        if verdict == "inside":
            ordering = "ordered"
            # 同一来源句连续支撑多个节拍时，复用同一个证据位置，不把重复证据
            # 当成倒序。来源文本仍逐字匹配，且只对相邻、完全相同的 sources 生效。
            if not (sources and sources == previous_sources and previous_verdict == "inside"):
                for check in entry["sources"]:
                    offset = text.find(check["source"], cursor, shot.scope_end_offset)
                    if offset < 0:
                        ordering = "out_of_order"
                    else:
                        cursor = offset + 1
        results.append((verdict, ordering))
        previous_sources, previous_verdict = sources, verdict
    return results


def _reference_time_valid(shot: VideoDirectorShot) -> bool:
    """只校对参考图的计划时点，房间图没有绑定拍。"""
    if shot.image_timing == "scene":
        return True
    if shot.image_timing == "at":
        times = list(accumulate((b.duration_s for b in shot.beats), initial=0))
        if not shot.image_source:
            return shot.image_time_s in times[1:-1]
        index = scene_illustration.storyboard_reference_index(
            [{"sources": beat.sources} for beat in shot.beats], shot.image_source,
        )
        return index is not None and shot.image_time_s == times[index]
    return (shot.image_timing in {"first", "start", "mid", "end"}
            and shot.image_time_s == shot_plan.image_time_second(shot.duration_s, shot.image_timing))


_VISUAL_FIELDS = re.compile(r"【(外貌|外观|体貌|身材|发型|穿着|服装)】\s*([^【\n]+)")


def _director_characters(cast: list[str], names: list[str], spec: dict[str, Any]) -> list[dict]:
    appearance = _text(spec.get("appearance"))
    segments = _appearance_segments(appearance) or []
    wardrobe = _text(spec.get("wardrobe_anchor"))
    characters = []
    for name in cast:
        character: dict[str, Any] = {"name": name}
        look: list[str] = []
        current = next((part[len(name) + 1:].strip() for part in wardrobe.split("；")
                        if part.startswith(f"{name}：")), "")
        card_clothes = ""
        exact = [block for owner, block in segments if owner == name]
        extensions = [block for owner, block in segments if same_actor_name(owner, name)
                      and sum(same_actor_name(owner, candidate) for candidate in names) == 1]
        blocks = exact or (extensions if len(extensions) == 1 else [])
        for block in blocks:
            for field_name, value in _VISUAL_FIELDS.findall(block):
                value = value.strip(" ；;。")[:120]
                if field_name in ("穿着", "服装"):
                    card_clothes = value
                elif value and value not in look:
                    look.append(value)
            if not look:
                owner_body = block.splitlines()[0].replace("：", ":", 1).partition(":")[2]
                owner_body = re.split(r"【[^】]+】", owner_body, maxsplit=1)[0].strip()
                if owner_body:
                    facts = _subject_appearance_fact_groups({
                        "actors": [name], "appearance": f"{name}：{owner_body}",
                    })
                    look.extend(facts.get(name, []))
        if look:
            character["appearance"] = look[:6]
        if current or card_clothes:
            character["wardrobe"] = (current or card_clothes)[:120]
        characters.append(character)
    return characters


def _director_space(shot: VideoDirectorShot, spec: dict[str, Any]) -> dict[str, Any]:
    card = spec.get("scene_facts")
    card = card if isinstance(card, dict) else {}
    lighting = card.get("lighting")
    light = {key: lighting[key] for key in ("direction", "sources", "quality", "time")
             if lighting.get(key)} if isinstance(lighting, dict) else {}
    details = {
        "locale": shot.locale or spec.get("locale"),
        "landmarks": list(_values(card.get("landmarks")))[:6],
        "layout": scene_card.spatial_layout(card)[:6],
        "lighting": light,
    }
    return {key: value for key, value in details.items() if value}


def director_model_input(
    plan: VideoDirectorPlan, story_text: str, *, scene_specs: Sequence[dict] = (),
    registered_names: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """One anonymized passage with stable character labels and shot-local material."""
    if not scene_specs:
        scene_specs = [{} for _ in plan.shots]
    casts = [
        list(spec.get("director_cast", shot.subjects))
        for shot, spec in zip(plan.shots, scene_specs, strict=True)
    ]
    narrators = [_text(spec.get("narrator")) for spec in scene_specs]
    # Keep the same canonical list used by repair normalization.  In production this is
    # the explicit character registration list, so landmark/pronoun subjects cannot shift
    # a character's anonymous ordinal.  Legacy no-registration callers retain subject
    # anonymization and may additionally include a named narrator.
    names = _director_anonymization_names(plan, registered_names)
    if not registered_names:
        names = list(dict.fromkeys([*names, *(name for name in narrators if name)]))
        names.sort(key=len, reverse=True)
    shots: list[dict[str, Any]] = []
    for shot, spec, cast, narrator in zip(plan.shots, scene_specs, casts, narrators, strict=True):
        start = shot.start_offset
        end = shot.scope_end_offset
        narrative = (
            story_text[max(0, start - len(shot.start_anchor)):end]
            if start is not None and end is not None else ""
        )
        raw_beats = spec.get("shot_video_beats") or []
        view, viewpoints = video_prompt._shot_viewpoint_plan(spec)
        pov = view != "observer" or any(video_prompt._beat_viewpoint({
            "viewpoint": beat.viewpoint, "camera_position": beat.camera_position,
        }) == "pov" for beat in shot.beats)
        hidden = shot_plan.narrator_subject_names(narrator) if pov else []
        visible_cast = [name for name in cast if name not in hidden]
        beats = []
        for beat, check in zip(shot.beats, _source_checks(shot, story_text), strict=True):
            editable = check == ("inside", "ordered")
            row = {
                "beat_index": beat.index, "editable": editable,
                "sources": list(beat.sources) if editable else [], "duration_s": beat.duration_s,
                "cut": beat.cut, "framing": beat.framing, "camera_position": beat.camera_position,
                "camera_motion": beat.camera_motion,
                "viewpoint": viewpoints[beat.index] if beat.index < len(viewpoints) else beat.viewpoint,
                "focus": beat.focus, "action": beat.action_text if editable else "", "sound": beat.sound_cue,
            }
            if editable and beat.index < len(raw_beats):
                wardrobe = [
                    {"character": ref["name"], "uses": ref["uses"]}
                    for ref in raw_beats[beat.index].get("wardrobe_refs", [])
                    if ref["name"] in visible_cast
                ]
                if wardrobe:
                    row["wardrobe"] = wardrobe
            beats.append(row)
        visual_context: dict[str, Any] = {
            "space": _director_space(shot, spec),
            "characters": _director_characters(visible_cast, names, spec),
        }
        if (not spec.get("scene_linked") and shot.image_time_s == 0
                and shot.image_timing in ("first", "start") and (
                    any(key != "locale" for key in visual_context["space"]) or any(
                        role.get("appearance") or role.get("wardrobe")
                        for role in visual_context["characters"]
                    )
                )):
            visual_context["opening_continuity"] = True
        model_scene = _scene_for_model({
            "actors": names, "narrative": narrative, "beats": beats,
            "visual_context": visual_context,
        })
        shot_input = {"shot_index": shot.shot_index, "scene_key": shot.scene_key,
                      "duration_s": shot.duration_s, "image_time_s": shot.image_time_s,
                      "narrative": model_scene["narrative"], "beats": model_scene["beats"],
                      "visual_context": model_scene["visual_context"]}
        assert_model_payload(shot_input, {"actors": names})
        shots.append(shot_input)
    return shots


def apply_director_model_output(
    plan: VideoDirectorPlan, model_input: list[dict[str, Any]], raw: str,
    *, registered_names: Sequence[str] = (), anonymize_registered_names: bool = False,
    normalize_registered_names: bool = False,
) -> VideoDirectorPlan:
    """Apply a whole response atomically to a video-only copy of the plan."""
    payload = raw.strip()
    fenced = _JSON_FENCE.fullmatch(payload)
    data = json.loads(
        fenced[1] if fenced else payload,
        object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant,
    )
    expected = [
        ((shot["shot_index"], beat["beat_index"]), beat["sources"],
         shot["visual_context"].get("opening_continuity", False) and beat["beat_index"] == 0)
        for shot in model_input for beat in shot["beats"] if beat["editable"]
    ]
    if not isinstance(data, dict) or set(data) != {"beats"} or not isinstance(data["beats"], list):
        raise ValueError("invalid_director_plan")
    if len(data["beats"]) != len(expected):
        raise ValueError("incomplete_director_plan")
    optional = {"environment", "continuity"}
    name_map = _registered_name_map(plan, registered_names) if anonymize_registered_names else {}
    ordered_beats = data["beats"]
    if normalize_registered_names:
        expected_by_key = {key: sources for key, sources, _ in expected}
        keyed: dict[tuple[int, int], dict[str, Any]] = {}
        for item in ordered_beats:
            if not isinstance(item, dict):
                raise ValueError("invalid_director_beat")
            shot_index, beat_index = item.get("shot_index"), item.get("beat_index")
            if type(shot_index) is not int or type(beat_index) is not int:
                raise ValueError("invalid_director_beat_index")
            key = (shot_index, beat_index)
            if key in keyed or key not in expected_by_key or item.get("sources") != expected_by_key[key]:
                raise ValueError("unverified_director_beat")
            keyed[key] = item
        ordered_beats = [keyed[key] for key, _, _ in expected]
    updates: dict[tuple[int, int], tuple[str, str, str, str]] = {}
    for update, (expected_key, expected_sources, has_continuity) in zip(ordered_beats, expected, strict=True):
        if not isinstance(update, dict) or set(update) - optional != set(_DIRECTOR_FIELDS) - optional:
            raise ValueError("invalid_director_beat")
        shot_index, beat_index = update["shot_index"], update["beat_index"]
        if type(shot_index) is not int or type(beat_index) is not int:
            raise ValueError("invalid_director_beat_index")
        key = (shot_index, beat_index)
        if key in updates or key != expected_key or update["sources"] != expected_sources:
            raise ValueError("unverified_director_beat")
        if any(not isinstance(update.get(field), str) for field in ("video_action", "visible_result")):
            raise ValueError("invalid_director_action")
        if any(
            field in update and not isinstance(update.get(field), str)
            for field in ("environment", "continuity")
        ):
            raise ValueError("invalid_director_beat")
        if anonymize_registered_names and not normalize_registered_names and any(
            _anonymize_registered_text(update.get(field, ""), name_map) != str(update.get(field, "") or "")
            for field in ("video_action", "visible_result", "environment", "continuity")
        ):
            # 首轮泄漏仍按 T170 进入唯一一次 repair。只有 repair 回执不再含登记名时，
            # 才把动作字段归一为匿名角色，既不放宽来源校验，也不把泄漏文字送下游。
            raise ValueError("T170：导演输出出现已登记角色名")
        shot_name_map = (
            _registered_name_map(plan, registered_names, shot_index=shot_index)
            if anonymize_registered_names and normalize_registered_names else name_map
        )
        fields = tuple(
            _anonymize_registered_text(update[key], shot_name_map)
            for key in ("video_action", "visible_result")
        )
        if any(not isinstance(value, str) or not 0 < len(value.strip()) <= 400
               or len(value.strip().splitlines()) != 1 for value in fields):
            raise ValueError("invalid_director_action")
        # 动作和结果是两个执行槽。模型把动作原样复制到结果时，继续使用原始
        # T179 字段比提交一条没有可见变化的导演指令更安全。
        if _normalized_director_text(fields[0]) == _normalized_director_text(fields[1]):
            raise ValueError("indistinguishable_director_action")
        environment = _anonymize_registered_text(update.get("environment", ""), shot_name_map)
        if not isinstance(environment, str) or len(environment.strip()) > 240 or len(environment.splitlines()) > 1:
            raise ValueError("invalid_director_environment")
        continuity = _anonymize_registered_text(update.get("continuity", ""), shot_name_map)
        if not isinstance(continuity, str) or len(continuity.strip()) > 120 or len(continuity.splitlines()) > 1:
            raise ValueError("invalid_director_continuity")
        continuity = continuity.strip() if has_continuity else ""
        texts = {_normalized_director_text(value) for value in fields}
        if _normalized_director_text(environment) in texts:
            environment = ""
        if _normalized_director_text(continuity) in texts | {_normalized_director_text(environment)}:
            continuity = ""
        assert_model_payload({"output": [*fields, environment, continuity]}, {
            "actors": _director_anonymization_names(plan, registered_names),
        })
        updates[key] = (fields[0].strip(), fields[1].strip(), environment.strip(), continuity)
    completion = {
        (shot_index, beat_index): fields
        for shot_index, beat_index, fields in plan.director_completion
    }
    new_shots = []
    for shot in plan.shots:
        beats: list[VideoDirectorBeat] = []
        last_result = ""
        touched = False
        for beat in shot.beats:
            update = updates.get((shot.shot_index, beat.index))
            if update:
                beats.append(replace(
                    beat, video_action=update[0], visible_result=update[1],
                    environment=update[2], continuity=update[3],
                ))
                completion[(shot.shot_index, beat.index)] = tuple(
                    name for name, value in (
                        ("video_action", update[0]), ("visible_result", update[1]),
                        ("environment", update[2]), ("continuity", update[3]),
                    ) if value
                )
                last_result = update[1] or last_result
                touched = True
            else:
                beats.append(beat)
                last_result = beat.visible_result or last_result
        end_state = shot.end_state
        if touched:
            if end_state is None:
                end_state = DirectorState(visible_result=last_result, origin="director_completion")
            else:
                end_state = replace(
                    end_state, visible_result=last_result, origin="source+director_completion",
                )
        new_shots.append(replace(shot, beats=tuple(beats), end_state=end_state))
    return replace(
        plan, shots=tuple(new_shots),
        director_completion=tuple(
            (shot_index, beat_index, fields)
            for (shot_index, beat_index), fields in sorted(completion.items())
        ),
    )


def _state_dict(state: DirectorState | None) -> dict[str, Any] | None:
    if state is None:
        return None
    return {
        "location": state.location,
        "subjects": list(state.subjects),
        "character_identity": list(state.character_identity),
        "wardrobe": list(state.wardrobe),
        "props": list(state.props),
        "screen_direction": state.screen_direction,
        "visible_result": state.visible_result,
        "origin": state.origin,
    }


def _lock_dict(lock: ContinuityLock) -> dict[str, list[str]]:
    return {
        "character_identity": list(lock.character_identity),
        "wardrobe": list(lock.wardrobe),
        "prop_state": list(lock.prop_state),
        "location_state": list(lock.location_state),
        "screen_direction": list(lock.screen_direction),
    }


_QUOTE_RE = re.compile(r"[「“\"]([^」”\"\n]{1,80})[」”\"]")
_DIALOGUE_POLICY_RE = re.compile(r"嘴唇开合|张口|开口|唇部?开合|说话|对白")


def _beat_quotes(beat: VideoDirectorBeat) -> list[str]:
    texts = (beat.action_text, beat.subject_motion)
    quotes: list[str] = []
    for text in texts:
        for match in _QUOTE_RE.findall(text or ""):
            quote = match.strip()
            if quote and quote not in quotes:
                quotes.append(quote)
    return quotes


def video_director_audit(
    plan: object, *, story_text: str | None = None,
    scene_specs: Sequence[dict] | None = None,
) -> dict[str, Any]:
    """检查分镜结构，区分填过出处与逐字命中。没有正文、图像或模型时不推断语义质量。"""
    normalized = from_shot_plan(plan, scene_specs=scene_specs)
    shots = normalized.shots
    total = sum(len(shot.beats) for shot in shots)
    if story_text is None and isinstance(plan, dict) and isinstance(plan.get("story"), str):
        story_text = plan["story"]
    coverage = scene_illustration.paragraph_coverage(story_text, [
        {"anchor": shot.start_anchor, "paragraphs": shot.paragraphs} for shot in shots
    ]) if story_text and story_text.strip() else None
    issues: list[str] = []
    beat_issues = []
    contract_beat_codes: dict[tuple[int, int], list[str]] = {}
    quote_rows: dict[str, dict[str, Any]] = {}
    dialogue_without_policy = 0
    duplicate_mouth_motion = 0
    with_subject = with_action = with_result = with_camera = complete_action = 0
    eligible_count = 0
    action_missing = 0
    if not shots:
        issues.append("计划没有镜头")
    if coverage and coverage["gaps"]:
        issues.append(f"段落账本有 {len(coverage['gaps'])} 段未覆盖")
    if sum(shot.duration_s for shot in shots) != normalized.total_duration_s:
        issues.append("计划总时长与各镜时长之和不一致")
    continuity = _continuity_report(shots)
    if continuity["status"] == "review":
        issues.append("同场景重复镜缺少空间锚点或地点变化")
    camera_fields = ("framing", "camera_position", "camera_motion")
    missing: Counter[str] = Counter()
    scope: Counter[str] = Counter()
    fallback = description_only = invalid_timing = complete_camera = 0
    order_checked = 0
    for shot in shots:
        if not shot.beats:
            issues.append(f"镜 {shot.shot_index} 缺少节拍")
        elif sum(beat.duration_s for beat in shot.beats) != shot.duration_s:
            issues.append(f"镜 {shot.shot_index} 节拍与镜头时长不一致")
        if not _reference_time_valid(shot):
            invalid_timing += 1
            issues.append(f"镜 {shot.shot_index} 参考图时点与节拍不一致")
        state = shot.start_state or shot.end_state
        cast = tuple(shot.subjects or (state.subjects if state else ()) or ())
        for beat, (verdict, ordering) in zip(shot.beats, _source_checks(shot, story_text), strict=True):
            eligible = verdict == "inside" and ordering == "ordered"
            eligible_count += int(eligible)
            camera_codes = [key for key in camera_fields if not getattr(beat, key)]
            complete_camera += int(not camera_codes)
            scope[verdict] += 1
            codes = list(camera_codes)
            if not beat.sources:
                codes.append("source")
            elif verdict == "out_of_scope":
                codes.append("out_of_scope")
            order_checked += int(ordering != "unchecked")
            if ordering == "out_of_order":
                codes.append("source_order")
            action = beat.action_text
            action_missing += int(not action)
            if beat.action_source == "description":
                fallback += 1
                description_only += int(bool(action))
            if eligible and not action:
                codes.append("action")
            # 与时间分镜同源。被 video_action 替换的图片描述不会参与口型统计。
            rendered = video_prompt._silent_speech_text(beat.subject_motion + "；" + action)
            if rendered.count("嘴唇开合") > 1:
                duplicate_mouth_motion += 1
                if eligible:
                    codes.append("duplicate_mouth_motion")
            if codes:
                beat_issues.append({"shot_index": shot.shot_index, "beat_index": beat.index, "codes": codes})
                missing.update(codes)

            contract_codes: list[str] = []
            if eligible:
                subject_present = bool(cast) or bool(action)
                action_present = bool(action)
                result_present = bool(beat.visible_result)
                camera_present = not camera_codes
                with_subject += int(subject_present)
                with_action += int(action_present)
                with_result += int(result_present)
                with_camera += int(camera_present)
                complete_action += int(subject_present and action_present and result_present)
                if not subject_present:
                    contract_codes.append("subject")
                if not action_present:
                    contract_codes.append("action")
                if not result_present:
                    contract_codes.append("visible_result")
                contract_codes.extend(camera_codes)
                if rendered.count("嘴唇开合") > 1:
                    contract_codes.append("duplicate_mouth_motion")
                quotes = _beat_quotes(beat)
                if quotes:
                    key = (shot.shot_index, beat.index)
                    policy_text = beat.action_text + "；" + beat.subject_motion
                    if not beat.sound_cue and not _DIALOGUE_POLICY_RE.search(policy_text):
                        dialogue_without_policy += 1
                        contract_codes.append("dialogue_without_policy")
                    for quote in quotes:
                        normalized_quote = _normalized_director_text(quote)
                        if not normalized_quote:
                            continue
                        row = quote_rows.setdefault(normalized_quote, {"quote": quote, "beats": []})
                        row["beats"].append(key)
            if contract_codes:
                contract_beat_codes[(shot.shot_index, beat.index)] = list(dict.fromkeys(contract_codes))
    repeated_dialogue = 0
    repeated_quotes: list[dict[str, Any]] = []
    for row in quote_rows.values():
        keys = list(dict.fromkeys(row["beats"]))
        if len(keys) > 1:
            repeated_dialogue += len(keys) - 1
            repeated_quotes.append({
                "quote": row["quote"],
                "beats": [{"shot_index": shot_index, "beat_index": beat_index}
                          for shot_index, beat_index in keys],
            })
            for key in keys:
                contract_beat_codes.setdefault(key, [])
                if "repeated_dialogue" not in contract_beat_codes[key]:
                    contract_beat_codes[key].append("repeated_dialogue")
    contract_beat_issues = [
        {"shot_index": shot_index, "beat_index": beat_index, "codes": codes}
        for (shot_index, beat_index), codes in contract_beat_codes.items() if codes
    ]
    issues.extend(f"{count} 拍需核对 {code}" for code, count in missing.items())
    source_complete = total - missing["source"]
    action_with_text = total - action_missing
    structural_status = "review" if issues else "unknown" if scope["unknown"] else "ok"
    semantic_status = "unverified"
    status = structural_status if structural_status == "review" else semantic_status

    source_coverage = {
        "with_source": source_complete,
        "missing_source": total - source_complete,
        "ratio": _ratio(source_complete, total),
    }
    action_field_presence = {
        "with_text": action_with_text,
        "missing_text": total - action_with_text,
        "ratio": _ratio(action_with_text, total),
    }
    camera_completeness = {
        **{key: total - missing[key] for key in camera_fields},
        "complete": complete_camera,
        "total": total,
        "ratio": _ratio(complete_camera, total),
    }
    reference_alignment = {
        "planned_image_key_count": sum(bool(shot.image_key) for shot in shots),
        "mid_or_end": sum(shot.image_timing in {"mid", "end", "at"} for shot in shots),
        "invalid_timing": invalid_timing,
    }
    fallback_rate = {
        "video_action_present": total - fallback,
        "description_fallback": fallback,
        "description_only": description_only,
        "ratio": _ratio(fallback, total),
    }
    action_completeness = {
        "with_subject": with_subject,
        "with_action": with_action,
        "with_visible_result": with_result,
        "with_camera": with_camera,
        "complete": complete_action,
        "total": eligible_count,
        "excluded_unverified": total - eligible_count,
        "ratio": _ratio(complete_action, eligible_count),
    }
    dialogue_alignment = {
        "mouth_motion_duplicates": duplicate_mouth_motion,
        "repeated_dialogue": repeated_dialogue,
        "dialogue_without_policy": dialogue_without_policy,
        "repeated_quotes": repeated_quotes,
    }
    fallback_events = [
        {"shot_index": shot.shot_index, "beat_index": beat.index,
         "code": "description_fallback"}
        for shot in shots for beat in shot.beats
        if beat.action_source == "description"
    ]
    source_status = (
        "review" if (missing["source"] or scope["out_of_scope"] or scope["unknown"]
                     or missing["source_order"])
        else "ok"
    )
    dialogue_status = (
        "review" if (duplicate_mouth_motion or repeated_dialogue
                     or dialogue_without_policy) else "ok"
    )
    checks: dict[str, dict[str, Any]] = {
        "source_coverage": {"status": source_status, **source_coverage},
        "action_completeness": {
            "status": "review" if complete_action < eligible_count or eligible_count == 0 else "ok",
            **action_completeness,
        },
        "camera_completeness": {
            "status": "review" if complete_camera < total or total == 0 else "ok",
            **camera_completeness,
        },
        "continuity_state": {
            "status": continuity["status"],
            "identity_conflicts": continuity["identity_conflicts"],
            "wardrobe_conflicts": continuity["wardrobe_conflicts"],
            "prop_conflicts": continuity["prop_conflicts"],
            "location_conflicts": continuity["location_conflicts"],
            "screen_direction_flips": continuity["screen_direction_flips"],
        },
        "reference_alignment": {
            "status": "review" if invalid_timing else "ok",
            **reference_alignment,
        },
        "dialogue_alignment": {"status": dialogue_status, **dialogue_alignment},
        "fallback_rate": {
            "status": "fallback" if fallback else "ok",
            **fallback_rate,
        },
    }
    failed_checks = [name for name, data in checks.items() if data["status"] == "review"]
    fallback_checks = [name for name, data in checks.items() if data["status"] == "fallback"]
    lock = normalized.continuity_lock
    lock_populated = any((
        lock.character_identity, lock.wardrobe, lock.prop_state,
        lock.location_state, lock.screen_direction,
    ))
    director_contract = {
        "status": "review" if failed_checks else "fallback" if fallback_checks else "ok",
        "checks": checks,
        "failed_checks": failed_checks,
        "fallback_checks": fallback_checks,
        "beat_issues": contract_beat_issues,
        "fallback_events": fallback_events,
        "provenance": {
            "source_fields": [
                "sources", "duration_s", "cut", "framing", "camera_position",
                "camera_motion", "subject_motion", "sound_cue", "viewpoint", "focus",
            ],
            "director_completed": [
                {"shot_index": shot_index, "beat_index": beat_index, "fields": list(fields)}
                for shot_index, beat_index, fields in normalized.director_completion
            ],
            "continuity_lock": "source_derived" if lock_populated else "unpopulated",
        },
    }
    return {
        "sequence_id": normalized.sequence_id,
        "shot_count": len(shots),
        "beat_count": total,
        "paragraph_coverage": coverage,
        "shots": [_shot_report(shot) for shot in shots],
        "shot_states": [
            {
                "shot_index": shot.shot_index,
                "start_state": _state_dict(shot.start_state),
                "end_state": _state_dict(shot.end_state),
            }
            for shot in shots
        ],
        "continuity_lock": _lock_dict(lock),
        "continuity_lock_provenance": "source_derived" if lock_populated else "unpopulated",
        "source_verification": {code: scope[code] for code in ("inside", "out_of_scope", "unknown")},
        "source_order": {
            "checked": order_checked,
            "out_of_order": missing["source_order"],
        },
        "source_coverage": source_coverage,
        "action_field_presence": action_field_presence,
        "action_completeness": action_completeness,
        "camera_completeness": camera_completeness,
        "continuity_state": continuity,
        "reference_alignment": reference_alignment,
        "dialogue_alignment": dialogue_alignment,
        "fallback_rate": {
            **fallback_rate,
            "events": fallback_events,
        },
        "beat_issues": beat_issues,
        "issues": issues,
        "director_contract": director_contract,
        "structural_status": structural_status,
        "semantic_status": semantic_status,
        "status": status,
    }


__all__ = [
    "ContinuityLock", "DirectorState",
    "VideoDirectorBeat", "VideoDirectorShot", "VideoDirectorPlan",
    "from_shot_plan", "video_director_audit",
]
