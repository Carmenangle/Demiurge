"""T8 全局模式离线冒烟：已认可 11 镜正文 → 分镜 → 逐镜提示词 → wire 观测。

零网络、零付费、零媒体生成：判据与逐镜编写均回放已认可产物，生产编排/纯编译/
SSE 编码照常执行。默认输出一份 JSON，包含 T6/T9/T3 与 T15-b fixture 对齐结论。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from app.services import (  # noqa: E402
    agency_scene_comfy as asc,
    agent_agency,
    agent_stream,
    chat_stream_protocol as protocol,
    image_prompt_profiles as profiles,
    nsfw_coverage,
    preset_store,
    repo_meta,
    roleplay_turn,
    run_trace,
    scene_illustration,
    shot_audit,
    shot_plan,
)
import probe_shot_plan as probe  # noqa: E402

DEFAULT_SOURCE = ROOT / "_tmp" / "shot_plan_v5_154.json"
DEFAULT_FIXTURE = ROOT / "frontend" / "src" / "api" / "__fixtures__" / "b1_illustrate_request.json"
EXPECTED_SOURCE_SHA256 = "f0e5f10f4874f08bc6ae689d8bab5e43df381ee53c844e6759e0b2046da7d922"
EXPECTED_FIXTURE_SHA256 = "67d0604825e4460af94a19cf6ab4d6bfad66f9dedb487d2d692733cddc4dd445"
SHOT_TYPES = frozenset({"establish", "cut", "move", "move_single"})
ACTIVATION_FIELDS = ("video_mode", "shot_sequence_id")
CORE_WIRE_FIELDS = (
    "video_mode", "shot_sequence_id", "shot_index", "shot_total", "shot_type",
    "shot_duration_s", "image_key",
)
STRING_WIRE_FIELDS = ("video_mode", "shot_sequence_id", "shot_type", "image_key")
NUMBER_WIRE_FIELDS = ("shot_index", "shot_total", "shot_duration_s")
MOVE_ONLY_FIELDS = frozenset({"incoming_shot_index", "incoming_shot_type", "bridge_prev_slot"})
NON_SHOT_FIXTURE_FIELDS = frozenset({
    "first_frame_desc", "last_frame_desc", "prev_tail_desc", "last_frame_url", "batch_index",
})
# ordered SSE 通道用 anchor_offset 切正文 delta，事件本身**不带** offset
# （`_ordered_illustration_events` 的语义，单测 `test_插画槽事件位于锚点且前后文本不丢失`
# 已锁定）；fixture 是 streamed 通道产物，故 offset 对 ordered 不适用。
ORDERED_CHANNEL_ABSENT = frozenset({"offset"})


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_verified_json(path: Path, expected_sha256: str = "") -> dict:
    digest = sha256_file(path)
    if expected_sha256 and digest != expected_sha256:
        raise ValueError(f"{path.name} sha256 漂移：{digest} != {expected_sha256}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} 顶层必须是对象")
    return payload


def validate_replay(payload: Mapping[str, Any]) -> None:
    story = str(payload.get("story") or "")
    anchors = payload.get("anchors")
    shots = payload.get("shots")
    if not story.strip() or not isinstance(anchors, list) or not isinstance(shots, list):
        raise ValueError("认可回放包缺少 story/anchors/shots")
    if len(anchors) != 11 or len(shots) != 11:
        raise ValueError(f"认可回放包应为 11 镜，实际 anchors={len(anchors)} shots={len(shots)}")
    if any(not isinstance(item, Mapping) or not str(item.get("anchor") or "").strip() for item in anchors):
        raise ValueError("认可回放包含空锚点")


@contextmanager
def offline_guard() -> Iterator[None]:
    def blocked(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("T8 offline guard：禁止网络/LLM 调用")

    with (
        patch.object(socket.socket, "connect", blocked),
        patch.object(socket.socket, "connect_ex", blocked),
        patch.object(socket, "create_connection", blocked),
        patch("app.services.llm.chat", blocked),
    ):
        yield


@contextmanager
def capture_trace(events: list[dict]) -> Iterator[None]:
    with patch.object(run_trace, "emit", lambda _ctx, event, **data: events.append({"event": event, **data})):
        yield


def resolve_preset(args: argparse.Namespace, payload: Mapping[str, Any]) -> tuple[str, str]:
    if args.no_preset:
        return "", ""
    settings = (repo_meta.load_user_state() or {}).get("settings") or {}
    recorded = str(((payload.get("meta") or {}).get("judge") or {}).get("preset") or "")
    return (
        str(args.preset_dir or settings.get("presetDir") or "").strip(),
        str(args.preset_name or settings.get("activePresetName") or recorded).strip(),
    )


def preset_identity(preset_dir: str, preset_name: str) -> dict:
    path = preset_store._path(preset_dir, preset_name) if preset_dir and preset_name else None
    return {
        "name": preset_name,
        "configured": bool(preset_dir and preset_name),
        "file_name": path.name if path else "",
        "sha256": sha256_file(path) if path and path.is_file() else "",
    }


def _base_spec(payload: Mapping[str, Any]) -> dict:
    spec = dict((payload.get("meta") or {}).get("spec") or {})
    spec["rating"] = "nsfw"
    spec.setdefault("viewpoint", "first_person")
    return spec


def compile_offline(
    payload: Mapping[str, Any],
    *,
    preset_dir: str,
    preset_name: str,
    profile: str = "anima_tags",
    cloud_channels: bool = True,
) -> dict:
    validate_replay(payload)
    story = str(payload["story"])
    anchors = [dict(item) for item in payload["anchors"]]
    source_shots = [dict(item) for item in payload["shots"]]
    spec = _base_spec(payload)
    status = (payload.get("meta") or {}).get("status") or {}
    present = str(status.get("在场") or "")
    plan: dict[str, Any] = {
        "aspect_ratio": str(spec.get("aspect_ratio") or "16:9"),
        "subjects": [],
        "visual_facts": [],
        "art_direction": "",
        "camera": str(spec.get("camera") or ""),
        "composition": str(spec.get("composition") or ""),
        "action_sequence": [],
        "profile_prompt": "",
    }
    sig = {
        "visible_story": story,
        "present": present,
        "locale": str(spec.get("locale") or ""),
        "wardrobe": str(spec.get("wardrobe") or ""),
        "image_rating": "nsfw",
        "at_climax": True,
        "character_encounter": False,
        # 真实 writeback 的 sig 恒带此键（`_wb_comfy_scene_spec` 直接下标读取）。
        "encounter_narrative": "",
        "encounter_facts": [],
    }
    pool = {
        "known": list(spec.get("actors") or []),
        "actor_values": [],
        "absent": [],
        "climax_paragraph": "",
        "request_actors": [],
        "request_appearance": "",
        "scene_text": story,
    }
    ctx: dict[str, Any] = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t8-offline",
        "video_duration_hint": int(payload.get("total_duration_s") or 0),
        "shot_fragment_merge_seconds": shot_plan.MAIN_SHOT_MAX_SECONDS,
        "template_disabled_slots": ["text2img", "video"] if cloud_channels else [],
        "reference_form_override": "local",
        "chat_base": "https://offline.invalid/v1",
        "chat_key": "offline",
        "chat_model": "recorded-approved-prompts",
        "preset_dir": preset_dir,
        "preset_name": preset_name,
        "user_name": str(spec.get("narrator") or ""),
        "prompt_profile": profile,
        "gen_base": "offline",
        "gen_model": "offline",
        "vid_base": "offline",
        "vid_model": "MiniMax H3",
    }
    prepared_outputs: list[list[dict]] = []
    plans: list[Any] = []
    profile_diagnostics: list[dict] = []
    trace_events: list[dict] = []
    counters = {"target": 0, "recorded_llm": 0}
    original_prepare = shot_plan.prepare_storyboard_anchors
    original_build = shot_plan.build_shot_plan
    original_generate = profiles.generate

    def capture_prepare(*args: Any, **kwargs: Any) -> list[dict]:
        result = original_prepare(*args, **kwargs)
        prepared_outputs.append(result)
        return result

    def capture_build(*args: Any, **kwargs: Any) -> Any:
        result = original_build(*args, **kwargs)
        plans.append(result)
        return result

    def fake_target(_ctx: Any, _repo: Any, _plan: Any, _clean: Any, _sig: Any, _pool: Any,
                    *, prompt_override: str, motion: int, user_text: str = "",
                    anchor_override: str = "",
                    subjects_override: list | None = None, pose_facts_override: dict | None = None,
                    image_facts_override: list | None = None, expand_to_scene: bool = True) -> dict:
        index = counters["target"]
        counters["target"] += 1
        if index >= len(source_shots):
            raise RuntimeError(f"T8 target 调用越界：{index}")
        anchor = prepared_outputs[0][index]
        shot = source_shots[index]
        text = str(anchor.get("anchor") or anchor_override)
        actors = [str(name).strip() for name in shot.get("characters") or [] if str(name).strip()]
        appearance = probe._scoped_appearance(spec, actors)
        narrative = scene_illustration.illustration_scene_excerpt(
            story, text, expand_context=False,
        ) or text
        plan["profile_prompt"] = str(shot.get("image_prompt") or "")
        return {
            "requested_anchor": text,
            "request_prompt": str(shot.get("image_prompt") or ""),
            "request_actors": actors,
            "request_appearance": appearance,
            "scene_narrative": narrative,
            "plan_retargeted": False,
            "motion": motion,
            "frame_subjects": list(subjects_override or anchor.get("subjects") or []),
            "pose_facts": pose_facts_override if pose_facts_override is not None else anchor.get("pose_facts"),
            "image_facts": list(image_facts_override or anchor.get("image_facts") or []),
            "appearance_sources": {},
            "subject_genders": {},
            "viewpoint": str(spec.get("viewpoint") or ""),
            "narrator": str(spec.get("narrator") or ""),
            "narrator_source": "recorded_replay",
        }

    def fake_chat(_base: str, _key: str, _model: str, _system: str, _user: str,
                  **_kwargs: Any) -> str:
        index = counters["recorded_llm"]
        counters["recorded_llm"] += 1
        if index >= len(source_shots):
            raise RuntimeError(f"T8  recorded prompt 回放越界：{index}")
        return str(source_shots[index].get("image_prompt") or "")

    def capture_generate(*args: Any, **kwargs: Any) -> str:
        diagnostics = kwargs.get("diagnostics")
        result = original_generate(*args, **kwargs)
        profile_diagnostics.append({
            "call_index": len(profile_diagnostics),
            "preset_status": str((diagnostics or {}).get("preset_status") or ""),
            "preset_error": str((diagnostics or {}).get("preset_error") or ""),
            "preset_delivered": bool((diagnostics or {}).get("preset_delivered")),
            "strategy": str((diagnostics or {}).get("strategy") or ""),
            "nsfw_coverage": (diagnostics or {}).get("nsfw_coverage"),
            "output_chars": len(result or ""),
        })
        return result

    def fake_env(_ctx: Any, _plan: Any, _sig: Any, _target: Any, scene_spec: dict,
                 *, motion: int) -> dict:
        return {
            "prompt": str(scene_spec.get("profile_prompt") or ""),
            "motion": motion,
            "actors": list(scene_spec.get("actors") or []),
            "anchor": str(scene_spec.get("anchor") or _target.get("requested_anchor") or ""),
            "scene_spec": scene_spec,
            "video_config": {
                "base_url": "offline",
                "model": "MiniMax H3",
                "size": str(scene_spec.get("aspect_ratio") or probe.VIDEO_SIZE),
                "proxy": "",
            },
        }

    with (
        offline_guard(),
        capture_trace(trace_events),
        patch.object(asc, "_wb_comfy_scene_target", fake_target),
        patch.object(asc, "_wb_comfy_illustrate_env", fake_env),
        patch.object(asc, "_profile_llm_fallback", lambda *_a, **_kw: ("", "offline_recorded_replay")),
        patch.object(asc._llm, "chat", fake_chat),
        patch.object(profiles, "generate", capture_generate),
        patch.object(shot_plan, "prepare_storyboard_anchors", capture_prepare),
        patch.object(shot_plan, "build_shot_plan", capture_build),
    ):
        requests = asc.build_shot_requests(
            ctx, "t8-replay", plan, story, sig, pool,
            primary_motion=int(spec.get("motion") or 0), user_text="",
        )
    # 源包仍是 11 锚点；C 三级定位会把「近似复制的幽灵 establish」去重，
    # 所以这里按**首轮 prepare 的实际存活数**校验，不再硬编码 11。
    if (
        not requests
        or not prepared_outputs
        or len(requests) != len(prepared_outputs[0])
        or len(plans) < 2
    ):
        raise RuntimeError(
            f"T8 生产构建未完成：requests={len(requests)} "
            f"prepared={len(prepared_outputs)} "
            f"prepared0={len(prepared_outputs[0]) if prepared_outputs else 0} "
            f"plans={len(plans)}"
        )
    prepared = prepared_outputs[0]
    pre_plan, final_plan = plans[0], plans[1]
    audit = shot_audit.audit_plan_items(pre_plan, prepared)
    t3_warnings = [str(item) for item in final_plan.warnings if "体检 blocker" in str(item)]
    return {
        "requests": requests,
        "prepared_anchors": prepared,
        "pre_plan": pre_plan,
        "final_plan": final_plan,
        "audit": audit,
        "t3_warnings": t3_warnings,
        "profile_diagnostics": profile_diagnostics,
        "trace_events": trace_events,
        "counters": counters,
        "spec": spec,
    }


def build_records(requests: Sequence[dict], story: str) -> list[dict]:
    recs: list[dict] = []
    for index, request in enumerate(requests):
        anchor = str(request.get("anchor") or "")
        offset = scene_illustration.illustration_anchor_offset(story, anchor)
        if offset is None:
            offset = story.find(anchor)
        recs.append(roleplay_turn._illustrate_rec(
            request, repo_id="t8-replay", turn=1, turn_id="t8-offline",
            anchor_offset=max(0, int(offset)), index=index,
        ))
    roleplay_turn._link_shot_moves(recs)
    return recs


def encode_actual(recs: Sequence[dict], story: str) -> dict[str, list[dict]]:
    sink = [
        wire for event in agent_agency._streamed_illustration_events(list(recs))
        if (wire := protocol.encode_event(event)) is not None and wire.get("type") == "illustrate_request"
    ]
    ordered = [
        wire for event in agent_stream._ordered_illustration_events(story, list(recs))
        if (wire := protocol.encode_event(event)) is not None and wire.get("type") == "illustrate_request"
    ]
    return {"streamed": sink, "ordered": ordered}


def same_sequence_wire(left: Sequence[Mapping[str, Any]], right: Sequence[Mapping[str, Any]]) -> bool:
    if len(left) != len(right):
        return False
    fields = (
        *CORE_WIRE_FIELDS, "image_channel", "video_channel", "incoming_shot_index",
        "incoming_shot_type", "bridge_prev_slot", "video_prompt", "transition_video_prompt", "id",
    )
    return all(
        all((a.get("data") or {}).get(field) == (b.get("data") or {}).get(field) for field in fields)
        for a, b in zip(left, right)
    )


def fixture_roundtrip(fixture: Mapping[str, Any]) -> dict:
    event = (fixture.get("events") or [{}])[0]
    expected = dict(event.get("data") or {})
    rec = dict(expected)
    rec["anchor_offset"] = max(0, int(rec.pop("offset", 0) or 0))
    encoded = [
        wire for item in agent_agency._streamed_illustration_events([rec])
        if (wire := protocol.encode_event(item)) is not None and wire.get("type") == "illustrate_request"
    ]
    actual = encoded[0].get("data") if encoded else {}
    return {
        "matches": actual == expected,
        "missing": sorted(set(expected) - set(actual)),
        "extra": sorted(set(actual) - set(expected)),
        "actual": actual,
    }


def wire_report(actual_wires: Sequence[Mapping[str, Any]], fixture: Mapping[str, Any]) -> dict:
    fixture_data = dict((fixture.get("events") or [{}])[0].get("data") or {})
    fixture_keys = set(fixture_data)
    per_shot: list[dict] = []
    for wire in actual_wires:
        missing = [field for field in CORE_WIRE_FIELDS if field not in wire]
        wrong_types: list[str] = []
        for field in STRING_WIRE_FIELDS:
            if field in wire and (not isinstance(wire[field], str) or not wire[field]):
                wrong_types.append(field)
        for field in NUMBER_WIRE_FIELDS:
            value = wire.get(field)
            if field in wire and (isinstance(value, bool) or not isinstance(value, (int, float))):
                wrong_types.append(field)
        if wire.get("shot_type") not in SHOT_TYPES:
            wrong_types.append("shot_type")
        fixture_missing = sorted(fixture_keys - set(wire))
        non_applicable = MOVE_ONLY_FIELDS | NON_SHOT_FIXTURE_FIELDS | ORDERED_CHANNEL_ABSENT
        per_shot.append({
            "shot_index": wire.get("shot_index"),
            "isShotSequence": wire.get("video_mode") == "shots" and bool(wire.get("shot_sequence_id")),
            "missing_required": missing,
            "wrong_types": sorted(set(wrong_types)),
            "fixture_missing": fixture_missing,
            "unexpected_fixture_missing": [field for field in fixture_missing if field not in non_applicable],
            "image_channel": wire.get("image_channel"),
            "video_channel": wire.get("video_channel"),
        })
    totals = {int(wire.get("shot_total") or 0) for wire in actual_wires}
    return {
        "frontend_predicate": 'videoMode === "shots" && !!shotSequenceId',
        "activation_fields": list(ACTIVATION_FIELDS),
        "core_fields": list(CORE_WIRE_FIELDS),
        "fixture_fields": sorted(fixture_keys),
        "all_activation_present": all(item["isShotSequence"] for item in per_shot),
        "all_core_present": all(not item["missing_required"] for item in per_shot),
        "all_types_valid": all(not item["wrong_types"] for item in per_shot),
        "all_fixture_applicable_present": all(not item["unexpected_fixture_missing"] for item in per_shot),
        "shot_total_consistent": len(totals) == 1 and next(iter(totals), 0) > 0,
        "establish_preserved": any(wire.get("shot_type") == "establish" for wire in actual_wires),
        "per_shot": per_shot,
    }


def _video_of(request: Mapping[str, Any]) -> Mapping[str, Any]:
    video = request.get("video_request")
    if not isinstance(video, Mapping):
        video = request.get("transition_video_request")
    return video if isinstance(video, Mapping) else {}


def build_report(
    payload: Mapping[str, Any],
    fixture: Mapping[str, Any],
    compiled: Mapping[str, Any],
    *,
    source_path: Path,
    fixture_path: Path,
    preset_dir: str,
    preset_name: str,
) -> dict:
    requests = list(compiled["requests"])
    story = str(payload["story"])
    recs = build_records(requests, story)
    encoded = encode_actual(recs, story)
    roundtrip = fixture_roundtrip(fixture)
    # `encode_event` 返回 {type, protocol, version, data}；字段在 data 里。
    # `wire_report` 的合同是「扁平 data」（单测也按扁平传），这里必须拆壳。
    wire = wire_report(
        [dict(item.get("data") or {}) for item in encoded["ordered"]], fixture,
    )
    diagnostics = list(compiled["profile_diagnostics"])
    audit = compiled["audit"]
    shots: list[dict] = []
    for index, request in enumerate(requests):
        diag = diagnostics[index] if index < len(diagnostics) else {}
        scene_spec = request.get("scene_spec") or {}
        image_prompt = str(request.get("prompt") or "")
        video = _video_of(request)
        submit = video.get("submit") or {}
        narrative = str(scene_spec.get("narrative") or "")
        coverage = nsfw_coverage.coverage(narrative, image_prompt)
        process_coverage = nsfw_coverage.process_coverage(
            narrative, str(submit.get("prompt") or ""))
        audit_shot = audit["shots"][index] if index < len(audit["shots"]) else {}
        shots.append({
            "shot_index": index,
            "shot_type": request.get("shot_type"),
            "duration_s": request.get("shot_duration_s"),
            "anchor": request.get("anchor"),
            "narrative": narrative,
            "state_fact_backfills": list(
                scene_spec.get("state_fact_backfills") or []),
            "image_prompt": image_prompt,
            "video_prompt": str(submit.get("prompt") or ""),
            "video_params": {
                "model": submit.get("model"),
                "size": submit.get("size"),
                "duration": submit.get("duration"),
                "images": list(submit.get("images") or []),
            },
            "preset_status": diag.get("preset_status") or "not_observed",
            "preset_error": diag.get("preset_error") or "",
            "preset_delivered": bool(diag.get("preset_delivered")),
            "profile_strategy": diag.get("strategy") or "",
            # 两档口径：图片链=state，视频链=process（混在一起会把「图片不该写过程
            # 动作」误判成缺陷）。
            "nsfw_coverage": coverage,
            "nsfw_process_coverage": process_coverage,
            "nsfw_coverage_reported": diag.get("nsfw_coverage"),
            "shot_audit": audit_shot,
        })
    blocker_codes = Counter(
        issue["code"] for shot in audit["shots"] for issue in shot["issues"]
        if issue["severity"] == "blocker"
    )
    state_missing = Counter(
        code for shot in shots for code in shot["nsfw_coverage"]["missing"])
    process_missing = Counter(
        code for shot in shots for code in shot["nsfw_process_coverage"]["missing"])
    preset_codes = Counter(str(shot["preset_status"]) for shot in shots)
    t3_trace = [
        event for event in compiled["trace_events"]
        if event.get("event") in {
            "illustration.shot_profile_llm", "illustration.shot_plan",
            "illustration.slot_channel",
            # C 三级定位：relocated / missing 的落槽证据
            "illustration.slot",
        }
    ]
    t3_integrated = len(compiled["t3_warnings"]) == int(audit["summary"]["blockers"])
    preset_ok = all(
        shot["preset_status"] == ("assembled" if preset_dir and preset_name else "no_preset_configured")
        for shot in shots
    )
    channels_consistent = same_sequence_wire(encoded["streamed"], encoded["ordered"])
    critical_ok = all(
        (
            bool(shots) and len(shots) == len(compiled["prepared_anchors"]),
            all(shot["image_prompt"] and shot["video_prompt"] for shot in shots),
            all("nsfw_coverage" in diag for diag in diagnostics),
            preset_ok,
            t3_integrated,
            wire["all_activation_present"],
            wire["all_core_present"],
            wire["all_types_valid"],
            wire["all_fixture_applicable_present"],
            wire["shot_total_consistent"],
            wire["establish_preserved"],
            roundtrip["matches"],
            channels_consistent,
        )
    )
    judge = (payload.get("meta") or {}).get("judge") or {}
    return {
        "schema": "demiurge.t8-offline-smoke.v1",
        "critical_ok": critical_ok,
        "safety": {
            "network_calls": 0,
            "paid_llm_calls": 0,
            "recorded_prompt_replays": int(compiled["counters"]["recorded_llm"]),
            "comfyui_submit": False,
            "image_generated": False,
            "video_generated": False,
            "ffmpeg_merge": False,
        },
        "replay": {
            "source_file": source_path.name,
            "source_sha256": sha256_file(source_path),
            "story_sha256": hashlib.sha256(story.encode("utf-8")).hexdigest(),
            "fixture_file": str(fixture_path.relative_to(ROOT)).replace("\\", "/"),
            "fixture_sha256": sha256_file(fixture_path),
            "preset": preset_identity(preset_dir, preset_name),
            "recorded_judge": {
                "model": judge.get("model"),
                "preset": judge.get("preset"),
                "anchor_count": judge.get("anchor_count"),
                "coverage": judge.get("coverage"),
            },
            "criterion_mode": "recorded_approved_anchor_replay",
        },
        "summary": {
            "shots": len(shots),
            "source_shots": len(payload["anchors"]),
            "deduped_shots": len(payload["anchors"]) - len(shots),
            "scenes": audit["summary"]["scenes"],
            "blockers": audit["summary"]["blockers"],
            "blocker_codes": dict(blocker_codes),
            "warns": audit["summary"]["warns"],
            "nsfw_state": {
                "written": sum(int(shot["nsfw_coverage"]["written"]) for shot in shots),
                "kept": sum(int(shot["nsfw_coverage"]["kept"]) for shot in shots),
                "missing_codes": dict(state_missing),
            },
            "nsfw_process": {
                "written": sum(int(shot["nsfw_process_coverage"]["written"]) for shot in shots),
                "kept": sum(int(shot["nsfw_process_coverage"]["kept"]) for shot in shots),
                "missing_codes": dict(process_missing),
            },
            "state_fact_backfills": sum(
                len(shot["state_fact_backfills"]) for shot in shots),
            "preset_status": dict(preset_codes),
            "t3_integrated": t3_integrated,
            "wire_ok": wire["all_activation_present"] and wire["all_core_present"]
            and wire["all_types_valid"] and wire["all_fixture_applicable_present"],
            # streamed 与 ordered 两条 SSE 通道逐位一致（shot 序必须同序）。
            "wire_channels_consistent": channels_consistent,
            "fixture_roundtrip_ok": roundtrip["matches"],
        },
        "criterion": {
            "mode": "recorded_approved_anchor_replay",
            "input_anchors": len(payload["anchors"]),
            "prepared_anchors": len(compiled["prepared_anchors"]),
            "network_calls": 0,
        },
        "plan_warnings": list(compiled["final_plan"].warnings),
        "t3_warnings": list(compiled["t3_warnings"]),
        "shot_audit": audit,
        "wire": wire,
        "fixture_roundtrip": roundtrip,
        "trace_observations": t3_trace,
        "shots": shots,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="T8 全局模式 11 镜离线冒烟（零网络/零媒体）")
    parser.add_argument("--source", default=str(DEFAULT_SOURCE))
    parser.add_argument("--fixture", default=str(DEFAULT_FIXTURE))
    parser.add_argument("--out", default=str(ROOT / "_tmp" / "t8_offline_smoke.json"))
    parser.add_argument("--preset-dir", default="")
    parser.add_argument("--preset-name", default="")
    parser.add_argument("--no-preset", action="store_true")
    parser.add_argument("--profile", default="anima_tags")
    parser.add_argument("--local-channels", action="store_true", help="不写 cloud 通道标记")
    args = parser.parse_args()
    source_path = Path(args.source)
    fixture_path = Path(args.fixture)
    payload = load_verified_json(source_path, EXPECTED_SOURCE_SHA256)
    fixture = load_verified_json(fixture_path, EXPECTED_FIXTURE_SHA256)
    preset_dir, preset_name = resolve_preset(args, payload)
    compiled = compile_offline(
        payload, preset_dir=preset_dir, preset_name=preset_name,
        profile=args.profile, cloud_channels=not args.local_channels,
    )
    report = build_report(
        payload, fixture, compiled, source_path=source_path, fixture_path=fixture_path,
        preset_dir=preset_dir, preset_name=preset_name,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = report["summary"]
    print(
        f"T8 offline smoke：shots={summary['shots']} blockers={summary['blockers']} "
        f"preset={summary['preset_status']} wire_ok={summary['wire_ok']} "
        f"fixture_ok={summary['fixture_roundtrip_ok']} critical_ok={report['critical_ok']}",
        flush=True,
    )
    print(f"报告：{out}", flush=True)
    return 0 if report["critical_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
