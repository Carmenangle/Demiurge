from app.services import scene_wardrobe


def test_scene_wardrobe_uses_prose_attribution_and_skips_mentioned_clothes():
    opening = "林岚身着蓝外套。陈雨穿着灰衬衫。"
    dialogue = "林岚说：「我已经换上红礼服。」"
    prop = "林岚把黑西装放在桌上。陈雨还没换上白衬衫。"
    change = "陈雨换成了一件青色道袍。"
    following = "林岚跟着陈雨走进大厅。"
    out_of_scope = "林岚穿上紫色风衣。"
    beats = [
        {"source": opening}, {"source": dialogue},
        {"source": prop, "video_action": out_of_scope}, {"source": change}, {"source": following},
    ]
    clip = scene_wardrobe.Clip("scene", opening + dialogue + prop + change + following, ["林岚", "陈雨"], beats)
    inventories = scene_wardrobe.plan([clip], narrator="林岚")
    assert inventories["scene"] == {"林岚": ["蓝外套"], "陈雨": ["灰衬衫", "青色道袍"]}
    refs = {entry["name"]: entry["uses"] for entry in beats[3]["wardrobe_refs"]}
    assert [use["outfit"] for use in refs["陈雨"]] == ["灰衬衫", "青色道袍"]
    assert "林岚" not in refs
    assert beats[4]["wardrobe_refs"][0]["uses"] == [{"outfit": "蓝外套", "phase": "start"}]


def test_scene_wardrobe_accepts_literal_judge_evidence_for_outside_vocabulary():
    prose = "林岚身着青纹织羽纗。"
    beat = {"source": prose, "wardrobe": [
        {"actor": "林岚", "outfit": "青纹织羽纗", "evidence": prose},
        {"actor": "陈雨", "outfit": "青纹织羽纗", "evidence": prose},
        {"actor": "林岚", "outfit": "金铠甲", "evidence": "林岚穿着金铠甲。"},
    ]}
    clip = scene_wardrobe.Clip("scene", prose, ["林岚", "陈雨"], [beat])
    assert scene_wardrobe.plan([clip], narrator="") == {"scene": {"林岚": ["青纹织羽纗"]}}


def test_scene_wardrobe_started_in_a_different_room_and_already_changed_at_cut():
    start = "林岚穿着白色礼服。"
    new_room = "林岚走进衣帽间。"
    already_changed = "林岚已经换上黑色礼服。"
    beats = [{"source": new_room}, {"source": already_changed, "cut": True}]
    clips = [
        scene_wardrobe.Clip("first", start, ["林岚"], [{"source": start}]),
        scene_wardrobe.Clip("second", new_room + already_changed, ["林岚"], beats),
    ]
    assert scene_wardrobe.plan(clips, narrator="")["second"]["林岚"] == ["白色礼服", "黑色礼服"]
    assert beats[1]["wardrobe_refs"][0]["uses"] == [{"outfit": "黑色礼服", "phase": "start"}]
