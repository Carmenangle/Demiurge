"""多图拼接（横向/竖向）。纯 Pillow，无新依赖。

为什么放后端而不是前端 Canvas：拼接是把 N 张原图合成一张，浏览器 Canvas 有
面积/单边上限（各引擎 8192～32768 且不一致），几张 4K 图横排就会超；后端 Pillow
无此问题，且能与其他图片工具共用编码路径（`image_resize.encode_image`）。

语义（顺序即结果，前端缩略图列表的排序就是拼接顺序）：

- horizontal：所有图等比缩放到同一高度，从左到右排。
- vertical  ：所有图等比缩放到同一宽度，从上到下排。
- 统一长边 target_size：>0 用该值；=0 自动取各图长边最大值；=-1 不缩放，
  按原尺寸摆放（此时 `align` 决定交叉轴对齐方式）。
- gap 是相邻两张之间的间距，margin 是四周留边；背景为空 = 透明底。

等比缩放是硬约束：绝不拉伸。宽度取整后至少 1px，避免极端比例算出 0 边。
"""
from __future__ import annotations

from PIL import Image, ImageColor

from app.services import image_guard  # noqa: F401 — 解码像素上限属主，import 即生效

from app.services.image_resize import encode_image

# 一次最多拼几张。再多没有实际用途，还会把请求体与内存顶上去。
MAX_IMAGES = 12

# 单边与总像素上限：防一张拼图把后端内存吃光（3.2 万单边 ≈ A0 300dpi 的量级）
MAX_SIDE = 32768
MAX_PIXELS = 200_000_000

# 间距/留边的合法上限，超出说明输入错了，直接截断比报错更省事
MAX_PADDING = 4000

DIRECTIONS = ("horizontal", "vertical")
ALIGNS = ("start", "center", "end")


def parse_background(raw: str) -> tuple[int, int, int, int]:
    """背景色 → RGBA。空串（或 transparent/none）表示全透明。

    其余交给 Pillow 的 ImageColor：接受 #rgb/#rgba/#rrggbb/#rrggbbaa 与常见颜色名。
    非法值抛 ValueError —— 静默回退透明会让用户以为设置没生效。
    """
    text = (raw or "").strip()
    if not text or text.lower() in ("transparent", "none"):
        return (0, 0, 0, 0)
    try:
        rgb = ImageColor.getrgb(text)
    except ValueError as e:
        raise ValueError(f"背景色 `{text}` 无法识别，请用 #rrggbb 这类写法。") from e
    return rgb if len(rgb) == 4 else (*rgb, 255)


def _clamp_padding(value: int) -> int:
    return max(0, min(MAX_PADDING, int(value)))


def plan_sizes(
    sizes: list[tuple[int, int]], direction: str, target_size: int = 0,
) -> tuple[int, int]:
    """算出成品画布尺寸（不含 gap/margin）。纯函数，便于单测。

    target_size 语义见模块 docstring；横向统一高、竖向统一宽。
    """
    if direction not in DIRECTIONS:
        raise ValueError(f"direction 只能是 {' / '.join(DIRECTIONS)}。")
    if direction == "horizontal":
        if target_size == -1:
            return sum(w for w, _ in sizes), max(h for _, h in sizes)
        height = target_size if target_size > 0 else max(h for _, h in sizes)
        return sum(max(1, round(w * height / h)) for w, h in sizes), height
    if target_size == -1:
        return max(w for w, _ in sizes), sum(h for _, h in sizes)
    width = target_size if target_size > 0 else max(w for w, _ in sizes)
    return width, sum(max(1, round(h * width / w)) for w, h in sizes)


def compose(
    images: list[Image.Image],
    direction: str = "horizontal",
    gap: int = 0,
    margin: int = 0,
    background: str = "",
    align: str = "center",
    target_size: int = 0,
    fmt: str = "png",
    quality: int = 92,
) -> tuple[bytes, int, int, str]:
    """按顺序拼接图片，返回 (字节, 宽, 高, mime)。"""
    if len(images) < 2:
        raise ValueError("至少需要两张图片才能拼接。")
    if len(images) > MAX_IMAGES:
        raise ValueError(f"一次最多拼 {MAX_IMAGES} 张，当前 {len(images)} 张。")
    if align not in ALIGNS:
        raise ValueError(f"align 只能是 {' / '.join(ALIGNS)}。")

    gap = _clamp_padding(gap)
    margin = _clamp_padding(margin)
    target = int(target_size)
    if target < -1:
        target = -1

    # 一律 RGBA：背景可能透明，且调色板/灰度图直接缩放会串色（同 image_resize 的结论）
    src = [im.convert("RGBA") for im in images]
    inner_w, inner_h = plan_sizes([im.size for im in src], direction, target)

    # 缩放公式必须与 plan_sizes 完全一致：统一的那条边固定取 inner_*，另一边按比例取整，
    # 这样逐张拼回去的总和精确等于画布内区，不会因为四舍五入各差 1px 而越界。
    if target == -1:
        scaled = [im.size for im in src]
    elif direction == "horizontal":
        scaled = [(max(1, round(im.width * inner_h / im.height)), inner_h) for im in src]
    else:
        scaled = [(inner_w, max(1, round(im.height * inner_w / im.width))) for im in src]

    # 相邻间隔只算 n-1 段：plan_sizes 不含 gap/margin，这里一次补齐
    span = max(0, len(src) - 1) * gap
    if direction == "horizontal":
        canvas_w, canvas_h = inner_w + span + margin * 2, inner_h + margin * 2
    else:
        canvas_w, canvas_h = inner_w + margin * 2, inner_h + span + margin * 2
    if canvas_w > MAX_SIDE or canvas_h > MAX_SIDE:
        raise ValueError(
            f"拼出来是 {canvas_w}×{canvas_h}，超过单边上限 {MAX_SIDE}px。"
            "请减少图片数量，或指定更小的统一长边。")
    if canvas_w * canvas_h > MAX_PIXELS:
        raise ValueError(
            f"拼出来是 {canvas_w}×{canvas_h}（约 {canvas_w * canvas_h / 1e6:.0f} 百万像素），"
            f"超过总像素上限 {MAX_PIXELS // 1_000_000} 百万。请调小统一长边。")

    out = Image.new("RGBA", (canvas_w, canvas_h), parse_background(background))
    cursor = margin
    for im, (rw, rh) in zip(src, scaled):
        resized = im if (rw, rh) == im.size else im.resize((rw, rh), Image.Resampling.LANCZOS)
        if direction == "horizontal":
            x, y = cursor, margin
            if target == -1:
                # 只有不缩放时交叉轴尺寸才不一致，此时 align 才有意义
                y = _align_offset(inner_h, rh, align, margin)
        else:
            x, y = margin, cursor
            if target == -1:
                x = _align_offset(inner_w, rw, align, margin)
        out.alpha_composite(resized, (x, y))
        cursor += (rw if direction == "horizontal" else rh) + gap

    payload, mime = encode_image(out, fmt, quality)
    return payload, canvas_w, canvas_h, mime


def _align_offset(inner: int, item: int, align: str, margin: int) -> int:
    """交叉轴对齐：start 贴起始边，end 贴结束边，center 居中。"""
    if align == "start":
        return margin
    if align == "end":
        return margin + max(0, inner - item)
    return margin + max(0, (inner - item) // 2)
