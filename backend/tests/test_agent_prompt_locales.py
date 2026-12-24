import json
from dataclasses import replace

import pytest

from app.services import agent_prompt_locales, output_lang
from app.services.agent_task_contracts import (
    AuthorizationLevel, ReviewStatus, TaskStatus, contract_fields,
)


def test_all_supported_languages_have_complete_prompt_packages():
    assert agent_prompt_locales.supported_prompt_languages() == tuple(sorted(output_lang.OUTPUT_LANGS))
    assert agent_prompt_locales.validate_prompt_locales() == ()

    for language in ("zh", "en", "ja", "ko"):
        locale, fallback = agent_prompt_locales.get_prompt_locale(language)
        assert fallback is False
        assert locale.language == language
        assert set(locale.failure_messages) == {"missing_evidence", "review_failed", "blocked"}
        assert {
            "roleplay", "world", "curator", "generate", "img2img", "video_director", "video", "review",
        } <= set(locale.domain_system_prompts)
        assert locale.domain_system_prompts["video_director"] != locale.domain_system_prompts["video"]


def test_unknown_language_falls_back_to_zh_and_reports_fallback():
    locale, fallback = agent_prompt_locales.get_prompt_locale("fr")
    assert locale.language == "zh"
    assert fallback is True


def test_prompt_locale_validation_detects_missing_contract_marker():
    locale, _ = agent_prompt_locales.get_prompt_locale("en")
    broken = dict(agent_prompt_locales._LOCALES)
    broken["en"] = replace(locale, worker_report_contract="status only")
    errors = agent_prompt_locales.validate_prompt_locales(broken)
    assert any("worker_report_contract" in error for error in errors)


@pytest.mark.parametrize("language", output_lang.OUTPUT_LANGS)
def test_localized_contracts_use_the_same_complete_fields_and_enum_values(language):
    locale, _ = agent_prompt_locales.get_prompt_locale(language)
    for prompt, key, enum in (
        (locale.orchestrator_system, "delegation_request", AuthorizationLevel),
        (locale.delegation_system, "worker_report", TaskStatus),
        (locale.worker_report_contract, "worker_report", TaskStatus),
        (locale.reviewer_system, "review_result", ReviewStatus),
    ):
        schema = json.loads(prompt.splitlines()[-1])
        assert "task_id" in schema["required"]
        assert schema["additionalProperties"] is False
        assert tuple(schema["required"]) == tuple(schema["properties"]) == contract_fields()[key]
        enum_key = "authorization_level" if key == "delegation_request" else "status"
        assert schema["properties"][enum_key]["enum"] == [item.value for item in enum]
        assert schema["properties"]["evidence"] == {"type": "array", "items": {"type": "string"}}
        if key == "delegation_request":
            assert schema["properties"]["language"]["enum"] == list(output_lang.OUTPUT_LANGS)


@pytest.mark.parametrize("lang,markers", [
    ("zh", ("直接回答", "独立会话", "依赖", "授权", "验收", "修复")),
    ("en", ("directly", "separate sessions", "dependencies", "authorization", "acceptance", "repair")),
    ("ja", ("直接回答", "別のセッション", "依存", "承認", "受け入れ", "修正")),
    ("ko", ("직접 답변", "별도 세션", "의존", "승인", "검수", "수정")),
])
def test_orchestrator_preserves_the_same_division_of_work(lang, markers):
    locale, _ = agent_prompt_locales.get_prompt_locale(lang)
    assert all(marker in locale.orchestrator_system for marker in markers)
    assert "authorization_level" in locale.delegation_system
    assert locale.automatic_messages["plan"].startswith(locale.orchestrator_system.splitlines()[0] + "\n")
    assert "summary" in locale.automatic_messages["worker"]
    assert all(field in locale.automatic_messages["review"] for field in (
        "task.acceptance_criteria", "deliverable", "evidence[i]", "passed", "failed", "blocked",
    ))


@pytest.mark.parametrize("language,field,bad", [
    ("ko", "orchestrator_system", "수정을安排합니다."),
    ("zh", "delegation_system", "日本語で答える"),
    ("en", "reviewer_system", "Check the 증거."),
    ("ja", "worker_report_contract", "报告只写中文。"),
    ("ko", "failure_messages", "   "),
    ("en", "failure_messages", "Failed. 失败"),
    ("ja", "domain_system_prompts", " "),
    ("ko", "domain_system_prompts", "정확히安排하세요."),
])
def test_locale_rejects_empty_or_mixed_language_items(language, field, bad):
    locales = dict(agent_prompt_locales._LOCALES)
    pack = locales[language]
    original = getattr(pack, field)
    if isinstance(original, str):
        # Keep the JSON schema intact: only the language of the text is wrong.
        bad = bad + original
    else:
        bad = {**original, next(iter(original)): bad}
    locales[language] = replace(pack, **{field: bad})
    errors = agent_prompt_locales.validate_prompt_locales(locales)
    assert any(language in message and field in message for message in errors)
    assert not any("invalid schema" in message for message in errors)


def test_localized_package_must_match_supported_locales_and_role_keys():
    locales = dict(agent_prompt_locales._LOCALES)
    locales["fr"] = locales.pop("ja")
    locales["ko"] = replace(locales["ko"], domain_system_prompts={})
    locales["en"] = replace(locales["en"], failure_messages={})
    errors = agent_prompt_locales.validate_prompt_locales(locales)
    assert any("fr: unsupported locale" in message for message in errors)
    assert any("ja: missing locale" in message for message in errors)
    assert any("ko: domain_system_prompts" in message for message in errors)
    assert any("en: failure_messages" in message for message in errors)


def test_prompt_validation_catches_wrong_status_and_missing_task_id():
    locales = dict(agent_prompt_locales._LOCALES)
    pack = locales["en"]
    locales["en"] = replace(
        pack, reviewer_system=pack.reviewer_system.replace("passed", "accepted"),
        worker_report_contract=pack.worker_report_contract.replace("task_id", "wrong_task_id"),
    )
    errors = agent_prompt_locales.validate_prompt_locales(locales)
    assert any("reviewer_system" in message for message in errors)
    assert any("worker_report_contract" in message for message in errors)


def test_prompt_packs_are_protected_from_mutating_callers():
    pack, _ = agent_prompt_locales.get_prompt_locale(" KO ")
    assert pack.language == "ko"
    for mapping in (pack.domain_system_prompts, pack.failure_messages):
        with pytest.raises(TypeError):
            mapping[next(iter(mapping))] = "修改"
    with pytest.raises(TypeError):
        agent_prompt_locales._LOCALES["ko"] = agent_prompt_locales._LOCALES["zh"]
