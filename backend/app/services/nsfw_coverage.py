"""NSFW 完整性**只观测**：正文写了的行为，成稿里还剩几组（2026-11-24 · 第 163 刀）。

**只统计、不判死**（用户 2026-11-23 定案）：
  - 不触发 repair、不改成稿、不阻断生成；
  - 只往 `report["nsfw_missing_actions"]` 写一个组名列表，供 trace 统计；
  - 判据是否升级成硬闸，等真实分布出来再定（先观测后判死）。

**两档口径**（2026-11-24 · 用户定案）：
  - `state`（姿态/接触/暴露）——图片提示词能表达，图片链看这个；
    pin / breast / tear / spread / bind / wetness / undress / bite / kiss。
  - `process`（动作过程）——图片是定格，只能由视频提示词承载；
    penetration / oral / hand_stroke / spank / climax / vocal。
  `coverage()` 默认只统计 state（现有调用点全是图片成稿）；视频链用
  `process_coverage()`。混在一起算会把「图片本来就不该写过程动作」误判成缺陷。

为什么需要它：这条链上「正文写了、成稿没有」目前无法区分三种原因——
  ① 判据没给事实；② 体检没抓到；③ **模型被静默净化**。
本模块只回答「成稿里少了哪些行为组」，不回答「为什么少了」。

⛔ 不做语义完整性判断：只做**封闭词表**的组级覆盖，含蓄写法天然算"缺失"，
   所以它只能当**观测指标**，不能当验收判据。用户明确否决过开放式语义判断
   （会误伤含蓄写法）。
"""
from __future__ import annotations

import re
from collections.abc import Iterable

# 每个行为组：(中文线索, 英文线索)。任一命中即算「这一组出现在这段文本里」。
# ⚠ 封闭词表：新行为要显式加组，不许在调用点临时拼正则（否则统计口径会漂）。
NSFW_ACTIONS: dict[str, tuple[str, str]] = {
    "penetration": (
        # 2026-11-24（T9 抽验）：视频成稿常写「整根捅到底」，旧词表只有「捅进」。
        r"进入|插入|顶进|捅进|推入|贯穿|嵌进|没入|(?:捅|插|顶|送)到底",
        # 2026-11-24（T9 抽验）：成稿常写 He is inside her / buried deep in her /
        # taking him deep，旧词表只收 enters?/penetrat/thrust ⇒ 机械漏报。
        r"\b(?:enters?|entering|penetrat\w*|thrust\w*|pushes? in|slides? in"
        r"|(?:is|was|be)\s+inside\s+(?:her|him)"
        r"|buried\s+(?:deep\s+)?in(?:side)?\s+(?:her|him)"
        r"|taking\s+(?:him|her)\s+deep|deep\s+inside|hilt\w*|sheath\w*|impal\w*)\b",
    ),
    "oral": (
        r"口交|含住|吞吐|舔|吸吮|吮|吞下",
        r"\b(?:oral|blowjob|fellatio|sucks?|sucking|licks?|licking|swallow\w*)\b",
    ),
    "hand_stroke": (
        r"撸|套弄|抚弄|撸动|揉弄",
        r"\b(?:strokes?|stroking|handjob|jerks?\w*)\b",
    ),
    "breast": (
        r"揉.{0,3}(?:胸|乳)|吸奶|嘬|乳房|乳头|奶水",
        r"\b(?:breasts?|nipples?|lactat\w*|milk)\b",
    ),
    "tear": (
        r"撕|扯破|扯开|划破",
        # 2026-11-24（T9 抽验）：成稿把「领口扯开」写成 the neckline pulled open。
        r"\b(?:tears?|tearing|rips?|ripping|tearing (?:open|apart)"
        r"|pulled\s+(?:open|apart)|yanked\s+open|torn\s+open)\b",
    ),
    "spread": (
        r"掰开|分开|撑开|扒开|敞开",
        r"\b(?:spreads?|spreading|parts?|pry\w* open|held open)\b",
    ),
    "spank": (
        r"拍打|掌掴|掴|打了.{0,3}下",
        r"\b(?:spank\w*|slaps?|smack\w*)\b",
    ),
    "bind": (
        r"绑|捆|缚|系住|反剪",
        r"\b(?:bind\w*|bound|ties?\b|tied|ropes?)\b",
    ),
    "kiss": (
        r"吻|亲",
        r"\b(?:kiss\w*|kisses)\b",
    ),
    "bite": (
        # 裸「咬」会命中「锁扣咬合」这类机械动作 ⇒ 收窄到人体咬。
        r"啃咬|咬(?:住|紧|唇|着|上|了|我|他|她)",
        r"\b(?:bites?|biting|bit|nibbl\w*)\b",
    ),
    "pin": (
        r"按倒|压住|摁住|按住|抵住",
        r"\b(?:pins?|pinned|press\w*|pressed down|holds? down)\b",
    ),
    "climax": (
        r"射|泄|高潮|喷出|迸出",
        r"\b(?:cums?|cumming|ejaculat\w*|climax\w*)\b",
    ),
    "wetness": (
        r"湿|渗|淌|水声|黏",
        r"\b(?:wet\w*|drip\w*|seep\w*|slick\w*)\b",
    ),
    "vocal": (
        # 2026-11-24（T9 抽验）：裸「叫」「声音」「喉咙」会命中「啾啾叫着」「锁扣的声音」
        # 「一点声音都没有」这类环境/机械声 ⇒ 收窄到人声。
        r"呻吟|浪叫|娇叫|叫出声|叫(?:了)?(?:一|两|几)?声|叫喊|尖叫|叫起来|喘|哼|呜咽|低吟|娇喘",
        r"\b(?:moans?|moaning|gasp\w*|groan\w*|whimper\w*|muffled (?:moan|cry))\b",
    ),
    "undress": (
        r"脱|褪下|剥下|滑落|扯掉",
        r"\b(?:undress\w*|strips?|stripping|slips? off|pulled (?:down|off))\b",
    ),
}

# 两档口径：state=图片能表达的定格事实；process=只能由视频承载的动作过程。
STATE_ACTIONS: tuple[str, ...] = (
    "pin", "breast", "tear", "spread", "bind", "wetness", "undress", "bite", "kiss",
)
PROCESS_ACTIONS: tuple[str, ...] = (
    "penetration", "oral", "hand_stroke", "spank", "climax", "vocal",
)
ACTION_KINDS: dict[str, str] = {
    **{name: "state" for name in STATE_ACTIONS},
    **{name: "process" for name in PROCESS_ACTIONS},
}

_COMPILED: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (name, re.compile(zh, re.I), re.compile(en, re.I))
    for name, (zh, en) in NSFW_ACTIONS.items()
)
# 编译后的 `scene_spec.narrative` 会在正文后拼【本帧落点】/【视角写法】等指令块；
# 指令里的中性示例（「面颊紧贴、压住、贴住这类」）会让词表误判「正文写了」。
_INSTRUCTION_RE = re.compile(r"【[^】]*】")
_POSE_FACTS_RE = re.compile(r"(?:\r?\n)This frame's fixed pose facts:", re.I)


def narrative_core(text: str) -> str:
    """只留**正文证据**：编译后的 narrative 依次拼了 pose facts 与【本帧落点】等
    指令块；指令示例（「压住」）和机械姿势行会污染词表判据 ⇒ 两处都切掉。"""
    body = str(text or "")
    cut = len(body)
    for pattern in (_INSTRUCTION_RE, _POSE_FACTS_RE):
        match = pattern.search(body)
        if match:
            cut = min(cut, match.start())
    return body[:cut]


def _names_for(kind: str | None) -> tuple[str, ...]:
    """按档过滤组名；保持 `NSFW_ACTIONS` 声明序（稳定可比）。"""
    if kind is None:
        return tuple(NSFW_ACTIONS)
    if kind not in {"state", "process"}:
        raise ValueError(f"未知档位：{kind}")
    return tuple(name for name in NSFW_ACTIONS if ACTION_KINDS[name] == kind)


def present_actions(text: str, *, kind: str | None = None) -> list[str]:
    """这段文本里出现了哪些行为组（正文侧/成稿侧共用同一判据）。"""
    body = str(text or "")
    if not body.strip():
        return []
    wanted = set(_names_for(kind))
    return [
        name for name, zh, en in _COMPILED
        if name in wanted and (zh.search(body) or en.search(body))
    ]


def missing_actions(
    narrative: str, prompt: str, *, kind: str | None = None,
) -> list[str]:
    """正文出现、成稿没有的行为组（按 `NSFW_ACTIONS` 声明序，稳定可比）。

    ⚠ 纯观测：调用方决定是否 `rating=nsfw` 才调用（本模块不判 rating）。
    ⚠ 空输入 ⇒ 空表（宁缺勿猜：没有正文就没有"应该有什么"）。
    """
    if not str(narrative or "").strip():
        return []
    written = present_actions(narrative_core(narrative), kind=kind)
    if not written:
        return []
    kept = set(present_actions(prompt, kind=kind))
    return [name for name in written if name not in kept]


def _coverage(narrative: str, prompt: str, kind: str) -> dict[str, object]:
    written = present_actions(narrative_core(narrative), kind=kind)
    missing = missing_actions(narrative, prompt, kind=kind)
    return {
        "kind": kind,
        "written": len(written),
        "kept": len(written) - len(missing),
        "missing": missing,
    }


def coverage(narrative: str, prompt: str, *, kind: str = "state") -> dict[str, object]:
    """图片链摘要：默认只统计 `state` 档（图片是定格，process 不由它承载）。

    返回 `{kind, written: n, kept: n, missing: [...]}`。
    """
    return _coverage(narrative, prompt, kind)


def process_coverage(narrative: str, prompt: str) -> dict[str, object]:
    """视频链摘要：统计 `process` 档（动作过程），与图片链分开看。"""
    return _coverage(narrative, prompt, "process")


def group_names(kind: str | None = None) -> Iterable[str]:
    """行为组名（供测试/文档枚举，顺序稳定）。"""
    return _names_for(kind)
