"""全局模式分镜序列后端接线（build_shot_requests）测试。"""

from pathlib import Path

import pytest
from PIL import Image

from app.services import agency_scene_comfy as asc
from app.services import image_prompt_profiles as profiles_mod

TEXT = "她站在门口。\n\n她走到沙发前坐下。\n\n她把茶杯放在桌上。"


def _anchor(anchor: str, shot_type: str = "cut", desc: str = "", original: int = 0):
    return {
        "anchor": anchor, "shot_type": shot_type, "transition_desc": desc,
        "original_index": original, "score": 10,
    }


def test_build_shot_requests_compiles_cut_and_move(monkeypatch):
    text = "她站在门口。\n\n她走到沙发前坐下。她放下手里的伞。\n\n她把茶杯放在桌上。"
    anchors = [
        _anchor("她站在门口。", "cut", original=0),
        _anchor("她走到沙发前坐下。", "move", "镜头从门口推进到沙发，跟随她坐下", original=1),
        _anchor("她把茶杯放在桌上。", "cut", original=2),
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        # 合并规则（第 131c）默认在生产开启；这里的接线锁只测「逐镜」语义 ⇒ 显式关闭。
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 12,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": [], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {"narrative": target["requested_anchor"], "actors": [], "rating": "sfw",
                "aspect_ratio": "2:3", "composition": "中景"}

    def fake_profile(_ctx, _plan, scene_spec, _retargeted):
        return dict(scene_spec)

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {
            "prompt": f"img-{target['requested_anchor']}",
            "motion": motion, "actors": [], "anchor": target["requested_anchor"],
            "scene_spec": scene_spec,
            "video_config": {"base_url": "http://x", "model": "h3", "size": "2:3", "proxy": ""},
        }

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", fake_profile)
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    requests = asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )

    assert len(requests) == 3
    assert [r["shot_index"] for r in requests] == [0, 1, 2]
    assert all(r["shot_total"] == 3 for r in requests)
    assert all(r["shot_sequence_id"].startswith("shotseq-r1") for r in requests)
    assert requests[0]["shot_type"] == "cut"
    assert requests[0]["video_request"]["mode"] == "shot_cut"
    # 第 131 刀零回归：锚点没有 beats ⇒ 不产该拍景别（构图仍走冒烟 spec 的原值）。
    assert requests[0]["shot_image_beat_framing"] == ""
    assert requests[1]["shot_type"] == "move"
    assert requests[1]["video_request"]["mode"] == "shot_move_single"
    assert "transition_video_request" not in requests[1]
    assert "incoming_shot_index" not in requests[2]
    assert requests[2]["video_request"]["mode"] == "shot_cut"
    assert sum(r["shot_duration_s"] for r in requests) == 12
    # 运镜路径只写一次（① 元信息）；④ 每拍演两锚点之间的正文，绝不重复路径。
    move_prompt = requests[1]["video_request"]["submit"]["prompt"]
    assert move_prompt.count("镜头从门口推进到沙发，跟随她坐下") == 1
    assert "她走到沙发前坐下" in move_prompt
    assert "她放下手里的伞" in move_prompt


def test_第146刀_分镜承接上一拍体位(monkeypatch):
    """分镜第二镜的落点块必须带上一镜已解析的体位；首镜/环境镜不带（零回归）。"""
    anchors = [
        {**_anchor("她撑着长椅跪回地上，膝盖磕在木板上。", "cut", original=0),
         "subject_motion": "起帧对齐图片1：从长椅滑跪落地→双膝磕在木板上→上身伏低，臀朝门方向抬起"},
        {**_anchor("她把额头抵在木板上，声音陡然拔高。", "cut", original=1),
         "subject_motion": "额头抵地→嘴唇开合"},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t146",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 9,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": [], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {
            "narrative": target["requested_anchor"],
            "protected_narrative": target["requested_anchor"],
            "actors": [], "rating": "sfw", "aspect_ratio": "2:3", "composition": "中景",
        }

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
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    # 第 167 刀（C）：锚点必须能在正文定位，否则丢槽；本用例锁「承接上一拍」，
    # 正文用锚点原文，避免命中「幻觉锚点」丢槽分支。
    story = "她撑着长椅跪回地上，膝盖磕在木板上。\n\n她把额头抵在木板上，声音陡然拔高。"
    requests = asc.build_shot_requests(
        ctx, "r1", None, story, {"visible_story": story},
        pool, primary_motion=1, user_text="",
    )

    assert len(requests) == 2
    first = requests[0]["scene_spec"]["narrative"]
    second = requests[1]["scene_spec"]["narrative"]
    assert "【承接上一拍】" not in first
    assert "【承接上一拍】" in second
    assert "双膝磕在木板上" in second
    assert "起帧对齐图片1" not in second, "承接里的模板前缀必须剥掉"
    # protected_narrative 是模型可见叙事，承接条款必须同源
    assert "【承接上一拍】" in requests[1]["scene_spec"]["protected_narrative"]


def test_第146刀_分镜下传叙事者眼位与姿势合同(monkeypatch):
    """图片编译必须拿到该拍的 camera_position；趴/跪+臀呈现 ⇒ 落点块带手部姿势合同。"""
    anchors = [
        {**_anchor("她跪趴在地上，臀肉翘起来。", "cut", original=0),
         "subject_motion": "双膝落地→上身伏低→臀肉翘起来",
         "video_beats": [{
             "duration_s": 5, "cut": False, "framing": "中景",
             "camera_position": "叙事者视线·俯视，位于她身后半步",
             "camera_motion": "固定机位",
             "subject_motion": "双膝落地→上身伏低→臀肉翘起来",
             "description": "她跪趴在地上，臀肉翘起来。", "viewpoint": "pov",
         }]},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t146b",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 5,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": [], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {
            "narrative": target["requested_anchor"],
            "protected_narrative": target["requested_anchor"],
            "actors": [], "rating": "sfw", "aspect_ratio": "2:3", "composition": "中景",
        }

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
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    requests = asc.build_shot_requests(
        ctx, "r1", None, "她跪趴在地上，臀肉翘起来。",
        {"visible_story": "她跪趴在地上，臀肉翘起来。", "image_rating": "nsfw"}, pool,
        primary_motion=1, user_text="",
    )
    assert len(requests) == 1
    spec = requests[0]["scene_spec"]
    assert spec["camera_position"] == "叙事者视线·俯视，位于她身后半步"
    assert "【姿势可用性】" in spec["narrative"]
    assert "双手放在臀部上" in spec["narrative"]


def test_build_shot_requests_compiles_establish_without_actors(monkeypatch, tmp_path):
    base_image = tmp_path / "frederick.png"
    base_image.write_bytes(b"fixture")
    anchors = [
        {
            "anchor": "几只蛮啾踩在梯子上往横梁挂花。", "shot_type": "establish",
            "transition_desc": "镜头从木门沿红毯缓慢推近中央台子",
            "framing": "远景/环境空镜", "camera_motion": "缓慢推近",
            "subject_motion": "蛮啾在梯子上挂花，尘埃在斜光里浮动",
            "sound_cue": "门轴声", "original_index": 0, "score": 40,
        },
        {
            "anchor": "她推动木门走进来。", "shot_type": "cut",
            "transition_desc": "", "framing": "全身", "camera_motion": "固定",
            "subject_motion": "她持续前行，裙摆随步伐摆动",
            "sound_cue": "", "original_index": 1, "score": 90,
        },
    ]
    text = "几只蛮啾踩在梯子上往横梁挂花。\n\n她推动木门走进来。"
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        # 合并规则（第 131c）默认在生产开启；这里的接线锁只测「逐镜」语义 ⇒ 显式关闭。
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 10,
        "character_base_images": {"腓特烈": str(base_image)},
        # 形态 B ⇒ 沿用「图片2 起＝角色底图」的**备料诊断**；形态 A 见对应用例。
        # 🔴 第 135 刀：这里原来写 `chat_key: "k"`（旧 auto 按有无云端 key 判）。那个代理已废——
        #    用云端 LLM 写剧情是常态，按 key 判等于恒 cloud。auto 的真源换成**槽级通道**，
        #    故形态 B 改由「关掉图片槽」表达，仍走 auto（不是显式 override），保住这条路径的覆盖。
        "reference_form_override": "local",
    }
    pool = {"known": ["腓特烈"], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": ["腓特烈"], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {
            "narrative": target["requested_anchor"], "actors": ["腓特烈"],
            "appearance": "腓特烈(白色婚纱)", "wardrobe": "白色婚纱",
            "rating": "sfw", "aspect_ratio": "16:9", "composition": "中景",
        }

    def fake_profile(_ctx, _plan, scene_spec, _retargeted):
        return dict(scene_spec)

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {
            "prompt": f"img-{target['requested_anchor']}",
            "motion": motion, "actors": ["腓特烈"], "anchor": target["requested_anchor"],
            "scene_spec": scene_spec,
            "video_config": {"base_url": "http://x", "model": "h3", "size": "16:9", "proxy": ""},
        }

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", fake_profile)
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 3})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)
    from app.services import shot_references

    monkeypatch.setattr(shot_references, "prepare_shot_references", lambda *a, **k: ({}, {}, []))
    monkeypatch.setattr(shot_references, "supports_img2img", lambda *a, **k: False)

    requests = asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )

    assert len(requests) == 2
    establish = requests[0]
    assert establish["shot_type"] == "establish"
    assert establish["actors"] == []                       # 环境镜不选角色 LoRA/底图
    assert establish["scene_spec"]["establish"] is True
    assert establish["scene_spec"]["actors"] == []
    assert establish["scene_spec"]["appearance"] == ""
    assert establish["shot_framing"] == "远景/环境空镜"
    assert establish["shot_characters"] == []
    assert establish["shot_character_refs"] == []
    assert establish["video_request"]["mode"] == "shot_establish_move"
    assert "环境空镜" in establish["video_request"]["submit"]["prompt"]
    assert "人物身份和五官不能发生变化" not in establish["video_request"]["submit"]["prompt"]

    detail = requests[1]
    assert detail["shot_framing"] == "全身"
    assert detail["shot_subject_motion"] == "她持续前行，裙摆随步伐摆动"
    assert detail["shot_characters"] == ["腓特烈"]
    assert detail["shot_character_refs"] == []
    assert detail["shot_missing_character_refs"] == []
    assert detail["video_request"]["mode"] == "shot_cut"
    assert "全身" in detail["video_request"]["submit"]["prompt"]
    assert "裙摆随步伐摆动" in detail["video_request"]["submit"]["prompt"]


def test_build_shot_requests_protected_narrative_gets_same_frame_second(monkeypatch):
    """protected_narrative 是 Profile 的模型可见叙事，落点秒数必须与 narrative 一致。

    真机风险：漏传 second 会写成「首帧」，把第 N 秒的图又按第一帧画。
    这里同时锁「夹值后的秒数」：raw beats 6+6+4 会被压成 5+6+4，
    图片落点必须写 5s，不能写 raw 的 6s。
    """
    text = "庭院空着。\n\n她站在门口，背对镜头。\n\n她转身走开。"
    anchors = [{
        "anchor": "她站在门口，背对镜头。", "shot_type": "cut",
        "transition_desc": "", "framing": "中景", "camera_motion": "固定",
        "subject_motion": "她停住", "sound_cue": "", "original_index": 0, "score": 10,
        "image_timing": "start",
        "video_beats": [
            {"duration_s": 6, "framing": "远景", "description": "庭院空着"},
            {"duration_s": 6, "framing": "中景", "description": "她站在门口，背对镜头"},
            {"duration_s": 4, "framing": "中景", "description": "她转身走开"},
        ],
    }]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        # 合并规则（第 131c）默认在生产开启；这里的接线锁只测「逐镜」语义 ⇒ 显式关闭。
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 12,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": [], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        anchor = target["requested_anchor"]
        return {
            "narrative": f"@({anchor})@",
            "protected_narrative": f"@({anchor})@",
            "actors": [], "rating": "sfw", "aspect_ratio": "2:3",
        }

    def fake_profile(_ctx, _plan, scene_spec, _retargeted):
        return dict(scene_spec)

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {
            "prompt": f"img-{target['requested_anchor']}",
            "motion": motion, "actors": [], "anchor": target["requested_anchor"],
            "scene_spec": scene_spec,
            "video_config": {"base_url": "http://x", "model": "h3", "size": "2:3", "proxy": ""},
        }

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", fake_profile)
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    requests = asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )

    detail = next(item for item in requests if item["shot_type"] == "cut")
    narrative = detail["scene_spec"]["narrative"]
    protected = detail["scene_spec"]["protected_narrative"]
    # 图片按锚点落在第 2 段起点；raw 6s 被夹成 5s，两条叙事都必须写「第 5 秒」。
    assert detail["shot_image_timing"] == "at"
    assert detail["shot_image_time_s"] == 5
    assert "第 5 秒" in narrative
    assert "第 5 秒" in protected
    assert "首帧" not in protected


def test_build_shot_requests_returns_empty_without_anchors(monkeypatch):
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)
    assert asc.build_shot_requests(
        {"illustration_anchor_intents": []}, "r1", None, TEXT, {}, {},
        primary_motion=0, user_text="",
    ) == []


def test_build_shot_requests_injects_auto_continuity_anchors(monkeypatch):
    """全自动连续锚点：同场景各镜拿同一空间锚点，服装从 `[在场]` 自动派生。"""
    text = (
        "旧仓库的木门前铺着红毯。\n\n"
        "腓特烈从侧门走进来。\n\n"
        "她停在台前。"
    )
    anchors = [
        {"anchor": "旧仓库的木门前铺着红毯。", "shot_type": "establish",
         "transition_desc": "", "framing": "远景/环境空镜", "original_index": 0, "score": 20},
        {"anchor": "腓特烈从侧门走进来。", "shot_type": "cut",
         "transition_desc": "", "framing": "全身", "original_index": 1, "score": 90},
        {"anchor": "她停在台前。", "shot_type": "cut",
         "transition_desc": "", "framing": "中景", "original_index": 2, "score": 80},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        # 合并规则（第 131c）默认在生产开启；这里的接线锁只测「逐镜」语义 ⇒ 显式关闭。
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 12,
        "character_base_images": {"腓特烈": "f.png"},
    }
    pool = {"known": ["腓特烈"], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}
    sig = {"visible_story": text, "present": "腓特烈（白色婚纱，项圈藏在头纱下）"}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **kwargs):
        anchor = str(kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": ["腓特烈"], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, _target):
        return {
            "narrative": "画面", "actors": ["腓特烈"],
            "appearance": "腓特烈(白色婚纱)", "wardrobe": "白色婚纱",
            "rating": "sfw", "aspect_ratio": "16:9", "composition": "中景",
        }

    def fake_profile(_ctx, _plan, scene_spec, _retargeted):
        return dict(scene_spec)

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {
            "prompt": f"img-{target['requested_anchor']}",
            "motion": motion, "actors": ["腓特烈"], "anchor": target["requested_anchor"],
            "scene_spec": scene_spec,
            "video_config": {"base_url": "http://x", "model": "h3", "size": "16:9", "proxy": ""},
        }

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", fake_profile)
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 4})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    requests = asc.build_shot_requests(
        ctx, "r1", None, text, sig, pool, primary_motion=1, user_text="",
    )

    assert len(requests) == 3
    anchors_on_shots = {r["scene_spec"]["scene_anchor"] for r in requests}
    assert len(anchors_on_shots) == 1
    assert "红毯" in anchors_on_shots.pop()
    assert "侧门" in requests[1]["scene_spec"]["scene_anchor"]
    # 同场景分组键供参考图链/审阅使用。
    assert {r["shot_scene_key"] for r in requests} == {"scene-0"}
    # 环境镜清空角色 ⇒ 不写服装锚点；角色镜必须带上状态块的服装。
    assert requests[0]["scene_spec"].get("wardrobe_anchor", "") == ""
    assert "白色婚纱" in requests[1]["scene_spec"]["wardrobe_anchor"]
    assert "项圈" in requests[2]["scene_spec"]["wardrobe_anchor"]
    # 2026-11-12：逐镜声明图片生成能力，前端按能力槽选模板（当前默认文生图）。
    assert all(r["scene_spec"]["image_mode"] == "text2img" for r in requests)


# ---------------------------------------------------------------------------
# 第 84 刀口径补接（2026-11-13 用户实锤）：全局模式从不写 `narrator_limbs`
#
# 真机现场（`_tmp/review_still_*.json` · 全局分镜 · 作品级 viewpoint=first_person）：
#   ① 元信息只有一句抽象 POV 声明，全稿 **0 处**「哪只手·在画框哪一侧·属谁」；
#   同一份 scene_spec 走 climax/firstlast 链（`_wb_frames_and_video`）却有肢体事实。
# 真因＝`build_shot_requests` 直接调 `build_video_request`，绕开了唯一算
#   `narrator_limbs` 的那段代码 ⇒ 第一人称与第三人称的分镜稿结构上无从区分。
# 修法＝抽出 `_narrator_limbs_for_spec` 作唯一计算口，两条链共用。
# ⚠ 旧行为在每一格是什么，都写进各用例 docstring（逐格可核零新增判红面）。


def _run_shots(monkeypatch, *, text, anchors, viewpoint, narrative,
               image_prompt, known=("乙",), duration=6,
               cloud=False, preset=None, user_name="", profile_fn=None, emitted=None):
    """把出图四接缝钉成桩，只让「人称 → 肢体事实 → 视频稿」这一段跑真实现。"""
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        # 合并规则（第 131c）默认在生产开启；这里的接线锁只测「逐镜」语义 ⇒ 显式关闭。
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": duration,
        # 第 123 刀：逐镜 Profile-LLM 编写的模型来源/预设注入（cloud=True ⇒ 非本机）。
        "chat_base": "https://api.deepseek.com" if cloud else "http://127.0.0.1:11434/v1",
        "chat_key": "k" if cloud else "",
        "chat_model": "deepseek-flash" if cloud else "",
        "preset_dir": (preset or ("",))[0] if preset else "",
        "preset_name": (preset or ("",))[1] if preset else "",
        "user_name": user_name,
    }
    pool = {"known": list(known), "actor_values": [], "absent": [],
            "climax_paragraph": "", "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **kwargs):
        anchor = str(kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": image_prompt,
            "request_actors": list(known), "motion": 1, "plan_retargeted": False,
            # 第 150 刀：判据英文事实随 target 下传（与生产 `_wb_comfy_scene_target` 同形）。
            "image_facts": list(kwargs.get("image_facts_override") or []),
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        spec = {
            "narrative": narrative, "actors": list(known),
            "subjects": [{"name": name, "description": "long hair"} for name in known],
            "viewpoint": viewpoint, "rating": "sfw", "aspect_ratio": "2:3",
            "composition": "中景",
        }
        # 第 150 刀：`_wb_comfy_scene_spec` 现在是 image_facts 的唯一写入口。
        facts = [str(item) for item in (target.get("image_facts") or []) if str(item)]
        if facts:
            spec["image_facts"] = facts
        return spec

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {
            "prompt": image_prompt, "motion": motion, "actors": list(known),
            "anchor": target["requested_anchor"], "scene_spec": scene_spec,
            "video_config": {"base_url": "http://x", "model": "h3",
                             "size": "2:3", "proxy": ""},
        }

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(
        asc, "_wb_comfy_profile",
        profile_fn or (lambda _c, _p, spec, _r: dict(spec)),
    )
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": duration})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    sink = emitted if emitted is not None else []

    def emit(_ctx, event, **kwargs):
        sink.append((event, kwargs))

    monkeypatch.setattr(asc.run_trace, "emit", emit)
    return asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )


def _t176_sample(monkeypatch, *, emitted=None):
    text = (
        "剩余的光铺在长椅拼成的台子上。\n\n"
        "门外的脚步声渐渐远去。\n\n"
        "窗外的雨点沿着铁皮墙滑落。"
    )
    anchors = [
        {
            "anchor": "剩余的光铺在长椅拼成的台子上。", "shot_type": "cut",
            "subjects": ["乙"], "framing": "中景", "original_index": 0, "score": 90,
            "video_beats": [{
                "duration_s": 6, "framing": "中景", "camera_motion": "固定",
                "description": "乙跪在长椅前，抬头看向门口。",
            }],
        },
        {
            "anchor": "门外的脚步声渐渐远去。", "shot_type": "cut",
            "subjects": ["the primary adult character"], "framing": "全身",
            "original_index": 7, "score": 80,
            "video_beats": [{
                "duration_s": 6, "framing": "全身", "camera_motion": "固定",
                "description": "乙转身走向长椅。",
            }],
        },
        {
            "anchor": "窗外的雨点沿着铁皮墙滑落。", "shot_type": "cut",
            "subjects": [], "framing": "远景/环境空镜",
            "original_index": 12, "score": 70,
            "video_beats": [{
                "duration_s": 6, "framing": "远景", "camera_motion": "缓慢推近",
                "description": "雨水沿铁皮墙滑落，天花板落下细碎水珠。",
            }],
        },
    ]
    return _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="third_person",
        narrative=text, image_prompt=_HOLD_PROMPT, duration=18, emitted=emitted,
    )


def test_T176_判据subjects非空不得按锚点文本清成空镜(monkeypatch):
    emitted: list[tuple] = []
    requests = _t176_sample(monkeypatch, emitted=emitted)

    assert len(requests) == 3
    assert [request["shot_type"] for request in requests] == ["cut", "cut", "cut"]
    assert requests[0]["actors"] == ["乙"]
    assert requests[1]["actors"] == ["乙"]
    assert requests[0]["scene_spec"]["composition"] == "中景"
    assert requests[1]["scene_spec"]["composition"] == "全身"
    assert requests[2]["actors"] == []
    assert requests[2]["scene_spec"]["establish"] is True
    assert not any(event == "illustration.establish_by_content" for event, _ in emitted)


def test_T176_内容兜底不再制造图片空镜视频有人(monkeypatch):
    requests = _t176_sample(monkeypatch)
    mismatches = [
        request["shot_index"] for request in requests
        if not request["actors"] and "乙" in request["video_request"]["submit"]["prompt"]
    ]
    assert mismatches == []


def test_T176_生产视频稿与图片共用模型载荷(monkeypatch):
    text = "乙站在门口，丙把茶杯放到桌上。"
    anchors = [{
        "anchor": text, "shot_type": "cut", "subjects": ["乙", "丙"],
        "framing": "中景", "original_index": 0, "score": 90,
        "video_beats": [{
            "duration_s": 6, "framing": "中景", "camera_motion": "固定",
            "description": "乙站在门口，丙把茶杯放到桌上。",
        }],
    }]
    request = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="third_person",
        narrative=text, image_prompt=_HOLD_PROMPT, known=("乙", "丙"),
    )[0]
    prompt = request["video_request"]["submit"]["prompt"]
    model_scene = profiles_mod._scene_for_model(request["scene_spec"])

    assert model_scene["actors"] == ["The primary adult character", "The second adult character"]
    assert "the primary adult character" in prompt.lower()
    assert "the second adult character" in prompt.lower()
    assert "乙" not in prompt and "丙" not in prompt
    assert request["scene_spec"]["actors"] == ["乙", "丙"]


_HOLD_NARRATIVE = "我拽着她的手腕往仓库后面走，她侧过身挤过门框。"
_HOLD_PROMPT = "1girl, solo, long hair, standing paused, industrial corridor"
_LIMB_FACT = "hands holding her hand"
_OWNER_CLAIM = "以下从画框边缘进入的肢体属于镜头后面那一位本人"


def test_第84刀_全局分镜第一人称下发肢体事实与归属(monkeypatch):
    """旧行为：`scene_spec` 无 `narrator_limbs`，视频稿只有抽象 POV 声明、0 处肢体归属。"""
    anchors = [_anchor("我拽着她的手腕往仓库后面走。", "cut", original=0)]
    requests = _run_shots(
        monkeypatch, text=_HOLD_NARRATIVE, anchors=anchors,
        viewpoint="first_person", narrative=_HOLD_NARRATIVE,
        image_prompt=_HOLD_PROMPT,
    )
    shot = requests[0]
    assert shot["scene_spec"]["narrator_limbs"] == [_LIMB_FACT]
    prompt = shot["video_request"]["submit"]["prompt"]
    assert _LIMB_FACT in prompt
    assert _OWNER_CLAIM in prompt
    assert "entering from the lower frame edge" in prompt


def test_第84刀_全局分镜第三人称逐字不下发(monkeypatch):
    """旧行为＝正确行为（零回归锁）：第三人称不写键、不出现 POV 声明与肢体归属。"""
    anchors = [_anchor("我拽着她的手腕往仓库后面走。", "cut", original=0)]
    requests = _run_shots(
        monkeypatch, text=_HOLD_NARRATIVE, anchors=anchors,
        viewpoint="third_person", narrative=_HOLD_NARRATIVE,
        image_prompt=_HOLD_PROMPT,
    )
    shot = requests[0]
    assert "narrator_limbs" not in shot["scene_spec"]
    prompt = shot["video_request"]["submit"]["prompt"]
    assert _LIMB_FACT not in prompt
    assert _OWNER_CLAIM not in prompt
    assert "第一人称视角" not in prompt


def test_第84刀_全局分镜成稿frame_edge_tag是真源且与正文路去重(monkeypatch):
    """旧行为：两路都不接。① 成稿 tag 优先，② 正文事实同串不得重复追加。

    第 65 刀是**追加式** ⇒ 成稿首行＝「…, hands holding her hand, entering from the
    lower frame edge」：方向限定独占一条 tag。旧 `frame_limb_facts` 只捞到那条**光有
    方向、没有部位**的 tag，拼出「方向、部位，方向」（方向重复且前置）。
    """
    tagged = f"{_HOLD_PROMPT}, {_LIMB_FACT}, entering from the lower frame edge"
    anchors = [_anchor("我拽着她的手腕往仓库后面走。", "cut", original=0)]
    requests = _run_shots(
        monkeypatch, text=_HOLD_NARRATIVE, anchors=anchors,
        viewpoint="first_person", narrative=_HOLD_NARRATIVE, image_prompt=tagged,
    )
    assert requests[0]["scene_spec"]["narrator_limbs"] == [_LIMB_FACT]
    prompt = requests[0]["video_request"]["submit"]["prompt"]
    # 方向只补一次，且排在部位之后。
    assert prompt.count("entering from the lower frame edge") == 1
    assert f"{_LIMB_FACT}，entering from the lower frame edge" in prompt


def test_第84刀_全局分镜模型自写的整条肢体tag逐字保留(monkeypatch):
    """零回归锁：模型把部位＋方向写在**同一条 tag** 里时，① 逐字取用、不补尾。

    本格刻意让正文抽不出事实（② 空），单独隔离 ① 的逐字读取路径。
    """
    written = "a pair of hands entering from the lower frame edge holding her wrist"
    anchors = [_anchor("她侧过身挤过门框。", "cut", original=0)]
    requests = _run_shots(
        monkeypatch, text="她侧过身挤过门框。", anchors=anchors,
        viewpoint="first_person", narrative="她侧过身挤过门框。",
        image_prompt=f"{_HOLD_PROMPT}, {written}",
    )
    assert requests[0]["scene_spec"]["narrator_limbs"] == [written]
    prompt = requests[0]["video_request"]["submit"]["prompt"]
    assert prompt.count("entering from the lower frame edge") == 1


def test_第84刀_全局分镜move运镜稿同样带肢体事实(monkeypatch):
    """旧行为：`move_spec` 缺键，且 `compile_firstlast_video_prompt` **完全不看人称**
    ⇒ 运镜稿连一句 POV 声明都没有（第一人称与第三人称逐字节同构）。"""
    text = "我拽着她的手腕往仓库后面走。\n\n她停在旧木箱前。"
    anchors = [
        _anchor("我拽着她的手腕往仓库后面走。", "move",
                "镜头跟着两人穿过侧门", original=0),
        _anchor("她停在旧木箱前。", "cut", original=1),
    ]
    requests = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="first_person",
        narrative=_HOLD_NARRATIVE, image_prompt=_HOLD_PROMPT, duration=10,
    )
    move = requests[0]["video_request"]
    assert move["mode"] == "shot_move_single"
    prompt = move["submit"]["prompt"]
    assert "第一人称视角（POV，first person view）" in prompt
    assert _LIMB_FACT in prompt
    assert _OWNER_CLAIM in prompt
    # 运镜档机位在动 ⇒ 不得绑「与图片1共用同一视点位置」。
    assert "共用同一视点位置" not in prompt
    # 第三人称同一格：① 逐字节不含任何人称声明（零回归锁）。
    tp = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="third_person",
        narrative=_HOLD_NARRATIVE, image_prompt=_HOLD_PROMPT, duration=10,
    )
    tp_prompt = tp[0]["video_request"]["submit"]["prompt"]
    assert "第一人称视角" not in tp_prompt
    assert _OWNER_CLAIM not in tp_prompt


def test_第84刀_环境空镜不下发肢体事实(monkeypatch):
    """旧行为＝正确行为：establish 清空 subjects/actors ⇒ 无画面主体 ⇒ 不产事实。"""
    text = "旧仓库的木门前铺着红毯。\n\n我拽着她的手腕往仓库后面走。"
    anchors = [
        {"anchor": "旧仓库的木门前铺着红毯。", "shot_type": "establish",
         "transition_desc": "", "framing": "远景/环境空镜",
         "original_index": 0, "score": 20},
        _anchor("我拽着她的手腕往仓库后面走。", "cut", original=1),
    ]
    requests = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="first_person",
        narrative=_HOLD_NARRATIVE, image_prompt=_HOLD_PROMPT, duration=10,
    )
    assert "narrator_limbs" not in requests[0]["scene_spec"]
    assert requests[1]["scene_spec"]["narrator_limbs"] == [_LIMB_FACT]


def test_第84刀_计算口纯函数_人称闸与去重顺序():
    """唯一计算口自检：非第一人称／无事实 ⇒ 空表（调用方据此不写键）。"""
    spec = {"viewpoint": "first_person", "narrative": _HOLD_NARRATIVE,
            "subjects": [{"name": "乙"}], "actors": ["乙"]}
    assert asc._narrator_limbs_for_spec(spec, _HOLD_PROMPT) == [_LIMB_FACT]
    assert asc._narrator_limbs_for_spec(
        {**spec, "viewpoint": "third_person"}, _HOLD_PROMPT) == []
    assert asc._narrator_limbs_for_spec({**spec, "viewpoint": ""}, _HOLD_PROMPT) == []
    assert asc._narrator_limbs_for_spec({}, _HOLD_PROMPT) == []
    assert asc._narrator_limbs_for_spec(
        {**spec, "narrative": "她站在门口。"}, _HOLD_PROMPT) == []
    tagged = f"{_HOLD_PROMPT}, {_LIMB_FACT}, entering from the lower frame edge"
    assert asc._narrator_limbs_for_spec(spec, tagged) == [_LIMB_FACT]


def test_第119刀_判据英文事实进scene_spec_内容段主路径(monkeypatch):
    """第 119 刀：锚点 `visual_facts`（判据直出）进 shots 的 scene_spec——
    图片内容段事实主路径（词汇无关）；锚点没给 ⇒ 键缺省（零回归）。"""
    anchors = [
        {"anchor": "她跪在地上，把那只乳房整个握在手里。", "shot_type": "cut",
         "image_facts": ["kneeling on all fours", "milk squirting from the breast"],
         "original_index": 0, "score": 80},
        {"anchor": "她停在旧木箱前。", "shot_type": "cut", "original_index": 1, "score": 60},
    ]
    requests = _run_shots(
        monkeypatch, text="她跪在地上，把那只乳房整个握在手里。\n\n她停在旧木箱前。",
        anchors=anchors, viewpoint="first_person",
        narrative=_HOLD_NARRATIVE, image_prompt=_HOLD_PROMPT, duration=6,
    )
    assert requests[0]["scene_spec"].get("image_facts") == [
        "kneeling on all fours", "milk squirting from the breast"]
    assert not requests[1]["scene_spec"].get("image_facts")


def test_第123刀_云端逐镜ProfileLLM编写内容段(monkeypatch):
    """第 123 刀：云端模型 ⇒ 逐镜走所选模板的 Profile-LLM 编写（预设随 121 口径
    挂载、authored 进 draft_prompt、归一保证结构）；本机 ⇒ 不调用（零回归）。"""
    _rubric_on = None  # 判据由 fixture 的 anchor_intents 直接给
    captured_gen: list[dict] = []
    text = "她跪在地上，把那只乳房整个握在手里。\n\n她停在旧木箱前。"
    anchors = [
        {"anchor": "她跪在地上，把那只乳房整个握在手里。", "shot_type": "cut",
         "image_facts": ["milk squirting from the breast"],
         "original_index": 0, "score": 80},
        {"anchor": "她停在旧木箱前。", "shot_type": "cut", "original_index": 1, "score": 60},
    ]

    def fake_generate(profile, scene, generate_text, diagnostics=None, *,
                      allow_repair=True, preset_dir="", preset_name="", user_name=""):
        captured_gen.append({"profile": profile, "preset_dir": preset_dir,
                             "preset_name": preset_name, "user_name": user_name,
                             "facts": list(scene.get("image_facts") or [])})
        return "masterpiece, best quality, anime coloring, kneeling on all fours\nThe primary adult woman kneels on the floor while milk squirts from her breast."

    monkeypatch.setattr(profiles_mod, "generate", fake_generate)
    requests = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="first_person",
        narrative=_HOLD_NARRATIVE, image_prompt=_HOLD_PROMPT, duration=6,
        cloud=True, preset=("D:/presets", "GrayWill"), user_name="我",
    )
    assert len(captured_gen) == 2, "每镜一次 Profile-LLM 编写"
    assert captured_gen[0]["preset_dir"] == "D:/presets"
    assert captured_gen[0]["facts"] == ["milk squirting from the breast"]
    assert requests[0]["scene_spec"].get("draft_prompt", "").startswith("masterpiece")


def test_第123刀_本机模型不调用逐镜编写_零回归(monkeypatch):
    """本机模型（2026-10-19 口径）⇒ 不调用 Profile-LLM ⇒ 逐字节旧路径。"""
    text = "她跪在地上，把那只乳房整个握在手里。\n\n她停在旧木箱前。"
    anchors = [
        {"anchor": "她跪在地上，把那只乳房整个握在手里。", "shot_type": "cut",
         "image_facts": ["milk squirting from the breast"],
         "original_index": 0, "score": 80},
        {"anchor": "她停在旧木箱前。", "shot_type": "cut", "original_index": 1, "score": 60},
    ]

    def fake_generate(*a, **kw):
        raise AssertionError("本机模型不得调用逐镜编写")

    monkeypatch.setattr(profiles_mod, "generate", fake_generate)
    requests = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="first_person",
        narrative=_HOLD_NARRATIVE, image_prompt=_HOLD_PROMPT, duration=6,
        cloud=False,
    )
    assert len(requests) == 2


def test_第150刀_逐镜authored_draft先于Profile编译(monkeypatch):
    """审计 §48：逐镜 authored draft 旧顺序在 `_wb_comfy_profile` **之后**才写
    `draft_prompt` ⇒ 首图用的 `profile_prompt` 吃不到逐镜编写（只影响重试），且每镜
    仍付两次 LLM。现在 authored 必须先写 draft，再进 Profile 编译。"""
    import app.services.scene_illustration as si

    seen: list[str] = []

    def profile_fn(_ctx, _plan, spec, _retargeted):
        seen.append(str(spec.get("draft_prompt") or ""))
        return dict(spec)

    def fake_generate(profile, scene, generate_text, diagnostics=None, **kwargs):
        return "AUTHORED-DRAFT"

    monkeypatch.setattr(profiles_mod, "generate", fake_generate)
    monkeypatch.setattr(si, "refresh_entry_appearance", lambda *a, **k: None)
    text = "她跪在地上，把那只乳房整个握在手里。\n\n她停在旧木箱前。"
    anchors = [
        {"anchor": "她跪在地上，把那只乳房整个握在手里。", "shot_type": "cut",
         "original_index": 0, "score": 80},
        {"anchor": "她停在旧木箱前。", "shot_type": "cut", "original_index": 1, "score": 60},
    ]

    requests = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="first_person",
        narrative=_HOLD_NARRATIVE, image_prompt=_HOLD_PROMPT, duration=6,
        cloud=True, preset=("D:/presets", "GrayWill"), profile_fn=profile_fn,
    )

    assert len(seen) == 2, "每镜一次 Profile 编译"
    assert seen == ["AUTHORED-DRAFT", "AUTHORED-DRAFT"]
    assert all(
        r["scene_spec"]["draft_prompt"] == "AUTHORED-DRAFT" for r in requests
    )


def test_第131刀_图片构图与画面依据按image_time_s那一拍(monkeypatch):
    """图片锁在第 2 拍 ⇒ 构图与「本拍画面」按该拍，不按锚点整镜景别。

    用户口径（2026-11-10／11-13 断点）：图片必须能对上本镜第几秒；此前只有元信息
    写秒数，图片构图仍吃锚点整镜 framing ⇒ 会出现「图片全身、视频第 N 秒已是胸特写」。
    """
    text = "她望着院门，像是自言自语。"
    anchors = [{
        "anchor": "她望着院门，像是自言自语。", "shot_type": "cut",
        "framing": "全身", "camera_motion": "固定", "original_index": 0, "score": 80,
        "image_timing": "start",
        "video_beats": [
            {"duration_s": 3, "framing": "远景", "description": "暮色里的院门与半枯老槐"},
            {"duration_s": 3, "framing": "胸部俯拍", "description": "枯槐下她侧身而立"},
        ],
    }]
    requests = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="third_person",
        narrative=text, image_prompt="1girl, standing", duration=6,
    )

    locked = [r for r in requests if r.get("shot_image_beat_framing")]
    assert len(locked) == 1, "只有图片落在第 2 拍的那一镜带该拍景别"
    request = locked[0]
    assert request["shot_image_beat_framing"] == "胸部俯拍"
    assert request["shot_image_time_s"] == 3
    spec = request["scene_spec"]
    assert spec["composition"] == "胸部俯拍"
    assert "【本拍画面】" in spec["narrative"]
    assert "第 3 秒" in spec["narrative"]


def test_第132刀_段桥转场也带叙事者肢体事实(monkeypatch):
    """段桥读 `scene_spec` 原件（不是 `_wb_frames_and_video` 的 `_merged_spec` 副本）。

    第 132 刀把转场编译器接上人称后，段桥若不自算 `narrator_limbs`，POV 桥段就只有
    一句抽象声明、没有「哪只手·从哪进入·属谁」的归属主句 ⇒ 与 W3 转场不同口径。
    """
    from app.services import video_prompt as vpmod

    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 0})
    pending = [{
        "off": 10, "pic": "副1画面", "motion": 1,
        "scene_spec": {
            "viewpoint": "first_person", "narrator": "我",
            "narrative": "我伸出手握住她的手。",
            "actors": ["乙"], "rating": "sfw",
        },
        "request": {
            "prompt": "1girl, hands holding her hand, entering from the lower frame edge",
            "video_config": {"base_url": "x", "model": "h3"},
        },
    }]

    asc._wb_bridge_chain({}, pending, 0, "主图")

    prompt = str(pending[0]["request"]["transition_video_request"]["submit"]["prompt"])
    assert "第一人称视角（POV，first person view）" in prompt
    assert vpmod._POV_LIMB_OWNER_CLAIM in prompt
    assert "hands holding her hand" in prompt


def test_第132刀_段桥第三人称零回归(monkeypatch):
    """第三人称段桥 ⇒ 不写 `narrator_limbs`、不出现 POV 声明（逐字节旧路径）。"""
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 0})
    pending = [{
        "off": 10, "pic": "副1画面", "motion": 1,
        "scene_spec": {
            "viewpoint": "third_person", "narrator": "我",
            "narrative": "她伸手握住他的手。", "actors": ["乙"], "rating": "sfw",
        },
        "request": {
            "prompt": "1girl, standing", "video_config": {"base_url": "x", "model": "h3"},
        },
    }]

    asc._wb_bridge_chain({}, pending, 0, "主图")

    prompt = str(pending[0]["request"]["transition_video_request"]["submit"]["prompt"])
    assert "第一人称" not in prompt
    assert "narrator_limbs" not in pending[0]["scene_spec"]


def test_第131刀_同景别措辞细化不覆盖构图(monkeypatch):
    """锚点「中景，侧身偏头」与该拍「中景，侧身」同属中景 ⇒ 不覆盖、不产本拍画面行。

    否则构图槽会被塞进姿态/占比词（实稿：`中景，两人交叠姿势`、`近景，手部与身体动作`），
    景别反而没变，属于噪声。
    """
    text = "她侧身站着，像在等谁。"
    anchors = [{
        "anchor": "她侧身站着，像在等谁。", "shot_type": "cut",
        "framing": "中景，侧身偏头", "camera_motion": "固定", "original_index": 0, "score": 80,
        "image_timing": "start",
        "video_beats": [
            {"duration_s": 3, "framing": "中景", "description": "暮色里的院门"},
            {"duration_s": 3, "framing": "中景，侧身", "description": "她侧身站着"},
        ],
    }]
    requests = _run_shots(
        monkeypatch, text=text, anchors=anchors, viewpoint="third_person",
        narrative=text, image_prompt="1girl, standing", duration=6,
    )

    assert all(not r.get("shot_image_beat_framing") for r in requests)
    spec = requests[0]["scene_spec"]
    # 构图仍是**锚点整镜** framing（既有行为），不被该拍的同景别措辞改写。
    assert spec["composition"] == "中景，侧身偏头"
    assert "【本拍画面】" not in spec["narrative"]


def test_形态A_纯ComfyUI_不绑角色底图(monkeypatch):
    """槽全开＝纯 ComfyUI ⇒ 每镜只有图1当视频参考：不绑角色底图、提示词不声明参考图。

    用户 2026-11-20 定案：「纯 ComfyUI 的情况…只用一个图生成视频，那个图的锚点信息要丰富」。
    """
    text = "她站在门口。"
    anchors = [{"anchor": "她站在门口。", "shot_type": "cut", "original_index": 0, "score": 80}]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 6,
        "chat_base": "http://127.0.0.1:11434/v1",
        "chat_key": "",                     # 第 135 刀起 key 不参与形态判定
        "character_base_images": {"腓特烈": "f.png"},
    }
    pool = {"known": ["腓特烈"], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""), "request_prompt": "img",
        "request_actors": ["腓特烈"], "motion": 1, "plan_retargeted": False})
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda *a, **k: {
        "narrative": text, "actors": ["腓特烈"], "rating": "sfw", "aspect_ratio": "9:16",
        "composition": "中景"})
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": "img", "motion": motion, "actors": ["腓特烈"], "anchor": t["requested_anchor"],
        "scene_spec": spec, "video_config": {"base_url": "http://x", "model": "h3", "size": "9:16", "proxy": ""}})
    # reference_slots 必须非零：第 106 刀的槽数天花板会把 role_refs 剪成空，剪空后
    # 「不声明参考图」恒成立 ⇒ 本锁看不见第 135 刀的模式维缺陷（M1 变异实测曾假绿）。
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6, "reference_slots": 3})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    requests = asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )
    request = requests[0]
    assert request["shot_reference_form"] == "local"
    assert request["shot_character_refs"] == []
    # ⛔ 别断言 `"role_refs" not in request["scene_spec"]`：那是 `dict(...)` 副本，恒真（空断言）。
    prompt = request["video_request"]["submit"]["prompt"]
    assert REF_DECL not in prompt, f"声明了前端不会上传的参考图：{prompt}"
    assert "身份、脸部、服装、发型、造型完全一致" in prompt, "必须留下唯一正确的身份锁指令"


def test_参考形态_显式开关优先于自动判定():
    """用户 2026-11-20：「开启后准备切换选项开关」——显式选的形态必须压过自动判定。

    第 135 刀：auto 的真源从 `chat_key` 换成**槽级通道**（全开＝纯 ComfyUI）。
    旧口径「有 key 就 cloud」已废——用云端 LLM 写剧情是常态，那等于恒 cloud。
    """
    from app.services import scene_illustration as si

    # 显式选纯 ComfyUI ⇒ local（用户要能自己切，不被悄悄切走）
    assert si.reference_form("local") == "local"
    assert si.reference_form_source("local") == "manual"
    # 显式选云端 ⇒ cloud（用户自己承担成本）
    assert si.reference_form("cloud") == "cloud"
    assert si.reference_form_source("cloud") == "manual"
    # auto / 空 + 槽全开 ⇒ local（⛔ 不再看有没有 chat key）
    assert si.reference_form("auto") == "local"
    assert si.reference_form_source("auto") == "auto"
    assert si.reference_form("", []) == "local"
    assert si.reference_form_source("") == "auto"
    # auto + 关了可达槽 ⇒ cloud（该槽真走云端模型）
    assert si.reference_form("", ["text2img"]) == "cloud"
    assert si.reference_form("", ["video"]) == "cloud"
    # T175：图片阶段支持 img2img，三个图片槽均可形成云端通道。
    assert si.reference_form("", ["img2img", "inpaint", "reference"]) == "cloud"


def test_参考形态_override经ctx传入(monkeypatch):
    """接线锁：`ctx["reference_form_override"]` 一路传到 request 并记录来源。"""
    text = "她站在门口。"
    anchors = [{"anchor": "她站在门口。", "shot_type": "cut", "original_index": 0, "score": 80}]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 6,
        "chat_base": "https://api.deepseek.com",
        "chat_key": "k",                       # 有云端 key
        "reference_form_override": "local",    # 但用户显式选纯 ComfyUI
        "character_base_images": {"腓特烈": "f.png"},
    }
    pool = {"known": ["腓特烈"], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}
    emitted: list[tuple] = []

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""), "request_prompt": "img",
        "request_actors": ["腓特烈"], "motion": 1, "plan_retargeted": False})
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda *a, **k: {
        "narrative": text, "actors": ["腓特烈"], "rating": "sfw", "aspect_ratio": "9:16",
        "composition": "中景"})
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": "img", "motion": motion, "actors": ["腓特烈"], "anchor": t["requested_anchor"],
        "scene_spec": spec, "video_config": {"base_url": "http://x", "model": "h3", "size": "9:16", "proxy": ""}})
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit",
                        lambda _ctx, event, **kw: emitted.append((event, kw)))

    requests = asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )
    request = requests[0]
    assert request["shot_reference_form"] == "local"
    assert request["shot_reference_form_source"] == "manual"
    assert request["shot_character_refs"] == []      # 纯 ComfyUI ⇒ 不绑底图
    assert any(event == "illustration.reference_form" for event, _ in emitted)


# ── 第 134 刀：槽级模板开关 → 逐镜提交通道（2026-11-20）────────────────────────
# 用户定案：模板右侧显式开关，关闭＝该槽不走 ComfyUI 模板、改走设置里的云端模型。
# 🔴 全局模式 `image_mode` 恒 text2img（全后端只有 agency_scene_comfy:1624 一处写、
#    上游从不设值）⇒ img2img/inpaint/reference 三槽在全局模式**没有流量**，
#    不得为它们造通道（否则是给不存在的流量做开关）。


def test_槽通道_只认可达三槽():
    from app.services import scene_illustration as si

    assert si.shot_channels([]) == {}
    assert si.shot_channels(["text2img"]) == {"image_channel": "cloud"}
    assert si.shot_channels(["video"]) == {"video_channel": "cloud"}
    assert si.shot_channels(["text2img", "video"]) == {
        "image_channel": "cloud", "video_channel": "cloud"}
    # audio 不是逐镜通道（整轮一条 audio_request，由 comfy_audio 闸跳过）⇒ 不进本函数
    assert si.shot_channels(["audio"]) == {}
    assert si.shot_channels(["img2img", "inpaint", "reference"]) == {"image_channel": "cloud"}


def _channel_requests(monkeypatch, ctx_extra, *, emitted=None):
    """两镜 cut 序列的最小生产桩；emitted 收 run_trace 以便断言告警。"""
    text = "她站在门口。\n\n她走到沙发前坐下。"
    anchors = [
        {"anchor": "她站在门口。", "shot_type": "cut", "original_index": 0, "score": 80},
        {"anchor": "她走到沙发前坐下。", "shot_type": "cut", "original_index": 1, "score": 80},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 6,
        **ctx_extra,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}
    sink = emitted if emitted is not None else []
    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""), "request_prompt": "img",
        "request_actors": [], "motion": 1, "plan_retargeted": False})
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda *a, **k: {
        "narrative": text, "actors": [], "rating": "sfw", "aspect_ratio": "9:16",
        "composition": "中景"})
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": "img", "motion": motion, "actors": [], "anchor": t["requested_anchor"],
        "scene_spec": spec,
        "video_config": {"base_url": "http://x", "model": "h3", "size": "9:16", "proxy": ""}})
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit",
                        lambda _ctx, event, **kw: sink.append((event, kw)))
    return asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )


def test_storyboard_middle_reference_uses_selected_beat_through_video_dispatch(monkeypatch):
    start, middle, end = "我推开门。", "我看见桌上摆着三封信。", "我拿起最上面的一封。"
    anchor = {
        "anchor": start, "clip_end": end, "shot_type": "cut", "framing": "中景",
        "image_timing": "at", "image_source": middle, "subjects": [],
        "image_facts": ["three letters on a table"], "result_facts": ["a letter in hand"],
        "video_beats": [
            {"source": start, "duration_s": 2, "video_action": "镜头跟着门板推开"},
            {"source": middle, "duration_s": 4, "video_action": "桌面上摆着三封信",
             "framing": "信件特写", "viewpoint": "pov", "pov_source": middle},
            {"source": end, "duration_s": 3, "video_action": "手拿起最上面的一封信"},
        ],
    }
    ctx = {"illustration_anchor_intents": [anchor], "illustration_viewpoint": "first_person"}
    request = _ref_form_requests(monkeypatch, ctx, text=start + middle + end,
                                 caps={"supports_mid_reference": True, "reference_slots": 1})[0]
    spec = request["scene_spec"]
    prompt = request["video_request"]["submit"]["prompt"]
    assert request["anchor"] == start
    assert spec["frame_scope"]["beat_index"] == 1
    assert spec["reference_frame_only"] is True
    assert spec["viewpoint"] == "first_person"
    assert spec["composition"] == "信件特写"
    assert spec["image_facts"] == ["three letters on a table"]
    assert request["shot_image_time_s"] == spec["image_time_s"] == 2
    assert "图片1=本镜第 2 秒" in prompt
    assert "使用输入图片作为准确起始帧" not in prompt
    assert "第 2 秒对齐图片1" in prompt
    assert prompt.index("门板推开") < prompt.index("三封信") < prompt.index("最上面的一封信")
    assert "硬切" in prompt

    fallback = _ref_form_requests(monkeypatch, ctx, text=start + middle + end,
                                  caps={"supports_mid_reference": False, "reference_slots": 0})[0]
    assert fallback["shot_image_time_s"] == 0
    assert not fallback["scene_spec"].get("reference_frame_only")
    assert fallback["scene_spec"]["viewpoint"] == "third_person"
    assert not fallback["scene_spec"]["image_facts"]


def test_槽全开_不写通道键_逐字节零回归(monkeypatch):
    """没有任何槽被关 ⇒ 请求里**不出现**通道键（旧前端/旧数据逐字节不变）。"""
    requests = _channel_requests(monkeypatch, {})
    assert len(requests) == 2
    for request in requests:
        assert "image_channel" not in request
        assert "video_channel" not in request


def test_关图片槽_每镜都标云端且视频仍走ComfyUI(monkeypatch):
    emitted: list[tuple] = []
    requests = _channel_requests(
        monkeypatch,
        {"template_disabled_slots": ["text2img"],
         "gen_base": "https://api.x.com", "gen_model": "gpt-image-1"},
        emitted=emitted,
    )
    assert len(requests) == 2
    for request in requests:
        assert request["image_channel"] == "cloud"
        assert "video_channel" not in request
    assert any(event == "illustration.slot_channel" for event, _ in emitted)


def test_关视频槽_每镜都标云端且图片仍走ComfyUI(monkeypatch):
    requests = _channel_requests(
        monkeypatch,
        {"template_disabled_slots": ["video"],
         "vid_base": "https://api.x.com", "vid_model": "h3"},
    )
    for request in requests:
        assert request["video_channel"] == "cloud"
        assert "image_channel" not in request


def test_关槽但云端模型未配置_明确告警不静默(monkeypatch):
    """关了 ComfyUI 却没有云端模型 ⇒ 必须告警；⛔ 不许静默回落 ComfyUI（那是无视用户显式选择）。"""
    emitted: list[tuple] = []
    requests = _channel_requests(
        monkeypatch, {"template_disabled_slots": ["text2img", "video"]}, emitted=emitted,
    )
    for request in requests:
        assert request["image_channel"] == "cloud"
        assert request["video_channel"] == "cloud"
    warnings = [kw for event, kw in emitted if event == "illustration.slot_channel"]
    assert warnings, "关槽且无云端模型时必须发 trace"
    assert any(str(kw.get("warning") or "") for kw in warnings)


def test_图片槽被关_产生云端图片通道并告警(monkeypatch):
    """T175：图片阶段支持 img2img，图片槽不再不可达。"""
    emitted: list[tuple] = []
    requests = _channel_requests(
        monkeypatch, {"template_disabled_slots": ["img2img", "inpaint", "reference"]},
        emitted=emitted,
    )
    for request in requests:
        assert request["image_channel"] == "cloud"
        assert "video_channel" not in request
    assert any(event == "illustration.slot_channel" for event, _ in emitted)


# ───────────── 第 135 刀：参考图「声明 ↔ 实图」同源 ─────────────
# 第 106 刀已按**模板槽数**设天花板（「多声明一张前端不会上传的图，比少一张更坏」），
# 但漏了**模式**这一维：前端 `referenceGeneration = mainIsVideo && videoMode === "firstlast"`
# ⇒ 全局分镜（shots）恒不上传角色底图，而后端只要模板有参考图槽就照样声明图片2/图片3。
# ⚠ 断言必须打在**提示词原文**与 `shot_character_refs` 上：`request["scene_spec"]` 与传给
#   `build_video_request` 的 spec 是两个 dict（后者是 `dict(...)` 副本）⇒ 断言
#   `"role_refs" not in request["scene_spec"]` 恒真，是空断言（既有形态A用例即如此）。
REF_DECL = "角色参考图"
WRONG_IDENTITY_LOCK = "角色外貌只按角色参考图锁定"


def _ref_form_requests(monkeypatch, ctx_extra, *, caps=None, emitted=None, base_image="f.png",
                       scene_refs=None, character_refs=None, text="腓特烈站在门口。", stub_refs=True):
    """单镜 cut 最小生产桩：角色在锚点句里点名（否则 shot_cast_names 收不到人）。

    `caps` 默认给 3 个参考图槽——**模板收得下**，这正是缺陷的触发前提；
    槽数为 0 时第 106 刀的天花板本来就会剪掉，测不出模式这一维。
    """
    anchors = [{"anchor": text, "shot_type": "cut", "original_index": 0, "score": 80}]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t1",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 6,
        "character_base_images": {"腓特烈": str(base_image)},
        **ctx_extra,
    }
    pool = {"known": ["腓特烈"], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}
    sink = emitted if emitted is not None else []
    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""), "request_prompt": "img",
        "request_actors": ["腓特烈"], "motion": 1, "plan_retargeted": False,
        "image_facts": kw.get("image_facts_override")})
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda _c, _r, _p, _x, _s, _o, target: {
        "narrative": text, "image_facts": target["image_facts"],
        "actors": ["腓特烈"], "rating": "sfw", "aspect_ratio": "9:16",
        "composition": "中景"})
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": "img", "motion": motion, "actors": ["腓特烈"], "anchor": t["requested_anchor"],
        "scene_spec": spec,
        "video_config": {"base_url": "http://x", "model": "h3", "size": "9:16", "proxy": ""}})
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: (
        {"duration": 6, "reference_slots": 3} if caps is None else caps))
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit",
                        lambda _ctx, event, **kw: sink.append((event, kw)))
    from app.services import shot_references

    if stub_refs:
        monkeypatch.setattr(shot_references, "prepare_shot_references", lambda *a, **k: (
            scene_refs or {}, character_refs or {}, [],
        ))
    return asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )


def test_纯ComfyUI全局模式_有key也不声明前端不会上传的角色参考图(monkeypatch):
    """🔴 本刀主缺陷：槽全开＝纯 ComfyUI，但 auto 档按 chat key 判成 cloud ⇒ 声明图片2。

    用户用云端 LLM 写剧情是常态 ⇒ `chat_key` 非空 ⇒ 旧 auto 恒 cloud ⇒ 只要角色配了底图
    且模板有参考图槽，提示词就写「图片2=腓特烈 的角色参考图」，而前端 shots 模式一张都不传。
    更坏的是它会顶掉「保持图片1人物身份一致」那条唯一正确的身份锁指令。
    """
    requests = _ref_form_requests(monkeypatch, {"chat_key": "k"})
    request = requests[0]
    prompt = request["video_request"]["submit"]["prompt"]
    assert request["shot_reference_form"] == "local", "槽全开＝纯 ComfyUI，不该被 key 悄悄切走"
    assert request["shot_character_refs"] == [], "纯 ComfyUI 不绑角色底图"
    assert REF_DECL not in prompt, f"声明了前端不会上传的参考图：{prompt}"
    assert WRONG_IDENTITY_LOCK not in prompt, "指向空图的身份锁顶掉了正确的那条"
    assert "身份、脸部、服装、发型、造型完全一致" in prompt, "必须留下唯一正确的身份锁指令"


def test_shot_dispatch_emits_read_only_video_director_audit(monkeypatch):
    emitted: list[tuple[str, dict]] = []
    requests = _ref_form_requests(monkeypatch, {}, emitted=emitted)
    assert requests and requests[0].get("video_request")
    audits = [data for event, data in emitted
              if event == "illustration.video_director_audit"]
    assert len(audits) == 1
    assert audits[0]["sequence_id"]
    assert audits[0]["beat_count"] == 0
    assert audits[0]["status"] == "review"
    assert audits[0]["assembled"]["reference_image_count"] == 0
    assert audits[0]["assembled"]["shots"][0]["reference_status"] == "pending"
    assert "source_coverage" in audits[0]
    assert "issues" in audits[0]


@pytest.mark.parametrize("form", ["local", "cloud"])
@pytest.mark.parametrize("fault", ["plan_audit", "assembled_report"])
def test_director_audit_failure_preserves_the_entire_dispatch_request(monkeypatch, form, fault):
    from app.services import video_director_plan

    ctx = {"reference_form_override": form}
    expected = _ref_form_requests(monkeypatch, ctx)
    assert expected and expected[0]["video_request"]["submit"]["prompt"]

    with monkeypatch.context() as patch:
        patch.setattr(video_director_plan, "video_director_audit", lambda *args, **kwargs: {})
        emitted: list[tuple[str, dict]] = []
        assert _ref_form_requests(patch, ctx, emitted=emitted) == expected
        assert "illustration.video_director_audit" not in [event for event, _ in emitted]

    def failed_audit(*args, **kwargs):
        raise RuntimeError("simulated audit fault")

    if fault == "plan_audit":
        monkeypatch.setattr(video_director_plan, "video_director_audit", failed_audit)
    else:
        monkeypatch.setattr(asc, "_assembled_director_report", failed_audit)
    emitted.clear()
    assert _ref_form_requests(monkeypatch, ctx, emitted=emitted) == expected
    audit, = [data for event, data in emitted if event == "illustration.video_director_audit"]
    assert audit["status"] == "error"
    assert audit["error_type"] == "RuntimeError"
    assert audit["sequence_id"] == expected[0]["shot_sequence_id"]


@pytest.mark.parametrize("form", ["local", "cloud"])
def test_director_audit_preserves_paragraphs_cast_and_assembled_beats(monkeypatch, form):
    opening, closing = "腓特烈走到窗边。", "她拉起窗帘。"
    prose = f"{opening}\n\n{closing}"
    anchor = {
        "anchor": opening, "clip_end": closing, "image_timing": "first",
        "paragraphs": [0, 1], "subjects": ["腓特烈"], "shot_type": "cut",
        "video_beats": [
            {"source": sentence, "video_action": sentence, "framing": "中景",
             "camera_position": "窗侧", "camera_motion": "固定", "duration_s": 3}
            for sentence in (opening, closing)
        ],
    }
    emitted: list[tuple[str, dict]] = []
    requests = _ref_form_requests(monkeypatch, {
        "reference_form_override": form, "illustration_anchor_intents": [anchor],
    }, text=prose, emitted=emitted)
    request, = requests
    audit, = [data for event, data in emitted if event == "illustration.video_director_audit"]
    assert audit["paragraph_coverage"]["total"] == audit["paragraph_coverage"]["covered"] == 2
    assert audit["source_verification"]["inside"] == 2
    assert audit["shots"][0]["paragraphs"] == [0, 1]
    assert audit["shots"][0]["subjects"] == ["腓特烈"]
    assert audit["assembled"]["shots"][0]["subjects"] == request["shot_characters"] == ["腓特烈"]
    assert audit["assembled"]["explicit_beat_count"] == len(request["scene_spec"]["shot_video_beats"]) == 2


@pytest.mark.parametrize("form", ["local", "cloud"])
def test_director_config_plans_once_and_preserves_raw_requests(monkeypatch, form):
    import json
    from copy import deepcopy

    from app.services.agent_request_context import LOCAL_VIDEO_DIRECTOR
    from app.services.video_director_model import KLING_PROFILE, VideoDirectorConfig

    opening, closing = "腓特烈扶住窗框。", "她拉起窗帘。"
    prose = f"{opening}\n\n{closing}"
    actions = ["左手扶住窗框", "右手拉起窗帘"]
    results = ["左手贴在窗框上", "窗帘升到窗沿"]
    anchors = [{
        "anchor": source, "clip_end": source, "image_timing": "first", "paragraphs": [index],
        "subjects": ["腓特烈"], "shot_type": "cut", "video_beats": [{
            "source": source, "description": source, "framing": "中景", "camera_position": "窗侧",
            "camera_motion": "固定", "duration_s": 3, "sound_cue": "衣料摩擦",
            "focus": "窗框边沿",
        }],
    } for index, source in enumerate((opening, closing))]
    ctx = {
        "reference_form_override": form, "illustration_anchor_intents": anchors,
        "appearance_source": "worldbook", "_illustration_visual_profiles": (
            "腓特烈：【外貌】银灰短发；【生平】禁止外发的设定\n"
            "另一人：【外貌】绿色眼睛"
        ),
    }
    original = _ref_form_requests(monkeypatch, ctx, text=prose)
    assert len(original) == 2
    calls = []

    def generate(base, key, model, messages, **kwargs):
        calls.append((base, key, model, kwargs["retries"]))
        assert all(value not in messages[1]["content"] for value in (
            "腓特烈", "另一人", "绿色眼睛", "禁止外发的设定",
        ))
        evidence = json.loads(messages[1]["content"])["shots"]
        assert len(evidence) == 2
        assert evidence[0]["beats"][0]["focus"] == "窗框边沿"
        assert "银灰短发" in evidence[0]["visual_context"]["characters"][0]["appearance"]
        return json.dumps({"beats": [
            {"shot_index": shot["shot_index"], "beat_index": beat["beat_index"],
             "sources": beat["sources"], "video_action": actions[index] + "。",
             "visible_result": results[index] + "。", "environment": "窗沿" if index == 1 else "",
             "continuity": "银灰短发" if index == 0 else ""}
            for index, shot in enumerate(evidence) for beat in shot["beats"] if beat["editable"]
        ]}, ensure_ascii=False)

    monkeypatch.setattr(asc._llm, "chat_messages", generate)
    emitted: list[tuple[str, dict]] = []
    configured = {**ctx, LOCAL_VIDEO_DIRECTOR: VideoDirectorConfig(
        "https://director.example", "fixture-key", "director-only", video_profile=KLING_PROFILE,
    )}
    directed = _ref_form_requests(monkeypatch, configured, text=prose, emitted=emitted)
    assert calls == [("https://director.example", "fixture-key", "director-only", 1)]
    for index, (before, after) in enumerate(zip(original, directed, strict=True)):
        prompt = after["video_request"]["submit"]["prompt"]
        assert actions[index] in prompt and results[index] in prompt
        assert prompt != before["video_request"]["submit"]["prompt"]
        restored = deepcopy(after)
        restored["video_request"]["submit"]["prompt"] = before["video_request"]["submit"]["prompt"]
        assert any("分镜信息过稀" in warning for warning in before["video_request"]["warnings"])
        assert not any("分镜信息过稀" in warning for warning in after["video_request"]["warnings"])
        restored["video_request"]["warnings"] = before["video_request"]["warnings"]
        if form == "local":
            assert prompt.index("机位:") < prompt.index("动作:") < prompt.index("可见结果:") < prompt.index("音效:")
            assert "图片2" not in prompt and "结尾保持" in prompt and "。" + "." not in prompt
            assert "焦点: 窗框边沿" in prompt
            assert ("环境: 窗沿" in prompt) is bool(index)
            video = after["video_request"]
            expected_sections = ["参考图", "0–3s", "结尾"] if index else ["参考图", "起帧延续", "0–3s", "结尾"]
            assert video["prompt_sections"] == expected_sections
            assert ("起帧延续: 银灰短发" in prompt) is (index == 0)
            assert "下游链补挂成帧" in video["reference_binding"]["图片1"]
            for key in ("prompt_sections", "reference_binding"):
                restored["video_request"][key] = before["video_request"][key]
        else:
            assert "结尾保持" not in prompt
        assert restored == before
    audit, = [data for event, data in emitted if event == "illustration.video_director_audit"]
    assert audit["fallback_rate"]["video_action_present"] == 2
    expected_profile = ("ok", "") if form == "local" else ("fallback", "scene_reference")
    assert [(data["status"], data["reason"]) for event, data in emitted
            if event == "illustration.video_director_profile"] == [expected_profile] * 2

    def broken(*args, **kwargs):
        raise RuntimeError("fixture-key")

    monkeypatch.setattr(asc._llm, "chat_messages", broken)
    emitted.clear()
    assert _ref_form_requests(monkeypatch, configured, text=prose, emitted=emitted) == original
    fallback, = [data for event, data in emitted if event == "illustration.video_director"]
    assert fallback == {"status": "fallback", "reason": "model", "error_type": "RuntimeError"}

    malformed_calls = 0

    def malformed(*args, **kwargs):
        nonlocal malformed_calls
        malformed_calls += 1
        return '{"beats":[]}'

    monkeypatch.setattr(asc._llm, "chat_messages", malformed)
    emitted.clear()
    assert _ref_form_requests(monkeypatch, configured, text=prose, emitted=emitted) == original
    assert malformed_calls == 2
    fallback, = [data for event, data in emitted if event == "illustration.video_director"]
    assert fallback == {
        "status": "fallback", "reason": "repair", "error_type": "ValueError",
        "failed_checks": ["director_output"], "error_code": "incomplete_director_plan",
    }

    from app.services.video_director_model import repo_meta

    monkeypatch.setattr(repo_meta, "load_user_state", lambda: {"settings": {
        "videoDirectorModel": "off", "chatModels": [{
            "id": "off", "enabled": False, "baseUrl": "https://director.example", "modelName": "off",
        }],
    }})
    emitted.clear()
    assert _ref_form_requests(monkeypatch, {**ctx, LOCAL_VIDEO_DIRECTOR: True}, text=prose, emitted=emitted) == original
    fallback, = [data for event, data in emitted if event == "illustration.video_director"]
    assert fallback == {"status": "fallback", "reason": "configuration"}


@pytest.mark.parametrize("with_room", [False, True])
def test_scene_linked_audit_counts_bound_references_and_fallback_beat(monkeypatch, tmp_path, with_room):
    room_image = tmp_path / "room.png"
    room_image.write_bytes(b"fixture")
    scene_refs = {"scene-0": {"status": "reused", "image_path": str(room_image)}} if with_room else {}
    emitted: list[tuple[str, dict]] = []
    requests = _ref_form_requests(monkeypatch, {"reference_form_override": "cloud"},
                                  scene_refs=scene_refs, emitted=emitted)
    request, = requests
    audit, = [data for event, data in emitted if event == "illustration.video_director_audit"]
    assert audit["beat_count"] == 0
    assert audit["assembled"]["explicit_beat_count"] == len(request["scene_spec"]["shot_video_beats"]) == 1
    assert audit["assembled"]["reference_image_count"] == len(request["video_request"]["submit"]["images"]) == int(with_room)
    assert audit["assembled"]["shots"][0]["reference_status"] == ("bound" if with_room else "missing")
    assert audit["reference_alignment"]["planned_image_key_count"] == 1
    assert "with_image" not in audit["reference_alignment"]


def test_scene_linked_dispatch_uses_room_and_wardrobe_sheet_directly(monkeypatch, tmp_path):
    scene_image = tmp_path / "room.png"
    sheet_image = tmp_path / "wardrobe-sheet.png"
    for path in (scene_image, sheet_image):
        path.write_bytes(b"fixture")
    start = "腓特烈穿着蓝外套站在仓库侧门。"
    ending = "腓特烈换上灰衬衫，沿红毯步行到高台。"
    room_layout = "仓库里，红毯从侧门一直铺到中央高台的木阶。"
    anchor = {
        "anchor": start, "clip_end": ending, "locale": "仓库", "subjects": ["腓特烈"],
        "image_timing": "at", "image_source": ending, "image_facts": ["old frame"],
        "video_beats": [
            {"source": start, "video_action": start, "duration_s": 2, "framing": "中景"},
            {"source": ending, "video_action": ending, "duration_s": 4, "framing": "全景", "cut": True,
             "camera_position": "侧门内朝高台", "focus": "红毯上的行进方向"},
        ],
    }
    sheet = {
        "name": "腓特烈", "is_sheet": True, "used_index": 1,
        "variants": [{"index": 1, "source_text": "蓝外套"}, {"index": 2, "source_text": "灰衬衫"}],
    }
    emitted: list[tuple[str, dict]] = []
    request = _ref_form_requests(
        monkeypatch, {"reference_form_override": "cloud", "illustration_anchor_intents": [anchor]},
        text=room_layout + start + ending, emitted=emitted,
        scene_refs={"scene-0": {"status": "skipped", "image_path": str(scene_image), "layout": [
            "red carpet from the side door to the steps of the central platform",
            "ceramic vase on the worktable beside the side door",
        ]}},
        character_refs={"scene-0:腓特烈": {"status": "generated", "image_path": str(sheet_image),
                                        "wardrobe_sheet": sheet}},
    )[0]
    submit = request["video_request"]["submit"]
    assert request["scene_spec"]["scene_linked"] is True
    assert request["shot_reference_form"] == "cloud"
    assert "shot_image_time_s" not in request
    assert "image_mode" not in request["scene_spec"]
    assert "shot_image_references" not in request
    assert request["shot_character_refs"][0]["base_image"] == str(sheet_image)
    assert submit["images"] == [str(scene_image), str(sheet_image)]
    audit, = [data for event, data in emitted if event == "illustration.video_director_audit"]
    assert audit["assembled"]["reference_image_count"] == len(submit["images"])
    assert audit["assembled"]["shots"][0]["reference_image_count"] == 2
    assert "图片1=空间参考（仓库）" in submit["prompt"]
    assert "red carpet from the side door to the steps of the central platform" in submit["prompt"]
    assert "ceramic vase on the worktable beside the side door" in submit["prompt"]
    assert "图片2=" in submit["prompt"] and "第 1 套=蓝外套；第 2 套=灰衬衫" in submit["prompt"]
    assert "角色状态参考图，沿用人物外貌与所选服装" in submit["prompt"]
    assert "当下衣着、姿势与所在场景以图片1为准" not in submit["prompt"]
    opening_line = next(line for line in submit["prompt"].splitlines() if line.startswith("0–2s｜"))
    assert "中景" in opening_line and "第 1 套" in opening_line
    assert "2–6s｜硬切" in submit["prompt"]
    assert "侧门内朝高台" in submit["prompt"] and "看清：红毯上的行进方向" in submit["prompt"]
    assert "从左往右第 1 套" in submit["prompt"] and "从左往右第 2 套" in submit["prompt"]
    assert "首帧" not in submit["prompt"] and "对齐图片1" not in submit["prompt"]


def test_scene_linked_wardrobe_builds_the_sheet_from_story_and_carries_the_new_outfit(monkeypatch, tmp_path):
    from app.services import character_reference, scene_reference, shot_references, wardrobe_sheet

    room = tmp_path / "room.png"
    base = tmp_path / "base.png"
    for image_file in (room, base):
        Image.new("RGB", (48, 64)).save(image_file)
    monkeypatch.setattr(shot_references, "_settings", lambda *_: (
        {}, {"characterLoras": {"腓特烈": {"baseImage": str(base)}}},
    ))
    monkeypatch.setattr(scene_reference, "generate_scene_reference", lambda card, **_:
                        scene_reference.SceneReferenceResult(card["scene_key"], "skipped", str(room)))
    requests = []

    def render(card, *, prompt, out_dir, filename, **_):
        assert card["identity"]["base_image"] == str(base)
        assert any(outfit in prompt for outfit in ("白色礼服", "黑色礼服"))
        requests.append((filename, card["state_hash"]))
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / filename
        Image.new("RGB", (48, 64), "white" if "白色礼服" in prompt else "black").save(path)
        return character_reference.CharacterReferenceResult(card["name"], card["scene_key"], "generated", str(path))

    monkeypatch.setattr(character_reference, "generate_character_reference", render)
    start = "腓特烈穿着白色礼服站在仓库侧门。"
    changing = "腓特烈换上黑色礼服。"
    ending = "她把箱子放在地上。"
    anchor = {
        "anchor": start, "clip_end": ending, "locale": "仓库", "subjects": ["腓特烈"],
        "image_timing": "scene",
        "video_beats": [{"source": line, "video_action": line, "duration_s": 2}
                        for line in (start, changing, ending)],
    }
    request = _ref_form_requests(
        monkeypatch, {"reference_form_override": "cloud", "illustration_anchor_intents": [anchor],
                      "output_dir": str(tmp_path)},
        base_image=base, text=start + changing + ending, stub_refs=False,
    )[0]
    submit = request["video_request"]["submit"]
    assert len(requests) == 2 and requests[0] != requests[1]
    assert submit["images"][0] == str(room)
    assert len(submit["images"]) == 2 and Path(submit["images"][1]).is_file()
    with Image.open(submit["images"][1]) as image:
        assert image.width == 2 * 480 + wardrobe_sheet.SEPARATOR_PX
        assert image.getpixel((200, 400))[:3] == (255, 255, 255)
        assert image.getpixel((700, 400))[:3] == (0, 0, 0)
    assert "从左往右：第 1 套=白色礼服；第 2 套=黑色礼服" in submit["prompt"]
    first, change, following = [line for line in submit["prompt"].splitlines() if "s｜" in line]
    assert "图片2从左往右第 1 套（白色礼服）" in first and "黑色礼服" not in first
    assert "本拍开始时用图片2从左往右第 1 套（白色礼服）" in change
    assert "换装后用图片2从左往右第 2 套（黑色礼服）" in change
    assert "图片2从左往右第 2 套（黑色礼服）" in following and "白色礼服" not in following


def test_scene_linked_splits_verified_spaces_and_reuses_the_return_location(monkeypatch, tmp_path):
    opening = "腓特烈站在瀑布外的石滩，纵身穿过水幕。"
    crossing = "她踏上洞内的铁板桥，桥下流水冲过石缝。"
    inside = "她走进石房，石灶和石床立在洞壁旁。"
    returning = "她跳回瀑布外的石滩，把消息告诉伙伴。"
    subtitles = ("瀑布外石滩", "洞内铁板桥", "洞内石房", "瀑布外石滩")
    beats = [
        {"source": line, "video_action": line, "locale": "花果山/" + space, "duration_s": 3}
        for line, space in zip((opening, crossing, inside, returning), subtitles, strict=True)
    ]
    anchor = {"anchor": opening, "clip_end": returning, "locale": beats[0]["locale"],
              "image_timing": "scene", "subjects": ["腓特烈"], "video_beats": beats}
    paths = [tmp_path / name for name in ("outside.png", "bridge.png", "stone-room.png")]
    for path in paths:
        path.write_bytes(b"fixture")
    requests = _ref_form_requests(
        monkeypatch, {"reference_form_override": "cloud", "illustration_anchor_intents": [anchor]},
        text=opening + crossing + inside + returning,
        scene_refs={f"scene-{index}": {"status": "generated", "image_path": str(path)}
                    for index, path in enumerate([*paths, paths[0]])},
    )
    assert [request["shot_locale"] for request in requests] == [beat["locale"] for beat in beats]
    submits = [request["video_request"]["submit"] for request in requests]
    assert [payload["images"][0] for payload in submits] == [str(path) for path in [*paths, paths[0]]]
    assert "踏上洞内的铁板桥" in submits[1]["prompt"] and "石灶" not in submits[1]["prompt"]
    assert "石灶和石床" in submits[2]["prompt"] and "桥下流水" not in submits[2]["prompt"]


def test_scene_linked_missing_room_does_not_claim_any_reference(monkeypatch):
    request = _ref_form_requests(
        monkeypatch, {"reference_form_override": "cloud"},
        scene_refs={"scene-0": {"status": "failed", "image_path": ""}},
    )[0]
    assert request["scene_spec"]["scene_linked"] is True
    assert request["shot_scene_reference"]["status"] == "failed"
    assert request["video_request"]["submit"]["images"] == []
    assert "图片1=" not in request["video_request"]["submit"]["prompt"]
    assert "场景参考图未就绪" in request["video_request"]["warnings"]


def test_storyboard_first_image_and_video_follow_same_evidenced_viewpoints(monkeypatch):
    opening = "腓特烈背后，抽屉悄悄打开。"
    ending = "腓特烈抬眼看见窗边的灯亮了。"
    text = opening + ending
    request = _ref_form_requests(monkeypatch, {
        "user_name": "腓特烈", "illustration_viewpoint": "first_person",
        "illustration_anchor_intents": [{
            "anchor": opening, "clip_end": ending, "image_timing": "first", "shot_type": "cut",
            "subjects": ["腓特烈"], "video_beats": [
                {"source": opening, "viewpoint": "pov", "video_action": "她背后的抽屉打开", "duration_s": 3},
                {"source": ending, "viewpoint": "pov", "pov_source": ending,
                 "video_action": "窗边的灯亮了", "duration_s": 3},
            ],
        }],
    }, text=text)[0]
    spec = request["scene_spec"]
    assert spec["viewpoint"] == "third_person"
    assert [beat["viewpoint"] for beat in spec["shot_video_beats"]] == ["observer", "pov"]
    assert spec["shot_video_beats"][1]["cut"] is True
    prompt = request["video_request"]["submit"]["prompt"]
    assert "0–3s｜第三人称" in prompt
    assert "3–6s｜硬切；第一人称" in prompt


def test_cloud_omitted_location_continues_previous_visible_story_room(monkeypatch):
    request = _ref_form_requests(monkeypatch, {
        "reference_form_override": "cloud",
        "history": [{"role": "assistant", "content": (
            "<content>林家的厨房里，靠墙放着冰箱。</content>"
        )}],
    })[0]
    assert request["shot_locale"] == "林家/厨房"
    assert request["scene_spec"]["scene_facts"]["location_identity"] == "林家/厨房"


def test_scene_linked_reference_capacity_keeps_room_in_first_slot(monkeypatch, tmp_path):
    room = tmp_path / "room.png"
    role = tmp_path / "role.png"
    for image in (room, role):
        image.write_bytes(b"fixture")
    request = _ref_form_requests(
        monkeypatch, {"reference_form_override": "cloud"}, caps={"scene_reference_slots": 1},
        scene_refs={"scene-0": {"status": "generated", "image_path": str(room)}},
        character_refs={"scene-0:腓特烈": {"status": "generated", "image_path": str(role)}},
    )[0]
    submit = request["video_request"]["submit"]
    assert submit["images"] == [str(room)]
    assert request["shot_missing_character_refs"] == ["腓特烈"]
    assert "图片2=" not in submit["prompt"]


def test_丢弃参考图必须留痕不静默(monkeypatch):
    """剪掉声明是对的，但必须能回答「为什么这轮没有角色参考图」——否则下次又当成 bug 查。"""
    emitted: list[tuple] = []
    request = _ref_form_requests(monkeypatch, {"chat_key": "k"}, emitted=emitted)[0]
    notes = [kw for event, kw in emitted if event == "illustration.reference_form"]
    assert notes, "必须报生效形态"
    note = notes[0]
    assert note.get("form") == "local"
    assert note.get("source") == "auto"
    assert note.get("refs_wired") is False, "必须写明本模式参考图上传未接线"
    assert note.get("refs_wired_reason") == "form_local_img1_only", "降级原因不许留空"
    assert request["shot_characters"], "留痕的 cast 要有非零对象，否则下条断言恒真"
    assert note.get("cast") == len(request["shot_characters"]), "留痕要能回答「本来该有几张」"


def test_firstlast模式_参考图声明零回归():
    """⛔ 本刀只闸 shots：firstlast 前端真会上传参考图，声明必须逐字保留。"""
    from app.services import video_prompt as vp

    spec = {"narrative": "她走到沙发前坐下。", "actors": ["腓特烈"],
            "role_refs": ["腓特烈"], "rating": "sfw"}
    request = vp.build_video_request(
        mode="firstlast", spec=spec, video_config={"base_url": "http://x", "model": "h3"},
        preset={}, first_frame="a.png", last_frame="b.png",
        caps={"supports_last_frame": True, "reference_slots": 3, "duration": 6},
    )
    assert REF_DECL in request["submit"]["prompt"], "firstlast 的角色参考图声明被误闸"


def test_云端分镜角色参考不受本地视频模板槽位裁剪(monkeypatch, tmp_path):
    """云端 API 按 images 数组提交，本地模板没有参考槽也不能把 role_refs 剪空。"""
    base_image = tmp_path / "base.png"
    scene_image = tmp_path / "scene.png"
    state_image = tmp_path / "state.png"
    for path in (base_image, scene_image, state_image):
        path.write_bytes(b"fixture")
    emitted: list[tuple[str, dict]] = []
    requests = _ref_form_requests(
        monkeypatch,
        {"reference_form_override": "cloud", "template_disabled_slots": ["video"]},
        caps={"duration": 6, "reference_slots": 0}, emitted=emitted,
        base_image=str(base_image),
        scene_refs={"scene-0": {"status": "skipped", "image_path": str(scene_image)}},
        character_refs={"scene-0:腓特烈": {"status": "generated", "image_path": str(state_image)}},
    )
    request = requests[0]
    assert request["video_request"]["submit"]["images"] == [str(scene_image), str(state_image)]
    assert "角色状态参考图" in request["video_request"]["submit"]["prompt"]
    material = next(kw for event, kw in emitted if event == "illustration.reference_material")
    assert material["refs_wired"] is True
    assert material["roles"] == [{"name": "腓特烈", "image_index": 2}]
    summary = next(kw for event, kw in emitted
                   if event == "illustration.reference_material_summary")
    assert summary["scene_refs"] == {"scene-0": "skipped"}
    assert summary["character_refs"] == {"scene-0:腓特烈": "generated"}
    shot = next(kw for event, kw in emitted
                if event == "illustration.shot_plan" and kw.get("status") == "ok")["shots"][0]
    assert {"shot_index", "shot_type", "framing", "duration_s"} <= set(shot)


def test_reference_wiring按形态通道与角色底图判断():
    """T175：cloud 分镜由 API images 提交，不依赖 ComfyUI 视频模板参考槽。"""
    from app.services import scene_illustration as si

    assert si.reference_wiring(
        "local", video_mode="firstlast", reference_slots=3, role_refs=["腓特烈"],
    ) == (False, "form_local_img1_only")
    assert si.reference_wiring(
        "cloud", video_mode="shots", reference_slots=0, role_refs=["腓特烈"],
        video_channel="cloud",
    ) == (True, "")
    assert si.reference_wiring(
        "cloud", video_mode="shots", reference_slots=0, role_refs=["腓特烈"],
    ) == (False, "video_template_no_reference_slots")
    assert si.reference_wiring(
        "cloud", video_mode="firstlast", reference_slots=0, role_refs=["腓特烈"],
        video_channel="cloud",
    ) == (False, "video_template_no_reference_slots")
    assert si.reference_wiring(
        "cloud", video_mode="firstlast", reference_slots=3, role_refs=[],
    ) == (False, "no_reference_assets")
    assert si.reference_wiring(
        "cloud", video_mode="firstlast", reference_slots=3, role_refs=["腓特烈"],
    ) == (True, "")


# ── T4：本场空间事实（第 162 刀）────────────────────────────────────────────

def test_每镜带上本场scene_facts且不进提示词(monkeypatch):
    """`scene_spec["scene_facts"]` 是 T5 的唯一前置管道：每帧都能拿到本场事实。

    ⚠ 只读引用：**不许进提示词**（`_scene_for_model`/`_scene_for_facts` 会丢本键），
    `scene_anchor` 字符串一字不动。这里锁「接上了」＋「prompt 里没有它」。
    """
    anchors = [
        {**_anchor("她站在门口。", original=0), "scene_key": "scene-0",
         "subjects": ["甲"]},
        # 「走出门外，停在走廊里」＝隐含换场（第 151 刀 `_space_exit_cue`）⇒ 真的拆出 scene-1
        {**_anchor("她走出门外，停在走廊里。", original=1), "scene_key": "scene-1",
         "subjects": ["乙"]},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t162",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 12,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **kwargs):
        anchor = str(kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": [], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {"narrative": target["requested_anchor"], "actors": [], "rating": "sfw",
                "aspect_ratio": "2:3", "composition": "中景"}

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {"prompt": f"img-{target['requested_anchor']}", "motion": motion,
                "actors": [], "anchor": target["requested_anchor"],
                "scene_spec": scene_spec,
                "video_config": {"base_url": "http://x", "model": "h3",
                                 "size": "2:3", "proxy": ""}}

    # 换场判据读的是 `clean`（正文），必须与锚点句同源，否则拆不出 scene-1。
    text = "她站在门口。\n\n她走出门外，停在走廊里。"

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _c, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    requests = asc.build_shot_requests(
        ctx, "r1", None, text, {"visible_story": text}, pool,
        primary_motion=1, user_text="",
    )

    facts = requests[0]["scene_spec"]["scene_facts"]
    assert facts["scene_key"] == "scene-0"
    assert facts["actors_present"] == ["甲"]
    # 两个场景各自独立（防串味）：另一场只有乙
    assert requests[1]["scene_spec"]["scene_facts"]["scene_key"] == "scene-1"
    assert requests[1]["scene_spec"]["scene_facts"]["actors_present"] == ["乙"]
    # 不进提示词
    assert "scene_facts" not in requests[0]["prompt"]
    assert "actors_present" not in requests[0]["prompt"]


def test_C三层数目守恒_计划派发trace与丢槽告警(monkeypatch):
    """第 167 刀（C）：计划 items / illustrate_request / trace slot 三层同数。

    源锚点 4 个：精确 establish、精确 cut、近似复制 establish（幽灵）、正文不存在的幻觉
    锚点。C 在计划层去重幽灵 + 丢幻觉槽 ⇒ 三层都应是 2；每个被丢锚点恰好一条告警。
    """
    from app.services import (
        agency_illustration_actors,
        roleplay_turn,
        run_trace,
        shot_plan,
    )

    first = "旧仓库的木门被拆掉了一半，剩下的门框上缠着白纱，海风灌进来。"
    second = "她推门走进来，站在红毯上。"
    story = f"{first}\n\n{second}"
    anchors = [
        {**_anchor(first, "establish", original=0)},
        {**_anchor(second, "cut", original=1)},
        {**_anchor(first.replace("白纱", "白布"), "establish", original=2)},
        {**_anchor("正文完全没有这句幻觉锚点。", "cut", original=3)},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t167",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 10,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, **_kwargs):
        anchor = str(_kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": [], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, _clean, _sig, _pool, target):
        return {
            "narrative": target["requested_anchor"],
            "protected_narrative": target["requested_anchor"],
            "actors": [], "rating": "sfw", "aspect_ratio": "2:3", "composition": "中景",
        }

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
    monkeypatch.setattr(asc.run_trace, "emit", lambda *_a, **_k: None)

    captured: list = []
    original_plan = shot_plan.build_shot_plan

    def capture_plan(*args, **kwargs):
        plan = original_plan(*args, **kwargs)
        captured.append(plan)
        return plan

    monkeypatch.setattr(shot_plan, "build_shot_plan", capture_plan)
    events: list[dict] = []
    monkeypatch.setattr(
        run_trace, "emit",
        lambda _ctx, event, **data: events.append({"event": event, **data}),
    )

    requests = asc.build_shot_requests(
        ctx, "r1", None, story, {"visible_story": story},
        pool, primary_motion=1, user_text="",
    )
    plan = captured[-1]

    illustrate_request = dict(requests[0])
    illustrate_request["extra_requests"] = requests[1:]
    draft = roleplay_turn.TurnFinalization(
        ctx={"repo_id": "r1", "turn_id": "t167"}, text=story,
        trace=[], streamed=True, reply=story, deps=object(), turn=1,
        affinity=0, lost=False,
    )
    hooks = roleplay_turn.TurnFinalizationHooks(
        writeback=lambda _draft, _rag: (story, [], illustrate_request, {}),
        apply_output=lambda reply: reply,
        anchor_offset=agency_illustration_actors._illustration_anchor_offset,
        emit_ready=lambda _ctx, _result: True,
        maintain=lambda *_args: None,
    )
    result = roleplay_turn.finalize_turn(draft, hooks)
    recs = result["illustrate_recs"]

    slot_events = [
        event for event in events
        if event["event"] == "illustration.slot" and event.get("slot_id")
    ]
    drop_warnings = [
        warning for warning in plan.warnings
        if "去重" in warning or "定位失败" in warning
    ]
    trace_drop_warnings = [
        event for event in events
        if event["event"] == "illustration.shot_plan"
        and event.get("status") == "warning"
        and ("去重" in str(event.get("warning")) or "定位失败" in str(event.get("warning")))
    ]

    assert len(plan.items) == 2
    assert len(plan.items) == len(requests) == len(recs) == len(slot_events)
    assert len(drop_warnings) == 2
    assert len(trace_drop_warnings) == 2
    assert len({str(event.get("warning")) for event in trace_drop_warnings}) == 2


# ── T178：分镜模式下每镜的 anchor_override 必须优先于整轮 plan ──────────────

def test_T178_anchor_override不依赖plan为空():
    """分镜模式恒有 plan；每镜的 anchor_override 必须独立生效。

    旧实现 `if anchor_override and not character_encounter and not plan:` 把「调用方指定锚点」
    这条支路锁死在「没有整轮计划」的情况 ⇒ 分镜每镜的锚点全被丢弃，21 镜共用同一个
    （真机实测：每镜入画块都是同一段 132 字，全部压在开场那句上）。

    这里按**源码形态**锁：该分支条件里不得再出现 `not plan`。
    （行为级断言需要把 `_wb_comfy_scene_target` 的全部依赖都桩住，成本远大于收益；
     该函数的输出另有 t175/t178 的集成锁覆盖。）
    """
    import inspect

    source = inspect.getsource(asc._wb_comfy_scene_target)
    line = next(
        (ln.strip() for ln in source.splitlines()
         if ln.strip().startswith("if anchor_override")),
        "",
    )
    assert line, "找不到 anchor_override 的分支条件"
    assert "not plan" not in line, (
        "anchor_override 分支不得再依赖 plan 为空（分镜模式恒有 plan）：" + line
    )


def test_build_shot_requests_可见正文穿透分镜与导演审计(monkeypatch):
    visible = "林夏从柜台前迈步。\n\n她单膝跪地。\n\n林夏右手按在台灯开关处。"
    raw = (
        "\n\n<status>\n[在场] 林夏\n[所在] 旧钟表铺\n[好感] 林夏：10\n</status>\n\n"
        f"<content>  \n{visible}\n\n</content>"
    )
    anchors = [
        {**_anchor("林夏从柜台前迈步。", original=0), "paragraphs": [0], "score": 50},
        {**_anchor("她单膝跪地。", original=1), "paragraphs": [1], "score": 50},
        {**_anchor("林夏右手按在台灯开关处。", original=2), "paragraphs": [2], "score": 50},
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "p8-visible",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 15,
    }
    pool = {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
            "request_actors": [], "request_appearance": ""}
    seen_clean: list[str] = []

    def fake_target(_ctx, _repo, _plan, clean, _sig, _pool, **_kwargs):
        seen_clean.append(clean)
        anchor = str(_kwargs.get("anchor_override") or "")
        return {
            "requested_anchor": anchor, "request_prompt": f"img-{anchor}",
            "request_actors": [], "motion": 1, "plan_retargeted": False,
        }

    def fake_scene_spec(_ctx, _repo, _plan, clean, _sig, _pool, target):
        seen_clean.append(clean)
        return {"narrative": target["requested_anchor"], "actors": [], "rating": "sfw",
                "aspect_ratio": "2:3", "composition": "中景"}

    def fake_profile(_ctx, _plan, scene_spec, _retargeted):
        return dict(scene_spec)

    def fake_env(_ctx, _plan, _sig, target, scene_spec, *, motion):
        return {
            "prompt": f"img-{target['requested_anchor']}",
            "motion": motion, "actors": [], "anchor": target["requested_anchor"],
            "scene_spec": scene_spec,
            "video_config": {"base_url": "http://x", "model": "h3", "size": "2:3", "proxy": ""},
        }

    trace: list[tuple[str, dict]] = []
    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", fake_profile)
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _ctx, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", fake_env)
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 5})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda ctx, event, **data: trace.append((event, data)))

    requests = asc.build_shot_requests(
        ctx, "r1", None, raw, {"visible_story": visible}, pool,
        primary_motion=1, user_text="",
    )

    assert len(requests) == 3
    assert seen_clean and all(text == visible for text in seen_clean)
    assert all("<status>" not in text and "<content>" not in text for text in seen_clean)
    audit = next(data for event, data in trace if event == "illustration.video_director_audit")
    assert audit["paragraph_coverage"]["total"] == 3
    assert audit["paragraph_coverage"]["covered"] == 3
    assert audit["paragraph_coverage"]["gaps"] == []
    assert "段落账本有 2 段未覆盖" not in audit.get("issues", [])
