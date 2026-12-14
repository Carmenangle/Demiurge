"""服装目录纯函数（2026-11-20 用户定案：同套一次 / 完整态 / 破损靠视频）。"""

from app.services import wardrobe_catalog as wc


def test_wardrobe_key_merges_same_outfit_by_main_term():
    """同套衣服只生成一次：白色婚纱 / 半褪的婚纱 / 婚纱（带项圈）都是同一个键。"""
    assert wc.wardrobe_key("白色婚纱，项圈藏在头纱下") == "婚纱"
    assert wc.wardrobe_key("半褪的婚纱") == "婚纱"
    assert wc.wardrobe_key("婚纱") == "婚纱"
    assert wc.wardrobe_key("兔女郎装") == "兔女郎"


def test_wardrobe_key_longest_term_first():
    """最长优先：情趣内衣 不能读成 内衣。"""
    assert wc.wardrobe_key("黑色情趣内衣") == "情趣内衣"
    assert wc.wardrobe_key("白色内衣") == "内衣"


def test_wardrobe_key_falls_back_to_normalized_text():
    """切不出主词 ⇒ 整串归一化当键（宁可一衣一键，不瞎归并）。"""
    assert wc.wardrobe_key("灰褐色的旧斗篷") == "灰褐色的旧斗篷"
    assert wc.wardrobe_key("") == ""


def test_wardrobe_base_text_drops_state_modifiers():
    """破损/半褪/湿透是剧情时刻，不进底图描述。"""
    assert wc.wardrobe_base_text("白色婚纱，项圈藏在头纱下，半褪到腰") == "白色婚纱，项圈藏在头纱下"
    assert wc.wardrobe_base_text("婚纱被扯开露出锁骨") == "婚纱被扯开露出锁骨"  # 整串都是状态 ⇒ 退回原串
    assert wc.wardrobe_base_text("常服") == "常服"


def test_wardrobe_image_prompt_is_full_state_only():
    """底图提示词必须是完整态：带「整齐/全身」，不带半褪/破损。"""
    prompt = wc.wardrobe_image_prompt("腓特烈", "婚纱", "白色婚纱，半褪到腰")
    assert "腓特烈" in prompt
    assert "白色婚纱" in prompt
    assert "整齐" in prompt and "全身" in prompt
    assert "半褪" not in prompt
    # 没有服装名时用键兜底；两者都空 ⇒ 空串（调用方跳过）。
    assert "穿着婚纱" in wc.wardrobe_image_prompt("", "婚纱", "")
    assert wc.wardrobe_image_prompt("腓特烈", "", "") == ""
