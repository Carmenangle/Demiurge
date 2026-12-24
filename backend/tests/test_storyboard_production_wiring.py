"""生产 shots 模式接全文覆盖链路（第 113 刀 · 任务 4）。

锁两条：
① shots 模式：生成序言 + 编号正文 + 300s 超时 + 截断续写 + 有界补段 + 覆盖留痕；
② 非 shots 模式：system/user/超时/调用次数**逐字不变**（零回归）。
全部离线：`_llm.chat` 由 monkeypatch 注入。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.services import agency_illustration_actors as aa
from app.services import scene_illustration as si

_TEXT = "她推开仓库的木门。\n\n她沿红毯走到台前。\n\n他单膝跪下为她戴上戒指。"


def _ctx(**over) -> dict:
    base = {"chat_base": "b", "chat_key": "k", "chat_model": "m"}
    base.update(over)
    return base


def _rubric_on(monkeypatch):
    from app.services import illustration_prompt_store

    monkeypatch.setattr(
        illustration_prompt_store, "effective_climax_anchor_rubric", lambda: "用户判据",
    )


def _trace(monkeypatch) -> list:
    from app.services import run_trace

    trace: list = []
    monkeypatch.setattr(
        run_trace, "emit", lambda ctx, event, **data: trace.append((event, data)),
    )
    return trace


def _anchors_json(*pairs: tuple[str, list[int]]) -> str:
    return json.dumps({"anchors": [
        {"anchor": anchor, "paragraphs": paragraphs, "score": 50}
        for anchor, paragraphs in pairs
    ]}, ensure_ascii=False)


def test_shots模式_序言编号正文与长超时(monkeypatch):
    _rubric_on(monkeypatch)
    captured: list[dict] = []

    def fake_chat(base, key, model, system, user, **kw):
        captured.append({"system": system, "user": user, **kw})
        return _anchors_json(
            ("她推开仓库的木门。", [0]), ("她沿红毯走到台前。", [1]),
            ("他单膝跪下为她戴上戒指。", [2]),
        )

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    trace = _trace(monkeypatch)

    anchor, _detail = aa._illustration_anchor_intent(
        _ctx(video_mode="shots"), _TEXT, {"present": ["她", "他"]},
    )

    assert anchor == "她推开仓库的木门。"
    assert len(captured) == 1  # 全覆盖 ⇒ 不补段。
    assert captured[0]["system"].startswith(si.STORYBOARD_GENERATION_PREAMBLE)
    assert si.STORYBOARD_CLIP_CONTRACT in captured[0]["system"]
    assert "剧情正文（按自然段编号）：" in captured[0]["user"]
    assert "[段 0]\n她推开仓库的木门。" in captured[0]["user"]
    assert captured[0]["timeout"] == 300.0
    coverage_events = [data for event, data in trace if event == "illustration.coverage"]
    assert coverage_events and coverage_events[-1]["status"] == "ok"
    assert coverage_events[-1]["gaps"] == []


def test_ollama_storyboard_revises_missing_start_facts_once(monkeypatch):
    _rubric_on(monkeypatch)
    trace = _trace(monkeypatch)
    opening, closing = "她走到门边。", "门板抵住铜盆。"
    calls = []

    def fake_chat(_base, _key, _model, _system, user, **kwargs):
        calls.append(user)
        assert kwargs["response_format"]["json_schema"]["name"] == "storyboard_clips"
        return json.dumps({"anchors": [{
            "anchor": opening, "clip_end": closing, "image_timing": "first", "paragraphs": [0],
            "image_facts": ["a copper basin by the door"] if len(calls) == 2 else [],
            "video_beats": [{"source": closing, "video_action": "门板碰到铜盆并停住"}],
        }]}, ensure_ascii=False)

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(video_mode="shots", chat_base="http://localhost/v1", chat_key="ollama")
    aa._illustration_anchor_intent(ctx, opening + closing, {"present": []})
    assert len(calls) == 2 and "英文画面事实" in calls[1]
    assert ctx["illustration_anchor_intents"][0]["image_facts"] == ["a copper basin by the door"]
    assert any(event == "illustration.clip_boundaries" and data["status"] == "revised"
               for event, data in trace)


def test_storyboard_repairs_middle_reference_using_existing_beats(monkeypatch):
    _rubric_on(monkeypatch)
    _trace(monkeypatch)
    opening, reveal, ending = "她推开门。", "三封信摊在桌上。", "她拿起一封信。"
    calls = []

    def fake_chat(_base, _key, _model, _system, user, **kwargs):
        calls.append(user)
        return json.dumps({"anchors": [{
            "anchor": opening, "clip_end": ending, "paragraphs": [0],
            "image_timing": "at", "image_source": reveal if len(calls) == 2 else opening,
            "image_facts": ["three letters on the table"], "result_facts": ["a letter held up"],
            "video_beats": [{"source": opening}, {"source": reveal, "cut": True}, {"source": ending}],
        }]}, ensure_ascii=False)

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(video_mode="shots", chat_base="http://localhost/v1", chat_key="ollama")
    aa._illustration_anchor_intent(ctx, opening + reveal + ending, {"present": []})
    assert len(calls) == 2
    assert f'"source": "{reveal}"' in calls[1]
    assert ctx["illustration_anchor_intents"][0]["image_source"] == reveal


def test_scene_linked_judge_maps_all_spaces_before_planning_each_visit(monkeypatch):
    _rubric_on(monkeypatch)
    trace = _trace(monkeypatch)
    opening, bridge, hall, closing = (
        "林岚穿着蓝外套站在岩门外。", "她进门踏上窄长的石桥。",
        "桥后的石厅摆着石床和炉灶。", "她回到岩门外。",
    )
    text = opening + bridge + hall + closing
    locations = ["岩门外", "岩门内石桥", "桥后石厅", "岩门外"]
    calls = []

    def fake_chat(_base, _key, _model, system, user, **kwargs):
        schema = kwargs["response_format"]["json_schema"]
        calls.append(schema["name"])
        if schema["name"] in ("story_places", "review_story_places"):
            assert all(source in user for source in (opening, bridge, hall, closing))
            return json.dumps({"places": [{"locale": name, "kind": kind, "landmarks": landmarks}
                                           for name, kind, landmarks in zip(
                                               locations[:3], ("outdoor", "cave", "cave"),
                                               ("rocky ledge", "a stone bridge inside the cave", "stone bed and hearth"),
                                               strict=True)]},
                              ensure_ascii=False)
        if schema["name"] == "story_spaces":
            assert all(source in user for source in (opening, bridge, hall, closing))
            return json.dumps({"spaces": [{"start": index, "place": place}
                                           for index, place in enumerate((0, 1, 2, 0))]}, ensure_ascii=False)
        index = len(calls) - 5
        source = (opening, bridge, hall, closing)[index]
        other = {opening, bridge, hall, closing} - {source}
        assert source in user and all(line not in user for line in other)
        assert schema["name"] == "scene_space_beats"
        return json.dumps({"beats": [{"start": index, "video_action": source, "subjects": ["林岚"],
                                      "wardrobe": [{"actor": "林岚", "outfit": "蓝外套", "evidence": opening}]
                                      if index == 0 else []}]}, ensure_ascii=False)

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(video_mode="shots", chat_base="http://localhost/v1", chat_key="ollama",
               reference_form_override="cloud")
    aa._illustration_anchor_intent(ctx, text, {"present": ["林岚"]})
    assert calls == ["story_places", "review_story_places", "story_spaces", "story_spaces", *(["scene_space_beats"] * 4)]
    anchors = ctx["illustration_anchor_intents"]
    assert [item["locale"] for item in anchors] == locations
    assert [item["image_timing"] for item in anchors] == ["scene"] * 4
    assert anchors[0]["video_beats"][0]["wardrobe"][0]["outfit"] == "蓝外套"
    assert any(event == "illustration.scene_spaces" and row["status"] == "planned" for event, row in trace)
    from app.services import shot_plan

    plan = shot_plan.build_shot_plan(anchors, text, main_actors=["林岚"], continuity_locale="", max_shot_seconds=15)
    cards = list(plan.scene_cards.values())
    assert [card["location_identity"] for card in cards] == locations
    assert "石床" in cards[2]["window"] and "石床" not in cards[1]["window"]
    assert cards[0]["space_type"] == "outdoor setting"
    assert cards[1]["space_type"] == "natural rock cave"
    assert cards[2]["space_brief"] == "stone bed and hearth"
    assert all(item.scope_end_offset == anchor["scene_source_span"][1]
               for item, anchor in zip(plan.items, anchors, strict=True))


def test_scene_linked_does_not_schedule_storyboards_when_route_omits_a_known_space(monkeypatch):
    _rubric_on(monkeypatch)
    trace = _trace(monkeypatch)
    calls = []

    def fake_chat(*_args, **kwargs):
        task = kwargs["response_format"]["json_schema"]["name"]
        calls.append(task)
        if task in ("story_places", "review_story_places"):
            return '{"places":[{"locale":"码头","landmarks":"木栈桥"},{"locale":"船舱","landmarks":"桌子"}]}'
        assert task == "story_spaces"
        return '{"spaces":[{"start":0,"place":0}]}'

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(video_mode="shots", chat_base="http://localhost/v1", chat_key="ollama",
               reference_form_override="cloud")
    result = aa._illustration_anchor_intent(ctx, "她站在码头。她进入船舱，桌子紧贴墙边。", {"present": []})
    assert result == ("", {}) and not ctx.get("illustration_anchor_intents")
    assert calls == ["story_places", "review_story_places", "story_spaces", "story_spaces"]
    assert any(event == "illustration.scene_spaces" and "船舱" in row.get("error_message", "")
               for event, row in trace)


def test_structured_truncation_recovers_prefix_and_repairs_tail_inside_a_claimed_paragraph(monkeypatch):
    _rubric_on(monkeypatch)
    trace = _trace(monkeypatch)
    start, end = "雨燕抓住窗沿。", "门内的人拉起帘子。"

    def clip(source, focus):
        return {"anchor": source, "clip_end": source, "paragraphs": [0], "image_timing": "first",
                "image_facts": ["a window"],
                "video_beats": [{"source": source, "camera_position": "窗侧朝窗沿",
                                 "video_action": source, "focus": focus}]}

    class LengthFinishReasonError(Exception):
        completion = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content='{"anchors":[' + json.dumps(clip(start, "爪扣住窗沿"), ensure_ascii=False) + ',{"anchor":',
        ))])

    def fake_chat(*_args, **_kwargs):
        user = _args[-1]
        if "只补以下原文" in user:
            assert start not in user and end in user
            return json.dumps({"anchors": [clip(end, "帘后入画的人")]}, ensure_ascii=False)
        raise RuntimeError("wrapped") from LengthFinishReasonError()

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(video_mode="shots", chat_base="http://localhost/v1", chat_key="ollama",
               reference_form_override="local")
    aa._illustration_anchor_intent(ctx, start + end, {"present": []})
    assert [item["anchor"] for item in ctx["illustration_anchor_intents"]] == [start, end]
    assert any(e == "illustration.presentation" and d["uncovered_chars"] == 0 for e, d in trace)


def test_storyboard_reviews_compiled_handoff_with_actual_draft(monkeypatch):
    _rubric_on(monkeypatch)
    trace = _trace(monkeypatch)
    opening, closing = "她举起杯子。", "杯子落地裂成两片。"
    text = opening + closing
    calls = []

    def fake_chat(_base, _key, _model, system, user, **kwargs):
        calls.append(system)
        if len(calls) == 1:
            return json.dumps({"anchors": [{
                "anchor": opening, "clip_end": closing, "image_timing": "first", "paragraphs": [0],
                "image_facts": ["broken cup on the floor"], "result_facts": ["two ceramic pieces"],
                "video_beats": [{"source": text, "video_action": "她举杯后松手"}],
            }]}, ensure_ascii=False)
        assert system == si.STORYBOARD_HANDOFF_SYSTEM
        assert kwargs["response_format"]["json_schema"]["name"] == "storyboard_handoff_review"
        assert json.loads(user)[0]["draft_image_facts"] == ["broken cup on the floor"]
        return json.dumps({"clips": [{"index": 0, "image_facts": ["an intact cup in her hand"],
                                    "beats": [{"index": 0, "source": text, "video_action": "杯子落地裂成两片"}]}]},
                          ensure_ascii=False)

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(video_mode="shots", chat_base="http://localhost/v1", chat_key="ollama")
    aa._illustration_anchor_intent(ctx, text, {"present": []})
    assert len(calls) == 2
    assert ctx["illustration_anchor_intents"][0]["image_facts"] == ["an intact cup in her hand"]
    assert any(event == "illustration.storyboard_handoff" and data["changed"] == 1 for event, data in trace)


def test_shots模式_缺口自动补段且补段同system同超时(monkeypatch):
    _rubric_on(monkeypatch)
    captured: list[dict] = []

    def fake_chat(base, key, model, system, user, **kw):
        captured.append({"system": system, "user": user, **kw})
        if len(captured) == 1:
            return _anchors_json(("她推开仓库的木门。", [0]))
        return _anchors_json(
            ("她沿红毯走到台前。", [1]), ("他单膝跪下为她戴上戒指。", [2]),
        )

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    trace = _trace(monkeypatch)
    ctx = _ctx(video_mode="shots")

    aa._illustration_anchor_intent(ctx, _TEXT, {"present": ["她", "他"]})

    assert len(captured) == 2
    assert "段号 1–2" in captured[1]["user"]
    assert captured[1]["system"] == captured[0]["system"]
    assert captured[1]["timeout"] == 300.0
    items = ctx["illustration_anchor_intents"]
    assert [item["anchor"] for item in items] == [
        "她推开仓库的木门。", "她沿红毯走到台前。", "他单膝跪下为她戴上戒指。",
    ]
    assert ctx["illustration_coverage_gaps"] == []
    coverage_events = [data for event, data in trace if event == "illustration.coverage"]
    assert coverage_events[-1]["gap_passes"] == 1


def test_shots模式_残余缺口显式告警不藏(monkeypatch):
    _rubric_on(monkeypatch)
    calls: list[str] = []

    def fake_chat(base, key, model, system, user, **kw):
        calls.append(user)
        if len(calls) == 1:
            return _anchors_json(("她推开仓库的木门。", [0]))
        return '{"anchors": []}'

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    trace = _trace(monkeypatch)
    ctx = _ctx(video_mode="shots")

    aa._illustration_anchor_intent(ctx, _TEXT, {"present": []})

    assert len(calls) == 2  # 一轮无进展即停。
    assert ctx["illustration_coverage_gaps"] == [1, 2]
    coverage_events = [data for event, data in trace if event == "illustration.coverage"]
    assert coverage_events[-1]["status"] == "warning"
    assert coverage_events[-1]["gaps"] == [1, 2]


def test_shots模式_截断JSON续写拼全(monkeypatch):
    _rubric_on(monkeypatch)
    payload = _anchors_json(
        ("她推开仓库的木门。", [0]), ("她沿红毯走到台前。", [1]),
        ("他单膝跪下为她戴上戒指。", [2]),
    )
    partial = payload[: len(payload) // 2]
    calls: list[str] = []

    def fake_chat(base, key, model, system, user, **kw):
        calls.append(user)
        if len(calls) == 1:
            return partial
        return payload[len(partial):]

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    _trace(monkeypatch)
    ctx = _ctx(video_mode="shots")

    aa._illustration_anchor_intent(ctx, _TEXT, {"present": []})

    assert len(calls) == 2
    assert len(ctx["illustration_anchor_intents"]) == 3
    assert ctx["illustration_coverage_gaps"] == []


def test_shots模式_补段调用异常降级为初始锚点(monkeypatch):
    _rubric_on(monkeypatch)
    calls: list[str] = []

    def fake_chat(base, key, model, system, user, **kw):
        calls.append(user)
        if len(calls) == 1:
            return _anchors_json(("她推开仓库的木门。", [0]))
        raise RuntimeError("上游 502")

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    trace = _trace(monkeypatch)
    ctx = _ctx(video_mode="shots")

    anchor, _ = aa._illustration_anchor_intent(ctx, _TEXT, {"present": []})

    assert anchor == "她推开仓库的木门。"  # 补段失败不拖垮主判定。
    assert len(ctx["illustration_anchor_intents"]) == 1
    coverage_events = [data for event, data in trace if event == "illustration.coverage"]
    assert coverage_events[-1]["status"] == "error"
    assert "502" in coverage_events[-1]["error_message"]


def test_非shots模式_逐字不变(monkeypatch):
    """零回归锁：无生成序言、正文不编号、60s 超时、单次调用、无覆盖事件。"""
    _rubric_on(monkeypatch)
    captured: list[dict] = []

    def fake_chat(base, key, model, system, user, **kw):
        captured.append({"system": system, "user": user, **kw})
        return _anchors_json(("她沿红毯走到台前。", [1]))

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    trace = _trace(monkeypatch)
    ctx = _ctx()

    anchor, _ = aa._illustration_anchor_intent(ctx, _TEXT, {"present": ["她"]})

    assert anchor == "她沿红毯走到台前。"
    assert len(captured) == 1
    assert si.STORYBOARD_GENERATION_PREAMBLE not in captured[0]["system"]
    assert captured[0]["system"].startswith("用户判据")
    assert "剧情正文：\n" + _TEXT in captured[0]["user"]
    assert "[段 0]" not in captured[0]["user"]
    assert captured[0]["timeout"] == 60.0
    assert not [event for event, _ in trace if event == "illustration.coverage"]
    assert "illustration_coverage_gaps" not in ctx


def test_shots模式_残余缺口进分镜告警(monkeypatch):
    """build_shot_requests：ctx 里的覆盖缺口必须变成 shot_plan warning，不静默。"""
    from app.services import agency_scene_comfy as asc

    text = "她站在门口。\n\n她走到沙发前坐下。\n\n她把茶杯放在桌上。"
    anchors = [
        {"anchor": "她站在门口。", "shot_type": "cut", "transition_desc": "",
         "original_index": 0, "score": 10, "paragraphs": [0]},
        {"anchor": "她走到沙发前坐下。", "shot_type": "cut", "transition_desc": "",
         "original_index": 1, "score": 10, "paragraphs": [1]},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "illustration_coverage_gaps": [2],
        "turn_id": "t1",
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {"requested_anchor": anchor, "request_prompt": f"img-{anchor}",
                "request_actors": [], "motion": 1, "plan_retargeted": False}

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {"narrative": target["requested_anchor"], "actors": [], "rating": "sfw",
                "aspect_ratio": "2:3", "composition": "中景"}

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {"prompt": "img", "motion": motion, "actors": [],
                "anchor": target["requested_anchor"], "scene_spec": scene_spec,
                "video_config": {"base_url": "http://x", "model": "h3",
                                 "size": "2:3", "proxy": ""}}

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    trace = _trace(monkeypatch)

    asc.build_shot_requests(ctx, "r1", None, text, {"visible_story": text}, pool,
                            primary_motion=1, user_text="")

    warnings = [
        data for event, data in trace
        if event == "illustration.shot_plan" and data.get("status") == "warning"
    ]
    assert any("覆盖" in str(w.get("warning") or "") and "2" in str(w.get("warning"))
               for w in warnings)

def test_第121刀_云端模型判据挂载防拦截预设(monkeypatch):
    """第 121 刀（DeepSeek 消融实锤：无预设 ⇒ 自我净化，NSFW 锚 8→0）：
    chat_base 非本机 ⇒ 判据 system 经 system_with_preset 套防拦截预设。"""
    _rubric_on(monkeypatch)

    def fake_preset(system, scene, *, preset_dir, preset_name, user_name, task_label, report=None):
        assert preset_dir == "D:/presets" and preset_name == "GrayWill"
        return system + "\n【防拦截预设】"

    monkeypatch.setattr(
        "app.services.image_prompt_profiles.system_with_preset", fake_preset)
    captured: list[dict] = []

    def fake_chat(base, key, model, system, user, **kw):
        captured.append({"base": base, "system": system})
        return _anchors_json(("她推开仓库的木门。", [0]))

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(
        video_mode="shots", chat_base="https://api.deepseek.com",
        preset_dir="D:/presets", preset_name="GrayWill", user_name="我",
    )
    anchor, _detail = aa._illustration_anchor_intent(ctx, _TEXT, {"present": ["她"]})

    assert anchor == "她推开仓库的木门。"
    assert captured[0]["base"] == "https://api.deepseek.com"
    assert "【防拦截预设】" in captured[0]["system"], "云端判据必须挂防拦截预设"


def test_第121刀_本机模型判据不套预设_逐字零回归(monkeypatch):
    """2026-10-19 实锤（本机套预设 → 空话且更贵）⇒ 本机模型继续跳过（零回归）。"""
    _rubric_on(monkeypatch)

    def fake_preset(system, scene, **kw):
        raise AssertionError("本机模型不得挂预设")

    monkeypatch.setattr(
        "app.services.image_prompt_profiles.system_with_preset", fake_preset)
    captured: list[dict] = []

    def fake_chat(base, key, model, system, user, **kw):
        captured.append({"base": base, "system": system})
        return _anchors_json(("她推开仓库的木门。", [0]))

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(
        video_mode="shots", chat_base="http://127.0.0.1:11434/v1",
        preset_dir="D:/presets", preset_name="GrayWill",
    )
    anchor, _detail = aa._illustration_anchor_intent(ctx, _TEXT, {"present": ["她"]})

    assert anchor == "她推开仓库的木门。"
    assert captured[0]["base"] == "http://127.0.0.1:11434/v1"
    assert "【防拦截预设】" not in captured[0]["system"]
    assert captured[0]["system"].startswith(si.STORYBOARD_GENERATION_PREAMBLE)


def test_本机判定trace可观测_与hostname口径(monkeypatch):
    """2026-11-18 收口：① 本机跳过必须发 trace（本机中转转发云端 ⇒ 静默净化的误判面
    不许无声）；② 判据单一属主 `scene_illustration.is_local_chat_base` 按 URL hostname
    判，退役整串子串匹配（路径含本机串的云端端点不再误判）。"""
    _rubric_on(monkeypatch)
    events: list[tuple] = []
    monkeypatch.setattr(aa.run_trace, "emit",
                        lambda ctx, ev, **kw: events.append(
                            (ev, kw.get("status"), str(kw.get("note") or ""))))

    def fake_chat(base, key, model, system, user, **kw):
        return _anchors_json(("她推开仓库的木门。", [0]))

    monkeypatch.setattr(aa._llm, "chat", fake_chat)
    ctx = _ctx(
        video_mode="shots", chat_base="http://127.0.0.1:11434/v1",
        preset_dir="D:/presets", preset_name="GrayWill",
    )
    anchor, _detail = aa._illustration_anchor_intent(ctx, _TEXT, {"present": ["她"]})

    assert anchor == "她推开仓库的木门。"
    assert any(ev == "illustration.anchor_intent" and status == "info"
               and "跳过防拦截预设" in note for ev, status, note in events)
    # 判据口径：hostname 精确匹配；路径含本机串的云端端点不再误判本机
    assert si.is_local_chat_base("http://127.0.0.1:11434/v1") is True
    assert si.is_local_chat_base("http://localhost:4000/v1") is True
    assert si.is_local_chat_base("http://[::1]:8000") is True
    assert si.is_local_chat_base("https://api.deepseek.com/v1") is False
    assert si.is_local_chat_base("https://api.x.com/mirror-127.0.0.1") is False
    assert si.is_local_chat_base("") is False


def test_第136刀_生产shots分支必须自己拿到锚点(monkeypatch):
    """🔴 接线层红测（2026-11-20 21:16 真机实锤，thread 38edb57f）。

    真机 trace：`illustration.shot_plan skipped no_anchor_or_request` ＋ **零条**
    `illustration.anchor_intent` ＋ `emit_ready illustrate_recs=0`。
    根因＝判据唯一生产调用点在 `_wb_comfy_scene_target` 里，而 shots 分支在它之前就 return；
    `build_shot_requests` 却进门先读 `ctx["illustration_anchor_intents"]`、空则返回 []。

    ⚠ 本文件其余 shots 用例都**预置**该 key 或直接调判据本体 ⇒ 只锁编译层、锁不了接线层。
    本例**不预置**，且把三个单图启发式闸全部置 False（正常中段轮、无插画计划），
    证明 shots 必须自己取锚点，不能指望那条单图支路。
    """
    from app.services import agent_agency as ag
    from app.services import agency_scene_comfy as asc
    from app.services import agency_scene_state as ass

    _rubric_on(monkeypatch)
    trace = _trace(monkeypatch)

    sig = {
        "visible_story": _TEXT, "present": "她、他", "wardrobe": "", "locale": "仓库",
        "at_climax": False, "character_encounter": False, "encounter_actors": [],
        "encounter_anchor": "", "encounter_narrative": "", "encounter_facts": [],
        # 三个单图启发式闸全 False + plan=None ⇒ 单图支路的判据入口本就不可达。
        "first_story_reply": False, "local_scene_fallback": False,
        "missing_plan_fallback": False, "image_rating": "sfw",
    }
    pool = {"known": ["她", "他"], "actor_values": [], "absent": [],
            "climax_paragraph": "", "request_actors": [], "request_appearance": "",
            "scene_text": _TEXT}

    monkeypatch.setattr(ass, "_wb_split_media_blocks",
                        lambda ctx, reply: ("", reply, None, None, None))
    monkeypatch.setattr(ass, "_wb_apply_state",
                        lambda ctx, deps, clean, **kw: (clean, "", {}, {}, {}, {}))
    monkeypatch.setattr(ass, "_wb_run_narrative_ci", lambda *a, **kw: None)
    monkeypatch.setattr(ass, "_wb_scene_signals", lambda *a, **kw: dict(sig))
    monkeypatch.setattr(ass, "_wb_build_audio_request", lambda *a, **kw: {})
    monkeypatch.setattr(ass, "_wb_initial_illustration_prompt",
                        lambda *a, **kw: ("", 1, []))
    monkeypatch.setattr(asc, "_wb_comfy_actor_pool", lambda *a, **kw: dict(pool))

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kw):
        anchor = str(_kw.get("anchor_override") or "")
        return {"requested_anchor": anchor, "request_prompt": f"img-{anchor}",
                "request_actors": [], "motion": 1, "plan_retargeted": False}

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {"narrative": target["requested_anchor"], "actors": [], "rating": "sfw",
                "aspect_ratio": "2:3", "composition": "中景"}

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {"prompt": "img", "motion": motion, "actors": [],
                "anchor": target["requested_anchor"], "scene_spec": scene_spec,
                "video_config": {"base_url": "http://x", "model": "h3",
                                 "size": "2:3", "proxy": ""}}

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _c, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for",
                        lambda _c: {"duration": 6, "reference_slots": 3})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _c, _m: None)

    def fake_chat(base, key, model, system, user, **kw):
        return _anchors_json(
            ("她推开仓库的木门。", [0]), ("她沿红毯走到台前。", [1]),
            ("他单膝跪下为她戴上戒指。", [2]),
        )

    monkeypatch.setattr(aa._llm, "chat", fake_chat)

    ctx = _ctx(video_mode="shots", comfy_illustrate=True, turn_id="t136")
    assert "illustration_anchor_intents" not in ctx  # 前提：不预置。
    _body, _recs, main, _audio = ag._agency_writeback(
        ctx, None, _TEXT, 1, None, False)

    # 异常会被 writeback 的 except 吞成 {} ⇒ 先排除「桩坏了」这种假红。
    assert not [d for e, d in trace if e == "illustration.pipeline"], \
        "writeback 抛异常了，不能当接线证据"
    assert [d for e, d in trace if e == "illustration.anchor_intent"], \
        "判据必须真被调用（真机实锤：零条）"
    assert ctx.get("illustration_anchor_intents"), "判据结果必须落进 ctx"
    assert main and main.get("prompt"), "shots 分支必须产出主请求"
    assert not [d for e, d in trace
                if e == "illustration.shot_plan" and d.get("status") == "skipped"]
