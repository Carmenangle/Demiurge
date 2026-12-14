"""多图拼接（横向/竖向）。业务在 services/image_collage，本层只做入参校验与转发。

图片走 JSON body 的 data URI（同 gif_sprite / palette）：单张上限见
services/image_payload，这里再加一条总量上限，避免十几张大图同时解码。
"""
import io

from fastapi import APIRouter, HTTPException
from PIL import Image

from app.services import image_guard  # noqa: F401 — 解码像素上限属主，import 即生效
from pydantic import BaseModel

from app.services import image_collage
from app.services.image_payload import PayloadError, decode_data_uri, to_data_uri

router = APIRouter()

# 单次请求所有图片的原始总字节上限（base64 前）。拼图是本地工具，64MB 足够拼十张 4K 图；
# 再大说明用户在拿它当硬盘使，直接给可读错误比让进程 OOM 好。
MAX_TOTAL_BYTES = 64 * 1024 * 1024


class ComposeRequest(BaseModel):
    images: list[str] = []      # data URI 列表，顺序即拼接顺序
    direction: str = "horizontal"   # horizontal | vertical
    gap: int = 0                # 相邻两张的间距 px
    margin: int = 0             # 四周留边 px
    background: str = ""        # 空 = 透明底；支持 #rrggbb / #rrggbbaa
    align: str = "center"       # 仅 target_size=-1（不缩放）时决定交叉轴对齐
    target_size: int = 0        # >0 统一长边；0 取各图最大值；-1 保持原尺寸
    format: str = "png"         # png/jpeg/webp
    quality: int = 92


def _open(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


@router.post("/compose")
def compose(req: ComposeRequest) -> dict[str, object]:
    """按给定顺序把多张图拼成一张。"""
    if len(req.images) < 2:
        raise HTTPException(status_code=400, detail="至少需要两张图片才能拼接。")
    if len(req.images) > image_collage.MAX_IMAGES:
        raise HTTPException(
            status_code=400,
            detail=f"一次最多拼 {image_collage.MAX_IMAGES} 张，当前 {len(req.images)} 张。")
    try:
        blobs = [decode_data_uri(src, f"第 {i + 1} 张图") for i, src in enumerate(req.images)]
        total = sum(len(b) for b in blobs)
        if total > MAX_TOTAL_BYTES:
            raise ValueError(
                f"这些图片合计约 {total / 1024 / 1024:.1f}MB，"
                f"超过单次上限 {MAX_TOTAL_BYTES // 1024 // 1024}MB。请减少张数或先压缩。")
        images = [_open(b) for b in blobs]
        payload, w, h, mime = image_collage.compose(
            images, req.direction, req.gap, req.margin, req.background,
            req.align, req.target_size, req.format, req.quality)
    except (PayloadError, ValueError, OSError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {
        "image": to_data_uri(payload, mime),
        "width": w,
        "height": h,
        "bytes": len(payload),
    }
