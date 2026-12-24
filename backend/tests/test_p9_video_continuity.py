"""P9：跨镜连续性锁、单镜状态、审计合同与一次导演修复。"""
from __future__ import annotations

from copy import deepcopy
import json
from typing import Any

from app.services import video_director_model, video_director_plan
from app.services.agent_request_context import LOCAL_VIDEO_DIRECTOR
from app.services.video_director_plan import (
    apply_director_model_output, director_model_input, from_shot_plan, video_director_audit,
)


def _shot(story: str, source: str, *, offset: int, end: int, scene_key: str = "scene-0",
          locale: str = "仓库", camera_position: str = "画面左侧", camera_motion: str = "固定",
          video_action: str = "", visible_result: str = "", sound_cue: str = "",
          description: str = "") -> dict:
    return {
        "shot_index": 0, "shot_type": "cut", "start_anchor": story,
        "start_offset": offset, "scope_end_offset": end, "locale": locale,
        "scene_key": scene_key, "scene_anchor": "门", "subjects": ["阿青"],
        "duration_s": 3, "image_timing": "start", "image_time_s": 0,
        "video_beats": [{
            "source": source, "description": description or source,
            "video_action": video_action, "visible_result": visible_result,
            "framing": "中景", "camera_position": camera_position,
            "camera_motion": camera_motion, "duration_s": 3, "sound_cue": sound_cue,
        }],
    }


def _two_shot_plan() -> tuple[dict, str]:
    first, second = "阿青推开门。", "阿青走到窗边。"
    story = f"{first}\n\n{second}"
    first_shot = _shot(first, first, offset=len(first), end=len(first))
    second_shot = {
        **_shot(second, second, offset=len(first) + 2, end=len(story)),
        "shot_index": 1, "camera_position": "画面左侧",
    }
    second_shot["video_beats"][0]["camera_position"] = "画面左侧"
    return {
        "sequence_id": "seq-9", "total_duration_s": 6,
        "items": [first_shot, second_shot],
    }, story


def _two_specs() -> list[dict]:
    return [
        {
            "director_cast": ["阿青"],
            "appearance": "阿青：【外貌】银灰短发；【穿着】默认白裙",
            "wardrobe_anchor": "阿青：蓝外套",
            "scene_facts": {
                "fixed_props": [{"item": "木箱", "position": "左侧", "condition": "完好"}],
                "locale": "仓库",
            },
        },
        {
            "director_cast": ["阿青"],
            "appearance": "阿青：【外貌】银灰短发；【穿着】默认白裙",
            "wardrobe_anchor": "阿青：蓝外套",
            "scene_facts": {
                "fixed_props": [{"item": "木箱", "position": "左侧", "condition": "完好"}],
                "locale": "仓库",
            },
        },
    ]


def test_continuity_lock_and_shot_states_are_derived_from_visual_sources():
    raw, story = _two_shot_plan()
    projected = from_shot_plan(raw, scene_specs=_two_specs())
    first, second = projected.shots
    assert projected.continuity_lock == video_director_plan.ContinuityLock(
        character_identity=("阿青：银灰短发",),
        wardrobe=("阿青：蓝外套",),
        prop_state=("scene-0：木箱@左侧(完好)",),
        location_state=("scene-0：仓库",),
        screen_direction=("scene-0：left",),
    )
    assert first.start_state is not None and first.end_state is not None
    assert first.start_state.subjects == ("阿青",)
    assert first.start_state.character_identity == ("阿青：银灰短发",)
    assert first.start_state.wardrobe == ("阿青：蓝外套",)
    assert first.start_state.visible_result == ""
    assert first.end_state.visible_result == ""
    assert second.start_state is not None
    assert second.start_state.location == "仓库"
    assert "@左侧(完好)" in second.start_state.props[0]

    report = video_director_audit(projected, story_text=story)
    assert report["continuity_state"]["status"] == "ok"
    assert report["continuity_lock"] == {
        "character_identity": ["阿青：银灰短发"],
        "wardrobe": ["阿青：蓝外套"],
        "prop_state": ["scene-0：木箱@左侧(完好)"],
        "location_state": ["scene-0：仓库"],
        "screen_direction": ["scene-0：left"],
    }
    states = report["shot_states"]
    assert [row["shot_index"] for row in states] == [0, 1]
    assert states[0]["start_state"]["origin"] == "source"
    assert states[0]["end_state"]["wardrobe"] == ["阿青：蓝外套"]
    assert report["director_contract"]["provenance"]["continuity_lock"] == "source_derived"


def test_continuity_audit_flags_identity_wardrobe_prop_location_and_direction_conflicts():
    raw, story = _two_shot_plan()
    raw["items"][1]["locale"] = "走廊"
    raw["items"][1]["video_beats"][0]["camera_position"] = "画面右侧"
    specs = _two_specs()
    specs[1]["appearance"] = "阿青：【外貌】黑色长发"
    specs[1]["wardrobe_anchor"] = "阿青：红裙"
    specs[1]["scene_facts"]["fixed_props"] = [{"item": "圆桌", "position": "中央"}]
    projected = from_shot_plan(raw, scene_specs=specs)
    report = video_director_audit(projected, story_text=story)
    continuity = report["continuity_state"]
    assert continuity["identity_conflicts"] == 1
    assert continuity["wardrobe_conflicts"] == 1
    assert continuity["prop_conflicts"] == 1
    assert continuity["location_conflicts"] == 1
    assert continuity["screen_direction_flips"] == 1
    assert {row["code"] for row in continuity["conflict_details"]} == {
        "character_identity", "wardrobe", "prop_state", "location", "screen_direction",
    }
    assert continuity["status"] == "review"
    assert "continuity_state" in report["director_contract"]["failed_checks"]


def test_audit_contract_distinguishes_complete_fallback_and_repeated_dialogue():
    story = "阿青抬手。"
    raw: dict[str, Any] = {
        "sequence_id": "seq-contract", "total_duration_s": 3,
        "items": [_shot(story, story, offset=len(story), end=len(story),
                        video_action="左手抬起", visible_result="手掌停在半空")],
    }
    report = video_director_audit(raw, story_text=story)
    contract = report["director_contract"]
    assert contract["status"] == "ok"
    assert report["action_completeness"]["complete"] == report["action_completeness"]["total"] == 1
    assert report["camera_completeness"]["complete"] == 1
    assert report["fallback_rate"]["events"] == []
    assert contract["beat_issues"] == []

    fallback = deepcopy(raw)
    fallback["items"][0]["video_beats"][0]["video_action"] = ""
    fallback["items"][0]["video_beats"][0]["description"] = "她推开门。"
    fallback["items"][0]["video_beats"][0]["source"] = "她推开门。"
    fallback_story = "她推开门。"
    fallback_report = video_director_audit(
        {**fallback, "total_duration_s": 3}, story_text=fallback_story,
    )
    assert fallback_report["fallback_rate"]["description_fallback"] == 1
    assert fallback_report["director_contract"]["status"] == "fallback"
    assert fallback_report["director_contract"]["failed_checks"] == []
    assert fallback_report["director_contract"]["fallback_checks"] == ["fallback_rate"]
    assert fallback_report["fallback_rate"]["events"] == [
        {"shot_index": 0, "beat_index": 0, "code": "description_fallback"},
    ]

    first, second = "阿青说：“别动。”", "阿青抬手。"
    dialogue_story = f"{first}\n\n{second}"
    dialogue: dict[str, Any] = {
        "sequence_id": "seq-dialogue", "total_duration_s": 6,
        "items": [{
            "shot_index": 0, "shot_type": "cut", "start_anchor": first,
            "start_offset": len(first), "scope_end_offset": len(dialogue_story),
            "locale": "仓库", "scene_key": "scene-0", "scene_anchor": "门",
            "subjects": ["阿青"], "duration_s": 6, "image_timing": "start", "image_time_s": 0,
            "video_beats": [
                {"source": first, "description": first, "video_action": "左手抬起：“别动。”",
                 "visible_result": "手掌停在半空", "framing": "中景",
                 "camera_position": "画面左侧", "camera_motion": "固定",
                 "duration_s": 3, "sound_cue": "衣料轻响"},
                {"source": second, "description": second, "video_action": "右手挥下：“别动。”",
                 "visible_result": "袖口落回身侧", "framing": "中景",
                 "camera_position": "画面左侧", "camera_motion": "固定",
                 "duration_s": 3, "sound_cue": "衣料轻响"},
            ],
        }],
    }
    dialogue_report = video_director_audit(dialogue, story_text=dialogue_story)
    alignment = dialogue_report["dialogue_alignment"]
    assert alignment["repeated_dialogue"] == 1
    assert alignment["dialogue_without_policy"] == 0
    assert len(alignment["repeated_quotes"]) == 1
    assert [row["beat_index"] for row in alignment["repeated_quotes"][0]["beats"]] == [0, 1]
    assert dialogue_report["director_contract"]["failed_checks"] == ["dialogue_alignment"]
    assert {
        row["codes"][0] for row in dialogue_report["director_contract"]["beat_issues"]
    } == {"repeated_dialogue"}

    dialogue["items"][0]["video_beats"][0]["sound_cue"] = ""
    no_policy = video_director_audit(dialogue, story_text=dialogue_story)
    assert no_policy["dialogue_alignment"]["dialogue_without_policy"] == 1
    assert any(
        "dialogue_without_policy" in row["codes"]
        for row in no_policy["director_contract"]["beat_issues"]
    )


def test_director_completion_provenance_and_end_state_are_recorded():
    story = "阿青推开门。"
    raw = {
        "sequence_id": "seq-9", "total_duration_s": 3,
        "items": [_shot(story, story, offset=len(story), end=len(story))],
    }
    projected = from_shot_plan(raw, scene_specs=_two_specs()[:1])
    evidence = director_model_input(
        projected, story, scene_specs=_two_specs()[:1], registered_names=["阿青"],
    )
    update = {
        "shot_index": 0, "beat_index": 0, "sources": evidence[0]["beats"][0]["sources"],
        "video_action": "左手推开门", "visible_result": "门向内打开",
        "environment": "门框左侧", "continuity": "",
    }
    directed = apply_director_model_output(projected, evidence, json.dumps({"beats": [update]}))
    report = video_director_audit(directed, story_text=story)
    assert report["director_contract"]["provenance"]["director_completed"] == [{
        "shot_index": 0, "beat_index": 0,
        "fields": ["video_action", "visible_result", "environment"],
    }]
    end_state = report["shot_states"][0]["end_state"]
    assert end_state["visible_result"] == "门向内打开"
    assert end_state["origin"] == "source+director_completion"
    assert report["action_completeness"]["complete"] == 1
    assert report["director_contract"]["status"] == "ok"


def _director_ctx():
    return {LOCAL_VIDEO_DIRECTOR: video_director_model.VideoDirectorConfig(
        "http://127.0.0.1:11434/v1", "ollama", "local",
    )}


def _repair_fixture(*, camera_motion: str = "固定") -> tuple[dict, str, list[dict]]:
    story = "阿青抬手。"
    raw = {
        "sequence_id": "seq-repair", "total_duration_s": 3,
        "items": [_shot(story, story, offset=len(story), end=len(story),
                        camera_motion=camera_motion)],
    }
    specs = [{
        "director_cast": ["阿青"],
        "appearance": "阿青：【外貌】银灰短发",
        "wardrobe_anchor": "阿青：蓝外套",
    }]
    return raw, story, specs


def _beats_response(action: str, sources: list[str]) -> str:
    return json.dumps({"beats": [{
        "shot_index": 0, "beat_index": 0, "sources": sources,
        "video_action": action, "visible_result": "手掌停在半空",
        "environment": "", "continuity": "",
    }]}, ensure_ascii=False)


def test_contract_failure_triggers_one_director_repair_and_accepts_fixed_output(monkeypatch):
    raw, story, specs = _repair_fixture()
    before = deepcopy(raw)
    calls: list[dict] = []

    def fake_chat_messages(base, key, model, messages, **kwargs):
        user = json.loads(messages[1]["content"])
        calls.append(user)
        assert "阿青" not in messages[1]["content"]
        assert user["shots"][0]["visual_context"]["characters"][0]["appearance"] == ["银灰短发"]
        assert user["shots"][0]["visual_context"]["characters"][0]["wardrobe"] == "蓝外套"
        sources = user["shots"][0]["beats"][0]["sources"]
        if "repair" in user:
            return _beats_response("左手抬起，嘴唇开合：“别动。”", sources)
        return _beats_response("左手抬起：“别动。”", sources)

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(video_director_model.llm, "chat_messages", fake_chat_messages)
    monkeypatch.setattr(video_director_model.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    result = video_director_model.direct_storyboard(
        _director_ctx(), raw, [], story, lang="zh", scene_specs=specs, registered_names=["阿青"],
    )
    assert result is not None
    assert len(calls) == 2
    assert calls[1]["repair"]["failed_checks"] == ["dialogue_alignment"]
    assert any(
        "dialogue_without_policy" in row["codes"]
        for row in calls[1]["repair"]["beat_issues"]
    )
    assert calls[1]["repair"]["checks"]["action_completeness"]["complete"] == 1
    assert "嘴唇开合" in result.plan.shots[0].beats[0].video_action
    assert raw == before, "director must not rewrite story input"
    repair_events = [kw for event, kw in emitted if event == "illustration.video_director_repair"]
    assert repair_events == [{
        "status": "ok", "attempt": 1, "accepted": True,
        "failed_checks": ["dialogue_alignment"], "remaining_checks": [],
    }]
    director_events = [kw for event, kw in emitted if event == "illustration.video_director"]
    assert director_events == [{
        "status": "ok", "sequence_id": result.plan.sequence_id, "shot_count": 1, "repaired": True,
    }]


def test_failed_director_repair_preserves_original_prompt_and_diagnostics(monkeypatch):
    raw, story, specs = _repair_fixture(camera_motion="")
    calls: list[dict] = []

    def fake_chat_messages(base, key, model, messages, **kwargs):
        user = json.loads(messages[1]["content"])
        calls.append(user)
        sources = user["shots"][0]["beats"][0]["sources"]
        return _beats_response("左手抬起" if "repair" not in user else "左手再次抬起", sources)

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(video_director_model.llm, "chat_messages", fake_chat_messages)
    monkeypatch.setattr(video_director_model.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    result = video_director_model.direct_storyboard(
        _director_ctx(), raw, [], story, lang="zh", scene_specs=specs, registered_names=["阿青"],
    )
    assert result is None, "failed repair must keep the original scene prompts"
    assert len(calls) == 2, "contract failure must trigger at most one repair call"
    repair, = [kw for event, kw in emitted if event == "illustration.video_director_repair"]
    assert repair == {
        "status": "fallback", "attempt": 1, "accepted": False, "reason": "still_failed",
        "failed_checks": ["camera_completeness"],
        "remaining_checks": ["camera_completeness"],
    }
    director, = [kw for event, kw in emitted if event == "illustration.video_director"]
    assert director == {
        "status": "fallback", "reason": "repair",
        "failed_checks": ["camera_completeness"],
        "remaining_checks": ["camera_completeness"],
    }


def test_repair_exception_keeps_original_prompt_and_records_error_type(monkeypatch):
    raw, story, specs = _repair_fixture(camera_motion="")
    calls = 0

    def fake_chat_messages(base, key, model, messages, **kwargs):
        nonlocal calls
        calls += 1
        user = json.loads(messages[1]["content"])
        if "repair" in user:
            raise RuntimeError("fixture-key")
        return _beats_response("左手抬起", user["shots"][0]["beats"][0]["sources"])

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(video_director_model.llm, "chat_messages", fake_chat_messages)
    monkeypatch.setattr(video_director_model.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    assert video_director_model.direct_storyboard(
        _director_ctx(), raw, [], story, lang="zh", scene_specs=specs, registered_names=["阿青"],
    ) is None
    assert calls == 2
    repair, = [kw for event, kw in emitted if event == "illustration.video_director_repair"]
    assert repair["status"] == "fallback" and repair["accepted"] is False
    assert repair["reason"] == "repair_model"
    assert repair["error_type"] == "RuntimeError"
    assert "fixture-key" not in json.dumps(emitted, ensure_ascii=False)
    director, = [kw for event, kw in emitted if event == "illustration.video_director"]
    assert director["status"] == "fallback" and director["reason"] == "repair"
    assert director["error_type"] == "RuntimeError"


def _malformed_beats_response(action: str, sources: list[str], *, source: str | None = None) -> str:
    return json.dumps({"beats": [{
        "shot_index": 0, "beat_index": 0,
        "sources": [source] if source is not None else sources,
        "video_action": action, "visible_result": "手掌停在半空",
        "environment": "", "continuity": "",
    }]}, ensure_ascii=False)


def test_malformed_director_output_triggers_one_repair_and_counts_it(monkeypatch):
    raw, story, specs = _repair_fixture()
    calls: list[dict] = []

    def fake_chat_messages(base, key, model, messages, **kwargs):
        user = json.loads(messages[1]["content"])
        calls.append(user)
        sources = user["shots"][0]["beats"][0]["sources"]
        if "repair" in user:
            assert user["repair"]["failed_checks"] == ["director_output"]
            assert user["repair"]["error_code"] == "unverified_director_beat"
            return _beats_response("左手抬起", sources)
        return _malformed_beats_response("左手抬起", sources, source="错误来源")

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(video_director_model.llm, "chat_messages", fake_chat_messages)
    monkeypatch.setattr(video_director_model.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    result = video_director_model.direct_storyboard(
        _director_ctx(), raw, [], story, lang="zh", scene_specs=specs, registered_names=["阿青"],
    )
    assert result is not None
    assert len(calls) == 2
    assert "阿青" not in json.dumps(calls, ensure_ascii=False)
    repair, = [kw for event, kw in emitted if event == "illustration.video_director_repair"]
    assert repair == {
        "status": "ok", "attempt": 1, "accepted": True,
        "failed_checks": ["director_output"], "remaining_checks": [],
    }
    director, = [kw for event, kw in emitted if event == "illustration.video_director"]
    assert director["status"] == "ok" and director["repaired"] is True


def test_registered_name_leak_in_director_output_stays_safe_in_diagnostics(monkeypatch):
    raw, story, specs = _repair_fixture()
    calls: list[dict] = []

    def fake_chat_messages(base, key, model, messages, **kwargs):
        user = json.loads(messages[1]["content"])
        calls.append(user)
        sources = user["shots"][0]["beats"][0]["sources"]
        if "repair" in user:
            assert user["repair"]["error_code"] == "registered_name_leak"
            return _beats_response("左手抬起", sources)
        return _malformed_beats_response("阿青抬起左手", sources)

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(video_director_model.llm, "chat_messages", fake_chat_messages)
    monkeypatch.setattr(video_director_model.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    result = video_director_model.direct_storyboard(
        _director_ctx(), raw, [], story, lang="zh", scene_specs=specs, registered_names=["阿青"],
    )
    assert result is not None
    assert len(calls) == 2
    assert "阿青" not in json.dumps(calls, ensure_ascii=False)
    repair, = [kw for event, kw in emitted if event == "illustration.video_director_repair"]
    assert repair["status"] == "ok" and repair["accepted"] is True


def test_malformed_repair_output_preserves_original_prompt_and_diagnostic(monkeypatch):
    raw, story, specs = _repair_fixture(camera_motion="")
    calls = 0

    def fake_chat_messages(base, key, model, messages, **kwargs):
        nonlocal calls
        calls += 1
        return "这不是 JSON"

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(video_director_model.llm, "chat_messages", fake_chat_messages)
    monkeypatch.setattr(video_director_model.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    assert video_director_model.direct_storyboard(
        _director_ctx(), raw, [], story, lang="zh", scene_specs=specs, registered_names=["阿青"],
    ) is None
    assert calls == 2
    repair, = [kw for event, kw in emitted if event == "illustration.video_director_repair"]
    assert repair == {
        "status": "fallback", "attempt": 1, "accepted": False,
        "reason": "repair_output", "error_type": "JSONDecodeError",
        "failed_checks": ["director_output"], "error_code": "invalid_director_json",
    }
    director, = [kw for event, kw in emitted if event == "illustration.video_director"]
    assert director == {
        "status": "fallback", "reason": "repair", "error_type": "JSONDecodeError",
        "failed_checks": ["director_output"], "error_code": "invalid_director_json",
    }
