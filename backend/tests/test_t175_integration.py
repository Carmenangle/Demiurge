"""T175：单图参考、POV 元语言与节拍出处回归。"""
import json
import re
from pathlib import Path
from types import SimpleNamespace

from app.services import character_reference, character_state_card, image_prompt_profiles as profiles
from app.services import scene_illustration, scene_reference, shot_plan, shot_references
from app.services.image_prompt_profiles import _base


def test_t175_pov_meta_language_rewritten_with_readability_guard():
    scene = {"viewpoint": "first_person"}
    repaired = profiles.pov_finalize("She leans back toward the camera.", scene)
    assert repaired == "First-person view. She leans back toward me."
    assert not profiles.pov_violations("natural_language", repaired, scene)
    assert profiles.pov_finalize("First-person view from behind at her back.", scene) == (
        "First-person view from behind at her back."
    )
    assert profiles.pov_finalize("The camera looks at her back.", scene) == (
        "First-person view. I look at her back."
    )
    two_lines = "masterpiece, first person view, solo female\nThe camera looks at her back."
    assert profiles.pov_finalize(two_lines, scene).splitlines()[1] == "I look at her back."


def test_t175_pov_meta_language_json_values_only():
    payload = {
        "summary": {"caption": "She leans back toward the camera."},
        "items": [{"caption": "The camera moves slowly toward her."}],
        "the camera": "keep this key",
    }
    repaired = json.loads(profiles.pov_finalize(json.dumps(payload), {"viewpoint": "first_person"}))
    assert repaired["summary"]["caption"] == "She leans back toward me."
    assert repaired["items"][0]["caption"] == "I move slowly toward her."
    assert repaired["the camera"] == "keep this key"


def test_t175_pov_meta_language_unreadable_restores_and_logs(monkeypatch, caplog):
    monkeypatch.setattr(_base, "replacement_readability_errors", lambda *_: ["forced unreadable"])
    original = "She leans back toward the camera."
    assert _base._pov_meta_repair(original, {"viewpoint": "first_person"}) == original
    assert "pov_meta_repair_restored" in caplog.text


def test_t175_beat_source_exact_window_and_legacy_compatibility():
    text = "她在门口站定。\n\n她走到沙发前坐下。\n\n她放下茶杯。"
    anchors = [
        {"anchor": "她在门口站定。", "shot_type": "cut", "original_index": 0,
         "video_beats": [{"duration_s": 3, "description": "站定", "source": "她在门口站定"}]},
        {"anchor": "她走到沙发前坐下。", "shot_type": "cut", "original_index": 1,
         "video_beats": [{"duration_s": 3, "description": "坐下", "source": "她放下茶杯"}]},
        {"anchor": "她放下茶杯。", "shot_type": "cut", "original_index": 2,
         "video_beats": [{"duration_s": 3, "description": "legacy"}]},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, total_s=9)
    scope = shot_plan.beat_source_report(text, plan.items[0])
    assert scope[0]["verdict"] == "inside"
    scope = shot_plan.beat_source_report(text, plan.items[1])
    assert scope[0]["verdict"] == "out_of_scope"
    assert any("出处" in warning for warning in plan.warnings)
    assert shot_plan.beat_source_report(text, plan.items[2])[0]["verdict"] == "unknown"
    assert "source" not in plan.items[2].video_beats[0]


def test_t175_merged_beats_keep_individual_sources():
    beats = [{"duration_s": 2, "description": str(i), "source": f"原文{i}"} for i in range(5)]
    merged = scene_illustration.merge_beats_to_limit(beats, 4)
    assert all("sources" in beat for beat in merged)
    assert sorted(source for beat in merged for source in beat["sources"]) == [
        f"原文{i}" for i in range(5)
    ]
    normalized = scene_illustration._normalize_video_beats(beats)
    assert sorted(source for beat in normalized for source in scene_illustration.beat_sources(beat)) == [
        f"原文{i}" for i in range(5)
    ]


def test_t175_beat_sources_preserve_verbatim_text_without_strip_or_truncate():
    source = "  她在门口站定。\n她走到沙发前坐下，随后放下手中的茶杯，又抬头看向窗边。窗外有人经过。"
    beats = [{"duration_s": 2, "description": "站定", "source": source}]

    fitted = shot_plan.fit_video_beats(beats)
    normalized = scene_illustration._normalize_video_beats(beats)

    assert fitted[0]["source"] == source
    assert normalized[0]["source"] == source
    report = shot_plan.beat_source_report(source, SimpleNamespace(
        start_offset=0, scope_end_offset=len(source), start_anchor="", video_beats=fitted,
    ))
    assert report[0]["verdict"] == "inside"
    assert report[0]["sources"][0]["offset"] == 0
    assert report[0]["sources"][0]["too_long"] is True


def test_t175_beat_sources_survive_all_merge_and_dedup_paths():
    beats = [
        {"duration_s": 2, "description": "同一动作", "subject_motion": "转身",
         "source": "  原句甲。\n"},
        {"duration_s": 2, "description": "过渡", "sources": ["过渡原句。"]},
        {"duration_s": 2, "description": "同一动作", "subject_motion": "转身",
         "sources": ["原句乙。"]},
    ]
    fitted = shot_plan.fit_video_beats(beats)
    assert len(fitted) == 2
    assert fitted[0]["sources"] == ["  原句甲。\n", "原句乙。"]

    previous = {"video_beats": [beats[0]]}
    shot_plan._merge_anchor_into(previous, {"video_beats": [beats[2]]})
    assert previous["video_beats"][0]["sources"] == ["  原句甲。\n", "原句乙。"]

    many = [
        {"duration_s": 2, "description": str(index), "sources": [f"原句{index}。"]}
        for index in range(5)
    ]
    merged = scene_illustration.merge_beats_to_limit(many, 4)
    assert sorted(source for beat in merged for source in scene_illustration.beat_sources(beat)) == [
        f"原句{index}。" for index in range(5)
    ]
    normalized = scene_illustration._normalize_video_beats(many)
    assert sorted(source for beat in normalized for source in scene_illustration.beat_sources(beat)) == [
        f"原句{index}。" for index in range(5)
    ]


def test_t175_beat_source_prefers_inside_occurrence_and_rejects_missing():
    text = "她停下。\n\n她走到门口。\n\n她停下。"
    anchors = [
        {"anchor": "她走到门口。", "shot_type": "cut", "original_index": 0,
         "video_beats": [
             {"duration_s": 3, "description": "inside", "source": "她停下。"},
             {"duration_s": 3, "description": "missing", "source": "正文没有这句话"},
         ]},
    ]
    plan = shot_plan.build_shot_plan(anchors, text, total_s=3)
    item = next(item for item in plan.items if item.start_anchor == anchors[0]["anchor"])
    report = shot_plan.beat_source_report(text, item)
    assert report[0]["verdict"] == "inside"
    assert report[0]["sources"][0]["offset"] == text.rfind("她停下。")
    assert report[1]["verdict"] == "out_of_scope"
    assert any("未在本镜窗口命中" in warning for warning in plan.warnings)


def _reference_settings(tmp_path, *, with_character=False):
    base_image = tmp_path / "base.png"
    base_image.write_bytes(b"base")
    preset = {
        "templateId": "scene-tpl",
        "imageTemplates": {"text2img": "scene-tpl", "img2img": "character-tpl"},
        "negativePrompt": "negative",
        "characterLoras": {"Alice": {"baseImage": str(base_image)}} if with_character else {},
    }
    state = {"settings": {
        "outputDir": str(tmp_path), "comfyuiUrl": "http://comfy.invalid",
        "mediaInsert": {"repo-1": preset},
    }}
    return preset, state, base_image


def test_t175_reference_preparation_reuses_scene_cache(monkeypatch, tmp_path):
    _preset, state, _base_image = _reference_settings(tmp_path)
    monkeypatch.setattr(shot_references.repo_meta, "load_user_state", lambda: state)
    monkeypatch.setattr(shot_references.repo_meta, "engine_repo_dir", lambda root, repo: Path(root) / repo)
    monkeypatch.setattr(shot_references.template_store, "get_template", lambda _id: {"exposed": []})
    monkeypatch.setattr(scene_reference.scene_card, "build_scene_prompt", lambda card, **_kw: card["scene_key"])
    submitted: list[str] = []

    def submit(template_id, _values, **_kwargs):
        submitted.append(template_id)
        return {"prompt_id": "pid"}

    monkeypatch.setattr(scene_reference.workflow_submission, "submit_template", submit)
    monkeypatch.setattr(scene_reference.comfyui_client, "fetch_result", lambda *_args: {
        "status": "completed", "images": [{"filename": "scene.png"}],
    })
    monkeypatch.setattr(scene_reference.comfyui_client, "fetch_view_to_file",
                        lambda _url, _name, dest, **_kw: Path(dest).write_bytes(b"png"))
    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(shot_references.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    cards = {f"scene-{index}": {"scene_key": f"scene-{index}", "actors_present": []}
             for index in range(2)}
    plan = SimpleNamespace(scene_cards=cards)

    first = shot_references.prepare_shot_references({}, "repo-1", plan)
    second = shot_references.prepare_shot_references({}, "repo-1", plan)

    assert [first[0][key]["status"] for key in cards] == ["generated", "generated"]
    assert [second[0][key]["status"] for key in cards] == ["skipped", "skipped"]
    assert submitted == ["scene-tpl", "scene-tpl"]
    assert all("card" not in result for result in first[0].values())
    assert [event for event, _kw in emitted].count("illustration.scene_refs") == 4


def test_scene_link_reuses_rooms_across_turns_with_changed_order_and_details(monkeypatch, tmp_path):
    _preset, state, _base_image = _reference_settings(tmp_path)
    monkeypatch.setattr(shot_references.repo_meta, "load_user_state", lambda: state)
    monkeypatch.setattr(shot_references.repo_meta, "engine_repo_dir", lambda root, repo: Path(root) / repo)
    monkeypatch.setattr(shot_references.template_store, "get_template", lambda _id: {"exposed": []})
    submitted = []

    def submit(_template_id, _values, *, prompt, **_kwargs):
        submitted.append(prompt)
        return {"prompt_id": str(len(submitted))}

    monkeypatch.setattr(scene_reference.workflow_submission, "submit_template", submit)
    monkeypatch.setattr(scene_reference.comfyui_client, "fetch_result", lambda _url, prompt_id: {
        "status": "completed", "images": [{"filename": f"room-{prompt_id}.png"}],
    })
    monkeypatch.setattr(scene_reference.comfyui_client, "fetch_view_to_file",
                        lambda _url, name, dest, **_kw: Path(dest).write_bytes(name.encode()))

    def prepare(turn, *anchors):
        text = "\n\n".join(anchor for anchor, _locale in anchors)
        plan = shot_plan.build_shot_plan([
            {"anchor": anchor, "locale": locale, "shot_type": "establish"}
            for anchor, locale in anchors
        ], text, sequence_id=f"turn-{turn}", continuity_locale="")
        rooms, _characters, warnings = shot_references.prepare_shot_references({}, "repo-1", plan)
        assert not warnings
        return plan, rooms

    first, first_rooms = prepare(1,
        ("林家的卧室里，床头柜靠着窗。", "林家的卧室"),
        ("林家的淋浴间里，玻璃隔断在右侧。", "林家的淋浴间"),
        ("林家的厨房里，炉灶在左边。", "林家的厨房"),
    )
    second, second_rooms = prepare(2,
        ("林家的厨房里，吊灯亮了起来。", "林家厨房"),
        ("林家的卧室里，窗帘拉开了。", "林家卧室"),
        ("周家的卧室里，木门开着。", "周家的卧室"),
    )

    assert len(first.scene_cards) == len(second.scene_cards) == 3
    assert len(submitted) == 4
    assert "glass partition" in submitted[1] and not re.search(r"\bbed\b", submitted[1])
    assert "stove" in submitted[2] and "shower enclosure" not in submitted[2]
    first_paths = [first_rooms[item.scene_key]["image_path"] for item in first.items]
    second_paths = [second_rooms[item.scene_key]["image_path"] for item in second.items]
    assert second_paths[:2] == [first_paths[2], first_paths[0]]
    assert second_paths[2] not in first_paths
    assert Path(first_paths[0]).read_bytes() == b"room-1.png"


def test_scene_link_separates_room_closeup_even_with_broad_locale():
    bedroom = "林家的卧室里，床头柜靠着窗。"
    bathroom = "她走进淋浴间，伸手碰了碰玻璃隔断。"
    plan = shot_plan.build_shot_plan([
        {"anchor": bedroom, "locale": "林家住宅"},
        {"anchor": bathroom, "locale": "林家住宅", "framing": "特写"},
    ], "\n\n".join((bedroom, bathroom)), max_shot_seconds=12, continuity_locale="")
    assert len(plan.items) == 2
    assert len(plan.scene_cards) == 2
    assert [card["space_type"] for card in plan.scene_cards.values()] == ["bedroom", "shower room"]
    assert "床头柜" not in list(plan.scene_cards.values())[1]["window"]


def test_scene_link_room_cards_keep_same_room_details_and_clip_same_paragraph_boundary():
    bedroom = "林家的卧室里，床头柜靠着窗。"
    bedroom_detail = "她把窗帘拉开。"
    transition = "她走进厨房，左侧是炉灶。"
    kitchen = "她把冰箱打开。"
    text = bedroom + bedroom_detail + transition + kitchen
    plan = shot_plan.build_shot_plan([
        {"anchor": bedroom, "locale": "林家住宅"},
        {"anchor": bedroom_detail, "locale": "室内", "shot_type": "move", "transition_desc": "跟拍"},
        {"anchor": kitchen},
    ], text, continuity_locale="")

    bedroom_card, kitchen_card = plan.scene_cards.values()
    assert bedroom_card["locale"] == "林家/卧室"
    assert "curtain" in {entry["item"] for entry in bedroom_card["architecture"]}
    assert [entry["item"] for entry in bedroom_card["fixed_props"]] == ["nightstand"]
    assert kitchen_card["locale"] == "林家/厨房"
    assert {entry["item"] for entry in kitchen_card["fixed_props"]} == {"stove", "refrigerator"}
    assert plan.items[1].shot_type == "cut"


def test_scene_link_window_includes_room_description_between_beats_and_excludes_the_next_room():
    opening = "林家的卧室里，林岚拉开帘子。"
    room_detail = "床尾一直摆着两只编藤箱，右墙挂着一面椭圆木镜。"
    ending = "林岚走到卧室门边。"
    kitchen_setup = "林家的厨房里，炉灶在左边。"
    kitchen_action = "林岚在水槽边放下杯子。"
    text = "\n\n".join([opening, room_detail, ending, kitchen_setup + kitchen_action])
    plan = shot_plan.build_shot_plan([
        {"anchor": opening, "clip_end": ending, "locale": "林家的卧室", "image_timing": "scene"},
        {"anchor": kitchen_action, "clip_end": kitchen_action, "locale": "林家的厨房", "image_timing": "scene"},
    ], text, continuity_locale="")
    bedroom, kitchen = list(plan.scene_cards.values())
    assert room_detail in bedroom["window"]
    assert kitchen_setup in kitchen["window"]
    assert "炉灶" not in bedroom["window"] and "编藤箱" not in kitchen["window"]


def test_scene_link_does_not_render_a_whole_residence_for_an_unspecified_room(tmp_path):
    anchor = "窗外的雨渐渐停了。"
    plan = shot_plan.build_shot_plan([{"anchor": anchor, "locale": "林家住宅"}], anchor,
                                     continuity_locale="")
    result = scene_reference.generate_scene_reference(
        plan.scene_cards["scene-0"], template_id="", url="", out_dir=tmp_path,
    )
    assert result.status == "failed"
    assert "缺少可独立取景的空间" in result.error
    assert not list(tmp_path.iterdir())


def test_t175_reference_only_reuses_cached_materials_without_production_template(monkeypatch, tmp_path):
    preset, state, base_image = _reference_settings(tmp_path, with_character=True)
    preset["templateId"] = ""
    preset["imageTemplates"] = {"text2img": "", "img2img": "", "reference": "reference-tpl"}
    monkeypatch.setattr(shot_references.repo_meta, "load_user_state", lambda: state)
    monkeypatch.setattr(shot_references.repo_meta, "engine_repo_dir", lambda root, repo: Path(root) / repo)
    monkeypatch.setattr(
        shot_references.template_store, "get_template",
        lambda template_id: {"exposed": [{"binding": "reference_image"}]}
        if template_id == "reference-tpl" else None,
    )
    monkeypatch.setattr(scene_reference.scene_card, "build_scene_prompt", lambda card, **_kw: "cached scene")
    card = {"scene_key": "scene-0", "actors_present": ["Alice"], "window": "她站在门口。"}
    scene_dest = tmp_path / "repo-1" / "scene_refs" / "scene-0.png"
    scene_dest.parent.mkdir(parents=True)
    scene_dest.write_bytes(b"scene")
    scene_dest.with_suffix(".json").write_text(json.dumps({"prompt": "cached scene"}), encoding="utf-8")

    state_card = {"name": "Alice", "scene_key": "scene-0", "identity": {"base_image": str(base_image)},
                  "wardrobe": ""}
    monkeypatch.setattr(character_state_card, "extract_state_card", lambda *a, **k: dict(state_card))
    monkeypatch.setattr(character_state_card, "state_hash", lambda _card: "state-hash")
    monkeypatch.setattr(character_state_card, "build_state_scene", lambda *a, **k: {})
    monkeypatch.setattr(profiles, "generate_result", lambda *a, **k: {"prompt": "cached character"})
    character_dest = tmp_path / "repo-1" / "character_refs" / "scene-0" / "Alice.png"
    character_dest.parent.mkdir(parents=True)
    character_dest.write_bytes(b"character")
    character_dest.with_suffix(".json").write_text(
        json.dumps({"prompt": "cached character", "state_hash": "state-hash"}), encoding="utf-8",
    )

    scenes, characters, warnings = shot_references.prepare_shot_references(
        {}, "repo-1", SimpleNamespace(scene_cards={"scene-0": card}),
    )

    assert shot_references.supports_img2img({}, "repo-1") is True
    assert scenes["scene-0"]["status"] == "skipped"
    assert characters["scene-0:Alice"]["status"] == "skipped"
    assert not warnings


def test_t175_reference_preparation_wardrobe_failure_is_not_disguised(monkeypatch, tmp_path):
    _preset, state, base_image = _reference_settings(tmp_path, with_character=True)
    monkeypatch.setattr(shot_references.repo_meta, "load_user_state", lambda: state)
    monkeypatch.setattr(shot_references.repo_meta, "engine_repo_dir", lambda root, repo: Path(root) / repo)
    monkeypatch.setattr(shot_references.template_store, "get_template", lambda _id: {
        "exposed": [{"binding": "base_image"}],
    })
    monkeypatch.setattr(scene_reference, "generate_scene_reference", lambda *a, **k: SimpleNamespace(
        to_dict=lambda: {"status": "skipped", "image_path": str(tmp_path / "scene.png")},
    ))
    card = {"name": "Alice", "scene_key": "scene-0", "identity": {"base_image": str(base_image)},
            "wardrobe": "white dress"}
    monkeypatch.setattr(character_state_card, "extract_state_card", lambda *a, **k: dict(card))
    monkeypatch.setattr(character_reference, "generate_wardrobe_image", lambda *a, **k: SimpleNamespace(
        image_path="", error="wardrobe failed", to_dict=lambda: {"status": "failed"},
    ))
    monkeypatch.setattr(character_reference, "generate_character_reference", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("服装态失败后不得继续生成状态图"),
    ))
    plan = SimpleNamespace(scene_cards={"scene-0": {
        "scene_key": "scene-0", "actors_present": ["Alice"], "window": "她穿着白色婚纱。",
    }})

    scenes, characters, warnings = shot_references.prepare_shot_references({}, "repo-1", plan)

    assert scenes["scene-0"]["status"] == "skipped"
    assert characters["scene-0:Alice"]["status"] == "failed"
    assert "服装态" in characters["scene-0:Alice"]["error"]
    assert any("状态参考图失败" in warning for warning in warnings)


def test_t175_reference_preparation_uses_wardrobe_and_prompt_overrides(monkeypatch, tmp_path):
    _preset, state, base_image = _reference_settings(tmp_path, with_character=True)
    monkeypatch.setattr(shot_references.repo_meta, "load_user_state", lambda: state)
    monkeypatch.setattr(shot_references.repo_meta, "engine_repo_dir", lambda root, repo: Path(root) / repo)
    monkeypatch.setattr(shot_references.template_store, "get_template", lambda _id: {
        "exposed": [{"binding": "base_image"}],
    })
    monkeypatch.setattr(scene_reference, "generate_scene_reference", lambda *a, **k: SimpleNamespace(
        to_dict=lambda: {"status": "generated", "image_path": str(tmp_path / "scene.png")},
    ))
    state_card = {"name": "Alice", "scene_key": "scene-0", "identity": {"base_image": str(base_image)},
                  "wardrobe": "white dress"}
    monkeypatch.setattr(character_state_card, "extract_state_card", lambda *a, **k: dict(state_card))
    monkeypatch.setattr(character_state_card, "state_hash", lambda _card: "state-hash")
    monkeypatch.setattr(character_state_card, "build_state_scene", lambda *a, **k: {"rating": "nsfw"})
    wardrobe_calls: list[dict] = []
    character_calls: list[dict] = []

    def wardrobe(*_args, **kwargs):
        wardrobe_calls.append(kwargs)
        return character_reference.CharacterReferenceResult(
            name="Alice", scene_key="", status="generated", image_path=str(tmp_path / "wardrobe.png"),
        )

    def character(state_card, **kwargs):
        character_calls.append({"card": state_card, **kwargs})
        return character_reference.CharacterReferenceResult(
            name="Alice", scene_key="scene-0", status="skipped",
            image_path=str(tmp_path / "character.png"), card=state_card,
        )

    monkeypatch.setattr(character_reference, "generate_wardrobe_image", wardrobe)
    monkeypatch.setattr(character_reference, "generate_character_reference", character)
    compiled: dict = {}

    def compile_prompt(profile, _scene, _generate, **kwargs):
        compiled.update({"profile": profile, **kwargs})
        return {"prompt": "compiled", "negative_prompt": "compiled-negative"}

    monkeypatch.setattr(profiles, "generate_result", compile_prompt)
    plan = SimpleNamespace(scene_cards={"scene-0": {
        "scene_key": "scene-0", "actors_present": ["Alice"], "window": "她穿着白色婚纱。",
    }})
    overrides = {"system_override": "system", "quality_override": "quality",
                 "negative_override": "override-negative"}

    _scenes, characters, warnings = shot_references.prepare_shot_references(
        {}, "repo-1", plan, prompt_profile="moss_caption", prompt_overrides=overrides,
    )

    assert not warnings
    assert wardrobe_calls[0]["force"] is False
    assert character_calls[0]["force"] is False
    assert character_calls[0]["card"]["identity"]["base_image"] == str(tmp_path / "wardrobe.png")
    assert compiled == {"profile": "moss_caption", "system_override": "system",
                        "quality_override": "quality", "negative_override": "override-negative"}
    assert characters["scene-0:Alice"]["status"] == "skipped"
    assert "card" not in characters["scene-0:Alice"]
