"""T179：video_action 字段（给视频模型的执行指令）回归。

四条硬锁（任务书 §5.1）：
① `video_action` 缺失/空 ⇒ 视频时间分镜与今天**逐字节一致**（降级锁）；
② `video_action` 有值 ⇒ 该拍只用它，`description` 不进该段（⛔ 不拼两份）；
③ 图片链完全不动（image_beat / 选拍 / 拍注对 video_action 无感）；
④ trace 三个观测量（present / fallback / suspect）落盘，suspect 只按结构特征判
   （⛔ 不维护文学词表）。
"""

from __future__ import annotations

from app.services import agency_scene_comfy as asc
from app.services import scene_illustration, shot_plan, video_prompt


def _beats(**beat_overrides) -> list[dict]:
    """两拍基线（无 video_action；与历史测试形态一致）。"""
    return [
        {
            "duration_s": 3, "cut": False, "framing": "中景",
            "camera_position": "案侧·平视", "camera_motion": "固定",
            "subject_motion": "她抬手握住杯柄",
            "description": "木案上的茶还冒着热气，她坐在案前，晨光落在杯沿。",
            "sound_cue": "",
            **beat_overrides,
        },
        {
            "duration_s": 3, "cut": True, "framing": "特写",
            "camera_position": "案上方·俯视", "camera_motion": "缓慢推近",
            "subject_motion": "杯沿升起一线白汽",
            "description": "硬切到杯口特写，白汽散进光里，案面木纹在景深外虚化。",
            "sound_cue": "",
            **beat_overrides,
        },
    ]


def _spec(beats: list[dict]) -> dict:
    return {
        "narrative": "她坐下喝茶。",
        "actors": ["示例角色甲"],
        "rating": "sfw",
        "shot_duration_s": 6,
        "shot_video_beats": beats,
    }


def _segments(beats: list[dict]) -> str:
    return video_prompt._shot_beats_segments(_spec(beats))


# ── ① 降级锁 ──────────────────────────────────────────────────────────────────

def test_t179_缺失与空video_action的段逐字节一致():
    assert _segments(_beats()) == _segments(_beats(video_action=""))


def test_t179_降级时段内容仍是description():
    segments = _segments(_beats())
    assert "木案上的茶还冒着热气" in segments
    assert "硬切到杯口特写" in segments


# ── ② 有值路径 ────────────────────────────────────────────────────────────────

def test_t179_有值时段只用video_action不含description():
    beats = _beats(video_action="示例角色甲的右手握住杯柄，向上提起，杯底离开案面。")
    segments = _segments(beats)
    assert "示例角色甲的右手握住杯柄" in segments
    assert "木案上的茶还冒着热气" not in segments
    assert "硬切到杯口特写" not in segments


def test_t179_混合拍逐拍决定来源():
    beats = _beats()
    beats[0]["video_action"] = "她抬手握住杯柄，向上提起，杯底离开案面。"
    segments = _segments(beats)
    assert "她抬手握住杯柄" in segments
    assert "木案上的茶还冒着热气" not in segments      # 第 0 拍吃 video_action
    assert "硬切到杯口特写" in segments               # 第 1 拍回落 description


def test_t179_video_action走与description相同的槽位处理():
    """video_action 占 description 的槽：POV 归一 / 静默对白 / 起帧前缀剥离照常生效。"""
    beats = _beats(
        viewpoint="pov",
        video_action="示例角色甲伸手握住杯柄，向上提起，杯底离开案面。",
    )
    spec = _spec(beats)
    spec["narrator"] = "示例角色甲"
    spec["viewpoint"] = "first_person"
    segments = video_prompt._shot_beats_segments(spec)
    assert "示例角色甲伸手" not in segments          # 叙事者本名被换成「镜头角色」
    assert "镜头角色伸手握住杯柄" in segments


def test_t179_编译后的四段来自video_action():
    beats = _beats(video_action="纪含章的右手握住杯柄，向上提起，杯底离开案面。")
    req = video_prompt.build_video_request(
        mode="shot_cut", spec=_spec(beats),
        video_config={"base_url": "http://x", "model": "h3", "size": "2:3"},
        pending_frame=True,
    )
    prompt = req["submit"]["prompt"]
    # 角色名在模型载荷里照常匿名化（既有投影，与本字段无关）；动作指令本体必须来自
    # video_action，description 不得进 ④。
    assert "的右手握住杯柄，向上提起，杯底离开案面" in prompt
    assert "木案上的茶还冒着热气" not in prompt


# ── ③ 图片链不动 ──────────────────────────────────────────────────────────────

def test_t179_图片链选拍与拍注对video_action无感():
    anchor = "她抬手握住杯柄。"
    beats_plain = _beats()
    beats_with = _beats(video_action="她抬手握住杯柄，向上提起，杯底离开案面。")
    for beats in (beats_plain, beats_with):
        beats[0]["source"] = "她抬手握住杯柄"
    position_plain = shot_plan.image_position_for_anchor({
        "anchor": anchor, "shot_type": "cut", "image_timing": "start",
        "video_beats": beats_plain,
    })
    position_with = shot_plan.image_position_for_anchor({
        "anchor": anchor, "shot_type": "cut", "image_timing": "start",
        "video_beats": beats_with,
    })
    assert position_plain == position_with
    beat = shot_plan.image_beat(
        shot_plan.ShotPlanItem(
            shot_index=0, shot_type="cut", start_anchor=anchor, end_anchor="",
            transition_desc="", duration_s=6, video_mode="", image_key="",
            end_image_key="", image_timing="start", video_beats=beats_with,
        ),
    )
    assert beat is not None
    assert beat["description"] == "木案上的茶还冒着热气，她坐在案前，晨光落在杯沿。"
    assert shot_plan.image_beat_note(beat, 3) == shot_plan.image_beat_note(
        {**beat, "video_action": "随意改动不影响拍注"}, 3,
    )


# ── 归一化 / 合并 / fit 全链保留 ───────────────────────────────────────────────

def test_t179_归一化保留video_action():
    beats = scene_illustration._normalize_video_beats(
        [{"duration_s": 3, "description": "案前坐定",
          "video_action": "她抬手握住杯柄，向上提起。"}],
    )
    assert beats[0]["video_action"] == "她抬手握住杯柄，向上提起。"
    assert scene_illustration._normalize_video_beats([{"duration_s": 3}])[0]["video_action"] == ""


def test_t179_合并拍不丢video_action():
    beats = [{"duration_s": 2, "description": str(i), "video_action": f"动作{i}"}
             for i in range(5)]
    merged = scene_illustration.merge_beats_to_limit(beats, 4)
    assert sorted(
        part for beat in merged for part in beat["video_action"].split("；")
    ) == [f"动作{i}" for i in range(5)]


def test_t179_fit_video_beats保留video_action():
    fitted = shot_plan.fit_video_beats(
        [{"duration_s": 3, "description": "案前坐定",
          "video_action": "她抬手握住杯柄，向上提起。"}],
    )
    assert fitted[0]["video_action"] == "她抬手握住杯柄，向上提起。"


# ── 判据合同 ──────────────────────────────────────────────────────────────────

def test_t179_合同声明只约束本字段():
    contract = scene_illustration.ANCHOR_INTENT_CONTRACT
    assert "video_action" in contract
    assert "给视频生成模型的执行指令" in contract
    assert "不得使用比喻、借代或文学修辞" in contract
    # v7 教训的硬锁：新条款不得外溢到既有字段。
    assert "只约束本字段的取值" in contract
    assert "不受此条影响" in contract
    # JSON 模板与格式示例都要带该字段（模型才知道往哪写）。
    assert '"video_action": ""' in contract
    assert contract.count("video_action") >= 4


# ── ④ 观测量 ─────────────────────────────────────────────────────────────────

def test_t179_观测_覆盖与回退计数():
    beats = _beats()
    beats[0]["video_action"] = "她抬手握住杯柄，向上提起，杯底离开案面。"
    report = video_prompt.video_action_beat_report(beats)
    assert report["total"] == 2
    assert report["present"] == 1
    assert report["fallback"] == 1
    assert report["beats"][0]["source"] == "video_action"
    assert report["beats"][1]["source"] == "description"


def test_t179_观测_短指令不算suspect():
    beats = _beats(video_action="她抬手握住杯柄，向上提起，杯底离开案面。")
    report = video_prompt.video_action_beat_report(beats)
    assert report["suspect"] == 0


def test_t179_观测_超长文本计suspect():
    beats = _beats()
    beats[0]["video_action"] = "她" * video_prompt._VIDEO_ACTION_SUSPECT_MAX_LEN + "抬手。"
    report = video_prompt.video_action_beat_report(beats)
    assert report["present"] == 1
    assert report["suspect"] == 1


def test_t179_观测_多分号长句计suspect():
    beats = _beats()
    beats[0]["video_action"] = "她抬手；握住杯柄；向上提起；杯底离开案面。"
    report = video_prompt.video_action_beat_report(beats)
    assert report["suspect"] == 1


def test_t179_观测_与description高度重合计suspect():
    beats = _beats()
    beats[0]["video_action"] = beats[0]["description"]
    assert video_prompt.video_action_beat_report(beats)["suspect"] == 1


def test_t179_观测_回退拍不按相似度计suspect():
    """回退拍本身就是 description（恒等比对无意义）；只有短片数的干净回退不算 suspect。"""
    beats = _beats()
    report = video_prompt.video_action_beat_report(beats)
    assert report["fallback"] == 2
    assert report["suspect"] == 0


# ── 生产接线：trace 落盘 ──────────────────────────────────────────────────────

def _wired_shot_request(monkeypatch, anchors: list[dict], emitted: list) -> list[dict]:
    text = "\n\n".join(str(anchor["anchor"]).rstrip("。") + "。" for anchor in anchors)
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t179",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 8,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {"requested_anchor": anchor, "request_prompt": f"img-{anchor}",
                "request_actors": [], "motion": 1, "plan_retargeted": False}

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {"narrative": target["requested_anchor"], "actors": [], "rating": "sfw",
                "aspect_ratio": "2:3", "composition": "中景"}

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {
            "prompt": f"img-{target['requested_anchor']}",
            "motion": motion, "actors": [], "anchor": target["requested_anchor"],
            "scene_spec": scene_spec,
            "video_config": {"base_url": "http://x", "model": "h3", "size": "2:3", "proxy": ""},
        }

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _ctx, _plan, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)

    def emit(_ctx, event, **kwargs):
        emitted.append((event, kwargs))

    monkeypatch.setattr(asc.run_trace, "emit", emit)
    return asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )


def test_t179_生产每镜落盘三观测量(monkeypatch):
    emitted: list = []
    anchor = {
        "anchor": "她抬手握住杯柄。", "shot_type": "cut", "original_index": 0,
        "score": 10,
        "video_beats": _beats(video_action="她抬手握住杯柄，向上提起，杯底离开案面。"),
    }
    requests = _wired_shot_request(monkeypatch, [anchor], emitted)
    assert len(requests) == 1
    events = [data for event, data in emitted if event == "illustration.video_action"]
    assert len(events) == 1
    report = events[0]
    assert report["shot_index"] == 0
    assert report["total"] == 2
    assert report["present"] == 2
    assert report["fallback"] == 0
    assert report["suspect"] == 0
    assert [beat["source"] for beat in report["beats"]] == ["video_action", "video_action"]


def test_t179_生产无video_action时fallback计数(monkeypatch):
    emitted: list = []
    anchor = {
        "anchor": "她抬手握住杯柄。", "shot_type": "cut", "original_index": 0,
        "score": 10, "video_beats": _beats(),
    }
    _wired_shot_request(monkeypatch, [anchor], emitted)
    events = [data for event, data in emitted if event == "illustration.video_action"]
    assert events[0]["present"] == 0
    assert events[0]["fallback"] == 2
    # 无 video_action ⇒ 全部回退 ⇒ 与今天逐字节同一段（降级在编译层，这里只对账）。
    assert events[0]["total"] == 2
