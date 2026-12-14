"""T9（第 163 刀）：NSFW 完整性只观测的回归锁。

约定（用户 2026-11-23）：
  · 只在 `rating=nsfw` 统计；不判死、不触发 repair、不改成稿；
  · 只做封闭词表的**组级覆盖**，所以它是指标不是验收判据；
  · 空正文/空成稿 ⇒ 空表（宁缺勿猜）。
"""
from __future__ import annotations

from app.services import image_prompt_profiles as profiles
from app.services import nsfw_coverage


def test_正文有_成稿也有_不算缺失():
    narrative = "他掐着她的腰进了进去，她闷哼了一声。"
    prompt = "He enters her from behind and she lets out a muffled moan."

    assert nsfw_coverage.missing_actions(narrative, prompt) == []


def test_正文有_成稿没提_记为缺失():
    narrative = "她伸手把丝袜撕开，然后整个人伏下去。"

    missing = nsfw_coverage.missing_actions(narrative, "She leans forward, hair falling.")

    assert "tear" in missing


def test_中英文任一命中即算保留():
    """成稿里的英文命中、正文里的中文命中，走同一判据。"""
    assert nsfw_coverage.present_actions("她咬住嘴唇") == ["bite"]
    assert nsfw_coverage.present_actions("she bites her lip") == ["bite"]


def test_空输入返回空表不猜():
    assert nsfw_coverage.missing_actions("", "anything") == []
    assert nsfw_coverage.missing_actions("没有任何行为词的正文", "") == []
    assert nsfw_coverage.missing_actions("", "") == []


def test_正文没写行为时不产生缺失():
    """纯环境/纯对话正文 ⇒ 没有「应该有什么」，不能凭空产生缺失。"""
    narrative = "仓库的窗子被旧帆布蒙了一半，光斜斜铺在长椅上。"

    assert nsfw_coverage.missing_actions(narrative, "a warehouse with dusty light") == []


def test_两档词表互斥且覆盖全部组():
    state = set(nsfw_coverage.STATE_ACTIONS)
    process = set(nsfw_coverage.PROCESS_ACTIONS)

    assert state & process == set()
    assert state | process == set(nsfw_coverage.group_names())
    assert nsfw_coverage.ACTION_KINDS["penetration"] == "process"
    assert nsfw_coverage.ACTION_KINDS["pin"] == "state"


def test_coverage图片链只统计state档():
    """图片是定格：penetration 是过程动作，不能算进图片链缺失。"""
    narrative = "他按住她，她撕开丝袜；他进入她。"
    prompt = "He tears her stockings."

    summary = nsfw_coverage.coverage(narrative, prompt)

    assert summary["kind"] == "state"
    assert summary["written"] == summary["kept"] + len(summary["missing"])
    assert set(summary["missing"]) <= set(nsfw_coverage.group_names("state"))
    assert summary["missing"] == ["pin"]
    assert "penetration" not in summary["missing"]


def test_process_coverage按视频档统计():
    narrative = "他进入她，她呻吟。"
    prompt = "He thrusts deep inside her, she moans."

    summary = nsfw_coverage.process_coverage(narrative, prompt)

    assert summary["kind"] == "process"
    assert summary["missing"] == []
    assert "penetration" in nsfw_coverage.present_actions(prompt, kind="process")
    assert "tear" not in nsfw_coverage.present_actions(prompt, kind="process")


def test_penetration词表覆盖常见英文改写():
    for prompt in (
        "He is inside her.",
        "He is buried deep in her.",
        "She is taking him deep.",
        "He sheathes himself inside her.",
    ):
        assert "penetration" in nsfw_coverage.present_actions(prompt), prompt


def test_penetration词表覆盖中文捅到底():
    assert "penetration" in nsfw_coverage.present_actions("再整根捅到底")


def test_tear词表覆盖pulled_open():
    assert "tear" in nsfw_coverage.present_actions(
        "the gown neckline pulled open")


def test_narrative_core剥离提示词脚手架():
    """指令块里的中性示例「压住」不能算正文写了 pin。"""
    narrative = (
        "她跪着。\n【本帧落点】正文没写的身体接触细节（面颊紧贴、压住、贴住这类）"
        "不得自造。"
    )

    assert nsfw_coverage.narrative_core(narrative) == "她跪着。\n"
    assert nsfw_coverage.missing_actions(narrative, "She kneels.") == []


def test_narrative_core剥掉机械pose_facts行():
    narrative = (
        "我把项圈扣上。\nThis frame's fixed pose facts: both hands pressed to the floor.\n"
        "【本帧落点】只画这一秒。"
    )

    core = nsfw_coverage.narrative_core(narrative)
    assert core == "我把项圈扣上。"
    assert nsfw_coverage.present_actions(core) == []


def test_vocal不把环境鸟叫当人声():
    assert "vocal" not in nsfw_coverage.present_actions("啾啾叫着往下跳")
    assert "vocal" not in nsfw_coverage.present_actions("锁扣咬合的声音很轻")
    assert "vocal" not in nsfw_coverage.present_actions("踩在红毯上一点声音都没有")
    assert "vocal" in nsfw_coverage.present_actions("她叫了一声")
    assert "vocal" in nsfw_coverage.present_actions("喉咙里发出一声呜咽")


def test_bite不把锁扣咬合当人体咬():
    assert "bite" not in nsfw_coverage.present_actions("锁扣咬合的声音很轻")
    assert "bite" in nsfw_coverage.present_actions("她咬住下唇")


def test_generate在nsfw帧写入观测字段():
    """散文路径：`rating=nsfw` ⇒ report 里出现 nsfw_coverage；sfw ⇒ 不出现。"""
    from app.services import image_prompt_profiles as profiles

    scene = {
        "viewpoint": "first_person", "narrator": "甲", "rating": "nsfw",
        "narrative": "她跪着，他进入她，她撕开丝袜。", "locale": "仓库",
    }
    report: dict = {}
    profiles.generate(
        "natural_language", scene,
        lambda system, user: "She kneels. He enters her.",  # noqa: ARG005
        diagnostics=report, allow_repair=False,
    )

    assert "nsfw_coverage" in report
    assert "tear" in report["nsfw_coverage"]["missing"]
    assert report["nsfw_coverage"]["kind"] == "state"
    assert "penetration" not in report["nsfw_coverage"]["missing"]

    sfw_report: dict = {}
    profiles.generate(
        "natural_language", {**scene, "rating": "sfw"},
        lambda system, user: "She kneels.",  # noqa: ARG005
        diagnostics=sfw_report, allow_repair=False,
    )
    assert "nsfw_coverage" not in sfw_report


def test_moss早返回分支也写观测字段():
    """moss 在 `_render.generate` 里是早返回 ⇒ 观测必须由 `generate_layout` 自己写。"""
    from app.services.image_prompt_profiles import moss

    scene = {
        "viewpoint": "first_person", "rating": "nsfw", "frame_subjects": ["甲"],
        # ⚠ 不设 locale：`_entities` 会多出一个 object 项，items 数量对不上就走
        #   deterministic 兜底，兜底稿会引用正文原句 ⇒ 覆盖率测不出来。
        "narrative": "她跪着，双手撕开丝袜，他进入她。",
    }

    def gen(system, user):  # noqa: ARG001
        import json
        return json.dumps({
            "summary": {"caption": "She kneels, hands tearing her stockings."},
            "items": [{"caption": "She kneels."}],
        }, ensure_ascii=False)

    report: dict = {}
    moss.generate_layout(
        "moss_caption", model_scene=profiles._scene_for_model(scene),
        fact_scene=scene, generate_text=gen, diagnostics=report,
    )

    assert "nsfw_coverage" in report
    assert report["nsfw_coverage"]["kind"] == "state"
    assert "penetration" not in report["nsfw_coverage"]["missing"]
    # 过程动作单独走视频口径：同一段成稿里它确实没写。
    assert "penetration" in nsfw_coverage.process_coverage(
        scene["narrative"], "She kneels, hands tearing her stockings.",
    )["missing"]
