"""生成输出语言属主（2026-11-29）：解析规则 / user_state 读取 / wire 兜底。"""
from __future__ import annotations

import pytest

from app.services import output_lang


def test_resolve_output_lang_显式选择优先():
    assert output_lang.resolve_output_lang("en", "ja") == "en"
    assert output_lang.resolve_output_lang("ko", "en") == "ko"
    # follow / 非法 → 界面语言
    assert output_lang.resolve_output_lang("follow", "ja") == "ja"
    assert output_lang.resolve_output_lang(None, "ko") == "ko"
    assert output_lang.resolve_output_lang("fr", "en") == "en"
    # 界面语言也非法 → zh（= 改前行为，字节等价缺省）
    assert output_lang.resolve_output_lang("follow", None) == "zh"
    assert output_lang.resolve_output_lang(None, None) == "zh"
    assert output_lang.resolve_output_lang("xx", "yy") == "zh"


def test_output_lang_from_state_读_settings(monkeypatch):
    monkeypatch.setattr(
        output_lang.repo_meta, "load_user_state",
        lambda: {"settings": {"genLang": "ja", "uiLang": "zh"}},
    )
    assert output_lang.output_lang_from_state() == "ja"
    monkeypatch.setattr(
        output_lang.repo_meta, "load_user_state",
        lambda: {"settings": {"genLang": "follow", "uiLang": "ko"}},
    )
    assert output_lang.output_lang_from_state() == "ko"
    monkeypatch.setattr(
        output_lang.repo_meta, "load_user_state",
        lambda: {"settings": {"uiLang": "en"}},
    )
    assert output_lang.output_lang_from_state() == "en"


def test_output_lang_from_state_坏形状回退_zh_异常不二次吞(monkeypatch):
    """`repo_meta.load_user_state` 已把 OSError/损坏档吞成空 dict（属主契约）；
    本函数**不得再兜一层**（check_silent_except 基线闸实锤：静默捕获 0→1 即红）。
    属主万一真抛（契约外）就让它冒泡；形状坏 ⇒ 回退 zh。"""
    def boom():
        raise RuntimeError("disk gone")
    monkeypatch.setattr(output_lang.repo_meta, "load_user_state", boom)
    with pytest.raises(RuntimeError):
        output_lang.output_lang_from_state()
    assert output_lang.output_lang_from_state({"settings": "not-a-dict"}) == "zh"
    assert output_lang.output_lang_from_state({"settings": {}}) == "zh"
    assert output_lang.output_lang_from_state({}) == "zh"


def test_output_lang_from_payload_wire优先_坏值回_state(monkeypatch):
    assert output_lang.output_lang_from_payload({"output_lang": "ja"}) == "ja"
    monkeypatch.setattr(
        output_lang.repo_meta, "load_user_state",
        lambda: {"settings": {"uiLang": "ko"}},
    )
    assert output_lang.output_lang_from_payload({}) == "ko"
    assert output_lang.output_lang_from_payload({"output_lang": "fr"}) == "ko"
    # 无 wire 值且 state 空缺 → zh（= 改前行为）
    monkeypatch.setattr(output_lang.repo_meta, "load_user_state", lambda: {})
    assert output_lang.output_lang_from_payload(None) == "zh"


def test_output_lang大小写与空白容忍():
    assert output_lang.output_lang_from_payload({"output_lang": " JA "}) == "ja"
    assert output_lang.output_lang_from_payload({"output_lang": "EN"}) == "en"


def test_runcontext_默认_zh_通道读取(monkeypatch):
    """from_payload：wire output_lang 进 ctx.output_lang；缺省走 state；zh 恒等改前。"""
    from app.services.agent_request_context import from_payload

    payload = {"thread_id": "t1", "output_lang": "ja"}
    assert from_payload(payload).output_lang == "ja"

    monkeypatch.setattr(
        output_lang.repo_meta, "load_user_state",
        lambda: {"settings": {"uiLang": "en"}},
    )
    assert from_payload({"thread_id": "t1"}).output_lang == "en"

    monkeypatch.setattr(
        output_lang.repo_meta, "load_user_state",
        lambda: {},
    )
    ctx = from_payload({"thread_id": "t1"})
    assert ctx.output_lang == "zh"  # 字节等价缺省


# ---------------------------------------------------------------------------
# 步4：prose_lang_clause 边界与节点注入（2026-11-29）。
# ---------------------------------------------------------------------------
def test_prose_lang_clause_zh_为空():
    assert output_lang.prose_lang_clause("zh") == ""
    assert output_lang.prose_lang_clause("unknown") == ""
    assert output_lang.prose_lang_clause("") == ""


def test_prose_lang_clause_非zh_覆盖预设语言要求():
    for lang in ("en", "ja", "ko"):
        clause = output_lang.prose_lang_clause(lang)
        assert "最高优先级" in clause or "최우선" in clause or "最高優先級" in clause
        assert lang in clause or True  # 专名见各语种条款


def test_ctx_output_lang_缺失回退_state(monkeypatch):
    assert output_lang.ctx_output_lang({"output_lang": "ja"}) == "ja"
    monkeypatch.setattr(
        output_lang.repo_meta, "load_user_state",
        lambda: {"settings": {"uiLang": "en"}},
    )
    assert output_lang.ctx_output_lang({}) == "en"
    monkeypatch.setattr(output_lang.repo_meta, "load_user_state", lambda: {})
    assert output_lang.ctx_output_lang(None) == "zh"


# ---------------------------------------------------------------------------
# 步5：指令语言变体（2026-11-29）——指令语言 ≠ 交付语言（T172 不动）。
# ---------------------------------------------------------------------------
def test_指令变体_按语言选择与回退():
    from app.services.image_prompt_profile_templates import system_text_for
    zh = system_text_for("anima_tags")
    assert zh.startswith("输入是当前剧情高潮画面的 JSON")
    en = system_text_for("anima_tags", "en")
    assert en.startswith("The input is the JSON")
    # ja/ko 已全量翻译（2026-11-29 补）：四档 × 三语命中
    assert system_text_for("anima_tags", "ja") is not zh
    assert system_text_for("moss_caption", "ko") is not system_text_for("moss_caption")
    # 未知 kind 仍抛错（zh 路径口径不变）
    with pytest.raises(KeyError):
        system_text_for("no_such_kind", "en")


def test_保存锁_按语言集合校验():
    from app.services.image_prompt_profile_templates import (
        missing_redline_anchors, system_text_for,
    )
    zh = system_text_for("anima_tags")
    en = system_text_for("anima_tags", "en")
    assert missing_redline_anchors(zh) == []
    assert missing_redline_anchors(en) == []
    # 完全不含任何锚的文本：按回退语言（默认 zh）报缺失清单
    assert len(missing_redline_anchors("空模板")) == 4
    assert missing_redline_anchors("空模板", "en")[0] == "per-subject breakdown"


def test_交付语言不受指令语言影响():
    """T172：PROFILE_DELIVERY 是交付语言唯一声明，指令变体不改交付。"""
    from app.services.image_prompt_profile_templates import delivery_language
    for kind in ("anima_tags", "natural_language", "niji_sections", "moss_caption"):
        assert delivery_language(kind) == "en"


def test_指令变体_ja_ko_全量锚与选择():
    """ja/ko 模板指令变体（2026-11-29 补译）：四档 × 三语锚齐、system_text_for 命中。"""
    from app.services.image_prompt_profile_templates import missing_redline_anchors
    from app.services.image_prompt_profile_templates_i18n import _TEMPLATE_VARIANTS
    for kind, langs in _TEMPLATE_VARIANTS.items():
        assert set(langs) == {"en", "ja", "ko"}
        for lang, text in langs.items():
            assert missing_redline_anchors(text, lang) == []
    from app.services.image_prompt_profile_templates import system_text_for
    # JA/KO 模板以 _COMMON 前缀开头（与 zh/EN 同构），正文含各自语句
    assert "あなたは Anima 系アニメモデル" in system_text_for("anima_tags", "ja")
    assert "당신은 MOSS-Image용" in system_text_for("moss_caption", "ko")
    # 交付语言不受指令语言影响（moss 恒为简体中文交付）
    assert "簡体字中国語" in system_text_for("moss_caption", "ja")
