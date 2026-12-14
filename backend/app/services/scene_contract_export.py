"""场景合同导出层（T5-a-1）：`ShotPlan` → 外部项目 `scene-contract.schema.json`（v1.1）形状。

**纯函数、零 IO**：输入 `ShotPlan.scene_cards`（T4 补的地标/光/在场角色集）与
`ShotPlan.items`（逐镜时长/景别/机位），输出一个可直接 `json.dumps` 的 dict。
不读盘、不写盘、不提交 ComfyUI、**不进任何提示词**。

⛔ 不自造 schema、也**不把外部 schema 复制进仓库**（真源唯一）：schema 路径由调用方传入，
只有 `validate_against_schema()` 会读它（这也是本模块唯一的 IO，且只读）。

⛔ 不改现有字段名：本层只做**导出映射**，`ShotPlanItem` / `scene_cards` 一个键都不动。

## 缺真源清单（四项，见 `missing_sources()`）

`fps` / `camera.lens_mm` / `continuity.links` 语义 / `budgets` 模型——我们**没有真源**，
本层用**集中常量占位**（每个都标了「非真源」与替换条件），不散落在各处。

## 字段来源（逐项可追）

| 合同字段 | 来源 |
|---|---|
| `project.id` / `request_id` / `seed` | 调用方传入（repo/sequence_id、turn_id、seed） |
| `scene.id` / `frame_*` | `scene_key`；帧号由 `duration_s × FPS` 累加 |
| `assets[]` | `scene_cards[key].actors_present` → `CHR_`；`.landmarks` → `PRP_`；每镜一台 `CAM_` |
| `shots[].shot_size` | `item.framing`（schema 只要求 `string`，**无 enum** ⇒ 中文景别直接可用，不造映射表） |
| `shots[].dramatic_intent` | `item.start_anchor`（我们唯一的逐镜文本；**不是**真正的「意图」字段，见下） |
| `shots[].camera.focus_target` | 本场第一个 `CHR_`（无角色则第一个 `PRP_`，再退 `scene.id`） |
| `sequence.camera_cuts[]` | 每镜一条：`edit_frame`=镜首帧、`source_frame`=1 |
| `events[]` / `continuity.links[]` | 空数组（我们没有事件/衔接模型，不编） |
| `budgets`（**`schema 1.1` 实际要 11 个字段**） | 只有 `objects=|assets|` 算得出；其余为未实测占位，靠 `calibration_status=fallback` + `viewport_status=unverified` 声明非实测 |
| `performance`（**`schema_version=1.1` 的 if/then 强制**） | 顶层 `required` 里看不到；帧率/依赖图耗时按 schema `$comment` 写 `null`（不可用≠编造） |
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

# ── 占位常量（**都不是真源**，替换条件写在旁边）────────────────────────────
# 非真源：本仓库视频链只有 `duration_s`（全仓无 fps），帧号换算只能假定 24fps。
# 替换条件：拿到视频模型真实输出帧率（H3 提交参数或成片 ffprobe）后，从 ctx 读入并删掉本常量。
FPS = 24
# 非真源：我们没有镜头焦距概念（生图/视频链只用景别与机位运动）。
# 替换条件：接真实预演相机（Blender `camera.lens_mm`）或分镜判据开始给焦距时替换。
LENS_MM = 50
# 非真源：没有三角面/对象预算模型。`schema 1.1` 要求 `visible_triangles`/`objects` 是
# **≥1 的整数**（不许 null），所以只能给「未实测的下界占位」，并用 schema 自带的
# `calibration_status="fallback"` + `viewport_status="unverified"` 声明这些数不是实测。
# 替换条件：接入预演预算器实测场景资产（三角面/实例/贴图）后替换，同时把
# calibration_status 改成 "calibrated"、viewport_status 改成 "measured"。
BUDGETS_VISIBLE_TRIANGLES = 1
# 非真源：同 `handoff` 语义缺失；`handoff_state`/`allowed_error` 我们没有。
# 替换条件：确认 handoff 语义（相邻镜首尾帧姿态差阈值）后，按镜对生成 link，而不是空表。
CONTINUITY_LINKS: tuple[dict[str, Any], ...] = ()
# 非真源：预演硬件档位我们没有（本机 ComfyUI 与云端两支的硬件信息都没接进来）。
# 替换条件：接预演实测时读真实 profile id（`performance.hardware_profile_id` 同源）。
HARDWARE_PROFILE_ID = "unmeasured"
# `performance.viewport_fps` / `depsgraph_ms_p95` 允许 null——schema 的 `$comment` 明确写
# 「null 表示不可用，不得用目标值或推断值替代」⇒ 我们没实测就写 null，不编数字。
MEASUREMENT_METHOD = "unavailable: 本导出层未接预演实测（null 即不可用，按 schema $comment 不得编造）"

SCHEMA_VERSION = "1.1"
UNITS = "m"
UP_AXIS = "Z"
UNSPECIFIED_SHOT_SIZE = "unspecified"
DEFAULT_RESOLUTION = (864, 1536)  # 主链画幅 9:16（宽屏是另一支，不在本层决定）

# 缺真源清单：下游要用它做什么 + 去哪拿（用户验收④）。
_MISSING_SOURCES: tuple[dict[str, str], ...] = (
    {
        "name": "fps",
        "placeholder": str(FPS),
        "downstream_use": "把 duration_s 换算成 frame_range 与 camera_cuts.edit_frame；"
                          "预演/Blender 全链按帧对齐，帧率错 ⇒ 每条时间轴整体漂移",
        "where_to_get": "视频模型真实输出帧率：H3 提交参数，或对成片跑 ffprobe "
                        "（r_frame_rate）；拿到后从 ctx 读入、删掉 FPS 常量",
    },
    {
        "name": "lens_mm",
        "placeholder": str(LENS_MM),
        "downstream_use": "预演相机焦距：决定透视与取景范围，直接影响 shot_size 与路径规划的可信度",
        "where_to_get": "分镜判据开始给焦距，或接入真实预演相机（Blender camera.lens_mm）；"
                        "也可由景别反推默认焦距表（需用户裁定，不能由本层自造）",
    },
    {
        "name": "continuity_links",
        "placeholder": "[]",
        "downstream_use": "相邻镜的衔接判定：from/to 帧的姿态差必须在 allowed_error 内，"
                          "否则「动作承接会断」（与插画链 HAND_OCCUPIED 同一类问题）",
        "where_to_get": "需先确认 handoff_state 的取值语义与 allowed_error 的度量"
                        "（姿态向量差？关键点距离？）——外部项目文档未给，必须问清再填",
    },
    {
        "name": "budgets",
        "placeholder": (f"visible_triangles={BUDGETS_VISIBLE_TRIANGLES}(下界), "
                        f"objects=|assets|, calibration_status=fallback, "
                        f"viewport_status=unverified, texture_mb=0"),
        "downstream_use": "预演性能预算：超预算要降资产细节或改渲染设置，否则成片掉帧；"
                          "`schema 1.1` 的 if/then 还会因此强制 `performance` 块"
                          "（帧率/依赖图耗时允许 null，但 hardware_profile/stage 必填）",
        "where_to_get": "接入预演预算器实测三角面/实例/贴图与硬件档位；"
                        "在那之前 calibration_status=fallback、viewport_status=unverified "
                        "是 schema 自带的「这些数不是实测」声明，不要改成 calibrated",
    },
)


def missing_sources() -> list[dict[str, str]]:
    """缺真源清单（四项）：每项给「占位值 / 下游用途 / 去哪拿」。"""
    return [dict(item) for item in _MISSING_SOURCES]


def _text(value: object, limit: int = 0) -> str:
    text = str(value or "").strip()
    return text[:limit] if limit else text


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _asset_id(prefix: str, name: str) -> str:
    return f"{prefix}{_text(name)}"


def _scene_items(items: Sequence[object], scene_key: str) -> list[object]:
    """本场景的镜头（按正文序）；`scene_key` 为空时收全部（单场景调用）。"""
    picked = [
        item for item in items
        if not scene_key or _text(getattr(item, "scene_key", "")) == scene_key
    ]
    return sorted(picked, key=lambda item: int(getattr(item, "shot_index", 0) or 0))


def _str_list(value: object) -> list[str]:
    """`object` → 去空字符串列表（`Mapping.get()` 的返回类型是 `object`，不能直接迭代）。"""
    if not isinstance(value, (list, tuple)):
        return []
    return [text for text in (str(item).strip() for item in value) if text]


def _shot_ids(count: int) -> list[str]:
    return [f"SH_{index + 1:03d}" for index in range(count)]


def _frame_ranges(items: Sequence[object], fps: int) -> list[tuple[int, int]]:
    """按 `duration_s × fps` 累加；每镜至少 1 帧（0 秒镜不该存在，但别产出空区间）。"""
    ranges: list[tuple[int, int]] = []
    cursor = 1
    for item in items:
        seconds = float(getattr(item, "duration_s", 0) or 0)
        frames = max(1, int(round(seconds * fps)))
        ranges.append((cursor, cursor + frames - 1))
        cursor += frames
    return ranges


def build_scene_contract(
    scene_key: str,
    scene_card: Mapping[str, object] | None,
    items: Sequence[object],
    *,
    project_id: str = "",
    request_id: str = "",
    seed: int = 0,
    scene_id: str = "",
    resolution: tuple[int, int] = DEFAULT_RESOLUTION,
) -> dict[str, Any]:
    """把**一个场景**导出成合同 dict（纯函数，无 IO，确定性）。

    `items` 传整张 ShotPlan.items 也行：内部按 `scene_key` 过滤。
    没有任何镜头 ⇒ 仍返回结构合法的最小合同（`shots=[]`、`frame_end=1`）。
    """
    key = _text(scene_key) or _text(scene_id)
    card = scene_card if isinstance(scene_card, Mapping) else {}
    shots_source = _scene_items(items, key)
    ranges = _frame_ranges(shots_source, FPS)
    shot_ids = _shot_ids(len(shots_source))

    actors = [_asset_id("CHR_", name) for name in _str_list(card.get("actors_present"))]
    props = [_asset_id("PRP_", name) for name in _str_list(card.get("landmarks"))]
    cameras = [f"CAM_{shot_id}" for shot_id in shot_ids]
    asset_ids = _unique([*actors, *props, *cameras])
    focus_default = actors[0] if actors else (props[0] if props else key or "SCN_scene")
    # 环境空镜（establish）本帧不画人（插画链同一口径：establish 清空人物事实）⇒
    # 对焦落地标而不是角色，否则「空镜对焦在角色身上」自相矛盾。
    focus_establish = props[0] if props else (key or "SCN_scene")

    shots: list[dict[str, Any]] = []
    cuts: list[dict[str, Any]] = []
    for index, item in enumerate(shots_source):
        shot_id = shot_ids[index]
        camera_id = cameras[index]
        frame_range = list(ranges[index])
        is_establish = _text(getattr(item, "shot_type", "")) == "establish"
        shots.append({
            "id": shot_id,
            "frame_range": frame_range,
            "dramatic_intent": _text(getattr(item, "start_anchor", ""), 120),
            "shot_size": _text(getattr(item, "framing", "")) or UNSPECIFIED_SHOT_SIZE,
            "camera": {
                "id": camera_id,
                # 非真源：见模块头 LENS_MM
                "lens_mm": LENS_MM,
                "focus_target": focus_establish if is_establish else focus_default,
            },
        })
        cuts.append({
            "edit_frame": frame_range[0],
            "shot_id": shot_id,
            "camera_id": camera_id,
            "source_frame": 1,
        })

    frame_end = ranges[-1][1] if ranges else 1
    return {
        "schema_version": SCHEMA_VERSION,
        "project": {
            "id": _text(project_id) or key or "DEMIURGE_SCENE",
            "seed": int(seed),
            "request_id": _text(request_id),
        },
        "scene": {
            "id": key or "SC_000",
            "units": UNITS,
            "up_axis": UP_AXIS,
            # 非真源：见模块头 FPS
            "fps": FPS,
            "frame_start": 1,
            "frame_end": frame_end,
        },
        "assets": [{"id": asset_id} for asset_id in asset_ids],
        "shots": shots,
        "sequence": {
            # 非真源：时间轴帧率与 scene.fps 同源（同一个 FPS 常量）
            "timeline_fps": FPS,
            "camera_cuts": cuts,
        },
        "events": [],
        "continuity": {
            # 非真源：见模块头 CONTINUITY_LINKS
            "links": [dict(link) for link in CONTINUITY_LINKS],
        },
        # 非真源：见模块头 BUDGETS_* 与 HARDWARE_PROFILE_ID；两个 enum 用 schema 自带
        # 的「非实测」档（fallback / unverified），不是我们编的语义。
        "budgets": {
            "visible_triangles": max(1, int(BUDGETS_VISIBLE_TRIANGLES)),
            "objects": max(1, len(asset_ids)),
            "hardware_profile_id": HARDWARE_PROFILE_ID,
            "calibration_status": "fallback",
            "expanded_visible_triangles": max(1, int(BUDGETS_VISIBLE_TRIANGLES)),
            "base_objects": max(1, len(asset_ids)),
            "instance_count_soft": 0,
            "texture_mb": 0,
            # 非真源：与 scene.fps 同一个常量
            "target_fps": FPS,
            "viewport_status": "unverified",
            "render_resolution": [int(resolution[0]), int(resolution[1])],
        },
        # `schema_version=1.1` 的 if/then 强制本块（顶层 required 里看不出来）。
        # 帧率与依赖图耗时**允许 null**，且 schema $comment 明令「null 表示不可用，
        # 不得用目标值或推断值替代」⇒ 未实测就写 null。
        "performance": {
            "hardware_profile_id": HARDWARE_PROFILE_ID,
            "stage": "production",
            "measurement_method": MEASUREMENT_METHOD,
            "viewport_fps": None,
            "depsgraph_ms_p95": None,
            "warnings": [
                "未接预演实测：帧率与依赖图耗时不可用（null），预算数为未实测下界",
            ],
        },
    }


def export_scene_contracts(
    scene_cards: Mapping[str, Mapping[str, object]],
    items: Sequence[object],
    *,
    project_id: str = "",
    request_id: str = "",
    seed: int = 0,
) -> list[dict[str, Any]]:
    """每个场景一张合同（按 `scene_cards` 的插入序，确定性）。"""
    return [
        build_scene_contract(
            scene_key=key, scene_card=card, items=items,
            project_id=project_id, request_id=request_id, seed=seed,
        )
        for key, card in (scene_cards or {}).items()
    ]


def validate_against_schema(contract: Mapping[str, object], schema_path: str) -> list[str]:
    """用**外部** schema 校验（本模块唯一的 IO：只读 schema 文件，不写任何东西）。

    ⛔ schema 真源在外部项目，不许复制进仓库；路径由调用方传入。
    返回错误文案列表（空＝通过）；`jsonschema` 缺失时抛 RuntimeError（不静默跳过）。
    """
    import json
    from pathlib import Path

    try:
        import jsonschema
    except ImportError as exc:  # pragma: no cover - 依赖缺失要显式失败
        raise RuntimeError("需要 jsonschema 才能校验场景合同：pip install jsonschema") from exc
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    return [
        f"{'/'.join(str(part) for part in error.absolute_path) or '<root>'}: {error.message}"
        for error in sorted(validator.iter_errors(dict(contract)), key=lambda e: list(e.path))
    ]
