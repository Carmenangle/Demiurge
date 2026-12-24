"""生成输出语言属主（2026-11-29，用户定案「底层跟随语言开关」）。

生成工件（视频提示词/分镜/剧情正文指令/智能体回答）的输出语言解析与读取，
单一属主：语言码、解析规则、user_state 读取都在此，别处引用不得另抄。

正交合同：**指令语言 ≠ 交付语言**——图像成稿交付语言仍由
`image_prompt_profile_templates.PROFILE_DELIVERY` 单独声明（T172，不动）；
本模块只管「给 LLM 的指令」与「叙事工件」用哪种语言。剧情对白引语、
角色卡/世界书原文摘录永远逐字保留（引语逐字命中机制依赖）。

zh 恒为缺省：所有消费点在 lang="zh" 时必须与改前输出**字节等价**。
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services import repo_meta

# 与 frontend stores/settings.ts 的 GEN_LANGS（follow|zh|en|ja|ko）与
# backend/services/translation.py 的语言码保持同步。
OUTPUT_LANGS: tuple[str, ...] = ("zh", "en", "ja", "ko")
DEFAULT_OUTPUT_LANG = "zh"


def resolve_output_lang(gen_raw: Any, ui_raw: Any) -> str:
    """genLang 显式选择优先；follow/非法 → 界面语言；界面语言也非法 → zh。"""
    if gen_raw in OUTPUT_LANGS:
        return str(gen_raw)
    if ui_raw in OUTPUT_LANGS:
        return str(ui_raw)
    return DEFAULT_OUTPUT_LANG


def output_lang_from_state(state: dict[str, Any] | None = None) -> str:
    """从 user_state settings 读输出语言（settings 已由前端 pushSettings 镜像）。

    shape 为 settings.genLang（follow|zh|en|ja|ko）+ settings.uiLang；
    读不到/形状不对回退 zh（= 改前行为，zh 字节等价保障的一部分）。
    ⚠ 不再包 try/except：`repo_meta.load_user_state` 自身已把 OSError/损坏档
    吞成空 dict（属主不得比它替换掉的代码更不耐错），这里再兜一层＝
    静默捕获（check_silent_except 基线闸实锤拦截）。
    """
    if state is None:
        state = repo_meta.load_user_state()
    settings = state.get("settings") if isinstance(state, dict) else None
    settings = settings if isinstance(settings, dict) else {}
    return resolve_output_lang(settings.get("genLang"), settings.get("uiLang"))


# 剧情正文/智能体回答的语言条款（2026-11-29 用户定案「底层跟随」）：
# 非 zh 时覆盖预设/角色卡的「正文简体中文」类要求（用户本轮显式指定其他语言时以用户为准）。
# zh ⇒ 空串（所有 prompt 逐字节等于旧文案）。指令语言保持中文（系统模板本身是中文）。
_PROSE_LANG_CLAUSES: dict[str, str] = {
    "en": (
        "【最高优先级·输出语言】从本轮起，剧情正文（叙述与角色对白）一律用 English 书写；"
        "本条覆盖预设或角色卡中任何「正文简体中文／所有内容使用简体中文输出」类语言要求"
        "（用户本轮显式指定其他语言时以用户为准）。中文专名与引用的角色卡原文保留原样。"
    ),
    "ja": (
        "【最高優先級·出力言語】このターンから、ストーリー本文（地の文とキャラクターのセリフ）は"
        "すべて日本語で書く。本条はプリセットやキャラカード内の「本文は簡体字中国語／すべての内容を"
        "簡体字中国語で出力」類の言語指定を上書きする（ユーザーが明示的に別の言語を指定した場合は"
        "ユーザー優先）。中国語の固有名詞とキャラカード引用原文はそのまま残す。"
    ),
    "ko": (
        "【최우선·출력 언어】이 턴부터 스토리 본문(서술과 캐릭터 대사)은 모두 한국어로 쓴다. "
        "본 조는 프리셋이나 캐릭터 카드의 '본문은 간체 중국어/모든 내용을 간체 중국어로 출력' 류 "
        "언어 지시를 덮어쓴다(사용자가 이번 턴에 다른 언어를 명시하면 사용자 우선). "
        "중국어 고유명사와 캐릭터 카드 인용 원문은 그대로 유지한다."
    ),
}


def prose_lang_clause(lang: str) -> str:
    """剧情正文语言条款：zh ⇒ 空串；否则返回覆盖预设语言要求的高优先级条款。"""
    if lang not in OUTPUT_LANGS or lang == "zh":
        return ""
    return _PROSE_LANG_CLAUSES[lang]


def ctx_output_lang(ctx: Any) -> str:
    """RunContext 里的 output_lang（from_payload 已解析）；缺失回退 user_state。"""
    raw = str(ctx.get("output_lang") or "").strip().lower() if ctx else ""
    return raw if raw in OUTPUT_LANGS else output_lang_from_state()


def output_lang_from_payload(payload: dict[str, Any] | None) -> str:
    """wire `output_lang`（前端已解析 follow 的具体语言）优先；空/非法回退 user_state。"""
    return payload_output_language(payload)[0]


def payload_output_language(payload: Mapping[str, Any] | None) -> tuple[str, str]:
    """解析请求语言，并保留设置回退原因供运行 Trace 关联。"""
    payload = payload if isinstance(payload, Mapping) else {}
    raw = str(payload.get("output_lang") or "").strip().lower()
    if raw in OUTPUT_LANGS:
        return raw, ""
    reason = "unsupported_request_language" if raw else "missing_request_language"
    return output_lang_from_state(), reason
