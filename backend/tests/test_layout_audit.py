"""布局对账层（S1）：只判定、不改写。

这里锁四件事：
1. 三态（可用 / 空 / 不可用）不能混为一谈；
2. 方位词与**自己的框**相反才算冲突，落在中间带一律不判；
3. `absent` 是"明确否认"⇒ 冲突；有第二个人但没接触证据 ⇒ 未确定（不是冲突）；
4. 对账不改入参、不需要模型，可对存量 payload 回放。
"""
from __future__ import annotations

import copy

import pytest

from app.services import layout_audit

W, H = 1024, 1536


def _enc(left: float, top: float, right: float, bottom: float) -> list[int]:
    """像素框 → 交付形 bbox（yxyx、相对原图中心），即 gbc_tagger.to_moss 的逆运算。"""
    return [round(top - H / 2), round(left - W / 2), round(bottom - H / 2), round(right - W / 2)]


def _payload(items: list[dict], caption: str = "", fmt: str = "yxyx") -> dict:
    return {"layout": {"summary": {"caption": caption, "canvas": "single"},
                       "items": items, "bbox_format": fmt}}


def _graph() -> dict:
    return {"img_size": [W, H], "vertices": []}


def _scene(**over) -> dict:
    data = {"scene": "a woman sits at a table", "actors": [], "pov_body": [], "contact": [],
            "occlusion": [], "objects": [], "unlisted": [], "absent": []}
    data.update(over)
    return data


def test_scene_state_has_three_values() -> None:
    assert layout_audit.scene_state(None) == "unavailable"
    assert layout_audit.scene_state({}) == "empty"
    assert layout_audit.scene_state({"scene": "x"}) == "available"


def test_position_conflict_flags_mirrored_item() -> None:
    """0319 真机：框在右侧，文字写 top-left。"""
    payload = _payload([{"label": "object", "caption": "Highly visible in the top-left area.",
                         "bbox": _enc(800, 100, 900, 200)}])
    issues = layout_audit.position_conflicts(payload, _graph())
    assert [issue["kind"] for issue in issues] == ["position"]
    assert issues[0]["detail"] == "文字写 top-left，按框应为 top-right"


def test_position_ok_for_item_on_the_same_side() -> None:
    """0009 真机：杯子在左边，文字写 left —— 不报。"""
    payload = _payload([{"label": "object", "caption": "Resting on a table to the left side.",
                         "bbox": _enc(0, 600, 120, 760)}])
    assert layout_audit.position_conflicts(payload, _graph()) == []


def test_position_ignores_item_near_the_centre() -> None:
    """中心带（0.4–0.6）不判，宁可不报也不要制造假阳性。"""
    payload = _payload([{"label": "object", "caption": "Visible in the top-left area.",
                         "bbox": _enc(460, 700, 564, 800)}])
    assert layout_audit.position_conflicts(payload, _graph()) == []


def test_position_handles_draft_bbox_format() -> None:
    payload = _payload([{"label": "object", "caption": "On the bottom-right.",
                         "bbox": [10, 20, 110, 220]}], fmt="xyxy")
    issues = layout_audit.position_conflicts(payload, _graph())
    # 同一片段两轴都错 ⇒ 一次换成正确格，仍只报一条
    assert [issue["detail"] for issue in issues] == ["文字写 bottom-right，按框应为 top-left"]


def test_position_reports_each_bad_phrase_separately() -> None:
    """0319 的 item[3]：一句话里两处方位都错 ⇒ 报两条、改两处。"""
    payload = _payload([{"label": "object",
                         "caption": "On the lower right, with a stem bottom-right.",
                         "bbox": _enc(10, 100, 110, 200)}])
    issues = layout_audit.position_conflicts(payload, _graph())
    assert len(issues) == 2
    fixes = layout_audit.fix_positions(payload, _graph())
    assert len(fixes) == 2 == len(issues)
    assert layout_audit.position_conflicts(payload, _graph()) == []


def test_absent_person_still_written_is_a_conflict() -> None:
    """0357 真机：观察判 boy absent，caption 仍写 A male character…His right hand。"""
    payload = _payload([{"label": "object", "caption": "An open hand.", "bbox": _enc(757, 1082, 980, 1250)}],
                       caption="A male character is positioned behind her. His right hand rests there.")
    conflicts, gaps = layout_audit.attribution_issues(
        payload, _scene(absent=["boy"], actors=[{"who": "girl", "where": "center"}]),
        ["1girl", "1boy", "hetero"])
    assert [issue["kind"] for issue in conflicts] == ["attribution"]
    assert gaps == []


def test_absent_word_inside_text_is_identity_conflict() -> None:
    payload = _payload([], caption="The girl leans forward.")
    conflicts, _ = layout_audit.attribution_issues(payload, _scene(absent=["girl"]), ["1girl"])
    assert [issue["kind"] for issue in conflicts] == ["identity"]


def test_partner_without_contact_is_undetermined_not_conflict() -> None:
    """标签说有人（hetero），观察也看到一个男人，但没有接触/观者身体 ⇒ 归属未定。"""
    payload = _payload([], caption="His hand rests on her back.")
    conflicts, gaps = layout_audit.attribution_issues(
        payload, _scene(actors=[{"who": "man", "where": "bottom-left"}]), ["1boy", "hetero"])
    assert conflicts == []
    assert [gap["kind"] for gap in gaps] == ["undetermined"]


def test_viewer_claim_requires_pov_evidence() -> None:
    payload = _payload([], caption="The viewer's hand enters from the lower frame edge.")
    _, gaps = layout_audit.attribution_issues(payload, _scene(), ["1girl", "own_hands_together"])
    assert [gap["kind"] for gap in gaps] == ["unsupported"]
    # 换成 pov_hands 标签后成立（own_hands 明确是同一人的自身动作，不算观者）
    _, ok = layout_audit.attribution_issues(payload, _scene(), ["1girl", "pov_hands"])
    assert ok == []


def test_viewer_claim_without_observation_is_unavailable_not_absent() -> None:
    """观察调用失败 ⇒ 标「无法判定」，不能记成「观者没入画」。"""
    payload = _payload([], caption="The viewer's hand enters from the lower frame edge.")
    _, gaps = layout_audit.attribution_issues(payload, None, ["1girl"])
    assert [gap["kind"] for gap in gaps] == ["unavailable"]


def test_stale_absent_snapshot_is_recomputed_from_tags() -> None:
    """存档里 absent 写 girl、观察里却是 woman ⇒ 现算不缺席，不该报身份冲突。"""
    scene = _scene(absent=["girl"], actors=[{"who": "woman", "where": "center"}])
    payload = _payload([], caption="The girl leans forward.")
    conflicts, _ = layout_audit.attribution_issues(payload, scene, ["1girl"])
    assert conflicts == []


def test_fix_positions_rewrites_mirrored_side() -> None:
    """0319 真机：框在右侧、文字写 top-left ⇒ 交付前改成 top-right，且冲突归零。"""
    payload = _payload([{"label": "object", "caption": "Visible in the top-left area.",
                         "bbox": _enc(800, 100, 900, 200)}])
    fixes = layout_audit.fix_positions(payload, _graph())
    assert [fix["text"] for fix in fixes] == ["items[0] 方位改写：top-left → top-right"]
    assert payload["layout"]["items"][0]["caption"] == "Visible in the top-right area."
    assert layout_audit.position_conflicts(payload, _graph()) == []


def test_fix_positions_flips_only_the_wrong_axis() -> None:
    payload = _payload([{"label": "object", "caption": "Visible in the top-left area.",
                         "bbox": _enc(10, 1300, 110, 1400)}])
    layout_audit.fix_positions(payload, _graph())
    # 横向本来就对（left），只翻纵向
    assert payload["layout"]["items"][0]["caption"] == "Visible in the bottom-left area."


def test_fix_positions_keeps_upper_lower_style() -> None:
    payload = _payload([{"label": "object", "caption": "In the upper left portion.",
                         "bbox": _enc(800, 100, 900, 200)}])
    layout_audit.fix_positions(payload, _graph())
    assert "upper right" in payload["layout"]["items"][0]["caption"]


def test_fix_positions_syncs_parts_copy() -> None:
    payload = _payload([{"label": "object", "caption": "In the top-left area.",
                         "bbox": _enc(800, 100, 900, 200)}])
    payload["parts"] = {"items": [{"name": "shirt", "caption": "In the top-left area."}]}
    layout_audit.fix_positions(payload, _graph())
    assert payload["parts"]["items"][0]["caption"] == "In the top-right area."


def test_fix_positions_leaves_ambiguous_cell_alone() -> None:
    payload = _payload([{"label": "object", "caption": "In the top-left area.",
                         "bbox": _enc(460, 700, 564, 800)}])
    assert layout_audit.fix_positions(payload, _graph()) == []
    assert payload["layout"]["items"][0]["caption"] == "In the top-left area."


def test_fallback_captions_are_never_rewritten() -> None:
    """兜底稿由 `layout_gap` 判「没写」并触发重生成：既不改写，也不报方位冲突。

    改了就会破坏 `layout_gap` 的等式判据——要么凭空造 gap（反复重生成），
    要么把真 gap 抹掉（残缺稿被当成完整）。
    """
    from app.services import moss_layout

    text = "A girl in the top-left area."
    payload = _payload([{"label": "object", "caption": text, "bbox": _enc(800, 100, 900, 200)}])
    graph = _graph()
    graph["vertices"] = [{"vertex_id": "girl", "label": "entity",
                          "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
                          "descs": [{"text": text}]}]
    fallbacks = moss_layout.fallback_captions(graph, [])
    assert fallbacks == {text}
    assert layout_audit.fix_positions(payload, graph, fallback_texts=fallbacks) == []
    assert payload["layout"]["items"][0]["caption"] == text
    assert layout_audit.position_conflicts(payload, graph, fallbacks) == []
    # 判据仍在：这条 item 仍会被认成「模型没写」
    assert moss_layout.layout_gap(graph, payload) == ["girl"]


def test_event_gaps_flag_missing_partner_and_fluid() -> None:
    """0357 真机：标签 sex_from_behind + cum_overflow 全在，caption 只写单人姿态。"""
    payload = _payload([
        {"label": "object", "caption": "A garter belt is visible around her hips.", "bbox": []},
    ], caption="She is seated on a surface, leaning back and looking toward the camera.")
    gaps = layout_audit.event_gaps(payload, ["1girl", "1boy", "hetero", "sex_from_behind",
                                             "cum", "cum_overflow"])
    assert [gap["kind"] for gap in gaps] == ["missing_event", "missing_fluid"]


def test_event_gaps_pass_when_the_action_is_written() -> None:
    payload = _payload([], caption="His lower abdomen is pressed against her buttocks; "
                                   "fluid drips down her thigh.")
    assert layout_audit.event_gaps(payload, ["1boy", "hetero", "sex_from_behind", "cum"]) == []


def test_after_sex_alone_does_not_require_a_partner() -> None:
    payload = _payload([], caption="She lies alone on the sheets afterwards.")
    assert layout_audit.event_gaps(payload, ["1girl", "after_sex"]) == []


def test_contact_site_conflict_when_tag_says_face_and_text_says_mouth() -> None:
    """0353 真机：标签 `penis_on_face` + `closed_mouth`，caption 写 into her mouth。"""
    payload = _payload([], caption=(
        "A young woman faces right. A pink, veiny penis is inserted into her mouth, "
        "with cum dripping from her lips and down her chin."))
    conflicts, gaps = layout_audit.contact_site_issues(
        payload, ["1girl", "1boy", "penis_on_face", "closed_mouth", "cum"])
    assert [issue["kind"] for issue in conflicts] == ["contact_site"]
    assert "into her mouth" in conflicts[0]["detail"]
    assert "resting against her face / cheek" in conflicts[0]["text"]
    assert gaps == []


def test_contact_site_ok_when_the_wording_matches_the_tag() -> None:
    payload = _payload([], caption=(
        "The man's penis is resting against her face, the tip pressed to her cheek, "
        "her mouth closed."))
    assert layout_audit.contact_site_issues(
        payload, ["1girl", "1boy", "penis_on_face", "closed_mouth"]) == ([], [])


def test_contact_site_gap_when_neither_wording_appears() -> None:
    payload = _payload([], caption="The woman looks at the viewer with a flushed face.")
    conflicts, gaps = layout_audit.contact_site_issues(payload, ["1girl", "penis_on_face"])
    assert conflicts == []
    assert [gap["kind"] for gap in gaps] == ["missing_contact_site"]


def test_contact_site_handles_multiple_sites_without_cross_firing() -> None:
    """`penis_on_face` + `cum_in_mouth` 同时成立：脸上与口中各写各的，互不误报。"""
    payload = _payload([], caption=(
        "His penis rests against her cheek while cum drips inside her mouth."))
    assert layout_audit.contact_site_issues(
        payload, ["1girl", "1boy", "penis_on_face", "cum_in_mouth"]) == ([], [])


def test_contact_site_needs_the_tag() -> None:
    payload = _payload([], caption="His penis is inserted into her mouth.")
    assert layout_audit.contact_site_issues(payload, ["1girl", "1boy", "sex"]) == ([], [])


def test_audit_merges_contact_site_conflict() -> None:
    payload = _payload([], caption="His penis is inserted into her mouth.")
    report = layout_audit.audit(payload, _graph(), tags=["1girl", "1boy", "hetero",
                                                         "penis_on_face"], scene=_scene())
    assert "contact_site" in {issue["kind"] for issue in report["conflicts"]}


def test_viewer_eye_is_not_a_body_claim() -> None:
    """`drawing the viewer's eye` 是视线引导，不是观者身体入画（0357 真机误报）。"""
    payload = _payload([], caption="Drawing the viewer's eye to her exposed skin.")
    _, gaps = layout_audit.attribution_issues(payload, None, ["1girl"])
    assert gaps == []


@pytest.mark.parametrize("position", [
    "sex_from_behind", "missionary", "cowgirl_position", "standing_sex",
    "fellatio", "cunnilingus", "paizuri", "mating_press",
])
def test_event_gaps_are_pose_agnostic(position: str) -> None:
    """换任何体位都一样查：标签说有事、文字没写对方 ⇒ 报；写了 ⇒ 不报。

    这条锁的是「对账层不按姿势写死」——写死的只有候选部位表（见下一条测试）。
    """
    tags = ["1girl", "1boy", "hetero", position]
    missing = _payload([], caption="She is on the bed, eyes closed, breathing hard.")
    assert [gap["kind"] for gap in layout_audit.event_gaps(missing, tags)] == ["missing_event"]

    written = _payload([], caption="His hips are pressed against hers; she gasps.")
    assert layout_audit.event_gaps(written, tags) == []


def test_boost_candidates_follow_tags_not_positions() -> None:
    """候选部位只认标签真标出来的词；体位不参与（2026-11-19 用户定案）。"""
    from app.services import gbc_tagger

    assert gbc_tagger.boost_candidates({"belly": 0.8}) == {"belly": 1.0}
    assert gbc_tagger.boost_candidates({"thighs": 0.7}) == {"thigh": 1.0}
    # 只有体位、没有部位词 ⇒ 不猜（文字仍然必须写，event_gaps 管）
    for position in ("missionary", "cowgirl_position", "standing_sex", "fellatio", "paizuri"):
        assert gbc_tagger.boost_candidates({position: 0.9}) == {}


@pytest.mark.parametrize("caption", [
    "She sits on the counter, facing the viewer.",
    "A front view of the maid, facing forward.",
    "The girl faces the camera with a smile.",
])
def test_orientation_conflict_when_looking_back_is_written_as_front(caption: str) -> None:
    payload = _payload([], caption=caption)
    issues = layout_audit.orientation_conflicts(payload, ["1girl", "looking_back"])
    assert [issue["kind"] for issue in issues] == ["orientation"]


@pytest.mark.parametrize("caption", [
    "She sits facing away from the viewer, looking back over her shoulder.",
    "Her back is to the camera; she glances back.",
])
def test_orientation_accepts_back_view_wording(caption: str) -> None:
    payload = _payload([], caption=caption)
    assert layout_audit.orientation_conflicts(payload, ["1girl", "looking_back"]) == []


def test_orientation_needs_the_tag() -> None:
    payload = _payload([], caption="She sits facing the viewer.")
    assert layout_audit.orientation_conflicts(payload, ["1girl"]) == []


def test_audit_keeps_inputs_untouched_and_reports_counts() -> None:
    payload = _payload([{"label": "object", "caption": "In the top-left area.",
                         "bbox": _enc(800, 100, 900, 200)}], caption="His hand.")
    graph = _graph()
    before = copy.deepcopy((payload, graph))
    report = layout_audit.audit(payload, graph, tags=["1boy", "hetero"], scene=_scene(absent=["boy"]))
    assert (payload, graph) == before
    assert report["scene"] == "available"
    assert report["checked"]["items"] == 1
    assert report["checked"]["position_words"] == 1
    assert {issue["kind"] for issue in report["conflicts"]} == {"position", "attribution"}


def test_layout_asset_fails_when_the_graph_row_disappeared(monkeypatch) -> None:
    """生成途中场景图被删/回滚 ⇒ 布局写不进去，必须报失败而不是返回 ok。

    2026-11-19 真机：前端把「没保存的布局」当成功显示，面板一直转圈。
    """
    from pathlib import Path

    import pytest as _pytest

    from app.services import (asset_library, asset_store, gbc_store, moss_layout, scene_brief,
                              thumbnail_store, vlm_queue)

    graph = {
        "img_size": [W, H],
        "vertices": [{"vertex_id": "girl", "label": "entity",
                      "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
                      "descs": [{"text": "A girl."}]}],
    }
    monkeypatch.setattr(gbc_store, "get", lambda _id: {"graph": graph, "engine": {"tags": ["1girl"]}})
    monkeypatch.setattr(asset_store, "get_row", lambda _id: {"image_url": "/pictures/a.png",
                                                             "tags_json": "[]"})
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(scene_brief, "describe", lambda *a, **k: None)

    class _Slot:
        def __enter__(self) -> "_Slot":
            return self

        def __exit__(self, *_exc) -> bool:
            return False

    monkeypatch.setattr(vlm_queue.moss_gate, "slot", lambda **_k: _Slot())
    monkeypatch.setattr(moss_layout, "write", lambda *a, **k: {
        "style": "s", "caption": "c", "lighting": "l", "cast": [], "items": []})
    monkeypatch.setattr(moss_layout, "compose", lambda graph, written, tags=None: {
        "layout": {"summary": {"caption": "c"}, "items": [], "bbox_format": "yxyx"}})
    monkeypatch.setattr(gbc_store, "save_layout", lambda _id, _payload: False)
    monkeypatch.setattr(asset_library, "_sync_active_gbc_version", lambda *a, **k: None)

    with _pytest.raises(moss_layout.MossLayoutFailed, match="已被删除或回滚"):
        asset_library.moss_layout_asset("a1", vlm_base_url="http://v", vlm_model="m",
                                        vlm_api_key="k")


def test_audit_tolerates_missing_layout() -> None:
    report = layout_audit.audit({}, {}, tags=[], scene=None)
    assert report["scene"] == "unavailable"
    assert report["conflicts"] == [] and report["gaps"] == []


def test_layout_asset_persists_checks(monkeypatch) -> None:
    """接线锁：`moss_layout_asset` 必须把对账结果写进 payload["audit"]["checks"]。"""
    from pathlib import Path

    from app.services import (asset_library, asset_store, gbc_store, moss_layout, scene_brief,
                              thumbnail_store, vlm_queue)

    graph = {
        "img_size": [W, H],
        "vertices": [{"vertex_id": "girl", "label": "entity",
                      "bbox": {"left": 0.1, "top": 0.1, "right": 0.9, "bottom": 0.9},
                      "descs": [{"text": "A girl."}]}],
    }
    monkeypatch.setattr(gbc_store, "get",
                        lambda _id: {"graph": graph, "engine": {"tags": ["1boy", "hetero"]}})
    monkeypatch.setattr(asset_store, "get_row",
                        lambda _id: {"image_url": "/pictures/a.png", "tags_json": "[]"})
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(scene_brief, "describe",
                        lambda *a, **k: {"scene": "a girl", "actors": [],
                                         "pov_body": [], "contact": [], "occlusion": [],
                                         "objects": []})

    class _Slot:
        def __enter__(self) -> "_Slot":
            return self

        def __exit__(self, *_exc) -> bool:
            return False

    monkeypatch.setattr(vlm_queue.moss_gate, "slot", lambda **_k: _Slot())
    monkeypatch.setattr(moss_layout, "write", lambda *a, **k: {
        "style": "s", "caption": "His hand rests on her back.", "lighting": "l",
        "cast": [], "items": []})
    monkeypatch.setattr(moss_layout, "compose", lambda graph, written, tags=None: {
        "layout": {"summary": {"caption": written["caption"]},
                   "items": [{"label": "object", "caption": "In the top-left area.",
                              "bbox": _enc(800, 100, 900, 200)}],
                   "bbox_format": "yxyx"},
        "parts": {"items": [{"name": "hand", "caption": "In the top-left area."}]}}) 
    captured: dict = {}
    monkeypatch.setattr(gbc_store, "save_layout",
                        lambda _id, payload: captured.update(payload) or True)
    monkeypatch.setattr(asset_library, "_sync_active_gbc_version", lambda *a, **k: None)

    asset_library.moss_layout_asset("a1", vlm_base_url="http://v", vlm_model="m",
                                    vlm_api_key="k")
    checks = captured["audit"]["checks"]
    assert captured["audit"]["warnings"] == []
    assert checks["scene"] == "available"
    # 交付前已按框改写方位（S1b），存活下来的只有归属冲突
    assert [fix["text"] for fix in captured["audit"]["fixes"]] == [
        "items[0] 方位改写：top-left → top-right"]
    assert captured["layout"]["items"][0]["caption"] == "In the top-right area."
    assert captured["parts"]["items"][0]["caption"] == "In the top-right area."
    # 观察里只有 girl、标签有 1boy ⇒ 现算 absent=["boy"]；caption 却写 His ⇒ 归属冲突
    assert [issue["kind"] for issue in checks["conflicts"]] == ["attribution"]
