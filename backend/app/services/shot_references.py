"""全局分镜参考物料生产：场景图、完整服装态与角色当前状态图。"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from app.config import COMFYUI_BASE_URL
from app.services import (
    character_reference,
    character_state_card,
    image_prompt_profiles,
    repo_meta,
    run_trace,
    scene_reference,
    template_store,
)
from app.services.agent_contracts import CtxLike


def _settings(ctx: CtxLike, repo_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    state = repo_meta.load_user_state()
    settings = state.get("settings") if isinstance(state.get("settings"), dict) else {}
    presets = settings.get("mediaInsert") if isinstance(settings.get("mediaInsert"), dict) else {}
    preset = presets.get(repo_id) if isinstance(presets.get(repo_id), dict) else {}
    return settings, preset


def _template(preset: dict[str, Any], mode: str) -> tuple[str, dict[str, Any]]:
    mapped = preset.get("imageTemplates")
    template_id = str((mapped or {}).get(mode) or preset.get("templateId") or "")
    record = template_store.get_template(template_id) if template_id else None
    return template_id, record if isinstance(record, dict) else {}


def _has_binding(record: dict[str, Any], binding: str) -> bool:
    return any(str(item.get("binding") or "") == binding
               for item in record.get("exposed") or [] if isinstance(item, dict))


def supports_img2img(ctx: CtxLike, repo_id: str) -> bool:
    _settings_values, preset = _settings(ctx, repo_id)
    _template_id, record = _template(preset, "img2img")
    if record and _has_binding(record, "base_image"):
        return True
    _template_id, record = _template(preset, "reference")
    return bool(record) and any(
        str(item.get("binding") or "") in ("reference_image", "reference_image_files")
        or re.fullmatch(r"reference_image_\d+", str(item.get("binding") or ""))
        for item in record.get("exposed") or [] if isinstance(item, dict)
    )


def _public_result(result: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in result.items() if key != "card"}


def prepare_shot_references(
    ctx: CtxLike, repo_id: str, plan: Any, *,
    prompt_profile: str = "anima_tags", prompt_overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, dict], dict[str, dict], list[str]]:
    """按场景缓存键备料；任何单项失败只降级该镜，不阻塞分镜图。"""
    settings, preset = _settings(ctx, repo_id)
    output_root = str(ctx.get("output_dir") or settings.get("outputDir") or "")
    if not output_root:
        return {}, {}, ["参考物料未生产：作品输出目录未配置"]
    out_root = repo_meta.engine_repo_dir(output_root, repo_id)
    url = str(settings.get("comfyuiUrl") or COMFYUI_BASE_URL)
    scene_template_id, _scene_template = _template(preset, "text2img")
    character_template_id, _character_template = _template(preset, "img2img")
    bindings = preset.get("characterLoras") if isinstance(preset.get("characterLoras"), dict) else {}
    overrides = prompt_overrides or {}
    scene_refs: dict[str, dict] = {}
    character_refs: dict[str, dict] = {}
    warnings: list[str] = []
    for scene_key, card in (getattr(plan, "scene_cards", None) or {}).items():
        try:
            generated = scene_reference.generate_scene_reference(
                card, template_id=scene_template_id, url=url,
                out_dir=Path(out_root) / "scene_refs", force=False,
                negative=str(preset.get("negativePrompt") or scene_reference._DEFAULT_NEGATIVE),
            )
            result = _public_result(generated.to_dict())
        except Exception as exc:  # noqa: BLE001
            result = {"status": "failed", "image_path": "", "error": str(exc)}
        result = _public_result(result)
        scene_refs[str(scene_key)] = result
        run_trace.emit(ctx, "illustration.scene_refs", **{**result, "scene_key": str(scene_key)})
        if result["status"] == "failed":
            warnings.append(f"场景 {scene_key} 参考图失败，相关镜头回落文生图")
        actors = [str(name).strip() for name in card.get("actors_present") or [] if str(name).strip()]
        for name in actors:
            key = f"{scene_key}:{name}"
            base_image = str((bindings.get(name) or {}).get("baseImage") or "")
            if not base_image or not Path(base_image).is_file():
                character_refs[key] = {"status": "failed", "name": name, "scene_key": str(scene_key),
                                       "image_path": "", "error": "角色身份底图缺失"}
            else:
                try:
                    state_card = character_state_card.extract_state_card(
                        base=output_root, repo_id=repo_id, name=name,
                        text=str(card.get("window") or ""), scene_key=str(scene_key),
                        base_image=base_image, locale=str(card.get("locale") or ""),
                        lighting=card.get("lighting"), others=actors,
                        appearance_source=str(ctx.get("appearance_source") or "worldbook"),
                    )
                    wardrobe_result = None
                    wardrobe_failed = False
                    if str(state_card.get("wardrobe") or "").strip():
                        wardrobe_result = character_reference.generate_wardrobe_image(
                            state_card, character=name, key=str(state_card["wardrobe"]),
                            source_text=str(state_card["wardrobe"]), template_id=character_template_id,
                            url=url, out_dir=Path(out_root) / "character_refs" / str(scene_key),
                            force=False,
                        )
                        wardrobe_failed = not bool(wardrobe_result.image_path)
                        if wardrobe_result.image_path:
                            state_card["identity"]["base_image"] = wardrobe_result.image_path
                    if wardrobe_failed:
                        result = {
                            "status": "failed", "name": name, "scene_key": str(scene_key),
                            "image_path": "",
                            "error": f"服装态参考图失败：{wardrobe_result.error if wardrobe_result else '未知错误'}",
                            "wardrobe": wardrobe_result.to_dict() if wardrobe_result else {},
                        }
                    else:
                        state_card["state_hash"] = character_state_card.state_hash(state_card)
                        state_scene = character_state_card.build_state_scene(
                            state_card, rating=str(ctx.get("image_rating") or "nsfw"),
                        )
                        compiled = image_prompt_profiles.generate_result(
                            prompt_profile, state_scene, lambda _system, _user: "",
                            system_override=overrides.get("system_override"),
                            quality_override=overrides.get("quality_override"),
                            negative_override=str(
                                overrides.get("negative_override") or preset.get("negativePrompt") or ""
                            ) or None,
                        )
                        generated = character_reference.generate_character_reference(
                            state_card, prompt=str(compiled.get("prompt") or ""),
                            template_id=character_template_id, url=url,
                            out_dir=Path(out_root) / "character_refs" / str(scene_key), force=False,
                            negative=str(compiled.get("negative_prompt") or character_reference._DEFAULT_NEGATIVE),
                        )
                        result = generated.to_dict()
                        result["wardrobe"] = wardrobe_result.to_dict() if wardrobe_result else {}
                except Exception as exc:  # noqa: BLE001
                    result = {"status": "failed", "name": name, "scene_key": str(scene_key),
                              "image_path": "", "error": str(exc)}
            result = _public_result(result)
            character_refs[key] = result
            run_trace.emit(ctx, "illustration.character_refs", key=key, **result)
            if result["status"] == "failed":
                warnings.append(f"角色 {name} 在场景 {scene_key} 的状态参考图失败，相关镜头回落文生图")
    return scene_refs, character_refs, warnings
