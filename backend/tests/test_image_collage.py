"""多图拼接：方向、顺序、间距/留边、透明底、对齐与上限的回归。"""
import io

import pytest
from PIL import Image

from app.services import image_collage

RED = (220, 30, 30, 255)
BLUE = (30, 60, 220, 255)
WHITE = (255, 255, 255, 255)


def _img(w, h, color):
    return Image.new("RGBA", (w, h), color)


def _decode(payload):
    return Image.open(io.BytesIO(payload)).convert("RGBA")


def _compose(*images, **kw):
    payload, w, h, mime = image_collage.compose(list(images), **kw)
    return _decode(payload), w, h, mime


# ---- 尺寸推算（纯函数） ----

@pytest.mark.parametrize("sizes,direction,target,want", [
    ([(100, 100), (100, 200)], "horizontal", 0, (300, 200)),    # 自动统一高 = 最大高
    ([(100, 100), (100, 200)], "vertical", 0, (100, 300)),      # 自动统一宽 = 最大宽
    ([(100, 100), (100, 200)], "horizontal", 100, (150, 100)),  # 指定统一高
    ([(100, 100), (100, 200)], "vertical", 50, (50, 150)),      # 指定统一宽
    ([(100, 100), (100, 200)], "horizontal", -1, (200, 200)),   # 不缩放：单行排
    ([(100, 100), (100, 200)], "vertical", -1, (100, 300)),
])
def test_plan_sizes(sizes, direction, target, want):
    assert image_collage.plan_sizes(sizes, direction, target) == want


def test_plan_sizes_rejects_unknown_direction():
    with pytest.raises(ValueError):
        image_collage.plan_sizes([(10, 10), (10, 10)], "diagonal")


# ---- 方向与顺序：顺序就是拼接顺序，不能悄悄重排 ----

def test_horizontal_keeps_order():
    img, w, h, _ = _compose(_img(100, 100, RED), _img(100, 100, BLUE), direction="horizontal")
    assert (w, h) == (200, 100)
    assert img.getpixel((10, 10)) == RED
    assert img.getpixel((190, 10)) == BLUE


def test_order_is_the_only_source_of_placement():
    """交换输入顺序，左右颜色必须跟着换（顺序即结果）。"""
    img, _, _, _ = _compose(_img(100, 100, BLUE), _img(100, 100, RED), direction="horizontal")
    assert img.getpixel((10, 10)) == BLUE
    assert img.getpixel((190, 10)) == RED


def test_vertical_keeps_order():
    img, w, h, _ = _compose(_img(100, 100, RED), _img(100, 100, BLUE), direction="vertical")
    assert (w, h) == (100, 200)
    assert img.getpixel((10, 10)) == RED
    assert img.getpixel((10, 190)) == BLUE


def test_equal_height_never_stretches():
    """200×100 与 100×100 横排：等高 100，宽按比例各自保留（第一张不压成 100）。"""
    img, w, h, _ = _compose(_img(200, 100, RED), _img(100, 100, BLUE), direction="horizontal")
    assert (w, h) == (300, 100)
    assert img.getpixel((199, 50)) == RED
    assert img.getpixel((200, 50)) == BLUE


# ---- 间距 / 留边 / 背景 ----

def test_gap_and_margin_use_background_color():
    img, w, h, _ = _compose(
        _img(10, 10, WHITE), _img(10, 10, WHITE),
        direction="horizontal", gap=4, margin=6, background="#112233")
    assert (w, h) == (10 + 4 + 10 + 12, 10 + 12)
    assert img.getpixel((0, 0)) == (0x11, 0x22, 0x33, 255)   # 左上留边
    assert img.getpixel((18, 10))[:3] == (0x11, 0x22, 0x33)   # 两张之间 4px 的间隔
    assert img.getpixel((6, 6)) == WHITE                       # 第一张左上角


def test_default_background_is_transparent():
    payload, _, _, mime = image_collage.compose(
        [_img(10, 10, RED), _img(10, 10, BLUE)], margin=2)
    img = _decode(payload)
    assert mime == "image/png"
    assert img.getpixel((0, 0))[3] == 0


def test_jpeg_flattens_transparency_to_white():
    payload, _, _, mime = image_collage.compose(
        [_img(10, 10, RED), _img(10, 10, BLUE)], margin=20, fmt="jpeg")
    assert mime == "image/jpeg"
    img = Image.open(io.BytesIO(payload)).convert("RGB")
    # JPEG 边缘有色度溢出，留 20px 边后在角落取样，仍然允许 ±4 的编码误差
    for got, want in zip(img.getpixel((0, 0)), (255, 255, 255)):
        assert abs(got - want) <= 4


# ---- align 只在「不缩放」时有意义 ----

@pytest.mark.parametrize("align,probe", [("start", RED), ("end", None)])
def test_align_applies_when_scale_is_off(align, probe):
    """横向不缩放：红 100×60 与蓝 100×100 等高排布时的交叉轴位置。

    start 时红贴顶（y=10 是红）；end 时红贴底（y=10 落在透明背景里）。
    """
    img, w, h, _ = _compose(
        _img(100, 60, RED), _img(100, 100, BLUE),
        direction="horizontal", target_size=-1, align=align)
    assert (w, h) == (200, 100)
    pixel = img.getpixel((50, 10))
    if probe is None:
        assert pixel[3] == 0
    else:
        assert pixel == probe


# ---- 上限与非法输入：给可读错误，不要 500 ----

def test_rejects_single_image():
    with pytest.raises(ValueError, match="至少需要两张"):
        image_collage.compose([_img(10, 10, RED)])


def test_rejects_too_many_images():
    with pytest.raises(ValueError, match="最多拼"):
        image_collage.compose([_img(4, 4, RED)] * (image_collage.MAX_IMAGES + 1))


def test_rejects_unknown_background():
    with pytest.raises(ValueError, match="背景色"):
        image_collage.compose([_img(10, 10, RED), _img(10, 10, BLUE)], background="不是颜色")


def test_rejects_over_side_limit():
    with pytest.raises(ValueError, match="单边上限"):
        image_collage.compose(
            [_img(20000, 10, RED), _img(20000, 10, BLUE)], direction="horizontal")
