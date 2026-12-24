from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from app.services import repo_meta
from app.services.agent_contracts import ModelConfig, RunContext
from app.services.llm import normalize_base_url
from app.services.output_lang import payload_output_language


LOCAL_VIDEO_DIRECTOR = "_local_video_director_selection"


def _endpoint(value: str) -> tuple[str, str, int, str] | None:
    try:
        u = urlsplit(normalize_base_url(value.strip()))
        if u.scheme not in ("http", "https") or not u.hostname or u.username is not None or u.query or u.fragment:
            return None
        return u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80), u.path
    except ValueError:
        return None


def _chat_config(payload: Mapping[str, Any]) -> ModelConfig:
    base = str(payload.get("base_url") or "").strip()
    key = str(payload.get("api_key") or "")
    model = str(payload.get("model") or "").strip()
    if (key.strip() or not model or not (endpoint := _endpoint(base))
            or payload.get("chat_proxy_url") or payload.get("proxy")):
        return ModelConfig(base, key, model)
    settings = repo_meta.load_user_state().get("settings")
    cards = settings.get("chatModels") if isinstance(settings, dict) else None
    if isinstance(cards, list):
        # 不以当前活跃卡取代请求卡，也不为同地址同模型的不同账号猜一把密钥。
        matches = {
            str(card.get("apiKey") or "").strip()
            for card in cards if isinstance(card, dict)
            and str(card.get("modelName") or "").strip() == model
            and _endpoint(str(card.get("baseUrl") or "")) == endpoint
        }
        if len(matches) == 1:
            key = next(iter(matches))
    if not key.strip():
        # 本地插件网关（FreePool 等）的自动建卡按设计把 apiKey 留空，
        # 由核心在调用时代取网关口令（2026-12-16）。只认已声明的插件网关。
        from app.plugin_gateway_keys import resolve_chat_gateway_key

        key = resolve_chat_gateway_key(base) or key
    return ModelConfig(base, key, model)


def from_payload(payload: Mapping[str, Any]) -> RunContext:
    """Build the canonical runtime context for both live and queued turns."""
    thread_id = str(payload.get("thread_id") or "home")
    card_name = str(payload.get("card_name") or "").strip()
    card_names = [
        str(name).strip()
        for name in (payload.get("card_names") or [])
        if str(name).strip()
    ]
    bound_cards = list(dict.fromkeys(card_names + ([card_name] if card_name else [])))
    opening_card = str(payload.get("opening_card_name") or "").strip()
    opening_card = opening_card or card_name or (bound_cards[0] if bound_cards else "")
    interaction_mode = str(payload.get("interaction_mode") or "story").strip().lower()
    if interaction_mode not in ("chat", "group_chat"):
        interaction_mode = "story"
    chat_members = [
        str(name).strip()
        for name in (payload.get("chat_members") or [])
        if str(name).strip()
    ]
    mask = payload.get("image_mask")
    output_lang, language_fallback_reason = payload_output_language(payload)

    return RunContext(
        thread_id=thread_id,
        message=str(payload.get("message") or ""),
        images=list(payload.get("images") or []),
        image_mask=dict(mask) if isinstance(mask, Mapping) else None,
        chat=_chat_config(payload),
        generation=ModelConfig(
            str(payload.get("gen_base_url") or ""),
            str(payload.get("gen_api_key") or ""),
            str(payload.get("gen_model") or ""),
        ),
        video=ModelConfig(
            str(payload.get("video_base_url") or ""),
            str(payload.get("video_api_key") or ""),
            str(payload.get("video_model") or ""),
        ),
        embedding=ModelConfig(
            str(payload.get("embed_base_url") or ""),
            str(payload.get("embed_api_key") or ""),
            str(payload.get("embed_model") or "embedding-3"),
        ),
        size=str(payload.get("size") or "1024x1024"),
        image_quality=str(payload.get("image_quality") or "high"),
        output_dir=str(payload.get("output_dir") or ""),
        repo_id=str(payload.get("repo_id") or thread_id),
        message_id=str(payload.get("message_id") or ""),
        proxy_url=str(payload.get("proxy_url") or ""),
        chat_proxy_url=str(payload.get("chat_proxy_url") or ""),
        gen_proxy_url=str(payload.get("gen_proxy_url") or ""),
        video_proxy_url=str(payload.get("video_proxy_url") or ""),
        embed_proxy_url=str(payload.get("embed_proxy_url") or ""),
        search_provider=str(payload.get("search_provider") or ""),
        route_model=str(payload.get("route_model") or ""),
        provider_profile=str(payload.get("provider_profile") or "openai_compatible"),
        style_template=str(payload.get("style_template") or ""),
        agent_id=str(payload.get("agent_id") or ""),
        stream_output=bool(payload.get("stream_output", False)),
        approval_id=str(payload.get("approval_id") or ""),
        approval_action=str(payload.get("approval_action") or ""),
        edited_prompt=str(payload.get("edited_prompt") or ""),
        forced_route=str(payload.get("forced_route") or ""),
        user_message_id=str(payload.get("user_message_id") or ""),
        workspace_mode=str(payload.get("workspace_mode") or "story"),
        interaction_mode=interaction_mode,
        chat_members=list(dict.fromkeys(chat_members)),
        context_max_tokens=int(payload.get("context_max_tokens", 20_000)),
        context_count=int(payload.get("context_count", 6)),
        compact_trigger_pct=max(0, min(100, int(payload.get("compact_trigger_pct", 80)))),
        selfheal_attempts=max(0, min(5, int(payload.get("selfheal_attempts", 3)))),
        chat_guard_max_chars=max(0, min(5000, int(payload.get("chat_guard_max_chars", 900)))),
        chat_default_max_tokens=max(
            0, min(131_072, int(payload.get("chat_default_max_tokens", 0))),
        ),
        chat_followup_max=max(0, min(10, int(payload.get("chat_followup_max", 3)))),
        chat_reopen_max=max(0, min(10, int(payload.get("chat_reopen_max", 2)))),
        chat_initiative_idle_minutes=max(
            0, min(10_080, int(payload.get("chat_initiative_idle_minutes", 120))),
        ),
        chat_initiative_cooldown_minutes=max(
            0, min(10_080, int(payload.get("chat_initiative_cooldown_minutes", 360))),
        ),
        chat_initiative_daily_max=max(
            0, min(100, int(payload.get("chat_initiative_daily_max", 6))),
        ),
        chat_cadence=(
            str(payload.get("chat_cadence") or "normal")
            if str(payload.get("chat_cadence") or "normal") in ("quiet", "normal", "frequent")
            else "normal"
        ),
        chat_active_window_minutes=max(
            0, min(1_440, int(payload.get("chat_active_window_minutes", 15))),
        ),
        chat_max_bot_turns=max(1, min(50, int(payload.get("chat_max_bot_turns", 5)))),
        chat_min_affinity=max(-100, min(100, int(payload.get("chat_min_affinity", 30)))),
        chat_quiet_start=str(payload.get("chat_quiet_start", "00:30") or ""),
        chat_quiet_end=str(payload.get("chat_quiet_end", "08:30") or ""),
        chat_group_activity=(
            str(payload.get("chat_group_activity") or "normal")
            if str(payload.get("chat_group_activity") or "normal") in ("quiet", "normal", "lively")
            else "normal"
        ),
        # 2026-09-04 设置整合：智能体参数预设（采样 + 输入/输出上限）从 settings 注入，
        # 后端不再从 preset 顶层取这些字段（preset_store.sampling_params 已废弃）。
        # 字段缺省由 `_roleplay_sampling` / chat 透传层用 builtin default 兜底。
        preset_sampling=payload.get("preset_sampling") or {},
        history_override=payload.get("history") if "history" in payload else None,
        story_turn=max(0, int(payload.get("story_turn") or 0)),
        character_dir=str(payload.get("character_dir") or ""),
        card_name=opening_card,
        card_names=bound_cards,
        opening_card_name=opening_card,
        preset_dir=str(payload.get("preset_dir") or ""),
        preset_name=str(payload.get("preset_name") or ""),
        user_name=str(payload.get("user_name") or ""),
        user_persona=str(payload.get("user_persona") or ""),
        persona_bound=bool(payload.get("persona_bound", False)),
        worldbook_dir=str(payload.get("worldbook_dir") or ""),
        worldbook_name=str(payload.get("worldbook_name") or ""),
        illustrate=bool(payload.get("illustrate", False)),
        comfy_illustrate=bool(payload.get("comfy_illustrate", False)),
        comfy_audio=bool(payload.get("comfy_audio", False)),
        comfy_video=bool(payload.get("comfy_video", False)),
        video_mode=str(payload.get("video_mode") or ""),
        prompt_profile=str(payload.get("prompt_profile") or "anima_tags"),
        prompt_profile_kind=str(payload.get("prompt_profile_kind") or ""),
        video_prompt_template_id=str(payload.get("video_prompt_template_id") or ""),
        video_template_id=str(payload.get("video_template_id") or ""),
        video_duration_hint=max(0, int(payload.get("video_duration_hint") or 0)),
        # 生成输出语言（属主 output_lang.py）：wire 具体值优先，空/非法回退 user_state。
        output_lang=output_lang,
        extras={"language_fallback_reason": language_fallback_reason},
        appearance_source=str(payload.get("appearance_source") or "worldbook"),
        illustration_viewpoint=str(payload.get("illustration_viewpoint") or ""),
        reference_form_override=str(payload.get("reference_form_override") or ""),
        template_disabled_slots=[
            str(x) for x in (payload.get("template_disabled_slots") or [])
            if str(x).strip()
        ],
        illustration_batch_count=max(0, int(payload.get("illustration_batch_count") or 0)),
        character_base_images=dict(payload.get("character_base_images") or {}),
        illustration_actor_names=list(payload.get("illustration_actor_names") or []),
        style_base_image=str(payload.get("style_base_image") or ""),
        attachments=list(payload.get("attachments") or []),
    )
