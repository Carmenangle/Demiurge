"""场景卡抽取与空场景提示词（2026-11-12）。"""

from app.services import scene_card


def test_room_reference_keeps_the_carpet_path_and_entrance_separate():
    card = scene_card.extract_scene_card("旧仓库里，红毯从侧门一直铺到中央高台的木阶。", locale="旧仓库")
    props = {item["item"]: item["position"] for item in card["fixed_props"]}
    architecture = {item["item"]: item["position"] for item in card["architecture"]}
    assert architecture["side door"] == "entrance"
    assert "steps" in architecture
    assert props["red carpet"] == "from the side door to the steps of the central platform"
    assert "red carpet from the side door to the steps of the central platform" in scene_card.build_scene_prompt(card)

WAREHOUSE = (
    "旧仓库的木门前铺着红毯，门框缠着白纱，红毯一直铺到仓库中央的木板台子。\n"
    "腓特烈从侧门走进来，白色婚纱拖在红毯上。\n"
    "她停在台前。"
)

LIT_HALL = "黄昏的光从左侧窗户照进礼堂，吊灯昏黄，红毯铺在中央。"


def _positions(entries: list[dict]) -> dict[str, str]:
    return {str(entry["item"]): str(entry["position"]) for entry in entries}


def test_extract_scene_card_reads_architecture_props_and_layout():
    card = scene_card.extract_scene_card(WAREHOUSE, scene_key="scene-0", locale="旧仓库")

    assert card["scene_key"] == "scene-0"
    assert card["locale"] == "旧仓库"
    assert card["space_type"] == "warehouse"
    architecture = _positions(card["architecture"])
    assert architecture["wooden door"] == "entrance"
    # 方位只约束所在分句；「门框缠着白纱」没写方位，不跨逗号猜成 center/entrance。
    assert architecture["door frame"] == "unspecified"
    # 门类建筑自带入口语义（正文没写方位也不标 unspecified）。
    assert architecture["side door"] == "entrance"
    props = _positions(card["fixed_props"])
    assert props["wooden platform"] == "center"
    assert props["red carpet"].startswith("from entrance to center")
    assert props["white drapery"] == "unspecified"
    assert card["layout"]["center"] == "wooden platform"
    assert card["layout"]["entrance"] == "wooden door"
    assert "foreground" not in card["layout"]
    assert {"red", "white"} <= set(card["palette"])
    assert "lighting" in card["missing"]


def test_extract_scene_card_dedupes_overlapping_prop_cues():
    """`木板台子` 同时命中 `木板台` 与 `台子`，只能产出一条陈设。"""
    card = scene_card.extract_scene_card("仓库中央是木板台子。")

    platforms = [entry["item"] for entry in card["fixed_props"] if "platform" in entry["item"]]
    assert platforms == ["wooden platform"]


def test_extract_scene_card_records_lighting_time_and_camera():
    card = scene_card.extract_scene_card(LIT_HALL, framing="大远景 仰拍")

    assert card["space_type"] == "ceremony hall"
    assert card["lighting"]["time"] == "dusk"
    assert "chandelier" in card["lighting"]["sources"]
    assert card["lighting"]["direction"] == "from the left"
    assert card["camera"]["shot_size"] == "extreme wide"
    assert card["camera"]["angle"] == "low angle"
    assert card["missing"] == []
    assert card["inferred"] == []


def test_extract_scene_card_flags_missing_facts_instead_of_guessing():
    card = scene_card.extract_scene_card("她坐在床边。")

    assert card["space_type"] == ""
    assert "space_type" in card["missing"]
    assert "architecture" in card["missing"]
    assert "camera" in card["inferred"]
    assert card["camera"]["shot_size"] == "wide"
    assert card["camera"]["angle"] == "eye level"


def test_extract_scene_card_ignores_prop_only_colors():
    """「粉色项圈」是道具色，不是环境主色；颜色只取建筑/陈设所在分句。"""
    card = scene_card.extract_scene_card(
        "卧室里窗帘拉着一半。榨乳器摆在床头柜上，一副粉色的项圈压在底下。"
    )

    assert "pink" not in card["palette"]


def test_build_scene_prompt_asks_for_room_panorama():
    """场景图要整间房的全景，不是从门口看进去的 9:16 竖构图。"""
    card = scene_card.extract_scene_card(WAREHOUSE)

    prompt = scene_card.build_scene_prompt(card)

    assert "wide-angle interior panorama" in prompt
    assert "from high near a room corner" in prompt
    assert "approximately 20 degrees below horizontal" in prompt
    assert "the ground plan and vertical structures are visible together" in prompt
    assert "16:9 landscape composition" in prompt
    assert "foreground: wooden door" not in prompt


def test_extract_scene_card_handles_long_real_paragraph():
    """真实段落：关系跨逗号、台子带「木板」定语、末尾还拼着地标召回串。"""
    window = (
        "旧仓库的木门被拆掉了一半，剩下的门框上缠着从补给船里翻出来的白纱。"
        "红毯是从总部仓库借的，边角磨得发白，一直铺到仓库中央那块用木板垫高的台子上。"
        "；同场景地标：木门框、木板台、侧门、台前、走廊"
    )

    card = scene_card.extract_scene_card(window, scene_key="scene-0")

    props = _positions(card["fixed_props"])
    assert props["red carpet"] == "leading to center (wooden platform)"
    assert props["wooden platform"] == "center"
    assert "platform" not in props
    architecture = _positions(card["architecture"])
    assert architecture["wooden door"] == "entrance"
    # 侧门来自同场景地标（入场镜），环境图也必须带上，否则红毯起点没有门。
    assert architecture["side door"] == "entrance"
    assert card["landmarks"] == ["木门框", "木板台", "侧门", "台前", "走廊"]
    assert "木板台" in card["do_not_change"]
    prompt = scene_card.build_scene_prompt(card)
    assert "soft ambient lighting" in prompt


def test_extract_scene_card_promotes_landmark_fixtures():
    """「侧门」只出现在同场景其他镜的地标里，也要进建筑表，否则环境图没有侧门。"""
    card = scene_card.extract_scene_card(
        "旧仓库的木门前铺着红毯。红毯一直铺到仓库中央的木板台子。；同场景地标：侧门、台前"
    )

    architecture = _positions(card["architecture"])
    assert architecture["side door"] == "entrance"
    # 地标里的方位/区域词不当物件。
    assert "台前" not in architecture


def test_extract_scene_card_records_door_condition():
    card = scene_card.extract_scene_card(
        "旧仓库的木门被拆掉了一半，剩下的门框上缠着白纱。"
        "红毯一直铺到仓库中央的木板台子。"
    )

    architecture = {entry["item"]: entry["condition"] for entry in card["architecture"]}
    assert "half-dismantled" in architecture["wooden door"]
    assert architecture["door frame"] == "remaining"
    assert "platform_steps" in card["inferred"]

    prompt = scene_card.build_scene_prompt(card)
    assert "broken doorway with half a wooden door leaf" in prompt
    assert "torn hinges" not in prompt
    assert "steps" not in prompt


def test_build_scene_prompt_honors_the_stated_route_and_door_state():
    card = scene_card.extract_scene_card(
        "旧仓库右侧的侧门紧闭。红毯从侧门一直铺到中央高台的木阶。"
    )

    prompt = scene_card.build_scene_prompt(card)

    assert "side door (closed)" in prompt
    assert "red carpet from the side door to the steps of the central platform" in prompt
    assert "both endpoints of each route visible together" in prompt
    assert "left wall" not in prompt and "onto the platform" not in prompt


def test_natural_scene_scope_and_unknown_space_avoid_invented_room_layout():
    outside = scene_card.extract_scene_card("沿河岸的石滩通向瀑布。", locale="瀑布外")
    inside = scene_card.extract_scene_card("洞内的铁板桥跨过石隙。", locale="岩洞")
    assert "exterior panorama" in scene_card.build_scene_prompt(outside)
    inside_prompt = scene_card.build_scene_prompt(inside)
    assert "naturally formed rock floor" in inside_prompt and "iron plate footbridge" in inside_prompt
    assert "room corner" not in inside_prompt
    assert "interior" not in scene_card.build_scene_prompt({})


def test_fixed_objects_keep_their_named_reference_instead_of_becoming_room_zones():
    card = scene_card.extract_scene_card(
        "洞内正当中立着石碣。石碣右侧有石床。锅灶傍崖存火迹。樽罍靠案见殽渣。"
    )
    assert card["layout"] == {"center": "upright stone tablet"}
    layout = scene_card.spatial_layout(card)
    assert "stone bed to the right of the upright stone tablet" in layout
    assert "hearth against the cliff face" in layout
    assert "ceramic vessels against the worktable" in layout
    prompt = scene_card.build_scene_prompt(card)
    assert prompt.index("hearth against the cliff face") < prompt.index("single elevated oblique panorama")


def test_build_scene_prompt_uses_exterior_panorama_for_courtyard():
    prompt = scene_card.build_scene_prompt({"space_type": "courtyard"})

    assert prompt.startswith("unpopulated scene, no people, no characters, courtyard")
    assert "wide-angle exterior panorama" in prompt
    assert "wide-angle interior panorama" not in prompt


def test_build_scene_prompt_expands_half_withered_tree():
    card = {
        "space_type": "courtyard",
        "fixed_props": [{
            "item": "old locust tree", "position": "entrance",
            "condition": "half-withered, rough bark",
        }],
    }

    prompt = scene_card.build_scene_prompt(card)

    assert "one side bare" in prompt
    assert "sparse withered leaves" in prompt


def test_build_scene_prompt_keeps_camera_inside_room():
    prompt = scene_card.build_scene_prompt({"space_type": "bedroom", "camera": {"angle": "low angle"}})

    assert "from high near a room corner" in prompt
    assert "deep focus across the entire set" in prompt and "low angle" not in prompt


def test_wedding_set_dressing_fills_edges_without_changing_the_carpet_route():
    context = "旧仓库布置成婚礼会场。红毯从侧门一直铺到中央高台的木阶。"
    card = scene_card.extract_scene_card(context, locale="旧仓库")
    prompt = scene_card.build_scene_prompt(card)
    route = "red carpet from the side door to the steps of the central platform"
    assert route in prompt
    assert prompt.index(route) < prompt.index("supporting set dressing")
    assert "one continuous run of red carpet with exactly two ends" in prompt
    assert "wedding floral arrangements" in prompt and "wedding fabric hangings" in prompt
    assert "leave the established routes, steps, sightlines and landmarks clear" in prompt
    assert all("wedding floral" not in item for item in card["do_not_change"])

    plain = scene_card.extract_scene_card(context + "会场没有任何装饰。", locale="旧仓库")
    plain["set_dressing"] = [{"text": "floral arches", "cue": "婚礼"}]
    assert "supporting set dressing" not in scene_card.build_scene_prompt(plain)


def test_exterior_reference_uses_the_same_oblique_view_and_covers_elevation():
    prompt = scene_card.build_scene_prompt({
        "space_type": "desert dunes",
        "relations": [{"text": "an unbroken slope descends from the ridge to the basin"}],
    })
    assert "wide-angle exterior panorama" in prompt
    assert "approximately 20 degrees below horizontal" in prompt
    assert "an unbroken slope descends from the ridge to the basin" in prompt


def test_scene_rule_fallback_keeps_unfamiliar_key_object_shapes():
    room = scene_card.extract_scene_card("草地上立着半圆形镜面。", locale="野外")
    sea = scene_card.extract_scene_card("海面有一艘救生艇和一块临时救生筏。", locale="海面")
    assert "upright semicircular glass display" in scene_card.build_scene_prompt(room)
    prompt = scene_card.build_scene_prompt(sea)
    assert "lifeboat with a long open hull" in prompt
    assert "small makeshift flotation raft" in prompt


def test_scene_rule_fallback_keeps_full_office_when_one_desk_has_the_action():
    card = scene_card.extract_scene_card(
        "会计办公室占据整层楼面。蓝灰色布面隔板组成成排工位。近处工位有一把滚轮椅，桌上放着键盘。"
        "两组工位之间有一条长过道。各张桌面各有不同，旁边的桌面摞着账单和文件架。",
        locale="办公室", room_scoped=True,
    )
    prompt = scene_card.build_scene_prompt(card)
    assert "full open-plan office floor" in prompt
    assert "both sides of a continuous main aisle" in prompt
    assert "fabric cubicle partitions" in prompt
    assert "varied everyday desk arrangements" in prompt
    assert "paper bills" in prompt and "document trays" in prompt
    assert prompt.index("full open-plan office floor") < prompt.index("keyboards")


def test_build_scene_prompt_includes_inferred_structural_details():
    prompt = scene_card.build_scene_prompt({
        "space_type": "factory",
        "inferred": ["concrete floor", "exposed steel roof trusses", "lighting"],
    })

    assert "inferred environment details: concrete floor, exposed steel roof trusses" in prompt


def test_build_scene_prompt_is_empty_scene_without_characters():
    card = scene_card.extract_scene_card(WAREHOUSE, locale="旧仓库")

    prompt = scene_card.build_scene_prompt(card, style="flat anime illustration")

    assert prompt.startswith("unpopulated interior, no people, no characters")
    assert "warehouse" in prompt
    assert "red carpet" in prompt
    assert "from entrance to center" in prompt
    assert "raised wooden platform at the center" in prompt
    assert "flat anime illustration" in prompt
    assert "腓特烈" not in prompt


def test_build_scene_prompt_skips_blank_fields():
    prompt = scene_card.build_scene_prompt({"space_type": "bedroom"})

    assert prompt.startswith("unpopulated interior, no people, no characters, bedroom")
    assert ", ," not in prompt


# ── T4：actors_present（第 162 刀）──────────────────────────────────────────

def test_actors_present三态_名字_代词_无人物():
    """只认**被点名**的人：只有代词 ⇒ 空（宁缺勿猜），无人物 ⇒ 空。"""
    roster = ["腓特烈", "向阳", "蛮啾"]
    # ① 窗口里点名
    named = scene_card.extract_scene_card(
        "腓特烈从侧门走进来，蛮啾停在横梁上。", known_actors=roster)
    assert named["actors_present"] == ["腓特烈", "蛮啾"]
    # ② 只有代词（正文里她/我/他）⇒ 空
    pronoun = scene_card.extract_scene_card(
        "她的背整个塌下去，手指抓进床单里，我把手放上去。", known_actors=roster)
    assert pronoun["actors_present"] == []
    # ③ 纯环境 ⇒ 空
    env = scene_card.extract_scene_card(
        "仓库的木门被拆掉了一半，海风从缺口灌进来。", known_actors=roster)
    assert env["actors_present"] == []


def test_actors_present收在场括注与判据subjects():
    """`[在场]` 括注（先剥「（白色婚纱）」再切）与判据 subjects 都是本场证据。"""
    bracket = scene_card.extract_scene_card(
        "红毯从门口铺到中央。[在场] 腓特烈（白色婚纱、丝袜）、向阳（西装）",
        known_actors=[],
    )
    assert bracket["actors_present"] == ["腓特烈", "向阳"]
    # 判据 subjects：真机正文只写「她」，名字只出现在判据里
    subjects = scene_card.extract_scene_card("她的背整个塌下去。", scene_subjects=["腓特烈"])
    assert subjects["actors_present"] == ["腓特烈"]
    # 去重且保序
    both = scene_card.extract_scene_card(
        "腓特烈走进来。", known_actors=["腓特烈"], scene_subjects=["腓特烈"])
    assert both["actors_present"] == ["腓特烈"]


def test_场景卡抽取不改scene_anchor字符串且仍解析地标尾巴():
    """回归锁（T4 最容易误伤的一处）：卡片是 scene_anchor 的**解析产物**，只能读不能改。

    `；同场景地标：` 尾巴既被反向解析成 `landmarks`，又是提示词的交付形态 ⇒ 字符串必须逐字不变。
    """
    anchor_text = "旧仓库的木门被拆掉了一半。；同场景地标：侧门、走廊"
    before = anchor_text

    card = scene_card.extract_scene_card(anchor_text, scene_key="scene-0")

    assert anchor_text == before, "extract 不许改写输入串"
    assert card["landmarks"] == ["侧门", "走廊"], "尾巴仍要被解析成地标"
    # 尾巴不是正文事实：不能因为地标出现在尾巴里就把角色算成在场
    assert card["actors_present"] == []
    assert "同场景地标" not in card["window"]
