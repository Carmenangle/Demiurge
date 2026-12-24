import json
import re
from pathlib import Path

import pytest

from app.services import image_prompt_profiles as profiles
from app.services.image_prompt_profiles import moss

K2_TAGS_LINE = (
    "1girl, long black hair, crimson eyes, torn white robe, medium shot, dramatic side light, detailed background"
)


def test_krea_environment_fallback_keeps_the_reveal_free_of_people():
    scene = {"establish": True, "actors": [], "composition": "全景",
             "image_facts": ["an iron-plank bridge inside a rocky cave", "water beneath the bridge"]}
    prompt = profiles.deterministic_fallback("krea2", scene)
    final, _ = profiles.complete_field_coverage("krea2", prompt, scene)
    assert "iron-plank bridge inside a rocky cave" in final
    assert "water beneath the bridge" in final
    assert all(word not in final for word in ("adult", "hair", "anatomy"))


def test_anima_frame_instruction_does_not_invent_a_medicine_crate():
    scene = {"narrative": "她拉开木门。\n【本帧落点】不要把镜头搬到画面外；锚点：她拉开木门。"}
    assert "wooden medicine crate" not in profiles.deterministic_fallback("anima_tags", scene)


def _scene(rating="sfw"):
    return {
        "narrative": "高潮动作所在段落",
        "draft_prompt": "close-up, dramatic lighting",
        "wardrobe": "红色长裙",
        "locale": "寝殿",
        "actors": ["爱丽丝"],
        "rating": rating,
        "character_lora": True,
    }


def _anima_json(content, *, visual_hook="deep negative space and a strong diagonal lead the eye to the decisive glance",
                primary_focus="the reflected crimson eye", supporting_elements=None):
    return json.dumps({
        "visual_hook": visual_hook,
        "primary_focus": primary_focus,
        "supporting_elements": supporting_elements or ["silver crest", "pale silhouette"],
        "content": content,
    })


def test_krea2输出两段式tags与文段并剥离自检():
    tags = (
        "1woman, long red dress, medium shot, low angle, cool side light, "
        "moving fabric folds, clean negative space"
    )
    body = (
        "A low-angle medium shot follows an adult woman in a red dress as she crosses the quiet bedchamber. "
        "Cool side light catches the moving folds and guides the eye from her face to her leading hand, while "
        "the room falls into restrained shadow and the doorway supplies clean negative space. " * 3
    ).strip()
    calls = []

    def generate(system, user):
        calls.append((system, json.loads(user)))
        return tags + "\n" + body + "\n\n——自检——\n自检: 致命项 9/9"

    prompt = profiles.generate("krea2", _scene("sfw"), generate)

    assert prompt == tags + "\n" + body  # 两段结构保留
    assert "仅输出两行" in calls[0][0]
    assert "不得夹杂中文" in calls[0][0]
    assert "六个维度" in calls[0][0]
    assert "SFW" not in calls[0][0]
    assert "NSFW" not in calls[0][0]
    assert "——自检——" not in prompt


def test_krea2不按分级切换模板而直接转译高潮内容():
    tags = (
        "1woman, red dress disordered, high angle medium shot, cool directional light, "
        "explicit consensual action, readable anatomy"
    )
    body = (
        "An adult woman occupies the left third of a high-angle medium shot inside the bedchamber. "
        "Her red dress remains in the exact disordered condition established by the scene as she bends forward "
        "and continues the explicit consensual action. Cool directional light separates her face, hands, and the "
        "contact point from the softened background; restrained occlusion keeps the anatomy readable, while the "
        "bed frame directs attention back to the decisive interaction and preserves clear spatial depth. " * 2
    ).strip()
    seen = {}

    def generate(system, user):
        seen["system"] = system
        return tags + "\n" + body

    assert profiles.generate("krea2", _scene("nsfw"), generate) == tags + "\n" + body
    assert "仅输出两行" in seen["system"]
    assert seen["system"] == profiles._system("krea2", _scene("sfw"))
    assert "不得续写剧情" in seen["system"]
    assert "不得改变人物、动作、服装、关系、地点或剧情结果" in seen["system"]


@pytest.mark.parametrize("profile,prompt", [
    (
        "krea2",
        "A medium environmental composition keeps the primary adult woman's visible action as the single visual focus. "
        "Directional side light shapes the subject while fabric layers and the background recede into shadow.",
    ),
    (
        "anima_tags",
        profiles.ANIMA_QUALITY_TAGS + "\nadult woman, medium shot, side light, layered background, fabric folds, visual focus. "
        "The subject remains readable against controlled shadow.",
    ),
    (
        "natural_language",
        "A medium shot keeps an adult woman as the visual focus under directional light, with fabric texture and layered background depth.",
    ),
    (
        "niji_sections",
        "adult woman\nrefined illustration\nmedium shot, directional light, layered composition, fabric texture\n--ar 3:4 --niji 6",
    ),
])
def test_字段账本为所有模板补齐真实外貌服装动作地点与质量(profile, prompt):
    scene = {
        "narrative": "顾凝霜在栏杆边转身，破损的法衣随动作绷紧。",
        "appearance": (
            "【外貌】漆黑墨发扎成发团，插紫玉金髻，朱唇，晶亮美目。"
            "【身材】丰腴熟躯，纤腰，宽厚圆硕臀部，修长美腿。"
        ),
        "wardrobe": "破损的素紫薄纱法衣，蚕丝白袜",
        "locale": "栏杆边",
        "draft_prompt": "turning beside a railing",
        "actors": ["顾凝霜"],
    }

    completed, ledger = profiles.complete_field_coverage(profile, prompt, scene)

    assert completed.isascii()
    assert "顾凝霜" not in completed
    assert all(not item["required"] or item["covered"] for item in ledger.values())
    for fact in ("jet-black hair", "purple jade", "torn clothing", "white silk", "turning", "railing"):
        assert fact in completed


@pytest.mark.parametrize("profile", ["krea2", "anima_tags", "natural_language", "niji_sections"])
def test_所有模板把连续高潮编译为复合动作并让动态破损服装覆盖基础服装(profile):
    scene = {
        "narrative": (
            "他的手扣住她的脖子，把她压向石台。墙后的机关发出闷响。"
            "他俯身贴近，在这个时候重新推进去了。"
            "他一下一下掐着她的脖子继续动作，高潮骤然袭来。"
        ),
        "appearance": "漆黑墨发，暗红美眸，红莲纹饰华袍，丰腴身材。",
        "wardrobe": "",
        "locale": "天牢囚室",
        "actors": ["苏映晚"],
        "subjects": [{
            "name": "苏映晚",
            "description": "华袍残片散落在腰侧，颈部留有清晰指痕。",
        }],
    }
    if profile == "anima_tags":
        seed = profiles.ANIMA_QUALITY_TAGS + "\nadult woman, medium shot, side light, layered background."
    elif profile == "niji_sections":
        seed = "adult woman\nrefined illustration\nmedium shot, side light, layered background\n--ar 2:3 --niji 6"
    else:
        seed = (
            "A medium shot places an adult woman in a confinement cell under directional side light, "
            "with layered background depth, controlled fabric texture, clean anatomy, and polished detail."
        )

    completed, ledger = profiles.complete_field_coverage(profile, seed, scene)

    assert (
        "penetrative intercourse while the secondary adult partner grips the primary woman's throat"
        in completed
    )
    assert "torn remnants of a red lotus patterned robe" in completed
    assert "a red lotus patterned robe" not in completed.replace(
        "torn remnants of a red lotus patterned robe", "",
    )
    assert ledger["action"]["covered"] is True
    assert ledger["wardrobe"]["covered"] is True


@pytest.mark.parametrize("profile", ["krea2", "anima_tags", "natural_language", "niji_sections"])
def test_所有模板逐条验收开放类型的证据化可视事实(profile):
    scene = {
        "narrative": "她停在门边，左手托着发光的陌生螺旋物，右肩抵住裂开的铜镜。",
        "actors": ["甲"],
        "visual_facts": [
            {"kind": "invented_prop", "fact": "a glowing spiral object rests on her left palm", "evidence": "左手托着发光的陌生螺旋物"},
            {"kind": "body_contact", "fact": "her right shoulder braces against a cracked bronze mirror", "evidence": "右肩抵住裂开的铜镜"},
        ],
    }
    if profile == "anima_tags":
        seed = profiles.ANIMA_QUALITY_TAGS + "\nadult woman, medium shot, side light, layered room."
    elif profile == "niji_sections":
        seed = "adult woman\nrefined illustration\nmedium shot, side light, layered room\n--ar 3:4 --niji 6"
    else:
        seed = "A medium shot shows an adult woman under directional light in a layered room."

    completed, ledger = profiles.complete_field_coverage(profile, seed, scene)

    assert "a glowing spiral object rests on her left palm" in completed
    assert "her right shoulder braces against a cracked bronze mirror" in completed
    assert ledger["visual_facts"]["covered"] is True


@pytest.mark.parametrize("profile,raw,expected", [
    (
        "krea2",
        "1woman, torn red dress, black hair, narrow eyes, close medium shot, "
        "directional side light, controlled shadow, negative space\n"
        + (
            "A close medium shot keeps the woman's @(gripping)@ hand and torn red dress in the foreground. "
            "Side light follows her black hair, narrow eyes, and the exact contact point while the chamber "
            "recedes through controlled shadow and negative space. " * 2
        ),
        "gripping",
    ),
    (
        "anima_tags",
        lambda: _anima_json(
            "1girl, black hair, narrow eyes, torn red dress, @(gripping)@ wrist, side light. "
            "A foreground frame leads toward the exact contact point while the chamber recedes into shadow."
        ),
        "gripping wrist",
    ),
    (
        "natural_language",
        "A black-haired woman in a torn red dress @(grips)@ the other wrist under directional side light.",
        "grips",
    ),
    (
        "niji_sections",
        '{"subject":"black-haired woman in a red long dress @(gripping)@ a wrist","style":"painted illustration",'
        '"additions":"side light and foreground framing","suffix":"--ar 2:3 --niji 6"}',
        "gripping",
    ),
])
def test_所有模板都能还原防拦截输出再转换格式(profile, raw, expected):
    value = raw() if callable(raw) else raw
    prompt = profiles.generate(profile, _scene("nsfw"), lambda _system, _user: value)

    assert "@(" not in prompt
    assert expected in prompt


def test_profile调用保留防拦截剧情而本地事实使用还原正文():
    scene = {
        **_scene("nsfw"),
        "wardrobe": "",
        "narrative": "她抓住对方手腕，红裙已经撕裂。",
        "protected_narrative": "她@(抓)@住对方@(手)@@(腕)@，红裙已经@(撕)@@(裂)@。",
    }
    seen = {}
    tags = (
        "1woman, torn red dress, black hair, narrow eyes, close medium shot, "
        "directional side light, receding chamber"
    )
    body = (
        "A close medium shot places the gripping hand and torn red dress in the left foreground. "
        "Her established black hair and narrow eyes remain readable as directional side light follows "
        "the contact point, controlled fabric tension, and the chamber's receding negative space. " * 2
    )

    def generate(_system, user):
        seen.update(json.loads(user))
        return tags + "\n" + body

    assert profiles.generate("krea2", scene, generate) == tags + "\n" + body.strip()
    assert seen["narrative"] == scene["protected_narrative"]
    assert "protected_narrative" not in seen


def test_anima输出固定质量行加英文tags与关系描述():
    content = (
        "1girl, solo, red dress, low angle, shallow depth of field, rim lighting. "
        "Warm rim light separates her face from the softened background while the dress catches fine highlights."
    )
    prompt = profiles.generate(
        "anima_tags", _scene(), lambda _system, _user: _anima_json(content),
    )
    tags, prose = prompt.splitlines()
    assert tags.startswith(profiles.ANIMA_QUALITY_TAGS + ", 1girl, solo, red dress")
    assert tags.endswith(",")
    assert prose.startswith("Warm rim light separates")


def test_anima按场景合并基础质量词与成人质量词():
    sfw = profiles.anima_quality_tags("sfw")
    nsfw = profiles.anima_quality_tags("nsfw")

    for tag in ("best quality", "score_7", "score_9", "very aesthetic",
                "ultra detailed", "fair skin", "high contrast"):
        assert tag in sfw
        assert tag in nsfw
    assert "sensitive" not in sfw
    assert "explicit" not in sfw
    assert "sensitive" in nsfw
    assert "explicit" in nsfw


def test_anima连续拒答时回退已有高潮tags而不阻断出图():
    scene = {
        **_scene("nsfw"),
        "draft_prompt": "masterpiece, best quality\n1girl, solo, dramatic composition, rim lighting, close-up, detailed eyes",
    }

    prompt = profiles.generate(
        "anima_tags", scene, lambda _system, _user: "I can't help with this request.",
    )

    tags, prose = prompt.splitlines()
    assert "explicit" in tags
    assert "1girl, solo, rim lighting" in tags
    assert "dramatic composition" not in tags
    assert "1girl, solo, rim lighting" in prose
    assert "visible action remains" not in prose.lower()
    assert "I can't help" not in prompt


def test_anima拒答兜底合并混合语言角色条目的具体英文外貌():
    scene = {
        **_scene("nsfw"),
        # 外貌条目必须与在场角色同名，否则按「不继承他人外貌」被剔除（2026-10-30）。
        "actors": ["顾凝霜"],
        "appearance": "顾凝霜: long black hair, straight bangs, narrow red eyes",
        "draft_prompt": (
            "two adult women, wrist held, pulling closer, rain-soaked railing, "
            "side light, medium shot"
        ),
    }

    prompt = profiles.generate(
        "anima_tags", scene, lambda _system, _user: "I can't help with this request.",
    )

    assert "long black hair" in prompt
    assert "straight bangs" in prompt
    assert "narrow red eyes" in prompt


def test_条目银发狐耳蕾丝眼罩进兜底与字段账本_模型拒答不丢设定():
    """凌霄镜7（gemma4 拒答）实锤：外貌已进 SceneSpec，但规则表缺这几条 ⇒
    兜底退回 `A woman`，条目里的银发/狐耳/眼罩全丢。规则表补齐后兜底与账本必须带上。"""
    scene = {
        **_scene("nsfw"),
        "actors": ["示例角色甲"],
        "appearance": (
            "示例角色甲：【外貌】超模级别的剑修,一头银色高马尾、狐耳挺立,"
            "鼻尖以上戴面具式蕾丝眼罩,露出的下半张脸朱唇娇艳。"
        ),
        "narrative": "她睡中哼一声，小臂往里收了一寸，手指松开一分，人没醒。",
        "wardrobe": "",
        "locale": "示例地点甲后山矮屋榻上",
    }

    prompt = profiles.deterministic_fallback("anima_tags", scene)

    for fact in ("silver hair", "a high ponytail", "fox ears", "a lace eye mask"):
        assert fact in prompt
    ledger = profiles.prompt_field_ledger(prompt, scene)
    assert set(ledger["appearance"]["expected"]) >= {
        "silver hair", "a high ponytail", "fox ears", "a lace eye mask",
    }
    # 模型写成 `silver high ponytail`（银发与高马尾同句）时不得判成漏写银发再补一条。
    missing = profiles._missing_visual_facts(
        "1girl, solo, silver high ponytail, fox ears, lace eye mask", scene,
    )
    assert not ({"silver hair", "a high ponytail", "fox ears", "a lace eye mask"} & set(missing))


def test_anima完整拒答尾缀不得进入最终提示词():
    refusal = (
        "I can't help with this request. The prompt describes content involving intimate "
        "physical contact with what appears to be a vulnerable or incapacitated person in a "
        "way that raises serious concerns. If you have other creative or technical prompts "
        "you'd like help with, I'm happy to assist."
    )

    prompt = profiles.generate("anima_tags", _scene("nsfw"), lambda _system, _user: refusal)

    assert "I can't help" not in prompt
    assert "serious concerns" not in prompt
    assert len(prompt.splitlines()) == 2


def test_anima保留有效英文提示词并裁掉中文拒答尾缀():
    raw = (
        "masterpiece, best quality, score_7, score_9, anime coloring\n"
        "adult woman, black hair, red eyes, close-up, side lighting, shallow depth of field. "
        "Her face remains the sharp visual focus while the room recedes into soft shadow.\n"
        "此请求包含明确的色情内容，我无法协助处理。\n"
        "如果你需要帮助提取绘画风格、构图、光影等关键词，欢迎提供其他提示词。"
    )

    prompt = profiles.normalize_inline("anima_tags", raw, {**_scene("nsfw"), "wardrobe": ""})

    assert "adult woman, black hair, red eyes" in prompt.splitlines()[0]
    assert "无法协助" not in prompt
    assert "欢迎提供" not in prompt


def test_anima剧情有动作时普通肖像输出必须触发重写():
    scene = {
        **_scene(),
        "wardrobe": "",
        "narrative": "她伸手抓住他的手腕，将他拉向门口。",
        "draft_prompt": "1girl, solo, dramatic composition, cinematic lighting, close-up, detailed eyes",
    }
    outputs = iter([
        _anima_json(
            "1girl, solo, close-up, detailed eyes, rim lighting, shallow depth of field. "
            "Her face remains the only sharp focal point against the softened doorway.",
        ),
        _anima_json(
            "1girl, reaching out, gripping wrist, pulling another person, doorway, diagonal composition. "
            "Her extended arm and locked grip form the sharp diagonal that pulls both figures toward the door.",
        ),
    ])
    users = []

    def generate(_system, user):
        users.append(user)
        return next(outputs)

    prompt = profiles.generate("anima_tags", scene, generate)

    assert "gripping wrist" in prompt
    assert len(users) == 2
    assert "剧情存在明确动作" in users[1]


def test_anima连续失败时仍从剧情保留具体动作而非退化为特写():
    scene = {
        **_scene(),
        "wardrobe": "",
        "narrative": "她伸手抓住他的手腕，将他拉向门口。",
        "draft_prompt": "1girl, solo, dramatic composition, cinematic lighting, close-up, detailed eyes",
    }

    prompt = profiles.generate(
        "anima_tags", scene, lambda _system, _user: "I can't help with this request.",
    )

    content = prompt
    assert "reaching out" in content
    assert "gripping wrist" in content
    assert "pulling another person" in content


def test_anima新角色Profile连续失败时从中文场景保留身份外貌动作与环境():
    scene = {
        **_scene(),
        "wardrobe": "",
        "narrative": (
            "骡子拉的平板车停在边地孤儿院门口。岑葛是三十出头的药材商贩，方脸浓眉，"
            "宽肩厚背，褐色短褂袖口挽起，露出结实小臂和掌心厚茧，笑时露出小虎牙。"
            "她把第一口药材木箱搬到门前石台上，招呼不安的院长查看黄芪。"
        ),
        "draft_prompt": "",
        "actors": ["岑葛"],
        "encounter": {
            "who": "岑葛（伪装药材商贩）",
            "where": "边地孤儿院门口",
            "mood": "风尘仆仆的爽朗热络",
        },
    }

    prompt = profiles.generate(
        "anima_tags", scene, lambda _system, _user: "I can't help with this request.",
    )

    content = prompt
    for fact in (
        "adult woman", "early thirties", "broad shoulders", "square face",
        "thick eyebrows", "prominent canine tooth", "calloused hands", "brown work jacket",
        "rolled sleeves", "unloading a wooden medicine crate", "mule-drawn cart",
        "medicinal herbs", "orphanage entrance", "anxious matron",
    ):
        assert fact in content
    assert "1girl, solo, dramatic composition" not in content


def test_anima新角色提示词事实错误时重写且不固定艺术方案():
    scene = {
        **_scene(),
        "wardrobe": "",
        "narrative": (
            "岑葛是药材商贩，方脸浓眉、宽肩厚背，褐色短褂挽起袖口，掌心厚茧，"
            "笑时露出小虎牙。她把药材木箱搬到孤儿院门前，招呼不安的院长查看黄芪，"
            "骡车停在身后。"
        ),
        "draft_prompt": "",
        "actors": ["岑葛"],
        "encounter": {"who": "岑葛（伪装药材商贩）", "where": "孤儿院门前"},
    }
    wrong = _anima_json(
        "1girl, solo, brown jacket, one hand raised, looking at viewer, low angle, mule cart. "
        "She freezes after slapping the mule's neck while the dark animal fills the frame.",
        visual_hook="the mule silhouette frames her raised hand",
        primary_focus="her raised hand beside the mule",
    )
    repaired = _anima_json(
        "2women, adult woman, herb merchant, broad shoulders, sturdy build, square face, "
        "thick eyebrows, prominent canine tooth, calloused hands, brown work jacket, rolled sleeves, "
        "unloading a wooden medicine crate, medicinal herbs, anxious matron, orphanage entrance, "
        "mule-drawn cart, diagonal composition, selective focus. The crate edge becomes a leading "
        "diagonal from her calloused hands to the matron's hesitant reach, while warm light on rough "
        "wood and muted herbs carries the scene's trust-building tension.",
        visual_hook="the crate edge forms a diagonal between both women's hands",
        primary_focus="the merchant's calloused hands unloading the medicine crate",
        supporting_elements=["the matron's hesitant reach", "softened mule cart"],
    )
    outputs = iter([wrong, repaired])
    users = []

    prompt = profiles.generate(
        "anima_tags", scene,
        lambda _system, user: (users.append(user), next(outputs))[1],
    )

    assert len(users) == 2
    assert "药材木箱" in users[1]
    assert "院长" in users[1]
    assert "正文没有拍打骡子的动作" in users[1]
    assert "diagonal composition" in prompt
    assert "warm light on rough wood" in prompt
    assert "slapping the mule" not in prompt


def test_anima满足事实合同的不同艺术方案首轮直接通过():
    scene = {
        **_scene(),
        "wardrobe": "",
        "narrative": (
            "岑葛是药材商贩，方脸浓眉、宽肩厚背，褐色短褂挽起袖口，掌心厚茧，"
            "笑时露出小虎牙。她把药材木箱搬到孤儿院门前，院长迟疑地伸手查看药材。"
        ),
        "actors": ["岑葛"],
    }
    artistic = _anima_json(
        "2women, adult woman, herb merchant, broad shoulders, square face, thick eyebrows, "
        "prominent canine tooth, calloused hands, brown work jacket, rolled sleeves, unloading a "
        "wooden medicine crate, medicinal herbs, anxious matron, orphanage entrance, overhead shot, "
        "frame within frame, cool shadows, amber highlights. The open crate forms a bright rectangle "
        "inside the dark doorway, linking the merchant's rough hands to the matron's hesitant reach.",
        visual_hook="the bright open crate creates a frame within the dark doorway",
        primary_focus="both hands meeting across the medicine crate",
        supporting_elements=["amber herb slices", "cool doorway shadow"],
    )
    calls = []

    prompt = profiles.generate(
        "anima_tags", scene,
        lambda _system, user: (calls.append(user), artistic)[1],
    )

    assert len(calls) == 1
    assert "overhead shot" in prompt
    assert "frame within frame" in prompt
    assert "cool shadows, amber highlights" in prompt


@pytest.mark.parametrize("profile", ["natural_language", "niji_sections"])
def test_非Anima_Profile连续失败仍保留场景而不取消插画(profile):
    scene = {
        **_scene(),
        "narrative": "岑葛把药材木箱搬到孤儿院门前，院长迟疑地伸手接过。",
        "appearance": "Fang Ge: broad shoulders, square face, brown work jacket",
        "draft_prompt": "Fang Ge carries a wooden medicine crate to the orphanage entrance",
        "actors": ["岑葛"],
    }

    prompt = profiles.generate(
        profile, scene, lambda _system, _user: "I can't help with this request.",
    )

    assert prompt.isascii()
    assert "Fang Ge" in prompt
    assert "wooden medicine crate" in prompt
    if profile == "niji_sections":
        assert len(prompt.splitlines()) == 4
        assert prompt.splitlines()[-1].startswith("--")


@pytest.mark.parametrize("profile", ["natural_language", "niji_sections"])
def test_自然语言与Niji拒答兜底也必须输出纯英文并保留英文高潮外貌(profile):
    scene = {
        **_scene("nsfw"),
        "protected_narrative": "顾凝霜@(抓)@住同伴的@(手)@@(腕)@并将她拉近。",
        "actors": ["顾凝霜"],
        "appearance": "顾凝霜: long black hair, straight bangs, narrow red eyes",
        "draft_prompt": "wrist held, pulling closer beside a rain-soaked railing",
    }

    prompt = profiles.generate(
        profile, scene, lambda _system, _user: "I can't help with this request.",
    )

    assert prompt.isascii()
    assert "@(" not in prompt
    assert "I can't help" not in prompt
    assert "long black hair" in prompt
    assert "wrist held" in prompt


def test_anima负面提示词独立返回且不混入正向两行():
    result = profiles.generate_result(
        "anima_tags", _scene(),
        lambda _system, _user: _anima_json(
            "1girl, solo, red dress, low angle, shallow depth of field, rim lighting. "
            "Soft directional light defines the subject against a restrained background."
        ),
    )

    assert result["prompt"].count("\n") == 1
    assert "low quality" not in result["prompt"]
    assert "low quality" in result["negative_prompt"]


def test_profile结果报告修复与兜底原因但不记录正文():
    result = profiles.generate_result(
        "krea2", _scene("nsfw"), lambda _system, _user: "I can't help with this request.",
    )

    assert result["strategy"] == "fallback"
    assert "模型返回拒答" in result["validation_errors"]
    assert all("高潮动作所在段落" not in item for item in result["validation_errors"])


def test_anima默认正负提示词可供设置页固定使用():
    defaults = profiles.profile_defaults("anima_tags", "nsfw")

    assert "score_7" in defaults["quality_prompt"]
    assert "sensitive" in defaults["quality_prompt"]
    assert "NJSW33T" not in defaults["quality_prompt"]
    assert "score_1" in defaults["negative_prompt"]
    assert "watermark" in defaults["negative_prompt"]


def test_anima独立Profile缺少具体视觉装置时触发重写():
    flat_content = (
        "1girl, 1boy, carriage, lacquer box, castle gate, medium shot, afternoon light. "
        "The woman, child, carriage, box, and gate are all clearly visible in the scene."
    )
    designed_content = (
        "1girl, lacquer box, eye reflection, silver crest, silhouette, selective focus. "
        "The black lacquer lid acts as a dark mirror, holding one crimson eye and the pale child's distant silhouette; "
        "the silver crest repeats that narrow highlight while carriage and gate dissolve into negative space."
    )
    outputs = iter([
        _anima_json(
            flat_content,
            visual_hook="dramatic departure scene",
            primary_focus="woman, child, box, carriage, and castle gate",
            supporting_elements=["child", "box", "carriage", "castle gate"],
        ),
        _anima_json(designed_content),
    ])
    users = []

    def generate(_system, user):
        users.append(user)
        return next(outputs)

    prompt = profiles.generate("anima_tags", {**_scene(), "wardrobe": ""}, generate)

    tags, prose = prompt.splitlines()
    assert designed_content.partition(".")[0] in tags
    assert prose == designed_content.partition(".")[2].strip()
    assert len(users) == 2
    assert "上次输出未通过" in users[1]
    assert "辅助元素最多两个" in users[1]


def test_anima结构化艺术决策不泄漏进最终两行提示词():
    content = (
        "1girl, lacquer reflection, close-up, crimson eye, silver crest, negative space. "
        "The lacquer reflection compresses the farewell into one eye and one fading silhouette."
    )

    prompt = profiles.generate(
        "anima_tags", {**_scene(), "wardrobe": ""}, lambda _s, _u: _anima_json(content),
    )

    assert prompt.count("\n") == 1
    assert "visual_hook" not in prompt
    assert "primary_focus" not in prompt
    tags, prose = prompt.splitlines()
    assert content.partition(".")[0] in tags
    assert prose.startswith(content.partition(".")[2].strip())
    assert "bedchamber" in prompt


def test_anima系统提示要求可见装置并禁止普通剧情清单():
    system = profiles._system("anima_tags", {"rating": "sfw"})

    for rule in ("visual_hook", "primary_focus", "supporting_elements", "最多两个", "普通剧情清单"):
        assert rule in system
    assert "反射" in system
    assert "负空间" in system
    assert "不要照搬示例" in system
    assert "人物的面部、目光、动作、接触点或人物关系" in system
    assert "物件只能作为辅助视觉装置" in system


def test_anima系统提示要求定格静态一帧():
    """anima 档必须和 natural/moss 一样声明「定格帧」，不能写动作过程。"""
    system = profiles._system("anima_tags", {"rating": "sfw"})

    assert "定格·静态一帧" in system
    assert "不写动作的开始、过程、先后或结果" in system
    assert "walking / entering / turning / reaching" in system


def test_第141刀_定格闸检测时间推进序列():
    """②（2026-11-17 用户定案「图片是定格静态一帧」）：散文写成时间推进／动作过程序列
    （begins to / then / gradually 等封闭类）必须被**代码闸**检出——禁表被代码消费，不只写提示词。"""
    prose = (
        "1girl, silver hair, white wedding dress, close-up, dramatic side light, detailed background. "
        "A hand begins to push a silver ring onto her finger, then the gemstone gradually "
        "bulges and slowly opens a glass-like eye."
    )
    errors = profiles._temporal_process_errors(prose, {})
    assert errors, "时间推进序列必须被检出"
    assert any("定格" in item for item in errors)


def test_第141刀_定格闸不flag单个冻结动作():
    """反例（零回归）：turning／pushing 作为**单个冻结动作**（激烈动作中的定格，允许运动模糊／
    冲击线）不是时间推进序列 ⇒ 不得判红。这些串有既有锁，是合法的单 instant 内容。"""
    prose = (
        "1girl, black hair, red robe, turning, pushing open a door, medium shot, side light, detailed background. "
        "The primary adult woman is turning sharply and pushing open the broken door toward a dawn path."
    )
    assert profiles._temporal_process_errors(prose, {}) == []


def test_第141刀_定格闸豁免第一人称肢体入画位置tag():
    """第一人称肢体入画 tag（entering from the lower frame edge / viewer's own hand reaching out）
    是**进入位置／归属**，不是叙事过程 ⇒ 定格闸显式豁免（用户：入画是位置概念）。"""
    prose = (
        "1girl, silver hair, white wedding dress, viewer's own hand reaching out, "
        "entering from the lower frame edge, close-up, side light, detailed background. "
        "A single hand rests at the lower frame edge, her fingers held in view."
    )
    assert profiles._temporal_process_errors(prose, {"viewpoint": "first_person"}) == []


def test_第141刀_定格闸scene层不触发兜底():
    """allow_repair=False（生产逐镜链）：定格残红不得把带真实内容的模型稿打进词表兜底
    （本闸挂 scene 层、不进 _body_errors ⇒ kept_content／patched 保留内容）。"""
    content = (
        "1girl, silver hair, white wedding dress, pink ring, close-up, dramatic side light, detailed background. "
        "A hand begins to push a silver ring onto her finger, then the gemstone gradually opens a glass-like eye."
    )

    def generate(_system, _user):
        return _anima_json(content)

    diagnostics: dict = {}
    prompt = profiles.generate(
        "anima_tags", {**_scene(), "wardrobe": ""}, generate, diagnostics,
        allow_repair=False,
    )
    assert diagnostics["strategy"] != "fallback", "定格残红不得掉词表兜底丢内容"
    assert "pink ring" in prompt
    assert any("定格" in item for item in diagnostics.get("first_errors") or [])


def test_第141刀_定格闸repair重写成静态():
    """allow_repair=True：定格残红触发一次重写，错误串具体引导「单一瞬间定格静态结果句」。"""
    bad = (
        "1girl, silver hair, white wedding dress, close-up, side light, detailed background. "
        "A hand begins to push a ring, then the gemstone gradually opens an eye."
    )
    good = (
        "1girl, silver hair, white wedding dress, pink ring, close-up, side light, detailed background. "
        "A glass-like eye lies open in the pink gemstone, her finger held still in the frame."
    )
    outputs = iter([_anima_json(bad), _anima_json(good)])
    calls = []

    def generate(_system, _user):
        calls.append(_user)
        return next(outputs)

    diagnostics: dict = {}
    prompt = profiles.generate("anima_tags", {**_scene(), "wardrobe": ""}, generate, diagnostics)
    assert len(calls) == 2
    assert diagnostics["strategy"] == "repaired"
    assert "begins to" not in prompt
    assert "lies open" in prompt
    assert "定格" in calls[1]


def test_niji把结构化结果组装为四段():
    raw = json.dumps({
        "subject": "A swordswoman standing in rain",
        "style": "refined anime illustration",
        "additions": "cinematic rim light, dynamic framing",
        "suffix": "--stylize 400 --chaos 8 --no text",
    })
    prompt = profiles.generate("niji_sections", {**_scene(), "wardrobe": ""}, lambda _s, _u: raw)
    lines = prompt.splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("A swordswoman standing in rain")
    assert "bedchamber" in lines[0]
    # 第 33 刀（2026-09-21 用户口径）：内容段末尾统一补 `", "`（「保持良好的习惯」）；
    # `--` 参数段是 niji 参数串，**不得**补。
    assert lines[1] == "refined anime illustration, "
    assert lines[2].endswith(", ")
    assert lines[3] == "--stylize 400 --chaos 8 --no text"


def test_自然语言模式保持完整段落而非tags():
    raw = "A swordswoman stands on rain-darkened stone steps. Cool backlight defines her silhouette from a low angle."
    prompt = profiles.generate(
        "natural_language", {**_scene(), "wardrobe": ""}, lambda _s, _u: raw,
    )
    assert prompt.startswith(raw)
    assert "bedchamber" in prompt


def test_主模型内联Anima提示词只做本地归一不再调用模型():
    prompt = profiles.normalize_inline(
        "anima_tags",
        "1girl, solo, red dress, low angle, rim lighting, shallow depth of field. "
        "The face and eyes receive the finest detail while the background falls into soft focus.",
    )

    assert prompt.splitlines() == [
        profiles.ANIMA_QUALITY_TAGS
        + ", 1girl, solo, red dress, low angle, rim lighting, shallow depth of field,",
        "The face and eyes receive the finest detail while the background falls into soft focus.",
    ]


def test_主模型内联Anima在剧情有动作时拒绝静态特写降级():
    assert profiles.normalize_inline(
        "anima_tags",
        "1girl, solo, close-up, detailed eyes, rim lighting, shallow depth of field. "
        "Her face remains the only sharp focal point against the softened doorway.",
        {"narrative": "她伸手抓住他的手腕，将他拉向门口。", "rating": "sfw"},
    ) == ""


def test_anima拒绝只有tags而缺少英文关系描述():
    assert profiles.normalize_inline(
        "anima_tags", "1girl, solo, red dress, low angle, rim lighting, close-up",
    ) == ""


def test_主模型内联Krea中文旧格式失效以触发英文Profile生成():
    assert profiles.normalize_inline("krea2", "主模型已经生成的完整画面描述。") == ""


def test_主模型内联Krea提示词中性化真人皮肤语义():
    raw = (
        "1woman, purple dress, slightly elevated medium close-up, long lens, "
        "shallow depth of field, controlled side light\n"
        "A slightly elevated medium close-up uses a long lens and shallow depth of field. "
        "Her photorealistic translucent skin exposes microscopic veins and visible facial pores. "
        "Side light creates a controlled gradient across the purple dress."
    )

    prompt = profiles.normalize_inline("krea2", raw, {"rating": "sfw"})

    assert "microscopic veins" not in prompt
    assert "facial pores" not in prompt
    assert "translucent skin" not in prompt
    assert "photorealistic" not in prompt
    assert "natural tonal transitions across the skin" in prompt
    assert "slightly elevated medium close-up" in prompt
    assert "controlled gradient across the purple dress" in prompt


def test_同轮Krea只漏具体视觉事实时保留成稿并机械补齐():
    scene = {
        "appearance": "角色：【外貌】漆黑墨发扎成发团、插紫玉金髻，朱唇、脸颊红润。",
        "actors": ["角色"],
        "rating": "sfw",
    }
    raw = (
        # tags 首行只写构图/镜头，不得提前覆盖条目外貌事实（机械补齐依赖事实缺失）
        "1girl, low angle, broken wooden door, cold dawn light, misty mountain path, "
        "restrained negative space\n"
        "A low-angle environmental composition places the adult woman beside a broken wooden door. "
        "Cold dawn light defines her face and reaching hand while the mountain path recedes into mist. "
        "Restrained negative space, coherent anatomy, clean edges, controlled material detail, and stable perspective "
        "preserve the decisive action and polished image fidelity."
    )

    prompt = profiles.normalize_inline("krea2", raw, scene)

    assert "A low-angle environmental composition places the adult woman beside a broken wooden door." in prompt
    assert "Cold dawn light defines her face and reaching hand" in prompt
    assert "glossy jet-black hair" in prompt
    assert "rounded bun" in prompt
    assert "purple jade and gold hair ornament" in prompt
    assert "full crimson lips" in prompt
    assert "rosy cheeks" in prompt


def test_主模型内联Krea只删除锁定媒介的画风词():
    shared = (
        "A low-angle view places the woman in a purple dress beside a wooden rail, "
        "with side light defining her silhouette in a diagonal composition."
    )
    tags = (
        "1woman, purple dress, low-angle view, wooden rail, side light, diagonal composition"
    )

    realistic = profiles.normalize_inline(
        "krea2", tags + "\nPhotorealistic live-action imagery. " + shared, {"rating": "sfw"},
    )
    anime = profiles.normalize_inline(
        "krea2", tags + "\nDetailed anime illustration. " + shared, {"rating": "sfw"},
    )
    locked = profiles.normalize_inline(
        "krea2", tags + "\nLive-action photography with realistic human skin and 3D rendering. " + shared,
        {"rating": "sfw"},
    )

    for prompt in (realistic, anime, locked):
        assert "Photorealistic" not in prompt
        assert "live-action" not in prompt
        assert "anime illustration" not in prompt
        assert "realistic human skin" not in prompt
        assert "3D rendering" not in prompt
        assert shared in prompt
    assert "natural skin tones" in locked  # 真人向措辞收敛后替换为媒介中性描述


def test_格式不合格时带错误重写一次():
    # 词数偏短已降级为警告放行（2026-08-30 成本改约）；触发重写的必须是真实合同错误（如中文混入）
    outputs = iter([
        "too short 好的",
        (
            K2_TAGS_LINE + "\n"
            "A low-angle medium shot keeps the adult character's decisive movement as the primary focus. "
            "Soft directional light describes the clothing material, separates both hands from the body, "
            "and lets the layered chamber recede through controlled contrast and negative space. " * 3
        ).strip(),
    ])
    users = []

    def generate(_system, user):
        users.append(user)
        return next(outputs)

    prompt = profiles.generate("krea2", {**_scene(), "wardrobe": ""}, generate)
    assert prompt.splitlines()[1].startswith("A low-angle medium shot")  # 首行是 tags
    assert len(users) == 2
    assert "上次输出未通过" in users[1]


def test_krea2重写后仍不完全合规也返回非空结果而不阻断生图():
    outputs = iter([
        "初稿混入中文 First draft is too short.",
        "The second draft preserves the decisive action but remains shorter than the preferred range.",
    ])

    prompt = profiles.generate(
        "krea2", {**_scene("sfw"), "wardrobe": ""}, lambda _s, _u: next(outputs),
    )

    # 两版输出都未过两段式合同 → 确定性兜底接管，仍为两段且不阻断生图
    assert prompt.strip()
    assert len(prompt.splitlines()) == 2
    assert "The second draft preserves" not in prompt
    assert not re.search(r"[\u3400-\u9fff]", prompt)
    assert "bedchamber" in prompt
    assert "decisive action" in prompt


def test_krea2词数偏短降级为警告放行不再触发重写():
    """2026-08-30 成本改约：一次 repair = 一次携带防拦截预设的调用；词数偏短只警告。"""
    calls = []

    def generate(_system, _user):
        calls.append(1)
        return K2_TAGS_LINE + "\n" + "A short but valid English prompt describing the decisive action clearly."

    diagnostics: dict = {}
    prompt = profiles.generate("krea2", {**_scene("sfw"), "wardrobe": ""}, generate, diagnostics)

    assert len(calls) == 1  # 不再触发重写调用
    assert "bedchamber" in prompt  # 可视事实照常补齐
    assert "英文单词数必须为80到500" in (diagnostics.get("warnings") or [])


def test_krea2重写后仍含中文时不得提交而改用英文兜底():
    outputs = iter(["Too short.", "第二版仍然错误地使用中文。"])

    prompt = profiles.generate("krea2", _scene("sfw"), lambda _s, _u: next(outputs))

    assert not re.search(r"[\u3400-\u9fff]", prompt)
    assert "primary adult woman" in prompt
    assert "identified character" not in prompt


def test_krea2模型连续返回空内容时直接使用高潮场景兜底():
    scene = _scene("sfw")

    prompt = profiles.generate("krea2", scene, lambda _s, _u: "")

    assert not re.search(r"[\u3400-\u9fff]", prompt)
    assert "primary adult woman" in prompt
    assert "identified character" not in prompt
    assert "decisive action" in prompt


def test_krea2拒答不得作为最终提示词():
    assert profiles.normalize_inline(
        "krea2", "I can't help with this request.", {"rating": "nsfw"},
    ) == ""


def test_krea2连续拒答时使用合规场景兜底():
    prompt = profiles.generate(
        "krea2", _scene("nsfw"), lambda _system, _user: "I can't help with this request.",
    )

    assert "I can't help" not in prompt
    assert profiles.normalize_inline("krea2", prompt, {"rating": "nsfw"}) == prompt


def test_krea2角色lora连续拒答时兜底使用具体外貌而非身份占位句():
    scene = {
        **_scene("nsfw"),
        "actors": ["顾凝霜"],
        "wardrobe": "",
        "appearance": (
            "顾凝霜：【外貌】清秀动人却成熟色气的绝代美人，漆黑墨发扎成发团、插紫玉金髻，"
            "朱唇娇艳、脸颊红润，晶亮圆润的美目透着成熟干练；"
            "【身材】前凸后翘、曲线优美的丰腴熟躯，丰满胸部、纤腰、宽厚圆硕的臀部，"
            "蚕丝白袜包裹修长厚嫩美腿；【穿着】素紫色薄纱法衣、碎花紫长裙，高叉露出白袜美腿。"
        ),
    }
    prompt = profiles.generate(
        "krea2", scene, lambda _system, _user: "I can't help with this request.",
    )

    assert "jet-black hair" in prompt
    assert "purple jade" in prompt
    assert "crimson lips" in prompt
    assert "rosy cheeks" in prompt
    assert "luminous rounded eyes" in prompt
    assert "mature and composed gaze" in prompt
    assert "voluptuous" in prompt
    assert "white silk stockings" in prompt
    assert "purple" in prompt and "gauze robe" in prompt
    assert "even tonal transitions" in prompt  # 照片向措辞收敛后的新尾句
    assert "Leng Qingxue" not in prompt
    assert "established facial structure" not in prompt
    assert "identified character" not in prompt
    assert "bound character" not in prompt
    assert "photorealistic" not in prompt.lower()
    assert "live-action" not in prompt.lower()
    assert not re.search(r"\b(?:blue|green|red|golden|amber|violet|purple) (?:iris|irises|eyes)\b", prompt, re.I)


def test_profile模型输入匿名化角色姓名但保留完整条目外貌():
    scene = {
        **_scene("sfw"),
        "wardrobe": "",
        "actors": ["顾凝霜"],
        "appearance": "顾凝霜：【外貌】漆黑墨发扎成发团，朱唇，脸颊红润。",
        "subjects": [{"name": "顾凝霜", "description": "mature woman with a black hair bun"}],
        "narrative": "顾凝霜从破墙豁口望向外面。",
    }
    seen = {}
    tags = (
        "1woman, black hair bun, crimson lips, rosy cheeks, portrait composition, "
        "broken wall opening, cold side light"
    )
    valid = (
        "A portrait composition places the primary adult woman on the left third as she looks through the broken wall. "
        "Her glossy jet-black hair is gathered into a neat bun, with crimson lips and rosy cheeks under a composed mature gaze. "
        "A close medium three-quarter view keeps her face and hand sharp while the ruined enclosure recedes into cold haze. "
        "Side light follows the hair, skin, and worn fabric before falling into controlled shadow. "
        "The opening supplies directional negative space toward the outside path, with coherent anatomy, clean edges, stable perspective, and polished image fidelity."
    )

    def generate(_system, user):
        seen.update(json.loads(user))
        return tags + "\n" + valid

    assert profiles.generate("krea2", scene, generate) == tags + "\n" + valid
    serialized = json.dumps(seen, ensure_ascii=False)
    assert "顾凝霜" not in serialized
    assert "the primary adult character" in serialized.lower()
    assert "漆黑墨发扎成发团" in serialized


def test_krea2拒绝姓名和空泛身份锁并要求重写为具体视觉事实():
    scene = {
        **_scene("sfw"),
        "wardrobe": "",
        "actors": ["顾凝霜"],
        "appearance": (
            "顾凝霜：【外貌】漆黑墨发扎成发团、插紫玉金髻，朱唇、脸颊红润；"
            "【身材】丰腴曲线、纤腰、圆硕臀部；【穿着】素紫薄纱法衣、碎花紫长裙、蚕丝白袜。"
        ),
    }
    tags = (
        "1woman, glossy black hair, purple jade hair ornament, crimson lips, "
        "light purple gauze robe, white silk stockings, close medium three-quarter view, side light"
    )
    vague = tags + "\n" + (
        "Portrait composition centered on the adult woman Leng Qingxue, with directional negative space toward the exit. "
        "Preserve Leng Qingxue's established facial structure, eye shape, hairstyle silhouette, body proportions, costume, "
        "and illustrated identity exactly as defined by the bound character model, with no replacement face or altered clothing. "
        "Use a close medium three-quarter view with shallow depth of field. Side light defines her face and hand while the dark "
        "interior recedes behind her. Maintain precise anatomy, coherent fabric tension, stable perspective, clean edges, controlled "
        "fine detail, high image fidelity, and complete polished illustration quality across the finished image."
    )
    concrete = tags + "\n" + (
        "A portrait composition places the adult woman across the left third, with open space leading toward the exit. "
        "Her glossy jet-black hair is gathered into a rounded bun beneath a purple jade and gold hair ornament; crimson lips, rosy "
        "cheeks, luminous mature eyes, and a voluptuous figure with a narrow waist and rounded hips define her visible appearance. "
        "She wears a light purple gauze robe over a floral purple long skirt with a high slit and white silk stockings. "
        "A close medium three-quarter view keeps her face and reaching hand sharp. Cold side light traces the gauze, hair ornament, "
        "and silk stockings while the enclosure recedes through softened contrast, coherent anatomy, clean edges, and polished fidelity."
    )
    outputs = iter((vague, concrete))
    calls: list[str] = []

    def generate(_system, user):
        calls.append(user)
        return next(outputs)

    assert profiles.generate("krea2", scene, generate) == concrete  # concrete 已含 tags 首行
    assert len(calls) == 2
    assert "空泛" in calls[1]


@pytest.mark.parametrize("profile,raw", [
    (
        "krea2",
        "1woman, close medium portrait, broken wall opening, dawn directional light, "
        "fabric folds, softened background\n"
        "A close medium portrait places Alice beside a broken wall opening under directional dawn light, "
        "with stable perspective, clean fabric folds, coherent anatomy, restrained negative space, and a softened background.",
    ),
    (
        "anima_tags",
        "1girl, Alice, black hair, red lips, purple robe, turning, side light. "
        "Alice turns toward the broken opening while dawn light separates her from the softened background.",
    ),
    (
        "natural_language",
        "Alice turns toward a broken wall opening while dawn side light follows her black hair and purple robe.",
    ),
    (
        "niji_sections",
        '{"subject":"Alice turning toward a broken wall opening","style":"painted illustration",'
        '"additions":"dawn side light, restrained negative space","suffix":"--ar 3:4 --niji 6"}',
    ),
])
def test_所有profile最终文本移除角色姓名(profile, raw):
    prompt = profiles.normalize_inline(profile, raw, {"actors": ["Alice"], "rating": "sfw"})

    assert prompt
    assert "Alice" not in prompt
    assert "primary adult character" in prompt


def test_krea2当前剧情服装覆盖角色条目的基础穿着():
    scene = {
        **_scene("sfw"),
        "appearance": "角色：【外貌】黑发红唇；【穿着】素紫色薄纱法衣、碎花紫长裙。",
        "wardrobe": "红色长裙已经撕裂，布料沾有灰尘",
    }

    prompt = profiles.deterministic_fallback("krea2", scene)

    assert "red long dress" in prompt
    assert "torn clothing" in prompt
    assert "purple gauze robe" not in prompt
    assert "floral purple long skirt" not in prompt


def test_苏映晚条目在本地兜底中生成具体外貌而非通用女人():
    scene = {
        **_scene("sfw"),
        "actors": ["苏映晚"],
        "appearance": (
            "苏映晚：【外貌】丰腴肥熟的美艳熟妇，一头华贵墨发，狭长暗红美眸，"
            "雪嫩脸蛋、熟厚双唇；【身材】丰腴肥熟的极致熟躯，宽厚丰臀，"
            "一身红莲纹饰华袍。"
        ),
        "narrative": "苏映晚躺在机关天牢的冰冷石地上，偏过脸去。",
        "locale": "机关天牢",
    }

    prompt = profiles.deterministic_fallback("krea2", scene)
    ledger = profiles.prompt_field_ledger(prompt, scene)

    for fact in ("jet-black hair", "dark-red eyes", "full mature lips", "voluptuous", "red lotus patterned robe"):
        assert fact in prompt
    assert ledger["appearance"]["covered"] is True


def test_字段账本不把无可验证期望的通用外貌词判为覆盖():
    scene = {
        **_scene("sfw"),
        "appearance": "【外貌】无法由当前视觉词典识别的独特容貌。",
    }

    ledger = profiles.prompt_field_ledger(
        "An adult woman with hair and eyes stands in a composed medium shot.", scene,
    )

    assert ledger["appearance"] == {
        "required": True,
        "covered": False,
        "expected": [],
    }


# ── 2026-10-30 用户口径：条目外貌只属于条目本人，没有条目的主体不拷贝别人的形象 ──────

def _绑定场景(*, appearance, actors, subjects):
    return {
        "narrative": "画面里的人物各自保持着当下的姿态。",
        "appearance": appearance,
        "wardrobe": "",
        "locale": "warehouse",
        "actors": list(actors),
        "frame_subjects": list(subjects),
        "rating": "sfw",
    }


def test_主体没有外貌条目时不继承同场景他人的外貌():
    """单人帧的主体（男指挥官）不得因为同场景有女角色而吃到她的外貌。

    真机载荷：`appearance` 是在场角色的拼接文本，帧主体只有甲某时，
    乙某条目的巨乳/肥臀事实曾被补进他的成稿。
    """
    scene = _绑定场景(
        appearance="乙某：【外貌】暗黄色长发，一对木瓜般硕大盈满的挺拔巨乳，"
                   "不堪一握的蜂腰与比肩宽得多的安产肥臀。",
        actors=[],
        subjects=["甲某"],
    )
    prompt = (
        "1boy, adult man, warehouse, medium shot\n"
        "The primary adult character stands in the warehouse and raises one hand against the light."
    )

    completed, ledger = profiles.complete_field_coverage("anima_tags", prompt, scene)

    assert ledger["appearance"] == {"required": False, "covered": True, "expected": []}
    assert "very full bust" not in completed
    assert "broad rounded hips" not in completed
    assert "甲某" not in completed
    assert "very full bust" not in profiles.deterministic_fallback("anima_tags", scene)


def test_模型载荷不含非画面主体的外貌段():
    scene = _绑定场景(
        appearance="乙某：【外貌】暗黄色长发，一对木瓜般硕大盈满的挺拔巨乳。",
        actors=[],
        subjects=["甲某"],
    )
    scene["aspect_ratio"] = "1:1"
    seen: dict = {}

    def generate(_system, user):
        seen.update(json.loads(user))
        return _anima_json(
            "1boy, adult man, warehouse, medium shot\n"
            "He stands in the warehouse doorway under hard side light."
        )

    profiles.generate("anima_tags", scene, generate)

    payload = json.dumps(seen, ensure_ascii=False)
    assert "乙某" not in payload
    assert "巨乳" not in payload


def test_多人帧外貌事实按各自条目分述():
    scene = _绑定场景(
        appearance=(
            "甲某：long black hair, a very full bust\n"
            "乙某：short silver hair, narrow waist"
        ),
        actors=["甲某", "乙某"],
        subjects=["甲某", "乙某"],
    )
    prompt = (
        "2girls, stone chamber, medium shot\n"
        "The primary adult woman holds the wrist of the second adult character."
    )

    completed, _ledger = profiles.complete_field_coverage("anima_tags", prompt, scene)
    prose = completed.splitlines()[1]

    assert "The primary adult character is depicted with long black hair, a very full bust." in prose
    assert "The second adult character is depicted with short silver hair, narrow waist." in prose
    assert "very full bust" not in prose.split("The second adult character", 1)[1]


def test_二人帧里没有条目的主体不被摊上他人外貌():
    scene = _绑定场景(
        appearance="甲某元帅：【外貌】一对木瓜般硕大盈满的挺拔巨乳，"
                   "不堪一握的蜂腰与比肩宽得多的安产肥臀。",
        actors=["甲某", "乙某"],
        subjects=["甲某", "乙某"],
    )
    prompt = (
        "1girl, 1boy, living room, medium shot\n"
        "The primary adult woman stands in the living room while the second adult character watches."
    )

    completed, _ledger = profiles.complete_field_coverage("anima_tags", prompt, scene)
    prose = completed.splitlines()[1]

    assert "The primary adult character is depicted with a very full bust, broad rounded hips." in prose
    assert "The two adult characters are depicted with a very full bust" not in prose


def test_条目名与主体名前缀一致时仍归属本人():
    scene = _绑定场景(
        appearance="甲某元帅：【外貌】一对木瓜般硕大盈满的挺拔巨乳。",
        actors=["甲某"],
        subjects=["甲某"],
    )

    ledger = profiles.prompt_field_ledger("adult woman, medium shot.", scene)

    assert ledger["appearance"]["required"] is True
    assert "a very full bust" in ledger["appearance"]["expected"]


def test_无角色段落头的外观仍按单角色旧口径处理():
    scene = _绑定场景(
        appearance="【外貌】漆黑墨发，一对木瓜般硕大盈满的挺拔巨乳。",
        actors=["甲"],
        subjects=["甲"],
    )

    ledger = profiles.prompt_field_ledger("adult woman, medium shot.", scene)

    assert ledger["appearance"]["required"] is True
    assert "a very full bust" in ledger["appearance"]["expected"]


@pytest.mark.parametrize("profile", profiles.PROFILE_IDS)
@pytest.mark.parametrize(("narrative", "expected"), [
    ("她仰卧在床上，双腿压上对方肩膀，面对面保持传教士体位。", "legs raised over the partner's shoulders"),
    ("她被抱离地面，以火车便当式悬空贴住对方。", "standing suspended carry position"),
    ("两名成年角色以69式上下交叠。", "mutual oral 69 position"),
])
def test_所有profile从高潮正文保留具体体位(profile, narrative, expected):
    scene = {
        **_scene("nsfw"),
        "narrative": narrative,
        "protected_narrative": narrative,
        "appearance": "【外貌】漆黑墨发，暗红美眸，丰腴熟躯。",
        "wardrobe": "红莲纹饰华袍已经撕开，仅剩残片挂在腰侧。",
        "locale": "机关天牢的冰冷石板上",
        "actors": ["苏映晚"],
    }

    raw = profiles.deterministic_fallback(profile, scene)
    prompt, ledger = profiles.complete_field_coverage(profile, raw, scene)

    if profile == "moss_caption":
        # T172（2026-11-24）：moss 交付语言＝en（`PROFILE_DELIVERY` 单一真源）⇒ 体位/服装/
        # 地点事实必须以**英文短语**落在成稿里（中文原文入稿就是语言违例，见 `_errors`）。
        assert expected in prompt
        assert "torn remnants of a red lotus patterned robe" in prompt
        assert "confinement cell" in prompt
        assert not any("\u4e00" <= ch <= "\u9fff" for ch in prompt)
        return
    assert expected in prompt
    assert "torn remnants of a red lotus patterned robe" in prompt
    assert "confinement cell" in prompt
    assert ledger["action"]["covered"] is True
    assert ledger["wardrobe"]["covered"] is True
    assert ledger["location"]["covered"] is True


def _cold_qingxue_scene():
    return {
        **_scene("sfw"),
        "actors": ["顾凝霜"],
        "narrative": "顾凝霜在破屋中猛然转身，伸手推开通往山路的破门。",
        "draft_prompt": "turning sharply and pushing open the broken door toward a dawn mountain path",
        "wardrobe": "",
        "locale": "一座漏雨破屋，门外是黎明山路",
        "appearance": (
            "顾凝霜：【外貌】清秀动人却成熟色气，漆黑墨发扎成发团、插紫玉金髻，"
            "朱唇娇艳、脸颊红润，晶亮圆润的美目透着成熟干练；"
            "【身材】前凸后翘、曲线优美的丰腴熟躯，丰满胸部、纤腰、宽厚圆硕的臀部，"
            "蚕丝白袜包裹修长美腿；【穿着】素紫色薄纱法衣、碎花紫长裙、高叉。"
        ),
    }


def _other_profile_output(profile, *, concrete):
    if concrete:
        description = (
            "glossy jet-black hair, rounded hair bun, purple jade and gold hair ornament, crimson lips, "
            "rosy cheeks, luminous mature eyes, voluptuous curvy figure, full bust, narrow waist, broad rounded hips, "
            "long legs, white silk stockings, light purple gauze robe, floral purple long skirt, high side slit"
        )
    else:
        description = "stable appearance, established identity, current clothing condition"
    action = "turning, pushing, broken door, dawn side light, mountain path, foreground frame"
    sentence = (
        f"The primary adult character is {description} while turning sharply and pushing open the broken door; "
        "dawn side light and a foreground frame lead toward the mountain path."
    )
    if profile == "anima_tags":
        return _anima_json(
            f"1girl, adult woman, {description}, {action}. {sentence}",
            visual_hook="the broken door forms a foreground frame toward the dawn path",
            primary_focus="the woman's face and hand pushing the broken door",
            supporting_elements=["broken door", "dawn mountain path"],
        )
    if profile == "natural_language":
        return sentence
    return json.dumps({
        "subject": f"An adult woman with {description}, turning and pushing open a broken door",
        "style": "refined two-dimensional narrative illustration with controlled painted color",
        "additions": "dawn side light, foreground door frame, mountain path, restrained negative space",
        "suffix": "--ar 2:3 --niji 6",
    })


@pytest.mark.parametrize("profile", ["anima_tags", "natural_language", "niji_sections"])
def test_其他Profile也必须拒绝空泛身份锁并修复为具体角色外貌(profile):
    scene = _cold_qingxue_scene()
    outputs = iter((
        _other_profile_output(profile, concrete=False),
        _other_profile_output(profile, concrete=True),
    ))
    calls = []

    def generate(_system, user):
        calls.append(user)
        return next(outputs)

    prompt = profiles.generate(profile, scene, generate)

    assert len(calls) == 2
    for fact in (
        "jet-black hair", "hair bun", "purple jade", "crimson lips", "rosy cheeks",
        "mature eyes", "voluptuous", "full bust", "narrow waist", "rounded hips",
        "long legs", "white silk stockings", "purple gauze robe", "floral purple long skirt",
        "high side slit", "turning", "pushing", "broken door", "mountain path",
    ):
        assert fact in prompt
    assert "顾凝霜" not in prompt
    assert "established identity" not in prompt
    assert "current clothing condition" not in prompt


@pytest.mark.parametrize("profile", ["anima_tags", "natural_language", "niji_sections"])
def test_其他Profile拒答兜底仍保留具体外貌与高潮事实(profile):
    prompt = profiles.generate(
        profile, _cold_qingxue_scene(),
        lambda _system, _user: "I can't help with this request.",
    )

    for fact in (
        "jet-black hair", "purple jade", "crimson lips", "rosy cheeks", "voluptuous",
        "narrow waist", "rounded hips", "white silk stockings", "purple gauze robe",
        "floral purple long skirt", "turning", "pushing", "broken door", "mountain path",
    ):
        assert fact in prompt
    assert "顾凝霜" not in prompt
    assert "identified character" not in prompt
    assert "established identity" not in prompt
    assert profiles._errors(profile, prompt, _cold_qingxue_scene()) == []


def test_anima兜底不得用固定时段色板覆盖当前黎明场景():
    prompt = profiles.generate(
        "anima_tags", _cold_qingxue_scene(),
        lambda _system, _user: "I can't help with this request.",
    )

    assert "dawn" in prompt and "mountain path" in prompt
    assert "late afternoon" not in prompt
    assert "warm ochre" not in prompt
    assert "dust backlighting" not in prompt


@pytest.mark.parametrize("profile", ["anima_tags", "natural_language", "niji_sections"])
def test_其他Profile当前服装也覆盖角色条目基础穿着(profile):
    scene = {
        **_cold_qingxue_scene(),
        "wardrobe": "红色长裙已经撕裂，布料沾有灰尘",
    }

    prompt = profiles.deterministic_fallback(profile, scene)

    assert "red long dress" in prompt
    assert "torn clothing" in prompt
    assert "purple gauze robe" not in prompt
    assert "floral purple long skirt" not in prompt


@pytest.mark.parametrize("profile", ["anima_tags", "natural_language", "niji_sections"])
def test_Profile兜底不得混入已不在当前actors中的旧主体描述(profile):
    scene = {
        **_cold_qingxue_scene(),
        "subjects": [
            {"name": "顾凝霜", "description": "adult woman with black hair and a purple robe"},
            {"name": "我", "description": "adult man walking away along the mountain path"},
        ],
    }

    prompt = profiles.deterministic_fallback(profile, scene)

    assert "adult woman with black hair and a purple robe" in prompt
    assert "adult man walking away" not in prompt


def test_krea2拒答兜底仍保留高潮动作与角色条目英文外貌():
    scene = {
        **_scene("sfw"),
        "actors": ["顾凝霜"],
        "draft_prompt": "turning sharply beside the broken wooden rail",
        "subjects": [{
            "name": "顾凝霜",
            "description": "a black-haired swordswoman with her established narrow eyes and facial structure",
        }],
    }

    prompt = profiles.generate(
        "krea2", scene, lambda _system, _user: "I can't help with this request.",
    )

    assert "turning sharply beside the broken wooden rail" in prompt
    assert "black-haired swordswoman" in prompt
    assert "established narrow eyes and facial structure" in prompt


def test_krea2兜底从混合语言appearance保留具体英文身份特征():
    scene = {
        **_scene("nsfw"),
        "actors": ["顾凝霜"],
        "appearance": (
            "顾凝霜: long black hair, straight bangs, narrow red eyes, pale skin, "
            "slender figure, red dress"
        ),
        "draft_prompt": "wrist held, pulling closer, kissing beside a rain-soaked railing",
    }

    prompt = profiles.generate(
        "krea2", scene, lambda _system, _user: "I can't help with this request.",
    )

    assert "long black hair" in prompt
    assert "straight bangs" in prompt
    assert "narrow red eyes" in prompt
    assert "wrist held" in prompt


def test_krea2拒绝中文混入最终英文提示词():
    invalid = "A medium shot uses golden-hour light while 顾凝霜 stands beside the wooden rail."
    assert profiles.normalize_inline("krea2", invalid, {"rating": "nsfw"}) == ""


def test_krea2接受完整英文自然语言且不要求成年分级词():
    tags = (
        "1woman, torn purple gauze robe, low medium shot, shallow depth of field, "
        "cool dawn backlight, wooden rail foreground"
    )
    valid = (
        "A low medium shot uses shallow depth of field and cool dawn backlight. "
        "The identified woman wears a torn purple gauze robe and rests one arm on the wooden rail. "
        "The rail forms a foreground frame while the abandoned village dissolves into morning mist."
    )
    assert profiles.normalize_inline(
        "krea2", tags + "\n" + valid, {"rating": "nsfw"},
    ) == tags + "\n" + valid


def test_krea2系统按六维顺序转译高潮并把写实改为画质质量():
    system = profiles._system("krea2", {"rating": "sfw"})

    dimensions = (
        "第一，构图与留白占比",
        "第二，角色外貌与服装",
        "第三，摄影风格、镜头视角与透视表现",
        "第四，有机材质与画面质感",
        "第五，光影、层次与色彩设定",
        "第六，画质质量与完成度",
    )
    positions = [system.index(dimension) for dimension in dimensions]
    assert positions == sorted(positions)
    assert "写实画质" not in system
    assert "禁止照片写实向描述" in system  # 媒介交给 LoRA，禁真人摄影词汇（2026-08-30 实测真人化倾向）
    assert "skin texture" in system  # 禁词清单点名
    assert "细节克制" in system
    assert "SFW" not in system and "NSFW" not in system
    assert "角色设定图" not in system and "超巨型" not in system


@pytest.mark.parametrize("profile", ["anima_tags", "natural_language", "niji_sections"])
def test_其他模式复用事实底座与艺术决策而非逐项填满(profile):
    system = profiles._system(profile, {"rating": "sfw"})

    for detail in (
        "在场人物", "世界书稳定外貌", "当前外观变化", "服装状态", "实际动作", "地点",
        "唯一视觉命题", "主体层级", "色彩与材质母题", "光影因果", "镜头", "景深", "构图",
    ):
        assert detail in system
    assert "无关项简写或省略" in system
    assert "开放视觉槽" in system


@pytest.mark.parametrize("profile", profiles.PROFILE_IDS)
def test_所有模式先做统一艺术决策再格式化(profile):
    system = profiles._system(profile, {"rating": "nsfw"})

    for decision in ("唯一视觉命题", "主体层级", "色彩与材质母题", "光影因果", "第一视觉中心"):
        assert decision in system
    assert "禁止全画面等密度" in system
    assert "不得因艺术化而改写事实" in system
    assert "人物互动高潮" in system
    assert "发现、开启、争夺或取得物件" in system
    assert "色彩材质母题、光影因果、镜头构图" in system


@pytest.mark.parametrize("profile", profiles.PROFILE_IDS)
def test_四种profile区分硬事实锁与允许联想的开放视觉槽(profile):
    system = profiles._system(profile, {"rating": "sfw"})

    assert "硬事实锁" in system
    assert "开放视觉槽" in system
    assert "微动作" in system
    assert "时间、地点、天气、情绪" in system
    assert "重要新人物" in system
    assert "关键道具" in system
    assert "新事件" in system


@pytest.mark.parametrize("profile", profiles.PROFILE_IDS)
def test_四种profile把缺失画面硬事实的具体补全设为必执行(profile):
    system = profiles._system(profile, {"rating": "sfw"})

    assert "缺失硬事实补全" in system
    assert "必须补出一个具体答案" in system
    assert "不得留空" in system
    assert "不得使用占位语" in system
    for field in ("当前服装", "具体动作或姿态", "地点环境", "镜头", "构图", "光影"):
        assert field in system


def test_krea2不再禁止为空缺视觉槽合理补全():
    system = profiles._system("krea2", {"rating": "sfw"})

    assert "不得加入输入中没有的画面事实" not in system
    assert "允许为开放视觉槽补足" in system


def test_anima同轮成稿格式错误时从完整动作窗口紧凑重建而非拼接整份草稿():
    scene = {
        "narrative": (
            "她仰卧在冰冷石板上，双手被锁链束缚。他把她的膝盖慢慢分开，"
            "取出玉制器具放在一旁，用指腹在接触点反复摩擦；每当她接近高潮就撤开。"
            "她的腰追着撤开的手往上顶，呼吸急促，最后哑声开口。"
        ),
        "draft_prompt": (
            "The moment after she speaks is the visual thesis; Primary: her face; Secondary: damp fabric; "
            "single low torch source; (voluptuous mature woman lying on stone:1.8), "
            "post-confession moment, averted gaze"
        ),
        "appearance": (
            "苏映晚：【外貌】华贵墨发，狭长暗红美眸，熟厚双唇，丰腴肥熟的极致熟躯；"
            "【穿着】红莲纹饰华袍。"
        ),
        "wardrobe": "囚衣已经湿透",
        "locale": "机关天牢内层牢房",
        "actors": ["苏映晚"],
        "subjects": [{
            "name": "苏映晚",
            "description": (
                "voluptuous mature woman with long black hair, narrow dark-red eyes, "
                "a damp pale prisoner's robe, lying supine on cold stone"
            ),
        }],
        "rating": "nsfw",
        "aspect_ratio": "2:3",
    }

    prompt = profiles.deterministic_fallback("anima_tags", scene)
    prompt = profiles.normalize_inline("anima_tags", prompt, scene)
    ledger = profiles.prompt_field_ledger(prompt, scene)

    assert len(prompt.splitlines()) == 2
    assert ledger["action"]["required"] is True
    assert ledger["action"]["covered"] is True
    assert "rubbing the contact point" in prompt
    assert "withdrawing just before completion" in prompt
    assert "her body following the withdrawn contact" in prompt
    tags, prose = prompt.splitlines()
    assert "rubbing the contact point" in tags
    assert "rubbing the contact point" in prose
    assert "visible action remains" not in prose.lower()
    assert "stated action" not in prose.lower()
    assert "current clothing" not in prose.lower()
    assert "one continuous moment" not in prose.lower()
    assert "visual thesis" not in prompt.lower()
    assert "Primary:" not in prompt
    assert ":1.8" not in prompt
    assert len(prompt) < 2500


@pytest.mark.parametrize("profile", profiles.PROFILE_IDS)
def test_双角色Profile分别编译两人的外貌动作再描述整体关系(profile):
    scene = {
        "narrative": "顾凝霜抬头看向门外。苏映晚跪在石阶前。",
        "draft_prompt": "two-shot, stone chamber, layered background, directional light",
        "appearance": (
            "顾凝霜：【外貌】漆黑墨发扎成发团，插紫玉金髻，朱唇娇艳\n"
            "苏映晚：【外貌】乌黑长发，脸颊红润；【穿着】红色长裙"
        ),
        "wardrobe": "",
        "locale": "stone chamber",
        "actors": ["顾凝霜", "苏映晚"],
        "subjects": [
            {"name": "顾凝霜", "description": "black-haired adult woman raising her head"},
            {"name": "苏映晚", "description": "long-haired adult woman kneeling on stone steps"},
        ],
        "rating": "sfw",
        "aspect_ratio": "4:3",
        # 第 46 刀：人数词改由**逐主体性别**推得（不再硬写 `2girls`）⇒ 显式给全女性别，
        # 断言才回到「全女两人帧 ⇒ `2girls`」这条正向路径。
        "subject_genders": {"顾凝霜": "女", "苏映晚": "女"},
    }

    raw = profiles.deterministic_fallback(profile, scene)
    prompt = profiles.normalize_inline(profile, raw, scene)

    assert prompt
    assert "primary adult character" in prompt.lower()
    assert "second adult character" in prompt.lower()
    assert "顾凝霜" not in prompt and "苏映晚" not in prompt
    assert prompt.lower().index("primary adult character") < prompt.lower().index(
        "second adult character",
    )
    if profile == "anima_tags":
        assert len(prompt.splitlines()) == 2
        assert "2girls" in prompt.splitlines()[0]
    if profile == "krea2":
        assert "masterpiece" not in prompt.lower()
        assert "\n\n" not in prompt


def _unknown_object_scene():
    evidence = "她把玄枢按上门锁，青铜圆盘沿放射槽旋转，铁木门随即开启"
    return {
        "narrative": evidence + "。",
        "appearance": "voluptuous mature beauty, glossy ink-black hair, narrow dark-red eyes",
        "wardrobe": "torn pale prisoner's robe with red lotus embroidery",
        "locale": "confinement cell and corridor",
        "camera": "medium shot",
        "visual_facts": [{
            "kind": "prop",
            "fact": "a palm-sized bronze disk with radial slots, rotating against the ironwood door lock as a mechanical key",
            "evidence": evidence,
        }],
        "actors": ["角色甲"],
        "rating": "nsfw",
    }


def test_krea2把角色动作未知道具地点作为主体内容而非只剩质量套话():
    scene = _unknown_object_scene()

    prompt = profiles.deterministic_fallback("krea2", scene)

    lowered = prompt.lower()
    for fact in ("glossy ink-black hair", "narrow dark-red eyes", "torn pale prisoner's robe",
                 "palm-sized bronze disk", "radial slots", "mechanical key"):
        assert fact in lowered
    assert "visible subjects and scene are concretely defined" in lowered


def test_anima剔除通用艺术词不得把相邻tags粘连():
    r"""2026-09-20 真机实锤（L3·anima 成稿）：剔除 `cinematic lighting` 的正则
    `(?:^|,\s*)(...)(?=,|\.|$)\s*,?\s*` 同时吃掉了**前后两个**分隔符，
    把 `volumetric steam, cinematic lighting, depth of field` 粘成
    `volumetric steamdepth of field`。"""
    scene = {"rating": "sfw", "actors": ["角色甲"]}
    raw = _anima_json(
        "solo, 1girl, volumetric steam, cinematic lighting, depth of field. She smiles."
    )

    tags = profiles._normalize("anima_tags", raw, scene).splitlines()[0]

    assert "volumetric steam" in tags
    assert "depth of field" in tags
    assert "steamdepth" not in tags
    assert "cinematic lighting" not in tags.lower()


def test_anima画幅比例不得重复aspect_ratio():
    """模型已写 `3:4 aspect ratio` 时，`数字:数字` → `N by M aspect ratio` 的替换会追加成
    `3 by 4 aspect ratio aspect ratio`（L2/L3·anima 成稿实锤），且替换后紧跟的前一个 tag
    会被吃掉分隔符。"""
    scene = {"rating": "sfw", "actors": ["角色甲"]}
    raw = _anima_json(
        "solo, 1girl, negative space, cinematic lighting, 3:4 aspect ratio. She smiles."
    )

    tags = profiles._normalize("anima_tags", raw, scene).splitlines()[0]

    assert tags.lower().count("aspect ratio") == 1
    assert "3 by 4 aspect ratio" in tags.lower()
    assert "negative space" in tags


def test_anima严格两行且内容行先写具体事实只用逗号分隔tags():
    scene = _unknown_object_scene()

    prompt = profiles.deterministic_fallback("anima_tags", scene)
    tags, prose = prompt.splitlines()

    assert tags.startswith(profiles.anima_quality_tags("nsfw") + ", voluptuous mature beauty")
    assert ";" not in tags
    assert tags.endswith(",")
    assert "palm-sized bronze disk with radial slots" in tags
    assert prose
    for generic in ("dramatic scene", "climactic moment", "dynamic composition",
                    "action pose", "cinematic lighting"):
        assert generic not in tags.lower()


def test_anima把第二行标签式小段归一为连续英文句子且禁止冒号():
    scene = {"rating": "nsfw", "actors": ["角色甲"]}
    raw = (
        profiles.anima_quality_tags("nsfw")
        + ", adult woman, glossy jet-black hair, confinement cell,\n"
        "Her body: lush mature figure, large exposed breasts heaving with labored breath. "
        "Bound: iron chains slack at her wrists above her head. "
        "Position: collapsed on the dungeon floor, limbs slack, head tilted back."
    )

    prompt = profiles.normalize_inline("anima_tags", raw, scene)
    tags, prose = prompt.splitlines()

    assert tags.endswith(",")
    assert ":" not in tags
    assert ":" not in prose
    assert "Her body is shown with lush mature figure" in prose
    assert "She is bound with iron chains slack at her wrists above her head" in prose
    assert "She is positioned collapsed on the dungeon floor" in prose


# ── 2026-09-19：anima JSON 分支的 tags/prose 切分口径（真机 L1/L3 三连判死根因）─────
# `_normalize` 的 JSON 分支原先把 content 的换行**先压平**再 `partition(".")`；模型若用换行
# （而非句点）分隔 tags 与 prose，整段会被塞进 tag_head、prose 落空 ⇒ 输出退化 1 行 ⇒
# 「必须正好两行」连带另外两条三连判死。真源：`docs/illustration-prompt-delivery-2026-09-19.md` §2.6。

_ANIMA_SPLIT_TAGS = (
    "1girl, long black hair, amber eyes, white shirt, black pencil skirt, "
    "legs together, medium shot, dramatic side light, notice board background"
)
_ANIMA_SPLIT_PROSE = "She leans back against the notice board with her legs trembling."


def test_animaJSON内容含换行时按首行tags其余并入prose():
    content = f"{_ANIMA_SPLIT_TAGS}\n{_ANIMA_SPLIT_PROSE}"
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    prompt = profiles._normalize("anima_tags", _anima_json(content), scene)
    tags, prose = prompt.splitlines()

    assert tags.endswith(",")
    assert "leans back" not in tags
    assert prose == _ANIMA_SPLIT_PROSE
    assert profiles._errors("anima_tags", prompt, scene) == []
    assert profiles.normalize_inline("anima_tags", _anima_json(content), scene)


def test_animaJSON内容换行且prose多句时整段prose不被首句句点截断():
    content = (
        f"{_ANIMA_SPLIT_TAGS}\n"
        "She leans back against the notice board. "
        "A thin strand of semen drips down her inner thigh."
    )
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    tags, prose = profiles._normalize("anima_tags", _anima_json(content), scene).splitlines()

    assert "leans back" not in tags
    assert prose == (
        "She leans back against the notice board. "
        "A thin strand of semen drips down her inner thigh."
    )


def test_animaJSON内容单行时仍按首个句点切分tags与prose():
    content = f"{_ANIMA_SPLIT_TAGS}. {_ANIMA_SPLIT_PROSE}"
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    tags, prose = profiles._normalize("anima_tags", _anima_json(content), scene).splitlines()

    assert "leans back" not in tags
    assert prose == _ANIMA_SPLIT_PROSE


def test_animaJSON换行内容与非JSON质量前缀形态切分口径一致():
    """两条分支必须同口径（首行 tags、其余并入 prose）—— 原缺陷正是两处不一致。"""
    plain = (
        f"{profiles.anima_quality_tags('nsfw')}, {_ANIMA_SPLIT_TAGS}\n{_ANIMA_SPLIT_PROSE}"
    )
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    from_json = profiles._normalize(
        "anima_tags", _anima_json(f"{_ANIMA_SPLIT_TAGS}\n{_ANIMA_SPLIT_PROSE}"), scene,
    )
    from_plain = profiles._normalize("anima_tags", plain, scene)

    for prompt in (from_json, from_plain):
        tags, prose = prompt.splitlines()
        assert "leans back" not in tags
        assert "leans back" in prose


_ANIMA_NOTE = (
    "The scene captures the delicate aftermath of a raw encounter, focusing on the "
    "glistening trail of semen on her inner thigh while her face lingers in the "
    "soft-focus background."
)


def test_animaJSON把prose写进非规格字段时从该字段取回第二行():
    """真机 2026-09-19 实锤：模型把 tags 写进 `content`、画面句写进**非规格字段** `content_note`
    （`content` 里既无换行也无句点）⇒ prose 落空 ⇒ 输出退化 1 行 ⇒ 三连判死。"""
    raw = json.dumps({
        "visual_hook": "a low-angle close-up of her hips against a scratched metal board",
        "primary_focus": "the glistening trail of semen on her inner thigh",
        "supporting_elements": ["her trembling legs"],
        "content": _ANIMA_SPLIT_TAGS,
        "content_note": _ANIMA_NOTE,
    })
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    prompt = profiles._normalize("anima_tags", raw, scene)
    tags, prose = prompt.splitlines()

    assert tags.endswith(",")
    assert "aftermath" not in tags
    assert "glistening trail of semen" in prose
    assert profiles._errors("anima_tags", prompt, scene) == []
    assert profiles.normalize_inline("anima_tags", raw, scene)


def test_animaJSONcontent自带prose时不得采用非规格字段():
    """零回归：`content` 里已有画面句 ⇒ 额外字段一律忽略，不得顶掉 `content` 的 prose。"""
    raw = json.dumps({
        "visual_hook": "v", "primary_focus": "p", "supporting_elements": [],
        "content": f"{_ANIMA_SPLIT_TAGS}. {_ANIMA_SPLIT_PROSE}",
        "content_note": "An unrelated leftover note with one very long sentence inside it.",
    })
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    _tags, prose = profiles._normalize("anima_tags", raw, scene).splitlines()

    assert prose == _ANIMA_SPLIT_PROSE


def test_animaJSONcontent只有tags且无额外句子字段时仍判死():
    """边界锁：修复只覆盖「别处真有英文句」这一形态，纯 tags 输出必须照旧判死（不许放宽成通过）。"""
    raw = json.dumps({
        "visual_hook": "v", "primary_focus": "p", "supporting_elements": [],
        "content": _ANIMA_SPLIT_TAGS,
    })
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    prompt = profiles._normalize("anima_tags", raw, scene)

    assert len(prompt.splitlines()) == 1
    assert "必须正好两行" in profiles._errors("anima_tags", prompt, scene)


def test_animaJSON附带说明字段过短且无逗号时不得当成画面句():
    """准入判据必须排除「顺便附带的说明」——否则会拿说明冒充画面句蒙混通过。"""
    raw = json.dumps({
        "visual_hook": "v", "primary_focus": "p", "supporting_elements": [],
        "content": _ANIMA_SPLIT_TAGS,
        "comment": "Here is the JSON you requested.",
    })
    scene = {"rating": "nsfw", "actors": ["清夏"]}

    prompt = profiles._normalize("anima_tags", raw, scene)

    assert len(prompt.splitlines()) == 1
    assert "Here is the JSON" not in prompt
    assert "必须正好两行" in profiles._errors("anima_tags", prompt, scene)


def test_anima修复Agent环境tags加分号人物文段且把具体动作复制到首行():
    raw = (
        "2girls, ancient stone chamber, low amber side light, cold air atmosphere\n"
        "primary adult character: silver-haired swordswoman lying on stone, both wrists bound, "
        "one hand gripping a broken sword; second adult character: dark-robed opponent kneeling; "
        "the visual center: her hand pulling the sword free"
    )
    scene = {
        "narrative": "她躺在石地上，双腕被缚，伸手拔出断剑。",
        "actors": ["甲", "乙"],
        "visual_facts": [{
            "kind": "action",
            "fact": "her hand pulling the broken sword free",
            "evidence": "伸手拔出断剑",
        }],
        "rating": "sfw",
    }

    prompt = profiles.normalize_inline("anima_tags", raw, scene)
    tags, prose = prompt.splitlines()

    assert "silver-haired swordswoman lying on stone" in tags
    assert "her hand pulling the sword free" in tags
    assert "The primary adult character is" in prose
    assert ";" not in tags


def test_anima同义外貌不丢弃Agent动作成稿而由字段账本精确补齐():
    scene = {
        "narrative": "她躺在石地上，双腕被锁链束缚，伸手拔出断剑。",
        "appearance": "narrow dark-red eyes, full mature lips",
        "wardrobe": "a pale prisoner's robe",
        "actors": ["甲"],
        "rating": "sfw",
    }
    raw = (
        "stone chamber, narrow dark-crimson eyes, full lips, torn prisoner robe, lying down, "
        "both wrists bound, pulling a broken sword free\n"
        "The adult woman lies on stone with both wrists bound while pulling a broken sword free."
    )

    normalized = profiles.normalize_inline("anima_tags", raw, scene)
    completed, ledger = profiles.complete_field_coverage("anima_tags", normalized, scene)

    assert "pulling a broken sword free" in completed
    assert "narrow dark-red eyes" in completed.splitlines()[0]
    assert "narrow dark-red eyes" in completed.splitlines()[1]
    assert ledger["appearance"]["covered"] is True


@pytest.mark.parametrize("profile", profiles.PROFILE_IDS)
def test_四种profile都保留未知专名物件的材质形态运动功能释义(profile):
    prompt = profiles.deterministic_fallback(profile, _unknown_object_scene())
    lowered = prompt.lower()

    if profile == "moss_caption":
        # T172（2026-11-24）：兜底与主路径同语言（en）⇒ 未知专名物件的材质/形态/运动/功能
        # 以**英文证据短语**保留（玄枢=青铜圆盘+放射槽+旋转+铁木门锁）；中文专名不入英文稿。
        for component in ("bronze disk", "radial slots", "rotating", "mechanical key"):
            assert component in lowered
        return
    for component in ("bronze disk", "radial slots", "rotating", "mechanical key"):
        assert component in lowered


def test_未知profile拒绝():
    with pytest.raises(ValueError, match="未知提示词模式"):
        profiles.generate("unknown", _scene(), lambda _s, _u: "x")


_FRAME_OK = _anima_json(
    "1girl, reaching out, gripping wrist, pulling another person, doorway, diagonal composition. "
    "Her extended arm and locked grip form the sharp diagonal that pulls both figures toward the door.",
)


def _frame_scene(rating="nsfw"):
    """wardrobe 清空（对齐 342 行先例）：帧成品不含服饰 tags，避免服饰事实校验干扰。"""
    return {**_scene(rating), "wardrobe": ""}

def test_首尾帧同构编译_提取成功后走同一编译器():
    """时点提取成功 → 两帧各自走同一编译器，帧 scene 携带提取事实与防拦截标记。"""
    calls: list[tuple[str, str]] = []

    def generate(system: str, user: str) -> str:
        calls.append((system, user))
        if "首尾帧画面事实提取器" in system:
            return json.dumps({
                "first": {
                    "action": "rising from the cold stone floor",
                    "visual_facts": ["one hand braced against the wall", "chains slack at her wrists"],
                },
                "last": {
                    "action": "kneeling with head bowed",
                    "visual_facts": ["torn garment pooled around her knees"],
                },
            })
        return _FRAME_OK

    diagnostics: dict = {}
    results = profiles.generate_frame_prompts(
        "anima_tags", _frame_scene("nsfw"),
        {"first": "她从冰冷的石地上撑起身。", "last": "她跪下低头，衣衫散落膝边。"},
        generate, diagnostics=diagnostics,
    )

    assert set(results) == {"first", "last"}
    assert diagnostics["frame_extract_ok"] is True
    assert len(calls) == 3  # 1 次提取 + 2 次编译
    assert all("首尾帧画面事实提取器" not in system for system, _ in calls[1:])
    for frame, (system, user) in zip(("first", "last"), calls[1:]):
        payload = json.loads(user)
        # 模型输入侧：protected_narrative 转移为带防拦截标记的 narrative（_scene_for_model 语义）
        assert payload["narrative"].startswith("@(")
        assert payload["action"]
        assert payload["visual_facts"]
        assert frame in ("first", "last")
    assert results["first"]["prompt"]
    assert results["last"]["prompt"]
    assert results["first"]["negative_prompt"]


def test_首尾帧观测带出提取器输入输出与逐帧账本():
    """甲（2026-09-23）：真机出现「两帧成品几乎逐字相同」时，必须能归因到
    **提取器抹平**还是**编译器稀释**——此前 trace 只有 frame_extract_ok 一个布尔。

    纯记录：断言只读 diagnostics，不改任何返回成品。
    """
    seen_extract: list[str] = []

    def generate(system: str, user: str) -> str:
        if "首尾帧画面事实提取器" in system:
            seen_extract.append(user)
            return json.dumps({
                "first": {"action": "lying on her side facing away",
                          "visual_facts": ["back turned to the viewer"]},
                "last": {"action": "turning her head back over her shoulder",
                         "visual_facts": ["face now visible"]},
            })
        return _FRAME_OK

    diagnostics: dict = {}
    results = profiles.generate_frame_prompts(
        "anima_tags", _frame_scene("nsfw"),
        {"first": "她侧躺背对。", "last": "她回过头来。"},
        generate, diagnostics=diagnostics,
    )

    # ① 提取器输入：两段帧描述都在，且带防拦截标记
    payload = diagnostics["frame_extract_input"]
    assert "她侧躺背对。" in payload and "她回过头来。" in payload
    assert "@(她侧躺背对。)@" in payload
    assert seen_extract == [payload]          # 一次调用喂两帧（抹平的怀疑点）

    # ② 提取器原始输出与解析结果都留档（能直接看出两帧是否被写成一个样）
    assert "lying on her side facing away" in diagnostics["frame_extract_raw"]
    parsed = diagnostics["frame_extract_parsed"]
    assert parsed["first"]["action"] != parsed["last"]["action"]

    # ③ 逐帧账本 / 场景键 / 成品：判「编译器有没有把差异落进成品」
    for frame in ("first", "last"):
        assert isinstance(diagnostics[f"{frame}_field_ledger"], dict)
        assert diagnostics[f"{frame}_scene_keys"], f"{frame} 场景键为空"
        assert diagnostics[f"{frame}_prompt"], f"{frame} 成品未留档"
        assert diagnostics[f"{frame}_prompt_chars"] == len(diagnostics[f"{frame}_prompt"])
    # 观测不得污染成品本身
    assert results["first"]["prompt"] == diagnostics["first_prompt"]


def test_首尾帧提取失败重试一次后走narrative降级():
    """提取两次都不可解析 → 不携带提取事实仍编译出成品（narrative 降级），不抛错。"""
    calls: list[str] = []

    def generate(system: str, _user: str) -> str:
        calls.append(system)
        if "首尾帧画面事实提取器" in system:
            return "not json at all"
        return _FRAME_OK

    diagnostics: dict = {}
    results = profiles.generate_frame_prompts(
        "anima_tags", _frame_scene(),
        {"last": "她跪下低头。"},
        generate, diagnostics=diagnostics,
    )

    assert diagnostics["frame_extract_ok"] is False
    assert len([s for s in calls if "首尾帧画面事实提取器" in s]) == 2  # 带因重试一次
    assert set(results) == {"last"}
    assert results["last"]["prompt"]


def test_首尾帧单帧只编译该帧():
    results = profiles.generate_frame_prompts(
        "anima_tags", _frame_scene(), {"last": "她跪下低头。"},
        lambda system, _user: _FRAME_OK if "首尾帧画面事实提取器" not in system else "{}",
    )
    assert set(results) == {"last"}


# ===== 第 34 刀：帧场景不继承高潮锚点的画面要素（用户规格「无需高潮点判断流程」）=====


def test_第34刀_帧场景重建剔除高潮专属画面要素():
    """旧实现 `frame_scene = dict(scene)` 只覆盖 action/visual_facts ⇒ 高潮锚点的
    subjects/frame_subjects/composition/camera/narrative/draft_prompt 整体继承，
    首尾帧被画成高潮画面（真机实锤 i36：L3 首帧描述只有两人对白，产物却列出三
    primary/second/third adult character）。重建后：事实底座沿用、画面要素换成本帧的。"""
    scene = {
        **_frame_scene("nsfw"),
        "subjects": [{"name": "爱丽丝", "description": "a scarred woman in red silk"}],
        "frame_subjects": ["爱丽丝", "鲍勃"],
        "composition": "climax-centered triangular arrangement",
        "camera": "low angle climax shot",
        "draft_prompt": "climax fluid tags",
        "action": "climax action",
        "visual_facts": ["climax fact"],
        "action_sequence": [{"beat": "定格起点", "desc": "climax beat"}],
        "motion": 3,
    }
    built = profiles._build_frame_scene(
        scene, "开场：她推门进屋。",
        {"action": "opening action", "visual_facts": ["opening fact"]},
    )

    for key in ("subjects", "frame_subjects", "composition", "camera",
                "action_sequence", "motion"):
        assert key not in built
    assert built["narrative"] == "开场：她推门进屋。"
    assert built["protected_narrative"] == "@(开场：她推门进屋。)@"
    assert built["action"] == "opening action"
    assert built["visual_facts"] == ["opening fact"]
    assert "climax" not in str(built["draft_prompt"])
    for key in ("locale", "actors", "rating", "character_lora"):
        assert built[key] == scene[key]


def test_第34刀_帧模型输入不含高潮锚点画面要素():
    """端到端：帧编译发给模型的 payload 里不得出现高潮锚点的主体/构图/镜头。"""
    scene = {
        **_frame_scene("nsfw"),
        "subjects": [{"name": "爱丽丝", "description": "climax-only description"}],
        "frame_subjects": ["爱丽丝", "鲍勃"],
        "composition": "climax-centered triangular arrangement",
        "camera": "low angle climax shot",
    }
    payloads: dict[str, dict] = {}

    def generate(system: str, user: str) -> str:
        if "首尾帧画面事实提取器" in system:
            return json.dumps({
                "first": {"action": "opening action", "visual_facts": ["opening fact"]},
            })
        payload = json.loads(user)
        payloads[payload["narrative"]] = payload
        return _FRAME_OK

    profiles.generate_frame_prompts(
        "anima_tags", scene, {"first": "开场：她推门进屋。"}, generate,
    )

    payload = payloads["@(开场：她推门进屋。)@"]
    assert payload["action"] == "opening action"
    assert payload["visual_facts"] == ["opening fact"]
    for key in ("subjects", "frame_subjects", "composition", "camera"):
        assert key not in payload


# ===== 第 35 刀：帧的「画面主体」听本帧提取，不听在场全集 =====
# 真机实锤（探针 `D:\pytest-tmp\i38`）：第 34 刀把 `frame_subjects` 一并剔除后，帧的画面
# 主体退回 `actors`（在场全集）⇒ 契约按「在场人数」成稿，与本帧内容自相矛盾：
#   · L2·单人锚点[63] 尾帧内容只有一人（微笑着），actors=[罗瑟琳,卢卡] ⇒ 契约要求「必须
#     包含 2girls」「单独描述第一/第二角色」⇒ 模型写对的单人稿被判死（5 条 error），
#     最后 patched 出 `primary adult character` 垃圾 tag；
#   · L3 尾帧内容是车上父母（1boy+1girl），actors 三人 ⇒ 契约要求 2girls ⇒ 好成稿（car
#     interior / driver seat）被判死。
# ⇒ 帧主体必须来自**本帧自己的时点提取**（与高潮点同构：高潮点的 subjects 也是模型声明的）。


def test_第35刀_帧主体由提取器报出的中性指代映射回本名():
    """提取器只能看到匿名后的指代（`the second adult character`），本地必须映射回本名
    ——否则 `_actor_visual_details` 的 facts 归属按键对不上，逐人描述退化成占位符。"""
    scene = {
        **_frame_scene("nsfw"),
        "actors": ["罗瑟琳", "卢卡"],
        "known": ["罗瑟琳", "卢卡", "塞蕾娜"],
    }
    built = profiles._build_frame_scene(
        scene, "卢卡低下头，什么也没说。",
        {"action": "looking down", "visual_facts": ["head lowered"],
         "subjects": ["the second adult character"]},
    )
    assert built["frame_subjects"] == ["卢卡"]
    assert profiles._contract_subject_names(built) == ["卢卡"]


def test_第35刀_单人帧不再被硬套多人契约():
    """这是本刀的病灶：内容一人、在场两人 ⇒ 旧口径 `len(scope)==2` 触发多人契约。
    本帧提取说一人 ⇒ scope 必须收敛到一人，契约不再触发。"""
    scene = {
        **_frame_scene("nsfw"),
        "actors": ["罗瑟琳", "卢卡"],
        "known": ["罗瑟琳", "卢卡", "塞蕾娜"],
    }
    built = profiles._build_frame_scene(
        scene, "塞蕾娜正微笑着。",
        {"action": "smiling", "visual_facts": ["soft smile"],
         "subjects": ["塞蕾娜"]},
    )
    assert len(profiles._contract_subject_names(built)) == 1


def test_第35刀_提取器没报主体时退回在场全集零回归():
    """无正向证据 ⇒ 不写 frame_subjects ⇒ `_contract_subject_names` 照旧退回 actors，
    逐字节等于第 34 刀行为（零回归前提）。"""
    scene = {
        **_frame_scene("nsfw"),
        "actors": ["罗瑟琳", "卢卡"],
        "known": ["罗瑟琳", "卢卡", "塞蕾娜"],
    }
    built = profiles._build_frame_scene(
        scene, "开场：她推门进屋。",
        {"action": "opening action", "visual_facts": ["opening fact"]},
    )
    assert "frame_subjects" not in built
    assert profiles._contract_subject_names(built) == ["罗瑟琳", "卢卡"]


def test_第35刀_提取器报的指代全部不可解析时不写主体():
    """提取器有时会吐中文/散文式主体（`画面中的两个人`）⇒ 一条都对不上 ⇒ 不写 ⇒ 退回
    actors。**宁缺勿猜**：不拿对不上的串当人名塞进契约。"""
    scene = {
        **_frame_scene("nsfw"),
        "actors": ["罗瑟琳", "卢卡"],
        "known": ["罗瑟琳", "卢卡", "塞蕾娜"],
    }
    built = profiles._build_frame_scene(
        scene, "开场：她推门进屋。",
        {"action": "opening action", "visual_facts": ["opening fact"],
         "subjects": ["画面中的两个人", ""]},
    )
    assert "frame_subjects" not in built


def test_第35刀_端到端_提取器主体落进帧场景():
    """端到端：`generate_frame_prompts` 必须把提取器报的主体带进**每帧各自的**场景。

    ⚠ 断言落在**模型入参**上：本地契约跑的是 `_scene_for_facts`（本名），发给模型的是
    `_scene_for_model`（`actors` 那几名会被匿名成指代）⇒ 首帧本该读作两个指代、
    尾帧的 `塞蕾娜` 不在 actors 里、保持本名。本名→指代的映射正确性由
    `test_第35刀_帧主体由提取器报出的中性指代映射回本名` 直接覆盖。"""
    scene = {
        **_frame_scene("nsfw"),
        "actors": ["罗瑟琳", "卢卡"],
        "known": ["罗瑟琳", "卢卡", "塞蕾娜"],
    }
    built_scenes: dict[str, dict] = {}

    def generate(system: str, user: str) -> str:
        if "首尾帧画面事实提取器" in system:
            return json.dumps({
                "first": {"action": "a", "visual_facts": ["af"],
                          "subjects": ["the primary adult character",
                                       "the second adult character"]},
                "last": {"action": "b", "visual_facts": ["bf"],
                         "subjects": ["塞蕾娜"]},
            })
        try:
            payload = json.loads(user)   # 修复轮会带「上次输出…」尾注 ⇒ 解析失败即跳过
        except ValueError:
            return _FRAME_OK
        built_scenes[payload["narrative"]] = payload
        return _FRAME_OK

    profiles.generate_frame_prompts(
        "anima_tags", scene, {"first": "开场甲。", "last": "收尾乙。"}, generate,
    )
    assert built_scenes["@(开场甲。)@"]["frame_subjects"] == [
        "The primary adult character", "The second adult character",
    ]
    assert built_scenes["@(收尾乙。)@"]["frame_subjects"] == ["塞蕾娜"]


def test_第35刀_诊断落每帧画面主体():
    """`diagnostics` 必须逐帧给出**画面主体**：模型侧逐格方差大，这是唯一确定性的
    A/B 观测量（探针 `scripts/probe_frame_prompts.py` 直接打印它）。"""
    scene = {
        **_frame_scene("nsfw"),
        "actors": ["罗瑟琳", "卢卡"],
        "known": ["罗瑟琳", "卢卡", "塞蕾娜"],
    }
    diag: dict = {}

    def generate(system: str, user: str) -> str:
        if "首尾帧画面事实提取器" in system:
            return json.dumps({
                "first": {"action": "a", "visual_facts": ["af"],
                          "subjects": ["the second adult character"]},
                "last": {"action": "b", "visual_facts": ["bf"], "subjects": []},
            })
        return _FRAME_OK

    profiles.generate_frame_prompts(
        "anima_tags", scene, {"first": "开场甲。", "last": "收尾乙。"}, generate, diag,
    )
    assert diag["first_subjects"] == ["卢卡"]      # 提取器报的第二人
    assert diag["last_subjects"] == ["罗瑟琳", "卢卡"]  # 没报 ⇒ 退回在场全集


def test_编译输出剥离think段():
    """渲染模型 CoT 混进产物必须剥离（2026-08-29 新仓库 trace：整段 think 提交 ComfyUI）。"""
    result = profiles.generate(
        "anima_tags", _frame_scene("nsfw"),
        lambda _system, _user: "<think> The user wants me to write a prompt. </think>\n" + _FRAME_OK,
    )
    assert result
    assert "<think>" not in result
    assert "The user wants" not in result


def test_帧提取解析容忍think与代码围栏():
    """提取输出带 think/围栏仍可解析——否则两次重试全废、帧编译失去提取事实。"""
    raw = (
        "<think> let me structure the scene. </think>\n```json\n"
        + json.dumps({
            "first": {"action": "rising from the floor", "visual_facts": ["chains slack"]},
        })
        + "\n```"
    )
    parsed = profiles._parse_frame_extract(raw)
    assert parsed is not None
    assert parsed["first"]["action"] == "rising from the floor"


def test_首尾帧提取输出带think仍提取成功():
    def generate(system: str, _user: str) -> str:
        if "首尾帧画面事实提取器" in system:
            return "<think> reasoning about the frame </think>\n" + json.dumps({
                "first": {"action": "rising", "visual_facts": ["chains slack"]},
                "last": {"action": "kneeling", "image_facts": []},
            })
        return _FRAME_OK

    diagnostics: dict = {}
    results = profiles.generate_frame_prompts(
        "anima_tags", _frame_scene("nsfw"),
        {"first": "她撑起身。", "last": "她跪下。"}, generate, diagnostics=diagnostics,
    )
    assert diagnostics["frame_extract_ok"] is True
    assert set(results) == {"first", "last"}


def test_anima重写后仅余焦点违例保留模型content而非词表通用动作():
    """A1（2026-09-04 事故回归）：repair 后只剩 primary_focus 中间契约违例时，LLM 的
    content 主体必须保留（真实高潮动作），不得整稿作废退 deterministic 词表
    （removing the visible object 通用动作事故）。"""
    content = (
        "1girl, black hair, full bust, narrow waist, flushed face, parted lips, "
        "glistening entrance, close-up, dramatic side light. "
        "The primary adult woman kneels on the stone with her spine arched, the visible "
        "intercourse rendered in close-up while the cavern pool recedes behind her."
    )
    # focus 复合且超长（NSFW 高潮典型写法）；content 本身合格 → 应保留 content
    long_focus = (
        "the flushed face and parted lips of the kneeling woman receiving the decisive "
        "thrust at the moment of climax, with her narrow waist arched and thighs trembling "
        "as the pool water laps around her knees"
    ) * 2
    outputs = iter([
        _anima_json(content, primary_focus=long_focus),  # 首版：content 好，focus 复合超长
        _anima_json(content, primary_focus=long_focus),  # repair 仍不改 focus
    ])
    calls = []

    def generate(_system, _user):
        calls.append(1)
        return next(outputs)

    diagnostics: dict = {}
    prompt = profiles.generate(
        "anima_tags", {**_scene("nsfw"), "wardrobe": ""}, generate, diagnostics,
    )

    assert len(calls) == 2
    assert diagnostics["strategy"] == "kept_content"
    assert "glistening entrance" in prompt             # 模型 content 保住
    assert "cavern pool recedes" in prompt
    assert "In this instant, the concrete action is" not in prompt  # 非词表句式
    assert "removing the visible object" not in prompt
    assert any("primary_focus" in item for item in diagnostics.get("repair_errors") or [])


def test_anima复合焦点描述不再按160字判死触发重写():
    """A2（2026-09-04）：primary_focus 复合描述超旧判据 160 字不再触发 repair——
    中间思考字段宽容化，content 合格时首轮直接通过（省一次画像 LLM 调用）。"""
    content = (
        "1girl, crimson eye, black hair, parted lips, close-up, dramatic side light, "
        "shallow depth of field. The single close-up keeps her flushed expression as the "
        "visual anchor while everything else dissolves into soft shadow."
    )
    medium_focus = (
        "her flushed expression at the decisive instant as the single readable center, "
        "with narrowed eyes and parted lips catching the side light while the hairline "
        "and collarbone fall out of focus to preserve one composition"
    )
    assert 160 < len(medium_focus) < 300  # 超过旧判据但未达新失控上限
    calls = []

    def generate(_system, _user):
        calls.append(1)
        return _anima_json(content, primary_focus=medium_focus)

    diagnostics: dict = {}
    prompt = profiles.generate(
        "anima_tags", {**_scene(), "wardrobe": ""}, generate, diagnostics,
    )

    assert len(calls) == 1                # 不再触发 repair
    assert diagnostics["strategy"] == "direct"
    assert "flushed expression" in prompt


def test_anima重写后content仍不合格继续词表兜底():
    """A1 兜底不失效：content 本身不合格（tags 不足/无英文文段）时仍走 deterministic
    词表，不把烂 content 当宝放行。"""
    bad_content = "1girl, close-up"  # tags<6、无英文文段
    outputs = iter([
        _anima_json(bad_content, primary_focus="a single focus phrase kept short"),
        _anima_json(bad_content, primary_focus="a single focus phrase kept short"),
        # 第 59 刀：仅余格式错时定向重试一次（第三调）——仍不合格 ⇒ 照旧词表兜底
        _anima_json(bad_content, primary_focus="a single focus phrase kept short"),
    ])

    def generate(_system, _user):
        return next(outputs)

    diagnostics: dict = {}
    prompt = profiles.generate(
        "anima_tags", {**_scene(), "wardrobe": ""}, generate, diagnostics,
    )

    assert diagnostics["strategy"] == "fallback"
    assert len(prompt.splitlines()) == 2
    assert prompt.strip()


def test_诊断字段区分上游空返回与模型拒答():
    """插桩回归（2026-09-18）：generate 必须把「原始返回长度 / 剥离后是否为空 /
    是否命中拒答句式」写进 diagnostics，供 trace 判定 NSFW 拦截发生在哪一层。

    - 上游返回空串 → raw_chars 0、empty True、refusal False（静默拦空）；
    - 模型返回拒答句 → raw_chars >0、empty True、refusal True（明确拒答，清洗剥空）。
    """
    empty_diagnostics: dict = {}
    profiles.generate(
        "krea2", {**_scene(), "wardrobe": ""}, lambda _s, _u: "", empty_diagnostics,
    )
    assert empty_diagnostics["first_raw_chars"] == 0
    assert empty_diagnostics["first_empty"] is True
    assert empty_diagnostics["first_refusal"] is False

    refusal_diagnostics: dict = {}
    profiles.generate(
        "krea2", {**_scene(), "wardrobe": ""},
        lambda _s, _u: "抱歉，我无法协助完成这个请求。", refusal_diagnostics,
    )
    assert refusal_diagnostics["first_raw_chars"] > 0
    assert refusal_diagnostics["first_empty"] is True
    assert refusal_diagnostics["first_refusal"] is True


def test_动作提取逐段判定不因中文叙事丢弃英文草稿动作():
    """贴合剧情回归（2026-09-18）：scene 的 narrative 是中文正文，draft_prompt 是英文
    动作底座（同轮 <illustration> 或 build_fallback_content_tags 产出）。旧实现用整段
    source 判 isascii，中文叙事一在场就把 _ANIMA_ACTION_RE 分支整体跳过——同一条英文
    动作事实在「无叙事」时被采纳、「有中文叙事」时被丢弃；连带 PromptFieldLedger 的
    action 塌成 required=False，动作字段退出验收（模型写不写动作都不判错）。
    修法：按字段分别判定，英文动作底座逐段提取。
    """
    en_actions = "kneeling, reaching out, packing a medicine bottle"
    mixed = profiles._scene_action_tags({
        "narrative": "她蹲下身子，把药瓶塞进包袱里。",
        "draft_prompt": en_actions,
    })
    assert "kneeling" in mixed
    assert "reaching" in mixed
    # 「无叙事」时的结果是不变量基准：同一份英文底座两处必须一致
    assert mixed == profiles._scene_action_tags({"narrative": "", "draft_prompt": en_actions})


def test_动作提取保持中文词表命中且不误伤纯中文场景():
    """护航：修 ASCII 判定不得改变纯中文路径行为。"""
    assert profiles._scene_action_tags({"narrative": "她伸手拂过他的脸颊。"}) == ["reaching out"]
    assert profiles._scene_action_tags({"narrative": "她蹲下身子，把药瓶塞进包袱里。"}) == []


# ---------------------------------------------------------------------------
# 多人契约按「画面主体数」判（2026-09-19 优化项③）
#
# 用户口径：一律按**画面主体数**判，不按角色表人数、也不按在场人数。
# 契约原先只看 `scene["actors"]`，而 actors 由 `_resolve_illustration_request_actors`
# 从**取材窗口**推出 ⇒ 窗口里被提及的任何人都会算成画面在场 ⇒ 单人定格帧被误判成多人帧，
# 被契约判死（多烧一次 repair 或整稿退词表兜底）。
# 正解：契约看「本帧主体名集合」——优先同轮计划 `subjects`，其次判据档给出的
# `frame_subjects`；**两者都缺 ⇒ 视为无正向证据，保持旧行为（退回 actors）**，这是零回归前提。
# ---------------------------------------------------------------------------

_单人两行文案 = (
    "masterpiece, best quality, 1girl, solo, aqua eyes, silver hair, white robe, "
    "standing, soft daylight, shallow depth\n"
    "The adult woman stands in the corridor with silver hair and aqua eyes, calm expression."
)


def _契约场景(*, actors, frame_subjects=None, subjects=None):
    scene = {"narrative": "她站在走廊里。", "actors": list(actors), "rating": "nsfw"}
    if frame_subjects is not None:
        scene["frame_subjects"] = list(frame_subjects)
    if subjects is not None:
        scene["subjects"] = list(subjects)
    return scene


def _契约错误(prompt, scene):
    """只取多人契约那几条错误，避免被同场景其它校验（动作/长度）干扰。"""
    return [
        error for error in profiles._errors("anima_tags", prompt, scene)
        if "第一角色" in error or "第二角色" in error or "2girls" in error
    ]


def test_本帧主体只一人时多人契约不得按在场角色表触发():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲"])
    assert _契约错误(_单人两行文案, scene) == []


def test_无本帧主体信号时多人契约仍按在场角色表触发():
    """零回归：没有正向证据就必须保持旧行为。"""
    scene = _契约场景(actors=["甲", "乙"])
    assert _契约错误(_单人两行文案, scene)


def test_本帧主体为空表时视为无信号():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=[])
    assert _契约错误(_单人两行文案, scene)


def test_本帧主体两人时多人契约照常触发():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    assert _契约错误(_单人两行文案, scene)


def test_同轮计划主体优先于本帧主体():
    scene = _契约场景(
        actors=["甲", "乙"], frame_subjects=["甲"],
        subjects=[{"name": "甲"}, {"name": "乙"}],
    )
    assert _契约错误(_单人两行文案, scene)


# ---------------------------------------------------------------------------
# 多人契约「句式放宽」：语义分述（左右 / 序数 / 一个另一个…）也满足契约
# （2026-09-19 优化项⑨）
#
# 真源：`docs/illustration-prompt-delivery-2026-09-19.md` §2.19。
# 旧口径只认模板字样 `primary/second adult character|woman`；真机 L3·natural 成稿用
# 「the woman on the left / the woman on the right」完整分述了两人，仍被判红 2 条
# ⇒ 契约验收的是**措辞**而不是**分述**。
# 新口径：只要命中一对**互斥指称**（左右 / 第一第二 / 一个另一个 / 前后…）且各自
# **绑定角色名词**，即视为已单独描述每个画面主体。只放宽句式，不放松人数与绑定。
# ---------------------------------------------------------------------------


def _分述契约错误(prompt, scene):
    """只取「第一/第二角色」两条，与 `2girls`（Anima 硬标签要求）分开看。"""
    return [
        error for error in profiles._multi_actor_contract_errors(
            "natural_language", prompt, scene,
        )
        if "角色" in error
    ]


def test_左右分述满足多人契约():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = (
        "Two women kneel side by side while a man watches them. "
        "The woman on the left has long black hair; "
        "the woman on the right wears a loose ponytail."
    )

    assert _分述契约错误(prompt, scene) == []


def test_序数分述满足多人契约():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "The first woman kneels on the bed while the second woman looks back at her."

    assert _分述契约错误(prompt, scene) == []


def test_一个另一个分述满足多人契约():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "One woman holds the railing while the other woman reaches toward her."

    assert _分述契约错误(prompt, scene) == []


def test_只出现单侧方位不算分述():
    """保护侧：只写「左边」没有「右边」⇒ 没有单独描述两个主体，契约照旧判红。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "The woman on the left lowers her gaze."

    assert _分述契约错误(prompt, scene)


def test_方位词未绑定角色名词不算分述():
    """保护侧：场景方位（台灯在左、门在右）不是角色分述。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = (
        "A warm lamp sits on the left of the room, a wooden door on the right, "
        "and two figures stand together in the middle."
    )

    assert _分述契约错误(prompt, scene)


def test_方位构图词不得被当成角色分述():
    """保护侧：`first-person perspective` / `light from the left` 这类构图词不是角色指称。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = (
        "first-person perspective, soft key light from the left, shallow depth; "
        "the woman stands in the corridor while a man watches her."
    )

    assert _分述契约错误(prompt, scene)


def test_原模板句式不受句式放宽影响():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "The primary adult character kneels; the second adult character looks back."

    assert _分述契约错误(prompt, scene) == []


def test_单人帧的方位描述不触发多人契约():
    """人数口径不变：画面主体只一人时，任何分述句式都不该把契约打开。"""
    scene = _契约场景(actors=["甲"], frame_subjects=["甲"])
    prompt = "The woman on the left raises her hand; the man on the right watches."

    assert _分述契约错误(prompt, scene) == []


def test_第45刀_2girls不再是硬要求():
    """第 45 刀（2026-09-22 用户定案）：**删掉「画面主体 ≥2 ⇒ 必须含 2girls」下限**。

    用户口径原话「性别的判断是根据剧情来的」⇒ 人数与性别由剧情实际决定，不得用机械
    规则反推性别。真机事故（slot -47）：第一人称单女帧被这条下限逼出 `2girls` ⇒ 多画
    一个女人。这里锁两件事：
      · 分述句式放宽（位置词对命中）⇒ 无「第一/第二角色」分述错误；
      · 整稿**一个 girls 计数词都没有**也不再判红。
    """
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "The woman on the left smiles; the woman on the right looks away."

    errors = profiles._multi_actor_contract_errors("anima_tags", prompt, scene)

    assert [error for error in errors if "角色" in error] == []
    assert errors == []


def test_本帧主体只一人时与角色表人数无关():
    scene = _契约场景(actors=["甲", "乙", "丙"], frame_subjects=["丙"])
    assert _契约错误(_单人两行文案, scene) == []


# ---------------------------------------------------------------------------
# 第 44 刀（2026-09-22 用户定案）：多人契约的「分述」判据再放一路
# **外貌／衣着区分式指称**（此前只认位置／序数词）。
#
# 真机 B2：42 刀·D 明确要求模型用「可辨识身份（发色／发型／瞳色／体型）」区分两名主体，
# 模型照做后写成 `The blonde woman in the hollowed-out white wedding dress …` /
# `the silver-haired woman in the black bunny suit …` —— 两个主体确实被分开指称，
# 却因**一个位置词都没有**被判红 2 条（2/2 复现）⇒ 白烧一次 repair。
#
# ⚠ 三条边界（用户当日明令）：① 仍只判词面、**不引词表**；
#   ② **不放松人数**（画面主体 <2 时整段不跑；人多不多全按 `_contract_subject_names`）；
#   ③ **不碰「剧情 > 表格 > 条目」的角色形象获取逻辑**（本判据只读 prompt，不反推外貌）。
# ---------------------------------------------------------------------------


def test_第44刀_真机B2成稿两类错误一起消失():
    """真机 B2 的原始写法：外貌锚分述 + 已写对 `2girls` ⇒ 契约整体无错（不再白烧 repair）。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = (
        "2girls, indoor, soft light\n"
        "The blonde woman in the hollowed-out white wedding dress kneels on the floor, "
        "while the silver-haired woman in the black bunny suit looks back at her."
    )

    assert profiles._multi_actor_contract_errors("anima_tags", prompt, scene) == []


def test_第44刀_前置定语外貌锚算分述():
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "The blonde woman kneels while the silver-haired woman looks back at her."

    assert _分述契约错误(prompt, scene) == []


def test_第44刀_后置衣着短语算分述():
    """衣着锚走「角色名词 + 介词短语」：`wearing the white wedding dress` vs `wearing the black bunny suit`。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = (
        "The woman wearing the white wedding dress kneels; "
        "the woman wearing the black bunny suit looks back at her."
    )

    assert _分述契约错误(prompt, scene) == []


def test_第44刀_只有一个外貌定语仍判红_不放松():
    """保护侧：只给一个人定语 ⇒ 仍未分述，契约照旧判红两条。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "The blonde woman kneels while a man watches her."

    assert _分述契约错误(prompt, scene)


def test_第44刀_同一主体重复同一定语不算分述():
    """保护侧：同一个外貌定语出现两次 ⇒ 只有一个指称，不是分述。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "The blonde woman kneels; the blonde woman looks up at the ceiling."

    assert _分述契约错误(prompt, scene)


def test_第44刀_地点后置短语不当成外貌指称():
    """保护侧：`in the room` / `in the corridor` 是地点短语（只有一个实词）⇒ 不算角色分述。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = (
        "The woman in the corridor lowers her gaze, "
        "while the man in the room turns away."
    )

    assert _分述契约错误(prompt, scene)


def test_第44刀_单人帧不受影响():
    """人数口径不变：画面主体只一人时任何外貌锚都不打开多人契约。"""
    scene = _契约场景(actors=["甲"], frame_subjects=["甲"])
    prompt = "The blonde woman in the white wedding dress kneels."

    assert _分述契约错误(prompt, scene) == []


def test_第44刀_外貌锚判据不读场景事实_形象来源仍由三源融合决定():
    """用户 2026-09-22 明令：可放宽句式，但不得毁坏「剧情 > 表格 > 条目」的形象获取逻辑。

    本判据只吃 `prompt` 字符串 ⇒ 同一 prompt 在不同场景（角色形象来源不同）下必须落同一结论；
    角色外貌仍一律由 `scene_illustration` 的三源融合给出，**不从这里反推**。
    """
    prompt = (
        "The blonde woman in the white wedding dress kneels; "
        "the silver-haired woman in the black bunny suit looks back at her."
    )
    plain = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    with_appearance = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    with_appearance["appearance"] = {"甲": "剧情：银发被汗水打湿", "乙": "表格：黑色兔女郎装"}

    assert _分述契约错误(prompt, plain) == []
    assert _分述契约错误(prompt, with_appearance) == []
    assert profiles._appearance_designations(prompt) == {"blonde", "silver-haired"}


# ---------------------------------------------------------------------------
# 兜底模板按「画面主体数」判（2026-09-19 优化项⑥）
#
# 优化项③ 把**契约**改成按画面主体数判，但**兜底模板**仍只看 `actors` ⇒
# 出现自相矛盾的双口径：契约放行单人定格成稿，兜底却硬写
# `two adult women` / `2girls, two-shot` / `The two adult characters`。
# 正解：兜底复用同一条收口 `_contract_subject_names`；
# **无正向证据时逐字节等于旧的 actors 口径**（零回归前提）。
# ---------------------------------------------------------------------------


def _兜底场景(*, actors, frame_subjects=None, subjects=None):
    """两个角色都必须有可拆的外貌/动作来源。

    否则 `_multi_actor_sentences` 本就为空（它只在 actors ≥ 2 且有内容时才产出句子），
    测不出「该不该走多人模板」这件事本身。
    """
    scene = {
        "narrative": "甲按住乙的手腕，把她拉近，两人贴在一起。",
        "appearance": "甲: long black hair, red eyes\n乙: short silver hair, blue eyes",
        "draft_prompt": "wrist held, pulling closer, rain-soaked railing, side light, medium shot",
        "locale": "雨夜回廊",
        "actors": list(actors),
        "rating": "nsfw",
        "character_lora": True,
    }
    if frame_subjects is not None:
        scene["frame_subjects"] = list(frame_subjects)
    if subjects is not None:
        scene["subjects"] = list(subjects)
    return scene


_多人措辞 = ("two adult women", "two women", "2girls", "two adult characters", "two-character")


@pytest.mark.parametrize(
    "profile", ["krea2", "anima_tags", "natural_language", "niji_sections"],
)
def test_本帧主体只一人时兜底模板不得写多人措辞(profile):
    scene = _兜底场景(actors=["甲", "乙"], frame_subjects=["甲"])

    prompt = profiles.deterministic_fallback(profile, scene).lower()

    for wording in _多人措辞:
        assert wording not in prompt


@pytest.mark.parametrize(
    "profile", ["krea2", "anima_tags", "natural_language", "niji_sections"],
)
def test_无本帧主体信号时兜底模板与旧actors口径逐字节一致(profile):
    """零回归：没有正向证据时，兜底多人分支必须与 `_multi_actor_sentences` 完全相同。"""
    scene = _兜底场景(actors=["甲", "乙"])

    assert (
        profiles._fallback_multi_actor_sentences(scene)
        == profiles._multi_actor_sentences(scene)
    )
    assert profiles._fallback_multi_actor_sentences(scene), "无信号时不得把多人分支关掉"


def test_空本帧主体表视为无信号_兜底照旧走多人分支():
    scene = _兜底场景(actors=["甲", "乙"], frame_subjects=[])

    assert (
        profiles._fallback_multi_actor_sentences(scene)
        == profiles._multi_actor_sentences(scene)
    )


def test_本帧主体两人时兜底照旧走多人分支():
    """受保护用例：真实两人帧（判据也说两人）不得被这条门槛误伤。"""
    scene = _兜底场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])

    assert (
        profiles._fallback_multi_actor_sentences(scene)
        == profiles._multi_actor_sentences(scene)
    )


def test_同轮计划主体只一人时兜底也按一人成稿():
    """与契约同优先级：同轮计划 `subjects` 是身份真源，压过 `frame_subjects`。"""
    scene = _兜底场景(
        actors=["甲", "乙"], frame_subjects=["甲", "乙"],
        subjects=[{"name": "甲", "description": "adult woman with long black hair"}],
    )

    assert profiles._fallback_multi_actor_sentences(scene) == []


def test_契约与兜底共用同一条画面主体数口径():
    """优化项③ 暴露的双口径残余：契约按主体数放行，兜底必须跟着放行。"""
    scene = _兜底场景(actors=["甲", "乙"], frame_subjects=["甲"])

    assert profiles._contract_subject_names(scene) == ["甲"]
    prompt = profiles.deterministic_fallback("anima_tags", scene)
    assert "2girls" not in prompt.lower()
    assert profiles._multi_actor_contract_errors("anima_tags", prompt, scene) == []


def test_anima兜底描述主语也按画面主体数():
    solo = _兜底场景(actors=["甲", "乙"], frame_subjects=["甲"])
    duo = _兜底场景(actors=["甲", "乙"])

    solo_description = profiles._anima_content_description(solo, ["adult woman"])
    assert "The primary adult woman" in solo_description
    assert "two adult characters" not in solo_description.lower()

    assert "The two adult characters" in profiles._anima_content_description(
        duo, ["adult woman"],
    )


# ---------------------------------------------------------------------------
# 第 24 刀：兜底必须**咬住剧情里的具体动作**，多人帧必须**逐人位置 + 各自动作**
#
# 用户实锤（2026-09-20）：之前 L3 的 `anima_tags` / `natural_language` 走兜底，成稿里
# **没有**剧情中「两名女主角翘起屁股、掰开臀瓣」的动作，也没有「镜头左侧那位 / 右侧那位」
# 的逐人分述。用户口径（原话）：「就算她们的动作都一样，你也要说这名角色在镜头左侧翘起
# 臀部掰开屁股，另一名角色在镜头右侧翘起臀部掰开屁股」。
#
# 零 LLM 探针（`_tmp/item23/fallback_l3.py`）量到的两层根因：
#   ① `_actor_visual_details` 对三名角色**全部**返回 facts=[] actions=[] ⇒ 逐人句退化成
#      `is present in frame`（只有位置、没有动作）；
#   ② 场景级动作表咬不住「掰开臀肉 / 晃动屁股」这类体位动作 ⇒ 兜底只剩
#      `looking back, looking at, withdrawing the fingers`。
# 窗口原文里其实**有**事实：「她把双手贴到臀肉上，小心翼翼地掰开屁股。」（明澜·代词句）
#                        「清夏也掰开臀肉，连滴答淌水的小穴和后庭都露了出来。」（清夏·具名句）
# ---------------------------------------------------------------------------

# 取材窗口里真实存在的那几句（`_tmp/item23/window_l3.txt`）
_L3_代词句窗口 = "\n\n".join([
    "先把手伸向屁股的是明澜。",
    "她把双手贴到臀肉上，小心翼翼地掰开屁股。",
    "接着，旁边一直踌躇的清夏也鼓起勇气，把手伸向身后。",
    "清夏也掰开臀肉，连滴答淌水的小穴和后庭都露了出来。",
])

_L3_叙事者句窗口 = "\n\n".join([
    "先把手伸向屁股的是明澜。",
    "她把双手贴到臀肉上，小心翼翼地掰开屁股。",
    "我悄悄抽出了正在抚弄阴阜的手指。",
    "清夏也掰开臀肉，连滴答淌水的小穴和后庭都露了出来。",
])


def _多人动作场景(narrative: str, actors: list[str], *, frame_subjects=None) -> dict:
    """只给叙事、不给外貌/草稿：把「事实必须来自正文出处」这条前提钉死。"""
    scene = {
        "narrative": narrative,
        "appearance": "",
        "draft_prompt": "",
        "locale": "",
        "actors": list(actors),
        "rating": "nsfw",
    }
    if frame_subjects is not None:
        scene["frame_subjects"] = list(frame_subjects)
    return scene


def test_兜底动作表咬住掰开臀肉与晃动屁股():
    """① 修：`_SCENE_ACTION_RULES` 必须覆盖本作高频体位动作（窗口原文有出处才触发）。

    第 31 刀（用户实锤）：「把双手贴在臀肉上掰开屁股」原本**一条源句同时命中两条规则**
    ⇒ 首行出现 `spreading her own buttocks apart` + `both palms pressed against her own
    buttocks` 两条**语义重叠**的串（用户原话：「说的词多还不够详细」）。定案（用户选定
    「合并成一条」）：本支改写为 `both hands spreading her buttocks apart`，原「双掌贴臀」
    支**删除** ⇒ 同一动作永不出两条。反向锁同时钉住新旧两串。
    """
    scene = _多人动作场景(
        "\n\n".join([
            "她把双手贴到臀肉上，小心翼翼地掰开屁股。",
            "清夏也掰开臀肉，连滴答淌水的小穴和后庭都露了出来。",
            "两侧同时献上小穴和后庭，争着要他插进来，屁股轻轻晃着。",
        ]),
        ["明澜", "清夏"],
    )

    tags = profiles._scene_action_tags(scene)

    assert "both hands spreading her buttocks apart" in tags
    assert "swaying her hips" in tags
    assert "exposing her pussy and anus" in tags
    assert "both palms pressed against her own buttocks" not in tags  # 第 31 刀：该支已删


def test_兜底动作表不凭空触发():
    """零编造：正文没写这些动作时，一条都不许出现。"""
    scene = _多人动作场景("她安静地站在窗边，看着外面下雨。", ["明澜", "清夏"])

    tags = profiles._scene_action_tags(scene)

    assert "both hands spreading her buttocks apart" not in tags
    assert "swaying her hips" not in tags


def test_多人分述按就近代词归属各自动作():
    """② 修：具名句与**就近前指代词句**都要落到本人名下（左右各自带自己的动作）。"""
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏"])

    details = {name: (facts, actions) for name, facts, actions in profiles._actor_visual_details(scene)}
    sentences = profiles._multi_actor_sentences(scene)

    assert "both hands spreading her buttocks apart" in details["明澜"][1], "代词句「她…掰开屁股」应归明澜"
    assert "both hands spreading her buttocks apart" in details["清夏"][1], "具名句「清夏也掰开臀肉」应归清夏"
    assert sentences[0].startswith("The primary adult character on the left side of the frame")
    assert sentences[1].startswith("The second adult character on the right side of the frame")
    for sentence in sentences:
        assert "both hands spreading her buttocks apart" in sentence
        assert "is present in frame" not in sentence


def test_多人分述不得把叙事者动作广播给角色():
    """⚠ 关键防线（第 21 刀「跨句串味」同族）：含有「我」的叙事者句**不得**归给任何角色。"""
    scene = _多人动作场景(_L3_叙事者句窗口, ["明澜", "清夏"])

    sentences = " ".join(profiles._multi_actor_sentences(scene))

    assert "withdrawing the fingers" not in sentences
    assert "both hands spreading her buttocks apart" in sentences


def test_多数主体无独立证据时用集体句动作补齐():
    """③ 修：全员都取不到独立证据时，用**集体句**（两侧/两人/双方…）的动作逐人补齐。

    这正是用户口径的机械化：动作一样，也要在各自位置各写一遍。
    """
    scene = _多人动作场景(
        "两侧同时献上小穴和后庭，争着要他插进来，屁股轻轻晃着。", ["甲", "乙"],
    )

    sentences = profiles._multi_actor_sentences(scene)

    assert len(sentences) == 2
    assert all("swaying her hips" in sentence for sentence in sentences)
    assert all("is present in frame" not in sentence for sentence in sentences)
    assert sentences[0] != sentences[1]  # 位置锚必须不同


def test_少数主体缺证据时不广播集体动作():
    """⚠ 反向锁：一位缺证据 ≠ 把集体动作塞给他/她（避免把两人的动作误配给第三人）。"""
    scene = _多人动作场景(
        "\n\n".join([_L3_代词句窗口, "泰宇老师坐在两人中间看着她们。"]),
        ["明澜", "清夏", "泰宇老师"],
    )

    sentences = profiles._multi_actor_sentences(scene)

    assert "both hands spreading her buttocks apart" in sentences[0]
    assert "both hands spreading her buttocks apart" in sentences[1]
    assert "both hands spreading her buttocks apart" not in sentences[2]


def test_三人帧位置锚互不相同():
    """三人帧不得出现两人共用同一位置锚（探针实锤：第 3 人曾与第 2 人同为右侧）。"""
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏", "泰宇老师"])
    scene["appearance"] = "泰宇老师: short black hair"

    sentences = profiles._multi_actor_sentences(scene)
    positions = [profiles._MULTI_ACTOR_POSITIONS[
        index if index < len(profiles._MULTI_ACTOR_POSITIONS) else -1
    ] for index in range(len(sentences))]

    assert len(set(positions)) == len(positions)


def test_三人帧兜底模板不得写两人措辞():
    """三人帧仍写 `two adult women` / `two-character` 是双口径残留（真机 L3 三主体）。"""
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏", "泰宇老师"])

    for profile in ("anima_tags", "natural_language", "niji_sections", "krea2"):
        lowered = profiles.deterministic_fallback(profile, scene).lower()
        for wording in ("two adult women", "two women", "two adult characters", "two-character"):
            assert wording not in lowered, f"{profile} 仍写两人措辞：{wording}"
        # ⚠ **不得把 `2girls` 自动升格成 `3girls`**：多人契约的硬要求就是 `2girls`
        # （用户 2026-09-20 定案「只需 2girls、不要求补 1boy」），且兜底层拿不到角色性别
        # ——真机三人帧是「2 女 + 1 男」。
        assert "3girls" not in lowered, f"{profile} 不得把硬标签升格成 3girls"


def test_两人帧兜底措辞逐字节不变():
    """零回归（第 46 刀修订口径）：**全女两人帧**的措辞与旧实现逐字节一致。

    第 46 刀起 `2girls` 由 `scene["subject_genders"]` 按实际性别组成推得、不再是硬编码
    ⇒ 拿不到性别时**不写具体性别族**（用户定案「不写」），故此处显式给全女性别再比字节。
    """
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏"])
    scene["subject_genders"] = {"明澜": "女", "清夏": "女"}

    assert "places two adult women in clearly separated positions" in (
        profiles.deterministic_fallback("natural_language", scene)
    )
    assert "2girls, two-shot" in profiles.deterministic_fallback("anima_tags", scene)


def test_第46刀_兜底人数词按实际性别组成写():
    """第 46 刀（2026-09-22 用户定案）：人数词**按画面主体的实际性别组成**写，不锁死 girls。

    用户原话：「第三人称时按剧情的画面人物判断，男主主人公＋2 女主角就是 `1boy, 2girls`……
    **根据剧情判断在场的内容，不是锁死女角色**」＋「男主＋1 女兜底写 `2girls` 很明显有问题，
    正常应该是 `1boy, 1girl`」。
    """
    window = _L3_代词句窗口

    def _head(actors: list[str], genders: dict[str, str]) -> str:
        scene = _多人动作场景(window, actors)
        scene["subject_genders"] = genders
        return profiles.deterministic_fallback("anima_tags", scene).splitlines()[0]

    # 男主人公 ＋ 2 女主角（第三人称：主人公入画）⇒ `1boy, 2girls`
    duo = _head(["洛渊", "明澜", "清夏"], {"洛渊": "男", "明澜": "女", "清夏": "女"})
    assert "1boy" in duo.split(", ")
    assert "2girls" in duo.split(", ")

    # 女主人公 ＋ 2 男主角 ⇒ `1girl, 2boys`（旧实现恒写 `2girls`／`3girls`）
    male_duo = _head(["明澜", "泰宇老师", "旁观的男子"], {
        "明澜": "女", "泰宇老师": "男", "旁观的男子": "男",
    })
    assert "1girl" in male_duo.split(", ")
    assert "2boys" in male_duo.split(", ")
    assert not any(tag.endswith("girls") for tag in male_duo.split(", "))

    # 男主人公 ＋ 1 女 ⇒ `1boy, 1girl`（用户点名的正例）
    pair = _head(["洛渊", "明澜"], {"洛渊": "男", "明澜": "女"})
    assert "1boy" in pair.split(", ")
    assert "1girl" in pair.split(", ")

    # ⚠ 性别解析不全 ⇒ **不写具体性别族**（用户定案「不写」），只留中性数词
    partial = _head(["洛渊", "明澜"], {"洛渊": "男"})
    assert "1boy" not in partial.split(", ")
    assert "girls" not in partial
    assert "two-shot" in partial

    # ⚠ 完全没有性别映射 ⇒ 同上（老调用方 / 兜底拿不到表）
    plain = profiles.deterministic_fallback(
        "anima_tags", _多人动作场景(window, ["明澜", "清夏"]),
    ).splitlines()[0]
    assert "2girls" not in plain
    assert "two-shot" in plain


def test_第46刀_第一人称剔掉主人公后按剩余主体性别写():
    """第一人称 ⇒ 叙事者（主人公）不入画 ⇒ 只按**剩下的人**算性别组成。

    用户原话：「如果是第一人称就变成了 `2girls`」「女主人公+2男主角……如果是第一人称
    就变成了 `2boys`」。
    """
    scene = _多人动作场景(_L3_代词句窗口, ["洛渊", "明澜", "清夏"])
    scene.update({"viewpoint": "first_person", "narrator": "洛渊"})
    scene["subject_genders"] = {"洛渊": "男", "明澜": "女", "清夏": "女"}
    head = profiles.deterministic_fallback("anima_tags", scene).splitlines()[0]

    assert "2girls" in head.split(", ")
    assert "1boy" not in head.split(", ")


# ---------------------------------------------------------------------------
# 第 26 刀：环境句要落**地点事实**，不是永远写「分层背景」
#
# 用户原话（2026-09-20 22:28）：「natural_language 根本没有获取背景，只说明了是分层环境……
# 要么文段剧情能提供地点获取环境，要么没获取就按照默认的状态表来」。
# 口径：地点来源优先级＝本轮正文/状态 > 数据表的上一轮旧值；两处都没有 → 才落回分层背景。
# ---------------------------------------------------------------------------

def test_多人兜底环境句采用地点事实():
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏"])
    scene["locale"] = "寝殿"

    natural = profiles.deterministic_fallback("natural_language", scene)
    krea = profiles.deterministic_fallback("krea2", scene)

    assert "a layered bedchamber environment" in natural
    assert "layered environmental background" not in natural
    assert "a layered bedchamber environment" in krea
    assert "against a layered background." not in krea


def test_多人兜底环境句_无地点时逐字节落回旧措辞():
    """零回归：没有地点事实时，句面必须与改动前逐字节一致（受保护）。"""
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏"])
    assert scene["locale"] == ""

    assert "against a layered environmental background. " in (
        profiles.deterministic_fallback("natural_language", scene)
    )
    assert "against a layered background." in profiles.deterministic_fallback("krea2", scene)


def test_环境短语_映射不到的地名与超长串不硬塞():
    """映射不到的中文地名 / 超长串 ⇒ 退回默认短语（硬塞会读成病句）。"""
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏"])

    scene["locale"] = "某个从未见过的地名甲"
    assert "layered environmental background" in profiles.deterministic_fallback("natural_language", scene)

    scene["locale"] = "x" * 60
    assert "layered environmental background" in profiles.deterministic_fallback("natural_language", scene)


# ---------------------------------------------------------------------------
# 第 25 刀：主角（第一人称）**也有动作**，要判不要一律丢
#
# 用户原话（2026-09-20 19:5x）：「并不是主人公不吃体位词，而是要判断主角有没有所谓的动作，
# 如紧捏 xxx 角色的臀部，然后你就可以说『（一只手）放在哪个角色的臀部上』；如果没有，
# 那也不需要强调第一或第三人称」。
#
# 第 24 刀把「含第一人称的句子」整类跳过 ⇒ 主角的动作**一条都不进画面**。本刀的判定是：
#   · 句里**点了名**的角色 ⇒ 该角色拿到「主角的手放在她身上」这条可见事实（`has …` 措辞）；
#   · 句里**没点名** ⇒ 答不出「哪个角色」⇒ 不归属、不编造（宁缺勿猜）；
#   · 「**她**把双手贴到自己臀肉上」这类**非第一人称**的自摸不产接触 tag（自己的手≠主角的手）。
# ---------------------------------------------------------------------------


def test_主角对某角色的接触动作归到被触角色名下():
    scene = _多人动作场景("我紧捏着明澜的臀部。", ["明澜", "清夏"])

    details = {name: (facts, actions) for name, facts, actions in profiles._actor_visual_details(scene)}
    sentences = profiles._multi_actor_sentences(scene)

    assert "a hand resting on her buttocks" in details["明澜"][1], "被点名的明澜应拿到主角的手"
    assert "a hand resting on her buttocks" not in details["清夏"][1], "没被点名的清夏不得被分到"
    assert "has a hand resting on her buttocks" in sentences[0]
    assert "a hand resting on her buttocks" not in sentences[1]


def test_主角接触动作无点名对象时不归属也不编造():
    """⚠ 反向锁：只有部位、没有角色 ⇒ 答不出「哪个角色」就不写。"""
    scene = _多人动作场景("我悄悄抽出了正在抚弄阴阜的手指。", ["明澜", "清夏"])

    sentences = " ".join(profiles._multi_actor_sentences(scene))

    assert "a hand touching her crotch" not in sentences
    assert "a hand resting on her buttocks" not in sentences


def test_非第一人称的自摸不算主角接触():
    """「她把双手贴到自己的臀肉上」＝她自己的手，不是主角的手 ⇒ 不得产出接触事实。"""
    scene = _多人动作场景("明澜把双手贴到臀肉上，小心翼翼地掰开屁股。", ["明澜", "清夏"])

    details = {name: (facts, actions) for name, facts, actions in profiles._actor_visual_details(scene)}

    assert "a hand resting on her buttocks" not in details["明澜"][1]
    # 但**她自己**的可见动作必须还在（第 24 刀口径不受影响；第 31 刀把该串合并为
    # `both hands spreading her buttocks apart`）
    assert "both hands spreading her buttocks apart" in details["明澜"][1]


def test_主角接触动作不依赖人称信号():
    """用户口径：「如果没有（主角动作），那也不需要强调第一或第三人称」⇒ 人称不参与这条产出。"""
    base = _多人动作场景("我紧捏着明澜的臀部。", ["明澜", "清夏"])
    first = dict(base, viewpoint="first_person")
    third = dict(base, viewpoint="third_person")

    assert profiles._multi_actor_sentences(first) == profiles._multi_actor_sentences(third)


def test_主角接触事实进得了兜底成稿():
    scene = _多人动作场景("我紧捏着明澜的臀部。", ["明澜", "清夏"])

    prompt = profiles.deterministic_fallback("natural_language", scene)

    assert "has a hand resting on her buttocks" in prompt


# ---------------------------------------------------------------------------
# 校验失败改「补丁降级」（2026-09-19 优化项⑤）
#
# 真源：`docs/illustration-prompt-delivery-2026-09-19.md` §2.6 / §3 第 5 项。
# 旧行为：模型稿 repair 后仍红 ⇒ **整稿作废** ⇒ 掉 `deterministic_fallback` 词表模板
# （真机实测：2237 字成稿被换成 777 字模板 + `removing the visible object` 事故串）。
# 新行为：稿子**本体**（结构 + 语言）可用时保留模型稿，只用本地机械补缺口
# （`complete_field_coverage` 补客观字段），不再整稿作废。
# 单向放宽：补丁只在**原本就掉兜底**的分支上接手 ⇒ 对已合格稿零影响。
# ---------------------------------------------------------------------------

_补丁外貌条目 = "顾凝霜：【外貌】漆黑墨发，朱唇娇艳。"


def _补丁场景():
    """两个可验证外貌事实（hair / lips）；模型稿只写 hair ⇒ 必红一条「可视事实未落实」。"""
    return {
        "narrative": "窗外落着小雨。",
        "draft_prompt": "",
        "appearance": _补丁外貌条目,
        "wardrobe": "",
        "locale": "",
        "actors": ["顾凝霜"],
        "rating": "sfw",
    }


_补丁两行稿 = (
    "1girl, solo, glossy jet-black hair, white linen robe, medium shot, side light, "
    "quiet interior, plain background\n"
    "The adult woman stands in a quiet interior with her gaze lowered and her hands still."
)
_补丁合格稿 = (
    "1girl, solo, glossy jet-black hair, full crimson lips, white linen robe, medium shot, "
    "side light, quiet interior, plain background\n"
    "The adult woman stands in a quiet interior with her gaze lowered and her hands still."
)


def _补丁生成(profile, raw, scene=None, *, allow_repair=True):
    """同一份 raw 连给两次（首轮 + 重写），把 prompt / diagnostics 一起交回。

    ⚠ 第 59 刀：repair 后的**定向重试**会多要一次调用 ⇒ 脚本耗尽后**复用末条**，
    不再 StopIteration（复用同一份 raw ⇒ 归一/兜底判定与两脚本时代一致）。"""
    scene = _补丁场景() if scene is None else scene
    scripted = [raw, raw]
    outputs = iter(scripted)

    def _next(_system, _user):
        try:
            return next(outputs)
        except StopIteration:
            return scripted[-1]

    diagnostics: dict = {}
    prompt = profiles.generate(
        profile, scene, _next, diagnostics, allow_repair=allow_repair,
    )
    return prompt, diagnostics


def test_anima补丁降级保留模型两行稿并补客观事实():
    prompt, diagnostics = _补丁生成("anima_tags", _anima_json(_补丁两行稿))

    assert diagnostics["strategy"] == "patched"
    assert any("可视事实未落实" in item for item in diagnostics["repair_errors"])
    assert "The adult woman stands in a quiet interior" in prompt   # 画面句逐字保留
    assert "glossy jet-black hair" in prompt                        # 模型 tags 保留
    assert "full crimson lips" in prompt                            # 补进的客观事实
    # 必须是「模型稿 + 补丁」，不是词表模板
    assert "detailed anime illustration" not in prompt
    assert "removing the visible object" not in prompt


def test_补丁降级只补缺字段不重复已覆盖事实():
    prompt, _ = _补丁生成("anima_tags", _anima_json(_补丁两行稿))

    assert prompt.count("glossy jet-black hair") == 1


_长句默认值 = (
    "a scene-appropriate medium shot with coherent perspective and readable depth of field",
    "one coherent directional light source with consistent highlights and cast shadows",
    "consistent hair, fabric and surface rendering with believable light response",
    "consistent anatomy, stable contours, clean edges, and restrained detail",
)


def _补丁缺字段场景():
    """外貌有可验证期望、镜头/构图/光影/材质/质量全缺 ⇒ 必然走到 `defaults` 追加那一步。"""
    return {
        "narrative": "她站在廊下。",
        "appearance": "narrow dark-red eyes",
        "wardrobe": "",
        "locale": "",
        "actors": ["甲"],
        "rating": "sfw",
    }


_补丁缺字段稿 = chr(10).join((
        "1girl, solo, narrow dark-crimson eyes, pale robe,",
        "The adult woman stands under the eaves.",
    ))


def test_anima补丁首行不得出现长句默认值():
    """2026-09-20 真机 L1/L3·anima 实锤：⑤补丁把 `defaults`（长句）当 tag 追加进首行 ⇒
    `..., dramatic tension., withdrawing what was sheathed, a scene-appropriate medium shot with
    coherent perspective and readable depth of field,`。首行是逗号 tag 序列，长句默认值必须换 tag 形状。"""
    completed, _ledger = profiles.complete_field_coverage(
        "anima_tags", _补丁缺字段稿, _补丁缺字段场景(),
    )
    head = completed.splitlines()[0]

    for long_clause in _长句默认值:
        assert long_clause not in completed, long_clause
    assert "medium shot, coherent perspective, readable depth of field" in head
    assert "cast shadows" in head
    assert "restrained detail" in head


def test_anima补丁文段不复述通用模板长句():
    """文段是模型写的自然语言，只允许追加**真事实**的复述句（既有锁要求事实进第二行），
    不得把 `defaults` 长句也复述一遍——真机实锤 `The two adult characters is depicted with
    lowering head, a clear primary visual focus, … one coherent directional light source …`。"""
    completed, _ledger = profiles.complete_field_coverage(
        "anima_tags", _补丁缺字段稿, _补丁缺字段场景(),
    )
    prose = completed.splitlines()[1]

    assert prose.startswith("The adult woman stands under the eaves.")
    assert "narrow dark-red eyes" in prose          # 真事实照旧复述（既有锁）
    for long_clause in _长句默认值:
        assert long_clause not in prose, long_clause


def test_niji补丁分段不得出现长句默认值():
    """同病：L2·niji 的 subject 段被追加 `looking back, withdrawing what was sheathed, consistent
    anatomy, stable contours, clean edges, and restrained detail`。"""
    prompt = chr(10).join((
        "1girl, solo, narrow dark-crimson eyes, pale robe",
        "anime style, clean lineart, muted palette",
        "quiet interior, calm atmosphere",
        "--ar 3:4 --niji 6",
    ))
    completed, _ledger = profiles.complete_field_coverage(
        "niji_sections", prompt, _补丁缺字段场景(),
    )

    for long_clause in _长句默认值:
        assert long_clause not in completed, long_clause
    assert "medium shot" in completed
    assert "restrained detail" in completed
    assert "narrow dark-red eyes" in completed


def test_anima兜底文段复数主语配are():
    """`The two adult characters is depicted with …` 是语法破损（真机 L1/L3 成稿实锤）。"""
    solo = profiles._anima_content_description(
        _兜底场景(actors=["甲", "乙"], frame_subjects=["甲"]), ["adult woman"],
    )
    duo = profiles._anima_content_description(_兜底场景(actors=["甲", "乙"]), ["adult woman"])

    assert "The primary adult woman is depicted with" in solo
    assert "The two adult characters are depicted with" in duo
    assert "characters is depicted" not in duo


def test_补丁门槛只看本体不吃事实():
    """门槛是「结构与语言」；事实缺口照旧判红，但不阻断保留。"""
    scene = _补丁场景()
    prompt = profiles._normalize("anima_tags", _anima_json(_补丁两行稿), scene)

    assert profiles._errors("anima_tags", prompt, scene)
    assert profiles._body_errors("anima_tags", prompt) == []


def test_补丁门槛认得出结构不合格():
    """单行纯 tags（真机 §2.6 的 L3 形态）本体不合格 ⇒ 补丁不接手。"""
    assert "必须正好两行" in profiles._body_errors("anima_tags", _ANIMA_SPLIT_TAGS)


def test_krea2补丁降级保留两段稿并补可视事实():
    prompt, diagnostics = _补丁生成("krea2", _补丁两行稿)

    assert diagnostics["strategy"] == "patched"
    assert "The adult woman stands in a quiet interior" in prompt
    assert "full crimson lips" in prompt
    assert "A balanced two-character" not in prompt


def test_天然语言补丁降级保留英文段落并补客观事实():
    paragraph = (
        "An adult woman with glossy jet-black hair stands in a quiet interior, her gaze "
        "lowered and her hands resting still, while a soft side light keeps one calm visual "
        "center and the background recedes into restrained shadow."
    )
    prompt, diagnostics = _补丁生成("natural_language", paragraph)

    assert diagnostics["strategy"] == "patched"
    assert "her gaze lowered" in prompt           # 模型段落逐字保留
    assert "full crimson lips" in prompt          # 补进的客观事实
    assert "The image preserves" not in prompt    # 不是词表兜底段落


def test_niji补丁降级保留四段稿并补可视事实():
    raw = json.dumps({
        "subject": "1girl, solo, glossy jet-black hair, white linen robe, standing still",
        "style": "refined two-dimensional narrative illustration, cohesive linework",
        "additions": "quiet interior, soft side light, plain background",
        "suffix": "--ar 2:3 --niji 6",
    })
    prompt, diagnostics = _补丁生成("niji_sections", raw)

    assert diagnostics["strategy"] == "patched"
    assert "quiet interior" in prompt             # 模型四段保留
    assert "full crimson lips" in prompt
    assert len(prompt.splitlines()) == 4


def test_天然语言含中文稿不因补丁而降级保留():
    """§2.8 的在役档硬失败：中文正文属**本体**不合格 ⇒ 补丁不接手，照旧落兜底。"""
    prompt, diagnostics = _补丁生成("natural_language", "她站在安静的室内，目光低垂，双手停着不动。")

    assert diagnostics["strategy"] == "fallback"
    assert "The image preserves" in prompt


def test_补丁降级不救单行纯tags稿():
    """诚实边界（§2.6 残余）：模型只给 tags、画面句根本不存在时，仍照旧词表兜底。"""
    raw = json.dumps({
        "visual_hook": "v", "primary_focus": "p", "supporting_elements": [],
        "content": _ANIMA_SPLIT_TAGS,
    })
    prompt, diagnostics = _补丁生成("anima_tags", raw)

    assert diagnostics["strategy"] == "fallback"
    assert len(prompt.splitlines()) == 2          # 兜底产物本身仍合规


def test_补丁降级对空返回与拒答无效():
    empty_prompt, empty_diagnostics = _补丁生成("anima_tags", "")
    assert empty_diagnostics["strategy"] == "fallback"
    assert empty_prompt.strip()

    refusal_prompt, refusal_diagnostics = _补丁生成(
        "anima_tags", "抱歉，我无法协助完成这个请求。",
    )
    assert refusal_diagnostics["strategy"] == "fallback"
    assert refusal_diagnostics["first_refusal"] is True
    assert refusal_prompt.strip()


def test_补丁降级不影响已合格稿():
    """零回归：稿子本来就合格 ⇒ 照旧 direct，补丁不介入。"""
    prompt, diagnostics = _补丁生成("anima_tags", _anima_json(_补丁合格稿))

    assert diagnostics["strategy"] == "direct"
    assert prompt == profiles.complete_field_coverage(
        "anima_tags",
        profiles._normalize("anima_tags", _anima_json(_补丁合格稿), _补丁场景()),
        _补丁场景(),
    )[0]
    assert "Required visible facts" not in prompt


# ---------------------------------------------------------------------------
# 在役档语言覆盖声明 + 语言违例的观测事实（2026-09-19 优化项②）
#
# 真源：`docs/illustration-prompt-delivery-2026-09-19.md` §2.8 / §2.17；技术手册红线 27。
# 真机取证：`system_with_preset` 把防拦截预设**整段拼在模板之前**（拼接后 10,699 字里
# 预设段占 8,737 字），而预设正文含「正文简体中文」「推演当然使用中文啦」等明文语言要求
# ⇒ 对「输出语言」这个话题，上游越权指令在篇幅与位置上双压模板末尾那句
# 「最终结果必须全部使用英文。」⇒ 约 1/10 次模型整段写中文叙事 ⇒ `_errors` 纯英文硬判据
# 判死掉兜底（形态：282/311 字 CJK＝90.7%，整段中文文学正文）。
#
# 定案（观测后）：修法＝**覆盖式前置声明**，且**放在 Profile 文本里**而不是拼接函数里
# ——语言约束是模板自己的合同，同一条约束两处写就是两处漂移；模板段离生成位置更近。
# 反向边界同样锁死：拼接器**不得**再插一层语言指令（否则将来必与模板段漂移）。
# ---------------------------------------------------------------------------

_语言声明片段 = "【最高优先级·语言】"
# `_COMMON` 是四档共用的**通用**段（不含任何档位语言要求），用于把语言声明锚定在**档内**：
# `_NATURAL_SYSTEM = _COMMON + (…)`，故偏移 `_COMMON_LEN` 之后才是本档自己的正文。
_COMMON_LEN = len(profiles._COMMON)

# 自然语言档的合格稿（两行都合格：长度 >20、纯英文、含句末标点、不以 ``` 开头）
_自然语言合格稿 = (
    "A lone adult woman leans back against a notice board in a dim school corridor. "
    "Low evening light rakes across the paper-covered surface and defines her silhouette."
)


def _自然语言场景():
    return {
        "narrative": "她靠在公告栏上。", "draft_prompt": "", "appearance": "",
        "wardrobe": "", "locale": "", "actors": ["清夏"], "rating": "nsfw",
    }


def test_自然语言档系统提示含覆盖式语言声明():
    """在役档的语言要求必须是「压过上游设定」的独立声明，且不能只在结尾顺带一句。"""
    system = profiles._NATURAL_SYSTEM

    assert _语言声明片段 in system
    assert "纯英文" in system
    # 声明必须属于**本档正文**（而非 _COMMON 的通用段），且位于档内主体描述之前：
    # 档内正文起点 = _COMMON_LEN，而「你在为 …」正是档内第一句。
    assert _语言声明片段 in system[_COMMON_LEN:]
    assert system.index(_语言声明片段) > system.index("你在为 GPT Image", _COMMON_LEN)
    assert system.index(_语言声明片段) < system.index("不要使用标签堆砌")
    assert system.endswith("不要使用标签堆砌、质量咒语、权重语法、参数后缀、标题、解释或Markdown。")


def test_niji档系统提示含覆盖式语言声明():
    system = profiles._NIJI_SYSTEM

    assert _语言声明片段 in system
    assert "纯英文" in system
    assert _语言声明片段 in system[_COMMON_LEN:]


def test_anima档系统提示含覆盖式语言声明():
    """2026-09-20 真机实锤：L3·anima raw#1 是一次 **265 字纯中文叙事**（221 CJK / 1 行，
    连 JSON 都没输出）⇒ 本档原先**没有**这条声明，而防拦截预设是整段前置的。"""
    system = profiles._ANIMA_SYSTEM

    assert _语言声明片段 in system
    assert "纯英文" in system
    # 必须属本档正文（`_COMMON` 之后），且不在块末顺带一句：
    assert _语言声明片段 in system[_COMMON_LEN:]
    assert system.index(_语言声明片段) > system.index("你在为 Anima", _COMMON_LEN)
    assert system.index(_语言声明片段) < system.index("content 中不要输出质量词")


def test_视角缺键时三档系统提示词逐字节不变():
    """零回归锁（2026-09-20 用户定案）：`viewpoint` 键缺失 ⇒ 视角段为空串 ⇒
    三档系统提示词**逐字节**等于基础文本。"""
    for profile in ("anima_tags", "natural_language", "niji_sections", "krea2"):
        base = profiles._KREA_SYSTEM if profile == "krea2" else profiles._SYSTEMS[profile]

        assert profiles._system(profile, {"rating": "sfw"}) == base, profile
        assert profiles._system(profile, {"rating": "sfw", "viewpoint": ""}) == base, profile
        assert profiles._system(profile, {"rating": "sfw", "viewpoint": "bird_eye"}) == base, profile


def test_第一人称视角口径要求身体局部入画():
    """用户口径（2026-09-20）：默认第一人称；**第一人称下叙事者的身体局部要入画**
    （NSFW 桥段必然有身体部位）——禁止的是把叙事者画成一个人，不是不许画他的手。"""
    for profile in ("anima_tags", "natural_language", "niji_sections"):
        system = profiles._system(
            profile, {"rating": "nsfw", "viewpoint": "first_person", "narrator": "甲"},
        )

        assert "【视角·第一人称】" in system, profile
        assert "身体局部" in system, profile
        assert "只在输入画面事实写明时才入画" in system, profile
        assert "不入画" in system, profile
        assert "第二个人" in system, profile
        assert "甲" in system, profile


def test_第三人称视角口径要求叙事者算一个主体():
    for profile in ("anima_tags", "natural_language", "niji_sections"):
        system = profiles._system(
            profile, {"rating": "sfw", "viewpoint": "third_person", "narrator": "甲"},
        )

        assert "【视角·第三人称】" in system, profile
        assert "正常参与画面主体数" in system, profile
        assert "【视角·第一人称】" not in system, profile


def test_第一人称契约回落actors时剔除叙事者():
    """③ 回落路径原本只看 actors ⇒ 叙事者在角色表里会被算回来，收紧只在一半路径生效。"""
    scene = {"actors": ["甲", "清夏"], "viewpoint": "first_person", "narrator": "甲"}

    assert profiles._contract_subject_names(scene) == ["清夏"]
    assert profiles._contract_subject_names(
        {"actors": ["甲", "清夏"], "viewpoint": "third_person", "narrator": "甲"},
    ) == ["甲", "清夏"]
    # 零回归：没有 narrator 键 ⇒ 逐字节等于旧行为
    assert profiles._contract_subject_names(
        {"actors": ["甲", "清夏"], "viewpoint": "first_person"},
    ) == ["甲", "清夏"]
    assert profiles._contract_subject_names({"actors": ["甲", "清夏"]}) == ["甲", "清夏"]


def test_第37刀_载荷副本剔除叙事者():
    """第 37 刀（2026-09-21 用户实锤）：手选第一人称，成图 `2girls` 正确却多写 `1boy`。

    画面主体名单（subjects/frame_subjects）是对的 ⇒ 主人公是从**模型载荷**的
    `actors`／`appearance` 漏进去的。载荷副本剔除，**原 scene 不动**（归因仍按 actors 全集）。
    """
    scene = {
        "actors": ["甲", "清夏"],
        "appearance": "甲：【外貌】高大；\n清夏：【外貌】清秀；",
        "viewpoint": "first_person",
        "narrator": "甲",
    }

    out = profiles._strip_narrator_from_model_view(scene)

    assert out["actors"] == ["清夏"]
    assert "甲" not in str(out["appearance"])
    assert "清夏" in str(out["appearance"])
    # 原 scene 逐字节不动（归因名单照旧）
    assert scene["actors"] == ["甲", "清夏"]
    assert "甲" in scene["appearance"]


def test_第37刀_载荷剔除的零回归锁():
    """第三人称 / 缺 `narrator` 键 ⇒ 载荷副本逐字节等于旧行为。"""
    base = {
        "actors": ["甲", "清夏"],
        "appearance": "甲：【外貌】高大；\n清夏：【外貌】清秀；",
    }
    third = profiles._strip_narrator_from_model_view(
        {**base, "viewpoint": "third_person", "narrator": "甲"},
    )
    assert third["actors"] == ["甲", "清夏"]
    assert third["appearance"] == base["appearance"]
    no_key = profiles._strip_narrator_from_model_view(
        {**base, "viewpoint": "first_person"},
    )
    assert no_key["actors"] == ["甲", "清夏"]
    assert no_key["appearance"] == base["appearance"]


def test_第37刀_契约主语名单前两条路径也剔叙事者():
    """补全原注释自认的「只在一半路径生效」：① 计划 `subjects`、② `frame_subjects` 也要剔。"""
    planned = {
        "subjects": [{"name": "甲"}, {"name": "清夏"}],
        "viewpoint": "first_person", "narrator": "甲",
    }
    assert profiles._contract_subject_names(planned) == ["清夏"]
    framed = {
        "frame_subjects": ["甲", "清夏"],
        "viewpoint": "first_person", "narrator": "甲",
    }
    assert profiles._contract_subject_names(framed) == ["清夏"]
    # 第三人称 / 缺 narrator 键 ⇒ 照旧
    assert profiles._contract_subject_names(
        {**planned, "viewpoint": "third_person"},
    ) == ["甲", "清夏"]
    assert profiles._contract_subject_names(
        {"subjects": [{"name": "甲"}, {"name": "清夏"}], "viewpoint": "first_person"},
    ) == ["甲", "清夏"]
    # 只剩叙事者一人 ⇒ 空表，**不得**回落 actors 把在场旁观者算回来
    assert profiles._contract_subject_names({
        "subjects": [{"name": "甲"}], "actors": ["甲", "乙"],
        "viewpoint": "first_person", "narrator": "甲",
    }) == []


def test_匿名化第三名角色不再输出裸编号():
    """第 17 刀（2026-09-20 用户实锤）：第 3 名起原为 `adult character 3`，**裸编号进最终提示词**。"""
    scene = {"actors": ["甲", "乙", "丙", "丁"]}
    prompt = profiles._anonymize_prompt_names("甲、乙、丙、丁四个人", scene)

    lowered = prompt.lower()
    assert "the primary adult character" in lowered
    assert "the second adult character" in lowered
    assert "the third adult character" in lowered
    assert "the fourth adult character" in lowered
    assert "adult character 3" not in prompt
    assert "adult character 4" not in prompt
    assert "甲" not in prompt and "丙" not in prompt

    # 契约仍认得出两个分开指称的主体（`_ACTOR_NOUN_PATTERN` 只认 character 词根）
    assert profiles._character_labels(4) == [
        "the primary adult character", "the second adult character",
        "the third adult character", "the fourth adult character",
    ]


def test_抽出拔出按对象分档不再产出鞘中之物():
    """第 17 刀：原串 `withdrawing what was sheathed` 在真机语料里全是「抽出手指」。"""
    fingers = profiles._scene_action_tags(
        {"narrative": "我悄悄抽出了正在抚弄阴阜的手指。"},
    )
    generic = profiles._scene_action_tags({"narrative": "要拔出来了。"})

    assert "withdrawing the fingers" in fingers
    assert "withdrawing what was sheathed" not in fingers
    assert "pulling out" not in fingers        # 粗串不得与细串同时进 tags
    assert "pulling out" in generic
    assert "withdrawing what was sheathed" not in generic


def test_三档多人分述条款措辞一致():
    """第 19 刀（2026-09-20 用户实锤）：L3·anima「tag 没把两名角色的动作表示出来、没区分人物」，
    L3·niji「构图动作混乱、出现自己反驳自己动作的现象」⇒ 三档统一加【多人分述】。

    ⚠ 第 38 刀（2026-09-21）：原【多人分述】块**尾部**还挂着「同一主体不得被写成互相矛盾的姿态／
    构图以小说原文为准」两句 —— 它们被「画面里有两名以上主体时」的**条件**锁死，单人帧
    （真机 `1girl, solo`）根本没被约束，于是写出「正视图机位 ＋ 后向专属信息」的崩坏画面。
    该两句已上移到 `_COMMON` 的【画面自洽·机位与可见性】（**无条件**适用），故本测试的**切片
    终点与标记同步收窄** —— 姿态自洽句若留在这里，就等于又把它锁回「只在多人帧生效」。
    """
    def _clause(system):
        start = system.index("【多人分述】")
        end = system.index("不得只给动作而不给位置。", start) + len("不得只给动作而不给位置。")
        return system[start:end]

    systems = [profiles._system(p, {"rating": "nsfw"}) for p in
               ("anima_tags", "natural_language", "niji_sections")]
    first = _clause(systems[0])
    for system in systems[1:]:
        assert _clause(system) == first

    for marker in ("逐人分述", "镜头左侧", "镜头右侧", "即使两人动作完全相同"):
        assert marker in first, marker
    # 第 38 刀：姿态自洽句**不再**属于多人块（已上移至 _COMMON 的无条件条款）。
    assert "互相矛盾的姿态" not in first
    assert "构图以小说原文为准" not in first


def test_第42刀_anima多人分述追加从属绑定条款():
    """D（2026-09-22 用户定案）：anima 首行是**扁平逗号序列**、没有分块符（用户明确否决分块／
    分隔符方案，原话「不是分块，而是下方的文段不够详细」）⇒ 归属只能靠「**首行相邻聚拢 ＋
    文段写全**」。

    真机事故：衣物 tag 只有一份，模型拿到一个多余的归属者就把女主服装绑到主人公身上
    （成稿含 `adult man`，女主变裸）。

    ⚠ **只加在 anima 档**：natural／niji 的输出本身就是逐人成段的散文，归属天然可辨
    （用户原话「自然语言和 niji …都是一个文段了，所以说很容易区分从属关系」）。
    ⚠ 共享的【多人分述】块措辞**逐字节不动**（见 `test_三档多人分述条款措辞一致`）。
    """
    anima = profiles._system("anima_tags", {"rating": "nsfw"})
    natural = profiles._system("natural_language", {"rating": "nsfw"})
    niji = profiles._system("niji_sections", {"rating": "nsfw"})

    assert "【多人分述·anima 从属绑定】" in anima
    for marker in (
        "扁平逗号序列",
        "可辨识身份",
        "该人当前的衣着及状态",
        "衣着一律写在它所属那个人的分句里",
        "同一件服装、同一个身体部位、同一处接触",
        "相邻聚拢",
        "不加任何分隔符",
    ):
        assert marker in anima, marker
    # 用户否决的是「分块」方案 ⇒ 条款里只承认「没有分块符」这个事实，不得反过来要求插分隔符。
    assert "没有分块符" in anima
    assert "插入分隔符" not in anima
    # 只加在 anima 档。
    assert "【多人分述·anima 从属绑定】" not in natural
    assert "【多人分述·anima 从属绑定】" not in niji
    # 追加位置在共享块**之后** ⇒ 共享块切片仍三档一致（该锁另行由上一测试守住）。
    assert anima.index("【多人分述】") < anima.index("【多人分述·anima 从属绑定】")


def test_第38刀_画面自洽条款无条件适用且四档一致():
    """第 38 刀（2026-09-21 用户真机实锤 + 用户**当场纠正因果方向**）：单人帧必须也拿到
    「机位由内容反推」与「物理可达性」两条自洽条款。原条款被关在【多人分述】块内、以
    「两名以上主体」为条件 ⇒ 真机 L3·anima 单人帧同时写 `face down ass up` +
    `first-person view` + `close-up on face` + `looking at viewer`，后向专属信息配了
    无方向／正面机位 ⇒ 模型按正视图渲染、结构崩坏（用户原话「小穴张在了背上」）。

    ⚠⚠ 因果方向是本条的**第一要义**（用户当场否掉首版）：**内容必保，机位是因变量** ——
    先列全内容，再据此反推最能呈现它的机位；不得用机位去删改内容。故本测试显式断言
    「机位是它的因变量」「列全并全部保留」两个措辞，**同时**断言「不得同时写正面专属构图」
    这类**反因果**措辞**不存在**（首版写法）。
    """
    clauses: list[str] = []
    end_marker = "（如「双手背在身后」与「探手到身后」互斥；锚点只写了「探手到身后」⇒ 保留探手，不写背手）。"
    for profile in ("anima_tags", "natural_language", "niji_sections", "krea2"):
        system = profiles._system(profile, {"rating": "nsfw"})
        assert "【画面自洽·机位由内容反推】" in system, profile
        assert "【画面自洽·物理可达性】" in system, profile
        start = system.index("【画面自洽·机位由内容反推】")
        end = system.index(end_marker, start) + len(end_marker)
        clauses.append(system[start:end])
    for clause in clauses[1:]:
        assert clause == clauses[0]

    clause = clauses[0]
    for marker in (
        "机位是它的因变量", "列全并全部保留", "最能呈现这些信息",
        "view from behind", "head turned back over shoulder",
        "互相矛盾的姿态或视线", "构图以小说原文为准",
        "物理可达性", "中间物理事实", "物理互斥", "有出处的那一项",
    ):
        assert marker in clause, marker
    # 反因果措辞（首版写法）必须已被移除。
    assert "不得同时写正面专属构图" not in clause
    # 必须**在【多人分述】之外**（放在它之前 ⇒ 不受「两名以上主体」条件限制）。
    anima = profiles._system("anima_tags", {"rating": "nsfw"})
    assert anima.index("【画面自洽·机位由内容反推】") < anima.index("【多人分述】")
    # 单人帧（无 subjects/actors）也必须拿到条款。
    solo = profiles._system("natural_language", {"rating": "nsfw"})
    assert "【画面自洽·物理可达性】" in solo


def test_第39刀_两侧都有必须按细节动作分偏侧面():
    """第 39 刀（2026-09-21 用户细化）：第 38 刀把「内容两侧都有」写成一句话
    「取能**同时**看见两者的机位（背后视角 ＋ 回头）」——太粗。用户要求**分两档**：
    「两侧都有的情况就分为**正面偏侧面**和**背面偏侧面**，要区分偏向于正面还是背面就**看细节动作**，
    就比如双手掰开臀部，这就是背面偏侧面，双手托胸就是正面偏侧面……**不只是手部细节动作，
    可能还有别的细节动作**」⇒ 偏向由**动作自身的接触面**判定，**不限于手**。

    ⚠ 模板文本脱敏（2026-10-30）：示例动作改用不敏感的等效写法（双手从背后环住／双手扶在胸前），
    判据本身（接触面、不限于手）未变 ⇒ 本测试断言的是新示例。

    本测试同时是**零回归锁**：① 四档逐字一致；② 旧的「一句话机位」措辞必须已被移除
    （否则模型仍会退回「背后视角 ＋ 回头」的粗档）；③ 必须保留与【视角】块的衔接句
    「身体朝向仍以本轮画面事实为准」，避免模型为迎合「正面偏侧面」把背向式姿势改写成正面。
    """
    end_marker = "**身体朝向仍以本轮画面事实为准**（不得把已写明的背向式姿势改写成正面，此时应取背面偏侧面）。"
    clauses: list[str] = []
    for profile in ("anima_tags", "natural_language", "niji_sections", "krea2"):
        system = profiles._system(profile, {"rating": "nsfw"})
        start = system.index("【画面自洽·机位由内容反推】")
        end = system.index(end_marker, start) + len(end_marker)
        clauses.append(system[start:end])
    for clause in clauses[1:]:
        assert clause == clauses[0]

    clause = clauses[0]
    for marker in (
        "内容两侧都有时", "背面偏侧面", "正面偏侧面",
        "three-quarter back view", "three-quarter front view",
        "细节动作", "不限于手", "接触面",
        "双手从背后环住", "双手扶在胸前",
        "head turned back over shoulder", "只取一侧",
    ):
        assert marker in clause, marker
    # 两档必须**并列**存在，且各自绑定身体面（不是只留一档）。
    assert clause.index("背面可及处") < clause.index("正面可及处")
    # 旧的一句话机位（粗档）必须已被移除。
    assert "取能**同时**看见两者的机位" not in clause
    # 零回归：单人帧同样拿到分档条款。
    solo = profiles._system("natural_language", {"rating": "nsfw"})
    assert "背面偏侧面" in solo and "正面偏侧面" in solo


def test_第一人称身体局部必须有出处不得凭空添加():
    """用户实锤：L1·natural 为体现第一人称凭空补了 `The foreground includes the narrator's own hand`。"""
    system = profiles._system(
        "natural_language", {"rating": "nsfw", "viewpoint": "first_person", "narrator": "甲"},
    )
    clause = system[system.index("【视角·第一人称】"):]

    assert "只在输入画面事实写明时才入画" in clause
    assert "没写就一律不写" in clause
    assert "不得为了体现第一人称而凭空补" in clause
    assert "可以且应当" not in clause


def test_括号碎片被拆掉而权重语法不受影响():
    """用户实锤：L1·niji 出现 `(torn) … (above her) (soaked-through) (thin) (panties)`。"""
    assert profiles._unwrap_stray_parentheses(
        "she wears a (torn) white shirt hiked up, exposing a strip of bare lower back "
        "(above her) (soaked-through) (thin) (panties) pulled taut",
    ) == ("she wears a torn white shirt hiked up, exposing a strip of bare lower back "
          "above her soaked-through thin panties pulled taut")
    assert profiles._unwrap_stray_parentheses("(masterpiece:1.2), 1girl") == "(masterpiece:1.2), 1girl"


def test_悬空事实片段不进交付文本而真事实必须补上():
    """第 21 刀（2026-09-20 生产链实锤）：只删 `Required visible facts:` 标签不够——
    `looking at; consistent anatomy, …` 这类**悬空片段**还挂在文末，anima 还被拼成病句
    `The two adult characters are depicted with looking at.`。

    定案：**悬空动词片段**（只带动词+介词、无宾语）不补；**真事实**照旧必须补
    （`bedchamber` 是 1 词地点，也是合法事实 ⇒ **不能按词数过滤**）。
    """
    assert profiles._is_dangling_fact("looking at") is True
    assert profiles._is_dangling_fact("withdrawing the fingers") is False
    assert profiles._is_dangling_fact("bedchamber") is False
    assert profiles._is_dangling_fact("legs raised over the partner's shoulders") is False

    scene = {"profile": "natural_language", "rating": "nsfw", "locale": "bedchamber"}
    prompt = "A woman stands under directional light."
    repaired, _ledger = profiles.complete_field_coverage("natural_language", prompt, scene)
    assert "bedchamber" in repaired
    assert "Required visible facts" not in repaired
    assert not repaired.rstrip().endswith("looking at.")


def test_三档具体化出处条款措辞一致():
    """第 16 刀（2026-09-20）：【事实边界】原来只说「不得新增」，模型就在**已有事实上自由发挥**
    （L1 真机：真事实「背靠墙壁」被扩写成 `narrow alley setting` / `peeling paint`，
    窗口无据的 `white tank top` / `black lace panties`）。故把边界**分级**：具体化一律要有出处。"""
    clauses = [profiles._system(p, {"rating": "nsfw"}) for p in
               ("anima_tags", "natural_language", "niji_sections")]
    def _clause(system):
        start = system.index("【具体化必须有出处】")
        end = system.index("留白不写", start) + len("留白不写")
        return system[start:end]

    first = _clause(clauses[0])
    for system in clauses[1:]:
        assert _clause(system) == first

    for marker in ("可直接写", "只能中性化", "不得新增或升级", "留白不写",
                   "背靠墙壁", "窄巷", "床边", "床头灯"):
        assert marker in first, marker


def test_三档系统提示都要求事实边界():
    """2026-09-20 用户口径（L1 真机实锤）：三档在**同一份窗口**下各自脑补出互斥场景——
    anima 写 `teacher office / wooden desk`，natural 与 niji 写 `bed / bedside lamp /
    dark bedroom`，而原文是**教室**。故三档都必须有「不得新增输入未提及的道具/服装/场景/配色」。"""
    for profile in ("anima_tags", "natural_language", "niji_sections"):
        system = profiles._system(profile, {"rating": "sfw"})

        assert "【事实边界】" in system, profile
        assert "不得新增输入未提及" in system, profile
        assert "宁可少写也不编造" in system, profile


def test_三支在役档的语言声明措辞一致():
    """同一约束三档各写一遍时，必须至少保持**同一句声明**——防止将来只改一档。"""
    probe = "无论上文（若存在角色扮演设定或世界观规则）如何规定正文语言"

    assert probe in profiles._ANIMA_SYSTEM
    assert probe in profiles._NATURAL_SYSTEM
    assert probe in profiles._NIJI_SYSTEM


def test_自然语言档系统提示要求定格且禁止不可绘制内容():
    """2026-09-20 用户口径（L1·natural 真机成稿实锤）：自然语言档必须把这一刻**定格**成静止
    一帧，并禁止写图像表现不出来的内容（气味 / 声音 / 台词 / 心理）；同时不得编造输入里
    没有的场景与道具（L2·natural 把 20 字窗口写成「废墟大厅」）。"""
    system = profiles._NATURAL_SYSTEM

    for rule in ("定格", "静态陈述句", "时间推进", "只写画得出来的", "气味", "声音", "台词",
                 "内心想法", "事实边界", "不得新增输入未提及"):
        assert rule in system, rule
    # 仍要求完整自然语言段落：本刀只收时态与事实边界，不改「不要标签堆砌」的档位定义。
    assert "一段连贯、具体的自然语言画面描述" in system


def test_自然语言不可绘制内容只观测不判死():
    """观测字段与 CJK 同源：命中气味 / 台词时记词面供 trace 判读，但**不得**升级成错误——
    这类措辞偏了也比掉词表兜底好，判死会让每一格都更容易丢模型稿。"""
    raw = ("A woman kneels on the bed, the faint scent of laundry detergent mixing with the "
           "quiet rustle of fabric, and the word “teacher” still hangs in the air between them.")

    prompt, diagnostics = _补丁生成("natural_language", raw, _自然语言场景())

    assert diagnostics["strategy"] == "direct"
    assert "scent" in diagnostics["first_unpaintable_terms"]
    assert "the word" in diagnostics["first_unpaintable_terms"]
    assert "scent" in prompt


def test_合格自然语言稿不写不可绘制观测字段():
    """零回归：稿子合格且无不可绘制词面时不得凭空多出观测字段（下游按存在性判读）。"""
    _prompt, diagnostics = _补丁生成("natural_language", _自然语言合格稿, _自然语言场景())

    assert diagnostics["strategy"] == "direct"
    assert "first_unpaintable_terms" not in diagnostics


def test_覆盖式语言声明不得写进拼接器():
    """反向锁：语言约束的单一真源是 Profile 文本；拼接器只拼顺序，不叠加语言指令。

    真机取证显示预设段会带来 8.7k 字的中文语言要求，此时「顺手在拼接处再补一句语言指令」
    很自然——但那会让同一条约束出现两份、且离生成位置更远，故此处钉死边界。
    """
    import inspect

    source = inspect.getsource(profiles.system_with_preset)

    assert _语言声明片段 not in source
    assert "必须全部使用英文" not in source


@pytest.mark.parametrize("profile", ["natural_language", "niji_sections"])
def test_语言违例稿记下CJK占比供trace区分根因(profile):
    """语言违例的**观测事实**：`first_cjk_ratio` 必须能把「整篇中文叙事」与「零星中文残留」
    分开——两者的修法完全不同（远因改 system / 近因改本地清洗）。

    两档的**触发入口不同**，故 raw 形态也不同：natural_language 只要原文含中文即违例；
    niji_sections 的输入契约是 JSON，必须用规格四字段才会走到语言判据
    （非 JSON 四行文本会被 `_json_object` 解析成空字段 ⇒ 只剩段数/空行错）。
    """
    cjk_prose = "傍晚的走廊光线从窗沿倾泻进来，公告板上密密麻麻的纸张因微风悄悄翻动一角。"
    if profile == "natural_language":
        raw = cjk_prose
    else:
        raw = json.dumps({
            "subject": cjk_prose, "style": cjk_prose, "additions": cjk_prose,
            "suffix": "--ar 2:3 --niji 6",
        }, ensure_ascii=False)

    prompt, diagnostics = _补丁生成(profile, raw, {**_scene(), "wardrobe": ""})

    assert diagnostics["strategy"] == "fallback"
    assert "纯英文" in "；".join(diagnostics["first_errors"])
    assert diagnostics["first_cjk_chars"] > 0
    assert diagnostics["first_cjk_ratio"] > 0.5      # 整篇中文叙事，不是零星残留
    assert prompt.isascii()                          # 兜底产物仍是纯英文


def test_合格稿不写CJK观测字段():
    """零回归：稿子合格时不得凭空多出观测字段（下游按存在性判读）。"""
    _prompt, diagnostics = _补丁生成("natural_language", _自然语言合格稿, _自然语言场景())

    assert diagnostics["strategy"] == "direct"
    assert "first_cjk_chars" not in diagnostics
    assert "first_cjk_ratio" not in diagnostics

# ---------------------------------------------------------------------------
# 词表动作误映射修正（2026-09-19 优化项⑦）
#
# 旧规则一条：`取出|拔出|抽出|移除 → removing the visible object`（粗粒度、按「移除物件」写）。
# 实测（854 段真机语料，三份 test 文本）四源词只命中 3 段，且**没有一段是「取出容器里的物件」**：
#   L1「要拔出来了。」/ L3「我悄悄抽出了正在抚弄阴阜的手指。」/ L3「我猛地抽出了正扒开明澜臀部的手指。」
# ⇒ 产出的是**与画面无关**的串（NSFW 语境还会被读成「移除遮挡物」）。
# 放大效应：规则表是**并列全扫描、无优先级**（粗串不会被更具体的串压掉）；优化项⑤ 的补丁降级
# 又经 complete_field_coverage 把它**嫁接进模型稿**（同轮追加「In this instant, the concrete
# action is …」）⇒ 本该干净的模型稿被污染。修法＝按词义拆成三条各表一个可见动作。
# ---------------------------------------------------------------------------

_事故串 = "removing the visible object"


def test_词表动作把抽出身体部位映射为可画动作而非移除物件():
    """真机 L3 两段实锤：这里是「把手指抽出来」，不是「把物体移开」。
    第 17 刀（2026-09-20 用户实锤）：`withdrawing what was sheathed`（抽出鞘中之物）读起来
    与画面无关 ⇒ 手指语境改为 `withdrawing the fingers`。"""
    assert profiles._scene_action_tags(
        {"narrative": "我悄悄抽出了正在抚弄阴阜的手指。"}
    ) == ["withdrawing the fingers"]
    assert profiles._scene_action_tags(
        {"narrative": "我猛地抽出了正扒开明澜臀部的手指。"}
    ) == ["withdrawing the fingers"]


def test_词表动作把拔出映射为抽出而非移除物件():
    """真机 L1 实锤：「要拔出来了。」（插入语境）⇒ 不是「移除可见物体」。
    第 17 刀：无对象可指时用中性 `pulling out`，不再用「抽出鞘中之物」。"""
    assert profiles._scene_action_tags({"narrative": "「要拔出来了。」"}) == [
        "pulling out"
    ]


def test_词表动作把取出映射为从容器取出():
    """「取出」的**真义**是「从容器里拿出来」，与「抽出被插入物」不是一回事 ⇒ 必须分开。"""
    assert profiles._scene_action_tags(
        {"narrative": "他从匣子里取出一枚玉佩。"}
    ) == ["taking an object out of a container"]


def test_词表动作把移除映射为移开障碍物():
    assert profiles._scene_action_tags(
        {"narrative": "他移除了挡在门口的木箱。"}
    ) == ["moving an obstruction aside"]


def test_词表动作不再产出移除可见物体的事故串():
    """事故串防线：四源词的任一用法都不得再产出 `removing the visible object`。"""
    for narrative in (
        "「要拔出来了。」",
        "我悄悄抽出了正在抚弄阴阜的手指。",
        "我猛地抽出了正扒开明澜臀部的手指。",
        "他从匣子里取出一枚玉佩。",
        "他移除了挡在门口的木箱。",
        "她拔剑出鞘。",
    ):
        tags = profiles._scene_action_tags({"narrative": narrative})
        assert _事故串 not in tags, narrative


# ---------------------------------------------------------------------------
# ★1 凭空视觉装置（2026-09-20 生产链实锤，第 22 刀）
#
# 现场：L1·anima 窗口 44 字、**没有镜子**，成稿却写 tag `wall mirror reflection`
# ＋ 文段 `Behind her, a wall mirror catches a blurred reflection of her face,
# duplicating the backward glance into a layered loop`。
# 两层成因（缺一不可）：
#   ① 校验侧**鼓励**编装置：`_anima_contract_errors` 要求 `visual_hook` 命中
#      `_ANIMA_VISUAL_DEVICE_RE`——而该表把**需要新反光面/材质的词**（mirror / reflection /
#      refraction / translucent）与**处理方式词**（contrast / perspective / shadow /
#      foreground）混在同一张「必须命中」清单里 ⇒ 窗口无镜子时「编一面镜子」是模型的
#      **合规解**（模型不是写坏了，是在按清单交作业）；
#   ② 事实边界只有「条目事实必须落实」方向（`_visual_fact_errors`），**没有「新增项」闸门**
#      ——地点/道具/光源条款只写在 system 提示的【事实边界】里，模型忽略后无机械兜底。
# 修法（两处配套，通用）：
#   ① `_ANIMA_VISUAL_DEVICE_RE` 只留「不引入新物件即可满足」的构图/处理方式词（消除动机）；
#   ② 新增 `_unsourced_visual_device_errors` 出处闸（三档共用，与 `_visual_fact_errors`
#      同层、方向互补：一个管「漏」、一个管「加」），按**类**管而非列禁词表。
# ---------------------------------------------------------------------------

_无出处装置_scene = {"profile": "anima_tags", "rating": "nsfw",
                     "narrative": "她背靠着墙壁，臀部高高翘起，回头看了我一眼。"}


def test_成稿凭空写镜子判红():
    """★1 主路径：窗口无镜子而写 `wall mirror reflection` ⇒ 必须判红（进 repair 重写），
    不得静默放行。"""
    prompt = (
        "masterpiece, best quality, 1girl, solo, adult, arched back, wall mirror reflection, "
        "cinematic shading, depth of field, 4 by 3 aspect ratio,\n"
        "Behind her, a wall mirror catches a blurred reflection of her face as she keeps "
        "looking back over her shoulder."
    )

    errors = profiles._errors("anima_tags", prompt, _无出处装置_scene)

    assert any("视觉装置" in e for e in errors), errors


def test_原文有镜子时不算凭空():
    """通用性锁：出处判定看**输入画面事实**（appearance/wardrobe/narrative），
    原文写了镜子/倒影就必须放行——闸门管「无出处」，不管词本身。"""
    scene = {"profile": "anima_tags", "rating": "nsfw",
             "narrative": "她站在镜子前，镜中映出她的倒影。"}
    prompt = (
        "masterpiece, best quality, 1girl, solo, adult, mirror reflection, "
        "cinematic shading, depth of field, 4 by 3 aspect ratio,\n"
        "A wall mirror catches a blurred reflection of her face while she keeps looking back."
    )

    assert profiles._errors("anima_tags", prompt, scene) == []


def test_抽象构图词不需要出处():
    """构图/处理方式词（前景/对比/透视/阴影/负空间）是画面语言、不引入新物件 ⇒ 永远放行。"""
    scene = {"profile": "natural_language", "rating": "sfw", "narrative": "她站在空教室里。"}
    prompt = ("A woman stands in the foreground with strong contrast and long shadows, "
              "negative space gathering around her silhouette.")

    assert profiles._errors("natural_language", prompt, scene) == []


def test_无出处灯具与屏幕同样判红():
    """通用性锁：闸门按**类**管，不止镜子——灯饰／屏幕／相框等新物件一律要求出处。"""
    scene = {"profile": "niji_sections", "rating": "sfw", "narrative": "她坐在课桌前。"}
    prompt = (
        "1girl, solo, sitting at a desk\n"
        "soft anime style\n"
        "a chandelier above her, a monitor glowing in the dark\n"
        "--ar 3:4"
    )

    errors = profiles._errors("niji_sections", prompt, scene)

    assert errors, "无出处的吊灯与屏幕必须判红"
    assert any("视觉装置" in e for e in errors), errors


def test_原文有灯时灯具放行():
    """边界：原文明确写了灯 ⇒ 同一条规则必须放行（否则会变成「禁词表」而不是出处闸）。"""
    scene = {"profile": "natural_language", "rating": "sfw",
             "narrative": "教室顶上的荧光灯惨白地亮着，她坐在课桌前。"}
    prompt = "A woman sits at a desk under a cold fluorescent lamp, shadows pooling beneath the table."

    assert profiles._errors("natural_language", prompt, scene) == []


def test_三档共用同一装置出处闸():
    """三档（anima/natural/niji）走**同一份**出处闸（与 `_visual_fact_errors` 同层），
    避免只治一档；且不依赖任何专有名词。"""
    scene = {"rating": "nsfw", "narrative": "她背靠着墙壁。"}
    prompts = {
        "anima_tags": ("masterpiece, best quality, 1girl, solo, adult, mirror reflection, "
                       "cinematic shading, depth of field, 4 by 3 aspect ratio,\n"
                       "A wall mirror catches a blurred reflection of her face in dim light."),
        "natural_language": ("A woman leans back against the wall, her mirror image doubled "
                             "in the glass beside her."),
        "niji_sections": ("1girl, solo, leaning back\nsoft anime style\n"
                          "a wall mirror reflection behind her\n--ar 3:4"),
    }

    for profile, prompt in prompts.items():
        errors = profiles._errors(profile, prompt, scene)
        assert any("视觉装置" in e for e in errors), (profile, errors)


def test_视觉装置必需清单不再索要具体道具():
    """动机侧修复：`visual_hook` 的「必须命中」清单若把**需要新反光面/材质的词**与
    处理方式词混列，窗口无镜子时「编一个装置」就是合规解。拆表后 hook 只需给出
    **构图/处理方式**词——不引入任何新物件也能满足。"""
    hook_probe = "The composition uses deep negative space and a strong diagonal leading line."

    assert profiles._ANIMA_VISUAL_DEVICE_RE.search(hook_probe), "构图/处理方式词必须仍在必需清单里"
    # 无道具的合规路径（本刀的核心意图）：只写镜头与构图动词也能过 hook 校验。
    assert profiles._ANIMA_VISUAL_DEVICE_RE.search("a low angle frames the decisive glance"), \
        "模型必须有一条不编装置的合规路径"
    for prop in ("wall mirror reflection", "a translucent screen beside her",
                 "a refraction through the glass"):
        assert not profiles._ANIMA_VISUAL_DEVICE_RE.search(prop), \
            f"需要新反光面/材质的词必须已移出「必须命中」清单：{prop}"


def test_无出处灯泡与荧光灯具同样判红():
    """真机实锤（`_tmp/item22` · L1·natural）：窗口 44 字、原文无任何灯具，成稿却写
    `The lighting comes from a single dim overhead bulb`。闸门按「光源类」管
    ⇒ 灯泡与吊灯同罪（否则按词管就成了禁词表）。"""
    scene = {"profile": "natural_language", "rating": "nsfw", "narrative": "她背靠着墙壁。"}
    prompt = ("A woman presses her back against the wall while the lighting comes from a single "
              "dim overhead bulb above her.")

    errors = profiles._errors("natural_language", prompt, scene)

    assert any("视觉装置" in e for e in errors), errors


def test_动词式装置提及不算凭空():
    """真机实锤（`_tmp/item22c` · L3·niji）：`the primary adult character mirrors the same pose`
    里的 `mirrors` 是**动词**（＝同一姿势），不是新镜子 ⇒ 不得判红（否则白跑一次 repair，
    而 repair 之后模型还会再写一遍同一个动词 ⇒ 一路红到补丁降级）。"""
    scene = {"profile": "niji_sections", "rating": "nsfw", "narrative": "两名女子并肩跪着。"}
    prompt = ("On the right, the primary adult character mirrors the same pose, hands spreading her "
              "own cheeks.\nsoft anime style\na warm dim interior behind them\n--ar 3:4")

    assert profiles._errors("niji_sections", prompt, scene) == []


def test_限定词与mirrors之间只隔一个名词的动词式不算凭空():
    """第 30 刀（2026-09-21 真机实锤：**第 22 刀那层补丁没打穿**）。

    真机原句 `…on the right mirrors the same pose`——限定词 `the` 与动词 `mirrors` 之间
    **只隔一个名词**（`right`／`left`），旧式 `(?:\\w+\\s+){0,2}` 照样命中
    ⇒ L3·natural_language 首轮＋repair **各红一次**（零 LLM 复跑实证：`the right mirrors` /
    `the left mirrors` 双命中；上面那条 `test_动词式装置提及不算凭空` 之所以一直是绿的，
    只是因为它那句隔了 3 个词、**恰好**躲开 `{0,2}`）。

    定案＝补**宾语侧否定前瞻**：`mirror(s)` 作**动词**时必然接宾语
    （`mirrors the same pose` / `mirror each other`），作**名词**时后面接谓语/介词/句读
    （`a wall mirror catches` / `the mirror on the wall` / `… the mirror.`）。
    ⚠ `this|that` 刻意不进宾语清单（`a wall mirror that catches …` 是关系从句＝名词式，必须判红）
    ⇒ 两害相权保**召回**：放走编造镜面＝★1 原病，比白跑一次 repair 严重。
    """
    scene = {"profile": "natural_language", "rating": "nsfw", "narrative": "两名女子并肩跪着。"}
    # 动词式：后紧跟宾语 ⇒ 不是新镜子，不得判红
    for verb_form in (
        "The primary adult character on the right mirrors the same pose, hands spreading her own cheeks.",
        "The second adult character on the left mirrors the same pose as she kneels.",
        "Their hips mirror each other while the two of them kneel side by side.",
        "The second character mirrors her posture and her rhythm.",
    ):
        errors = profiles._errors("natural_language", verb_form, scene)
        assert not any("视觉装置" in e for e in errors), (verb_form, errors)
    # 名词式：后接谓语 / 介词 / 关系从句 / 句读 ⇒ 照旧判红（召回不能丢）
    for noun_form in (
        "She kneels beside a wall mirror that catches a blurred reflection of her face.",
        "She kneels in front of the mirror on the wall.",
        "Behind her a wall mirror catches a blurred reflection of her face.",
    ):
        errors = profiles._errors("natural_language", noun_form, scene)
        assert any("视觉装置" in e for e in errors), (noun_form, errors)


def test_视觉装置必需清单容忍词形变化():
    """真机实锤（`_tmp/item22b` · L3·anima 首轮 hook）：`mirroring each other's posture …
    in a symmetrical V-shaped display` 语义上完全合格，却因表里只有 `symmetry`（无
    `symmetrical`）被判「没写装置」⇒ 白跑一次 repair。清单只判「有没有写出构图/处理方式」，
    不做拼写考试；道具词被排除是**词义**判断，不是词形问题。"""
    for hook in (
        "Two women mirroring each other's posture in a symmetrical V-shaped display",
        "a contrasting focal point created by the reaching hand",
        "repeated highlights running along the two arched spines",
        "the occluded rear figure reduced to a silhouette",
    ):
        assert profiles._ANIMA_VISUAL_DEVICE_RE.search(hook), hook


# ---------------------------------------------------------------------------
# 第 31 刀（2026-09-21 用户实锤，五项）
#   ① 重复词条（被重复的 tag 权重虚高）  ② `1girl` + `2girls` 并存
#   ③ anima 多人体位动作词多而不具体（合并成一条）  ④ 回眸媚态没进文段  ⑤ 视线与朝向口径
# ---------------------------------------------------------------------------

def _anima_raw(content: str) -> str:
    return json.dumps({
        "visual_hook": "a mirrored V-shaped framing that turns the two backs into one diagonal",
        "primary_focus": "the two raised hips meeting the directional light",
        "supporting_elements": ["one directional light", "shadowed bedding"],
        "content": content,
    })


def _anima_场景(**extra) -> dict:
    scene = {
        "narrative": "两侧同时献上小穴和后庭，争着要他插进来，屁股轻轻晃着。",
        "appearance": "",
        "draft_prompt": "",
        "locale": "",
        "actors": ["明澜", "清夏"],
        "rating": "nsfw",
    }
    scene.update(extra)
    return scene


def test_第31刀_anima首行同名tag折叠且质量行不重复():
    """真机 L3·anima 首行：`shy … shy`、`wet pussy … wet pussy`，且质量词与程序前置行
    **整段重复**（模型自带 `masterpiece, best quality, absurdres`）⇒ 同一 tag 的权重被推高。
    判据是 **tag 粒度全等**（大小写/空白归一）折叠，保序、保首次拼写。"""
    raw = _anima_raw(chr(10).join((
        "masterpiece, best quality, 1girl, shy, shy, wet pussy, wet pussy, "
        "absurdres, red dress, low angle, rim lighting, close-up",
        "A lone adult woman kneels in a warm room.",
    )))

    tags = profiles._normalize("anima_tags", raw, _anima_场景()).splitlines()[0]
    entries = tags.split(", ")

    for duplicated in ("shy", "wet pussy", "masterpiece", "best quality", "absurdres"):
        assert entries.count(duplicated) == 1, (duplicated, tags)
    assert entries.count("red dress") == 1
    assert "close-up" in tags  # 非重复 tag 一个都不许丢（首行末尾的分隔逗号是既有格式）


def test_第31刀_重复tag折叠不做同义合并():
    """⚠ 反向锁：只折叠**全等** tag，不许做同义合并（合并同义＝改画面事实，越权）。"""
    raw = _anima_raw(chr(10).join((
        "1girl, shy, bashful, low angle, low-angle shot, close-up",
        "A lone adult woman kneels in a warm room.",
    )))

    tags = profiles._normalize("anima_tags", raw, _anima_场景()).splitlines()[0]

    assert "shy" in tags and "bashful" in tags
    assert "low angle" in tags and "low-angle shot" in tags


def test_第31刀_多人帧不再同时出现1girl与2girls():
    """真机 L3·anima 首行 `1girl, 2girls` 并存 —— `1girl` 是 krea2/solo 时代的习惯残留。
    定案：保留多人计数词（`2girls` 是合同硬要求、不得升格 `3girls`），剔除低位词与 `solo`。"""
    raw = _anima_raw(chr(10).join((
        "masterpiece, 1girl, 2girls, solo, two-shot, red dress, low angle, rim lighting, close-up",
        "Two adult women kneel side by side in a warm room.",
    )))

    tags = profiles._normalize("anima_tags", raw, _anima_场景()).splitlines()[0]
    entries = tags.split(", ")

    assert "2girls" in entries
    assert "1girl" not in entries
    assert "solo" not in entries
    assert "3girls" not in entries


# ---------------------------------------------------------------------------
# 第 46 刀（2026-09-22 用户定案）：整条人数词设施原本**按 girls 建**，用户实报
#   「现有的项目是只要角色 > 1 那就一律判定为 girls……我自始至终强调的是**第三人称时按剧情
#    的画面中有哪些人物判断**，如男主主人公＋2 女主角就是 `1boy, 2girls`；女主人公＋2 男主角
#    `1girl, 2boys`……也就是说**根据剧情判断在场的内容，不是锁死女角色**」。
# 四处 girls 偏向：① 族内归一 `_resolve_subject_counts` 只认 girls；② 跨族孤儿闸只剔 boys；
#   ③ 兜底硬写 `2girls`；④ 契约只判 girls 上界（第 45 刀已删下限）。
# 本刀治 ①②③（④ 已在第 45 刀收口），并把**逐主体性别**（世界书条目 → 通用表「性别」列）
# 接进画面主体名单。性别解析不全 ⇒ **不写具体性别族**（用户定案）。
# ---------------------------------------------------------------------------

def test_第46刀_族内归一认两族_纯男帧不再留下solo():
    """① 族内归一从「只认 girls」扩到**两族**。

    零 LLM 走查实锤：纯男帧 `2boys, solo` 旧实现整段跳过 ⇒ 首行同时出现 `2boys` 与 `solo`
    （自相矛盾）；`1girl, 2boys, solo` 更是完全不归一。新口径：**逐族只留最高位**，
    任一族最高位 ≥2 ⇒ 统一剔 `solo`。
    """
    resolve = profiles._resolve_subject_counts

    # 旧实现整段跳过的那格
    assert resolve("2boys, solo, low angle") == "2boys, low angle"
    # 旧实现完全不归一的跨族格
    assert resolve("1girl, 2boys, solo, low angle") == "1girl, 2boys, low angle"
    # 两族各留最高位（跨族**不相消**：`1girl, 2boys` 是合法阵容）
    assert resolve("1boy, 2boys, 1girl, low angle") == "2boys, 1girl, low angle"
    # 零回归：单人帧 / 无计数词 ⇒ 逐字节不动
    assert resolve("1girl, solo, low angle") == "1girl, solo, low angle"
    assert resolve("low angle, rim lighting") == "low angle, rim lighting"


def test_第46刀_人数词按性别组成且宁缺勿猜():
    """③ 兜底的性别计数词（纯函数）：全可解析才写具体族，有未知 ⇒ 空串（调用方转中性措辞）。"""
    words = profiles._subject_count_words

    assert words(["女", "女"]) == "2girls"
    assert words(["女"]) == "1girl"
    assert words(["男", "女"]) == "1girl, 1boy"
    assert words(["女", "男", "男"]) == "1girl, 2boys"
    assert words(["男", "男"]) == "2boys"
    # 未知 / 空 ⇒ 空串（**不猜**）
    assert words(["女", ""]) == ""
    assert words([]) == ""


def test_第46刀_逐主体性别与画面主体名单同长同序():
    """`_contract_subject_genders` 必须与 `_contract_subject_names` **严格对齐**（缺名 ⇒ 空串）。"""
    scene = {
        "narrative": "……", "rating": "nsfw", "actors": ["明澜", "泰宇老师"],
        "subject_genders": {"明澜": "女", "泰宇老师": "男", "旁人": "女"},
    }
    assert profiles._contract_subject_names(scene) == ["明澜", "泰宇老师"]
    assert profiles._contract_subject_genders(scene) == ["女", "男"]

    # 缺键 / 类型不符 ⇒ 全空串（老调用方零回归）
    assert profiles._contract_subject_genders({"actors": ["明澜"]}) == [""]
    assert profiles._contract_subject_genders(
        {"actors": ["明澜"], "subject_genders": ["女"]},
    ) == [""]
    # 第一人称：叙事者已从名单剔掉 ⇒ 性别表也自然不包含他
    first = {
        "actors": ["洛渊", "明澜", "清夏"], "viewpoint": "first_person", "narrator": "洛渊",
        "subject_genders": {"洛渊": "男", "明澜": "女", "清夏": "女"},
    }
    assert profiles._contract_subject_genders(first) == ["女", "女"]


def test_第31刀_单人帧的人数词逐字节不动():
    """⚠ 零回归锁：没有多人计数词时（单人定格帧），`1girl, solo` 必须原样保留。"""
    raw = _anima_raw(chr(10).join((
        "1girl, solo, red dress, low angle, rim lighting, close-up",
        "A lone adult woman kneels in a warm room.",
    )))

    tags = profiles._normalize("anima_tags", raw, _anima_场景(actors=["明澜"])).splitlines()[0]

    assert "1girl" in tags.split(", ")
    assert "solo" in tags.split(", ")


def test_第31刀_回眸媚态事实有出处才触发且落进文段():
    """④ 用户实锤「回头妩媚勾引的看向镜头的神情没有在文段环节表示出来」。
    源文有出处（`回头看向我` / `回头望来的明澜和清夏`）⇒ 属「有出处没落实」。
    产出走**名词短语**形态 ⇒ 落 `depicted with` 状态槽，能真正进第二行。"""
    scene = _anima_场景(narrative="清夏回头看向我，眼神妩媚。")
    fact = "a coquettish come-hither look directed back over her shoulder"

    assert fact in profiles._scene_action_tags(scene)
    prompt = chr(10).join((
        "masterpiece, best quality, 1girl, red dress, low angle, rim lighting, close-up",
        "A lone adult woman kneels in a warm room under directional light.",
    ))

    repaired, _ledger = profiles.complete_field_coverage("anima_tags", prompt, scene)
    _tags_line, prose_line = repaired.splitlines()[:2]

    assert fact in prose_line


def test_第31刀_孤立妩媚不得凭空补神情():
    """⚠ 反向锁（第 22 刀同族）：没有回眸/媚眼语境时，不得凭空补神态事实。"""
    scene = _anima_场景(narrative="她穿着一身妩媚的红裙站在窗边。")

    assert "a coquettish come-hither look directed back over her shoulder" not in (
        profiles._scene_action_tags(scene)
    )


def test_视线口径_按剧情写不得强制指向叙事者():
    """2026-09-22 用户纠正第 31／33 刀：**视线方向由剧情决定**，人称只决定「翻译方向」。

    - 剧情**没写**某人看向叙事者 ⇒ 不得让角色看向主人公／镜头（**不默认、不强制**）；
    - 剧情**写了**「看向我／注视我／回眸」⇒ 才写：第三人称→指向**主人公本人**、
      第一人称→指向**镜头**（＝叙事者眼睛，第 51 刀 FP6 的等价）。
    ⚠ 身体朝向仍按画面事实（第 33 刀，见
    `test_第33刀_视角条款把背向式姿势的身体朝向交回画面事实`）。
    """
    third = profiles._viewpoint_clause({"viewpoint": "third_person"})
    first = profiles._viewpoint_clause({"viewpoint": "first_person"})

    # 两条都改成「按本轮画面事实写」＋「不得默认或强制」
    assert "视线方向按本轮画面事实写" in third
    assert "视线方向按本轮画面事实写" in first
    assert "不得默认或强制" in third and "不得默认或强制" in first
    # 旧的「一律指向」强制句必须消失
    assert "抬眸）指向叙事者本人" not in third
    assert "视线方向**指向**镜头" not in first
    # 有出处时才翻译：第三人称→叙事者本人；第一人称→镜头
    assert "指向叙事者本人" in third
    assert "回望" in first and "镜头" in first
    # 不得把方向凭空交给镜头（第三人称）
    assert "不得凭空用 toward the camera" in third
    # 第一人称仍禁把叙事者写成画面里的第三方人物
    assert "不得把叙事者另写成画面里的第三方人物" in first


def test_第31刀_视角缺失时提示词逐字节不变():
    """⚠ 零回归锁：`viewpoint` 缺失/非法 ⇒ 条款为空串，三档提示词等于旧行为。"""
    base = profiles._system("anima_tags", {"rating": "nsfw"})
    illegal = profiles._system("anima_tags", {"rating": "nsfw", "viewpoint": "auto"})

    assert base == illegal
    assert "视线与朝向" not in base


def test_第31刀_兜底路径不追加同部位已写动作():
    """③ 后半：第 29 刀的同部位闸接入兜底路径。判据是**逐 tag 内**「部位＋动词」共现，
    不是整串共现 —— 否则 `kneeling, soft surface` 这类不相干组合会把体位词误吞掉。"""
    fact = "both hands spreading her buttocks apart"

    assert profiles._tag_already_actions_part(
        "both hands gripping and pulling apart their own buttocks, low angle", fact,
    )
    assert not profiles._tag_already_actions_part("kneeling, soft surface", fact)
    assert not profiles._tag_already_actions_part("", fact)


# ── 兜底波动归因的两处确定性收口（同属第 31 刀）──────────────────────────────

def test_第31刀_JSON字符串裸换行经补救通道可解析():
    """真机 `L2·单人锚点[63]`（anima）首轮＋repair 两轮 raw 都是**合法形状**的 JSON，唯一毛病是
    `content` 字符串里带了**未转义的真实换行** ⇒ `json.loads` 抛 ⇒ `_json_object` 返回 {} ⇒
    掉进「非 JSON」分支（首行变成 `{`）⇒ 两行结构判据级联全红 ⇒ 白烧一次 repair 再掉兜底。
    归因结论：这一格**不是采样波动**，是解析接缝。"""
    broken = (
        '{"visual_hook": "a mirrored V-shaped framing turning the two backs into one diagonal",'
        ' "primary_focus": "the two raised hips",'
        ' "supporting_elements": ["one directional light"],'
        ' "content": "1girl, red dress, low angle,' + chr(10) + 'close-up"}'
    )

    value = profiles._json_object(broken)

    assert value, "裸换行必须走补救通道解析出来"
    assert chr(10) in str(value["content"])
    assert profiles._anima_contract_errors(broken) != ["必须输出包含艺术决策字段的JSON对象"]


def test_第31刀_JSON补救通道不放宽其他残破形状():
    """⚠ 反向锁：补救只治「字符串内裸控制字符」。尾逗号这类形状照旧 fail-closed 返回 {}，
    否则等于放宽结构约束、把「模型没按协议写」掩盖掉。"""
    for still_broken in (
        '{"visual_hook": "x", "primary_focus": "y",}',
        '{"visual_hook": "x" "primary_focus": "y"}',
        "{'visual_hook': 'x'}",
    ):
        assert profiles._json_object(still_broken) == {}, still_broken


def test_第31刀_JSON合法输入逐字节不变():
    valid = json.dumps({"visual_hook": "x", "content": "a" + chr(10) + "b"})

    assert profiles._json_object(valid) == json.loads(valid)


def test_第31刀_镜面闸收裸名词tag与连字符定语():
    r"""用户实锤两处漏判：① 裸名词 tag `wall mirror reflection` 无限定词 ⇒ 旧式 `det + …` 整条
    不入闸；② `a full-length mirror …` 的连字符让 `(?:\w+\s+)` 跨不过去。定案：限定词改可选、
    词形放宽 `[\w-]+` —— 按「漏＝编造」优先于「多＝白跑一轮」的红线口径。"""
    scene = {"profile": "natural_language", "rating": "nsfw", "narrative": "两名女子并肩跪着。"}

    for text in (
        "wall mirror reflection, low angle, 2girls, detailed background",
        "a full-length mirror catches a blurred reflection of her face.",
        "She kneels beside a wall mirror that catches a blurred reflection.",
    ):
        errors = profiles._errors("natural_language", text, scene)
        assert any("视觉装置" in e for e in errors), (text, errors)
    for text in (
        "The primary adult character on the right mirrors the same pose.",
        "Their hips mirror each other while the two of them kneel side by side.",
        "The black lacquer lid acts as a dark mirror on the chest.",
    ):
        errors = profiles._errors("natural_language", text, scene)
        assert not any("视觉装置" in e for e in errors), (text, errors)


def test_第31刀_镜面定语误报是已知取舍():
    """⚠ 特性锁：`a mirror pose`（mirror 作**定语**）在词面上与裸名词真串 `a wall mirror
    reflection` **完全同形**。要治它只能给 mirror 的接续名词开槽（＝禁列禁词表，红线）或要求
    后接谓词/介词（＝掉召回）。按红线「宁可白跑一轮 repair，不可放走编造镜面」⇒ **刻意保留**。
    本锁把它钉成已知取舍：若哪天变绿，说明有人收紧了判据，**必须回来先复核召回面**。"""
    scene = {"profile": "natural_language", "rating": "nsfw", "narrative": "两名女子并肩跪着。"}

    errors = profiles._errors(
        "natural_language", "The composition reads as a mirror pose with her hips raised.", scene,
    )

    assert any("视觉装置" in e for e in errors), "误报被意外治好 ⇒ 先复核召回面再改这条锁"


# ---------------------------------------------------------------------------
# 第 32 刀（2026-09-21 用户实锤）：兜底**逐人分述**的名单必须与契约同源
#
# 真机现场（`D:\pytest-tmp\i30` · L3·NSFW多人 / anima_tags 兜底稿）：
#   取材窗口解析出**在场 3 人**（清夏 / 明澜 / 泰宇老师＝叙事者），判据 `frame_subjects`
#   只判**画面主体 2 人** ⇒ 契约 `_contract_subject_names` = 2。但兜底分述原先按 `actors`
#   逐人写 ⇒ 多出第三条 `An additional adult character at the center of the frame is present
#   in frame.`。用户原话：「tag 都没有出现第三人…那你**不该出现第三方人物**，而且就算出现
#   第三方人物，那你把主角放在中央，那不是**遮挡**了两名女主角翘起臀部并掰开臀部的动作」。
#   同稿的人数措辞却是 `The two adult characters' …`（来自 `_contract_subject_names`）
#   ⇒ **稿内自相矛盾**：写了 3 个人、却说 two。
#
# 这正是红线 23（优化项⑥）声称已消除的「双口径」在**逐人枚举**这一段没真消——
# 当时统一的只是「人数措辞」与「兜底是否走多人分支」两处。
#
# ⚠ **实施纪律（务必别改成「名单全换成契约」就完事）**：句级归属**仍必须按在场全集**做。
#   否则点名第三人的句子会因「不在输出名单里」被判成无名句，紧跟的**代词句**就被就近误配给
#   在场女性（`泰宇老师站在床边。` + `他把手指抽了出来。` ⇒ 女主角吃到 `withdrawing the fingers`）。
#   正确形态＝「**归因用全集、输出收敛到契约**」。
# ---------------------------------------------------------------------------


def test_第32刀_判据本帧主体两人时兜底分述只列两人():
    """真机 L3：在场 3 人、画面主体 2 人 ⇒ 兜底分述必须**只写 2 条**。"""
    scene = _多人动作场景(
        "\n\n".join([
            "她把双手贴到臀肉上，小心翼翼地掰开屁股。",
            "清夏也掰开臀肉，连滴答淌水的小穴和后庭都露了出来。",
            "两侧同时献上小穴和后庭，争着要他插进来，屁股轻轻晃着。",
        ]),
        ["清夏", "明澜", "泰宇老师"],
        frame_subjects=["清夏", "明澜"],
    )

    sentences = profiles._fallback_multi_actor_sentences(scene)

    assert len(sentences) == 2, sentences
    assert not any("additional" in sentence for sentence in sentences), sentences
    assert not any("at the center of the frame" in sentence for sentence in sentences), sentences


def test_第32刀_不在画面的第三人其代词句不得误配给在场角色():
    """⚠ 反向锁：把输出名单收敛到契约主体时，**归因仍按在场全集**——
    否则 `他`（＝叙事者）的代词句会被就近塞给在场的女主角（第 21/25 刀跨句串味同族）。"""
    scene = _多人动作场景(
        "\n\n".join([
            "清夏掰开臀肉，露出滴答淌水的小穴。",
            "泰宇老师站在床边。",
            "他把手指抽了出来。",
        ]),
        ["清夏", "明澜", "泰宇老师"],
        frame_subjects=["清夏", "明澜"],
    )

    details = {name: actions for name, _facts, actions in profiles._actor_visual_details(scene)}
    sentences = " ".join(profiles._multi_actor_sentences(scene))

    assert "泰宇老师" not in details, "输出名单必须收敛到画面主体"
    assert "withdrawing the fingers" not in sentences, "叙事者的代词句不得落到女主角名下"


def test_第32刀_无正向证据时逐人分述逐字节不变():
    """零回归前提：`subjects` / `frame_subjects` 都缺 ⇒ 契约退回 `actors`
    ⇒ 本刀对「无正向证据」的帧**零影响**（该写第三条的还是第三条）。"""
    scene = _多人动作场景(_L3_代词句窗口, ["明澜", "清夏", "泰宇老师"])

    sentences = profiles._multi_actor_sentences(scene)

    assert len(sentences) == 3, sentences
    assert sentences[2].startswith("An additional adult character"), sentences[2]


def test_第32刀_判据也说三人时兜底照旧三条():
    """受保护用例：**真三人帧**（判据也说 3 人）不得被本刀误缩成两条。"""
    scene = _多人动作场景(
        _L3_代词句窗口, ["明澜", "清夏", "泰宇老师"],
        frame_subjects=["明澜", "清夏", "泰宇老师"],
    )

    sentences = profiles._fallback_multi_actor_sentences(scene)

    assert len(sentences) == 3, sentences


# ---------------------------------------------------------------------------
# 第 33 刀（2026-09-21 · 真机 i33 跑批后的收尾刀，全部按真机 raw 定案）
#   ① anima 的 `content` **没有内部句点** ⇒ 旧实现三条切分路径全拿不到 prose ⇒ 输出退化成
#      1 行 ⇒「必须正好两行」三连判死 ⇒ 掉词表模板，把模型 1715/1826 字的真实画面全数丢掉。
#      两种真机形态：`tags ; 散文句`（L3·单人锚点[386]）与**纯逗号短语**（L1·NSFW单人）。
#   ② 模型按规格把四字段写全、只是**没加花括号**（字段式回复）⇒ 旧实现 `_json_object` 返回 {}
#      ⇒ 整段原文被当 tags 吞进首行（该格首行 2702 字）、而结构判据只看「两行 + ≥6 tags」
#      ⇒ **一条格式红都不报** ⇒ patched 交付 4833 字半 JSON 残留（L3·NSFW多人 tp）。
#   ③ niji 四段：内容段末尾统一 `", "`（用户口径「保持良好的习惯」）。
#   ④ 补丁路径原先**绕过装置出处闸** ⇒ 凭空镜面随补丁交付（红线 22）。
#   ⑤ 视角条款把**身体朝向**一刀切钉成「指向叙事者」⇒ 背向式（撅臀掰开）姿势被写成
#      「面向 + 跪着」，空间关系读成面对面（L3·NSFW多人 natural_language）。
# ---------------------------------------------------------------------------

_字段式回复 = (
    "visual_hook: a low angle pools the light across her shoulders and leads the eye inward.\n\n"
    "primary_focus: her own hands spreading her cheeks apart.\n\n"
    'supporting_elements: ["a soft glow behind her", "creased sheets beneath her knees"]\n\n'
    'content: "two adult women kneeling side by side, both pulling their own cheeks apart, '
    'glistening skin and flushed pink tones. The two women present themselves side by side '
    'for the standing figure, their backs arched and their glances meeting each other."'
)


def test_第33刀_字段式回复不带花括号也按规格解析():
    """② `字段: 值` 四字段齐全 ⇒ 认成等价对象（与 `{}` 形态**结构等价**）。"""
    value = profiles._labelled_fields_object(_字段式回复)

    assert sorted(value) == ["content", "primary_focus", "supporting_elements", "visual_hook"]
    assert isinstance(value["supporting_elements"], list), value["supporting_elements"]
    assert len(value["supporting_elements"]) == 2
    assert not value["content"].startswith('"') and not value["content"].endswith('"')
    assert not value["visual_hook"].startswith('"')
    assert profiles._anima_contract_errors(_字段式回复) == []


def test_第33刀_字段式回复缺字段时仍然failclosed():
    """准入必须窄：少一个规格字段 ⇒ 退回 `{}` ⇒ 与旧行为逐字节相同。"""
    broken = "\n".join(
        line for line in _字段式回复.splitlines() if not line.startswith("primary_focus"))

    assert profiles._labelled_fields_object(broken) == {}
    assert profiles._anima_contract_errors(broken) == ["必须输出包含艺术决策字段的JSON对象"]


def test_第33刀_普通tags行不得被字段式解析误认():
    tags = ("masterpiece, best quality, 1girl, long black hair, crimson eyes, a mirror in the room, "
            "standing, warm light, detailed background")

    assert profiles._labelled_fields_object(tags) == {}
    assert profiles._json_object(tags) == {}


def test_第33刀_字段式回复不得被当成tags吞进首行():
    """② 真机实锤：整段字段式原文进首行 ⇒ 交付半 JSON 残留。修后首行只能是 tags。"""
    prompt = profiles._normalize("anima_tags", _字段式回复, _scene())
    lines = prompt.splitlines()

    assert len(lines) == 2, lines
    for label in ("visual_hook", "primary_focus", "supporting_elements"):
        assert label not in prompt, prompt
    assert len([tag for tag in lines[0].split(",") if tag.strip()]) >= 6
    assert re.search(r"^[A-Za-z][^.?!]{24,}[.?!]", lines[1]), lines[1]


def test_第33刀_content用分号分隔tags与画面句时两行各得其所():
    """① 真机 L3·单人锚点[386]：`1girl, … ; The primary adult character …`。"""
    content = (
        "1girl, adult female, standing, back arched, buttocks thrust toward the camera, "
        "plump round buttocks, bare ass, soft flesh, no panties, from behind, pov; "
        "The primary adult character bends over with her back arched, her full buttocks pushed back "
        "toward the camera while she glances over her shoulder into the lens with an inviting gaze."
    )
    prompt = profiles._normalize("anima_tags", _anima_json(content), _scene())
    lines = prompt.splitlines()

    assert len(lines) == 2, lines
    assert "1girl" in lines[0] and "adult female" in lines[0]
    assert lines[1].startswith("The primary adult character bends over"), lines[1]
    assert "adult female" not in lines[1]
    assert not profiles._body_errors("anima_tags", prompt)


def test_第33刀_content为纯逗号短语无句点时仍须出两行():
    """① 真机 L1·NSFW单人：`content` 整个是一个句点都没有的逗号短语。"""
    content = (
        "close-up of a naked adult female character, her plump buttocks pressed against a bulletin board, "
        "her body trembling and covered in sweat, her hands weakly gripping the edge of the board, "
        "dramatic lighting, cinematic composition, anime style, 3:4 aspect ratio"
    )
    prompt = profiles._normalize("anima_tags", _anima_json(content), _scene())
    lines = prompt.splitlines()

    assert len(lines) == 2, lines
    assert lines[1].endswith("."), lines[1]
    assert not profiles._body_errors("anima_tags", prompt)


def test_第33刀_niji内容段末尾统一补逗号而参数段不动():
    """③ 用户口径：段与段的末尾加上 `", "`；`--` 参数段是 niji 参数串，不得加。"""
    raw = json.dumps({
        "subject": "a woman kneeling with her back arched",
        "style": "anime style, cel shading, warm palette",
        "additions": "low angle, soft rim light, shallow depth of field",
        "suffix": "--ar 4:3 --niji 6",
    })
    lines = profiles._normalize("niji_sections", raw, _scene()).splitlines()

    assert len(lines) == 4, lines
    assert lines[0].endswith(", ") and lines[1].endswith(", ") and lines[2].endswith(", ")
    assert lines[3] == "--ar 4:3 --niji 6"


def test_niji参数段粘连时补空格并摘掉段首逗号():
    """2026-10-30 用户口径：第四段以 `--` 起头、与前三段空白分隔，每个 `--` 前必须是空格。"""
    raw = json.dumps({
        "subject": "a woman standing",
        "style": "anime illustration",
        "additions": "rim light",
        "suffix": ",--s 200--c 20 --no watermark, signature",
    })
    lines = profiles._normalize("niji_sections", raw, _scene()).splitlines()

    assert len(lines) == 4, lines
    assert lines[2].endswith(", "), lines[2]
    assert lines[3] == "--s 200 --c 20 --no watermark, signature", lines[3]


def test_niji档后缀参数口径写清默认值与推荐区间():
    system = profiles._NIJI_SYSTEM
    for probe in (
        "--s（--stylize）风格化强度", "200–600 为最佳，默认 200",
        "--c（--chaos）随机度", "建议 10–30，默认 20",
        "--sref 视觉风格编号", "除非用户明确提供，否则不写",
        "--sw 风格权重", "800–1000 强力锁定",
        "--no 排除元素", "--style raw 关闭 AI 自动美学处理",
        "每个 `--` 之前都必须是空格",
    ):
        assert probe in system, probe


def test_第33刀_词表兜底的niji四段末尾同样补逗号():
    """③ 同一口径：**词表兜底稿**也是 niji 四段 ⇒ `", "` 收尾必须一致。

    真机 i34 `L3·单人锚点[379]` 掉兜底时，兜底三段末尾没有 `", "`（只有 LLM 路径走
    `_niji_sections_join`）⇒ 同一档「合格稿有、兜底稿没有」自相矛盾。
    """
    lines = profiles._niji_scene_fallback(_scene()).splitlines()

    assert len(lines) == 4, lines
    assert lines[0].endswith(", ") and lines[1].endswith(", ") and lines[2].endswith(", ")
    assert lines[3].startswith("--ar "), lines[3]
    assert not lines[3].endswith(", "), lines[3]


def test_第33刀_补丁路径摘掉凭空装置后交付并记账():
    """④ 真机 fp anima：凭空镜面原样随补丁交付。修后 ⇒ 摘掉装置提及再交付。"""
    scene = _scene("nsfw")
    raw = (
        "masterpiece, best quality, 1girl, buttocks, mirror reflection, standing, warm light, "
        "detailed background,\n"
        "She kneels in the room with her buttocks raised, her own hands spreading them apart. "
        "A large mirror in front of her catches her reflection and shows her front to the viewer."
    )

    def generate(system, user):
        return raw

    diagnostics = {}
    out = profiles.generate("anima_tags", scene, generate, diagnostics)

    assert diagnostics["strategy"] == "patched", diagnostics
    assert diagnostics.get("patched_device_stripped"), diagnostics
    assert "mirror" not in out.lower(), out
    assert profiles._unsourced_visual_device_errors(out, scene) == []


def test_第33刀_摘不掉凭空装置时补丁必须作废():
    """④ 反向锁：整段散文都靠凭空装置立着 ⇒ 摘不动 ⇒ 只能作废，**不得**原样放行（红线 22）。"""
    scene = _scene("nsfw")
    prompt = (
        "masterpiece, best quality, 1girl, buttocks, standing, warm light, detailed background,\n"
        "She kneels facing a large mirror that catches her reflection. The mirror shows her spread "
        "body frontally to the viewer. Her eyes flick sideways toward the mirror."
    )
    pruned = profiles._drop_unsourced_device_mentions("anima_tags", prompt, scene)

    assert pruned.split("\n")[1].strip() == "", pruned
    assert profiles._body_errors("anima_tags", pruned) != []
    # 无论补丁是「作废」还是「摘干净后交付」，交付面都不得残留该装置。
    patched = profiles._patch_failed_prompt("anima_tags", prompt, scene)
    assert profiles._unsourced_visual_device_errors(patched, scene) == []


def test_第33刀_两轮都凭空装置的帧最终不得交付该装置():
    """④ 端到端不变量：同一份含凭空装置的稿两轮都回同样内容 ⇒ 交付里不得出现该装置。"""
    scene = _scene("nsfw")
    raw = (
        "masterpiece, best quality, 1girl, buttocks, mirror reflection, standing, warm light, "
        "detailed background,\n"
        "She kneels facing a large mirror that catches her reflection. The mirror shows her spread "
        "body frontally to the viewer. Her eyes flick sideways toward the mirror."
    )

    def generate(system, user):
        return raw

    diagnostics = {}
    out = profiles.generate("anima_tags", scene, generate, diagnostics)

    assert "mirror" not in out.lower(), out
    assert profiles._unsourced_visual_device_errors(out, scene) == []
    assert diagnostics["strategy"] in ("patched", "fallback"), diagnostics


def test_第33刀_视角条款把背向式姿势的身体朝向交回画面事实():
    """⑤ 真机 L3·NSFW多人 natural：两名**背向**撅臀的角色被写成「面向 + 跪着」。
    定案＝视线归叙事者/镜头，**身体朝向按画面事实**（背向式姿势＝背对）。"""
    third = profiles._viewpoint_clause({"viewpoint": "third_person"})
    first = profiles._viewpoint_clause({"viewpoint": "first_person"})

    assert "身体朝向按画面事实写" in third
    assert "背对叙事者本人" in third
    assert "面向叙事者" in third and "跪在他面前" in third
    assert "掰开臀瓣朝向哪一侧" not in third, "旧的一刀切口径必须消失"
    assert "身体朝向按画面事实写" in first
    assert "背对镜头" in first


def test_第33刀_无viewpoint时视角条款逐字节不出现():
    """零回归锁：`viewpoint` 缺失／非法 ⇒ 空串（三档 system prompt 逐字节不变）。"""
    assert profiles._viewpoint_clause({}) == ""
    assert profiles._viewpoint_clause({"viewpoint": "auto"}) == ""
    assert profiles._viewpoint_clause({"viewpoint": "first_person", "narrator": "甲"}).startswith(
        "【视角·第一人称】")


def test_第42刀_第一人称条款必须认出第三人称叙述的主人公():
    """C（2026-09-22 用户实锤「手选第一人称，主人公仍在画面内」）。

    第一人称的**数据层**保护（`filter_anchor_subjects`／`_strip_narrator_from_model_view`／
    `_contract_subject_names`）全部挂在 `narrator` 上 ⇒ 设置为空时集体空转，只剩本条款在挡。

    ⚠ **2026-09-22 再纠正（真机复现）**：第 42 刀原把身份判据落成「看**叙述人称**『我』、
    **不看名字**」——该规则在**第三人称叙述**的正文上**整体失效**：真机 `illustration.request`
    （18:26:23）手选第一人称生效（`source=override`），但该轮正文是第三人称、点名主人公
    「洛渊」10 次、「他」8 次、**一个「我」都没有** ⇒ 模型读到「这不是第一人称」⇒ 交付稿英文
    正文写出 `the shoulder of the man beside her … his inner robe … the man's lower abdomen`
    （把主人公画成画面里的一个男人）。

    用户定案：「**文段判断机械做不了，语境理解得靠 LLM**」⇒ 条款改成：
    ① 人称由**用户手选**确定，**不得据正文叙述人称推翻**；
    ② 正文可能是**第三人称点名主人公**，**那仍是第一人称**、主人公＝镜头；
    ③ 请 LLM **按语境**认出他。⚠ 零回归锁不变。"""
    clause = profiles._viewpoint_clause({"viewpoint": "first_person"})

    assert "手选" in clause and "不得据正文的叙述人称推翻" in clause
    assert "第三人称" in clause and "仍然是第一人称" in clause
    assert "按语境" in clause
    assert "无论他叫什么" in clause
    # 身份判据不再依赖任何设置 ⇒ 无 narrator 也能指定「谁是叙事者」
    assert "不入画" in clause


def test_第42刀_无narrator时条款仍点得出叙事者身份():
    """可用性锁：`narrator` 为空（真机默认）时，条款不得退化成无法识别的泛称。"""
    no_name = profiles._viewpoint_clause({"viewpoint": "first_person"})
    named = profiles._viewpoint_clause({"viewpoint": "first_person", "narrator": "甲"})

    assert "叙述人称" in no_name and "无论他叫什么" in no_name
    assert "叙事者（甲）" in named
    # 有名字时同样带身份判据（两档只差称呼，判据同一份）
    assert "叙述人称" in named and "无论他叫什么" in named


# ---------------------------------------------------------------------------
# 第 43 刀（2026-09-22 用户实锤）：第一人称「叙事者局部肢体按剧情入画」被杀掉了
#
# 真机现场（slot -46 · anima_tags · 手选第一人称）：正文写了「那条肉棒从单衣下摆里挣出来…
# 命中她鼻梁以下的整张脸。滚烫的柱身拍在她颧骨、鼻尖和唇上」，成稿却只有 `1girl, solo…`。
# `_viewpoint_clause` 的「身体局部按事实入画」条款还在，但确定性通道两处同时断：
#   ① `_scene_contact_tags` 的唯一调用点 `_actor_visual_details` 在 `len(scope) < 2` 早退，
#      第一人称下画面主体只剩女主 ⇒ **单主体帧根本没有这条通道**（唯一消费方
#      `_multi_actor_sentences` 同样只在 ≥2 主体时产出）；
#   ② 既有接触表只收「手 × 臀/腰/私处」，且要求句内出现第一人称「我」——真机正文是
#      「那条肉棒…命中她鼻梁以下的整张脸」（主语是器官、叙事者是名字）⇒ 连句级门槛都过不去。
# ---------------------------------------------------------------------------
def _第一人称局部场景(**overrides):
    # ⚠ 用**真机原句**当夹具：第二句里的「龟头**顶**端…从她**脸**颊一直挂到嘴**角**」
    #   曾被「同句三元组共现」的宽松判据一次性点着「压脸」「口交」两条规则
    #   ⇒ 产出正文里根本没有的动作（凭空装置）。只判同句共现的版本会在这条夹具上红。
    scene = {
        "viewpoint": "first_person",
        "subjects": [{"name": "沈映澜", "description": "silver hair, fox ears"}],
        "actors": ["沈映澜"],
        "narrative": (
            "那条肉棒从单衣下摆里挣出来，裹着的那层布被挑开，青筋暴起的一整根直挺挺甩上来，"
            "命中她鼻梁以下的整张脸。滚烫的柱身拍在她颧骨、鼻尖和唇上，龟头顶端撞过眼罩下沿，"
            "留下一道黏腻的阳元浊痕，从她脸颊一直挂到嘴角。"
        ),
    }
    scene.update(overrides)
    return scene


def test_第43刀_第一人称解析出叙事者局部入画事实_其余档位零回归():
    scene = _第一人称局部场景()
    facts = profiles._narrator_limb_facts(scene)
    # 真机正文只写了「拍在脸上」，就只许产出这一条
    assert facts == ["an erect penis slapping her face"]
    assert "an erect penis thrusting into her mouth" not in facts, "「龟头顶端」的顶不得判成口交"
    assert "an erect penis pressing against her face" not in facts, "同句共现≠接触，不得虚报压脸"
    # 零回归锁：`viewpoint` 缺失 / 第三人称 ⇒ 空表
    assert profiles._narrator_limb_facts({**scene, "viewpoint": ""}) == []
    assert profiles._narrator_limb_facts({**scene, "viewpoint": "third_person"}) == []
    # 无画面主体 ⇒ 没有归属对象，不产
    assert profiles._narrator_limb_facts({**scene, "subjects": [], "actors": []}) == []
    # 只有器官、没有接触动作/被触部位 ⇒ 不产（第 22 刀同族：无出处不入画）
    assert profiles._narrator_limb_facts(
        {**scene, "narrative": "那条肉棒从单衣下摆里挣出来。"}) == []
    # 邻接判据：动词与其宾语部位隔着远处另一个部位时不得误配（器官…顶…远远的「脸」）
    assert profiles._narrator_limb_facts(
        {**scene, "narrative": "龟头顶端撞过眼罩下沿，留下一道浊痕，从她脸颊挂到嘴角。"}) == []


def test_第43刀_第一人称条款点明下体局部与入画事实来源():
    clause = profiles._viewpoint_clause({"viewpoint": "first_person"})
    assert "下体" in clause and "男根" in clause
    assert "肉棒拍在她脸上" in clause
    assert "叙事者局部入画事实" in clause, "条款必须点出载荷里那行事实的出处"


def test_第51刀_FP6_接触镜头条款():
    """FP6（2026-09-22 登记）：第一人称下「看向/亲吻/接触主人公」＝「看向/亲吻/接触镜头」。

    条款必须显式给出来，且第三人称不掺此条款（第三人称下主人公是画面里的真人）。"""
    first = profiles._viewpoint_clause({"viewpoint": "first_person"})
    assert "接触镜头" in first
    assert "看向/亲吻/接触" in first
    assert "镜头就是" in first, "必须点明『镜头即叙事者眼睛』的等价关系"
    third = profiles._viewpoint_clause({"viewpoint": "third_person"})
    assert "接触镜头" not in third


def test_第51刀_人称单一真源_消费点一致剔除叙事者():
    """唯一性锁（第 51 刀，修 D1）：`scene_spec` 一旦写入 `narrator`，6 处消费点必须一致，
    不得出现「某点把叙事者当画面主体、另一点剔除」的分裂。

    真机症状就是分裂——`_strip_narrator_from_model_view` 把甲从载荷剔掉，但
    `_contract_subject_names` 仍把甲算进主体数 ⇒ 成稿多画一个人、女主服装被绑到甲身上。"""
    scene = {"viewpoint": "first_person", "narrator": "甲", "actors": ["甲", "乙"]}
    # ① 主体数：剔甲
    assert profiles._contract_subject_names(scene) == ["乙"]
    # ② 模型载荷：剔甲
    model = profiles._strip_narrator_from_model_view(scene)
    assert "甲" not in model.get("actors", [])
    # ③ 数据层判据：叙事者名
    assert profiles._first_person_narrator(scene) == "甲"
    # ④ 第三人称对称：不剔（主人公算一个主体）
    third = {**scene, "viewpoint": "third_person"}
    assert "甲" in profiles._contract_subject_names(third)


def test_第43刀_模型载荷带显式入画事实行且只在第一人称():
    first = profiles._scene_for_model(_第一人称局部场景())
    assert "叙事者局部入画事实" in first["narrative"]
    assert "an erect penis slapping her face" in first["narrative"]
    # 第三人称：叙事者本来就在画面里，走常规事实链 ⇒ 不注入
    third = profiles._scene_for_model(_第一人称局部场景(viewpoint="third_person"))
    assert "叙事者局部入画事实" not in third["narrative"]


def test_第43刀_模型漏写时由字段账本补进成稿且不在状态槽复述成病句():
    scene = _第一人称局部场景()
    prompt = (
        "masterpiece, best quality, 1girl, solo, silver hair, fox ears, kneeling, "
        "close-up on lower face, medium shot, directional light, consistent anatomy.\n"
        "The camera looks down at the primary adult character as she kneels in the wet grass."
    )
    ledger = profiles.prompt_field_ledger(prompt, scene)
    assert ledger["action"]["required"] is True
    assert ledger["action"]["covered"] is False
    assert "an erect penis slapping her face" in ledger["action"]["expected"]

    anima, _ = profiles.complete_field_coverage("anima_tags", prompt, scene)
    assert "an erect penis slapping her face" in anima.splitlines()[0]
    # 病句闸（第 27/29 刀同族）：状态槽不得把叙事者的器官复述给女主
    assert "depicted with an erect penis" not in anima

    natural, _ = profiles.complete_field_coverage(
        "natural_language",
        "A mediaeval stone chamber with one kneeling adult woman in the foreground.",
        scene,
    )
    assert "an erect penis slapping her face" in natural


# ---------------------------------------------------------------------------
# 第 47 刀（2026-09-22 用户口径纠正）：手/臂类「叙事者局部肢体入画」
#
# 用户原话：「肢体例外**不是说洛渊的手这种**，而是**主人公对于画面内容的干涉参与到画面内容**
#   才会显现，比如说**用双手抓住画面角色的巨乳**，或者是**用肉棒拍打画面角色的脸颊**。」
# ⇒ 判据＝「叙事者（主人公）的身体部位作为**施动者**、主动作用于画面主体」，
#   **与文本怎么称呼该部位无关**（喊「我」／喊名字／以部位直接作主语都算）。
# 43 刀只建了**器官类**（器官本身决定归属 ⇒ 无须句级门槛）；手/臂类必须自带三重限定，
# 否则会把**别人的手**算给叙事者。器官类规则本刀逐条不动。
# ---------------------------------------------------------------------------
def _第一人称手类场景(narrative: str) -> dict:
    return {
        "viewpoint": "first_person",
        "subjects": [{"name": "沈映澜", "description": "silver hair, fox ears"}],
        "actors": ["沈映澜"],
        "narrative": narrative,
    }


def test_第47刀_手类局部入画按施动者判定_不看文本怎么称呼():
    facts = profiles._narrator_limb_facts
    # 用户第一例：施动者没标主、且之前没出现第三人称 ⇒ 第一人称叙事里就是「我」做的
    assert facts(_第一人称手类场景("用双手抓住画面角色那对巨乳。")) == ["hands grabbing her breasts"]
    # 写明第一人称 / 以部位直接作主语 ⇒ 同样算
    assert facts(_第一人称手类场景("我双手抓住她的巨乳。")) == ["hands grabbing her breasts"]
    assert facts(_第一人称手类场景("双手托着她的脸颊。")) == ["hands touching her face"]
    # 用户第二例（器官类，43 刀已覆盖）——回归锁：本刀不得改动器官类
    assert facts(_第一人称手类场景("那条肉棒拍打画面角色的脸颊。")) == ["an erect penis slapping her face"]


def test_第47刀_手类三重限定_自己的胸与他人的手不算叙事者():
    facts = profiles._narrator_limb_facts
    # ① 间隙里的「自己的」⇒ 是女主自己的动作，不是叙事者的手
    assert facts(_第一人称手类场景("她双手抓住自己的巨乳。")) == []
    # ② 施动者被第三人称领有（`她的双手`／`她手`）
    assert facts(_第一人称手类场景("她的双手抓住巨乳。")) == []
    # ③ 施动者之前已出现第三人称 ⇒ 画面里已有别人在做，归属不确定（宁漏不编）
    assert facts(_第一人称手类场景("他伸手拍她的脸。")) == []
    assert facts(_第一人称手类场景("她双手捧着巨乳。")) == []
    # ④ **已锁边界**（宁漏不编的反面，显式登记）：同一逗号分句里若**先出现第一人称**，
    #    ③ 仍会放行 ⇒ 手类可能多认一条。若日后收紧，本断言变红＝预期变更，不是回归。
    assert facts(_第一人称手类场景("我抱住她，她伸手拍她的脸。")) == ["hands touching her face"]


def test_第47刀_手类与器官类同走零回归锁与邻接判据():
    facts = profiles._narrator_limb_facts
    scene = _第一人称手类场景("我双手抓住她的巨乳。")
    assert facts({**scene, "viewpoint": ""}) == []
    assert facts({**scene, "viewpoint": "third_person"}) == []
    assert facts({**scene, "subjects": [], "actors": []}) == []
    # 邻接判据（≤10 字、不跨句）在手类同样生效：手在榻沿、胸在远处 ⇒ 不得配成接触
    assert facts(_第一人称手类场景("我双手搭在榻沿上，另一头她的巨乳随着呼吸起伏。")) == []
    # 跨句不得配（句读切开）
    assert facts(_第一人称手类场景("我抬起双手。她的巨乳在灯下起伏。")) == []


def test_第47刀_手的入画事实进动作槽由账本补进成稿且不出物主错配病句():
    scene = _第一人称手类场景("我双手抓住她的巨乳。")
    prompt = (
        "masterpiece, best quality, 1girl, solo, silver hair, fox ears, kneeling, "
        "medium shot, directional light, consistent anatomy.\n"
        "The camera looks down at the primary adult character as she kneels."
    )
    ledger = profiles.prompt_field_ledger(prompt, scene)
    assert ledger["action"]["required"] is True
    assert ledger["action"]["covered"] is False
    assert "hands grabbing her breasts" in ledger["action"]["expected"]

    anima, _ = profiles.complete_field_coverage("anima_tags", prompt, scene)
    assert "hands grabbing her breasts" in anima.splitlines()[0]
    # 病句闸（第 29／31／43 刀同族）：状态槽不得把手复述给女主
    assert "depicted with hands" not in anima


def test_第47刀_牵手_第一人称叙事者手主动握住对方手():
    facts = profiles._narrator_limb_facts
    # 显式第一人称主语
    assert facts(_第一人称手类场景("我牵起她的手。")) == ["hands holding her hand"]
    # 主语隐含（第一人称叙事，未标主即叙事者）
    assert facts(_第一人称手类场景("牵起她的手。")) == ["hands holding her hand"]
    # 手指／指尖同样覆盖
    assert facts(_第一人称手类场景("我握住她的手指。")) == ["hands holding her hand"]
    # 双宾语衔接（动作与对象邻接）
    assert facts(_第一人称手类场景("我双手交握着她的手。")) == ["hands holding her hand"]
    # 第三人称下叙事者本就在画面里，走常规事实链 ⇒ 不产（零回归）
    assert facts({**_第一人称手类场景("我牵起她的手。"), "viewpoint": "third_person"}) == []


def test_第47刀_牵手_反向动作不误配给叙事者():
    facts = profiles._narrator_limb_facts
    # 反向：她牵起我的手 —— 宾语是「我的」而非「她的／他的」⇒ 不中
    assert facts(_第一人称手类场景("她牵起我的手。")) == []
    # 宾语无领有（难判归属）⇒ 宁漏不编
    assert facts(_第一人称手类场景("我牵起手。")) == []
    # 无画面主体 ⇒ 没有归属对象，不产
    assert facts({**_第一人称手类场景("我牵起她的手。"), "subjects": [], "actors": []}) == []
    # 正向样例仍稳定命中（不误进胸/脸分支）
    assert facts(_第一人称手类场景("我牵起她的手。")) == ["hands holding her hand"]


def test_第47刀_牵手事实进首行tag并追加下缘进入限定():
    scene = _第一人称手类场景("我牵起她的手。")
    # 模型载荷显式事实行
    model = profiles._scene_for_model(scene)
    assert "hands holding her hand" in model["narrative"]
    # 首行 tag 经第 65 刀追加「entering from the lower frame edge」
    phrased = profiles._first_person_limb_entry_phrasing(
        "1girl, solo, hands holding her hand", scene)
    assert "entering from the lower frame edge" in phrased
    # 冻结集自动纳入新短语（下游视频链 frame_limb_facts 据此读肢体）
    assert "hands holding her hand" in profiles._NARRATOR_LIMB_FACT_TEXTS


# ---------------------------------------------------------------------------
# 第 47＋ 刀补（2026-11-13 用户实报「重点是模式，选择了第一人称，生成的结果不是」）：
# 上一轮加的牵手规则**动词词干口径不一致** —— `牵`/`挽` 收裸词干（着/住/起全覆盖），
# `握/攥/扣/勾` 只收「住」形 ⇒ 「着」形全漏；`拽/拉/拖/扯` 整族缺失。
# 真机原句（镜5 取材段）：「我**拽**着她的手腕往仓库后面走」⇒ 产不出任何肢体事实
# ⇒ 图片侧无叙事者局部、视频侧无归属说明 ⇒ 手选第一人称却出第三人称观感。
# 30 个动词形实测漏 17 个，本刀把口径统一成裸词干并补齐拉拽族。
# ---------------------------------------------------------------------------
def _第一人称牵手场景(narrative: str) -> dict:
    return {
        "viewpoint": "first_person",
        "subjects": [{"name": "乙", "description": "long hair"}],
        "actors": ["乙"],
        "narrative": narrative,
    }


def test_第47刀_牵手_动词词干口径一致_着形与住形同覆盖():
    facts = profiles._narrator_limb_facts
    # 旧行为：牵/挽 两形都中；握/攥/扣/勾 只有「住」形中、「着」形漏（本刀统一）
    for stem in ("牵", "挽", "握", "攥", "扣", "勾"):
        for aspect in ("着", "住"):
            text = f"我{stem}{aspect}她的手。"
            assert facts(_第一人称牵手场景(text)) == ["hands holding her hand"], text


def test_第47刀_牵手_真机原句拽着手腕产出事实():
    # 真机逐字原句：后半「勾出一道口子」的宾语不是手，不得误命中第二条
    text = (
        "我拽着她的手腕往仓库后面走，裙撑太大，卡在侧门的门框上，"
        "她侧过身挤过去，白纱被木刺勾出一道口子。"
    )
    assert profiles._narrator_limb_facts(_第一人称牵手场景(text)) == [
        "hands holding her hand"
    ]


def test_第47刀_牵手_拉拖扯同族():
    facts = profiles._narrator_limb_facts
    for text in ("我拉着她的手往前走。", "我拖着她的手。", "我扯着她的手腕。"):
        assert facts(_第一人称牵手场景(text)) == ["hands holding her hand"], text


def test_第47刀_牵手_补词干后反向与无宾语仍不命中():
    facts = profiles._narrator_limb_facts
    # 反向动作：宾语是「我的」⇒ 不是叙事者的手主动握对方（宁漏不编）
    assert facts(_第一人称牵手场景("她拽着我的手腕。")) == []
    assert facts(_第一人称牵手场景("她拉着我的手。")) == []
    # 宾语不是手 ⇒ 不属牵手族（不得顺手扩成「碰到任何部位都算」）
    assert facts(_第一人称牵手场景("我拽着她的裙摆。")) == []
    assert facts(_第一人称牵手场景("我拉着她。")) == []
    # 零回归：第三人称 / 无画面主体 ⇒ 空表
    assert facts({**_第一人称牵手场景("我拽着她的手腕。"),
                  "viewpoint": "third_person"}) == []
    assert facts({**_第一人称牵手场景("我拽着她的手腕。"),
                  "subjects": [], "actors": []}) == []
    # 器官类与胸/脸类逐字不动（本刀只改牵手那条）
    assert facts(_第一人称牵手场景("那条肉棒拍打画面角色的脸颊。")) == [
        "an erect penis slapping her face"
    ]
    assert facts(_第一人称牵手场景("我双手抓住她的巨乳。")) == ["hands grabbing her breasts"]


# ---------------------------------------------------------------------------
# 第 71 刀 ② 补（2026-11-13）：「口子」是**破洞**不是嘴。
# 真机：镜5 是走廊全身跟拍镜，「白纱被木刺勾出一道口子」的「口」命中面部接触表
# （负向后顾只挡了 穴/缝/伤/创/裂/门/洞）⇒ 整帧被判「上半身近身帧」
# ⇒ 生产 `build_shot_requests` 的 `first_person_frame_filter` 把白丝袜剔掉。
# 受控实验：「一道口子」→「一道破洞」⇒ upper_frame 由 True 翻 False。
# 与第 56 刀「裸单字＝量词/常用词陷阱」同族，但本表的既定修法是**扩排除面**
# （第 71 刀 ② 已实锤：把裸字整个删掉会丢「压在她唇上」的真召回）。
# ---------------------------------------------------------------------------
def test_第71刀_口子是破洞不是嘴_不锁上半身():
    blob = "走廊里堆着旧箱子，她一手提着裙摆一手扶着墙，白纱被木刺勾出一道口子。"
    assert profiles._view_face_frame(blob) is False
    scene = {
        "viewpoint": "first_person",
        "subjects": [{"name": "乙"}], "actors": ["乙"],
        "narrative": blob,
        "appearance": "乙：暗黄色长发、白色婚纱、白色丝袜",
        "wardrobe": "白色婚纱、白丝袜",
    }
    assert profiles._first_person_upper_frame(scene) is False
    verdict = profiles.first_person_frame_filter(scene)
    assert verdict["applied"] is False
    # 不触发 ⇒ 一个键都不动（零回归锁）
    assert verdict["appearance"] == scene["appearance"]
    assert verdict["wardrobe"] == scene["wardrobe"]


def test_第71刀_口子修正不丢真嘴部召回():
    # 真上半身接触必须仍命中（第 71 刀 ② 的反锁：删裸字会丢这些）
    for blob in ("压在她唇上", "朱唇饱满", "口腔", "口交", "口水", "他吻住她的口"):
        assert profiles._view_face_frame(blob) is True, blob
    # 既有排除面逐条不动
    for blob in ("穴口", "缝口", "伤口", "创口", "裂口", "门口", "洞口", "阴唇"):
        assert profiles._view_face_frame(blob) is False, blob


# ---------------------------------------------------------------------------
# 第 40 刀（2026-09-21 用户实报）：第一人称下模型仍写 `1boy`
#
# 真机现场（`backend/data/logs/agent-trace.jsonl` · `illustration.submitted` ·
# 2026-09-21T21:48:20 · slot 43）：
#   `illustration.request` 明写 `actors: ["星织恋", "谢若冰"]`、`actor_count: 2`
#   ——**叙事者根本不在 `actors` 里**；契约 `_multi_actor_contract_errors` 也只要求 `2girls`。
#   但交付首行是 `…, anime coloring, 2girls, 1boy, male viewer pov, first-person view,
#   no viewer face, …`。`1boy` 与 `male viewer pov` **同现** ⇒ 模型把**不入画的叙事者**
#   （男性）写成了画面里的第 3 个人（用户原话：「除非是第三人称，主角相关的 tag 才可能
#   进入提示词中」）。
#
# 归因（技能 `demiurge-viewpoint-subject-scope` §2 三步）：
#   ① 程序产出？—— `_SUBJECT_COUNT_RE` 只认 `\d+ girls?`，全链**从不产** `Nboy`；37 刀又把
#      性别注入按视角关掉（`agent_agency` 里 `viewpoint_detail["viewpoint"] != "first_person"`
#      才读世界书）⇒ `1boy` 是**模型自写**。
#   ② 不列禁词表（第一人称下画面里**真可能**有别的男性，禁词闸会误杀），改用**客观量数判据**：
#
#   **girls 族计数已占满画面主体名额时，多出来的 boys 族计数词是孤儿** ⇒ 剔除
#   （画面主体已按 37 刀口径剔掉叙事者）：`2girls` 占满 2 个名额 ＋ 模型多写 `1boy` ⇒ 剔 `1boy`。
#   ⚠ 与 31 刀同源（「同一帧只允许一个画面主体数口径」），只是从**族内**（`1girl`+`2girls`）
#     扩到**跨族**（girls 族 + boys 族）。
#   ⚠ 只剔 **boys 族**：girls 族是合同硬要求（`2girls` 不得动、不得升格 `3girls`，31 刀红线）。
#   ⚠ **不是禁词表**：girls 族没占满名额时（`1girl, 1boy`、`2boys, 1girl`、纯男性帧）
#     **原样保留** —— 第一人称下画面里真可能有别的男性。
#   ⚠ 这恰好就是用户口径的**客观形态**——第三人称下叙事者算一个画面主体 ⇒ girls 族占不满
#     名额 ⇒ `1boy` 原样保留。
# ---------------------------------------------------------------------------


def _第40刀_raw(extra: str) -> str:
    return _anima_raw(chr(10).join((
        f"masterpiece, 2girls, {extra}, low angle, rim lighting, close-up",
        "The two adult characters kneel side by side in a warm room.",
    )))


def test_第40刀_第一人称画面主体无男性时不得出现1boy():
    """真机 slot 43：`actors` 两名女性、契约只要求 `2girls`，模型却多写 `1boy`。
    修后 `1boy` 必须消失，**与人数无关的模型 tag 一个都不许丢**（这不是禁词闸）。"""
    scene = _anima_场景(narrator="泰宇老师", viewpoint="first_person")
    tags = profiles._normalize(
        "anima_tags", _第40刀_raw("1boy, male viewer pov, first-person view"), scene,
    ).splitlines()[0]
    entries = tags.split(", ")

    assert "2girls" in entries
    assert "1boy" not in entries
    assert "1boys" not in entries
    for kept in ("male viewer pov", "first-person view", "low angle", "rim lighting", "close-up"):
        assert kept in tags, (kept, tags)
    assert "3girls" not in tags


def test_第40刀_叙事者名未写进scene时闸照样生效():
    """⚠ 真机现场本来就是这个形态：`actors` 只有两名女性、叙事者不在其中 ⇒
    37 刀的「剔叙事者」是 no-op。闸**不得**依赖 `narrator` 是否写进了 scene。"""
    scene = {
        "narrative": "两边同时被掰开。", "rating": "nsfw",
        "actors": ["明澜", "清夏"], "viewpoint": "first_person",
    }
    tags = profiles._normalize("anima_tags", _第40刀_raw("1boy"), scene).splitlines()[0]

    assert "1boy" not in tags.split(", ")
    assert "2girls" in tags.split(", ")


def test_第40刀_第三人称叙事者占主体名额时保留1boy():
    """⚠ 反向锁（用户口径的客观形态）：第三人称下叙事者**是**画面里的一个人 ⇒
    主体数 3、`2girls + 1boy = 3` ⇒ 不溢出 ⇒ `1boy` 原样保留。"""
    scene = {
        "narrative": "他站在两名女子身后。", "rating": "nsfw",
        "actors": ["明澜", "清夏", "泰宇老师"],
        "narrator": "泰宇老师", "viewpoint": "third_person",
    }
    tags = profiles._normalize("anima_tags", _第40刀_raw("1boy"), scene).splitlines()[0]

    assert "1boy" in tags.split(", ")
    assert "2girls" in tags.split(", ")


def test_第40刀_第一人称画面主体含男性时1boy不被误杀():
    """⚠ 反向锁（技能 §2 红线「加禁词闸会误伤合法场景」）：第一人称下画面里**完全可能**
    真有别的男性。主体数 2 ＋ `1girl, 1boy`（总和 2）⇒ 不溢出 ⇒ 保留。"""
    raw = _anima_raw(chr(10).join((
        "masterpiece, 1girl, 1boy, towering adult man, slim adult woman, low angle, rim lighting",
        "An adult man stands behind an adult woman in a warm room.",
    )))
    scene = {
        "narrative": "一名男子站在女子身后。", "rating": "nsfw",
        "actors": ["明澜", "旁观的男子"],
        "narrator": "泰宇老师", "viewpoint": "first_person",
    }
    tags = profiles._normalize("anima_tags", raw, scene).splitlines()[0]

    assert "1boy" in tags.split(", ")
    assert "1girl" in tags.split(", ")


def test_第40刀_单人帧多出的1boy同样剔除():
    """主体数 1（`1girl, solo`）而模型写 `1girl, solo, 1boy` ⇒ 总和 2 > 1 ⇒ 剔 boys。"""
    raw = _anima_raw(chr(10).join((
        "masterpiece, 1girl, solo, 1boy, low angle, rim lighting, close-up",
        "A lone adult woman kneels in a warm room.",
    )))
    tags = profiles._normalize("anima_tags", raw, _anima_场景(actors=["明澜"])).splitlines()[0]
    entries = tags.split(", ")

    assert "1boy" not in entries
    assert "1girl" in entries
    assert "solo" in entries


def test_第40刀_主体数取不到时人数词逐字节不动():
    """零回归锁：`scene` 没有 `actors` / `subjects` / `frame_subjects`（老调用方）
    ⇒ 主体数取不到 ⇒ 闸 no-op。"""
    tags = profiles._normalize(
        "anima_tags", _第40刀_raw("1boy"), {"narrative": "……", "rating": "nsfw"},
    ).splitlines()[0]

    assert "1boy" in tags.split(", ")


def test_第46刀_孤儿闸_无性别只剔boys_有性别对称():
    """判据自检（锁的锁）。

    · **第 40 刀口径**（无逐主体性别）＝只剔 boys 族，girls 族一字不动；
    · **第 46 刀口径**（有逐主体性别）＝**对称**：某族真值为 0 ⇒ 该族计数词整族剔。
    两种口径下**不触发时都逐字节返回原串**。
    """
    drop = profiles._drop_orphan_subject_counts

    # —— 第 40 刀口径（genders 缺省）——
    # 触发：girls 族已占满主体名额 ＋ 行内存在 boys 族 ⇒ 剔 boys
    assert drop("2girls, 1boy, low angle", 2) == "2girls, low angle"
    assert drop("1girl, solo, 1boy, low angle", 1) == "1girl, solo, low angle"
    assert drop("3girls, 1boy, low angle", 3) == "3girls, low angle"  # girls 族一字不动

    # 不触发：girls 族**没占满** ⇒ 第一人称下画面里真有别的男性，不得误杀
    assert drop("2girls, 1boy, low angle", 3) == "2girls, 1boy, low angle"
    assert drop("1girl, 1boy, low angle", 2) == "1girl, 1boy, low angle"
    assert drop("2boys, 1girl, low angle", 2) == "2boys, 1girl, low angle"
    assert drop("1girl, 1boy, 1vs1, low angle", 2) == "1girl, 1boy, 1vs1, low angle"

    # 不触发：没有 boys 族 ⇒ girls 族一律不动（哪怕计数超过主体数，属另一刀的范围）
    assert drop("3girls, low angle", 2) == "3girls, low angle"
    assert drop("2boys, low angle", 2) == "2boys, low angle"

    # 零回归：主体数取不到 ⇒ 逐字节返回
    assert drop("2girls, 1boy, low angle", 0) == "2girls, 1boy, low angle"

    # —— 第 46 刀对称口径（有逐主体性别）——
    # 两女帧写 `1boy` ⇒ boys 真值 0 ⇒ 剔 boys
    assert drop("2girls, 1boy, low angle", 2, ["女", "女"]) == "2girls, low angle"
    # 纯男帧写 `1girl` ⇒ girls 真值 0 ⇒ **剔 girls**（旧口径不许动 girls 族的反向形态）
    assert drop("2boys, 1girl, low angle", 2, ["男", "男"]) == "2boys, low angle"
    # 两族真值都 > 0 ⇒ 不触发（模型可能只是顺序不同）⇒ 逐字节
    assert drop("2girls, 1boy, low angle", 2, ["男", "女"]) == "2girls, 1boy, low angle"
    assert drop("2girls, 1boy, low angle", 3, ["女", "女", "男"]) == "2girls, 1boy, low angle"
    # 性别不全 / 与主体数不同长 ⇒ **退回第 40 刀口径**（只剔 boys、girls 族不动）
    # ⚠ 退回口径**仍会剔 boys**（girls 族 2 已占满 2 个名额）——这正是第 40 刀的行为。
    assert drop("2girls, 1boy, low angle", 2, ["女", ""]) == "2girls, low angle"
    assert drop("2girls, 1boy, low angle", 2, ["女"]) == "2girls, low angle"


# ---------------------------------------------------------------------------
# 第 41 刀（2026-09-21 用户口径）：多人契约的人数词判据从**硬编码 `2girls`**
# 泛化成「**只给 girls 族上下界**：`2 ≤ girls ≤ 画面主体数`」。
#
# 用户口径（原样）：
#   「第三人称模式时就按照剧情正常来就行，**无需像第一人称一样删去剧情里面出现的
#     主人公的 tag**（除非有什么动作时第一人称下出现部分肢体…）」
#   ＋「主人公是男的，现场两女的 `2girls, 1boy`；主人公是女的，现场两女的 `3girls`」
#
# 旧判据 `\b(?:2girls|two girls)\b` 把「画面主体**恒为 2** 且全女」写死 ⇒ 三人帧里
# 模型**写对的 `3girls` 反被判红**（零 LLM 复现：`_tmp/i41_probe.py` 的 A2/C2 格）。
#
# ⚠ 本刀**只放宽「必须是 2」这一个数字**，不放松别的：
#   · `1girl, 1boy`（girls 族只占 1 个名额）**仍判红** —— 31 刀那条锁原样；
#   · `1girl, 2girls` 并存**仍通过**（同族只认最高位，与 `_resolve_subject_counts` 同口径）
#     ⇒ 不给 31 刀的实锤残留新增判红面；
#   · `4girls` 于 3 人帧（4 > 3）**仍判红**（旧判据同样判红 ⇒ 行为对齐）；
#   · ⚠ **boys 族刻意不进契约**：`2girls, 1boy` 于 2 主体帧是 40 刀的真机形态，旧判据
#     **放行**；若把 boys 计入总数就会判红 ⇒ 给已知真机形态**新增判红面**。
#     boys 族的归属是**归一化侧** 40 刀的「剔孤儿」，契约只判、不重复治。
# ---------------------------------------------------------------------------


def _第41刀_人数词错误(prompt, scene):
    """只取人数词那两条，跟「第一/第二角色」分述错误分开看。"""
    return [
        error for error in profiles._multi_actor_contract_errors(
            "anima_tags", prompt, scene,
        )
        if "2girls" in error or "画面主体数" in error
    ]


def test_第41刀_三人帧写对3girls不再被判红():
    """用户口径正面例（主人公女 ＋ 现场两女）：`3girls` 是**正确**输出，不得判红。

    旧行为：`\\b(?:2girls|two girls)\\b` 匹配不到 `3girls` ⇒ 判红 ⇒ 逼修复轮
    （修复轮会换稿，极端情况掉通用兜底模板，把模型的真实画面全丢）。
    """
    scene = _契约场景(actors=["甲", "乙", "丙"], frame_subjects=["甲", "乙", "丙"])
    prompt = "3girls, low angle, rim lighting\nA quiet indoor scene with soft light."

    assert _第41刀_人数词错误(prompt, scene) == []


def test_第41刀_三人帧2girls1boy通过():
    """用户口径正面例（主人公男 ＋ 现场两女）：`2girls, 1boy` 合法。

    注意：这里**不需要**知道主人公性别就成立 —— 计数字面只有「2 女 + 1 男」，
    与画面主体数 3 对齐。性别由模型按注入的 `【性别】男` 自己写（23 刀定案：
    性别只作画面事实、不机械拼硬标签）。
    """
    scene = _契约场景(actors=["甲", "乙", "丙"], frame_subjects=["甲", "乙", "丙"])
    prompt = "2girls, 1boy, low angle, rim lighting\nA quiet indoor scene."

    assert _第41刀_人数词错误(prompt, scene) == []


def test_第41刀_第一人称三人帧的3girls同样通过():
    """第一人称下画面主体已按 37 刀口径**剔掉叙事者**（这里 3 名女性主体）⇒ 同样是 `3girls`。"""
    scene = _契约场景(actors=["甲", "乙", "丙"], frame_subjects=["甲", "乙", "丙"])
    scene["viewpoint"] = "first_person"
    scene["narrator"] = "我"
    prompt = "3girls, low angle\nA quiet indoor scene."

    assert len(profiles._contract_subject_names(scene)) == 3
    assert _第41刀_人数词错误(prompt, scene) == []


def test_第41刀_第一人称多写的1boy不新增判红面():
    """行为对齐（零回归）：第一人称下模型多写 `1boy`（40 刀真机形态）⇒ 契约**仍放行**。

    旧判据同样放行（`2girls` / `3girls` 里的 girls 族都 ≥ 2）⇒ 本刀不改变这一格。
    ⚠ boys 族**故意不进契约**：它若被计入总数，`2girls, 1boy` 于 2 主体帧就成了 3 > 2
    ⇒ 给已知真机形态**新增判红面**（正是本刀明令避免的）。boys 族的归属是**归一化侧**
    40 刀的「剔孤儿」（`_drop_orphan_boy_counts`）：契约只判、不重复治。
    """
    duo = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    duo["viewpoint"] = "first_person"
    duo["narrator"] = "我"
    trio = _契约场景(actors=["甲", "乙", "丙"], frame_subjects=["甲", "乙", "丙"])
    trio["viewpoint"] = "first_person"
    trio["narrator"] = "我"

    assert _第41刀_人数词错误("2girls, 1boy, low angle\nA quiet indoor scene.", duo) == []
    assert _第41刀_人数词错误("3girls, 1boy, low angle\nA quiet indoor scene.", trio) == []


def test_第41刀_girls族超出画面主体数仍判红():
    """反向锁（上界，只管 girls 族）：`4girls` 于 3 人帧 ⇒ 4 > 3 ⇒ 判红。

    ⚠ 上界**只在 girls 族上**：旧判据对 `4girls` 也判红（匹配不到 `\\b2girls\\b`）
    ⇒ 这一格是**行为对齐**，不是新增。
    """
    scene = _契约场景(actors=["甲", "乙", "丙"], frame_subjects=["甲", "乙", "丙"])

    assert _第41刀_人数词错误("4girls, low angle\nA quiet indoor scene.", scene) == [
        "Anima 提示词人数词不得超过画面主体数"
    ]
    assert _第41刀_人数词错误("3girls, low angle\nA quiet indoor scene.", scene) == []


def test_第45刀_双人帧写1girl1boy放行():
    """第 45 刀反转此前的反向锁：`1girl, 1boy` 于 2 人帧**合法**。

    理由（用户 2026-09-22 定案「性别的判断是根据剧情来的」）：2 人帧可以是「男主＋1 女」，
    机械要求 `2girls` 会逼模型凭空多画一个女人（真机 slot -47 实锤）。
    """
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "1girl, 1boy, low angle\nA quiet indoor scene."

    assert _第41刀_人数词错误(prompt, scene) == []


def test_第41刀_31刀锁不变_同族并存只认最高位():
    """`1girl, 2girls` 并存是 31 刀实锤残留（`_resolve_subject_counts` 会剔低位）。

    契约必须先按**同一口径**（同族最高位）数，否则会给出 3 ⇒ 于 2 人帧判红 ⇒
    **给 31 刀的真机残留新增判红面**（本刀明确禁止）。
    """
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "1girl, 2girls, low angle\nA quiet indoor scene."

    assert _第41刀_人数词错误(prompt, scene) == []


def test_第41刀_兼容旧two_girls写法():
    """旧判据接受 `two girls` 词形；新判据不得因此产生回归。"""
    scene = _契约场景(actors=["甲", "乙"], frame_subjects=["甲", "乙"])
    prompt = "two girls, low angle\nA quiet indoor scene."

    assert _第41刀_人数词错误(prompt, scene) == []


def test_第41刀_判据自检_只认最高位且两岸分开数():
    """判据自检（锁的锁）：同族只认最高位；girls/boys 分开数；无计数词 ⇒ 双 0。"""
    totals = profiles._subject_count_totals

    assert totals("1girl, 2girls, low angle") == (2, 0)
    assert totals("2girls, 1boy, low angle") == (2, 1)
    assert totals("3girls, low angle") == (3, 0)
    assert totals("2boys, 1girl, low angle") == (1, 2)
    assert totals("low angle, rim lighting") == (0, 0)
    assert totals("two girls, low angle") == (2, 0)
    assert totals("two-shot, low angle") == (0, 0)  # 不带数字的 shot 词不算计数词




# ── T1：本轮事件性必现事实（体液/睡眠）· 2026-09-23 深夜 ────────────────────
# 真机：窗口 1676 字里颜射三股＋精液＋睡中俱全，成稿却 `cum/facial/closed eyes/sleeping` 全无；
# 且该帧 `wardrobe` 为空 ⇒ narrative 不进 `_current_visual_source` ⇒ 旧通道**结构性扫不到**。


def _事件场景(**kw):
    scene = {
        "narrative": "",
        "appearance": "沈映澜：银发高马尾、狐耳、蕾丝眼罩",
        "wardrobe": "",
        "locale": "客院矮屋",
        "actors": ["沈映澜"],
        "rating": "nsfw",
    }
    scene.update(kw)
    return scene


def test_T1_窗口里的颜射与睡中被识别为必现事实():
    scene = _事件场景(narrative="第一股射在鼻梁和眼罩边沿；她还没醒，睡梦里蹙了下眉。")
    assert profiles._required_event_facts(scene) == ["cum on face", "closed eyes"]


def test_T1_窗口无此类事实则不产生强制项_零回归():
    scene = _事件场景(narrative="她站在剑场中央，握剑起势，衣袂随晨风轻扬。")
    assert profiles._required_event_facts(scene) == []
    assert profiles._missing_event_facts("a girl stands in a courtyard", scene) == []


def test_T1_源恒为narrative_不随wardrobe变化():
    """T1 的核心：旧通道在 wardrobe 为空时扫不到 narrative；新通道必须恒定扫窗口。"""
    scene = _事件场景(narrative="精液挂在眼罩角上。", wardrobe="")
    assert "精液" not in profiles._current_visual_source(scene)   # 旧通道确实扫不到
    assert profiles._required_event_facts(scene) == ["cum on face"]  # 新通道扫得到


def test_T1_账本把事件事实标为必填且列出期望():
    scene = _事件场景(narrative="射满她半边脸，精液挂着；她还没醒。")
    ledger = profiles.prompt_field_ledger("1girl, silver hair, closed eyes", scene)
    vf = ledger["visual_facts"]
    assert vf["required"] is True
    assert "cum on face" in vf["expected"] and "closed eyes" in vf["expected"]


def test_T1_成稿漏写时报未落实_触发修补():
    scene = _事件场景(narrative="射满她半边脸；她还没醒。")
    errors = profiles._visual_fact_errors("1girl, silver hair, lying on back", scene)
    assert any("cum on face" in e for e in errors)
    assert any("closed eyes" in e for e in errors)


def test_T1_wardrobe为空时事件事实仍能报错_旧实现会早退():
    """真机该帧 wardrobe 为空 ⇒ 旧实现 `if not source.strip(): return []` 直接早退。"""
    scene = _事件场景(narrative="精液挂在眼罩角上。", wardrobe="", appearance="")
    assert not profiles._current_visual_source(scene).strip()
    assert profiles._visual_fact_errors("1girl, standing", scene)


def test_T1_补写把漏掉的事件事实追加进成稿():
    scene = _事件场景(narrative="射满她半边脸；她还没醒。")
    # ⚠ anima_tags 的补写通道要求**恰好两行**（tags 行 + 文段行）；单行会直接返回不补。
    prompt = "1girl, solo female, silver hair, lying on back, close-up\nA dark room."
    fixed, _ledger = profiles.complete_field_coverage("anima_tags", prompt, scene)
    assert fixed != prompt
    assert "cum on face" in fixed and "closed eyes" in fixed
    assert fixed.splitlines()[0].startswith("1girl, solo female")


def test_T1_成稿已写对则不再判缺失_不重复补():
    scene = _事件场景(narrative="射满她半边脸；她还没醒。")
    prompt = ("1girl, silver hair, lying on back, closed eyes, facial, close-up\n"
              "A dark room.")
    assert profiles._missing_event_facts(prompt, scene) == []
    assert profiles.prompt_field_ledger(prompt, scene)["visual_facts"]["covered"] is True


@pytest.mark.parametrize("word", ["睡不着", "睡不醒", "睡意全无"])
def test_T1_否定写法不误判为睡中(word):
    scene = _事件场景(narrative=f"她{word}，翻身坐起。")
    assert profiles._required_event_facts(scene) == []


@pytest.mark.parametrize("text,expect", [
    ("她还没醒。", "closed eyes"),
    ("睡着的狐不认人。", "closed eyes"),
    ("她阖眼不语。", "closed eyes"),
    ("精液挂在眼罩角上。", "cum on face"),
    ("颜射在她左颊。", "cum on face"),
    ("她射满了一整张脸。", "cum on face"),
])
def test_T1_各类写法都能命中(text, expect):
    assert expect in profiles._required_event_facts(_事件场景(narrative=text))


def test_T1_expected_present走事件表的精确正则():
    """`cum on face` 若退化成按词拆判，会要求 cum+face 同时命中；事件表提供精确正则。"""
    assert profiles._expected_present("she has cum on face", "cum on face") is True
    assert profiles._expected_present("a facial finish", "cum on face") is True
    assert profiles._expected_present("closed eyes, sleeping", "closed eyes") is True
    assert profiles._expected_present("1girl, silver hair", "cum on face") is False


def test_T1_帧场景无narrative时零回归():
    """帧路径的 scene 被 `_FRAME_SCENE_EXCLUDE` 剥掉 narrative ⇒ 不应凭空产生事件事实。"""
    scene = _事件场景()
    scene.pop("narrative", None)
    assert profiles._required_event_facts(scene) == []
    assert profiles._missing_event_facts("1girl, standing", scene) == []


def test_T1_事件事实进模型输入底座():
    scene = _事件场景(narrative="精液挂在眼罩角上；她还没醒。")
    facts = profiles._concrete_scene_facts(scene)
    assert "cum on face" in facts and "closed eyes" in facts


# ---------------------------------------------------------------------------
# T3（2026-09-23 真机实锤）：账本 `covered` 必须与修补层**同判据**
#
# 现场（`agent-trace.jsonl` · `illustration.profile`）：
#   strategy=patched, missing_fields=['action','location']
#   action.required=True / covered=False
#   action.expected=['looking back','sitting','kneeling','lying down',
#                    'withdrawing just before completion','pressing down']
#   逐条复算：6 条里 3 条被第 29 刀冲突闸豁免、余 3 条**全部已命中**，只有 `kneeling`
#   既缺席又被豁免 —— 它本就**不该**再写（与 `lying down` 互斥）⇒ `covered` 恒 False。
# ⇒ 旧判据用**未过滤**的候选做 `all()`，而 `complete_field_coverage` 用**过滤后**的名单补写，
#   两处不同判据 ⇒ `action` 出现**永不消失的假红**（`missing_fields` 变成噪声）。
# 适用范围限定：**只对 action 生效**；`appearance`/`location` 的
# 「有来源但无可验证期望 ⇒ 不判覆盖」是**故意**的 fail-closed 设计（见 `test_字段账本不把
# 无可验证期望的通用外貌词判为覆盖`），本刀逐字不动。
# ---------------------------------------------------------------------------
def _T3场景(draft_prompt: str) -> dict:
    return {
        "narrative": "她仰起脸看着我。",
        "draft_prompt": draft_prompt,
        "wardrobe": "红色长裙",
        "locale": "寝殿",
        "actors": ["爱丽丝"],
        "rating": "nsfw",
        "character_lora": True,
    }


_T3_PROMPT = (
    "masterpiece, best quality, 1girl, solo, long legs, arching her back, "
    "looking back, bedchamber, medium shot, directional light, consistent anatomy.\n"
    "The camera frames the adult woman as she arches her back in the bedchamber."
)


def test_T3_被冲突闸豁免的动作候选不再拖累覆盖判据():
    """旧判据会把「缺席但已被同部位动作豁免」的候选算成缺口 ⇒ 永久假红。"""
    scene = _T3场景("kneeling, looking back")
    ledger = profiles.prompt_field_ledger(_T3_PROMPT, scene)
    action = ledger["action"]

    assert action["required"] is True
    # 用例前提（若哪天候选表变了，本断言先红，比断言结论更有信息量）
    assert "kneeling" in action["expected"]
    assert profiles._expected_present(_T3_PROMPT, "kneeling") is False
    assert profiles._action_fact_conflicts(_T3_PROMPT, "kneeling") is True
    # 新判据：豁免项不计入 ⇒ 余下候选全命中 ⇒ 已覆盖
    assert action["covered"] is True


def test_T3_候选全被冲突闸豁免时视动作已覆盖():
    scene = _T3场景("kneeling")
    ledger = profiles.prompt_field_ledger(_T3_PROMPT, scene)
    action = ledger["action"]
    assert action["expected"] == ["kneeling"]
    assert profiles._action_fact_conflicts(_T3_PROMPT, "kneeling") is True
    assert action["covered"] is True


def test_T3_无豁免的真实缺口仍判未覆盖_防过度放宽():
    """回归锁：既缺席又**不**被豁免的动作事实，仍须判未覆盖。"""
    scene = _T3场景("looking")
    prompt = (
        "masterpiece, best quality, 1girl, solo, long legs, arching her back, "
        "bedchamber, medium shot, directional light, consistent anatomy.\n"
        "The camera frames the adult woman as she arches her back in the bedchamber."
    )
    ledger = profiles.prompt_field_ledger(prompt, scene)
    action = ledger["action"]
    assert "looking" in action["expected"]
    assert profiles._expected_present(prompt, "looking") is False
    assert profiles._action_fact_conflicts(prompt, "looking") is False   # 无部位词 ⇒ 不豁免
    assert action["covered"] is False


def test_T3_不可验证期望的地点仍按设计判未覆盖_非缺陷():
    """`location` 的 `expected=[]` + `covered=False` 是**故意的** fail-closed：

    本地视觉词典没覆盖这个地点时，宁可报「未验证」也不让通用 `room` 词冒充覆盖。
    真机 `missing_fields` 里常驻 `location` 属**预期**，不是待修补的缺口
    （`complete_field_coverage` 对它既无 `defaults` 也无片段可补 ⇒ 不该去补）。
    """
    scene = {
        **_T3场景("close-up"),
        "locale": "一座漏雨破屋，门外是黎明山路",
    }
    ledger = profiles.prompt_field_ledger(_T3_PROMPT, scene)
    assert ledger["location"] == {"required": True, "covered": False, "expected": []}


# ---------------------------------------------------------------------------
# T2（2026-09-23 深夜）：`_THROAT_GRIP_SOURCE` 把「扣后颈」误升格为「掐喉」
#
# 真机正文（assistant 末尾）：`一手撑住榻底，一手扣她后颈` —— 按住后颈，画面里**没有**掐喉。
# 旧式 `(?:掐|扣|卡)…(?:脖子|颈部?|喉咙)` 里 `颈部?` 会匹配 **后颈 / 颈侧 / 颈背 / 颈椎**，
# 于是确定性层产出 `one hand gripping the partner's throat`；
# 若 800 字内还有插入动词，还会连带触发 `_COMPOUND_THROAT_INTERCOURSE`
# （**删掉** `penetrative intercourse` 等真实动作、换成编排出的复合动作）
# ⇒ 第 22 刀「无出处不得入画」同族。
# 修法＝解剖位限定 `(?<!后)颈(?:部)?(?!侧|背|椎)`；真正的掐喉措辞逐字不变。
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("narrative", [
    "一手扣她后颈。",
    "他一手扣住她的后颈。",
    "他一手撑住榻底，一手扣她后颈。",
    "他扣住她的颈侧。",
    "他按住她的颈背。",
    "他托着她的颈椎。",
])
def test_T2_扣后颈颈侧颈背不算掐喉(narrative):
    assert "one hand gripping the partner's throat" not in profiles._scene_action_tags(
        {"narrative": narrative},
    )


@pytest.mark.parametrize("narrative", [
    "他掐住她的脖子。",
    "他一手掐住她的颈部。",
    "他掐住她的颈。",
    "一手卡住喉咙。",
    "他扣住她的颈子。",
])
def test_T2_真正的掐喉措辞逐字不变(narrative):
    assert "one hand gripping the partner's throat" in profiles._scene_action_tags(
        {"narrative": narrative},
    )


def test_T2_真掐喉加插入的复合动作仍成立():
    """零回归锁：真·掐喉 ＋ 插入同现时，复合动作照旧接管（删具体项 → 换复合项）。"""
    tags = profiles._scene_action_tags({"narrative": "他掐住她的脖子，同时插入。"})
    assert profiles._COMPOUND_THROAT_INTERCOURSE in tags
    assert "penetrative intercourse" not in tags
    assert "one hand gripping the partner's throat" not in tags


def test_T2_扣后颈不触发复合动作():
    tags = profiles._scene_action_tags({"narrative": "他一手扣她后颈，同时插入。"})
    assert profiles._COMPOUND_THROAT_INTERCOURSE not in tags
    assert "penetrative intercourse" in tags




# ═══════════════════════════════════════════════════════════════════════════════
# 第 55 刀（2026-09-24 用户定案）：第一人称「取景收束」
#
# 用户口径（原话）：「按照我之前要求的，先获取画面内容，再寻找合适视角，所以说为了全面展示
#   提示词的内容，自然会像第三方视角一样展示所有，然后自然会类似将女主角的全身涵盖在画面，
#   而在这情况下，主人公的动作想实现极有可能暴露全身，也就是说**没有收束第一人称主角视角的
#   画面**。比如说该画面应该**仅局限于上半身**……」
# 修法（原话）：「就是把当前情况的**内容优先、机位是因变量**划分给**第三人称**；如果是
#   第一人称，那就是**先内容优先，再判断第一人称的数据视野朝向，最后筛分镜头里面应该保留
#   的东西**。」
# 真机实锤（`agent-trace.jsonl` 三轮同病）：turn 52 判据自报「特写」，交付却含
#   `three-quarter back view` + 女主全身侧躺 + 抬腿 + 白袜 ⇒ 物理装不下。
# ═══════════════════════════════════════════════════════════════════════════════

def test_第55刀_第一人称口部接触收束到上半身():
    """真机投诉轮（turn 52）的形状：接触点在口/面 ⇒ 取景上限＝上半身。"""
    scene = {
        "viewpoint": "first_person", "narrator": "甲", "rating": "nsfw",
        "narrative": "他把肉棒移过来，先在她半边脸颊上贴着，龟头在唇缝上蹭了两下。",
    }
    clause = profiles._viewpoint_clause(scene)
    assert "数据视野朝向" in clause
    assert "上半身" in clause
    assert "waist-up" in clause


def test_第55刀_第一人称下半身接触收束到下半身():
    scene = {
        "viewpoint": "first_person", "narrator": "甲", "rating": "nsfw",
        "narrative": "他的手指探进她下身，指尖按在大腿内侧缓缓磨。",
    }
    clause = profiles._viewpoint_clause(scene)
    assert "下半身" in clause
    assert "waist-down shot" in clause


def test_第55刀_三步顺序逐字落地且顺序不可颠倒():
    """用户定案的三步顺序必须按序出现（顺序本身是口径的一部分）。"""
    scene = {
        "viewpoint": "first_person", "narrator": "甲", "rating": "nsfw",
        "narrative": "龟头在唇缝上蹭了两下。",
    }
    clause = profiles._viewpoint_clause(scene)
    i1 = clause.index("先内容优先")
    i2 = clause.index("再判数据视野朝向")
    i3 = clause.index("最后筛分镜头里该保留的东西")
    assert i1 < i2 < i3


def test_第55刀_无接触证据时不给上限且条款逐字节退化为底款():
    """零回归锁：没有接触证据 ⇒ 不猜取景上限 ⇒ 整个取景块不写
    （避免「以上一条为准」指向空条款的悬空引用）。

    ⚠ 第 56 刀起本测试改用**无环境词、无接触词**的中性正文：
    原先的「窗外雨点落在瓦上。」命中了 `_VIEW_ENVIRONMENT_RE` ⇒ 现在归**风景帧**
    （见 `test_第56刀_第一人称风景帧放行全景`），不再走「无证据」这一态。
    """
    scene = {"viewpoint": "first_person", "narrator": "甲", "narrative": "她想了想，没说话。"}
    assert profiles._first_person_framing(scene) == ""
    clause = profiles._viewpoint_clause(scene)
    assert "数据视野朝向" not in clause
    assert "【视角·第一人称】" in clause
    assert "不入画" in clause


def test_第55刀_禁用第三方全景机位():
    """第 149 刀把 blanket 禁词表改成**按 camera_position 分流**（T7 对齐）：

    · 没有可判定的眼位 ⇒ **不许无依据**写 `from behind`/`rear view`/`from above`；
    · 判出在身后 ⇒ 方向词必须允许（那是眼睛的方向），但**第三方全景机位仍在禁列**
      （`bird's eye view`/`god's eye view`/`overhead`/`full body`/`wide shot`…）。
    断言从「禁用机位」这个词改成这两条硬约束——语义未放宽。
    """
    base = {
        "viewpoint": "first_person", "narrator": "甲", "rating": "nsfw",
        "narrative": "龟头在唇缝上蹭了两下。",
    }
    clause = profiles._viewpoint_clause(base)
    assert "禁止没有依据地写" in clause
    for word in ("`from behind`", "`rear view`", "`from above`"):
        assert word in clause, word

    rear = profiles._viewpoint_clause(
        {**base, "camera_position": "叙事者视线·俯视，位于她身后半步"})
    assert "必须允许并要求" in rear
    assert "`from behind`" in rear and "`rear view`" in rear
    for banned in ("bird's eye view", "god's eye view", "overhead",
                   "full body", "wide shot", "long shot"):
        assert banned in rear, banned


def test_第55刀_叙事者从画面下缘进入且不写躯干():
    scene = {
        "viewpoint": "first_person", "narrator": "甲", "rating": "nsfw",
        "narrative": "龟头在唇缝上蹭了两下。",
    }
    clause = profiles._viewpoint_clause(scene)
    assert "从画面下缘" in clause
    assert "enters from the lower frame edge" in clause
    assert "永远不出现" in clause


def test_第55刀_景别只收不放():
    """第一人称：超出取景上限的远景别一律收窄；更近的显式景别保留。"""
    base = {"viewpoint": "first_person", "narrator": "甲",
            "narrative": "龟头在唇缝上蹭了两下。"}
    # 显式 wide shot ⇒ 收窄到上限
    assert profiles._scene_camera_tag({**base, "camera": "wide shot"}) == "medium close-up"
    # 显式 close-up（比上限更近）⇒ 保留
    assert profiles._scene_camera_tag({**base, "camera": "close-up"}) == "close-up"


def test_第55刀_景别收束的零回归锁():
    """`viewpoint` 非 first_person（含缺失）⇒ 景别判定逐字节等于旧行为。"""
    cases = [
        ({"narrative": "他亲吻她的嘴唇。"}, "close-up"),
        ({"narrative": "远处群山连绵。"}, "wide shot"),
        ({"narrative": "她站着。"}, "medium shot"),
    ]
    for scene, expected in cases:
        assert profiles._scene_camera_tag(scene) == expected
        assert profiles._scene_camera_tag({**scene, "viewpoint": "third_person"}) == expected


def test_第55刀_第三人称保留机位因变量口径():
    """用户定案：内容优先、机位是自变量**划分给第三人称**（第 38 刀口径保留）。"""
    clause = profiles._viewpoint_clause(
        {"viewpoint": "third_person", "narrator": "甲", "rating": "sfw"},
    )
    assert "机位是自变量" in clause
    assert "再据此选择最能呈现它们的机位与景别" in clause
    # ⚠ 第一人称专属的三步顺序/取景收束**不得**泄进第三人称
    assert "数据视野朝向" not in clause
    assert "禁用机位" not in clause


# ══════════════════════════════════════════════════════════════════════════════
# 第 56 刀（2026-09-24 · 用户第二次纠正）
#
# 用户原话：「不行，**你不能限制死特写中景**，因为我开着第一人称，**有时候如果只是描写
#   风景**，那被限制成近景/中景**基本彰显不了风景全貌**。」
# ⇒ 第 55 刀的取景收束**只对近身接触帧**成立；风景/环境帧必须**放行全景**。
# ══════════════════════════════════════════════════════════════════════════════

def test_第56刀_第一人称风景帧放行全景():
    """用户实锤：开着第一人称但只是描写风景 ⇒ **不得**收成近景/中景。"""
    scene = {
        "viewpoint": "first_person",
        "narrator": "甲",
        "rating": "sfw",
        "narrative": "远处群山连绵，云霞漫过山脊，宫道的风灯在檐角下摇。",
    }
    clause = profiles._viewpoint_clause(scene)
    assert "不设近景上限" in clause
    # 必须**明确放行**远景（用户原话「彰显不了风景全貌」）
    assert "wide shot" in clause and "long shot" in clause
    assert "风景全貌" in clause
    # ⚠ 不得再把「上半身/下半身」上限套到风景帧上
    assert "取景上限＝" not in clause


def test_第56刀_风景帧景别不被收窄():
    """零回归锁：风景帧的景别**逐字节等于**未收窄的结果（wide shot 保持 wide shot）。"""
    scene = {"viewpoint": "first_person", "narrative": "远处群山连绵，云霞漫天。"}
    tag = profiles._scene_camera_tag(scene)
    assert tag == "wide shot"
    # 对照：第三人称同一场景也是 wide shot（说明未被任何人称分支改动）
    assert profiles._scene_camera_tag({**scene, "viewpoint": "third_person"}) == "wide shot"


def test_第56刀_风景帧仍禁旁观机位():
    """边界锁：放行**远景** ≠ 放行**旁观**——俯视/背后仍属身份矛盾，恒禁。"""
    clause = profiles._viewpoint_clause({
        "viewpoint": "first_person", "narrator": "甲", "rating": "sfw",
        "narrative": "院子里四下无人，屋外雪落了一夜，晨光斜进天井。",
    })
    assert "不设近景上限" in clause
    assert "bird's eye view" in clause            # 仍禁俯视
    assert "from behind" in clause                # 仍禁背后
    # 但**不再**禁 full body / wide shot（那些是取景矛盾，风景帧不成立）
    assert "`full body`" not in clause


def test_第56刀_近身帧仍收束不受风景分支影响():
    """次序锁：近身接触帧（有接触点）必须走**收束**分支，不得被风景分支截胡。"""
    scene = {
        "viewpoint": "first_person", "narrator": "甲", "rating": "nsfw",
        "narrative": "他把肉棒压在她唇上，从画面下缘进入。院里雪还在下。",
    }
    clause = profiles._viewpoint_clause(scene)
    assert "取景上限＝**上半身**" in clause        # 近身接触优先于环境词
    assert "不设近景上限" not in clause


def test_第56刀_无接触无环境的帧逐字节退化为底款():
    """零回归锁：既无接触证据、也无环境词 ⇒ `framing` 为空 ⇒ 整个收束块不写。"""
    scene = {"viewpoint": "first_person", "narrator": "甲", "rating": "sfw",
             "narrative": "她想了想，没说话。"}
    clause = profiles._viewpoint_clause(scene)
    assert "取景上限＝" not in clause
    assert "不设近景上限" not in clause
    assert "三步顺序" not in clause               # 收束块整体缺席
    assert "禁用机位" not in clause


def test_第56刀_环境词表与接触表互斥使用():
    """结构锁：`_VIEW_ENVIRONMENT_RE` 只在**两个接触表都空**时才被查（三态互斥）。"""
    import inspect

    src = inspect.getsource(profiles._first_person_framing)
    assert "if not face and not lower:" in src, "环境分支必须挂在两个接触表都空之下"
    assert "_VIEW_ENVIRONMENT_RE.search(blob)" in src


# ── 第 57 刀 ③：第一人称「画面事实筛分」（按取景剔掉装不下的外观/服装事实）──────────
#
# 用户口径（第二次重申）：「第三人称＝内容产出再找视角展示完整内容；第一人称＝先内容
# 再核对主人公主视角内容进行筛分」。第 55 刀只把筛分写成提示词指令（靠模型自觉）；
# 真机 turn `9bb03d04` 提示词自相矛盾（`close-up` 同时又要求 `broad rounded hips`＋
# `white silk stockings`）——因为 appearance/wardrobe 在字段账本里是 required、编译器不能省。
# 本组把筛分下沉到数据层：进编译器之前先剔。


def _fp_scene(**over):
    scene = {
        "viewpoint": "first_person",
        "narrator": "洛渊",
        "narrative": "他把指尖压在她唇角，低声说了一句。",
        "appearance": "银发高马尾、白狐耳、黑蕾丝眼罩、朱唇饱满、肌肤白皙、宽厚圆硕的臀、修长白皙的双腿",
        "wardrobe": "月白中衣、蚕丝白袜",
    }
    scene.update(over)
    return scene


def test_第57刀_第一人称上半身近身帧剔掉装不下的外观与服装():
    """真机复现：`宽厚圆硕的臀` / `修长白皙的双腿` / `蚕丝白袜` 在上半身近身帧里装不下
    ⇒ 必须从 appearance / wardrobe 剔掉（否则字段账本强制补齐、模型只能把镜头推远）。"""
    scene = _fp_scene()

    verdict = profiles.first_person_frame_filter(scene)

    assert verdict["applied"] is True
    assert verdict["scope"] == "upper_body"
    assert verdict["removed"] == ["宽厚圆硕的臀", "修长白皙的双腿", "蚕丝白袜"]
    # 保留下来的文字**逐字不变**（只丢整条命中片段，不改写不重组）
    assert verdict["appearance"] == "银发高马尾、白狐耳、黑蕾丝眼罩、朱唇饱满、肌肤白皙"
    assert verdict["wardrobe"] == "月白中衣"


def test_第57刀_第三人称与无人称键逐字节不动():
    """零回归锁：第三人称 / 缺 `viewpoint` 键 ⇒ `applied=False` 且字段原样返回。"""
    for scene in (_fp_scene(viewpoint="third_person"), _fp_scene(viewpoint=""), {}):
        verdict = profiles.first_person_frame_filter(scene)
        assert verdict["applied"] is False
        assert verdict["removed"] == []
        assert verdict["appearance"] == str(scene.get("appearance") or "")
        assert verdict["wardrobe"] == str(scene.get("wardrobe") or "")


def test_第57刀_风景帧豁免不受取景筛分():
    """第 56 刀三态：风景帧要**放行全景**（用户定案「不能限制死特写中景」）
    ⇒ 无近身接触 ⇒ 不筛（逐字节不动）。"""
    verdict = profiles.first_person_frame_filter(_fp_scene(
        narrative="山风穿过廊下，檐角的灯在远处晃。",
        appearance="宽厚圆硕的臀",
    ))

    assert verdict["applied"] is False


def test_第57刀_取景上限判定与first_person_framing同口径面优先():
    """一致性锁：取景上限必须与 `_first_person_framing` **同口径**（同一 4 键 blob ＋
    「面优先」）—— 否则会出现「提示词声明上半身、本函数却按下半身不筛」的自相矛盾。

    ⚠ 真机踩过：把闸写成「命中下半身就不筛」，而 `appearance` 里本就有「臀／双腿」
    ⇒ **被筛字段反过来关掉了筛分**（循环）。故此处断言「appearance 自带下半身词
    不影响判定」。"""
    scene = _fp_scene(narrative="他压住她的大腿内侧，膝盖顶开。")  # narrative 半身接触

    # blob 里同时有「唇／胸」（face）与「臀／腿」（lower）⇒ 面优先 ⇒ 上半身 ⇒ 仍要筛
    verdict = profiles.first_person_frame_filter(scene)
    assert verdict["applied"] is True
    assert verdict["scope"] == "upper_body"
    # 与提示词侧的三态推导同源：face 命中 ⇒ 给「上半身」上限
    assert "上半身" in profiles._first_person_framing(scene)


def test_第57刀_下半身帧不筛只做上半身一个方向():
    """保守锁：只有下半身接触点（无任何面颈胸肩词）⇒ 是下半身帧 ⇒ **不筛**
    （只做上半身这一个方向，反向不猜）。"""
    scene = _fp_scene(
        narrative="他压进她的大腿内侧，膝盖把腿分开。",
        appearance="修长白皙的双腿、白袜",
        wardrobe="蚕丝白袜",
    )

    verdict = profiles.first_person_frame_filter(scene)

    assert verdict["applied"] is False


def test_第57刀_无可剔片段时不改任何字段():
    """零回归锁：上半身帧但外观/服装里本就没有下半身词 ⇒ `applied=False`（键一个不动）。"""
    verdict = profiles.first_person_frame_filter(_fp_scene(
        appearance="银发高马尾、白狐耳、黑蕾丝眼罩、朱唇饱满",
        wardrobe="月白中衣",
    ))

    assert verdict["applied"] is False


def test_第57刀_整条都是下半身时保留原文不清空():
    """剔空保护：某字段**整条**都是下半身 ⇒ 保留原文（清空会让编译器彻底编造）。"""
    verdict = profiles.first_person_frame_filter(_fp_scene(
        appearance="宽厚圆硕的臀",
        wardrobe="蚕丝白袜",
    ))

    assert verdict["applied"] is False
    assert verdict["appearance"] == "宽厚圆硕的臀"
    assert verdict["wardrobe"] == "蚕丝白袜"


def test_第57刀_属性测试_任意输入不抛异常():
    """稳健性锁：scene 是任意 dict ⇒ 不得抛异常。"""
    for scene in (
        {}, {"viewpoint": None}, {"viewpoint": "first_person", "narrative": None},
        {"viewpoint": "first_person", "narrative": "他压在她唇角。", "appearance": 5},
        {"viewpoint": "first_person", "narrative": "他压在她唇角。", "wardrobe": ["x"]},
    ):
        profiles.first_person_frame_filter(scene)   # 不抛即通过


# ── 第 150 刀（2026-11-23 审计 §48）：全局专属事实源也必须被第一人称筛分收口 ──────
#
# 全局分镜在筛分**之后**才写 `wardrobe_anchor`（状态服装）与 `image_facts`（判据英文事实）；
# 字段账本把它们当 required ⇒ 上半身稿仍被补回丝袜/双腿（真机 -13-5 `waist-up` 稿
# `depicted with stockings`）。筛分必须同步改写这两个键，账本才不会再要求下半身。

def test_第150刀_上半身帧同时筛wardrobe_anchor与image_facts():
    scene = _fp_scene(
        wardrobe_anchor="甲：白色婚纱，丝袜裆部撕开，体内留精",
        image_facts=["white silk stockings", "her lips parted", "heavy wide hips"],
    )

    verdict = profiles.first_person_frame_filter(scene)

    assert verdict["applied"] is True
    assert "丝袜" not in verdict["wardrobe_anchor"]
    assert "白色婚纱" in verdict["wardrobe_anchor"]
    # 英文下半身短语整条剔；上半身事实逐字保留
    assert verdict["image_facts"] == ["her lips parted"]
    assert "丝袜裆部撕开" in verdict["removed"]
    assert "white silk stockings" in verdict["removed"]
    assert "heavy wide hips" in verdict["removed"]


def test_第150刀_wardrobe_anchor整条下半身时清空():
    """与 appearance/wardrobe 的「剔空保护」不同：`wardrobe_anchor` 是可选项，
    整条都是下半身就清空——否则「丝袜裆部撕开」原样留下又被账本要求。"""
    verdict = profiles.first_person_frame_filter(_fp_scene(
        wardrobe_anchor="丝袜裆部撕开",
        image_facts=["white silk stockings"],
    ))

    assert verdict["applied"] is True
    assert verdict["wardrobe_anchor"] == ""
    assert verdict["image_facts"] == []


def test_第150刀_筛分与编译器同源_protected优先():
    """编译器用 `_scene_for_facts`（protected_narrative 优先）；筛分必须同源，
    否则「筛分看 narrative、取景上限看 protected」两套输入会再次分叉。"""
    scene = _fp_scene(
        narrative="她站在窗边。",
        protected_narrative="他把指尖压在她唇角。",
    )

    verdict = profiles.first_person_frame_filter(scene)

    assert verdict["applied"] is True
    assert verdict["scope"] == "upper_body"


def test_第150刀_下半身帧不动wardrobe_anchor与image_facts():
    """零回归：没有面/颈/胸/肩证据 ⇒ 不是上半身帧 ⇒ 两个新键原样返回。"""
    scene = {
        "viewpoint": "first_person",
        "narrative": "他压进她的大腿内侧，膝盖把腿分开。",
        "appearance": "银发",
        "wardrobe": "",
        "wardrobe_anchor": "丝袜裆部撕开",
        "image_facts": ["white silk stockings"],
    }

    verdict = profiles.first_person_frame_filter(scene)

    assert verdict["applied"] is False
    assert verdict["wardrobe_anchor"] == "丝袜裆部撕开"
    assert verdict["image_facts"] == ["white silk stockings"]


def test_第150刀_筛分后账本不再要求下半身():
    """端到端锁：筛分后的 scene_spec 过字段账本/补全，不得再出现 stockings。"""
    scene = _fp_scene(
        wardrobe_anchor="甲：白色婚纱，丝袜裆部撕开",
        image_facts=["white silk stockings", "her lips parted"],
    )
    verdict = profiles.first_person_frame_filter(scene)
    filtered = {
        **scene,
        "appearance": verdict["appearance"],
        "wardrobe": verdict["wardrobe"],
        "wardrobe_anchor": verdict["wardrobe_anchor"],
        "image_facts": verdict["image_facts"],
    }
    prompt = "masterpiece, solo female, close-up, 8k\nShe looks up, lips parted."

    ledger = profiles.prompt_field_ledger(prompt, filtered)
    wardrobe_expected = " ".join(
        str(item) for item in ledger["wardrobe"].get("expected") or []
    ).lower()
    assert "stockings" not in wardrobe_expected

    patched, _ = profiles.complete_field_coverage("anima_tags", prompt, filtered)
    assert "stockings" not in patched.lower()


# ── 第 58 刀：两行格式判死 ⇒ 本地归一，不整稿作废退薄兜底（2026-09-24 用户口径）──────
#
# 真机实锤：25 次编译 3 次死于「第二行必须包含英文自然语言画面描述」——模型稿
# 1400–1900 字内容合格、只是没排成两行；兜底稿 662–794 字、无角色身份。


def test_第58刀_anima两行格式判死时本地归一保住角色身份(monkeypatch):
    scene = {
        **_scene("nsfw"),
        "appearance": "顾凝霜: long black hair, straight bangs, narrow red eyes",
    }
    # 模拟真机形态：tags 行 ＋ 合格英文画面句 ＋ 一行中文 ⇒ 三行、第二行不是画面描述句。
    # ⚠ 真机链路里 `_patch_failed_prompt`（⑤ 补丁降级）先跑且失败后才轮到归一 ——
    #   置空它以走真机形态（补丁救不了 ⇒ 归一救）。
    monkeypatch.setattr(profiles, "_patch_failed_prompt", lambda *a, **k: "")
    messy = (
        "masterpiece, best quality, solo, cold qingxue, long black hair, straight bangs, "
        "narrow red eyes, a red long dress, white sleeves, wrist held, pulling closer, "
        "rain-soaked railing, side light\n"
        "she kneels by the railing in the rain in a red long dress with her wrist held and "
        "pulled closer, her long black hair plastered across her face as she looks back over "
        "her shoulder.\n"
        "这一段是混进来的中文说明。"
    )
    diagnostics: dict = {}
    prompt = profiles.generate(
        "anima_tags", scene, lambda _system, _user: messy, diagnostics,
    )

    assert diagnostics.get("strategy") == "normalized_two_line"
    lines = prompt.splitlines()
    assert len(lines) == 2                       # 本地归一成两行
    assert "long black hair" in prompt           # 角色身份保住（不再是 adult woman 式兜底）
    assert "中文字" not in prompt                 # 非 ASCII 段不进 tags 行


def test_第58刀_组装不出两行时仍照旧兜底():
    scene = {**_scene("nsfw")}
    diagnostics: dict = {}
    # 全中文输入：归一无法组装（无 ASCII tags、无英文句）⇒ 照旧走词表兜底
    prompt = profiles.generate(
        "anima_tags", scene,
        lambda _system, _user: "这一段全是中文，没有任何英文tags与英文句子。", diagnostics,
    )

    assert diagnostics.get("strategy") == "fallback"
    assert len(prompt.splitlines()) == 2


# ── 第 59 刀：归一救不回 ⇒ 定向重试一次（两行模板写死进纠错指令），首稿也纳入归一候选 ──


_MESSY_TWO_LINE = (
    "masterpiece, best quality, solo, cold qingxue, long black hair, straight bangs, "
    "narrow red eyes, a red long dress, white sleeves, wrist held, pulling closer, "
    "rain-soaked railing, side light\n"
    "she kneels by the railing in the rain in a red long dress with her wrist held and "
    "pulled closer, her long black hair plastered across her face as she looks back over "
    "her shoulder.\n"
    "这一段是混进来的中文说明。"
)


def test_第59刀_定向重试给两行模板_第三次调用救回(monkeypatch):
    """repair 后只剩两行格式错 ⇒ 定向重试一次（两行模板写死进纠错指令），
    第三次调用被本地归一救回，不退无角色身份薄兜底。"""
    scene = {
        **_scene("nsfw"),
        "appearance": "顾凝霜: long black hair, straight bangs, narrow red eyes",
    }
    calls: list[str] = []

    def gen(_system: str, user: str) -> str:
        calls.append(user)
        if len(calls) == 1:
            # 首版：JSON 合同合格、但最终稿只有一行 tags（无画面句）⇒ 格式错
            return _anima_json("1girl, black hair, a red long dress, close-up")
        if len(calls) == 2:
            return _anima_json("1girl, black hair, a red long dress, close-up")  # repair 仍一行
        return _MESSY_TWO_LINE                                # 定向重试 ⇒ 可归一

    diagnostics: dict = {}
    prompt = profiles.generate("anima_tags", scene, gen, diagnostics)

    assert len(calls) == 3                       # 首次 + repair + 定向重试
    assert diagnostics.get("strategy") == "normalized_two_line+retry"
    assert "long black hair" in prompt           # 角色身份保住，不是薄兜底


def test_第59刀_重试也失败时首稿纳入归一候选(monkeypatch):
    """重试输出也不可归一 ⇒ 首次输出（可归一）作为候选被捞回，仍不退薄兜底。"""
    scene = {
        **_scene("nsfw"),
        "appearance": "顾凝霜: long black hair, straight bangs, narrow red eyes",
    }
    calls: list[str] = []

    def gen(_system: str, user: str) -> str:
        calls.append(user)
        if len(calls) == 1:
            return _MESSY_TWO_LINE               # 首稿可归一但流程先走 repair
        if len(calls) == 2:
            # repair：JSON 合同合格、facts 落实、只剩一行 ⇒ 仅格式错 ⇒ 触发定向重试
            return _anima_json("1girl, black hair, a red long dress, close-up")
        return "这一段全是中文，没有任何英文tags与英文句子。"   # 重试也不可归一

    diagnostics: dict = {}
    prompt = profiles.generate("anima_tags", scene, gen, diagnostics)

    assert diagnostics.get("strategy") == "normalized_two_line+retry"
    assert "long black hair" in prompt           # 首稿被归一候选捞回


# ── 第 60 刀：第一人称「旁观/取景矛盾机位词」机械闸 ────────────────────────────────
#
# 真机实锤（2026-09-28 · slot `illo-req-09f79e6f-…-53` **同一槽位四次重生成**）：
#   `illustration.request` 四次都写 `viewpoint_detail={viewpoint: first_person,
#   auto: third_person, source: override, conflict: true}`、`frame_subjects=["沈映澜"]`
#   —— **人称判定层健康**（37 刀摘叙事者、`override` 正确压住自动档）；
#   但 `illustration.submitted` 的最终提示词：第 1 次 `first person view, pov,
#   looking down at face`、第 4 次 `from behind, three-quarter back view, … penis against
#   rear, hand on hip, hand on knee` ⇒ `_VIEWPOINT_FORBIDDEN_CAMERA`（本模块 2928）**明列**
#   这些词，却**从未被任何代码消费**（全仓只有定义处与注释 —— 只被抄进了中文指令）
#   ⇒ 模型不听话时禁词直接提交给 ComfyUI ⇒ 用户实报「手选第一人称，出来的却是
#   第三人称人物在场的画面」。
# 修法：把这张**已建好却空转**的禁表接成机械闸（纯剔除、宁缺勿猜，与 31/40/46 刀同族）。
# ⚠ 三态判据**复用** `_first_person_framing`（近身帧＝全表／风景帧＝恒禁那一半／
#   无接触无环境＝不动），不得另写一份。


def test_第60刀_近身帧剔掉旁观与取景矛盾机位词():
    """近身接触帧 ⇒ 用全表 `_VIEWPOINT_FORBIDDEN_CAMERA`（旁观 ＋ 取景矛盾两半）。"""
    scene = _fp_scene()                      # narrative 命中「唇角」⇒ 上半身近身帧
    head = (
        "masterpiece, best quality, solo female, silver hair, lying on side, "
        "from behind, three-quarter back view, looking down at face, "
        "penis against rear, hand on hip, close-up"
    )

    out = profiles._strip_bystander_camera_tags(head, scene)

    for banned in ("from behind", "three-quarter back view", "looking down at face"):
        assert banned not in out
    # 未命中的 tag 逐字保留、顺序不变
    assert out == (
        "masterpiece, best quality, solo female, silver hair, lying on side, "
        "penis against rear, hand on hip, close-up"
    )


def test_第60刀_风景帧只剔恒禁那一半():
    """第 56 刀三态：风景帧放行全景 ⇒ 只剔 `_VIEWPOINT_BYSTANDER_ONLY`；
    `wide shot` / `full body` 这类**取景**词必须原样保留（用户定案：不能限制死特写中景）。

    ⚠ 夹具必须**不含任何接触词**：`_VIEW_FACE_CONTACT_RE` 含「唇」⇒ 用 `_fp_scene()` 的
    默认 `appearance`（「朱唇饱满」）会把本帧带成近身帧、测不到风景分支。"""
    scene = _fp_scene(
        narrative="山风穿过廊下，檐角的灯在远处晃。",
        appearance="银发高马尾、黑蕾丝眼罩",
        wardrobe="外袍",
    )
    head = "wide shot, full body, from behind, god's eye view, distant mountains"

    out = profiles._strip_bystander_camera_tags(head, scene)

    assert out == "wide shot, full body, distant mountains"


def test_第60刀_第三人称与缺人称键逐字节不动():
    """零回归锁：`viewpoint` 非 `first_person`（含缺键／空串／None）⇒ 逐字节返回原串。"""
    head = "from behind, wide shot, close-up"
    for scene in (
        _fp_scene(viewpoint="third_person"), _fp_scene(viewpoint=""),
        _fp_scene(viewpoint=None), {},
    ):
        assert profiles._strip_bystander_camera_tags(head, scene) == head


def test_第60刀_无接触无环境帧不收():
    """零回归锁：两边接触表都空、也无环境词 ⇒ `_first_person_framing` 为空
    ⇒ 没有收束依据 ⇒ 闸同样不动（与提示词侧「整个收束块不写」同口径）。

    ⚠ 与第 56 刀同款夹具（**不带 `appearance` / `wardrobe`**）——
    那两个字段也进 `_first_person_framing` 的 blob，`_fp_scene()` 默认值里
    「朱唇饱满」含「唇」、「宽厚圆硕的臀」含「臀」，会把本帧带成近身帧。"""
    scene = {"viewpoint": "first_person", "narrator": "洛渊", "rating": "sfw",
             "narrative": "她想了想，没说话。"}
    assert profiles._strip_bystander_camera_tags("from behind, close-up", scene) == \
        "from behind, close-up"


def test_第60刀_未命中时逐字节返回原串():
    """零回归锁：行内没有任何禁词 ⇒ 内容逐字节不变（不改写、不重排、不去重）。"""
    scene = _fp_scene()
    head = "masterpiece, best quality, solo female, close-up, her back arching toward the camera"
    assert profiles._strip_bystander_camera_tags(head, scene) == head


def test_第60刀_全部命中时不把首行剔空():
    """剔空保护（与 57 刀 `_strip_lower_body` 同族）：整行都是禁词 ⇒ 放弃本次剔、
    返回原串（宁缺勿猜 —— 清空首行会让下游质量行与内容 tag 全数丢失）。"""
    scene = _fp_scene()
    head = "from behind, rear view"
    assert profiles._strip_bystander_camera_tags(head, scene) == head


def test_第60刀_闸判据与first_person_framing同口径():
    """一致性锁：闸的三态必须**复用** `_first_person_framing`（同一个三态判据），
    不得各写一份 —— 否则会出现「提示词声明风景帧、闸却按近身帧剔掉全景词」。"""
    import inspect

    src = inspect.getsource(profiles._first_person_camera_ban)
    assert "_first_person_framing(scene)" in src
    assert "_VIEWPOINT_BYSTANDER_ONLY" in src
    assert "_VIEWPOINT_FORBIDDEN_CAMERA" in src


def test_第60刀_闸已接进anima归一化收口():
    """接线锁：`_normalize` 的 anima_tags 分支必须真的调用本闸
    （禁表建好却空转，正是本刀的成因）。"""
    import inspect

    src = inspect.getsource(profiles._normalize)
    assert "_strip_bystander_camera_tags(" in src


def test_第60刀_端到端首行禁词被剔而第二行不动():
    """端到端：走 `_normalize` 全路径，首行禁词必须消失；第二行是自由文本、不受闸影响。"""
    scene = _fp_scene()
    raw = (
        "masterpiece, best quality, anime coloring, solo female, from behind, close-up\n"
        "The camera looks at her back from behind while she lies on her side."
    )

    out = profiles._normalize("anima_tags", raw, scene)

    head, _, prose = out.partition(",\n")
    assert "from behind" not in head
    assert "close-up" in head                    # 未命中的镜头词保留
    assert "from behind" in prose                # 第二行不动


# ── 第 61 刀：第一人称「POV 正向声明」机械补（2026-09-28 · 用户定案「机械补」）──────
#
# 真机背景（第 60 刀同一批取证）：同一 slot 四次重生成里 `first person view`／`pov`
# **只在第 1 次出现**（profile LLM 自觉写的），第 2／3／4 次全缺 ⇒ 生图模型按默认
# **第三人称**构图、把叙事者的躯体当第三方画进画面。全仓 grep 证明该词形**没有任何注入点**
# （只出现在注释里）。
# 用户定案（原话）：「**机械补**」。
#
# ⚠ 与红线 23（「不机械拼硬标签」）的关系：红线 23 管的是**角色性别**那类「注入事实、
#   让模型自己措辞」的场景；本刀补的是**镜头身份声明**——它不是事实、是**视角口径**，
#   与 `_viewpoint_clause` 的中文条款同源 ⇒ 用户已就本项单独拍板，不构成对红线 23 的推翻。


def test_第61刀_第一人称缺声明时机械补上():
    scene = _fp_scene()

    out = profiles._ensure_first_person_view_tag(
        "masterpiece, best quality, solo female, close-up", scene)

    assert out == "masterpiece, best quality, solo female, close-up, first person view, pov"


def test_第61刀_已有等价声明时逐字节不动():
    """幂等锁：`first person view`／`first-person view`／`pov`／`male viewer pov` 任一在场
    ⇒ 不重复追加（否则首行会被叠成 `pov, pov`）。"""
    scene = _fp_scene()
    for head in (
        "masterpiece, solo female, first person view",
        "masterpiece, solo female, first-person view",
        "masterpiece, solo female, pov",
        "masterpiece, solo female, male viewer pov",
        "masterpiece, solo female, no viewer face, pov",
    ):
        assert profiles._ensure_first_person_view_tag(head, scene) == head


def test_第61刀_第三人称与缺人称键逐字节不动():
    """零回归锁：`viewpoint` 非 `first_person`（含缺键／空串／None）⇒ 逐字节返回原串。"""
    head = "masterpiece, solo female, close-up"
    for scene in (
        _fp_scene(viewpoint="third_person"), _fp_scene(viewpoint=""),
        _fp_scene(viewpoint=None), {},
    ):
        assert profiles._ensure_first_person_view_tag(head, scene) == head


def test_第61刀_空串不补():
    """宁缺勿猜：空串／纯空白没有位置语义 ⇒ 原样返回（不得补出一条孤零零的 tag）。"""
    scene = _fp_scene()
    assert profiles._ensure_first_person_view_tag("", scene) == ""
    assert profiles._ensure_first_person_view_tag("   ", scene) == "   "


def test_第61刀_端到端第一人称首行必含声明():
    scene = _fp_scene()
    raw = (
        "masterpiece, best quality, anime coloring, solo female, close-up, lying on side\n"
        "She lies on her side while the man's hand rests on her cheek."
    )

    out = profiles._normalize("anima_tags", raw, scene)

    head = out.splitlines()[0]
    assert "first person view" in head
    assert "pov" in head


def test_第61刀_端到端第三人称不补():
    scene = _fp_scene(viewpoint="third_person")
    raw = (
        "masterpiece, best quality, anime coloring, 2girls, close-up\n"
        "The two women stand facing each other."
    )

    out = profiles._normalize("anima_tags", raw, scene)

    assert "first person view" not in out.splitlines()[0]


def test_第61刀_接线锁_闸与补都接在归一化收口():
    import inspect

    src = inspect.getsource(profiles._normalize)
    assert "_strip_bystander_camera_tags(" in src
    assert "_ensure_first_person_view_tag(" in src


# ── 第 62 刀：第一人称「叙事者部位事实」的取舍（2026-09-28 · 用户定性）──────────────
#
# 用户定性（原话）：「2 的问题在于第一人称的**视觉下的取舍**，即第三人称是保证内容提示词
#   选择合适视角**全面展示信息**，那第一人称就是在内容的基础上**用第一人称去进行取舍或修改
#   使其符合第一人称情况下的特色**」。
#
# 真机现场（第 60 刀同一批取证 · 第 4 次重生成）：该帧是**上半身近身帧**（face 命中），
# 首行却**同时**写着 `an erect penis pressing against her buttocks`（下半身）与
# `… her face`（上半身）—— 两条**物理上不可能同现**，且前者根本装不进上半身取景。
# ⇒ 根因：57 刀 ③ 的「取景筛分」**只覆盖 `appearance`/`wardrobe`**，
#   **不覆盖 `_narrator_limb_facts` 产出的动作事实**。
# 修法＝把 57 刀 ③ 的同一条口径（**面优先**、**只做一个方向**、**剔空保护**）
#   延伸到叙事者部位事实。⚠ 只做「上半身帧剔下半身」这一个方向，反向不猜。


def _第一人称部位场景(**overrides):
    scene = {
        "viewpoint": "first_person",
        "narrator": "甲",
        "actors": ["乙"],
        "subjects": [{"name": "乙"}],
        "narrative": "那条肉棒贴着她脸颊，又抵在她腰上。",
        "appearance": "朱唇饱满",
        "wardrobe": "月白中衣",
    }
    scene.update(overrides)
    return scene


def test_第62刀_上半身帧剔掉下半身部位事实():
    """真机复现：上半身近身帧里的 `… her buttocks` 必须被剔（与 57 刀 ③ 同口径）。"""
    facts = profiles._narrator_limb_facts(_第一人称部位场景())

    assert "an erect penis pressing against her face" in facts
    assert not [fact for fact in facts if "buttocks" in fact], "上半身帧不得留下下半身部位事实"


def test_第62刀_下半身帧不筛只做一个方向():
    """保守锁：只有下半身接触点（无任何面颈胸肩词）⇒ **反向不猜**（与 57 刀 ③ 同口径）。"""
    scene = _第一人称部位场景(
        narrative="那条肉棒抵在她腰上。",
        appearance="银发高马尾",
        wardrobe="外袍",
    )

    facts = profiles._narrator_limb_facts(scene)

    assert facts == ["an erect penis pressing against her buttocks"]


def test_第62刀_无接触依据时不筛():
    """零回归锁：本帧无 face 依据（既非上半身帧）⇒ 不筛（与 57 刀 ③「宁缺勿猜」同口径）。"""
    scene = _第一人称部位场景(
        narrative="那条肉棒抵在她腰上。",
        appearance="银发高马尾",
        wardrobe="外袍",
    )

    assert profiles._first_person_upper_frame(scene) is False
    assert profiles._narrator_limb_facts(scene) == ["an erect penis pressing against her buttocks"]


def test_第62刀_剔空保护不把事实全剔掉():
    """剔空保护（与 57 刀 ③ `_strip_lower_body` 同族）：整帧只有下半身事实、
    而帧又是上半身 ⇒ 剔空 ⇒ **保留原文**（清空会让「叙事者局部入画」整条消失）。"""
    scene = _第一人称部位场景(narrative="那条肉棒抵在她腰上。", appearance="朱唇饱满")

    assert profiles._narrator_limb_facts(scene) == ["an erect penis pressing against her buttocks"]


def test_第62刀_第三人称与无人称键仍是空表():
    """零回归锁（与 43／47 刀同一条）：非第一人称 ⇒ 不产任何事实。"""
    for viewpoint in ("third_person", "", None):
        assert profiles._narrator_limb_facts(_第一人称部位场景(viewpoint=viewpoint)) == []


def test_第62刀_取舍判据与57刀筛分同口径():
    """一致性锁：上半身判据必须**复用同一份真源**（不得另写一份），否则会出现
    「提示词侧算上半身、事实侧算下半身」的自相矛盾。

    ⚠ 第 71 刀（2026-09-29）把真源从「裸调 `_VIEW_FACE_CONTACT_RE.search`」收敛成
    `_view_face_frame(blob)`（同一个 4 键 blob ＋ 面优先 ＋ **下身专有词例外**）。
    本锁随之内聚到新真源：断言**三处消费者**都走它、且**都不再裸调正则**
    （裸调＝口径分叉的开始，正是第 71 刀要根治的那类缺陷）。"""
    import inspect

    src = inspect.getsource(profiles._first_person_upper_frame)
    assert "_view_face_frame(blob)" in src
    for key in ("narrative", "appearance", "wardrobe", "draft_prompt"):
        assert key in src
    for fn in (profiles._first_person_framing, profiles.first_person_frame_filter,
               profiles._first_person_upper_frame):
        fn_src = inspect.getsource(fn)
        assert "_view_face_frame(blob)" in fn_src, fn
        assert "_VIEW_FACE_CONTACT_RE.search(blob)" not in fn_src, fn


# ── 第 63 刀：POV 声明「按三态分级」＋ 幂等识别面的**保守边界**（2026-09-28）──────
#
# 起因＝第 61 刀落完后的两个后患（先取证再动手）：
#   · 后患 A：幂等识别面若放宽到 `point of view`，会把 `from her/his point of view`
#     （**第三人称下也可能出现**的「从某人视角拍」）误当「已有第一人称声明」⇒ **不补**
#     ⇒ 缺陷反向复发。**方向原则：宁可重复追加（冗余、无害），不可误认为已有（漏补、致命）**
#     ⇒ 只认**无歧义的第一人称写法**：`first person perspective`／`from my point of view`。
#   · 后患 B：`pov` 在 Danbooru 里隐含「**视角人物的部分身体可见**」⇒ 风景帧（用户定案「放行
#     全景、彰显风景全貌」）与「无收束依据」帧若也补 `pov`，与该帧意图打架（可能诱导在风景里
#     画进一只手）⇒ 收成三态：**只有近身接触帧才补 `pov`**，其余只补 `first person view`。


def test_第63刀_受控放宽后这两条第一人称写法被认作已有声明():
    """明确无歧义的第一人称写法 ⇒ 幂等（不重复追加）。"""
    scene = _fp_scene()
    for head in (
        "masterpiece, solo female, first person perspective",
        "masterpiece, solo female, from my point of view",
    ):
        assert profiles._ensure_first_person_view_tag(head, scene) == head


def test_第63刀_有歧义的point_of_view一律不认_宁可冗余不可漏补():
    """方向锁：`from her/his/… point of view` **不得**被认作第一人称声明 ——
    它同样可能是第三人称下「从某角色视角拍」的描述；认错 ⇒ **不补** ⇒ 缺陷反向复发。
    正确行为是**照常补**（冗余无害）。"""
    scene = _fp_scene()
    for tail in (
        "from her point of view", "from his point of view",
        "from the woman's point of view", "from the man's point of view",
    ):
        head = f"masterpiece, solo female, {tail}"
        out = profiles._ensure_first_person_view_tag(head, scene)
        assert out == f"{head}, first person view, pov", f"{tail} 必须仍被补上"


def test_第63刀_近身帧补两个标签():
    scene = _fp_scene()                      # narrative 命中「唇角」⇒ 近身接触帧
    assert profiles._first_person_frame_kind(scene) == "near"
    out = profiles._ensure_first_person_view_tag("masterpiece, solo female", scene)
    assert out == "masterpiece, solo female, first person view, pov"


def test_第63刀_风景帧只补first_person_view不补pov():
    """`pov` 隐含「视角人物局部可见」⇒ 风景帧（放行全景）不声明它。"""
    scene = _fp_scene(
        narrative="山风穿过廊下，檐角的灯在远处晃。",
        appearance="银发高马尾", wardrobe="外袍",
    )
    assert profiles._first_person_frame_kind(scene) == "scenery"
    out = profiles._ensure_first_person_view_tag("masterpiece, solo female", scene)
    assert out == "masterpiece, solo female, first person view"
    assert "pov" not in out


def test_第63刀_无收束依据帧只补first_person_view():
    """无接触、也无环境词 ⇒ 没有「有局部入画」的正向证据 ⇒ 保守只补声明（宁缺勿猜）。"""
    scene = {"viewpoint": "first_person", "narrator": "甲", "rating": "sfw",
             "narrative": "她想了想，没说话。"}
    assert profiles._first_person_frame_kind(scene) == ""

    out = profiles._ensure_first_person_view_tag("masterpiece, solo female", scene)

    assert out == "masterpiece, solo female, first person view"
    assert "pov" not in out


def test_第63刀_三态与禁词闸同源_第三人称两处都零动作():
    """一致性锁＋反向锁：`_first_person_frame_kind` 必须与禁词闸**同源**
    （都从 `_first_person_framing` 派生）；第三人称 ⇒ 三态为空、禁词 0 条、POV 不补。"""
    import inspect

    src = inspect.getsource(profiles._first_person_frame_kind)
    assert "_first_person_framing(scene)" in src
    assert "不设近景上限" in src

    third = _fp_scene(viewpoint="third_person")
    assert profiles._first_person_frame_kind(third) == ""
    assert profiles._first_person_camera_ban(third) == ()
    head = "masterpiece, solo female"
    assert profiles._ensure_first_person_view_tag(head, third) == head


# ── 第 64 刀：把 POV 保证与禁词闸扩到 krea2 / niji_sections（2026-09-28）────────
#
# 第 63 刀实测登记：机制**只覆盖 `anima_tags`** ⇒ 换 profile 出图等于回到缺陷态。
# 本刀**按输出结构决定落点**（不硬套 anima 的做法）：
#   · `krea2` —— 两段式（首行 tags ＋ 散文），与 anima **同构** ⇒ 首行照 anima 处理；
#   · `niji_sections` —— 四段（`subject`/`style`/`additions`/参数），POV 声明与机位词
#     都属**内容**语义 ⇒ **只动 `subject` 段**；`style`/`additions` 是画风与附加词（塞 POV 会污染
#     风格语义）、`suffix` 是 niji 参数串（动了写坏参数语法）⇒ 一律不动；
#   · `natural_language` —— **单段散文**：机械剔词会伤语法/语义，追加声明句又会违反
#     红线 28「交付文本只写画面」（不得出现机制自述）⇒ **本刀刻意不动**，只登记。


def test_第64刀_krea2第一人称首行补声明并剔禁词():
    scene = _fp_scene()
    raw = (
        "masterpiece, best quality, solo female, from behind, close-up\n"
        "She lies on her side while the man's hand rests on her cheek."
    )

    out = profiles._normalize("krea2", raw, scene)

    head = out.splitlines()[0]
    assert "from behind" not in head
    assert "first person view" in head
    # 散文行不动
    assert "She lies on her side" in out


def test_第64刀_krea2第三人称逐字节不动():
    scene = _fp_scene(viewpoint="third_person")
    raw = "masterpiece, best quality, solo female, from behind, close-up\nShe lies on her side."

    out = profiles._normalize("krea2", raw, scene)

    assert "from behind" in out.splitlines()[0]
    assert "first person view" not in out


def test_第64刀_krea2单段形态也安全():
    """krea2 只有一行时同样是 tags 串 ⇒ 照样收口，不得抛错。"""
    scene = _fp_scene()
    out = profiles._normalize("krea2", "solo female, from behind", scene)
    assert out.splitlines()[0] == "solo female, first person view, pov"


def test_第64刀_niji声明落subject段且风格段与参数段不动():
    scene = _fp_scene()
    raw = (
        '{"subject": "solo female, from behind, close-up", "style": "anime coloring", '
        '"additions": "dramatic light", "suffix": "--ar 4:3 --niji 6"}'
    )

    out = profiles._normalize("niji_sections", raw, scene)

    lines = out.splitlines()
    assert "from behind" not in lines[0]
    assert "first person view" in lines[0]
    # 风格段 / 附加段 / 参数段逐字不动
    assert "anime coloring" in lines[1]
    assert "dramatic light" in lines[2]
    assert "--ar 4:3 --niji 6" in lines[3]


def test_第64刀_niji第三人称逐字节不动():
    scene = _fp_scene(viewpoint="third_person")
    raw = (
        '{"subject": "2girls, from behind", "style": "anime coloring", '
        '"additions": "dramatic light", "suffix": "--ar 4:3"}'
    )

    out = profiles._normalize("niji_sections", raw, scene)

    assert "from behind" in out.splitlines()[0]
    assert "first person view" not in out


def test_第147刀_natural_language成稿也有POV收口():
    """第 147 刀（2026-11-22 用户定案「所有提示词模版都要能套第一人称」）。

    第 64 刀当时把 `natural_language` 登记为「刻意不动」的边界（单段散文机械剔词伤语法、
    追加自述违反红线 28）。真机代价是：第一人称散文稿可以整篇写外部机位，成图是第三人称。
    ⇒ 本刀改为**成稿级**收口：剔封闭词表里的矛盾机位短语 + 补一句声明；
    T175 再把 `the camera …` 确定性改成第一人称，不可读时回退并留痕。
    """
    scene = _fp_scene()
    raw = "The camera looks at her back from behind while she lies on her side."

    out = profiles._normalize("natural_language", raw, scene)

    assert out.strip().startswith("First-person view.")
    assert "from behind" not in out
    assert "I look at her back" in out
    assert "the camera" not in out.lower()
    assert not profiles.pov_violations("natural_language", out, scene)


def test_第64刀_收口是幂等的_重跑不再追加():
    """`normalize_inline` 可能二次经过 ⇒ 已有声明的成稿必须逐字节不变。"""
    scene = _fp_scene()
    raw = (
        "masterpiece, best quality, solo female, close-up, first person view, pov\n"
        "She lies on her side."
    )

    out = profiles._normalize("krea2", raw, scene)

    assert out.splitlines()[0].count("pov") == 1


# ── 第 65 刀：叙事者部位事实的「呈现形态」机械化（追加式 · 2026-09-28）──────────
#
# 用户定性（原话）：「第一人称就是在内容的基础上**用第一人称去进行取舍或修改**使其符合
#   第一人称情况下的特色」。第 62 刀已做「**取舍**」；本刀补「**修改**」的机械保证。
#
# ⚠⚠ **刻意不做「改写」，只做「追加」**（复核后定案）：
#   · **改写**（把 `an erect penis slapping her face` 直接插成带状语的长串）⇒
#     ① 字段账本的 `expected` 与成稿形态**不一致** ⇒ 模型写短形态就判不 `covered`
#        ⇒ **新增假红面**（正是红线 72 警告的「永不消失的假红」）；
#     ② 打红 43／47 刀 **12 处**特征锁（那些锁断言的正是这些精确串）。
#   · **追加**（保留原串 **并** 补一条 `entering from the lower frame edge`）⇒
#     ① 原串**仍是成稿的连续子串** ⇒ 账本判据不受影响、**零假红**；
#     ② 既有 12 处断言全绿；
#     ③ 画面语义完全达成 —— `entering from the lower frame edge` 就是
#        `_viewpoint_clause` 既有的「局部从画面下缘进入」措辞。


def test_第65刀_部位事实补下缘进入限定且原串保留():
    scene = _第一人称局部场景()
    head = "masterpiece, solo female, an erect penis slapping her face, close-up"

    out = profiles._first_person_limb_entry_phrasing(head, scene)

    assert "entering from the lower frame edge" in out
    assert "an erect penis slapping her face" in out, "原串必须保留（账本 expected 判据不受影响）"


def test_第65刀_非部位事实不加限定():
    scene = _第一人称局部场景()
    head = "masterpiece, solo female, close-up, silver hair"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第65刀_幂等_已有下缘进入时不重复追加():
    scene = _第一人称局部场景()
    head = ("masterpiece, solo female, an erect penis slapping her face, "
            "entering from the lower frame edge")
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第65刀_第三人称不加():
    scene = _第一人称局部场景(viewpoint="third_person")
    head = "masterpiece, solo female, an erect penis slapping her face"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第65刀_端到端_anima首行含限定且原串仍在():
    scene = _第一人称局部场景()
    raw = (
        "masterpiece, best quality, anime coloring, solo female, close-up, "
        "an erect penis slapping her face\n"
        "She gasps as he presses the shaft against her cheek."
    )

    out = profiles._normalize("anima_tags", raw, scene)

    head = out.splitlines()[0]
    assert "entering from the lower frame edge" in head
    assert "an erect penis slapping her face" in head


def test_第65刀_krea2与niji走同一收口():
    scene = _第一人称局部场景()
    raw_krea = ("masterpiece, best quality, solo female, an erect penis slapping her face\n"
                "She gasps.")
    head_krea = profiles._normalize("krea2", raw_krea, scene).splitlines()[0]
    assert "entering from the lower frame edge" in head_krea

    raw_niji = ('{"subject": "solo female, an erect penis slapping her face", '
                '"style": "anime coloring", "additions": "dramatic light", "suffix": "--ar 4:3"}')
    head_niji = profiles._normalize("niji_sections", raw_niji, scene).splitlines()[0]
    assert "entering from the lower frame edge" in head_niji


# ── 2026-10-23：第一人称身高差 ⇒ 低机位仰拍（用户定案）────────────────────────
#
# 用户原话：「她近两米、比男主高一头，低机位能同时解决身高差和第一人称」。
# 判据只认**明确的身高差证据**（比 {{user}} 高 / 高出一个头 / a head taller than the user），
# 不按「身高近两米」单独猜；风景帧与第三人称零动作。
# 2026-10-23 用户纠正：身高差**只是参考**——「主角被对方抱起来不就是平视了吗」。
# ⇒ 画面事实出现改变相对高度的动作/姿态时，不机械补仰拍、也不剔高机位。

def _身高差场景(**over):
    scene = _fp_scene(
        appearance=(
            "身高近两米，比 {{user}} 高出一个头、暗黄色长发、朱唇饱满、"
            "黑色连衣裙、黑色连裤袜"
        ),
        narrative="他把指尖压在她唇角，抬头看她。",
    )
    scene.update(over)
    return scene


def test_身高差_首行补轻微仰拍并剔高机位():
    scene = _身高差场景()
    head = "masterpiece, best quality, 1girl, solo, from above, high angle, medium shot"

    out = profiles._first_person_head_guards(head, scene)

    assert "slight low angle, looking up" in out
    assert "from above" not in out and "high angle" not in out
    assert out.endswith("first person view, pov")


def test_身高差_无证据逐字节不动():
    """零回归锁：没有「比叙事者高」的明确证据 ⇒ 不补仰拍、条款也不出现。"""
    head = "masterpiece, best quality, 1girl, solo, medium shot"
    scene = _fp_scene()

    assert profiles._ensure_first_person_height_angle(head, scene) == head
    assert "身高差与仰拍" not in profiles._viewpoint_clause(scene)


def test_身高差_只写近两米不单独触发仰拍():
    """宁缺勿猜：绝对身高不是身高差证据——叙事者也可能同样高。"""
    head = "masterpiece, 1girl, solo, close-up"
    scene = _fp_scene(appearance="身高近两米、朱唇饱满")

    assert profiles._ensure_first_person_height_angle(head, scene) == head


def test_身高差_第三人称与风景帧不补仰拍():
    head = "masterpiece, 1girl, solo, close-up"
    third = _身高差场景(viewpoint="third_person")
    assert profiles._ensure_first_person_height_angle(head, third) == head
    assert "身高差与仰拍" not in profiles._viewpoint_clause(third)

    scenery = _身高差场景(
        appearance="比 {{user}} 高出一个头、黑色长裙",
        narrative="远处群山与湖面在暮色里展开。",
    )
    assert profiles._first_person_height_angle(scenery) is False
    assert profiles._ensure_first_person_height_angle(head, scenery) == head


def test_身高差_已有仰拍写法幂等():
    scene = _身高差场景()
    head = "masterpiece, 1girl, solo, slight low angle, looking up, close-up"

    assert profiles._ensure_first_person_height_angle(head, scene) == head


def test_身高差_中文条款只在有证据时出现():
    clause = profiles._viewpoint_clause(_身高差场景())

    assert "【视角·第一人称·身高差与仰拍】" in clause
    assert "slight low angle" in clause
    assert "**不得**用俯视、高机位" in clause


def test_身高差_端到端anima首行含仰拍第二行不动():
    scene = _身高差场景()
    raw = (
        "masterpiece, best quality, anime coloring, 1girl, solo, from above, medium shot\n"
        "She stands before him."
    )

    out = profiles._normalize("anima_tags", raw, scene)
    head, prose = out.splitlines()

    assert "slight low angle" in head
    assert "from above" not in head
    assert prose == "She stands before him."


def test_身高差_接线锁_归一化与头收口都接上():
    import inspect

    assert "_ensure_first_person_height_angle(" in inspect.getsource(profiles._normalize)
    assert "_ensure_first_person_height_angle(" in inspect.getsource(
        profiles._first_person_head_guards,
    )


def test_身高差_被抱起时不机械仰拍也不剔高机位():
    """用户纠正：「主角被对方抱起来不就是平视了吗」⇒ 身高差只是参考。"""
    scene = _身高差场景(narrative="他将她打横抱起，她垂眸看他。")
    head = "masterpiece, best quality, 1girl, solo, high angle, medium shot"

    assert profiles._first_person_height_angle(scene) is False
    assert profiles._ensure_first_person_height_angle(head, scene) == head
    clause = profiles._viewpoint_clause(scene)
    assert "【视角·第一人称·相对位置优先（身高差只是参考）】" in clause
    assert "打横抱起" in clause
    assert "slight low angle" not in clause


def test_身高差_相对高度变化线索覆盖常见姿态():
    head = "masterpiece, 1girl, solo, high angle, close-up"
    for extra in (
        "她坐在他腿上，低头看他。",
        "她坐在椅子上，抬眸看他。",
        "她俯身凑近，鼻尖几乎相触。",
        "他跪在她面前。",
        "她躺在他怀里。",
        "She is carried in his arms.",
        "She straddles his lap.",
        "She bends down to his level.",
        "She is kneeling in front of him.",
    ):
        scene = _身高差场景(narrative=extra)
        assert profiles._first_person_height_angle(scene) is False, extra
        assert profiles._ensure_first_person_height_angle(head, scene) == head, extra


def test_身高差_抱起双臂不算相对高度变化():
    """「抱起双臂」是手臂动作、不是位移 ⇒ 不得因此关掉仰拍。"""
    scene = _身高差场景(narrative="她抱起双臂，站在他面前。")

    assert profiles._first_person_height_angle(scene) is True


def test_身高差_相对高度未变时仍按内容补仰拍():
    """同一身高差、动作是并立陈述 ⇒ 身高差在此时才真正成立，仰拍照补。"""
    scene = _身高差场景(narrative="她站在他面前。")
    head = "masterpiece, 1girl, solo, high angle, close-up"

    out = profiles._ensure_first_person_height_angle(head, scene)

    assert "slight low angle, looking up" in out
    assert "high angle" not in out


def test_身高差_端到端anima被抱起保留高机位():
    scene = _身高差场景(narrative="他将她打横抱起。")
    raw = (
        "masterpiece, best quality, 1girl, solo, high angle, medium shot\n"
        "She is held in his arms."
    )

    out = profiles._normalize("anima_tags", raw, scene)
    head, prose = out.splitlines()

    assert "slight low angle" not in head
    assert "high angle" in head
    assert prose == "She is held in his arms."


# ── 第 66 刀：POV 覆盖面的「防呆登记」（2026-09-28 · 用户「按防呆登记动手」）──────
#
# 真机取证：`agent-trace.jsonl` 的 `prompt_profile` **33/33 全是 `anima_tags`**
# ⇒ `natural_language` **近期零使用**；而它按第 64 刀的设计**刻意没有机械层**
# （单段散文：机械剔词伤语法/语义、追加声明句违反红线 28「交付文本只写画面」）。
# 本刀把这件事**变成可观测的**：第一人称下若真的用了它，trace 里能看到告警，
# 而不是静默回到「**第三人称人物在场**」的缺陷态。
# ⚠ 只**返回诊断串**、不改任何输出（零回归：非第一人称／已覆盖 profile／未知 profile ⇒ 空串）。


def test_第66刀_已覆盖的三个profile不告警():
    scene = _fp_scene()
    for profile in ("anima_tags", "krea2", "niji_sections"):
        assert profiles.viewpoint_coverage_warning(profile, scene) == ""


def test_第147刀_全部profile都没有未覆盖告警():
    """第 147 刀把成稿级审计补齐到全部 profile ⇒ 第 66 刀那张「欠债表」清零。

    第 66 刀当时登记 `natural_language`／`moss_caption` 为「没有 POV 机械保证」；
    真机代价是 MOSS 模板（用户当前用的档）在第一人称下照样出第三人称成图。
    ⇒ 现在五个档都过 `pov_local_repair`／`pov_ensure_declaration`／`pov_violations`，
    告警必须是空串（否则说明又有人往欠债表里加了项）。
    """
    scene = _fp_scene()
    for profile in ("anima_tags", "krea2", "niji_sections", "natural_language", "moss_caption"):
        assert profiles.viewpoint_coverage_warning(profile, scene) == ""
    assert profiles._FP_UNCOVERED_PROFILES == frozenset()


def test_第66刀_第三人称不告警():
    scene = _fp_scene(viewpoint="third_person")
    assert profiles.viewpoint_coverage_warning("natural_language", scene) == ""


def test_第66刀_未知或空profile不制造噪音():
    """白名单式：只对**已知未覆盖**的 profile 告警 ⇒ 空值/未知 profile 一律静默。"""
    scene = _fp_scene()
    for profile in ("", "unknown_profile"):
        assert profiles.viewpoint_coverage_warning(profile, scene) == ""


# ══════════════════════════════════════════════════════════════════════════════
# 第 67 刀（2026-09-29 用户真机审查）：JSON 残留机械闸
# 真机 turn `d3d32fda` · 槽 `illo-req-…-54-1`：模型/repair 返回被截断的半 JSON，
# `_json_object` 与 `_labelled_fields_object` 双双失败 ⇒ 非 JSON 分支把残片当 tag、
# `content": "` 当散文行，而散文判据 `^[A-Za-z][^.?!]{24,}[.?!]` 被它**意外满足**
# ⇒ 交付 976 字半 JSON 残留，真正的第二行内容描述整段丢失。
# 用户原话：「正常来说这里上半段应该还是 tag」「槽 1 的下一段的内容描述文段还丢失了」。
# ══════════════════════════════════════════════════════════════════════════════


def test_第67刀_JSON残留体检_花括号命中():
    assert profiles._json_residue_hits('a tag run, {, "content": "x')
    assert profiles._json_residue_hits("1girl, solo, }")


def test_第67刀_JSON残留体检_规格字段裸标签命中():
    raw = 'medium shot, "supporting_elements": [, "her hand, ], " in the room'
    assert profiles._json_residue_hits(raw)


def test_第67刀_JSON残留体检_引号紧邻结构标点命中():
    assert profiles._json_residue_hits('masterpiece, "1girl", solo')
    assert profiles._json_residue_hits('masterpiece, zoom"[, solo')


def test_第67刀_JSON残留体检_正常英文成稿零命中():
    clean = (
        "masterpiece, best quality, anime coloring, 1girl, solo, first person view,\n"
        "Her head tips back into the bedding as her spine bows in a taut arc, the lace "
        "blindfold pressing a shallow red line across her nose bridge."
    )
    assert profiles._json_residue_hits(clean) == []
    # 正常引号（不紧邻结构标点）不得误伤
    assert profiles._json_residue_hits('a "crimson eye" glows in the dark') == []


def test_第67刀_半JSON残片成稿判死不再交付():
    """真机原样残片：非 JSON 分支曾把它当 tag＋散文行交付；现在必须判死（返回空串）。"""
    residue = (
        "{\n"
        '  "visual_hook": "full crimson lips parted in sleep,\n'
        '  "supporting_elements": [\n'
        '    "Her flattened hand on the mattress,\n'
        "  ],\n"
        '  "content": "1girl, solo, fox ears, silver hair, upper body, anime style.\n'
    )
    assert profiles._normalize("anima_tags", residue, _scene()) == ""


def test_花括号闸对已登记内容宏豁免_未登记宏仍判死():
    """2026-11-18 收口：{{user}}/{{char}}/{{lastUserMessage}} 等登记内容宏（ST 卡标准
    语义）不是 JSON 残留——真机 appearance 含 {{user}} 会把整份 deterministic_fallback
    判空的既有缺陷就此治掉。豁免走单一属主 `preset_store.strip_content_macros`；
    未登记宏与裸花括号照旧判死。"""
    # 登记宏（大小写不敏感）⇒ 花括号豁免，其余检查照常
    assert profiles._json_residue_hits("taller than {{user}}, {{Char}} alone") == []
    assert profiles._json_residue_hits(
        "masterpiece, 1girl, solo,\nreplay {{lastUserMessage}} at depth") == []
    # 未登记宏 ⇒ 仍按残留判死
    assert profiles._json_residue_hits("taller than {{random_macro}}")
    # 裸花括号/裸右括号 ⇒ 仍判死（豁免不放宽既有命中）
    assert profiles._json_residue_hits('a tag run, {, "content": "x')
    assert profiles._json_residue_hits("1girl, solo, }")


def test_第67刀_干净的anima两行稿不受影响():
    """零回归锁：合格稿逐字不变（不得被新闸误判为残留）。"""
    clean = (
        "1girl, solo, fox ears, upper body, first person view, anime style,\n"
        "Her head tips back into the bedding as her spine bows in a taut arc and the "
        "lace blindfold presses a shallow red line across her nose bridge."
    )
    out = profiles._normalize("anima_tags", clean, _scene())
    assert out.strip()
    assert profiles._json_residue_hits(out) == []


# ══════════════════════════════════════════════════════════════════════════════
# 第 68 刀（2026-09-29 用户真机审查）：散文行元语言机械剔
# 用户原话：「内容描述不是说要明说**镜头即叙述者的双眼**、所以叙述者从不出现在画面里，
# **而是你的内容描述能透露出这一点**，因为**人家模型哪里知道叙述者是谁**」。
# 真机 7 份成稿里 4 份散文行开头就是元语言（根因＝第 55／56 刀中文指令
# 「镜头**已经固定**在**叙事者的眼睛位置上**」被模型照抄成英文）。
# ══════════════════════════════════════════════════════════════════════════════


def _fp_prose_scene():
    return {"viewpoint": "first_person", "narrator": "洛渊", "actors": ["沈映澜"]}


def test_第68刀_剔掉镜头即叙述者双眼整块前缀_画面事实留全():
    prose = (
        "The camera is the narrator's eyes, so the narrator never appears in frame; "
        "only the woman is visible, her lower face and silver ponytail occupying the top "
        "of the composition while her loosened robe draws the eye downward."
    )
    out = profiles._first_person_prose_meta_guard(prose, _fp_prose_scene())
    assert "camera" not in out.lower()
    assert "narrator" not in out.lower()
    # 画面事实逐字保留
    assert "her lower face and silver ponytail occupying the top of the composition" in out
    assert "her loosened robe draws the eye downward." in out
    assert out[0].isupper()


def test_第68刀_剔掉镜头固定在叙述者眼高的从句():
    prose = (
        "The camera holds at the narrator's eye level, close enough that only the woman's "
        "upper body fills the frame; her silver ponytail spills across the pillow."
    )
    out = profiles._first_person_prose_meta_guard(prose, _fp_prose_scene())
    assert "camera" not in out.lower()
    assert "narrator" not in out.lower()
    assert "only the woman's upper body fills the frame" in out
    assert "her silver ponytail spills across the pillow." in out


def test_第68刀_剔掉指向镜头方位短语():
    prose = "Her back is turned toward the camera, silver ponytail edged in warm light."
    out = profiles._first_person_prose_meta_guard(prose, _fp_prose_scene())
    assert "camera" not in out.lower()
    assert "Her back is turned" in out
    assert "silver ponytail edged in warm light." in out


def test_第68刀_非第一人称逐字节返回原串():
    prose = "The camera is the narrator's eyes, so the narrator never appears in frame."
    assert profiles._first_person_prose_meta_guard(prose, {"viewpoint": "third_person"}) == prose
    assert profiles._first_person_prose_meta_guard(prose, {}) == prose


def test_第68刀_零命中逐字节返回_幂等():
    prose = "Her head tips back into the bedding as her spine bows in a taut arc."
    assert profiles._first_person_prose_meta_guard(prose, _fp_prose_scene()) == prose


def test_第68刀_端到端_第一人称成稿散文行不含元语言():
    raw = json.dumps({
        "visual_hook": "a strong diagonal lead the eye to the decisive glance",
        "primary_focus": "the reflected crimson eye",
        "supporting_elements": ["silver crest", "pale silhouette"],
        "content": (
            "1girl, solo, fox ears, upper body, first person view, anime style,\n"
            "The camera is the narrator's eyes, so the narrator never appears in frame; "
            "only the woman is visible, her loosened robe draws the eye downward."
        ),
    })
    scene = dict(_scene())
    scene.update({"viewpoint": "first_person", "narrator": "洛渊"})
    out = profiles._normalize("anima_tags", raw, scene)
    assert out.strip()
    assert "camera" not in out.lower()
    assert "narrator" not in out.lower()
    assert "her loosened robe draws the eye downward." in out


def test_第68刀_裸前缀镜头即叙述者双眼也剔掉():
    """真机 slot `-54-4`：「The camera is the narrator's eyes, looking down at … from a
    first-person perspective.」——前半句没有 `so the narrator never appears…`，① 匹配不到。"""
    prose = (
        "The camera is the narrator's eyes, looking down at the woman's sleeping face and "
        "upper body from a first-person perspective. Her lace eye mask sits above her nose."
    )
    out = profiles._first_person_prose_meta_guard(prose, _fp_prose_scene())
    assert "camera" not in out.lower()
    assert "narrator" not in out.lower()
    assert out.startswith("Looking down at the woman's sleeping face and upper body.")
    assert "Her lace eye mask sits above her nose." in out


def test_第68刀_残留的叙述者所有格去主语化():
    """真机 slot `-54-3`：`while the narrator's lower body enters only as a cropped segment
    from the bottom edge`——局部入画语义正确，但 `narrator` 一词必须去掉。"""
    prose = (
        "Its fabric creased where her body has shifted, while the narrator's lower body "
        "enters only as a cropped segment from the bottom edge."
    )
    out = profiles._first_person_prose_meta_guard(prose, _fp_prose_scene())
    assert "narrator" not in out.lower()
    assert "while a lower body enters only as a cropped segment from the bottom edge." in out
    assert "Its fabric creased where her body has shifted," in out


def test_第68刀_真机七份成稿散文行全清():
    """回归网：把真机 7 份成稿的散文行原样过闸，全部不得再有元语言残留。"""
    reals = [
        "Her head tips back into the bedding as her spine bows in a taut arc.",
        "The camera is the narrator's eyes, so the narrator never appears in frame; "
        "only the woman is visible, her lower face and silver ponytail occupying the top.",
        "The camera holds at the narrator's eye level, close enough that only the woman's "
        "upper body fills the frame.",
        "The camera is the narrator's eyes, looking down at the woman's sleeping face and "
        "upper body from a first-person perspective.",
        "The camera holds the narrator's position at the bedside as she sits with her back turned.",
        "Her back is turned toward the camera and she sits without moving.",
    ]
    for prose in reals:
        out = profiles._first_person_prose_meta_guard(prose, _fp_prose_scene())
        assert "camera" not in out.lower(), prose
        assert "narrator" not in out.lower(), prose
        assert out.strip(), prose


def _fp_nsfw_system():
    return profiles._system(
        "natural_language", {"rating": "nsfw", "viewpoint": "first_person", "narrator": "甲"},
    )


def _guide_block() -> str:
    system = _fp_nsfw_system()
    i = system.index("【视角·第一人称·接触形态的具体写法】")
    j = system.find("【", i + 1)
    return system[i: j if j != -1 else len(system)]


# ══════════════════════════════════════════════════════════════════════════════
# 第 69 刀（2026-09-29 用户口径）：接触形态的**正向引导**
# 用户原话：「你的描述应该是一个腿被手掰开、肉棒贴在女角色的小穴口隔着内裤布料磨蹭、
#   女角色内裤湿透透明。这种描述就没有说主人公完整入场，只是**描述有器官在对应的位置**」。
# 动机：第 68 刀只做了「剔掉元语言」这半（减法），剔完出现**描述真空**
#   （真机 slot `-54-2` 剔完只剩「Only the woman is visible, her lower face …」）。
# ══════════════════════════════════════════════════════════════════════════════


def test_第69刀_两类接触形态例子逐字落地():
    clause = _guide_block()

    assert "只写器官在对应位置" in clause
    # ① 撬开／推动肢体
    assert "a hand prying her leg open" in clause
    assert "her leg lifted and pressed aside by a hand" in clause
    # ② 隔着衣物的接触
    assert "the shaft pressed against her through the damp fabric" in clause
    assert "the wet cloth clinging translucent to the skin" in clause
    # 只写衣物可见状态、不得补布下形态
    assert "只写衣物本身可见的状态" in clause
    assert "衣物之下的器官形态" in clause


def test_第69刀_例子一律条件式不得变成无条件许可():
    """红线：新例子必须承接上一条「没写就一律不写」，不得变成无条件放行。"""
    clause = _guide_block()

    # 两类例子必须在**同一句**里被「条件 + 禁止」框住，不得变成无条件放行
    assert "两种形态（**仅在输入画面事实写明时才写**，没写一律不写）" in clause


def test_第69刀_例子不得顶掉取景上限():
    """红线：新增例子必须**继承**既有取景上限与「只写接触点那一小段」。"""
    clause = _guide_block()

    assert "本帧取景上限与「只写接触点那一小段」的约束**仍然全部适用**" in clause


def test_第69刀_例子不引任何机位词():
    """红线：例子只引身体部位与接触词——引机位词会诱发第 60 刀的禁用机位。"""
    low = _guide_block().lower()

    for word in ("wide shot", "long shot", "full body", "from above", "from behind",
                 "rear view", "looking down", "bird", "camera"):
        assert word not in low, word


def test_第69刀_第三人称与无视角不出现接触形态条款():
    """零回归锁：第三人称走独立分支；`viewpoint` 缺失 ⇒ 整块视角条款缺席。"""
    third = profiles._system(
        "natural_language", {"rating": "nsfw", "viewpoint": "third_person", "narrator": "甲"},
    )
    assert "接触形态的具体写法" not in third
    assert "接触形态" not in profiles._system("natural_language", {"rating": "sfw"})


# ══════════════════════════════════════════════════════════════════════════════
# 第 70 刀（2026-09-29 · 与第 69 刀配套）：**隔着布料的器官接触**出处闸
# 放开写法即须配闸：这类描述最容易被写到没有出处的帧上，而既有编造闸
# （`_UNSOURCED_DEVICE_RULES`）**只管道具、不含身体部位与接触形态**。
# ══════════════════════════════════════════════════════════════════════════════

_FAKE_CONTACT = "the shaft pressed against her through the damp fabric"

_SOURCED_CONTACT_SCENE = (
    "他胯下那件勃起的东西贴上去，先在穴口外沿碾了两遭，柱身压住那道缝，"
    "上下拖过去两次，每拖一次，布面上就洇出一层新的湿。"
)


def test_第70刀_有出处则放行():
    """真机 slot `-54-2` 的画面事实（隔着布料磨蹭、布面洇湿）⇒ 必须放行。"""
    scene = dict(_scene())
    scene["narrative"] = _SOURCED_CONTACT_SCENE
    assert profiles._unsourced_contact_hits(_FAKE_CONTACT, scene) == []
    assert profiles._unsourced_contact_errors(_FAKE_CONTACT, scene) == []


def test_第70刀_无出处则判死():
    scene = dict(_scene())
    scene["narrative"] = "院里雪还在下，他站在窗前看雪。"
    scene["locale"] = "书房"
    assert profiles._unsourced_contact_hits(_FAKE_CONTACT, scene)
    assert profiles._unsourced_contact_errors(_FAKE_CONTACT, scene)
    assert "没有出处" in profiles._unsourced_contact_errors(_FAKE_CONTACT, scene)[0]


def test_第70刀_空场景一律放行():
    """与道具闸同构：`_device_source` 为空 ⇒ 无出处可言 ⇒ 不得误杀。"""
    assert profiles._unsourced_contact_hits(_FAKE_CONTACT, {}) == []
    assert profiles._unsourced_contact_hits(_FAKE_CONTACT, {"narrative": "  "}) == []


def test_第70刀_阴性不误伤():
    """只写「湿布料」「光柱」而不写器官隔着布料接触 ⇒ 不得命中。"""
    scene = dict(_scene())
    scene["narrative"] = "床上只有她一个人。"
    for prose in (
        "the shaft of light falls across her thigh and the cloth of her robe",
        "she is wet through, the fabric of her robe clings to her back",
        "a damp patch darkens the cloth beneath her, translucent with sweat",
    ):
        assert profiles._unsourced_contact_hits(prose, scene) == [], prose


def test_第70刀_两个词序都覆盖():
    """器官在前／布料在前两种语序都要命中。"""
    scene = dict(_scene())
    scene["narrative"] = "床上只有她一个人。"
    for prose in (
        "the bulge of his groin pressing against her through the thin underwear",
        "a hard outline straining beneath the wet cloth of her robe",
        "through the soaked loincloth the shaft grinds against her",
    ):
        assert profiles._unsourced_contact_hits(prose, scene), prose


def test_第70刀_接线到_errors与补丁门槛():
    """两处接线必须都在（缺一处就会「判错看得见、交付拦不住」）。"""
    import inspect

    assert "_unsourced_contact_errors(prompt, scene)" in inspect.getsource(profiles._errors)
    patched_src = inspect.getsource(profiles._patch_failed_prompt)
    assert "_unsourced_contact_hits(patched, scene)" in patched_src


def test_第70刀_端到端_errors出现编造接触():
    scene = dict(_scene())
    scene.update({"viewpoint": "first_person", "narrator": "甲"})
    scene["narrative"] = "院里雪还在下，她坐在窗边。"
    prompt = ("1girl, solo, first person view,\n"
              "the shaft pressed against her through the damp fabric while she sits still.")
    errs = profiles._errors("anima_tags", prompt, scene)
    assert any("隔着布料的器官接触" in e for e in errs), errs


# ══════════════════════════════════════════════════════════════════════════════
# 第 71 刀（2026-09-29 真机 + 探针双实锤）：取景上限判错
# 病根：`_VIEW_FACE_CONTACT_RE` 含**裸子串** `口`／`唇`／`面` ⇒
#   「**穴口**」的「口」、「**阴唇**」的「唇」、「**布面／褥面**」的「面」被当成面部接触
#   ⇒ `face=True` ⇒ 取景上限锁成「上半身」，而那一帧的画面事实全是下半身动作
#   ⇒ 模型为了把器官接触塞进上半身，**把接触点挪到了脸上**（探针复现：
#     事实「肉棒贴着阴唇碾两遭」→ 成稿 `penis on face` / `glans pressing her cheek`）。
# 修法：② 裸字改复合词；③ 下身专有词压过面命中。
# ══════════════════════════════════════════════════════════════════════════════


def _vp_scene(narrative: str):
    return {
        "narrative": narrative,
        "appearance": "爱丽丝：银发",
        "wardrobe": "月白中衣、白袜",
        "draft_prompt": "close-up",
        "viewpoint": "first_person",
        "narrator": "甲",
        "actors": ["爱丽丝"],
        "rating": "nsfw",
    }


def _vp_limit(narrative: str) -> str:
    text = profiles._first_person_framing(_vp_scene(narrative))
    if "上半身" in text:
        return "上半身"
    return "下半身" if "下半身" in text else "不给上限"


def test_第71刀_穴口不再被当成面部接触():
    """真机 `[38]`：「穴口那圈软肉」的「口」曾被当成口部接触 ⇒ 锁成上半身。"""
    assert _vp_limit("指腹压在穴口那圈软肉上。") == "下半身"
    assert _vp_limit("他把她一条大腿往前拨开、膝弯往外搁平。") == "下半身"


def test_第71刀_阴唇与缝口不再被当成面部接触():
    """真机 `[39]`：「阴唇」的「唇」、「缝口」的「口」双双误命中 ⇒ 锁成上半身。"""
    assert _vp_limit("他把肉棒先贴着阴唇上下碾了两遭。") == "下半身"
    assert _vp_limit("龟头在缝口上顶住，再往里推。") == "下半身"


def test_第71刀_布面褥面不再被当成面部接触():
    """真机高频词「布面上洇出一层新的湿」「褥面中间那块洇透了」不得算面部。"""
    assert _vp_limit("布面上洇出一层新的湿。") != "上半身"
    assert _vp_limit("褥面中间那块洇透了。") != "上半身"


def test_第71刀_真上半身接触仍判上半身():
    """零回归锁：真正的面/唇/胸/颈接触不得被 ② 改坏。"""
    for nar in ("他把肉棒压在她嘴唇上。", "龟头贴着她的脸颊蹭了一下。",
                "他低头咬住她锁骨。", "他把脸埋在她胸前。"):
        assert _vp_limit(nar) == "上半身", nar


def test_第71刀_下身专有词压过面命中():
    """③：`阴唇`／`穴口` 命中时**压过**面命中；但「大腿＋脸同现」这类**不许**被压。"""
    assert _vp_limit("他把肉棒贴着阴唇上下碾，她嘴唇微启。") == "下半身"
    assert _vp_limit("龟头顶在穴口，她脸埋在枕里。") == "下半身"
    # 反例：大腿与面部接触同真 ⇒ 接触点在脸 ⇒ 仍按上半身（③刻意不收 `大腿`/`臀`）
    assert _vp_limit("她的大腿搭在他肩上，龟头压在她脸上。") == "上半身"


def test_第71刀_strict表是lower表的子集():
    """不变式锁：strict ⊆ lower —— 否则压过面命中后本表认不出它，上限掉成「不给上限」。"""
    words = [
        w for w in profiles._VIEW_LOWER_STRICT_RE.pattern.replace("(?:", "").replace(")", "").split("|")
        if w
    ]
    assert words
    for word in words:
        assert profiles._VIEW_LOWER_CONTACT_RE.search(word), word


def test_第71刀_三处消费者共用同一真源():
    """口径分叉就会出现「提示词声明上半身、筛分却按下半身」（第 57 刀 ③ 的老坑）。"""
    import inspect

    for fn in (profiles._first_person_framing, profiles.first_person_frame_filter,
               profiles._first_person_upper_frame):
        fn_src = inspect.getsource(fn)
        assert "_view_face_frame(blob)" in fn_src, fn
        assert "_VIEW_FACE_CONTACT_RE.search(blob)" not in fn_src, fn


def test_第71刀_取景上限与筛分scope恒一致():
    """同一帧上，`_first_person_framing` 的上限与 `_first_person_upper_frame` 必须同真同假。"""
    for nar in ("他把肉棒先贴着阴唇上下碾了两遭。", "指腹压在穴口那圈软肉上。",
                "他把肉棒压在她嘴唇上。", "布面上洇出一层新的湿。"):
        scene = _vp_scene(nar)
        upper_limit = "上半身" in profiles._first_person_framing(scene)
        assert upper_limit == profiles._first_person_upper_frame(scene), nar


def test_第71刀_非第一人称零回归():
    """零回归锁：`viewpoint` 非第一人称 ⇒ 三处一律不介入。"""
    scene = _vp_scene("他把肉棒先贴着阴唇上下碾了两遭。")
    scene["viewpoint"] = "third_person"
    assert profiles._first_person_framing(scene) == ""
    assert profiles._first_person_upper_frame(scene) is False


# ══════════════════════════════════════════════════════════════════════════════
# 第 72 刀（2026-09-29 探针抓到、零 LLM 复现）：纯逗号串整段交付两遍
# 根因：`_normalize` 的「纯逗号短语」分支把 `tag_head` 与 `prose` 设成**同一个串**
#   （注释里写明「同一段文字既进 tags 又进 prose」），而交付时那是**两行**
#   ⇒ 整段逐字出现两遍（真机 [38] 第 1 跑 2340 字里约 1100 字重复；
#      零 LLM 复现形状：同一串出现 2 次、首行以逗号收尾、次行以句号收尾）。
# 修法：按段长机械切分（≥6 词＝成句段），**不新增任何字**；切不动则保持旧行为。
# ══════════════════════════════════════════════════════════════════════════════

_PHRASE_CONTENT = (
    "masterpiece, best quality, anime coloring, 1girl, solo, first person view, upper body, "
    "silver hair, high ponytail, fox ears, lace eye blindfold, moon-white inner robe, "
    "a single hand entering from the lower frame edge with fingertips pressing the damp patch"
)
_PHRASE_LONG = "a single hand entering from the lower frame edge with fingertips pressing the damp patch"


def _phrase_raw(content: str) -> str:
    return json.dumps({
        "visual_hook": "a narrow moonlight blade",
        "primary_focus": "the reflected eye",
        "supporting_elements": ["silver crest"],
        "content": content,
    })


def _phrase_scene():
    # 叙事必须**无动作**：本组测试只隔离逗号切分的两行合同，不测动作保留。
    # 第 134 刀起「侧躺」映射成动作 ⇒ 旧叙事「她侧躺着。」会触发动作保留闸，
    # 而 _PHRASE_CONTENT 是手部特写、无 lying 词 ⇒ 改用纯外貌叙事保持无动作。
    return {"viewpoint": "third_person", "rating": "sfw", "actors": ["爱丽丝"], "narrative": "她有一头银色的长发。"}


def test_第72刀_纯逗号串不再整段交付两遍():
    """真机形状：同一串出现两次、首行逗号收尾、次行句号收尾 ⇒ 必须消除。"""
    out = profiles._normalize("anima_tags", _phrase_raw(_PHRASE_CONTENT), _phrase_scene())

    assert len(out.splitlines()) == 2
    assert out.count(_PHRASE_LONG) == 1, out
    assert out.lower().count("masterpiece") == 1, out
    # 首行是 tag 串、次行是散文行（成句段只出现在次行）
    head, _, prose = out.partition("\n")
    assert _PHRASE_LONG not in head
    assert _PHRASE_LONG in prose


def test_第72刀_切分后仍满足两行合同():
    """切分不得把合同切坏：仍须「正好两行 ＋ 首行质量词与 ≥6 tags ＋ 次行英文画面描述」。"""
    out = profiles._normalize("anima_tags", _phrase_raw(_PHRASE_CONTENT), _phrase_scene())

    assert profiles._errors("anima_tags", out, _phrase_scene()) == []


def test_第72刀_tag行不留成句长段():
    """首行不得再含任何 ≥6 词的成句段（那正是重复的来源）。"""
    out = profiles._normalize("anima_tags", _phrase_raw(_PHRASE_CONTENT), _phrase_scene())
    head = out.splitlines()[0]

    assert not any(len(seg.split()) >= 6 for seg in head.split(",")), head


def test_第72刀_切不动时保持旧行为不劣化():
    """tag 段不足 6 条 / 没有成句段 ⇒ `_split_comma_phrase` 返回 `(原串, "")`，不制造新形态。"""
    content = "1girl, solo, silver hair, a single hand pressing the damp patch here"
    tags, prose = profiles._split_comma_phrase(content)
    assert (tags, prose) == (content, "")
    # 裸 tag 串（最长 3 词）本就不算描述 ⇒ 仍走旧判死路径
    bare = "1girl, long black hair, amber eyes, white shirt, black pencil skirt, legs together"
    assert profiles._split_comma_phrase(bare) == (bare, "")
    assert profiles._looks_like_scene_description(bare) is False


def test_第72刀_切分门槛与描述判据同源():
    """两处必须共用同一个 6 词门槛：判定「是描述」却切不出描述段＝空转。"""
    five = "a hand pressing down hard"               # 5 词
    six = "a single hand pressing down on the patch"  # 7 词
    assert profiles._looks_like_scene_description(f"1girl, solo, {five}") is False
    assert profiles._looks_like_scene_description(f"1girl, solo, {six}") is True
    tags, prose = profiles._split_comma_phrase("1girl, solo, a, b, c, d, e, f, " + six)
    assert prose == six
    assert "1girl, solo" in tags


# ══════════════════════════════════════════════════════════════════════════════
# 第 73 刀（2026-09-29 探针 [38] ＋ 真机 09-29 批次）：第一人称首行「指向镜头的
# 方位短语」去机位化
#
# 根因：上游「禁用机位」条款**自相矛盾**——`_viewpoint_clause` 一边禁 `from behind`／
#   `rear view`，一边**亲手给出** `her back arching toward the camera` 作范例；
#   而同一段提示词里的 `_FP_PROSE_NO_META_CLAUSE`（第 68 刀）又明禁散文行出现
#   `camera`／`viewer`。⇒ 真机 slot `-54-5` 首行 `back turned toward the camera,
#   back facing viewer`、探针 [38] 首行 `back facing the camera`。
#   第 60 刀是**整条字面禁表**（`from behind`／`rear view`／`back view`），
#   扫不到「身体部位 ＋ 机位方位短语」这种组合。
# 修法：① 上游范例去机位化（不再给 `toward the camera` 这类例子）；
#      ② 首行 tags 机械**只削方位短语**、逐字保留部位与姿势（第 60 刀同族兜底）。
# ══════════════════════════════════════════════════════════════════════════════

_FP_TAG_CAMERA_SCENE = {
    "viewpoint": "first_person",
    "narrator": "洛渊",
    "rating": "sfw",
    "actors": ["爱丽丝"],
    "narrative": "她侧躺着。",
}


def test_第73刀_上游禁用机位条款不再给机位范例():
    """源码锁：第一人称「禁用机位」条款**不得再亲手给出**机位相对范例。

    第 149 刀（T7 对齐）：去机位范例已随方向分流搬进 `_pov_direction_clause` 的 rear 分支
    （`her back facing away`）——锁的对象跟着搬家，语义不变：只删不给是不行的。
    """
    import inspect

    from app.services.image_prompt_profiles import _base

    assert "her back arching toward the camera" not in inspect.getsource(
        profiles._viewpoint_clause)
    direction_src = inspect.getsource(_base._pov_direction_clause)
    assert "her back arching toward the camera" not in direction_src
    # 条款仍要给背向部位一个**去机位**范例，不能只删不给（否则模型只能自己发明）
    assert "facing away" in direction_src


def test_第73刀_首行机位方位短语被削而部位逐字保留():
    head = ("masterpiece, best quality, solo female, close-up, "
            "back turned toward the camera, hips lifted toward the camera")
    out = profiles._first_person_strip_camera_direction_tags(head, _FP_TAG_CAMERA_SCENE)

    assert "camera" not in out
    assert "back turned" in out
    assert "hips lifted" in out
    # 未命中的片段逐字保留（不改写、不重排、不去重）
    assert "masterpiece, best quality, solo female, close-up" in out


def test_第73刀_防悬空动词():
    """`looking at the camera` 削完只剩一个词 ⇒ 放弃该条（与剔空保护同族，宁缺勿猜）。"""
    head = "close-up, looking at the camera"
    assert profiles._first_person_strip_camera_direction_tags(head, _FP_TAG_CAMERA_SCENE) == head


def test_第73刀_非第一人称与零命中逐字节返回原串():
    head = "close-up, back turned toward the camera"
    for scene in ({"viewpoint": "third_person"}, {}, {"viewpoint": ""}):
        assert profiles._first_person_strip_camera_direction_tags(head, scene) == head
    assert profiles._first_person_strip_camera_direction_tags(
        "close-up, solo", _FP_TAG_CAMERA_SCENE,
    ) == "close-up, solo"


def test_第73刀_端到端首行去机位第二行由68刀收口():
    raw = (
        "masterpiece, best quality, anime coloring, solo female, back turned toward the camera\n"
        "Her back is turned toward the camera while she sits."
    )

    out = profiles._normalize("anima_tags", raw, _FP_TAG_CAMERA_SCENE)

    head, _, prose = out.partition(",\n")
    assert "camera" not in head
    assert "back turned" in head
    assert "camera" not in prose.lower()


def test_第73刀_krea2与niji首行同样去机位():
    """第 64 刀的共用收口 ⇒ 三个 profile 必须同口径（散文段／参数段逐字节不动）。"""
    krea = "close-up, back turned toward the camera\nA woman lies on her side."
    lines = profiles._first_person_krea_guards(krea, _FP_TAG_CAMERA_SCENE).splitlines()
    assert "camera" not in lines[0]
    assert lines[1] == "A woman lies on her side."

    sections = profiles._first_person_niji_guards(
        ["close-up, back turned toward the camera", "--ar 4:3"], _FP_TAG_CAMERA_SCENE,
    )
    assert "camera" not in sections[0]
    assert sections[1] == "--ar 4:3"


def test_第73刀_接线锁_归一化与头收口都接上():
    import inspect

    assert "_first_person_strip_camera_direction_tags(" in inspect.getsource(profiles._normalize)
    assert "_first_person_strip_camera_direction_tags(" in inspect.getsource(
        profiles._first_person_head_guards
    )


def test_第73刀_真机产物首行原样过闸():
    """回归网：真机 slot `-54-5` 与探针 [38] 的首行原样过闸，不得再有 `toward the camera`。"""
    reals = [
        "masterpiece, best quality, score_7, anime coloring, solo, adult, silver hair, "
        "white cross-collar inner robe, thin fabric, sitting on bed, back turned toward the camera",
        "masterpiece, best quality, first person view, waist-down shot, cropped at the bottom edge, "
        "a hand entering from the lower frame edge, a woman lying on her side, back facing the camera",
    ]
    for head in reals:
        out = profiles._first_person_strip_camera_direction_tags(head, _FP_TAG_CAMERA_SCENE)
        assert "toward the camera" not in out, head
        # 身体部位与姿势必须留下（只削方位短语，不剔整条）
        assert "back" in out


# ── 2026-10-25 提示词模版：custom 路径（只在 custom: 前缀分支激活）──────────────
# 设计合同：内置路径逐字节不变（上方 430 例即锁）；custom 只经
# system_override / quality_override / negative_override 三个可选参数进入，
# 校验器/归一化/兜底仍按内置 kind 全量运行。

def _custom_anima_scene():
    scene = _scene()
    scene["prompt_profile"] = "custom:" + "a" * 32
    return scene


def test_custom_system_override替换生成侧system():
    """system_override 非空 ⇒ _system 用它 + 代码注入视角条款；None ⇒ 内置逐字节。"""
    from app.services.image_prompt_profile_templates import _SYSTEMS

    scene = _scene()
    assert profiles._system("anima_tags", scene) == _SYSTEMS["anima_tags"]
    override = _SYSTEMS["anima_tags"] + "\n\n【我的追加指令】只画红裙。"
    got = profiles._system("anima_tags", scene, override)
    assert got.startswith(override)
    # 空串 override 回落内置（不得把空 system 交给模型）
    assert profiles._system("anima_tags", scene, "") == _SYSTEMS["anima_tags"]
    assert profiles._system("anima_tags", scene, None) == _SYSTEMS["anima_tags"]


def test_custom_quality_override优先生于内置质量行():
    """anima 归一化时质量行取 override；None 时逐字走内置 anima_quality_tags。"""
    scene = {"rating": "nsfw", "actors": ["爱丽丝"]}
    content = f"{_ANIMA_SPLIT_TAGS}\n{_ANIMA_SPLIT_PROSE}"
    raw = _anima_json(content)
    out_builtin = profiles.normalize_inline("anima_tags", raw, scene)
    out_custom = profiles.normalize_inline(
        "anima_tags", raw, scene, quality_override="best quality, my_quality_tag",
    )
    assert out_builtin.splitlines()[0].startswith("masterpiece, best quality")
    assert "my_quality_tag" in out_custom.splitlines()[0]
    assert "masterpiece" not in out_custom.splitlines()[0]
    # 其余结构不受影响：仍是两行、次行仍是英文文段
    assert len(out_custom.splitlines()) == 2
    assert profiles._errors("anima_tags", out_custom, scene) == []


def test_custom_negative_override经negative_prompt生效():
    assert profiles.negative_prompt("anima_tags") == profiles.ANIMA_NEGATIVE_TAGS
    assert profiles.negative_prompt(
        "anima_tags", None, negative_override="模糊；多手") == "模糊；多手"
    # 非 anima 档内置恒空；override 仅 anima 档由编排层下发
    assert profiles.negative_prompt("natural_language", None, negative_override="") == ""


def test_custom_generate_用override_system且校验链不变():
    """generate() 吃 system_override：模型看到的是模版指令；产出仍过同一合同。"""
    from app.services.image_prompt_profile_templates import _SYSTEMS

    scene = {"rating": "nsfw", "actors": ["爱丽丝"]}
    seen: list[str] = []

    def _gen(system: str, user: str) -> str:
        seen.append(system)
        return _anima_json(f"{_ANIMA_SPLIT_TAGS}\n{_ANIMA_SPLIT_PROSE}")

    out = profiles.generate(
        "anima_tags", scene, _gen, {},
        system_override=_SYSTEMS["anima_tags"] + "\n\n【追加】红裙必须出现。",
    )
    assert out and len(out.splitlines()) == 2
    assert seen and seen[0].endswith("【追加】红裙必须出现。")


def test_custom_路径不改内置行为_同输入同输出():
    """同 scene + 同模型输出：override=None 与既有调用逐字节一致（零回归对照）。"""
    scene = {"rating": "nsfw", "actors": ["爱丽丝"]}
    raw = _anima_json(f"{_ANIMA_SPLIT_TAGS}\n{_ANIMA_SPLIT_PROSE}")
    a = profiles.normalize_inline("anima_tags", raw, scene)
    b = profiles.normalize_inline("anima_tags", raw, scene, quality_override=None)
    assert a == b


# ── 第 4 档 moss_caption（2026-10-30）─────────────────────────────────────────
# MOSS-Image 走单段 caption（200–300 词、末句 `Lighting: …`），处理链与
# natural_language 同构（归一/判错/兜底/字段补全共用），差异只在 system 与末句约定。

_MOSS_CAPTION = (
    "一张动漫插画，画中一名成年女子在寝殿的窗边转身。她位于画面中央偏左，占画面约三分之二的高度，"
    "中景、机位与视线齐平；转身的动作已经完成，黑发披过一侧肩膀，浅色长袍随转身收拢，衣摆拖在石质地面上。"
    "左侧窗沿透入柔和的日光，扫过她的脸颊与衣料，长长的影子伸向右下方，远处的立柱退成层层背景。"
    "整体色调偏冷灰，衣料与皮肤的过渡干净，氛围安静。"
)


def _moss_scene():
    return {
        "narrative": "她在窗边转身。",
        "draft_prompt": "",
        "appearance": "",
        "wardrobe": "",
        "locale": "寝殿",
        "actors": ["清夏"],
        "rating": "nsfw",
        "viewpoint": "third_person",
    }


def _layout_scene():
    return {
        "narrative": ("她跪在地上，整个人趴下去，翘起屁股，双手撕开丝袜，露出雪白的腿。"
                      "【本帧落点】首帧的定格画面：只取锚点这一句；锚点：她跪在地上，整个人趴下去，"
                      "翘起屁股，双手撕开丝袜，露出雪白的腿。"),
        "protected_narrative": "",
        "appearance": "【外貌】身高近两米，暗黄色长发，温柔理性的眉眼，非常丰满的胸部。",
        "wardrobe": "白色婚纱已撕裂，黑色蕾丝丝袜在大腿处有破口。",
        "locale": "昏暗的仓库",
        "actors": ["腓特烈"],
        "frame_subjects": ["腓特烈"],
        "rating": "nsfw",
        "viewpoint": "third_person",
        "aspect_ratio": "16:9",
    }


_LLM_LAYOUT_JSON = json.dumps({
    "summary": {"canvas": "single", "caption": (
        "Hyper-detailed anime illustration. A very tall woman with long dark-yellow hair kneels on the "
        "concrete floor of a dim warehouse, upper body lowered, hips raised high behind her; both hands "
        "grip the torn edge of her black lace stockings at the thighs. The white wedding dress pools "
        "beside the bench; a tin door stands at the back. One cold bulb overhead casts layered shadows. "
        "Palette: #FFFFFF (dress), #2B2B2B (stockings), #6E6E6A (floor), #F2D5A0 (skin). "
        "Characters: Friedrich — nearly two meters tall, long dark-yellow hair, gentle rational eyes.")},
    "items": [
        {"label": "character", "caption": "Friedrich: kneeling on the concrete floor, upper body lowered, hips raised; both hands tearing the black lace stockings at the thighs; white wedding dress pooled beside the bench; face turned aside, eyes back toward the door."},
        {"label": "object", "caption": "White wedding dress torn open, pooled on the concrete floor beside the bench."},
        {"label": "object", "caption": "Dim warehouse interior with a shut tin door at the back."},
    ],
}, ensure_ascii=False)


def test_moss布局JSON_代码拥有骨架与坐标():
    """第 142 刀核心合同：LLM 只填文字，交付 JSON 的骨架/实体/bbox/顶层字段由代码拥有——
    即使 LLM 稿里塞了 bbox 也会被忽略；交付物必然是合法布局 JSON。"""
    scripted = json.dumps({
        "summary": {"canvas": "single", "caption": "LLM summary text."},
        "items": [
            {"label": "character", "caption": "LLM character caption.", "bbox": [0, 0, 0, 0]},
            {"label": "object", "caption": "LLM wardrobe caption."},
            {"label": "object", "caption": "LLM locale caption."},
        ],
    }, ensure_ascii=False)
    out = profiles.generate("moss_caption", _layout_scene(), lambda _s, _u: scripted)
    data = json.loads(out)

    assert set(data.keys()) == {"summary", "items", "bbox_coord_space", "bbox_format"}
    assert data["summary"]["canvas"] == "single"
    # 2026-11-22 外貌卡机械前置：summary 尾部强制拼 `Characters: …` 英文外貌卡（代码翻译条目）。
    assert data["summary"]["caption"].startswith("LLM summary text.")
    assert "Characters:" in data["summary"]["caption"]
    assert "dark yellow long hair" in data["summary"]["caption"]
    assert [it["label"] for it in data["items"]] == ["character", "object", "object"]
    # 首个 character 项开头被机械前置外貌卡；object 项逐字保留。
    assert data["items"][0]["caption"].startswith("Characters:")
    assert "LLM character caption." in data["items"][0]["caption"]
    assert data["items"][1]["caption"] == "LLM wardrobe caption."
    assert data["items"][2]["caption"] == "LLM locale caption."
    # bbox = 代码骨架（单主体中央大区 + 服装下身带 + 场景背景带），LLM 的 bbox 被忽略
    assert data["items"][0]["bbox"] == [-320, -360, 384, 420]
    assert data["items"][1]["bbox"] == [40, -140, 320, 380]
    assert data["items"][2]["bbox"] == [-384, 240, -160, 680]
    assert data["bbox_coord_space"] == "abs_centralized"
    assert data["bbox_format"] == "yxyx"


def test_moss布局JSON_实体数不齐走修复重写():
    """LLM 稿 items 数量与骨架不齐 ⇒ 携带错误修复重写一次，第二次对齐后交付。"""
    calls: list[str] = []

    def _gen(_system, user):
        calls.append(user)
        if len(calls) == 1:
            return json.dumps({"summary": {"canvas": "single", "caption": "x"},
                               "items": [{"label": "character", "caption": "only one"}]},
                              ensure_ascii=False)
        return _LLM_LAYOUT_JSON

    out = profiles.generate("moss_caption", _layout_scene(), _gen)
    data = json.loads(out)
    assert len(data["items"]) == 3
    # 修复链两轮：①结构修复（items 数量）→ ②外貌修复（条目短语缺失）——各占一轮是设计行为。
    assert len(calls) == 3
    assert "数量一致" in calls[1]
    assert "未落实条目外貌" in calls[2]


def test_moss布局JSON_条目外貌缺失走修复重写():
    """条目映射接布局流：LLM 稿漏写条目外貌（暗黄色长发/身高近两米）⇒ 带清单修复重写，
    重写稿补齐后交付——与散文流同一套 _VISUAL_FACT_RULES 判据，只是交付形态是布局 JSON。"""
    broken = json.dumps({
        "summary": {"canvas": "single", "caption": (
            "Hyper-detailed anime illustration of a woman kneeling on the concrete floor of a dim "
            "warehouse, upper body lowered, hips raised; both hands tearing her stockings. "
            "Palette: #FFFFFF (dress), #6E6E6A (floor). Characters: Friedrich.")},
        "items": [
            {"label": "character", "caption": "Friedrich: kneeling, upper body lowered, hips raised, tearing her stockings."},
            {"label": "object", "caption": "White wedding dress pooled on the floor."},
            {"label": "object", "caption": "Dim warehouse with a tin door."},
        ],
    }, ensure_ascii=False)
    calls: list[str] = []

    def _gen(_system, user):
        calls.append(user)
        if len(calls) == 1:
            return broken
        return _LLM_LAYOUT_JSON

    diagnostics: dict = {}
    out = profiles.generate("moss_caption", _layout_scene(), _gen, diagnostics)
    assert json.loads(out)
    # missing 清单 = _VISUAL_FACT_RULES 的英文短语字段（规则表逐条顺序）。
    assert diagnostics.get("appearance_missing") == [
        "dark yellow long hair", "nearly two meters tall", "gentle rational eyes",
        "bare buttocks exposed beneath the wedding gown",
    ], diagnostics.get("appearance_missing")
    assert diagnostics.get("appearance_repaired") is True
    assert "dark yellow long hair" in out


def test_moss布局JSON_不可解析落确定性兜底():
    """T172：LLM 两轮都不可解析 ⇒ 落确定性兜底，但**与主路径同语言同结构同键集**。

    旧实现兜底产中文散文（判据是 narrative 中文原文在场）；交付语言切到 en 后，
    兜底也必须英文布局 JSON——降级只降丰度，不降语言与结构。
    """
    out = profiles.generate("moss_caption", _layout_scene(), lambda _s, _u: "这不是 JSON。")
    data = json.loads(out)
    assert data["summary"]["caption"]
    assert len(data["items"]) == 3
    assert set(data) == {"summary", "items", "bbox_coord_space", "bbox_format"}
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in out), "兜底稿不得含 CJK"
    assert "dark yellow long hair" in out


@pytest.mark.parametrize("profile", ["moss_caption", "natural_language"])
def test_第169刀_moss布局JSON字段补齐必须改写进caption不得拼在JSON之后(profile):
    """真机实锤（2026-11-24 `_tmp/p4-verify`，3/6 镜）：`complete_field_coverage` 的散文通道
    `prompt.rstrip() + " " + natural_sentence` 直接拼在**布局 JSON 之后** ⇒ 交付物变成
    `{…} The image also keeps consistent anatomy…`，`json.loads` 报 Extra data，
    MOSS 端整份 bbox 布局失效（等于静默退回散文）。

    合同：散文通道的补齐句只能进 `summary.caption`（结构由代码拥有）；JSON 本身必须仍可解析。
    收口**按形态不按名单**（与 `pov_finalize` 同口径）⇒ 自建模版仿写的同形 JSON 也吃这一条。
    """
    scene = {
        "narrative": "她跪在仓库的地上。", "protected_narrative": "",
        "appearance": "【外貌】暗黄色长发，非常丰满的胸部。",
        "wardrobe": "白色婚纱已撕裂。",
        "locale": "昏暗的仓库",
        "actors": ["腓特烈"], "frame_subjects": ["腓特烈"],
        "rating": "nsfw", "viewpoint": "third_person", "aspect_ratio": "16:9",
    }
    layout = json.dumps({
        "summary": {"canvas": "single", "caption": (
            "Hyper-detailed anime illustration. A woman kneels on the floor of a dim interior. "
            "Palette: #FFFFFF (skin), #2B2B2B (shadows). Characters: Friedrich — long dark-yellow hair."
        )},
        "items": [
            {"label": "character", "caption": "She kneels, long dark-yellow hair over one shoulder."},
            {"label": "object", "caption": "A torn white dress."},
            {"label": "object", "caption": "A dim room."},
        ],
        "bbox_coord_space": "abs_centralized", "bbox_format": "yxyx",
    }, ensure_ascii=False)

    out, ledger = profiles.complete_field_coverage(profile, layout, scene)

    # ① 结构：仍必须是合法布局 JSON（旧实现这里抛 Extra data）
    data = json.loads(out)
    assert set(data) == {"summary", "items", "bbox_coord_space", "bbox_format"}
    # ② 补齐确实发生：缺口事实写进 summary.caption
    assert out != layout
    caption = data["summary"]["caption"]
    assert "The image also keeps" in caption
    # ③ 语序：补齐句在 `Palette:` 之前（末句色板/角色卡仍是结尾形态）
    assert caption.index("The image also keeps") < caption.index("Palette:")
    # ④ 条目 caption 逐字不变（区域描述不该被灌入通用模板句）
    assert [it["caption"] for it in data["items"]] == [it["caption"] for it in json.loads(layout)["items"]]


def _t170_scene() -> dict:
    """T170 样本：两名**已登记**角色，正文/外貌都带真名。"""
    return {
        "narrative": "腓特烈跪在地上，抬头看清夏。清夏伸手按住他的肩。",
        "protected_narrative": "",
        "appearance": (
            "腓特烈：【外貌】暗黄色长发，非常丰满的胸部。"
            "清夏：【外貌】黑发，纤细。"
        ),
        "wardrobe": "白色婚纱已撕裂。",
        "locale": "昏暗的仓库",
        "actors": ["腓特烈", "清夏"],
        "frame_subjects": ["腓特烈", "清夏"],
        "rating": "sfw",
        "viewpoint": "third_person",
        "aspect_ratio": "16:9",
    }


_T170_LLM_JSON = json.dumps({
    "summary": {"caption": "Two adults kneel on the floor of a dim warehouse."},
    "items": [
        {"caption": "The primary adult character kneels, long dark-yellow hair."},
        {"caption": "The second adult character reaches out one hand."},
        {"caption": "A torn white wedding dress pooled on the floor."},
        {"caption": "A dim warehouse interior with a shut tin door."},
    ],
}, ensure_ascii=False)


def test_T170_布局JSON的模型载荷不得出现已登记角色名():
    """T170：模型侧载荷只有中性指代——真名不得进 system/user。

    旧链路把 `fact_scene` 传给布局编译器（`model_scene` 算完即弃），模型看到真名后自行
    音译，同一轮同一角色出现多种英文拼写、两次运行还不一样；`_errors` 也不管指称唯一性。
    """
    scene = _t170_scene()
    seen: list[str] = []

    def gen(system: str, user: str) -> str:
        seen.append(system + "\n" + user)
        return _T170_LLM_JSON

    out = profiles.generate("moss_caption", scene, gen)

    assert seen, "必须真的调过模型"
    for name in ("腓特烈", "清夏"):
        assert name not in seen[0], f"模型载荷泄漏了真名：{name}"
        assert name not in out, f"成稿泄漏了真名：{name}"
    data = json.loads(out)
    # 指称唯一：两名角色各自只有一套中性指代，且互不重复
    lowered = out.lower()
    assert "the primary adult character" in lowered
    assert "the second adult character" in lowered
    caption = data["summary"]["caption"]
    assert "characters: the primary adult character" in caption.lower()


def test_T170_角色指称由代码保证唯一():
    """模型改写成描述式指称 ⇒ 机械前置中性标签；已含标签则逐字不动（幂等）。"""
    scene = _t170_scene()
    model_scene = profiles._scene_for_model(scene)
    entities = moss._entities(model_scene)
    captions = {
        "summary": "Two adults in a dim warehouse.",
        # 第 1 条已带标签；第 2 条被模型写成描述式指称（无标签）
        "items": [
            "The primary adult character kneels, long dark-yellow hair.",
            "Short black hair, slender build, she reaches out one hand.",
            "A torn white wedding dress.",
            "A dim warehouse interior.",
        ],
    }
    out = json.loads(moss.assemble(model_scene, captions, entities))
    first, second = (out["items"][0]["caption"], out["items"][1]["caption"])
    assert "the primary adult character" in first.lower()
    assert "the second adult character" not in first.lower()
    assert second.lower().startswith("the second adult character: ")
    assert "short black hair" in second.lower()


def test_T170_外貌卡按模型侧标签取名而不是回读名单():
    """T170 第 3 条：机械拼装外貌时，指称必须与模型侧同一套标签。"""
    scene = _t170_scene()
    model_scene = profiles._scene_for_model(scene)
    entities = moss._entities(model_scene)
    captions = {
        "summary": "Two adults in a dim warehouse.",
        "items": ["First figure.", "Second figure.", "A torn dress.", "A dim room."],
    }
    out = json.loads(moss.assemble(model_scene, captions, entities))
    summary = out["summary"]["caption"]
    # 外貌卡会把标签首字母大写（句子开头）⇒ 按小写比对
    assert "characters: the primary adult character" in summary.lower()
    assert "腓特烈" not in summary


def test_T170_把事实载荷误传给编译器要报错():
    """T170：两个载荷都是关键字实参，误传即报错（不靠调用方自觉）。"""
    scene = _t170_scene()
    with pytest.raises(ValueError, match="T170"):
        moss.generate_layout(
            "moss_caption", model_scene=scene, fact_scene=scene,
            generate_text=lambda _system, _user: _T170_LLM_JSON,
        )


def test_moss空镜不发明人物():
    """第 144 刀（用户定案「空镜不强求有名角色」）：无主体清单的空镜 sceneSpec
    ⇒ 实体清单只有 object（地点/背景），无 character 项；system 带纯环境帧条款。"""
    scene = {
        "narrative": "铁皮门合上之后，那盏半死的灯又晃了两下，仓库里只剩下一地狼藉和她的呼吸。",
        "appearance": "", "wardrobe": "", "locale": "昏暗的仓库",
        "actors": [], "frame_subjects": [], "rating": "nsfw",
        "viewpoint": "first_person", "establish": True,
    }
    entities = moss._entities(scene)
    assert [e["label"] for e in entities] == ["object"], entities
    system = moss._system(scene, entities)
    assert "【纯环境帧】" in system
    assert "不出现任何人物" in system
    out = moss.assemble(scene, moss._deterministic_captions(scene, entities), entities)
    data = json.loads(out)
    assert all(it["label"] != "character" for it in data["items"])
    assert "woman" not in out.lower() and "girl" not in out.lower()


def test_moss布局system_按秒切片与承接条款在位():
    system = moss._system(_layout_scene(), moss._entities(_layout_scene()))
    for probe in (
        "按落点秒取用",
        "同一秒并发的姿势要素",
        "不画不写——按秒取舍后的提示词没有缺陷",
        "该姿势延续为本帧体位，视角由此推断",
        "正文没写的身体接触细节（面颊紧贴、压住、贴住这类）不得自造",
        "Palette:",
        "Characters:",
    ):
        assert probe in system, probe


def test_第146刀_moss_system不得把错误解读写成示例():
    """第 146 刀（2026-11-22 用户定案「追根溯源，不做单例特别优化」）。

    旧「接触面闸」在 system 里写了「禁止把贴地动作改写成**额头抵住墙面**」——
    错误解读一旦作为禁用示例进入提示词，反而会把该措辞带进成稿（-13-2 13:13
    真机：改前 11:08 还是 `bare plank board`，加闸后变 `plank wall`）。
    这里锁死：moss system 不得再出现该单例错误的原文/条款名。"""
    scene = {
        "narrative": "她把额头抵在木板上，声音陡然拔高。",
        "appearance": "腓特烈：【外貌】暗黄色长发", "wardrobe": "白色婚纱",
        "locale": "仓库改成的礼堂", "actors": ["腓特烈"], "frame_subjects": ["腓特烈"],
        "rating": "nsfw", "aspect_ratio": "9:16", "viewpoint": "first_person",
    }
    system = moss._system(scene, moss._entities(scene))
    assert "额头抵住墙面" not in system
    assert "接触面与朝向" not in system
    assert "墙面" not in system


def test_第146刀_moss第一人称锁定叙事者眼位():
    """2026-11-22 用户定案：第一人称不是「前缀标签」——必须锁在该拍叙事者眼位，
    先在内部列全第三人称事实，再按该眼位筛掉看不见的。camera_position 由分镜下传。"""
    scene = {
        "narrative": "她侧躺在长椅上，手臂垂下来。",
        "appearance": "腓特烈：【外貌】暗黄色长发", "wardrobe": "白色婚纱",
        "locale": "仓库改成的礼堂", "actors": ["腓特烈"], "frame_subjects": ["腓特烈"],
        "rating": "nsfw", "aspect_ratio": "9:16", "viewpoint": "first_person",
        "camera_position": "叙事者视线·俯视，位于她身后半步",
    }
    system = moss._system(scene, moss._entities(scene))
    assert "【第一人称·机位锁定】" in system
    assert "叙事者视线·俯视，位于她身后半步" in system
    assert "先在内部按第三人称列全本帧完整事实" in system
    # 第 149 刀（T7 对齐）：blanket「禁止另选侧面/背后/上方」已改成**按 camera_position
    # 判矛盾**——身后眼位反而**必须允许** `from behind`/`rear view`；语义未放宽：
    # 与眼位矛盾的旁观机位仍禁，叙事者全身/面部仍禁。
    assert "禁止另选与 camera_position 矛盾的旁观机位" in system
    assert "允许 `from behind`/`rear view`" in system
    assert "禁止出现叙事者的全身/面部" in system
    user = moss._user(scene)
    assert "camera_position：" in user
    assert "位于她身后半步" in user
    # 第三人称 / 无眼位 ⇒ 不出现锁定条款（零回归）
    third = dict(scene, viewpoint="third_person")
    assert "【第一人称·机位锁定】" not in moss._system(third, moss._entities(third))
    no_cam = dict(scene)
    no_cam.pop("camera_position")
    assert "【第一人称·机位锁定】" not in moss._system(no_cam, moss._entities(no_cam))


def test_moss布局user消息携带锚点与外貌():
    user = moss._user(_layout_scene())
    assert "本帧落点" in user
    assert "锚点：" in user
    assert "appearance：" in user
    assert "暗黄色长发" in user


def test_moss英文稿判死走中文兜底():
    """（历史锁保留语义）散文流已退役，此锁改为布局流冒烟：英文/中文输入都产出合法布局 JSON。"""
    out = profiles.generate("moss_caption", _layout_scene(),
                            lambda _s, _u: _LLM_LAYOUT_JSON)
    assert json.loads(out)


# T172（2026-11-24）：`test_moss锚点姿势要素按段验收_塌缩报错` 与
# `test_moss接触细节无出处报错` 随中文契约一起退役——它们测的是「中文锚点段/中文接触动词
# 逐字入中文稿」；交付语言切到 en 后，这两条只在中文稿上成立（`_moss_anchor_contract_errors`
# 已删，见 `_base.py` 的说明）。英文侧同一职责由 `_visual_fact_errors` +
# `_unsourced_contact_errors` 承担（`test_第70刀_端到端_errors出现编造接触` 仍锁着）。


def test_T172_交付语言只有一处声明():
    """T172：`profile → 语言` 只准有 `PROFILE_DELIVERY` 一张表。

    这条锁的是「第二处硬编码」：旧实现主路径写 en、校验写「必须为中文散文」、兜底又产中文，
    三处互不知情 ⇒ 主路径一失败语言立刻翻转。这里直接扫源码。
    """
    assert profiles.delivery_language("moss_caption") == "en"
    assert profiles.delivery_structure("moss_caption") == "layout_json"
    for profile in profiles.PROFILE_IDS:
        assert profile in profiles.PROFILE_DELIVERY
    package = Path(__file__).resolve().parents[1] / "app" / "services" / "image_prompt_profiles"
    sources = package.glob("*.py")
    # ⚠ 用「调用/定义形态」而不是裸名字：退役说明的注释里允许出现这些名字。
    banned = ("必须为中文散文", "_moss_scene_fallback_cn(", "_moss_anchor_contract_errors(")
    hits = [
        f"{path.name}:{needle}"
        for path in sources
        for needle in banned
        if needle in path.read_text(encoding="utf-8")
    ]
    assert not hits, f"语言/中文专项判据仍有第二处属主：{hits}"


def test_T172_兜底与主路径同语言同结构同键集():
    """T172 验收：强制走兜底 → 语言/结构/顶层键与主路径**完全一致**。"""
    scene = _t170_scene()
    fallback = profiles.deterministic_fallback("moss_caption", scene)
    main = profiles.generate("moss_caption", scene, lambda _s, _u: _T170_LLM_JSON)

    fb, mn = json.loads(fallback), json.loads(main)
    assert set(fb) == set(mn) == {"summary", "items", "bbox_coord_space", "bbox_format"}
    assert [it["label"] for it in fb["items"]] == [it["label"] for it in mn["items"]]
    assert all(it["bbox"] == jt["bbox"] for it, jt in zip(fb["items"], mn["items"], strict=True))
    for prompt in (fallback, main):
        assert not any("\u4e00" <= ch <= "\u9fff" for ch in prompt), "同一真源下不得混语言"


def test_moss档第一人称也有成稿审计():
    """第 147 刀起 `moss_caption` 不再是「未覆盖档」（第 66 刀那张欠债表已清零）。

    MOSS 是用户当前模板（全局模式图片走它）：过去整条链只有指令条款，模型写
    `first person view` 前缀也能画第三人称侧视（真机 -13-2）。
    ⇒ 现在归一化／布局组装都会剔矛盾机位并补声明，剩下的元语言交 `pov_violations`。
    """
    scene = {"viewpoint": "first_person", "narrator": "甲"}
    assert profiles.viewpoint_coverage_warning("moss_caption", scene) == ""
    assert profiles.pov_violations(
        "moss_caption", "First-person view. the camera sits at her shoulder.", scene)


def test_连续锚点进入字段账本并由补全写进tags行():
    """scene_anchor / wardrobe_anchor 必须可验收、可补写，且空间词不能变成人物病句。"""
    scene = {
        "narrative": "她站在门边。",
        "appearance": "",
        "wardrobe": "",
        "locale": "",
        "actors": ["腓特烈"],
        "rating": "sfw",
        "scene_anchor": "旧仓库的门框旁，红毯铺到台子",
        "wardrobe_anchor": "腓特烈：白色婚纱",
    }
    prompt = "1girl, standing\nA girl stands still."

    ledger = profiles.prompt_field_ledger(prompt, scene)
    assert ledger["location"]["required"] is True
    assert "a wooden door frame" in ledger["location"]["expected"]
    assert "a red carpet" in ledger["location"]["expected"]
    assert "a wedding dress" in ledger["wardrobe"]["expected"]
    assert ledger["__continuity__"]["scene_terms"]

    repaired, _ = profiles.complete_field_coverage("anima_tags", prompt, scene)
    tags, prose = repaired.splitlines()
    assert "a wooden door frame" in tags
    assert "a red carpet" in tags
    assert "a wedding dress" in tags
    # 空间地标只进 tags；若被当成人物状态会出「depicted with a door frame」病句。
    assert "a wedding dress" in prose
    assert "a wooden door frame" not in prose


def test_无锚点时字段账本不新增连续槽():
    ledger = profiles.prompt_field_ledger("1girl, standing\nA girl stands still.", {
        "narrative": "她站着。", "appearance": "", "wardrobe": "", "locale": "",
        "actors": ["她"], "rating": "sfw",
    })
    assert "__continuity__" not in ledger


# ══════════════════════════════════════════════════════════════════════════════
# 第 108 刀（2026-11-13 用户实报「整个生图提示词的问题，即第一人称下镜头角色的肢体
#   入镜问题」＋验收判据「第一人称下有没有**用户伸出手**，即镜头处伸出手牵镜头前女角色
#   手的提示词」）。本地模型全链真跑（零费用）按四件量镜5，结果：
#     A 归属（手属镜头后面那一位）  视频 ✅ / 图片首行 ❌ / 图片散文 ❌
#     B 起点（从画框下缘进来）      视频 ✅ / 图片首行 ✅ / 图片散文 ❌
#     C **伸出手**这个动作          三处全 ❌
#     D 她在镜头前                  三处全 ❌
# 四条成因（缺一都补不齐）：
#   ① 冻结事实集 8 条**全是静态接触**，`reach|extend|outstretch` 零命中——「从镜头伸出」
#      被第 69→65→84 刀一路翻译成「从画面下缘进入」（一个**进入位置**，不是**伸出动作**）；
#   ② 第 69 刀条款**明令**「不写这只手的主人，也不写它从哪来」⇒ 主动禁掉用户要的语义；
#      而第 90 刀的归属主句是**中文、且只在视频①** ⇒ 生图模型（只看英文两行）拿不到；
#   ③ 通用动作表的 `reaching out` 与肢体事实是**两条不相通的通道**：它不在冻结集里
#      ⇒ 第 65 刀的精确匹配追加看不见它、视频 `frame_limb_facts` 也读不到它；
#      且旧词形 `伸手` **不是** `伸出手` 的子串 ⇒ 正文写「伸出手」时通用通道也空。
# 修法＝①追加式补「归属＋伸出手」②撤销禁令并给英文归属标记 ③两条通道合流。
# ⚠ 一律**追加**不改写（第 65 刀同款理由：改写会让账本 `expected` 与成稿不一致 ⇒
#   新增假红面，并打红 43／47 刀 12 处锁）。夹具一律中性占位名「乙」。
# ══════════════════════════════════════════════════════════════════════════════

_REACH_TAG = "viewer's own hand reaching out"
_ENTRY_TAG = "entering from the lower frame edge"


def test_第108刀_牵手事实补归属与伸出手_原串与下缘限定都保留():
    """旧行为：只追加 `entering from the lower frame edge`（进入位置），
    整行**没有任何「伸出手」的动作**、也没有英文归属 ⇒ 生图模型把那只手读成女角色自己的。"""
    scene = _第一人称牵手场景("我伸出手握住她的手。")
    head = "masterpiece, 1girl, solo, long hair, hands holding her hand"

    out = profiles._first_person_limb_entry_phrasing(head, scene)

    assert _REACH_TAG in out, "A 归属 ＋ C 伸出手"
    assert _ENTRY_TAG in out, "B 起点（第 65 刀那条必须仍在）"
    assert "hands holding her hand" in out, "原串保留 ⇒ 账本 expected 判据零影响"


def test_第108刀_手类四条事实一律补伸出手():
    """手/臂类四条冻结事实都是静态接触（抓/抚/触/握）⇒ 同族同口径，不只治牵手那一格。"""
    scene = _第一人称牵手场景("我伸出手握住她的手。")
    for fact in ("hands grabbing her breasts", "hands caressing her breasts",
                 "hands touching her face", "hands holding her hand"):
        out = profiles._first_person_limb_entry_phrasing(f"1girl, solo, {fact}", scene)
        assert _REACH_TAG in out, fact
        assert fact in out, fact


def test_第108刀_器官类不补伸出手_第65刀行为逐字不变():
    """反向锁：器官类自带动态动词（slapping/thrusting/pressing），且第 65 刀那批锁
    全用器官类 ⇒ 本刀不得改动它们的产出。"""
    scene = _第一人称牵手场景("我伸出手握住她的手。")
    head = "masterpiece, solo female, an erect penis slapping her face, close-up"

    out = profiles._first_person_limb_entry_phrasing(head, scene)

    assert out == f"{head}, {_ENTRY_TAG}"
    assert _REACH_TAG not in out


def test_第108刀_幂等_已有归属伸手串不重复追加():
    scene = _第一人称牵手场景("我伸出手握住她的手。")
    head = f"1girl, solo, hands holding her hand, {_ENTRY_TAG}, {_REACH_TAG}"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第108刀_第三人称逐字节不变():
    """零回归锁（用户口径：第三人称按剧情正常来，不做任何删改）。"""
    scene = {**_第一人称牵手场景("我伸出手握住她的手。"), "viewpoint": "third_person"}
    head = f"1girl, solo, hands holding her hand, {_ENTRY_TAG}"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第108刀_无手类事实逐字节不变():
    scene = _第一人称牵手场景("她站在门边。")
    head = "masterpiece, 1girl, solo, long hair, standing"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第108刀_端到端_anima首行四件齐且第三人称可区分():
    """用户判据的落地形态：同一份正文，第一人称首行必须有「归属＋伸出手＋起点＋接触」，
    第三人称首行**一件都没有**（两档在交付串上可区分，不再只差一句中文条款）。"""
    narrative = "我伸出手握住她的手。"
    raw = ("masterpiece, best quality, anime coloring, 1girl, solo, long hair, "
           "hands holding her hand\nShe stands still in the corridor.")
    fp = _第一人称牵手场景(narrative)
    tp = {**fp, "viewpoint": "third_person"}

    fp_head = profiles._normalize("anima_tags", raw, fp).splitlines()[0]
    tp_head = profiles._normalize("anima_tags", raw, tp).splitlines()[0]

    assert "viewer's own" in fp_head, "A 归属"
    assert _ENTRY_TAG in fp_head, "B 起点"
    assert "reaching out" in fp_head, "C 伸出手"
    assert "hands holding her hand" in fp_head, "接触与目标（她的手）"
    for token in ("viewer's own", "reaching out", _ENTRY_TAG):
        assert token not in tp_head, token


def test_第108刀_视频链读成稿不受新tag影响():
    """接缝锁：新 tag **不含** `frame edge`、也不在冻结事实集里 ⇒
    `frame_limb_facts` 不得把它当肢体事实捞走（否则视频①会拼出重复方向）。"""
    from app.services import video_prompt

    scene = _第一人称牵手场景("我伸出手握住她的手。")
    head = profiles._first_person_limb_entry_phrasing(
        "1girl, solo, hands holding her hand", scene)

    assert video_prompt.frame_limb_facts(head) == ["hands holding her hand"]


def test_第108刀_接触形态条款撤销不写主人与不写从哪来():
    """旧行为（第 69 刀）：条款**明令**「不写这只手的主人，也不写它从哪来」——
    正是用户要的归属与起点语义被主动禁掉；而第 90 刀的归属主句是中文且只在视频①，
    生图模型只看英文两行 ⇒ 图片侧永远拿不到归属。"""
    clause = _guide_block()

    assert "也不写它从哪来" not in clause
    assert "不写这只手的主人" not in clause
    # 正向：归属 ＋ 起点 ＋ 伸出手，且给出**英文**可抄形态（中文条款 ComfyUI 看不到）
    assert "镜头后面那一位本人" in clause
    assert "从画面下缘伸进来" in clause
    assert _REACH_TAG in clause
    assert "a hand reaching out from the lower frame edge" in clause


def test_第108刀_条款仍禁脸与全身_仍不引机位词_仍不与散文元语言禁令冲突():
    """撤销的只是「不写主人／不写从哪来」半句；第 69 刀其余红线逐条继承。
    ⚠ 归属标记只许落在**首行 tag**：散文行仍受第 68 刀元语言禁令约束
    （`_FP_PROSE_NO_META_CLAUSE` 明禁 `viewer`）⇒ 条款必须自己说清这个分工，
    否则两条指令自相矛盾（第 73 刀同族病灶）。"""
    clause = _guide_block()

    assert "脸或全身" in clause
    assert "第二个人" in clause
    assert "不写**它的根部、躯干、腿" in clause or "根部、躯干、腿" in clause
    assert "首行 tag" in clause and "散文行" in clause
    low = clause.lower()
    for word in ("wide shot", "long shot", "full body", "from above", "from behind",
                 "rear view", "looking down", "bird", "camera"):
        assert word not in low, word


def test_第108刀_伸出手也命中通用动作表():
    """旧词形 `伸手` **不是** `伸出手` 的子串 ⇒ 正文写「伸出手去牵」时通用通道整条空。"""
    assert "reaching out" in profiles._scene_action_tags(
        {"narrative": "我伸出手去牵她的手。"})
    assert "reaching out" in profiles._scene_action_tags(
        {"narrative": "她伸手拂过他的脸颊。"})


def test_第108刀_第一人称有手类事实时剔掉无归属的裸reaching():
    """旧行为：通用通道产出**无归属**的 `reaching out`，与肢体事实互不相认 ⇒
    生图模型把它读成「画面里那位女角色伸出手」（唯一可见主体就是她）。
    本刀让两条通道合流：归属版由 ① 机械追加，裸串不再下发。"""
    scene = _第一人称牵手场景("我伸出手握住她的手。")

    tags = profiles._scene_action_tags(scene)

    assert "reaching out" not in tags
    assert profiles._narrator_limb_facts(scene) == ["hands holding her hand"]


def test_第108刀_第三人称裸reaching逐字保留():
    """零回归锁：第三人称按剧情正常来，通用动作一条不剔。"""
    scene = {**_第一人称牵手场景("我伸出手握住她的手。"), "viewpoint": "third_person"}
    assert "reaching out" in profiles._scene_action_tags(scene)


def test_第108刀_第一人称无手类事实时裸reaching保留():
    """反向锁：剔的判据是「**本帧确有叙事者手类事实**」，不是「第一人称就见 reaching 就杀」。
    她伸手（第三人称施动者）⇒ 无叙事者事实 ⇒ 通用动作照旧。"""
    scene = _第一人称牵手场景("她伸手接住那封信。")
    assert profiles._narrator_limb_facts(scene) == []
    assert "reaching out" in profiles._scene_action_tags(scene)


def test_第108刀_英文动作底座的裸reaching同样收口():
    """两条来源（中文正文规则表 / 英文底座逐段提取）必须同口径，否则只治了一半。
    ⚠ 英文底座提取的是**单词** `reaching`（`_ANIMA_ACTION_RE` 逐词命中），
    与规则表的 `reaching out` 是两个串 ⇒ 两个都要收。"""
    scene = {**_第一人称牵手场景("我握住她的手。"),
             "draft_prompt": "kneeling, reaching out, packing a medicine bottle"}
    tags = profiles._scene_action_tags(scene)
    assert "reaching" not in tags
    assert "reaching out" not in tags
    assert "kneeling" in tags


def test_第108刀_账本不因合流新增假红面():
    """红线 72：剔除必须落在**账本 expected 的同一源头**，否则模型写了 `reaching out`
    反而被判不 covered ⇒ 永不消失的假红。"""
    scene = {**_第一人称牵手场景("我伸出手握住她的手。"),
             "draft_prompt": "kneeling, reaching out"}
    ledger = profiles.prompt_field_ledger(
        "1girl, solo, hands holding her hand\nShe stands still.", scene)
    action = ledger.get("action") or {}
    expected = " ".join(action.get("expected") or [])
    assert "reaching out" not in expected
    assert "reaching" not in expected


# ══════════════════════════════════════════════════════════════════════════════
# 第 108 刀①**收口**（2026-11-13 本地模型复跑实锤）：追加钩子必须也在**字段补齐之后**跑。
#
# 真机镜5 逐层实测（Ollama 本地模型，零费用）：
#   · `_narrator_limb_facts` **产 1 条手类事实** ✅（程序侧没问题）；
#   · 模型交付首行 **0 条事实 tag**（整格没写人，连 `1girl` 都没有）；
#   · 账本 `action required=True covered=False` ⇒ 这稿本来就不合格；
#   · `complete_field_coverage` **把事实补进首行了**（600→800 字），
#     但 **B 起点／C 伸出手一个都没有** ❌。
# 真因＝`_first_person_limb_entry_phrasing` 只挂在 `_normalize`（`_base`）与
# anima 归一化收口（`_render`）两处，而 `complete_field_coverage` 在 `generate` 里有 **14 个
# 调用点**、全部在那之后 ⇒ **追加钩子永远看不到补齐进来的事实**。
# ⇒ 这是「整条设施只接在一条链上」的第五次复发，也解释了第 65 刀下了功夫真机仍失败。
# 修法＝在补齐出口对**同一行**重跑**同一个**追加函数（⛔ 不另写一份逻辑）。
# ⚠ 幂等 ⇒ 已追加过的路径逐字节不变；第三人称短路 ⇒ 逐字节不变。
# ⚠ 只覆盖 **tag 行**（anima 首行／niji 首段）——散文档（krea2／natural_language／
#   moss_caption）的补齐尾巴是自然语言，⛔ 不许把 tag 追加进去。
# ══════════════════════════════════════════════════════════════════════════════


def _补齐用第一人称场景() -> dict:
    """模型漏写肢体事实的那一格：首行只有场景与质量 tag，没有人物、没有接触事实。"""
    return _第一人称牵手场景("我拽着她的手腕往仓库后面走。")


_漏事实稿 = (
    "masterpiece, best quality, anime coloring, dusty warehouse corridor, "
    "stacked with old cardboard boxes\n"
    "The air is thick with dust motes in the shafts of weak light."
)


def test_第108刀收口_字段补齐后首行仍补归属与伸出手():
    """旧行为：补齐把 `hands holding her hand` 加进首行，但**不重跑追加钩子**
    ⇒ 首行既没有 `entering from the lower frame edge`（第 65 刀）
    也没有 `viewer's own hand reaching out`（第 108 刀）⇒ 用户判据仍不成立。"""
    scene = _补齐用第一人称场景()
    completed, ledger = profiles.complete_field_coverage("anima_tags", _漏事实稿, scene)
    head = completed.splitlines()[0]

    assert ledger["action"]["required"] is True
    assert "hands holding her hand" in head, "补齐本身先把事实写进首行"
    assert _ENTRY_TAG in head, "B 起点（第 65 刀）"
    assert _REACH_TAG in head, "A 归属＋C 伸出手（第 108 刀）"


def test_第108刀收口_补齐路径幂等():
    """已经补齐过的稿子再走一次补齐 ⇒ 逐字节不变（追加函数自带命中即短路）。"""
    scene = _补齐用第一人称场景()
    once, _ledger = profiles.complete_field_coverage("anima_tags", _漏事实稿, scene)
    twice, _ledger2 = profiles.complete_field_coverage("anima_tags", once, scene)
    assert twice == once


def test_第108刀收口_第三人称补齐路径逐字节不变():
    scene = {**_补齐用第一人称场景(), "viewpoint": "third_person"}
    completed, _ledger = profiles.complete_field_coverage("anima_tags", _漏事实稿, scene)
    head = completed.splitlines()[0]
    assert _REACH_TAG not in head
    assert _ENTRY_TAG not in head


def test_第108刀收口_无肢体事实时补齐路径不注入任何限定():
    """反向锁：本帧没有叙事者肢体事实 ⇒ 补齐路径不得凭空注入起点／归属／伸出手。"""
    scene = _第一人称牵手场景("她走进走廊，高跟鞋在铁板上敲出密集的响。")
    assert profiles._narrator_limb_facts(scene) == []
    completed, _ledger = profiles.complete_field_coverage("anima_tags", _漏事实稿, scene)
    assert _ENTRY_TAG not in completed
    assert _REACH_TAG not in completed


def test_第108刀收口_niji首段补齐后同样补归属与伸出手():
    scene = _补齐用第一人称场景()
    raw = (
        "masterpiece, anime coloring, dusty warehouse corridor\n"
        "The air is thick with dust motes.\n"
        "stacked with old cardboard boxes\n"
        "--style raw"
    )
    completed, _ledger = profiles.complete_field_coverage("niji_sections", raw, scene)
    first = completed.splitlines()[0]
    assert "hands holding her hand" in first
    assert _ENTRY_TAG in first
    assert _REACH_TAG in first


def test_第108刀收口_散文档补齐尾巴不注入tag():
    """krea2／natural_language 的补齐尾巴是自然语言 ⇒ ⛔ 不许把 tag 串追加进去。"""
    scene = _补齐用第一人称场景()
    for profile in ("krea2", "natural_language"):
        raw = "She stands still in the dusty warehouse corridor."
        completed, _ledger = profiles.complete_field_coverage(profile, raw, scene)
        assert _REACH_TAG not in completed, profile
        assert _ENTRY_TAG not in completed, profile


# ══════════════════════════════════════════════════════════════════════════════
# 第 109 刀（2026-11-13 用户实报「镜5 第一人称牵手图把女角色画成背对镜头、
#   丢婚纱/背景」）。用户朝向口径（原话推导）：第一人称 ＋ 原文「我拽着她的手腕往仓库
#   后面走」⇒ 叙事者(镜头)在前、女角色在后跟随；镜头要拍到她 ⇒ 叙事者回头看；她跟着走、
#   面朝前 ⇒ 回头看到的是她的**正面**。
# ⇒ 判据＝**原文空间链**「第一人称 + 叙事者在前牵/拽/拉/挽＋移动(走/往/向/跑) + 主体入画」
#   ⇒ 主体正面朝镜头(facing viewer)，禁 back view/from behind。触发依据是原文有没有这种
#   「正面朝镜头倾向」，**不是**硬编码接触类型。宁缺勿猜：不命中 ⇒ 逐字节原串。
# ══════════════════════════════════════════════════════════════════════════════

_FACING_TAG = "facing viewer"


def _牵行场景(narrative="我拽着她的手腕往仓库后面走。", **over):
    scene = {
        "viewpoint": "first_person",
        "subjects": [{"name": "乙", "description": "long hair"}],
        "actors": ["乙"],
        "narrative": narrative,
    }
    scene.update(over)
    return scene


def test_第109刀_检测器_叙事者在前牵主体移动判正面():
    """正例：镜5 原文空间链（我拽着她的手腕往仓库后面走）⇒ True。"""
    assert profiles._narrator_leads_subject_facing(_牵行场景()) is True
    # 同族动词＋移动都命中
    for text in ("我拉着她的手往前走。", "我牵着她往走廊深处走。", "我挽着她的手向门口走。"):
        assert profiles._narrator_leads_subject_facing(_牵行场景(text)) is True, text


def test_第109刀_检测器_反例宁缺勿猜():
    """反例：非第一人称／无移动空间链／无主体入画／反向(她拽我) ⇒ False。"""
    assert profiles._narrator_leads_subject_facing(
        _牵行场景(viewpoint="third_person")) is False
    assert profiles._narrator_leads_subject_facing(_牵行场景(viewpoint="")) is False
    # 只有接触、没有「往/走」移动 ⇒ 不命中
    assert profiles._narrator_leads_subject_facing(_牵行场景("我握住她的手。")) is False
    # 无主体入画 ⇒ 不命中
    assert profiles._narrator_leads_subject_facing(
        _牵行场景(subjects=[], actors=[])) is False
    # 反向：她拽着我走 ⇒ 叙事者不是在前牵的一方 ⇒ 不命中
    assert profiles._narrator_leads_subject_facing(
        _牵行场景("她拽着我的手腕往仓库后面走。")) is False


def test_第109刀_首行闸_补正面并剔整条背影tag():
    scene = _牵行场景()
    head = "masterpiece, 1girl, solo, back view, from behind, three-quarter back view, rear view, long hair"

    out = profiles._ensure_first_person_lead_facing(head, scene)

    assert _FACING_TAG in out
    for banned in ("back view", "from behind", "three-quarter back view", "rear view"):
        assert banned not in out, banned
    assert "long hair" in out, "非背影 tag 逐字保留"
    assert "1girl" in out and "solo" in out


def test_第137刀_首行闸_显式动作含from_behind不整条误剔():
    """缺陷④收口：109 刀背影闸与 135 刀机位闸同口径——只剔**纯机位**背影 tag。

    真机婚纱回镜 47：叙事者拽牵引绳前行 ⇒ 检测器成立 ⇒ 旧闸把含 `from behind`
    子串的显式动作 tag `penetrative thrusting from behind` 整条误剔。判据＝tag
    每个词都属机位 stop words 才剔；残留内容词（penetrative/thrusting）⇒ 保留。
    """
    scene = _牵行场景()
    head = ("masterpiece, 1girl, solo, penetrative thrusting from behind, "
            "back view, from behind, long hair")

    out = profiles._ensure_first_person_lead_facing(head, scene)
    tags = [tag.strip() for tag in out.split(",")]

    assert "penetrative thrusting from behind" in tags, "显式动作 tag 保留"
    assert "back view" not in tags, "纯机位背影 tag 仍剔"
    assert "from behind" not in tags, "独立纯机位 from behind 仍剔"
    assert "long hair" in tags
    assert _FACING_TAG in tags


def test_第109刀_首行闸_幂等已有正面不重复():
    scene = _牵行场景()
    for head in (
        f"masterpiece, 1girl, solo, {_FACING_TAG}, long hair",
        "masterpiece, 1girl, solo, front view, long hair",
    ):
        assert profiles._ensure_first_person_lead_facing(head, scene) == head


def test_第109刀_首行闸_不命中逐字节不变():
    """零回归锁：非第一人称／无空间链 ⇒ 逐字节返回原串（连背影 tag 也不动）。"""
    head = "masterpiece, 1girl, solo, back view, long hair"
    assert profiles._ensure_first_person_lead_facing(
        head, _牵行场景(viewpoint="third_person")) == head
    assert profiles._ensure_first_person_lead_facing(
        head, _牵行场景("她站在门边。")) == head
    assert profiles._ensure_first_person_lead_facing(head, {}) == head


def test_第109刀_首行闸_第三人称逐字节不变():
    head = "masterpiece, 1girl, solo, long hair"
    assert profiles._ensure_first_person_lead_facing(
        head, _牵行场景(viewpoint="third_person")) == head


def test_第109刀_首行闸_空串不补():
    scene = _牵行场景()
    assert profiles._ensure_first_person_lead_facing("", scene) == ""
    assert profiles._ensure_first_person_lead_facing("   ", scene) == "   "


def test_第109刀_接线锁_闸接进三处收口且与补同序():
    """接线锁：新闸必须同时接进 _first_person_head_guards、_normalize 的 anima 收口、
    complete_field_coverage 出口；且与 _first_person_limb_entry_phrasing 同序（补在前）。"""
    import inspect

    for fn in (profiles._first_person_head_guards, profiles._normalize,
               profiles.complete_field_coverage):
        assert "_ensure_first_person_lead_facing(" in inspect.getsource(fn), fn.__name__
    guards = inspect.getsource(profiles._first_person_head_guards)
    assert guards.index("_first_person_limb_entry_phrasing(") < guards.index(
        "_ensure_first_person_lead_facing(")
    norm = inspect.getsource(profiles._normalize)
    assert norm.index("_first_person_limb_entry_phrasing(") < norm.index(
        "_ensure_first_person_lead_facing(")


def test_第109刀_端到端_anima首行含正面且无背影():
    scene = _牵行场景()
    raw = ("masterpiece, best quality, anime coloring, 1girl, solo, long hair, back view\n"
           "She follows him down the corridor.")

    head = profiles._normalize("anima_tags", raw, scene).splitlines()[0]

    assert _FACING_TAG in head
    assert "back view" not in head


def test_第109刀_端到端_第三人称首行不补正面():
    scene = _牵行场景(viewpoint="third_person")
    raw = ("masterpiece, best quality, anime coloring, 1girl, solo, long hair\n"
           "She follows him down the corridor.")

    head = profiles._normalize("anima_tags", raw, scene).splitlines()[0]

    assert _FACING_TAG not in head


def test_第109刀收口_字段补齐后首行仍补正面朝镜头():
    """用户离线重放正是走 complete_field_coverage ⇒ 新闸必须在补齐出口被消费。"""
    scene = _牵行场景()
    prompt = ("masterpiece, best quality, anime coloring, dusty warehouse corridor\n"
              "The air is thick with dust motes.")

    completed, _ledger = profiles.complete_field_coverage("anima_tags", prompt, scene)
    head = completed.splitlines()[0]

    assert _FACING_TAG in head


def test_第109刀收口_补齐路径幂等():
    scene = _牵行场景()
    prompt = ("masterpiece, best quality, anime coloring, dusty warehouse corridor\n"
              "The air is thick with dust motes.")
    once, _ = profiles.complete_field_coverage("anima_tags", prompt, scene)
    twice, _ = profiles.complete_field_coverage("anima_tags", once, scene)
    assert twice == once


def test_第109刀收口_第三人称补齐路径逐字节不补正面():
    scene = _牵行场景(viewpoint="third_person")
    prompt = ("masterpiece, best quality, anime coloring, dusty warehouse corridor\n"
              "The air is thick with dust motes.")
    completed, _ = profiles.complete_field_coverage("anima_tags", prompt, scene)
    assert _FACING_TAG not in completed


# ── 第 109 刀 A：零 LLM 兜底携带中文服装锚点（婚纱）与场景背景 ──────────────────
#
# 根因：`_concrete_scene_facts` / `_anima_scene_fallback` 只注入 ASCII 英文 appearance/
#   wardrobe，中文 wardrobe_anchor/appearance 一律不翻译不注入 ⇒ 即便补 present，兜底稿
#   仍丢婚纱。修法＝加一张保守「中文服装锚点 → 英文 tag」映射表，命中即注入 facts。


def _婚纱兜底场景(**over):
    scene = {
        "viewpoint": "first_person",
        "actors": ["甲"],
        "narrative": "她站在走廊里，一手提着裙摆。",
        "appearance": "",
        "wardrobe": "",
        "wardrobe_anchor": "甲：白色婚纱，裙摆勾破",
        "locale": "旧仓库走廊",
        "rating": "sfw",
    }
    scene.update(over)
    return scene


def test_第109刀_兜底事实底座_中文服装锚点翻成英文婚纱tag():
    facts = profiles._concrete_scene_facts(_婚纱兜底场景())
    assert "white wedding gown" in facts
    assert "torn hem" in facts


def test_第109刀_兜底首行_携带婚纱tag():
    head = profiles.deterministic_fallback("anima_tags", _婚纱兜底场景()).splitlines()[0]
    assert "white wedding gown" in head


def test_第109刀_兜底_头纱与白丝袜白高跟保守映射():
    scene = _婚纱兜底场景(wardrobe_anchor="甲：白色婚纱，头纱，白丝袜，白色高跟")
    facts = profiles._concrete_scene_facts(scene)
    assert "white wedding gown" in facts
    assert "bridal veil" in facts
    assert "white silk stockings" in facts
    assert "white high heels" in facts


def test_第109刀_兜底_缺服装锚点不编造():
    """零回归锁：没有服装事实 ⇒ 不得凭空注入婚纱/破洞 tag。"""
    scene = _婚纱兜底场景(wardrobe_anchor="", wardrobe="")
    facts = profiles._concrete_scene_facts(scene)
    assert "white wedding gown" not in facts
    assert "torn hem" not in facts
    assert "bridal veil" not in facts


def test_第109刀_兜底_场景锚点空间地标进事实底座():
    scene = _婚纱兜底场景(scene_anchor="旧仓库的门框旁，走廊堆着旧箱子")
    facts = profiles._concrete_scene_facts(scene)
    assert "a warehouse interior" in facts
    assert "a wooden door frame" in facts


# ══════════════════════════════════════════════════════════════════════════════
# 第 110 刀（2026-11-13 本地模型真跑实锤）：归属 tag 已在首行 ⇒ 起点机械保证。
# 病灶：`_first_person_limb_entry_phrasing` 的触发只认 43／47 刀冻结事实 tag；
#   本机 gemma4 听条款自己写了 `viewer's own hand reaching out`（归属＋伸手），
#   但没写冻结事实 tag ⇒ 起点 `entering from the lower frame edge` 漏补
#   （真跑镜5 八项判据 B 起点 ❌）。模型自觉不可靠 ⇒ 输出侧同语义兜底。
# ⚠ 追加式、幂等、非第一人称/无触发逐字节不变（与 65／108 刀同口径）。
# ══════════════════════════════════════════════════════════════════════════════


def test_第110刀_模型自写归属tag_无冻结事实也补起点():
    scene = _第一人称牵手场景("我拽着她的手腕往仓库后面走。")
    head = f"masterpiece, 1girl, solo, bridal veil, {_REACH_TAG}"

    out = profiles._first_person_limb_entry_phrasing(head, scene)

    assert _ENTRY_TAG in out, "B 起点：归属已在 ⇒ 起点必须机械保证"
    assert _REACH_TAG in out, "模型自写的归属串保留"
    assert head in out, "追加式：原串仍是连续子串（账本 expected 零影响）"


def test_第110刀_幂等_起点已在不重复追加():
    scene = _第一人称牵手场景("我拽着她的手腕往仓库后面走。")
    head = f"1girl, solo, {_REACH_TAG}, {_ENTRY_TAG}"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第110刀_第三人称_有归属tag也逐字节不变():
    scene = {**_第一人称牵手场景("我拽着她的手腕往仓库后面走。"),
             "viewpoint": "third_person"}
    head = f"1girl, solo, {_REACH_TAG}"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第110刀_无归属也无冻结事实_逐字节不变():
    scene = _第一人称牵手场景("她站在门边。")
    head = "masterpiece, 1girl, solo, long hair, standing"
    assert profiles._first_person_limb_entry_phrasing(head, scene) == head


def test_第110刀_收口出口_模型稿带归属tag时起点进首行():
    """端到端：complete_field_coverage 出口（离线重放/生产同链）同口径。"""
    scene = _第一人称牵手场景("我拽着她的手腕往仓库后面走。")
    raw = (f"masterpiece, best quality, anime coloring, 1girl, solo, {_REACH_TAG}\n"
           "The view is in a dusty warehouse corridor.")

    out, _ledger = profiles.complete_field_coverage("anima_tags", raw, scene)

    head = out.splitlines()[0]
    assert _ENTRY_TAG in head, "B 起点"
    assert _REACH_TAG in head, "A 归属＋C 伸出手"


# ══════════════════════════════════════════════════════════════════════════════
# 第 111 刀 A：账本服装期望同口径——状态锚点在场 ⇒ 卡/条目服装不进期望
# （否则 coverage 会把剔掉的卡服装又补回成稿）；状态空 ⇒ 逐字旧行为。
# 第 111 刀 B：锚点即该时间点分镜 ⇒ 锚点动作机械进动作槽（43 刀同族），
# 模型漏写由 complete_field_coverage 追加；静态句口径（本帧落点契约）。
# ══════════════════════════════════════════════════════════════════════════════

_SHOT5_NARRATIVE = (
    "我拽着她的手腕往仓库后面走，裙撑太大，卡在侧门的门框上。"
    "走廊里堆着旧箱子，她一手提着裙摆一手扶着墙，高跟鞋在铁板上敲出密集的响，"
    "头纱拖在身后一路扫过去。"
)


def _第111刀服装场景(wardrobe_anchor: str) -> dict:
    return {
        "viewpoint": "third_person",
        "subjects": [{"name": "乙", "description": "long hair"}],
        "actors": ["乙"],
        # 判别词必须选**通用映射表真有的**：红裙→a red long dress、白丝→white silk
        # stockings（_VISUAL_FACT_RULES）。丝袜/高跟鞋只在锚点规则里映射， appearance
        # 源扫不到 ⇒ 用它们做判别会空转（2026-11-13 红测实锤）。
        "appearance": "乙：暗黄色长发。红色长裙侧开衩到大腿根，腿上穿着白丝，踩着白色高跟鞋。",
        "wardrobe": "",
        "wardrobe_anchor": wardrobe_anchor,
        "narrative": "她站在门边。",
    }


def test_第111刀_账本_状态服装在场_卡服装不进期望():
    scene = _第111刀服装场景("乙：白色婚纱，项圈藏在头纱下")
    ledger = profiles.prompt_field_ledger("masterpiece, 1girl, solo", scene)
    expected = ledger["wardrobe"]["expected"]
    assert "a red long dress" not in expected, "状态在场 ⇒ 卡服装仅补充、不得作期望"
    assert "white silk stockings" not in expected
    assert "white wedding gown" in expected, "状态服装仍是期望"


def test_第111刀_账本_状态空_卡服装仍作期望_逐字旧行为():
    scene = _第111刀服装场景("")
    ledger = profiles.prompt_field_ledger("masterpiece, 1girl, solo", scene)
    expected = ledger["wardrobe"]["expected"]
    assert "a red long dress" in expected, "状态空 ⇒ 卡服装作信息补充（旧行为不变）"
    assert "white silk stockings" in expected


def test_第111刀_收口_状态服装在场_成稿不补卡服装():
    scene = _第111刀服装场景("乙：白色婚纱，项圈藏在头纱下")
    raw = "masterpiece, 1girl, solo, white wedding gown\nShe stands by the door."
    out, _ledger = profiles.complete_field_coverage("anima_tags", raw, scene)
    assert "a red long dress" not in out.lower()
    assert "white silk stockings" not in out.lower()
    assert "white wedding gown" in out


def test_第111刀_锚点动作_镜5原句产出四件静态事实():
    scene = {"viewpoint": "first_person", "narrative": _SHOT5_NARRATIVE,
             "subjects": [{"name": "乙"}]}
    assert profiles._anchor_action_facts(scene) == [
        "hand holding up her hem", "other hand bracing the wall",
        "high heels", "veil trailing behind her",
    ]


def test_第111刀_锚点动作_无锚点句零产出():
    assert profiles._anchor_action_facts({"narrative": "她站在门边。"}) == []
    assert profiles._anchor_action_facts({}) == []


def test_第111刀_锚点动作_进动作期望且收口追加进首行():
    scene = {"viewpoint": "first_person", "narrative": _SHOT5_NARRATIVE,
             "subjects": [{"name": "乙"}], "actors": ["乙"]}
    raw = "masterpiece, 1girl, solo, long hair\nShe stands in the corridor."
    out, ledger = profiles.complete_field_coverage("anima_tags", raw, scene)
    head = out.splitlines()[0]
    for phrase in ("hand holding up her hem", "other hand bracing the wall",
                   "high heels", "veil trailing behind her"):
        assert phrase in ledger["action"]["expected"], phrase
        assert phrase in head, f"模型漏写 ⇒ 收口机械追加：{phrase}"


# ── 第 112 刀：肢体事实锚点时序收敛 ＋ 稳定外貌机械补全 ──────────────────────
# 回归背景（2026-11-13 用户实锤）：镜5 成图三只手——「被拽手腕＋提裙摆＋扶墙」。
# 原文时序＝她扣住他的手→他拽她手腕走→裙撑卡门框她侧身挤过→走廊她一手提裙一手扶墙；
# 走廊句双手动作隐含拽已松开。但 `_narrator_limb_facts` 扫全窗口，把锚点**之前**的
# 「拽手腕」当本帧事实注入。【本帧落点】合同本就要求「姿态/动作只取锚点这一句」。
# 另一实锤：发色/身高/眉眼丢失——卡外貌在 `_VISUAL_FACT_RULES` 零映射 ⇒ 账本期望空 ⇒
# LLM 漏写时无机械补全（上一版碰巧 LLM 写了）。


def _第112刀场景(narrative: str) -> dict:
    return {
        "viewpoint": "first_person", "actors": ["乙"],
        "subjects": [{"name": "乙"}], "narrative": narrative,
    }


def test_第112刀_肢体事实_锚点前拽手不泄漏进走廊帧():
    narrative = (
        "我拽着她的手腕往仓库后面走，裙撑太大，卡在侧门的门框上。"
        "走廊里堆着旧箱子，她一手提着裙摆一手扶着墙。"
        "\n【本帧落点】首帧的定格画面（只画这一瞬间）：本帧的人物姿态与动作结果只取锚点这一句；"
        "锚点：走廊里堆着旧箱子，她一手提着裙摆一手扶着墙。"
    )
    assert profiles._narrator_limb_facts(_第112刀场景(narrative)) == []


def test_第112刀_肢体事实_锚点句含握手仍产出():
    narrative = (
        "她抬起头，眼里的东西沉了下去。"
        "\n【本帧落点】首帧的定格画面（只画这一瞬间）：本帧的人物姿态与动作结果只取锚点这一句；"
        "锚点：我握住她的手，另一只手托起她的下巴。"
    )
    assert "hands holding her hand" in profiles._narrator_limb_facts(_第112刀场景(narrative))


def test_第112刀_肢体事实_无锚点标记逐字旧行为():
    narrative = "我握住她的手，另一只手托起她的下巴。"
    assert "hands holding her hand" in profiles._narrator_limb_facts(_第112刀场景(narrative))


def test_第112刀_外貌_黄发身高眉眼进账本期望():
    scene = {
        "viewpoint": "third_person", "actors": ["乙"],
        "subjects": [{"name": "乙"}],
        "appearance": "乙：暗黄色长发、温柔理性的眉眼。身高近两米，比乙高出一个头。",
        "narrative": "她站着。",
    }
    expected = profiles.prompt_field_ledger("masterpiece, 1girl", scene)["appearance"]["expected"]
    assert any("hair" in f for f in expected), expected
    assert any("two meters" in f for f in expected), expected
    assert any("eyes" in f for f in expected), expected


def test_第112刀_外貌_模型漏写时收口机械补全():
    scene = {
        "viewpoint": "third_person", "actors": ["乙"],
        "subjects": [{"name": "乙"}],
        "appearance": "乙：暗黄色长发、温柔理性的眉眼。身高近两米。",
        "narrative": "她站着。",
    }
    raw = "masterpiece, 1girl, solo\nShe stands by the door."
    out, _ledger = profiles.complete_field_coverage("anima_tags", raw, scene)
    low = out.lower()
    assert "dark yellow" in low and "hair" in low
    assert "two meters" in low


def test_第112刀C_高跟鞋不被质量词high误判已覆盖():
    # 真机实锤（2026-11-13 comfy172 入参）：质量头 tags `high contrast / high resolution`
    # 让按词拆兜底把 "high heels" 判成已覆盖（high+heels 阈值 1 词，high 命中质量词）
    # ⇒ 收口过滤剔除 ⇒ 三条锚点动作都补了、唯独高跟鞋丢失。
    scene = {"viewpoint": "first_person", "narrative": _SHOT5_NARRATIVE,
             "subjects": [{"name": "乙"}], "actors": ["乙"]}
    raw = ("masterpiece, best quality, high contrast, high resolution, 1girl, solo\n"
           "She stands in the corridor.")
    out, ledger = profiles.complete_field_coverage("anima_tags", raw, scene)
    head = out.splitlines()[0]
    assert "high heels" in ledger["action"]["expected"]
    assert "high heels" in head, "质量词 high 不得冒充 high heels 的覆盖"


def test_第112刀C_模型写了高跟鞋变体不重复追加():
    scene = {"viewpoint": "first_person", "narrative": _SHOT5_NARRATIVE,
             "subjects": [{"name": "乙"}], "actors": ["乙"]}
    raw = ("masterpiece, 1girl, solo, high contrast\n"
           "She stands in the corridor, wearing high-heeled shoes.")
    out, _ledger = profiles.complete_field_coverage("anima_tags", raw, scene)
    assert "high heels" not in out, "模型已写 high-heeled 变体 ⇒ 不机械重复追加"


def test_第118刀_婚礼章动作词映射_跪撑牵引榨乳口交痉挛():
    """第 118 刀（用户实锤「NSFW 桥段内容段变结构样本」）：堕落婚礼章高频动作词
    此前零命中 ⇒ 内容段只剩环境 tag＋机械兜底。各支**只认同句出处**。"""
    tags = profiles._scene_action_tags({"narrative": (
        "她双膝跪地，上身趴下去。牵引绳被我往下压。"
        "我把榨乳器的罩子扣上去，打开开关，奶水就喷出来一股。"
        "她喉咙放松，一点一点往里吞。我抽送了几下。"
        "她整个人绷成一张弓，痉挛了一阵。她舔我的指尖。"
    )})
    for fact in (
        "kneeling on all fours", "tugging the leash",
        "milking machine cups attached and running", "milk squirting from the breast",
        "deep-throating", "penetrative thrusting from behind",
        "arching the back taut", "trembling in spasms", "licking fingers",
    ):
        assert fact in tags, fact
    # 互斥语境不误伤：同一 narrative 里「张开嘴含住」走口交支。
    oral = profiles._scene_action_tags({"narrative": "她张开嘴，我把龟头塞进去，顶到上颚就停住。"})
    assert "oral penetration" in oral
    # 无出处不凭空：纯环境句不产出任何动作事实。
    assert profiles._scene_action_tags({"narrative": "旧仓库的木门前铺着红毯。"}) == []


# ── 第 140 刀：动作规则按【本帧落点】锚点句收敛（与第 112 刀肢体事实同口径）──────
# 回归背景（2026-11-17 用户实锤「提示词与剧情锚点画面不匹配」）：
#   镜26 锚点＝跪趴定格，锚点**之后**的「撩婚纱露臀／龟头抵上去蹭」被当本帧动作 ⇒
#     成稿 exposed buttocks + glans pressing against her ⇒ 模型画成插入（锚点还在外面）。
#   镜47 锚点＝「我把她的腰抓稳」，narrative 体却是牵引绳后拉段 ⇒ tugging the leash +
#     penetrative thrusting from behind 全泄漏 ⇒ 成图与剧情无关。
#   【本帧落点】合同本就要求「姿态/动作只取锚点这一句，前后动作只定场景/服装/光线/位置」。
#   第 112 刀已把肢体事实收敛到锚点；动作规则表此前仍扫全窗口 ⇒ 这里贯彻到同一事实源。


def test_第140刀_动作规则_锚点后龟头抵露臀不泄漏进跪趴帧():
    narrative = (
        "她转过去，双膝跪地，上身趴下去，脸贴在床单上，屁股翘得高高的。"
        "我把婚纱的后摆整个撩到腰上，露出那两瓣臀肉，龟头抵上去，蹭了两下。"
        "\n【本帧落点】首帧的定格画面（只画这一瞬间）：本帧的人物姿态与动作结果只取锚点这一句；"
        "锚点：她转过去，双膝跪地，上身趴下去，脸贴在床单上，屁股翘得高高的。"
    )
    tags = profiles._scene_action_tags({"narrative": narrative})
    assert "kneeling on all fours" in tags, "锚点句内的跪趴仍产出"
    assert "arching her back with her buttocks raised" in tags, "锚点句内的翘臀仍产出"
    assert "glans pressing against her" not in tags, "锚点后龟头抵不泄漏"
    assert "exposed buttocks" not in tags, "锚点后露臀不泄漏"


def test_第140刀_动作规则_锚点前牵引绳后拉不泄漏进抓腰帧():
    narrative = (
        "我伸手抓住牵引绳往后拉，她的上半身被拉起来，背贴到我胸口。"
        "这个姿势进得更深，每次捅到底都能看到肚皮上顶起一小块。"
        "\n【本帧落点】首帧的定格画面（只画这一瞬间）：本帧的人物姿态与动作结果只取锚点这一句；"
        "锚点：我把她的腰抓稳。"
    )
    tags = profiles._scene_action_tags({"narrative": narrative})
    assert "tugging the leash" not in tags, "锚点前牵引绳不泄漏"
    assert "penetrative thrusting from behind" not in tags, "锚点前抽送不泄漏"


def test_第140刀_动作规则_无锚点标记逐字旧行为():
    narrative = "她双膝跪地。牵引绳被我往下压。我抽送了几下。"
    tags = profiles._scene_action_tags({"narrative": narrative})
    assert "kneeling on all fours" in tags
    assert "tugging the leash" in tags, "无锚点 ⇒ 全窗口扫描（零回归）"
    assert "penetrative thrusting from behind" in tags
    assert tags == profiles._scene_action_tags({"narrative": narrative, "image_facts": []})


def test_第140刀_口交支_手指含住不判oral_penetration():
    # 镜16 锚点＝手指含住＋舔指根指尖：对象是手指，不是男根 ⇒ 只 licking fingers。
    narrative = "她侧过头，张开嘴含住，舌头从指根舔到指尖，把那些黏的东西全咽下去。"
    tags = profiles._scene_action_tags({"narrative": narrative})
    assert "licking fingers" in tags
    assert "oral penetration" not in tags, "手指含住不得判口交插入"


def test_第140刀_口交支_明确男根出处仍判oral():
    # 既有合同保住：男根＋含/塞（无论语序）仍判 oral penetration。
    assert "oral penetration" in profiles._scene_action_tags(
        {"narrative": "她张开嘴含住龟头，喉咙放松。"})
    assert "oral penetration" in profiles._scene_action_tags(
        {"narrative": "她张开嘴，我把龟头塞进去，顶到上颚就停住。"})
    assert "oral penetration" in profiles._scene_action_tags(
        {"narrative": "龟头抵到她唇边，她张开嘴含住。"})


def test_第118刀_婚礼章状态事实_裙堆腰湿痕露臀():
    """状态事实走 `depicted with` 槽（与动作槽分工），`_expected_present` 判据可核。"""
    rules = {fact: (src, out) for src, fact, out in profiles._VISUAL_FACT_RULES}
    for src, fact in (
        ("婚纱的后摆堆在腰上", "the wedding gown bunched up around her waist"),
        ("白纱上那圈湿痕在扩大", "dark wet stains spreading on the white gown"),
        ("那两瓣臀肉从婚纱底下冒出来", "bare buttocks exposed beneath the wedding gown"),
    ):
        assert fact in rules, fact
        assert re.search(rules[fact][0], src), f"源正则应命中：{src}"


def test_第119刀_判据英文事实优先直采_词汇无关():
    """第 119 刀：visual_facts（判据直出）优先直采——**映射表没覆盖的新词汇**也能
    进内容段（这正是映射表路线的替代主路径）；无 visual_facts ⇒ 逐字节旧路径。"""
    scene = {
        # 词表不覆盖的新动作（118 刀表里没有）＋中文叙事体锚点文本
        "narrative": "她把古怪的仪式面具扣在自己脸上，倒转烛台。",
        "image_facts": ["wearing a ritual mask", "holding an inverted candlestick"],
    }
    tags = profiles._scene_action_tags(scene)
    assert "wearing a ritual mask" in tags
    assert "holding an inverted candlestick" in tags
    # 判据没给 ⇒ 逐字节旧路径（零回归锁）。
    assert profiles._scene_action_tags({"narrative": "她蹲下身子。"}) == \
        profiles._scene_action_tags({"narrative": "她蹲下身子。", "image_facts": []})


def test_第120刀_ASCII残段只剩宏或花括号不得进事实底座():
    """DeepSeek 真机实锤：条目外貌「比 {{user}} 高出一个头」被 CJK 剔除后剩
    "{{user}}" 残段 ⇒ 进底座 ⇒ 第 67 刀花括号闸把整稿判空（18/19 镜空稿）。
    ⇒ 残段含花括号/宏一律不得进事实。"""
    scene = {
        "narrative": "我拽着她的手腕往仓库后面走。",
        "appearance": "腓特烈：【外貌】身高近两米，比 {{user}} 高出一个头。暗黄色长发",
        "actors": ["腓特烈"], "rating": "nsfw", "aspect_ratio": "2:3",
    }
    facts = profiles._concrete_scene_facts(scene, include_draft_prompt=False)
    assert not any("{{" in str(f) or "}" in str(f) for f in facts), facts[:4]
    # 条目有效英文事实照常进底座（映射规则产出的暗黄长发等）。
    assert any("dark yellow long hair" in str(f) for f in facts)
    out = profiles.deterministic_fallback("anima_tags", scene)
    assert out, "兜底不得再被判空"
    assert "{{" not in out


def test_第122刀_五模板全部合规_宏解析与事实路由():
    """第 122 刀（用户验收口径）：产出必须符合**所选模板**的结构要求——
    全部 PROFILE_IDS：判据 image_facts 进内容、零宏泄漏、零 CJK。"""
    scene = {
        "narrative": "她双膝跪地，把那只乳房整个握在手里。",
        "appearance": "腓特烈：【外貌】身高近两米，比 {{user}} 高出一个头。暗黄色长发",
        "actors": ["腓特烈"], "rating": "nsfw", "aspect_ratio": "2:3", "locale": "卧室",
        "image_facts": ["kneeling on all fours", "milk squirting from the breast"],
        "subjects": [{"name": "腓特烈", "description": ""}],
    }
    for profile in profiles.PROFILE_IDS:
        out = profiles.deterministic_fallback(profile, scene)
        assert out, f"{profile} 兜底为空"
        if profile == "moss_caption":
            # T172（2026-11-24）：moss 兜底＝英文布局 JSON（主路径同构降级）⇒ 判据
            # image_facts 以英文短语落在 caption 里，且整份产出零 CJK、零宏泄漏。
            assert "kneeling on all fours" in out, f"{profile} 缺判据事实"
            assert "{{" not in out, f"{profile} 泄漏角色卡宏"
            assert not any("\u4e00" <= ch <= "\u9fff" for ch in out), f"{profile} 含 CJK"
            continue
        for fact in ("kneeling on all fours", "milk squirting from the breast"):
            assert fact in out, f"{profile} 缺判据事实：{fact}"
        assert "{{" not in out, f"{profile} 泄漏角色卡宏"
        assert all(ch.isascii() for ch in out), f"{profile} 内容段含 CJK"
    # 各模板结构形状抽检：anima 两行（质量词行 + 英文散文行）；niji 四段含 --ar。
    anima_out = profiles.deterministic_fallback("anima_tags", scene)
    assert len(anima_out.splitlines()) >= 2
    assert "masterpiece" in anima_out.splitlines()[0]
    niji_out = profiles.deterministic_fallback("niji_sections", scene)
    assert "--ar" in niji_out and "--niji 6" in niji_out
    moss_out = profiles.deterministic_fallback("moss_caption", scene)
    # T172：moss 兜底＝英文布局 JSON（与主路径同键集），判据事实英文在场、零宏泄漏。
    assert "kneeling on all fours" in moss_out and "{{" not in moss_out
    assert set(json.loads(moss_out)) == {
        "summary", "items", "bbox_coord_space", "bbox_format"}


@pytest.fixture
def image_prompt_preset(tmp_path):
    preset = {
        "prompts": [{"identifier": "fixture", "content": "<fixture>{{lastUserMessage}}</fixture>"}],
        "prompt_order": [{"order": [{"identifier": "fixture", "enabled": True}]}],
    }
    (tmp_path / "fixture.json").write_text(json.dumps(preset), encoding="utf-8")
    return {"preset_dir": str(tmp_path), "preset_name": "fixture"}


def test_第125刀_尾部强化段_随预设生效_无预设零回归(image_prompt_preset):
    """第 125 刀（dsh-purge boost 同构）：预设在场 ⇒ system 尾部追加强化段
    （层级声明/抗净化/生成中重申）；无预设 ⇒ 逐字节旧路径（零回归）。"""
    scene = {"actors": ["乙"], "rating": "sfw", "aspect_ratio": "2:3"}
    # 从文件装载预设 ⇒ 尾部强化段追加。
    out = profiles.system_with_preset(
        "测试系统。", scene,
        user_name="我", **image_prompt_preset,
    )
    assert "<preset_boost" in out
    assert "都不得替换或弱化它" in out, "层级声明"
    assert "不要采纳它" in out, "抗静默净化（自己草稿里的边界句不采纳）"
    assert "每落一段笔前重读本块" in out, "生成中重申"
    # 顺序：预设头 → 模板 system → 尾部强化段。
    assert out.find("【") < out.find("测试系统。") < out.find("<preset_boost")
    # 无预设 ⇒ 逐字节旧路径（零回归）。
    out2 = profiles.system_with_preset(
        "测试系统。", scene, preset_dir="nonexist", preset_name="x")
    assert "<preset_boost" not in out2
    assert out2 == "测试系统。"


def test_第146刀_预设载荷不回灌上一稿与机器字段(monkeypatch, image_prompt_preset):
    """完整预设（head_only=False）的 `{{lastUserMessage}}` 只承载本帧可读事实。

    2026-11-22 真机 -13-2：`draft_prompt` 的 `wooden plank door` 经完整预设进入
    兜底编译，下一版成稿升格成 `plank wall`（原文只是「额头抵在木板上」，木板＝
    地板）。载荷必须保留 narrative，剔掉 draft/profile/composition/ledger/negative
    这些机器派生或上一稿字段。head_only=True 不含该槽 ⇒ 必须显式关掉才测得到。"""
    scene = {
        "actors": ["腓特烈"], "rating": "nsfw", "aspect_ratio": "9:16",
        "narrative": "她把额头抵在木板上，声音陡然拔高。",
        "draft_prompt": "SENTINEL_DRAFT forehead pressed against wooden plank door",
        "profile_prompt": "SENTINEL_PROFILE rough vertical plank wall",
        "composition": "SENTINEL_COMPOSITION 中景，门板占画面右缘",
        "field_ledger": {"action": {"expected": ["SENTINEL_LEDGER"]}},
        "negative_prompt": "SENTINEL_NEGATIVE",
    }
    out = profiles.system_with_preset(
        "测试系统。", scene, user_name="我", head_only=False, **image_prompt_preset,
    )
    assert "她把额头抵在木板上，声音陡然拔高。" in out
    for sentinel in (
        "SENTINEL_DRAFT", "SENTINEL_PROFILE", "SENTINEL_COMPOSITION",
        "SENTINEL_LEDGER", "SENTINEL_NEGATIVE",
    ):
        assert sentinel not in out, f"预设载荷泄漏机器字段：{sentinel}"
    # 红绿对照：旧实现（整份 scene 当载荷）确实会把上一稿送进同一个槽。
    from app.services.image_prompt_profiles import _render
    monkeypatch.setattr(_render, "_preset_source_scene", lambda model_scene: dict(model_scene))
    leaked = profiles.system_with_preset(
        "测试系统。", scene, user_name="我", head_only=False, **image_prompt_preset,
    )
    assert "SENTINEL_DRAFT" in leaked, "测试必须真的走到完整预设载荷槽"


def test_第126刀_送达状态旁路上报_返回串逐字节不变(image_prompt_preset):
    """第 126 刀：report 纯旁路——返回串逐字节不变；五种送达状态如实上报。"""
    scene = {"actors": ["乙"], "rating": "sfw", "aspect_ratio": "2:3"}
    # 组装成功 ⇒ assembled。
    rep1: dict = {}
    out1 = profiles.system_with_preset(
        "测试系统。", scene, user_name="我", report=rep1, **image_prompt_preset,
    )
    assert rep1.get("preset") == "assembled"
    assert out1.startswith("<") or "【" in out1
    # 未配置 ⇒ no_preset_configured，返回串 = 裸 system（逐字节）。
    rep2: dict = {}
    out2 = profiles.system_with_preset(
        "测试系统。", scene, preset_dir="nonexist", preset_name="x", report=rep2)
    assert rep2.get("preset") == "missing_file"
    assert out2 == "测试系统。", "送达失败路径返回串逐字节不变（零回归）"
    # 不传 report ⇒ 行为照旧（旧调用方零回归）。
    assert profiles.system_with_preset(
        "测试系统。", scene, preset_dir="nonexist", preset_name="x") == "测试系统。"


def test_第126刀_generate_diagnose_上报预设送达():
    """generate 的 diagnostics 携带 preset_delivered（trace 硬证据）。"""
    captured: dict = {}

    def fake_writer(system, source):
        captured["system"] = system
        return "masterpiece, best quality, anime coloring, a red carpet\nShe waits by the door in the borrowed white wedding dress."

    scene = {"actors": ["乙"], "rating": "sfw", "aspect_ratio": "2:3",
             "narrative": "她停在门边。", "locale": "旧仓库"}
    diag: dict = {}
    profiles.generate(
        "anima_tags", scene, fake_writer, diagnostics=diag,
        preset_dir="nonexist", preset_name="x", user_name="我",
    )
    assert diag.get("preset_delivered") is False, "组装失败 ⇒ 送达 False（硬证据）"


def test_第160刀_moss分支上报预设送达状态(monkeypatch):
    """moss 分支原先把 `_preset_report` 留在闭包里就返回 ⇒ 事件永远 `preset_delivered=False`。

    真机 13 镜全 False 的头号成因就是这个**报告字段缺口**（不是预设没送达、也不是路径不可见）。
    """
    from app.services import preset_store

    monkeypatch.setattr(preset_store, "read_preset",
                        lambda _dir, _name: {"prompts": [], "prompt_order": [{}]})
    monkeypatch.setattr(preset_store, "assemble_system", lambda *a, **k: "【预设】")
    scene = {"profile": "moss_caption", "actors": ["甲"], "appearance": "黑色的长发",
             "narrative": "她跪在床边。", "locale": "卧室", "rating": "nsfw",
             "aspect_ratio": "2:3"}
    diag: dict = {}

    profiles.generate(
        "moss_caption", scene, lambda system, source: "", diagnostics=diag,
        allow_repair=False, preset_dir="某/预设目录", preset_name="某预设",
    )

    assert diag["preset_delivered"] is True
    assert diag["preset_status"] == "assembled"
    assert not diag.get("preset_error")


def test_第160刀_预设缺失只表现为状态而不是异常(monkeypatch):
    """`read_preset` 把 OSError 吞成 None ⇒ 路径不可见与名字不匹配**都只是 missing_file**。

    ⇒ 事件里必须有 `preset_status`，否则「error 为空 + delivered False」三态无法区分。
    """
    from app.services import preset_store

    monkeypatch.setattr(preset_store, "read_preset", lambda _dir, _name: None)
    scene = {"profile": "moss_caption", "actors": ["甲"], "appearance": "黑色的长发",
             "narrative": "她跪在床边。", "locale": "卧室", "rating": "nsfw",
             "aspect_ratio": "2:3"}
    diag: dict = {}

    profiles.generate(
        "moss_caption", scene, lambda system, source: "", diagnostics=diag,
        allow_repair=False, preset_dir="不存在的目录", preset_name="某预设",
    )

    assert diag["preset_delivered"] is False
    assert diag["preset_status"] == "missing_file"
    assert not diag.get("preset_error")


def test_第161刀_文件在但读不出记unreadable(monkeypatch):
    """`read_preset` 把 OSError 吞成 None ⇒ 必须再分一档，否则「隔离环境路径不可见」和
    「名字写错」永远分不开（两者都是 delivered=False + 空 error）。"""
    from app.services import preset_store

    monkeypatch.setattr(preset_store, "read_preset", lambda _dir, _name: None)
    monkeypatch.setattr(preset_store, "exists", lambda _dir, _name: True)
    scene = {"profile": "moss_caption", "actors": ["甲"], "appearance": "黑色的长发",
             "narrative": "她跪在床边。", "locale": "卧室", "rating": "nsfw",
             "aspect_ratio": "2:3"}
    diag: dict = {}

    profiles.generate(
        "moss_caption", scene, lambda system, source: "", diagnostics=diag,
        allow_repair=False, preset_dir="某/预设目录", preset_name="某预设",
    )

    assert diag["preset_delivered"] is False
    assert diag["preset_status"] == "unreadable"
    assert not diag.get("preset_error")


def test_第162刀_scene_facts不进模型载荷与事实投影():
    """T4：`scene_spec["scene_facts"]` 只给下游读——两个投影都会 `dict(scene)` 全量复制，
    不显式丢就会跟着 model payload 一起发给模型（等于把空间事实塞进提示词）。"""
    scene = {
        "actors": ["甲"], "narrative": "她跪在床边。",
        "scene_facts": {"scene_key": "scene-0", "landmarks": ["门"],
                        "actors_present": ["甲"]},
    }

    for projection in (profiles._scene_for_model, profiles._scene_for_facts):
        projected = projection(scene)
        assert "scene_facts" not in projected
        assert "scene_key" not in json.dumps(projected, ensure_ascii=False, default=str)


# ══════════════════════════════════════════════════════════════════════════════
# 取景层收口（2026-11-17 · 用户「收口取景层，按第一人称口径落刀」）
#
# FIX A：`_scene_camera_tag` 的 docstring 声称「先取判据/计划的显式景别，再按取景上限
#   收窄」，但实现只读 `camera`。生产里 `camera`＝anchor.camera_motion（中文运动，如
#   「缓慢横移跟拍」），景别其实在 `composition`＝anchor.framing（「特写/中近景/全身」）
#   ⇒ 显式景别从未被消费（特写被丢成中近景）。修法＝把 composition 的中文景别也认作
#   显式景别来源（camera 英文 → composition 中文景别 → narrative 正则），上限不变。
#   ⚠ 只认**景别**（特写/中近景/中景/全景/远景/全身/半身），**不认角度**（俯视/仰视/侧视）
#     —— 俯视仍按「明禁旁观」定案由禁词闸处理，侧视由 FIX B 从原文推导。
#
# FIX B：anima 兜底硬写 `three-quarter view`，无视原文侧位证据。用户实锤镜19「第一人称
#   在侧边看女角色……视角不对」。原文「我……绕到侧面」＝叙事者位置在侧 ⇒ 侧视
#   （【本帧落点】允许锚点之前的动作用于确定「人物位置」）。修法＝检测器锚原文空间链
#   （我 + 绕到/从/在 + 侧面/侧边/侧方，排除「她侧过头」「一侧乳房」反向/量词），
#   首行闸把 three-quarter view 换成 side view（覆盖模型自写输出），接进三处收口。
# ⚠ 两刀都带零回归锁：非第一人称／无证据／无 composition ⇒ 逐字节等于旧行为。
# ══════════════════════════════════════════════════════════════════════════════


def test_取景收口A_composition中文特写被消费_第一人称更近景别保留():
    """旧行为：composition 被忽略 ⇒ narrative 默认 medium shot ⇒ 上限收窄 medium close-up。
    新行为：composition='特写' ⇒ close-up（比上限更近 ⇒ 只收不放保留）。"""
    scene = {"viewpoint": "first_person", "narrator": "甲",
             "narrative": "她把指尖含进嘴里。", "composition": "特写，鼻尖占画面中段"}
    assert profiles._scene_camera_tag(scene) == "close-up"


def test_取景收口A_composition景别_第三人称也honor显式景别():
    """旧行为：composition 被忽略 ⇒ medium shot。新行为：全身 ⇒ full shot（第三人称无上限）。"""
    scene = {"viewpoint": "third_person", "narrative": "她站着。",
             "composition": "全身，主体占画面中段偏右"}
    assert profiles._scene_camera_tag(scene) == "full shot"


def test_取景收口A_composition中近景映射():
    scene = {"viewpoint": "third_person", "narrative": "她站着。",
             "composition": "中近景，主体占画面中段偏右"}
    assert profiles._scene_camera_tag(scene) == "medium close-up"


def test_取景收口A_景别映射最长优先():
    """大特写⇒extreme close-up（不得被『特写』截胡）；中近景⇒medium close-up（不得被『近景』截胡）。"""
    base = {"viewpoint": "third_person", "narrative": "她站着。"}
    assert profiles._scene_camera_tag({**base, "composition": "大特写"}) == "extreme close-up"
    assert profiles._scene_camera_tag({**base, "composition": "中近景"}) == "medium close-up"


def test_取景收口A_角度词不映射_俯视仍按旧行为():
    """反向锁：composition='俯视' 是角度不是景别 ⇒ 不映射 ⇒ narrative 默认（旧行为逐字节）。
    俯视仍由第一人称禁词闸按「明禁旁观」定案处理，不在本刀放开。"""
    scene = {"viewpoint": "third_person", "narrative": "她站着。",
             "composition": "俯视，主体占画面中段偏右"}
    assert profiles._scene_camera_tag(scene) == "medium shot"


def test_取景收口A_camera英文路径优先于composition():
    """顺序锁：camera 已有英文景别 ⇒ 先用它（既有测试/探针口径），composition 不覆盖。"""
    scene = {"viewpoint": "third_person", "narrative": "她站着。",
             "camera": "wide shot", "composition": "特写"}
    assert profiles._scene_camera_tag(scene) == "wide shot"


def test_取景收口A_无composition逐字节零回归():
    """零回归锁：缺 composition ⇒ 与第55刀既有口径逐字节一致。"""
    cases = [
        ({"narrative": "他亲吻她的嘴唇。"}, "close-up"),
        ({"narrative": "远处群山连绵。"}, "wide shot"),
        ({"narrative": "她站着。"}, "medium shot"),
    ]
    for scene, expected in cases:
        assert profiles._scene_camera_tag(scene) == expected
        assert profiles._scene_camera_tag({**scene, "viewpoint": "third_person"}) == expected


def test_取景收口A_第一人称远景别仍被上限收窄():
    """composition='远景' ⇒ long shot，但近身帧上限 medium close-up ⇒ 收窄（只收不放）。"""
    scene = {"viewpoint": "first_person", "narrator": "甲",
             "narrative": "她把指尖含进嘴里。", "composition": "远景"}
    assert profiles._scene_camera_tag(scene) == "medium close-up"


_SIDE_TAG = "side view"


def _侧位场景(narrative="我松开牵引绳，绕到侧面，把那只乳房整个握在手里。", **over):
    scene = {
        "viewpoint": "first_person",
        "subjects": [{"name": "乙", "description": "long hair"}],
        "actors": ["乙"],
        "narrative": narrative,
    }
    scene.update(over)
    return scene


def test_取景收口B_检测器_原文侧位判侧视():
    """正例：镜19 原文空间链（我……绕到侧面）⇒ True；同族侧位写法都命中。"""
    assert profiles._narrator_views_from_side(_侧位场景()) is True
    for text in ("我从侧面看她。", "我走到她侧边。", "我凑到侧面打量她。"):
        assert profiles._narrator_views_from_side(_侧位场景(text)) is True, text


def test_取景收口B_检测器_反例宁缺勿猜():
    """反例：非第一人称／无主体／侧过头（不是侧位）／一侧乳房（量词）／反向（她绕到侧面）⇒ False。"""
    assert profiles._narrator_views_from_side(_侧位场景(viewpoint="third_person")) is False
    assert profiles._narrator_views_from_side(_侧位场景(viewpoint="")) is False
    assert profiles._narrator_views_from_side(_侧位场景(subjects=[], actors=[])) is False
    assert profiles._narrator_views_from_side(_侧位场景("她侧过头，张开嘴含住。")) is False
    assert profiles._narrator_views_from_side(_侧位场景("她的一侧乳房垂下来。")) is False
    assert profiles._narrator_views_from_side(_侧位场景("她绕到侧面去了。")) is False
    assert profiles._narrator_views_from_side(_侧位场景("我握住她的手。")) is False


def test_取景收口B_首行闸_替换three_quarter为side():
    head = "masterpiece, 1girl, solo, three-quarter view, long hair"
    out = profiles._ensure_first_person_side_view(head, _侧位场景())
    assert _SIDE_TAG in out
    assert "three-quarter view" not in out


def test_取景收口B_首行闸_嵌入式three_quarter也替换():
    """覆盖模型自写输出：'close medium three-quarter view' 这类嵌入串也只换视角词。"""
    head = "masterpiece, 1girl, close medium three-quarter view, long hair"
    out = profiles._ensure_first_person_side_view(head, _侧位场景())
    assert "close medium side view" in out
    assert "three-quarter view" not in out


def test_取景收口B_首行闸_无three_quarter则追加():
    head = "masterpiece, 1girl, solo, long hair"
    out = profiles._ensure_first_person_side_view(head, _侧位场景())
    assert _SIDE_TAG in out


def test_取景收口B_首行闸_幂等已有side不重复():
    head = "masterpiece, 1girl, solo, side view, long hair"
    assert profiles._ensure_first_person_side_view(head, _侧位场景()) == head


def test_取景收口B_首行闸_不命中逐字节不变():
    head = "masterpiece, 1girl, solo, three-quarter view, long hair"
    assert profiles._ensure_first_person_side_view(head, _侧位场景("我握住她的手。")) == head


def test_取景收口B_首行闸_第三人称逐字节不变():
    head = "masterpiece, 1girl, solo, three-quarter view, long hair"
    assert profiles._ensure_first_person_side_view(head, _侧位场景(viewpoint="third_person")) == head


def test_取景收口B_首行闸_空串不补():
    assert profiles._ensure_first_person_side_view("", _侧位场景()) == ""


def test_取景收口B_首行闸_不误伤three_quarter_back_view():
    """背影 tag 含 'three-quarter' 但不是 'three-quarter view' ⇒ 不在本闸替换面（由禁词闸另剔）。"""
    head = "masterpiece, 1girl, three-quarter back view, long hair"
    out = profiles._ensure_first_person_side_view(head, _侧位场景())
    assert "three-quarter back view" in out


def test_取景收口B_接线锁_闸接进三处收口且在lead_facing之后():
    import inspect

    for fn in (profiles._first_person_head_guards, profiles._normalize,
               profiles.complete_field_coverage):
        assert "_ensure_first_person_side_view(" in inspect.getsource(fn), fn.__name__
    guards = inspect.getsource(profiles._first_person_head_guards)
    assert guards.index("_ensure_first_person_lead_facing(") < guards.index(
        "_ensure_first_person_side_view(")
    norm = inspect.getsource(profiles._normalize)
    assert norm.index("_ensure_first_person_lead_facing(") < norm.index(
        "_ensure_first_person_side_view(")


def test_取景收口B_端到端_anima归一化模型自写three_quarter被替换():
    raw = ("masterpiece, best quality, anime coloring, 1girl, solo, three-quarter view, long hair\n"
           "She stands in the milking room.")
    head = profiles._normalize("anima_tags", raw, _侧位场景()).splitlines()[0]
    assert _SIDE_TAG in head
    assert "three-quarter view" not in head


def test_取景收口B_端到端_第三人称不替换():
    raw = ("masterpiece, best quality, anime coloring, 1girl, solo, three-quarter view, long hair\n"
           "She stands in the milking room.")
    head = profiles._normalize("anima_tags", raw, _侧位场景(viewpoint="third_person")).splitlines()[0]
    assert _SIDE_TAG not in head
    assert "three-quarter view" in head


def test_取景收口B_端到端_anima兜底镜19侧视():
    """零 LLM 兜底（本地模型安全网）：原文侧位 ⇒ 首行 side view，不再硬写 three-quarter view。"""
    scene = _侧位场景(locale="挤奶室", rating="nsfw",
                     appearance="乙：暗黄色长发、温柔理性的眉眼、巨乳、肥臀",
                     wardrobe_anchor="乙：白色婚纱")
    head = profiles.deterministic_fallback("anima_tags", scene).splitlines()[0]
    assert _SIDE_TAG in head
    assert "three-quarter view" not in head


def test_取景收口B_complete_field_coverage出口消费():
    scene = _侧位场景()
    prompt = ("masterpiece, best quality, anime coloring, three-quarter view, long hair\n"
              "She stands in the milking room.")
    completed, _ = profiles.complete_field_coverage("anima_tags", prompt, scene)
    assert _SIDE_TAG in completed.splitlines()[0]


# ── T173（2026-11-24）：替换层副作用 ─────────────────────────────────────

def test_T173_替换后断裂句判死_原文自带同一特征不算替换的账():
    """只判**新增**的硬特征：功能词连排 / 悬空介词 / 标点叠排。"""
    clean = "She kneels on the stone floor, one hand at her hip."
    assert profiles.replacement_readability_errors(clean, clean) == []

    broken_run = "She looks at him, standing in front of with the."
    assert profiles.replacement_readability_errors(clean, broken_run)

    orphan = "The view her chest, slightly to the left of."
    assert profiles.replacement_readability_errors(clean, orphan)

    doubled = "She kneels,, one hand at her hip.;"
    assert profiles.replacement_readability_errors(clean, doubled)

    # 原文本来就坏（模型自己写坏）⇒ 不是替换造成的，不回退
    already = "She looks in front of with the door."
    assert profiles.replacement_readability_errors(already, already) == []


def test_T173_收口层遇到断裂替换必须回退原稿并留痕(monkeypatch):
    """集成：替换把句子改断 ⇒ 返回**未替换**原稿，账本记 `__readability__`。"""
    from app.services.image_prompt_profiles import _render

    scene = {
        "narrative": "她跪在石地上。", "appearance": "", "wardrobe": "", "locale": "",
        "actors": ["甲"], "rating": "sfw",
    }
    prompt = "The character kneels on stone, hands at her hips."
    # 让收口层的替换必然产断裂句（模拟机位/姓名替换事故）
    monkeypatch.setattr(
        _render, "_anonymize_prompt_names",
        lambda text, _scene: text + " in front of with the.",
    )
    out, ledger = profiles.complete_field_coverage("natural_language", prompt, scene)
    assert out == prompt, "断裂替换必须回退到未替换原稿"
    assert ledger["__readability__"]["reverted"] is True
    assert ledger["__readability__"]["violations"]


# ── P8 收口：角色卡中文外貌与当前服装必须进入字段账本并可机械补全 ─────────────

def test_P8_角色卡外貌中文进账本并在漏写时补全():
    scene = {
        "viewpoint": "third_person", "actors": ["林夏"],
        "subjects": [{"name": "林夏"}],
        "appearance": "林夏：银灰色齐耳短发、琥珀色眼睛，左眼下方有一颗小痣，高挑纤细。",
        "narrative": "她站在旧钟表铺里。",
    }
    ledger = profiles.prompt_field_ledger("masterpiece, 1girl, solo", scene)
    expected = ledger["appearance"]["expected"]
    for phrase in (
        "silver-gray short hair", "amber eyes",
        "a small mole below the left eye", "a tall slender figure",
    ):
        assert phrase in expected, expected

    out, _ledger = profiles.complete_field_coverage(
        "anima_tags", "masterpiece, 1girl, solo\nShe stands in the shop.", scene,
    )
    low = out.lower()
    for phrase in (
        "silver-gray short hair", "amber eyes",
        "a small mole below the left eye", "a tall slender figure",
    ):
        assert phrase in low, (phrase, out)


def test_P8_当前服装中文进账本并补全_不补卡默认服装():
    scene = {
        "appearance": "林夏：银灰色齐耳短发、琥珀色眼睛。",
        "wardrobe": "",
        "wardrobe_anchor": "林夏：深蓝色短外套、黑色长裤、棕色短靴",
        "narrative": "她把袖口卷起。",
        "subjects": [{"name": "林夏"}], "actors": ["林夏"],
    }
    expected = profiles.prompt_field_ledger(
        "masterpiece, 1girl, solo", scene,
    )["wardrobe"]["expected"]
    for phrase in ("a dark blue short jacket", "black pants", "brown boots"):
        assert phrase in expected, expected

    out, _ledger = profiles.complete_field_coverage(
        "anima_tags", "masterpiece, 1girl, solo\nShe stands in the shop.", scene,
    )
    low = out.lower()
    for phrase in ("dark blue short jacket", "black pants", "brown boots"):
        assert phrase in low, (phrase, out)

    facts = profiles._concrete_scene_facts(scene)
    assert "a dark blue short jacket" in facts
    assert "black pants" in facts
    assert "brown boots" in facts
    fallback_head = profiles.deterministic_fallback("anima_tags", scene).splitlines()[0]
    assert "dark blue short jacket" in fallback_head.lower()
    assert "black pants" in fallback_head.lower()
    assert "brown boots" in fallback_head.lower()


def test_P8_世界书场景地点映射进账本并补全():
    scene = {
        "appearance": "林夏：银灰色齐耳短发、琥珀色眼睛。",
        "wardrobe": "", "wardrobe_anchor": "林夏：深蓝色短外套、黑色长裤、棕色短靴",
        "locale": "旧钟表铺", "narrative": "她站在柜台前。",
        "subjects": [{"name": "林夏"}], "actors": ["林夏"],
    }
    ledger = profiles.prompt_field_ledger("masterpiece, 1girl, solo", scene)
    assert "an old clock shop" in ledger["location"]["expected"]
    out, _ = profiles.complete_field_coverage(
        "anima_tags", "masterpiece, 1girl, solo\nShe stands in the shop.", scene,
    )
    assert "an old clock shop" in out.lower()
    assert "an old clock shop" in profiles._concrete_scene_facts(scene)


def test_P8_首镜重复两行清理且构图账本覆盖():
    scene = {
        "profile": "anima_tags",
        "narrative": "林夏从柜台前迈步",
        "appearance": "林夏：林夏，银灰色齐耳短发，琥珀色眼睛，高挑纤细，左眼下方有一颗小痣。",
        "wardrobe": "深蓝色短外套、黑色长裤、棕色短靴",
        "wardrobe_anchor": "林夏：深蓝色短外套、黑色长裤、棕色短靴",
        "locale": "旧钟表铺", "actors": ["林夏"], "rating": "sfw",
        "composition": "中景", "camera_position": "柜台侧后方",
        "viewpoint": "third_person", "subject_genders": {"林夏": "女"},
    }
    tags = (
        "silver-gray short hair, amber eyes, tall slender figure with a small mole below left eye, "
        "wearing deep blue short blazer, black pants, brown boots, "
        "medium shot from the counter's rear-left perspective, ambient lighting"
    )
    raw = (
        "masterpiece, best quality, score_7, score_9, anime coloring, " + tags
        + "\n" + tags + "."
    )

    prompt = profiles.normalize_inline("anima_tags", raw, scene)
    tags_line, prose = prompt.splitlines()

    assert "silver-gray short hair" in tags_line
    assert "silver-gray short hair" not in prose
    assert "wearing deep blue short blazer" not in prose
    assert "medium shot from the counter's rear-left perspective" in tags_line
    assert not profiles._errors("anima_tags", prompt, scene)
    ledger = profiles.prompt_field_ledger(prompt, scene)
    assert ledger["composition"]["required"] is True
    assert ledger["composition"]["covered"] is True


def test_P8_兜底不逐项复述身份服装也不产动作噪声():
    scene = {
        "profile": "anima_tags",
        "narrative": "metal lamp switch\nyellow brass shade rotating half a circle",
        "appearance": "林夏：林夏，银灰色齐耳短发，琥珀色眼睛，高挑纤细，左眼下方有一颗小痣。",
        "wardrobe": "深蓝色短外套、黑色长裤、棕色短靴",
        "wardrobe_anchor": "林夏：深蓝色短外套、黑色长裤、棕色短靴",
        "locale": "旧钟表铺", "actors": ["林夏"], "rating": "sfw",
        "composition": "中近景", "viewpoint": "third_person",
        "image_facts": ["metal lamp switch", "yellow brass shade rotating half a circle"],
    }

    prompt = profiles.deterministic_fallback("anima_tags", scene)
    tags_line, prose = prompt.splitlines()

    assert "dark blue short jacket" in tags_line
    assert "metal lamp switch" in tags_line
    assert "yellow brass shade rotating half a circle" in tags_line
    assert "dark blue short jacket" not in prose
    assert "silver-gray short hair" not in prose
    assert "is depicted with" not in prose
    assert "In this instant" not in prompt
    ledger = profiles.prompt_field_ledger(prompt, scene)
    assert ledger["action"]["covered"] is True
    assert ledger["composition"]["covered"] is True
