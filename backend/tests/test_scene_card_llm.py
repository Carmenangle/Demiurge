"""LLM 场景卡补全（2026-11-12）。"""

import json

from app.services import scene_card, scene_card_llm

WINDOW = (
    "旧仓库的木门被拆掉了一半，剩下的门框上缠着白纱。"
    "红毯一直铺到仓库中央那块用木板垫高的台子上，台上摆着两个铁桶。"
    "；同场景地标：侧门"
)


def _baseline() -> dict:
    return scene_card.extract_scene_card(WINDOW, scene_key="scene-0")


def _payload(**overrides) -> dict:
    data = {
        "space_type": "warehouse",
        "architecture": [
            {"item": "wooden door", "position": "entrance",
             "condition": "half-dismantled with missing planks",
             "evidence": "旧仓库的木门被拆掉了一半"},
        ],
        "fixed_props": [
            {"item": "raised wooden platform", "position": "center", "condition": "raised",
             "evidence": "用木板垫高的台子"},
            {"item": "iron buckets", "position": "center", "evidence": "台上摆着两个铁桶"},
        ],
        "layout": {"entrance": "wooden door", "center": "raised wooden platform"},
        "relations": [
            {"text": "red carpet runs from the side door to the wooden steps at the platform",
             "evidence": "红毯一直铺到仓库中央那块用木板垫高的台子上"},
        ],
        "lighting": {"sources": [], "direction": "", "quality": "", "time": "",
                     "weather": ""},
        "palette": ["red", "white"],
        "camera": {"shot_size": "wide", "height": "eye level", "angle": "eye level",
                   "depth": "deep"},
        "missing": [],
        "inferred": ["platform_steps"],
    }
    data.update(overrides)
    return data


def _fake(data: dict):
    def generate_text(system: str, user: str) -> str:
        assert "空场景地理勘察" in system
        return json.dumps(data, ensure_ascii=False)

    return generate_text


def test_scene_composition_keeps_evidenced_relations_and_one_camera_direction():
    source = "卧室左墙的矮柜上放着水杯，床正对木门。"
    payload = {
        "relations": [
            {"subject": "a drinking cup", "relation": "on", "reference": "the low cabinet",
             "evidence": "矮柜上放着水杯"},
            {"subject": "stone bench", "relation": "right_of", "reference": "bed", "evidence": "床正对木门"},
            {"subject": "bed", "relation": "opposite", "reference": "wooden door", "evidence": "床正对木门"},
            {"subject": "sconce", "relation": "above", "reference": "cabinet", "evidence": "矮柜上方有壁灯"},
        ],
        "overview": {"view": {"text": "from beside the door looking diagonally at the cabinet and bed",
                              "cue": "床正对木门"}},
    }
    card = scene_card_llm.enrich_scene_card(scene_card.extract_scene_card(source), generate_text=_fake(payload))
    assert [relation["text"] for relation in card["relations"]] == [
        "a drinking cup on the low cabinet", "bed opposite the wooden door",
    ]
    prompt = scene_card.build_scene_prompt(card)
    assert "from beside the door looking diagonally at the cabinet and bed" in prompt
    assert "from high near a room corner" not in prompt
    assert "approximately 20 degrees below horizontal" in prompt


def test_model_summary_cannot_relocate_a_hearth_bound_to_the_rock_face():
    card = scene_card.extract_scene_card("锅灶傍崖存火迹，正当中有一石碣。石座石床真可爱。", locale="石房")
    enriched = scene_card_llm.enrich_scene_card(card, generate_text=_fake({
        "fixed_props": [{"item": "stone hearth", "position": "center", "evidence": "锅灶傍崖存火迹"}],
        "overview": {"arrangement": {"text": "multiple rows of stone beds", "cue": "石座石床真可爱"}},
        "relations": [{"text": "stone tablet above the hearth", "evidence": "正当中有一石碣"}],
    }))
    layout = scene_card.spatial_layout(enriched)
    assert "stone hearth against the cliff face" in layout
    assert "upright stone tablet at the center" in layout
    assert not any("above the hearth" in relation for relation in layout)
    assert "multiple rows of stone beds" not in scene_card.build_scene_prompt(enriched)


def test_enrich_scene_card_merges_llm_facts_and_keeps_rule_landmarks():
    card = scene_card_llm.enrich_scene_card(_baseline(), generate_text=_fake(_payload()))

    assert card["extractor"] == "llm"
    items = {entry["item"] for entry in [*card["architecture"], *card["fixed_props"]]}
    assert "2 iron buckets" in items
    # 规则卡里的同场景地标「侧门」不能被 LLM 漏项挤掉。
    assert "side door" in items
    assert card["relations"][0]["text"].startswith("red carpet runs from the side door")
    assert "platform_steps" in card["inferred"]
    assert "2 iron buckets" in card["do_not_change"]

    prompt = scene_card.build_scene_prompt(card)
    assert "iron buckets" in prompt
    assert "red carpet runs from the side door" in prompt
    assert "central area: raised wooden platform" in prompt
    assert "onto the platform" not in prompt
    assert card["architecture"][0]["condition"].count("half-dismantled") == 1
    assert "palette" not in card["missing"]


def test_enrich_scene_card_dedupes_item_across_architecture_and_props():
    window = "仓库里有一架梯子靠在横梁下。中央是木板台子。"
    card = scene_card.extract_scene_card(window, scene_key="scene-0")
    data = _payload(
        architecture=[
            {"item": "ladder", "position": "unspecified",
             "evidence": "仓库里有一架梯子靠在横梁下"},
        ],
        fixed_props=[
            {"item": "ladder", "position": "unspecified",
             "evidence": "仓库里有一架梯子靠在横梁下"},
            {"item": "wooden platform", "position": "center",
             "evidence": "中央是木板台子"},
        ],
        layout={"center": "wooden platform"},
        relations=[],
    )

    enriched = scene_card_llm.enrich_scene_card(card, generate_text=_fake(data))

    names = [
        entry["item"]
        for entry in [*enriched["architecture"], *enriched["fixed_props"]]
    ]
    assert names.count("ladder") == 1
    assert names.count("wooden platform") == 1


def test_enrich_scene_card_merges_synonym_fixtures():
    """LLM 的 white gauze 与规则卡的 white drapery 是同一件，不能画两遍。"""
    data = _payload(
        fixed_props=[
            {"item": "white gauze", "position": "entrance",
             "evidence": "剩下的门框上缠着白纱"},
        ],
        relations=[],
    )

    card = scene_card_llm.enrich_scene_card(_baseline(), generate_text=_fake(data))

    drapery = [
        entry["item"] for entry in card["fixed_props"]
        if "gauze" in entry["item"].lower() or "drapery" in entry["item"].lower()
    ]
    assert len(drapery) == 1


def test_enrich_scene_card_drops_entries_without_text_evidence():
    data = _payload()
    data["architecture"].append({
        "item": "crystal chandelier",
        "position": "ceiling",
        "evidence": "天花板上挂着一盏巨大的水晶吊灯",
    })
    data["relations"].append({
        "text": "chandelier hangs above the platform",
        "evidence": "天花板上挂着一盏巨大的水晶吊灯",
    })

    card = scene_card_llm.enrich_scene_card(_baseline(), generate_text=_fake(data))

    items = {entry["item"] for entry in [*card["architecture"], *card["fixed_props"]]}
    assert "crystal chandelier" not in items
    assert all("chandelier" not in relation["text"] for relation in card["relations"])


def test_enrich_scene_card_falls_back_on_invalid_json():
    def generate_text(system: str, user: str) -> str:
        return "这不是 JSON"

    card = scene_card_llm.enrich_scene_card(_baseline(), generate_text=generate_text)

    assert card["extractor"] == "rules"
    assert card["space_type"] == "warehouse"


def test_enrich_scene_card_rejects_rewritten_quotes_foreign_layout_and_left_right_flip():
    window = "右墙门边放着两只铜水盆。蓝光从右墙狭窗斜照进来。她说：“隔壁放了一架钢琴。”"
    card = scene_card.extract_scene_card(window, scene_key="scene-0", locale="厨房")
    data = _payload(
        architecture=[],
        fixed_props=[
            {"item": "copper basins", "position": "near the door on the right wall",
             "evidence": "右墙门边放着两只铜水盆"},
            {"item": "grand piano", "evidence": "隔壁放了一架钢琴"},
            {"item": "gold basins", "evidence": "右墙门边放着两只金水盆"},
        ],
        relations=[{"text": "the two basins are against the left wall", "evidence": "右墙门边放着两只铜水盆"}],
        lighting={"quality": "cool blue light", "direction": "from the narrow right-wall window",
                  "evidence": "蓝光从右墙狭窗斜照进来"},
        layout={"left": "piano", "center": "unused chandelier"},
    )
    enriched = scene_card_llm.enrich_scene_card(card, generate_text=_fake(data))
    prompt = scene_card.build_scene_prompt(enriched)
    assert "2 copper basins near the door on the right wall" in prompt
    assert "cool blue light" in prompt
    assert all(value not in prompt for value in ("grand piano", "gold basins", "left wall", "chandelier"))


def test_enrich_scene_card_falls_back_when_model_raises():
    def generate_text(system: str, user: str) -> str:
        raise RuntimeError("model down")

    card = scene_card_llm.enrich_scene_card(_baseline(), generate_text=generate_text)

    assert card["extractor"] == "rules"


def test_scene_model_adds_contextual_dressing_without_promoting_it_to_geography():
    window = "庭院回廊在右侧拐向庭院门。婚礼会场就设在院内。"
    original = scene_card.extract_scene_card(window, locale="庭院回廊")
    output = {
        "set_dressing": [
            {"text": "white ribbon swags along the existing railing", "cue": "婚礼会场"},
            {"text": "new doors beside the courtyard entrance", "cue": "庭院回廊"},
            {"text": "silk banners beside the pillars", "cue": "新年祭典"},
        ],
    }
    result = scene_card_llm.enrich_scene_card(original, generate_text=_fake(output))
    assert result["extractor"] == "llm"
    assert result["set_dressing"] == [output["set_dressing"][0]]
    for key in ("architecture", "fixed_props", "layout", "relations", "do_not_change"):
        assert result[key] == original[key]
    prompt = scene_card.build_scene_prompt(result)
    assert "white ribbon swags along the existing railing" in prompt
    assert "silk banners" not in prompt


def test_scene_overview_preserves_repeated_layout_before_the_near_desk():
    text = (
        "这是占据整层楼面的办公室。成排工位从前方延伸到后墙。"
        "近处工位的桌面上放着键盘。两排之间的过道向右拐。"
    )
    card = scene_card.extract_scene_card(text, locale="办公室")
    enriched = scene_card_llm.enrich_scene_card(card, generate_text=_fake({
        "overview": {
            "extent": {"text": "a full open-plan office floor", "cue": "占据整层楼面"},
            "arrangement": {"text": "rows of cubicles recede toward the back wall", "cue": "成排工位从前方延伸到后墙"},
            "use": {"text": "work surfaces show varied stacks of paperwork", "cue": "办公室"},
            "view": {"text": "show the aisle turning left", "cue": "过道向右拐"},
        },
        "fixed_props": [{"item": "keyboard", "position": "on the foreground desk", "evidence": "桌面上放着键盘"}],
    }))
    prompt = scene_card.build_scene_prompt(enriched)
    assert prompt.index("a full open-plan office floor") < prompt.index("keyboard")
    assert prompt.index("rows of cubicles recede toward the back wall") < prompt.index("keyboard")
    assert "varied stacks of paperwork" in prompt
    assert "show the aisle turning left" not in prompt
    assert all("paperwork" not in value for value in enriched["do_not_change"])


def test_scene_model_does_not_move_a_room_feature_to_an_additional_axis():
    door = "右侧的侧门紧闭"
    route = "红毯从那扇侧门一直铺到中央高台的木阶"
    light = "窄窗斜照进一束冷蓝色的光"
    card = scene_card.extract_scene_card(f"旧仓库里，{door}。{route}。{light}。")
    enriched = scene_card_llm.enrich_scene_card(card, generate_text=_fake({
        "architecture": [{"item": "side door", "position": "right; center", "evidence": route}],
        "lighting": {"sources": [{"text": "narrow window", "evidence": light}], "evidence": light},
    }))
    side_door = next(entry for entry in enriched["architecture"] if entry["item"] == "side door")
    assert side_door["position"] == "right; entrance"
    assert side_door["condition"] == "closed"
    assert enriched["lighting"]["sources"] == ["narrow window"]


def test_enrich_scene_cards_keeps_one_scene_failure_isolated():
    good = _payload()
    calls = {"count": 0}

    def generate_text(system: str, user: str) -> str:
        calls["count"] += 1
        if calls["count"] == 1:
            return json.dumps(good, ensure_ascii=False)
        raise RuntimeError("second scene failed")

    cards = {"scene-0": _baseline(), "scene-1": _baseline()}
    enriched = scene_card_llm.enrich_scene_cards(cards, generate_text=generate_text)

    assert enriched["scene-0"]["extractor"] == "llm"
    assert enriched["scene-1"]["extractor"] == "rules"
