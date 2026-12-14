"""第 132-136 刀回归：NSFW 镜提示词编译缺陷（2026-11-17 用户真机实锤）。

① per-shot locale 优先于全局 scene_anchor 地标（venue 级互斥，物件级保留）；
② 标点残渣锚点（」开头）回落账本段的视觉句；
③ 静态状态词表（翘得/侧躺/露乳臀/挂奶/龟头抵/后抱/皱纱/发抖/头垂）；
④ 第一人称机位禁表只剔纯机位 tag，不剔含 from behind 的内容 tag；
⑤ 叙事者握乳/抓腰接触事实（把字句/握不住形）。
"""
from app.services import shot_plan
from app.services.image_prompt_profiles import _base
from app.services.image_prompt_profiles._render import deterministic_fallback


# ── ① locale 优先 + venue 互斥 ─────────────────────────────────────────────
def test_第132刀_卧室locale压掉全局仓库红毯():
    facts = _base._concrete_scene_facts({
        "locale": "卧室",
        "scene_anchor": "同场景地标：窗、仓库、红毯",
    })
    assert "bedchamber" in facts
    assert "a warehouse interior" not in facts
    assert "a red carpet" not in facts


def test_第132刀_挤奶室进地点表():
    facts = _base._concrete_scene_facts({
        "locale": "挤奶室",
        "scene_anchor": "同场景地标：窗、仓库、红毯",
    })
    assert "a milking room" in facts
    assert "a warehouse interior" not in facts


def test_第132刀_locale空时全局地标保留():
    facts = _base._concrete_scene_facts({
        "locale": "",
        "scene_anchor": "同场景地标：窗、仓库、红毯",
    })
    assert "a warehouse interior" in facts
    assert "a red carpet" in facts


def test_第132刀_物件级地标不被互斥():
    facts = _base._concrete_scene_facts({
        "locale": "卧室",
        "scene_anchor": "门框缠着白纱；同场景地标：仓库、红毯",
    })
    assert "a wooden door frame" in facts
    assert "white drapery" in facts
    assert "a warehouse interior" not in facts


# ── ② 标点残渣锚点回落 ─────────────────────────────────────────────────────
_PARA0 = "她跪在挤奶室的床上，罩子扣着乳房，机器嗡嗡地吸。"
_PARA1 = "「要、要去了……光是吸奶妈妈就要去了……」"
_PARA2 = "瓶子里的液面一点点涨上去，到一半的时候她整个人开始发抖。"
_TEXT = "\n\n".join((_PARA0, _PARA1, _PARA2))


def test_第133刀_闭引号残渣锚点回落账本段视觉句():
    items = [{"anchor": "」\n\n" + _PARA2, "paragraphs": [1]}]
    shot_plan._replace_dialogue_anchors(items, _TEXT)
    assert items[0]["anchor"] == _PARA0


def test_第133刀_正常锚点不动():
    items = [{"anchor": _PARA0, "paragraphs": [0]}]
    shot_plan._replace_dialogue_anchors(items, _TEXT)
    assert items[0]["anchor"] == _PARA0


# ── ③ 静态状态词表 ─────────────────────────────────────────────────────────
def _tags(narrative: str) -> list[str]:
    return _base._scene_action_tags({"narrative": narrative})


def test_第134刀_翘得形抬臀():
    assert "arching her back with her buttocks raised" in _tags("屁股翘得高高的。")


def test_第134刀_侧躺静态():
    assert "lying on her side" in _tags("让她侧躺着，从后面抱着。")


def test_第134刀_露乳静态():
    assert "exposed breasts" in _tags("两只乳房露在外面。")


def test_第134刀_露臀静态():
    assert "exposed buttocks" in _tags("露出那两瓣臀肉和中间那条湿得反光的缝。")


def test_第134刀_挂奶静态():
    assert "milk dripping from the nipples" in _tags("乳头上还挂着没干的奶水。")


def test_第134刀_龟头抵静态():
    assert "glans pressing against her" in _tags("龟头抵上去，蹭了两下。")


def test_第134刀_后抱静态():
    assert "embracing her from behind" in _tags("让她侧躺着，从后面抱着。")


def test_第134刀_皱纱静态():
    assert "disheveled wedding gown" in _tags("婚纱被揉得皱巴巴地挂在身上。")


def test_第134刀_发抖与头垂():
    tags = _tags("她整个人开始发抖，头垂下去。")
    assert "trembling" in tags
    assert "lowering head" in tags


def test_第134刀_反向锁_翘嘴角不产抬臀():
    assert "arching her back with her buttocks raised" not in _tags("她翘起嘴角笑了笑。")


def test_第134刀_反向锁_露出笑容不产暴露():
    tags = _tags("她露出笑容。")
    assert "exposed breasts" not in tags
    assert "exposed buttocks" not in tags


def test_第134刀_反向锁_奶水涨不产喷滴():
    tags = _tags("瓶子里的奶水一点点涨上去。")
    assert "milk squirting from the breast" not in tags
    assert "milk dripping from the nipples" not in tags


# ── ④ 机位禁表不剔内容 tag ─────────────────────────────────────────────────
def test_第135刀_from_behind内容tag保留():
    line = "penetrative thrusting from behind, three-quarter back view, full body"
    out = _base._strip_camera_tags(line, _base._VIEWPOINT_FORBIDDEN_CAMERA)
    assert "penetrative thrusting from behind" in out
    assert "three-quarter back view" not in out
    assert "full body" not in out


def test_第135刀_后抱内容tag保留():
    line = "embracing her from behind, rear view"
    out = _base._strip_camera_tags(line, _base._VIEWPOINT_FORBIDDEN_CAMERA)
    assert "embracing her from behind" in out
    assert "rear view" not in out


def test_第135刀_纯机位tag仍剔():
    line = ("from behind, rear view, looking down at face, "
            "environmental composition, dark yellow long hair")
    out = _base._strip_camera_tags(line, _base._VIEWPOINT_FORBIDDEN_CAMERA)
    assert "dark yellow long hair" in out
    for tag in ("from behind", "rear view", "looking down at face",
                "environmental composition"):
        assert tag not in out


def test_第135刀_剔空保护_整行皆禁词返回原串():
    line = "from behind, rear view"
    assert _base._strip_camera_tags(line, _base._VIEWPOINT_FORBIDDEN_CAMERA) == line


# ── ⑤ 叙事者握乳/抓腰 ──────────────────────────────────────────────────────
def test_第136刀_把字句握乳():
    assert "hands grabbing her breasts" in _base._hand_facts("把那只乳房整个握在手里。")


def test_第136刀_握不住指缝形():
    clause = "一只手掌根本握不住，从指缝里挤出来的肉又软又烫"
    assert "hands grabbing her breasts" in _base._hand_facts(clause)


def test_第136刀_反向锁_握不住裙摆不产握乳():
    assert "hands grabbing her breasts" not in _base._hand_facts("她握不住自己的裙摆。")


def test_第136刀_把字句抓腰():
    assert "a hand gripping her waist" in _base._scene_contact_tags(["我把她的腰抓稳。"])


def test_第136刀_反向锁_她自己抓腰不产叙事者手():
    assert _base._scene_contact_tags(["她把自己的腰抓稳。"]) == []


def test_第136刀_单主体通道_把字句抓腰():
    assert "hands gripping her waist" in _base._hand_facts("我把她的腰抓稳。")


def test_第136刀_反向锁_单主体通道她自己抓腰():
    assert "hands gripping her waist" not in _base._hand_facts("她把自己的腰抓稳。")


# ── 集成：确定性编译两镜 ───────────────────────────────────────────────────
def _scene(narrative: str) -> dict:
    return {
        "viewpoint": "first_person",
        "rating": "nsfw",
        "actors": ["腓特烈"],
        "subjects": ["腓特烈"],
        "appearance": "dark yellow long hair, gentle rational eyes, "
                      "a very full bust, broad rounded hips",
        "wardrobe_anchor": "腓特烈：白色婚纱，项圈藏在头纱下",
        "narrative": narrative,
        "locale": "卧室",
        "scene_anchor": "同场景地标：窗、仓库、红毯",
    }


def test_第132至136刀_镜26集成_显式静态进首行且无仓库():
    prompt = deterministic_fallback("anima_tags", _scene(
        "她转过去，双膝跪地，上身趴下去，脸贴在床单上，屁股翘得高高的。"
        "我把婚纱的后摆整个撩到腰上，露出那两瓣臀肉和中间那条湿得反光的缝，龟头抵上去，蹭了两下，沾满了黏液。"
    ))
    head = prompt.splitlines()[0]
    assert "kneeling on all fours" in head
    assert "arching her back with her buttocks raised" in head
    assert "exposed buttocks" in head
    assert "a warehouse interior" not in head
    assert "a red carpet" not in head


def test_第135刀_镜47集成_thrusting进首行():
    prompt = deterministic_fallback("anima_tags", _scene(
        "我把她的腰抓稳，开始抽送，每一下都退到只剩龟头，再整根捅到底。"
    ))
    head = prompt.splitlines()[0]
    assert "penetrative thrusting from behind" in head
    assert "hands gripping her waist" in head


def test_第137刀_镜47集成_叙事者牵行下thrusting仍进首行():
    """真机镜 47 形态：叙事者牵牵引绳前行（触发 109 刀正面闸）＋ 抽送/捅到底。

    旧闸把含 `from behind` 的显式动作整条误剔 ⇒ thrusting 掉出首行（缺陷④）。
    """
    prompt = deterministic_fallback("anima_tags", _scene(
        "我牵着牵引绳把她往床前带，开始抽送，每一下都整根捅到底。"
    ))
    head = prompt.splitlines()[0]
    assert "penetrative thrusting from behind" in head
    assert "tugging the leash" in head