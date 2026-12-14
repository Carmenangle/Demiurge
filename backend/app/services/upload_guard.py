"""multipart 上传的流式读闸（单一属主，2026-11-29 审计 P2）。

旧两处都是「先整读进内存、再查上限」：attachments 在 save_upload 里查 50MB——
一个 4GB 请求会先变成 4GB RSS 才被拒；comfyui 转发上传则**没有任何上限**。
本模块收口「怎么读」：分块读、边读边判、超限即断，内存峰值 = 上限 + 1 块。

「读多大」不归这里：上限仍是各域属主的域决策（attachment_store.MAX_UPLOAD_BYTES /
comfyui_client.MAX_UPLOAD_BYTES），调用方经关键字传入；超大文案也由本模块统一
产出（路由读闸与各域落盘检查共用，防两处漂移）。
"""
from __future__ import annotations

from typing import IO, Protocol


# 读块步进：1MB。够大让常规文件几轮读完，够小让超限请求最多多读一块。
CHUNK = 1024 * 1024


class UploadTooLarge(ValueError):
    """超过读闸上限；str(exc) 即用户文案，路由层原样转 413。"""


def oversize_detail(size: int, *, limit: int) -> str:
    """超大文件统一文案（读闸与各域落盘检查共用，防两处漂移）。"""
    return f"文件过大（{size / 1024 / 1024:.1f}MB），上限 {limit // 1024 // 1024}MB"


class _AsyncReader(Protocol):
    """starlette UploadFile 的最小读面（async def read(size) -> bytes）。"""

    async def read(self, size: int = -1) -> bytes: ...


async def aread_bounded(file: _AsyncReader, *, limit: int, chunk: int = CHUNK) -> bytes:
    """异步分块读（async 路由 + UploadFile）。超限抛 UploadTooLarge，剩余字节不再读。"""
    buf = bytearray()
    while piece := await file.read(chunk):
        buf.extend(piece)
        if len(buf) > limit:
            raise UploadTooLarge(oversize_detail(len(buf), limit=limit))
    return bytes(buf)


def read_bounded(fileobj: IO[bytes], *, limit: int, chunk: int = CHUNK) -> bytes:
    """同步分块读（sync 路由 + SpooledTemporaryFile.file）。语义与 aread_bounded 一致。"""
    buf = bytearray()
    while piece := fileobj.read(chunk):
        buf.extend(piece)
        if len(buf) > limit:
            raise UploadTooLarge(oversize_detail(len(buf), limit=limit))
    return bytes(buf)
