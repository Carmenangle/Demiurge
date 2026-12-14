"""MOSS 官方完整布局：模型文字与 GBC 几何的确定性合并。

这里锁纯规则（不跑模型）：官方格式折法（style/cast/lighting 进 summary.caption）、
角色卡前置、按实体名匹配、缺项回退 GBC 原描述、围栏 JSON 解析。
"""
from __future__ import annotations

import pytest

from app.services import gbc_tagger, moss_layout


def _graph() -> dict:
    return {
        "img_size": [768, 1536],
        "detail_caption": "A blonde girl in a black maid outfit with a yellow skirt.",
        "vertices": [
            {"vertex_id": "girl", "label": "entity",
             "bbox": {"left": 24 / 768, "top": 6 / 1536,
                      "right": 696 / 768, "bottom": 1530 / 1536},
             "descs": [{"text": "A blonde girl."}]},
            {"vertex_id": "thigh_1", "label": "entity",
             "bbox": {"left": 33 / 768, "top": 1116 / 1536,
                      "right": 309 / 768, "bottom": 1.0},
             "descs": [{"text": "A thigh with a strap."}]},
            {"vertex_id": "", "label": "relation",
             "bbox": {"left": 0.0, "top": 0.0, "right": 1.0, "bottom": 0.2},
             "descs": [{"text": "The skirt covers the thigh."}]},
        ],
    }


def _written() -> dict:
    return {
        "style": "An anime cel-shaded illustration with clean line art. Palette: cream, charcoal, lemon.",
        "caption": "A detailed anime illustration of a maid standing in a sunlit room.",
        "lighting": "Warm window light from the left, soft shadows falling to the right.",
        "cast": [{"name": "girl", "card": "A blonde girl with green eyes in a black maid dress."}],
        "items": [
            {"name": "girl", "caption": "She stands three-quarter view, filling most of the frame."},
            {"name": "thigh_1", "caption": "Her thigh is partly covered by the yellow skirt."},
        ],
    }


def test_to_moss_include_name_is_internal_only() -> None:
    official = gbc_tagger.to_moss(_graph(), include_name=True)
    assert [item["name"] for item in official["items"]] == ["girl", "thigh_1"]
    assert official["items"][0]["bbox"] == [-762, -360, 762, 312]
    assert "name" not in gbc_tagger.to_moss(_graph())["items"][0]


def test_skeleton_fills_unnamed_entity() -> None:
    graph = _graph()
    graph["vertices"].append(
        {"vertex_id": "", "label": "entity",
         "bbox": {"left": 0.1, "top": 0.1, "right": 0.2, "bottom": 0.2},
         "descs": [{"text": "A cup."}]})
    names = [entry["name"] for entry in moss_layout.skeleton(graph)]
    assert names == ["girl", "thigh_1", "entity_3"]


def test_select_pose_tags_normalizes_and_filters() -> None:
    tags = ["on_stomach", "Lying", "barefoot", "on stomach", "From-Behind", "on_stomach", None]
    assert moss_layout.select_pose_tags(tags) == ["on_stomach", "lying", "from_behind"]
    assert moss_layout.select_pose_tags("on_stomach") == []
    assert moss_layout.select_pose_tags(None) == []


def test_pose_hint_prefers_orientation_and_names_target_pose() -> None:
    assert (moss_layout.pose_hint(["lying", "on_stomach"])
            == "lying face-down / on her stomach（俯卧，胸腹贴地）")
    assert moss_layout.pose_hint(["on_back"]) == "lying face-up / on her back（仰卧，背贴地）"
    assert moss_layout.pose_hint(["sitting", "lying"]) == "lying（卧姿，身体水平贴地）"
    assert moss_layout.pose_hint(["sitting"]) == "sitting（坐姿）"
    assert moss_layout.pose_hint(["blonde_hair"]) == ""


def test_digest_gives_full_tag_vocabulary_before_pose_and_entities() -> None:
    """全量标签是布局模型的唯一物体词表（2026-11-07）：只喂姿态子集时，
    模型会跟着 GBC 把角认成铜管乐器、凭空写剑和标题。"""
    text = moss_layout.digest(_graph(), ["blonde_hair", "on_stomach", "lying", "looking_back"])
    assert ("WD14 标签（独立分类器；物体/服装/配饰的唯一真源，按置信度排序）："
            "blonde_hair, on_stomach, lying, looking_back") in text
    assert "姿态标签（WD14 分类器，可靠）：on_stomach, lying, looking_back" in text
    assert "姿态判定（按标签，优先于 GBC 观察）：lying face-down / on her stomach" in text
    assert "caption 与所有 items 都必须与之一致" in text
    assert text.index("WD14 标签") < text.index("姿态标签") < text.index("实体（name")


def test_digest_omits_tag_line_without_tags() -> None:
    text = moss_layout.digest(_graph())
    assert "WD14 标签" not in text
    assert "姿态标签" not in text


def test_digest_marks_explicit_pov_hands_as_the_viewers() -> None:
    text = moss_layout.digest(_graph(), ["1girl", "pov_hands", "cup"])
    assert "第一人称手部" in text
    assert "观者本人" in text
    assert "the viewer's own hands" in text
    assert "entering from the lower frame edge" in text
    assert text.index("身体归属说明") < text.index("实体（name")


@pytest.mark.parametrize("hand_tag", [
    "own_hands_together", "own hands together", "own-hands",
    "hand_on_own_cheek", "hands_on_own_lap",
])
@pytest.mark.parametrize("view_tags", [[], ["pov"]])
def test_digest_does_not_turn_self_contact_into_viewer_ownership(
    hand_tag: str, view_tags: list[str],
) -> None:
    scene = {"scene": "A woman sits with her hands clasped on her lap.",
             "actors": [{"who": "woman", "where": "center",
                         "doing": "hands clasped on her lap"}], "pov_body": []}
    text = moss_layout.digest(_graph(), ["1girl", hand_tag, *view_tags], scene)
    assert "own 只表示同一人的自身动作，不表示观者" in text
    assert "按图中手臂连接、袖口与整图观察确定归属" in text
    assert "hands clasped on her lap" in text
    assert "说的是**观者本人**的手" not in text
    assert "the viewer's own hands" not in text
    assert "优先于画面直觉与 GBC 观察" not in text


def test_self_contact_does_not_remove_explicit_pov_hand_hint() -> None:
    hint = moss_layout.pov_body_hint(["own_hands_together", "pov_hands"])
    assert "第一人称手部：标签 pov_hands 说的是**观者本人**的手" in hint
    assert "手部动作：标签 own_hands_together" in hint


def test_digest_marks_viewer_organ_and_forbids_new_items() -> None:
    """器官 SAM3 0 框、只能写进 caption ⇒ 必须按标签直呼，且不得因此新增实体。"""
    text = moss_layout.digest(_graph(), ["1girl", "penis_on_face", "veiny_penis"])
    assert "第一人称器官" in text
    assert "`penis`" in text
    assert "不要新增 item" in text
    assert "pink meat" in text          # 明令禁止的替代说法要在提示里点名


def test_contact_hint_pins_the_site_and_forbids_the_mouth_wording() -> None:
    """0353 真机：标签 `penis_on_face` + `closed_mouth`，caption 却写「进入口中」。

    落点由标签决定（Danbooru 独立标签）；提示必须点名「写在脸上」并禁止口交说法，
    否则模型按最常见的写法补全，把落点换成嘴。
    """
    hint = moss_layout.contact_hint(["1girl", "penis", "penis_on_face", "closed_mouth"])
    assert "penis_on_face" in hint
    assert "resting against her face / cheek" in hint
    assert "into her mouth" in hint and "不得" in hint
    assert "closed_mouth" in hint and "嘴是闭着的" in hint
    assert "不得自行补成口交" in hint


def test_contact_hint_keeps_every_site_and_respects_oral_tags() -> None:
    """多落点按标签逐个写，不能只取第一条；有口交标签时不加「禁止口交」。"""
    hint = moss_layout.contact_hint(["cum_on_face", "cum_on_breasts"])
    assert "cum_on_face" in hint and "cum_on_breasts" in hint
    assert "across her face" in hint and "across her breasts" in hint

    oral = moss_layout.contact_hint(["penis_on_face", "fellatio"])
    assert "不得自行补成口交" not in oral


def test_contact_hint_is_empty_without_site_tags() -> None:
    assert moss_layout.contact_hint(["1girl", "sex", "cum"]) == ""
    assert moss_layout.contact_sites(["1girl", "sex"]) == []


def test_digest_carries_contact_site_before_entities() -> None:
    text = moss_layout.digest(_graph(), ["1girl", "penis_on_face", "closed_mouth"])
    assert "接触落点（标签派生，优先于画面直觉）" in text
    assert text.index("接触落点") < text.index("实体（name")
    assert "接触落点" not in moss_layout.digest(_graph(), ["1girl", "cup"])


def test_system_forbids_swapping_the_contact_site() -> None:
    """digest 里写了还不够（0353 仍写错）：升为 SYSTEM 硬约束。"""
    assert "penis_on_face / cum_on_face / cum_on_breasts / cum_in_mouth" in moss_layout.SYSTEM
    assert "不得换成更常见的落点" in moss_layout.SYSTEM


def test_digest_omits_pov_hint_for_view_tag_only() -> None:
    """`pov` 只说明机位：没有身体/器官词就不写第一人称说明（防凭空长出手）。"""
    text = moss_layout.digest(_graph(), ["1girl", "pov", "sitting", "cup"])
    assert "第一人称" not in text


def test_digest_requires_act_in_caption_when_sex_tags_present() -> None:
    """0357 真机：`1boy` 0.96 / `sex` 0.96，实体只剩 girl + 服饰 ⇒ 交合状态一个字没写。

    这类词 SAM3 全 0 框（不可能成实体），关系句也挂在实体之间，只能由 caption 承载。
    """
    text = moss_layout.digest(
        _graph(), ["1girl", "1boy", "sex", "sex_from_behind", "hetero", "cum"])
    assert "画面事件" in text
    assert "性行为场面" in text
    assert "身体接触" in text
    assert "不要为他新增 item" in text
    # 行为说明同样排在实体清单之前
    assert text.index("画面事件") < text.index("实体（name")


def test_act_hint_states_position_only_when_the_tag_names_it() -> None:
    """体位只在标签点明时给候选；且必须与图核对——标签的姿势也会判错（0357 实测）。"""
    named = moss_layout.act_hint(["1girl", "1boy", "sex", "sex_from_behind"])
    assert "rear entry" in named and "必须按这个体位写" in named

    generic = moss_layout.act_hint(["1girl", "1boy", "sex"])
    assert "不得凭空指定" in generic
    assert "rear entry" not in generic
    # 用户点名的常见体位都能映射
    for tag, mark in [("missionary", "missionary"), ("cowgirl_position", "cowgirl"),
                      ("reverse_cowgirl_position", "reverse cowgirl"),
                      ("suspended_congress", "suspended congress"), ("spooning", "spooning"),
                      ("69", "sixty-nine"), ("standing_sex", "standing")]:
        assert mark in moss_layout.act_hint([tag])


def test_act_hint_requires_fluids_and_edge_ownership() -> None:
    """0357 真机两处漏写：体液没交代；男方的胯被写成「她被裁掉的大腿」。"""
    text = moss_layout.act_hint(["1girl", "1boy", "sex", "cum", "cum_overflow"])
    assert "体液" in text and "cum" in text
    assert "画框边缘" in text and "bottom-left" in text
    # 没有体液标签时不提这一段
    assert "体液" not in moss_layout.act_hint(["1girl", "sex"])


def test_act_hint_says_no_entity_still_means_write_the_action() -> None:
    """2026-11-19 用户定案「不要只盯手」：部位项只是可选宿主，没框也不能省略动作。

    0357 真机：入镜的是男方**下腹**，不是手；旧文案「唯一能承载接触的宿主＝手」会把
    模型引向错误部位。
    """
    text = moss_layout.act_hint(["1girl", "1boy", "sex", "sex_from_behind"])
    assert "belly" in text and "thigh" in text
    assert "没有部位项时" in text
    assert "仍然必须写进 caption" in text
    assert "唯一能承载接触" not in text


def test_system_requires_the_partner_in_caption_even_without_an_entity() -> None:
    """真机（gemma4）：digest 里写了要求，caption 仍然只写单人 ⇒ 提升为 SYSTEM 硬约束。"""
    assert "🔴（3）" in moss_layout.SYSTEM
    assert "对方即使没有实体" in moss_layout.SYSTEM
    assert "漏写对方等于漏掉画面里最主要的事实" in moss_layout.SYSTEM


def test_digest_omits_act_hint_without_act_tags() -> None:
    assert "画面事件" not in moss_layout.digest(_graph(), ["1girl", "cup", "sitting"])
    # 单纯的 clothing/体位词不算行为标签
    assert "画面事件" not in moss_layout.digest(_graph(), ["1girl", "nude", "spread_legs"])


def test_digest_carries_whole_image_observation() -> None:
    """整图观察只作文字依据，且在提示里明说「标签没有的东西不得写」。"""
    scene = {"scene": "A girl kneels facing away.", "actors": [
        {"who": "girl", "where": "center", "doing": "kneeling, back to camera"}],
        "pov_body": [], "contact": [{"a": "hand", "b": "hips", "verb": "grip"}],
        "occlusion": [], "unlisted": ["a piece of pink meat"]}
    text = moss_layout.digest(_graph(), ["1girl", "cup"], scene=scene)
    assert "整图观察" in text
    assert "接触：hand — grip — hips" in text
    assert "物体真源仍是标签" in text
    # unlisted 不进模型输入
    assert "pink meat" not in text
    assert text.index("整图观察") < text.index("实体（name")


def test_scene_warnings_flag_unlisted_as_missing_tag() -> None:
    """标签漏了画面里真有东西 ⇒ 告警「建议补标签」，而不是禁止写它。"""
    scene = {"unlisted": ["a piece of pink meat"]}
    written = {"caption": "She is biting a piece of pink meat.",
               "items": [{"name": "girl", "caption": "She leans forward."}], "cast": []}
    warnings = moss_layout.scene_warnings(written, scene)
    assert any("pink meat" in w and "标签漏了" in w for w in warnings)
    # 标签合同本身仍按老规则判（没有 scene 参与）
    assert moss_layout.find_violations(written, ["1girl", "penis_on_face"]) == []


def test_scene_warnings_flag_absent_person_without_blocking() -> None:
    """标签有 `1boy`、画面却没有他：写「男人在身后」只告警，不硬拦。

    硬拦会触发整轮重写；本地 4096 上下文下纠正轮极易截断成 502（2026-11-18 真机）。
    """
    scene = {"absent": ["man"]}
    written = {"caption": "A man is positioned behind her, engaged in rear entry.",
               "items": [], "cast": []}
    warnings = moss_layout.scene_warnings(written, scene)
    assert any("man" in warning and "看不到" in warning for warning in warnings)
    # 它不参与硬闸
    assert moss_layout.find_violations(written, ["1girl", "1boy", "sex"]) == []


def test_scene_warnings_quiet_when_nothing_matches() -> None:
    written = {"caption": "A girl sits by the window.", "items": [], "cast": []}
    assert moss_layout.scene_warnings(written, {}) == []
    assert moss_layout.scene_warnings(written, {"unlisted": ["sword"], "absent": ["man"]}) == []


def test_find_violations_flags_fabricated_sword_and_title() -> None:
    """真机事故复现：GBC 把角认成铜管乐器后，模型放大出剑与 "Sword of the Sea"。"""
    written = {
        "caption": 'A silver-haired girl holding a great sword, the title "Sword of the Sea" '
                   'arcs above her.',
        "cast": [{"name": "girl", "card": "A girl with silver hair and a horn ornament."}],
        "items": [{"name": "girl", "caption": "She grips the sword with both hands."}],
    }
    problems = moss_layout.find_violations(written, ["1girl", "horns", "white_one-piece_swimsuit"])
    joined = "\n".join(problems)
    assert "手持物 “great sword”" in joined or "手持物 “sword”" in joined
    assert "画面内文字 “Sword of the Sea”" in joined
    assert "items[girl] 写了手持物" in joined


def test_find_violations_passes_tag_backed_sword_and_text() -> None:
    written = {
        "caption": 'A girl holding a sword, the sign reads "Sword of the Sea".',
        "cast": [],
        "items": [{"name": "girl", "caption": "She wields the sword."}],
    }
    assert moss_layout.find_violations(written, ["1girl", "sword", "english_text"]) == []


def test_find_violations_ignores_benign_holds_and_unquoted_words() -> None:
    """"holding her breath"/"holding a pose" 不是手持物；没有引号就没有画面文字。"""
    written = {
        "caption": "She is holding her breath while holding a pose near the sea.",
        "cast": [],
        "items": [{"name": "girl", "caption": "The Sword of the Sea rests out of frame."}],
    }
    assert moss_layout.find_violations(written, ["1girl", "white_one-piece_swimsuit"]) == []


def test_find_violations_skips_gate_without_tags() -> None:
    """老资产没存 WD14 标签：没有权威词表就不拦（保持原行为，不制造假失败）。"""
    written = {"caption": 'She holds a sword, the title "Sword of the Sea".', "items": []}
    assert moss_layout.find_violations(written, None) == []
    assert moss_layout.find_violations(written, []) == []


def test_find_violations_swimwear_family_conflict() -> None:
    tags = ["1girl", "white_one-piece_swimsuit"]
    bad = {"caption": "She wears a white bikini.", "items": []}
    problems = moss_layout.find_violations(bad, tags)
    assert "bikini（两件式）" in "\n".join(problems)
    # 报错要点名标签里的正确叫法，别把整份标签表塞进 502 detail
    assert "标签里是：white one-piece swimsuit" in problems[0]
    assert "1girl" not in problems[0]
    good = {"caption": "She wears a white one-piece swimsuit.", "items": []}
    assert moss_layout.find_violations(good, tags) == []
    # 反向：标签是两件式时不得写一体式
    rev = {"caption": "She wears a one-piece swimsuit.", "items": []}
    assert "one-piece swimsuit（一体式）" in "\n".join(
        moss_layout.find_violations(rev, ["1girl", "bikini"]))


def test_find_violations_allows_unclassified_swimsuit_naming() -> None:
    """真机误报：slingshot_swimsuit 既不在两件式也不在一件式词表 ⇒ 只是叫法不同，不判冲突。"""
    tags = ["1girl", "swimsuit", "slingshot_swimsuit"]
    written = {"caption": "She wears a white bikini.", "items": []}
    assert moss_layout.find_violations(written, tags) == []
    # 连泛称 swimsuit 都没有时也不拦：没有对立款型就没有可证的冲突
    assert moss_layout.find_violations(written, ["1girl", "thighhighs"]) == []


def test_find_violations_allows_artist_credit_block() -> None:
    """真机误报：图上真印着的署名/引流块，WD14 漏打 signature 标签也不算凭空文字。"""
    tags = ["1girl", "white_one-piece_swimsuit"]
    credit = {"caption": 'The corner reads "artist. fanbox. patreon: Some_Artist fansky: Someone".',
              "items": []}
    assert moss_layout.find_violations(credit, tags) == []
    # 署名块在前、编造标题在后：不能因为第一段是署名就整段放行
    both = {"caption": 'Signed "@some_artist", with the title "Sword of the Sea" above her.',
            "items": []}
    problems = moss_layout.find_violations(both, tags)
    assert "画面内文字 “Sword of the Sea”" in "\n".join(problems)
    assert "@some_artist" not in "\n".join(problems)


class _FakeResp:
    def __init__(self, content: str, finish_reason: str = "stop",
                 completion: int | None = None) -> None:
        self.content = content
        # 真机里 finish_reason / token_usage 由 OpenAI 兼容口回；截断（length）比括号判据更早、
        # 更可靠，而「输出没跑满 max_tokens」是「抬预算没用」的判据（见 _ctx_bound）。
        meta: dict = {"finish_reason": finish_reason}
        if completion is not None:
            meta["token_usage"] = {"completion_tokens": completion}
        self.response_metadata = meta


class _FakeChat:
    """replies 元素：str 或 (text, finish_reason[, completion])。

    用尽后回空串（模拟「模型没有返回内容」）：失败路径的测试不必逐条枚举补写轮回复。
    """

    def __init__(self, replies: list, *, default: str = "") -> None:
        self.replies = list(replies)
        self.default = default
        self.calls: list[list] = []

    def invoke(self, messages: list) -> _FakeResp:
        self.calls.append(messages)
        reply = self.replies.pop(0) if self.replies else self.default
        if isinstance(reply, tuple):
            return _FakeResp(*reply)
        return _FakeResp(reply)


def _wire_fake_chat(monkeypatch: pytest.MonkeyPatch, replies: list[str]) -> _FakeChat:
    chat = _FakeChat(replies)
    monkeypatch.setattr(moss_layout.vlm_batch, "file_to_datauri",
                        lambda _path: "data:image/png;base64,AAAA")
    monkeypatch.setattr(moss_layout._llm, "build_model", lambda *_a, **_k: chat)
    monkeypatch.setattr(moss_layout._llm, "flatten_content", lambda content: content)
    return chat


def _json(written: dict) -> str:
    import json

    return json.dumps(written)


def _covered(written: dict) -> dict:
    """把 items 与角色卡补齐到 GBC 实体集（覆盖率闸基准：girl=character、thigh_1=object）。

    2026-11-18 之前这里只写 girl 一条就算「成功」——那正是「模型只写完 1/5 个实体也算
    成功、其余用 GBC 旧描述兜底」这个真机 bug 在测试里的样子。完整一轮必须都写到：
    character 实体还要有 cast 卡片（官方格式里它折进 summary 的 Characters 行）。
    """
    have = {item.get("name") for item in written.get("items") or []}
    items = written.setdefault("items", [])
    for name, caption in (("girl", "A girl."), ("thigh_1", "Her thigh.")):
        if name not in have:
            items.append({"name": name, "caption": caption})
    cast = written.setdefault("cast", [])
    if not any(card.get("name") == "girl" for card in cast):
        cast.append({"name": "girl", "card": "A blonde girl with green eyes."})
    return written


def test_write_retries_once_when_output_conflicts_with_tags(
        monkeypatch: pytest.MonkeyPatch) -> None:
    bad = {"style": "Anime cel shading.", "caption": "She holds a sword.", "cast": [],
           "items": [{"name": "girl", "caption": "A girl."}]}
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    chat = _wire_fake_chat(monkeypatch, [_json(_covered(bad)), _json(_covered(good))])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert out["items"] == good["items"]
    assert len(chat.calls) == 2
    correction = chat.calls[1][1].content[-1]["text"]
    assert "手持物" in correction and "上一次输出" in correction


def test_write_returns_immediately_when_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    chat = _wire_fake_chat(monkeypatch, [_json(_covered(good))])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert len(chat.calls) == 1


def test_event_missing_requires_contact_not_just_the_partner() -> None:
    """0357 第二次真机：只写「另一个人的臀部可见」不算写了后入/接触/内射。"""
    tags = ["1girl", "1boy", "hetero", "sex", "sex_from_behind", "cum", "cum_overflow"]
    visible = {"caption": "The buttocks of another person are partially visible at the "
                          "bottom-left, facing away from the viewer.", "items": []}
    kinds = [problem["kind"] for problem in moss_layout.event_missing(visible, tags)]
    assert kinds == ["missing_event", "missing_fluid"]

    written = {"caption": "From behind, his hips are pressed against her buttocks as he "
                          "enters her; cum drips down her thigh and overflows.", "items": []}
    assert moss_layout.event_missing(written, tags) == []


def test_event_missing_skips_after_sex_and_plain_scenes() -> None:
    assert moss_layout.event_missing({"caption": "She lies alone afterwards."},
                                     ["1girl", "after_sex"]) == []
    assert moss_layout.event_missing({"caption": "A cup on a table."}, ["1girl", "cup"]) == []


def test_write_soft_corrects_missing_contact_and_fluid(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """0357：主轮只写「臀部可见」⇒ 软纠正轮补后入/内射；补上就收尾，不 502。"""
    partial = {"style": "Anime cel shading.",
               "caption": "The buttocks of another person are partially visible at the bottom-left.",
               "cast": [], "items": [{"name": "girl", "caption": "A girl."}]}
    fixed = {"caption": "From behind, his hips are pressed against her buttocks as he enters "
                        "her; cum overflows and drips down her thigh."}
    chat = _wire_fake_chat(monkeypatch, [_json(_covered(partial)), _json(fixed)])
    tags = ["1girl", "1boy", "hetero", "sex", "sex_from_behind", "cum", "cum_overflow"]
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=tags)
    assert out["caption"] == fixed["caption"]
    correction = chat.calls[1][1].content[-1]["text"]
    assert "漏写" in correction and "体液" in correction
    assert "必须补上" in correction


def test_write_keeps_layout_when_soft_event_still_missing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """软闸改不回来不 502：布局仍交付，缺失留给 `layout_audit.event_gaps` 留痕。"""
    partial = {"style": "Anime cel shading.",
               "caption": "The buttocks of another person are partially visible at the bottom-left.",
               "cast": [], "items": [{"name": "girl", "caption": "A girl."}]}
    chat = _wire_fake_chat(monkeypatch, [_json(_covered(partial)),
                                         _json({"caption": partial["caption"]})])
    tags = ["1girl", "1boy", "hetero", "sex", "sex_from_behind", "cum", "cum_overflow"]
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=tags)
    assert out["caption"] == partial["caption"]
    # 纠正轮确实尝试过（不是根本没检查）
    assert len(chat.calls) >= 2


def test_write_fails_when_violation_survives_retry(
        monkeypatch: pytest.MonkeyPatch) -> None:
    bad = {"style": "Anime cel shading.", "caption": "She holds a sword.", "cast": [],
           "items": [{"name": "girl", "caption": "A girl."}]}
    _wire_fake_chat(monkeypatch, [_json(_covered(bad)), _json(_covered(bad))])
    with pytest.raises(moss_layout.MossLayoutFailed, match="纠正重试后仍存在"):
        moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                          model="m", tags=["1girl"])


# ─────────────── 输出截断：扩预算重跑（2026-11-18 真机报障回归） ───────────────
# 真机形状：输出以 {"style":"... 开头却全文没有 `}` ⇒ parse_written 报
# 「模型没有输出 JSON 对象」，用户看到的报错其实是输出顶满 max_tokens 被截断，
# 不是模型没给 JSON。纠正轮自 2026-11-18 起不再整份重写（见 _CtxBoundChat 回归）：
# 只重写冲突槽位，本机 4096 ctx 下整份回灌必然截断、扩 num_predict 不抬 num_ctx。


def _wire_budget_recorder(monkeypatch: pytest.MonkeyPatch,
                          replies: list[str]) -> tuple[_FakeChat, list[int]]:
    """与 _wire_fake_chat 同缝，但记录每次 build_model 拿到的 max_tokens。"""
    chat = _FakeChat(replies)
    budgets: list[int] = []

    def fake_build(*_a: object, **kw: object) -> _FakeChat:
        budgets.append(int(kw.get("max_tokens") or 0))
        return chat

    monkeypatch.setattr(moss_layout.vlm_batch, "file_to_datauri",
                        lambda _path: "data:image/png;base64,AAAA")
    monkeypatch.setattr(moss_layout._llm, "build_model", fake_build)
    monkeypatch.setattr(moss_layout._llm, "flatten_content", lambda content: content)
    return chat, budgets


def _bad_json() -> str:
    bad = {"style": "Anime cel shading.", "caption": "She holds a sword.", "cast": [],
           "items": [{"name": "girl", "caption": "A girl."}]}
    return _json(_covered(bad))


def test_parse_written_marks_truncation_without_closing_brace() -> None:
    # 真 `}` 缺失（截断）与真没有 JSON（模型拒答）必须分开：前者扩预算重跑，后者原样失败
    with pytest.raises(moss_layout.MossLayoutTruncated, match="中途被截断"):
        moss_layout.parse_written('{"style":"Digital anime illustration, clean lines')
    with pytest.raises(moss_layout.MossLayoutFailed, match="没有输出 JSON 对象"):
        moss_layout.parse_written("抱歉，我无法输出这段内容。")


def test_write_escalates_budget_once_when_output_truncated(
        monkeypatch: pytest.MonkeyPatch) -> None:
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    truncated = '{"style":"Digital anime illustration with clean, sharp lines'
    chat, budgets = _wire_budget_recorder(monkeypatch, [truncated, _json(_covered(good))])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert budgets == [moss_layout._BASE_BUDGET, moss_layout._ESCALATED_BUDGET]
    assert len(chat.calls) == 2


def test_write_correction_patch_retries_cleanly_when_truncated(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """新契约：纠正轮只重写冲突槽位；补写被截断 ⇒ 干净重试一次，不再整份重写/扩预算。"""
    truncated = '{"caption":"She stands by the sea'
    chat, budgets = _wire_budget_recorder(monkeypatch, [
        _bad_json(), (truncated, "length", 2058),
        _json({"caption": "She stands by the sea, both hands empty."})])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == "She stands by the sea, both hands empty."
    # 主轮 BASE；纠正补写走 ask_patch（_ESCALATED_BUDGET），没有第二次整份重写
    assert budgets == [moss_layout._BASE_BUDGET, moss_layout._ESCALATED_BUDGET,
                       moss_layout._ESCALATED_BUDGET]
    assert len(chat.calls) == 3
    instruction = chat.calls[1][1].content[-1]["text"]
    assert "完整" not in instruction


def test_write_escalation_still_truncated_is_actionable(
        monkeypatch: pytest.MonkeyPatch) -> None:
    truncated = '{"style":"Digital anime illustration with clean, sharp lines'
    _wire_budget_recorder(monkeypatch, [truncated, truncated])
    with pytest.raises(moss_layout.MossLayoutFailed,
                       match="中途被截断.*扩预算.*仍未写完") as exc:
        moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                          model="m", tags=["1girl"])
    assert "没有输出 JSON 对象" not in str(exc.value)


def test_write_correction_patch_failure_names_the_conflict_not_missing_json(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """纠正补写两次都失败 ⇒ 报错点名仍冲突的槽位＋补写失败原因，不误导成「没有 JSON」。"""
    truncated = '{"caption":"She stands by the sea'
    _wire_budget_recorder(monkeypatch, [
        _bad_json(), (truncated, "length", 2058), (truncated, "length", 2058)])
    with pytest.raises(moss_layout.MossLayoutFailed,
                       match=r"纠正重试后仍存在.*sword.*纠正补写失败") as exc:
        moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                          model="m", tags=["1girl"])
    assert "没有输出 JSON 对象" not in str(exc.value)


class _CtxBoundChat(_FakeChat):
    """本机 Ollama `-c 4096` 的替身：**要求整份 JSON 重写的请求一定写不完**。

    真机实锤（2026-11-18 `_tmp/run_0357_hand.log`，20m46s、exit=1）：主轮已经写全五段，
    只因为 caption 里一个标签没说的手持物命中硬闸，纠正轮把完整上一轮 JSON 回灌进 prompt
    ⇒ 两次 `finish_reason=length`（completion 2058 < 预算 4096）⇒ 一份本来完整的布局被
    整个丢掉报 502。`budget` 只映射 `num_predict`、不抬 `num_ctx`，所以扩到 16384 那轮
    是白花的 60~80s。「要不要整份重写」是这里唯一的分岔。
    """

    def __init__(self, main: dict, patch: dict) -> None:
        super().__init__([])
        self.main = main
        self.patch = patch
        self.kinds: list[str] = []

    def invoke(self, messages: list) -> _FakeResp:
        self.calls.append(messages)
        blocks = messages[1].content
        # 主轮只有 [digest, image] 两块；任何重试/补写都在末尾追加一块指令
        instruction = blocks[-1]["text"] if len(blocks) > 2 else ""
        if "完整" in instruction:
            self.kinds.append("full")
            return _FakeResp('{"style":"Digital anime illustration with clean lines',
                             "length", 2058)
        self.kinds.append("patch" if instruction else "main")
        return _FakeResp(_json(self.patch if instruction else self.main))


def _wire_ctx_bound(monkeypatch: pytest.MonkeyPatch, main: dict,
                    patch: dict) -> _CtxBoundChat:
    chat = _CtxBoundChat(main, patch)
    monkeypatch.setattr(moss_layout.vlm_batch, "file_to_datauri",
                        lambda _path: "data:image/png;base64,AAAA")
    monkeypatch.setattr(moss_layout._llm, "build_model", lambda *_a, **_k: chat)
    monkeypatch.setattr(moss_layout._llm, "flatten_content", lambda content: content)
    return chat


def test_write_correction_rewrites_only_the_conflicting_slot(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """0357 回归：主轮写全但 caption 命中硬闸 ⇒ 只重写那一句，布局照样落库、不再 502。"""
    bad = _covered({"style": "Anime cel shading. Palette: blue.",
                    "caption": "She holds a sword by the sea.",
                    "lighting": "Warm window light from the left."})
    fixed = {"caption": "She stands by the sea, both hands empty."}
    chat = _wire_ctx_bound(monkeypatch, bad, fixed)
    out = moss_layout.write(_graph(), "a.png", base_url="http://localhost:11434/v1",
                            api_key="", model="qwen3vl:8b", tags=["1girl"])
    assert out["caption"] == fixed["caption"]
    # 没冲突的四段逐字保留：纠正轮不该有机会重写它们（重写＝再撞一次 ctx）
    assert out["style"] == bad["style"]
    assert out["lighting"] == bad["lighting"]
    assert out["items"] == bad["items"]
    assert out["cast"] == bad["cast"]
    assert chat.kinds == ["main", "patch"]
    instruction = chat.calls[1][1].content[-1]["text"]
    assert "sword" in instruction and "caption" in instruction
    assert "完整" not in instruction


def test_write_correction_patches_conflicting_item_and_cast_slots(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """冲突落在 items/cast 上时同样只点名那几条，name 逐字对齐后原位替换。"""
    bad = _covered({"style": "Anime cel shading. Palette: blue.",
                    "caption": "She stands by the sea.",
                    "lighting": "Warm window light from the left."})
    bad["items"][1]["caption"] = "Her thigh, and she grips a lantern beside it."
    bad["cast"][0]["card"] = "A blonde girl holding a bouquet of roses."
    fixed = {"items": [{"name": "thigh_1", "caption": "Her thigh is bare."}],
             "cast": [{"name": "girl", "card": "A blonde girl with green eyes."}]}
    chat = _wire_ctx_bound(monkeypatch, bad, fixed)
    out = moss_layout.write(_graph(), "a.png", base_url="http://localhost:11434/v1",
                            api_key="", model="qwen3vl:8b", tags=["1girl"])
    assert out["caption"] == bad["caption"]
    assert {row["name"]: row["caption"] for row in out["items"]} == {
        "girl": bad["items"][0]["caption"], "thigh_1": "Her thigh is bare."}
    assert out["cast"] == fixed["cast"]
    assert chat.kinds == ["main", "patch"]
    instruction = chat.calls[1][1].content[-1]["text"]
    assert "thigh_1" in instruction and "lantern" in instruction
    assert "bouquet" in instruction


def test_violation_slots_are_the_single_owner_of_find_violations() -> None:
    """硬闸的可读清单必须逐字等于槽位清单的展开——两份判据会悄悄分叉。"""
    written = _covered({"style": "s", "caption": "She holds a sword.",
                        "lighting": "l"})
    written["items"][1]["caption"] = 'Her thigh, with "TITLE" printed on it.'
    tags = ["1girl", "bikini"]
    written["cast"][0]["card"] = "A blonde girl in a one-piece swimsuit."
    slots = moss_layout.violation_slots(written, tags)
    assert [issue for slot in slots for issue in slot["issues"]] == \
        moss_layout.find_violations(written, tags)
    assert [(slot["slot"], slot["name"]) for slot in slots] == [
        ("caption", ""), ("items", "thigh_1"), ("cast", "girl")]
    assert moss_layout.violation_slots(written, None) == []


def test_write_self_corrects_broken_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """真机形状（2026-11-18）：JSON 括号齐全但字符串里有裸引号 ⇒「Expecting ',' delimiter」，
    解析失败要带错误回灌自纠一次，而不是首轮直接 502。"""
    broken = ('{"style":"A "quoted" style. Palette: blue.","caption":"She stands.",'
              '"items":[{"name":"girl","caption":"A girl."}]}')
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    chat = _wire_fake_chat(monkeypatch, [broken, _json(_covered(good))])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert len(chat.calls) == 2
    feedback = chat.calls[1][1].content[-1]["text"]
    assert "解析错误" in feedback and "上一次输出" in feedback


def test_write_self_correction_still_broken_reports_raw(
        monkeypatch: pytest.MonkeyPatch) -> None:
    broken = '{"style":"A "quoted" style.","caption":"She stands.","items":[]}'
    _wire_fake_chat(monkeypatch, [broken, broken])
    with pytest.raises(moss_layout.MossLayoutFailed, match="模型原文开头"):
        moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                          model="m", tags=["1girl"])


def test_write_self_correction_then_escalates_on_truncation(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """自纠轮输出被截断 ⇒ 自纠与扩预算两条路径可串联（各用一次）。"""
    broken = '{"style":"A "quoted" style.","caption":"She stands.","items":[]}'
    truncated = '{"style":"Digital anime illustration with clean lines'
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    _chat, budgets = _wire_budget_recorder(monkeypatch, [broken, truncated, _json(_covered(good))])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert budgets == [moss_layout._BASE_BUDGET, moss_layout._BASE_BUDGET,
                       moss_layout._ESCALATED_BUDGET]


def test_system_requires_escaped_quotes() -> None:
    """字符串值内部的裸双引号是「Expecting ',' delimiter」的主因：SYSTEM 必须明示转义写法。"""
    assert "转义" in moss_layout.SYSTEM
    assert '\\"' in moss_layout.SYSTEM


# ─────── 截断/漏写不许当成功（2026-11-18 真机：本机 Ollama num_ctx 4096） ───────
# 用户定案：上下文被截断不能使「回到详情页重新生成」的效果变差。落地成三条契约：
# ①截断一律判截断（finish_reason=length 优先于括号判据）②items 必须覆盖全部实体
# ③重试干净重跑，绝不把上一轮全文塞回 prompt（那只会更快撞墙 ⇒ 空输出）。


def test_parse_written_treats_finish_reason_length_as_truncation() -> None:
    """看起来能解析（括号齐全）也不能收：模型自己报了到顶，语义上就是断的。"""
    complete = _json(_covered({"style": "Anime cel shading.", "caption": "She stands.",
                               "cast": [], "items": []}))
    with pytest.raises(moss_layout.MossLayoutTruncated, match="finish_reason=length"):
        moss_layout.parse_written(complete, finish_reason="length")
    # 没报 length 时同一份文本正常收（不误杀）
    assert moss_layout.parse_written(complete, finish_reason="stop")["items"]


def test_parse_written_treats_unbalanced_braces_as_truncation() -> None:
    """items 里前一项的 `}` 会让旧的「全文没有 `}`」判据误判成「JSON 写坏」⇒ 必须按括号收支判。"""
    truncated = ('{"style":"Anime cel shading.","caption":"She stands.",'
                 '"items":[{"name":"girl","caption":"A girl."},{"name":"thigh_1","caption":"Her ')
    with pytest.raises(moss_layout.MossLayoutTruncated, match="中途被截断"):
        moss_layout.parse_written(truncated)


def test_parse_written_flags_incomplete_entity_coverage() -> None:
    """模型自己停笔（finish_reason=stop 但只写 1/2 条）⇒ 不算成功，缺的实体要点名。"""
    partial = _json({"style": "Anime cel shading.", "caption": "She stands.", "cast": [],
                     "items": [{"name": "girl", "caption": "A girl."}]})
    with pytest.raises(moss_layout.MossLayoutIncomplete, match="thigh_1"):
        moss_layout.parse_written(partial, expected=["girl", "thigh_1"])
    # 不传 expected（老调用方）维持原行为；传了且全覆盖则通过
    assert moss_layout.parse_written(partial)["items"]
    assert moss_layout.parse_written(partial, expected=["girl"])["items"]


def test_write_does_not_accept_length_flagged_complete_json(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """首轮「括号齐全但 finish_reason=length」必须重跑，不能悄悄落库成正式布局。"""
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    chat, budgets = _wire_budget_recorder(
        monkeypatch, [(_json(_covered(good)), "length"), (_json(_covered(good)), "stop")])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert budgets == [moss_layout._BASE_BUDGET, moss_layout._ESCALATED_BUDGET]
    assert len(chat.calls) == 2


def test_write_retries_clean_once_when_model_stops_early(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """漏写实体 ⇒ 扩一档**干净**重跑：第二轮 prompt 与首轮逐字相同（不许回灌上轮输出）。"""
    partial = {"style": "Anime cel shading.", "caption": "She stands.", "cast": [],
               "items": [{"name": "girl", "caption": "A girl."}]}
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    chat, budgets = _wire_budget_recorder(
        monkeypatch, [_json(partial), _json(_covered(good))])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert budgets == [moss_layout._BASE_BUDGET, moss_layout._ESCALATED_BUDGET]
    assert chat.calls[1][1].content == chat.calls[0][1].content
    assert "上一次输出" not in str(chat.calls[1][1].content)


def test_write_fails_when_coverage_never_completes(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """重跑一档仍漏写 ⇒ 502，不落库（详情页下次打开会自动重来，而不是被残缺稿占位）。"""
    partial = {"style": "Anime cel shading.", "caption": "She stands.", "cast": [],
               "items": [{"name": "girl", "caption": "A girl."}]}
    _wire_budget_recorder(monkeypatch, [_json(partial), _json(partial)])
    with pytest.raises(moss_layout.MossLayoutFailed,
                       match="覆盖全部实体") as exc:
        moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                          model="m", tags=["1girl"])
    assert "thigh_1" in str(exc.value)


def test_write_self_correction_echo_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    """自纠要回灌上一轮，但必须截到 `_ECHO_LIMIT`：全文塞回去 = prompt 更大 = 必撞 ctx。"""
    long_broken = ('{"style":"A "quoted" ' + "B" * 2000
                   + '","caption":"She stands.","items":[]}')
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    chat = _wire_fake_chat(monkeypatch, [long_broken, _json(_covered(good))])
    moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                     model="m", tags=["1girl"])
    feedback = chat.calls[1][1].content[-1]["text"]
    assert "已省略" in feedback
    assert len(feedback) < len(long_broken)


def test_echo_keeps_short_text_intact() -> None:
    assert moss_layout._echo("  abc  ") == "abc"
    capped = moss_layout._echo("x" * (moss_layout._ECHO_LIMIT + 50))
    assert capped.startswith("x" * moss_layout._ECHO_LIMIT)
    assert "已省略" in capped


# ─────────── 缺口分段补齐：完整性不靠「一次写满」（2026-11-18 用户定案） ───────────
# 真机账单：qwen3vl:8b 5 条布局只 3 条写全，gemma4 11 条只 4 条写全；缺的 10 项里 8 项是
# 主体角色。本机 4096 ctx 装不下五段长文 ⇒ 缺口拆成小请求，合并由代码做。


def _patch_reply(key: str, rows: list[dict]) -> str:
    return _json({key: rows})


def test_write_fills_missing_entity_with_small_patch_round(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """主轮少写一个 object ⇒ 只补那一条（小请求），不整轮重写。"""
    partial = {"style": "Anime cel shading.", "caption": "She stands by the sea.",
               "cast": [{"name": "girl", "card": "A blonde girl."}],
               "items": [{"name": "girl", "caption": "A girl."}]}
    chat = _wire_fake_chat(monkeypatch, [
        _json(partial), _json(partial),  # 首轮 + 扩预算重跑都漏 thigh_1
        _patch_reply("items", [{"name": "thigh_1", "caption": "Her thigh is bare."}]),
    ])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert {item["name"] for item in out["items"]} == {"girl", "thigh_1"}
    assert out["style"] == partial["style"]
    patch_text = chat.calls[-1][1].content[-1]["text"]
    assert "补写" in patch_text and "thigh_1" in patch_text


def test_write_recovers_from_truncated_main_round_by_patching(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """主轮两次都截断 ⇒ 从空骨架分段补（文本 / items / 角色卡），照样交完整布局。"""
    truncated = ('{"style":"Digital anime illustration with clean lines, '
                 '"caption":"An incomplete')
    good = {"style": "Anime cel shading. Palette: blue.",
            "caption": "A detailed anime illustration of a maid by the sea.",
            "lighting": "Warm window light from the left."}
    chat = _wire_fake_chat(monkeypatch, [
        truncated, truncated,
        _json(good),
        _patch_reply("items", [{"name": "girl", "caption": "A girl."},
                               {"name": "thigh_1", "caption": "Her thigh."}]),
        _patch_reply("cast", [{"name": "girl", "card": "A blonde girl."}]),
    ])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert out["lighting"] == good["lighting"]
    assert {item["name"] for item in out["items"]} == {"girl", "thigh_1"}
    assert [card["name"] for card in out["cast"]] == ["girl"]
    assert len(chat.calls) == 5


def test_write_fails_when_patch_rounds_get_nothing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """主轮截断且补写也拿不到内容 ⇒ 502 不落库（详情页下次打开会重来）。"""
    truncated = '{"style":"Digital anime illustration with clean lines'
    _wire_fake_chat(monkeypatch, [truncated, truncated])
    with pytest.raises(moss_layout.MossLayoutFailed, match="仍不完整") as exc:
        moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                          model="m", tags=["1girl"])
    assert "首轮失败原因" in str(exc.value)


def test_write_skips_useless_escalation_when_context_is_full(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """输出没跑满 max_tokens 就到顶（本机 ctx 4096）⇒ 抬预算不会变宽，省掉整轮 60~80s。"""
    truncated = '{"style":"Digital anime illustration with clean lines'
    text_patch = {"style": "Anime cel shading. Palette: blue.",
                  "caption": "A detailed anime illustration of a maid by the sea.",
                  "lighting": "Warm window light from the left."}
    chat, budgets = _wire_budget_recorder(monkeypatch, [
        (truncated, "length", 2058),   # 预算 4096 只出了 2058 ⇒ 上下文到顶
        _json(text_patch),
        _patch_reply("items", [{"name": "girl", "caption": "A girl."},
                               {"name": "thigh_1", "caption": "Her thigh."}]),
        _patch_reply("cast", [{"name": "girl", "card": "A blonde girl."}]),
    ])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert {item["name"] for item in out["items"]} == {"girl", "thigh_1"}
    # 没有第二次「4096 整轮」——直接进补写
    assert budgets == [moss_layout._BASE_BUDGET, moss_layout._ESCALATED_BUDGET,
                       moss_layout._ESCALATED_BUDGET, moss_layout._ESCALATED_BUDGET]
    assert len(chat.calls) == 4


class _BigGapChat(_FakeChat):
    """0009 真机替身（2026-11-18）：7 实体、主轮 ctx-bound 早截断（输出仅 857 token）。

    文本/角色卡小请求装得下；items 补写一次索要 >3 条（每条 30–80 词）就顶满 ctx 截断。
    分段补写若把全部缺失 items 塞进一个请求 ⇒ 首批 6–7 条必截断 ⇒ break ⇒ 缺 items 502。
    """

    def __init__(self) -> None:
        super().__init__([])
        self.item_batches: list[int] = []

    def invoke(self, messages: list) -> _FakeResp:
        self.calls.append(messages)
        blocks = messages[1].content
        instruction = blocks[-1]["text"] if len(blocks) > 2 else ""
        if not instruction:
            return _FakeResp('{"style":"Digital anime illustration', "length", 857)
        if "逐项描述" in instruction:
            line = instruction.split("实体：", 1)[1].split("\n", 1)[0]
            names = [n.strip() for n in line.split(",") if n.strip()]
            self.item_batches.append(len(names))
            if len(names) > 3:
                return _FakeResp('{"items":[{"name":"x","caption":"trunc', "length", 857)
            return _FakeResp(_patch_reply(
                "items", [{"name": n, "caption": f"{n} appearance."} for n in names]))
        if "角色卡" in instruction:
            return _FakeResp(_patch_reply("cast", [{"name": "girl", "card": "A blonde girl."}]))
        return _FakeResp(_json({"style": "Anime cel shading. Palette: blue.",
                                "caption": "A maid by the sea.", "lighting": "Warm light."}))


def test_write_batches_items_patch_when_main_round_ctx_bound(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """0009 回归：主轮早截断 ⇒ 7 条 items 必须拆小批补（每批 ≤3），不能一次索要全部。"""
    names = ["girl", "cardigan", "white dress", "own hands together", "necklace", "cup", "flower"]
    graph = {"img_size": [768, 1536], "detail_caption": "A maid.", "vertices": [
        {"vertex_id": n, "label": "entity",
         "bbox": {"left": 0.1, "top": 0.1, "right": 0.5, "bottom": 0.5},
         "descs": [{"text": f"A {n}."}]} for n in names]}
    chat = _BigGapChat()
    monkeypatch.setattr(moss_layout.vlm_batch, "file_to_datauri",
                        lambda _path: "data:image/png;base64,AAAA")
    monkeypatch.setattr(moss_layout._llm, "build_model", lambda *_a, **_k: chat)
    monkeypatch.setattr(moss_layout._llm, "flatten_content", lambda content: content)
    out = moss_layout.write(graph, "a.png", base_url="http://localhost:11434/v1",
                            api_key="", model="qwen3vl:8b", tags=["1girl"])
    assert {item["name"] for item in out["items"]} == set(names)
    assert [card["name"] for card in out["cast"]] == ["girl"]
    assert chat.item_batches and max(chat.item_batches) <= 3


class _FullContractPatchChat(_BigGapChat):
    def invoke(self, messages: list) -> _FakeResp:
        blocks = messages[1].content
        instruction = blocks[-1]["text"] if len(blocks) > 2 else ""
        if "逐项描述" in instruction and "items 必须覆盖全部实体" in messages[0].content:
            self.calls.append(messages)
            return _FakeResp(
                '{"items":[{"name":"girl","caption":"A seated woman."},'
                '{"name":"cardigan","caption":"A beige cardigan."},'
                '{"name":"white dress","caption":"A white dress."},'
                '{"name":"own hands together","caption":"unfinished', "length", 721)
        if "实体：flower\n" in instruction:
            self.calls.append(messages)
            return _FakeResp(_patch_reply("items", [
                {"name": "flower", "caption": "A flower on the table."},
                {"name": "girl", "caption": "Unrequested replacement."},
            ]))
        return super().invoke(messages)


def test_patch_contract_does_not_demand_all_entities_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["girl", "cardigan", "white dress", "own hands together", "necklace", "cup", "flower"]
    graph = {"img_size": [832, 1216], "vertices": [
        {"vertex_id": name, "label": "entity",
         "bbox": {"left": 0.1, "top": 0.1, "right": 0.5, "bottom": 0.5},
         "descs": [{"text": f"A {name}."}]} for name in names]}
    chat = _FullContractPatchChat()
    monkeypatch.setattr(moss_layout.vlm_batch, "file_to_datauri", lambda _: "data:image/png;base64,AAAA")
    monkeypatch.setattr(moss_layout._llm, "build_model", lambda *_a, **_k: chat)
    monkeypatch.setattr(moss_layout._llm, "flatten_content", lambda content: content)
    out = moss_layout.write(graph, "a.png", base_url="http://v", api_key="", model="m")
    assert {item["name"] for item in out["items"]} == set(names)
    assert next(item["caption"] for item in out["items"] if item["name"] == "girl") == "girl appearance."
    assert chat.calls[0][0].content == moss_layout.SYSTEM
    for messages in chat.calls[1:]:
        system = messages[0].content
        assert "items 必须覆盖全部实体" not in system
        assert "只输出本轮点名的字段与实体" in system
        assert "不得改名、合并、拆分、增加" in system
        assert "WD14 标签" in system
        assert '双引号必须写成 \\"' in system
        assert messages[1].content[1]["type"] == "image_url"


class _FlowerTruncChat(_BigGapChat):
    """0009 真机第四刀替身（2026-11-18）：末批单条 flower 也 finish=length。

    模型把 flower 整条写完后继续啰嗦到 ctx 到顶 ⇒ 顶层 JSON 没闭合，但 flower 行对象闭合。
    旧 parse_patch 对 length 一律判废 ⇒ 连已写完的 flower 也丢 ⇒ 缺 items 502。
    """

    def invoke(self, messages: list) -> _FakeResp:
        blocks = messages[1].content
        instruction = blocks[-1]["text"] if len(blocks) > 2 else ""
        if "逐项描述" in instruction:
            line = instruction.split("实体：", 1)[1].split("\n", 1)[0]
            names = [n.strip() for n in line.split(",") if n.strip()]
            if names == ["flower"]:
                self.calls.append(messages)
                self.item_batches.append(1)
                return _FakeResp(
                    '{"items":[{"name":"flower","caption":"A small pink flower in the cup."},'
                    '{"name":"ramble","caption":"extra words running past the ceiling ',
                    "length", 857)
        return super().invoke(messages)


def test_write_salvages_complete_item_from_truncated_patch(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """0009 第四刀回归：末批单条 flower 截断但整条已写完 ⇒ 捞回收口，不再缺 items 502。"""
    names = ["girl", "cardigan", "white dress", "own hands together", "necklace", "cup", "flower"]
    graph = {"img_size": [768, 1536], "detail_caption": "A maid.", "vertices": [
        {"vertex_id": n, "label": "entity",
         "bbox": {"left": 0.1, "top": 0.1, "right": 0.5, "bottom": 0.5},
         "descs": [{"text": f"A {n}."}]} for n in names]}
    chat = _FlowerTruncChat()
    monkeypatch.setattr(moss_layout.vlm_batch, "file_to_datauri",
                        lambda _path: "data:image/png;base64,AAAA")
    monkeypatch.setattr(moss_layout._llm, "build_model", lambda *_a, **_k: chat)
    monkeypatch.setattr(moss_layout._llm, "flatten_content", lambda content: content)
    out = moss_layout.write(graph, "a.png", base_url="http://localhost:11434/v1",
                            api_key="", model="qwen3vl:8b", tags=["1girl"])
    assert {item["name"] for item in out["items"]} == set(names)
    assert [card["name"] for card in out["cast"]] == ["girl"]


def test_write_still_escalates_when_output_hit_the_budget(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """输出跑满 max_tokens 才停（输出预算给小了）⇒ 仍要先扩预算重跑，别误杀云端。"""
    truncated = '{"style":"Digital anime illustration with clean lines'
    good = {"style": "Anime cel shading.", "caption": "She stands by the sea.", "cast": [],
            "items": [{"name": "girl", "caption": "A girl."}]}
    chat, budgets = _wire_budget_recorder(monkeypatch, [
        (truncated, "length", moss_layout._BASE_BUDGET), _json(_covered(good))])
    out = moss_layout.write(_graph(), "a.png", base_url="http://v", api_key="k",
                            model="m", tags=["1girl"])
    assert out["caption"] == good["caption"]
    assert budgets == [moss_layout._BASE_BUDGET, moss_layout._ESCALATED_BUDGET]
    assert len(chat.calls) == 2


def test_parse_patch_only_returns_present_keys() -> None:
    patch = moss_layout.parse_patch(
        '{"items":[{"name":"thigh_1","caption":"Her thigh."}]}', finish_reason="stop")
    assert patch == {"items": [{"name": "thigh_1", "caption": "Her thigh."}]}
    with pytest.raises(moss_layout.MossLayoutTruncated, match="补写"):
        moss_layout.parse_patch('{"items":[{"name":"girl","caption":"A ',
                                finish_reason="length")


def test_parse_patch_salvages_complete_row_when_truncated() -> None:
    """截断但 flower 整条已写完（顶层数组没闭合）⇒ 捞回 flower，残缺的 ramble 半句不收。"""
    raw = ('{"items":[{"name":"flower","caption":"A pink flower in the cup."},'
           '{"name":"ramble","caption":"extra words past the ceiling ')
    patch = moss_layout.parse_patch(raw, finish_reason="length")
    assert patch == {"items": [{"name": "flower", "caption": "A pink flower in the cup."}]}


def test_parse_patch_salvages_closed_object_on_length() -> None:
    """顶层 JSON 闭合后模型继续啰嗦到 length ⇒ raw_decode 取整份，不因 length 一律判废。"""
    raw = '{"items":[{"name":"flower","caption":"A pink flower."}]} trailing rambling'
    patch = moss_layout.parse_patch(raw, finish_reason="length")
    assert patch == {"items": [{"name": "flower", "caption": "A pink flower."}]}


# ─────────── 残缺检测：详情页据此自动补生成（2026-11-18 用户定案） ───────────
# `compose` 给每个实体各补一条 item ⇒ 光看条数永远「齐」；只能比对「是不是 GBC 原文」。

def test_layout_gap_is_empty_for_fresh_compose() -> None:
    payload = moss_layout.compose(_graph(), _written())
    assert moss_layout.layout_gap(_graph(), payload) == []


def test_layout_gap_flags_gbc_fallback_item() -> None:
    payload = moss_layout.compose(_graph(), _written())
    payload["layout"]["items"][1]["caption"] = "A thigh with a strap."  # GBC 原描述
    assert moss_layout.layout_gap(_graph(), payload) == ["thigh_1"]
    # 角色被 align_character_pose 改写过也要认出来
    graph = _graph()
    graph["vertices"][0]["descs"] = [{"text": "She is seated on the sand."}]
    payload = moss_layout.compose(graph, _written(), tags=["on_stomach"])
    payload["layout"]["items"][0]["caption"] = moss_layout.align_character_pose(
        "She is seated on the sand.", ["on_stomach"])
    assert "girl" in moss_layout.layout_gap(graph, payload, ["on_stomach"])


def test_layout_gap_flags_missing_character_card() -> None:
    written = _written()
    written["cast"] = []
    payload = moss_layout.compose(_graph(), written)
    assert moss_layout.layout_gap(_graph(), payload) == ["girl"]


def test_layout_gap_ignores_absent_layout() -> None:
    assert moss_layout.layout_gap(_graph(), {}) == []
    assert moss_layout.layout_gap(_graph(), {"layout": {}, "parts": {}}) == []


def test_gbc_graph_reports_layout_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """`/gbc-graph` 要把残缺实体名回给前端——详情页据此自动补生成，不必手动重跑 GBC。"""
    from app.routers import rag as rag_router
    from app.services import gbc_store

    payload = moss_layout.compose(_graph(), _written())
    payload["layout"]["items"][1]["caption"] = "A thigh with a strap."
    monkeypatch.setattr(gbc_store, "get", lambda _id: {
        "graph": _graph(), "moss_layout": payload, "engine": {"tags": []},
        "created_at": 1, "repo_id": "home", "moss": {}, "moss_draft": {},
    })
    out = rag_router.gbc_graph(rag_router.GbcGraphRequest(id="a1"))
    assert out["layout_gap"] == ["thigh_1"]
    assert out["moss_layout"] == payload


def test_moss_read_timeout_is_raised_on_loopback_only(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """本机/代理路径 llm 只给 120s，而真机单轮可到 125.8s ⇒ MOSS 抬到 150s；公网直连不动。"""
    seen: list = []

    def fake_build(*_a: object, **kw: object) -> _FakeChat:
        seen.append(kw.get("timeout_override"))
        return _FakeChat([_json(_covered({
            "style": "Anime cel shading.", "caption": "She stands by the sea.",
            "cast": [], "items": []}))])

    monkeypatch.setattr(moss_layout.vlm_batch, "file_to_datauri",
                        lambda _path: "data:image/png;base64,AAAA")
    monkeypatch.setattr(moss_layout._llm, "build_model", fake_build)
    monkeypatch.setattr(moss_layout._llm, "flatten_content", lambda content: content)

    moss_layout.write(_graph(), "a.png", base_url="http://127.0.0.1:11434/v1",
                      api_key="k", model="m", tags=["1girl"])
    moss_layout.write(_graph(), "a.png", base_url="https://api.example.com/v1",
                      api_key="k", model="m", tags=["1girl"], proxy="http://127.0.0.1:7890")
    moss_layout.write(_graph(), "a.png", base_url="https://api.example.com/v1",
                      api_key="k", model="m", tags=["1girl"])
    assert seen == [moss_layout._MOSS_TIMEOUT_S, moss_layout._MOSS_TIMEOUT_S, None]
    assert moss_layout._MOSS_TIMEOUT_S == 150.0


def test_compose_folds_style_cast_lighting_into_summary_caption() -> None:
    out = moss_layout.compose(_graph(), _written())
    layout = out["layout"]
    caption = layout["summary"]["caption"]
    assert layout["summary"]["canvas"] == "single"
    assert caption.startswith("An anime cel-shaded illustration")
    assert "A detailed anime illustration of a maid standing" in caption
    assert "Characters: A blonde girl with green eyes in a black maid dress." in caption
    assert caption.endswith(
        "Lighting: Warm window light from the left, soft shadows falling to the right.")
    assert layout["bbox_coord_space"] == "abs_centralized"
    assert layout["bbox_format"] == "yxyx"
    assert "name" not in layout["items"][0]


def test_compose_prepends_card_to_character_and_keeps_object() -> None:
    out = moss_layout.compose(_graph(), _written())
    girl, thigh = out["layout"]["items"]
    assert girl["label"] == "character"
    assert girl["caption"].startswith("A blonde girl with green eyes in a black maid dress.")
    assert girl["caption"].endswith("She stands three-quarter view, filling most of the frame.")
    assert thigh["label"] == "object"
    assert thigh["caption"] == "Her thigh is partly covered by the yellow skirt."
    assert out["parts"]["cast"] == [
        {"name": "girl", "card": "A blonde girl with green eyes in a black maid dress."}]


def test_compose_matches_by_name_and_falls_back_to_gbc_text() -> None:
    written = _written()
    written["items"] = [
        {"name": "Girl", "caption": "The girl faces the window."},
        {"name": "skirt", "caption": "Not a GBC entity."},
    ]
    out = moss_layout.compose(_graph(), written)
    girl, thigh = out["layout"]["items"]
    assert girl["caption"].endswith("The girl faces the window.")
    # 没提到 GBC 实体 ⇒ 退回它的原描述，不丢项
    assert thigh["caption"] == "A thigh with a strap."
    assert [entry["name"] for entry in out["parts"]["items"]] == ["girl", "thigh_1"]


def test_character_fallback_aligns_stale_sitting_with_pose_tags() -> None:
    graph = _graph()
    graph["vertices"][0]["descs"] = [
        {"text": "She is shown from behind, sitting with her legs spread."}]
    written = _written()
    written["items"] = [{"name": "thigh_1", "caption": "Her thigh is partly covered."}]
    out = moss_layout.compose(graph, written, tags=["on_stomach", "lying", "looking_back"])
    caption = out["layout"]["items"][0]["caption"]
    assert "lying face-down on her stomach" in caption
    assert "sitting" not in caption.lower()


def test_character_fallback_keeps_stale_pose_without_tags() -> None:
    graph = _graph()
    graph["vertices"][0]["descs"] = [{"text": "She is seated on the sand."}]
    written = _written()
    written["items"] = [{"name": "thigh_1", "caption": "Her thigh."}]
    out = moss_layout.compose(graph, written)
    assert "seated" in out["layout"]["items"][0]["caption"].lower()


def test_align_character_pose_handles_verbs_and_case() -> None:
    assert (moss_layout.align_character_pose("She sits on the sand.", ["on_stomach"])
            == "She lies face-down on her stomach on the sand.")
    assert (moss_layout.align_character_pose("Sitting on the sand.", ["on_stomach"])
            == "Lying face-down on her stomach on the sand.")
    assert (moss_layout.align_character_pose("She is seated.", ["on_back"])
            == "She is lying face-up on her back.")


def test_compose_dedupes_cast_line_and_skips_duplicate_card() -> None:
    written = _written()
    written["cast"].append({"name": "girl", "card": "A blonde girl with green eyes in a black maid dress."})
    out = moss_layout.compose(_graph(), written)
    caption = out["layout"]["summary"]["caption"]
    assert caption.count("Characters:") == 1
    # 角色卡在 summary 只出现一次（Characters 行），角色项里再前置一次
    both = caption + " " + out["layout"]["items"][0]["caption"]
    assert both.count("A blonde girl with green eyes") == 2


def test_parse_written_accepts_first_object_when_model_emits_two() -> None:
    """真机形状：本地小模型把同一份 JSON 写了两遍（尾部 `}{"style"...`）⇒ 别报 Extra data 判废。"""
    one = _json(_covered({"style": "Anime cel shading.", "caption": "She stands.",
                          "cast": [], "items": []}))
    out = moss_layout.parse_written(one + "\n" + one, expected=["girl", "thigh_1"])
    assert len(out["items"]) == 2


def test_parse_written_strips_fence_and_prose() -> None:
    raw = """好的，结果如下：
```json
{"style":"Anime style. Palette: blue.","caption":"A detailed anime illustration.",
 "lighting":"Soft daylight.","cast":[],"items":[{"name":"girl","caption":"She stands."}]}
```"""
    out = moss_layout.parse_written(raw)
    assert out["style"] == "Anime style. Palette: blue."
    assert out["cast"] == []
    assert out["items"] == [{"name": "girl", "caption": "She stands."}]


@pytest.mark.parametrize("raw", [
    "",
    "没有 JSON",
    '{"style":"x","caption":"y","items":[]}',
])
def test_parse_written_rejects_unusable(raw: str) -> None:
    with pytest.raises(moss_layout.MossLayoutFailed):
        moss_layout.parse_written(raw)


def test_route_forwards_wire_and_maps_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from app.routers import rag as rag_router
    from app.services import asset_library

    seen: dict = {}

    def fake(asset_id: str, **kwargs):
        seen.update({"id": asset_id, **kwargs})
        return {"ok": True, "layout": {}, "parts": {}, "elapsed_s": 1.2}

    monkeypatch.setattr(asset_library, "moss_layout_asset", fake)
    out = rag_router.moss_layout(rag_router.MossLayoutRequest(
        id="a1", vlm_base_url="http://v1", vlm_model="vlm", vlm_api_key="k",
        vlm_proxy="http://p", hint="电影感"))
    assert out["ok"] is True
    assert seen == {"id": "a1", "vlm_base_url": "http://v1", "vlm_model": "vlm",
                    "vlm_api_key": "k", "vlm_proxy": "http://p", "hint": "电影感"}

    for exc, status in ((moss_layout.MossLayoutUnavailable("x"), 503),
                        (moss_layout.MossLayoutFailed("x"), 502),
                        (asset_library.AssetMissing("x"), 404),
                        (ValueError("x"), 400)):
        def boom(_id: str, *, _exc=exc, **kwargs):
            raise _exc

        monkeypatch.setattr(asset_library, "moss_layout_asset", boom)
        with pytest.raises(HTTPException) as info:
            rag_router.moss_layout(rag_router.MossLayoutRequest(id="a1"))
        assert info.value.status_code == status


def test_asset_guard_requires_gbc_graph(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import asset_library, gbc_store

    monkeypatch.setattr(gbc_store, "get", lambda _id: None)
    with pytest.raises(ValueError, match="还没有 GBC 场景图"):
        asset_library.moss_layout_asset(
            "a1", vlm_base_url="http://v", vlm_model="m", vlm_api_key="k")


def test_asset_maps_queue_timeout_to_layout_failure(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """排队等太久 ⇒ 502 并说清「前面还有几个」，不是静默占位/无限等（2026-11-18 用户定案）。"""
    from pathlib import Path

    from app.services import asset_library, asset_store, gbc_store
    from app.services import thumbnail_store, vlm_queue

    monkeypatch.setattr(gbc_store, "get", lambda _id: {"graph": _graph()})
    monkeypatch.setattr(asset_store, "get_row", lambda _id: {"image_url": "/pictures/a.png"})
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))

    def boom(*, wait_s: float, what: str = "") -> None:
        raise vlm_queue.GateTimeout(
            f"{what}排队超时（等了 {int(wait_s)}s，前面还有 1 个）")

    monkeypatch.setattr(vlm_queue.moss_gate, "slot", boom)
    with pytest.raises(moss_layout.MossLayoutFailed, match="排队超时"):
        asset_library.moss_layout_asset(
            "a1", vlm_base_url="http://v", vlm_model="m", vlm_api_key="k")


def test_vlm_capacity_route_forwards_wire(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import rag as rag_router
    from app.services import vlm_capacity

    seen: dict = {}

    def fake(base_url: str, model: str) -> dict:
        seen.update({"base": base_url, "model": model})
        return {"local": True, "concurrency": 1, "reason": "只够一份"}

    monkeypatch.setattr(vlm_capacity, "probe", fake)
    out = rag_router.vlm_capacity(rag_router.VlmCapacityRequest(
        vlm_base_url="http://127.0.0.1:11434/v1", vlm_model="gemma4:e4b-it-q4_K_M"))
    assert out["concurrency"] == 1
    assert seen == {"base": "http://127.0.0.1:11434/v1", "model": "gemma4:e4b-it-q4_K_M"}


def test_asset_guard_rejects_graph_without_entities(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import asset_library, gbc_store

    monkeypatch.setattr(gbc_store, "get", lambda _id: {
        "graph": {"img_size": [100, 100],
                  "vertices": [{"label": "image", "bbox": {"left": 0.0, "top": 0.0,
                                                          "right": 1.0, "bottom": 1.0}}]},
    })
    with pytest.raises(ValueError, match="没有实体"):
        asset_library.moss_layout_asset(
            "a1", vlm_base_url="http://v", vlm_model="m", vlm_api_key="k")


def test_asset_requires_local_image_and_vlm(monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    from app.services import asset_library, asset_store, gbc_store, thumbnail_store

    monkeypatch.setattr(gbc_store, "get", lambda _id: {"graph": _graph()})
    monkeypatch.setattr(asset_store, "get_row", lambda _id: {"image_url": "/pictures/a.png"})

    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: None)
    with pytest.raises(ValueError, match="本机留存图片"):
        asset_library.moss_layout_asset(
            "a1", vlm_base_url="http://v", vlm_model="m", vlm_api_key="k")

    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    with pytest.raises(moss_layout.MossLayoutUnavailable):
        asset_library.moss_layout_asset(
            "a1", vlm_base_url="", vlm_model="", vlm_api_key="k")


def test_asset_composes_and_persists_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path
    from typing import cast

    from app.services import asset_library, asset_store, gbc_store, thumbnail_store

    monkeypatch.setattr(gbc_store, "get", lambda _id: {"graph": _graph()})
    monkeypatch.setattr(asset_store, "get_row", lambda _id: {"image_url": "/pictures/a.png"})
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(moss_layout, "write", lambda *_a, **_k: _written())
    persisted: dict = {}

    def save_layout(asset_id: str, payload: dict) -> bool:
        persisted.update({"id": asset_id, **payload})
        return True

    monkeypatch.setattr(gbc_store, "save_layout", save_layout)
    out = asset_library.moss_layout_asset(
        "a1", vlm_base_url="http://v", vlm_model="deepseek-flash",
        vlm_api_key="k", hint="电影感")

    assert out["ok"] is True
    assert out["model"] == "deepseek-flash"
    layout = cast(dict, out["layout"])
    assert [item["label"] for item in layout["items"]] == ["character", "object"]
    assert persisted["id"] == "a1"
    assert persisted["layout"] == out["layout"]
    assert persisted["parts"]["cast"][0]["name"] == "girl"


def test_asset_passes_engine_tags_and_falls_back_to_row_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    from pathlib import Path

    from app.services import asset_library, asset_store, gbc_store, thumbnail_store

    seen: list[object] = []
    monkeypatch.setattr(thumbnail_store, "local_path_of_url", lambda _url: Path("a.png"))
    monkeypatch.setattr(moss_layout, "write",
                        lambda *_a, **kwargs: seen.append(kwargs.get("tags")) or _written())
    monkeypatch.setattr(gbc_store, "save_layout", lambda *_a, **_k: True)

    monkeypatch.setattr(gbc_store, "get", lambda _id: {
        "graph": _graph(), "engine": {"tags": ["on_stomach", "lying"]}})
    monkeypatch.setattr(asset_store, "get_row", lambda _id: {
        "image_url": "/pictures/a.png", "tags_json": '["sitting"]'})
    asset_library.moss_layout_asset("a1", vlm_base_url="http://v", vlm_model="m", vlm_api_key="k")
    assert seen[-1] == ["on_stomach", "lying"]

    monkeypatch.setattr(gbc_store, "get", lambda _id: {"graph": _graph(), "engine": {}})
    monkeypatch.setattr(asset_store, "get_row", lambda _id: {
        "image_url": "/pictures/a.png", "tags_json": '["on_stomach", "barefoot"]'})
    asset_library.moss_layout_asset("a1", vlm_base_url="http://v", vlm_model="m", vlm_api_key="k")
    assert seen[-1] == ["on_stomach", "barefoot"]


def test_compose_canvas_follows_tags() -> None:
    """官方交付形 canvas ∈ single|multi：双人标签 ⇒ multi，不传标签维持 single。"""
    out = moss_layout.compose(_graph(), _written(), tags=["1girl", "1boy", "hetero"])
    assert out["layout"]["summary"]["canvas"] == "multi"
    out2 = moss_layout.compose(_graph(), _written(), tags=["1girl"])
    assert out2["layout"]["summary"]["canvas"] == "single"
    assert moss_layout.compose(_graph(), _written())["layout"]["summary"]["canvas"] == "single"
