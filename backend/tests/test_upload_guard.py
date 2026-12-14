"""upload_guard 回归测试（2026-11-29 审计 P2：上传先整读进内存再查上限）。

锁住三件事：
- 分块读语义：空文件 / 上限内 / 超限抛 UploadTooLarge（文案含统一格式）。
- **超限即断**：读次数封顶在「超过上限的那一块」，剩余字节不再进内存
  （旧实现一个 4GB 请求会先整读成 4GB RSS 才被拒）。
- 同步/异步两个变体语义一致（comfyui sync 路由与 attachments async 路由共用属主）。
"""
import asyncio
import io

import pytest

from app.services import upload_guard


class _CountingAsyncReader:
    """带读次计数的假 UploadFile.read：每次最多吐 chunk_size 字节。"""

    def __init__(self, payload: bytes, chunk_size: int):
        self._payload = payload
        self._chunk_size = chunk_size
        self._pos = 0
        self.read_calls = 0

    async def read(self, size: int = -1) -> bytes:
        self.read_calls += 1
        piece = self._payload[self._pos:self._pos + self._chunk_size]
        self._pos += len(piece)
        return piece


def test_aread_bounded_roundtrip_and_empty():
    reader = _CountingAsyncReader(b"hello attachment", 4)
    assert asyncio.run(upload_guard.aread_bounded(reader, limit=64, chunk=4)) == b"hello attachment"

    empty = _CountingAsyncReader(b"", 4)
    assert asyncio.run(upload_guard.aread_bounded(empty, limit=64, chunk=4)) == b""


def test_aread_bounded_raises_with_unified_detail():
    reader = _CountingAsyncReader(b"x" * 16, 4)
    with pytest.raises(upload_guard.UploadTooLarge) as exc:
        asyncio.run(upload_guard.aread_bounded(reader, limit=10, chunk=4))
    # 字节级 limit 的 MB 归整文本不必美（真实上限都是 MB 级）；锁的是「文案属主唯一」。
    assert "文件过大" in str(exc.value)


def test_aread_bounded_stops_reading_at_limit():
    """超限即断：chunk=4、limit=10 时第 3 块（4+4+4=12B>10B）就该抛，剩余 88 字节绝不读。"""
    reader = _CountingAsyncReader(b"y" * 100, 4)
    with pytest.raises(upload_guard.UploadTooLarge):
        asyncio.run(upload_guard.aread_bounded(reader, limit=10, chunk=4))
    assert reader.read_calls == 3


def test_read_bounded_sync_matches_async_semantics():
    under = io.BytesIO(b"0123456789")
    assert upload_guard.read_bounded(under, limit=10, chunk=4) == b"0123456789"

    over = io.BytesIO(b"z" * 9)
    with pytest.raises(upload_guard.UploadTooLarge) as exc:
        upload_guard.read_bounded(over, limit=8, chunk=4)
    assert "文件过大" in str(exc.value)

    empty = io.BytesIO(b"")
    assert upload_guard.read_bounded(empty, limit=8, chunk=4) == b""


def test_oversize_detail_single_format():
    assert upload_guard.oversize_detail(4 * 1024 * 1024 + 1, limit=4 * 1024 * 1024) == \
        "文件过大（4.0MB），上限 4MB"
