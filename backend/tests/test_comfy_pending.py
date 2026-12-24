"""ComfyUI 在途登记（2026-10-19）：track / finish / TTL / 幂等。

这份表是为了修「换浏览器 / 清缓存后在跑的图探测不到」——它的正确性直接决定
后台活动面板会不会显示幽灵任务，故重点覆盖：去重、终态清除、30 分钟 TTL。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import comfyui
from app.services import comfy_pending, generation_store, repo_meta, task_progress_store


@pytest.fixture(autouse=True)
def _isolate_store(tmp_path, monkeypatch):
    """写盘落到 tmp（禁止污染生产 data/task_progress），并从空表开始。"""
    monkeypatch.setattr(task_progress_store, "STORE_DIR", tmp_path)
    monkeypatch.setattr(comfy_pending, "_TASKS", {})
    yield


def test_track_and_snapshot():
    created = time.time() - 10
    item = comfy_pending.track("p1", "repo-a", created)
    assert item["thread_id"] == "repo-a"
    assert item["created_at"] == created
    assert [entry["prompt_id"] for entry in comfy_pending.snapshot()] == ["p1"]


def test_track_keeps_media_kind():
    """后台活动面板按 kind 显示出图/出视频；视频任务不得再标成出图（2026-11-08 用户实锤）。"""
    assert comfy_pending.track("p-video", "repo-a", kind="video")["kind"] == "video"
    assert comfy_pending.track("p-audio", "repo-a", kind="audio")["kind"] == "audio"
    assert comfy_pending.track("p-image", "repo-a", kind="image")["kind"] == "image"


def test_track_defaults_and_invalid_kind_to_image():
    assert comfy_pending.track("p1", "repo-a")["kind"] == "image"
    assert comfy_pending.track("p2", "repo-a", kind="gif")["kind"] == "image"


def test_track_is_idempotent_and_overwrites_thread():
    comfy_pending.track("p1", "old-repo")
    comfy_pending.track("p1", "new-repo")
    items = comfy_pending.snapshot()
    assert len(items) == 1
    assert items[0]["thread_id"] == "new-repo"


def test_blank_prompt_rejected():
    with pytest.raises(ValueError):
        comfy_pending.track("  ", "repo-a")


def test_missing_created_at_defaults_to_now():
    item = comfy_pending.track("p1", "repo-a")
    assert item["created_at"] <= time.time()


def test_millisecond_created_at_is_coerced_to_seconds():
    """前端误传毫秒（1.7e12）时必须纠正，否则 TTL 永远不过期 ⇒ 面板出现僵尸条目。"""
    now = time.time()
    item = comfy_pending.track("p1", "repo-a", now * 1000)
    assert abs(item["created_at"] - now) < 5


def test_bogus_created_at_falls_back_to_now():
    now = time.time()
    assert abs(comfy_pending.track("a", "r", 0)["created_at"] - now) < 5
    assert abs(comfy_pending.track("b", "r", now + 3600)["created_at"] - now) < 5


def test_finish_removes_and_is_idempotent():
    comfy_pending.track("p1", "repo-a")
    assert comfy_pending.finish("p1") is True
    assert comfy_pending.finish("p1") is False
    assert comfy_pending.snapshot() == []


def test_finish_missing_prompt_is_safe():
    assert comfy_pending.finish("") is False
    assert comfy_pending.finish("never-tracked") is False


def test_snapshot_prunes_expired_entries():
    now = time.time()
    comfy_pending.track("old", "repo-a", now - comfy_pending.TTL_MS / 1000 - 5)
    comfy_pending.track("fresh", "repo-a", now - 5)
    assert [entry["prompt_id"] for entry in comfy_pending.snapshot()] == ["fresh"]


def test_snapshot_sorted_newest_first():
    now = time.time()
    comfy_pending.track("a", "repo-a", now - 30)
    comfy_pending.track("b", "repo-a", now - 10)
    assert [entry["prompt_id"] for entry in comfy_pending.snapshot()] == ["b", "a"]


def test_persisted_across_reload(monkeypatch):
    comfy_pending.track("p1", "repo-a")
    # 模拟进程重启：从磁盘重新加载
    reloaded = task_progress_store.load("comfy-pending")
    assert "p1" in reloaded
    assert reloaded["p1"]["thread_id"] == "repo-a"


def test_cross_device_recovery_keeps_original_target_and_scopes_detail():
    comfy_pending.track("p1", "repo-a", recovery={
        "comfyuiUrl": "http://127.0.0.1:8188", "outputNodeIds": ["71"],
        "target": {"messageId": "original", "slotId": "slot"},
        "regeneration": {"kind": "workflow", "graph": {"api_key": "fixture-secret", "node": "save"}},
    })
    comfy_pending.track("p1", "repo-a", recovery={"comfyuiUrl": "http://127.0.0.1:8189"})
    assert "recovery" not in comfy_pending.snapshot()[0]
    assert comfy_pending.recover("repo-b") == []
    assert comfy_pending.recover("repo-a")[0]["recovery"] == {
        "comfyuiUrl": "http://127.0.0.1:8188", "outputNodeIds": ["71"],
        "target": {"messageId": "original", "slotId": "slot"},
        "regeneration": {"kind": "workflow", "graph": {"node": "save"}},
    }
    assert comfy_pending.recover("repo-a")[0] == task_progress_store.load("comfy-pending")["p1"]


def test_two_devices_finalize_once_and_late_registration_does_not_reopen_task():
    comfy_pending.track("p1", "repo-a", recovery={"comfyuiUrl": "http://127.0.0.1:8188"})
    calls = []

    def finalize(recovery):
        assert recovery["comfyuiUrl"] == "http://127.0.0.1:8188"
        calls.append("archived")
        return {"durable": True, "images": [{"persisted": True, "snapshotted": True}]}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: comfy_pending.archive("p1", "repo-a", finalize), range(2)))
    assert calls == ["archived"]
    assert sum(result.get("already_finalized", False) for result in results) == 1
    comfy_pending.track("p1", "repo-a")
    assert comfy_pending.recover("repo-a") == []
    assert comfy_pending.snapshot() == []


def test_remote_finalize_keeps_registered_workflow_destination(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(comfyui.router, prefix="/api/comfyui")
    root = tmp_path / "works"
    root.mkdir()
    monkeypatch.setattr(repo_meta, "output_dir_from_state", lambda: str(root))
    writes = []

    def finalize(**params):
        writes.append(params)
        return {"durable": True, "images": [{"persisted": True, "snapshotted": True}]}

    monkeypatch.setattr(generation_store, "finalize_workflow_batch", finalize)
    recovery = {
        "comfyuiUrl": "http://127.0.0.1:8188", "outputNodeIds": ["71"],
        "target": {"messageId": "original", "slotId": "video"},
        "baseSlotRef": {"messageId": "original", "slotId": "image"},
    }
    with TestClient(app, client=("192.0.2.1", 1234)) as client:
        assert client.post("/api/comfyui/pending", json={
            "prompt_id": "p1", "thread_id": "repo-a", "kind": "video", "recovery": recovery,
        }).status_code == 200
        recovered = client.get("/api/comfyui/pending", params={"thread_id": "repo-a"})
        assert recovered.json()["items"][0]["recovery"] == {**recovery, "prompt": "", "runId": ""}
        assert client.get("/api/comfyui/pending", params={"thread_id": "repo-b"}).json()["items"] == []

        path = "/api/comfyui/finalize-generation"
        payload = {
            "thread_id": "repo-a", "repo_id": "repo-a", "prompt_id": "p1", "output_dir": str(root),
            "target_message_id": "original", "target_slot_id": "video", "comfyui_url": recovery["comfyuiUrl"],
            "videos": [{"filename": "result.mp4"}],
        }
        for mismatch in ({"comfyui_url": "http://127.0.0.1:8189"}, {"target_slot_id": "elsewhere"},
                         {"repo_id": "repo-b"}):
            assert client.post(path, json={**payload, **mismatch}).status_code == 400
        assert client.post(path, json={**payload, "output_dir": str(tmp_path)}).status_code == 403
        assert writes == []
        assert client.post(path, json=payload).status_code == 200
        assert client.post(path, json=payload).json()["already_finalized"] is True
    assert len(writes) == 1
    assert writes[0]["output_dir"] == str(root)
