"""婚礼回 · 链 1（reference_form=local）回归编译探针（一次性，2026-11-24）。

纯观测：**不提交 ComfyUI、不生成图片/视频、不改 app/ 源码**。
编排与生产同源：
  正文 → `probe_shot_plan.judge_anchors`（生产判据 LLM）→
  `agency_scene_comfy.build_shot_requests`（生产 shots 链）→ 逐镜图片/视频提示词。

观测手法：**wrap（不替换）**生产函数，只记录调用与返回值：
  `llm.chat` / `llm.chat_messages_stream`（逐字输入输出）、
  `image_prompt_profiles.generate`（diagnostics：preset/nswf/strategy）、
  `run_trace.emit`（生产 trace 事件）、
  `shot_plan.prepare_storyboard_anchors` / `shot_plan.build_shot_plan`（pre_plan 供体检）。

用法（backend 目录）：
  .venv/Scripts/python scripts/probe_wedding_chain1.py --llm live
  .venv/Scripts/python scripts/probe_wedding_chain1.py --llm ollama --ollama-model <name>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import traceback
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from app.services import (  # noqa: E402
    agency_scene_comfy as asc,
    image_prompt_extract,
    image_prompt_profiles,
    nsfw_coverage,
    repo_meta,
    run_trace,
    scene_classify,
    scene_illustration,
    shot_audit,
    shot_plan,
)
import probe_shot_plan as probe  # noqa: E402

PRESET_BOOST_MARKER = '<preset_boost scope="system" priority="override">'

# ── 观测容器（只读旁路，不改任何返回值）──────────────────────────────────────
LLM_CALLS: list[dict] = []
GENERATE_CALLS: list[dict] = []
TRACE_EVENTS: list[dict] = []
PREPARED_RUNS: list[list[dict]] = []
PLAN_RUNS: list[object] = []
PHASE = {"name": "init"}
CURRENT = {"shot_obj_id": None, "kind": ""}


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _dump(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8",
    )


def install_observers() -> None:
    from app.services import llm as _llm

    origin_chat = _llm.chat

    def chat(base, key, model, system, user, **kwargs):  # noqa: ANN001, ANN003
        index = len(LLM_CALLS)
        started = time.monotonic()
        record = {
            "index": index, "phase": PHASE["name"],
            "kind": CURRENT["kind"], "shot_obj_id": CURRENT["shot_obj_id"],
            "endpoint": str(base or ""), "model": str(model or ""),
            "system_chars": len(system or ""), "user_chars": len(user or ""),
            "preset_in_system": PRESET_BOOST_MARKER in str(system or ""),
            "system": system, "user": user, "reply": "", "error": "",
            "elapsed_s": 0.0,
        }
        try:
            out = origin_chat(base, key, model, system, user, **kwargs)
            record["reply"] = out or ""
            return out
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            record["elapsed_s"] = round(time.monotonic() - started, 1)
            LLM_CALLS.append(record)

    _llm.chat = chat

    origin_stream = getattr(_llm, "chat_messages_stream", None)
    if origin_stream is not None:
        def chat_messages_stream(base, key, model, messages, **kwargs):  # noqa: ANN001, ANN003
            index = len(LLM_CALLS)
            started = time.monotonic()
            system = ""
            user = ""
            for item in messages or []:
                role = str((item or {}).get("role") or "")
                content = str((item or {}).get("content") or "")
                if role == "system" and not system:
                    system = content
                elif role == "user" and not user:
                    user = content
            record = {
                "index": index, "phase": PHASE["name"],
                "kind": CURRENT["kind"], "shot_obj_id": CURRENT["shot_obj_id"],
                "endpoint": str(base or ""), "model": str(model or ""),
                "system_chars": len(system), "user_chars": len(user),
                "preset_in_system": PRESET_BOOST_MARKER in system,
                "system": system, "user": user, "reply": "", "error": "",
                "elapsed_s": 0.0, "stream": True,
            }
            try:
                out = origin_stream(base, key, model, messages, **kwargs)
                record["reply"] = out or ""
                return out
            except Exception as exc:
                record["error"] = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                record["elapsed_s"] = round(time.monotonic() - started, 1)
                LLM_CALLS.append(record)

        _llm.chat_messages_stream = chat_messages_stream

    origin_generate = image_prompt_profiles.generate

    def generate(*args, **kwargs):  # noqa: ANN002, ANN003
        diagnostics = kwargs.get("diagnostics")
        if diagnostics is None and len(args) >= 4:
            diagnostics = args[3]
        scene = args[1] if len(args) >= 2 else kwargs.get("scene") or {}
        authoring = bool(
            str(kwargs.get("preset_dir") or "").strip()
            and str(kwargs.get("preset_name") or "").strip()
        )
        previous = dict(CURRENT)
        CURRENT["shot_obj_id"] = id(scene) if isinstance(scene, dict) else None
        CURRENT["kind"] = "authoring" if authoring else "fallback"
        started = time.monotonic()
        result = ""
        try:
            result = origin_generate(*args, **kwargs)
            return result
        finally:
            CURRENT.update(previous)
            GENERATE_CALLS.append({
                "phase": PHASE["name"],
                "shot_obj_id": id(scene) if isinstance(scene, dict) else None,
                "kind": "authoring" if authoring else "fallback",
                "profile": str(args[0] if args else kwargs.get("profile") or ""),
                "preset_status": str((diagnostics or {}).get("preset_status") or ""),
                "preset_delivered": bool((diagnostics or {}).get("preset_delivered")),
                "preset_error": str((diagnostics or {}).get("preset_error") or ""),
                "strategy": str((diagnostics or {}).get("strategy") or ""),
                "first_refusal": bool((diagnostics or {}).get("first_refusal")),
                "first_empty": bool((diagnostics or {}).get("first_empty")),
                "pov_warnings": list((diagnostics or {}).get("pov_warnings") or []),
                "first_errors": list((diagnostics or {}).get("first_errors") or []),
                "nsfw_coverage": (diagnostics or {}).get("nsfw_coverage"),
                "output_chars": len(result or ""),
                "elapsed_s": round(time.monotonic() - started, 1),
            })

    image_prompt_profiles.generate = generate

    origin_emit = run_trace.emit

    def emit(ctx, event, **data):  # noqa: ANN001, ANN003
        TRACE_EVENTS.append({"phase": PHASE["name"], "event": event, **data})
        return origin_emit(ctx, event, **data)

    run_trace.emit = emit

    origin_prepare = shot_plan.prepare_storyboard_anchors

    def prepare_storyboard_anchors(*args, **kwargs):  # noqa: ANN002, ANN003
        result = origin_prepare(*args, **kwargs)
        try:
            PREPARED_RUNS.append([dict(item) for item in (result or [])])
        except Exception:  # noqa: BLE001 观测失败不得打断编排
            PREPARED_RUNS.append([])
        return result

    shot_plan.prepare_storyboard_anchors = prepare_storyboard_anchors

    origin_build = shot_plan.build_shot_plan

    def build_shot_plan(*args, **kwargs):  # noqa: ANN002, ANN003
        result = origin_build(*args, **kwargs)
        PLAN_RUNS.append(result)
        return result

    shot_plan.build_shot_plan = build_shot_plan


# ── 输入装配 ────────────────────────────────────────────────────────────────
def read_story(path: Path) -> dict:
    raw_bytes = path.read_bytes()
    raw = raw_bytes.decode("utf-8")
    normalized = path.read_text(encoding="utf-8")  # 通用换行：CRLF 折成 LF
    visible = image_prompt_extract.visible_narrative_text(raw).strip()
    return {
        "path": str(path),
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "raw_chars_crlf": len(raw),
        "raw_chars_normalized": len(normalized),
        "status_blocks": raw.count("<status>"),
        "visible_chars": len(visible),
        "raw": raw,
        "story": visible,
    }


def media_config(repo_id: str) -> dict:
    state = repo_meta.load_user_state() or {}
    settings = state.get("settings") if isinstance(state, dict) else None
    if not isinstance(settings, dict):
        return {}
    media = settings.get("mediaInsert") or {}
    cfg = media.get(repo_id) if isinstance(media, dict) else None
    return cfg if isinstance(cfg, dict) else {}


def build_context(args, story: dict, status: dict) -> dict:
    base_spec = probe.spec_from_status(status, probe.BASE_SPEC)
    if not str(args.repo_dir or "").strip():
        raise SystemExit(
            "必须显式传 --repo-dir <userdata/pictures/作品>：本脚本不内置默认作品路径"
            "（真实作品名不得写进仓库，会被 test_release_preflight 拦下）")
    cfg = media_config(args.media_config_id)
    roster = [
        str(name) for name in (cfg.get("characterLoras") or {})
        if str(name).strip()
    ]
    output_dir = str(Path(args.repo_dir).resolve().parent)
    ctx = {
        "output_dir": output_dir,
        "repo_id": Path(args.repo_dir).name,
        "turn_id": args.turn_id,
        "user_name": args.protagonist,
        "illustration_viewpoint": args.viewpoint,
        "illustration_actor_names": roster,
        "appearance_source": str(cfg.get("appearanceSource") or "worldbook"),
        "prompt_profile": args.profile,
        "preset_dir": args.preset_dir,
        "preset_name": args.preset_name,
        "video_duration_hint": 0,
        "template_disabled_slots": [],
        "reference_form_override": args.reference_form,
        "character_base_images": {},
        "comfy_illustrate": True,
        "comfy_video": True,
        "comfy_audio": False,
        "video_mode": "shots",
        "video_template_id": str(cfg.get("videoTemplateId") or ""),
        "gen_base": "offline-not-submitted",
        "gen_model": "offline-not-submitted",
        "vid_base": "offline-not-submitted",
        "vid_model": "offline-not-submitted",
    }
    # 视觉锚：与生产 `_rp_prepare_visual_and_tables` 同一真源（worldbook 条目）。
    visual_query = ""
    visual_profiles = ""
    visual_error = ""
    try:
        from app.services import agency_illustration_actors, worldbook_store
        visual_query = agency_illustration_actors._illustration_visual_query(ctx, story["story"])
        visual_profiles = worldbook_store.repo_visual_profiles(
            ctx["output_dir"], ctx["repo_id"], visual_query,
        )
    except Exception as exc:  # noqa: BLE001 缺源不阻断
        visual_error = f"{type(exc).__name__}: {exc}"
    appearance_source_note = "worldbook_store.repo_visual_profiles"
    if not str(visual_profiles or "").strip():
        # 仓库根 `worldbook.json` 快照缺失（本作品世界书只在 SAVE0x/ 下）⇒ 生产同源的
        # 多源采集（probe 模块的条目/表格采集，直接 glob SAVE*/worldbook.json）。
        legacy_appearance = ""
        try:
            probe._collect_character_facts(Path(args.repo_dir), status, base_spec)
            legacy_appearance = str(base_spec.get("appearance") or "")
        except Exception as exc:  # noqa: BLE001 缺源不阻断
            visual_error = f"{visual_error} | collect: {type(exc).__name__}: {exc}"
        if legacy_appearance.strip():
            visual_profiles = legacy_appearance
            appearance_source_note = "probe._collect_character_facts（SAVE*/worldbook.json + tables）"
    ctx["_illustration_visual_profiles"] = visual_profiles
    return {
        "ctx": ctx, "base_spec": base_spec, "media_config": cfg, "roster": roster,
        "visual_query": visual_query, "visual_profiles": visual_profiles,
        "visual_error": visual_error, "appearance_source_note": appearance_source_note,
    }


def resolve_llm(args) -> tuple[str, str, str, str]:
    if args.llm == "ollama":
        return probe._ollama_chat_model(args.ollama_model)
    return probe._chat_model()


def build_sig(story: dict, status: dict, base_spec: dict) -> dict:
    present = str(status.get("在场") or "")
    local_scene = scene_classify.infer_scene("\n".join(("", story["story"])))
    rating = "nsfw" if local_scene in ("nsfw", "climax") else "sfw"
    return {
        "visible_story": story["story"],
        "present": present,
        "locale": str(base_spec.get("locale") or ""),
        "wardrobe": str(base_spec.get("wardrobe") or ""),
        "image_rating": rating,
        "local_scene": local_scene,
        "at_climax": rating == "nsfw",
        "character_encounter": False,
        "encounter_anchor": "",
        "encounter_narrative": "",
        "encounter_actors": [],
        "encounter_facts": [],
        "local_scene_fallback": False,
        "missing_plan_fallback": False,
        "first_story_reply": False,
    }


# ── 主流程 ──────────────────────────────────────────────────────────────────
def main() -> int:
    parser = argparse.ArgumentParser(description="婚礼回链1 回归编译探针（零媒体生成）")
    parser.add_argument("--text", default=str(
        ROOT / "docs" / "handoff-2026-11-22-wedding-batch" / "new_round_text.md"))
    parser.add_argument("--out-dir", default=str(ROOT / "_tmp" / "wedding-chain1"))
    parser.add_argument("--llm", default="live", choices=["live", "ollama"])
    parser.add_argument("--ollama-model", default="gemma4:e4b-it-q4_K_M")
    parser.add_argument("--viewpoint", default="first_person")
    parser.add_argument("--protagonist", default="我")
    parser.add_argument("--profile", default="moss_caption")
    parser.add_argument("--preset-dir", default=str(ROOT / "presets"))
    parser.add_argument("--preset-name", default="GrayWill-0.46-demiurge")
    parser.add_argument("--reference-form", default="local", choices=["local", "cloud", "auto"])
    parser.add_argument("--repo-dir", default="",
                        help="作品目录（必填：userdata/pictures/<作品>）；不设默认值，避免把真实作品名写进仓库")
    parser.add_argument("--media-config-id", default="38edb57f-ee82-445e-b016-35be516678ff")
    parser.add_argument("--turn-id", default="wedding-chain1-probe")
    parser.add_argument("--resume-judge", action="store_true",
                        help="复用 plan.checkpoint.json 的判据结果（不重跑判据 LLM）")
    parser.add_argument("--fresh", action="store_true", default=False)
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    (out_dir / "prompts").mkdir(parents=True, exist_ok=True)

    story = read_story(Path(args.text))
    status = probe._parse_status_block(story["raw"])
    print(
        f"正文：raw {story['raw_chars_crlf']} 字（CRLF）/ "
        f"{story['raw_chars_normalized']} 字（LF）/ 可见 {story['visible_chars']} 字",
        flush=True,
    )
    packed = build_context(args, story, status)
    ctx = packed["ctx"]
    base_spec = packed["base_spec"]
    sig = build_sig(story, status, base_spec)
    chat_base, chat_key, chat_model, chat_proxy = resolve_llm(args)
    ctx.update({
        "chat_base": chat_base, "chat_key": chat_key, "chat_model": chat_model,
        "chat_proxy": chat_proxy, "provider_profile": "openai_compatible",
    })

    install_observers()

    # ── 阶段 1：生产判据 LLM ────────────────────────────────────────────────
    PHASE["name"] = "judge"
    print(
        f"判据：llm={args.llm} model={chat_model} endpoint={chat_base} "
        f"preset={args.preset_name} rating={sig['image_rating']}",
        flush=True,
    )
    checkpoint = out_dir / "plan.checkpoint.json"
    try:
        anchors, judge_diag = probe.judge_anchors(
            story["story"], batch=0,
            actors=[str(name) for name in (base_spec.get("actors") or [])],
            viewpoint=args.viewpoint,
            preset_dir=args.preset_dir, preset_name=args.preset_name,
            mode="generation", llm_mode=args.llm,
            ollama_model=args.ollama_model,
            checkpoint_path=str(checkpoint), fresh=bool(args.fresh),
        )
    except Exception as exc:
        print(f"判据失败：{type(exc).__name__}: {exc}", flush=True)
        traceback.print_exc()
        _dump(out_dir / "judge-failure.json", {
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
            "llm_calls": LLM_CALLS,
        })
        return 2
    print(f"判据锚点：{len(anchors)} 条；覆盖：{json.dumps(judge_diag.get('coverage'), ensure_ascii=False)}",
          flush=True)
    judge_calls = [c for c in LLM_CALLS if c["phase"] == "judge"]
    prior_calls: list[dict] = []
    if args.resume_judge and (out_dir / "judge-raw.json").is_file():
        try:
            prior = json.loads((out_dir / "judge-raw.json").read_text(encoding="utf-8"))
            prior_calls = list(prior.get("calls") or [])
        except (OSError, ValueError):
            prior_calls = []
    _dump(out_dir / "judge-raw.json", {
        "note": "判据 LLM 原始输入输出，逐字未处理（system/user 为送模型原文，reply 为返回原文）",
        "model": chat_model, "endpoint": chat_base,
        "preset": args.preset_name, "preset_dir": args.preset_dir,
        "resumed_from_checkpoint": bool(judge_diag.get("resumed")),
        "call_count": len(prior_calls) + len(judge_calls),
        "anchor_count": len(anchors),
        "diagnostics": judge_diag,
        "calls": [*prior_calls, *judge_calls],
        "anchors": anchors,
    })
    (out_dir / "judge-raw.anchors.json").write_text(
        json.dumps(anchors, ensure_ascii=False, indent=2), encoding="utf-8",
    )

    # ── 阶段 2：生产 shots 编译链 ───────────────────────────────────────────
    PHASE["name"] = "compile"
    ctx["illustration_anchor_intents"] = anchors
    plan = {
        "aspect_ratio": "", "subjects": [], "visual_facts": [], "art_direction": "",
        "camera": "", "composition": "", "action_sequence": [], "profile_prompt": "",
    }
    pool = asc._wb_comfy_actor_pool(
        ctx, ctx["repo_id"], "", plan, packed["roster"], sig, user_text="",
    )
    print(
        f"actor pool：known={len(pool['known'])} request_actors={pool['request_actors']} "
        f"appearance_chars={len(pool['request_appearance'])}", flush=True,
    )
    started = time.monotonic()
    try:
        requests = asc.build_shot_requests(
            ctx, ctx["repo_id"], plan, story["story"], sig, pool,
            primary_motion=0, user_text="",
        )
    except Exception as exc:
        print(f"编译链失败：{type(exc).__name__}: {exc}", flush=True)
        traceback.print_exc()
        _dump(out_dir / "compile-failure.json", {
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc(),
            "llm_calls": LLM_CALLS, "trace_events": TRACE_EVENTS,
        })
        return 3
    print(f"编译完成：{len(requests)} 镜，耗时 {time.monotonic() - started:.0f}s", flush=True)

    report = build_report(
        args, story, status, packed, sig, anchors, judge_diag,
        requests, chat_model, chat_base,
    )
    write_outputs(out_dir, report)
    summary = report["observations"]
    print(
        f"shot_total={summary['shot_total']} preset_delivered={summary['preset_delivered']} "
        f"reference_form={summary['reference_form']} refs_wired={summary['refs_wired']} "
        f"state={report['nsfw_summary']['state']} process={report['nsfw_summary']['process']}",
        flush=True,
    )
    print(f"产出：{out_dir}", flush=True)
    return 0


def build_report(args, story, status, packed, sig, anchors, judge_diag,  # noqa: ANN001, PLR0913
                 requests, chat_model, chat_base) -> dict:
    prepared = PREPARED_RUNS[0] if PREPARED_RUNS else []
    pre_plan = PLAN_RUNS[0] if PLAN_RUNS else None
    audit = shot_audit.audit_plan_items(pre_plan, prepared) if pre_plan is not None else {
        "shots": [], "scenes": [], "summary": {"shots": 0, "scenes": 0, "blockers": 0, "warns": 0},
        "codes": {},
    }
    ref_form_events = [e for e in TRACE_EVENTS if e.get("event") == "illustration.reference_form"]
    plan_warnings = []
    if PLAN_RUNS:
        plan_warnings = [str(item) for item in (getattr(PLAN_RUNS[-1], "warnings", []) or [])]

    shots: list[dict] = []
    for index, request in enumerate(requests):
        scene_spec = request.get("scene_spec") or {}
        # 🔴 2026-11-27 修：图片成稿的**唯一属主是 `scene_spec["profile_prompt"]`**
        # （`agency_scene_comfy._wb_comfy_profile` 写在那里）。旧实现读 `request["prompt"]`，
        # 而生产 request 里根本没有这个键 ⇒ 21 镜全部导出 0 字符，
        # 看起来像「图片提示词没生成」，实际是探针读错了字段（draft_prompt 一直是合法 JSON）。
        # 按 profile_prompt → prompt → draft_prompt 逐级回落，兼容其它链形态。
        image_prompt = str(
            scene_spec.get("profile_prompt")
            or request.get("prompt")
            or scene_spec.get("draft_prompt")
            or ""
        )
        video = request.get("video_request") or request.get("transition_video_request") or {}
        submit = (video or {}).get("submit") or {}
        video_prompt = str(submit.get("prompt") or "")
        narrative = str(scene_spec.get("narrative") or "")
        state_cov = nsfw_coverage.coverage(narrative, image_prompt)
        process_cov = nsfw_coverage.process_coverage(narrative, video_prompt)
        scene_id = id(scene_spec)
        gen_calls = [c for c in GENERATE_CALLS if c["shot_obj_id"] == scene_id]
        llm_calls = [c for c in LLM_CALLS if c.get("shot_obj_id") == scene_id]
        anchor = str(request.get("anchor") or "")
        offset = scene_illustration.illustration_anchor_offset(story["story"], anchor)
        audit_shot = {}
        audit_list = audit.get("shots") or []
        if index < len(audit_list):
            audit_shot = audit_list[index]
        shots.append({
            "ordinal": index + 1,
            "shot_index": request.get("shot_index"),
            "shot_type": request.get("shot_type"),
            "framing": request.get("shot_framing"),
            "camera_motion": request.get("shot_camera_motion"),
            "duration_s": request.get("shot_duration_s"),
            "video_mode": request.get("video_mode"),
            "video_slot": (
                f"inherit_next:{request.get('incoming_shot_index')}"
                if request.get("incoming_shot_type") else "self"
            ),
            "image_key": request.get("image_key"),
            "anchor": anchor,
            "anchor_offset": offset,
            "anchor_located": offset is not None,
            "subject_motion": request.get("shot_subject_motion"),
            "image_timing": request.get("shot_image_timing"),
            "image_time_s": request.get("shot_image_time_s"),
            "locale": request.get("shot_locale"),
            "scene_key": request.get("shot_scene_key"),
            "wardrobe_anchor": str(scene_spec.get("wardrobe_anchor") or ""),
            "scene_anchor": str(scene_spec.get("scene_anchor") or ""),
            "camera_position": str(scene_spec.get("camera_position") or ""),
            "pose_facts": scene_spec.get("pose_facts") or {},
            "image_facts": list(scene_spec.get("image_facts") or []),
            "state_fact_backfills": list(scene_spec.get("state_fact_backfills") or []),
            "viewpoint": str(scene_spec.get("viewpoint") or ""),
            "rating": str(scene_spec.get("rating") or ""),
            "image_mode": str(scene_spec.get("image_mode") or ""),
            "reference_form": str(request.get("shot_reference_form") or ""),
            "reference_form_source": str(request.get("shot_reference_form_source") or ""),
            "characters": list(request.get("shot_characters") or []),
            "prompt_actors": list(request.get("shot_prompt_actors") or []),
            "character_refs": list(request.get("shot_character_refs") or []),
            "missing_character_refs": list(request.get("shot_missing_character_refs") or []),
            "ownership_errors": list(request.get("shot_ownership_errors") or []),
            "image_prompt": image_prompt,
            "image_prompt_chars": len(image_prompt),
            "profile_prompt": str(scene_spec.get("profile_prompt") or ""),
            "draft_prompt": str(scene_spec.get("draft_prompt") or ""),
            "negative_prompt": str(scene_spec.get("negative_prompt") or ""),
            "narrative": narrative,
            "protected_narrative": str(scene_spec.get("protected_narrative") or ""),
            "video_prompt": video_prompt,
            "video_chars": len(video_prompt),
            "video_params": {
                "model": submit.get("model"), "size": submit.get("size"),
                "duration": submit.get("duration"), "images": list(submit.get("images") or []),
            },
            "nsfw_coverage": state_cov,
            "nsfw_process_coverage": process_cov,
            "nsfw_coverage_reported": next(
                (c["nsfw_coverage"] for c in gen_calls if c.get("nsfw_coverage")), None),
            "shot_audit": audit_shot,
            "profile_calls": gen_calls,
            "llm_calls": [
                {k: v for k, v in c.items() if k not in ("system", "user", "reply")}
                for c in llm_calls
            ],
        })

    state_missing = Counter(code for shot in shots for code in shot["nsfw_coverage"]["missing"])
    process_missing = Counter(
        code for shot in shots for code in shot["nsfw_process_coverage"]["missing"])
    codes = Counter(
        issue["code"]
        for shot in (audit.get("shots") or [])
        for issue in (shot.get("issues") or []))
    blocker_codes = Counter(
        issue["code"] for shot in (audit.get("shots") or []) for issue in shot.get("issues") or []
        if issue.get("severity") == "blocker")
    authoring = [c for c in GENERATE_CALLS if c["kind"] == "authoring"]
    fallback = [c for c in GENERATE_CALLS if c["kind"] == "fallback"]
    ref_event = ref_form_events[0] if ref_form_events else {}
    observations = {
        "preset_status": (
            authoring[0]["preset_status"] if authoring else "not_observed"
        ),
        "preset_delivered": bool(authoring) and all(c["preset_delivered"] for c in authoring),
        "preset_delivered_authoring_calls": sum(1 for c in authoring if c["preset_delivered"]),
        "preset_authoring_call_total": len(authoring),
        "preset_in_system_observed": (
            all(c["preset_in_system"] for c in LLM_CALLS
                if c["phase"] == "compile" and c["kind"] in ("authoring", "fallback"))
            if any(c["kind"] in ("authoring", "fallback") for c in LLM_CALLS
                   if c["phase"] == "compile") else None
        ),
        "reference_form": ref_event.get("form") or (
            shots[0]["reference_form"] if shots else ""),
        "reference_form_source": ref_event.get("source") or (
            shots[0]["reference_form_source"] if shots else ""),
        "reference_form_override": ref_event.get("override") or args.reference_form,
        "refs_wired": ref_event.get("refs_wired"),
        "refs_wired_reason": ref_event.get("refs_wired_reason"),
        "image_mode": sorted({shot["image_mode"] for shot in shots}),
        "shot_total": requests[0].get("shot_total") if requests else 0,
        "shots_built": len(requests),
        "video_mode": sorted({str(shot["video_mode"]) for shot in shots}),
        "rating": sorted({shot["rating"] for shot in shots}),
        "viewpoint": sorted({shot["viewpoint"] for shot in shots}),
        "anchors_from_judge": len(anchors),
        "anchors_after_prepare": len(prepared),
        "anchors_dropped": len(anchors) - len(prepared),
        "anchors_fuzzy_relocated": sum(1 for a in prepared if a.get("anchor_relocated")),
        "shots_anchor_missing": [
            shot["ordinal"] for shot in shots if not shot["anchor_located"]
        ],
    }
    return {
        "input": {
            "text_path": story["path"], "text_sha256": story["sha256"],
            "chars_raw_crlf": story["raw_chars_crlf"],
            "chars_normalized_lf": story["raw_chars_normalized"],
            "chars_visible_narrative": story["visible_chars"],
            "status_blocks": story["status_blocks"],
            "status_block": status,
            "media_config": packed["media_config"],
            "roster": packed["roster"],
            "visual_query_chars": len(packed["visual_query"] or ""),
            "visual_profiles_chars": len(packed["visual_profiles"] or ""),
            "visual_error": packed["visual_error"],
            "llm": {"mode": args.llm, "model": chat_model, "endpoint": chat_base},
            "preset": {"dir": args.preset_dir, "name": args.preset_name},
            "profile": args.profile, "viewpoint": args.viewpoint,
            "protagonist": args.protagonist, "reference_form_override": args.reference_form,
            "sig": sig,
        },
        "judge": judge_diag,
        "anchors": anchors,
        "observations": observations,
        "nsfw_summary": {
            "state": {
                "written": sum(int(s["nsfw_coverage"]["written"]) for s in shots),
                "kept": sum(int(s["nsfw_coverage"]["kept"]) for s in shots),
                "missing_codes": dict(state_missing),
            },
            "process": {
                "written": sum(int(s["nsfw_process_coverage"]["written"]) for s in shots),
                "kept": sum(int(s["nsfw_process_coverage"]["kept"]) for s in shots),
                "missing_codes": dict(process_missing),
            },
        },
        "audit": {
            "summary": audit.get("summary"),
            "codes": dict(codes),
            "blocker_codes": dict(blocker_codes),
            "scenes": audit.get("scenes"),
        },
        "plan_warnings": plan_warnings,
        "trace_events_selected": [
            e for e in TRACE_EVENTS
            if e.get("event") in {
                "illustration.reference_form", "illustration.shot_profile_llm",
                "illustration.profile", "illustration.profile_llm_fallback",
                "illustration.shot_plan", "illustration.slot_channel",
                "illustration.first_person_filter", "illustration.pose_arbitration",
                "illustration.shot_anchor", "illustration.shot_ownership",
            }
        ],
        "trace_event_counts": dict(Counter(str(e.get("event")) for e in TRACE_EVENTS)),
        "llm_call_summary": {
            "total": len(LLM_CALLS),
            "judge": sum(1 for c in LLM_CALLS if c["phase"] == "judge"),
            "compile": sum(1 for c in LLM_CALLS if c["phase"] == "compile"),
            "errors": [
                {k: v for k, v in c.items() if k not in ("system", "user", "reply")}
                for c in LLM_CALLS if c.get("error")
            ],
            "authoring_calls": len(authoring), "fallback_calls": len(fallback),
        },
        "shots": shots,
    }


def render_markdown(report: dict) -> str:
    obs = report["observations"]
    lines = [
        "# 婚礼回 · 链 1（local）回归编译 — 逐镜摘要",
        "",
        f"> 正文：`{report['input']['text_path']}`（可见 {report['input']['chars_visible_narrative']} 字）",
        f"> 判据模型：{report['input']['llm']['model']}（{report['input']['llm']['mode']}）",
        f"> 预设：{report['input']['preset']['name']}（preset_delivered={obs['preset_delivered']}）",
        "",
        "## 总体观测",
        "",
        "| 键 | 值 |",
        "|---|---|",
    ]
    for key, value in obs.items():
        text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
        lines.append(f"| `{key}` | {text} |")
    lines += [
        "",
        f"体检：blockers **{(report['audit']['summary'] or {}).get('blockers')}** / "
        f"warns **{(report['audit']['summary'] or {}).get('warns')}**；码计数 "
        f"`{json.dumps(report['audit']['codes'], ensure_ascii=False)}`",
        "",
        f"nsfw_coverage：state {json.dumps(report['nsfw_summary']['state'], ensure_ascii=False)}",
        f"nsfw_coverage：process {json.dumps(report['nsfw_summary']['process'], ensure_ascii=False)}",
        "",
        "## 分镜总览",
        "",
        "| 镜 | 类型 | 时长 | 景别 | 运镜 | 锚点定位 | 图片字数 | 视频字数 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for shot in report["shots"]:
        lines.append(
            f"| {shot['ordinal']} | {shot['shot_type']} | {shot['duration_s']}s | "
            f"{shot['framing'] or '—'} | {shot['camera_motion'] or '—'} | "
            f"{'ok' if shot['anchor_located'] else 'MISSING'} | "
            f"{shot['image_prompt_chars']} | {shot['video_chars']} |"
        )
    lines += ["", "## 逐镜详情", ""]
    for shot in report["shots"]:
        lines += [
            f"### 镜 {shot['ordinal']}（shot_index={shot['shot_index']}）· "
            f"{shot['shot_type']} · {shot['duration_s']}s",
            "",
            f"- 锚点：`{shot['anchor']}`",
            f"- 地点：`{shot['locale']}`",
            f"- 景别 / 运镜：{shot['framing'] or '—'} / {shot['camera_motion'] or '—'}",
            f"- camera_position：{shot['camera_position'] or '—'}",
            f"- pose_facts：`{json.dumps(shot['pose_facts'], ensure_ascii=False)}`",
            f"- image_facts：`{json.dumps(shot['image_facts'], ensure_ascii=False)}`",
            f"- 出场角色：{shot['characters']}",
            f"- nsfw state：`{json.dumps(shot['nsfw_coverage'], ensure_ascii=False)}`",
            f"- nsfw process：`{json.dumps(shot['nsfw_process_coverage'], ensure_ascii=False)}`",
            f"- 体检 issues：`{json.dumps((shot['shot_audit'] or {}).get('issues'), ensure_ascii=False)}`",
            "",
            f"**图片提示词**（{shot['image_prompt_chars']} 字）",
            "",
            "```text",
            shot["image_prompt"],
            "```",
            "",
            f"**视频提示词**（{shot['video_chars']} 字）",
            "",
            "```text",
            shot["video_prompt"],
            "```",
            "",
        ]
    return "\n".join(lines)


def write_outputs(out_dir: Path, report: dict) -> None:
    _dump(out_dir / "plan.json", report)
    (out_dir / "plan.md").write_text(render_markdown(report), encoding="utf-8")
    _dump(out_dir / "llm-calls.json", LLM_CALLS)

    trace = {
        **report["observations"],
        "shots": [
            {
                "ordinal": shot["ordinal"],
                "shot_index": shot["shot_index"],
                "shot_type": shot["shot_type"],
                "framing": shot["framing"],
                "camera_motion": shot["camera_motion"],
                "duration_s": shot["duration_s"],
                "anchor": shot["anchor"],
                "anchor_located": shot["anchor_located"],
                "anchor_offset": shot["anchor_offset"],
                "pose_facts": shot["pose_facts"],
                "image_facts": shot["image_facts"],
                "nsfw_coverage": shot["nsfw_coverage"],
                "nsfw_process_coverage": shot["nsfw_process_coverage"],
                "audit": shot["shot_audit"],
                "image_mode": shot["image_mode"],
                "reference_form": shot["reference_form"],
                "reference_form_source": shot["reference_form_source"],
                "profile_calls": shot["profile_calls"],
                "llm_calls": shot["llm_calls"],
                "prompt_files": {
                    "image": f"prompts/shot-{shot['ordinal']:02d}-image.txt",
                    "video": f"prompts/shot-{shot['ordinal']:02d}-video.txt",
                },
            }
            for shot in report["shots"]
        ],
        "input": report["input"],
        "judge": report["judge"],
        "nsfw_summary": report["nsfw_summary"],
        "audit_summary": report["audit"]["summary"],
        "audit_codes": report["audit"]["codes"],
        "plan_warnings": report["plan_warnings"],
        "trace_events_selected": report["trace_events_selected"],
        "trace_event_counts": report["trace_event_counts"],
        "llm_call_summary": report["llm_call_summary"],
    }
    _dump(out_dir / "trace.json", trace)

    for shot in report["shots"]:
        width = 2
        (out_dir / "prompts" / f"shot-{shot['ordinal']:0{width}d}-image.txt").write_text(
            shot["image_prompt"], encoding="utf-8")
        (out_dir / "prompts" / f"shot-{shot['ordinal']:0{width}d}-video.txt").write_text(
            shot["video_prompt"], encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
