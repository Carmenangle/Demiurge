import pytest
from fastapi import HTTPException

from app.routers import ai_agent
from app.services import generation_store, image_gen, repo_meta


def _wire_configured_root(monkeypatch, tmp_path):
    """给端点的作品根校验一个显式真源。

    conftest `_isolate_library_root` 把 user_state 读源落 tmp 后，「未配置 → 拒绝」
    对**所有**测试生效。这两条用例此前隐式依赖开发机配过 outputDir（output_dir 留空
    时 `works_root_violation` 放行）——环境依赖的假绿，这里补成显式配置，机器无关。
    """
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(tmp_path))


def test_regenerate_image_reuploads_all_bound_references(monkeypatch, tmp_path):
    calls = []
    snapshot = {
        "kind": "ai-image",
        "prompt": "固定提示词",
        "images": ["http://local/ref-1.png", "data:image/png;base64,AAA"],
        "size": "1536x1024",
        "quality": "medium",
        "model": {"baseUrl": "https://images.example", "modelName": "image-v2"},
    }
    _wire_configured_root(monkeypatch, tmp_path)

    def fake_generate(base_url, api_key, model, prompt, images, *, size, quality):
        calls.append((base_url, api_key, model, prompt, images, size, quality))
        return "generated.png"

    monkeypatch.setattr(image_gen, "generate_with_images", fake_generate)
    monkeypatch.setattr(
        generation_store,
        "persist_image",
        lambda *args: {"id": "result-1", "url": "saved.png", "regeneration": args[-1]},
    )
    req = ai_agent.RegenerateImageRequest(
        thread_id="thread-1",
        repo_id="repo-1",
        prompt=snapshot["prompt"],
        images=snapshot["images"],
        gen_base_url=snapshot["model"]["baseUrl"],
        gen_api_key="secret",
        gen_model=snapshot["model"]["modelName"],
        size=snapshot["size"],
        image_quality=snapshot["quality"],
        output_dir=str(tmp_path),
    )

    result = ai_agent.regenerate_image(req)

    assert calls == [(
        "https://images.example", "secret", "image-v2", "固定提示词",
        ["http://local/ref-1.png", "data:image/png;base64,AAA"],
        "1536x1024", "medium",
    )]
    assert result["regeneration"] == snapshot


def test_regenerate_masked_image_reuploads_bound_mask(monkeypatch, tmp_path):
    captured = {}
    _wire_configured_root(monkeypatch, tmp_path)

    def fake_generate(base_url, api_key, model, prompt, images, **kwargs):
        captured.update({"images": images, **kwargs})
        return "generated.png"

    monkeypatch.setattr(image_gen, "generate_with_images", fake_generate)
    monkeypatch.setattr(
        generation_store,
        "persist_image",
        lambda *args: {"id": "masked-result", "url": "saved.png", "regeneration": args[-1]},
    )
    req = ai_agent.RegenerateImageRequest(
        thread_id="thread-1",
        repo_id="repo-1",
        prompt="只修改选区",
        images=[],
        image_mask={"image": "original.png", "mask": "mask.png"},
        gen_base_url="https://images.example",
        gen_api_key="secret",
        gen_model="image-v2",
        output_dir=str(tmp_path),
    )

    result = ai_agent.regenerate_image(req)

    assert captured["images"] == ["original.png"]
    assert captured["mask"] == "mask.png"
    assert result["regeneration"]["imageMask"] == {
        "image": "original.png", "mask": "mask.png",
    }


def _cloud_image_req(tmp_path, **overrides):
    base = {
        "thread_id": "thread-1", "repo_id": "repo-1", "prompt": "锚点画面",
        "gen_base_url": "https://images.example", "gen_api_key": "secret",
        "gen_model": "image-v2", "output_dir": str(tmp_path),
    }
    base.update(overrides)
    return ai_agent.RegenerateImageRequest(**base)


@pytest.mark.parametrize("images", [[], ["fixture.png"]])
def test_regeneration_rejects_wrong_work_root_before_upstream(monkeypatch, tmp_path, images):
    _wire_configured_root(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(image_gen, "generate", lambda *a, **kw: calls.append("text"))
    monkeypatch.setattr(image_gen, "generate_with_images", lambda *a, **kw: calls.append("ref"))

    with pytest.raises(HTTPException) as denied:
        ai_agent.regenerate_image(_cloud_image_req(tmp_path / "different", images=images))
    assert denied.value.status_code == 400
    assert not calls


def _capture_persist_and_slot(monkeypatch, resolved=True):
    from app.services import chat_snapshot

    persist: list[dict] = []
    slots: list[dict] = []

    def fake_persist(*args, **kwargs):
        persist.append(kwargs)
        return {"id": "img-9", "url": "saved9.png"}

    def fake_resolve(thread_id, message_id, slot_id, url, **kwargs):
        slots.append({"thread_id": thread_id, "message_id": message_id,
                      "slot_id": slot_id, "url": url, **kwargs})
        return resolved

    monkeypatch.setattr(image_gen, "generate", lambda *a, **k: "https://cdn/i.png")
    monkeypatch.setattr(generation_store, "persist_image", fake_persist)
    monkeypatch.setattr(chat_snapshot, "resolve_media_slot", fake_resolve)
    return persist, slots


def test_带槽位目标_原位回填且不追加新消息(monkeypatch, tmp_path):
    """第 134 刀：全局模式逐镜云端出图要回填**已认领的槽**，不是追加一条新消息。"""
    _wire_configured_root(monkeypatch, tmp_path)
    persist, slots = _capture_persist_and_slot(monkeypatch)

    result = ai_agent.regenerate_image(_cloud_image_req(
        tmp_path, target_message_id="msg-1", target_slot_id="msg-1:illo"))

    assert persist and persist[0]["write_snapshot"] is False
    assert slots[0]["message_id"] == "msg-1"
    assert slots[0]["slot_id"] == "msg-1:illo"
    assert slots[0]["url"] == "saved9.png"
    assert slots[0]["media_type"] == "image"
    assert slots[0]["regeneration"]["prompt"] == "锚点画面"
    assert result["slot_resolved"] is True


def test_槽位回填失败_明确回报不假装成功(monkeypatch, tmp_path):
    _wire_configured_root(monkeypatch, tmp_path)
    _capture_persist_and_slot(monkeypatch, resolved=False)

    result = ai_agent.regenerate_image(_cloud_image_req(
        tmp_path, target_message_id="msg-1", target_slot_id="msg-1:illo"))

    assert result["slot_resolved"] is False


def test_无槽位目标_仍追加快照_逐字节零回归(monkeypatch, tmp_path):
    """历史「重新生图」没有槽 ⇒ 落盘仍写快照，且绝不去碰槽位。"""
    _wire_configured_root(monkeypatch, tmp_path)
    persist, slots = _capture_persist_and_slot(monkeypatch)

    result = ai_agent.regenerate_image(_cloud_image_req(tmp_path))

    assert persist == [{}]
    assert slots == []
    assert "slot_resolved" not in result
