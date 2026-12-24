"""全局分镜参考物料生产：场景图、完整服装态与角色当前状态图。"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Any

from app.config import COMFYUI_BASE_URL
from app.services import (
    character_reference,
    character_state_card,
    image_gen,
    image_prompt_profiles,
    repo_meta,
    run_trace,
    scene_card_llm,
    scene_illustration,
    scene_reference,
    scene_renderers,
    template_store,
    wardrobe_sheet,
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


def _build_wardrobe_sheet(
    ctx: CtxLike, *, name: str, scene_key: str, base_image: str, out_dir: Path,
    template_id: str, url: str, wardrobe_by_actor: dict[str, str] | None,
    used_text: str, outfits: list[str] | None = None,
    renderer: Any = None, channel: str = "comfy",
) -> dict[str, Any] | None:
    """本场景该角色有 ≥2 套服装时，逐套出完整态底图并横向拼成一张（W1）。

    返回 `WardrobeSheet.to_dict()`；只有一套/没有服装事实/生成失败时返回 `None`
    ——**单套一律不拼**，调用方据此保持旧行为逐字节不变（红线：不为新功能改动老路径）。

    每套底图都走 `wardrobe_catalog` 的完整态口径（穿好/整齐/全身/正面），因此拼图各格
    的姿势与角度天然一致 —— 这正是模型「把拼图认成好几个人」的防线。
    """
    variants = (
        [wardrobe_sheet.WardrobeVariant(index, outfit, outfit) for index, outfit in enumerate(outfits, 1)]
        if outfits else wardrobe_sheet.variants_for_actor(name, wardrobe_by_actor, used_text=used_text)
    )
    if len(variants) < 2:
        return None
    card = {"name": name, "scene_key": scene_key, "identity": {"base_image": base_image}}
    sheet_dir = out_dir / "wardrobe_sheets"
    try:
        for variant in variants:
            generated = character_reference.generate_wardrobe_image(
                card, character=name, key=variant.key, source_text=variant.source_text,
                template_id=template_id, url=url, out_dir=out_dir, force=False,
                outfit_identity=variant.key if outfits else "",
                **({"renderer": renderer, "channel": channel} if renderer is not None else {}),
            )
            if not generated.image_path:
                return {
                    "name": name, "status": "failed", "image_path": "",
                    "used_index": 1, "is_sheet": False,
                    "variants": [item.to_dict() for item in variants],
                    "error": f"第{variant.index}套服装底图失败：{generated.error or '未知错误'}",
                }
            variant.image_path = generated.image_path
        payload, width, height = wardrobe_sheet.compose_sheet(
            [variant.image_path for variant in variants])
        sheet_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w.-]+", "_", name, flags=re.UNICODE).strip("_") or "character"
        # 编号、衣着或定妆变化时用新文件，历史视频重试仍得拿到原图。
        digest = sha256(payload).hexdigest()[:16]
        dest = sheet_dir / (f"{safe}-{digest}.png" if outfits else f"{safe}.png")
        if outfits and not dest.is_file():
            with NamedTemporaryFile(dir=sheet_dir, delete=False) as staged:
                temporary = Path(staged.name)
                try:
                    staged.write(payload)
                    staged.close()
                    temporary.replace(dest)
                finally:
                    temporary.unlink(missing_ok=True)
        elif not outfits:
            dest.write_bytes(payload)
        sheet = wardrobe_sheet.WardrobeSheet(
            name=name, status="generated", image_path=str(dest), variants=variants,
            used_index=wardrobe_sheet.pick_used_index(variants, used_text),
        )
        result = sheet.to_dict()
        result["width"], result["height"] = width, height
        run_trace.emit(ctx, "illustration.wardrobe_sheet",
                       **{key: value for key, value in result.items()
                          if key not in ("name", "variants")})
        return result
    except Exception as exc:  # noqa: BLE001
        return {
            "name": name, "status": "failed", "image_path": "",
            "used_index": 1, "is_sheet": False,
            "variants": [item.to_dict() for item in variants], "error": str(exc),
        }


def prepare_shot_references(
    ctx: CtxLike, repo_id: str, plan: Any, *,
    prompt_profile: str = "anima_tags", prompt_overrides: dict[str, Any] | None = None,
    direct_video: bool = False,
    generate_scene_text: scene_card_llm.GenerateText | None = None,
    wardrobe_by_scene: dict[str, dict[str, list[str]]] | None = None,
    cloud_image: dict[str, Any] | None = None,
) -> tuple[dict[str, dict], dict[str, dict], list[str]]:
    """按场景缓存键备料；任何单项失败只降级该镜，不阻塞分镜图。"""
    settings, preset = _settings(ctx, repo_id)
    output_root = str(ctx.get("output_dir") or settings.get("outputDir") or "")
    if not output_root:
        return {}, {}, ["参考物料未生产：作品输出目录未配置"]
    out_root = repo_meta.engine_repo_dir(output_root, repo_id)
    url = str(settings.get("comfyuiUrl") or COMFYUI_BASE_URL)
    cloud_mode = cloud_image is not None
    if cloud_mode:
        scene_template_id = character_template_id = ""
    else:
        scene_template_id, _scene_template = _template(preset, "text2img")
        character_template_id, _character_template = _template(preset, "img2img")
    cloud_base = str((cloud_image or {}).get("base_url") or "").strip()
    cloud_model = str((cloud_image or {}).get("model") or "").strip()
    cloud_api_key = str((cloud_image or {}).get("api_key") or "")
    cloud_proxy = str((cloud_image or {}).get("proxy") or "")
    cloud_size = str((cloud_image or {}).get("size") or "1024x1024")
    cloud_quality = str((cloud_image or {}).get("quality") or "high")
    cloud_ready = cloud_mode and bool(cloud_base and cloud_model)
    cloud_template_id = f"cloud:{cloud_model or 'unconfigured'}"

    def cloud_generate(prompt: str, base_image: str = "") -> bytes:
        cfg = scene_renderers.CloudConfig(
            base_url=cloud_base, api_key=cloud_api_key, model=cloud_model,
            size=cloud_size, quality=cloud_quality,
            character_base_images={"ref": base_image} if base_image else {},
            proxy=cloud_proxy,
        )
        request = scene_illustration.SceneRequest(
            prompt=prompt, actors=["ref"] if base_image else [],
            reason="shot_reference", fmt=scene_illustration.FMT_GPT_IMAGE,
        )
        image_url = scene_renderers.cloud_renderer(cfg)(request)
        data, _name, _mime = image_gen.load_image_bytes(image_url, proxy=cloud_proxy)
        return data

    scene_renderer = (lambda prompt: cloud_generate(prompt)) if cloud_ready else None
    character_renderer = (
        (lambda prompt, base_image: cloud_generate(prompt, base_image)) if cloud_ready else None
    )
    ref_template_id = cloud_template_id if cloud_mode else character_template_id
    bindings = preset.get("characterLoras") if isinstance(preset.get("characterLoras"), dict) else {}
    overrides = prompt_overrides or {}
    scene_refs: dict[str, dict] = {}
    character_refs: dict[str, dict] = {}
    warnings: list[str] = []
    for scene_key, card in (getattr(plan, "scene_cards", None) or {}).items():
        try:
            if cloud_mode and not cloud_ready:
                result = {
                    "status": "failed", "image_path": "", "channel": "cloud",
                    "error": "已关闭 ComfyUI 图片模板，但未配置云端生图模型，禁止回落本地 ComfyUI",
                }
            else:
                generated = scene_reference.generate_scene_reference(
                    card, template_id=cloud_template_id if cloud_mode else scene_template_id,
                    url=url, out_dir=Path(out_root) / "scene_refs", force=False,
                    negative=str(preset.get("negativePrompt") or scene_reference._DEFAULT_NEGATIVE),
                    **({"generate_text": generate_scene_text} if generate_scene_text is not None else {}),
                    **({"renderer": scene_renderer, "channel": "cloud"} if cloud_mode else {}),
                )
                payload = generated.to_dict()
                result = _public_result(payload)
                if cloud_mode:
                    result["channel"] = "cloud"
                result["prompt_source"] = (
                    "cached" if result.get("status") == "skipped" else (payload.get("card") or {}).get("extractor", "rules")
                )
        except Exception as exc:  # noqa: BLE001
            result = {"status": "failed", "image_path": "", "error": str(exc)}
        result = _public_result(result)
        scene_refs[str(scene_key)] = result
        run_trace.emit(ctx, "illustration.scene_refs", **{**result, "scene_key": str(scene_key)})
        if result["status"] == "failed":
            action = "相关视频等待场景图" if direct_video else "相关镜头回落文生图"
            warnings.append(f"场景 {scene_key} 参考图失败，{action}")
        actors = [str(name).strip() for name in card.get("actors_present") or [] if str(name).strip()]
        for name in actors:
            outfits = (wardrobe_by_scene or {}).get(scene_key, {}).get(name)
            key = f"{scene_key}:{name}"
            base_image = str((bindings.get(name) or {}).get("baseImage") or "")
            if cloud_mode and not cloud_ready:
                character_refs[key] = {
                    "status": "failed", "name": name, "scene_key": str(scene_key),
                    "image_path": "", "channel": "cloud",
                    "error": "已关闭 ComfyUI 图片模板，但未配置云端生图模型，禁止回落本地 ComfyUI",
                }
            elif not base_image or not Path(base_image).is_file():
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
                    if outfits:
                        state_card["wardrobe"] = outfits[0]
                    # W1（2026-12-04）：本场景该角色有 ≥2 套服装 ⇒ 逐套出完整态底图并横拼。
                    # 拼图成功就用它顶替「单套底图」进图生图；只有一套/拼接失败 ⇒ None，
                    # 下面走原有单套分支（旧路径逐字节不变）。
                    sheet = _build_wardrobe_sheet(
                        ctx, name=name, scene_key=str(scene_key), base_image=base_image,
                        out_dir=Path(out_root) / "character_refs" / str(scene_key),
                        template_id=ref_template_id, url=url,
                        wardrobe_by_actor=getattr(plan, "wardrobe_by_actor", None),
                        used_text=str(state_card.get("wardrobe") or ""), outfits=outfits,
                        renderer=character_renderer, channel="cloud" if cloud_mode else "comfy",
                    )
                    if direct_video and outfits and sheet and sheet["status"] == "failed":
                        character_refs[key] = result = {**sheet, "scene_key": str(scene_key)}
                        warnings.append(f"角色 {name} 在场景 {scene_key} 的服装拼图失败，按分镜文字交代")
                        run_trace.emit(ctx, "illustration.character_refs", key=key, **result)
                        continue
                    wardrobe_result = None
                    wardrobe_failed = False
                    if sheet and sheet.get("status") == "generated":
                        # 拼图即本场的身份+服装参考：底图换成拼图，图生图一次吃下全部服装。
                        state_card["identity"]["base_image"] = str(sheet["image_path"])
                        detail = "" if direct_video else f"（本镜用第 {sheet.get('used_index')} 套）"
                        warnings.append(
                            f"角色 {name} 在场景 {scene_key} 有 {len(sheet.get('variants') or [])} 套服装，"
                            f"已横向拼成一张参考图{detail}"
                        )
                    elif str(state_card.get("wardrobe") or "").strip():
                        wardrobe_result = character_reference.generate_wardrobe_image(
                            state_card, character=name, key=str(state_card["wardrobe"]),
                            source_text=str(state_card["wardrobe"]), template_id=ref_template_id,
                            url=url, out_dir=Path(out_root) / "character_refs" / str(scene_key),
                            force=False,
                            outfit_identity=outfits[0] if outfits else "",
                            **({"renderer": character_renderer, "channel": "cloud"} if cloud_mode else {}),
                        )
                        wardrobe_failed = not bool(wardrobe_result.image_path)
                        if wardrobe_result.image_path:
                            state_card["identity"]["base_image"] = wardrobe_result.image_path
                    if direct_video and sheet and sheet.get("status") == "generated":
                        result = {**sheet, "scene_key": str(scene_key)}
                    elif direct_video and wardrobe_result and wardrobe_result.image_path:
                        result = {**wardrobe_result.to_dict(), "name": name, "scene_key": str(scene_key)}
                    elif wardrobe_failed:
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
                            template_id=ref_template_id, url=url,
                            out_dir=Path(out_root) / "character_refs" / str(scene_key), force=False,
                            negative=str(compiled.get("negative_prompt") or character_reference._DEFAULT_NEGATIVE),
                            **({"renderer": character_renderer, "channel": "cloud"} if cloud_mode else {}),
                        )
                        result = generated.to_dict()
                        result["wardrobe"] = wardrobe_result.to_dict() if wardrobe_result else {}
                    if cloud_mode:
                        result["channel"] = "cloud"
                    if isinstance(sheet, dict) and sheet.get("status") == "generated":
                        # W1：拼图信息随角色参考一起下传，视频提示词靠它写「从左往右第 N 套」。
                        result["wardrobe_sheet"] = sheet
                        if result.get("status") != "failed":
                            # 视频参考图用**拼图**（全部服装在一张里），否则只用其中一套。
                            result["image_path"] = str(sheet["image_path"])
                except Exception as exc:  # noqa: BLE001
                    result = {"status": "failed", "name": name, "scene_key": str(scene_key),
                              "image_path": "", "error": str(exc)}
            result = _public_result(result)
            character_refs[key] = result
            run_trace.emit(ctx, "illustration.character_refs", key=key, **result)
            if result["status"] == "failed":
                action = "按分镜文字交代" if direct_video else "相关镜头回落文生图"
                warnings.append(f"角色 {name} 在场景 {scene_key} 的状态参考图失败，{action}")
    return scene_refs, character_refs, warnings
