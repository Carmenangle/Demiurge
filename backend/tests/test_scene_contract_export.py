"""T5-a-1 导出层的回归锁（第 164 刀）。

四条验收对应四组锁：
① 真机导出通过外部 schema —— 需要外部 schema，路径由 `DEMIURGE_SCENE_SCHEMA` 传入，
   未设置则 skip（⛔ 不把 schema 复制进仓库，真源唯一）；
② 必填段齐全；
③ 不接提交、不进提示词；
④ 缺真源清单四项齐（每项带「下游用途 / 去哪拿」）。
"""
from __future__ import annotations

import ast
import inspect
import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from app.services import scene_contract_export as export


@dataclass
class _Item:
    """`ShotPlanItem` 的最小替身（只带导出层要读的字段）。"""

    shot_index: int
    duration_s: int
    start_anchor: str = ""
    framing: str = ""
    scene_key: str = ""
    shot_type: str = "cut"


def _plan() -> tuple[dict, list[_Item]]:
    cards = {
        "scene-0": {
            "scene_key": "scene-0",
            "landmarks": ["侧门", "木台"],
            "actors_present": ["腓特烈", "蛮啾"],
        },
        "scene-1": {
            "scene_key": "scene-1",
            "landmarks": ["床"],
            "actors_present": ["腓特烈"],
        },
    }
    items = [
        _Item(0, 5, "她把双手撑在床面上。", "中景", "scene-0"),
        _Item(1, 3, "她抬手把丝袜撕开。", "特写", "scene-0"),
        _Item(2, 4, "她转过身去。", "", "scene-1"),
    ]
    return cards, items


# ── ② 必填段（照外部 schema 的 required 逐项断言）──────────────────────────

def test_必填段齐全且结构合法():
    cards, items = _plan()
    contract = export.build_scene_contract(
        "scene-0", cards["scene-0"], items,
        project_id="repo-1", request_id="turn-9", seed=42,
    )

    assert contract["schema_version"] == "1.1"
    # project / scene
    assert contract["project"] == {"id": "repo-1", "seed": 42, "request_id": "turn-9"}
    scene = contract["scene"]
    assert set(scene) >= {"id", "units", "up_axis", "fps", "frame_start", "frame_end"}
    assert scene["id"] == "scene-0"
    assert scene["fps"] == export.FPS
    # assets：角色 / 地标 / 相机都在
    asset_ids = [asset["id"] for asset in contract["assets"]]
    assert "CHR_腓特烈" in asset_ids and "PRP_侧门" in asset_ids
    assert sum(1 for asset_id in asset_ids if asset_id.startswith("CAM_")) == 2
    # shots：逐项必填
    assert len(contract["shots"]) == 2
    for shot in contract["shots"]:
        assert set(shot) >= {"id", "frame_range", "dramatic_intent", "shot_size", "camera"}
        assert len(shot["frame_range"]) == 2
        assert all(isinstance(frame, int) for frame in shot["frame_range"])
        assert set(shot["camera"]) >= {"lens_mm", "focus_target"}
        assert shot["camera"]["lens_mm"] == export.LENS_MM
        assert shot["camera"]["focus_target"] == "CHR_腓特烈"
    # sequence / events / continuity / budgets
    assert set(contract["sequence"]) >= {"timeline_fps", "camera_cuts"}
    assert contract["sequence"]["timeline_fps"] == export.FPS
    assert contract["events"] == []
    assert set(contract["continuity"]) >= {"links"}
    assert set(contract["budgets"]) >= {"visible_triangles", "objects"}
    assert contract["budgets"]["objects"] == len(asset_ids)


def test_帧区间连续且覆盖总时长():
    cards, items = _plan()
    contract = export.build_scene_contract("scene-0", cards["scene-0"], items)

    ranges = [shot["frame_range"] for shot in contract["shots"]]
    assert ranges[0][0] == 1
    assert ranges[1][0] == ranges[0][1] + 1
    total_frames = sum(round(item.duration_s * export.FPS) for item in items[:2])
    assert contract["scene"]["frame_end"] == total_frames
    # 每镜一条机位剪切，edit_frame ＝ 该镜首帧
    cuts = contract["sequence"]["camera_cuts"]
    assert [cut["edit_frame"] for cut in cuts] == [item[0] for item in ranges]
    assert [cut["shot_id"] for cut in cuts] == [shot["id"] for shot in contract["shots"]]


def test_景别原样导出且空值有明确占位():
    """`shot_size` 在 schema 里只是 string（无 enum）⇒ 中文景别直接可用，不造映射表。"""
    cards, items = _plan()
    contract = export.build_scene_contract("scene-0", cards["scene-0"], items)
    assert [shot["shot_size"] for shot in contract["shots"]] == ["中景", "特写"]

    scene1 = export.build_scene_contract("scene-1", cards["scene-1"], items)
    assert scene1["shots"][0]["shot_size"] == export.UNSPECIFIED_SHOT_SIZE


def test_每场景一张合同且互不串味():
    cards, items = _plan()
    contracts = export.export_scene_contracts(
        cards, items, project_id="repo-1", request_id="turn-9")

    assert [contract["scene"]["id"] for contract in contracts] == ["scene-0", "scene-1"]
    assert [len(contract["shots"]) for contract in contracts] == [2, 1]
    scene1_assets = [asset["id"] for asset in contracts[1]["assets"]]
    assert "PRP_床" in scene1_assets
    assert "PRP_侧门" not in scene1_assets, "地标跨场景串味"
    assert "CHR_蛮啾" not in scene1_assets, "在场角色跨场景串味"


def test_导出确定性():
    cards, items = _plan()
    first = export.build_scene_contract("scene-0", cards["scene-0"], items)
    second = export.build_scene_contract("scene-0", cards["scene-0"], items)
    assert first == second


def test_环境空镜对焦落地标而不是角色():
    """establish 本帧不画人（与插画链同一口径）⇒ focus_target 不许指向角色。"""
    card = {"landmarks": ["侧门"], "actors_present": ["腓特烈"]}
    items = [
        _Item(0, 5, "仓库的木门被拆掉了一半。", "远景/环境空镜", "scene-0", "establish"),
        _Item(1, 3, "她走进来。", "中景", "scene-0", "cut"),
    ]

    contract = export.build_scene_contract("scene-0", card, items)

    assert contract["shots"][0]["camera"]["focus_target"] == "PRP_侧门"
    assert contract["shots"][1]["camera"]["focus_target"] == "CHR_腓特烈"


def test_空场景仍产出结构合法的合同():
    contract = export.build_scene_contract("scene-x", {}, [])
    assert contract["shots"] == []
    assert contract["sequence"]["camera_cuts"] == []
    assert contract["scene"]["frame_end"] == 1
    json.dumps(contract)  # 必须可序列化


# ── ③ 不接提交、不进提示词 ─────────────────────────────────────────────────

_FORBIDDEN_IMPORTS = {
    "run_trace", "comfy", "image_prompt_profiles", "video_prompt",
    "requests", "httpx", "shot_plan", "scene_card", "scene_illustration",
}


def test_不接提交也不进提示词():
    """导出层必须与提交链/提示词链**零耦合**：连 import 都不许有。

    结构性锁：本层只产 dict，谁把它交给谁由调用方决定；一旦有人在这里直接提交
    或拼提示词，这条测试立刻红。（按 **AST 的 import 表** 判，不按字符串——
    文档里写 `scene_cards` 是正常引用，不算依赖。）
    """
    tree = ast.parse(inspect.getsource(export))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported & _FORBIDDEN_IMPORTS == set(), (
        f"导出层混进了提交/提示词链的依赖：{sorted(imported & _FORBIDDEN_IMPORTS)}"
    )

    cards, items = _plan()
    contract = export.build_scene_contract("scene-0", cards["scene-0"], items)
    dumped = json.dumps(contract, ensure_ascii=False)
    for word in ("prompt", "narrative", "submit"):
        assert f'"{word}"' not in dumped, f"合同里出现了提示词/提交字段：{word}"


def test_唯一一次IO是只读schema():
    """模块里只有 `validate_against_schema` 读盘；构建路径没有任何 open/write。"""
    source = inspect.getsource(export)
    build_source = inspect.getsource(export.build_scene_contract)
    assert "open(" not in build_source
    assert "read_text" not in build_source
    assert "write_text" not in source
    assert source.count("read_text") == 1, "read_text 只允许出现在 schema 校验里"


# ── ④ 缺真源清单 ───────────────────────────────────────────────────────────

def test_缺真源清单四项齐全且都给出处():
    sources = export.missing_sources()

    assert [item["name"] for item in sources] == [
        "fps", "lens_mm", "continuity_links", "budgets",
    ]
    for item in sources:
        assert item["placeholder"], item["name"]
        assert len(item["downstream_use"]) > 20, f"{item['name']} 没写下游用途"
        assert len(item["where_to_get"]) > 20, f"{item['name']} 没写去哪拿"
    # 清单是副本：调用方改它不会污染模块常量
    sources[0]["name"] = "tampered"
    assert export.missing_sources()[0]["name"] == "fps"


# ── ① 真机数据 + 外部 schema（路径由环境变量传入，未设置则 skip）──────────────

def test_外部schema校验零错误():
    schema_path = os.environ.get("DEMIURGE_SCENE_SCHEMA", "").strip()
    if not schema_path or not Path(schema_path).is_file():
        pytest.skip("未设置 DEMIURGE_SCENE_SCHEMA（外部 schema 真源不在本仓库）")

    cards, items = _plan()
    for contract in export.export_scene_contracts(
            cards, items, project_id="repo-1", request_id="turn-9"):
        assert export.validate_against_schema(contract, schema_path) == []
