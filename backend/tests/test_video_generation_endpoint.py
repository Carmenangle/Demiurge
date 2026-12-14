"""第 134 刀：云端视频生成端点 `/ai/generate-video`。

为什么需要新端点：云端视频此前**只有审批流能到**（`agent_graph_nodes` →
`generation_approval.execute_generation`），全仓没有独立 REST 入口。槽级开关把
视频槽切到云端后，前端逐镜提交需要一个与 `/ai/regenerate-image` 同形的通用端点
（收裸 prompt + 参考图 + 模型配置，不要求既有生成记录）。
"""

import pytest
from fastapi import HTTPException

from app.routers import ai_agent
from app.services import generation_store, repo_meta, video_gen


def _wire_configured_root(monkeypatch, tmp_path):
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))


def _req(tmp_path, **overrides):
    base = {
        "thread_id": "thread-1",
        "repo_id": "repo-1",
        "prompt": "镜头缓慢推进",
        "vid_base_url": "https://video.example",
        "vid_api_key": "secret",
        "vid_model": "h3",
        "size": "1280x720",
        "output_dir": str(tmp_path),
    }
    base.update(overrides)
    return ai_agent.GenerateVideoRequest(**base)


def test_文生视频_无参考图走generate(monkeypatch, tmp_path):
    calls = []
    _wire_configured_root(monkeypatch, tmp_path)

    def fake_generate(base_url, api_key, model, prompt, *, size, proxy):
        calls.append((base_url, api_key, model, prompt, size, proxy))
        return "https://cdn/x.mp4"

    monkeypatch.setattr(video_gen, "generate", fake_generate)
    monkeypatch.setattr(
        generation_store, "persist_video",
        lambda *a, **k: {"id": "vid-1", "url": "saved.mp4"},
    )

    result = ai_agent.generate_video(_req(tmp_path, vid_proxy_url="http://proxy"))

    assert calls == [("https://video.example", "secret", "h3", "镜头缓慢推进",
                      "1280x720", "http://proxy")]
    assert result["ok"] is True
    assert result["url"] == "saved.mp4"
    assert result["id"] == "vid-1"


def test_图生视频_首帧参考图走generate_with_images(monkeypatch, tmp_path):
    calls = []
    _wire_configured_root(monkeypatch, tmp_path)

    def fake_with_images(base_url, api_key, model, prompt, images, *, size, proxy):
        calls.append((images, size, proxy))
        return "https://cdn/y.mp4"

    monkeypatch.setattr(video_gen, "generate_with_images", fake_with_images)
    monkeypatch.setattr(
        generation_store, "persist_video",
        lambda *a, **k: {"id": "vid-2", "url": "saved2.mp4"},
    )

    result = ai_agent.generate_video(
        _req(tmp_path, images=["http://local/frame.png"], vid_proxy_url=""))

    assert calls == [(["http://local/frame.png"], "1280x720", "")]
    assert result["url"] == "saved2.mp4"


def test_未配置视频模型_明确报错不静默(monkeypatch, tmp_path):
    """⛔ 不许静默成功：缺模型必须把上游的可操作文案透出来。"""
    _wire_configured_root(monkeypatch, tmp_path)
    with pytest.raises(HTTPException) as exc:
        ai_agent.generate_video(_req(tmp_path, vid_base_url="", vid_model=""))
    assert exc.value.status_code == 502
    assert "视频模型" in str(exc.value.detail)


def test_作品根未配置_拒绝写盘(monkeypatch, tmp_path):
    """与 `/ai/regenerate-image` 同一道作品根校验（安全边界，不得绕过）。"""
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: "")
    monkeypatch.setattr(video_gen, "generate", lambda *a, **k: "https://cdn/z.mp4")
    with pytest.raises(HTTPException) as exc:
        ai_agent.generate_video(_req(tmp_path, output_dir=str(tmp_path)))
    assert exc.value.status_code == 400


def _capture_persist_and_slot(monkeypatch, resolved=True):
    """截获「落盘」与「槽位回填」两步，供断言二者只发生该发生的那一次。"""
    from app.services import chat_snapshot

    persist: list[dict] = []
    slots: list[dict] = []

    def fake_persist(*args, **kwargs):
        persist.append(kwargs)
        return {"id": "vid-9", "url": "saved9.mp4"}

    def fake_resolve(thread_id, message_id, slot_id, url, **kwargs):
        slots.append({"thread_id": thread_id, "message_id": message_id,
                      "slot_id": slot_id, "url": url, **kwargs})
        return resolved

    monkeypatch.setattr(video_gen, "generate", lambda *a, **k: "https://cdn/v.mp4")
    monkeypatch.setattr(generation_store, "persist_video", fake_persist)
    monkeypatch.setattr(chat_snapshot, "resolve_media_slot", fake_resolve)
    return persist, slots


def test_带槽位目标_原位回填且不追加新消息(monkeypatch, tmp_path):
    """🔴 自动链已认领服务端槽：只 append 新消息 ⇒ 认领槽永远 pending，
    刷新后楼层复活「插画生成中…」（本仓 2026-08-31 实锤形态）。"""
    _wire_configured_root(monkeypatch, tmp_path)
    persist, slots = _capture_persist_and_slot(monkeypatch)

    result = ai_agent.generate_video(_req(
        tmp_path, target_message_id="msg-1", target_slot_id="msg-1:video"))

    assert persist == [{"vid_proxy": "", "write_snapshot": False}]
    assert slots == [{
        "thread_id": "thread-1", "message_id": "msg-1", "slot_id": "msg-1:video",
        "url": "saved9.mp4", "media_type": "video", "regeneration": None,
    }]
    assert result["slot_resolved"] is True


def test_槽位回填失败_明确回报不假装成功(monkeypatch, tmp_path):
    _wire_configured_root(monkeypatch, tmp_path)
    _capture_persist_and_slot(monkeypatch, resolved=False)

    result = ai_agent.generate_video(_req(
        tmp_path, target_message_id="msg-1", target_slot_id="msg-1:video"))

    assert result["slot_resolved"] is False


def test_无槽位目标_仍追加快照_逐字节零回归(monkeypatch, tmp_path):
    """审批流/手动重放没有槽 ⇒ 落盘仍写快照，且绝不去碰槽位。"""
    _wire_configured_root(monkeypatch, tmp_path)
    persist, slots = _capture_persist_and_slot(monkeypatch)

    result = ai_agent.generate_video(_req(tmp_path))

    assert persist == [{"vid_proxy": ""}]
    assert slots == []
    assert "slot_resolved" not in result