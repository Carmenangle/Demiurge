"""Storyboard director settings and a single passage-level model call."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from app.services import llm, repo_meta, request_guard, run_trace, video_director_plan
from app.services.agent_context_assembly import _illustration_appearance
from app.services.agent_contracts import CtxLike
from app.services.agent_request_context import LOCAL_VIDEO_DIRECTOR, _endpoint

KLING_PROFILE = "kling_4_5"

_LANGUAGE = {"zh": "Simplified Chinese", "en": "English", "ja": "Japanese", "ko": "Korean"}


@dataclass(frozen=True)
class VideoDirectorConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    proxy: str = field(default="", repr=False)
    provider_profile: str = "openai_compatible"
    video_profile: str = ""


@dataclass(frozen=True)
class DirectorResult:
    plan: video_director_plan.VideoDirectorPlan
    video_profile: str


def from_settings(settings: object) -> VideoDirectorConfig | None:
    """Resolve one explicitly selected chat card, without an active-card fallback."""
    if not isinstance(settings, dict):
        return None
    selected = settings.get("videoDirectorModel")
    cards = settings.get("chatModels")
    if not isinstance(selected, str) or not selected.strip() or not isinstance(cards, list):
        return None
    matches = [card for card in cards if isinstance(card, dict) and card.get("id") == selected]
    if len(matches) != 1 or matches[0].get("enabled") is False:
        return None
    card = matches[0]
    from app.services.embed_resolution import chat_from_settings

    chat = chat_from_settings({"chatModels": [card], "activeChatModelId": selected})
    if chat is None:
        return None
    base_url, api_key, model = chat
    endpoint = _endpoint(base_url)
    if endpoint is None:
        return None
    if not api_key and request_guard.is_loopback_client(endpoint[1]):
        from app.plugin_gateway_keys import resolve_chat_gateway_key

        api_key = resolve_chat_gateway_key(base_url) or ""
    proxy = ""
    mode = card.get("proxyMode")
    if not request_guard.is_loopback_client(endpoint[1]) and mode != "off" and (
        mode == "on" or settings.get("proxyEnabled") is True
    ):
        proxy = str(settings.get("systemProxyUrl") or settings.get("proxyUrl") or "").strip()
    provider = "claude_compatible" if card.get("providerProfile") == "claude_compatible" else "openai_compatible"
    profile = KLING_PROFILE if settings.get("videoDirectorProfile") == KLING_PROFILE else ""
    return VideoDirectorConfig(base_url, api_key, model, proxy, provider, profile)


_SYSTEM = """Return one JSON object with a beats array. Include only editable beats in input order.
Each beat has shot_index, beat_index, sources, video_action, visible_result, environment, continuity.
Every editable beat must return a non-empty visible_result. The result is the immediate visible state
after that beat's action, and must be grounded in that beat's sources or visual_context.
Copy shot_index, beat_index and sources verbatim. Write the visual fields in {language}, including anonymous descriptors.
video_action: one physical movement. Name the visible actor or visible body part, the movement and its target.
visible_result: the closing image after the movement. Prefer a supported occlusion, relative position,
cast shadow, revealed surface or change in material. If the source only supports a static outcome,
state the observable contact or position briefly. Do not invent a secondary effect or rephrase the movement.
environment: one brief visible detail about a landmark, lighting direction or spatial relation in this beat.
Use the current shot's evidence for this field. Write an empty string when no such visible detail is supported.
continuity: when opening_continuity is true, use only the opening beat to give one short phrase about a visible
identity cue, current wardrobe, landmark or light direction that should carry over from the opening image.
Its image, framing and timed wardrobe take priority over card descriptions. Use a visible description
in the requested language, never an English label or narrative commentary. Keep it distinct from the
timeline. Leave it empty on other beats, if the detail is out of frame or if the image evidence is uncertain.
Use concrete, short phrases. Leave the lens focus, camera, viewpoint, cuts and reference timing as provided.
Keep identities consistent across cuts. Use only the current shot's characters. Prefer an unambiguous visible
position or appearance. Preserve current wardrobe and screen direction supported by the visual context.
For first-person viewpoints, describe only visible parts of the person behind the lens. Speech is silent lip motion.
Use sources for new actions and results. Use visual_context only for visual continuity. Invent no details,
events, dialogue or sound. Emit no real names, backstory or private setting details."""


_REPAIR_SYSTEM = """This is the single repair pass for a storyboard director plan.
Return the complete beats array again for every editable beat in input order, using the same JSON contract.
Repair only the failed checks and beat_issues listed under repair in the user payload.
Keep sources verbatim. Do not invent story facts, real names, backstory, dialogue or sound.
Every editable beat must keep a non-empty visible_result grounded in that beat's sources or visual_context.
Do not change anything that already passed unless needed to resolve a failed check."""


_DIRECTOR_ERROR_CODES = frozenset({
    "duplicate_director_field", "non_json_constant", "invalid_director_plan",
    "incomplete_director_plan", "invalid_director_beat", "invalid_director_beat_index",
    "unverified_director_beat", "invalid_director_action",
    "indistinguishable_director_action", "invalid_director_environment",
    "invalid_director_continuity",
})


def _director_output_error_code(exc: Exception) -> str:
    """Map validation failures to a stable code without echoing names from the payload."""
    if isinstance(exc, json.JSONDecodeError):
        return "invalid_director_json"
    text = str(exc)
    if text in _DIRECTOR_ERROR_CODES:
        return text
    if text.startswith("T170"):
        return "registered_name_leak"
    return "invalid_director_output"


def _repair_payload(
    evidence: list[dict[str, Any]], contract: dict[str, Any],
) -> dict[str, Any]:
    summary = contract.get("checks") or {}
    numeric = {}
    for name in ("action_completeness", "camera_completeness", "continuity_state", "reference_alignment"):
        check = summary.get(name)
        if isinstance(check, dict):
            numeric[name] = {
                key: value for key, value in check.items()
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            }
    repair: dict[str, Any] = {
        "failed_checks": list(contract.get("failed_checks") or ()),
        "beat_issues": list(contract.get("beat_issues") or ()),
        "fallback_events": list(contract.get("fallback_events") or ()),
        "checks": numeric,
        "required_output_fields": ["video_action", "visible_result"],
    }
    if contract.get("error_code"):
        repair["error_code"] = contract["error_code"]
    return {"shots": evidence, "repair": repair}


def direct_storyboard(
    ctx: CtxLike, plan: object, anchors: Sequence[dict], story_text: str, *, lang: str,
    scene_specs: Sequence[dict] = (), registered_names: Sequence[str] = (),
) -> DirectorResult | None:
    selection = ctx.get(LOCAL_VIDEO_DIRECTOR)
    if selection is not True and not isinstance(selection, VideoDirectorConfig):
        return None
    stage = "configuration"
    try:
        config = selection if isinstance(selection, VideoDirectorConfig) else from_settings(
            repo_meta.load_user_state().get("settings"),
        )
        if config is None:
            run_trace.emit(ctx, "illustration.video_director", status="fallback", reason=stage)
            return None
        stage = "verified_sources"
        appearance = _illustration_appearance(ctx)
        specs = [{**spec, "appearance": spec.get("appearance") or appearance} for spec in scene_specs]
        projected = video_director_plan.from_shot_plan(plan, anchors=anchors, scene_specs=specs)
        evidence = video_director_plan.director_model_input(
            projected, story_text, scene_specs=specs, registered_names=registered_names,
        )
        editable_count = sum(beat["editable"] for shot in evidence for beat in shot["beats"])
        if not editable_count:
            run_trace.emit(ctx, "illustration.video_director", status="fallback", reason="no_verified_beats")
            return None
        stage = "model"
        language = _LANGUAGE.get(lang, _LANGUAGE["zh"])
        response_format = (
            video_director_plan.director_response_format(editable_count, lang=lang)
            if llm.local_ollama_endpoint(config.base_url, config.api_key) else None
        )
        system_prompt = _SYSTEM.format(language=language)
        raw = llm.chat_messages(
            config.base_url, config.api_key, config.model,
            [{"role": "system", "content": system_prompt},
             {"role": "user", "content": json.dumps({"shots": evidence}, ensure_ascii=False)}],
            proxy=config.proxy, provider_profile=config.provider_profile, temperature=0.1,
            timeout_override=45.0, retries=1, response_format=response_format,
            on_usage=lambda stats: run_trace.emit(
                ctx, "model.usage", agent="video_director", model=config.model, usage=stats,
            ),
        )
        stage = "output"
        initial_error = ""
        try:
            directed = video_director_plan.apply_director_model_output(
                projected, evidence, raw, registered_names=registered_names,
                anonymize_registered_names=True,
            )
        except ValueError as exc:
            if not scene_specs:
                raise
            directed = None
            initial_error = _director_output_error_code(exc)
        repaired = False
        review_checks: list[str] = []
        if scene_specs:
            if directed is None:
                contract = {
                    "status": "review", "failed_checks": ["director_output"],
                    "beat_issues": [{"codes": [initial_error]}], "fallback_events": [],
                    "checks": {}, "error_code": initial_error,
                }
            else:
                audit = video_director_plan.video_director_audit(directed, story_text=story_text)
                contract = audit.get("director_contract") or {}
            if contract.get("status") == "review":
                failed: list[str] = [str(item) for item in (contract.get("failed_checks") or ())]
                repairable = [name for name in failed if name != "source_coverage"]
                if directed is not None and not repairable:
                    # Source-window anomalies are upstream evidence defects.  The model
                    # never received those beats, so asking it to repair them is both
                    # useless and impossible.  Keep verified beats and surface review.
                    review_checks = failed
                else:
                    repair_stage = "repair_model"
                    try:
                        repair_raw = llm.chat_messages(
                            config.base_url, config.api_key, config.model,
                            [{"role": "system", "content": system_prompt + "\n" + _REPAIR_SYSTEM},
                             {"role": "user", "content": json.dumps(
                                 _repair_payload(evidence, contract), ensure_ascii=False)}],
                            proxy=config.proxy, provider_profile=config.provider_profile, temperature=0.1,
                            timeout_override=45.0, retries=1, response_format=response_format,
                            on_usage=lambda stats: run_trace.emit(
                                ctx, "model.usage", agent="video_director_repair", model=config.model,
                                usage=stats,
                            ),
                        )
                        repair_stage = "repair_output"
                        candidate = video_director_plan.apply_director_model_output(
                            projected, evidence, repair_raw, registered_names=registered_names,
                            anonymize_registered_names=True, normalize_registered_names=True,
                        )
                        candidate_report = video_director_plan.video_director_audit(
                            candidate, story_text=story_text,
                        )
                        candidate_contract = candidate_report.get("director_contract") or {}
                        if candidate_contract.get("status") == "review":
                            remaining = list(candidate_contract.get("failed_checks") or ())
                            run_trace.emit(
                                ctx, "illustration.video_director_repair", status="fallback", attempt=1,
                                accepted=False, reason="still_failed", failed_checks=failed,
                                remaining_checks=remaining,
                            )
                            run_trace.emit(
                                ctx, "illustration.video_director", status="fallback", reason="repair",
                                failed_checks=failed, remaining_checks=remaining,
                            )
                            return None
                        directed = candidate
                        repaired = True
                        run_trace.emit(
                            ctx, "illustration.video_director_repair", status="ok", attempt=1,
                            accepted=True, failed_checks=failed, remaining_checks=[],
                        )
                    except Exception as exc:  # noqa: BLE001 Repair failure keeps the original prompt.
                        extra: dict[str, Any] = {}
                        if repair_stage == "repair_output" and isinstance(exc, ValueError):
                            extra = {"error_code": _director_output_error_code(exc)}
                        run_trace.emit(
                            ctx, "illustration.video_director_repair", status="fallback", attempt=1,
                            accepted=False, reason=repair_stage, error_type=type(exc).__name__,
                            failed_checks=failed, **extra,
                        )
                        run_trace.emit(
                            ctx, "illustration.video_director", status="fallback", reason="repair",
                            error_type=type(exc).__name__, failed_checks=failed, **extra,
                        )
                        return None
    except Exception as exc:  # noqa: BLE001 External or malformed output falls back to the original plan.
        run_trace.emit(ctx, "illustration.video_director", status="fallback", reason=stage,
                       error_type=type(exc).__name__)
        return None
    assert directed is not None
    run_trace.emit(ctx, "illustration.video_director", status="ok", sequence_id=directed.sequence_id,
                   shot_count=len(directed.shots), **({"repaired": True} if repaired else {}),
                   **({"review_checks": review_checks} if review_checks else {}))
    return DirectorResult(directed, config.video_profile)


def execution_spec(spec: dict, shot: video_director_plan.VideoDirectorShot) -> dict[str, Any]:
    """Copy execution fields to a compiler-only view of the existing scene spec."""
    raw_beats = spec.get("shot_video_beats") or []
    if len(raw_beats) != len(shot.beats):
        return spec
    beats = []
    for original, directed in zip(raw_beats, shot.beats, strict=True):
        if not directed.visible_result:
            beats.append(original)
            continue
        beat = dict(original)
        beat["video_action"] = directed.video_action
        beat["visible_result"] = directed.visible_result
        if directed.environment:
            beat["environment"] = directed.environment
        if directed.continuity:
            beat["continuity"] = directed.continuity
        beats.append(beat)
    return {**spec, "shot_video_beats": beats}
