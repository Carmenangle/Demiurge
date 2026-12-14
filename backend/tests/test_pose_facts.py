"""第 149 刀：pose_facts 结构化方位事实（单一属主，2026-11-23 用户定案 A 方案）。

回归背景（真机证据）：正文「…随即两只手撑到地上…臀肉翘起来」与姿势合同「双手放在
臀部上，不得撑地」**同时**进 prompt，且原文在前 ⇒ 模型按叙事先验选手撑地 ⇒ 下一拍
「从背后掰开丝袜」必须先把双手收回来，动作必然断裂；错误在图片层被定格成视频的时间
起点 ⇒ 视频注定不连贯。

本质：同一件事（手在哪）有三个属主、三套坐标系——正文（中文叙事、角色相对坐标）、
判据（中文分句）、图片编译（英文名词短语），中间没有结构化层，也没有仲裁者。

本文件锁：判据合同产出、枚举收敛、英文/中文两个消费面（硬事实＋矛盾分句改写）、
成稿出口剔冲突、视频叙事者肢体同源、亲密轮正文姿势可用性约束，以及缺省零回归。
"""
from __future__ import annotations

from app.services import agency_scene_comfy as asc
from app.services import builtin_agents, pose_facts as pf, scene_illustration, shot_plan
from app.services import shot_audit as sa
from app.services import image_prompt_profiles as profiles
from app.services.agent_graph_roleplay import _rp_build_tail_messages

_POSE = {
    "support": "knees",
    "facing": "away_from_viewer",
    "hands": [{
        "owner": "subject", "relation": "behind_body",
        "target": "own_stockings", "action": "tearing",
    }],
}


# ── ① 枚举收敛：一条口径一个属主 ─────────────────────────────────────────────

def test_normalize收敛枚举并丢弃未知值():
    data = pf.normalize({
        "support": "Knees ",
        "facing": "back to viewer",
        "hands": [
            {"owner": "subject", "relation": "behind", "target": "buttocks",
             "action": None},
            # 完全重复的一条 ⇒ 去重
            {"owner": "subject", "relation": "behind", "target": "buttocks"},
            # 未知值一条不剩 ⇒ 丢弃（宁缺勿猜）
            {"owner": "subject", "relation": "on_the_ceiling", "target": "moon",
             "action": "flying"},
        ],
    })

    assert data["support"] == "knees"
    assert data["facing"] == "away_from_viewer"
    assert data["hands"] == [
        {"owner": "subject", "relation": "behind_body", "target": "own_buttocks"},
    ]


def test_normalize幂等且非法输入零回归():
    assert pf.normalize(None) == {}
    assert pf.normalize("双手在身后") == {}
    assert pf.normalize([1, 2]) == {}
    once = pf.normalize(_POSE)
    assert pf.normalize(once) == once
    # 缺 owner ⇒ 默认 subject（判据只写手部关系时仍可用）
    assert pf.normalize({"hands": [{"relation": "on_floor"}]})["hands"] == [
        {"owner": "subject", "relation": "on_floor"},
    ]


# ── ② 图片编译：英文硬事实（画面坐标系）──────────────────────────────────────

def test_硬事实句带方位且主语先行():
    sentence = pf.hard_fact_sentence(_POSE)

    assert sentence.startswith("This frame's fixed pose facts: ")
    assert "kneeling" in sentence
    assert "her back toward the viewer" in sentence
    # 动作槽必须以 `both hands …` 开头（与 `_ACTION_FACT_LEAD_RE` 同形）
    assert "both hands behind her, tearing her stockings" in sentence


def test_硬事实分组把承重朝向与动作分槽():
    visual, actions = pf.hard_fact_groups(_POSE)

    assert visual == ["kneeling", "her back toward the viewer"]
    assert actions == ["both hands behind her, tearing her stockings"]
    assert pf.hard_fact_groups({}) == ([], [])
    assert pf.hard_fact_sentence({}) == ""


def test_叙事者的手不进图片账本():
    facts = {
        "hands": [
            {"owner": "narrator", "relation": "behind_body",
             "target": "own_stockings", "action": "tearing"},
            {"owner": "subject", "relation": "on_floor"},
        ],
    }

    _, actions = pf.hard_fact_groups(facts)
    assert actions == ["both hands on the floor"]
    assert pf.narrator_limb_facts(facts) == [
        "a pair of hands entering from the lower frame edge, "
        "tearing her stockings from behind",
    ]
    assert pf.narrator_limb_facts({"hands": [{"owner": "subject", "relation": "on_floor"}]}) == []


# ── ③ 成稿出口：剔掉模型复发的冲突英文（pose_finalize）──────────────────────

def test_成稿剔掉与事实冲突的机位与支撑短语():
    facts = {"facing": "away_from_viewer",
             "hands": [{"relation": "behind_body", "target": "own_buttocks"}]}
    draft = (
        "masterpiece, facing the viewer, on all fours, "
        "both hands in front of her body, solo female\n"
        "She kneels, her back arched."
    )

    out = pf.strip_conflicts(draft, facts)

    head, body = out.splitlines()
    assert head == "masterpiece, solo female"
    assert body == "She kneels, her back arched."


def test_成稿JSON与无事实逐字节零回归():
    draft = '{"summary": {"caption": "facing the viewer"}, "items": []}'
    assert pf.strip_conflicts(draft, _POSE) == draft
    prose = "She is facing the viewer."
    assert pf.strip_conflicts(prose, {}) == prose


def test_成稿被剔空时回退原串():
    """冲突占满整稿 ⇒ 不能交付空稿；回退后由正文仲裁/修复链处理。"""
    draft = "facing the viewer"
    assert pf.strip_conflicts(draft, {"facing": "away_from_viewer"}) == draft


def test_pose_finalize挂在成稿收口同一出口():
    scene = {"pose_facts": {"facing": "away_from_viewer"}}
    draft = "masterpiece, facing the viewer, solo female, 8k"

    assert profiles.pose_finalize(draft, scene) == "masterpiece, solo female, 8k"
    # 无事实 ⇒ 逐字节原串（零回归锁）
    assert profiles.pose_finalize(draft, {}) == draft


# ── ④ 正文仲裁：矛盾分句必须改写，不能原文原样进 prompt ─────────────────────

def test_正文仲裁把撑地分句改写成事实短句():
    narrative = "她愣了一下，随即两只手撑到地上，膝盖挪动，把腰塌下去，臀肉翘起来。"
    report: dict = {}

    out = pf.arbitrate_text(narrative, _POSE, report)

    assert "两只手撑到地上" not in out
    assert "双手留在身后抓着自己的丝袜" in out
    # 其余分句逐字保留
    assert "膝盖挪动" in out and "臀肉翘起来" in out
    assert report["rewritten"] == ["随即两只手撑到地上，"]
    assert not report.get("reverted")


def test_正文仲裁同事实已在场时不重复():
    narrative = "双手留在身后抓着自己的丝袜，两只手撑到地上，臀肉翘起来。"
    report: dict = {}

    out = pf.arbitrate_text(narrative, _POSE, report)

    assert "两只手撑到地上" not in out
    assert out.count("双手留在身后抓着自己的丝袜") == 1


def test_正文仲裁无矛盾或空事实时零改动():
    narrative = "她坐在窗边，看着雨。"
    assert pf.arbitrate_text(narrative, _POSE) == narrative
    assert pf.arbitrate_text(narrative, {}) == narrative


# ── ⑤ 判据合同与 scene_spec 接线 ─────────────────────────────────────────────

def test_判据合同要求输出pose_facts():
    assert "pose_facts" in scene_illustration.ANCHOR_INTENT_FIELDS
    contract = scene_illustration.ANCHOR_INTENT_CONTRACT
    for token in ("pose_facts", "support", "facing", "hands", "behind_body"):
        assert token in contract


def test_判据锚点归一化保留合法姿势事实():
    intent = scene_illustration._normalize_anchor_intent({
        "anchor": "她跪趴着，双手伸到身后撕开丝袜。",
        "pose_facts": _POSE,
        "score": 10,
    })

    assert intent["pose_facts"] == _POSE
    # 旧判据没有该字段 ⇒ 空对象（下游逐字节旧行为）
    assert scene_illustration._normalize_anchor_intent(
        {"anchor": "她站着。"})["pose_facts"] == {}


def _scene_spec_args(**target_over):
    target = {
        "request_prompt": "kneeling, reaching out",
        "requested_anchor": "她跪在木地板上，臀肉翘起来。",
        "plan_retargeted": False,
        "scene_narrative": "她愣了一下，随即两只手撑到地上，膝盖挪动，臀肉翘起来。",
        "motion": 0,
        "request_actors": ["甲"],
        "request_appearance": "",
    }
    target.update(target_over)
    return (
        {"prompt_profile": "anima_tags", "appearance_source": "character_card"},
        "repo",
        {},
        target["scene_narrative"],
        {"character_encounter": False, "encounter_narrative": "",
         "wardrobe": "", "locale": "", "image_rating": "nsfw"},
        {"scene_text": target["scene_narrative"], "known": ["甲"]},
        target,
    )


def test_scene_spec仲裁正文并补英文硬事实():
    spec = asc._wb_comfy_scene_spec(*_scene_spec_args(pose_facts=_POSE))

    assert spec["pose_facts"] == _POSE
    narrative = spec["narrative"]
    assert "两只手撑到地上" not in narrative
    assert "双手留在身后抓着自己的丝袜" in narrative
    assert "This frame's fixed pose facts: kneeling; her back toward the viewer" in narrative


def test_scene_spec缺姿势事实时逐字节零回归():
    args = _scene_spec_args()
    spec = asc._wb_comfy_scene_spec(*args)

    assert "pose_facts" not in spec
    assert spec["narrative"] == args[3]
    assert "This frame's fixed pose facts" not in spec["narrative"]


def test_分镜锚点带入pose_facts且旧姿势合同不再叠加(monkeypatch):
    """判据已给 pose_facts ⇒ 第 146 刀的封闭词表合同必须让位（消灭第二个属主）。"""
    calls: list[str] = []
    real_contract = shot_plan.presenting_pose_contract

    def spy(text: str) -> str:
        calls.append(text)
        return real_contract(text)

    monkeypatch.setattr(shot_plan, "presenting_pose_contract", spy)
    # 第 167 刀（C）：锚点必须能在正文定位；用锚点原句，避免被丢槽。
    text = "她跪在木地板上，臀肉翘起来。"
    anchors = [
        {**_anchor("她跪在木地板上，臀肉翘起来。", 0), "pose_facts": _POSE},
        _anchor("她跪在木地板上，臀肉翘起来。", 1),
    ]
    ctx = {
        "illustration_anchor_intents": anchors,
        "turn_id": "t149",
        "shot_fragment_merge_seconds": 0,
        "video_duration_hint": 6,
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
        return {"narrative": target["requested_anchor"], "actors": [],
                "rating": "nsfw", "aspect_ratio": "2:3", "composition": "中景"}

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", fake_scene_spec)
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _c, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env", lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": f"img-{t['requested_anchor']}", "motion": motion,
        "actors": [], "anchor": t["requested_anchor"], "scene_spec": spec,
        "video_config": {"base_url": "http://x", "model": "h3", "size": "2:3", "proxy": ""},
    })
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    requests = asc.build_shot_requests(
        ctx, "r1", None, text,
        {"visible_story": text, "image_rating": "nsfw"}, pool,
        primary_motion=1, user_text="",
    )

    # 首镜有 pose_facts ⇒ 不查旧词表合同；次镜没有 ⇒ 仍走旧合同（零回归）
    assert len(calls) == 1
    assert "【姿势可用性】" not in requests[0]["scene_spec"]["narrative"]
    assert "【姿势可用性】" in requests[1]["scene_spec"]["narrative"]


def test_全局构建把体检blocker并进shot_plan预警(monkeypatch):
    """第 159 刀（T3）：`HAND_OCCUPIED` 必须出现在**真实构建**的告警里。

    过去它只在审阅页可见 ⇒ 构建时没人知道「这一镜注定接不上」。这里跑真实
    `build_shot_requests`（只替换 LLM/Comfy 层），告警走既有 `illustration.shot_plan`
    事件——不新增事件、字段形状不变。
    """
    emitted: list[dict] = []

    def spy_emit(*args, **fields):
        emitted.append({"event": args[1] if len(args) > 1 else "", **fields})

    monkeypatch.setattr(asc.run_trace, "emit", spy_emit)
    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""),
        "request_prompt": "img", "request_actors": [], "motion": 1,
        "plan_retargeted": False,
    })
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda _c, _r, _p, _x, _s, _o, t: {
        "narrative": t["requested_anchor"], "actors": [],
        "rating": "nsfw", "aspect_ratio": "2:3", "composition": "中景",
    })
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _c, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env",
                        lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": "img", "motion": motion, "actors": [],
        "anchor": t["requested_anchor"], "scene_spec": spec,
        "video_config": {"base_url": "http://x", "model": "h3",
                         "size": "2:3", "proxy": ""},
    })
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)

    busy = {"support": "knees", "facing": "away_from_viewer",
            "hands": [{"relation": "on_floor", "target": "floor",
                       "action": "supporting"}]}
    need = {"hands": [{"relation": "behind_body", "target": "own_stockings",
                       "action": "tearing"}]}
    # 第 167 刀（C）：锚点必须能在正文定位；用两句锚点原句。
    text = "她把双手撑在床面上。\n\n她抬手把丝袜撕开。"
    anchors = [
        {**_anchor("她把双手撑在床面上。", 0), "pose_facts": busy},
        {**_anchor("她抬手把丝袜撕开。", 1), "pose_facts": need},
    ]

    asc.build_shot_requests(
        {"illustration_anchor_intents": anchors, "turn_id": "t159",
         "shot_fragment_merge_seconds": 0, "video_duration_hint": 6},
        "r1", None, text,
        {"visible_story": text, "image_rating": "nsfw"},
        {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
         "request_actors": [], "request_appearance": ""},
        primary_motion=1, user_text="",
    )

    warnings = [str(e.get("warning") or "") for e in emitted
                if e["event"] == "illustration.shot_plan"]
    assert any("HAND_OCCUPIED" in text_one for text_one in warnings), warnings
    # 仍走既有事件与字段：status=warning 的逐条文案 + ok 事件的 warnings 数组
    assert any(e["event"] == "illustration.shot_plan" and e.get("status") == "ok"
               and any("HAND_OCCUPIED" in str(w) for w in (e.get("warnings") or []))
               for e in emitted)


# ── ⑫ T6：预设送达必须可定性（第 160 刀）────────────────────────────────────

def test_逐镜编写事件带预设诊断字段(monkeypatch):
    """`preset_delivered=false` 挂了一周没人能定性：事件里只有布尔、没有原因。

    第 160 刀给它补 `preset_error` / `preset_status` / `preset_name`（加字段不新增事件），
    并把 moss 分支丢掉的那份 `_preset_report` 并进 diagnostics。
    """
    emitted: list[dict] = []

    def spy_emit(*args, **fields):
        emitted.append({"event": args[1] if len(args) > 1 else "", **fields})

    monkeypatch.setattr(asc.run_trace, "emit", spy_emit)
    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""),
        "request_prompt": "img", "request_actors": [], "motion": 1,
        "plan_retargeted": False,
    })
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda _c, _r, _p, _x, _s, _o, t: {
        "narrative": t["requested_anchor"], "actors": [],
        "rating": "nsfw", "aspect_ratio": "2:3", "composition": "中景",
    })
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda _c, spec: spec)
    monkeypatch.setattr(asc, "_wb_comfy_illustrate_env",
                        lambda _c, _p, _s, t, spec, *, motion: {
        "prompt": "img", "motion": motion, "actors": [],
        "anchor": t["requested_anchor"], "scene_spec": spec,
        "video_config": {"base_url": "http://x", "model": "h3",
                         "size": "2:3", "proxy": ""},
    })
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)

    def fake_generate(_profile, _scene, _generate_text, **kwargs):
        kwargs["diagnostics"].update({
            "strategy": "direct", "preset_delivered": False,
            "preset_status": "missing_file", "preset_error": "",
        })
        return "authored prompt"

    monkeypatch.setattr(profiles, "generate", fake_generate)

    # 第 167 刀（C）：锚点必须能在正文定位；用锚点原句。
    text = "她把双手撑在床面上。"
    anchors = [_anchor("她把双手撑在床面上。", 0)]
    asc.build_shot_requests(
        {"illustration_anchor_intents": anchors, "turn_id": "t160",
         "shot_fragment_merge_seconds": 0, "video_duration_hint": 6,
         # 逐镜编写只在「非本机端点 + 预设齐备 + 有 chat_*」时启用
         "chat_base": "https://api.example.com/v1", "chat_key": "k",
         "chat_model": "m", "preset_dir": "某/预设目录", "preset_name": "某预设"},
        "r1", None, text,
        {"visible_story": text, "image_rating": "nsfw"},
        {"known": [], "actor_values": [], "absent": [], "climax_paragraph": "",
         "request_actors": [], "request_appearance": ""},
        primary_motion=1, user_text="",
    )

    ok_events = [e for e in emitted
                 if e["event"] == "illustration.shot_profile_llm"
                 and e.get("status") == "ok"]
    assert ok_events, emitted
    event = ok_events[0]
    assert event["preset_delivered"] is False
    assert event["preset_status"] == "missing_file"
    assert event["preset_name"] == "某预设"
    assert event["preset_error"] == ""


def _anchor(anchor: str, original: int, score: int = 10):
    return {"anchor": anchor, "shot_type": "cut", "original_index": original,
            "score": score}


def test_多批帧把姿势事实随锚点下传(monkeypatch):
    """多批派发（第 57 刀）走 anchor_override ⇒ 姿势事实必须随锚点一起下传，
    否则第 2..N 张图退回「无事实」的旧行为（主干修好、旁路漏接）。"""
    received: list[dict] = []

    def fake_target(_ctx, _repo, _plan, _clean, _sig, _pool, *, prompt_override,
                    motion, user_text, anchor_override="", subjects_override=None,
                    pose_facts_override=None, image_facts_override=None):
        received.append({"anchor": anchor_override, "pose": pose_facts_override,
                         "image_facts": image_facts_override})
        return {"request_prompt": "p", "plan_retargeted": False,
                "requested_anchor": anchor_override, "motion": 0}

    monkeypatch.setattr(asc, "_wb_comfy_scene_target", fake_target)
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda *a, **k: {"narrative": "n"})
    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", lambda *a, **k: {})
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda *a, **k: {})
    monkeypatch.setattr(
        asc, "_wb_comfy_illustrate_env",
        lambda _c, _p, _s, target, _spec, *, motion: {
            "prompt": "p", "anchor": target["requested_anchor"], "motion": motion},
    )
    monkeypatch.setattr(asc, "_wb_frames_and_video", lambda *a, **k: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    text = "甲处。\n\n乙处。"
    ctx = {
        "illustration_anchor_intents": [
            {**_anchor("甲处。", 0), "pose_facts": _POSE,
             "image_facts": ["white silk stockings"]},
            _anchor("乙处。", 1, score=90),
        ],
        "illustration_batch_count": 9,
    }

    asc._wb_comfy_extra_requests(
        ctx, "", {}, text, {}, {},
        primary_anchor="乙处。", primary_motion=0,
        prompt_override="", transition_decision="", user_text="",
    )

    assert received == [{
        "anchor": "甲处。", "pose": _POSE,
        "image_facts": ["white silk stockings"],
    }]


def test_全局第一人称筛分在全部事实装配后运行(monkeypatch):
    """审计 §48 的接线锁：筛分必须看到 `image_facts` / `wardrobe_anchor` 与【本帧落点】。

    旧顺序是 scene_spec 之后立刻筛（这些键还没写入）⇒ 账本把下半身补回。这里直接捕获
    筛分入参，锁住「先装配、后筛分」的调用位置。
    """
    seen: list[dict] = []

    def capture(_ctx, spec):
        seen.append({
            "image_facts": list(spec.get("image_facts") or []),
            "wardrobe_anchor": str(spec.get("wardrobe_anchor") or ""),
            "narrative": str(spec.get("narrative") or ""),
        })
        return {}

    monkeypatch.setattr(asc, "_wb_first_person_frame_filter", capture)
    monkeypatch.setattr(asc, "_wb_comfy_scene_target", lambda _c, _r, _p, _x, _s, _o, **kw: {
        "requested_anchor": str(kw.get("anchor_override") or ""),
        "request_prompt": "p", "request_actors": [], "motion": 0,
        "plan_retargeted": False,
    })
    monkeypatch.setattr(asc, "_wb_comfy_scene_spec", lambda *a, **k: {
        "narrative": "她跪在木地板上，臀肉翘起来。",
        "image_facts": ["white silk stockings"],
        "wardrobe_anchor": "腓特烈：白色婚纱，丝袜裆部撕开",
        "viewpoint": "first_person", "actors": [], "rating": "nsfw",
        "aspect_ratio": "2:3", "composition": "近景",
    })
    monkeypatch.setattr(asc, "_wb_comfy_profile", lambda _c, _p, spec, _r: dict(spec))
    monkeypatch.setattr(
        asc, "_wb_comfy_illustrate_env",
        lambda _c, _p, _s, target, spec, *, motion: {
            "prompt": "p", "anchor": target["requested_anchor"], "motion": motion},
    )
    monkeypatch.setattr(asc, "_video_caps_for", lambda _ctx: {"duration": 6})
    monkeypatch.setattr(asc, "_video_skeleton_for", lambda _ctx, _mode: None)
    monkeypatch.setattr(asc.run_trace, "emit", lambda *a, **k: None)

    text = "她跪在木地板上，臀肉翘起来。"
    asc.build_shot_requests(
        {"illustration_anchor_intents": [
            {**_anchor(text, 0), "image_facts": ["white silk stockings"]},
        ], "turn_id": "t150", "shot_fragment_merge_seconds": 0,
         "video_duration_hint": 6},
        "r1", None, text, {"visible_story": text, "image_rating": "nsfw"}, {},
        primary_motion=1, user_text="",
    )

    assert len(seen) == 1
    assert seen[0]["image_facts"] == ["white silk stockings"]
    assert "丝袜" in seen[0]["wardrobe_anchor"]
    assert "【本帧落点】" in seen[0]["narrative"]


def test_碎片合并保留出发锚点的姿势事实():
    previous = {"video_beats": [], "subjects": [], "paragraphs": [],
                "score": 0, "merged_from": [0]}
    current = {"video_beats": [], "subjects": [], "paragraphs": [],
               "score": 0, "original_index": 1, "pose_facts": _POSE}

    shot_plan._merge_anchor_into(previous, current)

    assert previous["pose_facts"] == _POSE


# ── ⑥ 视频链与正文层：同一份事实源 ───────────────────────────────────────────

def test_第一人称视频链消费叙事者的手():
    spec = {
        "viewpoint": "first_person",
        "pose_facts": {"hands": [{
            "owner": "narrator", "relation": "behind_body",
            "target": "own_buttocks", "action": "touching",
        }]},
    }

    facts = asc._narrator_limbs_for_spec(spec, "")
    assert facts == [
        "a pair of hands entering from the lower frame edge, touching her buttocks from behind",
    ]
    assert asc._narrator_limbs_for_spec({**spec, "viewpoint": "third_person"}, "") == []


def test_亲密轮挂载正文姿势可用性约束():
    nsfw = _rp_build_tail_messages({"scene": "nsfw"}, "", [])
    dialogue = _rp_build_tail_messages({"scene": "dialogue"}, "", [])

    contents = [item["content"] for item in nsfw]
    assert builtin_agents.ROLEPLAY_POSE_AVAILABILITY in contents
    assert builtin_agents.ROLEPLAY_POSE_AVAILABILITY not in [
        item["content"] for item in dialogue
    ]


# ── ⑦ 出处闸：判据凭空补的手不许进图片层（第 156 刀 · T1）───────────────────
# 回归背景（真机 #07，`_tmp/shot_plan_v5_154.json`）：正文「她转过去，双膝跪地，上身
# 趴下去，脸贴在床单上，屁股翘得高高的」**一个字没提手**，判据仍输出
# `hands=[{relation: in_front, action: supporting}]` ⇒ 英文硬事实写出
# `both hands in front of her body`，成图手在身前。第 155 刀只在体检层剔除（幻觉照样
# 进图片层）；本刀把同一个闸下沉到判据归一化唯一入口。

_ANCHOR_07 = "她转过去，双膝跪地，上身趴下去，脸贴在床单上，屁股翘得高高的。"
_POSE_07 = {
    "support": "knees",
    "facing": "away_from_viewer",
    "hands": [{"owner": "subject", "relation": "in_front",
               "target": "floor", "action": "supporting"}],
}


def test_出处闸_无手部线索时丢弃全部hands只留承重与朝向():
    assert pf.hands_sourced(_POSE_07, _ANCHOR_07) is False
    assert pf.sourced_only(_POSE_07, _ANCHOR_07) == {
        "support": "knees", "facing": "away_from_viewer",
    }
    # 没有 hands 的姿势事实不需要出处 ⇒ 原样保留（不猜）。
    assert pf.hands_sourced({"support": "knees"}, "") is True
    assert pf.sourced_only({"support": "knees"}, _ANCHOR_07) == {"support": "knees"}


def test_出处闸_有手部线索时保留hands():
    # ① 直写手/指：真机 #08「手指抓进床单里」——有出处，`gripping` 不算占用（第 155 刀）。
    pose_08 = {**_POSE_07, "hands": [{"owner": "subject", "relation": "in_front",
                                      "target": "floor", "action": "gripping"}]}
    assert pf.hands_sourced(pose_08, "她的背整个塌下去，手指抓进床单里。") is True
    assert pf.sourced_only(pose_08, "她的背整个塌下去，手指抓进床单里。") == pose_08
    # ② 只有**手部动词**、没写「手」字：真机 #06「我把项圈拿起来，绕到她颈后扣上」
    #    —— 词表必须覆盖拿/扣，否则会把真实手部事实误丢（第 155 刀的教训）。
    assert pf.hands_sourced(_POSE_07, "我把项圈拿起来，绕到她颈后扣上。") is True
    assert pf.hands_sourced(_POSE_07, "她把丝袜扯到膝盖，弯腰去扶床沿。") is True


def test_出处闸词表在pose_facts单一属主():
    """判据层与体检层必须共用同一张词表：两处各养一张必然漂移。"""
    assert sa.hands_sourced is pf.hands_sourced
    assert not hasattr(sa, "_HAND_CUE_RE"), "体检层不许再留自己的词表"


def test_判据归一化按出处丢弃hands并记report():
    report: dict = {}
    intent = scene_illustration._normalize_anchor_intent(
        {"anchor": _ANCHOR_07, "pose_facts": _POSE_07}, report,
    )

    assert intent["pose_facts"] == {"support": "knees", "facing": "away_from_viewer"}
    assert report["pose_facts_dropped"] == [{
        "anchor": _ANCHOR_07, "hands": _POSE_07["hands"],
    }]


def test_判据归一化有出处或缺事实时不记report():
    sourced: dict = {}
    kept = scene_illustration._normalize_anchor_intent(
        {"anchor": "她跪趴着，双手伸到身后撕开丝袜。", "pose_facts": _POSE}, sourced,
    )

    assert kept["pose_facts"]["hands"] == _POSE["hands"]
    assert "pose_facts_dropped" not in sourced
    # 旧判据没有该字段 ⇒ 空对象、且不写观测（零回归）。
    empty: dict = {}
    assert scene_illustration._normalize_anchor_intent(
        {"anchor": _ANCHOR_07}, empty)["pose_facts"] == {}
    assert "pose_facts_dropped" not in empty


def test_parse_anchor_intents透传出处闸report():
    raw = (
        '{"anchors": [{"anchor": "' + _ANCHOR_07 + '", "score": 9, '
        '"pose_facts": {"support": "knees", "facing": "away_from_viewer", '
        '"hands": [{"relation": "in_front", "action": "supporting"}]}}, '
        '{"anchor": "她跪趴着，双手伸到身后撕开丝袜。", "score": 8, '
        '"pose_facts": {"support": "knees", "hands": [{"relation": "behind_body"}]}}]}'
    )
    report: dict = {}
    items = scene_illustration.parse_anchor_intents(raw, report)

    assert [bool(item["pose_facts"].get("hands")) for item in items] == [False, True]
    assert [item["anchor"] for item in report["pose_facts_dropped"]] == [_ANCHOR_07]
    # 不传 report ⇒ 行为一字不变（老调用方零回归）。
    assert scene_illustration.parse_anchor_intents(raw) == items


def test_无出处hands不进图片硬事实且不凭空改写正文():
    intent = scene_illustration._normalize_anchor_intent(
        {"anchor": _ANCHOR_07, "pose_facts": _POSE_07},
    )
    spec = asc._wb_comfy_scene_spec(*_scene_spec_args(
        requested_anchor=_ANCHOR_07, scene_narrative=_ANCHOR_07,
        pose_facts=intent["pose_facts"],
    ))

    for key in ("narrative", "protected_narrative"):
        text = spec[key]
        assert "both hands in front of her body" not in text
        # 承重/朝向有明确原文依据 ⇒ 硬事实句保留（只丢手）。
        assert "This frame's fixed pose facts: kneeling; her back toward the viewer" in text
        # 没有手部事实 ⇒ 不得凭空补一条中文手部事实短句，原文逐字不动。
        assert "双手" not in text
        assert _ANCHOR_07 in text


# ── ⑧ T2-1：翻译层让 target 说话（第 157 刀）────────────────────────────────
# 用户口径（2026-11-23）：「手指抓床单的 in_front 不是『手在她身前』这个判断本身有问题
# （趴着她手确实在前面），而是它会翻成一句在这个画面里会画错的英文。所以修它不该动
# in_front 这个值（#04 手伸向对方时它是对的），只该：让 floor 自己说话 + 不让两个字段打架。」
# ⇒ `target`（手接触什么，画面可靠）优先于 `relation`（相对身体的方向，判据常判错）；
#   `relation` 只在这只手没有 `target` 时才决定方向。

def _phrase(**hand: str) -> str:
    _, actions = pf.hard_fact_groups({"hands": [hand]})
    return actions[0] if actions else ""


def test_翻译层_target_floor按action分流():
    # 真机 #08「手指抓进床单里」：target 说明手在床面上，就不许再写「手在身前」。
    assert _phrase(target="floor", relation="in_front", action="gripping") == \
        "both hands gripping the sheet"
    assert _phrase(target="floor", relation="in_front", action="supporting") == \
        "both hands pressed to the floor"
    # 关系与 target 自洽时同样按 action 分流（不再只写一句 on the floor）
    assert _phrase(target="floor", relation="on_floor") == "both hands pressed to the floor"
    # 没有 target 的旧事实逐字节旧行为（零回归锁）
    assert _phrase(relation="on_floor") == "both hands on the floor"
    assert _phrase(relation="in_front") == "both hands in front of her body"


def test_翻译层_target分支全部排在relation之前():
    # #04「把手伸过来，指尖扣进我的指缝」：target=partner 被 in_front 抢走 ⇒ 丢失接触对象
    assert _phrase(target="partner", relation="in_front", action="gripping") == \
        "both hands on the partner"
    assert _phrase(target="partner", relation="on_floor", action="reaching") == \
        "both hands reaching for the partner"
    # 五个 target 都有归属 ⇒ relation 再判错也改不了画面事实
    for target in pf.TARGETS:
        phrase = _phrase(target=target, relation="in_front", action="supporting")
        assert phrase, target
        assert "in front of her body" not in phrase, target


def test_中文事实短句与英文同序_target先说话():
    def zh(**hand: str) -> str:
        return pf.chinese_hands_clause({"hands": [hand]})

    assert zh(target="floor", relation="in_front") == "双手按在身下"
    assert zh(target="partner", relation="in_front") == "双手按在对方身上"
    assert zh(target="own_thighs", relation="in_front") == "双手贴着自己的大腿"
    # 无 target ⇒ 旧行为逐字不变（零回归锁）
    assert zh(relation="in_front") == "双手放在身前"
    assert zh(relation="behind_body") == "双手留在身后"
    assert zh(relation="behind_body", target="own_stockings") == "双手留在身后抓着自己的丝袜"


def test_正文仲裁不改写target_floor的撑地原文():
    narrative = "她跪在床上，两只手撑在床面上，把腰塌下去。"
    floor_hands = {"support": "knees", "facing": "away_from_viewer",
                   "hands": [{"target": "floor", "relation": "in_front",
                              "action": "supporting"}]}

    # 手就在床面上 ⇒ 原文是事实，不是矛盾（不许改写成「双手放在身前」）。
    assert pf.arbitrate_text(narrative, floor_hands) == narrative
    # 反向锁：没有 target=floor 时，第 149 刀的仲裁照旧生效。
    no_target = {"hands": [{"relation": "in_front", "action": "supporting"}]}
    out = pf.arbitrate_text(narrative, no_target)
    assert "两只手撑在床面上" not in out
    assert "双手放在身前" in out


def test_target_floor的成稿不再出现手在身前():
    anchor = "她的背整个塌下去，手指抓进床单里。"
    intent = scene_illustration._normalize_anchor_intent({
        "anchor": anchor,
        "pose_facts": {"support": "knees", "facing": "away_from_viewer",
                       "hands": [{"owner": "subject", "target": "floor",
                                  "relation": "in_front", "action": "gripping"}]},
    })
    spec = asc._wb_comfy_scene_spec(*_scene_spec_args(
        requested_anchor=anchor, scene_narrative=anchor,
        pose_facts=intent["pose_facts"],
    ))

    for key in ("narrative", "protected_narrative"):
        assert "in front of her body" not in spec[key]
        assert "both hands gripping the sheet" in spec[key]


# ── ⑨ T2-2：合同写明坐标系与 target 自洽（零代码，第 157 刀）────────────────

def test_判据合同写明relation相对身体且target自洽():
    """判据摇摆的根源是合同没写「relation 相对谁的坐标」——三条硬约束必须逐字在场。"""
    contract = scene_illustration.ANCHOR_INTENT_CONTRACT

    assert "相对角色自己身体" in contract
    assert "`target=floor`" in contract
    assert "只能是 `on_floor`" in contract
    assert "`target=own_buttocks`" in contract
    assert "只能是 `behind_body`" in contract
    # 冲突时的裁决顺序必须写死，否则判据会自己发明第三种答案。
    assert "以 `target` 为准" in contract


# ── ⑩ T2-4：收口层与翻译层同序（第 158 刀）──────────────────────────────────
# 用户口径：「`_subject_hand_phrase`（翻译）已 target 优先，`conflict_patterns`（收口）
# 仍 relation 优先 —— 同一件事在两层说两套话。修法就是让收口层跟翻译层同序。」
# 反向锁：target=floor 的帧，模型写对的 `on all fours`／`both palms on the floor`
# 必须**保留**（`_HANDS_OFF_FLOOR_CONFLICTS` 里含 `on all fours` —— 那是整体姿势，
# 不是手部方向，floor 时完全正当）。

def test_收口层保留target_floor的贴地表述():
    facts = {"support": "knees", "facing": "away_from_viewer",
             "hands": [{"target": "floor", "relation": "in_front",
                        "action": "gripping"}]}
    draft = ("masterpiece, solo female, on all fours, both palms on the floor, 8k\n"
             "She kneels with her face down on the sheet.")

    out = pf.strip_conflicts(draft, facts)

    assert "on all fours" in out
    assert "both palms on the floor" in out


def test_收口层剔掉own_buttocks帧的身前与贴地表述():
    """反向锁：`own_buttocks` 在身体后方 ⇒ 「手在身前」必须被剔（典型判错）。"""
    facts = {"hands": [{"target": "own_buttocks", "relation": "in_front"}]}
    draft = ("masterpiece, both hands in front of her body, on all fours, solo female\n"
             "She kneels, her back arched.")

    out = pf.strip_conflicts(draft, facts)

    head, body = out.splitlines()
    assert "in front of her body" not in head
    assert "on all fours" not in head
    assert "masterpiece" in head and "solo female" in head
    assert body == "She kneels, her back arched."


def test_收口层_target_partner保留身前表述():
    """伸手接触对方是常态：`partner` + `in_front` 不许把「手在身前」剔掉。"""
    facts = {"hands": [{"target": "partner", "relation": "in_front",
                        "action": "gripping"}]}
    draft = ("masterpiece, both hands in front of her body, hands behind her back, 8k\n"
             "She reaches for him.")

    out = pf.strip_conflicts(draft, facts)

    head = out.splitlines()[0]
    assert "both hands in front of her body" in head
    assert "hands behind her back" not in head


def test_收口层无手部事实时不加任何手部模式():
    """没有任何 hands ⇒ 一条手部模式都不加：无事实时剔任何短语都是猜（零回归锁）。"""
    draft = "masterpiece, on all fours, both hands in front of her body, 8k"
    only_facing = {"facing": "toward_viewer"}

    out = pf.strip_conflicts(draft, only_facing)

    assert "on all fours" in out
    assert "both hands in front of her body" in out
    assert pf.strip_conflicts(draft, {}) == draft


# ── ⑪ 原 T2-3 降级为观测：target↔relation 只统计，不改输出（第 158 刀）───────

def test_relation冲突只统计不改事实():
    facts = {"support": "knees", "hands": [{"target": "floor", "relation": "in_front",
                                            "action": "gripping"}]}

    # 三档语义：floor 是**代码故意放过**的组合（整句剔除会连带删掉正确的 gripping 事实）
    # ⇒ tolerated，不许混进「判据判错率」；own_buttocks 才是真被纠正的 hard。
    assert pf.relation_conflicts(facts) == [
        {"pair": "floor/in_front", "action": "gripping", "kind": "tolerated"},
    ]
    assert pf.relation_conflicts(
        {"hands": [{"target": "own_buttocks", "relation": "in_front"}]}) == [
        {"pair": "own_buttocks/in_front", "action": "", "kind": "hard"},
    ]
    # 自洽 ⇒ 不记
    assert pf.relation_conflicts(
        {"hands": [{"target": "floor", "relation": "on_floor"}]}) == []
    assert pf.relation_conflicts(
        {"hands": [{"target": "own_buttocks", "relation": "behind_body"}]}) == []
    # 软观测（不硬判）：手在对方身上却写在身体后方（真机 #09「坐着被抱起」）
    assert pf.relation_conflicts(
        {"hands": [{"target": "partner", "relation": "behind_body"}]}) == [
        {"pair": "partner/behind_body", "action": "", "kind": "soft"},
    ]


def test_归一化收口写pose_conflicts且不改姿势事实():
    report: dict = {}
    intent = scene_illustration._normalize_anchor_intent({
        "anchor": "她的背整个塌下去，手指抓进床单里。",
        "pose_facts": {"support": "knees", "hands": [
            {"target": "floor", "relation": "in_front", "action": "gripping"}]},
    }, report)

    assert report["pose_conflicts"] == [{
        "anchor": "她的背整个塌下去，手指抓进床单里。",
        "pair": "floor/in_front", "action": "gripping", "kind": "tolerated",
    }]
    # **不改输出**：relation 原样保留（翻译层与收口层都以 target 为准，改它没有必要）
    assert intent["pose_facts"]["hands"] == [
        {"owner": "subject", "relation": "in_front",
         "target": "floor", "action": "gripping"},
    ]
    # 有出处但自洽 / 无出处被丢 ⇒ 都不产生冲突观测
    clean: dict = {}
    scene_illustration._normalize_anchor_intent({
        "anchor": "她跪着，双手撑在床面上。",
        "pose_facts": {"hands": [{"target": "floor", "relation": "on_floor"}]},
    }, clean)
    assert "pose_conflicts" not in clean
    dropped: dict = {}
    scene_illustration._normalize_anchor_intent({
        "anchor": _ANCHOR_07, "pose_facts": _POSE_07,
    }, dropped)
    assert "pose_conflicts" not in dropped
