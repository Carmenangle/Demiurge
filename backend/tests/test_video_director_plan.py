from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any

from app.services import shot_plan, video_prompt
from app.services.video_director_plan import from_shot_plan, video_director_audit


def _plan(*, second_action: str = "", second_source: str = "") -> dict:
    return {
        "sequence_id": "seq-1",
        "total_duration_s": 6,
        "items": [
            {
                "shot_index": 0,
                "shot_type": "cut",
                "start_anchor": "她抬手。",
                "locale": "书房",
                "scene_key": "scene-0",
                "scene_anchor": "书桌靠墙。",
                "paragraphs": [0],
                "image_key": "seq-1:0",
                "image_timing": "start",
                "video_beats": [
                    {
                        "duration_s": 3,
                        "framing": "中景",
                        "camera_position": "桌侧·平视",
                        "camera_motion": "固定",
                        "subject_motion": "她抬手，手指停在书页上",
                        "description": "书房里桌面和书页清晰可见",
                        "video_action": "她的右手抬起，指尖停在书页上",
                        "source": "她抬手。",
                    },
                ],
            },
            {
                "shot_index": 1,
                "shot_type": "cut",
                "start_anchor": "她低头。",
                "locale": "书房",
                "scene_key": "scene-0",
                "scene_anchor": "书桌靠墙。",
                "paragraphs": [1],
                "image_key": "seq-1:1",
                "image_timing": "start",
                "video_beats": [
                    {
                        "duration_s": 3,
                        "framing": "近景",
                        "camera_position": "书页上方·俯视",
                        "camera_motion": "缓慢推近",
                        "subject_motion": "她低头，嘴唇开合",
                        "description": "她低头看书，嘴唇开合",
                        "video_action": second_action,
                        "source": second_source,
                    },
                ],
            },
        ],
    }


def test_from_shot_plan_keeps_existing_fields_and_t179_source():
    plan = from_shot_plan(_plan(second_action="", second_source=""))
    assert plan.sequence_id == "seq-1"
    assert plan.total_duration_s == 6
    assert len(plan.shots) == 2
    assert plan.shots[0].beats[0].action_source == "video_action"
    assert plan.shots[1].beats[0].action_source == "description"


def test_audit_reports_coverage_completeness_and_fallback():
    report = video_director_audit(_plan(second_action="", second_source=""))
    assert report["beat_count"] == 2
    assert report["source_coverage"] == {"with_source": 1, "missing_source": 1, "ratio": 0.5}
    assert report["action_field_presence"]["with_text"] == 2
    assert report["camera_completeness"]["camera_position"] == 2
    assert report["fallback_rate"]["description_fallback"] == 1
    assert report["fallback_rate"]["ratio"] == 0.5
    assert report["dialogue_alignment"]["mouth_motion_duplicates"] == 1
    assert report["status"] == "review"


def test_audit_marks_scene_continuity_when_repeated_scene_lacks_anchor():
    raw = _plan(second_action="她的右手翻过书页。", second_source="她低头。")
    raw["items"][1]["scene_anchor"] = ""
    report = video_director_audit(raw)
    assert report["continuity_state"]["missing_scene_anchor"] == 1
    assert report["continuity_state"]["status"] == "review"
    assert report["status"] == "review"
    assert report["dialogue_alignment"]["mouth_motion_duplicates"] == 0


def test_from_shot_plan_accepts_dataclass_like_items():
    @dataclass
    class Item:
        shot_index: int = 0
        shot_type: str = "establish"
        start_anchor: str = "门框缠着白纱"
        locale: str = "仓库"
        scene_key: str = "scene-0"
        scene_anchor: str = "半拆木门"
        paragraphs: list[int] | None = None
        image_key: str = "x:0"
        image_timing: str = "start"
        image_time_s: int = 0
        video_beats: list[dict] | None = None

    item = Item(paragraphs=[0], video_beats=[{
        "duration_s": 2, "cut": False, "framing": "远景",
        "camera_position": "入口·平视", "camera_motion": "固定",
        "subject_motion": "风吹动白纱", "description": "门框和白纱",
        "video_action": "白纱被风吹起", "source": "门框缠着白纱",
    }])
    plan = from_shot_plan({"sequence_id": "x", "items": [item]})
    assert plan.shots[0].beats[0].video_action == "白纱被风吹起"
    assert plan.shots[0].paragraphs == (0,)


def test_production_storyboard_action_needs_no_redundant_motion_and_no_rewrite():
    start, middle, end = "她拉开抽屉。", "内侧露出一枚铜印。", "她捏住铜印。"
    text = f"{start}\n\n{middle}{end}"
    anchors = [{
        "anchor": start, "clip_end": end, "paragraphs": [0, 1], "subjects": ["林澄"],
        "image_timing": "at", "image_source": middle,
        "video_beats": [
            {"source": line, "video_action": line, "framing": "近景", "camera_position": "桌侧平视",
             "camera_motion": "固定", "duration_s": 3, "focus": "铜印" if line == middle else ""}
            for line in (start, middle, end)
        ],
    }]
    raw = shot_plan.build_shot_plan(anchors, text, sequence_id="take")
    original = deepcopy(raw)
    projected = from_shot_plan(raw, anchors=anchors)
    assert projected.shots[0].subjects == ("林澄",)
    assert projected.shots[0].paragraphs == (0, 1)
    assert projected.shots[0].beats[1].focus == "铜印"
    assert projected.shots[0].image_time_s == 3
    assert from_shot_plan(asdict(raw), anchors=anchors) == projected
    assert from_shot_plan(projected) is projected
    report = video_director_audit(projected, story_text=text)
    assert report["action_field_presence"]["with_text"] == 3
    assert report["source_verification"]["inside"] == 3
    assert report["paragraph_coverage"]["ratio"] == 1
    assert report["reference_alignment"]["invalid_timing"] == 0
    assert report["structural_status"] == "ok"
    assert report["status"] == report["semantic_status"] == "unverified"
    assert raw == original
    assert from_shot_plan(raw, anchors=[{"anchor": end, "subjects": ["另一人"]}]).shots[0].subjects == ()
    raw.items[0].image_time_s = 6
    assert video_director_audit(raw)["reference_alignment"]["invalid_timing"] == 1


def test_missing_camera_fields_in_different_beats_do_not_make_one_complete_camera():
    data: dict[str, Any] = _plan(second_action="翻页", second_source="她低头。")
    data["items"][0]["video_beats"][0]["framing"] = ""
    data["items"][1]["video_beats"][0]["camera_motion"] = ""
    report = video_director_audit(data)
    assert report["camera_completeness"]["ratio"] == 0
    assert report["status"] == "review"
    assert [(row["shot_index"], row["beat_index"]) for row in report["beat_issues"]] == [(0, 0), (1, 0)]


def test_empty_plan_and_holes_never_look_complete():
    cases: tuple[dict[str, Any], ...] = ({}, {"items": [{"video_beats": []}]})
    for data in cases:
        report = video_director_audit(data)
        assert report["status"] == "review"
        assert report["action_field_presence"]["ratio"] == report["source_coverage"]["ratio"] == 0
        assert report["fallback_rate"]["ratio"] == 0
    hole_plan: dict[str, Any] = _plan(second_action="翻页", second_source="她低头。")
    hole_plan["items"][0]["video_beats"].clear()
    assert video_director_audit(hole_plan)["status"] == "review"


def test_sources_must_be_in_their_own_window_even_after_merging():
    data: dict[str, Any] = _plan(second_action="翻页", second_source="她低头。")
    text = "她抬手。\n\n她低头。"
    data["items"][0].update(start_offset=4, scope_end_offset=4)
    data["items"][1].update(start_offset=len(text), scope_end_offset=len(text))
    data["items"][0]["video_beats"][0]["sources"] = ["她低头。"]
    report = video_director_audit(data, story_text=text)
    assert report["source_coverage"]["with_source"] == 2
    assert report["source_verification"]["inside"] == 1
    assert report["source_verification"]["out_of_scope"] == 1
    assert report["status"] == "review"
    assert video_director_audit(data)["source_verification"]["unknown"] == 2
    data["items"][0]["video_beats"][0]["source"] = " 她抬手。 "
    assert from_shot_plan(data).shots[0].beats[0].sources[0] == " 她抬手。 "


def test_historical_and_sparse_inputs_preserve_cast_and_distinguish_missing_actions():
    beats = [{"subject_motion": "开口说话", "description": "嘴唇开合"},
             {"subject_motion": "抬手", "duration_s": "Infinity"}]
    data = {"shots": [{"characters": ["甲", "乙"], "paragraphs": [0, False, -1], "video_beats": beats}]}
    plan = from_shot_plan(data)
    assert plan.shots[0].subjects == ("甲", "乙")
    assert plan.shots[0].paragraphs == (0,)
    report = video_director_audit(plan)
    assert report["dialogue_alignment"]["mouth_motion_duplicates"] == 1
    assert report["fallback_rate"]["description_fallback"] == video_prompt.video_action_beat_report(beats)["fallback"]
    assert report["fallback_rate"]["description_only"] == 1
    assert report["action_field_presence"]["missing_text"] == 1


def test_director_audit_distinguishes_unknown_out_of_order_and_text_presence():
    first, second = "她抬手。", "她低头。"
    text = f"{first}\n\n{second}"
    shot = _plan()["items"][0]
    shot.update(start_offset=len(first), scope_end_offset=len(text), paragraphs=[0, 1], duration_s=6)
    beat = shot["video_beats"][0]
    shot["video_beats"] = [
        {**beat, "source": second, "video_action": "动作"},
        {**beat, "source": first, "video_action": "人物"},
    ]
    raw = {"items": [shot]}
    without_story = video_director_audit(raw)
    assert without_story["source_verification"]["unknown"] == 2
    assert without_story["status"] == "unverified"
    assert without_story["structural_status"] == "unknown"
    no_window = {"items": [{**shot, "scope_end_offset": None}]}
    without_window = video_director_audit(no_window, story_text=text)
    assert without_window["source_verification"]["unknown"] == 2
    assert without_window["structural_status"] == "unknown"

    reversed_sources = video_director_audit(raw, story_text=text)
    assert reversed_sources["source_verification"]["inside"] == 2
    assert reversed_sources["source_order"]["out_of_order"] == 1
    assert reversed_sources["status"] == "review"
    assert reversed_sources["beat_issues"] == [
        {"shot_index": 0, "beat_index": 1, "codes": ["source_order"]},
    ]

    shot["video_beats"].reverse()
    presence_only = video_director_audit(raw, story_text=text)
    assert presence_only["action_field_presence"]["with_text"] == 2
    assert presence_only["structural_status"] == "ok"
    assert presence_only["status"] == presence_only["semantic_status"] == "unverified"


def test_source_order_looks_for_later_literal_occurrences():
    first, recurring = "她推门。", "她回头。"
    text = f"{recurring}{first}{recurring}"
    shot = _plan()["items"][0]
    shot.update(start_anchor=recurring, start_offset=len(recurring), scope_end_offset=len(text),
                duration_s=6)
    beat = shot["video_beats"][0]
    shot["video_beats"] = [{**beat, "source": s} for s in (first, recurring)]
    report = video_director_audit({"items": [shot]}, story_text=text)
    assert report["source_order"] == {"checked": 2, "out_of_order": 0}


def test_over_limit_warning_reports_ordered_merge_without_claiming_losslessness():
    sentences = [f"第{i}扇窗亮起。" for i in range(5)]
    plan = shot_plan.build_shot_plan([{
        "anchor": sentences[0], "shot_type": "cut",
        "video_beats": [{"source": s, "video_action": s, "duration_s": 2} for s in sentences],
    }], "".join(sentences))
    assert any("按顺序合并" in w and "已截断" not in w and "保留全部" not in w for w in plan.warnings)
    projected = from_shot_plan(plan)
    assert len(projected.shots[0].beats) == 4
    assert [s for beat in projected.shots[0].beats for s in beat.sources] == sentences
