"""整图视觉观察（scene brief）：只看图，标签对账由 `classify` 用代码做。

这里锁四件事：观察不吃标签（防它照抄 `sex_from_behind` 这类错标）、
`unlisted` / `absent` 的计算是确定性的、解析失败返回 None、`render` 不带 `objects`。
"""
from __future__ import annotations

import json

import pytest

from app.services import moss_layout, scene_brief


def _reply(**over) -> str:
    data = {
        "scene": "A girl faces the camera, holding something between her breasts.",
        "actors": [{"who": "girl", "where": "center",
                    "doing": "facing the camera, kneeling"}],
        "pov_body": [{"part": "hands", "side": "lower edge", "owner": "viewer"}],
        "contact": [{"a": "hands", "b": "penis", "verb": "holding"}],
        "occlusion": ["legs cropped at the bottom edge"],
        "objects": ["maid headdress", "garter belt", "white thighhighs", "bedding"],
    }
    data.update(over)
    return "```json\n" + json.dumps(data, ensure_ascii=False) + "\n```"


def test_parse_keeps_what_the_model_saw() -> None:
    scene = scene_brief.parse(_reply())
    assert scene["actors"][0]["who"] == "girl"
    assert scene["pov_body"][0]["owner"] == "viewer"
    assert scene["contact"] == [{"a": "hands", "b": "penis", "verb": "holding", "where": ""}]
    assert scene["objects"] == ["maid headdress", "garter belt", "white thighhighs", "bedding"]


def test_parse_returns_none_for_garbage_or_empty_scene() -> None:
    assert scene_brief.parse("") is None
    assert scene_brief.parse("no json here") is None
    assert scene_brief.parse("{}") is None
    assert scene_brief.parse(_reply(scene="", actors=[], pov_body=[], contact=[],
                                   occlusion=[], objects=[])) is None


def test_classify_reports_untagged_objects_and_missing_people() -> None:
    """看见但标签没有 ⇒ unlisted（建议补标签）；标签有人、观察里没有人 ⇒ absent。"""
    scene = scene_brief.parse(_reply())
    out = scene_brief.classify(scene, ["1girl", "maid_headdress", "garter_belt", "1boy"])
    # 标签里没有的物体被点名
    assert "white thighhighs" in out["unlisted"]
    assert "bedding" in out["unlisted"]
    # 标签有 girl ⇒ 不 absent；标签有 1boy 但观察里没有 ⇒ absent
    assert out["absent"] == ["boy"]


@pytest.mark.parametrize(("tag", "who", "absent"), [
    ("1girl", "woman", []),
    ("woman", "girl", []),
    ("multiple_girls", "women", []),
    ("female", "lady", []),
    ("1boy", "man", []),
    ("man", "boy", []),
    ("multiple_boys", "men", []),
    ("male", "guy", []),
    ("person", "woman", []),
    ("people", "man", []),
    ("human", "person", []),
    ("1girl", "person", []),
    ("1boy", "human", []),
    ("children", "child", []),
    ("1boy", "woman", ["boy"]),
    ("1girl", "man", ["girl"]),
    ("male", "female", ["male"]),
    ("man", "woman", ["man"]),
    ("1girl", "", ["girl"]),
])
def test_person_presence_uses_equivalent_terms(tag: str, who: str, absent: list[str]) -> None:
    scene = scene_brief.parse(json.dumps({
        "scene": "A quiet room.",
        "actors": [{"who": who, "where": "center"}] if who else [],
    }))
    out = scene_brief.classify(scene, [tag])
    assert out["absent"] == absent
    assert out["actors"] == scene["actors"]
    assert scene_brief.render(out) == scene_brief.render(scene)
    assert "absent" not in scene


def test_recorded_woman_does_not_trigger_girl_absence_warning() -> None:
    scene = scene_brief.parse(json.dumps({
        "scene": "a woman sits at a café table, facing the viewer, with her hands clasped on her lap",
        "actors": [{"who": "woman", "where": "center",
                    "doing": "sitting, facing viewer, hands clasped on lap", "partial": ""}],
    }))
    written = {"items": [
        {"name": "own hands together", "caption": "Two hands resting on the girl's lap."},
        {"name": "necklace", "caption": "The chain rests against the girl's collarbone."},
    ]}
    out = scene_brief.classify(scene, ["1girl", "own_hands_together", "necklace"])
    assert out["absent"] == []
    assert moss_layout.scene_warnings(written, out) == []
    assert moss_layout.find_violations(written, ["1girl", "necklace"]) == []


def test_classify_respects_phrase_containment() -> None:
    """`white apron` 与标签 `apron` 互相包含 ⇒ 不算标签漏。"""
    scene = scene_brief.parse(_reply(objects=["white apron"]))
    out = scene_brief.classify(scene, ["1girl", "apron"])
    assert out["unlisted"] == []


def test_classify_ignores_non_person_tags() -> None:
    """只有人物词才可能进 absent；`cup`/`apron` 不该被当成缺席的人。"""
    scene = scene_brief.parse(_reply(objects=[]))
    out = scene_brief.classify(scene, ["1girl", "cup", "apron", "solo"])
    assert out["absent"] == []


def test_render_keeps_english_facts_and_hides_object_list() -> None:
    scene = scene_brief.classify(scene_brief.parse(_reply()), ["1girl", "1boy"])
    text = scene_brief.render(scene)
    assert "场面：" in text
    assert "人物 girl" in text
    assert "观者身体：hands" in text and "归属观者本人" in text
    assert "接触：hands — holding — penis" in text
    # absent 只作告警：观察者会漏看（0357 的男性只有胯部入画），不能拿它去压 caption
    assert "画面里看不到" not in text
    # objects 只用于对账，不进模型输入
    assert "bedding" not in text


def test_classify_none_scene_stays_none() -> None:
    assert scene_brief.classify(None, ["1girl"]) is None


def test_partial_body_and_contact_location_reach_layout_digest() -> None:
    raw = json.dumps({
        "scene": "A person reaches towards a table.",
        "actors": [{"who": "person", "where": "bottom-left", "doing": "reaching",
                    "partial": "only a forearm and hand are visible"}],
        "contact": [{"a": "hand", "b": "table", "verb": "resting on",
                     "where": "bottom-left"}],
    })
    scene = scene_brief.classify(scene_brief.parse(raw), ["hand", "table"])
    assert scene["actors"][0]["partial"] == "only a forearm and hand are visible"
    assert scene["contact"][0]["where"] == "bottom-left"
    graph = {"img_size": [832, 1216], "vertices": []}
    text = moss_layout.digest(graph, ["hand", "table"], scene)
    assert "局部入画：only a forearm and hand are visible" in text
    assert "接触：hand — resting on — table（bottom-left）" in text
    assert graph["vertices"] == []


def test_empty_partial_details_do_not_add_empty_render_labels() -> None:
    scene = scene_brief.parse(json.dumps({
        "actors": [{"who": "person", "where": "center", "doing": "sitting", "partial": ""}],
        "contact": [{"a": "hand", "b": "table", "verb": "resting on", "where": ""}],
    }))
    assert "局部入画" not in scene_brief.render(scene)
    assert "（）" not in scene_brief.render(scene)
