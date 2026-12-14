"""image_guard 回归（2026-11-29 R2 P3）：PIL 解码像素上限单一属主。"""
import io
import struct
import zlib

import pytest
from PIL import Image

from app.services import image_guard


def test_全仓解码上限已收口():
    assert Image.MAX_IMAGE_PIXELS == image_guard.MAX_IMAGE_PIXELS == 64_000_000


def test_超限图在open期即拒(monkeypatch: pytest.MonkeyPatch):
    """声明尺寸超大、数据截断的 PNG：DecompressionBombError 先于解压发生（不占内存）。

    monkeypatch 把上限压到 1000px 是为了让测试不必真构造 64MP+ 文件——
    锁的是「上限生效于 open 期」这一行为，不是具体数值。
    """
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1_000)

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = struct.pack(">I", len(data)) + tag + data
        return body + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    w = h = 3000  # 9MP > 2×1_000 ⇒ 硬错；只给 IHDR 头，无像素数据
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")
    with pytest.raises(Image.DecompressionBombError):
        Image.open(io.BytesIO(png))
