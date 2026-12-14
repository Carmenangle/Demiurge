"""ComfyUI 转发上传端点回归测试（2026-11-29 审计 P2）。

旧实现 `file.file.read()` 整读**无上限**：超大 multipart 直接把后端 RSS 打爆再转发。
修复后路由走 upload_guard 流式读闸，上限属主 comfyui_client.MAX_UPLOAD_BYTES——
超限在读闸处 413 短路（upload_image 不被调），上限内原样转发。
"""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import comfyui
from app.services import comfyui_client


def _client(monkeypatch):
    app = FastAPI()
    app.include_router(comfyui.router)
    monkeypatch.setattr(comfyui, "_is_up", lambda url: True)
    return TestClient(app)


def test_upload_over_limit_short_circuits(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(comfyui_client, "MAX_UPLOAD_BYTES", 8)

    def _must_not_upload(*args, **kwargs):
        raise AssertionError("超限请求应在读闸被拒，而不是转发到 ComfyUI")

    monkeypatch.setattr(comfyui_client, "upload_image", _must_not_upload)
    r = client.post("/upload", files={"file": ("a.png", b"0123456789", "image/png")})
    assert r.status_code == 413
    assert "上限" in r.json()["detail"]


def test_upload_within_limit_forwards_bytes(monkeypatch):
    client = _client(monkeypatch)
    monkeypatch.setattr(comfyui_client, "MAX_UPLOAD_BYTES", 8)

    seen: dict[str, object] = {}

    def _fake_upload(url, filename, data, content_type="image/png"):
        seen.update(url=url, filename=filename, data=data, content_type=content_type)
        return "a.png"

    monkeypatch.setattr(comfyui_client, "upload_image", _fake_upload)
    r = client.post("/upload", files={"file": ("a.png", b"0123", "image/png")})
    assert r.status_code == 200
    assert r.json() == {"name": "a.png"}
    assert seen["data"] == b"0123"
    assert seen["filename"] == "a.png"
    assert seen["content_type"] == "image/png"
