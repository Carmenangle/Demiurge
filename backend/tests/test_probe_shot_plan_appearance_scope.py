"""审阅 probe 外貌继承：泛称主体必须解析到唯一配置角色（零 LLM）。

2026-11-17 用户实锤「外貌又又又丢失了」：婚纱回判据把 43/52 镜主体写成
「她／新娘／角色／我／妈妈」——`_resolve_generic_subjects` 旧泛称表只认
「她／我／主角…」且要求正文命中角色名，而婚纱回后段通篇代词（全文没有一次
「腓特烈」）⇒ 主体保持泛称 ⇒ `_spec_for` 按名字收窄成空 ⇒ 条目外貌与
`<status>` 服装锚点整段丢失。

同轮 DeepSeek 全量（`_tmp/review_luoluo_deepseek_v2.json`）没有这个效果，唯一
差异是它把主体写成规范名「腓特烈」——所以修复必须落在**泛称解析**，不是改规则：
单角色配置下泛称没有第二种可能；多角色 / 描述式新人物（红发的女人）照旧不猜。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "scripts"))

import probe_shot_plan as probe  # noqa: E402

TEXT = (
    "她走到台前停下，把手里的花束换到左手，右手提着裙摆微微屈膝。\n\n"
    "她把电文折起来，塞进婚纱侧面的暗袋里，转头对着那只传令蛮啾。"
)


def _base() -> dict:
    return {
        "viewpoint": "first_person", "actors": ["腓特烈"], "rating": "sfw",
        "aspect_ratio": "9:16", "motion": 1, "composition": "中景",
        "appearance": "腓特烈大帝：【外貌】暗黄色长发、温柔理性的眉眼，身高近两米，一对硕大的巨乳",
        "wardrobe": "", "locale": "婚礼堂", "narrator": "我",
    }


def _anchors(subjects: list[str]) -> list[dict]:
    return [{
        "anchor": "她走到台前停下，把手里的花束换到左手，右手提着裙摆微微屈膝。",
        "shot_type": "cut", "subjects": subjects, "framing": "中景",
        "original_index": 0, "score": 90,
    }]


def test_第131刀_单角色配置_泛称主体解析成唯一角色():
    """正文通篇代词、扫描不到名字：单角色配置下泛称只能是该角色（不是猜）。"""
    for subject in ("她", "新娘", "角色", "我", "妈妈", "母亲", "叙事者", "主角"):
        assert probe._resolve_generic_subjects(
            [subject], "她把手里的花束换到左手。", ["腓特烈"], None,
        ) == ["腓特烈"], subject


def test_第131刀_多角色配置_泛称保持原样():
    """多角色配置下「她」有歧义 ⇒ 维持旧行为，不得乱吸附。"""
    assert probe._resolve_generic_subjects(
        ["她"], "她把手里的花束换到左手。", ["甲", "乙"], None,
    ) == ["她"]


def test_第131刀_描述式新人物不吸附配置角色():
    """「红发的女人」是描述式新人物，不是配置角色的指代（2026-11-11 实锤的守护）。"""
    assert probe._resolve_generic_subjects(
        ["红发的女人"], "红发的女人提着裙摆走过来。", ["腓特烈"], None,
    ) == ["红发的女人"]


def test_第131刀_非人物词不挡泛称解析():
    """镜6「她＋戒指」混合表：物件不是人，不得把同帧的「她」一起挡掉。"""
    assert probe._resolve_generic_subjects(
        ["她", "戒指"], "她把戒指推上来。", ["腓特烈"], None,
    ) == ["腓特烈"]


def test_第131刀_主角与群像混合_仍解析到唯一角色():
    """镜40「主角＋蛮啾」：群像是画面内容，人物槽仍归唯一配置角色（DeepSeek 同帧口径）。"""
    assert probe._resolve_generic_subjects(
        ["主角", "蛮啾"], "蛮啾们炸开一片啾啾声。我站在台上。", ["腓特烈"], None,
    ) == ["腓特烈"]


def test_第131刀_纯群像主体不吸附人物():
    """镜49/51 只有蛮啾：没有任何人物指代 ⇒ 不把新娘外貌塞进纯群像镜。"""
    assert probe._resolve_generic_subjects(
        ["蛮啾1", "蛮啾2"], "一只蛮啾从门缝里挤进来。", ["腓特烈"], None,
    ) == ["蛮啾1", "蛮啾2"]


def test_第131刀_纯非人物主体即使正文点名也不吸附():
    """镜0 环境空镜：主体是蛮啾，窗口里出现角色名也只保留蛮啾（与 HEAD 同口径）。"""
    assert probe._resolve_generic_subjects(
        ["蛮啾"], "旧仓库的木门被拆掉一半。腓特烈从侧门走进来。", ["腓特烈"], None,
    ) == ["蛮啾"]


def test_第131刀_正文命中名字时仍按命中解析():
    """零回归：正文出现条目全名（别名表）时，仍走原来的名字命中路径。"""
    assert probe._resolve_generic_subjects(
        ["她"], "腓特烈大帝抬手让蛮啾停下。", ["腓特烈"],
        {"腓特烈": ["腓特烈大帝"]},
    ) == ["腓特烈"]


def test_第131刀_泛称镜仍带条目外貌与状态服装锚():
    """真实链路：subjects=新娘 ⇒ characters 归到腓特烈、外貌进提示词、状态服装锚生效。"""
    result = probe.simulate(
        TEXT, _anchors(["新娘"]), 6, 6,
        base_spec=_base(), profile="anima_tags", profile_llm=False,
        present="腓特烈（白色婚纱，项圈藏在头纱下）",
        character_configured=["腓特烈"],
    )
    shot = result["shots"][0]
    assert shot["characters"] == ["腓特烈"]
    assert "腓特烈" in shot["wardrobe_anchor"]
    prompt = shot["image_prompt"]
    assert "dark yellow long hair" in prompt, prompt[:400]


# ── 第 139 刀（2026-11-17 v4 外貌回归）─────────────────────────────────────
# configured 是 preset 的 LoRA roster（婚纱回 21 人），不是本片 cast。局部扫描窗口
# 通篇代词不点名时，len(configured)==1 前提永不成立 ⇒ 泛称解析空转、外貌丢失。
# 改按「全文只点名唯一配置角色」判故事唯一主角；全文多人 / 缺省 story_text 零回归。
_ROSTER = ["埃吉尔", "腓特烈", "奥古斯特", "埃姆登", "俾斯麦", "武藏", "信浓", "大凤"]
_STORY_ONE = (
    "腓特烈站在婚礼堂中央，暗黑圣母的头纱垂到腰后。\n\n"
    "她转过去，双膝跪地，上身趴下去，屁股翘得高高的。我把婚纱后摆撩到腰上。"
)


def test_第139刀_多人roster全文唯一主角_泛称解析():
    """局部窗口只有「她」、roster 多人，但全文只点名腓特烈 ⇒ 解析到唯一主角。"""
    assert probe._resolve_generic_subjects(
        ["她"], "她转过去，双膝跪地，上身趴下去。", _ROSTER,
        {"腓特烈": ["妈妈", "腓特烈大帝", "暗黑圣母"]},
        story_text=_STORY_ONE,
    ) == ["腓特烈"]


def test_第139刀_全文点名多人_泛称不猜():
    """全文点名两名配置角色 ⇒ 真多角色片，「她」有歧义 ⇒ 原样返回。"""
    story = _STORY_ONE + "\n\n奥古斯特推门进来，埃吉尔跟在后面。"
    assert probe._resolve_generic_subjects(
        ["她"], "她转过去，双膝跪地。", _ROSTER, None, story_text=story,
    ) == ["她"]


def test_第139刀_缺省story_text_多人roster零回归():
    """不传 story_text（旧调用方）⇒ 新分支空转，逐字节等于第 131 刀行为。"""
    assert probe._resolve_generic_subjects(
        ["她"], "她转过去，双膝跪地。", _ROSTER, None,
    ) == ["她"]


def test_第139刀_纯群像即使全文唯一主角也不吸附():
    """主体只有蛮啾（无人物指代）⇒ 不把新娘外貌塞进纯群像镜，即便全文唯一主角。"""
    assert probe._resolve_generic_subjects(
        ["蛮啾1", "蛮啾2"], "一只蛮啾从门缝里挤进来。", _ROSTER, None,
        story_text=_STORY_ONE,
    ) == ["蛮啾1", "蛮啾2"]


def test_第139刀_多人roster集成_泛称镜仍带条目外貌():
    """真实链路：roster 多人但全文唯一主角，subjects=她 ⇒ 外貌进提示词（v4 回归锁）。"""
    # 第 167 刀（C）：锚点必须能在正文定位；用 _STORY_ONE 里的原句。
    story_anchor = [{
        "anchor": "她转过去，双膝跪地，上身趴下去，屁股翘得高高的。",
        "shot_type": "cut", "subjects": ["她"], "framing": "中景",
        "original_index": 0, "score": 90,
    }]
    result = probe.simulate(
        _STORY_ONE, story_anchor, 6, 6,
        base_spec=_base(), profile="anima_tags", profile_llm=False,
        present="腓特烈（白色婚纱，项圈藏在头纱下）",
        character_configured=_ROSTER,
        character_aliases={"腓特烈": ["妈妈", "腓特烈大帝", "暗黑圣母"]},
    )
    shot = result["shots"][0]
    assert shot["characters"] == ["腓特烈"]
    assert "dark yellow long hair" in shot["image_prompt"], shot["image_prompt"][:400]
