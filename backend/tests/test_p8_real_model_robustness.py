"""P8 真实模型格式容错与导演安全回退。"""
from __future__ import annotations

import json

import pytest

from app.services import image_prompt_extract, prompt_clean, roleplay_agency, video_director_plan


def test_literal_protocol_placeholders_do_not_enter_state_or_story() -> None:
    reply = "<status>状态栏</status><content>正文</content>"
    assert roleplay_agency.extract_status_snapshot(reply) == ""
    assert image_prompt_extract.visible_narrative_text(reply) == ""
    assert prompt_clean.is_protocol_placeholder(" 状态\u3000栏 ", "status")


def test_real_status_and_content_remain_compatible() -> None:
    reply = "<status>\n[在场] 甲（蓝外套）\n</status><content>甲走到门边。</content>"
    assert roleplay_agency.extract_status_snapshot(reply) == "[在场] 甲（蓝外套）"
    assert image_prompt_extract.visible_narrative_text(reply) == "甲走到门边。"


def test_current_wardrobe_removes_card_default_but_missing_wardrobe_does_not_invent() -> None:
    appearance = "甲：【外貌】银灰短发；【穿着】默认米白色长裙与白色布鞋"
    current = "深蓝色短外套、黑色长裤、棕色短靴"
    from app.services.character_state_card import strip_card_wardrobe_when_state_present

    cleaned = strip_card_wardrobe_when_state_present(appearance, current)
    assert "米白色长裙" not in cleaned
    assert "银灰短发" in cleaned
    assert strip_card_wardrobe_when_state_present(appearance, "") == appearance


def test_registered_name_leak_is_anonymized_only_after_strict_contract_check() -> None:
    story = "甲推开门。"
    plan = video_director_plan.from_shot_plan({
        "shots": [{
            "start_anchor": story, "start_offset": len(story), "scope_end_offset": len(story),
            "subjects": ["甲"],
            "video_beats": [{"source": story, "duration_s": 3}],
        }],
    })
    evidence = video_director_plan.director_model_input(
        plan, story, registered_names=["甲"],
    )
    response = json.dumps({"beats": [{
        "shot_index": 0, "beat_index": 0, "sources": evidence[0]["beats"][0]["sources"],
        "video_action": "甲抬起左手", "visible_result": "手掌停在半空",
        "environment": "", "continuity": "",
    }]}, ensure_ascii=False)
    with pytest.raises(ValueError, match="T170"):
        video_director_plan.apply_director_model_output(
            plan, evidence, response, registered_names=["甲"], anonymize_registered_names=True,
        )

    repaired = json.dumps({"beats": [{
        "shot_index": 0, "beat_index": 0, "sources": evidence[0]["beats"][0]["sources"],
        "video_action": "the primary adult character raises a left hand",
        "visible_result": "the palm remains in the air", "environment": "", "continuity": "",
    }]}, ensure_ascii=False)
    result = video_director_plan.apply_director_model_output(
        plan, evidence, repaired, registered_names=["甲"], anonymize_registered_names=True,
    )
    assert "甲" not in result.shots[0].beats[0].video_action
    assert result.shots[0].beats[0].visible_result

    repair_with_registered_name = json.dumps({"beats": [{
        "shot_index": 0, "beat_index": 0, "sources": evidence[0]["beats"][0]["sources"],
        "video_action": "甲抬起左手", "visible_result": "甲的手掌停在半空",
        "environment": "", "continuity": "",
    }]}, ensure_ascii=False)
    normalized = video_director_plan.apply_director_model_output(
        plan, evidence, repair_with_registered_name, registered_names=["甲"],
        anonymize_registered_names=True, normalize_registered_names=True,
    )
    assert "甲" not in normalized.shots[0].beats[0].video_action
    assert "甲" not in normalized.shots[0].beats[0].visible_result


def test_no_evidence_director_plan_stays_unpublished() -> None:
    story = "甲抬手。"
    plan = video_director_plan.from_shot_plan({
        "shots": [{
            "start_anchor": story, "start_offset": len(story), "scope_end_offset": len(story),
            "subjects": ["甲"],
            "video_beats": [{"source": story, "duration_s": 3}],
        }],
    })
    report = video_director_plan.video_director_audit(plan, story_text=story)
    assert report["director_contract"]["status"] == "review"
    assert "action_completeness" in report["director_contract"]["failed_checks"]
    assert report["action_completeness"]["with_visible_result"] == 0


def _source_order_plan(sources: list[str]) -> tuple[video_director_plan.VideoDirectorPlan, str]:
    story = "甲擦过柜台。乙走到门边。"
    first = story.index("甲擦过柜台") + len("甲擦过柜台")
    end = len(story)
    raw = {
        "shots": [{
            "shot_index": 0, "start_anchor": "甲擦过柜台。", "start_offset": first,
            "scope_end_offset": end, "subjects": ["甲"], "duration_s": len(sources) * 2,
            "video_beats": [
                {"source": source, "duration_s": 2, "video_action": "擦拭"}
                for source in sources
            ],
        }],
    }
    return video_director_plan.from_shot_plan(raw), story


def test_repeated_adjacent_source_reuses_same_evidence_position() -> None:
    plan, story = _source_order_plan(["甲擦过柜台。", "乙走到门边。", "乙走到门边。"])
    checks = video_director_plan._source_checks(plan.shots[0], story)
    assert checks == [("inside", "ordered")] * 3


def test_non_adjacent_repeated_source_remains_out_of_order() -> None:
    plan, story = _source_order_plan(["甲擦过柜台。", "乙走到门边。", "甲擦过柜台。"])
    checks = video_director_plan._source_checks(plan.shots[0], story)
    assert checks[-1] == ("inside", "out_of_order")


def test_repair_can_reorder_verified_beats_by_key_only() -> None:
    story = "甲推门。甲抬手。"
    plan = video_director_plan.from_shot_plan({
        "shots": [{
            "shot_index": 0, "start_anchor": "甲推门。", "start_offset": 3,
            "scope_end_offset": len(story), "subjects": ["甲"], "duration_s": 6,
            "video_beats": [
                {"source": "甲推门。", "duration_s": 3},
                {"source": "甲抬手。", "duration_s": 3},
            ],
        }],
    })
    evidence = video_director_plan.director_model_input(plan, story, registered_names=["甲"])
    sources = [beat["sources"] for beat in evidence[0]["beats"]]
    response = json.dumps({"beats": [
        {"shot_index": 0, "beat_index": 1, "sources": sources[1],
         "video_action": "甲抬手", "visible_result": "手掌停在半空", "environment": "", "continuity": ""},
        {"shot_index": 0, "beat_index": 0, "sources": sources[0],
         "video_action": "甲推门", "visible_result": "门缝变宽", "environment": "", "continuity": ""},
    ]}, ensure_ascii=False)
    result = video_director_plan.apply_director_model_output(
        plan, evidence, response, registered_names=["甲"],
        anonymize_registered_names=True, normalize_registered_names=True,
    )
    assert [beat.visible_result for beat in result.shots[0].beats] == ["门缝变宽", "手掌停在半空"]


def test_missing_visible_result_is_rejected_before_execution() -> None:
    story = "甲推开门。"
    plan = video_director_plan.from_shot_plan({
        "shots": [{
            "start_anchor": story, "start_offset": len(story), "scope_end_offset": len(story),
            "subjects": ["甲"], "video_beats": [{"source": story, "duration_s": 3}],
        }],
    })
    evidence = video_director_plan.director_model_input(plan, story, registered_names=["甲"])
    response = json.dumps({"beats": [{
        "shot_index": 0, "beat_index": 0, "sources": evidence[0]["beats"][0]["sources"],
        "video_action": "推门", "environment": "", "continuity": "",
    }]}, ensure_ascii=False)
    with pytest.raises(ValueError, match="invalid_director_beat"):
        video_director_plan.apply_director_model_output(plan, evidence, response)
