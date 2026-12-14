"""角色当前状态卡（2026-11-12）。

这里锁的是**串人**与**编造**两类失败：真机 `示例作品甲 SAVE02` 第 19 轮里，埃吉尔的名字出现在
下一句，而「她手里捏着那份抄本」实际是奥古斯特的动作——若按「命中句 ±1」取窗口，参考图
就会画成埃吉尔拿抄本。同样，`[在场]` 只有位置/动作时不能编出服装，性别表与正文冲突时
不能直接把表值喂给编译器。
"""

from app.services import character_state_card


def _fake_appearance(monkeypatch, *, appearance="", gender="", source="none"):
    """外貌/性别走真实接缝（`collect_appearance`），测试只换它的返回值，不碰文件系统。"""
    monkeypatch.setattr(
        character_state_card.character_portrait, "collect_appearance",
        lambda *args, **kwargs: {
            "appearance": appearance, "gender": gender, "source": source,
        },
    )


def test_state_window_keeps_only_named_sentences():
    text = (
        "埃吉尔低头看着两只叠在一起的手，没有说话。"
        "她手里捏着那份抄本，走上最后一级就停了，靠在栏杆的立柱边上。"
        "奥古斯特从梯口转上来，螺甸紫的长发在应急灯下泛着一点灰。"
    )
    # others 必须传全：漏传会让「她」句被当成单人场面的代词句收进来。
    window, evidence = character_state_card.state_window(
        text, "埃吉尔", others=["奥古斯特", "腓特烈"],
    )
    assert "抄本" not in window
    assert "螺甸紫" not in window
    assert window.startswith("埃吉尔低头看着两只叠在一起的手")
    assert evidence == ["埃吉尔低头看着两只叠在一起的手，没有说话。"]


def test_state_window_drops_dialogue_including_other_names():
    text = (
        "奥古斯特往前走了两步，声音不高，也不急。"
        "「今年配给IB031的制式戒只有两枚，一枚在腓特烈大人的中指上，一枚在你手里。」"
        "腓特烈翻了个身。"
    )
    window, _ = character_state_card.state_window(text, "腓特烈")
    assert window == "腓特烈翻了个身。"


def test_state_window_skips_pronoun_led_sentences():
    text = "她的眼睛从埃吉尔脸上移到他脸上，停了一停。"  # 主语是「她」，不是埃吉尔
    window, evidence = character_state_card.state_window(text, "埃吉尔", others=["奥古斯特"])
    assert window == ""
    assert evidence == []


def test_pronoun_sentences_rejected_when_character_never_named():
    """真机回归：腓特烈没在 turn 19 被点名，那些「她」是埃吉尔（握手/尾巴）。"""
    text = (
        "五指扣住她拿戒指的那只手，力道不轻。\n\n"
        "她的手指凉，掌心却热，整只手在他掌里停住。\n\n"
        "她那条尾巴从他腿边扫过去，末端在他裤管上轻轻磕着。"
    )
    window, evidence = character_state_card.state_window(
        text, "腓特烈", others=["埃吉尔", "奥古斯特"],
    )
    assert window == ""
    assert evidence == []


def test_pronoun_sentences_kept_in_single_actor_fragment_with_name():
    """示例作品乙那种单人片段仍要能收「她」句，不能被上一条修法误伤。"""
    text = "示例角色甲把外衫褪到石案上。\n\n她抬起眼，眼睛还很亮。"
    window, _ = character_state_card.state_window(text, "示例角色甲")
    assert "示例角色甲把外衫褪到石案上" in window
    assert "她抬起眼" in window


def test_pronoun_sentences_before_target_is_named_are_not_stolen():
    """turn 18 真机：前半段「她递交接单」是别人，腓特烈到卧室段才被点名。"""
    text = (
        "她把两张交接单并在一起递过来，钢笔已经拔了帽。\n\n"
        "她皱了下眉，脚步却没停。\n\n"
        "腓特烈没睡实，项圈上的链子绕在手腕上，听见脚步就睁了眼，把被子往下推了一截。\n\n"
        "她把身子撑起来，动作里有一点费力。"
    )
    window, _ = character_state_card.state_window(
        text, "腓特烈", others=["埃吉尔", "奥古斯特"],
    )
    assert "交接单" not in window
    assert "钢笔" not in window
    assert "腓特烈没睡实" in window
    assert "她把身子撑起来" in window


def test_state_window_keeps_she_sentences_in_single_character_paragraph():
    """示例作品乙的实验片段通篇只有示例角色甲一人（多数句子以「她」开头），必须收。"""
    text = (
        "日头爬到檐角那株狐尾槐的树冠上。"
        "示例角色甲便从前殿回来了。"
        "她走得比平日急，靴底在窄道上连声响。"
        "她把剑搁在门后，走过去在石案边坐下。"
    )
    window, _ = character_state_card.state_window(text, "示例角色甲", others=["示例角色乙", "示例角色丁"])
    assert "她走得比平日急" in window
    assert "她把剑搁在门后" in window


def test_state_window_drops_she_sentences_when_paragraph_has_others():
    """段落里还有别的在场角色 ⇒ 「她」归属不可判，整段不收（防串人）。"""
    text = (
        "奥古斯特从梯口转上来。"
        "她手里捏着那份抄本，靠在栏杆的立柱边上。"
        "埃吉尔低头看着两只叠在一起的手。"
    )
    window, _ = character_state_card.state_window(
        text, "埃吉尔", others=["奥古斯特", "腓特烈"],
    )
    assert "抄本" not in window
    assert "埃吉尔低头看着两只叠在一起的手" in window


def test_clean_text_restores_jailbreak_markers():
    """`@嘴@(唇)@` 是防拦截拆字，还原成「嘴唇」再进画面描述。"""
    cleaned = character_state_card._clean_text("示例角色乙@嘴@(唇)@从上面松开。")
    assert "@" not in cleaned
    assert "嘴唇" in cleaned


def test_clean_text_drops_roll_panel():
    """`<roll>` 里的 `[TYPE]/[SKILL] 75[基础45（…）]` 是数值面板，不是画面。"""
    text = (
        "<status>[在场] 示例角色乙</status>"
        "<roll>[TYPE] 反攻夺取主导权[SKILL] 75[基础45（…）+20（…）]</roll>"
        "<content>示例角色乙跪坐着，抬眼看他。</content>"
    )
    cleaned = character_state_card._clean_text(text)
    assert "[TYPE]" not in cleaned
    assert "[SKILL]" not in cleaned
    assert "示例角色乙跪坐着" in cleaned


def test_wardrobe_reads_present_parentheses_not_other_dialogue(monkeypatch):
    _fake_appearance(monkeypatch)
    card = character_state_card.extract_state_card(
        base="", repo_id="", name="腓特烈",
        text="「你该去量礼服，腓特烈。」腓特烈把被子往下推了一截。",
        present="腓特烈（白色婚纱，项圈藏在头纱下）；埃吉尔（二楼走廊）",
    )
    assert card["wardrobe"] == "白色婚纱，项圈藏在头纱下"


def test_wardrobe_never_borrowed_from_other_character_lines(monkeypatch):
    _fake_appearance(monkeypatch)
    card = character_state_card.extract_state_card(
        base="", repo_id="", name="腓特烈",
        text="奥古斯特穿着黑丝女仆装站在门口。腓特烈翻了个身。",
        present="腓特烈（卧室）",
    )
    assert card["wardrobe"] == ""
    assert "wardrobe" in card["missing"]


def test_gender_conflict_clears_table_value(monkeypatch):
    _fake_appearance(monkeypatch, appearance="暗黄色长发", gender="男", source="merged")
    card = character_state_card.extract_state_card(
        base="", repo_id="", name="腓特烈",
        text="腓特烈把被子往下推了一截，她听见脚步就睁了眼。",
    )
    assert card["identity"]["gender"] == ""
    assert any(item.startswith("gender_conflict") for item in card["missing"])


def test_gender_kept_when_text_agrees(monkeypatch):
    _fake_appearance(monkeypatch, gender="女", source="merged")
    card = character_state_card.extract_state_card(
        base="", repo_id="", name="奥古斯特",
        text="奥古斯特往前走了两步，她声音不高。",
    )
    assert card["identity"]["gender"] == "女"
    assert not any(item.startswith("gender_conflict") for item in card["missing"])


def test_missing_state_is_reported_not_filled(monkeypatch):
    _fake_appearance(monkeypatch)
    card = character_state_card.extract_state_card(
        base="", repo_id="", name="腓特烈",
        text="奥古斯特从梯口转上来。",
    )
    assert card["state_text"] == ""
    assert "current_state" in card["missing"]
    assert card["evidence"] == []


def test_missing_base_image_is_reported(monkeypatch):
    _fake_appearance(monkeypatch)
    card = character_state_card.extract_state_card(
        base="", repo_id="", name="埃吉尔",
        text="埃吉尔低头看着两只叠在一起的手。",
    )
    assert "base_image" in card["missing"]


def test_empty_name_raises():
    try:
        character_state_card.extract_state_card(base="", repo_id="", name="  ", text="x")
    except ValueError:
        return
    raise AssertionError("空角色名必须抛 ValueError")


def test_state_hash_changes_with_wardrobe():
    base = {
        "name": "腓特烈",
        "identity": {"appearance": "白发", "base_image": "b.png"},
        "wardrobe": "白色婚纱",
        "state_text": "腓特烈坐着。",
        "scene_context": {"locale": "卧室", "lighting": ""},
    }
    changed = dict(base, wardrobe="黑色长裙")
    assert character_state_card.state_hash(base) != character_state_card.state_hash(changed)
    assert character_state_card.state_hash(base) == character_state_card.state_hash(dict(base))


def test_build_state_scene_locks_single_subject_and_viewpoint(monkeypatch):
    _fake_appearance(monkeypatch, appearance="白发、龙角", gender="女", source="merged")
    card = character_state_card.extract_state_card(
        base="", repo_id="", name="埃吉尔",
        text="埃吉尔低头看着两只叠在一起的手，没有说话。",
        locale="二楼走廊", lighting={"sources": ["lamplight"], "time": "early morning"},
    )
    scene = character_state_card.build_state_scene(card)
    assert scene["actors"] == ["埃吉尔"]
    assert scene["frame_subjects"] == ["埃吉尔"]
    assert scene["viewpoint"] == "third_person"
    assert scene["narrator"] == ""
    assert scene["aspect_ratio"] == "9:16"
    assert "二楼走廊" in scene["locale"]
    assert "lamplight" in scene["locale"] and "early morning" in scene["locale"]
    # 取景前缀必须在状态之前：参考图要当全身锚点，缺脚等于废图（2026-11-12 真机首图实锤）。
    assert scene["narrative"].startswith("全身竖构图")
    assert "埃吉尔低头" in scene["narrative"]


def test_build_state_scene_falls_back_to_framing_without_state():
    card = {
        "name": "腓特烈", "identity": {"appearance": ""}, "wardrobe": "",
        "state_text": "", "scene_context": {},
    }
    scene = character_state_card.build_state_scene(card)
    assert "腓特烈" in scene["narrative"]
    assert "全身入镜" in scene["narrative"]


# ══════════════════════════════════════════════════════════════════════════════
# 第 111 刀（2026-11-13 用户定案）：服装以当前状态为准；条目/表格/角色卡一般提供
# 外貌，其服装仅作信息补充 ⇒ 状态给了服装时卡服装分句不得并存（单槽位覆盖）。
# 真机实锤：镜5 成图混入卡默认「黑丝袜/黑高跟/侧开衩裙」，与婚纱锚点冲突。
# ══════════════════════════════════════════════════════════════════════════════

_CARD_APP = (
    "甲：【外貌】身高近两米，比乙高出一个头。暗黄色长发、温柔理性的眉眼。"
    "连衣裙侧开衩到大腿根，黑色连裤袜在大腿根有魅惑花纹，踩着黑色高跟鞋。"
    "魔戒改造后乳房二次发育、常年溢乳。"
)


def test_第111刀_状态服装在场_卡服装分句剔除_外貌保留():
    out = character_state_card.strip_card_wardrobe_when_state_present(
        _CARD_APP, "甲：白色婚纱，项圈藏在头纱下")
    assert "连衣裙" not in out
    assert "连裤袜" not in out
    assert "高跟鞋" not in out
    assert "暗黄色长发" in out, "外貌分句保留（卡一般提供外貌）"
    assert "常年溢乳" in out, "非服装状态事实保留"


def test_第111刀_状态空_卡服装保留作补充_逐字节不变():
    assert character_state_card.strip_card_wardrobe_when_state_present(
        _CARD_APP, "") == _CARD_APP
    assert character_state_card.strip_card_wardrobe_when_state_present(
        _CARD_APP, "   ") == _CARD_APP


def test_第111刀_空外貌_原样返回():
    assert character_state_card.strip_card_wardrobe_when_state_present(
        "", "甲：白色婚纱") == ""


def test_第111刀_全是服装分句_状态在场时清空而不回填():
    out = character_state_card.strip_card_wardrobe_when_state_present(
        "黑色连裤袜，踩着黑色高跟鞋。", "甲：白色婚纱")
    assert out.strip() == ""


def test_第115刀_状态同款服装_卡分句保留作信息补充():
    """冲突语义（第 115 刀复议）：同件保留（采集真源不毁），不同件剔除。"""
    out = character_state_card.strip_card_wardrobe_when_state_present(
        "甲：白色婚纱，黑色长发，黑丝袜", "甲：白色婚纱，项圈藏在头纱下")
    assert "白色婚纱" in out, "与状态同件的卡服装分句保留（信息补充）"
    assert "黑色长发" in out, "非服装事实永远保留"
    assert "黑丝袜" not in out, "与状态不同件（两套衣服）⇒ 剔"


def test_第120刀_角色卡宏解析():
    """第 120 刀：{{user}}/{{char}} 是合法卡片宏，进提示词前解析成真实称呼——
    原样保留会触发第 67 刀花括号闸 ⇒ 整稿判空（DeepSeek 真机 18/19 镜空稿实锤）。"""
    from app.services import prompt_clean
    text = "身高近两米，比 {{user}} 高出一个头；{{char}} 的 {{char}} 戒指"
    out = prompt_clean.resolve_card_macros(text, user_name="我", char_name="腓特烈")
    assert "{{" not in out and "}}" not in out
    assert "比 我 高出一个头" in out
    assert "腓特烈 的 腓特烈 戒指" in out
    # 缺省兜底（英文安全，供图片提示词）。
    out2 = prompt_clean.resolve_card_macros("taller than {{user}}", user_name="", char_name="")
    assert out2 == "taller than user"
    # 未知宏原样保留（不误伤）。
    assert prompt_clean.resolve_card_macros("{{random_macro}}", user_name="我") == "{{random_macro}}"
    assert prompt_clean.resolve_card_macros("", user_name="我") == ""


def test_宏语法单一属主_带数字宏名与登记表同口径():
    """2026-11-18 收口：resolve_card_macros 的 token 语法只认 `preset_store.CONTENT_MACRO_RE`
    一份（允许数字），不再自持 `[A-Za-z_]+` 第二正则——`{{char1}}`（未登记宏）在两套
    口径下都原样保留，将来给登记表加带数字宏名时两侧不劈叉。"""
    from app.services import preset_store, prompt_clean
    assert prompt_clean.resolve_card_macros(
        "{{char1}}", user_name="我", char_name="腓") == "{{char1}}"       # 未登记 ⇒ 原样
    assert prompt_clean.resolve_card_macros(
        "{{USER}}", user_name="我") == "我"                               # 大小写不敏感（ST 惯例）
    assert preset_store.strip_content_macros("{{user}}ok{{char1}}") == "ok{{char1}}"
