"""The desktop settings projection and permitted patch for paired clients."""
from __future__ import annotations

from app.services.secret_fields import MODEL_LIST_KEYS, MODEL_OBJ_KEYS, public_projection

_WRITABLE = frozenset({
    "theme", "uiLang", "genLang", "activePresetName", "activeUserPersonaId",
    "userName", "userPersona", "userPersonas", "activeAgentId", "promptTemplateId",
    "illustrate", "promptOnlyGeneration", "streamOutput", "contextReminderTokens",
    "contextMaxTokens", "compactTriggerPct", "selfhealAttempts", "presetSampling",
    "chatBgPath", "chatBgOpacity", "chatBgFit", "chatBgScale", "chatBgPosX", "chatBgPosY",
    "chatRoomAutoChat", "chatRoomMediaInsert", "chatRoomAvatarUpdate",
    "chatGuardMaxChars", "chatDefaultMaxTokens", "chatOutputCapVersion", "chatFollowupMax",
    "chatReopenMax", "chatInitiativeIdleMinutes", "chatInitiativeCooldownMinutes",
    "chatInitiativeDailyMax", "chatCadence", "chatActiveWindowMinutes", "chatMaxBotTurns",
    "chatMinAffinity", "chatQuietStart", "chatQuietEnd", "chatGroupActivity",
    "mediaInsert", "styleLoraGroups", "translateSource", "translateTarget", "translateDomain",
})

# The mobile client needs desktop paths to address existing works and source libraries.
# They are read-only over the paired connection.
_READABLE = _WRITABLE | frozenset({
    "outputDir", "workflowDir", "characterDir", "worldbookDir", "presetDir",
    "comfyuiUrl", "comfyExtra", "comfyRoute", "liquidGlass", "imageStyle", "stylePresets",
    "promptTemplatesMigrated", "searchProvider", "agentAccessMode", "translateProvider",
    "providerProfileSemanticsVersion", "audioModels", "activeAudioModelId",
    "activeChatModelId", "activeImageModelId", "activeVideoModelId",
    "activeEmbedPresetId", "activeVlmPresetId", *MODEL_LIST_KEYS, *MODEL_OBJ_KEYS,
})


def read_settings(settings: dict | None) -> dict | None:
    if settings is None:
        return None
    return {key: public_projection(value, key)
            for key, value in settings.items() if key in _READABLE}


def merge_settings(patch: dict, stored: object) -> dict:
    base = stored if isinstance(stored, dict) else {}
    return {**base, **{key: public_projection(value, key)
                       for key, value in patch.items() if key in _WRITABLE}}
