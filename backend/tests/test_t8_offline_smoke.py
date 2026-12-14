"""T8 离线冒烟脚本的零网络准备层测试；不执行 11 镜真实回放。"""
from __future__ import annotations

import importlib.util
import json
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "backend" / "scripts" / "probe_t8_offline_smoke.py"
SPEC = importlib.util.spec_from_file_location("probe_t8_offline_smoke", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
t8 = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = t8
SPEC.loader.exec_module(t8)


def test_load_verified_json_拒绝哈希漂移(tmp_path):
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps({"ok": True}), encoding="utf-8")
    assert t8.load_verified_json(path) == {"ok": True}
    with pytest.raises(ValueError, match="sha256 漂移"):
        t8.load_verified_json(path, "0" * 64)


def test_validate_replay_必须认可11镜():
    with pytest.raises(ValueError, match="11 镜"):
        t8.validate_replay({"story": "正文", "anchors": [], "shots": []})


def test_t15b_fixture_真实构造与编码逐字段一致():
    fixture = t8.load_verified_json(t8.DEFAULT_FIXTURE, t8.EXPECTED_FIXTURE_SHA256)
    result = t8.fixture_roundtrip(fixture)
    assert result["matches"] is True
    assert result["missing"] == []
    assert result["extra"] == []


def test_wire_report_识别激活字段缺失并保留establish():
    fixture = t8.load_verified_json(t8.DEFAULT_FIXTURE, t8.EXPECTED_FIXTURE_SHA256)
    wire = dict(fixture["events"][0]["data"])
    wire.update({
        "video_mode": "shots", "shot_sequence_id": "seq", "shot_index": 0,
        "shot_total": 1, "shot_type": "establish", "shot_duration_s": 5,
        "image_key": "shot-0", "image_channel": "cloud", "video_channel": "cloud",
    })
    report = t8.wire_report([wire], fixture)
    assert report["all_activation_present"] is True
    assert report["all_core_present"] is True
    assert report["establish_preserved"] is True
    broken = dict(wire)
    broken.pop("shot_sequence_id")
    assert t8.wire_report([broken], fixture)["all_activation_present"] is False


def test_真实rec到两类SSE构造器核心字段不蒸发():
    request = {
        "prompt": "image prompt",
        "motion": 1,
        "actors": [],
        "anchor": "她站在门口。",
        "scene_spec": {"narrative": "她站在门口。"},
        "video_request": {"submit": {"prompt": "video prompt", "duration": 5}},
        "video_mode": "shots",
        "shot_sequence_id": "seq-1",
        "shot_index": 0,
        "shot_total": 1,
        "shot_type": "establish",
        "shot_duration_s": 5,
        "image_key": "shot-0",
        "image_channel": "cloud",
        "video_channel": "cloud",
    }
    recs = t8.build_records([request], "她站在门口。")
    encoded = t8.encode_actual(recs, "她站在门口。")
    assert t8.same_sequence_wire(encoded["streamed"], encoded["ordered"])
    data = encoded["ordered"][0]["data"]
    for field in t8.CORE_WIRE_FIELDS:
        assert field in data
    assert data["shot_type"] == "establish"
    assert data["video_mode"] == "shots"


def test_offline_guard_阻断网络与LLM():
    with t8.offline_guard():
        with pytest.raises(RuntimeError, match="offline guard"):
            socket.create_connection(("127.0.0.1", 9), timeout=0.1)
        with pytest.raises(RuntimeError, match="offline guard"):
            t8.asc._llm.chat("offline", "key", "model", "system", "user")
