"""user_state 上传端点回归（2026-11-29 审计 R2 P3 扩）。

- upload-bg 后缀语义：视频后缀必须保留，未知后缀回落 png。
- upload-bg / upload-voice 读闸：旧实现 `await file.read()` 整读无上限（P2 同款
  漏网点），现走 upload_guard 流式读闸——超限 413 且不落盘，上限内正常写。
- wallpapers upload/store/migrate：`dir`/from/to 是每请求任意绝对路径，远程
  （非回环）客户端经 remote_gate.ensure_path_scope 收敛到允许根（DATA_DIR ＋
  作品根）——403 拒绝越域，本机（回环）不设限（PC 任意路径红线不受影响）。
"""
import asyncio
import io
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from app.routers import user_state
from app.services import wallpaper_library

_LOOPBACK = ("127.0.0.1", 51000)
_REMOTE = ("203.0.113.5", 51000)  # TEST-NET-3：永不路由的文档地址


def _upload(tmp_path: Path, filename: str, monkeypatch) -> Path:
    monkeypatch.setattr(user_state, "DATA_DIR", tmp_path)
    upload = UploadFile(file=io.BytesIO(b"0123456789"), filename=filename)
    result = asyncio.run(user_state.upload_bg(upload))
    assert result["ok"] is True
    return Path(result["path"])


@pytest.mark.parametrize("ext", ["mp4", "webm", "mov", "m4v", "ogv", "png", "webp"])
def test_视频与图片后缀原样保留(tmp_path, monkeypatch, ext):
    saved = _upload(tmp_path, f"wallpaper.{ext}", monkeypatch)

    assert saved.suffix == f".{ext}"
    assert saved.parent == tmp_path / "backgrounds"
    assert saved.read_bytes() == b"0123456789"


def test_未知后缀回落png(tmp_path, monkeypatch):
    saved = _upload(tmp_path, "payload.exe", monkeypatch)

    assert saved.suffix == ".png"
    assert saved.read_bytes() == b"0123456789"


# ── 读闸（流式；走真实 HTTP 链才能证明 413 发生在读闸而非落盘） ────────────────

def _client(client_addr: tuple[str, int] = _LOOPBACK) -> TestClient:
    app = FastAPI()
    app.include_router(user_state.router, prefix="/api/user-state")
    return TestClient(app, client=client_addr)


def test_upload_bg_超限413且不落盘(monkeypatch, tmp_path):
    monkeypatch.setattr(user_state, "DATA_DIR", tmp_path)
    monkeypatch.setattr(user_state, "_BG_MAX_UPLOAD_BYTES", 8)
    r = _client().post("/api/user-state/upload-bg",
                       files={"file": ("bg.png", b"x" * 10, "image/png")})
    assert r.status_code == 413
    assert "上限" in r.json()["detail"]
    assert not (tmp_path / "backgrounds").exists() or \
        not any((tmp_path / "backgrounds").iterdir())


def test_upload_voice_超限413且不落盘(monkeypatch, tmp_path):
    monkeypatch.setattr("app.services.repo_meta.repo_folder",
                        lambda output_dir, repo_id: tmp_path / "repo")
    monkeypatch.setattr(user_state, "_VOICE_MAX_UPLOAD_BYTES", 8)
    r = _client().post("/api/user-state/upload-voice",
                       data={"repo_id": "r1", "output_dir": str(tmp_path)},
                       files={"file": ("v.wav", b"a" * 10, "audio/wav")})
    assert r.status_code == 413
    assert not (tmp_path / "repo" / "voices").exists() or \
        not any((tmp_path / "repo" / "voices").iterdir())


# ── wallpapers：远程路径域闸 ─────────────────────────────────────────────────

def test_wallpaper_远程越域目录403(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr("app.config.DATA_DIR", data)
    monkeypatch.setattr(wallpaper_library, "DEFAULT_STORE_DIR", data / "wallpapers")
    outside = tmp_path / "elsewhere"  # 在允许根（data）之外
    r = _client(_REMOTE).post("/api/user-state/wallpapers/upload",
                              data={"dir": str(outside)},
                              files={"file": ("w.png", b"p", "image/png")})
    assert r.status_code == 403
    assert "remote_gate" in r.json()["detail"]
    assert not outside.exists()  # 越域目录连 mkdir 都没发生


def test_wallpaper_远程默认目录放行_本机任意目录放行(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr("app.config.DATA_DIR", data)
    monkeypatch.setattr(wallpaper_library, "DEFAULT_STORE_DIR", data / "wallpapers")
    # 远程：dir 缺省＝默认存储位置（在允许根内）→ 放行
    r = _client(_REMOTE).post("/api/user-state/wallpapers/upload",
                              files={"file": ("w.png", b"p", "image/png")})
    assert r.status_code == 200
    # 本机回环：任意目录（PC 自定义存储位置的既有语义）→ 放行
    custom = tmp_path / "custom-store"
    r = _client(_LOOPBACK).post("/api/user-state/wallpapers/upload",
                                data={"dir": str(custom)},
                                files={"file": ("w.png", b"p", "image/png")})
    assert r.status_code == 200
    assert any(custom.iterdir())


def test_wallpaper_store_远程越域目录403_关目录枚举oracle(monkeypatch, tmp_path):
    monkeypatch.setattr("app.config.DATA_DIR", tmp_path)
    monkeypatch.setattr(wallpaper_library, "DEFAULT_STORE_DIR", tmp_path / "wallpapers")
    r = _client(_REMOTE).get("/api/user-state/wallpapers/store",
                             params={"dir": "C:/Windows"})
    assert r.status_code == 403


def test_wallpaper_migrate_远程越域403(monkeypatch, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr("app.config.DATA_DIR", data)
    monkeypatch.setattr(wallpaper_library, "DEFAULT_STORE_DIR", data / "wallpapers")
    r = _client(_REMOTE).post("/api/user-state/wallpapers/store/migrate",
                              json={"from_dir": "", "to_dir": str(tmp_path / "elsewhere")})
    assert r.status_code == 403
