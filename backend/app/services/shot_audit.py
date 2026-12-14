"""shot_audit：分镜「合格性体检」（L2）——**纯诊断**，不改任何输出（2026-11-23）。

用户定案（原话）：「首先分场景，因为不同场景的分镜注定不一样，然后分同场景下的不同
分镜，可以从一张图片能呈现的信息量足不足以引导后续的动画内容等思路判断……要在大局观下
再去判断出完整的链路对照着剧情的文本才能知道实际机位的位置」。

本模块只回答三个问题，答案全部可机械判定、可回归：

1. **这一镜要交代什么**（`purpose`）——没有目的的镜头没有机位依据；
2. **这一帧装得下多少信息**（`info`）——决定景别跨度；
3. **这一帧的自由度是否够下一拍用**（`free_dof` ⊇ `next_need`）——不够就是**分镜选错**，
   不是提示词能救的（真机：本帧「双手撑地」⇒ 下一拍「从背后掰开」必须先收手 ⇒ 动作断裂）。

⚠ 本模块**不选镜、不改镜**：`build_plan` 照旧。诊断结果进审阅稿/trace，由人决定要不要换锚点。
   这样它可以先上线观察真实分布，再决定是否把判据升级成硬闸。
⚠ 事实源单一：姿势只读 `pose_facts`（第 149 刀的单一属主），本模块不重算人称、不重算归属。
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.services import pose_facts

# ── 镜目的（purpose）────────────────────────────────────────────────────────
PURPOSES: tuple[str, ...] = ("establish", "advance", "react", "reveal", "bridge")
_REVEAL_RE = re.compile(r"看见|看到|发现|抬眼|回头|转过身|看清|露出|注意到|望过去")
_REACT_RE = re.compile(r"喘|颤|发抖|脸红|战栗|呻吟|叫|愣|咬唇|闭眼|哽咽|出声|轻哼|哆嗦")
_MOVE_RE = re.compile(
    r"走|跑|推|拉|坐|站起|跪下|趴|躺|翻身|转身|进入|退出|靠|扑|抓|撕|伸|抬|低|吻|抱|进入"
)

# ── 信息量（info）───────────────────────────────────────────────────────────
_SUBJECT_RE = re.compile(r"[她他我]|两人|二人|双方|三人|众人|男人|女人|少年|少女")
_CONTACT_RE = re.compile(
    r"贴|握|抓|压|进入|插入|掰|撕|抱|搂|吻|舔|蹭|抵|按|扶|撑|拍打|掌掴|环住|勾住|牵"
)
_LANDMARK_RE = re.compile(
    r"门|窗|墙|走廊|长廊|台|床|椅|桌|地板|地面|屋|室|厅|堂|院|街|巷|码头|仓库|神坛"
)
_PROP_RE = re.compile(r"婚纱|丝袜|裙|领带|缎带|颈圈|眼罩|手套|项链|戒指|酒|灯|烛|被|毯")

# ── 景别建议 ───────────────────────────────────────────────────────────────
_NEAR_FRAMING_RE = re.compile(r"特写|近景|局部|脸部|手部|脚部|唇|眼")
_WIDE_FRAMING_RE = re.compile(r"远景|全景|全身|建立|环境")

# ── 自由度 ─────────────────────────────────────────────────────────────────
# ⚠ 2026-11-23 用户纠偏（真机 #07/#08）：
#   ① 「手被占用」≠「手在做动作」。抓床单/抓衣角是**手在动作**，不是被占；
#      真正被占只有两种：**承重**（撑地/撑床）或**被外力固定**（被握住/被绑）；
#   ② `next_need` 不能把 `gripping/touching` 当"需要手"——这类持续接触单手就能做，
#      而它同时会被误算成"占用"，造成同一帧「既忙又需要」的自相矛盾误报；
#   ③ 判据会**凭空给 hands**：真机 #07 原文「双膝跪地、上身趴下、脸贴床单、屁股翘高」
#      **一个字都没提手**，判据却输出 `hands=[in_front, supporting]` ⇒ 无出处的事实
#      必须丢弃，否则体检会照着一个幻觉判阻断。
_HAND_BUSY_ACTIONS = frozenset({"supporting"})        # 撑地/撑床＝承重
_HAND_BUSY_RELATIONS = frozenset({"on_floor", "holding"})   # 撑在地面／被握住
_HAND_NEED_ACTIONS = frozenset({"tearing", "reaching"})     # 撕（需两手）、伸出（需离位）
# 出处闸的**单一属主**在 `pose_facts`（第 156 刀下沉）：词表 `HAND_CUE_RE` 与
# `hands_sourced` 判据层／体检层共用一份，否则两处各养一张表必然漂移
# （判据层判「有出处」而体检层判「无出处」，比只错一处更难查）。
# 这里只留一个同签名别名，`audit_shot` 的调用点一字未改。
hands_sourced = pose_facts.hands_sourced


def _get(item: object, key: str, default: Any = None) -> Any:
    """兼容 dict 与 dataclass（`ShotPlanItem`）两种形态。"""
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _pose_of(item: object) -> dict:
    raw = _get(item, "pose_facts") or _get(item, "poseFacts")
    return pose_facts.normalize(raw) if raw else {}


def _info_score(anchor: str) -> int:
    """信息量：主体数（封顶 3）＋ 接触点＋地标＋道具，封顶 9。"""
    text = str(anchor or "")
    subjects = min(3, len(_SUBJECT_RE.findall(text)))
    return min(
        9,
        subjects
        + min(3, len(_CONTACT_RE.findall(text)))
        + min(2, len(_LANDMARK_RE.findall(text)))
        + min(1, len(_PROP_RE.findall(text))),
    )


def _framing_advice(info: int) -> str:
    if info <= 2:
        return "特写/近景"
    if info <= 5:
        return "中景"
    return "全景/远景"


def _purpose(item: object, anchor: str) -> str:
    shot_type = str(_get(item, "shot_type") or "").strip()
    if shot_type == "establish":
        return "establish"
    text = str(anchor or "")
    if _REVEAL_RE.search(text):
        return "reveal"
    if _REACT_RE.search(text) and not _MOVE_RE.search(text):
        return "react"
    if not text.strip():
        return "bridge"
    return "advance"


def free_dof(pose: Mapping[str, Any]) -> list[str]:
    """本帧**没被占用**的自由度：`hand` / `position` / `facing`。

    - 手：只有 **承重**（`action=supporting`）或**被外力固定**（`relation∈{on_floor,holding}`）
      才算被占用。⚠ `gripping`（抓床单/抓衣角）是**手在动作**，不是占用——用户 2026-11-23
      纠偏：「手指抓进床单里……翘起屁股背身向镜头，没有任何的问题」。
    - 位置：已确定承重方式（跪/卧/坐/站）⇒ 本帧不可再位移，`position` 视为占用；
    - 朝向：`facing` 已写明 ⇒ 朝向被事实固定，但仍可旋转视角，故**不算占用**。
    """
    data = pose_facts.normalize(dict(pose or {}))
    free = ["hand", "position", "facing"]
    for hand in data.get("hands") or []:
        if (hand.get("action") in _HAND_BUSY_ACTIONS
                or hand.get("relation") in _HAND_BUSY_RELATIONS):
            free.remove("hand")
            break
    if data.get("support"):
        free.remove("position")
    return free


def next_need(pose: Mapping[str, Any]) -> list[str]:
    """下一拍**需要**的自由度。

    只认**需要空出双手/改变手的位置**的动作：`tearing`（撕，双手）、`reaching`（伸向别处）。
    ⚠ `gripping`/`touching` 是持续接触、单手即可，不算「需要手」——把它们算进来会和
    `free_dof` 的占用判定打架（同一帧既"忙"又"需要"）。用户 2026-11-23 纠偏。
    """
    data = pose_facts.normalize(dict(pose or {}))
    for hand in data.get("hands") or []:
        if hand.get("action") in _HAND_NEED_ACTIONS:
            return ["hand"]
    return []


def _attention_changed(
    prev_anchor: str, anchor: str, prev_pose: Mapping[str, Any] | None = None,
    pose: Mapping[str, Any] | None = None,
) -> bool:
    """相邻两镜的「注意力」是否跳变。

    三个信号任一变化即算跳变（真机校准 2026-11-23）：
      ① 接触点/揭示动作集合（撕/抓/看见…）；
      ② **承重方式**（knees→standing 显然是另一个画面）；
      ③ **主体朝向**（away_from_viewer→toward_viewer 是掉头，必须切）。
    ⚠ 只看①会误报：`婚纱堆在腰上` → `她喘了一口气` 接触词都不含，但姿势从躺到躺、
       朝向都是 toward，实际注意力确实变了（部位从下到脸）——这类由②③兜住。
    """
    def tokens(text: str) -> set[str]:
        return set(_CONTACT_RE.findall(text)) | set(_REVEAL_RE.findall(text))

    if tokens(str(prev_anchor or "")) != tokens(str(anchor or "")):
        return True
    before = pose_facts.normalize(dict(prev_pose or {}))
    after = pose_facts.normalize(dict(pose or {}))
    for key in ("support", "facing"):
        if before.get(key) and after.get(key) and before[key] != after[key]:
            return True
    return False


def _has_human_subject(anchor: str, item: object) -> bool:
    """这一帧有没有人物主体（环境空镜 ⇒ 不要求 pose_facts）。"""
    subjects = _get(item, "subjects") or _get(item, "frame_subjects")
    if isinstance(subjects, (list, tuple)) and any(str(s).strip() for s in subjects):
        return True
    return bool(_SUBJECT_RE.search(str(anchor or "")))


def audit_shot(
    item: object,
    *,
    prev_item: object | None = None,
    next_item: object | None = None,
    scene_first: bool = False,
) -> dict:
    """单镜体检。返回 `{index, scene_key, purpose, info, framing_advice, free_dof,
    next_need, issues}`——**只读**。"""
    anchor = str(_get(item, "anchor") or _get(item, "start_anchor") or "")
    raw_pose = _pose_of(item)
    pose = raw_pose
    unsourced = bool(raw_pose.get("hands")) and not hands_sourced(raw_pose, anchor)
    if unsourced:
        # 判据凭空补的手：不参与自由度判定（否则会照着幻觉判阻断），另记一条可观测问题。
        pose = {key: value for key, value in raw_pose.items() if key != "hands"}
    info = _info_score(anchor)
    purpose = _purpose(item, anchor)
    free = free_dof(pose)
    next_anchor = str(_get(next_item, "anchor") or _get(next_item, "start_anchor") or "") \
        if next_item is not None else ""
    next_pose = _pose_of(next_item) if next_item is not None else {}
    if next_pose.get("hands") and not hands_sourced(next_pose, next_anchor):
        next_pose = {key: value for key, value in next_pose.items() if key != "hands"}
    need = next_need(next_pose) if next_item is not None else []
    issues: list[dict] = []
    if unsourced:
        issues.append({
            "code": "POSE_FACT_UNSOURCED",
            "severity": "warn",
            "detail": (
                "判据给了手部事实，但本帧正文没有任何手/指/掌/撑/抓的字眼 ⇒ 无出处，"
                "已从自由度判定里剔除（并会在图片层写出错误方向，需校准判据）"
            ),
        })

    if "hand" not in free and "hand" in need:
        issues.append({
            "code": "HAND_OCCUPIED",
            "severity": "blocker",
            "detail": (
                "本帧双手在承重（撑地/撑床）或被固定，而下一拍要空出手来做动作 ⇒ "
                "下一拍必须先收手，动作承接会断。应改选锚点或换构图，不能靠提示词修。"
            ),
        })
    advice = _framing_advice(info)
    framing = str(_get(item, "framing") or "")
    if framing and info >= 6 and _NEAR_FRAMING_RE.search(framing):
        issues.append({
            "code": "FRAMING_TOO_TIGHT",
            "severity": "warn",
            "detail": f"信息量 {info}（建议{advice}）但景别是「{framing}」⇒ 画面装不下",
        })
    if framing and info <= 2 and _WIDE_FRAMING_RE.search(framing):
        issues.append({
            "code": "FRAMING_TOO_WIDE",
            "severity": "warn",
            "detail": f"信息量 {info}（建议{advice}）但景别是「{framing}」⇒ 主体会很小",
        })
    shot_type = str(_get(item, "shot_type") or "")
    prev_pose = _pose_of(prev_item) if prev_item is not None else {}
    same_scene = (
        prev_item is not None
        and str(_get(item, "scene_key") or "") == str(_get(prev_item, "scene_key") or "")
    )
    # 只有**两端都有姿势事实**时才判「这次硬切有没有注意力跳变」：缺一端就等于缺判据，
    # 此时报出来全是噪音（真机：13 槽里 7 个无 pose_facts，会刷 5 条误报）。
    if (shot_type == "cut" and same_scene and pose and prev_pose
            and not _attention_changed(
                str(_get(prev_item, "anchor") or _get(prev_item, "start_anchor") or ""), anchor,
                prev_pose, pose,
            )):
        issues.append({
            "code": "CUT_WITHOUT_ATTENTION_JUMP",
            "severity": "info",
            "detail": "同场景硬切但接触点/姿势/朝向都没变 ⇒ 应连续运镜，不该切",
        })
    # 场景首镜该是建立镜；但**环境空镜**本身就是建立镜（判据常把它标成 cut），豁免。
    if (scene_first and purpose != "establish"
            and not _WIDE_FRAMING_RE.search(framing) and "空镜" not in framing):
        issues.append({
            "code": "MISSING_ESTABLISH",
            "severity": "warn",
            "detail": "场景首镜不是建立镜 ⇒ 观众不知道空间在哪，后续机位失去参照",
        })
    # 环境空镜没有人物 ⇒ 不要求 pose_facts（真机校准：镜 0 是纯环境，报它是噪音）。
    if not pose and _has_human_subject(anchor, item):
        issues.append({
            "code": "NO_POSE_FACTS",
            "severity": "info",
            "detail": "该镜没有 pose_facts ⇒ 承重/朝向/手位无法机械核对（依赖模型自觉）",
        })
    return {
        "index": _get(item, "shot_index"),
        "scene_key": str(_get(item, "scene_key") or ""),
        "purpose": purpose,
        "info": info,
        "framing_advice": advice,
        "free_dof": free,
        "next_need": need,
        "issues": issues,
    }


def audit_plan(items: Sequence[object]) -> dict:
    """整份分镜体检。返回 `{shots, scenes, summary}`；空输入 ⇒ 空结果（零回归）。

    `Sequence`（协变）而不是 `list[object]`：`audit_plan_items` 传的是 `list[dict]`，
    `list` 不变型会让 mypy 报 arg-type（第 163 刀顺手修）。
    """
    reports: list[dict] = []
    scenes: dict[str, dict] = {}
    prev_item: object | None = None
    for index, item in enumerate(items or []):
        scene_key = str(_get(item, "scene_key") or "")
        bucket = scenes.setdefault(
            scene_key, {"scene_key": scene_key, "shots": [], "has_establish": False})
        next_item = items[index + 1] if index + 1 < len(items) else None
        report = audit_shot(
            item,
            prev_item=prev_item,
            next_item=next_item,
            scene_first=not bucket["shots"],
        )
        bucket["shots"].append(report["index"])
        if report["purpose"] == "establish":
            bucket["has_establish"] = True
        reports.append(report)
        prev_item = item
    codes: dict[str, int] = {}
    for report in reports:
        for issue in report["issues"]:
            codes[issue["code"]] = codes.get(issue["code"], 0) + 1
    return {
        "shots": reports,
        "scenes": list(scenes.values()),
        "summary": {
            "shots": len(reports),
            "scenes": len(scenes),
            "blockers": sum(1 for r in reports for i in r["issues"]
                            if i["severity"] == "blocker"),
            "warns": sum(1 for r in reports for i in r["issues"]
                         if i["severity"] == "warn"),
            "codes": codes,
        },
    }


def audit_plan_items(plan: object, anchors: list | None = None) -> dict:
    """对 `ShotPlan` 做体检（薄封装，供离线审阅脚本/诊断用）。

    `ShotPlanItem` 上没有 `pose_facts`（它是**锚点**的字段，第 149 刀起的判据产物）
    ⇒ 传 `anchors`（与 `plan.items` 同序）时把姿势事实补进视图；不传 ⇒ 只报
    `NO_POSE_FACTS`（明确说明"无法机械核对"，不猜）。
    """
    views: list[dict] = []
    for index, item in enumerate(getattr(plan, "items", []) or []):
        view = {
            "shot_index": getattr(item, "shot_index", index),
            "scene_key": getattr(item, "scene_key", ""),
            "shot_type": getattr(item, "shot_type", ""),
            "start_anchor": getattr(item, "start_anchor", ""),
            "framing": getattr(item, "framing", ""),
        }
        anchor = anchors[index] if anchors and index < len(anchors) else {}
        if isinstance(anchor, Mapping) and anchor.get("pose_facts"):
            view["pose_facts"] = anchor["pose_facts"]
        views.append(view)
    return audit_plan(views)
