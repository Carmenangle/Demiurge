"""shot_audit：场景切分增强（L1）＋ 分镜合格性体检（L2）的回归锁（2026-11-23）。

用户定案（原话）：「首先分场景，因为不同场景的分镜注定不一样，然后分同场景下的不同分镜，
可以从一张图片能呈现的信息量足不足以引导后续的动画内容等思路判断」。

两条真机缺陷对应两组锁：
1. 审阅稿「场景锚点从槽 2 开始卡死，全是同一处场景」——`_scene_shift_between` 只认显式
   转场词，主体走出空间（「停在铁门外面」）判不出来；且场景锚里混进了 `<content>` 标记。
2. 分镜「本帧双手撑地、下一拍要用手」——不是提示词能修的，是**分镜选错**：
   `free_dof` 里没有手，`next_need` 要手 ⇒ 动作承接必然断裂。
"""
from __future__ import annotations

from app.services import shot_audit, shot_plan

# ── L1：隐含换场判据 ───────────────────────────────────────────────────────

def test_隐含换场只看位移加新位置():
    cases = [
        ("被她自己的膝盖压住一截。", False),
        ("门外传来蛮啾的吱吱声，然后是脚步声。", False),   # 人在门内，同一场
        ("她扶着长椅的靠背站起来。", False),
        ("他被推到门口，停在铁门外面，喘得厉害。", True),
        ("她跨出仓库，走到门外。", True),
    ]
    for anchor, expected in cases:
        assert shot_plan._space_exit_cue(anchor) is expected, anchor


def test_走入另一个空间时切场景():
    first = "她跪在地上，双手撑住地板。"
    second = "他被推到门口，停在铁门外面，喘得厉害。"
    items = [
        {"anchor": first, "anchor_offset": 0, "shot_type": "cut", "locale": ""},
        {"anchor": second, "anchor_offset": len(first), "shot_type": "cut", "locale": ""},
    ]

    shot_plan.assign_scene_anchors(items, first + second)

    assert items[0]["scene_key"] != items[1]["scene_key"]


def test_同一空间内的推进不切场景():
    first = "她跪在地上，双手撑住地板。"
    second = "她把额头抵在木板上，声音陡然拔高。"
    items = [
        {"anchor": first, "anchor_offset": 0, "shot_type": "cut", "locale": ""},
        {"anchor": second, "anchor_offset": len(first), "shot_type": "cut", "locale": ""},
    ]

    shot_plan.assign_scene_anchors(items, first + second)

    assert items[0]["scene_key"] == items[1]["scene_key"]
    # 同场景共用同一个空间锚点，但不得带 roleplay 的结构标记（<content>）
    assert "<content>" not in str(items[1]["scene_anchor"])


# ── L1：<content> 标记清洗 ─────────────────────────────────────────────────

def test_场景锚剥掉结构标记():
    assert shot_plan._strip_markup(
        "<content> 仓库的窗子被旧帆布蒙了一半。</content>"
    ).strip() == "仓库的窗子被旧帆布蒙了一半。"


# ── L2：自由度 ─────────────────────────────────────────────────────────────

def _pose(**kwargs):
    return shot_audit.pose_facts.normalize(kwargs)


def test_撑地的手不自由_撕丝袜的手自由():
    support_pose = _pose(
        support="knees", facing="away_from_viewer",
        hands=[{"owner": "subject", "relation": "on_floor", "action": "supporting"}])
    tear_pose = _pose(
        support="knees", facing="away_from_viewer",
        hands=[{"owner": "subject", "relation": "behind_body",
                "target": "own_stockings", "action": "tearing"}])

    assert "hand" not in shot_audit.free_dof(support_pose)
    assert "position" not in shot_audit.free_dof(support_pose)   # 承重已定
    assert "hand" in shot_audit.free_dof(tear_pose)
    assert shot_audit.next_need(tear_pose) == ["hand"]


def test_手撑地而下一拍要用手_判阻断():
    """真机「跪趴翘臀 + 双手撕丝袜」：本帧手被占 ⇒ 下一拍必然先收手。"""
    items = [
        {"shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她跪在地上，双手撑住地板，臀抬起", "framing": "中景",
         "pose_facts": {"support": "knees", "facing": "away_from_viewer",
                        "hands": [{"owner": "subject", "relation": "on_floor",
                                   "action": "supporting"}]}},
        {"shot_index": 1, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她的双手伸到身后，撕开丝袜", "framing": "特写",
         "pose_facts": {"support": "knees", "facing": "away_from_viewer",
                        "hands": [{"owner": "subject", "relation": "behind_body",
                                   "target": "own_stockings", "action": "tearing"}]}},
    ]

    report = shot_audit.audit_plan(items)

    codes = [issue["code"] for issue in report["shots"][0]["issues"]]
    assert "HAND_OCCUPIED" in codes
    assert report["summary"]["blockers"] == 1


def test_手自由时下一拍要用手不报阻断():
    items = [
        {"shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她的双手撑在臀侧，膝跪着",
         "pose_facts": {"support": "knees",
                        "hands": [{"owner": "subject", "relation": "at_side",
                                   "action": "touching"}]}},
        {"shot_index": 1, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她的双手伸到身后，撕开丝袜",
         "pose_facts": {"support": "knees",
                        "hands": [{"owner": "subject", "relation": "behind_body",
                                   "target": "own_stockings", "action": "tearing"}]}},
    ]

    report = shot_audit.audit_plan(items)

    assert "HAND_OCCUPIED" not in [i["code"] for i in report["shots"][0]["issues"]]


# ── L2：目的 / 信息量 / 景别 ───────────────────────────────────────────────

def test_镜目的四态():
    assert shot_audit._purpose({"shot_type": "establish"}, "仓库的窗子") == "establish"
    assert shot_audit._purpose({"shot_type": "cut"}, "她抬眼看见门口站着人") == "reveal"
    assert shot_audit._purpose({"shot_type": "cut"}, "她喘得厉害，脸通红") == "react"
    assert shot_audit._purpose({"shot_type": "cut"}, "她扶着靠背站起来") == "advance"


def test_信息量决定景别建议():
    thin = "她的手指停在唇边"
    rich = "两人在仓库的长椅与神坛之间，她跪着，他贴着背，婚纱堆在地板上，手里抓着丝袜"

    thin_info = shot_audit._info_score(thin)
    rich_info = shot_audit._info_score(rich)

    assert thin_info < rich_info
    assert shot_audit._framing_advice(thin_info) == "特写/近景"
    assert shot_audit._framing_advice(rich_info) == "全景/远景"


def test_景别与信息量不匹配要报():
    items = [{
        "shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
        "start_anchor": "两人在仓库的长椅与神坛之间，她跪着，他贴着背，婚纱堆在地板上",
        "framing": "特写",
        "pose_facts": {"support": "knees"},
    }]

    codes = [i["code"] for i in shot_audit.audit_plan(items)["shots"][0]["issues"]]

    assert "FRAMING_TOO_TIGHT" in codes


# ── L2：硬切是否合理 / 建立镜 ─────────────────────────────────────────────

def test_注意力没变却硬切要报():
    items = [
        {"shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她跪在木地板上，臀抬起", "framing": "中景",
         "pose_facts": {"support": "knees"}},
        {"shot_index": 1, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她仍然跪在木地板上，臀抬起", "framing": "中景",
         "pose_facts": {"support": "knees"}},
    ]

    codes = [i["code"] for i in shot_audit.audit_plan(items)["shots"][1]["issues"]]

    assert "CUT_WITHOUT_ATTENTION_JUMP" in codes


def test_注意力跳变时硬切不报():
    items = [
        {"shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她跪着，双手撑住地板", "framing": "中景",
         "pose_facts": {"support": "knees"}},
        {"shot_index": 1, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她的双手伸到身后，撕开丝袜", "framing": "特写",
         "pose_facts": {"support": "knees"}},
    ]

    codes = [i["code"] for i in shot_audit.audit_plan(items)["shots"][1]["issues"]]

    assert "CUT_WITHOUT_ATTENTION_JUMP" not in codes


def test_场景首镜不是建立镜要报():
    items = [{
        "shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
        "start_anchor": "她跪在木地板上", "framing": "中景",
        "pose_facts": {"support": "knees"},
    }]

    codes = [i["code"] for i in shot_audit.audit_plan(items)["shots"][0]["issues"]]

    assert "MISSING_ESTABLISH" in codes


# ── 零回归 ─────────────────────────────────────────────────────────────────

def test_空分镜返回空结果():
    report = shot_audit.audit_plan([])

    assert report["summary"]["shots"] == 0
    assert report["shots"] == []


# ── 用户纠偏（2026-11-23 真机 #07/#08）：抓床单不是「手被占用」 ─────────────

def test_抓床单是手在动作不是被占用():
    """用户原话：「手指抓进床单里……翘起屁股背身向镜头，没有任何的问题」。

    抓床单/抓衣角是**手在动作**；只有承重（撑地/撑床）或被外力固定才算占用。
    """
    pose = _pose(support="knees", facing="away_from_viewer",
                 hands=[{"owner": "subject", "relation": "in_front",
                         "action": "gripping"}])

    assert "hand" in shot_audit.free_dof(pose)


def test_只有撕和伸出才算下一拍需要手():
    """`gripping`/`touching` 是持续接触、单手可做 ⇒ 不算「需要空出手」。"""
    grip = _pose(hands=[{"owner": "subject", "action": "gripping"}])
    touch = _pose(hands=[{"owner": "subject", "action": "touching"}])
    tear = _pose(hands=[{"owner": "subject", "action": "tearing"}])
    reach = _pose(hands=[{"owner": "subject", "action": "reaching"}])

    assert shot_audit.next_need(grip) == []
    assert shot_audit.next_need(touch) == []
    assert shot_audit.next_need(tear) == ["hand"]
    assert shot_audit.next_need(reach) == ["hand"]


def test_正文没提手时判据给的手部事实不算数():
    """真机 #07：原文「双膝跪地、上身趴下、脸贴床单、屁股翘高」一个字没提手，
    判据却输出 `hands=[in_front, supporting]` ⇒ 必须剔除并报 POSE_FACT_UNSOURCED，
    **不能拿这个幻觉去判 HAND_OCCUPIED**。"""
    items = [
        {"shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她转过去，双膝跪地，上身趴下去，脸贴在床单上，屁股翘得高高的",
         "framing": "中景",
         "pose_facts": {"support": "knees", "facing": "away_from_viewer",
                        "hands": [{"owner": "subject", "relation": "in_front",
                                   "action": "supporting"}]}},
        {"shot_index": 1, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她的手指抓进床单里，背塌下去",
         "framing": "中景",
         "pose_facts": {"support": "knees",
                        "hands": [{"owner": "subject", "relation": "in_front",
                                   "action": "gripping"}]}},
    ]

    report = shot_audit.audit_plan(items)
    first = report["shots"][0]

    assert "HAND_OCCUPIED" not in [i["code"] for i in first["issues"]]
    assert "POSE_FACT_UNSOURCED" in [i["code"] for i in first["issues"]]
    # 无出处的手被剔除后，手回到自由集
    assert "hand" in first["free_dof"]
    assert report["summary"]["blockers"] == 0


def test_真有手的帧仍能判阻断():
    """反向锁：正文写了「双手撑住地板」⇒ 有出处 ⇒ 该报还得报。"""
    items = [
        {"shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她跪在地上，双手撑住地板，臀抬起", "framing": "中景",
         "pose_facts": {"support": "knees",
                        "hands": [{"owner": "subject", "relation": "on_floor",
                                   "action": "supporting"}]}},
        {"shot_index": 1, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她的双手伸到身后，撕开丝袜", "framing": "特写",
         "pose_facts": {"support": "knees",
                        "hands": [{"owner": "subject", "relation": "behind_body",
                                   "target": "own_stockings", "action": "tearing"}]}},
    ]

    codes = [i["code"] for i in shot_audit.audit_plan(items)["shots"][0]["issues"]]

    assert "HAND_OCCUPIED" in codes
    assert "POSE_FACT_UNSOURCED" not in codes


def test_ShotPlan薄封装能从锚点补姿势事实():
    """`ShotPlanItem` 没有 pose_facts（它是锚点字段）⇒ 由 `anchors` 同序补进视图。"""
    class _Item:
        def __init__(self, index, scene_key, shot_type, anchor, framing):
            self.shot_index = index
            self.scene_key = scene_key
            self.shot_type = shot_type
            self.start_anchor = anchor
            self.framing = framing

    class _Plan:
        items = [
            _Item(0, "scene-0", "cut", "她跪着，双手撑住地板", "中景"),
            _Item(1, "scene-0", "cut", "她的双手伸到身后，撕开丝袜", "特写"),
        ]

    anchors = [
        {"pose_facts": {"support": "knees",
                        "hands": [{"owner": "subject", "relation": "on_floor",
                                   "action": "supporting"}]}},
        {"pose_facts": {"support": "knees",
                        "hands": [{"owner": "subject", "relation": "behind_body",
                                   "target": "own_stockings", "action": "tearing"}]}},
    ]

    report = shot_audit.audit_plan_items(_Plan(), anchors)

    assert report["summary"]["blockers"] == 1
    assert "HAND_OCCUPIED" in [i["code"] for i in report["shots"][0]["issues"]]


def test_薄封装不传锚点时明确报无法核对():
    class _Item:
        shot_index = 0
        scene_key = "scene-0"
        shot_type = "establish"
        start_anchor = "她跪在木地板上，臀抬起"
        framing = "中景"

    class _Plan:
        items = [_Item()]

    codes = [i["code"] for i in shot_audit.audit_plan_items(_Plan())["shots"][0]["issues"]]

    assert "NO_POSE_FACTS" in codes


def test_环境空镜不要求姿势事实():
    """真机校准：镜 0 是纯环境空镜（无人物）⇒ 报 NO_POSE_FACTS 是噪音。"""
    items = [{
        "shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
        "start_anchor": "仓库的窗子被旧帆布蒙了一半，光斜斜铺在长椅拼成的神坛上",
        "framing": "远景，环境空镜",
    }]

    shot = shot_audit.audit_plan(items)["shots"][0]
    codes = [i["code"] for i in shot["issues"]]

    assert "NO_POSE_FACTS" not in codes
    # 环境空镜自带建立属性 ⇒ 也不算「缺建立镜」
    assert "MISSING_ESTABLISH" not in codes


def test_姿势或朝向变化也算注意力跳变():
    """真机校准：`婚纱堆在腰上` → `她喘了一口气` 接触词都不含，但躺→躺、部位换了。"""
    items = [
        {"shot_index": 0, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "婚纱堆在腰上，双腿被架到扶手上", "framing": "全身",
         "pose_facts": {"support": "lying", "facing": "toward_viewer"}},
        {"shot_index": 1, "scene_key": "scene-0", "shot_type": "cut",
         "start_anchor": "她喘了一口气，眼睛半阖着", "framing": "特写",
         "pose_facts": {"support": "lying", "facing": "away_from_viewer"}},
    ]

    codes = [i["code"] for i in shot_audit.audit_plan(items)["shots"][1]["issues"]]

    assert "CUT_WITHOUT_ATTENTION_JUMP" not in codes


# ── T3：体检接进生产构建（第 159 刀）────────────────────────────────────────
# 过去 `shot_audit` 只在审阅页跑 ⇒ 真实构建时 `HAND_OCCUPIED` 没人知道。
# 只合并 **blocker**（warn/info 留审阅页，避免告警被噪音淹没）；配对按位置，
# 数量不一致时宁可跳过也不许错配（给错帧报阻断比不报更糟）。

def _plan_view(items: list[dict]):
    from types import SimpleNamespace

    return SimpleNamespace(items=[SimpleNamespace(**item) for item in items])


def test_体检blocker并进plan预警文案():
    from app.services import agency_scene_comfy as asc

    plan = _plan_view([
        {"shot_index": 0, "scene_key": "s0", "shot_type": "cut",
         "start_anchor": "她把双手撑在床面上。", "framing": "中景"},
        {"shot_index": 1, "scene_key": "s0", "shot_type": "cut",
         "start_anchor": "她抬手把丝袜撕开。", "framing": "中景"},
    ])
    anchors = [
        {"anchor": "她把双手撑在床面上。",
         "pose_facts": {"support": "knees", "facing": "away_from_viewer",
                        "hands": [{"relation": "on_floor", "target": "floor",
                                   "action": "supporting"}]}},
        {"anchor": "她抬手把丝袜撕开。",
         "pose_facts": {"hands": [{"relation": "behind_body",
                                   "target": "own_stockings",
                                   "action": "tearing"}]}},
    ]

    warnings = asc._shot_audit_warnings(plan, anchors)

    assert len(warnings) == 1
    assert warnings[0].startswith("第 0 镜体检 blocker")
    assert "HAND_OCCUPIED" in warnings[0]


def test_体检数量不一致时跳过而不错配():
    from app.services import agency_scene_comfy as asc

    plan = _plan_view([
        {"shot_index": 0, "scene_key": "s0", "shot_type": "cut",
         "start_anchor": "她把双手撑在床面上。", "framing": "中景"},
    ])
    anchors = [
        {"anchor": "她把双手撑在床面上。",
         "pose_facts": {"hands": [{"relation": "on_floor", "action": "supporting"}]}},
        {"anchor": "她抬手把丝袜撕开。",
         "pose_facts": {"hands": [{"action": "tearing"}]}},
    ]

    warnings = asc._shot_audit_warnings(plan, anchors)

    assert len(warnings) == 1
    assert "跳过" in warnings[0]
    assert "HAND_OCCUPIED" not in warnings[0]


def test_体检只合并blocker不合并warn与info():
    from app.services import agency_scene_comfy as asc

    # 环境空镜：无人物 ⇒ 连 NO_POSE_FACTS（info）都不该有；更不该进 warnings。
    env = _plan_view([{"shot_index": 0, "scene_key": "s0", "shot_type": "establish",
                       "start_anchor": "仓库的木门被拆掉了一半。", "framing": "远景，环境空镜"}])
    assert asc._shot_audit_warnings(env, [{"anchor": "仓库的木门被拆掉了一半。"}]) == []

    # 纯 warn（信息量不足却给远景）也不合并。
    tight = _plan_view([{"shot_index": 0, "scene_key": "s0", "shot_type": "cut",
                         "start_anchor": "她跪着。", "framing": "远景"}])
    assert asc._shot_audit_warnings(
        tight, [{"anchor": "她跪着。", "pose_facts": {"support": "knees"}}]) == []
