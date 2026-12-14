"""PIL 解码像素上限（单一属主，2026-11-29 审计 R2 P3）。

全仓 Image.open 都吃这个上限：PIL 默认 `MAX_IMAGE_PIXELS ≈ 179MP`（解压峰值
≈ 700MB）对上传面过宽——gif_sprite/palette/image_resize/collage/资产打标等链
直接吃用户/网络字节。64MP 放行 8K×8K（67MP，仅告警不拒），>128MP 才硬错
（DecompressionBombError），解压内存峰值封在 ≈512MB。

所有碰 PIL 的模块显式 `from app.services import image_guard  # noqa: F401`
（import 即生效，不需要引用符号）；新增 PIL 消费方必须接人。
"""
from PIL import Image

MAX_IMAGE_PIXELS = 64_000_000

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
