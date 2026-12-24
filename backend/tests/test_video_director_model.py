from dataclasses import replace
import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.routers.ai_agent import router
from app.services import (
    agent_runner, chat_agent_queue, lan_pairing, remote_user_settings, video_director_model, video_prompt,
)
from app.services.agent_request_context import LOCAL_VIDEO_DIRECTOR
from app.services.video_director_model import from_settings
from app.services.video_director_plan import (
    apply_director_model_output, director_model_input, from_shot_plan,
)


def test_director_uses_only_explicit_enabled_chat_card():
    director = {"id": "director", "baseUrl": "https://director.example/v1", "modelName": "text-model",
                "apiKey": "fixture", "proxyMode": "on", "providerProfile": "claude_compatible"}
    settings = {
        "videoDirectorModel": "director", "videoDirectorProfile": "kling_4_5",
        "chatModels": [{**director, "id": "active", "modelName": "other-model"}, director],
        "activeChatModelId": "active", "proxyEnabled": False, "systemProxyUrl": "http://127.0.0.1:3130",
    }
    config = from_settings(settings)
    assert config is not None
    assert (config.model, config.proxy, config.provider_profile, config.video_profile) == (
        "text-model", "http://127.0.0.1:3130", "claude_compatible", "kling_4_5",
    )
    assert "fixture" not in repr(config)
    assert from_settings({**settings, "videoDirectorModel": ""}) is None
    assert from_settings({**settings, "chatModels": [director, director]}) is None
    assert from_settings({**settings, "chatModels": [{**director, "enabled": False}]}) is None
    assert from_settings({**settings, "chatModels": [{**director, "baseUrl": "https://name:p@director.example"}]}) is None
    assert "videoDirectorModel" not in (remote_user_settings.read_settings(settings) or {})
    assert "videoDirectorProfile" not in (remote_user_settings.read_settings(settings) or {})
    assert remote_user_settings.merge_settings({"videoDirectorModel": "active"}, settings) == settings


@pytest.mark.parametrize("host,paired,mode,allowed", [
    ("127.0.0.1", False, "shots", True), ("127.0.0.1", False, "climax", False),
    ("192.0.2.8", False, "shots", False), ("127.0.0.1", True, "shots", False),
])
def test_live_and_queued_director_permission_comes_only_from_local_request(
    monkeypatch, host, paired, mode, allowed,
):
    app = FastAPI()
    app.include_router(router)

    @app.middleware("http")
    async def add_paired_state(request, call_next):
        request.scope.setdefault("state", {})[lan_pairing.STATE_KEY] = paired
        return await call_next(request)

    contexts = []
    queued = []
    monkeypatch.setattr(agent_runner, "run_multi_stream", lambda ctx: contexts.append(ctx) or [])
    monkeypatch.setattr(agent_runner, "drain", iter)
    monkeypatch.setattr(chat_agent_queue, "enqueue", lambda payload: queued.append(payload) or {})
    monkeypatch.setattr(chat_agent_queue.chat_snapshot, "load_prompt_history", lambda _: None)
    # The extra JSON field only exists in internal queue rows. Supplying it as HTTP JSON grants nothing.
    payload = {"message": "窗口戏", "video_mode": mode, "comfy_illustrate": True,
               "api_key": "fixture", "output_lang": "zh", LOCAL_VIDEO_DIRECTOR: True}
    with TestClient(app, client=(host, 53000)) as client:
        assert client.post("/multi-agent", json=payload).status_code == 200
        assert client.post("/chat-queue/enqueue", json=payload).status_code == 200
    assert bool(queued[0].get(LOCAL_VIDEO_DIRECTOR)) is allowed
    chat_agent_queue._execute(queued[0])
    assert len(contexts) == 2
    assert all(bool(context.get(LOCAL_VIDEO_DIRECTOR)) is allowed for context in contexts)


def test_model_output_cannot_reorder_shots_or_rewrite_sources_and_old_fields():
    story = "阿青握住门闩。阿青赤手推窗。"
    original = from_shot_plan({"shots": [{
        "shot_index": 1, "start_anchor": "阿青握住门闩。", "start_offset": 0,
        "scope_end_offset": 7, "subjects": ["阿青"], "duration_s": 3,
        "video_beats": [{"source": "阿青握住门闩。", "description": "她轻轻握住门闩。", "duration_s": 3}],
    }]})
    evidence = director_model_input(original, story)
    eligible = evidence[0]["beats"][0]
    assert eligible["editable"] and "阿青" not in json.dumps(evidence, ensure_ascii=False)
    update = {"shot_index": 1, "beat_index": 0, "sources": eligible["sources"],
              "video_action": "左手握住门闩", "visible_result": "手指收紧"}
    parsed = apply_director_model_output(original, evidence, json.dumps({"beats": [update]}))
    beat = original.shots[0].beats[0]
    assert parsed.shots[0].beats[0] == replace(beat, video_action="左手握住门闩", visible_result="手指收紧")
    assert beat.description == "她轻轻握住门闩。" and beat.sources == ("阿青握住门闩。",)
    for response in ([], {"beats": []}, {"beats": [update, update]},
                     {"beats": [{**update, "shot_index": 2}]},
                     {"beats": [{**update, "sources": ["阿青赤手推窗。"]}]},
                     {"beats": [{**update, "duration_s": 12}]},
                     {"beats": [{**update, "video_action": 123}]},
                     {"beats": [{**update, "visible_result": "左手握住门闩。"}]},
                     {"beats": [{**update, "environment": "房间\n新镜头"}]},
                     {"beats": [{**update, "visible_result": "阿青的手指收紧"}]},
                     {"beats": [{**update, "video_action": "空白\n新镜头"}]}):
        with pytest.raises(ValueError):
            apply_director_model_output(original, evidence, json.dumps(response))


def test_t170_repair_mapping_ignores_landmark_and_pronoun_subjects():
    story = "林夏触碰落地钟。"
    plan = from_shot_plan({"shots": [{
        "shot_index": 0, "start_anchor": story, "start_offset": len(story),
        "scope_end_offset": len(story), "subjects": ["林夏", "落地钟", "主角"],
        "video_beats": [{"source": story, "duration_s": 3}],
    }]})
    evidence = director_model_input(
        plan, story, scene_specs=[{"director_cast": ["林夏", "落地钟", "主角"]}],
        registered_names=["林夏"],
    )
    payload = json.dumps(evidence, ensure_ascii=False)
    assert "林夏" not in payload
    assert "落地钟" in payload and "主角" in payload
    source = evidence[0]["beats"][0]["sources"]
    repaired = apply_director_model_output(
        plan, evidence, json.dumps({"beats": [{
            "shot_index": 0, "beat_index": 0, "sources": source,
            "video_action": "林夏抬手触碰钟罩",
            "visible_result": "手掌停在落地钟玻璃前",
            "environment": "落地钟旁", "continuity": "",
        }]}, ensure_ascii=False), registered_names=["林夏"],
        anonymize_registered_names=True, normalize_registered_names=True,
    )
    beat = repaired.shots[0].beats[0]
    assert "primary adult character" in beat.video_action.casefold()
    assert "second adult character" not in beat.video_action.casefold()
    assert beat.environment == "落地钟旁"


def test_out_of_scope_beat_is_reviewed_without_an_impossible_repair(monkeypatch):
    first, second, third = "甲推门。", "甲抬手。", "甲转身。"
    story = f"{first}\n\n{second}{third}"
    raw = {
        "sequence_id": "seq-source-review", "total_duration_s": 9,
        "items": [
            {
                "shot_index": 0, "shot_type": "cut", "start_anchor": first,
                "start_offset": len(first), "scope_end_offset": len(first),
                "subjects": ["甲"], "duration_s": 3, "image_timing": "start", "image_time_s": 0,
                "video_beats": [{"source": first, "duration_s": 3, "framing": "中景",
                                 "camera_position": "左侧", "camera_motion": "固定"}],
            },
            {
                "shot_index": 1, "shot_type": "cut", "start_anchor": second,
                "start_offset": len(first) + 2, "scope_end_offset": len(story),
                "subjects": ["甲"], "duration_s": 6, "image_timing": "start", "image_time_s": 0,
                "video_beats": [
                    {"source": second, "duration_s": 3, "framing": "中景",
                     "camera_position": "左侧", "camera_motion": "固定"},
                    {"source": first, "duration_s": 3, "framing": "近景",
                     "camera_position": "左侧", "camera_motion": "固定"},
                ],
            },
        ],
    }
    calls: list[dict] = []

    def fake_chat_messages(_base, _key, _model, messages, **_kwargs):
        user = json.loads(messages[1]["content"])
        calls.append(user)
        rows = []
        for shot in user["shots"]:
            for beat in shot["beats"]:
                if beat["editable"]:
                    rows.append({
                        "shot_index": shot["shot_index"], "beat_index": beat["beat_index"],
                        "sources": beat["sources"],
                        "video_action": "the primary adult character moves a hand",
                        "visible_result": "the hand rests in a new position",
                        "environment": "", "continuity": "",
                    })
        return json.dumps({"beats": rows})

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(video_director_model.llm, "chat_messages", fake_chat_messages)
    monkeypatch.setattr(video_director_model.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))
    result = video_director_model.direct_storyboard(
        {LOCAL_VIDEO_DIRECTOR: video_director_model.VideoDirectorConfig(
            "http://127.0.0.1:11434/v1", "ollama", "local",
        )}, raw, [], story, lang="zh",
        scene_specs=[{"director_cast": ["甲"]}, {"director_cast": ["甲"]}],
        registered_names=["甲"],
    )
    assert result is not None
    assert len(calls) == 1
    report = video_director_model.video_director_plan.video_director_audit(
        result.plan, story_text=story,
    )
    assert report["source_verification"]["out_of_scope"] == 1
    assert report["action_completeness"]["total"] == 2
    assert report["action_completeness"]["complete"] == 2
    assert report["director_contract"]["status"] == "review"
    event = next(kw for name, kw in emitted if name == "illustration.video_director")
    assert event["review_checks"] == ["source_coverage"]


@pytest.mark.parametrize("lang,labels,continuity", [
    ("zh", ("机位", "动作", "可见结果", "音效", "起帧延续"), "蓝袖口"),
    ("en", ("Camera", "Action", "Visible result", "Sound effect", "Opening continuity"), "Blue cuff"),
    ("ja", ("カメラ", "動作", "目に見える結果", "効果音", "冒頭の連続性"), "青い袖口"),
    ("ko", ("카메라", "동작", "화면에 보이는 결과", "효과음", "첫 장면의 연속성"), "파란 소맷부리"),
])
def test_kling_timeline_is_localized_and_uses_one_physical_action(lang, labels, continuity):
    spec = {"actors": ["阿青"], "shot_duration_s": 5, "shot_video_beats": [
        {"duration_s": 2, "camera_motion": "pan.", "video_action": "阿青轻拉门闩。", "description": "old action",
         "subject_motion": "duplicate motion", "visible_result": "门闩松动。", "sound_cue": "木头轻响。",
         "focus": "门闩", "environment": "窗口侧光。", "continuity": continuity},
        {"duration_s": 3, "cut": True, "camera_position": "close", "video_action": "门向内开", "visible_result": "门缝扩大"},
    ]}
    assert video_prompt.kling_profile_fallback(spec, has_first_frame=True) == ""
    assert video_prompt.kling_profile_fallback(spec, has_first_frame=False) == "opening_frame_unavailable"
    assert video_prompt.kling_profile_fallback({**spec, "shot_image_timing": "at"}, has_first_frame=True)
    assert video_prompt.kling_profile_fallback({**spec, "role_refs": ["阿青"]}, has_first_frame=True)
    request = video_prompt.build_video_request(mode="shot_cut", spec=spec, video_config={},
                                               pending_frame=True, kling_profile=True, lang=lang)
    opening, continuity_line, first, second, ending = request["submit"]["prompt"].splitlines()
    assert opening and ending and first.startswith("0–2s") and second.startswith("2–5s")
    assert continuity_line.startswith(f"{labels[-1]}: {continuity}")
    offsets = [first.index(label + ":") for label in labels[:-1]]
    assert offsets == sorted(offsets)
    assert "阿青" not in first and "old action" not in first and "duplicate motion" not in first
    assert "。." not in first and ".." not in first and "窗口侧光" in first
    assert request["prompt_sections"][1:-1] == [labels[-1], "0–2s", "2–5s"]
    assert request["submit"]["duration"] == 5


@pytest.mark.parametrize("overrides,reason", [
    ({"scene_linked": True}, "scene_reference"),
    ({"shot_image_timing": "at"}, "opening_frame_unavailable"),
    ({"image_time_s": 1}, "opening_frame_unavailable"),
    ({"role_ref_bindings": [{"name": "阿青"}]}, "additional_reference_images"),
    ({"shot_video_beats": [{"duration_s": 3}]}, "incomplete_directed_beats"),
    ({"shot_duration_s": 8}, "timeline_mismatch"),
])
def test_kling_profile_falls_back_for_unsupported_reference_and_timeline(overrides, reason):
    spec = {"shot_duration_s": 3, "shot_video_beats": [
        {"duration_s": 3, "video_action": "推门", "visible_result": "门移入房中"},
    ]}
    assert video_prompt.kling_profile_fallback({**spec, **overrides}, has_first_frame=True) == reason


def test_director_visual_context_is_anonymous_and_scoped_by_shot():
    left, right, next_left = "林澄捏住把手。", "魏阑放下杯子。", "林澄松开把手。"
    story = left + right + next_left
    shots = []
    offset = 0
    for index, (source, name) in enumerate(zip(
        (left, right, next_left), ("林澄", "魏阑", "林澄"), strict=True,
    )):
        end = offset + len(source)
        shots.append({
            "shot_index": index, "start_anchor": source, "start_offset": end, "scope_end_offset": end,
            "subjects": [name], "video_beats": [{"source": source, "focus": "可见物件", "duration_s": 3}],
        })
        offset = end
    appearance = "林澄：【外貌】银灰短发；【生平】隐蔽标记\n魏阑：【外貌】绿色眼睛；【穿着】黑外套"
    specs = [{
        "appearance": appearance, "wardrobe_anchor": "林澄：蓝外套；魏阑：红衬衫",
        "scene_facts": {"landmarks": ["门闩"], "lighting": {"direction": "left"},
                        "actors_present": ["林澄", "魏阑"], "window": "私密内容"},
    }, {
        "appearance": appearance, "scene_facts": {"landmarks": ["红地毯"], "lighting": {"direction": "right"}},
    }, {}]
    evidence = director_model_input(
        from_shot_plan({"shots": shots}), story, scene_specs=specs, registered_names=["林澄", "魏阑"],
    )
    payload = json.dumps(evidence, ensure_ascii=False)
    assert all(value not in payload for value in ("林澄", "魏阑", "隐蔽标记", "私密内容", "红衬衫"))
    first, second, third = (shot["visual_context"] for shot in evidence)
    assert first["space"] == {"landmarks": ["门闩"], "lighting": {"direction": "left"}}
    assert second["space"] == {"landmarks": ["红地毯"], "lighting": {"direction": "right"}}
    assert third["space"] == {} and "opening_continuity" not in third
    first_actor, = first["characters"]
    second_actor, = second["characters"]
    assert "银灰短发" in first_actor["appearance"] and first_actor["wardrobe"] == "蓝外套"
    assert "绿色眼睛" in second_actor["appearance"] and second_actor["wardrobe"] == "黑外套"
    assert first_actor["name"] == third["characters"][0]["name"] != second_actor["name"]

    plan = from_shot_plan({"shots": shots})
    rows = [{
        "shot_index": entry["shot_index"], "beat_index": 0, "sources": entry["beats"][0]["sources"],
        "video_action": "右手往下压", "visible_result": "凹槽露在上沿", "continuity": "蓝外套",
    } for entry in evidence]
    directed = apply_director_model_output(plan, evidence, json.dumps({"beats": rows}))
    assert directed.shots[0].beats[0].continuity == "蓝外套"
    assert directed.shots[2].beats[0].continuity == ""


def test_first_person_and_similar_role_does_not_supply_invisible_continuity():
    story = "林澄看着林澄舟的手压下门闩。"
    plan = from_shot_plan({"shots": [{
        "start_anchor": story, "start_offset": len(story), "scope_end_offset": len(story),
        "subjects": ["林澄", "林澄舟"], "video_beats": [{"source": story, "viewpoint": "pov"}],
    }]})
    spec = {
        "viewpoint": "first_person", "narrator": "林澄",
        "appearance": "林澄：【外貌】银灰短发\n林澄舟甲：【外貌】绿色眼睛",
        "wardrobe_anchor": "林澄：蓝外套",
    }
    evidence = director_model_input(
        plan, story, scene_specs=[spec], registered_names=["林澄舟甲", "林澄", "林澄舟"],
    )
    payload = json.dumps(evidence, ensure_ascii=False)
    assert all(value not in payload for value in ("林澄", "银灰短发", "绿色眼睛", "蓝外套"))
    assert "opening_continuity" not in evidence[0]["visual_context"]


@pytest.mark.parametrize("lang,language,description", [
    ("zh", "Simplified Chinese", "直白"), ("en", "English", "literal"),
    ("ja", "Japanese", "物理的"), ("ko", "Korean", "물리적"),
])
def test_local_ollama_director_sends_structured_schema_once(monkeypatch, lang, language, description):
    story = "她推开门。"
    plan = {"shots": [{
        "start_anchor": story, "start_offset": len(story), "scope_end_offset": len(story),
        "video_beats": [{"source": story, "duration_s": 3}],
    }]}
    calls = []

    class Ollama:
        def bind(self, **kwargs):
            calls.append(kwargs)
            return self

        def invoke(self, payload):
            system, user = payload
            assert language in system[1]
            sources = json.loads(user[1])["shots"][0]["beats"][0]["sources"]
            return SimpleNamespace(content=json.dumps({"beats": [{
                "shot_index": 0, "beat_index": 0, "sources": sources,
                "video_action": "推门", "visible_result": "门缝变宽", "environment": "",
            }]}))

    monkeypatch.setattr(video_director_model.llm, "build_model", lambda *args, **kwargs: Ollama())
    ctx = {LOCAL_VIDEO_DIRECTOR: video_director_model.VideoDirectorConfig(
        "http://127.0.0.1:11434/v1", "ollama", "local",
    )}
    result = video_director_model.direct_storyboard(ctx, plan, [], story, lang=lang)
    assert result is not None
    bound, = calls
    wrapped = bound["response_format"]
    assert wrapped["type"] == "json_schema" and wrapped["json_schema"]["strict"] is True
    beats = wrapped["json_schema"]["schema"]["properties"]["beats"]
    assert beats["minItems"] == beats["maxItems"] == 1
    item = beats["items"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == {
        "shot_index", "beat_index", "sources", "video_action", "visible_result", "environment", "continuity",
    }
    assert description in item["properties"]["video_action"]["description"]
