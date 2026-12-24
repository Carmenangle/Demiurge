"""全局模式分镜计划纯函数测试（2026-11-09）。"""

from app.services import scene_illustration, shot_plan, video_prompt

TEXT = "她站在门口。\n\n她走到沙发前坐下。\n\n她把茶杯放在桌上。"


def test_storyboard_viewpoint_only_follows_protagonist_sight_within_the_beat():
    sentences = ["阿遥在楼下。", "林岚背后的抽屉缓缓打开。", "林岚抬眼看见窗边的灯亮了。", "门外的阿遥把信藏进袖口。"]
    beats = [{"viewpoint": "pov", "source": source, "pov_source": sentences[2]} for source in sentences]
    anchor = {"anchor": sentences[0], "clip_end": sentences[-1], "image_timing": "first", "video_beats": beats}
    out = shot_plan.resolve_storyboard_viewpoint(anchor, "".join(sentences), narrator="林岚")
    assert [beat["viewpoint"] for beat in out["video_beats"]] == ["observer", "observer", "pov", "observer"]
    assert [bool(beat.get("cut")) for beat in out["video_beats"]] == [False, False, True, True]
    assert [beat["viewpoint"] for beat in shot_plan.resolve_storyboard_viewpoint(
        anchor, "".join(sentences), narrator="林岚", preference="third_person",
    )["video_beats"]] == ["observer"] * 4


def test_storyboard_viewpoint_does_not_borrow_gaze_from_dialogue_or_another_clip():
    text = '阿遥说：“我看见窗边的灯亮了。”\n\n林岚抬眼看见杯子。'
    for cue in ("我看见窗边的灯亮了", "林岚抬眼看见杯子"):
        anchor = {"anchor": '阿遥说：“我看见窗边的灯亮了。”', "clip_end": '阿遥说：“我看见窗边的灯亮了。”',
                  "image_timing": "first", "video_beats": [{"viewpoint": "pov", "source": cue, "pov_source": cue}]}
        out = shot_plan.resolve_storyboard_viewpoint(anchor, text, narrator="林岚")
        assert out["video_beats"][0]["viewpoint"] == "observer"


def test_storyboard_viewpoint_does_not_show_information_the_protagonist_cannot_see():
    text = "林岚看向窗外，却看不见阿遥藏在窗台下的信。"
    out = shot_plan.resolve_storyboard_viewpoint({
        "anchor": text, "clip_end": text, "image_timing": "first",
        "video_beats": [{"source": text, "pov_source": text, "viewpoint": "pov"}],
    }, text, narrator="林岚", preference="first_person")
    assert out["video_beats"][0]["viewpoint"] == "observer"


def test_storyboard_viewpoint_does_not_reuse_earlier_gaze_source_in_later_beat():
    gaze = "林岚看见玻璃上的雨滴。"
    hidden = "阿遥在她身后把信收起。"
    out = shot_plan.resolve_storyboard_viewpoint({
        "anchor": gaze, "clip_end": hidden, "image_timing": "first", "video_beats": [
            {"source": gaze, "pov_source": gaze, "viewpoint": "pov"},
            {"source": gaze, "pov_source": gaze, "viewpoint": "pov"},
        ],
    }, gaze + hidden, narrator="林岚")
    assert [beat["viewpoint"] for beat in out["video_beats"]] == ["pov", "observer"]


def test_storyboard_explicit_eye_view_survives_model_default_to_observer():
    text = "在林岚的视野中，墙上的钟面渐渐清晰。"
    out = shot_plan.resolve_storyboard_viewpoint({
        "anchor": text, "clip_end": text, "image_timing": "first",
        "video_beats": [{"source": text, "viewpoint": "observer", "camera_position": "走廊侧面"}],
    }, text, narrator="林岚", preference="first_person")
    assert out["video_beats"][0]["viewpoint"] == "pov"
    assert out["video_beats"][0]["camera_position"] == ""


def test_explicit_first_frame_stays_at_zero_when_endpoint_matches_later_beat():
    start, end = "她站在门口。", "门板抵住铜盆，留下一指缝。"
    anchor = {
        "anchor": start, "image_timing": "first", "clip_end": end,
        "video_beats": [
            {"duration_s": 3, "description": "手开始拉门。"},
            {"duration_s": 3, "description": start + end},
        ],
    }
    item = shot_plan.build_shot_plan([anchor], start + end).items[0]
    assert (item.image_time_s, item.image_timing) == (0, "start")
    assert shot_plan.frame_scope_for_item(item)["beat_index"] == 0
    assert shot_plan.image_beat(item)["description"] == "手开始拉门。"


def test_explicit_reference_frame_can_land_on_middle_cut():
    start, middle, end = "她拉开门。", "桌上摆着三封信。", "她拿起最上面的信。"
    raw = {"anchor": start, "clip_end": end, "image_timing": "at", "image_source": middle,
           "video_beats": [{"source": start, "duration_s": 2},
                           {"source": middle, "duration_s": 4, "cut": True, "framing": "特写"},
                           {"source": end, "duration_s": 3}]}
    item = shot_plan.build_shot_plan([raw], start + middle + end).items[0]
    assert (item.image_time_s, item.image_timing) == (2, "at")
    assert shot_plan.frame_scope_for_item(item)["beat_index"] == 1
    scene = {"image_facts": ["three letters on a table"], "narrative": start + middle + end}
    assert shot_plan.apply_storyboard_reference_frame(scene, raw)
    assert scene["narrative"] == "three letters on a table"
    assert not scene.get("initial_frame")


def test_invalid_middle_source_does_not_use_legacy_later_beat_heuristic():
    start, middle, end = "她推开门。", "桌上摆着三封信。", "她拿起最上面的一封信。"
    outside = "窗边还有一张纸条。"
    beats = [{"source": start, "duration_s": 2}, {"source": middle, "duration_s": 3},
             {"source": end, "duration_s": 2}, {"source": outside, "duration_s": 2}]
    for invalid in ("", start, outside, "信"):
        plan = shot_plan.build_shot_plan([{
            "anchor": start, "clip_end": end, "image_timing": "at",
            "image_source": invalid, "video_beats": beats,
        }], start + middle + end + outside)
        item = plan.items[0]
        assert (item.image_timing, item.image_time_s) == ("start", 0)
        assert shot_plan.frame_scope_for_item(item)["beat_index"] == 0
        assert any("中段参考图出处无效" in message for message in plan.warnings)


def test_clip_endpoint_clips_evidence_window_before_unshot_text():
    opening, end, aside = "她站在门口。", "门板抵住铜盆。", "另一个人饮尽茶水。"
    item = shot_plan.build_shot_plan([{
        "anchor": opening, "image_timing": "first", "clip_end": end,
    }], opening + end + aside).items[0]
    assert item.scope_end_offset == len(opening + end)


def test_first_frame_projection_excludes_later_action_and_shared_story_text():
    scene = {
        "narrative": "沙虫翻转，保罗站到背上。",
        "protected_narrative": "保罗站在沙虫背上。",
        "scene_anchor": "沙虫翻转，保罗站到背上。",
        "draft_prompt": "Paul standing on the sandworm",
        "action_sequence": [{"action": "Paul rolls over"}],
        "image_facts": ["a copper hook in Paul's raised hand", "Paul atop the sandworm"],
        "appearance": "dark desert clothing",
    }
    shot_plan.apply_storyboard_reference_frame(scene, {
        "image_timing": "first", "result_facts": ["paul atop the sandworm."],
    })
    assert scene["narrative"] == scene["protected_narrative"] == "a copper hook in Paul's raised hand"
    assert scene["image_facts"] == ["a copper hook in Paul's raised hand"]
    assert scene["appearance"] == "dark desert clothing"
    assert not {"scene_anchor", "draft_prompt", "action_sequence"} & scene.keys()


def test_storyboard_opening_resets_inserted_contact_and_later_screen_content():
    scene = {"image_facts": ["two hooks held by Paul", "hooks are embedded in the edge of a shell",
                             "screen displaying a larger glyph"]}
    anchor = {"image_timing": "first", "video_beats": [
        {"source": "保罗把两把钩子扎进外壳前缘。", "video_action": "两把钩子扎进外壳前缘"},
        {"source": "显示屏出现较大的字形。", "video_action": "显示屏上出现新字形"},
    ]}
    assert shot_plan.apply_storyboard_reference_frame(scene, anchor)
    assert scene["image_facts"] == ["two hooks held by Paul", "hooks poised just outside the edge of a shell", "screen"]


def test_storyboard_opening_keeps_screen_contents_established_in_the_first_beat():
    scene = {"image_facts": ["screen displaying the original glyph"]}
    anchor = {"image_timing": "first", "video_beats": [
        {"source": "屏幕上原有的字形保持不变。"}, {"source": "屏幕随后显示新字形。"},
    ]}
    assert shot_plan.apply_storyboard_reference_frame(scene, anchor)
    assert scene["image_facts"] == ["screen displaying the original glyph"]


def test_storyboard_opening_keeps_door_and_obstruction_separate_until_contact():
    scene = {"image_facts": ["door panel pressing against the basin rim", "a copper basin on the floor"]}
    anchor = {"image_timing": "first", "result_facts": ["door panel pressed against basin rim"],
              "video_beats": [{"source": "她把门合上，门板抵住铜盆。"}]}
    assert shot_plan.apply_storyboard_reference_frame(scene, anchor)
    assert scene["image_facts"] == ["door panel still separated from the basin rim", "a copper basin on the floor"]


def test_storyboard_screen_comparison_makes_both_signals_visible_without_inventing_gestures():
    beginning = "她打开终端。"
    old = "显示屏上出现一个字形。"
    new = "显示屏上出现更大的合成字形。"
    end = "她仔细看，认出了其中与先前字形相似的笔画。"
    item = shot_plan.build_shot_plan([{
        "anchor": beginning, "clip_end": end, "image_timing": "first", "video_beats": [
            {"source": beginning, "video_action": "她打开终端"},
            {"source": old, "video_action": "显示屏出现第一个字形"},
            {"source": new + end, "video_action": "她指着屏幕，低声说出了新字形的意思", "sound_cue": "低声分析"},
        ],
    }], beginning + old + new + end).items[0]
    first_signal, comparison = item.video_beats[1:]
    assert first_signal["framing"] == comparison["framing"] == "显示屏特写"
    assert "先前字形" in comparison["video_action"] and "相似的笔画" in comparison["video_action"]
    assert "指着" not in comparison["video_action"] and comparison["sound_cue"] == ""


def test_storyboard_screen_comparison_restores_missing_display_cut_from_clip_text():
    start = "加里咬了一口苹果。"
    old = "七肢桶在显示屏上给出字形。"
    action = "瓜缺了一口。"
    new = "屏幕出现另一个较大的合成字形。"
    end = "她认出了其中与先前字形相似的笔画。"
    item = shot_plan.build_shot_plan([{
        "anchor": start, "clip_end": end, "image_timing": "first", "video_beats": [
            {"source": start, "video_action": "加里咬了一口苹果，七肢桶展示字形", "duration_s": 3},
            {"source": action, "video_action": "瓜缺了一口", "duration_s": 3},
            {"source": new, "video_action": "屏幕换为新字形", "duration_s": 3},
            {"source": end, "video_action": "她认出字形", "duration_s": 3},
        ],
    }], start + old + action + new + end).items[0]
    assert len(item.video_beats) == 4 and item.duration_s == 12
    assert [beat["source"] for beat in item.video_beats[:3]] == [start, old, action]
    assert item.video_beats[0]["video_action"] == start
    assert item.video_beats[1]["framing"] == item.video_beats[-1]["framing"] == "显示屏特写"
    assert "相似的笔画" in item.video_beats[-1]["video_action"]


def test_storyboard_food_experiment_does_not_infer_a_room_or_doorway():
    opening = "观察屏前，加里指着苹果咬了一口。"
    for locale in ("厨房", "卧室门口"):
        plan = shot_plan.build_shot_plan([{
            "anchor": opening, "locale": locale, "image_timing": "first", "clip_end": opening,
        }], opening)
        assert plan.items[0].locale == ""


def test_carry_does_not_treat_later_objects_or_sound_as_in_frame():
    opening = {
        "anchor": "她站在门口。", "subjects": ["林岚"], "sound_cue": "门外响起手机铃声",
        "video_beats": [{"description": "后来才看见门后的梯子。"}],
    }
    assert shot_plan.carry_entities(opening) == {"林岚", "门"}
    assert not shot_plan.can_carry(opening, {"anchor": "门板抵住铜盆。", "subjects": ["林岚"]})


def test_distinct_video_actions_and_sound_survive_beat_deduplication():
    beats = shot_plan.fit_video_beats([
        {"video_action": "保罗把钩子扎进甲环。", "duration_s": 2},
        {"video_action": "沙虫翻转。", "duration_s": 2, "sound_cue": "震沙声"},
        {"video_action": "沙虫翻转。", "duration_s": 2, "sound_cue": "震沙声停止"},
        {"video_action": "保罗在虫背上站直。", "duration_s": 2},
    ])
    assert [beat["video_action"] for beat in beats] == [
        "保罗把钩子扎进甲环。", "沙虫翻转。", "沙虫翻转。", "保罗在虫背上站直。",
    ]
    assert [beat["sound_cue"] for beat in beats][1:3] == ["震沙声", "震沙声停止"]


def _anchor(anchor: str, shot_type: str = "cut", desc: str = "", original: int | None = None):
    item = {"anchor": anchor, "shot_type": shot_type, "transition_desc": desc}
    if original is not None:
        item["original_index"] = original
    return item


def test_shot_type_normalize_defaults_to_cut():
    assert scene_illustration.normalize_shot_type("MOVE") == "move"
    assert scene_illustration.normalize_shot_type(" move_single ") == "move_single"
    assert scene_illustration.normalize_shot_type("establish") == "establish"
    assert scene_illustration.normalize_shot_type("unknown") == "cut"
    assert scene_illustration.normalize_shot_type(None) == "cut"


def test_scene_shift_cues_share_video_prompt_source():
    assert set(video_prompt._SCENE_SHIFT_CUES).issubset(set(shot_plan.SCENE_SHIFT_CUES))


def test_build_plan_keeps_cut_move_cut_in_text_order():
    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "move", "镜头从门口推进到沙发，跟随她坐下", original=1),
        _anchor("她把茶杯放在桌上。", "cut", original=2),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=12)

    assert plan.sequence_id == "seq"
    assert plan.total_shots == 3
    assert [item.shot_type for item in plan.items] == ["cut", "move", "cut"]
    move = plan.items[1]
    assert move.video_mode == "shot_move_single"
    assert move.start_anchor == "她走到沙发前坐下。"
    assert move.end_anchor == "她把茶杯放在桌上。"
    assert move.image_key == "seq:1"
    assert move.end_image_key == ""
    assert all(item.duration_s >= 3 for item in plan.items)
    assert sum(item.duration_s for item in plan.items) == 12
    assert not [w for w in plan.warnings if "降级" in w]


def test_move_without_transition_desc_falls_back_to_cut():
    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "move", "", original=1),
        _anchor("她把茶杯放在桌上。", "cut", original=2),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=12)

    assert plan.items[1].shot_type == "cut"
    assert plan.items[1].video_mode == "shot_cut"
    assert plan.items[1].end_anchor == ""
    assert any("缺少 transition_desc" in w for w in plan.warnings)


def test_last_anchor_move_falls_back_to_cut():
    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "move", "镜头推进", original=1),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=10)

    assert plan.items[-1].shot_type == "cut"
    assert any("最后一锚点没有下一帧" in w for w in plan.warnings)


def test_move_across_scene_cue_falls_back_to_cut():
    text = "她站在门口。\n\n片刻后，她走到沙发前坐下。\n\n她把茶杯放在桌上。"
    anchors = [
        _anchor("她站在门口。", "move", "镜头从门口推向沙发", original=0),
        _anchor("她走到沙发前坐下。", "cut", original=1),
        _anchor("她把茶杯放在桌上。", "cut", original=2),
    ]
    plan = shot_plan.build_shot_plan(anchors, text, sequence_id="seq", total_s=12)

    assert plan.items[0].shot_type == "cut"
    assert any("场景切换" in w for w in plan.warnings)


def test_move_after_skipped_anchor_falls_back_to_cut():
    anchors = [
        _anchor("她站在门口。", "move", "镜头推进", original=0),
        _anchor("她把茶杯放在桌上。", "cut", original=2),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=10)

    assert plan.items[0].shot_type == "cut"
    assert any("不再相邻" in w for w in plan.warnings)


def test_move_single_on_last_anchor_is_kept():
    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "move_single", "镜头缓慢拉远", original=1),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=10)

    assert plan.items[-1].shot_type == "move_single"
    assert plan.items[-1].video_mode == "shot_move_single"
    assert plan.items[-1].end_anchor == ""


def test_move_single_without_desc_falls_back_to_cut():
    anchors = [_anchor("她站在门口。", "move_single", "", original=0)]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=10)

    assert plan.items[0].shot_type == "cut"
    assert any("缺少 transition_desc" in w for w in plan.warnings)


def test_same_scene_detects_cues_and_missing_offsets():
    text = "A。\n\n片刻后，B。"
    assert shot_plan.same_scene({"anchor_offset": 2}, {"anchor_offset": len(text)}, text) is False
    assert shot_plan.same_scene({"anchor_offset": 2}, {"anchor_offset": 8}, "A。\n\nB。") is True
    assert shot_plan.same_scene({"anchor_offset": None}, {"anchor_offset": 8}, text) is False


def test_duration_budget_is_clamped_and_warned():
    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "cut", original=1),
        _anchor("她把茶杯放在桌上。", "cut", original=2),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=100)
    # cut 是单图固定机位延伸：上限 6s（2026-11-09 离线模拟定案），3 镜合计 18s。
    assert sum(item.duration_s for item in plan.items) == 18
    assert all(item.duration_s == 6 for item in plan.items)
    assert any("上限" in w for w in plan.warnings)

    short = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=3)
    assert sum(item.duration_s for item in short.items) == 9
    assert any("抬到" in w for w in short.warnings)


def test_duration_limits_follow_shot_type():
    # cut＝单图延伸（3–6s）；move_single＝单图运镜（4–10s）；move＝单图运镜（5–15s）。
    assert shot_plan.shot_limits("cut") == (3, 6)
    assert shot_plan.shot_limits("move_single") == (4, 10)
    assert shot_plan.shot_limits("move") == (5, 15)

    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "move", "镜头从门口推进到沙发，跟随她坐下", original=1),
        _anchor("她把茶杯放在桌上。", "cut", original=2),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=4)
    # 4s 低于三镜下限之和 11s（cut≥3 + move≥5 + cut≥3）⇒ 抬到 11s，且各镜不越界。
    assert plan.total_duration_s == 11
    assert [item.duration_s for item in plan.items] == [3, 5, 3]

    big = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=100)
    # 上限之和 27s（cut≤6 + move≤15 + cut≤6），硬切不会被分到 10s。
    assert big.total_duration_s == 27
    assert [item.duration_s for item in big.items] == [6, 15, 6]


def test_fixed_template_duration_is_used_when_no_budget():
    anchors = [_anchor("她站在门口。", "cut", original=0)]
    plan = shot_plan.build_shot_plan(
        anchors, TEXT, sequence_id="seq", total_s=0, caps_duration=8,
    )
    assert plan.items[0].duration_s == 8
    assert plan.total_duration_s == 8
    assert any("固定时长" in w for w in plan.warnings)


def test_estimated_total_falls_in_default_range():
    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "cut", original=1),
    ]
    plan = shot_plan.build_shot_plan(anchors, TEXT, sequence_id="seq", total_s=0)
    assert 8 <= plan.total_duration_s <= 30
    assert any("估算整楼总时长" in w for w in plan.warnings)


def test_prepare_storyboard_prepends_establish_when_first_anchor_is_late():
    text = "仓库门口的红毯一直铺到中央台子。\n\n门轴一响，她走进来。\n\n她抬手整理头纱。"
    anchors = [
        _anchor("门轴一响，她走进来。", "cut", original=0),
        _anchor("她抬手整理头纱。", "cut", original=1),
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["腓特烈"])

    assert prepared[0]["shot_type"] == "establish"
    assert prepared[0]["anchor"] == "仓库门口的红毯一直铺到中央台子。"
    assert prepared[0]["framing"] == "远景/环境空镜"
    assert prepared[1]["anchor"] == "门轴一响，她走进来。"


def test_prepare_storyboard_promotes_environment_first_anchor():
    anchors = [
        {
            "anchor": "几只蛮啾踩在梯子上往横梁挂花。", "shot_type": "cut",
            "composition": "远景", "subjects": ["蛮啾"], "original_index": 0,
        },
        {
            "anchor": "她推动木门走进来。", "shot_type": "cut",
            "composition": "全身", "subjects": ["腓特烈"], "original_index": 1,
        },
    ]
    text = "几只蛮啾踩在梯子上往横梁挂花。\n\n她推动木门走进来。"
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["腓特烈"])

    assert prepared[0]["shot_type"] == "establish"
    assert prepared[0]["framing"] == "远景"
    assert len(prepared) == 2


def test_prepare_storyboard_keeps_first_paragraph_anchor_untouched():
    anchors = [_anchor("她站在门口。", "cut", original=0)]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, TEXT, ["她"])
    assert len(prepared) == 1
    assert prepared[0]["shot_type"] == "cut"


def test_prepare_storyboard_demotes_mislabeled_establish_with_main_actor():
    """判据把「以主要角色开头的人物动作」误标成 establish ⇒ 降回 cut。

    2026-11-09 多文段实测：开场人物镜被 establish 清成空景，图片提示词只剩环境词，
    与锚点正文对不上；但开场空镜允许蛮啾/群演入画，不能只看 subjects ∩ main。
    """
    text = "角色甲没有立刻接话，一步步走到院门口的槐树下。\n\n她抬手抚过树皮。"
    anchors = [
        {"anchor": "角色甲没有立刻接话，一步步走到院门口的槐树下。",
         "shot_type": "establish", "composition": "远景",
         "subjects": ["角色甲"], "original_index": 0},
        {"anchor": "她抬手抚过树皮。", "shot_type": "cut",
         "subjects": ["角色甲"], "original_index": 1},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["角色甲"])

    assert prepared[0]["shot_type"] == "cut"
    assert prepared[0]["anchor"] == "角色甲没有立刻接话，一步步走到院门口的槐树下。"


def test_prepare_storyboard_demotes_pronoun_led_establish():
    """锚点句以人称代词开头 ⇒ 人物动作句，不是环境空镜（某西幻作品实锤）。"""
    text = "她没有立刻接话，走到院门口的槐树下。\n\n她抬手抚过树皮。"
    anchors = [
        {"anchor": "她没有立刻接话，走到院门口的槐树下。",
         "shot_type": "establish", "composition": "远景",
         "subjects": ["角色甲"], "original_index": 0},
        {"anchor": "她抬手抚过树皮。", "shot_type": "cut",
         "subjects": ["角色甲"], "original_index": 1},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["角色甲"])

    assert prepared[0]["shot_type"] == "cut"


def test_image_timing_carried_to_shot():
    """图片相对本镜的位置（mid/end）必须带到 ShotPlanItem，供视频提示词声明。"""
    anchors = [{
        "anchor": "她站在门口。", "shot_type": "cut", "subjects": ["她"],
        "image_timing": "mid", "original_index": 0,
    }]
    plan = shot_plan.build_shot_plan(anchors, "她站在门口。", sequence_id="seq", total_s=0)

    assert plan.items[0].image_timing == "mid"


def test_shot_locale_carried_to_plan():
    """每镜 locale 必须带到 ShotPlanItem（否则结尾卧房会带进剑场镜头）。"""
    anchors = [{
        "anchor": "她站在剑场中央。", "shot_type": "cut", "subjects": ["她"],
        "locale": "剑场", "original_index": 0,
    }]
    plan = shot_plan.build_shot_plan(anchors, "她站在剑场中央。", sequence_id="seq", total_s=0)

    assert plan.items[0].locale == "剑场"


def test_dialogue_anchor_replaced_by_visual_sentence():
    """判据把纯对白当 anchor 时，必须换成前一句画面动作句（用户 2026-11-10 实锤）。"""
    text = (
        "她把剑搁在门后，走过去在石案边坐下。\n\n"
        "「前殿点卯的人比往年多一倍。」\n\n她收起单子。"
    )
    anchors = [{
        "anchor": "前殿点卯的人比往年多一倍。", "shot_type": "cut", "subjects": ["她"],
        "original_index": 0,
    }]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["她"])

    assert prepared[0]["anchor"] == "她把剑搁在门后，走过去在石案边坐下。"


def test_cross_paragraph_dialogue_not_injected():
    """跨段对白不属于本镜，不能塞进口型（否则石案镜头会出现前殿点卯台词）。"""
    text = "她把单子摊平。\n\n「你看这一行。」\n\n她收起单子。"
    anchors = [{
        "anchor": "她把单子摊平。", "shot_type": "cut", "subjects": ["她"],
        "original_index": 0, "video_beats": [{
            "duration_s": 5, "cut": False, "framing": "中景",
            "camera_motion": "固定", "subject_motion": "她把单子摊平",
            "description": "摊平席次单",
        }],
    }, {
        "anchor": "她收起单子。", "shot_type": "cut", "subjects": ["她"],
        "original_index": 1,
    }]
    plan = shot_plan.build_shot_plan(anchors, text, sequence_id="seq", total_s=0)

    assert "开口说话" not in plan.items[0].video_beats[-1]["description"]
    assert any("不在本镜第一段" in warning for warning in plan.warnings)


def test_dialogue_without_speaking_action_warns():
    """对白不做音频也要拍口型：beats 没写说话动作时给出告警（不改稿）。"""
    text = "她把单子摊平。「你看这一行。」\n\n她收起单子。"
    anchors = [
        {"anchor": "她把单子摊平。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 0, "video_beats": [{
             "duration_s": 5, "cut": False, "framing": "中景",
             "camera_motion": "固定", "subject_motion": "她把单子摊平",
             "description": "摊平席次单",
         }]},
        {"anchor": "她收起单子。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 1},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, sequence_id="seq", total_s=0)

    assert any("未写说话动作" in warning for warning in plan.warnings)
    # 确定性补口型：末段描述必须出现「嘴唇开合（无声音）」，不依赖判据是否听话。
    assert "嘴唇开合（无声音）" in plan.items[0].video_beats[-1]["description"]


def test_dialogue_with_speaking_action_does_not_warn():
    text = "她把单子摊平。「你看这一行。」\n\n她收起单子。"
    anchors = [
        {"anchor": "她把单子摊平。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 0, "video_beats": [{
             "duration_s": 5, "cut": False, "framing": "中景",
             "camera_motion": "固定", "subject_motion": "她抬起头，嘴唇开合",
             "description": "她开口念出纸上那一行的名字",
         }]},
        {"anchor": "她收起单子。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 1},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, sequence_id="seq", total_s=0)

    assert not any("未写说话动作" in warning for warning in plan.warnings)


def test_back_facing_dialogue_does_not_inject_mouth():
    """背对/背影构图不补口型：否则会强迫模型把脸转过来，破坏构图。"""
    text = "她背对镜头把单子摊平。「你看这一行。」\n\n她收起单子。"
    anchors = [
        {"anchor": "她背对镜头把单子摊平。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 0, "video_beats": [{
             "duration_s": 5, "cut": False, "framing": "背影",
             "camera_motion": "固定", "subject_motion": "她背对镜头，把单子摊平",
             "description": "背影，席次单摊在案上",
         }]},
        {"anchor": "她收起单子。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 1},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, sequence_id="seq", total_s=0)

    assert "嘴唇开合" not in plan.items[0].video_beats[-1]["description"]
    assert any("背对" in warning for warning in plan.warnings)


def test_back_facing_with_turn_back_still_injects_mouth():
    """背对后「回头」⇒ 脸已可见，仍补口型。"""
    text = "她背对镜头把单子摊平，随后回头。「你看这一行。」\n\n她收起单子。"
    anchors = [
        {"anchor": "她背对镜头把单子摊平，随后回头。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 0, "video_beats": [{
             "duration_s": 5, "cut": False, "framing": "近景",
             "camera_motion": "固定", "subject_motion": "她背对镜头，随后回头看他",
             "description": "她回过头，脸转向镜头",
         }]},
        {"anchor": "她收起单子。", "shot_type": "cut", "subjects": ["她"],
         "original_index": 1},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, sequence_id="seq", total_s=0)

    assert "嘴唇开合（无声音）" in plan.items[0].video_beats[-1]["description"]


def test_prepare_storyboard_demotes_establish_when_head_clause_names_main():
    """subjects 为空但首分句点名主要角色 ⇒ 仍是人物镜（判据常把这类标成环境空镜）。"""
    text = "角色甲的手停在半空。\n\n她站直身子。"
    anchors = [
        {"anchor": "角色甲的手停在半空。", "shot_type": "establish",
         "composition": "环境空镜", "subjects": [], "original_index": 0},
        {"anchor": "她站直身子。", "shot_type": "cut",
         "subjects": ["角色甲"], "original_index": 1},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["角色甲"])

    assert prepared[0]["shot_type"] == "cut"


def test_prepare_storyboard_keeps_environment_establish_when_name_is_later_clause():
    """主要角色名只在后面的分句出现 ⇒ 仍是环境开场（「日头…她便回来了」）。"""
    text = "日头爬到檐角，钟磬声刚落，角色甲便从前殿回来了。\n\n她走进院门。"
    anchors = [
        {"anchor": "日头爬到檐角，钟磬声刚落，角色甲便从前殿回来了。",
         "shot_type": "establish", "composition": "环境空镜",
         "subjects": [], "original_index": 0},
        {"anchor": "她走进院门。", "shot_type": "cut",
         "subjects": ["角色甲"], "original_index": 1},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["角色甲"])

    assert prepared[0]["shot_type"] == "establish"


def test_prepare_storyboard_keeps_environment_establish_with_mascots():
    """开场空镜里有蛮啾/群演（同属 [在场]）仍保持 establish——它们不是「主要角色」。"""
    text = "旧仓库的门框缠着白纱，几只蛮啾在梯子上挂花。\n\n腓特烈从侧门走进来。"
    anchors = [
        {"anchor": "旧仓库的门框缠着白纱，几只蛮啾在梯子上挂花。",
         "shot_type": "establish", "composition": "环境空镜",
         "subjects": ["蛮啾"], "original_index": 0},
        {"anchor": "腓特烈从侧门走进来。", "shot_type": "cut",
         "subjects": ["腓特烈"], "original_index": 1},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(
        anchors, text, ["腓特烈", "蛮啾"],
    )

    assert prepared[0]["shot_type"] == "establish"
    assert prepared[1]["anchor"] == "腓特烈从侧门走进来。"


def test_prepare_storyboard_demotes_non_first_person_led_establish():
    """第 131 刀：伪 establish 降级不止首镜。

    婚纱回真机实锤：入场拍（首分句点名主要角色）与「裙撑太占地方，她干脆…」
    （主体是人物代词）都被判据标成 establish ⇒ 下游环境清空把人物与当前婚纱
    一起抹掉。两处都必须降回 cut。
    """
    text = (
        "旧仓库的木门被拆掉一半。\n\n"
        "腓特烈从侧门走进来的时候，仓库里的蛮啾全都停了手里的活。\n\n"
        "裙撑太占地方，她干脆自己把裙撑解下来丢到墙角。"
    )
    anchors = [
        {"anchor": "旧仓库的木门被拆掉一半。", "shot_type": "establish",
         "composition": "环境空镜", "subjects": ["蛮啾"], "original_index": 0},
        {"anchor": "腓特烈从侧门走进来的时候，仓库里的蛮啾全都停了手里的活。",
         "shot_type": "establish", "subjects": ["腓特烈", "蛮啾"], "original_index": 1},
        {"anchor": "裙撑太占地方，她干脆自己把裙撑解下来丢到墙角。",
         "shot_type": "establish", "subjects": ["她"], "original_index": 2},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["腓特烈"])

    types = {item["anchor"]: item["shot_type"] for item in prepared}
    assert types["旧仓库的木门被拆掉一半。"] == "establish", "纯环境镜不得被降级"
    assert types["腓特烈从侧门走进来的时候，仓库里的蛮啾全都停了手里的活。"] == "cut"
    assert types["裙撑太占地方，她干脆自己把裙撑解下来丢到墙角。"] == "cut"


def test_prepare_storyboard_keeps_non_first_environment_establish():
    """全量降级闸只认人物：后续纯环境镜（群像/无人物）仍是 establish。"""
    text = (
        "旧仓库的木门被拆掉一半。\n\n"
        "腓特烈从侧门走进来。\n\n"
        "窗外的雪落在仓库顶上。"
    )
    anchors = [
        {"anchor": "旧仓库的木门被拆掉一半。", "shot_type": "establish",
         "composition": "环境空镜", "subjects": ["蛮啾"], "original_index": 0},
        {"anchor": "腓特烈从侧门走进来。", "shot_type": "cut",
         "subjects": ["腓特烈"], "original_index": 1},
        {"anchor": "窗外的雪落在仓库顶上。", "shot_type": "establish",
         "composition": "远景", "subjects": ["蛮啾"], "original_index": 2},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["腓特烈", "蛮啾"])

    types = {item["anchor"]: item["shot_type"] for item in prepared}
    assert types["窗外的雪落在仓库顶上。"] == "establish"


def test_prepare_storyboard_skips_establish_when_opening_mentions_main_actor():
    """开场句里已有主要角色 ⇒ 不是环境镜，补开场会把人物清空（2026-11-09 实锤）。"""
    text = "角色甲的手停在半空。\n\n她站直身子。\n\n她走到槐树下。"
    anchors = [
        {"anchor": "她走到槐树下。", "shot_type": "cut",
         "subjects": ["角色甲"], "original_index": 0},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["角色甲"])

    assert len(prepared) == 1
    assert prepared[0]["shot_type"] == "cut"
    assert prepared[0]["anchor"] == "她走到槐树下。"


def test_prepare_storyboard_inserts_entrance_shot():
    text = (
        "旧仓库的门框缠着白纱，几只蛮啾在梯子上挂花。\n\n"
        "腓特烈从侧门走进来。\n\n"
        "白色的婚纱堆到脚踝。"
    )
    anchors = [
        {"anchor": "旧仓库的门框缠着白纱，几只蛮啾在梯子上挂花。",
         "shot_type": "establish", "subjects": ["蛮啾"], "original_index": 0},
        {"anchor": "白色的婚纱堆到脚踝。",
         "shot_type": "cut", "subjects": ["腓特烈"], "original_index": 1},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["腓特烈"])

    assert [item["shot_type"] for item in prepared] == ["establish", "cut", "cut"]
    assert prepared[1]["anchor"] == "腓特烈从侧门走进来。"
    assert prepared[1]["framing"] == "全身"
    assert prepared[1]["sound_cue"] == "门轴声"
    assert prepared[1]["subjects"] == ["腓特烈"]
    assert prepared[0]["original_index"] < prepared[1]["original_index"] < prepared[2]["original_index"]


def test_prepare_storyboard_keeps_existing_entrance_shot():
    text = "旧仓库的门框缠着白纱。\n\n腓特烈从侧门走进来。\n\n白色的婚纱堆到脚踝。"
    anchors = [
        {"anchor": "旧仓库的门框缠着白纱。", "shot_type": "establish",
         "subjects": [], "original_index": 0},
        {"anchor": "腓特烈从侧门走进来。", "shot_type": "cut",
         "subjects": ["腓特烈"], "original_index": 1},
        {"anchor": "白色的婚纱堆到脚踝。", "shot_type": "cut",
         "subjects": ["腓特烈"], "original_index": 2},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["腓特烈"])
    assert len(prepared) == 3
    assert prepared[1]["anchor"] == "腓特烈从侧门走进来。"


def test_establish_video_mode_follows_camera_move():
    anchors = [
        {
            "anchor": "仓库门口的红毯一直铺到中央台子。", "shot_type": "establish",
            "transition_desc": "镜头从门口沿红毯缓慢推近台子", "original_index": 0,
        },
        {
            "anchor": "门轴一响，她走进来。", "shot_type": "cut",
            "transition_desc": "", "original_index": 1,
        },
    ]
    text = "仓库门口的红毯一直铺到中央台子。\n\n门轴一响，她走进来。"
    plan = shot_plan.build_shot_plan(anchors, text, sequence_id="seq", total_s=10)
    assert plan.items[0].video_mode == "shot_establish_move"

    # 首镜环境镜没写运镜 ⇒ 默认沿主动线推近（用户口径「从红毯运镜延伸到台子」）。
    default_move = [dict(anchors[0], transition_desc=""), *anchors[1:]]
    plan_default = shot_plan.build_shot_plan(
        default_move, text, sequence_id="seq", total_s=10,
    )
    assert plan_default.items[0].video_mode == "shot_establish_move"
    assert plan_default.items[0].transition_desc == shot_plan._DEFAULT_ESTABLISH_MOVE

    # 非首镜的环境镜尊重判据的「固定」，不强行加运镜。
    later_fixed = [
        anchors[0],
        {"anchor": "仓库里安静了一瞬。", "shot_type": "establish", "transition_desc": "",
         "camera_motion": "固定", "original_index": 1},
    ]
    plan_later = shot_plan.build_shot_plan(
        later_fixed, "仓库门口的红毯一直铺到中央台子。\n\n仓库里安静了一瞬。",
        sequence_id="seq", total_s=10,
    )
    assert plan_later.items[1].video_mode == "shot_establish"


def test_coverage_anchor_intents_keeps_first_and_last():
    items = [{"anchor": f"第{i}句。", "score": 100 - i} for i in range(20)]
    picked = scene_illustration.coverage_anchor_intents(items, 5)
    assert len(picked) == 5
    assert picked[0]["anchor"] == "第0句。"
    assert picked[-1]["anchor"] == "第19句。"


def test_closeups_merge_into_fullbody_keyframe():
    text = (
        "旧仓库门框缠着白纱。\n\n"
        "腓特烈从侧门走进来，白色婚纱。\n\n"
        "上身是束腰的，胸部线条被婚纱托起。\n\n"
        "脚上是白色的高跟，踩在红毯上。"
    )
    anchors = [
        {"anchor": "旧仓库门框缠着白纱。", "shot_type": "establish",
         "composition": "环境空镜", "subjects": [], "original_index": 0},
        {"anchor": "腓特烈从侧门走进来，白色婚纱。", "shot_type": "cut",
         "composition": "全身", "framing": "全身", "subjects": ["腓特烈"],
         "original_index": 1},
        {"anchor": "上身是束腰的，胸部线条被婚纱托起。", "shot_type": "cut",
         "composition": "特写", "framing": "胸部俯拍", "subjects": ["腓特烈"],
         "original_index": 2},
        {"anchor": "脚上是白色的高跟，踩在红毯上。", "shot_type": "cut",
         "composition": "特写", "framing": "脚部特写", "subjects": ["腓特烈"],
         "original_index": 3},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(anchors, text, ["腓特烈"])

    # 近景不再单独成帧：只剩 establish + 全身两个关键帧。
    assert len(prepared) == 2
    assert prepared[1]["shot_type"] == "cut"
    beats = prepared[1]["video_beats"]
    assert len(beats) == 3
    assert [beat["cut"] for beat in beats] == [False, True, True]
    assert beats[1]["framing"] == "胸部俯拍"
    assert beats[2]["framing"] == "脚部特写"
    assert "胸部" in beats[1]["description"]


def test_closeup_does_not_merge_into_establish_or_move():
    text = "旧仓库门框缠着白纱。\n\n她走进来。\n\n胸部特写。"
    establish_then_closeup = [
        {"anchor": "旧仓库门框缠着白纱。", "shot_type": "establish", "subjects": [],
         "original_index": 0},
        {"anchor": "胸部特写。", "shot_type": "cut", "composition": "特写",
         "framing": "胸部俯拍", "subjects": ["腓特烈"], "original_index": 1},
    ]
    prepared = shot_plan.prepare_storyboard_anchors(
        establish_then_closeup, text, ["腓特烈"],
    )
    assert len(prepared) == 2                       # 环境镜不能吞近景

    move_then_closeup = [
        {"anchor": "旧仓库门框缠着白纱。", "shot_type": "establish", "subjects": [],
         "original_index": 0},
        {"anchor": "她走进来。", "shot_type": "move", "composition": "全身",
         "subjects": ["腓特烈"], "transition_desc": "镜头跟随她向前",
         "original_index": 1},
        {"anchor": "胸部特写。", "shot_type": "cut", "composition": "特写",
         "framing": "胸部俯拍", "subjects": ["腓特烈"], "original_index": 2},
    ]
    prepared_move = shot_plan.prepare_storyboard_anchors(
        move_then_closeup, text, ["腓特烈"],
    )
    assert len(prepared_move) == 3                  # 双图运镜不能被硬切断开


def test_video_beats_drive_keyframe_duration():
    anchors = [{
        "anchor": "她走进来，白色婚纱。", "shot_type": "cut",
        "composition": "全身", "subjects": ["腓特烈"], "original_index": 0,
        "video_beats": [
            {"duration_s": 3, "cut": False, "framing": "全身",
             "camera_position": "红毯尽头·平视（机位在台前，正对她）",
             "camera_motion": "跟拍", "subject_motion": "她沿红毯向前走"},
            {"duration_s": 3, "cut": True, "framing": "胸部俯拍",
             "camera_position": "她侧前方·略俯视（机位在台侧，拍胸口）",
             "camera_motion": "固定", "subject_motion": "胸口随步伐起伏"},
            {"duration_s": 2, "cut": True, "framing": "脚部特写",
             "camera_position": "地面·俯视（机位贴地，拍鞋跟）",
             "camera_motion": "固定", "subject_motion": "裙摆扫过鞋跟"},
        ],
    }]
    plan = shot_plan.build_shot_plan(
        anchors, "她走进来，白色婚纱。", sequence_id="seq", total_s=30,
    )
    assert plan.items[0].duration_s == 8
    assert plan.total_duration_s == 8
    assert len(plan.items[0].video_beats) == 3
    assert plan.items[0].video_beats[0]["camera_position"] == (
        "红毯尽头·平视（机位在台前，正对她）"
    )
    assert any("video_beats" in warning for warning in plan.warnings)


def test_parse_video_beats_from_judge_json():
    raw = (
        '{"anchors": [{"anchor": "她走进来。", "composition": "全身", '
        '"subjects": ["腓特烈"], "shot_type": "cut", "video_beats": ['
        '{"duration_s": 3, "cut": false, "framing": "全身", '
        '"camera_position": "红毯尽头·平视", '
        '"camera_motion": "跟拍", "subject_motion": "她向前走", '
        '"description": "沿红毯走", "viewpoint": "pov"}, '
        '{"duration_s": 2, "cut": true, "framing": "胸部俯拍", '
        '"camera_position": "她侧前方·略俯视", '
        '"camera_motion": "固定", "subject_motion": "胸口起伏", '
        '"viewpoint": "observer"}]}]}'
    )
    items = scene_illustration.parse_anchor_intents(raw)
    assert len(items) == 1
    beats = items[0]["video_beats"]
    assert len(beats) == 2
    assert beats[1]["cut"] is True
    assert beats[1]["framing"] == "胸部俯拍"
    assert beats[1]["camera_position"] == "她侧前方·略俯视"
    assert beats[1]["duration_s"] == 2
    # 逐拍视角必须全链保留：判据 → fit_video_beats → video_prompt。
    assert [beat["viewpoint"] for beat in beats] == ["pov", "observer"]
    fitted = shot_plan.fit_video_beats(beats)
    assert [beat["viewpoint"] for beat in fitted] == ["pov", "observer"]


def test_establish_duration_limit():
    assert shot_plan.shot_limits("establish") == (5, 10)
    anchors = [{
        "anchor": "仓库门口的红毯一直铺到中央台子。", "shot_type": "establish",
        "transition_desc": "", "original_index": 0,
    }]
    plan = shot_plan.build_shot_plan(anchors, "仓库门口的红毯一直铺到中央台子。", total_s=30)
    assert plan.items[0].duration_s == 10


def test_image_time_second_follows_timing():
    """图片位置必须换算成**具体秒数**（用户 2026-11-10：不能只说中段/尾帧）。"""
    assert shot_plan.image_time_second(0, "start") == 0
    assert shot_plan.image_time_second(8, "start") == 0
    assert shot_plan.image_time_second(8, "mid") == 4
    assert shot_plan.image_time_second(8, "end") == 8
    assert shot_plan.image_time_second(0, "end") == 0


def test_resolve_image_position_matches_anchor_beat():
    """锚点落在第 2 段 ⇒ 图片不是首帧，位置是 3s（用户 2026-11-10 实锤）。"""
    item = shot_plan.ShotPlanItem(
        shot_index=0, shot_type="establish",
        start_anchor="日头爬到檐角那株狐尾槐的树冠上，钟磬声才刚落定，示例角色甲便从前殿回来了。",
        end_anchor="", transition_desc="", duration_s=15,
        video_mode="shot_establish_move", image_key="s:0", end_image_key="",
        image_timing="start",
        video_beats=[
            {"duration_s": 3, "description": "日头照在狐尾槐树冠上，钟磬声刚落，院落窄道空着"},
            {"duration_s": 3, "description": "她从宫道方向走来，衣摆随急步晃动",
             "subject_motion": "示例角色甲穿窄道快步走向院门，狐耳尖压着"},
        ],
    )

    assert shot_plan.resolve_image_position(item) == (3, "at")


def test_resolve_image_position_skips_environment_beat_for_person_anchor():
    """锚点有人物、尾句匹配不到时，不能把图片位让给 0s 的纯环境段。"""
    item = shot_plan.ShotPlanItem(
        shot_index=0, shot_type="cut",
        start_anchor="她望着院门，像是自言自语。",
        end_anchor="", transition_desc="", duration_s=6,
        video_mode="shot_cut", image_key="s:0", end_image_key="",
        image_timing="start",
        video_beats=[
            {"duration_s": 3, "description": "暮色里的院门与半枯老槐，门外土路空着"},
            {"duration_s": 3, "description": "枯槐下她侧身而立，几缕发丝贴着脸"},
        ],
    )

    assert shot_plan.resolve_image_position(item) == (3, "at")


def test_resolve_image_position_move_uses_single_image_beats():
    item = shot_plan.ShotPlanItem(
        shot_index=0, shot_type="move",
        start_anchor="她推门进来。", end_anchor="她坐下。",
        transition_desc="镜头推进", duration_s=8,
        video_mode="shot_move_single", image_key="s:0", end_image_key="",
        video_beats=[{"duration_s": 3, "description": "她推门进来。"}],
    )

    assert shot_plan.resolve_image_position(item) == (0, "start")


def _image_beat_item(*, shot_type: str = "cut", timing: str = "start",
                     anchor: str = "她望着院门，像是自言自语。") -> "shot_plan.ShotPlanItem":
    """图片落在第 2 拍（3s 起）的标准夹具：两拍景别不同，便于锁「构图跟拍」。"""
    return shot_plan.ShotPlanItem(
        shot_index=0, shot_type=shot_type,
        start_anchor=anchor, end_anchor="", transition_desc="", duration_s=6,
        video_mode=f"shot_{shot_type}", image_key="s:0", end_image_key="",
        image_timing=timing,
        video_beats=[
            {"duration_s": 3, "framing": "远景", "description": "暮色里的院门与半枯老槐"},
            {"duration_s": 3, "framing": "胸部俯拍", "description": "枯槐下她侧身而立"},
        ],
    )


def test_image_beat_returns_the_beat_the_image_is_locked_to():
    """第 131 刀：图片锁在第 2 拍 ⇒ 该拍景别/画面细节就是本帧构图依据。"""
    item = _image_beat_item()

    assert shot_plan.resolve_image_position(item) == (3, "at")
    beat = shot_plan.image_beat(item)
    assert beat is not None
    assert beat["framing"] == "胸部俯拍"
    assert "枯槐下" in beat["description"]


def test_image_beat_follows_end_and_mid_timing():
    """end ⇒ 末拍；mid ⇒ 包含中点秒数的那一拍（与秒数同源，不各算一遍）。"""
    end_item = _image_beat_item(timing="end")
    assert shot_plan.resolve_image_position(end_item) == (6, "end")
    assert shot_plan.image_beat(end_item)["framing"] == "胸部俯拍"

    mid_item = _image_beat_item(timing="mid")
    second, timing = shot_plan.resolve_image_position(mid_item)
    assert (second, timing) == (3, "mid")
    assert shot_plan.image_beat(mid_item)["framing"] == "胸部俯拍"


def test_image_beat_uses_beats_for_move_and_is_empty_without_beats():
    """move 与 move_single 同为单图；有 beats 按拍选图，无 beats 才为空。"""
    move_item = _image_beat_item(shot_type="move")
    assert shot_plan.resolve_image_position(move_item) == (3, "at")
    assert shot_plan.image_beat(move_item)["framing"] == "胸部俯拍"

    plain = shot_plan.ShotPlanItem(
        shot_index=0, shot_type="cut", start_anchor="她推门进来。",
        end_anchor="", transition_desc="", duration_s=6,
        video_mode="shot_cut", image_key="s:0", end_image_key="",
        image_timing="start", video_beats=[],
    )
    assert shot_plan.image_beat(plain) is None


def test_image_beat_note_carries_framing_only_not_camera_or_motion():
    """「本拍画面」只补景别：机位/运镜是时间维度语言，不得进图片提示词。"""
    beat = {
        "framing": "胸部俯拍", "camera_motion": "镜头快速推近",
        "subject_motion": "她抬头看向院门", "description": "她侧身而立",
    }

    note = shot_plan.image_beat_note(beat, 3)

    assert "【本拍画面】" in note
    assert "第 3 秒" in note
    assert "胸部俯拍" in note
    assert "镜头快速推近" not in note
    assert "她抬头看向院门" not in note


def test_image_beat_note_empty_without_framing():
    """该拍没写景别 ⇒ 不产注（退回锚点整镜 framing，旧稿零变化）。"""
    assert shot_plan.image_beat_note({}, 3) == ""
    assert shot_plan.image_beat_note(None, 0) == ""
    assert shot_plan.image_beat_note({"framing": "  "}, 3) == ""


def test_bind_character_images_orders_and_reports_missing():
    """图片2 起步绑定角色底图；缺底图的角色默认不占编号，避免后续整体前移。"""
    bindings, missing = shot_plan.bind_character_images(
        ["示例角色甲", "腓特烈", "蛮啾"],
        {"示例角色甲": "a.png", "腓特烈": "b.png"},
    )
    assert bindings == [
        {"name": "示例角色甲", "image_index": 2, "base_image": "a.png", "has_base_image": True},
        {"name": "腓特烈", "image_index": 3, "base_image": "b.png", "has_base_image": True},
    ]
    assert missing == ["蛮啾"]


def test_bind_character_images_include_missing_keeps_planned_slot():
    """审阅侧预排槽位：底图没配也占图片3，标 has_base_image=False。"""
    bindings, missing = shot_plan.bind_character_images(
        ["示例角色甲", "蛮啾"],
        {"示例角色甲": "a.png"},
        include_missing=True,
    )
    assert bindings == [
        {"name": "示例角色甲", "image_index": 2, "base_image": "a.png", "has_base_image": True},
        {"name": "蛮啾", "image_index": 3, "base_image": "", "has_base_image": False},
    ]
    assert missing == ["蛮啾"]


def test_bind_character_images_shares_same_source_and_dedupes_names():
    bindings, missing = shot_plan.bind_character_images(
        ["甲", "甲", "乙"], {"甲": "same.png", "乙": "same.png"},
    )
    assert bindings == [
        {"name": "甲", "image_index": 2, "base_image": "same.png", "has_base_image": True},
        {
            "name": "乙", "image_index": 2, "base_image": "same.png",
            "has_base_image": True, "shared": True,
        },
    ]
    assert missing == []


def test_shot_cast_names_ignores_roles_only_in_neighbouring_paragraph():
    """出场名单只认本镜分镜/锚点句：相邻段落里提名的角色不得提前绑定底图。

    第 115 刀前夹具用蛮啾；蛮啾按用户 2026-11-14 口径改判非人物（不占出场名单）
    ⇒ 夹具换人物名，锁的仍是「本镜点名才绑定」这条性质。
    """
    cast = shot_plan.shot_cast_names(
        ["腓特烈"], ["腓特烈"], [], ["腓特烈", "蛮啾"],
        anchor_text="旧仓库的木门被拆掉了一半，腓特烈踩在梯子上挂花。",
        beats=[{"description": "白纱鼓动，腓特烈在梯子上挂花", "subject_motion": "白纱鼓动"}],
    )

    assert cast == ["腓特烈"]


def test_shot_cast_names_excludes_non_person_subjects():
    """第 115 刀（用户实锤「戒指/蛮啾被视为人物」）：物件与群像不占出场名单。"""
    cast = shot_plan.shot_cast_names(
        ["蛮啾", "腓特烈", "戒指"], ["粉戒", "腓特烈"], ["蛮啾"], ["腓特烈", "蛮啾"],
        anchor_text="蛮啾跳下梯子。腓特烈低头看着手上的粉戒。",
        beats=[{"description": "粉戒的钻面转过来盯着银戒", "subject_motion": ""}],
    )

    assert cast == ["腓特烈"]


def test_shot_cast_names_keeps_anchor_named_role_even_when_beats_clear():
    """环境镜 beats 没写人，但锚点句点名了配置角色 ⇒ 仍要绑定（用户 2026-11-10 口径）。"""
    cast = shot_plan.shot_cast_names(
        [], [], [], ["示例角色甲"],
        anchor_text="示例角色甲便从前殿回来了。",
        beats=[{"description": "庭院空着", "subject_motion": ""}],
    )

    assert cast == ["示例角色甲"]


def test_shot_cast_names_keeps_prompt_actors_and_filters_unknown_subjects():
    """提示词 actors 原样保留（含群演）；锚点/帧主体只收配置角色；顺序去重。

    第 115 刀：蛮啾改判非人物 ⇒ 提示词 actors 里的蛮啾同样被剔（人物槽只收人物）。
    """
    cast = shot_plan.shot_cast_names(
        ["蛮啾", "腓特烈"], ["蛮啾", "腓特烈"], ["腓特烈"], ["腓特烈"],
        anchor_text="蛮啾跳下梯子。", beats=[],
    )

    assert cast == ["腓特烈"]


def test_ownership_errors_flags_bare_body_part_and_passive():
    errors = shot_plan.ownership_errors("手探出画面；手腕被拽；腰侧、腹股沟被隔布蹭磨")
    assert any("无主身体部位" in error for error in errors)
    assert any("被动句缺施动者" in error for error in errors)


def test_ownership_errors_accepts_named_bindings():
    text = (
        "镜头角色的手牵着示例角色甲的手腕；"
        "示例角色甲的腰侧、腹股沟被镜头角色的隔布蹭磨"
    )
    assert shot_plan.ownership_errors(text, cast=["示例角色甲"]) == []


def test_ownership_errors_requires_name_in_nsfw():
    text = "镜头角色的肉棒贴她臂弯外侧"
    assert shot_plan.ownership_errors(text, cast=["示例角色甲"], require_named=True)
    assert shot_plan.ownership_errors(text, cast=["示例角色甲"], require_named=False) == []


def test_ownership_errors_allows_pronoun_after_name_in_sentence():
    text = "镜头角色的肉棒贴示例角色甲的臂弯外侧，沿她的腕骨碾到指根"
    assert shot_plan.ownership_errors(text, cast=["示例角色甲"], require_named=True) == []


def test_ownership_errors_allows_subject_continuity_within_sentence():
    """`，` 之内主语延续：前面点名后，后面的裸身体部位合法。"""
    text = "腓特烈低头，肩膀轻抖"
    assert shot_plan.ownership_errors(text, cast=["腓特烈"], require_named=True) == []


def test_ownership_errors_flags_new_sentence_without_subject():
    """`；` 换句后主语不延续：新句子必须重新点名。"""
    text = "腓特烈低头；肩膀轻抖"
    assert shot_plan.ownership_errors(text, cast=["腓特烈"], require_named=True)


def test_with_frame_focus_keeps_paragraph_and_appends_anchor():
    """段落摘录不截断，只在末尾追加「本帧落点」定位本镜那一刻。"""
    paragraph = "她推门进来。她把剑搁在门后。她走到石案边坐下。"
    out = shot_plan.with_frame_focus(paragraph, "她把剑搁在门后。")

    # T171：载荷先给「本帧入画 / 同段上下文」两块带标题的窗口，再给落点说明。
    assert out.startswith("【本帧入画（只画这一块）】她把剑搁在门后。")
    assert "【锚点之后的同段补充（" in out
    # 一个字都没删：段落里锚点前后的动作仍在（只降级为「仅推断」）。
    assert "她推门进来" in out and "她走到石案边坐下" in out
    focus = out.split("【本帧落点】", 1)[1]
    assert "她把剑搁在门后。" in focus
    # 只画锚点这一瞬间：段落里前后的动作只作静态事实，不能画进本帧。
    assert "只取锚点这一句" in focus
    assert "不得画进本帧" in focus
    empty = shot_plan.with_frame_focus("", "她站着。")
    assert empty.startswith("【本帧落点】首帧的定格画面")
    assert "不写过程、不写后续动作" in empty
    assert empty.endswith("锚点：她站着。")


def test_with_frame_focus_收敛到锚点结果瞬间():
    """①（2026-11-17 用户定案「图片仅针对视频第几秒的定格分镜」）：锚点本身是连续动作时，
    本帧落点把焦点收敛到锚点的**最终结果瞬间**（尾句），指示模型定格既成静止结果，不得把
    「先…然后…」的过程画成动作序列。追加式：现有 marker 子串逐字保留（只取锚点这一句／
    不得画进本帧／不写过程／锚点结尾）；对 beats 漂移鲁棒（不依赖 beats，只按锚点尾句）。"""
    paragraph = "午后的光斜切进仓库。她把电文折起来，塞进暗袋里，转头对着那只传令鸟。"
    anchor = "她把电文折起来，塞进暗袋里，转头对着那只传令鸟。"
    out = shot_plan.with_frame_focus(paragraph, anchor, 3)

    assert out.startswith("【本帧入画（只画这一块）】")
    assert "午后的光斜切进仓库" in out  # 上下文保留
    focus = out.split("【本帧落点】", 1)[1]
    assert "只取锚点这一句" in focus
    assert "不得画进本帧" in focus
    assert "不写过程、不写后续动作" in focus
    assert out.endswith("锚点：" + anchor)
    assert "第 3 秒" in focus
    # 新增：结果瞬间收敛（尾句＝本帧定格焦点）
    assert "最终结果瞬间" in focus
    assert "转头对着那只传令鸟" in focus
    assert "动作序列" in focus


def test_with_frame_focus_结果瞬间剥先后连接词():
    """尾句以「然后／接着」等先后连接词开头时，结果瞬间剥掉连接词、只留既成状态子句。"""
    anchor = "我把银戒推到她中指上。粉光顺着指节爬过去，然后睁开一只玻璃似的眼。"
    out = shot_plan.with_frame_focus("", anchor)
    focus = out.split("【本帧落点】", 1)[1]
    assert "（睁开一只玻璃似的眼" in focus
    assert out.endswith("锚点：" + anchor)


def test_with_frame_focus_姿态合成承接与无出处禁令():
    """2026-11-21 用户三案例定案：
    ① 姿势要素（跪/趴/翘/撕/露）是同一静止姿态的组成项，必须逐项入画（镜02 姿势链坍缩事故）；
    ② 承接：锚点之前仍成立的姿势继承为本帧体位并推断视角（镜03 后入位）；
    ③ 无出处接触细节禁令（镜01「面颊紧贴木凳」自造事故）。"""
    paragraph = (
        "她跪在地上，整个人趴下去，翘起屁股，双手撕开丝袜，露出被撕开的口子。"
        "他从她身后挺腰进入。"
    )
    anchor = "他从她身后挺腰进入。"
    out = shot_plan.with_frame_focus(paragraph, anchor, 5)
    focus = out.split("【本帧落点】", 1)[1]

    # ① 按落点秒切片条款在位（2026-11-21 用户定案：撕袜+露出属于下一拍 ⇒ 首帧图不画
    #    撕袜**不是缺陷**；同秒并发的体态要素才逐项写全）
    assert "按落点秒取用" in focus
    assert "同一秒并发的姿势要素" in focus
    assert "逐项写全、一项不丢" in focus
    assert "不画不写——按秒取舍后的提示词没有缺陷" in focus
    # ② 承接继承条款在位（段落非空 ⇒ 承接子句必须出现）
    assert "仍然成立的姿势" in focus
    # 2026-11-22 用户定案：示例一律**中性化**（原先的 NSFW 桥段示例已删），
    # 且必须交代「第一人称的视角在提示词里到底怎么写」——机位是推出来的，不是指定的。
    assert "视角写法·第一人称" in focus
    assert "主体朝向" in focus
    assert "叙事者视线·" in focus
    assert "旁观机位英文词" in focus
    assert "后入位" not in focus
    assert "示例（中性场景）" in focus
    # ③ 无出处接触细节禁令在位
    assert "不得自造" in focus
    # 既有 marker 逐字保留（追加式合同）
    assert "只取锚点这一句" in focus
    assert "不得画进本帧" in focus
    assert out.endswith("锚点：" + anchor)


def test_with_frame_focus_承接上一拍体位():
    """第 146 刀（2026-11-22）：分镜锚点段常只有动作结果句，体位在上一拍——
    `carry` 把上一拍已解析的体位接进落点块，供模型判定身体与支撑面；不传 ⇒ 零回归。"""
    paragraph = "“唔咿❤”她把额头抵在木板上，声音陡然拔高。"
    anchor = "她把额头抵在木板上，声音陡然拔高。"
    carry = "从长椅滑跪落地→双膝磕在木板上→上身伏低，臀朝门方向抬起"
    out = shot_plan.with_frame_focus(paragraph, anchor, carry=carry)
    focus = out.split("【本帧落点】", 1)[1]

    assert "【承接上一拍】" in focus
    assert carry in focus
    assert "身体与支撑面的关系" in focus
    assert "不得换成另一个平面" in focus
    # 既有锚点/定格合同逐字保留
    assert "只取锚点这一句" in focus
    assert out.endswith("锚点：" + anchor)
    # 不传 carry ⇒ 逐字旧路径（该帧没有承接条款）
    assert "【承接上一拍】" not in shot_plan.with_frame_focus(paragraph, anchor)


def test_第146刀_趴跪臀呈现必须双手在臀上():
    """2026-11-22 用户定案：趴/跪/伏 + 臀呈现 ⇒ 双手放在臀部上，不得撑地/枕臂；
    手被占住下一拍接不上。明确写双手被绑 ⇒ 不覆盖。"""
    contract = shot_plan.presenting_pose_contract(
        "她愣了一下，随即膝盖挪动，把腰塌下去，臀肉翘起来。"
    )
    assert "双手放在臀部上" in contract
    assert "不得撑地" in contract
    # 不是呈现姿势 ⇒ 空串（零回归）
    assert shot_plan.presenting_pose_contract("她坐在椅子上喝茶。") == ""
    # 手确实被绑住 ⇒ 不覆盖
    assert shot_plan.presenting_pose_contract("她跪在地上，臀肉翘起，双手被绑在背后。") == ""
    # 落点块带姿势合同
    out = shot_plan.with_frame_focus(
        "她把腰塌下去，臀肉翘起来。", "她把腰塌下去，臀肉翘起来。",
        pose_contract=contract,
    )
    focus = out.split("【本帧落点】", 1)[1]
    assert "【姿势可用性】" in focus
    assert "双手放在臀部上" in focus
    assert "不得改写成撑地" in focus
    # 不传 ⇒ 不出现该条款
    assert "【姿势可用性】" not in shot_plan.with_frame_focus("她坐着。", "她坐着。")


def test_with_frame_focus_单句静态锚点零回归():
    """单句静态锚点：现有 marker 子串与锚点结尾逐字保留，结果瞬间＝该句本身（无副作用）。"""
    out = shot_plan.with_frame_focus("", "她站着。")
    assert out.startswith("【本帧落点】首帧的定格画面")
    assert "只取锚点这一句" in out
    assert "不写过程、不写后续动作" in out
    assert out.endswith("锚点：她站着。")


def test_plan_sets_image_time_s():
    anchors = [{"anchor": "她走进来，白色婚纱。", "shot_type": "cut", "original_index": 0}]
    plan = shot_plan.build_shot_plan(anchors, "她走进来，白色婚纱。", total_s=6)
    assert plan.items[0].image_timing == "start"
    assert plan.items[0].image_time_s == 0
    assert plan.items[0].duration_s == 6


# ── 全自动连续锚点（2026-11-12）──────────────────────────────────────────────

def test_parse_wardrobe_anchors_reads_present_parentheses():
    """`[在场]` 括号里的服装状态必须成为角色服装真源；动作括号不能算。"""
    present = "腓特烈（白色婚纱，项圈藏在头纱下），蕾娜（黑色修女服），蛮啾（若干，端奶瓶）"
    assert shot_plan.parse_wardrobe_anchors(present) == {
        "腓特烈": "白色婚纱，项圈藏在头纱下",
        "蕾娜": "黑色修女服",
    }


def test_parse_wardrobe_anchors_skips_action_only_parentheses():
    assert shot_plan.parse_wardrobe_anchors("她（入夜检查功法→睡中）") == {}
    assert shot_plan.parse_wardrobe_anchors("我（白色婚纱）") == {}


def test_wardrobe_anchor_for_matches_short_name_and_skips_unknown():
    anchored = shot_plan.wardrobe_anchor_for(
        ["腓特烈大帝", "蛮啾"], {"腓特烈": "白色婚纱"},
    )
    assert "腓特烈大帝：白色婚纱" in anchored
    assert "蛮啾" not in anchored


def test_build_plan_assigns_scene_anchor_and_wardrobe_automatically():
    """同场景各镜共用空间锚点；换场景才换锚点；服装从 `[在场]` 自动派生。"""
    text = (
        "旧仓库的木门前铺着红毯，门框缠着白纱，红毯一直铺到仓库中央的木板台子。\n\n"
        "腓特烈从侧门走进来，白色婚纱拖在红毯上。\n\n"
        "她停在台前。\n\n"
        "镜头一转，卧室里只有床头的灯亮着。\n\n"
        "她坐在床边。"
    )
    anchors = [
        {"anchor": text.split("\n\n")[0], "shot_type": "establish", "original_index": 0},
        {"anchor": "腓特烈从侧门走进来，白色婚纱拖在红毯上。", "shot_type": "cut",
         "original_index": 1},
        {"anchor": "她停在台前。", "shot_type": "cut", "original_index": 2},
        {"anchor": "她坐在床边。", "shot_type": "cut", "original_index": 3},
    ]
    plan = shot_plan.build_shot_plan(
        anchors, text, total_s=20, main_actors=["腓特烈"],
        present="腓特烈（白色婚纱，项圈藏在头纱下），蛮啾（若干，端奶瓶）",
    )

    assert [item.scene_key for item in plan.items] == [
        "scene-0", "scene-0", "scene-0", "scene-1",
    ]
    assert plan.items[0].scene_anchor == plan.items[1].scene_anchor == plan.items[2].scene_anchor
    assert "红毯" in plan.items[0].scene_anchor
    assert "侧门" in plan.items[1].scene_anchor
    assert "卧室" in plan.items[3].scene_anchor
    assert plan.wardrobe_by_actor == {"腓特烈": "白色婚纱，项圈藏在头纱下"}
    assert shot_plan.wardrobe_anchor_for(
        ["腓特烈"], plan.wardrobe_by_actor,
    ) == "腓特烈：白色婚纱，项圈藏在头纱下"


def test_build_plan_derives_scene_cards_from_scene_windows():
    """每个场景从正文窗口抽一张 scene_card（空间/陈设/机位），不再只留一句锚点。"""
    text = (
        "旧仓库的木门前铺着红毯，门框缠着白纱，红毯一直铺到仓库中央的木板台子。\n\n"
        "腓特烈从侧门走进来，白色婚纱拖在红毯上。\n\n"
        "她停在台前。\n\n"
        "镜头一转，卧室里只有床头的灯亮着。\n\n"
        "她坐在床边。"
    )
    anchors = [
        {"anchor": text.split("\n\n")[0], "shot_type": "establish", "original_index": 0},
        {"anchor": "腓特烈从侧门走进来，白色婚纱拖在红毯上。", "shot_type": "cut",
         "original_index": 1},
        {"anchor": "她停在台前。", "shot_type": "cut", "original_index": 2},
        {"anchor": "她坐在床边。", "shot_type": "cut", "original_index": 3},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, total_s=20, main_actors=["腓特烈"])

    assert set(plan.scene_cards) == {"scene-0", "scene-1"}
    warehouse = plan.scene_cards["scene-0"]
    assert warehouse["scene_key"] == "scene-0"
    assert warehouse["space_type"] == "warehouse"
    props = {entry["item"] for entry in warehouse["fixed_props"]}
    assert {"red carpet", "wooden platform"} <= props
    architecture = {entry["item"] for entry in warehouse["architecture"]}
    assert {"wooden door", "door frame"} <= architecture

    bedroom = plan.scene_cards["scene-1"]
    assert bedroom["space_type"] == "bedroom"
    assert "bed" in {entry["item"] for entry in bedroom["fixed_props"]}


def test_scene_group_keeps_entrance_in_same_scene():
    """人物「走进来/停在台前」不是场景切换；否则首镜与入场镜会拿到两套空间锚点。"""
    text = "旧仓库的木门前铺着红毯。\n\n腓特烈从侧门走进来。\n\n她停在台前。"
    anchors = [
        {"anchor": "旧仓库的木门前铺着红毯。", "shot_type": "cut", "original_index": 0},
        {"anchor": "腓特烈从侧门走进来。", "shot_type": "cut", "original_index": 1},
        {"anchor": "她停在台前。", "shot_type": "cut", "original_index": 2},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, total_s=12)

    assert len({item.scene_key for item in plan.items}) == 1
    assert len({item.scene_anchor for item in plan.items}) == 1


def test_scene_group_splits_on_locale_change_without_explicit_cue():
    """没有「镜头一转」但 locale 从仓库变卧室 ⇒ 必须切开，不能共用仓库锚点。"""
    text = "仓库里很安静。\n\n她坐在床边。"
    anchors = [
        {"anchor": "仓库里很安静。", "shot_type": "cut", "locale": "仓库",
         "original_index": 0},
        {"anchor": "她坐在床边。", "shot_type": "cut", "locale": "卧室",
         "original_index": 1},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, total_s=10)

    assert plan.items[0].scene_key != plan.items[1].scene_key


def test_第115刀_叙事者别名剔除_第一人称收元语言名():
    """判据把叙事者写成「叙事者/镜头角色」时也要剔出主体（旧按名剔除剔不掉）。"""
    names = ["叙事者", "镜头角色", "腓特烈"]
    assert shot_plan.filter_narrator_subjects(
        names, narrator="", viewpoint="first_person") == ["腓特烈"]
    # 本名＋别名一起剔。
    assert shot_plan.filter_narrator_subjects(
        ["洛渊", "腓特烈"], narrator="洛渊", viewpoint="first_person") == ["腓特烈"]
    # 第三人称不动（零回归）。
    assert shot_plan.filter_narrator_subjects(
        names, viewpoint="third_person") == names
    # 未指明人称不动（零回归锁）。
    assert shot_plan.filter_narrator_subjects(names) == names


def test_第115刀_人物性判定_物件群像不是人物():
    assert shot_plan.is_person_subject("蛮啾") is False
    assert shot_plan.is_person_subject("戒指") is False
    assert shot_plan.is_person_subject("魔戒") is False
    assert shot_plan.is_person_subject("粉戒") is False
    assert shot_plan.is_person_subject("牵引绳") is False
    assert shot_plan.is_person_subject("项圈") is False
    assert shot_plan.is_person_subject("腓特烈") is True
    assert shot_plan.is_person_subject("红发的女人") is True
    assert shot_plan.is_person_subject("") is False


def test_framing_core_longest_match_first():
    """景别核心词最长优先：中近景不能读成中景/近景，大特写不能读成特写。"""
    assert shot_plan.framing_core("中近景，主体占画面三分之二") == "中近景"
    assert shot_plan.framing_core("大特写") == "大特写"
    assert shot_plan.framing_core("远景低位仰拍") == "远景"
    assert shot_plan.framing_core("全身 / 低机位仰角") == "全身"
    assert shot_plan.framing_core("两人交叠姿势") == ""


def test_image_beat_framing_skips_wording_only_difference():
    """同景别的措辞/姿态细化不覆盖锚点构图（否则「两人交叠姿势」会进构图槽）。"""
    item = _image_beat_item(anchor="她侧身站着，像在等谁。")
    item.framing = "中景，侧身偏头"
    item.video_beats[1]["framing"] = "中景，侧身"
    assert shot_plan.image_beat_framing(item) == ""

    item2 = _image_beat_item(anchor="她侧身站着，像在等谁。")
    item2.framing = "中景"
    item2.video_beats[1]["framing"] = "中景，两人交叠姿势"
    assert shot_plan.image_beat_framing(item2) == ""


def test_image_beat_framing_applies_when_core_size_differs():
    item = _image_beat_item(anchor="她侧身站着，像在等谁。")
    item.framing = "近景"
    item.video_beats[1]["framing"] = "特写"
    assert shot_plan.image_beat_framing(item) == "特写"


def test_image_beat_framing_applies_when_anchor_has_no_size_word():
    """锚点整镜没有景别词（只有姿态）⇒ 照常采用该拍景别。"""
    item = _image_beat_item(anchor="她侧身站着，像在等谁。")
    item.framing = "侧身偏头"
    item.video_beats[1]["framing"] = "胸特写"
    assert shot_plan.image_beat_framing(item) == "胸特写"


def test_image_beat_note_prefers_effective_framing():
    """note 以生效值为准：调用方传空则回落 beat 自身的 framing（向后兼容）。"""
    beat = {"framing": "中景，两人交叠姿势"}
    assert "景别 中景，两人交叠姿势" in shot_plan.image_beat_note(beat, 3)
    assert "景别 特写" in shot_plan.image_beat_note(beat, 3, framing="特写")


def test_merge_beats_to_limit_keeps_all_text():
    """第 131b 刀：超 4 段**等比合并**，不再丢尾部（堕落全文覆盖实测丢过 12 段画面）。"""
    beats = [
        {"duration_s": 2, "framing": "远景", "description": "门口空着", "cut": False},
        {"duration_s": 2, "description": "她推门进来", "cut": True},
        {"duration_s": 2, "description": "她走到台前", "cut": False},
        {"duration_s": 2, "description": "她抬起手", "cut": True, "viewpoint": "pov"},
        {"duration_s": 2, "description": "她把戒指放在台上", "cut": False},
        {"duration_s": 2, "description": "她退后一步", "cut": True},
    ]
    merged = shot_plan.scene_illustration.merge_beats_to_limit(beats, 4)

    assert len(merged) == 4
    text = "；".join(str(beat.get("description") or "") for beat in merged)
    for needle in ("门口空着", "她推门进来", "她走到台前", "她抬起手",
                   "她把戒指放在台上", "她退后一步"):
        assert needle in text, f"合并丢了内容：{needle}"
    assert sum(int(beat.get("duration_s") or 0) for beat in merged) == 12
    assert any(beat.get("viewpoint") == "pov" for beat in merged)


def test_merge_beats_to_limit_is_noop_at_or_below_limit():
    beats = [{"duration_s": 2, "description": f"第{i}段"} for i in range(4)]
    merged = shot_plan.scene_illustration.merge_beats_to_limit(beats, 4)
    assert merged == beats


def test_fit_video_beats_five_segments_keep_tail():
    """`fit_video_beats` 对 5 段输入：末段内容必须还在（改前直接 break 丢弃）。"""
    fitted = shot_plan.fit_video_beats([
        {"duration_s": 2, "description": "一"},
        {"duration_s": 2, "description": "二"},
        {"duration_s": 2, "description": "三"},
        {"duration_s": 2, "description": "四"},
        {"duration_s": 2, "description": "五（原本被丢）"},
    ])
    assert len(fitted) <= 4
    joined = "；".join(beat["description"] for beat in fitted)
    assert "五（原本被丢）" in joined
    assert sum(beat["duration_s"] for beat in fitted) == 10


def test_同一锚点不因_locale_差异切场():
    """同一句锚点（正文偏移相同）不可能换场：判据给同一句两次、locale 各猜一个时，
    必须留在同一 scene_key，否则「一图多拍」被拆成两支视频（2026-11-20 堕落实测）。"""
    text = "她侧过头含住。\n\n我抓住牵引绳往上提。"
    anchors = [
        {"anchor": "她侧过头含住。", "shot_type": "cut", "locale": "畜栏",
         "composition": "特写", "video_beats": [{"duration_s": 3, "description": "特写画面"}]},
        {"anchor": "她侧过头含住。", "shot_type": "cut", "locale": "室内",
         "composition": "中近景", "video_beats": [{"duration_s": 3, "description": "中近景画面"}]},
    ]
    items = shot_plan.assign_scene_anchors(anchors, text)
    assert len({str(item.get("scene_key")) for item in items}) == 1


def test_合并超四拍时保留全部文本():
    """`_merge_anchor_into` 超 4 拍走合并，不截断（此前 `beats[:4]` 会丢尾部）。"""
    previous = {
        "video_beats": [
            {"duration_s": 2, "description": "主1"},
            {"duration_s": 2, "description": "主2"},
        ],
        "subjects": [], "paragraphs": [1], "score": 10,
    }
    current = {
        "video_beats": [
            {"duration_s": 2, "description": f"近{i}"} for i in range(1, 5)
        ],
        "subjects": [], "paragraphs": [2], "score": 5, "original_index": 9,
    }

    shot_plan._merge_anchor_into(previous, current)

    assert len(previous["video_beats"]) == 4
    joined = "；".join(str(beat["description"]) for beat in previous["video_beats"])
    for needle in ("主1", "主2", "近1", "近2", "近3", "近4"):
        assert needle in joined, f"合并丢了内容：{needle}"
    assert previous["paragraphs"] == [1, 2]


def test_fit_video_beats_merges_identical_adjacent_beats():
    """同一格被写两条（画面+动作都同）⇒ 不新增一拍，时长并入上一拍。"""
    fitted = shot_plan.fit_video_beats([
        {"duration_s": 3, "description": "甲", "subject_motion": "站"},
        {"duration_s": 3, "description": "乙", "subject_motion": "腰弓起"},
        {"duration_s": 3, "description": "乙", "subject_motion": "腰弓起"},
        {"duration_s": 3, "description": "丙", "subject_motion": "垂头"},
    ])
    assert len(fitted) == 3
    assert [beat["description"] for beat in fitted] == ["甲", "乙", "丙"]
    assert fitted[1]["duration_s"] == 6


def test_merge_beats_to_limit_keeps_first_framing():
    """景别/机位在一拍内部不换：合并取组内首个非空，不拼成「特写；中近景」。"""
    merged = shot_plan.scene_illustration.merge_beats_to_limit([
        {"duration_s": 2, "framing": "特写", "camera_position": "平视", "description": "一"},
        {"duration_s": 2, "framing": "中近景", "camera_position": "俯视", "description": "二"},
        {"duration_s": 2, "description": "三"},
    ], 2)
    assert merged[0]["framing"] == "特写"
    assert merged[0]["camera_position"] == "平视"
    assert "；" not in merged[0]["framing"]
    assert "一" in merged[0]["description"] and "二" in merged[0]["description"]


def test_merge_fragmented_anchors_refuses_new_subject():
    """引入新主体（蛮啾/旁人）不许并：一张图锁在第一格，后面几拍会画别的人。"""
    base = {
        "shot_type": "cut", "scene_key": "scene-0", "composition": "中景",
        "video_beats": [{"duration_s": 3, "description": "主画面"}],
    }
    anchors = [
        {**base, "anchor": "她站在台前。", "subjects": ["腓特烈"]},
        {**base, "anchor": "蛮啾跳上桌子。", "subjects": ["蛮啾"]},
    ]
    merged = shot_plan.merge_fragmented_anchors(anchors, max_seconds=15)
    assert len(merged) == 2, "引入新主体必须保持两镜"

    ok = [
        {**base, "anchor": "她站在台前。", "subjects": ["腓特烈"]},
        {**base, "anchor": "她的胸口起伏。", "subjects": ["腓特烈"], "composition": "胸口特写"},
    ]
    assert len(shot_plan.merge_fragmented_anchors(ok, max_seconds=15)) == 1


def test_carry_entities_collects_people_and_props():
    """承载实体＝人物 + 道具/服装（扫 ``anchor``/framing/subject_motion/beats 的中文文本）。"""
    anchor = {
        "anchor": "她把项圈扣好，手指按在锁扣上。",
        "framing": "中近景", "subjects": ["腓特烈"],
        "image_facts": ["a leather collar around her neck"],
    }
    got = shot_plan.carry_entities(anchor)
    assert "腓特烈" in got
    assert "项圈" in got
    # 英文 image_facts 与中文词表不同空间：不单独进集合（只参与文本扫描）。
    assert "collar" not in got


def test_can_carry_rejects_new_prop_and_allows_same_entities():
    """后续拍出现这张图里没有的道具 ⇒ 承载不了；实体全在 ⇒ 能承载（动作可以不同）。"""
    previous = {
        "anchor": "她站在台前，婚纱的裙撑撑得很开。",
        "subjects": ["腓特烈"],
        "image_facts": ["the wedding gown bunched up"],
    }
    same = {"anchor": "她低头看自己的裙摆。", "subjects": ["腓特烈"]}
    new_prop = {"anchor": "我拿起项圈绕到她颈后。", "subjects": ["腓特烈"]}
    new_actor = {"anchor": "蛮啾跳上桌子。", "subjects": ["蛮啾"]}

    assert shot_plan.can_carry(previous, same) is True
    assert shot_plan.can_carry(previous, new_prop) is False
    assert shot_plan.can_carry(previous, new_actor) is False


def test_merge_fragmented_anchors_uses_carry_capacity():
    """承载度作为合并依据：同实体（不同动作）可并；引入项圈/蛮啾必须独立成镜。"""
    base = {
        "shot_type": "cut", "scene_key": "scene-0", "composition": "中景",
        "video_beats": [{"duration_s": 3, "description": "主画面"}],
    }
    anchors = [
        {**base, "anchor": "她站在台前，婚纱的裙撑撑得很开。", "subjects": ["腓特烈"],
         "image_facts": ["the wedding gown bunched up"]},
        {**base, "anchor": "她低头看自己的裙摆。", "subjects": ["腓特烈"]},
        {**base, "anchor": "我拿起项圈绕到她颈后。", "subjects": ["腓特烈"]},
    ]
    merged = shot_plan.merge_fragmented_anchors(anchors, max_seconds=15)
    assert len(merged) == 2, "第二条能承载、第三条引入项圈必须断开"
    assert merged[0]["merged_from"]


# ── 第 167 刀（C）：锚点三级定位 ─────────────────────────────────────────

def test_C三级定位_精确命中偏移与旧实现逐字节一致():
    text = "她站在门口。\n\n她走到沙发前坐下。"
    for anchor in ("她站在门口。", "她走到沙发前坐下。", text):
        location = shot_plan.locate_shot_anchor(text, anchor)
        assert location["tier"] == "exact"
        assert location["offset"] == scene_illustration.illustration_anchor_offset(text, anchor)
        assert location["similarity"] == 1.0


def test_C三级定位_差两字走模糊且不丢():
    paragraph = ("旧仓库的木门被拆掉了一半，剩下的门框上缠着白纱，海风从缺口灌进来，"
                 "把纱吹得鼓成一团又一团。")
    text = f"{paragraph}\n\n她走进来。"
    near = paragraph.replace("鼓成", "")

    location = shot_plan.locate_shot_anchor(text, near)

    exact = scene_illustration.illustration_anchor_offset(text, paragraph)

    assert location["tier"] == "fuzzy"
    assert location["offset"] is not None
    assert abs(location["offset"] - exact) <= 8, "模糊命中应落在被复制段落附近"
    assert location["similarity"] >= shot_plan.ANCHOR_FUZZY_MIN_RATIO


def test_C三级定位_完全不存在丢槽且不回退高潮段():
    text = "仓库很安静。\n\n她浑身痉挛，高潮喷出，奶水溅了一地。\n\n事后她靠在他肩上。"
    # 旧入口会回退到高潮段；分镜口必须失败关闭。
    assert scene_illustration.illustration_anchor_offset(text, "虚构锚点") is not None

    location = shot_plan.locate_shot_anchor(text, "虚构锚点")

    assert location["tier"] == "missing"
    assert location["offset"] is None


def test_C丢槽_assign_scene_anchors报警且移除():
    text = "她站在门口。\n\n她走到沙发前坐下。"
    items = [
        {"anchor": "她站在门口。", "shot_type": "cut"},
        {"anchor": "正文完全没有这句幻觉锚点。", "shot_type": "cut"},
    ]
    warnings: list[str] = []

    kept = shot_plan.assign_scene_anchors(items, text, warnings=warnings)

    assert [item["anchor"] for item in kept] == ["她站在门口。"]
    assert any("定位失败" in warning for warning in warnings)


def test_C幽灵重复_近似establish同位去重():
    first = "旧仓库的木门被拆掉了一半，剩下的门框上缠着白纱，海风灌进来。"
    text = f"{first}\n\n她走进来。"
    items = [
        {"anchor": first, "shot_type": "establish"},
        {"anchor": "她走进来。", "shot_type": "cut"},
        {"anchor": first.replace("白纱", "白布"), "shot_type": "establish"},
    ]
    warnings: list[str] = []

    kept = shot_plan.assign_scene_anchors(items, text, warnings=warnings)

    assert len(kept) == 2
    assert any("去重" in warning for warning in warnings)
    assert len({item["scene_key"] for item in kept}) == 1


def test_C派发口_分镜锚点同样三级定位且写标记():
    from app.services import agency_illustration_actors

    text = "她站在门口。\n\n她走到沙发前坐下。"
    exact = {"anchor": "她站在门口。", "video_mode": "shots"}
    expected = scene_illustration.snap_offset_to_paragraph_end(
        text, scene_illustration.illustration_anchor_offset(text, "她站在门口。"))
    assert agency_illustration_actors._illustration_anchor_offset(text, exact) == expected

    fuzzy = {"anchor": "她站在门内。", "video_mode": "shots"}
    offset = agency_illustration_actors._illustration_anchor_offset(text, fuzzy)
    assert offset is not None
    assert fuzzy["anchor_relocated"] is True
    assert fuzzy["anchor_similarity"] >= shot_plan.ANCHOR_FUZZY_MIN_RATIO

    missing = {"anchor": "正文没有的幻觉句。", "video_mode": "shots"}
    assert agency_illustration_actors._illustration_anchor_offset(text, missing) is None
    assert missing["anchor_missing"] is True


# ── T171（2026-11-24）：帧级取材窗口进数据层 ──────────────────────────────

def test_T171_取材窗口把环境句与人物句分开且换序结论不变():
    """T171 验收：环境锚点 ⇒ 入画块只有环境；人物句只作补充（顺序无关）。

    T177 起窗口拆成三块（入画 / 锚点之前 / 锚点之后）：锚点**之前**的动作与锚点**之后**
    的同段补充不再混成一个字符串——前者严格禁止入画，后者只允许补静态可见内容。
    这里按「换序」两种排法验证：无论人物句在前还是在后，它都**不在入画块里**。
    """
    env = "仓库的铁皮门半开着，地上是一层薄霜。"
    person = "她把剑搁在门后，转身走进来。"
    for narrative in (env + person, person + env):
        in_frame, before, after = shot_plan.frame_scope_blocks(narrative, env)
        assert in_frame == env
        rest = before + after
        assert person.rstrip("。") in rest and env not in rest
        note = shot_plan.frame_scope_note(narrative, env)
        assert note.startswith("【本帧入画（只画这一块）】" + env)
        # 人物句出现在哪一块取决于它相对锚点的位置，两块标题都必须表达「不得画动作」。
        assert ("【锚点之后的同段补充（" in note) or ("【锚点之前（" in note)
        assert "不得画进本帧" in note or "不得写入其中的动作过程" in note


def test_T171_只有纯环境锚点的establish才清空人物():
    """不变量：establish + 无人物信号 ⇒ 清人；锚点点名角色 ⇒ 保留（2026-11-11 定案）。"""
    assert shot_plan.environment_only_establish("establish", "仓库的铁皮门半开着，地上有一层薄霜。")
    assert not shot_plan.environment_only_establish("establish", "她把剑搁在门后。")
    # 非 establish 不受本不变量约束
    assert not shot_plan.environment_only_establish("cut", "仓库的铁皮门半开着。")


def test_T171_图片窗口与视频节拍窗口同源同界():
    """图片锁在第 2 拍 ⇒ 窗口＝该拍偏移量；图片秒数被挪出该拍 ⇒ 自检报错。"""
    beats = [
        {"framing": "远景", "duration_s": 2, "description": "门被推开"},
        {"framing": "中景", "duration_s": 3, "description": "她走进来"},
        {"framing": "近景", "duration_s": 2, "description": "她抬头"},
    ]
    item = shot_plan.ShotPlanItem(
        shot_index=0, shot_type="cut", start_anchor="她走进来，抬头看向窗边。",
        end_anchor="", transition_desc="", duration_s=7, video_mode="shot_cut",
        image_key="i0", end_image_key="", image_time_s=0, image_timing="at",
        video_beats=beats,
    )
    # 秒数是 `resolve_image_position` 的产物（生产同口径），手写会与选拍结果不一致。
    item.image_time_s, item.image_timing = shot_plan.resolve_image_position(item)
    scope = shot_plan.frame_scope_for_item(item)
    assert scope["source"] == "beat"
    # 窗口必须与 `image_beat`（图片那一拍）同一拍：偏移量由 `_beat_seconds` 累加
    beat = shot_plan.image_beat(item)
    assert beats.index(beat) == scope["beat_index"]
    start = sum(b["duration_s"] for b in beats[:scope["beat_index"]])
    assert (scope["beat_start_s"], scope["beat_end_s"]) == (
        start, start + beats[scope["beat_index"]]["duration_s"])
    assert shot_plan.frame_scope_alignment_errors(item, scope) == []

    moved = shot_plan.ShotPlanItem(
        shot_index=0, shot_type="cut", start_anchor=item.start_anchor, end_anchor="",
        transition_desc="", duration_s=7, video_mode="shot_cut", image_key="i0",
        end_image_key="", image_time_s=1, image_timing="at", video_beats=beats,
    )
    errors = shot_plan.frame_scope_alignment_errors(moved, scope)
    assert any("不在本拍窗口" in error for error in errors), errors


def test_T171_move镜窗口等于整镜():
    item = shot_plan.ShotPlanItem(
        shot_index=1, shot_type="move", start_anchor="她推门进来。", end_anchor="她坐下。",
        transition_desc="跟随前移", duration_s=5, video_mode="shot_move",
        image_key="i1", end_image_key="i2", image_time_s=0,
    )
    scope = shot_plan.frame_scope_for_item(item)
    assert scope["source"] == "anchor"
    assert (scope["beat_start_s"], scope["beat_end_s"]) == (0, 5)

# ── T174-1：节拍落点观测（只观测，不改产物）────────────────────────────────

_BEAT_SCOPE_TEXT = (
    "仓库西侧那扇铁门半开着一道缝，风从缝里挤进来。"
    "她扶着长椅靠背慢慢站起来，裙摆扫过地板。"
    "他伸手把茶杯放到桌上，杯底磕出一声轻响。"
)
_BEAT_SCOPE_START = _BEAT_SCOPE_TEXT.find("她扶着长椅")
_BEAT_SCOPE_END = _BEAT_SCOPE_TEXT.find("他伸手把茶杯")


def _scope_item(beats: list[dict]):
    return shot_plan.ShotPlanItem(
        shot_index=1, shot_type="cut", start_anchor="她扶着长椅靠背慢慢站起来",
        end_anchor="", transition_desc="", duration_s=8, video_mode="shot_cut",
        image_key="i1", end_image_key="",
        start_offset=_BEAT_SCOPE_START, end_offset=_BEAT_SCOPE_END,
        video_beats=beats,
    )


def test_T174_节拍落点_本镜区间内的拍判为inside():
    item = _scope_item([{
        "description": "她扶着长椅靠背慢慢站起来；裙摆扫过地板",
        "subject_motion": "",
    }])
    report = shot_plan.beat_scope_report(_BEAT_SCOPE_TEXT, item)
    assert report[0]["verdict"] == "inside", report
    assert report[0]["hits"] >= 2


def test_T174_节拍落点_全在锚点之前判为before_anchor():
    """D1 的核心场景：第 0 拍演的是**上一镜**的内容（全落在本镜区间之前）。"""
    item = _scope_item([{
        "description": "仓库西侧那扇铁门半开着一道缝；风从缝里挤进来",
        "subject_motion": "",
    }])
    report = shot_plan.beat_scope_report(_BEAT_SCOPE_TEXT, item)
    assert report[0]["verdict"] == "before_anchor", report


def test_T174_节拍落点_命中不足时判unknown而不是硬猜():
    """宁缺勿猜：改写文本常常一个片段都定位不到，此时必须 unknown。"""
    item = _scope_item([{
        "description": "完全无法在正文里定位的改写描述；另一句同样定位不到",
        "subject_motion": "",
    }])
    report = shot_plan.beat_scope_report(_BEAT_SCOPE_TEXT, item)
    assert report[0]["verdict"] == "unknown", report
    assert report[0]["hits"] == 0


def test_T174_节拍落点_不改产物只产观测():
    """报告只有观测字段，不含任何「应删除哪拍」之类指令。"""
    item = _scope_item([{"description": "她扶着长椅靠背慢慢站起来；裙摆扫过地板"}])
    before = [dict(beat) for beat in item.video_beats]
    report = shot_plan.beat_scope_report(_BEAT_SCOPE_TEXT, item)
    assert item.video_beats == before, "观测不得修改 item"
    assert set(report[0]) == {"beat_index", "hits", "segments", "offset", "verdict"}

# ── T177：判据中性指代归一（单角色还原，多角色不猜）──────────────────────────

def test_T177_单角色时把中性指代还原成本名():
    """判据在正文不再出现真名的段落里会写 `the primary adult character`。

    不还原 ⇒ 下游查条目/绑底图全部落空 ⇒ 外貌卡整段消失 ⇒ LLM 自编外貌
    （真机实测：写成「黑发、纤细」，而角色是暗黄长发、近两米）。
    """
    warnings: list[str] = []
    out = shot_plan.normalize_anchor_subjects(
        [
            {"original_index": 0, "subjects": ["甲"]},
            {"original_index": 1, "subjects": ["the primary adult character"]},
            {"original_index": 2, "subjects": ["The primary adult character"]},  # 大小写两种都要认
            {"original_index": 3, "subjects": []},
        ],
        ["甲"], warnings=warnings,
    )
    assert out[0]["subjects"] == ["甲"], "本名必须原样保留"
    assert out[1]["subjects"] == ["甲"], "小写标签未还原"
    assert out[2]["subjects"] == ["甲"], "首字母大写标签未还原"
    assert out[3]["subjects"] == [], "空 subjects（真空镜）不得被填人"
    assert any("已还原" in w for w in warnings), warnings


def test_T177_多角色时不做映射且告警():
    """序数（primary/second）是否等于角色表顺序无法判定。

    猜错会把 A 的外貌安到 B 身上——那比「缺一张外貌卡」更坏，所以宁可不映射。
    """
    warnings: list[str] = []
    anchors = [{"original_index": 0, "subjects": ["the primary adult character"]}]
    out = shot_plan.normalize_anchor_subjects(anchors, ["甲", "乙"], warnings=warnings)

    assert out[0]["subjects"] == ["the primary adult character"], "多角色不得猜映射"
    assert any("不做映射" in w for w in warnings), warnings


def test_T177_无候选角色时不做映射():
    warnings: list[str] = []
    anchors = [{"original_index": 0, "subjects": ["the primary adult character"]}]
    out = shot_plan.normalize_anchor_subjects(anchors, [], warnings=warnings)
    assert out[0]["subjects"] == ["the primary adult character"]
    assert any("不做映射" in w for w in warnings), warnings


def test_T177_不动判据自造的画面主体():
    """归一化只认**完全等于**中性指代的条目，别的一律不动（不扩大改动面）。"""
    out = shot_plan.normalize_anchor_subjects(
        [{"original_index": 0, "subjects": ["甲", "某个群演名", "蛮啾"]}],
        ["甲"],
    )
    assert out[0]["subjects"] == ["甲", "某个群演名", "蛮啾"]


def test_T177_build_shot_plan_入口已接线():
    """唯一入口：`build_shot_plan` 必须在 `prepare_storyboard_anchors` 之前归一。"""
    text = "甲站在门口。她转过身来。"
    anchors = [
        {"anchor": "甲站在门口", "shot_type": "cut", "original_index": 0,
         "subjects": ["甲"], "score": 80, "duration_s": 3},
        {"anchor": "她转过身来", "shot_type": "cut", "original_index": 1,
         "subjects": ["the primary adult character"], "score": 80, "duration_s": 3},
    ]
    plan = shot_plan.build_shot_plan(
        [dict(a) for a in anchors], text, main_actors=["甲"],
    )
    assert any("已还原" in w for w in plan.warnings), plan.warnings

