"""P7：四种图片/视频通道组合与云端参考图生产回归。"""
import base64
import json
from pathlib import Path
from types import SimpleNamespace

from app.services import (
    agency_scene_comfy as asc,
    character_reference,
    character_state_card,
    image_prompt_profiles as profiles,
    scene_reference,
    shot_references,
)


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


def _cloud_reference_setup(monkeypatch, tmp_path):
    _preset, state, base_image = _reference_settings(tmp_path, with_character=True)
    monkeypatch.setattr(shot_references.repo_meta, "load_user_state", lambda: state)
    monkeypatch.setattr(shot_references.repo_meta, "engine_repo_dir", lambda root, repo: Path(root) / repo)
    monkeypatch.setattr(scene_reference.scene_card, "build_scene_prompt", lambda card, **_kw: "room prompt")
    monkeypatch.setattr(
        shot_references.template_store, "get_template",
        lambda _id: (_ for _ in ()).throw(AssertionError("云端通道不得查本地模板")),
    )
    monkeypatch.setattr(
        scene_reference.workflow_submission, "submit_template",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("云端通道不得提交 ComfyUI")),
    )
    monkeypatch.setattr(
        character_reference.comfyui_client, "upload_image",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("云端通道不得上传 ComfyUI")),
    )
    state_card = {
        "name": "Alice", "scene_key": "scene-0",
        "identity": {"base_image": str(base_image)}, "wardrobe": "",
    }
    monkeypatch.setattr(character_state_card, "extract_state_card", lambda *a, **k: dict(state_card))
    monkeypatch.setattr(character_state_card, "state_hash", lambda _card: "state-hash")
    monkeypatch.setattr(character_state_card, "build_state_scene", lambda *a, **k: {})
    monkeypatch.setattr(profiles, "generate_result", lambda *a, **k: {"prompt": "alice prompt"})
    plan = SimpleNamespace(scene_cards={"scene-0": {
        "scene_key": "scene-0", "actors_present": ["Alice"], "window": "她在门口站定。",
    }})
    return plan, base_image


def test_p7_cloud_image_references_use_cloud_api_not_comfyui(monkeypatch, tmp_path):
    plan, base_image = _cloud_reference_setup(monkeypatch, tmp_path)
    calls: list[tuple] = []

    def fake_generate(base_url, api_key, model, prompt, **kwargs):
        calls.append(("text2img", base_url, api_key, model, prompt, kwargs))
        return "data:image/png;base64," + base64.b64encode(b"cloud-room").decode()

    def fake_generate_with_images(base_url, api_key, model, prompt, images, **kwargs):
        calls.append(("img2img", base_url, api_key, model, prompt, images))
        return "data:image/png;base64," + base64.b64encode(b"cloud-alice").decode()

    monkeypatch.setattr(shot_references.image_gen, "generate", fake_generate)
    monkeypatch.setattr(shot_references.image_gen, "generate_with_images", fake_generate_with_images)
    cloud = {
        "base_url": "https://cloud.example/v1", "api_key": "fixture-key", "model": "cloud-image",
        "size": "1024x1024", "quality": "high", "proxy": "",
    }
    scenes, characters, warnings = shot_references.prepare_shot_references(
        {}, "repo-1", plan, direct_video=True, cloud_image=cloud,
    )

    assert not warnings
    assert [call[0] for call in calls] == ["text2img", "img2img"]
    assert all(call[1] == "https://cloud.example/v1" and call[2] == "fixture-key"
               and call[3] == "cloud-image" for call in calls)
    assert calls[1][5] == [str(base_image)]
    assert scenes["scene-0"]["status"] == "generated"
    assert scenes["scene-0"]["channel"] == "cloud"
    assert Path(scenes["scene-0"]["image_path"]).read_bytes() == b"cloud-room"
    assert characters["scene-0:Alice"]["status"] == "generated"
    assert characters["scene-0:Alice"]["channel"] == "cloud"
    assert Path(characters["scene-0:Alice"]["image_path"]).read_bytes() == b"cloud-alice"
    assert json.loads(Path(scenes["scene-0"]["image_path"]).with_suffix(".json").read_text(
        encoding="utf-8"))["channel"] == "cloud"
    assert json.loads(Path(characters["scene-0:Alice"]["image_path"]).with_suffix(".json").read_text(
        encoding="utf-8"))["channel"] == "cloud"
    assert "fixture-key" not in json.dumps([scenes, characters, warnings], ensure_ascii=False)


def test_p7_cloud_image_reference_without_model_fails_without_local_fallback(monkeypatch, tmp_path):
    plan, _base_image = _cloud_reference_setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        shot_references.image_gen, "generate",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("缺模型不得调用云端")),
    )
    monkeypatch.setattr(
        shot_references.image_gen, "generate_with_images",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("缺模型不得调用云端")),
    )

    scenes, characters, warnings = shot_references.prepare_shot_references(
        {}, "repo-1", plan, direct_video=True,
        cloud_image={"base_url": "https://cloud.example/v1", "api_key": "", "model": ""},
    )

    assert scenes["scene-0"]["status"] == "failed"
    assert scenes["scene-0"]["channel"] == "cloud"
    assert "禁止回落本地 ComfyUI" in scenes["scene-0"]["error"]
    assert characters["scene-0:Alice"]["status"] == "failed"
    assert characters["scene-0:Alice"]["channel"] == "cloud"
    assert "禁止回落本地 ComfyUI" in characters["scene-0:Alice"]["error"]
    assert any("场景 scene-0 参考图失败" in warning for warning in warnings)
    assert any("角色 Alice" in warning for warning in warnings)


def test_p7_cloud_reference_does_not_reuse_local_channel_cache(monkeypatch, tmp_path):
    base = tmp_path / "base.png"
    base.write_bytes(b"base")
    card = {"name": "Alice", "scene_key": "scene-0", "identity": {"base_image": str(base)},
            "state_hash": "h"}
    dest = tmp_path / "Alice.png"
    dest.write_bytes(b"local")
    character_reference._write_cache(
        dest, name="Alice", template_id="local-tpl", prompt="alice prompt",
        base_image=str(base), state_hash="h",
    )
    calls: list[str] = []

    def renderer(prompt, base_image):
        calls.append(prompt)
        return b"cloud"

    result = character_reference.generate_character_reference(
        card, prompt="alice prompt", template_id="cloud:model", url="", out_dir=tmp_path,
        renderer=renderer, channel="cloud",
    )

    assert calls == ["alice prompt"]
    assert result.status == "generated"
    assert dest.read_bytes() == b"cloud"
    assert json.loads(dest.with_suffix(".json").read_text(encoding="utf-8"))["channel"] == "cloud"


def _channel_requests(monkeypatch, ctx_extra, *, emitted=None, caps=None):
    text = "她站在门口。\n\n她走到沙发前坐下。"
    anchors = [
        {"anchor": "她站在门口。", "shot_type": "cut", "original_index": 0, "score": 80},
        {"anchor": "她走到沙发前坐下。", "shot_type": "cut", "original_index": 1, "score": 80},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 6,
        **ctx_extra,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}
    sink = emitted if emitted is not None else []
    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""), "request_prompt": "img",
        "request_actors": [], "motion": 1, "plan_retargeted": False})
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda *a, **k: {
        "narrative": text, "actors": [], "rating": "sfw", "aspect_ratio": "9:16",
        "composition": "中景"})
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": "img", "motion": motion, "actors": [], "anchor": t["requested_anchor"],
        "scene_spec": spec,
        "video_config": {"base_url": "http://x", "model": "h3", "size": "9:16", "proxy": ""}})
    monkeypatch.setattr(asc, "_video_caps_for",
                        lambda _ctx: {"duration": 6} if caps is None else caps)
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit",
                        lambda _ctx, event, **kw: sink.append((event, kw)))
    return asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )


def test_p7_scene_linked_passes_cloud_image_channel_to_reference_production(monkeypatch):
    captured: dict = {}

    def fake_prepare(ctx, repo_id, plan, **kwargs):
        captured.update(kwargs)
        return {}, {}, []

    monkeypatch.setattr(shot_references, "prepare_shot_references", fake_prepare)
    requests = _channel_requests(monkeypatch, {
        "template_disabled_slots": ["text2img"],
        "gen_base": "https://api.example/v1", "gen_key": "fixture-key",
        "gen_model": "cloud-image", "gen_proxy": "http://127.0.0.1:7890",
        "size": "1024x1536", "image_quality": "medium",
    }, caps={"duration": 6, "reference_slots": 3})
    assert len(requests) == 2
    assert all(request["image_channel"] == "cloud" and "video_channel" not in request
               for request in requests)
    assert captured["cloud_image"] == {
        "base_url": "https://api.example/v1", "api_key": "fixture-key",
        "model": "cloud-image", "proxy": "http://127.0.0.1:7890",
        "size": "1024x1536", "quality": "medium",
    }


def test_p7_scene_linked_mixed_image_slots_share_cloud_channel_and_warn_missing_model(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(
        shot_references, "prepare_shot_references",
        lambda ctx, repo_id, plan, **kwargs: captured.append(kwargs) or ({}, {}, []),
    )
    for disabled in (["img2img"], ["reference"], ["text2img", "img2img", "reference"]):
        emitted: list[tuple] = []
        requests = _channel_requests(monkeypatch, {
            "template_disabled_slots": disabled,
            "gen_base": "https://api.example/v1", "gen_model": "cloud-image",
        }, emitted=emitted, caps={"duration": 6, "reference_slots": 3})
        assert requests and all(request["image_channel"] == "cloud" for request in requests)
        assert captured[-1]["cloud_image"]["model"] == "cloud-image"
        assert not any("云端生图模型" in str(kw.get("warning") or "") for _e, kw in emitted)

        emitted_missing: list[tuple] = []
        _channel_requests(monkeypatch, {"template_disabled_slots": disabled},
                          emitted=emitted_missing, caps={"duration": 6, "reference_slots": 3})
        assert captured[-1]["cloud_image"]["model"] == ""
        slot_warnings = [kw for event, kw in emitted_missing if event == "illustration.slot_channel"]
        assert any("云端生图模型" in str(kw.get("warning") or "") for kw in slot_warnings)


def test_p7_scene_linked_both_channels_cloud_passes_image_config_and_warns_both(monkeypatch):
    captured: dict = {}
    monkeypatch.setattr(
        shot_references, "prepare_shot_references",
        lambda ctx, repo_id, plan, **kwargs: captured.update(kwargs) or ({}, {}, []),
    )
    emitted: list[tuple] = []
    requests = _channel_requests(monkeypatch, {
        "template_disabled_slots": ["text2img", "video"],
        "gen_base": "https://api.example/v1", "gen_model": "cloud-image",
        "vid_base": "https://video.example/v1", "vid_model": "cloud-video",
    }, emitted=emitted, caps={"duration": 6, "reference_slots": 3})
    assert all(request["image_channel"] == "cloud" and request["video_channel"] == "cloud"
               for request in requests)
    assert captured["cloud_image"]["model"] == "cloud-image"
    assert not any("云端" in str(kw.get("warning") or "") for event, kw in emitted
                   if event == "illustration.slot_channel")
