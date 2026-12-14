"""审阅 probe 与生产同口径：第一人称画面事实筛分 + 叙事者肢体事实（零 LLM）。

回归背景（2026-11-13 用户实锤）：全局模式审阅稿里「选了第一人称，生成的结果不是」。
两处审阅链与生产链分叉：
  · `_spec_for` 从不调 `first_person_frame_filter` ⇒ 生产已按取景上限剔掉的衣物
    （上半身近身帧里的白丝袜）在审阅稿里还留着；
  · `simulate` 从不写 `narrator_limbs` ⇒ ① 只剩一句抽象 POV 声明，说不出
    「哪只手·在画框哪一侧·属谁」，第一人称稿与第三人称稿结构上无从区分。
修法＝两处都接生产同一个纯函数／同一个计算口，不另造旁路。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "scripts"))

import probe_shot_plan as probe  # noqa: E402
from app.services import agency_scene_comfy as asc, shot_plan  # noqa: E402

TEXT = "我握住她的手，另一只手托起她的下巴。\n\n她抬眼看我，没有说话。"
ANCHOR = "我握住她的手，另一只手托起她的下巴。"
LIMB = "hands holding her hand"
OWNER = "以下从画框边缘进入的肢体属于镜头后面那一位本人"
POV = "第一人称视角（POV，first person view）"


def _anchors(shot_type: str = "cut") -> list[dict]:
    first = {
        "anchor": ANCHOR, "shot_type": shot_type, "subjects": ["乙"],
        "transition_desc": "镜头跟着两人往走廊深处走",
        "framing": "中景", "camera_motion": "固定", "subject_motion": "她抬眼",
        "original_index": 0, "score": 90,
        "video_beats": [{
            "duration_s": 6, "framing": "中景",
            "camera_position": "叙事者视点·平视", "description": "她抬眼看我",
        }],
    }
    if shot_type != "move":
        return [first]
    return [first, {
        "anchor": "她抬眼看我，没有说话。", "shot_type": "cut", "subjects": ["乙"],
        "framing": "近景", "original_index": 1, "score": 80,
    }]


def _base(viewpoint: str) -> dict:
    return {
        "viewpoint": viewpoint, "actors": ["乙"], "rating": "sfw",
        "aspect_ratio": "2:3", "motion": 1, "composition": "中景",
        "appearance": "乙(白色婚纱，白色丝袜，高跟鞋)",
        "wardrobe": "白色婚纱，白色丝袜", "locale": "旧仓库走廊",
    }


def _run(viewpoint: str, shot_type: str = "cut") -> dict:
    return probe.simulate(
        TEXT, _anchors(shot_type), 6, 6, base_spec=_base(viewpoint),
        profile="anima_tags", profile_llm=False, character_configured=["乙"],
    )


def _spec(viewpoint: str) -> dict:
    """直接取 `_spec_for` 的产物：筛分改的是 appearance/wardrobe，
    而零 LLM 的 deterministic 成稿不渲染衣物 ⇒ 只有在 spec 这一层才观测得到。"""
    anchors = shot_plan.prepare_storyboard_anchors(_anchors(), TEXT, ["乙"])
    plan = shot_plan.build_shot_plan(
        anchors, TEXT, sequence_id="t", total_s=6, caps_duration=6, main_actors=["乙"])
    item = plan.items[0]
    anchor = next(a for a in anchors if a.get("anchor") == item.start_anchor)
    return probe._spec_for(item, anchor, TEXT, _base(viewpoint), plan.wardrobe_by_actor)


def _t176_spec(shot_type: str, subjects: list[str], text: str) -> dict:
    anchors = shot_plan.prepare_storyboard_anchors([{
        "anchor": text, "shot_type": shot_type, "subjects": subjects,
        "framing": "中景" if subjects else "远景/环境空镜",
        "original_index": 0, "score": 90,
        "video_beats": [{
            "duration_s": 6, "framing": "中景" if subjects else "远景",
            "camera_motion": "固定",
            "description": "乙抬头看向门口。" if subjects else "雨水沿铁皮墙滑落。",
        }],
    }], text, ["乙"])
    plan = shot_plan.build_shot_plan(
        anchors, text, sequence_id="t176", total_s=6, caps_duration=6, main_actors=["乙"])
    item = plan.items[0]
    anchor = next(a for a in anchors if a.get("anchor") == item.start_anchor)
    return probe._spec_for(item, anchor, text, _base("third_person"), plan.wardrobe_by_actor)


def test_T176_审阅链subjects非空不得按文本改成环境镜():
    spec = _t176_spec("cut", ["乙"], "光落在长椅拼成的台面上。")
    assert not spec.get("establish")
    assert spec["actors"] == ["乙"]
    assert spec["composition"] == "中景"


def test_T176_审阅链真空镜仍保持环境镜():
    spec = _t176_spec("establish", [], "窗外的雨点沿着铁皮墙滑落。")
    assert spec["establish"] is True
    assert spec["actors"] == []
    assert spec["subjects"] == []
    assert spec["frame_subjects"] == []


def test_T176_空subjects的cut仍按判据保持空镜():
    spec = _t176_spec("cut", [], "窗外的雨点沿着铁皮墙滑落。")
    assert spec["establish"] is True
    assert spec["actors"] == []
    assert spec["subjects"] == []
    assert spec["frame_subjects"] == []


def test_T176_审阅视频稿与图片共用模型载荷():
    prompt = _run("third_person")["shots"][0]["video_prompt"]
    assert "乙" not in prompt
    assert "the primary adult character" in prompt.lower()


def test_T176_审阅链缺subjects不得补成显式空镜():
    text = "她抬头看向门口。"
    anchors = [{
        "anchor": text, "shot_type": "cut", "framing": "中景",
        "original_index": 0, "score": 90,
    }]
    shot = probe.simulate(
        text, anchors, 6, 6, base_spec=_base("third_person"),
        profile="anima_tags", profile_llm=False, character_configured=["乙"],
    )["shots"][0]
    assert shot["characters"] == ["乙"]


def test_T174_脚步不是人物信号_脚仍是人物信号():
    assert shot_plan._has_person_signal("脚步声") is False
    assert shot_plan._has_person_signal("脚") is True


def test_审阅probe第一人称_上半身帧剔掉装不下的衣物():
    """旧行为：`_spec_for` 跳过筛分 ⇒ 白丝袜留在审阅稿里，与生产成稿不一致。"""
    spec = _spec("first_person")
    assert "白色丝袜" not in spec["appearance"]
    assert "白色丝袜" not in spec["wardrobe"]
    # 上半身仍要在（筛分只剔装不下的，不是把人物删空）。
    assert "白色婚纱" in spec["wardrobe"]
    assert LIMB in _run("first_person")["shots"][0]["image_prompt"]


def test_审阅probe第一人称_视频稿带肢体事实与归属():
    """旧行为：不写 `narrator_limbs` ⇒ ① 无肢体句、无归属主句。"""
    shot = _run("first_person")["shots"][0]
    prompt = shot["video_prompt"]
    assert POV in prompt
    assert OWNER in prompt
    assert LIMB in prompt
    assert prompt.count("entering from the lower frame edge") == 1


def test_审阅probe第三人称_不筛分也不下发肢体():
    """零回归锁：第三人称按剧情正常来，衣物逐字保留、不出现任何人称声明。

    ⚠ `appearance` 的段落头由上游归一（`乙(…)` → `乙：…`），与人称无关 ⇒
    这里锁的是**衣物内容一件不少**，不是那层格式。
    """
    spec = _spec("third_person")
    for token in ("白色婚纱", "白色丝袜", "高跟鞋"):
        assert token in spec["appearance"]
    assert spec["wardrobe"] == _base("third_person")["wardrobe"]
    shot = _run("third_person")["shots"][0]
    assert POV not in shot["video_prompt"]
    assert OWNER not in shot["video_prompt"]


def test_审阅probe运镜镜_第一人称声明与肢体事实同样落地():
    """T175：move 与 move_single 共用单图编译器，不再伪装成双图首尾帧。"""
    shots = _run("first_person", "move")["shots"]
    move = next(s for s in shots if s["shot_type"] == "move")
    prompt = move["video_prompt"]
    assert POV in prompt
    assert OWNER in prompt
    assert LIMB in prompt
    assert "共用同一视点位置" in prompt
    assert "图片2" not in prompt and "尾帧" not in prompt


def test_审阅HTML显式标记超长source并转义提示词():
    result = _run("first_person")
    shot = result["shots"][0]
    shot["beat_source"] = [{
        "beat_index": 0, "source_count": 1, "verdict": "inside",
        "sources": [{"source": "<原句&>", "offset": 0, "verdict": "inside", "too_long": True}],
    }]
    shot["video_prompt"] = "<script>alert('x')</script>&"

    html = probe.render_html(result, TEXT, {"judge": None})

    assert "超长（5字，未截断）" in html
    assert "&lt;原句&amp;&gt;" in html
    assert "&lt;script&gt;alert" in html
    assert "<script>alert" not in html


def test_审阅HTML_CJK从成稿实测_不依赖诊断缺省():
    result = _run("first_person")
    result["shots"][0]["image_prompt"] += "\n中文"
    result["shots"][0]["image_diagnostics"].pop("cjk_chars", None)

    html = probe.render_html(result, TEXT, {"judge": None})

    assert '<b>2</b><span>CJK 字</span>' in html
    assert 'CJK 2</span>' in html


def test_审阅HTML_source给出率按拍计数_多出处不重复():
    result = _run("first_person")
    result["shots"][0]["beat_source"] = [
        {
            "beat_index": 0, "source_count": 2, "verdict": "inside",
            "sources": [
                {"source": "我握住她的手", "offset": 0, "verdict": "inside"},
                {"source": "另一只手托起她的下巴", "offset": 8, "verdict": "inside"},
            ],
        },
        {"beat_index": 1, "source_count": 0, "verdict": "unknown", "sources": []},
    ]

    html = probe.render_html(result, TEXT, {"judge": None})

    assert '<b>1/2</b><span>source 给出</span>' in html
    assert '<b>2/3</b><span>source 给出</span>' not in html


def test_审阅probe与生产共用同一个计算口(monkeypatch):
    """接缝锁：probe 不得自己重算肢体事实——把生产计算口钉死，审阅稿必须跟着变。"""
    monkeypatch.setattr(
        asc, "_narrator_limbs_for_spec", lambda _spec, _prompt: ["a hand from the edge"])
    shot = _run("first_person")["shots"][0]
    assert "a hand from the edge" in shot["video_prompt"]
    assert LIMB not in shot["video_prompt"]

# ══════════════════════════════════════════════════════════════════════════════
# 第 110 刀（2026-11-13 本地模型真跑实锤）：格式 guard 不得吞第一人称机械 tag。
# 病灶：coverage 出口补的 `entering from the lower frame edge` 是 6 词 ⇒ 旧 guard
#   把「首行任一段 >5 词」当散文混入 ⇒ 重建首行 ⇒ 重建按词数过滤 ⇒ 起点 tag 被
#   自己的触发条件吃掉（真跑镜5 B 起点 ❌）。机械 tag 是管线保证，不是模型句碎。
# ══════════════════════════════════════════════════════════════════════════════


def test_第110刀_格式guard_首行只有机械长tag时不触发重建():
    head = (
        "masterpiece, best quality, anime coloring, 1girl, solo, "
        "hands holding her hand, entering from the lower frame edge, "
        "viewer's own hand reaching out"
    )
    prompt = f"{head}\nThe view is in a dusty warehouse corridor."

    out, _changed = probe._anima_format_guard(prompt, "sfw")

    first = out.splitlines()[0]
    assert "entering from the lower frame edge" in first, "B 起点不得被格式 guard 吃掉"
    assert "viewer's own hand reaching out" in first, "A 归属＋C 伸出手"


def test_第110刀_格式guard_真重建时机械tag仍保留():
    head = (
        "masterpiece, best quality, 1girl, solo, "
        "The woman stands in the corridor looking back, "
        "entering from the lower frame edge, viewer's own hand reaching out"
    )
    prompt = f"{head}\nThe view is in a dusty warehouse corridor."

    out, changed = probe._anima_format_guard(prompt, "sfw")

    assert changed, "句碎必须仍触发重建（guard 本职不变）"
    first = out.splitlines()[0]
    assert "entering from the lower frame edge" in first
    assert "viewer's own hand reaching out" in first
    assert "The woman stands" not in first, "模型句碎仍被剔（零回归）"


def test_第115刀_叙事者元语言别名_第一人称不占图片主体():
    """判据把叙事者写成元语言「叙事者」⇒ 第一人称下剔出主体（无需 narrator 名）。"""
    anchors = [{
        "anchor": "叙事者抬手让蛮啾停下。", "shot_type": "cut",
        "subjects": ["叙事者", "乙"], "framing": "中景",
        "original_index": 0, "score": 80,
    }]
    # 第 167 刀（C）：锚点必须能在正文定位；用包含锚点原句的正文。
    text = "叙事者抬手让蛮啾停下。\n\n她走到沙发前坐下。"
    plan = shot_plan.build_shot_plan(
        shot_plan.prepare_storyboard_anchors(anchors, text, ["乙"]),
        text, sequence_id="t", total_s=6, caps_duration=6, main_actors=["乙"],
    )
    item = plan.items[0]
    spec = probe._spec_for(
        item, {**anchors[0], "subjects": ["叙事者", "乙"]}, text, _base("first_person"),
        plan.wardrobe_by_actor,
    )
    assert "叙事者" not in (spec.get("actors") or [])
    assert "叙事者" not in (spec.get("subjects") or [])
    assert "乙" in (spec.get("actors") or [])


def test_第115刀_状态稿_蛮啾不进actors_玩家成narrator_名字串不写appearance():
    """第 115 刀三合一锁：人物槽只收人物；叙事者真源取玩家；appearance 留给采集层。"""
    spec = probe.spec_from_status(
        {"在场": "我（礼服）；腓特烈（白色婚纱，项圈藏在头纱下）；蛮啾若干（司仪）",
         "玩家": "我"},
        probe.BASE_SPEC,
    )
    assert spec.get("actors") == ["腓特烈"]
    assert spec.get("narrator") == "我"
    assert (spec.get("appearance") or "") == ""
    assert spec.get("wardrobe") == ""


def test_第115刀_采集_状态服装归桶_表格外貌第三态融合(tmp_path):
    """`_collect_character_facts`：在场服装分句按人归桶；tables.json 简称吸附融合。"""
    tables = {
        "tables": [{
            "name": "重要角色表",
            "columns": ["姓名", "外貌特征", "穿着打扮"],
            "rows": [["腓特烈大帝", "近两米身高，黑色长发", "外套配裙装"]],
        }],
    }
    (tmp_path / "tables.json").write_text(
        json.dumps(tables, ensure_ascii=False), encoding="utf-8")
    status = {"在场": "我（礼服）；腓特烈（白色婚纱，项圈藏在头纱下）；蛮啾若干（司仪）"}
    base = {"actors": ["腓特烈"]}
    wardrobe = probe._collect_character_facts(tmp_path, status, base)
    assert wardrobe.get("腓特烈") == "白色婚纱，项圈藏在头纱下"
    assert "蛮啾" not in wardrobe, "群像不归桶"
    assert "腓特烈：【外貌】近两米身高" in base["appearance"]
    assert "黑色长发" in base["appearance"]
