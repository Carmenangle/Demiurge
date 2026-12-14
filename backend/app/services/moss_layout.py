"""MOSS-Image 官方完整布局提示词（2026-11-07）。

GBC 场景图只给「图里有什么、在哪」；官方 MOSS layout 还要三段文字：画风（style，
40–100 词、以 `Palette: …` 收尾）、整体描述（summary.caption，120–250 词七步法）、
每个实体的逐项描述（30–80 词），以及角色卡（跨格/跨次一致的稳定外貌）。官方交付格式
没有独立的 style/cast 字段 ⇒ 按参考实现 Penna `mossLayoutJson` 的折法：style 与
`Characters: …` 角色卡行接在 summary.caption 里，角色卡再前置到对应 character 项。

分工（2026-11-07 定案）：**物体/服装/配饰只认 WD14 标签，构图/光线/场景以图为准，
几何由 GBC 给，文字由视觉模型写**。模型只按实体名回描述，后端用 GBC 的
label/bbox 组装（模型不得增删实体、不得改坐标）；匹配不上的实体退回 GBC 原描述。
写出来的文字再过一道输出闸（手持物/画面内文字/泳装款型），违规先纠正重试一次。
输出在 JSON 半途被截断（没有闭合 `}`，真机实锤：纠正轮把上轮全文塞进输入、推理模型
思考 tokens 也计入预算，4096 顶满）时扩一档预算重跑一次；仍截断或纠正无效抛
MossLayoutFailed（路由 502），视觉模型未配置抛 MossLayoutUnavailable（503）。

2026-11-18 真机报障补三条（本机 Ollama num_ctx 只有 4096 时尤甚）：
①**截断必须判截断**——`finish_reason == "length"` 直接算截断；items 里前一项的 `}`
  会让旧的「全文有没有 `}`」判据误判成「JSON 写坏」，进而走进自纠分支把上轮全文塞回
  prompt（本地必撞 ctx ⇒ 空输出 ⇒ 报「模型可能不支持视觉」），复现见 `_tmp/probe_moss_*`。
②**残缺不算成功**——items 必须覆盖 GBC 的全部实体；模型自己停笔（`finish_reason=stop`
  只写 1/5 条）时 compose 会拿 GBC 旧描述补齐，看着成功、其实是降级稿被存成正式布局，
  之后详情页「已有布局」又不再重生成 ⇒ 效果永久变差。缺项按「没写完」干净重跑一档。
③**重试不许带上轮全文**——自纠/纠正两处回灌一律截到 `_ECHO_LIMIT`，否则越滚越撞 ctx。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

from app.services import gbc_tagger, llm as _llm, vlm_batch

# 姿态/朝向白名单（2026-11-07）：GBC 摘要由视觉模型写，姿势词会错（俯卧被写成
# sitting）；WD14 的 on_stomach/lying 是独立分类器结果，只把这组标签喂给布局模型。
# 词表属主在 gbc_tagger（同一份也用于过滤种子描述），这里只是复用。
POSE_TAGS = gbc_tagger.POSE_TAGS


def select_pose_tags(tags: object) -> list[str]:
    """任意标签序列 → 姿态/朝向子集（小写、下划线归一、保序去重）。"""
    out: list[str] = []
    if not isinstance(tags, (list, tuple)):
        return out
    for tag in tags:
        name = re.sub(r"[\s-]+", "_", str(tag).strip().lower())
        if name in POSE_TAGS and name not in out:
            out.append(name)
    return out


def pose_hint(tags: object) -> str:
    """姿态标签 → 可执行的姿态判定（明确到 caption 与 items 该写什么）。"""
    picked = set(select_pose_tags(tags))
    if picked & {"on_stomach", "prone"}:
        return "lying face-down / on her stomach（俯卧，胸腹贴地）"
    if picked & {"on_back", "supine"}:
        return "lying face-up / on her back（仰卧，背贴地）"
    if "on_side" in picked:
        return "lying on her side（侧卧）"
    if "lying" in picked:
        return "lying（卧姿，身体水平贴地）"
    if picked & {"sitting", "seiza", "wariza", "indian_style", "straddling"}:
        return "sitting（坐姿）"
    if picked & {"kneeling", "all_fours", "on_all_fours"}:
        return "kneeling or on all fours（跪姿/四肢着地）"
    if "standing" in picked:
        return "standing（站姿）"
    return ""


# 手部检测候选不等于观者归属：own_* 表示自身动作，只有 pov_hands* 明示镜头角色。
_POV_ORGAN_PREFIXES = ("penis",)


def _pov_organ_tags(tags: object) -> list[str]:
    out: list[str] = []
    for tag in tags if isinstance(tags, (list, tuple)) else []:
        name = re.sub(r"[\s-]+", "_", str(tag).strip().lower())
        if name.startswith(_POV_ORGAN_PREFIXES) and name not in out:
            out.append(name)
    return out


def pov_body_hint(tags: object) -> str:
    """区分自身手部动作与明确的第一人称身体标签，只提供文字归属提示。"""
    if not isinstance(tags, (list, tuple)):
        return ""
    hands = [name for name in (re.sub(r"[\s-]+", "_", str(t).strip().lower()) for t in tags)
             if gbc_tagger.pov_body_tag(name)]
    viewer_hands = [name for name in hands if name.startswith("pov_hands")]
    self_hands = [name for name in hands if name not in viewer_hands]
    organs = _pov_organ_tags(tags)
    lines: list[str] = []
    if self_hands:
        lines.append(
            "手部动作：标签 " + " / ".join(dict.fromkeys(self_hands))
            + " 中的 own 只表示同一人的自身动作，不表示观者；pov 机位也不代表所有手都属于观者。"
            "按图中手臂连接、袖口与整图观察确定归属，caption 和手部 item 保持一致。"
            "手连着画面人物的手臂或袖口时写该人物的手；确实从镜头侧入画才写观者的手，"
            "看不清归属时只描述可见动作，不猜人物。不要新增实体。")
    if viewer_hands:
        lines.append(
            "第一人称手部：标签 " + " / ".join(dict.fromkeys(viewer_hands))
            + " 说的是**观者本人**的手（镜头角色），不是画面里人物的手。"
            "caption 与手部 items 必须按观者归属写（`the viewer's own hands`），"
            "从画面下缘入画时写成 `entering from the lower frame edge`（与图片侧第 65 刀同一措辞）；"
            "入画位置以图为准，但不得写成画面人物的手、也不得写成放在她身上或她腿上。"
            "**手部 item 必须写这只手在做什么、握着/扶着/按着什么**；"
            "若框内或紧邻处有观者的器官（标签 penis*），必须在同一条 item 里点名并写清两者的关系"
            "（握持/贴靠/进入），不得只写一只孤立的手。")
    if organs:
        lines.append(
            "第一人称器官：标签 " + " / ".join(dict.fromkeys(organs))
            + " 属于观者，不是画面人物的身体。它在画面里出现时必须按标签直呼（`penis`），"
            "不得用 pink meat / flesh 之类替代说法；它没有独立实体，"
            "写进 caption 或在它所在的 item 里说明即可——**不要新增 item**。")
    return "\n".join(lines)


#: 行为/事件级标签（2026-11-18）：这些词**不可能成为实体**——SAM3 实测 `sex` / `sex from behind`
#: / `hetero` 全 0 框，`boy` / `man` / `male` 在第一人称构图里也 0 框（只入局部）。
#: 于是「交合状态」既没有实体、也没有关系句承载（relation 只在实体之间生成），
#: 0357 真机就只剩 girl / garter belt / maid headdress 三个实体，画面里最要紧的事一个字没写。
#: 唯一能承载它的层是 caption ⇒ 这里明令写出来。
_ACT_TAGS = frozenset({
    "sex", "hetero", "paizuri", "fellatio", "cunnilingus", "imminent_penetration",
    "cum_in_pussy", "cumdrip", "after_sex", "mating_press", "grinding",
})

#: 体位词 → 明确的英文写法（2026-11-18 用户点名：只有 `sex` 时连姿势都不能确认）。
#: 只在标签真的点明体位时使用；没有体位词就要求模型按图判断，**不得凭空指定**。
_ACT_POSITIONS = {
    "sex_from_behind": "rear entry — the man behind her, hips against her buttocks",
    "missionary": "missionary — she on her back, him above facing her",
    "cowgirl_position": "cowgirl — she on top facing him",
    "reverse_cowgirl_position": "reverse cowgirl — she on top facing away from him",
    "upright_straddle": "upright straddle — she sits on his lap facing him, both upright",
    "spooning": "spooning — both lying on their sides, him behind her",
    "standing_sex": "standing — both upright, bodies pressed together",
    "lotus_position": "lotus — she seated on his lap, legs around him, facing him",
    "suspended_congress": "suspended congress — he holds her up, her legs around his waist",
    "wheelbarrow": "wheelbarrow — he holds her legs, she balances on her hands",
    "69": "sixty-nine — oral, bodies opposed",
}


def _act_tags(tags: object) -> list[str]:
    """行为/体位类标签（体位词本身也算——`missionary` 单独出现同样说明有性行为）。"""
    out: list[str] = []
    for tag in tags if isinstance(tags, (list, tuple)) else []:
        name = re.sub(r"[\s-]+", "_", str(tag).strip().lower())
        if (name in _ACT_TAGS or name.startswith("sex_") or name in _ACT_POSITIONS) \
                and name not in out:
            out.append(name)
    return out


def act_tags(tags: object) -> list[str]:
    """行为/体位列标签（公开入口：`act_hint` 与 `layout_audit` 的「事件写漏」校验共用一份词表）。"""
    return _act_tags(tags)


def act_hint(tags: object) -> str:
    """行为级标签 → 「caption 必须写清交合状态」的说明（空 = 没有这类标签）。

    体位只在标签**点明**时断言（`_ACT_POSITIONS`）；只有 `sex` 这类笼统词时，
    明确要求按图判断而不是凭空指定某一式——否则故事先塞一个错体位。
    """
    acts = _act_tags(tags)
    if not acts:
        return ""
    known = [(name, _ACT_POSITIONS[name]) for name in acts if name in _ACT_POSITIONS]
    body = (
        "画面事件：标签 " + " / ".join(acts) + " 说明这是性行为场面（两人以上、有交合）。"
        "caption 必须写清两人的身体接触——谁在谁身后、胯部贴在哪、身体如何相接、动作的方向，"
        "不得只写服装、站姿或背影。")
    if known:
        body += "体位已由标签点明：" + "；".join(
            f"{name} = {phrase}" for name, phrase in known) + "。必须按这个体位写。"
    else:
        body += ("标签没有点明体位 ⇒ 体位以图为准，按画面写，**不得凭空指定某一种姿势**。")
    fluids = [name for name in acts if name.startswith("cum")] or [
        str(tag) for tag in (tags if isinstance(tags, (list, tuple)) else [])
        if str(tag).strip().lower().startswith(("cum", "semen", "precum"))]
    if fluids:
        body += ("标签 " + " / ".join(dict.fromkeys(fluids))
                 + " 说明画面上有体液：caption 必须写它的来源与落点"
                   "（从交合处喷出／沿大腿内侧流下／滴落），不得省略。")
    body += ("画框边缘若出现另一个人身体的一部分（下腹／胯／大腿／手），必须写成**他的**并说明方位"
             "（如 bottom-left），不得写成本人被裁掉的肢体——0357 实测模型就把男方的胯写成了"
             "「her left thigh cropped by the frame」。")
    body += ("🔴 POV 视角下画面边缘入镜的肢体（手／下腹／胯／大腿／阴茎）属于**镜头角色（观者）**："
             "caption 必须写他在做什么（握着／扶着／贴靠／进入／抽送），不能只写「某部位可见」；"
             "只写「另一个人的臀部可见」等于没写接触——0357 第二次真机就是这么漏掉后入/内射的。")
    body += ("对方在这类构图里常常没有实体（第一人称只入局部，SAM3 检不到整个人的框），"
             "但 caption 仍要点明他的存在与动作；**不要为他新增 item**（实体清单固定）。")
    body += ("若实体清单里出现部位项（`hand` / `arm` / `belly` / `thigh` …），它就是这类图里"
             "承载接触的宿主：必须写清这个部位在做什么、碰的是谁的身体，并写明归属（他的还是她的）"
             "——归属以画面为准，不得默认成她自己的部位。"
             "🔴 没有部位项时，动作与接触**仍然必须写进 caption**：不得因为没框就省略，"
             "更不得拿一个不相干的部位顶替（0357 实测：入镜的是男方下腹，不是手）。")
    return body


class ContactSite(TypedDict):
    """一条接触落点约束：写什么、怎么判「写了」、禁止的替代说法。"""

    tag: str
    write: str
    must: str
    forbid: tuple[str, ...]


#: 接触落点标签 → 必须写清的英文短语 / 落点已写的判定式 / 禁止的替代落点
#: （2026-11-19，0353 真机）。标签 `penis_on_face` + `closed_mouth`，生成的 caption 却写
#: "A pink, veiny penis is inserted into her mouth" —— 模型按最常见的口交写法补全，落点从
#: 脸换成了嘴。落点是**标签能表达的结构化事实**（Danbooru 把 `penis_on_face` 当独立标签），
#: 不需要视觉模型再判一次；这里把它变成「必须写 X、不得写 Y」，供 `digest` 提示与
#: `layout_audit` 对账共用（单一属主：词表只在这里）。
#: 🔴 一张图可以同时有多个落点标签 ⇒ 按标签逐个渲染，绝不只取第一条。
_CONTACT_SITES: dict[str, dict[str, object]] = {
    "penis_on_face": {
        "write": "resting against her face / cheek",
        "must": r"(?:\b(?:against|across|over|onto|on)\b"
                r"|\b(?:rest\w*|press\w*|rub\w*|slide\w*|slid\w*|touch\w*|stroke\w*)\b)"
                r"[^.;]{0,40}\b(?:face|cheek)s?\b",
        "forbid": ("into her mouth", "in her mouth", "inside her mouth",
                   "entering her mouth", "fellatio"),
    },
    "cum_on_face": {
        "write": "across her face",
        "must": r"(?:\b(?:across|over|on|onto)\b"
                r"|\b(?:spray\w*|streak\w*|smear\w*|drip\w*|dribbl\w*|land\w*|splash\w*)\b)"
                r"[^.;]{0,40}\b(?:face|cheek)s?\b",
        "forbid": ("on her chest", "on her breasts", "into her mouth", "in her mouth"),
    },
    "penis_on_breasts": {
        "write": "resting on her breasts",
        "must": r"(?:\b(?:against|across|over|onto|on|between)\b"
                r"|\b(?:rest\w*|press\w*|rub\w*|slide\w*|slid\w*|touch\w*|stroke\w*)\b)"
                r"[^.;]{0,40}\b(?:breasts?|chest)\b",
        "forbid": ("on her belly", "into her mouth", "in her mouth"),
    },
    "cum_on_breasts": {
        "write": "across her breasts",
        "must": r"(?:\b(?:across|over|on|onto)\b"
                r"|\b(?:spray\w*|streak\w*|smear\w*|drip\w*|dribbl\w*|land\w*|splash\w*)\b)"
                r"[^.;]{0,40}\b(?:breasts?|chest)\b",
        "forbid": ("on her face", "across her face", "into her mouth", "in her mouth"),
    },
    "cum_in_mouth": {
        "write": "inside her mouth",
        "must": r"\b(?:inside|into|in)\b[^.;]{0,24}\bmouth\b",
        "forbid": ("on her face", "across her face", "on her chest", "on her breasts"),
    },
}

#: 口交类标签：命中其中任何一个，才允许把接触写成「进入口中」。
_ORAL_TAGS = frozenset({
    "fellatio", "cum_in_mouth", "irrumatio", "deepthroat", "blowjob", "oral",
    "penis_in_mouth", "sucking_penis", "oral_sex",
})


def _norm_tags(tags: object) -> list[str]:
    out: list[str] = []
    for tag in tags if isinstance(tags, (list, tuple)) else []:
        name = re.sub(r"[\s-]+", "_", str(tag).strip().lower())
        if name and name not in out:
            out.append(name)
    return out


def contact_sites(tags: object) -> list[ContactSite]:
    """落点标签 → 约束清单（保序去重；多个落点全保留，空 = 没有落点标签）。"""
    out: list[ContactSite] = []
    for name in _norm_tags(tags):
        if name in _CONTACT_SITES:
            entry = _CONTACT_SITES[name]
            out.append(ContactSite(tag=name, write=str(entry["write"]),
                                   must=str(entry["must"]),
                                   forbid=tuple(str(word) for word in entry["forbid"])))
    return out


def contact_hint(tags: object) -> str:
    """落点标签 → 「接触必须按标签写在哪」的说明（空 = 没有落点标签）。

    0353 真机：标签 `penis_on_face` + `closed_mouth`，caption 写成「进入口中」。
    只给落点词表不够——必须明令「不得换成更常见的落点」，并点名禁止说法。
    """
    sites = contact_sites(tags)
    if not sites:
        return ""
    names = set(_norm_tags(tags))
    parts: list[str] = []
    for site in sites:
        forbid = " / ".join(f"`{word}`" for word in site["forbid"])
        parts.append(f"标签 {site['tag']}：接触点是「{site['write']}」，必须按这个写，"
                     f"**不得**写成 {forbid}")
    body = ("接触落在哪里由标签决定，caption 与相关 item 必须写清：" + "；".join(parts) + "。")
    if names & {"closed_mouth", "mouth_closed"}:
        body += "标签 closed_mouth 说明嘴是闭着的：不得写成进入口中、含住、口交或口内射精。"
    if not (names & _ORAL_TAGS):
        body += ("标签里没有任何口交类标签（fellatio / cum_in_mouth / irrumatio …）⇒ "
                 "不得自行补成口交；接触位置按上面的落点标签写。")
    return body


SYSTEM = (
    "你是 MOSS-Image 的官方布局提示词编译器。输入是一张已经画好的插画的 GBC 实体清单"
    "（实体名、类型、每项已有观察、关系句、整体描述）、WD14 标签以及这张图本身。"
    "几何（框与 label）由程序按实体名填，你只写文字。\n"
    "硬约束：\n"
    "①实体只能逐字使用输入给出的 name，不得改名、合并、拆分、增加或删除；"
    "items 必须覆盖全部实体，每个实体恰好一条。\n"
    "②所有值一律英文；只输出一个 JSON 对象，不要 Markdown 代码块、不要解释、不要前后缀；"
    "字符串内部的双引号必须写成 \\\" 转义，不得用裸引号打断 JSON 结构。\n"
    "③物体、服装、配饰、手持物的唯一真源是「WD14 标签」：标签里没有的物体一律不得写；"
    "标签与 GBC 观察冲突时以标签为准。构图（位置/占比/遮挡/裁切/贴边）、朝向、光线、"
    "场景与颜色才以图片为准——WD14 不产这些。\n"
    '输出契约（键固定）：{"style":"...","caption":"...","lighting":"...",'
    '"cast":[{"name":"...","card":"..."}],"items":[{"name":"...","caption":"..."}]}\n'
    "各字段写法：\n"
    "style：40–100 词，只写画风与画法——媒介、线条、上色方式、材质与质感、整体色调；"
    "最后一句必须是 `Palette: …`，写主色与配色关系。不写 masterpiece／8k 等质量词、"
    "不写画师名、相机型号、标签串、权重括号。\n"
    "caption：120–250 词英文单段，按七步顺序展开：（1）是什么：开头点明这是一张动漫插画；"
    "（2）构图与视角：主体在画面哪一侧、占画面多大比例、景别、机位高低与俯仰；"
    "（3）主体：逐个点名，写各自动作、可见身体部位、服装与当前状态——服装与配饰只写"
    "标签里有的，标签写 white_one-piece_swimsuit 就不得写成 bikini，标签里没有的手持物、"
    "额外饰品、标题文字一律不写；"
    "🔴（3）还必须在输入列出行为类标签（sex / sex_from_behind / hetero 等）时写两个人的"
    "体位与身体接触——对方即使没有实体、没有被单独立项，也要在 caption 里写出来"
    "（用标签给的 boy / man 称呼），不得只写单人的姿态、背影或服装；"
    "体位以标签点明的为准，标签没点明时按画面判断，不得凭空指定某一式——"
    "这一条是硬要求：漏写对方等于漏掉画面里最主要的事实；"
    "**接触落点同样只认标签**：输入里出现 penis_on_face / cum_on_face / cum_on_breasts / "
    "cum_in_mouth 等落点标签时，必须把接触写在该标签指定的位置，**不得换成更常见的落点**"
    "（标签说在脸上就不得写成进入口中）；标签没有口交类标签时不得写成口交；"
    "（4）场景与背景：在哪里、背景里有什么——WD14 不产场景词，这里按图片写；"
    "（5）光线：光从哪来、质感、强弱、色温；（6）色调、画风与情绪；"
    "（7）画面内文字：不得凭想象编标题；只有图中确实能看清的字才写进双引号，且需要标签里"
    "出现 text / english_text / speech_bubble / signature 等文字类标签——例外是图上确实印着"
    "的画师署名与引流块（fanbox / patreon / pixiv / @handle 等），可原样转写，WD14 常漏打它们。"
    "MOSS 看不到坐标与图层 ⇒ 前后遮挡、裁切、贴边必须写成句子，不许只靠词序暗示；"
    "不用标签串、质量词、权重。\n"
    "lighting：英文一句，写主光源方向、光质、照亮对象与阴影落向；按图里实际能看到的"
    "光线写，不新增图中不存在的灯具。\n"
    "cast：只给类型为 character 的实体，每项一张角色卡；card 40–70 词英文，只写稳定的"
    "外貌（发色发型、瞳色、肤色、体型、标志性服饰与配饰），服饰配饰同样只认标签；"
    "不写姿势、朝向、位置或动作。没有 character 时给空数组。\n"
    "items：每个实体一条，caption 30–80 词英文：外观、姿态、朝向、在画面中的位置与占比、"
    "被遮挡或被边缘裁切的部分；与 caption 里同一对象用同一个叫法。姿态必须与 caption 一致"
    "（以图和姿态标签为准），不得照抄 GBC 观察里的姿势词。"
    "**类型为 character 的实体必须同时有 cast 卡片和 items 条目（两份，不是二选一）**——"
    "真机实测漏写的几乎都是主体角色。\n"
    "写之前先看图，但按上面的真源分工取信息：GBC 的实体观察可能把物体认错（例如把角认成"
    "铜管乐器、把一体式泳衣认成比基尼）；它只用于确认「这个实体在画面里的位置与遮挡」，"
    "不用来重新识别它是什么。\n"
    "姿态与朝向：先看图和「姿态标签」，再看 GBC 的已有观察。身体与地面的接触（脚、膝、"
    "髋、胸、肩、手哪些承重或贴地）决定姿势；GBC 的观察可能把俯卧错记成坐姿，不得原样"
    "照抄。俯卧（胸腹贴地、躯干水平）写 lying face-down / on her stomach，不得写成 sitting。"
    "给了姿态标签时，它们是独立分类器的可靠结果，必须优先采用。"
)


class MossLayoutUnavailable(RuntimeError):
    """视觉模型未配置（路由 503）。"""


class MossLayoutFailed(RuntimeError):
    """模型没给出可用 JSON（路由 502）。

    `partial`：判废时已经拿到的**能解析**的那半份（仅供 write 做分段补齐，绝不直接交付）。
    截断（JSON 断在半途）时为空；「漏写实体」时非空——那半份是好的，扔了才会有浪费。
    """

    partial: dict | None = None


class MossLayoutTruncated(MossLayoutFailed):
    """模型输出在 JSON 中途被截断（有 `{` 没有 `}`）——write() 据此扩预算重跑。"""


class MossLayoutIncomplete(MossLayoutTruncated):
    """模型自己停笔：JSON 能解析，但 items 没覆盖 GBC 的全部实体（2026-11-18）。

    与「被截断」同类（都是没写完），走同一条**干净重跑一档预算**的路径；区别只在
    报错尾注：这不是预算不够，是模型漏写，所以不能拿 compose 的 GBC 兜底当成功——
    那会把降级稿存成正式布局，之后详情页「已有布局」不再重生成，效果永久变差。
    """


# 回灌上一轮输出时的上限（字符）：本机 Ollama num_ctx 只有 4096，全文回灌必然
# 把 prompt 顶爆 ⇒ 模型直接吐空内容（真机见 _tmp/probe_moss_chain.log 第二轮 out_chars=0）。
_ECHO_LIMIT = 1200


def _echo(text: str, limit: int = _ECHO_LIMIT) -> str:
    """上一轮输出 → 可回灌的片段（超长截断展示，别让重试的 prompt 比首轮更大）。"""
    body = _text(text)
    if len(body) <= limit:
        return body
    return body[:limit] + f"\n…（上一轮输出共 {len(body)} 字，超出部分已省略）"


def _expected_names(graph: dict) -> list[str]:
    """GBC 的实体名清单（覆盖率闸的基准：模型不得漏写任何一个）。"""
    return [entry["name"] for entry in skeleton(graph)]


# 云端推理模型会先烧思考 tokens（GBC 侧实测 512 不够用）；多实体长 JSON 顶满预算会把
# 输出截在半途，截断时按这一档扩预算重跑（再截断就是模型/中转的问题，报错说清）。
_BASE_BUDGET = 4096
_ESCALATED_BUDGET = 16384


def _sentence(text: str) -> str:
    s = text.strip()
    if not s or re.search(r"[.!?。!?]$", s):
        return s
    return s + "."


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _key(name: str) -> str:
    return name.strip().lower()


# 坐姿词与可靠姿态标签冲突时的兜底改写（只用于模型漏写的 character 项）。
_POSE_PROSE = {
    "lying face-down / on her stomach": ("lying face-down on her stomach",
                                         "lies face-down on her stomach"),
    "lying face-up / on her back": ("lying face-up on her back", "lies face-up on her back"),
    "lying on her side": ("lying on her side", "lies on her side"),
    "lying": ("lying", "lies"),
}
_SIT_ADJ = re.compile(r"\b(sitting|seated)\b", re.I)
_SIT_VERB = re.compile(r"\b(sits|sit)\b", re.I)


def _same_case(word: str, replacement: str) -> str:
    return replacement[:1].upper() + replacement[1:] if word[:1].isupper() else replacement


def align_character_pose(text: str, tags: object) -> str:
    """GBC 旧描述里的坐姿词与姿态标签冲突时按标签改写（仅 character 兜底文本）。"""
    pair = _POSE_PROSE.get(pose_hint(tags).split("（", 1)[0].strip())
    if pair is None:
        return text
    adj, verb = pair
    text = _SIT_ADJ.sub(lambda m: _same_case(m.group(0), adj), text)
    return _SIT_VERB.sub(lambda m: _same_case(m.group(0), verb), text)


def skeleton(graph: dict) -> list[dict]:
    """GBC 实体 → [{name,label,caption,bbox}]（官方交付 bbox；无名实体补 entity_N）。

    直接复用 `gbc_tagger.to_moss` 的坐标换算，避免第二份 bbox 数学。
    """
    moss = gbc_tagger.to_moss(graph, include_name=True)
    out: list[dict] = []
    for index, item in enumerate(moss.get("items") or []):
        name = _text(item.get("name")) or f"entity_{index + 1}"
        out.append({
            "name": name,
            "label": str(item.get("label") or "object"),
            "caption": _text(item.get("caption")),
            "bbox": item.get("bbox") or [],
        })
    return out


def digest(graph: dict, tags: object = None, scene: dict | None = None) -> str:
    """给模型看的实体清单（用户消息主体）。

    `scene`：整图视觉观察（`scene_brief`）。它是**文字层输入**——只用于写 caption/items 的
    场面与事件，不产生实体、不产生坐标；物体真源仍是标签。
    """
    size = graph.get("img_size") or [0, 0]
    lines = [f"画布：{int(size[0] or 0)}×{int(size[1] or 0)}",
             f"GBC 整体描述（仅作构图参考）：{_text(graph.get('detail_caption')) or '（无）'}"]
    tag_list: list[str] = []
    if isinstance(tags, (list, tuple)):
        for tag in tags:
            name = re.sub(r"[\s-]+", "_", str(tag).strip().lower())
            if name and name not in tag_list:
                tag_list.append(name)
    if tag_list:
        # 全量标签是布局模型判断「图里有什么」的唯一词表（2026-11-07 用户定案）：
        # 只给姿态子集时，模型会跟着 GBC 的错误观察把角写成铜管乐器、凭空写剑和标题。
        lines.append("WD14 标签（独立分类器；物体/服装/配饰的唯一真源，按置信度排序）："
                     + ", ".join(tag_list))
    pose_tags = select_pose_tags(tags)
    if pose_tags:
        lines.append(f"姿态标签（WD14 分类器，可靠）：{', '.join(pose_tags)}")
        hint = pose_hint(pose_tags)
        if hint:
            lines.append("姿态判定（按标签，优先于 GBC 观察）：" + hint
                         + "；caption 与所有 items 都必须与之一致，不得照抄 GBC 的姿势词。")
    pov = pov_body_hint(tags)
    if pov:
        lines.append("身体归属说明（区分动作标签与镜头角色标签）：\n" + pov)
    act = act_hint(tags)
    if act:
        lines.append("行为说明（标签派生，优先于画面直觉）：" + act)
    contact = contact_hint(tags)
    if contact:
        lines.append("接触落点（标签派生，优先于画面直觉）：" + contact)
    if scene:
        from app.services import scene_brief as _scene_brief
        block = _scene_brief.render(scene)
        if block:
            lines.append(
                "整图观察（视觉；只用于写文字——物体真源仍是标签，"
                "其中「标签没有」的东西一律不得写进 caption/items）：\n" + block)
    lines.append("实体（name / 类型 / 已有观察）：")
    for entry in skeleton(graph):
        lines.append(f"- {entry['name']} / {entry['label']} / {entry['caption'] or '（无）'}")
    relations = gbc_tagger.outline(graph).get("relations") or []
    if relations:
        lines.append("关系：")
        lines.extend(f"- {text}" for text in relations)
    lines.append("请按系统要求只输出 JSON。")
    return "\n".join(lines)


def parse_written(raw: str, *, finish_reason: str = "",
                  expected: object = None) -> dict:
    """模型输出 → {style,caption,lighting,cast,items}；去掉代码围栏再取首个 JSON 对象。

    三条判废路径必须分开（2026-11-18 真机）：
    - `finish_reason == "length"` 或全文括号不闭合（`{` 多于 `}`）⇒ MossLayoutTruncated：
      输出被顶满截断，扩一档预算**干净**重跑一次，绝不把上轮全文塞回 prompt。
    - `expected`（GBC 实体名清单）给了而 items 漏写 ⇒ MossLayoutIncomplete：同样干净重跑；
      漏写的条目不能靠 compose 的 GBC 兜底混过去（那等于把降级稿存成正式布局）。
    - 括号齐全但解析失败（裸引号/漏逗号）⇒ MossLayoutFailed：这才是「写坏了」，带原文自纠。
    """
    text = _text(raw)
    if not text:
        raise MossLayoutFailed("模型没有返回内容（可能不支持视觉）")
    if (finish_reason or "").strip().lower() == "length":
        # 最可靠的一条：模型自己报了「我到顶了」。此时文本可能看起来能解析（逗号/括号
        # 都有），但语义上是断的——按截断处理，别让它混过去变成「成功」。
        raise MossLayoutTruncated("模型输出顶满上下文/预算被截断（finish_reason=length）")
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or (0 <= end <= start):
        raise MossLayoutFailed("模型没有输出 JSON 对象")
    if end < 0 or text.count("{") > text.count("}"):
        # 第二个判据：左括号多于右括号 ⇒ 至少有一个对象没写完。旧的「全文一个 `}` 都没有」
        # 太窄：items 数组里前一项的 `}` 会让 rfind 落到那里，截断被误判成「写坏了」。
        raise MossLayoutTruncated("模型输出在 JSON 中途被截断：JSON 没有闭合括号")
    try:
        # 先按「首个完整对象」解：本地小模型常把 JSON 写两遍（`{...}{...}`）或补一段说明，
        # 旧写法取「首 { 到末 }」整段会报 Extra data，把一份**完整**结果判成废稿（2026-11-18 真机）。
        data, _pos = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise MossLayoutFailed(f"模型输出的 JSON 解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise MossLayoutFailed("模型输出的不是 JSON 对象")
    style = _text(data.get("style"))
    caption = _text(data.get("caption"))
    if not style or not caption:
        raise MossLayoutFailed("模型输出缺 style 或 caption")
    cast_raw = data.get("cast")
    cast: list[dict] = []
    for entry in cast_raw if isinstance(cast_raw, list) else []:
        if not isinstance(entry, dict):
            continue
        name, card = _text(entry.get("name")), _text(entry.get("card"))
        if name and card:
            cast.append({"name": name, "card": card})
    items_raw = data.get("items")
    items: list[dict] = []
    for entry in items_raw if isinstance(items_raw, list) else []:
        if not isinstance(entry, dict):
            continue
        name, body = _text(entry.get("name")), _text(entry.get("caption"))
        if name and body:
            items.append({"name": name, "caption": body})
    if not items:
        raise MossLayoutFailed("模型没有给出任何逐项描述（items 为空）")
    if expected is not None:
        wanted = [str(name) for name in (expected if isinstance(expected, (list, tuple)) else [])]
        have = {_key(item["name"]) for item in items}
        missing = [name for name in wanted if _key(name) not in have]
        if missing:
            raise MossLayoutIncomplete(
                f"模型只写完 {len(wanted) - len(missing)}/{len(wanted)} 个实体的描述，缺："
                + "、".join(missing[:6]))
    return {"style": style, "caption": caption,
            "lighting": _text(data.get("lighting")), "cast": cast, "items": items}



# ─────────────────── 输出闸：标签没说的东西不许写（2026-11-07） ───────────────────
# 真机实锤：布局模型把 GBC 的错误观察又放大了一轮——剑出现 10 次、凭空写出
# "Sword of the Sea" 标题、把 white_one-piece_swimsuit 写成 bikini，生成器照单全收。
# 提示词之外再上一道确定性闸：违规先回灌纠正一次，仍违规则整轮判失败。

_HOLD_RE = re.compile(
    r"\b(?:holding|holds|hold|gripping|grips|grip|grasping|grasps|wielding|"
    r"wields|carrying|carries|clutching|clutches)\s+"
    r"(?:a|an|the|her|his|their|its|one|two)\s+"
    r"([a-z][a-z'\-]*(?:\s+[a-z][a-z'\-]*){0,3})",
    re.I,
)
_HOLD_STOP_WORDS = frozenset({
    "and", "with", "while", "as", "that", "which", "to", "at", "against",
    "over", "in", "on", "across", "near", "by", "from", "around",
})
#: 不是「手持物」的头部（身体/表情/抽象名词）——避免 "holding her breath" 误报
_HOLD_SKIP_HEADS = frozenset({
    "breath", "expression", "pose", "gaze", "look", "smile", "stance",
    "balance", "moment", "position", "posture", "attention", "shape", "form",
    "weight", "place", "ground", "hand", "hands", "arm", "arms", "finger",
    "fingers", "head", "shoulder", "shoulders",
    # 自然/抽象宾语：不是可被生成的物件，不拦（"the breeze carrying her hair"）
    "hair", "strands", "breeze", "wind", "light", "sound", "scent", "motion",
})
#: 文字类标签：只有它们在场，才允许写「画面内文字」
_TEXT_TAGS = frozenset({
    "text", "english text", "speech bubble", "thought bubble", "signature",
    "watermark", "artist name", "character name", "logo", "title",
})
_QUOTED_RE = re.compile(r'["“]([^"”\n]{2,80})["”]')
_QUOTED_TITLE_RE = re.compile(r"'([A-Z][^'\n]{2,60})'")
#: 署名/引流块：WD14 常漏打 signature/watermark 标签，但字确实印在图上 ⇒ 不算凭空
_CREDIT_MARKERS = (
    "patreon", "fanbox", "fansky", "fantia", "pixiv", "twitter", "instagram",
    "deviantart", "artstation", "gumroad", "skeb", "tumblr", "ko-fi",
    "http", "www.", "@", "©",
)
#: 两件式 vs 一体式：只在标签明说了另一款时才判冲突（slingshot 等未归族标签不算）
_TWO_PIECE_TERMS = ("bikini", "bikini top", "bikini bottom",
                    "two-piece swimsuit", "two piece swimsuit")
_ONE_PIECE_TERMS = ("one-piece swimsuit", "one piece swimsuit", "school swimsuit")


def _tag_phrase(tag: object) -> str:
    text = re.sub(r"\s*\(.*?\)", "", str(tag).replace("_", " ")).strip().lower()
    return re.sub(r"\s+", " ", text)


def _has_phrase(text: str, phrase: str) -> bool:
    return bool(phrase) and bool(re.search(r"\b" + re.escape(phrase) + r"\b", text, re.I))


def _tag_backed(phrase: str, phrases: list[str]) -> bool:
    """手持物是否被某个标签覆盖（标签含它、或它是标签短语的一部分）。"""
    return any(_has_phrase(tag, phrase) or _has_phrase(phrase, tag) for tag in phrases)


def _held_objects(text: str) -> list[str]:
    out: list[str] = []
    for match in _HOLD_RE.finditer(text):
        words: list[str] = []
        for word in match.group(1).split():
            if word.lower() in _HOLD_STOP_WORDS:
                break
            words.append(word)
        phrase = " ".join(words).strip().lower()
        if not phrase or phrase.split()[-1] in _HOLD_SKIP_HEADS:
            continue
        if phrase not in out:
            out.append(phrase)
    return out


def _is_credit_text(quote: str) -> bool:
    lowered = quote.lower()
    return any(marker in lowered for marker in _CREDIT_MARKERS)


def _quoted_text(text: str) -> str:
    """第一段不属于署名/引流块的引号内文字（空 = 没有可判的画面内文字）。"""
    for pattern in (_QUOTED_RE, _QUOTED_TITLE_RE):
        for match in pattern.finditer(text):
            quote = match.group(1).strip()
            if quote and not _is_credit_text(quote):
                return quote
    return ""


def _swimwear_conflict(text: str, tag_text: str) -> str:
    claims_two = any(_has_phrase(text, term) for term in _TWO_PIECE_TERMS)
    claims_one = any(_has_phrase(text, term) for term in _ONE_PIECE_TERMS)
    has_two = any(_has_phrase(tag_text, term) for term in _TWO_PIECE_TERMS)
    has_one = any(_has_phrase(tag_text, term) for term in _ONE_PIECE_TERMS)
    if claims_two and has_one:
        return "bikini（两件式）"
    if claims_one and has_two:
        return "one-piece swimsuit（一体式）"
    return ""


def violation_slots(written: dict, tags: object = None) -> list[dict]:
    """硬闸命中的**槽位**清单（空 = 通过）：谁冲突、冲突在哪句、原文是什么。

    只查会直接改变画面的断言：手持物、画面内文字、泳装款型冲突。
    构图/光线/场景词不查——那些本来就以图为准。

    为什么要槽位而不只是可读字符串：纠正轮据此**只重写冲突的那几句**（`_correction_patch`）。
    整份 JSON 回灌重写在本地 4096 ctx 下必然截断，把一份本来完整的布局整个丢掉
    （2026-11-18 真机 0357，`_tmp/run_0357_hand.log`）。

    ⚠ 整图观察（`scene`）**不进这道硬闸**：`unlisted` 是「看见了但标签漏了」，
    写它反而更贴画面；`absent` 是模型判断，可能误判。两者都只作告警（`scene_warnings`）。
    """
    phrases = [_tag_phrase(tag) for tag in tags] if isinstance(tags, (list, tuple)) else []
    phrases = [text for text in phrases if text]
    if not phrases:
        # 老资产没存 WD14 标签 ⇒ 没有权威词表，闸无从判定（保持原行为）
        return []
    tag_text = " ".join(phrases)
    has_text_tag = any(_has_phrase(tag_text, name) for name in _TEXT_TAGS)
    slots: list[dict] = []

    def check(slot: str, name: str, label: str, value: object) -> None:
        body = _text(value)
        if not body:
            return
        problems: list[str] = []
        for held in _held_objects(body):
            if not _tag_backed(held, phrases):
                problems.append(f"{label} 写了手持物 “{held}”，但 WD14 标签里没有它")
        quote = _quoted_text(body)
        if quote and not has_text_tag:
            problems.append(f"{label} 写了画面内文字 “{quote}”，但 WD14 标签里没有文字类标签")
        swim = _swimwear_conflict(body, tag_text)
        if swim:
            authority = "、".join(
                tag for tag in phrases
                if any(_has_phrase(tag, term) for term in _TWO_PIECE_TERMS + _ONE_PIECE_TERMS)
            )
            problems.append(f"{label} 写了 {swim}，与 WD14 标签冲突（标签里是：{authority}）")
        if problems:
            slots.append({"slot": slot, "name": name, "label": label,
                          "text": body, "issues": problems})

    check("caption", "", "caption", written.get("caption"))
    for item in written.get("items") or []:
        if isinstance(item, dict):
            name = _text(item.get("name")) or "?"
            check("items", name, f"items[{name}]", item.get("caption"))
    for entry in written.get("cast") or []:
        if isinstance(entry, dict):
            name = _text(entry.get("name")) or "?"
            check("cast", name, f"cast[{name}]", entry.get("card"))
    return slots


def find_violations(written: dict, tags: object = None) -> list[str]:
    """`violation_slots` 的可读投影（判据只有一份属主，别在这里另写一套）。"""
    return [issue for slot in violation_slots(written, tags) for issue in slot["issues"]]


# ─────────────── 事件/体液/接触是否写进文字（2026-11-19 泛化） ───────────────
# 0357 真机：标签 sex_from_behind / cum_overflow / cum_in_pussy 全在，caption 只写
# 「另一个人的臀部可见」——有对方（`another person`）却没有动作与接触，有用词（cum）
# 却没有来源与落点。旧 `layout_audit._PARTNER_RX` 把「对方」与「接触」混成一个正则：
# 提到对方就算写了事件 ⇒ 漏报。这里把判据拆开：**对方存在** + **接触/动作** +
# **体液来源落点**，任何一项缺失都算「标签支持的事没写」。
# 判据只认结构化证据（标签），不看图；POV 肢体入镜的动作要求由 `act_hint` 承担，
# 缺失时触发一次**软纠正**（不阻断交付；改不回来不 502，只留交付前的 `audit.gaps`）。
_RX_PARTNER = re.compile(
    r"\b(boy|boys|man|men|male|his|him|partner|the other person|another person|"
    r"second person|penis|phallus|cock|shaft)\b", re.I)
#: 接触/动作证据：只认动词与身体相接的介词短语。`buttocks visible` 这种「看见了」
#: 不算——0357 就是被这类名词蒙混过去的。
_RX_CONTACT = re.compile(
    r"\b(?:against|pressed|pressing|presses|entering|enters|entered|thrust\w*|"
    r"penetrat\w*|sliding|slid|inside|rear entry|between her (?:legs|thighs)|"
    r"hips? (?:against|behind|over)|buttocks against|grinding)\b", re.I)
_RX_FLUID = re.compile(
    r"\b(cum|semen|precum|fluids?|liquids?|drip\w*|overflow\w*|spill\w*|splash\w*|"
    r"ejaculat\w*|creampie)\b", re.I)
_FLUID_TAG_PREFIXES: tuple[str, ...] = ("cum", "semen", "precum")


def event_missing(written: dict, tags: object) -> list[dict]:
    """标签点明的事件/体液在文字里缺失 → [{kind, detail, text}]（空 = 都写了）。

    `kind ∈ {missing_event, missing_fluid}`。`write` 用它触发一次软纠正，
    `layout_audit.event_gaps` 用它出交付前 gaps（判据单一属主，不各写一套）。
    """
    caption = _text(written.get("caption"))
    items = " ".join(_text(item.get("caption")) for item in (written.get("items") or [])
                     if isinstance(item, dict))
    text = (caption + " " + items).strip()
    if not text:
        return []
    names = _norm_tags(tags)
    acts = [name for name in _act_tags(tags) if name != "after_sex"]
    fluids = [name for name in names if name.startswith(_FLUID_TAG_PREFIXES)]
    partner = bool(_RX_PARTNER.search(text))
    contact = bool(_RX_CONTACT.search(text))
    out: list[dict] = []
    if acts and not (partner and contact):
        what = "对方的动作与接触" if partner else "对方与接触"
        out.append({"kind": "missing_event",
                    "detail": f"标签指明性行为（{'、'.join(acts[:4])}），文字没写{what}",
                    "text": f"事件缺失：标签指明有性行为，caption 里没写{what}"})
    if fluids and not _RX_FLUID.search(text):
        out.append({"kind": "missing_fluid",
                    "detail": f"标签指明体液（{'、'.join(fluids[:4])}），文字没写来源或落点",
                    "text": "体液缺失：标签指明有体液，caption 里没写从哪来、落到哪"})
    return out


def event_violation_slots(written: dict, tags: object) -> list[dict]:
    """事件/体液缺失 → 与 `violation_slots` 同形的槽位（`missing=True`，**软闸**）。

    软闸与硬闸的区别：硬闸（手持物/文字/泳装）不清掉就不交付（会误导生图）；
    事件/体液缺失只触发一次纠正，改不回来就算了——本地小模型常写不出，硬拦会把
    一份可用的布局整张丢掉（比缺一句更糟）。交付前 `layout_audit.gaps` 仍留痕。
    """
    problems = event_missing(written, tags)
    if not problems:
        return []
    return [{"slot": "caption", "name": "", "label": "caption",
             "text": _text(written.get("caption")),
             "issues": [problem["text"] for problem in problems], "missing": True}]


def scene_warnings(written: dict, scene: dict | None = None) -> list[str]:
    """整图观察说「画面里看不到」的人/物却被写进文字 → 告警清单（**不拦**）。

    为什么不硬拦：`absent` 是模型对画面的判断（可能误判），硬拦会触发整轮重写；
    本地 4096 上下文下纠正轮极易截断成 502（2026-11-18 真机，qwen3vl 实锤）。
    所以它只进 `payload.audit.warnings`，让人能看到「这段文字与画面观察冲突」。
    """
    unlisted = [text for text in (scene or {}).get("unlisted") or [] if _text(text)]
    absent = [text for text in (scene or {}).get("absent") or [] if _text(text)]
    if not unlisted and not absent:
        return []
    out: list[str] = []

    def check(label: str, value: object) -> None:
        body = _text(value)
        if not body:
            return
        for ghost in unlisted:
            if _has_phrase(body, _tag_phrase(ghost)):
                out.append(f"{label} 写了 “{ghost}”：画面里确实有，但标签漏了它——"
                           "建议补标签，否则下一个环节仍会漏")
        for gone in absent:
            if _has_phrase(body, _tag_phrase(gone)):
                out.append(f"{label} 写了 “{gone}”，但整图观察说画面里看不到它")

    check("caption", written.get("caption"))
    for item in written.get("items") or []:
        if isinstance(item, dict):
            check(f"items[{item.get('name') or '?'}]", item.get("caption"))
    return out


def compose(graph: dict, written: dict, tags: object = None) -> dict:
    """模型文字 + GBC 几何 → 官方交付 layout JSON；同时回一份可读 parts。

    折法同 Penna：summary.caption = style + caption + `Characters: …` + `Lighting: …`；
    character 项的 caption 前置角色卡（已包含则不重复）。
    """
    entries = skeleton(graph)
    queue: dict[str, list[str]] = {}
    for item in written.get("items") or []:
        queue.setdefault(_key(item["name"]), []).append(item["caption"])
    cards = {_key(entry["name"]): entry["card"] for entry in written.get("cast") or []}

    out_items: list[dict] = []
    parts_items: list[dict] = []
    cast_line: list[str] = []
    for entry in entries:
        key = _key(entry["name"])
        pending = queue.get(key) or []
        if pending:
            body = pending.pop(0)
        else:
            body = entry["caption"]
            if entry["label"] == "character":
                body = align_character_pose(body, tags)
        card = cards.get(key) if entry["label"] == "character" else None
        final = body
        if card:
            if card.rstrip(".。") not in cast_line:
                cast_line.append(card.rstrip(".。"))
            if card not in body:
                final = " ".join(s for s in [_sentence(card), body] if s)
        out_items.append({"label": entry["label"], "caption": final, "bbox": entry["bbox"]})
        parts_items.append({"name": entry["name"], "caption": final})

    style = _text(written.get("style"))
    caption = _text(written.get("caption"))
    lighting = _text(written.get("lighting"))
    head: list[str] = []
    if style and style not in caption:
        head.append(_sentence(style))
    head.append(caption)
    characters = f"Characters: {'; '.join(cast_line)}." if cast_line else ""
    if characters and characters not in caption:
        head.append(characters)
    full = " ".join(s for s in head if s)
    if lighting:
        full = f"{full} Lighting: {_sentence(lighting)}"

    layout = {
        # canvas 由人数标签推导（1girl,1boy ⇒ multi）；不再写死 "single"（2026-11-18 实测双人图被判单人）
        "summary": {"canvas": gbc_tagger.canvas_from_tags(tags), "caption": full},
        "items": out_items,
        "bbox_coord_space": "abs_centralized",
        "bbox_format": "yxyx",
    }
    parts_cast = [{"name": entry["name"], "card": cards[_key(entry["name"])]}
                  for entry in entries
                  if entry["label"] == "character" and _key(entry["name"]) in cards]
    return {"layout": layout,
            "parts": {"style": style, "caption": caption, "lighting": lighting,
                      "cast": parts_cast, "items": parts_items}}


# ─────────────── 缺口分段补齐（2026-11-18）：完整性不靠「一次写满」 ───────────────
# 真机账单：gemma4:e4b 11 条布局只有 4 条写全，qwen3vl:8b 5 条 3 条写全；缺的 10 项里 8 项是
# 主体角色（模型把 cast 卡片和 items 条目当二选一）。本机 Ollama num_ctx 只有 4096，一次要
# 五段长文时必然贴墙 ⇒ 想让结果「写全」，只能把缺口拆成小请求：每轮只要「还缺的那几条」，
# 输出自然越来越短，在 4096 里装得下；合并由代码做，完整性才有确定性的保证。

def blank_written() -> dict:
    """空骨架：主轮整体失败时从这里开始补。"""
    return {"style": "", "caption": "", "lighting": "", "cast": [], "items": []}


_PATCH_SYSTEM = (
    "你是 MOSS-Image 布局文字的局部编辑器，不是全量布局生成器。"
    "完整实体清单、关系与整图观察只供理解上下文，不是本轮输出清单。"
    "只输出本轮点名的字段与实体；未点名的内容已保留，不要重新写。"
    "实体 name 逐字照抄，不得改名、合并、拆分、增加；几何与 label 由程序提供，不输出坐标。\n"
    "只输出一个 JSON 对象，值一律英文，不要代码围栏或解释；"
    '字符串内部的双引号必须写成 \\" 转义。\n'
    "物体、服装、配饰和手持物只认 WD14 标签，不凭 GBC 旧描述添加；"
    "姿态遵循姿态标签，构图、颜色、光线、遮挡、裁切及身体归属按图片和整图观察写。"
    "不得凭空添加画面文字。\n"
    "caption 按是什么、构图视角、主体、场景背景、光线、色调画风情绪、图内文字的顺序写；"
    "其他字段与字数遵循本轮指令。character 只在点名 cast 时写卡片，"
    "只在点名 items 时写逐项描述，不自动补另一份。"
)


_TEXT_PATCH = (
    "这是**补写**请求：上一次输出没写完。请只输出下面这三个键的 JSON，"
    "不要重复别的部分，不要解释、不要代码围栏。\n"
    '{"style":"40–100 词英文画风，末句 Palette: …",'
    '"caption":"120–250 词英文七步整体描述",'
    '"lighting":"一句英文：主光源方向、光质、照亮对象与阴影落向"}\n'
    "物体/服装/配饰仍只认 WD14 标签；构图、朝向、光线按图片写。"
)


def _items_patch(names: list[str]) -> str:
    return (
        "这是**补写**请求：上一次输出漏了下面这些实体的逐项描述。请只输出 items，"
        "为每个实体各写恰好一条（name 逐字照抄、不改单复数），不要重复别的部分，"
        "不要解释、不要代码围栏。\n"
        f"实体：{', '.join(names)}\n"
        '{"items":[{"name":"…","caption":"30–80 词英文：外观、姿态、朝向、位置占比、'
        '遮挡或被裁切的部分"}]}\n'
        "character 实体同样要有自己的 items 条目（与 cast 卡片是两份，不是二选一）。"
    )


def _cast_patch(names: list[str]) -> str:
    return (
        "这是**补写**请求：上一次输出漏了下面这些 character 实体的角色卡。请只输出 cast，"
        "为每个实体写恰好一张（name 逐字照抄），不要重复别的部分，不要解释、不要代码围栏。\n"
        f"实体：{', '.join(names)}\n"
        '{"cast":[{"name":"…","card":"40–70 词英文：只写稳定外貌（发色发型、瞳色、肤色、'
        '体型、标志性服饰配饰），不写姿势/位置/动作"}]}'
    )


_CORRECTION_SHAPES = {
    "caption": '"caption":"120–250 词英文七步整体描述"',
    "items": '"items":[{"name":"…","caption":"30–80 词英文：外观、姿态、朝向、位置占比、'
             '遮挡或被裁切的部分"}]',
    "cast": '"cast":[{"name":"…","card":"40–70 词英文：只写稳定外貌（发色发型、瞳色、肤色、'
            '体型、标志性服饰配饰），不写姿势/位置/动作"}]',
}


def _correction_patch(slots: list[dict]) -> str:
    """纠正请求：只点名冲突的那几句，**不回灌整份 JSON**。

    回灌整份 ⇒ prompt 里多出一整份五段长文，本机 4096 ctx 下输出必然写不完
    （2026-11-18 真机 0357：纠正轮两次 `finish_reason=length`，而 budget 只映射
    `num_predict`、不抬 `num_ctx` ⇒ 扩到 16384 那轮白花 60~80s 后整份布局被丢掉）。
    这里只带冲突槽位的原文（各截到 300 字），要写的就只有那几句 ⇒ 装得下。
    """
    lines: list[str] = []
    for slot in slots:
        lines.append(f"- {slot['label']}：" + "；".join(slot["issues"]))
        lines.append(f"  原文：{_echo(slot['text'], 300)}")
    keys = [key for key in ("caption", "items", "cast")
            if any(slot["slot"] == key for slot in slots)]
    names = [slot["name"] for slot in slots if slot["slot"] != "caption"]
    template = "{" + ",".join(_CORRECTION_SHAPES[key] for key in keys) + "}"
    if any(bool(slot.get("missing")) for slot in slots):
        head = ("这是**纠错/补写**请求：上一次输出里既有与标签冲突的写法，"
                "也有**漏写**的必须内容。")
        fix = ("改法：删掉标签里没有的物体/手持物/画面文字，或改用标签里的叫法；"
               "**漏写的必须补上**——标签点明的性行为、对方动作与接触、体液来源与落点不能省；"
               "构图、朝向、光线仍按图片写。")
    else:
        head = "这是**改正**请求：上一次输出里有几处与权威 WD14 标签冲突。"
        fix = ("改法：删掉标签里没有的物体/手持物/画面文字，或改用标签里的叫法；"
               "构图、朝向、光线仍按图片写。")
    return (
        head
        + "请只重写下面点名的这几处，其余部分不要重复输出，不要解释、不要代码围栏。\n"
        + "\n".join(lines)
        + ("\n实体 name 逐字照抄、不改单复数：" + "、".join(names) if names else "")
        + "\n" + fix + "\n只输出这些键的 JSON：\n" + template
    )


def _merge_correction(written: dict, patch: dict, slots: list[dict]) -> dict:
    """把纠正补写原位合并回已完整的那份——**只动被点名的槽位**。

    模型多写的键一律不收：没冲突的段落不该因为一次纠正而被重写（那既是白花的 token，
    也是把已经写对的内容再赌一次）。items/cast 按 `_key(name)` 对齐，不追加新实体。
    """
    out = dict(written)
    if any(slot["slot"] == "caption" for slot in slots) and _text(patch.get("caption")):
        out["caption"] = _text(patch.get("caption"))
    for key, body_key in (("items", "caption"), ("cast", "card")):
        wanted = {_key(slot["name"]) for slot in slots if slot["slot"] == key}
        if not wanted:
            continue
        rows = [dict(row) for row in (out.get(key) or []) if isinstance(row, dict)]
        for row in patch.get(key) or []:
            name = _key(row.get("name") or "")
            if name not in wanted:
                continue
            for existing in rows:
                if _key(existing.get("name") or "") == name:
                    existing[body_key] = row[body_key]
                    break
        out[key] = rows
    return out


def _ctx_bound(finish: str, completion: int | None, budget: int) -> bool:
    """截断是不是「上下文装不下」而不是「预算给小了」。

    判据：`finish_reason=length` 且输出**没跑满** max_tokens ⇒ 是模型自身的 ctx 到顶
    （本机 Ollama 4096 就是这样：prompt 2038 + 输出 2058 = 4096）。这种抬预算重跑一定
    还是截断，白白多花一轮 60~80s ⇒ 直接交给分段补齐。
    """
    return (bool(finish) and finish.strip().lower() == "length"
            and isinstance(completion, int) and completion < budget)


def fallback_captions(graph: dict, tags: object = None) -> set[str]:
    """GBC 兜底文字集合（`layout_gap` 用它判「模型其实没写」；`layout_audit` 用它避开改写）。

    含 character 的姿态改写版：compose 走兜底时用的就是改写后的文字。
    ⚠ 两边必须共用这一份：任何对兜底稿的文字改写都会让 `layout_gap` 判据失效
    （改掉方位词 ⇒ 既可能凭空造出 gap，也可能把真 gap 抹掉）。
    """
    out: set[str] = set()
    for entry in skeleton(graph):
        want = (entry["caption"] or "").strip()
        if not want:
            continue
        out.add(want)
        if entry["label"] == "character":
            aligned = align_character_pose(want, tags).strip()
            if aligned:
                out.add(aligned)
    return out


def layout_gap(graph: dict, payload: object, tags: object = None) -> list[str]:
    """已存官方布局里「模型其实没写、靠 GBC 兜底」的实体名（空 = 完整）。

    为什么需要它：`compose` 会给 skeleton 的每个实体各出一条 item，模型漏写的直接用 GBC
    观察补（character 还会前置角色卡）⇒ **光看条数永远「齐」**。可靠判据只有一条：
    item 文字等于/结尾等于该实体的 GBC 观察（角色被 `align_character_pose` 改写过的，
    改写前后一起比）。另外 character 实体没有 cast 卡片也算残缺——官方格式里角色卡是
    跨图一致性的锚，缺了就是缺。

    详情页据此判断「要不要自动补生成」：有布局但 `layout_gap` 非空 ⇒ 自动重跑一次。
    """
    data: dict = payload if isinstance(payload, dict) else {}
    raw_layout = data.get("layout")
    layout: dict = raw_layout if isinstance(raw_layout, dict) else data
    raw_items = layout.get("items")
    items: list = raw_items if isinstance(raw_items, list) else []
    if not items:
        # 没有布局 ≠ 残缺：那种情况由调用方按「没生成过」处理，别在这里重复报
        return []
    entries = skeleton(graph)
    fallbacks = fallback_captions(graph, tags)
    gap: list[str] = []

    def add(name: str) -> None:
        if name and name not in gap:
            gap.append(name)

    for index, entry in enumerate(entries):
        got = str((items[index] or {}).get("caption") or "").strip() if index < len(items) else ""
        want = (entry["caption"] or "").strip()
        if not got:
            add(entry["name"])
            continue
        if not want:
            continue
        if any(got == text or got.endswith(text) for text in fallbacks if text):
            add(entry["name"])
    raw_parts = data.get("parts")
    parts: dict = raw_parts if isinstance(raw_parts, dict) else {}
    raw_cast = parts.get("cast")
    cast: list = raw_cast if isinstance(raw_cast, list) else []
    have_card = {_key(str((card or {}).get("name") or "")) for card in cast
                 if isinstance(card, dict)}
    for entry in entries:
        if entry["label"] == "character" and _key(entry["name"]) not in have_card:
            add(entry["name"])
    return gap


#: MOSS 单次读超时下限。`llm.build_model` 给本机/代理路径只留 120s，而真机实测单轮
#: 可以到 125.8s（本机 VLM 被挤到 CPU 时更慢）⇒ 抬到 150s；公网直连默认 200s 不动。
_MOSS_TIMEOUT_S = 150.0
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}


def _read_timeout(base_url: str, proxy: str) -> float | None:
    """只在「本机/代理」两类路径上抬超时（那两条默认 120s）；公网直连返 None 沿用 200s。"""
    host = (urlsplit(base_url or "").hostname or "").strip().lower()
    if (proxy or "").strip() or host in _LOOPBACK_HOSTS:
        return _MOSS_TIMEOUT_S
    return None


def _patch_content(data: dict) -> dict:
    """从已解析的补写 JSON 里只挑出现且非空的键（style/caption/lighting/cast/items）。"""
    out: dict = {}
    for key in ("style", "caption", "lighting"):
        value = _text(data.get(key))
        if value:
            out[key] = value
    for key, body_key in (("cast", "card"), ("items", "caption")):
        rows: list[dict] = []
        raw_rows = data.get(key)
        for entry in raw_rows if isinstance(raw_rows, list) else []:
            if not isinstance(entry, dict):
                continue
            name, body = _text(entry.get("name")), _text(entry.get(body_key))
            if name and body:
                rows.append({"name": name, body_key: body})
        if rows:
            out[key] = rows
    return out


def _salvage_patch_rows(text: str) -> dict:
    """从截断文本里捞「对象闭合且 name+正文齐全」的 item/cast 整条。

    顶层数组没闭合也能捞：逐个 `{` 试 raw_decode，只收解析成功的整条行对象（外层
    `{"items":…}` 没有 name 自然跳过）。残缺半句（对象没闭合）解析失败 ⇒ 不收。
    """
    items: list[dict] = []
    cast: list[dict] = []
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            obj, _pos = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        name = _text(obj.get("name"))
        if not name:
            continue
        caption, card = _text(obj.get("caption")), _text(obj.get("card"))
        if caption:
            items.append({"name": name, "caption": caption})
        elif card:
            cast.append({"name": name, "card": card})
    out: dict = {}
    if items:
        out["items"] = items
    if cast:
        out["cast"] = cast
    return out


def parse_patch(raw: str, *, finish_reason: str = "") -> dict:
    """补齐轮输出 → 只带回出现的那几个键（缺键不算错，交给调用方合并）。

    括号不闭合 ⇒ MossLayoutTruncated。`finish_reason=length` 不一律判废：模型常把要补的
    那几条**写完后**继续啰嗦到 ctx 到顶（2026-11-18 真机 0009 单条 flower 也 length），
    顶层 JSON 闭合就 raw_decode 取整份、没闭合就捞对象闭合的整条 item/cast；残缺半句绝不收。
    完整性最终由 `complete_written` 的 gap 闸把关，捞回半份不会以「补过了」名义落库。
    """
    text = _text(raw)
    if not text:
        raise MossLayoutFailed("补写没有返回内容")
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    if (finish_reason or "").strip().lower() == "length":
        start = text.find("{")
        if start >= 0:
            try:
                data, _pos = json.JSONDecoder().raw_decode(text[start:])
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                out = _patch_content(data)
                if out:
                    return out
        salvaged = _salvage_patch_rows(text)
        if salvaged:
            return salvaged
        raise MossLayoutTruncated("补写输出顶满上下文/预算被截断（finish_reason=length）")
    start = text.find("{")
    if start < 0:
        raise MossLayoutFailed("补写没有输出 JSON 对象")
    try:
        data, _pos = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        if text.count("{") > text.count("}"):
            raise MossLayoutTruncated("补写输出在 JSON 中途被截断：JSON 没有闭合括号")
        raise MossLayoutFailed("补写的 JSON 解析失败")
    if not isinstance(data, dict):
        raise MossLayoutFailed("补写输出的不是 JSON 对象")
    out = _patch_content(data)
    if not out:
        raise MossLayoutFailed("补写没有给出任何可用内容")
    return out


def write(graph: dict, image_path: Path | str, *, base_url: str, api_key: str,
          model: str, proxy: str = "", hint: str = "",
          tags: object = None, scene: dict | None = None) -> dict:
    """看图 + GBC 清单 → parse_written 的结构（模型/解析失败抛 MossLayoutFailed）。

    `scene`：`scene_brief` 的整图观察（可空）。只进 digest 作文字依据并产出
    `scene_warnings` 告警；不产生实体与坐标，也不进硬闸。
    输出会过 `find_violations`；命中手持物/画面文字/泳装款型冲突时**只重写冲突槽位**
    （`_correction_patch`，最多两轮；仍违规 ⇒ 判失败，不把标签没说的物体交给生成器）。
    不回灌整份 JSON：本机 4096 ctx 下整份重写必然截断，而 budget 只映射 num_predict、
    不抬 num_ctx（2026-11-18 真机 0357）。主轮输出被截断（含 `finish_reason=length`）
    或 items 漏写实体时，按 `_ESCALATED_BUDGET` 扩预算**干净**重跑一次；ctx 到顶则直接
    分段补写；JSON 括号齐全但内容写坏（裸引号/漏逗号等解析失败）才带解析错误回灌自纠
    一次（回灌内容截到 `_ECHO_LIMIT`）。
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    expected = _expected_names(graph)
    characters = [entry["name"] for entry in skeleton(graph) if entry["label"] == "character"]

    def ask(budget: int, messages: list, *, label: str) -> tuple[str, str, int | None]:
        """按预算构建模型并 invoke；网络/鉴权/多模态不支持统一收成 502。

        连 `finish_reason` 与实际输出 token 数一起带回来：本机 Ollama ctx 只有 4096 时，
        模型常在「看起来能解析」的位置到顶，只靠括号判据会漏判（2026-11-18 真机）；
        而「输出没跑满 max_tokens 就到顶」正是「抬预算没用」的判据（见 `_ctx_bound`）。
        """
        try:
            chat = _llm.build_model(base_url, api_key, model, 0.4, False,
                                    proxy=proxy, max_tokens=budget,
                                    timeout_override=_read_timeout(base_url, proxy))
            resp = chat.invoke(messages)
        except Exception as exc:  # noqa: BLE001 - 网络/鉴权/多模态不支持统一收成 502
            raise MossLayoutFailed(f"{label}：{exc}") from exc
        meta = getattr(resp, "response_metadata", None)
        meta = meta if isinstance(meta, dict) else {}
        finish = str(meta.get("finish_reason") or "")
        raw_usage = meta.get("token_usage")
        usage = raw_usage if isinstance(raw_usage, dict) else {}
        completion = usage.get("completion_tokens")
        return (_llm.flatten_content(resp.content), finish,
                completion if isinstance(completion, int) else None)

    def parse_after_escalation(text: str, exc: MossLayoutFailed) -> MossLayoutFailed:
        """扩预算后仍解析失败：没写完的补相应尾注，统一带模型原文开头。"""
        if isinstance(exc, MossLayoutIncomplete):
            tail = "（扩一档预算重跑后仍未覆盖全部实体）"
        elif isinstance(exc, MossLayoutTruncated):
            tail = f"（扩预算到 {_ESCALATED_BUDGET} 后仍未写完）"
        else:
            tail = ""
        wrapped = MossLayoutFailed(f"{exc}{tail}；模型原文开头：{text[:300]}")
        wrapped.__cause__ = exc
        return wrapped

    data_uri = vlm_batch.file_to_datauri(image_path)
    if not data_uri:
        raise ValueError("读不到图片字节（仅支持本机留存图片）")
    user = digest(graph, tags, scene)
    if _text(hint):
        user += f"\n补充要求：{_text(hint)}"
    content: list = [{"type": "text", "text": user},
                     {"type": "image_url", "image_url": {"url": data_uri}}]
    messages = [SystemMessage(content=SYSTEM), HumanMessage(content=content)]

    def generate_layout(budget: int, msgs: list, *, label: str) -> dict:
        """invoke + parse：截断/漏写实体扩一档预算干净重跑、JSON 写坏带解析错误自纠一次。

        两条重试路径各最多用一次（最多 4 次 invoke）；仍失败按类别抛 MossLayoutFailed
        （没写完带尾注，其余带模型原文开头），能解析的半份挂在 `.partial` 上交给分段补写。
        """
        escalated = False
        self_corrected = False
        best: dict | None = None
        for _attempt in range(4):
            text, finish, completion = ask(budget, msgs, label=label)
            try:
                return parse_written(text, finish_reason=finish, expected=expected)
            except MossLayoutTruncated as exc:
                # 没写完（顶满预算被截断 / 模型自己停笔漏实体）：扩一档**干净**重跑。
                # 注意不能用 self_corrected 那条路——把上轮全文塞回去只会更快撞墙。
                if best is None:
                    # 能解析但漏项的那半份要留底（交给 write 分段补齐）；截断的半截扔掉
                    try:
                        best = parse_written(text, finish_reason=finish)
                    except MossLayoutFailed:
                        best = None
                if escalated or _ctx_bound(finish, completion, budget):
                    if escalated:
                        wrapped = parse_after_escalation(text, exc)
                    else:
                        # 上下文到顶：抬预算不会变宽，省掉那轮 60~80s，直接分段补齐
                        wrapped = MossLayoutFailed(
                            f"{exc}（模型上下文装不下：输出在 {completion} token 处到顶、"
                            f"预算 {budget}；抬预算无用，转分段补齐）")
                    wrapped.partial = best
                    raise wrapped from exc
                escalated = True
                budget = _ESCALATED_BUDGET
                label = "官方布局扩预算重试失败"
                continue
            except MossLayoutFailed as exc:
                # JSON 括号齐全但内容写坏（裸引号漏逗号等，2026-11-18 真机 char 4319）
                # 不是废稿：把解析错误连同**截断后**的原文回灌，让模型自纠一次。
                if self_corrected:
                    raise MossLayoutFailed(f"{exc}；模型原文开头：{text[:300]}") from exc
                self_corrected = True
                label = "官方布局 JSON 自纠重试失败"
                msgs = [SystemMessage(content=SYSTEM), HumanMessage(content=[*content, {
                    "type": "text",
                    "text": "上一次输出不是合法 JSON（解析错误：" + str(exc) + "）。\n"
                            "请重新输出**完整** JSON：键与格式不变；字符串内部的双引号一律写成"
                            " \\\" 转义，不得用裸引号打断 JSON 结构；"
                            "不要代码围栏、不要解释。\n\n上一次输出：\n" + _echo(text),
                }])]
                continue
        raise MossLayoutFailed("官方布局生成重试链耗尽")  # pragma: no cover - 两条路径各一次

    def ask_patch(instruction: str, *, label: str) -> dict:
        """一次补写请求（只带「还缺的那几条」）；截断/写坏各干净重试一次。"""
        msgs = [SystemMessage(content=_PATCH_SYSTEM),
                HumanMessage(content=[*content, {"type": "text", "text": instruction}])]
        last: MossLayoutFailed | None = None
        for _attempt in range(2):
            text, finish, _completion = ask(_ESCALATED_BUDGET, msgs, label=label)
            try:
                return parse_patch(text, finish_reason=finish)
            except MossLayoutFailed as exc:
                last = exc
                label = f"{label}（重试）"
        raise last or MossLayoutFailed(f"{label}")  # pragma: no cover - 循环内必赋值

    def complete_written(written: dict) -> dict:
        """把缺口拆成小请求补齐 → 合并；仍不完整则抛（调用方不落库）。

        为什么不等主轮重试：本机 4096 ctx 装不下「五段长文」这件事**不会**因为再试一次变好，
        但**缺口本身很小**（通常就一个角色 + 一两件物体）⇒ 只要这几条时一定装得下。
        每类缺口最多三轮，每轮只要「还缺的那些」，输出越来越短，能收口。
        """
        style = _text(written.get("style"))
        caption = _text(written.get("caption"))
        lighting = _text(written.get("lighting"))
        items: list[dict] = [dict(row) for row in (written.get("items") or [])
                             if isinstance(row, dict)]
        cast: list[dict] = [dict(row) for row in (written.get("cast") or [])
                            if isinstance(row, dict)]

        def keys_of(rows: list[dict]) -> set[str]:
            return {_key(row.get("name") or "") for row in rows}

        failures: list[str] = []

        if not style or not caption:
            try:
                patch = ask_patch(_TEXT_PATCH, label="官方布局补写 style/caption 失败")
            except MossLayoutFailed as exc:
                failures.append(str(exc))
            else:
                style = style or _text(patch.get("style"))
                caption = caption or _text(patch.get("caption"))
                lighting = lighting or _text(patch.get("lighting"))
        # items 补写拆小批：主轮 ctx-bound 早截断时缺口可达 6–7 条，一次索要全部（每条
        # 30–80 词）会顶满本机 4096 ctx 仅剩的 ~857 输出 token ⇒ 截断 ⇒ 整批丢、break ⇒
        # 缺 items 502（2026-11-18 真机 0009）。每批 ≤3 条短描述装得下（text/cast 小请求
        # 真机已证），逐轮只补还缺的直到收口；轮数按实体数给足，别被固定的 3 轮卡住大图。
        for _round in range(max(3, len(expected))):
            missing = [name for name in expected if _key(name) not in keys_of(items)]
            if not missing:
                break
            try:
                patch = ask_patch(_items_patch(missing[:3]), label="官方布局补写 items 失败")
            except MossLayoutFailed as exc:
                failures.append(str(exc))
                break
            seen = keys_of(items)
            for row in patch.get("items") or []:
                if _key(row.get("name") or "") not in seen:
                    items.append(row)
                    seen.add(_key(row.get("name") or ""))
        for _round in range(2):
            missing = [name for name in characters if _key(name) not in keys_of(cast)]
            if not missing:
                break
            try:
                patch = ask_patch(_cast_patch(missing), label="官方布局补写 cast 失败")
            except MossLayoutFailed as exc:
                failures.append(str(exc))
                break
            seen = keys_of(cast)
            for row in patch.get("cast") or []:
                if _key(row.get("name") or "") not in seen:
                    cast.append(row)
                    seen.add(_key(row.get("name") or ""))

        gap = [name for name in expected if _key(name) not in keys_of(items)]
        gap_cast = [name for name in characters if _key(name) not in keys_of(cast)]
        problems: list[str] = []
        if not style or not caption:
            problems.append("缺 style/caption")
        if gap:
            problems.append("缺 items：" + "、".join(gap[:6]))
        if gap_cast:
            problems.append("缺角色卡：" + "、".join(gap_cast[:4]))
        if problems:
            tail = ("；补写失败：" + " / ".join(failures[:2])) if failures else ""
            raise MossLayoutFailed("官方布局仍不完整（已分段补写）：" + "；".join(problems) + tail)
        return {"style": style, "caption": caption, "lighting": lighting,
                "cast": cast, "items": items}

    main_error: MossLayoutFailed | None = None
    try:
        written = generate_layout(_BASE_BUDGET, messages,
                                  label="官方布局生成失败（模型需支持视觉）")
    except MossLayoutFailed as exc:
        # 主轮整体没写完（本机 4096 常见）⇒ 不放弃：能解析的那半份留下，缺口分段补。
        # 完整性由结构保证，不靠「再抽一次说不定就写全了」。
        main_error = exc
        written = exc.partial if exc.partial else blank_written()
    try:
        written = complete_written(written)
    except MossLayoutFailed as exc:
        if main_error is not None:
            raise MossLayoutFailed(f"{exc}；首轮失败原因：{main_error}") from exc
        raise

    hard = violation_slots(written, tags)
    soft = event_violation_slots(written, tags)
    slots = [*hard, *soft]
    if not slots:
        written["_warnings"] = scene_warnings(written, scene)
        return written

    # 纠正只重写冲突的那几句，不回灌整份 JSON：整份回灌在本机 4096 ctx 下必然截断，
    # 而 budget 只映射 num_predict、不抬 num_ctx ⇒ 扩预算重跑是白花的 60~80s，
    # 最后把一份本来完整的布局整个丢掉报 502（2026-11-18 真机 0357）。
    retried = written
    patch_error: MossLayoutFailed | None = None
    for _round in range(2):
        try:
            patch = ask_patch(_correction_patch(slots), label="官方布局纠正补写失败")
        except MossLayoutFailed as exc:
            patch_error = exc
            break
        retried = _merge_correction(retried, patch, slots)
        hard = violation_slots(retried, tags)
        soft = event_violation_slots(retried, tags)
        slots = [*hard, *soft]
        if not slots:
            break
    # 只有**硬闸**残留算失败：事件/体液是软闸，模型写不出也放行（交付前 audit.gaps 留痕）。
    if hard:
        remaining = [issue for slot in hard for issue in slot["issues"]]
        tail = f"；纠正补写失败：{patch_error}" if patch_error else ""
        raise MossLayoutFailed(
            "官方布局与 WD14 标签冲突（纠正重试后仍存在）：" + "；".join(remaining[:6]) + tail)
    retried["_warnings"] = scene_warnings(retried, scene)
    return retried
