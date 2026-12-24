"""全局模式离线分镜模拟（2026-11-09）。

不提交 ComfyUI；默认也不调 LLM。用生产同款 `shot_plan.build_shot_plan` +
`video_prompt.build_video_request` 把一段剧情拆成镜头清单、图片/视频提示词与时长预算，
供实机（租显卡）前先核对「拆了几张图、几支视频、哪些硬切、哪些运镜」。

三种输入：
  ① 默认：内置演示剧情 + 手工锚点（完全离线，零成本）；
  ② `--chat <chat.json>` + `--judge`：从真实作品对话取一段正文，用**生产判据 LLM**
     现场判定锚点（含 shot_type / transition_desc），再走同一套编译；
  ③ `--chat ... --anchors <anchors.json>`：正文取自作品，锚点来自文件（复跑/对标用）。

可选 `--profile-llm`：图片提示词也走生产 Profile LLM（每镜一次调用）；默认用
`deterministic_fallback` 样本，只验证结构不验证文风。

用法（backend 目录）：
  .venv/Scripts/python scripts/probe_shot_plan.py --total 30
  .venv/Scripts/python scripts/probe_shot_plan.py --chat ../userdata/pictures/<作品>/<子库>/chat.json \
      --judge --batch 6 --total 30
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.services import (  # noqa: E402
    agency_scene_comfy, character_state_card, image_prompt_extract, image_prompt_profiles,
    prompt_clean,
    illustration_prompt_store, llm, repo_meta, scene_card_llm, scene_illustration,
    scene_reference, shot_plan, shot_reliability, video_prompt,
)

# ── 演示剧情（判据 LLM 真实运行时由正文自动选锚点；这里手工给出等价输出）─────────
DEMO_TEXT = """\
雨夜，老面馆的玻璃门上水珠连成线。林屿收起伞，抖落肩上的雨，推门进来。

纪含章坐在靠窗的位子，抬头看他，把桌上那碗热汤往对面推了推。

苏绾从后厨端出一碟卤味，笑着放在两人中间。

三人碰杯，汤面腾起白汽，暖黄的灯把他们的影子叠在一起。

镜头一转，凌晨的巷口，雨停了。林屿把外套披在纪含章肩上，苏绾站在几步外。

三人并肩走进薄雾。"""

DEMO_ANCHORS = [
    {
        "anchor": "林屿收起伞，抖落肩上的雨，推门进来。",
        "shot_type": "move",
        "transition_desc": (
            "镜头从门外雨幕中的中景跟随林屿进门：他收伞时伞尖的水珠甩向画面左下，"
            "机位随他前移越过门框，玻璃上的雨痕在前景流过，最后停在桌边，"
            "把纪含章抬头的动作带进同一景深——全片一条连续前移，不切轴、不换镜。"
        ),
        "original_index": 0,
    },
    {
        "anchor": "纪含章坐在靠窗的位子，抬头看他，把桌上那碗热汤往对面推了推。",
        "shot_type": "cut",
        "transition_desc": "",
        "original_index": 1,
    },
    {
        "anchor": "苏绾从后厨端出一碟卤味，笑着放在两人中间。",
        "shot_type": "cut",
        "transition_desc": "",
        "original_index": 2,
    },
    {
        "anchor": "三人碰杯，汤面腾起白汽，暖黄的灯把他们的影子叠在一起。",
        "shot_type": "cut",
        "transition_desc": "",
        "original_index": 3,
    },
    {
        "anchor": "镜头一转，凌晨的巷口，雨停了。",
        "shot_type": "move",
        "transition_desc": (
            "镜头从面馆暖黄内景向外拉出，穿过玻璃水珠与门框，落到凌晨巷口；"
            "湿漉漉的地面反光逐渐占据下半画面。"
        ),
        "original_index": 4,
    },
    {
        "anchor": "三人并肩走进薄雾。",
        "shot_type": "move_single",
        "transition_desc": (
            "镜头从三人背后缓慢拉远并升高：水洼倒影先入画，薄雾一点点柔化人物轮廓，"
            "巷道尽头留白扩大——全片一条连续后拉，不切、不摇回。"
        ),
        "original_index": 5,
    },
]

# 视频画幅单一真源（2026-11-13 收口）：H3 首帧模板是 9:16 竖屏，与
# `_tmp/enrich_beats_local.py` 的默认 864x1536 同源。11-12 新批曾因 simulate() 里
# video_config 硬写 1280x720 而整批 16:9，与 11-11 的 30 镜 9:16 定稿冲突。
# 宽屏只作显式对比：`--video-size 1280x720` 或直接改本模块变量，不得改默认值。
# ⚠ BASE_SPEC["aspect_ratio"] 是**图片侧**画幅证据字段，与这里两路未收口
#   （第 79 刀已知技术债）：shot 模式不读它，climax 的机位契约才读。本刀只收口视频侧。
VIDEO_SIZE = "864x1536"

BASE_SPEC = {
    "appearance": "林屿(深灰风衣+黑伞)、纪含章(米色针织开衫)、苏绾(墨绿围裙+短发)",
    "wardrobe": "雨夜日常私服",
    "locale": "老面馆内景，暖黄吊灯/玻璃水珠/木质吧台",
    "actors": ["林屿", "纪含章", "苏绾"],
    "rating": "sfw",
    "aspect_ratio": "16:9",
    "motion": 3,
    "composition": "三人中景",
    "camera": "固定机位",
}

# 模拟提取层（生产由 `_extract_video_action_plan` 一次 LLM 产出；这里手工给出等价动作流）。
DEMO_ACTIONS = {
    "林屿收起伞，抖落肩上的雨，推门进来。": [
        {"beat": "收伞", "desc": "林屿在门口收拢黑伞，伞尖的水珠甩向画面左下"},
        {"beat": "进门", "desc": "他抖落肩上的雨珠，推门跨过门槛，暖黄灯光落在他侧脸"},
        {"beat": "抬眼", "desc": "他抬眼看向窗边，脚步停在桌沿外半步"},
    ],
    "纪含章坐在靠窗的位子，抬头看他，把桌上那碗热汤往对面推了推。": [
        {"beat": "抬头", "desc": "纪含章从汤面白汽后抬起头，视线越过桌沿落在林屿脸上"},
        {"beat": "推碗", "desc": "她把手边的汤碗向对面推，碗底在木桌上滑出半寸，白汽随之倾斜"},
        {"beat": "停手", "desc": "她的指尖在碗沿停住，嘴角带一点笑，等林屿落座"},
    ],
    "苏绾从后厨端出一碟卤味，笑着放在两人中间。": [
        {"beat": "端碟", "desc": "苏绾从后厨门帘后走出，双手端着一碟卤味"},
        {"beat": "放碟", "desc": "她把碟子放在两人中间，碟底轻碰桌面"},
        {"beat": "笑", "desc": "她直起身，笑着在两人之间坐下"},
    ],
    "三人碰杯，汤面腾起白汽，暖黄的灯把他们的影子叠在一起。": [
        {"beat": "举杯", "desc": "三人同时举起手边的杯子，杯沿向桌面中央靠拢"},
        {"beat": "碰杯", "desc": "三只杯轻轻相碰，汤面腾起一股白汽"},
        {"beat": "叠影", "desc": "暖黄吊灯把三人的影子在墙上叠成一片，动作缓缓定住"},
    ],
    "镜头一转，凌晨的巷口，雨停了。": [
        {"beat": "披衣", "desc": "林屿把深灰风衣披到纪含章肩上，手指在她领口停了一下"},
        {"beat": "站定", "desc": "苏绾在几步外收拢黑伞，伞尖的水滴落在水洼里"},
        {"beat": "回望", "desc": "两人回头看向她，巷口的路灯把三道影子拉长"},
    ],
    "三人并肩走进薄雾。": [
        {"beat": "并肩", "desc": "三人并肩向巷子深处走，脚步节奏一致"},
        {"beat": "入雾", "desc": "薄雾从脚下漫上来，逐渐吞掉三人的轮廓"},
        {"beat": "留白", "desc": "巷道尽头只剩路灯光晕，人影几乎融进雾里"},
    ],
}


# ── 输入：作品正文 / 锚点 / 判据 ──────────────────────────────────────────────
def _parse_status_block(raw_text: str) -> dict[str, str]:
    """取最后一段 `<status>` 的 `[键] 值`（在场/地点/衣着…）——生产 sig 的同源快照。"""
    blocks = re.findall(r"<status>(.*?)</status>", raw_text or "", re.S)
    if not blocks:
        return {}
    out: dict[str, str] = {}
    for line in blocks[-1].splitlines():
        hit = re.match(r"\s*\[([^\]]+)\]\s*(.+)", line)
        if hit:
            out[hit.group(1).strip()] = hit.group(2).strip()
    return out


def load_chat_text(chat_path: str, message_id: str = "", chars: int = 1600) -> tuple[str, dict]:
    """从作品 chat.json 取一段可见正文（剥 think/illustration/status 等隐藏块）。"""
    raw = json.loads(Path(chat_path).read_text(encoding="utf-8"))
    messages = raw if isinstance(raw, list) else (raw.get("messages") or [])
    candidates = [m for m in messages if m.get("role") == "assistant" and m.get("text")]
    if not candidates:
        raise SystemExit(f"chat 里没有 assistant 正文：{chat_path}")
    if message_id:
        hit = next((m for m in candidates if m.get("id") == message_id), None)
        if hit is None:
            raise SystemExit(f"找不到消息 id={message_id}")
        picked = hit
    else:
        picked = max(candidates, key=lambda m: len(
            image_prompt_extract.visible_narrative_text(m.get("text") or "")))
    visible = image_prompt_extract.visible_narrative_text(picked.get("text") or "").strip()
    # 截断优先落在段落边界，避免把句子劈开
    if chars > 0 and len(visible) > chars:
        cut = visible.rfind("\n\n", 0, chars)
        visible = visible[:cut if cut > chars // 2 else chars].strip()
    meta = {
        "message_id": picked.get("id"), "chars": len(visible), "source": chat_path,
        "status": _parse_status_block(picked.get("text") or ""),
    }
    return visible, meta


def _split_top_level(value: str) -> list[str]:
    """按 `；;、` 切分，但忽略括号内的分隔符（[在场] 括号里常写「若干，端奶瓶、拉裙摆」）。"""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for char in value:
        if char in "（(":
            depth += 1
        elif char in "）)":
            depth = max(0, depth - 1)
        if char in "；;、" and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(char)
    parts.append("".join(buf))
    return [part.strip() for part in parts if part.strip()]


def spec_from_status(status: dict[str, str], base: dict) -> dict:
    """把 `<status>` 的在场/地点/衣着落成 scene_spec 样本（生产由 sig + 世界书组装）。"""
    spec = dict(base)
    present = status.get("在场") or ""
    actors: list[str] = []
    for clause in _split_top_level(present):
        clause = clause.strip()
        if not clause:
            continue
        name = re.split(r"[（(]", clause)[0].strip()
        name = re.sub(r"(若干|们|等)$", "", name).strip()
        if not name or name in ("我", "玩家", "{{user}}") or name in actors:
            continue
        actors.append(name)
    # 第 115 刀：① 物件/群像（蛮啾若干）不进人物槽——人物槽只收人物，画面内容由
    # 叙事承担；② appearance 不再写名字串（旧实现写「腓特烈、蛮啾」＝无事实的假数据），
    # 固定外貌由采集层（条目/表格/卡，`_collect_character_facts`）按真源填充；
    # ③ 叙事者真源取 `<status>` 玩家（2026-11-10 的按名剔除依赖它非空，漏传即失效）。
    actors = shot_plan.filter_person_subjects(actors)
    if actors:
        spec["actors"] = actors
    # ⛔ 真实会话必须清空演示 BASE_SPEC 的外貌/衣着（与 locale 同一清空锁，2026-11-09
    # 实锤）：演示数据覆盖真实作品 ⇒ 固定外貌由采集层（`_collect_character_facts`）填充。
    spec["appearance"] = ""
    narrator = str(status.get("玩家") or "").strip()
    if narrator:
        spec["narrator"] = narrator
    # 生产的所在键是 `[所在]`（见 agency_scene_state），`[地点]` 只作旧作品兼容。
    # 两者都没有时**必须清空**，不能沿用演示 BASE_SPEC 的「老面馆」——否则真实作品的
    # 场景事实会被假数据覆盖（2026-11-09 多文段实测）。
    locale = status.get("所在") or status.get("地点") or ""
    if locale:
        # `[所在]` 可能写成「礼堂→卧室」的转场链；图片/视频的单镜场景取**当前这一段**，
        # 与生产 `所在` 的单场景口径一致（整条链会把「卧室」混进礼堂画面）。
        spec["locale"] = re.split(r"[→>]", locale)[0].strip() or locale
    else:
        spec["locale"] = ""
    if status.get("衣着"):
        spec["wardrobe"] = status["衣着"]
    else:
        # 没有 `[衣着]` 行就不编：⛔ 不能把 `[在场]` 括号再塞进 wardrobe，
        # 否则 ③ 会输出「腓特烈（婚纱），腓特烈(婚纱)…」的重复（模拟实锤）。
        # 剧情服装状态走 `_collect_character_facts` 的在场服装分句 → wardrobe_by_actor。
        spec["wardrobe"] = ""
    return spec


def _collect_character_facts(repo_dir: Path, status: dict, base_spec: dict) -> dict:
    """外貌/服装多源采集（第 115 刀）：条目/表格 → 固定外貌；`<status>` → 剧情状态服装。

    与生产同真源（零 LLM、确定性）：
    - worldbook.json（仓库根/任意 SAVE 层，先到先得）→ `worldbook_store` 的
      条目匹配＋视觉候选抽取（`repo_visual_profiles` 的同源内件）；
    - tables.json（同上）→ `scene_illustration.supplement_actor_table_appearance`
      第三态融合（条目在前、表格补缺；表格行名吸附与 `filter_anchor_subjects` 同口径）；
    - `<status>[在场]` 括号里的**服装分句**按人归桶 ⇒ 剧情状态服装（正文当前位置 >
      延续状态 > 状态表 > 角色卡；本镜正文派生会在 simulate 里覆盖它）。

    缺源/坏源不阻断出图：appearance 留空由生产的 `appearance_missing_actors` 告警
    如实暴露；采集结果与来源诊断打到 stdout（探针口径）。
    """
    actors = [str(a).strip() for a in (base_spec.get("actors") or []) if str(a).strip()]
    narrator = str(base_spec.get("narrator") or status.get("玩家") or "").strip()
    status_wardrobe: dict[str, str] = {}
    clothing_cues = character_state_card._TEXT_CLOTHING_CUES
    for clause in _split_top_level(str(status.get("在场") or "")):
        clause = clause.strip()
        if not clause:
            continue
        name = re.split(r"[（(]", clause)[0].strip()
        name = re.sub(r"(若干|们|等)$", "", name).strip()
        bracket = re.search(r"[（(]([^）)]*)[）)]", clause)
        if not name or not bracket or not shot_plan.is_person_subject(name):
            continue
        clothing = "，".join(
            part.strip() for part in re.split(r"[，,]", bracket.group(1))
            if part.strip() and any(cue in part for cue in clothing_cues)
        )
        if clothing:
            status_wardrobe[name] = prompt_clean.resolve_card_macros(
                clothing, user_name=narrator, char_name=name)
    if not actors:
        return status_wardrobe
    appearance_lines: list[str] = []
    try:
        from app.services import worldbook_edit, worldbook_store
        for wb in [repo_dir / "worldbook.json", *sorted(repo_dir.glob("SAVE*/worldbook.json"))]:
            if appearance_lines or not wb.is_file():
                continue
            book = json.loads(wb.read_text(encoding="utf-8"))
            entries = worldbook_edit.list_entries(book)
            for actor in actors:
                hits = [it for it in entries if worldbook_store._entry_matches(it, actor)]
                candidate = "\n".join(
                    str(worldbook_store._visual_profile_candidate(it) or "")
                    for it in hits
                ).strip()
                if not candidate:
                    continue
                # 第 120 刀：角色卡宏（{{user}}/{{char}}）先解析成真实称呼——
                # 原样进提示词会触发第 67 刀花括号闸 ⇒ 整稿判空（真机 18/19 镜空稿实锤）。
                candidate = prompt_clean.resolve_card_macros(
                    candidate, user_name=narrator, char_name=actor)
                # 候选自带段落头（「腓特烈大帝：【外貌】…」）⇒ 不重复前置角色名。
                if scene_illustration._APPEARANCE_HEAD_RE.match(candidate):
                    appearance_lines.append(candidate)
                else:
                    appearance_lines.append(f"{actor}：{candidate}")
    except Exception as exc:  # noqa: BLE001 缺源不阻断
        print(f"条目采集降级：{type(exc).__name__}: {exc}", flush=True)
    tables: list = []
    try:
        for tb in [repo_dir / "tables.json", *sorted(repo_dir.glob("SAVE*/tables.json"))]:
            if tables or not tb.is_file():
                continue
            data = json.loads(tb.read_text(encoding="utf-8"))
            loaded = data.get("tables") if isinstance(data, dict) else data
            if isinstance(loaded, list):
                tables = loaded
    except Exception as exc:  # noqa: BLE001 缺源不阻断
        print(f"表格采集降级：{type(exc).__name__}: {exc}", flush=True)
    merged = scene_illustration.supplement_actor_table_appearance(
        "\n".join(appearance_lines), actors, tables,
    )
    if merged.strip():
        base_spec["appearance"] = merged
        sources = scene_illustration.actor_appearance_sources(merged, actors, tables)
        print(f"外貌采集（第三态来源）：{json.dumps(sources, ensure_ascii=False)}", flush=True)
    else:
        print(
            "外貌采集：条目/表格均无固定外貌（缺源不阻断，"
            "appearance_missing 走生产告警口径）", flush=True,
        )
    return status_wardrobe


def _chat_model() -> tuple[str, str, str, str]:
    """读用户设置里的当前对话模型与代理（不回显 key）。缺失 ⇒ 抛错，绝不静默换模型。"""
    state = repo_meta.load_user_state()
    settings = state.get("settings") if isinstance(state, dict) else None
    if not isinstance(settings, dict):
        raise SystemExit("读不到 user_state.settings")
    models = settings.get("chatModels") or []
    active_id = settings.get("activeChatModelId")
    picked = next((m for m in models if m.get("id") == active_id), None)
    if not picked:
        picked = next((m for m in models if m.get("apiKey")), None)
    if not picked:
        raise SystemExit("没有可用的对话模型（chatModels 里没有带 key 的条目）")
    base = str(picked.get("baseUrl") or "").strip()
    key = str(picked.get("apiKey") or "").strip()
    model = str(picked.get("modelName") or "").strip()
    if not (base and key and model):
        raise SystemExit("对话模型配置不完整（baseUrl/apiKey/modelName）")
    proxy = ""
    if settings.get("proxyEnabled"):
        source = str(settings.get("systemProxySource") or "")
        proxy = str(
            (settings.get("systemProxyUrl") if source == "system" else "")
            or settings.get("proxyUrl") or ""
        ).strip()
    return base, key, model, proxy


_RUNTIME_LLM = {"mode": "mock", "ollama_model": "gemma4:latest"}


def _ollama_chat_model(model_name: str) -> tuple[str, str, str, str]:
    """本机 Ollama（项目支持的本机模型链路）：0 费用，不走付费 key。"""
    return "http://127.0.0.1:11434/v1", "ollama", model_name, ""


def _paragraph_list(text: str) -> list[str]:
    import re as _re
    return [part.strip() for part in _re.split(r"\n\s*\n", text) if part.strip()]


def _grams(value: str) -> set[str]:
    import re as _re
    clean = _re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", value)
    return {clean[index:index + 2] for index in range(max(0, len(clean) - 1))}


def _anchor_corpus(anchors: list[dict]) -> str:
    parts: list[str] = []
    for anchor in anchors:
        for key in ("anchor", "composition", "framing", "camera_motion",
                    "subject_motion", "sound_cue"):
            parts.append(str(anchor.get(key) or ""))
        for beat in anchor.get("video_beats") or []:
            if not isinstance(beat, dict):
                continue
            for key in ("framing", "camera_motion", "subject_motion", "description", "sound_cue"):
                parts.append(str(beat.get(key) or ""))
    return "".join(parts)


def _paragraph_scores(text: str, anchors: list[dict]) -> list[float]:
    """逐段 2-gram 覆盖率：只算结构，不打印/阅读正文。"""
    corpus = _grams(_anchor_corpus(anchors))
    scores: list[float] = []
    for paragraph in _paragraph_list(text):
        grams = _grams(paragraph)
        scores.append(round(len(grams & corpus) / len(grams), 2) if grams else 1.0)
    return scores


def _gap_groups(scores: list[float], threshold: float = 0.35) -> list[list[int]]:
    groups: list[list[int]] = []
    current: list[int] = []
    for index, score in enumerate(scores):
        if score < threshold:
            current.append(index)
        elif current:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


LOCALE_SYSTEM = "你是场记。只回答镜头所在地点（2–12 字），不要解释、不要引号。"


def _extract_shot_locale(
    text: str, anchor: str, base: str, key: str, model: str, proxy: str,
) -> str:
    """专用 locale 小调用：只问「这个镜头开始时在哪」，避免全局结尾场景污染每镜。"""
    pos = text.find(anchor)
    window = text[max(0, pos - 80):pos + len(anchor) + 220] if pos >= 0 else anchor
    user = (
        f"镜头起始句：{anchor}\n"
        f"随后画面：{window}\n"
        "只回答这个镜头开始时所在的地点（2–12 字），不要解释。"
    )
    raw = llm.chat(
        base, key, model, LOCALE_SYSTEM, user,
        temperature=0.0, timeout=30.0, proxy="",
    )
    text_value = (raw or "").strip()
    line = text_value.splitlines()[0].strip() if text_value else ""
    line = line.strip("「」“”\"'。 ")
    line = re.sub(r"^地点[:：]", "", line).strip()
    if not line or len(line) > 20 or any(
        word in line for word in ("无法", "未知", "未提及", "不知道")
    ):
        return ""
    return line


def _mock_judge_raw(path: str) -> tuple[str, str, str, str, str, dict]:
    """离线 mock：不发网络请求。用已有 anchors JSON 模拟「502 重试 + 截断续写」。"""
    fixture = Path(path) if path else Path(r"..\_tmp\review_lingxiao_locale.json")
    if not fixture.exists():
        raise SystemExit(f"mock 锚点文件不存在：{fixture}（用 --mock-anchors 指定）")
    data = json.loads(fixture.read_text(encoding="utf-8"))
    anchors = data.get("anchors") or []
    if not anchors:
        raise SystemExit("mock 锚点为空：请指定含 anchors 的 JSON")
    payload = json.dumps({"anchors": anchors}, ensure_ascii=False)
    state = {"calls": 0, "retries": 0, "continuations": 0}

    def fake_call() -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            # 第一次模拟上游 502，验证退避重试。
            raise RuntimeError("502 upstream timeout（mock）")
        # 第二次返回半截 JSON，验证截断续写。
        return payload[:max(1, len(payload) // 2)]

    def continue_fn(partial: str) -> str:
        state["continuations"] += 1
        return payload[len(partial):]

    raw = shot_reliability.call_with_retry(
        fake_call, attempts=3, backoff=(0.0, 0.0, 0.0),
        on_retry=lambda _n, _exc: state.__setitem__("retries", state["retries"] + 1),
    )
    raw = shot_reliability.complete_json(raw, continue_fn, max_attempts=3)
    return raw, "mock", "", "", "", state


def judge_anchors(
    text: str, *, batch: int, actors: list[str], proxy_override: str = "",
    viewpoint: str = "", preset_dir: str = "", preset_name: str = "",
    mode: str = "generation", llm_mode: str = "mock", mock_anchors_path: str = "",
    ollama_model: str = "gemma4:latest",
    checkpoint_path: str = "", fresh: bool = False,
) -> tuple[list[dict], dict]:
    """跑判据 LLM（生成型/分析型）或离线 mock，返回锚点与诊断。

    `checkpoint_path` 注入时：生成型补段每批落盘锚点＋覆盖账本＋正文指纹；
    同正文重跑自动读断点续跑（跳过首遍与已覆盖段），`fresh=True` 强制全新。
    """
    checkpoint_file = Path(checkpoint_path) if checkpoint_path else None
    resume_state = None
    if checkpoint_file is not None and not fresh and checkpoint_file.is_file():
        try:
            resume_state = scene_illustration.load_storyboard_checkpoint(
                text, json.loads(checkpoint_file.read_text(encoding="utf-8")),
            )
        except (OSError, ValueError):
            resume_state = None
    mock_state: dict = {}
    preset_status = "none"
    preset_delivered = False
    if llm_mode == "mock":
        # 默认离线：不发任何网络请求。用已有 anchors JSON 模拟一次 502 + 一次截断续写。
        raw, model, base, key, proxy, mock_state = _mock_judge_raw(mock_anchors_path)
        if resume_state is not None:
            raw = ""
        preset_name = "mock"
        mode_effective = "generation"
        system = ""
        viewpoint_hint = ""
        gap_enabled = False
        locale_enabled = False
    else:
        rubric = illustration_prompt_store.effective_climax_anchor_rubric()
        if not rubric:
            raise SystemExit("判据 rubric 为空")
        if llm_mode == "ollama":
            base, key, model, proxy = _ollama_chat_model(ollama_model)
        else:
            base, key, model, proxy = _chat_model()
        if proxy_override:
            proxy = proxy_override
        system = scene_illustration.anchor_intent_system(rubric, storyboard=True)
        if mode == "generation":
            # 生成型：先编剧任务，再用户判据与输出合同；不是「选一张图」的分析口吻。
            system = scene_illustration.STORYBOARD_GENERATION_PREAMBLE + system
        # A 方案（用户 2026-11-10 定案）：判据也带对话预设的防拦截上下文，
        # 与正常图片提示词链（`system_with_preset`）同口径；预设缺失时保持原 system。
        if preset_dir.strip() and preset_name.strip():
            preset_report: dict = {}
            system = image_prompt_profiles.system_with_preset(
                system,
                {"actors": actors, "appearance": "", "narrative": text[:2000]},
                preset_dir=preset_dir, preset_name=preset_name,
                task_label="内部分镜判据任务", head_only=False,
                report=preset_report,
            )
            # 第 126 刀：预设送达状态进判据诊断（trace/审阅页硬证据）。
            preset_status = preset_report.get("preset") or "none"
            preset_delivered = preset_status == "assembled"
            if not preset_delivered:
                print(f"⚠ 防拦截预设未送达（{preset_status}）——本跑按无预设口径归因",
                      flush=True)
        # 人称提示与生产同源（第一人称才注入；未指定时 user 消息不加该段）。
        from app.services import agency_illustration_actors
        viewpoint_hint = agency_illustration_actors._anchor_intent_viewpoint_hint(
            {"illustration_viewpoint": viewpoint},
        )
        user = "\n\n".join(part for part in (
            viewpoint_hint,
            f"在场角色：{'、'.join(actors)}" if actors else "",
            f"剧情正文（按自然段编号）：\n{scene_illustration.numbered_paragraphs(text)}" if mode == "generation"
            else f"剧情正文：\n{text}",
        ) if part)
        raw = ""
        if resume_state is None:
            raw = shot_reliability.chat_json(
                lambda prompt: llm.chat(
                    base, key, model, system, prompt,
                    temperature=0.2,
                    timeout=300.0 if llm_mode == "ollama" else (180.0 if mode == "generation" else 90.0),
                    proxy=proxy,
                ),
                user,
            )
        mode_effective = mode
        gap_enabled = mode == "generation"
        locale_enabled = True
    if resume_state is not None:
        items = [dict(item) for item in resume_state["anchors"]]
        raw_head = str(resume_state.get("raw_head") or "")
        raw_total = int(resume_state.get("raw_total") or 0)
    else:
        items = scene_illustration.dedupe_anchor_intents(
            scene_illustration.parse_anchor_intents(raw or ""), text,
        )
        raw_head = (raw or "")[:300]
        raw_total = len(raw or "")
    items = [dict(item, original_index=index) for index, item in enumerate(items)]
    if mode_effective != "generation":
        # ⚠ 生成型不能再按 score>0 过滤：非高潮段（环境/过程/性描写）本来就低分，
        # 过滤掉就等于跳过整段——这正是「逐段覆盖」漏段的主因。
        items = [item for item in items if int(item.get("score") or 0) > 0]

    gap_passes = 0
    if gap_enabled:
        # 覆盖账本补段：属主在 scene_illustration（第 113 刀下沉），这里只注入调用。
        def _gap_chat(prompt: str) -> str:
            nonlocal raw_total
            raw_gap = shot_reliability.chat_json(
                lambda gap_prompt: llm.chat(
                    base, key, model, system, gap_prompt,
                    temperature=0.2,
                    timeout=300.0 if llm_mode == "ollama" else 180.0,
                    proxy=proxy,
                ),
                prompt,
            )
            raw_total += len(raw_gap or "")
            return raw_gap or ""

        def _checkpoint(state: dict) -> None:
            if checkpoint_file is None:
                return
            payload = dict(state)
            payload["raw_total"] = raw_total
            payload["raw_head"] = raw_head
            checkpoint_file.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
            )

        items, gap_diag = scene_illustration.fill_storyboard_gaps(
            text, items, chat=_gap_chat, viewpoint_hint=viewpoint_hint,
            checkpoint=_checkpoint if checkpoint_file is not None else None,
            resume=resume_state,
        )
        gap_passes = int(gap_diag.get("gap_passes") or 0)

    # 全文覆盖：generation 模式不设 12 镜上限（0=不抽样）；显式 batch>0 才封顶。
    items = scene_illustration.coverage_anchor_intents(
        items, batch if batch > 0 else 0,
    )
    coverage = scene_illustration.paragraph_coverage(text, items)
    # 专用 locale 小调用：判据常把 locale 留空，逐镜只问地点（不读正文、不打印）。
    locale_calls = 0
    if mode_effective == "generation" and locale_enabled:
        for item in items:
            if str(item.get("locale") or "").strip():
                continue
            try:
                shot_locale = _extract_shot_locale(
                    text, str(item.get("anchor") or ""), base, key, model, proxy,
                )
            except Exception:  # noqa: BLE001 — 地点识别失败不得打断分镜
                shot_locale = ""
            locale_calls += 1
            if shot_locale:
                item["locale"] = shot_locale
    diag = {
        "model": model,
        "preset": preset_name,
        "preset_status": preset_status,
        "preset_delivered": preset_delivered,
        "mode": "mock" if llm_mode == "mock" else mode,
        "mock_calls": int(mock_state.get("calls") or 0),
        "mock_retries": int(mock_state.get("retries") or 0),
        "mock_continuations": int(mock_state.get("continuations") or 0),
        "cost_cny": 0 if llm_mode == "mock" else None,
        "raw_chars": raw_total,
        "raw_head": raw_head,
        "anchor_count": len(items),
        "gap_passes": gap_passes,
        "locale_calls": locale_calls,
        "resumed": resume_state is not None,
        "checkpoint": str(checkpoint_file) if checkpoint_file is not None else "",
        # 覆盖账本（段号级）；旧 2-gram 分数另存，便于对照。
        "coverage": coverage,
        "paragraph_scores": _paragraph_scores(text, items),
        "scores": [int(item.get("score") or 0) for item in items],
    }
    return items, diag


def _scoped_appearance(base_spec: dict, names: list[str]) -> str:
    """从基础外貌串按角色名拆出本镜外貌；拆不出就空（不把别人的卡面塞进来）。

    基础串有两种格式：`示例角色乙：…\\n示例角色甲：…`（逐角色段落）与 `黑桃、苹果、你`
    （只是名单）。后者不是外貌，必须先识别掉；其余交给 `_appearance_by_actor`
    按名字拆（`腓特烈大帝` 也能归到配置名 `腓特烈`）。
    """
    appearance = str(base_spec.get("appearance") or "")
    roster = {str(name).strip() for name in (base_spec.get("actors") or [])}
    listed = [part.strip() for part in re.split(r"[、,，]", appearance) if part.strip()]
    if listed and all(part in roster for part in listed):
        return ""
    mapped = video_prompt._appearance_by_actor(appearance, names) if names else {}
    return "\n".join(f"{name}：{mapped[name]}" for name in names if mapped.get(name))


def _spec_for(
    item: shot_plan.ShotPlanItem, anchor: dict, narrative: str, base_spec: dict,
    wardrobe_by_actor: dict[str, str] | None = None,
) -> dict:
    """按锚点的 subjects 收窄在场角色（生产 `subjects_override` 同口径）。"""
    scene_anchor = str(item.scene_anchor or anchor.get("scene_anchor") or "").strip()
    spec = {
        **base_spec,
        "narrative": narrative,
        "shot_duration_s": item.duration_s,
        "shot_narrative": narrative,
        "action_sequence": DEMO_ACTIONS.get(item.start_anchor, []),
        "shot_framing": item.framing,
        "shot_camera_motion": item.camera_motion,
        "shot_subject_motion": item.subject_motion,
        "shot_sound_cue": item.sound_cue,
        # 图片相对本镜的位置（start/mid/end）：中段/尾帧必须在视频提示词里交代清楚。
        "shot_image_timing": item.image_timing,
        # 图片对应的**具体秒数**（用户 2026-11-10：必须交代图片在本镜第几秒）。
        "image_time_s": item.image_time_s,
        # 每镜地点：优先判据给的 locale，空则回落全局（用户实锤：全局会把结尾卧房带进剑场）。
        "locale": item.locale or base_spec.get("locale") or "",
        # 关键帧内部时间轴：近景/硬切不再单独出图。
        "shot_video_beats": item.video_beats,
        # 全自动连续锚点：同场景空间地标 + 同角色服装（由 shot_plan 从正文/状态块派生）。
        "scene_anchor": scene_anchor,
    }
    known = set(base_spec.get("actors") or [])
    subjects = [str(name).strip() for name in (anchor.get("subjects") or [])]
    scoped = [name for name in subjects if name in known]
    # 空 subjects 只决定图片环境载荷，不把锚点镜型改写成 establish。
    environment_frame = (
        item.shot_type == "establish"
        or ("subjects" in anchor and not subjects)
    )
    # T171（2026-11-24）：取材窗口进数据层 —— 图片与视频节拍同源同界。
    spec["frame_scope"] = shot_plan.frame_scope_for_item(item)
    selected_beat = shot_plan.image_beat(item) or {}
    mid_reference = item.image_source is not None and item.image_time_s > 0
    viewpoint_value = str(base_spec.get("viewpoint") or "")
    if item.initial_frame or item.image_source is not None:
        viewpoint_value = "first_person" if selected_beat.get("viewpoint") == "pov" else "third_person"
        spec["viewpoint"] = viewpoint_value
        spec["initial_frame"] = not mid_reference
    if environment_frame:
        # T174-3（2026-11-25）：本刀**只放宽判定**——`_PERSON_SIGNAL_RE` 里混进的作品专名
        # 已移除，纯环境锚点不再被群演/吉祥物名误判成「有人物」。
        # ⚠ 清空规则本身**保持条件式**：2026-11-11 用户定案「锚点点名了角色 ⇒ 不是纯环境镜，
        #   人物槽位照旧保留」（否则只剩 A woman，条目设定全丢）。
        # 🔴 遗留不一致（本刀**不动**，谁为准未定）：生产 `_environment_scene_spec` 是
        #   **无条件**清主要角色/外貌，与这里条件式口径不同。改成哪一边都会动既有行为，
        #   需要单独定案，⛔ 不要顺手统一。
        environment_only = (
            ("subjects" in anchor and not subjects)
            or shot_plan.environment_only_establish(
                item.shot_type, str(item.start_anchor or ""))
        )
        if environment_only:
            scoped = []
        spec.update({
            "establish": True,
            "actors": scoped,
            "appearance": _scoped_appearance(base_spec, scoped),
            "wardrobe": str(base_spec.get("wardrobe") or "") if scoped else "",
            "composition": item.framing or "远景/环境空镜",
        })
        if item.camera_motion:
            spec["camera"] = item.camera_motion
        spec["wardrobe_anchor"] = ""
        if environment_only:
            spec["subjects"] = []
            spec["frame_subjects"] = []
            spec["establish_environment_only"] = True
        # 第 119 刀：环境镜同样透传判据英文事实（环境/光线/挂饰类可见事实）。
        spec["image_facts"] = [
            str(item).strip() for item in (anchor.get("image_facts") or [])
            if str(item).strip()
        ]
        if mid_reference:
            spec["composition"] = selected_beat.get("framing") or spec.get("composition")
            if selected_beat.get("camera_position"):
                spec["camera_position"] = selected_beat["camera_position"]
        return spec
    if subjects:
        # 锚点点名谁，本镜主体就是谁：未进配置的角色（红发的女人/孩子们/蛮啾）保留原名，
        # ⛔ 不能回退成整本角色配置——否则画面会被替换成配置名单里的主角团，锚点人物消失
        # （2026-11-11 审稿实锤：短开场镜2 锚点是「红发的女人」，提示词却写黑桃/苹果/你）。
        spec["actors"] = subjects
        spec["appearance"] = _scoped_appearance(base_spec, scoped)
        if not scoped:
            # 没有条目外貌可继承：交给正文/状态事实，别把配置名单的卡面塞给锚点人物。
            spec["wardrobe"] = ""
    # 图片锁在视频第 N 秒：那一拍的景别才是本帧构图（与生产 build_shot_requests 同口径）。
    # 同景别的措辞细化不覆盖（`image_beat_framing` 只在核心景别不同时返回）。
    beat_framing = shot_plan.image_beat_framing(item)
    resolved_framing = beat_framing or item.framing
    if resolved_framing:
        spec["composition"] = resolved_framing
    if item.camera_motion:
        spec["camera"] = item.camera_motion
    # 第 146 刀生产口径对齐（2026-11-24 实测补）：图片编译只拿到 `viewpoint` 却拿不到
    # **这一拍的叙事者眼位** ⇒ Profile 只能自己猜机位（真机 -13-2 成图变第三人称侧视）。
    # 生产 `build_shot_requests` 把该拍 `camera_position` 原样下传（`agency_scene_comfy`
    # 的 `beat_camera`）；审阅链不传 ⇒ 同一段正文在这里看起来「POV 没落地」，
    # 而生产其实是好的。两链必须同源，否则审核结论会指错方向。
    if item.shot_type != "establish":
        beat_camera = str((shot_plan.image_beat(item) or {}).get("camera_position") or "").strip()
        if beat_camera:
            spec["camera_position"] = beat_camera
    # 第一人称：叙事者（本名＋元语言别名「叙事者/镜头角色/我/主角…」）＝镜头，
    # 不能出现在任何主体列表里（2026-11-10 用户实锤：「主人公的肩入画」）。
    # 第 115 刀改走与生产同口径的**别名剔除**——判据把叙事者写成「叙事者/镜头角色」
    # 时，旧的按名精确剔除剔不掉 ⇒ 叙事者全出镜。第三人称/未指明 ⇒ 原样保留。
        if item.image_time_s > 0:
            spec["reference_frame_only"] = True
    if viewpoint_value == "first_person":
        narrator = str(base_spec.get("narrator") or "").strip()
        for key in ("actors", "subjects", "frame_subjects"):
            value = spec.get(key)
            if isinstance(value, list):
                spec[key] = shot_plan.filter_narrator_subjects(
                    value, narrator=narrator, viewpoint=viewpoint_value,
                )
    # 第 115 刀：物件/群像（戒指/蛮啾）不进图片主体槽——人物槽只收人物；
    # 画面内容由叙事与分镜拍承担（蛮啾挂花/司仪念词都还在叙事里）。
    for key in ("actors", "subjects", "frame_subjects"):
        value = spec.get(key)
        if isinstance(value, list):
            spec[key] = shot_plan.filter_person_subjects(value)
    # 第 119 刀：判据直出的英文可见事实＝内容段事实主路径（词汇无关），逐镜透传。
    spec["image_facts"] = [
        str(item).strip() for item in (anchor.get("image_facts") or [])
        if str(item).strip()
    ]
    # 第一人称画面事实筛分（与生产 `build_shot_requests` 同一个纯函数）：审阅稿此前
    # 跳过这一步 ⇒ 生产已按取景上限剔掉的部位/衣物（如全身跟拍镜里的白丝袜）在审阅里
    # 还留着，两边看起来不是同一条链（2026-11-13 用户实锤）。第三人称 ⇒ applied=False ⇒ 不动。
    verdict = image_prompt_profiles.first_person_frame_filter(spec)
    if verdict["applied"]:
        spec["appearance"] = verdict["appearance"]
        spec["wardrobe"] = verdict["wardrobe"]
    spec["wardrobe_anchor"] = shot_plan.wardrobe_anchor_for(
        [str(name) for name in (spec.get("actors") or []) if str(name).strip()],
        wardrobe_by_actor,
    )
    # 第 111 刀（与生产 build_shot_requests 同一纯函数）：状态服装在场 ⇒ 卡服装分句
    # 剔除，审阅稿与生产同口径，不再两套衣服融合。
    if spec["wardrobe_anchor"]:
        spec["appearance"] = character_state_card.strip_card_wardrobe_when_state_present(
            str(spec.get("appearance") or ""), spec["wardrobe_anchor"],
        )
    return spec


def _window(text: str, item: shot_plan.ShotPlanItem, nxt: shot_plan.ShotPlanItem | None) -> str:
    """该镜在正文里的窗口文本（图片/视频共用同一段叙事）。"""
    start = item.start_offset
    if start is None:
        return item.start_anchor
    end = item.end_offset if item.shot_type == "move" else (
        nxt.start_offset if nxt is not None and nxt.start_offset is not None else len(text)
    )
    return (text[start:end] if end is not None else text[start:]).strip()


def _llm_generate_text(proxy_override: str = "") -> callable:
    if _RUNTIME_LLM["mode"] == "ollama":
        base, key, model, proxy = _ollama_chat_model(str(_RUNTIME_LLM["ollama_model"]))
        timeout = 300.0
    else:
        base, key, model, proxy = _chat_model()
        timeout = 120.0
    if proxy_override:
        proxy = proxy_override

    def generate_text(system: str, user: str) -> str:
        return llm.chat(
            base, key, model, system, user, temperature=0.4, timeout=timeout, proxy=proxy,
        )

    return generate_text


# 图片 Profile 只该看到「图片时刻」这一拍：beats / 主体运动 / 触发声属于视频，
# 传进图片模型会把整段 15s 的动作都画进首帧（2026-11-10 镜0 实锤）。
_IMAGE_SPEC_EXCLUDE = (
    "shot_video_beats", "shot_subject_motion", "shot_sound_cue",
    "shot_framing", "shot_camera_motion", "shot_narrative", "role_refs",
)


def _image_prompt_spec(spec: dict) -> dict:
    """与生产 `_wb_comfy_scene_spec` 同口径：图片只拿这一刻的叙事与画面事实。"""
    return {key: value for key, value in spec.items() if key not in _IMAGE_SPEC_EXCLUDE}


_ANIMA_SENTENCE_STARTS = (
    "the ", "a ", "an ", "she ", "he ", "her ", "his ", "in the ", "this ",
    "it ", "they ", "as ", "at ", "with ", "after ", "before ", "from ",
    "on ", "while ", "when ", "there ", "we ", "since ", "because ",
    "although ", "if ", "just ",
)
# 句子连接/介词/副词开头 ⇒ 是散文碎片，不是 tag。
_ANIMA_TAG_STOP_STARTS = (
    "and ", "or ", "but ", "that ", "which ", "who ", "of ", "to ", "for ",
    "by ", "into ", "over ", "under ", "is ", "are ", "was ", "were ",
    "gently ", "slowly ", "softly ", "slightly ", "almost ",
)
# 图片是单帧结果：过程 tag 不应留在首行（姿势 tag 如 standing/sitting 保留）。
_ANIMA_PROGRESSIVE_TAGS = frozenset({
    "walking", "entering", "turning", "reaching", "running", "moving",
    "approaching", "leaving", "standing up", "sitting down", "getting up",
})
# 模型偶尔把「负面提示词」整段写进正向 tags（真机复审：luoluo 镜4 首行混入
# cartoon/painting/blurry/out of focus…）。这些词在正向 tags 里只会压制画面。
_ANIMA_NEGATIVE_TAGS = frozenset({
    "cartoon", "drawing", "painting", "blurry", "out of focus", "lowres",
    "worst quality", "bad hands", "bad anatomy", "cropped at the bottom edge",
    "foreground objects blocking view", "deformed", "extra limbs", "mutated",
    "out of frame", "cropped", "low quality", "sketch", "watermark", "signature",
    "multiple people", "multiple characters", "looking at viewer", "narrator visible",
})


def _strip_prompt_scaffolding(text: str) -> str:
    """去掉模型稿的 markdown 小标题/负面提示词段（只删结构残渣，不改画面内容）。

    负面段按**行**切：模型有时把 `Negative Prompt:` 写在画面描述之前的同一行，
    整段切会把后面的正文一起吞掉（真机复审：凌霄镜1 只剩一行 tag，守卫无法重建）。
    """
    kept: list[str] = []
    for line in text.splitlines():
        kept.append(re.split(r"(?i)\bnegative prompt\s*[:：]", line, maxsplit=1)[0])
    cleaned = "\n".join(kept)
    cleaned = re.sub(r"\*{2,}\[[^\]]*\]\*{2,}", " ", cleaned)
    cleaned = re.sub(r"\[[A-Z][^\]\n]{0,40}\]", " ", cleaned)
    cleaned = re.sub(r"\*{2,}", "", cleaned)
    cleaned = re.sub(r"\(\s*\)", " ", cleaned)
    return cleaned


# 第 110 刀：管线机械保证 tag（65／108 刀冻结串）——不是模型句碎，格式归一不得吞。
# 真跑实锤：起点 tag 6 词 ⇒ 旧 guard 判「首行混散文」重建首行 ⇒ 按词数过滤把它自己吃掉。
_FP_MECHANICAL_TAGS = frozenset({
    image_prompt_profiles._FP_LIMB_ENTRY_TAG.lower(),
    image_prompt_profiles._FP_HAND_REACH_TAG.lower(),
})


def _anima_format_guard(prompt: str, rating: str = "sfw") -> tuple[str, bool]:
    """把模型稿强制回 anima 两行结构（只修格式，不改内容）。

    本机 gemma4 常把散文混进第一行、带 `****`/`**Prompt**`/空括号，甚至把同一段
    重复两遍（`kept_content` 会原样保留）。这里只做结构归一：
    第一行＝质量词 + 短 tag（过滤句子碎片），第二行＝最长的一段英文画面描述。
    返回 `(提示词, 是否修过)`；修不了就原样返回。
    """
    original = (prompt or "").strip()
    text = _strip_prompt_scaffolding(re.sub(r"\s+([.?!])", r"\1", original))
    if not text.strip():
        return prompt, False
    has_artifact = bool(re.search(r"\*{2,}|\(\s*\)|^\s*(?:Prompt|###|Scene)\b", original, re.M))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    first = lines[0] if lines else ""
    mixed_first = any(
        len(segment.split()) > 5
        and segment.strip().lower() not in _FP_MECHANICAL_TAGS
        for segment in first.split(",")
    )
    if not has_artifact and len(lines) >= 2 and not mixed_first:
        return text, text != original
    prose = max(
        (line for line in lines if re.search(r"[.?!]", line)),
        key=len, default="",
    )
    prose = prose.split("**Prompt**")[0]
    # 模型常在文段末尾再用反引号罗列一遍 tags（真机复审：凌霄镜1）；截到第一个反引号，
    # 避免「文段机械复述 tags」污染成图模型。
    prose = re.split(r"\s*`[^`\n]+`", prose)[0]
    prose = re.sub(r"\*{2,}", "", prose)
    prose = re.sub(r"\(\s*\)", "", prose)
    prose = re.sub(r"\s+", " ", prose).strip(" ,")
    if not prose or not re.search(r"[A-Za-z]{3}", prose):
        return prompt, False
    candidates: list[str] = []
    for line in lines:
        for segment in re.split(r",|\n", line):
            tag = segment.strip().strip("*_.`- ")
            tag = re.sub(r"\(\s*\)", "", tag).strip()
            if tag.lower() in _FP_MECHANICAL_TAGS:
                candidates.append(tag)
                continue
            if not tag or not tag.isascii() or len(tag) > 48 or len(tag.split()) > 5:
                continue
            low = tag.lower()
            if (re.search(r"[.!?;:]", tag) or low.startswith(_ANIMA_SENTENCE_STARTS)
                    or low.startswith(_ANIMA_TAG_STOP_STARTS)):
                continue
            if any(marker in low for marker in (
                "prompt", "****", "###", "scene block", "self-correction",
                "scene description", "style & tone", "check",
            )):
                continue
            # 模型把结构标签写进首行：`[Scene Description]`、`(Self-Correction...)` 一律不留在 tag。
            if re.search(r"[\[\]{}()]", tag):
                continue
            if low in _ANIMA_PROGRESSIVE_TAGS:
                continue
            if low in _ANIMA_NEGATIVE_TAGS:
                continue
            candidates.append(tag)
    tags = [
        tag.strip() for tag in image_prompt_profiles.anima_quality_tags(rating).split(",")
        if tag.strip()
    ]
    for tag in candidates:
        if tag.lower() not in {item.lower() for item in tags}:
            tags.append(tag)
    if len(tags) < 6:
        return prompt, False
    repaired = f"{', '.join(tags)}\n{prose}"
    # 已经就是规范两行 ⇒ 不算修过，避免把原稿标成修复稿。
    changed = repaired.strip() != text.strip()
    return repaired, changed


# 第 168 刀（P4 / 2026-11-24）：`_anima_format_guard` 是「tag 行 + 散文行」两行结构的守卫，
# **不是**全 profile 的通用格式归一口。moss / niji / natural_language 交付的是布局 JSON 或
# 分节散文，首行本来就不是 tag 行。
_ANIMA_FORMAT_GUARD_PROFILES = frozenset({"anima_tags", "krea2"})


def _format_guard_prompt(profile: str, prompt: str, rating: str = "sfw") -> tuple[str, bool]:
    """按 profile 决定是否过 `_anima_format_guard`（第 168 刀 · P4）。

    真机实锤（2026-11-24 链 1，`_tmp/wedding-chain1/plan.json`，13/13 镜）：`moss_caption` 的
    布局 JSON 被当成「首行混散文」的两行稿处理 ⇒
    ① 强行补一行 `masterpiece, best quality, score_7…`（生产 moss 没有这一行）；
    ② JSON 里的 bbox 坐标被当短 tag 捞进 tag 行（`360, 384, 240, 160`）；
    ③ `diagnostics.strategy`（moss 真实是 `direct` + `mode=layout_json`）被改写成
       `format_repair` ⇒ 由此得出的「moss 格式系统性不稳」整条结论是假的。

    ⚠ 跳过不是「放宽」：某 profile 真有格式问题，跳过只会把它**暴露**在审阅稿里——
      那正是审阅链要看见的东西，不要为了让报告好看往本名单里回填。
    """
    if str(profile or "").strip() not in _ANIMA_FORMAT_GUARD_PROFILES:
        return prompt, False
    return _anima_format_guard(prompt, rating)


def _resolve_generic_subjects(
    subjects: list[str] | tuple[str, ...] | None,
    text: str,
    configured: list[str],
    aliases: dict[str, list[str]] | None,
    *,
    story_text: str = "",
) -> list[str]:
    """把「她 / the primary adult character」这类泛称解析成配置角色。

    用户 2026-11-10：正文只写「她」时，仍应能按上下文认出示例角色甲并使用其角色条目外貌。
    规则很保守：只有**人物主体全是泛称**时才替换——上下文点名唯一配置角色 ⇒ 用它；
    单角色配置且正文没点名（婚纱回后段通篇「她」）⇒ 也没有第二种可能，仍用它；
    多角色命中/无命中、含描述式新人物（红发的女人）、纯非人物主体（蛮啾）⇒ 原样返回，绝不猜。
    """
    names = [str(name).strip() for name in (subjects or []) if str(name).strip()]
    # 第 131 刀（2026-11-17 用户实锤「外貌又又又丢失了」）：判据把配置角色写成
    # 身份词/称谓（新娘/角色/妈妈/叙事者…），旧表认不出 ⇒ 名字收窄成空 ⇒ 条目
    # 外貌与服装锚点整段丢失（婚纱回 52 镜里 43 镜无外貌）。这里只负责**认出
    # 这是指代**；能否替换还要看下文「单角色配置」这个无歧义前提。
    generic = {
        "她", "他", "你", "我", "您", "她们", "他们", "大家",
        "女人", "男人", "女孩", "男孩", "女子", "男子", "女性", "男性", "少女",
        "新娘", "新郎", "角色", "人物", "对方", "主人",
        "妈妈", "母亲", "父亲", "爸爸", "妻子", "丈夫", "夫人", "母猪",
        "叙事者", "镜头角色",
        "the primary adult character", "primary adult character", "主角", "主人公",
    }
    # 非人物词（戒指/蛮啾）不参与「是否全是泛称」判定：它们既不是可解析的指代，
    # 也不该挡住同帧里的「她」（婚纱回镜6「她＋戒指」曾被整条卡住 ⇒ 外貌丢失）。
    person_names = [name for name in names if shot_plan.is_person_subject(name)]
    if person_names and any(name not in generic for name in person_names):
        return names
    hits: list[str] = []
    for name in configured:
        candidates = [name, *(aliases or {}).get(name, [])]
        if any(candidate and candidate in (text or "") for candidate in candidates):
            hits.append(name)
    if len(hits) == 1 and (not names or person_names):
        # 纯非人物主体（蛮啾/戒指）不吸附人物：HEAD 里它们本来就挡掉名字命中路径，
        # 这里保持同口径——环境/群像镜不因为窗口里出现过名字就画进女主角。
        return [hits[0]]
    if not hits and person_names:
        if len(configured) == 1:
            # 单角色配置下泛称没有第二种可能：婚纱回后段通篇「她」，正文里一次名字
            # 都没有 ⇒ 旧逻辑要求名字命中才替换，等于永远不替换（外貌全丢）。
            # 多角色（有歧义）/描述式新人物（红发的女人，不在 generic 内）/
            # 空主体或纯非人物主体（蛮啾）⇒ 仍原样返回，绝不猜。
            return [configured[0]]
        # 第 139 刀（2026-11-17 v4 外貌回归）：configured 是 preset 的 LoRA roster（婚纱回
        # 21 人），不是本片出场 cast；len(configured)==1 前提永不成立 ⇒ 局部窗口通篇代词
        # 不点名时（NSFW 后段）泛称解析空转、条目外貌整段丢失。改按**全文唯一命中**判：
        # 整篇正文只点名唯一一个配置角色 ⇒ 故事唯一主角，「她」没有第二种可能，仍解析。
        # 全文点名多人（真多角色片）/ 无人点名 ⇒ 不猜，原样返回。story_text 缺省空 ⇒ 零回归。
        if story_text:
            story_hits = [
                name for name in configured
                if any(c and c in story_text for c in [name, *(aliases or {}).get(name, [])])
            ]
            if len(story_hits) == 1:
                return [story_hits[0]]
    return names


def simulate(
    text: str, anchors: list[dict], total_s: int, caps_duration: int,
    *, base_spec: dict, profile: str = "anima_tags", profile_llm: bool = False,
    proxy_override: str = "", image_prompts: dict[int, str] | None = None,
    character_base_images: dict[str, str] | None = None,
    character_configured: list[str] | None = None,
    character_image_mode: str = "text2img",
    video_character_refs: bool = True,
    character_aliases: dict[str, list[str]] | None = None,
    video_subject_scenes: dict[int, str] | None = None,
    present: str = "",
    status_wardrobe_by_actor: dict[str, str] | None = None,
    preset_dir: str = "",
    preset_name: str = "",
    user_name: str = "",
) -> dict:
    main_actors = list(character_configured or base_spec.get("actors") or [])
    configured_actors = [str(name) for name in main_actors if str(name).strip()]
    anchors = shot_plan.prepare_storyboard_anchors(
        anchors, text, main_actors, max_shot_seconds=shot_plan.MAIN_SHOT_MAX_SECONDS,
    )
    anchors = [shot_plan.resolve_storyboard_viewpoint(
        anchor, text, narrator=str(base_spec.get("narrator") or ""),
        preference=str(base_spec.get("viewpoint") or ""),
    ) for anchor in anchors]
    plan = shot_plan.build_shot_plan(
        anchors, text, sequence_id="sim", total_s=total_s, caps_duration=caps_duration,
        main_actors=main_actors, present=present,
        # 合并只在上面那次 `prepare_storyboard_anchors` 做**一次**；这里再传 15 会链式
        # 二次合并（51 锚点 → 39 镜 → 36 镜，把已经独立的相邻镜又吞掉）。
        max_shot_seconds=0,
    )
    caps = {"duration": caps_duration} if caps_duration > 0 else None
    video_config = {
        "base_url": "http://127.0.0.1:8188", "model": "MiniMax H3", "size": VIDEO_SIZE,
    }
    generate_text = _llm_generate_text(proxy_override) if profile_llm else None
    shots: list[dict] = []
    for index, item in enumerate(plan.items):
        nxt = plan.items[index + 1] if index + 1 < len(plan.items) else None
        video_narrative = _window(text, item, nxt)
        anchor = anchors[index] if index < len(anchors) else {}
        # 与生产/高潮点同口径：图片提示词吃**锚点所在段落摘录**（含段落附近信息），
        # 不在这里另造「单句时刻」输入；镜头差异由锚点/景别/主体与图片位置承担。
        try:
            # 分镜按**锚点段落**取素材：传 subjects 会让摘录回扫到该角色首次出现的
            # 场景起点，同段多镜/后续镜全部撞到第一段（用户 2026-11-10 实锤：镜3 重合）。
            image_narrative = scene_illustration.illustration_scene_excerpt(
                text, item.start_anchor, expand_context=False,
            ) or item.start_anchor
        except Exception:  # noqa: BLE001 纯兜底：摘录失败就用锚点句本身
            image_narrative = item.start_anchor
        # 段落全文保留，只追加「本帧落点」；与生产 build_shot_requests 同口径。
        image_narrative = shot_plan.with_frame_focus(
            image_narrative, item.start_anchor, item.image_time_s,
        )
        # 该拍的景别同步进图片输入（生产同口径）：图片就在那一秒，构图与该拍一致。
        beat_note = shot_plan.image_beat_note(
            shot_plan.image_beat(item), item.image_time_s,
            framing=shot_plan.image_beat_framing(item),
        )
        if beat_note:
            image_narrative = f"{image_narrative}\n{beat_note}"
        # 正文只写「她 / the primary adult character」时，按上下文解析到唯一配置角色；
        # 解析结果同时用于图片 spec（角色条目外貌）与视频出场名单。
        cast_scan_text = "\n".join([video_narrative, image_narrative, item.start_anchor])
        resolved_subjects = _resolve_generic_subjects(
            anchor.get("subjects"), cast_scan_text, configured_actors, character_aliases,
            story_text=text,
        )
        spec_anchor = dict(anchor)
        # 缺字段不是判据显式判空；只有原锚点有 subjects 或解析出角色时才覆盖。
        if "subjects" in anchor or resolved_subjects:
            spec_anchor["subjects"] = resolved_subjects
        spec = _spec_for(
            item, spec_anchor, image_narrative, base_spec,
            # 服装状态优先级：本镜正文派生（剧情当前位置）> `<status>` 延续状态。
            # 第 115 刀：status 侧由 `_collect_character_facts` 从 `[在场]` 服装分句归桶。
            {
                **(status_wardrobe_by_actor or {}),
                **(plan.wardrobe_by_actor or {}),
            },
        )
        if anchor.get("image_timing") == "at":
            if item.image_time_s > 0:
                spec["reference_frame_only"] = True
            else:
                anchor = {**anchor, "image_timing": "first"}
                spec.pop("image_facts", None)
                spec.pop("pose_facts", None)
        if shot_plan.apply_storyboard_reference_frame(
            spec, anchor, fallback_evidence=(item.image_source or item.start_anchor) if item.image_source is not None else "",
        ):
            image_narrative = str(spec["narrative"])
        prompt_warnings: list[str] = []
        # T171：窗口自检——图片秒数必须落在自己那一拍内（与视频节拍同源同界）。
        prompt_warnings.extend(
            shot_plan.frame_scope_alignment_errors(item, spec.get("frame_scope") or {})
        )
        # T173：机位 ⊆ 视角（与生产 `build_shot_requests` 同一校验口）——矛盾值拒写。
        camera_conflict = scene_illustration.first_person_camera_conflict(
            str(spec.get("camera_position") or ""), str(spec.get("viewpoint") or ""))
        if camera_conflict:
            prompt_warnings.append(f"镜 {item.shot_index}：{camera_conflict}")
            spec.pop("camera_position", None)
        prompt_spec = _image_prompt_spec(spec)
        # 出场角色 ↔ 视频角色参考图（图片2 起步）：只要角色在**视频画面里出场**
        # （提示词 actors / 锚点点名 / 帧主体 / 本镜正文点名）且配了底图，就按出场顺序
        # 作为图片2、图片3…；环境镜 actors 被清空但锚点点名了角色时也照样绑定。
        shot_actors = [str(name) for name in (spec.get("actors") or []) if str(name).strip()]
        shot_subjects = [
            str(name) for name in resolved_subjects if str(name).strip()
        ]
        frame_subjects = [
            str(name) for name in (spec.get("frame_subjects") or spec.get("subjects") or [])
            if str(name).strip() in configured_actors
        ]
        # 与生产同一条纯函数：点名扫描只认锚点句 + 本镜时间分镜；整段 narrative
        # 会把相邻段落里才出场的角色提前绑成图片2（示例作品甲镜0 实锤）。
        video_cast = shot_plan.shot_cast_names(
            shot_actors, shot_subjects, frame_subjects, configured_actors,
            anchor_text=item.start_anchor, beats=item.video_beats,
        )
        # 出场名单以**锚点点名**为准（没有 subjects 才退回视频出场名单）：
        # 锚点写的是孩子们/女管事时，提示词里却带着配置主角 ⇒ 由 bleed 单独报出。
        display_characters = list(dict.fromkeys(
            shot_subjects if shot_subjects else video_cast
        ))
        # 视频角色参考图与**图片生成模式无关**：文生图只是图片侧不送底图，
        # 视频侧仍靠角色底图锁外貌（用户 2026-11-10 口径）。
        use_character_images = bool(video_character_refs)
        base_images = (
            dict(character_base_images or {}) if use_character_images else {}
        )
        # 缺底图的角色**不占图片编号**：视频只上传真有底图的角色，若把缺底图的也预排
        # 成图片2，后面有底图的角色就会写成图片3，与真实请求错位（示例作品甲镜0 实锤：
        # 蛮啾无底图却占图片2、腓特烈变成图片3，而视频提示词只声明图片2=腓特烈）。
        character_refs, missing_character_refs = shot_plan.bind_character_images(
            video_cast, base_images, include_missing=False,
        )
        if not use_character_images:
            missing_character_refs = []
        # 视频只声明**真会上传**的角色底图（有底图的角色）；缺底图的走
        # `missing_character_refs` 供审阅标「未配置」，既不占编号也不写进视频提示词。
        video_role_refs = [
            str(ref.get("name") or "") for ref in character_refs if ref.get("has_base_image")
        ]
        if video_role_refs:
            spec["role_refs"] = video_role_refs
        bound_names = {
            str(ref.get("name") or "") for ref in character_refs if ref.get("has_base_image")
        }
        generic_subjects = {"你", "我", "他", "她", "他们", "她们", "大家", "众人"}
        character_audit = {
            "configured": configured_actors,
            "image_mode": character_image_mode,
            "video_character_refs": use_character_images,
            "base_images_used": bool(use_character_images and base_images),
            "shot_subjects": shot_subjects,
            "raw_subjects": [
                str(name) for name in (anchor.get("subjects") or []) if str(name).strip()
            ],
            "resolved_subjects": shot_subjects,
            "prompt_actors": shot_actors,
            "video_cast": video_cast,
            # 锚点里点名、但不在多元数据插入角色配置里的（群演/描述性别名）。
            "unknown_subjects": [
                name for name in shot_subjects
                if name not in configured_actors and name not in generic_subjects
            ],
            # 锚点已经点名了别人，提示词却仍带着配置里的其他角色 ⇒ 角色串场。
            "prompt_actors_not_in_subjects": [
                name for name in shot_actors
                if shot_subjects and name not in shot_subjects
            ],
            # 出场但没绑上底图（环境镜/未进配置）：名单里要出现，但视频不写图片N。
            "unbound_characters": [
                name for name in list(dict.fromkeys([*display_characters, *video_cast]))
                if name not in bound_names
            ],
        }
        prompt_diag: dict = {}
        # 第 169 刀：Profile LLM 的**原始稿**只在这里能捞到——`generate()` 只回 strategy，
        # fallback 时"为什么"（解析失败/条目数不齐/跑偏）全在原文里。只留在 JSON 产出里。
        raw_sink: list[str] = []
        reuse_prompt = (image_prompts or {}).get(item.shot_index)
        if reuse_prompt:
            # 位置/视频提示词重算时沿用上次图片成稿，不重复烧 LLM。
            # 仍须过一遍当前字段账本：角色条目/规则表更新后，旧稿缺的外观事实由
            # `complete_field_coverage` 补上（与生产 `generate` 同一条链），否则复用稿
            # 会永远停在旧规则（2026-11-11 凌霄镜2/4/9/10 缺银发/狐耳/眼罩实锤）。
            image_prompt, _coverage = image_prompt_profiles.complete_field_coverage(
                profile, reuse_prompt, prompt_spec,
            )
            image_source = "reuse（沿用上次成稿 · 字段账本补齐）"
            image_strategy = "reuse"
        elif generate_text is not None:
            try:
                def _recording(system: str, user: str) -> str:
                    """同一调用路径上旁路记录原始回复（不改 system/user，不改返回值）。"""
                    text = generate_text(system, user)
                    raw_sink.append(text)
                    return text

                # 图片提示词一律走生产 Profile（用户模板/两行 schema/字段账本），
                # 不另造旁路；本机模型没通过时由 Profile 自己降级并记录 strategy。
                image_prompt = image_prompt_profiles.generate(
                    profile, prompt_spec, _recording,
                    diagnostics=prompt_diag, allow_repair=False,
                    # 第 123 刀：逐镜编写按模型来源挂防拦截预设（云端必需——
                    # 无预设 ⇒ DeepSeek 静默净化，121 刀消融实锤）；本机由调用方跳过。
                    preset_dir=preset_dir, preset_name=preset_name,
                    user_name=user_name,
                )
                image_source = f"LLM Profile（{profile}）"
                image_strategy = str(prompt_diag.get("strategy") or "")
                # 第 168 刀（P4）：两行结构守卫只对 tag 行 profile 生效——否则 moss 的
                # 布局 JSON 会被塞 tag 行/bbox 数字，并把真实 strategy 盖成 format_repair。
                image_prompt, format_repaired = _format_guard_prompt(
                    profile, image_prompt, str(prompt_spec.get("rating") or "sfw"),
                )
                if format_repaired:
                    image_strategy = "format_repair"
                # 第 124 刀：LLM 编写后与 reuse/生产同口径过**字段账本补齐**——
                # DeepSeek 偶发漏写固定外貌/服装事实（镜12 婚纱、镜18 发色实测）⇒
                # 机械补齐，不再依赖模型自觉。
                image_prompt, _cov = image_prompt_profiles.complete_field_coverage(
                    profile, image_prompt, prompt_spec,
                )
            except Exception as exc:  # noqa: BLE001 模拟可降级：失败退回确定性样本并明说
                image_prompt = image_prompt_profiles.deterministic_fallback(profile, prompt_spec)
                image_source = "deterministic_fallback（Profile LLM 失败）"
                image_strategy = "error"
                prompt_warnings.append(f"图片提示词 LLM 失败：{type(exc).__name__}: {exc}")
        else:
            image_prompt = image_prompt_profiles.deterministic_fallback(profile, prompt_spec)
            image_source = "deterministic_fallback（确定性编译 · 判据事实直出，非 LLM 长文）"
            image_strategy = "deterministic"

        scene_override = str((video_subject_scenes or {}).get(item.shot_index) or "").strip()
        # 叙事者肢体事实：与生产共用唯一计算口（`build_shot_requests` 同一函数）。
        # 漏接 ⇒ 审阅稿的第一人称只剩一句抽象 POV 声明，看不出与第三人称的区别。
        limbs = agency_scene_comfy._narrator_limbs_for_spec(spec, image_prompt)
        if limbs:
            spec["narrator_limbs"] = limbs
        if item.shot_type == "establish":
            spec["shot_camera"] = item.transition_desc
            if scene_override:
                # ③ 只写「角色名（当前可见状态）+ 场景」；外貌由图片1承载。
                spec["video_subject_scene"] = scene_override
            video = video_prompt.build_video_request(
                mode=("shot_establish_move" if item.transition_desc else "shot_establish"),
                spec=spec, video_config=video_config, pending_frame=True, caps=caps,
            )
        elif item.shot_type == "cut":
            if scene_override:
                spec["video_subject_scene"] = scene_override
            video = video_prompt.build_video_request(
                mode="shot_cut", spec=spec, video_config=video_config,
                pending_frame=True, caps=caps,
            )
        elif item.shot_type == "move_single":
            spec["shot_camera"] = item.transition_desc
            if scene_override:
                spec["video_subject_scene"] = scene_override
            video = video_prompt.build_video_request(
                mode="shot_move_single", spec=spec, video_config=video_config,
                pending_frame=True, caps=caps,
            )
        else:
            move_spec = {
                **spec,
                "narrative": video_narrative,
                "shot_camera": item.transition_desc,
                "shot_duration_s": item.duration_s,
            }
            if scene_override:
                move_spec["video_subject_scene"] = scene_override
            video = video_prompt.build_video_request(
                mode="shot_move_single", spec=move_spec, video_config=video_config,
                pending_frame=True, caps=caps,
            )

        beat_text = "\n".join(
            f"{beat.get('subject_motion') or ''}；{beat.get('description') or ''}"
            for beat in (item.video_beats or []) if isinstance(beat, dict)
        )
        ownership_errors = shot_plan.ownership_errors(
            beat_text,
            cast=display_characters,
            require_named=shot_plan.nsfw_requires_named(
                beat_text, str(spec.get("rating") or ""),
            ),
        )
        if ownership_errors:
            prompt_warnings.extend(ownership_errors)

        shots.append({
            "shot_index": item.shot_index,
            "shot_type": item.shot_type,
            "video_mode": item.video_mode,
            "duration_s": item.duration_s,
            "image_key": item.image_key,
            "end_image_key": item.end_image_key,
            "start_anchor": item.start_anchor,
            "end_anchor": item.end_anchor,
            "transition_desc": item.transition_desc,
            "framing": item.framing,
            "camera_motion": item.camera_motion,
            "subject_motion": item.subject_motion,
            "sound_cue": item.sound_cue,
            "image_timing": item.image_timing,
            "image_time_s": item.image_time_s,
            "image_narrative": image_narrative,
            "locale": item.locale,
            # 全自动连续锚点：审阅稿要能直接看到这一镜拿了哪个空间/服装锚点。
            "scene_key": item.scene_key,
            "scene_anchor": item.scene_anchor,
            "wardrobe_anchor": str(spec.get("wardrobe_anchor") or ""),
            "characters": display_characters,
            "character_refs": character_refs,
            "missing_character_refs": missing_character_refs,
            "character_audit": character_audit,
            "ownership_errors": ownership_errors,
            "paragraphs": list(item.paragraphs),
            "video_beats": item.video_beats,
            "beat_scope": shot_plan.beat_scope_report(text, item),
            "beat_source": shot_plan.beat_source_report(text, item),
            # T179（2026-11-28）：video_action 覆盖/回退/疑似原文搬运观测，与生产 trace 同口。
            "video_action": video_prompt.video_action_beat_report(item.video_beats),
            "video_subject_scene": str(spec.get("video_subject_scene") or ""),
            "video_slot": f"{item.shot_index}:video",
            "image_prompt": image_prompt,
            "image_source": image_source,
            "image_strategy": image_strategy,
            # 第 169 刀：`prompt_diag` 此前用完即弃 ⇒ 审阅稿只看得到 `strategy=fallback`，
            # 看不到**为什么**（first_errors / repair_attempted / appearance_missing / pov_found）。
            # 报告字段不在产出里 = 不是观测。旁路：不改任何返回串。
            "image_diagnostics": dict(prompt_diag),
            "image_llm_raw_head": (raw_sink[-1][:400] if raw_sink else ""),
            "video_prompt": video["submit"]["prompt"],
            "video_seconds": video["submit"]["duration"],
            "video_images": video["submit"]["images"],
            # 只留**本镜**的序列级告警（「第 N 关键帧…」）；全序列级（「按段落合计出片」等）
            # 留在 result["warnings"]。此前整份 plan.warnings 被逐镜复制 ⇒ 51 镜 × ~40 条
            # ＝2023 条重复噪音，真正的问题被淹没（2026-11-20 堕落全文覆盖稿实测）。
            "warnings": [
                *[w for w in plan.warnings if f"第 {item.shot_index} 关键帧" in str(w)],
                *prompt_warnings, *video["warnings"],
            ],
        })
    return {
        "sequence_id": plan.sequence_id,
        "total_shots": plan.total_shots,
        "total_duration_s": plan.total_duration_s,
        "warnings": plan.warnings,
        "shots": shots,
        "anchors": anchors,
        # 场景卡：空场景环境图的上游；每个 scene_key 一张，含建筑/陈设/方位/光线/机位。
        "scene_cards": plan.scene_cards,
        # 审阅稿要按段贴出「这一镜的正文出处」，随 JSON 一起带走。
        "story": text,
    }


def render_markdown(result: dict, text: str, meta: dict) -> str:
    lines = [
        "# 全局模式离线分镜模拟",
        "",
        "> 不提交 ComfyUI；分镜与视频提示词来自生产同款纯函数。",
        f"> 正文来源：{meta.get('source_label') or '内置演示剧情'}"
        f"（{meta.get('chars')} 字{', message=' + str(meta['message_id']) if meta.get('message_id') else ''}）",
        f"> 锚点来源：{meta.get('anchor_source') or '内置演示锚点'}",
    ]
    judge = meta.get("judge")
    if judge:
        lines += [
            f"> 判据模型：{judge.get('model')}；方式：{judge.get('mode') or 'analysis'}；"
            f"预设：{judge.get('preset') or '无'}；"
            f"原始输出 {judge['raw_chars']} 字；"
            f"解析锚点 {judge['anchor_count']} 条；score={judge['scores']}",
        ]
    lines += [
        "",
        f"- 镜头数：**{result['total_shots']}**，总时长：**{result['total_duration_s']}s**",
        f"- 图片数：**{result['total_shots']}** 张（每锚点一张）",
        f"- 视频数：**{result['total_shots']}** 支（每镜一支；图片1=本镜分镜图，图片2+=出场角色底图）",
        f"- 类型分布：move **{sum(1 for s in result['shots'] if s['shot_type'] == 'move')}** / "
        f"move_single **{sum(1 for s in result['shots'] if s['shot_type'] == 'move_single')}** / "
        f"cut **{sum(1 for s in result['shots'] if s['shot_type'] == 'cut')}**",
        f"- 画面人称：**{meta.get('viewpoint') or '自动/未指定'}**",
    ]
    spec = meta.get("spec") or {}
    if spec:
        lines.append(
            f"- 画面事实：在场 **{'、'.join(spec.get('actors') or [])}**；"
            f"地点 **{spec.get('locale') or '—'}**",
        )
    lines += [
        "",
        "## 分镜总览",
        "",
        "| 镜 | 类型 | 时长 | 地点 | 景别/机位 | 视频槽 | 视频模式 | 起始锚点 | 终点锚点 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for shot in result["shots"]:
        lines.append(
            f"| {shot['shot_index']} | {shot['shot_type']} | {shot['duration_s']}s | "
            f"{shot.get('locale') or '—'} | "
            f"{shot['framing'] or '—'} / {shot['camera_motion'] or '—'} | "
            f"{shot['video_slot']} | {shot['video_mode']} | "
            f"{shot['start_anchor'][:24]} | {shot['end_anchor'][:24] or '—'} |"
        )
    if result["warnings"]:
        lines += ["", "## 降级/时长 warnings", ""]
        lines += [f"- {warning}" for warning in result["warnings"]]

    if judge:
        lines += ["", "## 判据原始输出（首段）", "", "```text", judge["raw_head"], "```"]

    lines += ["", "## 逐镜详情", ""]
    timing_labels = {"start": "首帧", "mid": "中段", "end": "尾帧", "at": "非首帧（该段起点）"}
    for shot in result["shots"]:
        timing = str(shot.get("image_timing") or "start")
        lines += [
            f"### 镜 {shot['shot_index']} · {shot['shot_type']} · {shot['duration_s']}s",
            "",
            f"- 起始锚点：`{shot['start_anchor']}`",
            f"- 图片位置：**第 {shot.get('image_time_s') or 0} 秒**"
            f"（{timing_labels.get(timing, timing)}）",
            f"- 画面时刻（中文原文）：{shot.get('image_narrative')}"
            if shot.get("image_narrative") else "",
            f"- 地点：`{shot.get('locale')}`" if shot.get("locale") else "",
            f"- 终点锚点：`{shot['end_anchor']}`" if shot["end_anchor"] else "",
            f"- 运镜描述：{shot['transition_desc']}" if shot["transition_desc"] else "",
            f"- 景别/角度：{shot['framing']}" if shot["framing"] else "",
            f"- 机位运动：{shot['camera_motion']}" if shot["camera_motion"] else "",
            f"- 主体运动：{shot['subject_motion']}" if shot["subject_motion"] else "",
            f"- 触发声/事件：{shot['sound_cue']}" if shot["sound_cue"] else "",
            f"- 视频落槽：`{shot['video_slot']}`",
        ]
        beats = shot.get("video_beats") or []
        if beats:
            lines += ["", "**关键帧内部视频时间轴（段间硬切，不再单独生图）**", ""]
            cursor = 0
            for index, beat in enumerate(beats):
                duration = int(beat.get("duration_s") or 2)
                start, end = cursor, cursor + duration
                cursor = end
                parts = []
                if index > 0 and beat.get("cut"):
                    parts.append("硬切")
                for key in ("framing", "camera_motion", "subject_motion", "description"):
                    value = str(beat.get(key) or "").strip()
                    if value:
                        parts.append(value)
                sound = str(beat.get("sound_cue") or "").strip()
                if sound:
                    parts.append(f"声音：{sound}")
                lines.append(f"- {start}–{end}s｜" + "；".join(parts))
        diag = shot.get("image_diagnostics") or {}
        diag_bits = [f"策略：**{shot['image_strategy'] or '—'}**"]
        for key in ("first_errors", "appearance_missing", "pov_found"):
            values = diag.get(key)
            if values:
                diag_bits.append(f"{key}={'; '.join(str(v) for v in values)[:160]}")
        for key in ("repair_attempted", "appearance_repaired", "pov_repaired"):
            if diag.get(key):
                diag_bits.append(f"{key}=是")
        raw_head = str(shot.get("image_llm_raw_head") or "").strip()
        lines += [
            "",
            f"**图片提示词（{shot['image_source']}）**",
            "",
            "- " + "；".join(diag_bits),
            "",
            "```text",
            shot["image_prompt"],
            "```",
            "",
            f"**视频提示词（{shot['video_mode']}，{shot['video_seconds']}s）**",
            "",
            "```text",
            shot["video_prompt"],
            "```",
            "",
        ]
        if raw_head:
            lines += ["原始稿开头（诊断用，仅 fallback/异常时看）", "", "```text", raw_head, "```", ""]
    lines += ["## 剧情正文", "", "```text", text, "```", ""]
    return "\n".join(line for line in lines if line is not None)


def render_html(result: dict, text: str, meta: dict) -> str:
    def esc(value: object) -> str:
        return html.escape(str(value), quote=True)

    def pretty(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2)

    shots = result["shots"]
    source_entries = [
        entry
        for shot in shots
        for entry in (shot.get("beat_source") or [])
    ]
    source_total = sum(int(entry.get("source_count") or 0) > 0 for entry in source_entries)
    source_beats = len(source_entries)
    source_out = sum(entry.get("verdict") == "out_of_scope" for entry in source_entries)
    cjk_re = re.compile(r"[\u3400-\u9fff]")
    cjk_total = sum(
        len(cjk_re.findall(str(shot.get("image_prompt") or "")))
        for shot in shots
    )
    establish_actors = sum(
        len(shot.get("characters") or []) for shot in shots if shot["shot_type"] == "establish"
    )
    judge = meta.get("judge") or {}

    lines = ["""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>T175 · 离线提示词审阅</title>
<style>
:root{color-scheme:dark;--bg:#111318;--panel:#191d25;--panel2:#202630;--line:#303846;--text:#e7eaf0;--muted:#929daf;--accent:#86b7ff;--ok:#82d6a2;--warn:#f0c674;--bad:#f09494}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.65 system-ui,"Segoe UI","Microsoft YaHei",sans-serif}
main{max-width:1320px;margin:0 auto;padding:28px 22px 70px}h1{font-size:26px;margin:0 0 8px}.sub{color:var(--muted);margin:0 0 20px}
.notice{padding:12px 16px;border:1px solid #365675;border-radius:12px;background:#172436;margin:18px 0}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:18px 0}
.stat{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 14px}.stat b{display:block;font-size:21px}.stat span{color:var(--muted)}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0}button{background:var(--panel2);border:1px solid var(--line);color:var(--text);border-radius:8px;padding:6px 12px;cursor:pointer}
.shot{background:var(--panel);border:1px solid var(--line);border-radius:14px;margin:12px 0;overflow:hidden}.shot>summary{padding:14px 16px;cursor:pointer;font-weight:650;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.badge{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:1px 9px;color:var(--muted);font-size:12px;font-weight:500}.badge.ok{color:var(--ok)}.badge.warn{color:var(--warn)}.badge.bad{color:var(--bad)}
.body{padding:0 16px 18px;border-top:1px solid var(--line)}h2{font-size:18px;margin:18px 0 8px}h3{font-size:15px;margin:18px 0 8px}.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:6px 20px;margin:12px 0}.facts div{min-width:0}.facts dt{color:var(--muted);font-size:12px}.facts dd{margin:0;overflow-wrap:anywhere}
.anchor,.narrative{border-left:3px solid var(--accent);padding:8px 12px;background:#141922;border-radius:0 8px 8px 0;margin:8px 0;white-space:pre-wrap;overflow-wrap:anywhere}
.prompt-head{display:flex;justify-content:space-between;gap:10px;align-items:center}.prompt-head span{color:var(--muted);font-size:12px}
pre{margin:8px 0 14px;padding:14px;background:#0e1117;border:1px solid #2a323f;border-radius:10px;white-space:pre-wrap;overflow-wrap:anywhere;font:12px/1.65 "Cascadia Code",Consolas,"Microsoft YaHei",monospace}
table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0 14px}th,td{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}th{background:var(--panel2);color:var(--muted)}
details.technical{margin:10px 0}details.technical>summary{cursor:pointer;color:var(--muted)}ul.warnings{margin:8px 0;padding-left:22px;color:var(--warn)}.empty{color:var(--muted)}
@media(max-width:700px){main{padding:18px 12px 50px}.body{padding:0 12px 14px}table{display:block;overflow-x:auto}h1{font-size:22px}}
</style>
</head>
<body><main>
<h1>T175 · 全局分镜提示词审阅</h1>
"""]
    lines.append(
        f'<p class="sub">{esc(meta.get("source_label") or "内置演示剧情")} · '
        f'{esc(meta.get("chars"))} 字 · 锚点：{esc(meta.get("anchor_source") or "内置演示锚点")}</p>'
    )
    lines.append(
        '<div class="notice">本页只做离线提示词编译：未提交任何 ComfyUI 生图或生视频任务，'
        '页面不嵌入产物图片。视频参考合同为「图片1＝本镜分镜图，图片2＋＝出场角色底图」。</div>'
    )
    cards = [
        ("镜数", result["total_shots"]),
        ("逐镜图片", len(shots)),
        ("逐镜视频", len(shots)),
        ("总时长", f"{result['total_duration_s']}s"),
        ("source 给出", f"{source_total}/{source_beats}"),
        ("source 越界", source_out),
        ("CJK 字", cjk_total),
        ("establish 人物", establish_actors),
    ]
    lines.append('<div class="stats">')
    lines.extend(f'<div class="stat"><b>{esc(value)}</b><span>{esc(label)}</span></div>' for label, value in cards)
    lines.append("</div>")
    if judge:
        lines.append(
            f'<p class="sub">判据模型：{esc(judge.get("model"))} · '
            f'预设：{esc(judge.get("preset") or "无")} · '
            f'送达：{esc(judge.get("preset_status"))} / {esc(bool(judge.get("preset_delivered")))} · '
            f'原始输出：{esc(judge.get("raw_chars"))} 字 · 解析锚点：{esc(judge.get("anchor_count"))}</p>'
        )
    lines.append(
        '<div class="toolbar"><button id="expand" type="button">展开全部镜头</button>'
        '<button id="collapse" type="button">收起全部镜头</button></div>'
    )
    lines.append('<details class="technical"><summary>全局 warnings</summary>')
    if result["warnings"]:
        lines.append('<ul class="warnings">')
        lines.extend(f"<li>{esc(warning)}</li>" for warning in result["warnings"])
        lines.append("</ul>")
    else:
        lines.append('<p class="empty">无</p>')
    lines.append("</details>")

    timing_labels = {"start": "首帧", "mid": "中段", "end": "尾帧", "at": "该段起点"}
    verdict_labels = {"inside": "窗口内", "out_of_scope": "窗口外", "unknown": "未提供/不可判"}
    for shot in shots:
        index = shot["shot_index"]
        diag = shot.get("image_diagnostics") or {}
        image_prompt = str(shot.get("image_prompt") or "")
        json_state = "非 JSON"
        if image_prompt.lstrip().startswith(("{", "[")):
            try:
                json.loads(image_prompt)
                json_state = "JSON 合法"
            except ValueError:
                json_state = "JSON 非法"
        open_attr = " open" if index <= 2 else ""
        lines.append(f'<details class="shot" id="shot-{index}"{open_attr}>')
        lines.append(
            f'<summary>镜 {index:02d} · {esc(shot["shot_type"])} · {esc(shot["duration_s"])}s'
            f'<span class="badge">{esc(shot.get("framing") or "未给景别")}</span>'
            f'<span class="badge">{esc(shot.get("image_strategy") or "无策略")}</span>'
            f'<span class="badge {"ok" if json_state == "JSON 合法" else "warn" if json_state == "非 JSON" else "bad"}">{esc(json_state)}</span>'
            f'<span class="badge">CJK {esc(len(cjk_re.findall(image_prompt)))}</span></summary>'
        )
        lines.append('<div class="body">')
        facts = [
            ("视频槽", shot.get("video_slot")),
            ("视频模式", shot.get("video_mode")),
            ("地点 / 场景键", f"{shot.get('locale') or '—'} / {shot.get('scene_key') or '—'}"),
            ("景别 / 机位", f"{shot.get('framing') or '—'} / {shot.get('camera_motion') or '—'}"),
            ("主体运动", shot.get("subject_motion") or "—"),
            ("出场角色", "、".join(shot.get("characters") or []) or "—"),
            ("图片时刻", f"第 {shot.get('image_time_s') or 0}s（{timing_labels.get(shot.get('image_timing'), shot.get('image_timing') or 'start')}）"),
            ("运镜", shot.get("transition_desc") or "—"),
        ]
        lines.append('<dl class="facts">')
        lines.extend(f"<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>" for label, value in facts)
        lines.append("</dl>")
        lines.append(f'<h3>起始锚点</h3><div class="anchor">{esc(shot.get("start_anchor"))}</div>')
        if shot.get("end_anchor"):
            lines.append(f'<h3>正文窗口终点（不再作为视频尾帧）</h3><div class="anchor">{esc(shot["end_anchor"])}</div>')
        if shot.get("image_narrative"):
            lines.append(f'<h3>图片定格时刻</h3><div class="narrative">{esc(shot["image_narrative"])}</div>')
        lines.append(
            f'<div class="prompt-head"><h2>图片提示词</h2><span>{esc(shot.get("image_source"))}</span></div>'
        )
        lines.append(f"<pre>{esc(image_prompt)}</pre>")
        lines.append(
            f'<div class="prompt-head"><h2>视频提示词</h2><span>{esc(shot.get("video_mode"))} · {esc(shot.get("video_seconds"))}s</span></div>'
        )
        lines.append(f"<pre>{esc(shot.get('video_prompt'))}</pre>")

        beats = shot.get("video_beats") or []
        source_by_index = {entry["beat_index"]: entry for entry in (shot.get("beat_source") or [])}
        lines.append("<h3>视频节拍与原文出处</h3>")
        if beats:
            lines.append("<table><thead><tr><th>时间</th><th>节拍</th><th>source / 校验</th></tr></thead><tbody>")
            cursor = 0
            for beat_index, beat in enumerate(beats):
                duration = int(beat.get("duration_s") or 2)
                description = "；".join(
                    str(beat[key]).strip() for key in ("framing", "camera_motion", "subject_motion", "description")
                    if str(beat.get(key) or "").strip()
                )
                if str(beat.get("sound_cue") or "").strip():
                    description += f"；声音：{beat['sound_cue']}"
                checks = (source_by_index.get(beat_index) or {}).get("sources") or []
                source_text = "<br>".join(
                    f'<span class="badge {"warn" if check.get("verdict") == "out_of_scope" else "ok" if check.get("verdict") == "inside" else ""}">'
                    f'{esc(verdict_labels.get(check.get("verdict"), check.get("verdict")))}</span> '
                    f'{esc(check.get("source"))}'
                    + (f' · offset={esc(check.get("offset"))}' if check.get("offset") is not None and check.get("offset") >= 0 else "")
                    + (f' · <span class="badge warn">超长（{esc(len(str(check.get("source") or "")))}字，未截断）</span>' if check.get("too_long") else "")
                    for check in checks
                ) or '<span class="empty">未提供 source（保持 unknown，不判死）</span>'
                lines.append(
                    f"<tr><td>{cursor}–{cursor + duration}s</td><td>{esc(description)}</td><td>{source_text}</td></tr>"
                )
                cursor += duration
            lines.append("</tbody></table>")
        else:
            lines.append('<p class="empty">无 video_beats；本镜锚点进入视频时间分镜。</p>')
        lines.append('<details class="technical"><summary>图片编译诊断</summary>')
        lines.append(f"<pre>{esc(pretty(diag))}</pre></details>")
        lines.append('<details class="technical"><summary>beat_scope 启发式观测</summary>')
        lines.append(f"<pre>{esc(pretty(shot.get('beat_scope') or []))}</pre></details>")
        # T179：video_action 覆盖/回退/疑似原文搬运观测（真机 A/B 的对比口径）。
        lines.append('<details class="technical"><summary>video_action 观测</summary>')
        lines.append(f"<pre>{esc(pretty(shot.get('video_action') or {}))}</pre></details>")
        if shot.get("image_llm_raw_head"):
            lines.append('<details class="technical"><summary>图片原始 LLM 输出（开头）</summary>')
            lines.append(f"<pre>{esc(shot['image_llm_raw_head'])}</pre></details>")
        if shot.get("warnings"):
            lines.append('<h3>本镜 warnings</h3><ul class="warnings">')
            lines.extend(f"<li>{esc(warning)}</li>" for warning in shot["warnings"])
            lines.append("</ul>")
        lines.append("</div></details>")

    lines.append('<details class="technical"><summary>剧情正文</summary>')
    lines.append(f"<pre>{esc(text)}</pre></details>")
    if judge.get("raw_head"):
        lines.append('<details class="technical"><summary>判据原始输出（开头）</summary>')
        lines.append(f"<pre>{esc(judge['raw_head'])}</pre></details>")
    lines.append("""</main>
<script>
document.querySelector('#expand').addEventListener('click',()=>document.querySelectorAll('details.shot').forEach(node=>node.open=true));
document.querySelector('#collapse').addEventListener('click',()=>document.querySelectorAll('details.shot').forEach(node=>node.open=false));
</script>
</body></html>""")
    return "\n".join(lines)


def main() -> int:
    global VIDEO_SIZE  # noqa: PLW0603 CLI 覆盖模块级画幅真源（simulate 直接调用方也吃得到）
    parser = argparse.ArgumentParser()
    parser.add_argument("--total", type=int, default=0,
                        help="整楼视频总时长预算（秒；0=按镜头数/正文自动估算，不设 30s 上限）")
    parser.add_argument("--caps-duration", type=int, default=0,
                        help="模板固定时长（>0 时每镜按该值，总时长＝镜数×值）")
    parser.add_argument("--chat", default="", help="作品 chat.json 路径（取一段 assistant 正文）")
    parser.add_argument("--message", default="", help="指定消息 id（缺省取最长可见正文）")
    parser.add_argument("--chars", type=int, default=0,
                        help="正文截断字数（0=不截断，默认；长楼按全文分镜）")
    parser.add_argument("--judge", action="store_true", help="用生产判据 LLM 现场判定锚点")
    parser.add_argument("--batch", type=int, default=0,
                        help="覆盖式分镜硬上限（0=默认 12；不再是按分数取前 N）")
    parser.add_argument("--anchors", default="", help="锚点 JSON 文件（与 --chat 配套）")
    parser.add_argument("--spec", default="", help="scene_spec JSON 覆盖（appearance/locale/actors 等）")
    parser.add_argument("--viewpoint", default="", choices=["", "first_person", "third_person"],
                        help="画面人称（默认自动判定；第一人称＝镜头是叙事者眼睛，叙事者不入画）")
    parser.add_argument("--protagonist", default="",
                        help="主人公姓名（第一人称下视作镜头，从 subjects/actors 中剔除）")
    parser.add_argument("--preset-dir", default="", help="防拦截预设目录（默认取设置 presetDir）")
    parser.add_argument("--preset-name", default="", help="防拦截预设名（默认取设置 activePresetName）")
    parser.add_argument("--no-preset", action="store_true",
                        help="不套对话预设（本机小上下文模型对照测试用）")
    parser.add_argument("--judge-mode", default="generation", choices=["generation", "analysis"],
                        help="分镜生成方式：generation=编剧逐段分镜（默认）；analysis=旧判据选点")
    parser.add_argument("--llm", default="mock", choices=["mock", "ollama", "live"],
                        help="mock=离线模拟（默认，0 费用）；ollama=本机模型（0 费用）；"
                             "live=设置里的付费 key（会计费）")
    parser.add_argument("--ollama-model", default="gemma4:latest",
                        help="--llm ollama 时使用的本机模型名（ollama list 可见）")
    parser.add_argument("--mock-anchors", default="",
                        help="mock 用的 anchors JSON（默认 ..\\_tmp\\review_lingxiao_locale.json）")
    parser.add_argument("--profile", default="anima_tags", help="图片提示词 Profile")
    parser.add_argument("--profile-llm", action="store_true", help="图片提示词走生产 Profile LLM")
    parser.add_argument("--dump-raw", default="", help="把判据原始输出写到此文件")
    parser.add_argument("--checkpoint", default="",
                        help="断点文件（缺省＝<json-out>.checkpoint.json；存在且正文相符则自动续跑）")
    parser.add_argument("--fresh", action="store_true",
                        help="忽略已有断点，全新生成（默认自动续跑）")
    parser.add_argument("--proxy", default="", help="覆盖 LLM 代理（缺省按设置里的代理）")
    parser.add_argument("--out", default=str(BACKEND.parent / "_tmp" / "shot_plan_simulation.md"))
    parser.add_argument("--json-out", default=str(BACKEND.parent / "_tmp" / "shot_plan_simulation.json"))
    parser.add_argument("--html-out", default=str(BACKEND.parent / "_tmp" / "shot_plan_review.html"),
                        help="离线提示词审阅 HTML（不嵌入图片、不提交生图任务）")
    parser.add_argument("--scene-refs", action="store_true",
                        help="为每个场景提交 ComfyUI 文生图，产出「空场景环境图」")
    parser.add_argument("--scene-llm", action="store_true",
                        help="用对话模型从正文补全场景内容/结构/排列（需 --llm live 或 ollama）")
    parser.add_argument("--scene-template", default="",
                        help="空场景图用的文生图模板 id（--scene-refs 必填）")
    parser.add_argument("--scene-url", default="",
                        help="ComfyUI 地址（默认取设置 comfyuiUrl）")
    parser.add_argument("--scene-out", default="",
                        help="场景图输出目录（默认 _tmp/scene_refs/<作品目录>）")
    parser.add_argument("--scene-lora", default="", help="场景图风格 LoRA 文件名（可选）")
    parser.add_argument("--scene-lora-weight", type=float, default=0.8)
    parser.add_argument("--scene-width", type=int, default=1024,
                        help="场景图宽（默认 1024；与 --scene-height 组成 16:9）")
    parser.add_argument("--scene-height", type=int, default=576,
                        help="场景图高（默认 576）")
    parser.add_argument("--scene-style", default="",
                        help="追加到场景提示词的风格/质量串（可选）")
    parser.add_argument("--scene-force", action="store_true", help="已有场景图也重新生成")
    parser.add_argument("--video-size", default=VIDEO_SIZE,
                        help="视频画幅（默认 864x1536 / 9:16，H3 首帧模板）；宽屏对比传 1280x720")
    args = parser.parse_args()
    VIDEO_SIZE = str(args.video_size).strip() or VIDEO_SIZE

    meta: dict = {"source_label": "", "chars": len(DEMO_TEXT), "anchor_source": "", "judge": None}
    present = ""
    status_wardrobe_by_actor: dict[str, str] = {}

    if args.chat:
        text, chat_meta = load_chat_text(args.chat, args.message, args.chars)
        meta.update(chat_meta)
        meta["source_label"] = args.chat
        status = chat_meta.get("status") or {}
        # `<status>` 是生产 sig 的同源快照：先落真实在场/地点/衣着，再允许 --spec 覆盖。
        base_spec = spec_from_status(status, BASE_SPEC)
        # 第 115 刀：叙事者真源取 `<status>` 玩家（手选 --protagonist 仍最高优先，
        # 在后面覆盖）；外貌/服装多源采集（条目/表格/卡 + 在场服装分句）与生产同真源。
        if str(status.get("玩家") or "").strip():
            base_spec["narrator"] = str(status["玩家"]).strip()
        status_wardrobe_by_actor = _collect_character_facts(
            Path(args.chat).resolve().parent.parent, status, base_spec,
        )
        # `[在场]` 原文交给 shot_plan 自动派生 wardrobe_by_actor（不手工写锚点）。
        present = str(status.get("在场") or "")
    else:
        text = DEMO_TEXT
        base_spec = dict(BASE_SPEC)
    if args.spec:
        base_spec.update(json.loads(Path(args.spec).read_text(encoding="utf-8")))
    # 画面人称：手选优先；未指定时用生产同一个自动判定接缝（viewpoint_scope）。
    viewpoint = args.viewpoint
    if viewpoint not in ("first_person", "third_person"):
        try:
            viewpoint = scene_illustration.viewpoint_scope(
                text[:600], list(base_spec.get("actors") or []),
            ).mode or ""
        except Exception:  # noqa: BLE001 — 模拟脚本可降级：判不出人称就不写 POV
            viewpoint = ""
    if viewpoint:
        base_spec["viewpoint"] = viewpoint
    if args.protagonist.strip():
        # 第一人称：已知主人公一律是镜头，不能出现在 subjects/actors 里。
        base_spec["narrator"] = args.protagonist.strip()
    meta["viewpoint"] = viewpoint
    meta["spec"] = base_spec

    # A 方案：判据也走对话预设的防拦截上下文（与正常图片链同口径）。
    settings = (repo_meta.load_user_state() or {}).get("settings") or {}
    preset_dir = args.preset_dir or str(settings.get("presetDir") or "")
    preset_name = args.preset_name or str(settings.get("activePresetName") or "")
    if args.no_preset:
        preset_dir = ""
        preset_name = ""

    _RUNTIME_LLM["mode"] = args.llm
    _RUNTIME_LLM["ollama_model"] = args.ollama_model
    if args.llm == "ollama":
        print(f"本机 Ollama：{args.ollama_model}（0 费用，不走设置里的 key）", flush=True)
    elif args.llm == "live":
        print("⚠ live 模式会使用设置里的 key 计费；默认 mock/ollama 不发付费请求。", flush=True)
    if args.judge:
        checkpoint_path = args.checkpoint
        if not checkpoint_path:
            checkpoint_path = str(Path(args.json_out).with_suffix(".checkpoint.json"))
        anchors, judge = judge_anchors(
            text, batch=args.batch, actors=list(base_spec["actors"]),
            proxy_override=args.proxy, viewpoint=viewpoint,
            preset_dir=preset_dir, preset_name=preset_name, mode=args.judge_mode,
            llm_mode=args.llm, mock_anchors_path=args.mock_anchors,
            ollama_model=args.ollama_model,
            checkpoint_path=checkpoint_path, fresh=args.fresh,
        )
        meta["judge"] = judge
        meta["anchor_source"] = f"生产判据 LLM（batch={args.batch}）"
        if judge.get("resumed"):
            print(f"断点续跑：{judge.get('checkpoint')}（跳过首遍与已覆盖段）", flush=True)
        if args.dump_raw:
            Path(args.dump_raw).write_text(judge["raw_head"], encoding="utf-8")
        if not anchors:
            print("判据没有解析出任何锚点（拒答/格式错/0 分）：无法模拟 shots，请换正文或改用 --anchors")
            return 2
    elif args.anchors:
        loaded = json.loads(Path(args.anchors).read_text(encoding="utf-8"))
        # 兼容两种输入：裸 anchors 数组，或完整报告 JSON（取 `anchors` 字段）。
        anchors = loaded.get("anchors") if isinstance(loaded, dict) else loaded
        anchors = anchors or []
        meta["anchor_source"] = args.anchors
    else:
        if args.chat:
            raise SystemExit("--chat 需要配 --judge 或 --anchors：内置演示锚点对不上真实正文")
        anchors = DEMO_ANCHORS
        meta["anchor_source"] = "内置演示锚点"

    result = simulate(
        text, anchors, args.total, args.caps_duration,
        base_spec=base_spec, profile=args.profile, profile_llm=args.profile_llm,
        proxy_override=args.proxy, present=present,
        status_wardrobe_by_actor=status_wardrobe_by_actor,
        preset_dir=preset_dir, preset_name=preset_name,
        user_name=str(base_spec.get("narrator") or ""),
    )
    if args.scene_llm:
        if args.llm == "mock":
            raise SystemExit("--scene-llm 需要 --llm live 或 --llm ollama（mock 不调模型）")
        generate_text = _llm_generate_text(args.proxy)
        print(f"场景卡 LLM 补全：{len(result['scene_cards'])} 个场景", flush=True)
        result["scene_cards"] = scene_card_llm.enrich_scene_cards(
            result["scene_cards"], generate_text=generate_text,
        )
        for key, card in result["scene_cards"].items():
            print(
                f"  {key}: {card.get('extractor')} | "
                f"arch={len(card.get('architecture') or [])} "
                f"props={len(card.get('fixed_props') or [])} "
                f"relations={len(card.get('relations') or [])}"
            )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_markdown(result, text, meta), encoding="utf-8")
    json_out = Path(args.json_out)
    json_out.write_text(json.dumps({**result, "meta": meta}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    html_out = Path(args.html_out)
    html_out.parent.mkdir(parents=True, exist_ok=True)
    html_out.write_text(render_html(result, text, meta), encoding="utf-8")

    scene_manifest = None
    if args.scene_refs:
        if not args.scene_template:
            raise SystemExit("--scene-refs 需要 --scene-template（文生图模板 id）")
        if not result["scene_cards"]:
            raise SystemExit("本次分镜没有 scene_cards（正文没有可提取的场景窗口）")
        url = (args.scene_url or str(settings.get("comfyuiUrl") or "")
               or "http://127.0.0.1:8188")
        if args.scene_out:
            scene_out = Path(args.scene_out)
        else:
            label = (
                f"{Path(args.chat).parent.parent.name}_{Path(args.chat).parent.name}"
                if args.chat else "demo"
            )
            scene_out = BACKEND.parent / "_tmp" / "scene_refs" / label
        style_loras = (
            [{"name": args.scene_lora, "weight": args.scene_lora_weight}]
            if args.scene_lora else None
        )
        print(f"\n空场景环境图：{len(result['scene_cards'])} 个场景 -> {scene_out}", flush=True)
        scene_manifest = scene_reference.generate_scene_references(
            result["scene_cards"], template_id=args.scene_template, url=url,
            out_dir=scene_out, force=args.scene_force, style_loras=style_loras,
            style=args.scene_style, width=args.scene_width, height=args.scene_height,
        )
        for key, item in scene_manifest["scenes"].items():
            detail = item.get("image_path") or item.get("error") or ""
            print(f"  {key}: {item['status']} {detail}")

    print(f"镜头 {result['total_shots']} / 总时长 {result['total_duration_s']}s")
    for shot in result["shots"]:
        print(
            f"  {shot['shot_index']}. {shot['shot_type']:11s} {shot['duration_s']:2d}s "
            f"-> {shot['video_slot']:14s} {shot['video_mode']}"
        )
    if result["warnings"]:
        print("warnings:")
        for warning in result["warnings"]:
            print(f"  - {warning}")
    print(f"\n报告：{out}")
    print(f"JSON：{json_out}")
    print(f"HTML：{html_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
