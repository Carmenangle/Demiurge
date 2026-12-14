"""审阅 probe 的两行结构守卫必须按 profile 分流（第 168 刀 · P4）。

回归背景（2026-11-24 链 1 真机实锤，`_tmp/wedding-chain1/plan.json`，13/13 镜）：
`_anima_format_guard` 是给 **anima 两行结构**（tag 行 + 散文行）写的守卫，调用处不判
profile ⇒ `moss_caption` 的布局 JSON 也被当成「首行混散文」重建：
  · 强行补一行 `masterpiece, best quality, score_7…`（生产 moss 没有这一行）；
  · JSON 里的 bbox 坐标被短 tag 规则捞进 tag 行（`360, 384, 240, 160`）；
  · `diagnostics.strategy`（生产 moss = `direct` + `mode=layout_json`）被盖成
    `format_repair` ⇒ 由此得出的「moss 格式系统性不稳」是假结论，后续每轮审核都得
    先排除这条噪声。

修法：守卫只在 tag 行 profile 上调用，布局 JSON／分节散文 profile 原样交付。
⚠ 跳过不是放宽——某 profile 真有格式问题，跳过会把它暴露出来，那才是审阅链要看的。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "scripts"))

import probe_shot_plan as probe  # noqa: E402
from app.services.image_prompt_profiles import PROFILE_IDS  # noqa: E402

TEXT = "我握住她的手，另一只手托起她的下巴。\n\n她抬眼看我，没有说话。"
ANCHOR = "我握住她的手，另一只手托起她的下巴。"

# 真实形态的最小样本：moss 交付的就是这种首行即 `{` 的布局 JSON。
LAYOUT = json.dumps(
    {
        "summary": {
            "canvas": "single",
            "caption": (
                "A still frame of the pinned story moment. Palette: #FFFFFF, #6E6E6A. "
                "Characters: 乙 — white wedding gown."
            ),
        },
        "items": [
            {"label": "character", "caption": "乙 stands in the corridor.", "bbox": [-320, -360, 384, 420]},
            {"label": "object", "caption": "white wedding gown.", "bbox": [40, -140, 320, 380]},
        ],
        "bbox_coord_space": "abs_centralized",
        "bbox_format": "yxyx",
    },
    ensure_ascii=False,
)

MESSY_ANIMA = (
    "**Prompt**\n"
    "masterpiece, best quality, The woman stands in the corridor looking back, "
    "entering from the lower frame edge\n"
    "The view is in a dusty warehouse corridor.\n"
)


def _anchors() -> list[dict]:
    return [{
        "anchor": ANCHOR, "shot_type": "cut", "subjects": ["乙"],
        "framing": "中景", "camera_motion": "固定", "subject_motion": "她抬眼",
        "original_index": 0, "score": 90,
    }]


def _base() -> dict:
    return {
        "viewpoint": "third_person", "actors": ["乙"], "rating": "sfw",
        "aspect_ratio": "2:3", "motion": 1, "composition": "中景",
        "appearance": "乙(白色婚纱)", "wardrobe": "白色婚纱", "locale": "旧仓库走廊",
    }


def _layout_reply(system: str, _user: str) -> str:
    """按 system 里的实体清单回填同数量 caption（与真 LLM 同契约，零网络）。"""
    count = len(re.findall(r"^- items\[", system, re.M))
    payload = json.loads(LAYOUT)
    items = payload["items"]
    while len(items) < count:
        items.append({"label": "object", "caption": "corridor background.", "bbox": [0, 0, 0, 0]})
    payload["items"] = items[:count] if count else items
    return json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize("profile", PROFILE_IDS)
def test_两行守卫只对tag行profile生效(profile: str) -> None:
    out, changed = probe._format_guard_prompt(profile, LAYOUT, "sfw")
    if profile in {"anima_tags", "krea2"}:
        # 守卫本职不变：首行是 JSON ⇒ 仍会被当「首行混散文」重建（这是 tags 型的既有行为）。
        assert changed is True
        assert not out.lstrip().startswith("{")
        return
    assert changed is False, f"{profile} 不是 tag 行结构，不得过两行守卫"
    assert out == LAYOUT, f"{profile} 的成稿必须逐字节原样交付"


def test_anima守卫本体没被削弱() -> None:
    out, changed = probe._format_guard_prompt("anima_tags", MESSY_ANIMA, "sfw")
    assert changed is True
    first = out.splitlines()[0]
    assert "masterpiece" in first
    assert "The woman stands" not in first, "模型句碎仍被剔（旧回归锁不失效）"


def _run_moss(monkeypatch) -> list[dict]:
    monkeypatch.setattr(probe, "_llm_generate_text", lambda *_a, **_k: _layout_reply)
    result = probe.simulate(
        TEXT, _anchors(), 6, 6, base_spec=_base(),
        profile="moss_caption", profile_llm=True, character_configured=["乙"],
    )
    return result["shots"]


def test_moss布局JSON原样交付_且strategy保留生产值(monkeypatch):
    """P4 验收：`image_strategy` == 生产 strategy（`direct`），成稿首字符即 `{`。

    旧行为（真机 13/13）：strategy 全被改成 `format_repair`，首行是 `masterpiece, …`，
    且 bbox 数字混进 tag 行。
    """
    shot = _run_moss(monkeypatch)[0]
    prompt = str(shot["image_prompt"])

    assert shot["image_strategy"] == "direct", "真实 strategy 被守卫覆盖 ⇒ 审核结论不可信"
    assert prompt.lstrip().startswith("{"), "布局 JSON 前面不得再插 tag 行"
    data = json.loads(prompt)
    assert set(data) >= {"summary", "items", "bbox_coord_space", "bbox_format"}
    assert "masterpiece" not in prompt.lower()
    assert "score_7" not in prompt.lower()


def test_moss成稿不含游离bbox数字(monkeypatch):
    """bbox 坐标只准待在 `bbox` 数组里；旧行为把它们当短 tag 捞进 tag 行。"""
    prompt = str(_run_moss(monkeypatch)[0]["image_prompt"])
    prose = prompt
    for item in json.loads(prompt)["items"]:
        prose = prose.replace(json.dumps(item.get("bbox")), "")
    assert not re.search(r"(?<![\w.])\d{2,4}(?![\w.])", prose.split("\n", 1)[0])


# ── T171：审阅链的环境空镜不变量与取材窗口（同一份机制，不改 app/）────────────

def _t171_item(**overrides):
    base = dict(
        shot_index=0, shot_type="establish", start_anchor="仓库的铁皮门半开着，地上有一层薄霜。",
        end_anchor="", transition_desc="", duration_s=4, video_mode="shot_establish",
        image_key="i0", end_image_key="", image_time_s=0, image_timing="start",
    )
    base.update(overrides)
    return probe.shot_plan.ShotPlanItem(**base)


def test_T171_纯环境establish的人物槽位必须为空():
    item = _t171_item()
    anchor = {"anchor": item.start_anchor, "subjects": ["腓特烈"]}
    spec = probe._spec_for(
        item, anchor, item.start_anchor,
        {"actors": ["腓特烈"], "appearance": "腓特烈：【外貌】暗黄色长发", "wardrobe": "白裙"},
    )
    assert spec["actors"] == []
    assert spec["frame_subjects"] == []
    assert spec["appearance"] == "" and spec["wardrobe"] == ""
    assert spec["frame_scope"]["source"] == "anchor"


def test_T171_点名角色的establish保留条目外貌():
    """2026-11-11 定案：锚点点名了角色 ⇒ 不是纯环境镜，人物槽位照旧保留。"""
    item = _t171_item(start_anchor="她把剑搁在门后，转身走出礼堂。")
    anchor = {"anchor": item.start_anchor, "subjects": ["腓特烈"]}
    spec = probe._spec_for(
        item, anchor, item.start_anchor,
        {"actors": ["腓特烈"], "appearance": "腓特烈：【外貌】暗黄色长发", "wardrobe": "白裙"},
    )
    assert spec["actors"] == ["腓特烈"]
    assert "暗黄色长发" in spec["appearance"]


def test_T173_矛盾机位在审阅链被拒写并告警():
    """端到端（离线 simulate）：第一人称 + 机位落在叙事者身后 ⇒ 不写进模型载荷，且出告警。"""
    text = "她把剑搁在门后，转身走出礼堂。"
    anchors = [{
        "anchor": text, "shot_type": "cut", "framing": "中景",
        "camera_motion": "固定机位", "subject_motion": "她转身",
        "image_timing": "start",
        "video_beats": [{"framing": "中景", "duration_s": 4, "description": "她转身",
                         "camera_position": "叙事者身后半步，俯视她的背"}],
    }]
    base = {**probe.BASE_SPEC, "viewpoint": "first_person", "narrator": "林屿"}
    result = probe.simulate(text, anchors, 4, 0, base_spec=base)
    shot = result["shots"][0]
    assert any("身后" in str(w) for w in shot["warnings"]), shot["warnings"]

