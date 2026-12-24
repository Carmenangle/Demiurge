"""插画主体解析域：出场角色/主人公性别/画面主体名/判据锚点意图/提示词组装。

从 agent_agency.py 按域迁出（方案 B，2026-10-23）：搬移块 sha1 逐字节一致，
旧名经 agent_agency re-export 零破坏。本域被 agency_scene_state / agency_scene_comfy
向下 import（actors 是底座，不反向依赖它们）。"""
from __future__ import annotations

from app.services.agent_contracts import CtxLike
import json
import re
import time

from app.services import (
    agent_context,
    llm as _llm,
    output_lang,
    prompt_clean,
    run_trace,
)
from app.services.actor_names import same_actor_name as _same_actor_name
from app.services.agent_context_assembly import _apply_regex, _mentioned_bound_names
from app.services.agent_retrieval import _repo_tables_for_facts
from app.services.agent_support import _proxy_kw


def _status_snapshot_value(snapshot: str, label: str) -> str:
    """只在需要确定性恢复时读取状态栏单行；其余快照内容仍保持不透明。"""
    matches = re.findall(
        rf"(?m)^\s*\[{re.escape(label)}\]\s*(.*?)\s*$",
        snapshot or "",
    )
    return matches[-1].strip() if matches else ""

def _illustration_visual_query(ctx: CtxLike, current_text: str) -> str:
    """为角色外貌匹配保留短上下文，并机械补回最新状态栏的在场角色。"""
    from app.services import roleplay_agency

    present = ""
    for item in reversed(ctx.get("history") or []):
        if item.get("role") != "assistant":
            continue
        snapshot = roleplay_agency.extract_status_snapshot(str(item.get("content") or ""))
        if snapshot:
            present = _status_snapshot_value(snapshot, "在场")
            break
    return "\n".join(filter(None, (
        agent_context.history_text(ctx)[-2000:].strip(),
        (current_text or "").strip(),
        present,
    )))

def _ordered_illustration_names(names: list[str], text: str) -> list[str]:
    """按本轮文本中的实际出现顺序返回精确角色名。"""
    matched = _mentioned_bound_names(names, text or "")
    return sorted(matched, key=lambda name: (text.find(name), names.index(name)))

def _resolve_illustration_request_actors(
    known: list[str], *, planned: list[str], user_text: str, narrative: str,
    present: str, encounter: list[str], priority_text: str = "",
    absent: set | None = None,
) -> list[str]:
    """外貌资料不能充当出场证据；只从本轮事实确定插画角色。

    priority_text（视觉高潮段原文）：无插画计划时，角色排序优先按高潮段内出现顺序，
    而非全文首现顺序——2026-09-01 用户实锤「LoRA 用错」：全文先提 A 后提 B，
    但画面主体是 B，single 模式会加载 A 的 LoRA。
    absent（表格在场状态=不在场 的角色）：点名提及不等于画面在场（2026-09-01
    用户实锤：2girls 实际只有 1 女）。显式计划 subjects / 登场角色除外。
    """
    planned = [str(name).strip() for name in planned if str(name).strip()]
    absent = absent or set()
    if not known:
        return list(dict.fromkeys(planned + encounter))
    valid_planned = [name for name in planned if name in known]
    encounter_group = [name for name in encounter if name in known]
    story_names = _ordered_illustration_names(known, narrative)
    if priority_text and not planned:
        priority_names = _ordered_illustration_names(known, priority_text)
        story_names = list(dict.fromkeys([*priority_names, *story_names]))
    planned_absent = set(valid_planned) & absent
    for group in (encounter_group, story_names, valid_planned):
        if not group:
            continue
        selected = list(dict.fromkeys(group))
        if group is not valid_planned and group is not encounter_group:
            selected = [name for name in selected if name not in absent]
            # 全部被表格判为不在场时，宁可退回无绑定角色也不虚构同框
            if not selected:
                return []
        elif group is valid_planned and planned_absent and len(valid_planned) == len(planned_absent):
            # 模型计划的主体全部被表格判为不在场：视为计划不可用，继续走叙事组
            continue
        return selected
    # 模型已经明确声明画面主体，但主体不是任何绑定角色（典型为“我/你”）时，
    # 不得再从用户输入或状态栏借一个仅被提及的角色来加载其 LoRA。
    if planned:
        return []
    for group in (
        _ordered_illustration_names(known, user_text),
        _ordered_illustration_names(known, present),
    ):
        if group:
            return list(dict.fromkeys(group))
    return []

def _protagonist_gender(ctx: CtxLike, repo_id: str, protagonist: str) -> str:
    """主人公性别（零 LLM）定序：①用户人设正文 → ②世界书主角条目 → ③通用表「性别」列。

    2026-09-20 用户定案：只服务主人公，且性别只作**画面事实**注入（不机械拼硬标签）。
    2026-11-05 用户定案（第 52 刀）：**「以 username 的用户设定为主，世界书相关主角的条目为辅」**
    ⇒ 人设排到最前：条目是剧情侧资料，会和用户自己写的设定冲突，冲突时以用户设定为准。
    三道都取不到 ⇒ `""`（调用方不注入，宁缺勿猜）。
    ⚠ 只认「女」「男」：`gender_from_text` 的声明式支会把原文吐回来（`性别：未知` ⇒ `未知`），
      那不是性别信号，必须继续往下走，不能注入。
    """
    name = str(protagonist or "").strip()
    if not name:
        return ""
    from app.services import scene_illustration, worldbook_store
    persona = worldbook_store.gender_from_text(str(ctx.get("user_persona") or ""), name)
    if persona in (worldbook_store.GENDER_FEMALE, worldbook_store.GENDER_MALE):
        return persona
    base = str(ctx.get("output_dir") or "").strip()
    if base:
        try:
            gender = worldbook_store.repo_protagonist_gender(base, repo_id, name)
        except Exception:  # noqa: BLE001 — 世界书读失败不得打断出图链
            gender = ""
        if gender:
            return gender
    return scene_illustration.gender_from_tables(
        _repo_tables_for_facts(ctx, repo_id), name,
    )

def _subject_gender_map(
    ctx: CtxLike, repo_id: str, names: list[str], *,
    protagonist: str, protagonist_gender: str, tables,
) -> dict[str, str]:
    """逐角色性别映射 `{角色名: "女"/"男"}`（零 LLM，第 46 刀）。

    ⚠ **用途仅限**「按画面主体的实际性别组成写人数词」（`1girl, 2boys` 这种）——
      **不做画面事实注入**（性别注入仍只对主人公，23 刀红线）。
    ⚠ 定序：主人公复用 `_protagonist_gender` 的结果（第 52 刀起＝人设优先）；**其余角色**
      仍按「世界书条目正文优先、通用表「性别」列兜底」——人设只描述用户自己，不能拿来判别人。
    ⚠ 解析不出的名**不进映射**（下游见缺 ⇒ 退回中性措辞，宁缺勿猜）。
    """
    from app.services import scene_illustration, worldbook_store
    base = str(ctx.get("output_dir") or "").strip()
    out: dict[str, str] = {}
    for raw in names:
        name = str(raw or "").strip()
        if not name or name in out:
            continue
        if protagonist and name == protagonist and protagonist_gender:
            out[name] = protagonist_gender
            continue
        gender = ""
        if base:
            try:
                gender = worldbook_store.repo_character_gender(base, repo_id, name)
            except Exception:  # noqa: BLE001 — 世界书读失败不得打断出图链
                gender = ""
        if not gender:
            gender = scene_illustration.gender_from_tables(tables, name)
        if gender:
            out[name] = gender
    return out

def _filter_illustration_appearance(
    appearance: str, actors: list[str], known: list[str],
) -> str:
    """视觉资料只描述已选角色，禁止旧角色外貌进入最终 Profile。

    段落头用通用「名字[：:]」识别（不限 known 白名单），这样 known 之外的角色段
    （如世界书 NPC 未进入 illustration_actor_names）也能被正确识别并过滤，
    否则会把非选中角色段当成选中角色的续行保留（陆莹纱混入缺陷）。
    """
    source = (appearance or "").strip()
    selected = set(actors)
    if not source or not known:
        return source
    if not selected:
        return ""
    # 通用段落头：行首「任意名字 + 冒号」，不再限定 known 白名单。
    marker = re.compile(r"^\s*([^\s：:]+)\s*[：:]")
    if not any(marker.match(line) for line in source.splitlines()):
        return source
    kept: list[str] = []
    include = False
    for line in source.splitlines():
        match = marker.match(line)
        if match:
            include = any(
                _same_actor_name(match.group(1).strip(), name) for name in selected
            )
        if include:
            kept.append(line)
    return "\n".join(kept).strip()

def _resolve_prev_tail_desc(ctx: CtxLike) -> str:
    """上楼层尾帧画面描述：历史里最后一条角色（assistant）回复正文 → 结尾画面。

    与生成时透传的 lastFrameDesc 同源同逻辑（同一提取函数 extract_story_frames），
    零新增持久化（P4 反查精神：历史正文即资产）。倒序找第一条非空 assistant 消息
    （对齐预设 lastCharMessage 的取法）；无历史 / 上一楼纯对白 → 空串
    （L0 输入缺失 → ambiguous，由前端坑C「有图前提」兜底）。
    """
    from app.services import story_frames
    for h in reversed(ctx.get("history") or []):
        if (h.get("role") or "") == "assistant" and (h.get("content") or "").strip():
            return story_frames.extract_story_frames(
                (h.get("content") or "").strip(),
            ).closing
    return ""

# 判据档单次调用的墙钟上限（项目红线：一切外部调用必须带超时，禁止无超时挂起）。
_ANCHOR_INTENT_TIMEOUT_SECONDS = 60.0
# shots 全文覆盖：本地 12B 一次要写整本分镜（实测云端 3.7 万字），60s 物理不够。
_STORYBOARD_ANCHOR_TIMEOUT_SECONDS = 300.0
_STORYBOARD_LOCAL_CONTEXT = 12288
_STORYBOARD_LOCAL_OUTPUT = 4800

def _frame_subject_names(raw) -> list[str]:
    """归一化「本帧主体名集合」（判据档 `subjects` / 词表档在场角色全集）。

    非序列或全空一律回空表 ⇒ 取材层视为「无信号」＝旧行为，这是 A′ 的零回归前提。
    """
    if not isinstance(raw, (list, tuple, set)):
        return []
    return [str(name).strip() for name in raw if str(name).strip()]

def _resolve_anchor_intent_list(ctx: CtxLike, text: str, raw: str) -> list[dict]:
    """判据原始输出 ⇒ **去重后的锚点列表**，再按面板数量取前 N（第 57 刀）。

    `count` 取 `ctx["illustration_batch_count"]`（面板「批量生图数量」）：
      · 0/缺省 ⇒ 1（单张：与 `resolve_anchor_intent` 同口径，取分最高、同分取正文更早）；
      · ≥ 锚点数 ⇒ 全部；
      · 否则 ⇒ 按判据 `score` 降序取前 N（结果仍保持正文原序）。
    `list[0]` 恒等于 `resolve_anchor_intent` 单条路径的锚点（两条链**同源**，不会各说各话）。
    任何解析失败 ⇒ `[]`（调用方回落已有单条路径/词表档）。
    """
    from app.services import scene_illustration

    items = scene_illustration.dedupe_anchor_intents(
        scene_illustration.parse_anchor_intents(raw), text,
    )
    # 2026-11-09 分镜序列：保留**去重后的正文序原始下标**，供 shot_plan 判断
    # 「相邻锚点是否被批量数裁掉」；旧路径只多一个诊断键，不影响选择/排序。
    items = [dict(item, original_index=index) for index, item in enumerate(items)]
    # 第 59 刀（用户定案 2026-09-25）：判据**显式打 0 分**＝「这个时刻不值得画」
    # ⇒ 无论批量上限多大都不为它建槽。⚠ 过滤落在本层（多批选择）而非
    # `select_anchor_intents` 本体——旧单锚点形态被 parse 层有意包装成 score=0
    # （零回归锁），本体过滤会误杀单条路径（真机回归 11 连红实锤）。
    # 2026-11-11 全文覆盖：shots 模式**不能按 score 过滤**——非高潮段（环境/过程/
    # 性描写）本来就低分，过滤掉就等于跳过整段；覆盖由 `paragraphs` 账本负责。
    if str(ctx.get("video_mode") or "") == "shots":
        return scene_illustration.coverage_anchor_intents(items, 0)
    items = [item for item in items if int(item.get("score") or 0) > 0]
    if not items:
        return []
    # 2026-11-11：shot 模式已在上方返回全部；非 shots 模式仍按批量数取前 N。
    return scene_illustration.select_anchor_intents(items, _anchor_batch_count(ctx))

def _anchor_batch_count(ctx: CtxLike) -> int:
    """面板「批量生图数量」：0/缺省/非法 ⇒ 1（单张，与改造前逐字一致）。"""
    try:
        value = int(ctx.get("illustration_batch_count") or 0)
    except (TypeError, ValueError):
        return 1
    return value if value >= 1 else 1

def _anchor_intent_viewpoint_hint(ctx: CtxLike) -> str:
    """第 57 刀 ④：把「画面人称」告知判据（**只加在调用侧，不动用户判据文本**）。

    用户口径（原话，第二次重申）：「第三人称是**内容产出再找视角展示完整内容**，而第一人称
    则是**先内容再核对主人公主视角内容进行筛分**。」
    ⇒ 第一人称下，**选点阶段**就该避开「只有退到远处／绕到对方背后才画得出来」的时刻；
    否则下游再筛也救不回。真机实锤（turn `9bb03d04`）：判据选了事后的**非接触帧**，
    取材窗口只给得出**整夜性场景** ⇒ 编译出「肉棒压在她臀上」这类**只能从外部看到**的画面
    ⇒ 第一人称成图**必然**呈现第三人称观感。

    ⚠ 刻意**不动 `DEFAULT_CLIMAX_ANCHOR_RUBRIC`**：该文件头明令「**不许往判据里加约束/加门**」
      （v7/v9/v10/v11 四次实测净亏）；本提示是**调用侧上下文**、不是判据正文
      ⇒ 用户手写的那份 rubric **逐字不变**、也**不需要 rubric A/B**。
    未手选人称（`""`＝自动）⇒ 返回空串 ⇒ user 消息**逐字节不变**（零回归锁）。
    """
    if str(ctx.get("illustration_viewpoint") or "").strip() != "first_person":
        return ""
    return (
        "画面人称：第一人称（镜头＝叙事者的眼睛、视野有限；叙事者本人不占画面，"
        "他的身体只在正文写到时以局部入画）。\n"
        "⇒ 选点时**优先**挑「就站在叙事者眼睛位置、一眼就能看到」的时刻；"
        "**避开**那些必须退远、绕到对方背后、或要同时看全两人全身才画得出来的时刻"
        "（那种帧在**选点阶段**就注定画不出来）。\n"
        "⇒ 文中「身后的人 / 对面的人」若指叙事者，写成「看向镜头 / 对镜头说话」；"
        "对白即使不生成音频，也要在 video_beats 写说话动作（开口/嘴唇开合/口型）。"
    )

def _illustration_anchor_intent(ctx: CtxLike, clean: str, sig: dict) -> tuple[str, dict]:
    """判据档：用「高潮点定位判据」（用户态配置，属主 illustration_prompt_store）判定锚点。

    只在**同轮无插画计划**（缺块路径，实测占多数回合）时参与。任一步不成立即返回
    `("", {})`，调用方顺序走现有中文词表（**零改动**）：
    判据为空 / 正文为空 / 无模型配置 / 调用异常 / 输出解析不出 anchor / anchor 不逐字落文。

    **本层常开**（2026-09-18 用户定案去掉启用开关）：它只是「词表档之前的一次更聪明的尝试」，
    失败有上界——最坏情况就是退回词表档，所以不需要一个「用不用它」的开关。

    观测四态（`illustration.anchor_intent`）：`skipped`（前置不足：判据空 / 正文空 / 无模型配置）、
    `error`（调用失败，带 error_type/message/耗时）、`invalid`（解析或 evidence 校验不过）、
    `ok`（带 anchor/composition/subjects/reason/耗时）。
    2026-10-19 新增第五态 `refused`：模型**安全层拒答**（正常 200 + 拒绝说明，不是异常）。
    真机实锤：R-18 正文下模型回「I can't help with ... sexually explicit content」，
    旧实现把它记成 `invalid`（看起来像 JSON 格式错），排查方向被带偏。拒答态同时记
    `raw_head` 原文首段，不必再复现。

    返回 `(anchor, detail)`：`detail` 供**取材层**判「锚点句是否自带画面」（A′ 用
    `subjects`），与 trace 字段同源；anchor 为空时 detail 恒为 `{}`。四态 trace 字段不动。
    """
    from app.services import illustration_prompt_store, scene_illustration, shot_reliability

    rubric = illustration_prompt_store.effective_climax_anchor_rubric()
    if not rubric:
        # store 侧保证非空（缺文件 / 坏 JSON / 留空都回缺省 v8）；这里是**防御性闸**：
        # 一旦 store 被替换或回归成可能返回空串，也必须「拿不到判据就不调模型、直接回词表」。
        run_trace.emit(
            ctx, "illustration.anchor_intent", status="skipped", reason="rubric_empty",
        )
        return "", {}
    text = (clean or "").strip()
    if not text:
        run_trace.emit(
            ctx, "illustration.anchor_intent", status="skipped", reason="narrative_empty",
        )
        return "", {}
    if not (ctx.get("chat_base") and ctx.get("chat_key") and ctx.get("chat_model")):
        run_trace.emit(
            ctx, "illustration.anchor_intent", status="skipped",
            reason="model_config_missing",
        )
        return "", {}
    raw_present = sig.get("present") or []
    if isinstance(raw_present, str):
        from app.services import shot_plan

        actors = [
            name for clause in shot_plan.split_top_level(raw_present)
            if (name := shot_plan._norm_actor_name(clause))
        ]
    else:
        actors = [str(name).strip() for name in raw_present if str(name).strip()]
    # 第 113 刀：shots 模式走「生成型全文覆盖」——编剧序言 + 编号正文 + 长超时 +
    # 截断续写 + 有界补段；非 shots 模式的 system/user/超时/调用次数逐字不变。
    storyboard = str(ctx.get("video_mode") or "") == "shots"
    if storyboard:
        from app.services import worldbook_store

        narrator, _ = worldbook_store.repo_protagonist_name(
            str(ctx.get("output_dir") or ""), str(ctx.get("repo_id") or ctx.get("thread_id") or ""),
            str(ctx.get("user_name") or ""),
        )
        preference = str(ctx.get("illustration_viewpoint") or "")
        viewpoint_hint = "\n".join(part for part in (
            f"本作主角：{narrator}" if narrator else "",
            "本轮使用第三人称旁观机位。" if preference == "third_person" else
            "逐拍判定视角。只有主角视野明确展开的拍才可用 pov。" if preference == "first_person" else "",
        ) if part)
    else:
        viewpoint_hint = _anchor_intent_viewpoint_hint(ctx)
    user = "\n\n".join(part for part in (
        # 第 57 刀 ④：画面人称（只 disclose，不约束判据正文）。未手选 ⇒ 空串 ⇒ 逐字不变。
        viewpoint_hint,
        f"在场角色：{'、'.join(actors)}" if actors else "",
        f"剧情正文（按自然段编号）：\n{scene_illustration.numbered_paragraphs(text)}"
        if storyboard else f"剧情正文：\n{text}",
    ) if part)
    started = time.monotonic()
    _lang = str(ctx.get("output_lang") or "").strip().lower()
    _lang = _lang if _lang in ("zh", "en", "ja", "ko") else output_lang.output_lang_from_state()
    scene_linked = storyboard and scene_illustration.reference_form(
        str(ctx.get("reference_form_override") or ""), ctx.get("template_disabled_slots"),
    ) == "cloud"
    system = scene_illustration.anchor_intent_system(
        rubric, storyboard=storyboard, lang=_lang, scene_linked=scene_linked,
        include_rubric=rubric.strip() != illustration_prompt_store.DEFAULT_CLIMAX_ANCHOR_RUBRIC.strip(),
    )
    if storyboard and not scene_linked:
        system = scene_illustration.STORYBOARD_GENERATION_PREAMBLE + system
        if sig.get("storyboard_first_frame_only"):
            system += "\n当前视频工作流只接受起始帧。该轮的 image_timing 用 first，image_source 留空。"
    # 第 121 刀（2026-11-15 DeepSeek 消融实锤）：防拦截预设按**模型来源**条件挂载。
    # 2026-10-19 的「不要套」是用**本机模型**测的（套上 → 空话且更贵）⇒ 本机继续跳过；
    # 云端模型**无预设 ⇒ 自我净化**（消融对照：NSFW 锚 8→0、image_facts 99→23、
    # 露骨事实 11→0，覆盖虽满但内容全空）⇒ 云端必须挂（A 方案 2026-11-10 判据同口径
    # 的生产延伸；probe `judge_anchors` 一直有，生产 `_illustration_anchor_intent` 是缺口）。
    _chat_base = str(ctx.get("chat_base") or "")
    _local_model = scene_illustration.is_local_chat_base(_chat_base)
    _preset_dir = str(ctx.get("preset_dir") or "")
    _preset_name = str(ctx.get("preset_name") or "")
    if _preset_dir.strip() and _preset_name.strip() and _local_model:
        # 2026-11-18：本机跳过（第 121 刀口径）必须可观测——本机中转转发云端模型会被
        # 误判本机 ⇒ 云端静默净化（消融实锤 NSFW 锚 8→0），静默让用户无从排查。
        run_trace.emit(
            ctx, "illustration.anchor_intent", status="info",
            note="本机端点跳过防拦截预设（第 121 刀口径）；若 chat_base 是本机中转"
                 "转发云端模型，预设被跳过会导致云端静默净化，请改直连或等待显式来源配置",
        )
    def _configured_system(rules: str) -> str:
        if not (_preset_dir.strip() and _preset_name.strip()) or _local_model:
            return rules
        report: dict = {}
        try:
            from app.services import image_prompt_profiles
            wrapped = image_prompt_profiles.system_with_preset(
                rules,
                {"actors": actors, "appearance": "", "narrative": text[:2000]},
                preset_dir=_preset_dir, preset_name=_preset_name,
                user_name=str(ctx.get("user_name") or ""),
                task_label="内部分镜判据任务",
                report=report,
            )
            # 第 126 刀：送达 canary——组装失败/文件缺失不再静默裸奔。
            if report.get("preset") != "assembled":
                run_trace.emit(
                    ctx, "illustration.anchor_intent", status="warning",
                    warning=f"防拦截预设未送达（{report.get('preset')}）"
                            "——本跑按无预设口径归因",
                )
            return wrapped
        except Exception as exc:  # noqa: BLE001 预设组装失败不阻断（与生图链同口径）
            run_trace.emit(
                ctx, "illustration.anchor_intent", status="warning",
                warning=f"防拦截预设组装失败：{type(exc).__name__}: {exc}"[:200],
            )
            return rules

    if not scene_linked:
        system = _configured_system(system)
    timeout = (
        _STORYBOARD_ANCHOR_TIMEOUT_SECONDS if storyboard
        else _ANCHOR_INTENT_TIMEOUT_SECONDS
    )
    # 本项目 Ollama 设置使用固定占位 key。其他兼容端点继续走文本 JSON 合同。
    structured = scene_illustration.storyboard_response_format(
        first_frame_only=bool(sig.get("storyboard_first_frame_only")),
        scene_linked=scene_linked,
    ) if (
        storyboard and _local_model and ctx.get("chat_key") == "ollama"
    ) else None
    if scene_linked:
        from app.services import scene_space_plan

        def plan_chat(rules: str, prompt: str, schema: dict, budget: int) -> str:
            return _llm.chat(
                ctx["chat_base"], ctx["chat_key"], ctx["chat_model"], _configured_system(rules), prompt,
                temperature=0.1, timeout=timeout, retries=1, **_proxy_kw(ctx),
                response_format=schema if structured else None,
                ollama_context=_STORYBOARD_LOCAL_CONTEXT if structured else None,
                max_tokens=budget,
                on_usage=lambda stats: run_trace.emit(
                    ctx, "model.usage", agent=schema["json_schema"]["name"],
                    model=str(ctx.get("chat_model") or ""), usage=stats,
                ),
            )

        try:
            anchors = scene_space_plan.plan(
                text, context="\n".join([viewpoint_hint, f"在场候选：{'、'.join(actors)}"]),
                camera_rules="\n" + scene_illustration._STORYBOARD_PRESENTATION_CONTRACT
                + scene_illustration._STORYBOARD_VIEWPOINT_CONTRACT,
                chat=plan_chat,
                on_spaces=lambda visits: run_trace.emit(
                    ctx, "illustration.scene_spaces", status="planned",
                    visits=[{"locale": visit.locale, "start": visit.start, "end": visit.end} for visit in visits],
                ),
            )
        except Exception as exc:  # noqa: BLE001 — 失败留痕，不能改用未分块的地点图
            run_trace.emit(ctx, "illustration.scene_spaces", status="error",
                           error_type=type(exc).__name__, error_message=str(exc)[:300])
            return "", {}
        ctx["illustration_anchor_intents"] = anchors
        run_trace.emit(ctx, "illustration.anchor_intent", status="ok" if anchors else "invalid",
                       anchors=anchors[:8], elapsed_seconds=round(time.monotonic() - started, 1))
        return (str(anchors[0]["anchor"]), anchors[0]) if anchors else ("", {})
    # ⚠ 2026-10-19 实测：这里**不要**套 `system_with_preset`（生图/视频链那层防拦截预设）。
    # 用同一段 R-18 正文对照过：不套 → 模型明确拒答「I can't analyze this content…」（311 字）；
    # 套上 → 变成一句空话「What can I help you with?」（25 字），**更糟且更贵**（+7,319 字预设）。
    # 锚点判定是「可选增强」，拒答时词表兜底本来就是正确路径，不必为它加防拦截层。
    recovered_prefix = False

    def _chat(prompt: str) -> str:
        nonlocal structured, recovered_prefix

        def invoke() -> str:
            return _llm.chat(
                ctx["chat_base"], ctx["chat_key"], ctx["chat_model"], system, prompt,
                temperature=0.2, timeout=timeout, **_proxy_kw(ctx),
                response_format=structured,
                ollama_context=_STORYBOARD_LOCAL_CONTEXT if structured else None,
                max_tokens=_STORYBOARD_LOCAL_OUTPUT if structured else None,
                on_usage=lambda stats: run_trace.emit(
                    ctx, "model.usage", agent="anchor_intent",
                    model=str(ctx.get("chat_model") or ""), usage=stats,
                ),
            )

        try:
            answer = invoke()
            if structured and not shot_reliability.json_complete(answer):
                if recovered := scene_illustration.complete_storyboard_prefix(answer):
                    recovered_prefix = True
                    run_trace.emit(ctx, "illustration.clip_boundaries", status="truncated_prefix")
                    return recovered
            return answer
        except Exception as exc:
            cause = exc.__cause__ or exc
            if structured and type(cause).__name__ == "LengthFinishReasonError":
                completion = getattr(cause, "completion", None)
                choices = getattr(completion, "choices", [])
                partial = getattr(choices[0].message, "content", "") if choices else ""
                if recovered := scene_illustration.complete_storyboard_prefix(str(partial or "")):
                    recovered_prefix = True
                    run_trace.emit(ctx, "illustration.clip_boundaries", status="truncated_prefix")
                    return recovered
            message = str(exc).lower()
            if structured is None or not any(term in message for term in ("schema", "response_format", "grammar")):
                raise
            structured = None
            return invoke()

    def _review_handoff(items: list[dict]) -> list[dict]:
        clips = scene_illustration.storyboard_handoff_inputs(text, items)
        if not clips:
            return items
        review_system = scene_illustration.STORYBOARD_HANDOFF_SYSTEM
        review_format = scene_illustration.storyboard_handoff_format() if structured else None
        try:
            raw_review = _llm.chat(
                ctx["chat_base"], ctx["chat_key"], ctx["chat_model"], review_system,
                json.dumps(clips, ensure_ascii=False), temperature=0.1, timeout=timeout, retries=1, **_proxy_kw(ctx),
                response_format=review_format,
                on_usage=lambda stats: run_trace.emit(
                    ctx, "model.usage", agent="storyboard_handoff",
                    model=str(ctx.get("chat_model") or ""), usage=stats,
                ),
            )
            reviewed, changed = scene_illustration.apply_storyboard_handoff_review(raw_review, items, clips)
            run_trace.emit(ctx, "illustration.storyboard_handoff", status="ok", reviewed=len(clips), changed=changed)
            return reviewed
        except Exception as exc:  # noqa: BLE001 提示词审阅失败时保留首次分镜
            run_trace.emit(ctx, "illustration.storyboard_handoff", status="error", error_type=type(exc).__name__)
            return items

    try:
        # 本地小模型 num_predict 有物理上限：截断的多锚点 JSON 只解析出 1 条，
        # 必须续写拼全（shots 专用；非 shots 保持单次调用逐字不变）。
        raw = shot_reliability.chat_json(_chat, user) if storyboard and not structured else _chat(user)
    except Exception as exc:  # noqa: BLE001 判据是可选增强：任何失败都必须静默降级到词表
        run_trace.emit(
            ctx, "illustration.anchor_intent", status="error",
            error_type=type(exc).__name__, error_message=str(exc)[:500],
            elapsed_seconds=round(time.monotonic() - started, 1),
        )
        return "", {}
    if storyboard:
        initial = scene_illustration.parse_anchor_intents(raw or "")
        presentation = recovered_prefix or any(
            "focus" in beat for item in initial for beat in item.get("video_beats") or []
        )
        if presentation and initial:
            initial = scene_illustration.ordered_presentation_clips(text, initial)
            if initial:
                raw = json.dumps({"anchors": initial}, ensure_ascii=False)
            # 覆盖号宣布完成也可能漏掉长自然段的结尾。逐字定位剩余片段，限次补拍。
            for _ in range(3):
                gaps = scene_illustration.storyboard_uncovered_text(text, initial)
                if not gaps:
                    break
                gap = gaps[-1]
                try:
                    missing = _chat(
                        f"{viewpoint_hint}\n只补以下原文，已完成的镜头不重拍。"
                        "这段的第一拍和最后一拍都要保留。anchor 从以下文本开头逐字摘，"
                        "clip_end 从文本最后一句逐字摘，末拍的 source 必须包含该 clip_end。"
                        "只输出该缺口的 anchors JSON，优先 1–2 段。\n\n"
                        f"{gap}"
                    )
                except Exception as exc:  # noqa: BLE001 — 留下已完成分镜供诊断
                    run_trace.emit(ctx, "illustration.clip_boundaries", status="gap_repair_error",
                                   error_type=type(exc).__name__)
                    break
                extra = scene_illustration.storyboard_gap_clips(
                    gap, scene_illustration.parse_anchor_intents(missing),
                )
                combined = scene_illustration.ordered_presentation_clips(text, [*initial, *extra])
                remaining = scene_illustration.storyboard_uncovered_text(text, combined)
                if sum(map(len, remaining)) >= sum(map(len, gaps)):
                    break
                initial = combined
                raw = json.dumps({"anchors": initial}, ensure_ascii=False)
                run_trace.emit(ctx, "illustration.clip_boundaries", status="gap_repaired",
                               remaining=sum(map(len, remaining)))
        issues = scene_illustration.storyboard_clip_issues(text, initial)
        if issues and not recovered_prefix:
            try:
                diagnostics = "\n".join(issues[:12])
                reference_repair = ""
                if any(item.get("image_timing") == "at" for item in initial):
                    draft = json.dumps(initial, ensure_ascii=False)
                    if len(draft) <= 12000:
                        reference_repair = (
                            f"\n\n上一次的分镜草稿：\n{draft}\n"
                            "沿用草稿中已正确的段界和节拍。修正中段参考图时，先在已有的后续拍中找关键构图，"
                            "复制该拍的 source 作为 image_source，再按这一个画面填写 image_facts。"
                        )
                revised = _chat(
                    f"{user}\n\n请一次重做完整 JSON，修正这份上次结果的检查项：\n"
                    f"{diagnostics}{reference_repair}"
                )
                candidate = scene_illustration.parse_anchor_intents(revised or "")
                problems = scene_illustration.storyboard_clip_issues(text, candidate)
                old_gaps = scene_illustration.storyboard_uncovered_ranges(text, initial) if presentation else []
                chosen = (
                    bool(candidate)
                    and any(item.get("clip_end") for item in candidate)
                    and (not presentation or any(
                        "focus" in beat for item in candidate for beat in item.get("video_beats") or []
                    ))
                    and len(problems) < len(issues)
                    and (not presentation or all(
                        any(left <= start and end <= right for left, right in old_gaps)
                        for start, end in scene_illustration.storyboard_uncovered_ranges(text, candidate)
                    ))
                    and scene_illustration.paragraph_coverage(text, candidate)["covered"]
                    >= scene_illustration.paragraph_coverage(text, initial)["covered"]
                )
                if chosen:
                    raw = (
                        json.dumps({"anchors": scene_illustration.ordered_presentation_clips(text, candidate)},
                                   ensure_ascii=False)
                        if presentation else revised
                    )
                run_trace.emit(ctx, "illustration.clip_boundaries", status="revised" if chosen else "warning",
                               issues=problems if chosen else issues)
            except Exception as exc:  # noqa: BLE001 初稿仍可按既有方式消化
                run_trace.emit(ctx, "illustration.clip_boundaries", status="warning", issues=issues,
                               error_type=type(exc).__name__)
    # 第 156 刀：出处闸观测（判据凭空补的手被丢弃了多少）。整轮一份，随 trace 出。
    pose_report: dict = {}
    anchor, detail = scene_illustration.resolve_anchor_intent(text, raw or "", pose_report)
    # 拒答识别（2026-10-19）：拒答是「正常 200 + 一段拒绝说明」，不是异常 ⇒ 必须单独判，
    # 否则永远被记成 `invalid`（「解析不出锚点」），和真正的 JSON 格式错混在一起无法区分。
    refused = bool(prompt_clean.REFUSAL_RE.search(prompt_clean.restore_jailbreak(raw or "")))
    # 第 57 刀：同步落一份**去重 + 取前 N** 的多锚点列表进 ctx（多批生图的地基）。
    # ⚠ 只在能解析出锚点时写；单张路径的返回值 `(anchor, detail)` **逐字不变**
    #   （`resolve_anchor_intent` 仍是「分最高那条」的老语义 —— 零回归锁）。
    if anchor:
        if storyboard:
            items = scene_illustration.parse_anchor_intents(raw or "")
            if not presentation:
                items = scene_illustration.dedupe_anchor_intents(items, text)
            # 覆盖账本补段（有界：≤6 轮、每轮 ≤4 批、无进展即停、总墙钟 20 分钟——
            # 轮×批×单判据超时叠出来最坏 ~2h，同 thread 排队消息会一直让位重试，
            # 2026-11-18 加总预算）；补段失败不拖垮主判定——退回初始锚点，
            # 缺口如实进 trace 与 ctx，由分镜层显式告警。
            error = ""
            gap_diag: dict
            try:
                if presentation:
                    gap_diag = {"gap_passes": 0, "added": 0,
                                "coverage": scene_illustration.paragraph_coverage(text, items)}
                else:
                    items, gap_diag = scene_illustration.fill_storyboard_gaps(
                        text, items, chat=_chat, viewpoint_hint=viewpoint_hint,
                        budget_seconds=1200.0, report=pose_report,
                    )
            except Exception as exc:  # noqa: BLE001 同上：可选增强必须有失败上界
                error = f"{type(exc).__name__}: {exc}"[:500]
                gap_diag = {
                    "gap_passes": 0, "added": 0,
                    "coverage": scene_illustration.paragraph_coverage(text, items),
                }
            if not scene_linked:
                items = _review_handoff(items)
            ctx["illustration_anchor_intents"] = scene_illustration.coverage_anchor_intents(
                items, 0,
            )
            if presentation:
                final_issues = scene_illustration.storyboard_clip_issues(text, ctx["illustration_anchor_intents"])
                final_gaps = scene_illustration.storyboard_uncovered_text(text, ctx["illustration_anchor_intents"])
                run_trace.emit(ctx, "illustration.presentation", status="warning" if final_issues or final_gaps else "ok",
                               issues=final_issues, uncovered_chars=sum(map(len, final_gaps)))
            coverage = gap_diag["coverage"]
            ctx["illustration_coverage_gaps"] = list(coverage["gaps"])
            run_trace.emit(
                ctx, "illustration.coverage",
                status="error" if error else (
                    "warning" if coverage["gaps"] else "ok"
                ),
                total=coverage["total"], covered=coverage["covered"],
                gaps=coverage["gaps"], gap_passes=gap_diag["gap_passes"],
                added=gap_diag["added"],
                **({"error_message": error} if error else {}),
                **({"budget_stop": gap_diag["budget_stop"]}
                   if gap_diag.get("budget_stop") else {}),
            )
        else:
            ctx["illustration_anchor_intents"] = _resolve_anchor_intent_list(
                ctx, text, raw or "",
            )
    elapsed = round(time.monotonic() - started, 1)
    if not anchor:
        run_trace.emit(
            ctx, "illustration.anchor_intent",
            # 拒答与「解析不出」分开记：前者是模型安全层拒绝（改 prompt/预设可救），
            # 后者是输出格式问题（改合同/解析器可救）——混在一起就查不出方向。
            status="refused" if refused else "invalid",
            refused=refused,
            raw_chars=len(raw or ""), parsed=bool(detail),
            anchor_candidate=str(detail.get("anchor") or "")[:120],
            # 原文首段（截断）：拒答时能直接看到是哪类拒绝，不用再复现一次。
            raw_head=(raw or "")[:200],
            elapsed_seconds=elapsed,
        )
        return "", {}
    run_trace.emit(
        ctx, "illustration.anchor_intent", status="ok",
        anchor=anchor[:120], composition=detail.get("composition") or "",
        subjects=detail.get("subjects") or [], reason=detail.get("reason") or "",
        elapsed_seconds=elapsed,
        # 第 57 刀 · 观测补口（2026-09-24 用户问「选的是不是高分」）：把判据的**完整榜单**
        # （含 score）记下来 —— 此前只记「选中那条」，打分发生了却丢掉。
        # ⚠ 仅进诊断 trace，不进提示词（score 不外泄到生图链路）。
        anchors=(ctx.get("illustration_anchor_intents") or [])[:8],
        # 第 156 刀：出处闸（判据给出的 hands 在本帧文本里找不到任何手部线索 ⇒ 已丢弃）。
        # 只在该轮真丢了东西时出现——空列表不写，旧 trace 字段形状不变。
        **({"pose_facts_dropped": pose_report["pose_facts_dropped"]}
           if pose_report.get("pose_facts_dropped") else {}),
        # 第 158 刀：`target`↔`relation` 不自洽的**观测计数**（只统计；成稿已由
        # target 优先保护 ⇒ 这组数字只服务「T3 要不要升硬闸」的决策）。
        **({"pose_conflicts": pose_report["pose_conflicts"]}
           if pose_report.get("pose_conflicts") else {}),
    )
    return anchor, detail

def _illustration_anchor_offset(reply: str, request: dict) -> int | None:
    """在最终显示正文中定位插画槽；本地兜底 anchor 被正则改写时重新选高潮段。

    第 58 刀（2026-09-24 用户口径）：插图插到**段落下方**，不切进段落中间 ——
    句尾偏移统一吸附到所在段落的末尾（主图／extras／首尾帧同走本口，一处吸附全覆盖）。
    """
    from app.services import scene_illustration

    snap = scene_illustration.snap_offset_to_paragraph_end
    # 首尾帧模式：主槽=首帧图（尾帧 :last 副槽由前端追加楼层末尾），首帧画面锚正文
    # 第一段——主图用的「高潮纠偏/末段兜底」会把开篇铺垫改判到中央/末尾
    # （2026-08-29 用户验收问题①），firstlast 不走那套纠偏。
    if str(request.get("video_mode") or "") == "firstlast":
        offset: int | None = scene_illustration.first_frame_anchor_offset(reply)
        return snap(reply, offset) if offset is not None else None
    if str(request.get("video_mode") or "") == "shots":
        # 第 167 刀（C）：分镜锚点走三级定位；全不匹配 ⇒ 丢槽（None），
        # **绝不回退高潮段**（回退到无关段落会制造假事实且不留痕）。
        from app.services import shot_plan as _shot_plan

        location = _shot_plan.locate_shot_anchor(
            reply, str(request.get("anchor") or ""))
        if location["tier"] == "missing":
            request["anchor_missing"] = True
            return None
        if location["tier"] == "fuzzy":
            request["anchor_relocated"] = True
            request["anchor_similarity"] = location["similarity"]
        offset = location["offset"]
        return snap(reply, offset) if offset is not None else None
    offset = scene_illustration.illustration_anchor_offset(
        reply, str(request.get("anchor") or ""),
    )
    if offset is None and request.get("allow_anchor_fallback"):
        final_anchor = scene_illustration.fallback_illustration_anchor(reply)
        if final_anchor:
            offset = scene_illustration.illustration_anchor_offset(reply, final_anchor)
    return snap(reply, offset) if offset is not None else None

def _build_image_prompt(ctx: CtxLike, *, paragraph: str, appearance: str,
                        wardrobe: str, locale: str) -> tuple[str, int, list[str]]:
    """零 LLM 组装自动插画提示词，并复用 IMAGE_PROMPT 清洗规则。"""
    from app.services import image_prompt_extract as ipe, scene_illustration
    from app.services.regex_engine import Placement

    card_name = (ctx.get("card_name") or "").strip()
    known = [str(name).strip() for name in (ctx.get("illustration_actor_names") or [])
             if str(name).strip()]
    actors = [name for name in known if name in (paragraph or "")]
    if card_name and card_name in (paragraph or "") and card_name not in actors:
        actors.append(card_name)
    if not actors and card_name:
        actors.append(card_name)
    request = scene_illustration.build_scene_request(
        paragraph=ipe.restore_jailbreak(paragraph),
        appearance=appearance,
        wardrobe=wardrobe,
        locale=locale,
        actors=actors,
    )
    prompt = _apply_regex(ctx, request.prompt, Placement.IMAGE_PROMPT, is_prompt=True)
    return prompt.strip(), ipe.infer_motion(paragraph), request.actors
