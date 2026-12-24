"""W1/W3（2026-12-04）：多套服装横拼 + 次要角色降文本。

覆盖的两条真实失败路径：
1. 同一角色多套服装只出一套底图 ⇒ 视频提示词无从指明本镜穿哪套；
2. 三个以上角色都占参考位 ⇒ 模型平均所有人脸。

⚠ 场景级光影（W2）已按用户 2026-12-04 决定撤回：那属于「小说→电影转换规则」的内容，
   等用户的电影改编样本到位后与提示词整体优化一起做，本文件不再覆盖。
"""
from __future__ import annotations

import pytest

from app.services import scene_illustration, video_prompt, wardrobe_sheet


# ─────────────────────── 临时目录（沙箱下 pytest basetemp 不可写，属既有测试边界） ──
def _scratch_dir():
    """本模块自己的可写临时目录；pytest 的 basetemp 在本机沙箱里会被拒绝访问。"""
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "_tmp_test_w1"
    path.mkdir(parents=True, exist_ok=True)
    return path


# ─────────────────────── W1-a 服装拆套（不把一套拆成两套） ───────────────────────
@pytest.mark.parametrize("text,expected", [
    ("白色婚纱；深灰长外套", 2),
    ("白色婚纱 → 深灰长外套 → 米白衬衣", 3),
    ("白色婚纱，项圈藏在头纱下", 1),          # 逗号＝同套的并列修饰，不得拆
    ("半褪的婚纱", 1),
    ("", 0),
])
def test_split_wardrobe_variants_matches_outfit_count(text: str, expected: int) -> None:
    assert len(wardrobe_sheet.split_wardrobe_variants(text)) == expected


def test_split_wardrobe_variants_dedups_same_key() -> None:
    """同套衣服的不同修饰只算一套（与 wardrobe_catalog「同套只出一次底图」同口径）。"""
    assert len(wardrobe_sheet.split_wardrobe_variants("白色婚纱；半褪的婚纱")) == 1


# ─────────────────────── W1-b 变体与 used_index ───────────────────────
def test_variants_for_actor_indexes_from_one_left_to_right() -> None:
    mapping = {"腓特烈": "白色婚纱；深灰长外套"}
    variants = wardrobe_sheet.variants_for_actor("腓特烈", mapping)
    assert [item.index for item in variants] == [1, 2]
    assert [item.source_text for item in variants] == ["白色婚纱", "深灰长外套"]


def test_variants_for_actor_matches_short_name() -> None:
    """判据/正文常用简称（腓特烈大帝 ↔ 腓特烈），包含关系要能命中。"""
    variants = wardrobe_sheet.variants_for_actor("腓特烈", {"腓特烈大帝": "白色婚纱；深灰长外套"})
    assert len(variants) == 2


def test_variants_for_actor_single_outfit_is_not_a_sheet() -> None:
    """只有一套 ⇒ 不拼（单图入参，旧行为）。"""
    variants = wardrobe_sheet.variants_for_actor("A", {"A": "白色婚纱"})
    assert len(variants) == 1
    sheet = wardrobe_sheet.WardrobeSheet(name="A", status="generated", variants=variants)
    assert sheet.is_sheet is False


def test_pick_used_index_hits_matching_outfit_and_falls_back() -> None:
    variants = wardrobe_sheet.variants_for_actor("A", {"A": "白色婚纱；深灰长外套"})
    assert wardrobe_sheet.pick_used_index(variants, "深灰长外套，领口敞开") == 2
    # 正文没写清穿哪套 ⇒ 确定地退回第 1 套，绝不空着让模型自己挑
    assert wardrobe_sheet.pick_used_index(variants, "她站在窗边") == 1


def test_variants_capped_at_max_cells() -> None:
    text = "；".join(f"套装{index}" for index in range(1, 9))
    variants = wardrobe_sheet.variants_for_actor("A", {"A": text})
    assert len(variants) <= wardrobe_sheet.MAX_SHEET_CELLS


# ─────────────────────── W1-c 拼图（分隔线 + 编号） ───────────────────────
def test_compose_sheet_adds_separator_and_number_labels() -> None:
    """红线两条：格间纯色竖线、每格左上角编号 —— 缺了模型会把拼图当成好几个人。"""
    from PIL import Image

    tmp_path = _scratch_dir()
    paths = []
    for index, color in enumerate([(200, 60, 60), (60, 60, 200), (60, 200, 60)], start=1):
        path = tmp_path / f"outfit{index}.png"
        Image.new("RGB", (576, 1024), color).save(path)
        paths.append(path)

    payload, width, height = wardrobe_sheet.compose_sheet(paths, cell_height=320)
    assert payload[:8] == b"\x89PNG\r\n\x1a\n"
    cell_w = round(576 * 320 / 1024)
    assert width == cell_w * 3 + wardrobe_sheet.SEPARATOR_PX * 2
    assert height == 320

    target = tmp_path / "sheet.png"
    target.write_bytes(payload)
    with Image.open(target) as handle:
        rgb = handle.convert("RGB")
        # 分隔线是白的
        separator = rgb.getpixel((cell_w + wardrobe_sheet.SEPARATOR_PX // 2, height // 2))
        assert sum(separator) > 700
        # 第一格左上角是编号底衬（深色）
        label = rgb.getpixel((wardrobe_sheet.LABEL_MARGIN + 4, wardrobe_sheet.LABEL_MARGIN + 4))
        assert sum(label) < 200


def test_compose_sheet_never_stretches() -> None:
    """等比缩放是硬约束：不同原始比例也必须统一高度、按比例定宽。"""
    from PIL import Image

    tmp_path = _scratch_dir()
    tall = tmp_path / "tall.png"
    wide = tmp_path / "wide.png"
    Image.new("RGB", (500, 1000), (10, 10, 10)).save(tall)
    Image.new("RGB", (1000, 500), (20, 20, 20)).save(wide)
    _, width, height = wardrobe_sheet.compose_sheet([tall, wide], cell_height=200)
    assert height == 200
    assert width == 100 + 400 + wardrobe_sheet.SEPARATOR_PX


def test_compose_sheet_rejects_empty_and_unreadable() -> None:
    with pytest.raises(ValueError):
        wardrobe_sheet.compose_sheet([])
    missing = _scratch_dir() / "nope.png"
    with pytest.raises(ValueError):
        wardrobe_sheet.compose_sheet([missing])


def test_variant_label_lists_each_cell() -> None:
    variants = wardrobe_sheet.variants_for_actor("A", {"A": "白色婚纱；深灰长外套"})
    sheet = wardrobe_sheet.WardrobeSheet(name="A", status="generated", variants=variants)
    label = wardrobe_sheet.variant_label(sheet)
    assert "第1套=白色婚纱" in label and "第2套=深灰长外套" in label


# ─────────────────────── W1-d 视频提示词声明「从左往右第几套」 ───────────────────────
def _sheet_spec(used: int = 2) -> dict:
    variants = wardrobe_sheet.variants_for_actor("腓特烈", {"腓特烈": "白色婚纱；深灰长外套"})
    sheet = wardrobe_sheet.WardrobeSheet(
        name="腓特烈", status="generated", variants=variants, used_index=used)
    return {"wardrobe_sheets": [sheet.to_dict()]}


def test_wardrobe_sheet_note_names_every_cell_and_used_outfit() -> None:
    notes = video_prompt._wardrobe_sheet_notes(_sheet_spec(used=2))
    joined = " ".join(notes)
    assert "从左往右" in joined
    assert "白色婚纱" in joined and "深灰长外套" in joined
    assert "第 2 套" in joined
    # 反向约束也必须写：其余格不许入画、不许混搭
    assert "不要同时出现在画面里" in joined
    assert "混搭" in joined


def test_wardrobe_sheet_note_silent_when_single_outfit() -> None:
    """只有一套 ⇒ 不写（旧稿逐字节不变是硬约束）。"""
    variants = wardrobe_sheet.variants_for_actor("A", {"A": "白色婚纱"})
    sheet = wardrobe_sheet.WardrobeSheet(name="A", status="generated", variants=variants)
    assert video_prompt._wardrobe_sheet_notes({"wardrobe_sheets": [sheet.to_dict()]}) == ()
    assert video_prompt._wardrobe_sheet_notes({}) == ()


def test_wardrobe_sheet_note_translated_for_every_language() -> None:
    """非 zh 用户的成稿里不得残留中文措辞（同 T172 交付语言口径）。"""
    payload = _sheet_spec(used=2)
    for lang in ("en", "ja", "ko"):
        notes = video_prompt._wardrobe_sheet_notes(payload, lang)
        assert notes, lang
        joined = " ".join(notes)
        assert "从左往右" not in joined, lang
        # 服装原文（中文）允许逐字保留，正文事实不翻译
        assert "白色婚纱" in joined, lang


def test_shot_hold_contract_carries_sheet_note() -> None:
    spec = {**_sheet_spec(used=2), "shot_duration_s": 6}
    contract = video_prompt._shot_hold_contract(spec, True)
    assert any("从左往右" in item for item in contract.notes)


# ─────────────────────── W3 次要角色降级为文本 ───────────────────────
@pytest.mark.parametrize("cast,budget,kept,dropped", [
    (["A", "B", "C"], 0, ["A", "B", "C"], []),   # 不知道槽位 ⇒ 不砍
    (["A", "B", "C"], 2, ["A", "B"], ["C"]),
    (["A", "B"], 1, ["A"], ["B"]),
    (["A"], 2, ["A"], []),
    ([], 2, [], []),
])
def test_secondary_role_refs_is_deterministic(cast, budget, kept, dropped) -> None:
    assert scene_illustration.secondary_role_refs(cast, budget=budget) == (kept, dropped)


def test_secondary_cast_note_silent_without_downgrade() -> None:
    assert video_prompt._secondary_cast_notes({}) == ()
    assert video_prompt._secondary_cast_notes({"role_ref_downgraded": []}) == ()


def test_secondary_cast_note_forbids_face_borrowing() -> None:
    joined = " ".join(video_prompt._secondary_cast_notes({"role_ref_downgraded": ["C"]}))
    assert "C" in joined
    assert "不占参考图位" in joined
    assert "复制体" in joined


# ─────────────────────── 零回归：无新字段时四类合同不出现新段落 ───────────────────────
def _legacy_spec() -> dict:
    return {
        "shot_duration_s": 6, "shot_framing": "中景", "shot_camera_motion": "固定机位",
        "shot_subject_motion": "她抬头", "shot_image_timing": "start", "image_time_s": 0,
        "shot_video_beats": [{
            "duration_s": 3, "cut": False, "framing": "中景",
            "camera_position": "卧室侧前方·平视", "camera_motion": "固定机位",
            "subject_motion": "她抬头", "description": "她抬头看向门口",
            "viewpoint": "observer",
        }],
    }


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_legacy_spec_produces_no_new_sections(lang: str) -> None:
    spec = _legacy_spec()
    for contract in (
        video_prompt._shot_hold_contract(spec, True, lang=lang),
        video_prompt._shot_establish_contract(spec, lang=lang),
        video_prompt._shot_move_single_contract(spec, lang=lang),
        video_prompt._shot_beats_contract(spec, lang=lang),
    ):
        joined = " ".join(contract.notes)
        assert "横向拼图" not in joined
        assert "不占参考图位" not in joined


def test_plan_wardrobe_by_actor_reaches_variants() -> None:
    """`ShotPlan.wardrobe_by_actor` 是服装变体的唯一真源，必须能喂出 ≥2 套。"""
    from app.services import shot_plan as sp

    anchors = [{"anchor": "她推开门走进来", "shot_type": "cut", "scene_key": "s1",
                "subjects": ["腓特烈"], "paragraphs": [0]}]
    plan = sp.build_shot_plan(
        anchors, "她推开门走进来", sequence_id="seq",
        present="腓特烈（白色婚纱；深灰长外套）", main_actors=["腓特烈"],
    )
    variants = wardrobe_sheet.variants_for_actor("腓特烈", plan.wardrobe_by_actor)
    assert len(variants) == 2
