"""第 147 刀：第一人称 POV 收口覆盖**全部**提示词模板（2026-11-22）。

回归背景（用户真机原话）：
「第一人称现在要保证不是仅 anima，而是所有的提示词模版都是能套用现有的第一人称视角
情况的」「全局模式的图片提示词的 pov 视角都总是不如意，更不用说这个图片还有提交到视频
提示词去使用生成视频了」。

两处真机缺陷：
1. 第 60～65 刀的 POV 守卫只落在**有 tag 首行**的档（anima_tags／krea2／niji_sections）；
   `moss_caption`（MOSS-Image 布局 JSON，用户当前模板）与 `natural_language`（散文）
   整条链只有指令条款 ⇒ 模型写一句 `first person view` 前缀照样交付第三人称侧视图。
2. 视频侧 `frame_limb_facts` 只读图片成稿**首行 tag** ⇒ 非 anima 档取不到「图片里实际
   入画的叙事者肢体」，视频 ④ 的肢体归属只能靠正文兜底。

本文件的锁：全 profile 成稿审计、剔不干净不交付残句、第三人称逐字节零回归、
视频侧三形态（tag／布局 JSON／散文）都能取到肢体事实。
"""
from __future__ import annotations

import json
import re

import pytest

from app.services import image_prompt_profiles as profiles
from app.services import video_prompt
from app.services.image_prompt_profiles import moss

# 与 `_base._POV_DECLARED_RE` 同口径（测试不依赖私有符号，避免为测试扩大门面）。
_DECLARED = re.compile(r"first[-\s]?person|\bpov\b|point\s*of\s*view", re.I)


def _fp_scene(**extra):
    scene = {
        "viewpoint": "first_person",
        "camera_position": "叙事者视线·俯视，位于她身后半步，朝她的背与臀",
        "narrator": "甲",
        "narrative": "她趴在木地板上，臀肉翘起来",
        "locale": "木地板",
    }
    scene.update(extra)
    return scene


# ── ① 成稿级收口：每个 profile 都要有 ────────────────────────────────────────

def test_自然语言档第一人称剔矛盾机位并补声明():
    out = profiles._normalize(
        "natural_language",
        "She kneels, seen from behind, side view. Her back arches.",
        _fp_scene(),
    )

    assert out.startswith("First-person view.")
    assert "from behind" not in out
    assert "side view" not in out


def test_自然语言档第三人称逐字节零回归():
    raw = "She kneels, seen from behind, side view. Her back arches."

    out = profiles._normalize(
        "natural_language", raw, _fp_scene(viewpoint="third_person"))

    assert out == raw


def test_成稿审计对五个profile一视同仁():
    """欠债表已清零：没有哪个档还「没有 POV 机械保证」。"""
    scene = _fp_scene()

    assert profiles._FP_UNCOVERED_PROFILES == frozenset()
    for profile in ("anima_tags", "krea2", "niji_sections",
                    "natural_language", "moss_caption"):
        assert profiles.viewpoint_coverage_warning(profile, scene) == ""


def test_剔不干净时不交付残句():
    """`full body shot from behind` 剔完只剩 `shot`——残句比原句更糟，必须回退原串。

    回退后由 `pov_violations` 报出来交 repair 重写（不静默放行）。
    """
    near = _fp_scene(narrative="她的手贴着他的腰，胸口相贴")
    raw = "full body shot from behind"

    assert profiles.pov_local_repair(raw, near) == raw
    assert profiles.pov_violations("anima_tags", raw, near)


def test_风景帧放行全景但恒禁旁观机位():
    """用户 2026-09-24：风景帧不得被收成近景；但侧视／俯视是**身份矛盾**，风景帧也不放行。"""
    vista = _fp_scene(narrative="远处的山峦与云海", locale="山巅")

    assert profiles.pov_local_repair("wide shot of the mountain range", vista) == \
        "wide shot of the mountain range"
    assert "from above" not in profiles.pov_local_repair(
        "the valley seen from above", vista)


# ── ② 布局 JSON 档（moss）：组装层的机械保证 ────────────────────────────────

def test_moss布局成稿剔矛盾机位且声明只加在summary():
    scene = _fp_scene(frame_subjects=["甲"])

    def gen(system, user):  # noqa: ARG001 假 LLM：只验组装层
        return json.dumps({
            "summary": {"caption": "A scene seen from behind, side view. She lies prone."},
            "items": [{"caption": "She lies prone, hips raised."}],
        }, ensure_ascii=False)

    # T170：模型载荷必须是 `_scene_for_model()` 的产物（真名被中性指代替代）。
    out = json.loads(moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene, generate_text=gen))
    summary = out["summary"]["caption"]
    item = out["items"][0]["caption"]

    assert summary.startswith("First-person view.")
    assert "from behind" not in summary and "side view" not in summary
    # 逐条加前缀会让 bbox 区域描述失真 ⇒ 声明只在 summary。
    assert "First-person view." not in item


def test_moss布局出现第三方镜头元语言时重写一次():
    scene = _fp_scene(frame_subjects=["甲"], locale="")
    calls: list[str] = []

    def gen(system, user):  # noqa: ARG001
        calls.append(user)
        caption = (
            "First-person view. the camera sits at her shoulder, looking down."
            if len(calls) == 1 else
            "First-person view. Her raised hips fill the low frame."
        )
        return json.dumps({
            "summary": {"caption": caption},
            "items": [{"caption": "She lies prone."}],
        }, ensure_ascii=False)

    report: dict = {}
    out = json.loads(moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene, generate_text=gen,
        diagnostics=report, allow_repair=True))

    assert len(calls) == 2, "命中第三方镜头元语言必须带错重写一次"
    assert report.get("pov_found")
    assert "camera" not in out["summary"]["caption"].lower()


def test_T175_不可重写时镜头元语言确定性改写且违规仍落观测():
    """T175：生产走 `allow_repair=False`，不追加 LLM，也不能丢掉违规观测。"""
    scene = _fp_scene(frame_subjects=["甲"], locale="")

    def gen(system, user):  # noqa: ARG001 假 LLM：绝不重写
        return json.dumps({
            "summary": {"caption":
                        "First-person view. the camera sits at her shoulder, looking down."},
            "items": [{"caption": "She lies prone."}],
        }, ensure_ascii=False)

    report: dict = {}
    out = json.loads(moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene, generate_text=gen,
        diagnostics=report, allow_repair=False))

    assert report.get("pov_found"), "不可重写时也必须把违规落进 diagnostics（只观测，不修）"
    assert "pov_repaired" not in report, "不可重写时不得标记已重写"
    assert "camera" not in out["summary"]["caption"].lower()
    assert "I sit at her shoulder" in out["summary"]["caption"]


# ── ③ 视频侧：图片成稿三形态都要能取到肢体事实 ─────────────────────────────

_TAG_PROMPT = (
    "masterpiece, first person view, "
    "a pair of hands entering from the lower frame edge gripping her waist, solo female"
)
_LAYOUT_PROMPT = json.dumps({
    "summary": {"canvas": "single", "caption":
                "First-person view. A pair of hands entering from the lower frame edge "
                "grips her waist; she arches."},
    "items": [],
}, ensure_ascii=False)
_PROSE_PROMPT = (
    "First-person view. A single hand entering from the lower frame edge, "
    "fingers spread on the sheet. She turns her head."
)


def test_视频侧能读tag档首行():
    assert video_prompt.frame_limb_facts(_TAG_PROMPT) == [
        "a pair of hands entering from the lower frame edge gripping her waist"]


def test_视频侧能读布局JSON档():
    """moss 档成稿是 JSON：首行没有 tag，过去这条链一条事实都取不到。"""
    facts = video_prompt.frame_limb_facts(_LAYOUT_PROMPT)

    assert facts == ["A pair of hands entering from the lower frame edge grips her waist"]


def test_视频侧能读散文档():
    facts = video_prompt.frame_limb_facts(_PROSE_PROMPT)

    assert facts == ["A single hand entering from the lower frame edge"]


def test_视频侧不把风景里的frame_edge当肢体():
    """既有锁：散文里的画框边缘描述不是肢体事实（无部位词素）。"""
    assert video_prompt.frame_limb_facts(
        "1girl, hands holding her hand, entering from the lower frame edge\n"
        "the moonlight across the frame edge of the balcony"
    ) == ["hands holding her hand"]


def test_视频侧肢体短语不重复补方向限定():
    phrase = video_prompt._pov_limb_phrase(
        {"narrator_limbs": video_prompt.frame_limb_facts(_LAYOUT_PROMPT)})

    assert phrase.count("frame edge") == 1


# ── ④ 第 148 刀：按**形态**分派，不是按 profile 名单 ─────────────────────────

def test_pov_finalize按形态分派():
    """两行 tag 稿走首行守卫、散文走剔词＋声明、JSON 稿**一律不动**、第三人称零回归。"""
    scene = _fp_scene()

    tag = "masterpiece, solo female, from behind, her back arched\nShe kneels on the floor."
    out = profiles.pov_finalize(tag, scene)
    assert "first person view" in out.splitlines()[0].lower()
    assert out.splitlines()[1] == "She kneels on the floor."
    # ⚠ 边界：tag 档的旁观机位**整条剔除**由第 60 刀 `_strip_bystander_camera_tags` 负责，
    # 且只在近身接触帧生效（风景帧不剔＝红线 76 的放行全景口径）——本层不重复实现，
    # 只保证 POV 声明在。散文/布局 JSON 档的剔词由 `pov_local_repair` 负责（下一条断言）。

    prose = "She kneels on the floor, seen from behind."
    assert profiles.pov_finalize(prose, scene).startswith("First-person view.")

    # JSON 结构归各域（niji 走 subject 段、moss 走布局域）——改 JSON 文本会破坏结构。
    js = '{"summary": {"caption": "side view of a hall"}, "items": []}'
    assert profiles.pov_finalize(js, scene) == js

    third = _fp_scene(viewpoint="third_person")
    assert profiles.pov_finalize(tag, third) == tag


def test_任何形态的成稿都不会漏过POV收口():
    """结构性保证：五种 profile 的输出形态挨个过一遍，没有「未声明」的漏网形态。"""
    scene = _fp_scene()
    samples = {
        "anima_tags": "masterpiece, solo female\nShe kneels.",
        "krea2": "masterpiece, solo female, from behind\nShe kneels.",
        "natural_language": "She kneels, seen from behind.",
        "niji_sections": '{"subject": "she kneels", "style": "anime"}',
        "moss_caption": '{"summary": {"caption": "she kneels"}, "items": []}',
    }

    for profile, raw in samples.items():
        out = profiles.pov_finalize(raw, scene)
        if out.lstrip().startswith("{"):
            continue  # JSON 由该 profile 的域守卫负责（niji subject 段 / moss 布局域）
        assert _DECLARED.search(out), profile


def test_自建模版system仍强制追加视角条款():
    """用户自建模版（`system_text` 任意）拿到的 system 里，视角条款由代码强制拼接。"""
    system = profiles._system(
        "natural_language", _fp_scene(), "我自己的模版：只写一段英文散文，不要标签。")

    assert "我自己的模版" in system
    assert "视角·第一人称" in system


def test_generate兜底路径也经过POV收口():
    """确定性兜底（不调模型）同样过 `complete_field_coverage` ⇒ 一样有 POV 声明。"""
    scene = _fp_scene(narrative="她跪在木地板上，臀翘起来，双手撕开丝袜")

    out = profiles.generate(
        "natural_language", scene, lambda system, user: "", allow_repair=False)

    assert _DECLARED.search(out)


# ── ⑤ 第 149 刀：姿势事实冲突已有仲裁者（原第 148 刀现状锁改红为绿）──────────

def test_姿势合同与正文手撑地冲突已被pose_facts仲裁():
    """第 148 刀登记的缺口（正文「两只手撑到地上」与合同「双手放在臀部上」同稿、原文在前）
    在第 149 刀闭合：判据给 `pose_facts` 时，正文矛盾分句被**改写成事实短句**，图片编译
    只消费这一个事实源；没有 `pose_facts` 的旧判据仍走旧词表合同（零回归）。
    """
    from app.services import pose_facts, shot_plan

    narrative = "她愣了一下，随即两只手撑到地上，膝盖挪动，把腰塌下去，臀肉翘起来。"
    pose = {
        "support": "knees", "facing": "away_from_viewer",
        "hands": [{"owner": "subject", "relation": "behind_body",
                   "target": "own_stockings", "action": "tearing"}],
    }

    # 旧路径零回归：没有 pose_facts 的判据/计划仍由封闭词表合同兜底。
    assert shot_plan.presenting_pose_contract(narrative)

    arbitrated = pose_facts.arbitrate_text(narrative, pose)
    fact = pose_facts.chinese_hands_clause(pose)

    assert "两只手撑到地上" not in arbitrated
    assert fact and fact in arbitrated
    # 改写只换矛盾分句，其余叙事逐字保留。
    assert "膝盖挪动" in arbitrated and "臀肉翘起来" in arbitrated


# ── ⑥ 第 152 刀：POV 审计按「是否愿意二次调用」分流 ─────────────────────────

class _CountingGen:
    """假 LLM：记录调用次数，永远返回带第三方镜头元语言的稿。"""

    def __init__(self, text: str = "First-person view. The camera sits at her shoulder."):
        self.calls = 0
        self.text = text

    def __call__(self, system: str, user: str) -> str:  # noqa: ARG002
        self.calls += 1
        return self.text


def test_全局模式_审计命中只走本地兜底不追加调用():
    """`allow_repair=False`（全局模式逐镜）：POV 问题进 errors ⇒ 本地 kept/patched/fallback。"""
    gen = _CountingGen()

    profiles.generate("natural_language", _fp_scene(), gen, allow_repair=False)

    assert gen.calls == 1


def test_高潮点_镜头元语言本地修复不触发额外重写():
    """T175：`allow_repair=True` 也不为已确定性修复的 POV 元语言多调一次模型。"""
    gen = _CountingGen()
    report: dict = {}

    profiles.generate(
        "natural_language", _fp_scene(), gen, diagnostics=report, allow_repair=True)

    assert not report.get("pov_warnings")
    # 格式判据本身可能触发一次重写；这里锁的是「不因 POV 多一次」——1 次原文 + 至多 1 次
    # 既有 repair，且第二次的载荷里不含 POV 专项要求。
    assert gen.calls <= 2


def test_合规稿不产生pov_warnings():
    gen = _CountingGen("First-person view. She kneels, both hands on her own raised buttocks.")
    report: dict = {}

    profiles.generate(
        "natural_language", _fp_scene(), gen, diagnostics=report, allow_repair=True)

    assert not report.get("pov_warnings")


# ── T174-4 / T174-5：外貌卡景别观测 + 兜底结构对等 ──────────────────────────

def _layout_gen(caption: str):
    def gen(system, user):  # noqa: ARG001
        return json.dumps({
            "summary": {"caption": caption},
            "items": [{"caption": "She fills the frame."}],
        }, ensure_ascii=False)
    return gen


def test_T174_特写镜含全身属性时记观测():
    """T174-4：机械外貌卡不看景别 ⇒ 特写镜也被要求「近两米高」。

    先只观测（统计发生率），不据此改稿——过滤规则需要单一真源，且不得按关键词反推机位。
    """
    scene = _fp_scene(frame_subjects=["甲"], locale="", shot_framing="特写，胸口与颈")
    report: dict = {}
    moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene,
        generate_text=_layout_gen(
            "First-person view. A woman nearly two meters tall, her chest fills the frame."),
        diagnostics=report, allow_repair=False)

    assert report.get("appearance_framing_conflict"), report


def test_T174_全身镜不误报景别冲突():
    scene = _fp_scene(frame_subjects=["甲"], locale="", shot_framing="全身，人物居中")
    report: dict = {}
    moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene,
        generate_text=_layout_gen(
            "First-person view. A woman nearly two meters tall stands in the room."),
        diagnostics=report, allow_repair=False)

    assert "appearance_framing_conflict" not in report, report


def test_T174_兜底与直出走同一组装通道且键集一致():
    """T174-5：兜底不是另一套产物——同语言、同结构、同键集，只是文字来自确定性模板。"""
    scene = _fp_scene(frame_subjects=["甲"], locale="")

    def bad_gen(system, user):  # noqa: ARG001 首稿不可解析
        return "这不是 JSON，只是一段散文。"

    fallback_report: dict = {}
    fallback_out = json.loads(moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene, generate_text=bad_gen,
        diagnostics=fallback_report, allow_repair=False))
    direct_report: dict = {}
    direct_out = json.loads(moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene,
        generate_text=_layout_gen("First-person view. She kneels on the floor."),
        diagnostics=direct_report, allow_repair=False))

    assert fallback_report.get("strategy") == "fallback"
    assert set(fallback_out) == set(direct_out), "兜底与直出必须同键集"
    assert set(fallback_out["summary"]) == set(direct_out["summary"])


# ── T175 修：中性指代不是真名，载荷守门人不得误杀 ────────────────────────────

def test_T175_载荷守卫不得把中性指代当真名():
    """真机 15 镜里 5 镜因上游把 actors 写成标签而被误判「泄漏」⇒ 整镜退兜底（strategy=error）。

    守门人只该拦**真名**；`the primary adult character` 这类中性指代本来就该出现在模型载荷里。
    """
    scene = {
        "actors": ["The primary adult character"],
        "frame_subjects": ["The primary adult character"],
        "narrative": "她跪着", "appearance": "", "locale": "仓库",
    }
    # 不抛错即为通过
    moss.assert_model_payload(profiles._scene_for_model(scene), profiles._scene_for_facts(scene))


def test_T175_载荷守卫仍拦真名泄漏():
    scene = {
        "actors": ["腓特烈"], "frame_subjects": ["腓特烈"],
        "narrative": "她跪着", "appearance": "", "locale": "仓库",
    }
    fact = profiles._scene_for_facts(scene)
    with pytest.raises(ValueError, match="T170"):
        moss.assert_model_payload(dict(scene), fact)  # 故意传未匿名的载荷
