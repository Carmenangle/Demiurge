"""上下文装配域（原 agent_graph A 簇，逐字节搬移）。

逐字节自 agent_graph.py 搬移（方案 B 第一步，见 docs/memory/agent-graph-seam-plan-2026-09-16.md）；
行为等价由既有测试网 + 搬移块 sha1 校验保证。
"""

from __future__ import annotations
from app.services.agent_contracts import CtxLike
import logging
import re
import time
from typing import Any
from app.services import run_trace
from app.services import output_lang
from app.services import llm as _llm
from app.services.agent_support import (  # noqa: F401  跨簇底座
    _proxy_kw,
)
from app.services.cast_resolver import resolve_cast

_LOG = logging.getLogger("uvicorn.error")

def _resolve_agent_cfg(agent_id: str) -> dict | None:
    """读自定义 Agent 预设：空 agent_id / 查不到 → None（走内置默认，与单 agent 一致）。"""
    if not (agent_id or "").strip():
        return None
    try:
        from app.services import agent_store
        return agent_store.get_agent(agent_id)
    except Exception:  # noqa: BLE001
        return None


def _resolve_skills(agent_cfg: dict | None) -> list[str]:
    """技能提示词片段：有预设按其 skillIds（空=不用），无预设用全部已启用（与单 agent 一致）。"""
    try:
        from app.services import skills_store
        if agent_cfg is not None:
            return skills_store.fragments_by_ids(agent_cfg.get("skillIds") or [])
        return skills_store.enabled_prompt_fragments()
    except Exception:  # noqa: BLE001
        return []


def _render_user_persona(ctx: CtxLike) -> str:
    """无预设扮演时组装用户人设片段（有预设走 personaDescription marker，不重复注入）。
    名+描述任一非空即渲染，让角色知道'用户是谁'。"""
    name = (ctx.get("user_name") or "").strip()
    desc = (ctx.get("user_persona") or "").strip()
    if not (name or desc):
        return ""
    head = f"【用户扮演（{name}）】" if name else "【用户扮演】"
    return head + ("\n" + desc if desc else "")


def _bound_card_names(ctx: CtxLike) -> list[str]:
    names = [str(name).strip() for name in (ctx.get("card_names") or []) if str(name).strip()]
    opening = str(ctx.get("opening_card_name") or ctx.get("card_name") or "").strip()
    if opening and opening not in names:
        names.insert(0, opening)
    return list(dict.fromkeys(names))


def _recent_character_context(ctx: CtxLike) -> str:
    """角色回退只看最近一条 AI 剧情，避免更早楼层角色持续滞留。"""
    for item in reversed(ctx.get("history") or []):
        if item.get("role") != "assistant":
            continue
        content = str(item.get("content") or "").strip()
        if content:
            return content[-2000:]
    return ""


def _mentioned_bound_names(names: list[str], text: str) -> list[str]:
    """角色名有包含关系时优先最长实体；独立出现的短名仍保留。"""
    spans: list[tuple[int, int, str]] = []
    for name in names:
        start = 0
        while start < len(text):
            index = text.find(name, start)
            if index < 0:
                break
            spans.append((index, index + len(name), name))
            start = index + len(name)
    accepted: list[tuple[int, int, str]] = []
    for span in sorted(spans, key=lambda item: (-(item[1] - item[0]), item[0])):
        if any(span[0] < other[1] and other[0] < span[1] for other in accepted):
            continue
        accepted.append(span)
    matched = {name for _start, _end, name in accepted}
    return [name for name in names if name in matched]


def _active_fallback_names(names: list[str], text: str) -> list[str]:
    """从最近剧情按角色最后一次出现的分句排除明确离场者。"""
    selected: list[str] = []
    for name in _mentioned_bound_names(names, text):
        index = text.rfind(name)
        if index < 0:
            continue
        tail = text[index + len(name):]
        clause = re.split(r"[，,。！？!?；;\n]", tail, maxsplit=1)[0][:80]
        departure = _CHARACTER_DEPARTURE.search(clause)
        returned = _CHARACTER_RETURN.search(clause)
        negated = _NEGATED_DEPARTURE.search(clause)
        if departure and not negated and (not returned or returned.start() < departure.start()):
            continue
        selected.append(name)
    return selected


# `[在场]` 追加的人设预算：只约束「仅因在场入选」的卡，不改变旧三条入选路径与单卡回退。
# 第一张仅在场卡始终允许（保证纯机制书 + 多卡时至少有一个在场角色进 prompt），
# 后续追加卡按字段原文字数累计，超预算记 trace 后跳过，避免多张富描述卡撑爆 system。
_PRESENT_PERSONA_EXTRA_BUDGET = 12_000


def _status_line_value(snapshot: str, label: str) -> str:
    """读取状态栏里指定单行的最后一个值；与图像链 `_status_snapshot_value` 同口径。"""
    matches = re.findall(
        rf"(?m)^\s*\[{re.escape(label)}\]\s*(.*?)\s*$",
        snapshot or "",
    )
    return matches[-1].strip() if matches else ""


def _latest_status_present(ctx: CtxLike, names: list[str]) -> list[str]:
    """最新一条非空 AI 剧情里的 `[在场]`，只认绑定卡名。

    只看最新一条 AI 消息：最新剧情没有 `<status>` 就按「本轮没有在场证据」处理，
    不回溯更旧的快照——旧快照可能已离场，拿它补人设会把「对应场合」变成「上一场」。
    与图像链一样只读 `<status>` 块，避免把正文里的普通提及当成在场；解析失败只降级为
    「没有在场证据」，不阻断人设链。
    """
    if not names:
        return []
    try:
        from app.services import roleplay_agency

        for item in reversed(ctx.get("history") or []):
            if item.get("role") != "assistant":
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            snapshot = roleplay_agency.extract_status_snapshot(content)
            if not snapshot:
                return []
            line = _status_line_value(snapshot, "在场")
            return _mentioned_bound_names(names, line) if line else []
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 状态栏坏了不能阻断人设解析
        _LOG.warning("cast 状态栏在场解析失败（按无在场处理）: %s", exc)
    return []


def _card_source(ctx: CtxLike, selected_name: str = "") -> tuple[str, str]:
    """作品用卡/世界书/正则的读取 base：**快照优先**。

    新建作品时卡已快照进作品文件夹（<outputDir>/<卡名>/角色卡/）；命中则运行时读快照——
    改源库的卡不回灌已建作品（快照隔离）。无快照（存量作品/未快照）→ 回退源库 characterDir。
    返回 (base, card_name)；两值任一空表示无卡，调用方各自处理。
    """
    card_name = selected_name or ctx.get("opening_card_name") or ctx.get("card_name") or ""
    character_dir = ctx.get("character_dir") or ""
    if not card_name:
        return character_dir, card_name
    try:
        from app.services import character_store
        snap = character_store.repo_card_base(
            ctx.get("output_dir") or "", ctx.get("repo_id") or "", card_name,
        )
        if snap:
            return snap, card_name
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 读失败退回 character_dir，但卡来源降级
        _LOG.warning("卡快照读取失败（上下文退回 character_dir，卡来源降级）: %s", exc)
    return character_dir, card_name


def _apply_work_persona(ctx) -> None:
    """作品绑定的用户人设**快照优先**：命中 <outputDir>/<卡名>/persona.json 则覆盖 ctx 的
    user_name/user_persona（改设置里的人设不回灌已建作品）；无快照保留前端透传值。就地改写。"""
    # 仓库显式绑定了人设（前端标 persona_bound）→ 用前端透传值，不被作品快照覆盖
    if ctx.get("persona_bound"):
        return
    card_name = ctx.get("card_name") or ""
    output_dir = ctx.get("output_dir") or ""
    if not (card_name and output_dir):
        return
    try:
        from app.services import character_store
        snap = character_store.read_work_persona(output_dir, card_name)
    except Exception:  # noqa: BLE001
        return
    if not isinstance(snap, dict):
        return
    ctx.user_name = str(snap.get("name") or "")
    ctx.user_persona = str(snap.get("content") or "")


def _resolve_persona(character_dir: str, card_name: str) -> str:
    """按作品关联的角色卡组装 persona 系统片段。无卡/读不到 → 空串（回退通用对话）。

    character_dir 由调用方经 _card_source(ctx) 得到（快照优先，回退源库）。
    """
    if not ((character_dir or "").strip() and (card_name or "").strip()):
        return ""
    try:
        from app.services import character_card, character_store
        card = character_store.read_card(character_dir, card_name)
        return character_card.build_persona_system(card) if card else ""
    except Exception:  # noqa: BLE001
        return ""


def _resolve_personas(
    ctx: CtxLike, query: str = "", *, opening_only: bool = False, fallback_query: str = "",
    worldbook_names: list[str] | None = None,
) -> str:
    """只注入本轮出场角色的非空 description；首轮固定为开场卡。

    2026-11-09：选角证据新增最新 `<status>` 的 `[在场]`，解决多卡 + 纯机制世界书
    （无角色条目）时只能靠点名/上轮正文、在场角色选不上的问题。旧三条证据与单卡
    回退顺序不变；`[在场]` 只追加未入选的绑定卡，且只对「仅因在场入选」的卡应用
    追加预算，避免多张富描述卡撑爆 system。
    """
    names = _bound_card_names(ctx)
    opening = str(ctx.get("opening_card_name") or ctx.get("card_name") or "").strip()
    if opening_only:
        cast = resolve_cast(names, opening_only=True, opening_name=opening)
    else:
        direct = _mentioned_bound_names(names, query)
        explicit = list(worldbook_names or [])
        fallback = _active_fallback_names(names, fallback_query) if fallback_query else []
        present = _latest_status_present(ctx, names)
        cast = resolve_cast(
            names, mentioned=direct, worldbook=explicit, fallback=fallback, present=present,
        )
    selected = cast.selected

    profiles: list[str] = []
    personalities: list[str] = []
    scenarios: list[str] = []
    dialogue_examples: list[str] = []
    injected_names: list[str] = []
    present_extra_chars = 0
    dropped_for_budget: list[str] = []
    try:
        from app.services import character_store, instruction_provenance
        for name in selected:
            base, card_name = _card_source(ctx, name)
            card = character_store.read_card(base, card_name) if base and card_name else None
            description = str((card or {}).get("description") or "").strip()
            if not description:
                continue
            block_chars = len(description) + sum(
                len(str((card or {}).get(key) or "").strip())
                for key in ("personality", "scenario", "mes_example")
            )
            source = cast.sources.get(name, "")
            if (
                source == "present"
                and present_extra_chars > 0
                and present_extra_chars + block_chars > _PRESENT_PERSONA_EXTRA_BUDGET
            ):
                dropped_for_budget.append(card_name)
                continue
            profiles.append(instruction_provenance.wrap(
                f"角色卡：{card_name}",
                f"【角色：{card_name}】\n{description}",
            ))
            for key, target in (
                ("personality", personalities),
                ("scenario", scenarios),
                ("mes_example", dialogue_examples),
            ):
                value = str((card or {}).get(key) or "").strip()
                if value:
                    target.append(instruction_provenance.wrap(
                        f"角色卡：{card_name}:{key}",
                        f"【角色：{card_name}】\n{value}",
                    ))
            injected_names.append(card_name)
            if source == "present":
                present_extra_chars += block_chars
    except Exception:  # noqa: BLE001
        profiles = []
        personalities = []
        scenarios = []
        dialogue_examples = []
        injected_names = []
    ctx["_selected_persona_names"] = injected_names
    ctx["_selected_persona_personality"] = "\n\n".join(personalities)
    ctx["_selected_persona_scenario"] = "\n\n".join(scenarios)
    ctx["_selected_persona_examples"] = "\n\n".join(dialogue_examples)
    run_trace.emit(
        ctx, "cast.resolved", agent="cast",
        members=cast.members, present=cast.present, selected=cast.selected,
        responders=cast.responders, injected=injected_names,
        sources=cast.sources, dropped_for_budget=dropped_for_budget,
    )
    if not profiles:
        return ""
    selection = (
        "【本轮角色卡描述】只按角色名使用下列实际出场角色的描述；"
        "不得把一名角色的外貌、经历或行为特征转移给另一名角色。"
    )
    return selection + "\n\n" + "\n\n".join(profiles)


def _profile_llm_fallback(
    ctx: CtxLike, scene_spec: dict[str, Any],
    *,
    system_override: str | None = None,
    quality_override: str | None = None,
) -> tuple[str, str]:
    """同轮成稿被清空（锚点重定向且无存活视觉事实）时，补一次携带当前防拦截预设的
    LLM 调用，按纠正后正文重写图像 Profile（Krea2 英文画面）。

    这是「防拦截生效」的兜底：旧实现在此直接掉本地模板、完全没有 LLM 参与，
    防拦截预设自然无从谈起。这里复用 image_prompt_profiles.generate 的
    system/校验/重写链，并用 system_with_preset 把当前防拦截预设接到独立调用上；
    scene_spec 里的 protected_narrative（防拦截原文）经 _scene_for_model 作为模型输入，
    本地校验则用 _scene_for_facts 的还原事实，两层各司其职。
    返回 (compiled_profile, strategy)；失败返回 ("", "")，调用方回退本地事实兜底。

    system_override / quality_override（2026-10-25 用户提示词模版）：非空即优先于
    内置 _SYSTEMS / 内置质量行；None = 内置现行为。
    """
    profile = str(scene_spec.get("profile") or "anima_tags")
    # 插桩（2026-09-18）：静默早退此前在 trace 上完全不可见——排查「提示词为什么
    # 掉了词表兜底」时会误判成「模型返回空」，实际可能根本没发起调用。
    if not (ctx.get("chat_base") and ctx.get("chat_key") and ctx.get("chat_model")):
        run_trace.emit(
            ctx, "illustration.profile_llm_fallback",
            status="skipped", reason="model_config_missing", profile=profile,
        )
        return "", ""
    if not str(scene_spec.get("narrative") or "").strip():
        run_trace.emit(
            ctx, "illustration.profile_llm_fallback",
            status="skipped", reason="narrative_empty", profile=profile,
        )
        return "", ""
    from app.services import image_prompt_profiles

    def _generate(system: str, user: str) -> str:
        # 2026-09-01 用户定案：插画兜底 LLM 也走流式，实时读 token 输入输出，
        # 30s 无 token 即断（llm.build_model streaming 读超时），不再用 60s 总超时。
        guarded = image_prompt_profiles.system_with_preset(
            system, scene_spec,
            preset_dir=str(ctx.get("preset_dir") or ""),
            preset_name=str(ctx.get("preset_name") or ""),
            user_name=str(ctx.get("user_name") or ""),
            # 2026-09-01 用户定案：生图提示词要像剧情一样稳定——带完整预设防拦截。
            head_only=False,
        )
        started = time.monotonic()
        chars = [0]
        last_token = [started]
        last_heartbeat = [started]

        def _on_delta(delta: str) -> None:
            now = time.monotonic()
            last_token[0] = now
            chars[0] += len(delta)
            if now - last_heartbeat[0] >= 20:
                last_heartbeat[0] = now
                try:
                    run_trace.emit(
                        ctx, "model.stream_progress", agent="illustration_fallback",
                        elapsed_seconds=round(now - started, 1),
                        visible_chars=chars[0],
                    )
                except Exception as exc:
                    _LOG.debug("agent_context_assembly::_on_delta 兜底异常: %s", exc)
                    pass

        return _llm.chat_messages_stream(
            ctx["chat_base"], ctx["chat_key"], ctx["chat_model"],
            [{"role": "system", "content": guarded}, {"role": "user", "content": user}],
            on_delta=_on_delta, temperature=0.4, retries=2, **_proxy_kw(ctx),
            provider_profile=ctx.get("provider_profile") or "openai_compatible",
            # 成本观测（第 150 刀审计）：此前只落 strategy/耗时，不落 usage ⇒
            # 逐镜 fallback 的 token 成本无法归因（真机一轮 13 次）。
            on_usage=lambda stats: run_trace.emit(
                ctx, "model.usage", agent="illustration_fallback",
                model=str(ctx.get("chat_model") or ""), usage=stats,
            ),
        )

    diagnostics: dict[str, object] = {}
    started_at = time.monotonic()
    try:
        scene_spec = {
            **scene_spec,
            "output_lang": output_lang.ctx_output_lang(ctx),
        }
        compiled = image_prompt_profiles.generate(
            profile, scene_spec, _generate, diagnostics,
            # ⚠ 2026-10-20 回退：曾在此传 allow_repair=False 省掉一次 LLM 往返（实测 93.5s→约58s），
            # 但 `docs/tech-manual/A-roleplay-illustration/03-backend-illustration-pipeline.md:343-345`
            # 记着 **2026-09-01 用户确认**：单次不重写会让提示词**明显简略**，必须保留这一次带因重写。
            # 用户同期口径也是「只要结果是好的就没问题」⇒ 质量优先，不砍这一轮。
            allow_repair=True,
            system_override=system_override,
            quality_override=quality_override,
        )
    except Exception as exc:  # noqa: BLE001
        # 插桩（2026-09-18）：此前只记 status=error，全量 trace 里 700+ 条 error
        # 无任何原因，无法区分「超时/连接失败」与「上游 4xx」。补类型/消息/耗时。
        run_trace.emit(
            ctx, "illustration.profile_llm_fallback", status="error",
            profile=profile,
            error_type=type(exc).__name__,
            error_message=str(exc)[:500],
            elapsed_seconds=round(time.monotonic() - started_at, 1),
        )
        return "", ""
    if not compiled or not str(compiled).strip():
        run_trace.emit(
            ctx, "illustration.profile_llm_fallback", status="empty",
            profile=profile, strategy=diagnostics.get("strategy"),
            elapsed_seconds=round(time.monotonic() - started_at, 1),
            # 2026-10-19 补口：`ok` 分支本来就记这三项，`empty` 分支却没记 ⇒
            # 「模型拒答」与「清洗剥离后为空」在 empty 里分不出来（今天那次 93.5s 的 empty
            # 就无法判断是不是安全层拦截）。三者组合可判定拦截发生在哪一环。
            first_raw_chars=diagnostics.get("first_raw_chars"),
            first_empty=diagnostics.get("first_empty"),
            first_refusal=diagnostics.get("first_refusal"),
            repair_raw_chars=diagnostics.get("repair_raw_chars"),
        )
        return "", ""
    strategy = str(diagnostics.get("strategy") or "llm_retargeted")
    strategy_map = {
        "direct": "llm_retargeted",
        "repaired": "llm_retargeted+repair",
        "fallback": "llm_retargeted_fallback",
    }
    final_strategy = strategy_map.get(strategy, strategy)
    run_trace.emit(
        ctx, "illustration.profile_llm_fallback",
        status="ok", strategy=final_strategy, output_chars=len(compiled),
        profile=profile,
        elapsed_seconds=round(time.monotonic() - started_at, 1),
        # 插桩（2026-09-18）：原始返回长度/剥离后是否为空/是否命中拒答句式——
        # 三者组合可判定拦截发生在「上游返回空」「模型拒答」还是「清洗剥离」。
        first_raw_chars=diagnostics.get("first_raw_chars"),
        first_empty=diagnostics.get("first_empty"),
        first_refusal=diagnostics.get("first_refusal"),
        repair_raw_chars=diagnostics.get("repair_raw_chars"),
        repair_empty=diagnostics.get("repair_empty"),
        repair_refusal=diagnostics.get("repair_refusal"),
        field_ledger=diagnostics.get("field_ledger"),
        first_errors=diagnostics.get("first_errors") or [],
        repair_errors=diagnostics.get("repair_errors") or [],
        # 优化项②（2026-09-19）：语言违例的根因形态——CJK 占比高＝整篇中文叙事（远因，
        # 预设语言偏好压过模板），占比极低＝个别人名残留（近因，本地可清洗）。此前两条
        # 都只报「必须为纯英文」同一串，trace 里分不出该修哪一层。
        first_cjk_chars=diagnostics.get("first_cjk_chars"),
        first_cjk_ratio=diagnostics.get("first_cjk_ratio"),
        # 2026-09-20 用户口径：自然语言档必须「定格成静止一帧」，不得写气味 / 声音 / 台词 /
        # 心理。与 CJK 观测同源，只记事实（命中的词面列表），不参与判死。
        first_unpaintable_terms=diagnostics.get("first_unpaintable_terms"),
    )
    return compiled, final_strategy


def _card_visual_profiles(ctx: CtxLike, query: str) -> str:
    """角色卡模式的生图外貌真源；只读取本轮出现的绑定卡，未命中时回退开场卡。"""
    names = _bound_card_names(ctx)
    selected = [name for name in names if name in query]
    if not selected and names:
        selected = [str(ctx.get("opening_card_name") or ctx.get("card_name") or names[0])]
    profiles: list[str] = []
    try:
        from app.services import character_store
        for name in selected:
            base, card_name = _card_source(ctx, name)
            card = character_store.read_card(base, card_name) if base and card_name else None
            if not card:
                continue
            description = str(card.get("description") or "").strip()
            if description:
                profiles.append(f"{card_name}：{description}")
    except Exception:  # noqa: BLE001
        return ""
    return "\n".join(profiles)


def _illustration_appearance(ctx: CtxLike) -> str:
    selected = str(ctx.get("_illustration_visual_profiles") or "").strip()
    if ctx.get("appearance_source") in {"worldbook", "character_card"}:
        return selected
    return selected or str(ctx.get("persona") or "").strip()


def _worldbook_session_state_path(ctx: CtxLike) -> str:
    """世界书稳定序列的持久化文件路径（2026-09-13 动态区外置配套）。

    与 repo 快照同目录（`<output_dir>/<仓库名>/`，见 worldbook_store.repo_snapshot_path），
    重启后锚点段不重排、前缀跨进程延续。取不到 output_dir/repo_id 时返回空串 → 不落盘。
    """
    from app.services import repo_meta
    base = str(ctx.get("output_dir") or "").strip()
    repo_id = str(ctx.get("repo_id") or ctx.get("thread_id") or "").strip()
    if not (base and repo_id):
        return ""
    return str(repo_meta.engine_repo_dir(base, repo_id) / "worldbook_session.json")


def _worldbook_session_key(ctx: CtxLike) -> str:
    """世界书稳定序列的会话键（2026-09-12，P4-roleplay 配套）。

    取「作品」粒度（output_dir + repo_id/thread_id）：同一作品连续推进的剧情共享一条序列，
    换作品/换线程各自独立。取不到任何一项时返回空串 → 调用方退回无状态的重排版
    assemble_selection（不引入跨轮状态）。
    """
    parts = [
        str(ctx.get("output_dir") or "").strip(),
        str(ctx.get("repo_id") or ctx.get("thread_id") or "").strip(),
    ]
    return "|".join(part for part in parts if part)


def _resolve_worldbook(
    ctx: CtxLike, query: str, *, use_greenlight: bool = True,
) -> str:
    """卡内嵌世界书：constant 常驻 + 非常驻按当前上下文语义检索，组装注入文本。

    查询用「最近历史 + 本轮输入」以贴合当前剧情。无卡/无书/读不到 → 空串。
    `use_greenlight=False`：聊天室用，跳过每轮约 8k token 的世界书绿灯 LLM，
    只保留 BM25/keyword/constant 的确定性命中。
    """
    ctx["_selected_worldbook_indices"] = []
    ctx["_keyword_worldbook_indices"] = []
    ctx["_worldbook_character_names"] = []
    # 召回段（每轮重排）单独外带：调用方把它放尾部动态块，避免它一变就把其后整段前缀打掉。
    ctx["_worldbook_recall_text"] = ""
    # 动态段（动态区外置）同样外带：锚点条目【剧情进展·动态】区 + 会话中途新锚点。
    ctx["_worldbook_dynamic_text"] = ""
    try:
        from app.services import embed_resolution, worldbook
        from app.services.rag_backend import EmbedConfig
        book = _repo_worldbook(ctx)
        entries = worldbook.parse_entries(book)
        if not entries:
            return ""
        cfg = embed_resolution.resolve_or(EmbedConfig(
            ctx.get("embed_base", ""), ctx.get("embed_key", ""),
            ctx.get("embed_model", "") or "text-embedding-3-small",
            proxy=ctx.get("embed_proxy", ""),
        ))
        def notify_initial_index(count: int) -> None:
            run_trace.emit(
                ctx, "worldbook.index", status="started", initial=True, count=count,
            )
            sink = ctx.get("stream_sink")
            if callable(sink):
                sink({"rag_status": {
                    "state": "start", "kind": "worldbook", "count": count,
                }})

        worldbook.schedule_index(
            ctx.get("repo_id", ""), entries, cfg, on_initial=notify_initial_index,
            on_backfill=_worldbook_metadata_backfill(ctx, entries),
        )
        scan = _worldbook_scan_text(ctx, query)
        ctx["_worldbook_scan_chars"] = len(scan)
        # P1 绿灯决策（2026-10-22，对标 ST SP·数据库）：候选=白名单池元数据（不给正文），
        # 决策上下文=最近 2 条消息**全文**（宽于检索 scan 的尾 1800 字）。选中条目经
        # recall_override **替换召回轨**（BM25 退场）；keyword 点名与 constant 仍保底。
        # ran 且无 error ⇒ 用绿灯结果（选空也压制 BM25，同 A/B 语义）；否则退回 BM25。
        recall_override = None
        if use_greenlight:
            greenlight = _worldbook_greenlight(ctx, entries, query)
            recall_override = (
                greenlight.positions if greenlight.ran and not greenlight.error else None
            )
        # 会话内稳定序列（2026-09-12）：条目按首次激活顺序单调追加 → 注入文本跨轮只增不改，
        # 上游前缀缓存才能命中（重排版每轮整块换序，位于其后的历史与尾部合同全部作废）。
        # 取不到会话键时退回无状态的重排版，行为与改动前一致。
        session_key = _worldbook_session_key(ctx)
        selection = (
            worldbook.assemble_selection_stable(
                ctx.get("repo_id", ""), entries, scan, cfg, session_key=session_key,
                state_path=_worldbook_session_state_path(ctx) or None,
                recall_override=recall_override,
            )
            if session_key
            else worldbook.assemble_selection(ctx.get("repo_id", ""), entries, scan, cfg)
        )
        if getattr(selection, "retired", None):
            # 锚点退役（2026-10-22）：旧弧线锚点连续 N 轮未命中被移出稳定序列（前缀收缩一次）。
            run_trace.emit(ctx, "worldbook.anchor_retired",
                           count=len(selection.retired),
                           identities=[i[:40] for i in selection.retired[:10]])
        ctx["_selected_worldbook_indices"] = selection.indices
        ctx["_worldbook_dropped"] = selection.dropped
        current_keyword_indices = set(worldbook.keyword_match_indices(entries, query))
        selected_current_indices = current_keyword_indices.intersection(selection.indices)
        ctx["_keyword_worldbook_indices"] = [
            index for index in selection.indices if index in selected_current_indices
        ]
        bound_names = _bound_card_names(ctx)
        activated_text = "\n".join(
            entry.content + "\n" + entry.comment + "\n" + "\n".join(entry.keys)
            for position, entry in enumerate(entries)
            if (entry.source_index if entry.source_index >= 0 else position)
            in selected_current_indices
        )
        ctx["_worldbook_character_names"] = _mentioned_bound_names(bound_names, activated_text)
        # 提取世界规则条目（含约束词的 entry）供 Narrative CI 的世界规则诊断
        _RULE_HINT_RE = re.compile(
            r"(?:不可|禁止|不得|必须|应当|务必|严禁|绝不|永远不要|只有|唯一)", re.IGNORECASE
        )
        ctx["_world_rules"] = [
            entry.content.strip()
            for entry in entries
            if _RULE_HINT_RE.search(entry.content or "")
        ][:20]
        ctx["_worldbook_recall_text"] = selection.recall_text
        ctx["_worldbook_dynamic_text"] = getattr(selection, "dynamic_text", "")
        return selection.text
    except Exception as exc:  # noqa: BLE001
        # 兜底保留（世界书读失败不该打断正文），但「书读坏了」与「没书」原本症状逐字相同
        # ——都是空串、零留痕，现场只能靠读代码分辨。补一条失败事件。
        run_trace.emit(ctx, "worldbook.resolve_failed", error=str(exc)[:200])
        return ""


def _worldbook_greenlight(ctx: CtxLike, entries: list, query: str):
    """P1 每轮绿灯决策（失败/未配置不抛，由调用方判 ran/error 决定是否退回 BM25）。"""
    from app.services import worldbook_greenlight
    try:
        result = worldbook_greenlight.greenlight_select(
            entries, ctx.get("history") or [], query,
            base_url=ctx.get("chat_base", ""), api_key=ctx.get("chat_key", ""),
            model=ctx.get("chat_model", ""),
        )
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 决策链任何意外都不得阻断世界书组装
        return worldbook_greenlight.GreenlightResult(error=f"greenlight 异常：{exc}"[:200])
    if result.ran or result.error:
        run_trace.emit(
            ctx, "worldbook.greenlight",
            picks=len(result.positions), dropped=result.dropped, chars=result.chars,
            error=result.error[:120], recursion=len(result.recursion),
            topped_up=len(result.topped_up),
            entries=[entries[p].comment[:24] for p in result.positions[:12]
                     if 0 <= p < len(entries)],
        )
    return result


def _worldbook_metadata_backfill(ctx: CtxLike, entries: list):
    """P1 元数据兜底闭包（挂 schedule_index 后台线程）：缺/过期元数据 ⇒ 补生成写回快照。

    返回 None 表示不挂（无 output_dir/repo_id）；有则返回闭包。闭包内部对
    「快照文件不存在/缺凭证/无需补」全部安全短路，绝不抛。
    """
    from app.services import worldbook_greenlight, worldbook_store
    output_dir = ctx.get("output_dir") or ""
    repo_id = ctx.get("repo_id") or ""
    if not (output_dir and repo_id):
        return None
    path = worldbook_store.repo_snapshot_path(output_dir, repo_id)
    base_url = ctx.get("chat_base", "") or ""
    api_key = ctx.get("chat_key", "") or ""
    model = ctx.get("chat_model", "") or ""

    def _run() -> None:
        try:
            if not path.is_file():
                return
            worldbook_greenlight.backfill_repo_metadata(
                path, entries, base_url=base_url, api_key=api_key, model=model,
            )
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 兜底链任何意外都不得影响索引线程
            _LOG.warning("世界书元数据兜底闭包失败：%s", exc)

    return _run


def _worldbook_scan_text(ctx: CtxLike, query: str, *, history_chars: int = 1800) -> str:
    """世界书激活窗口：本轮输入 + 最近一组对话，不扫描整段旧历史。"""
    recent: list[str] = []
    for message in reversed(ctx.get("history") or []):
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        recent.append(content)
        if len(recent) >= 2:
            break
    history = "\n".join(reversed(recent))[-max(0, history_chars):]
    return "\n".join(part for part in (history, (query or "").strip()) if part).strip()


def _worldbook_sources(ctx: CtxLike) -> list[dict]:
    """读取卡快照/源卡与绑定独立书，仅供首次建立小仓库世界书快照。"""
    from app.services import character_store, worldbook_store
    books: list[dict] = []
    # `card_name` 原本只在下面的 for 里绑定；无绑定卡时循环不执行，独立书兜底段会读到
    # 未赋值变量 ⇒ UnboundLocalError，并被 `_resolve_worldbook` 的兜底吞成空串（零留痕），
    # 连带把 `_curator_worldbook_fn` 那条调用链一起打断。缺省成空串＝「没有可当书名的卡」。
    card_name = ""
    for name in _bound_card_names(ctx):
        character_dir, card_name = _card_source(ctx, name)
        if character_dir and card_name:
            embedded = character_store.read_worldbook(character_dir, card_name)
            if isinstance(embedded, dict):
                books.append(embedded)
    wb_dir = ctx.get("worldbook_dir") or ""
    wb_name = ctx.get("worldbook_name") or ""
    if wb_dir and not wb_name and card_name:
        wb_name = card_name
    if wb_dir and wb_name:
        standalone = worldbook_store.read_book(wb_dir, wb_name)
        if isinstance(standalone, dict):
            books.append(standalone)
    return books


def _repo_worldbook(ctx: CtxLike) -> dict | None:
    """返回当前小仓库世界书；首次读取从绑定来源复制，之后只读隔离快照。"""
    from app.services import worldbook_store
    output_dir = ctx.get("output_dir") or ""
    repo_id = ctx.get("repo_id") or ctx.get("thread_id") or ""
    if output_dir and repo_id:
        existing = worldbook_store.read_repo_snapshot(output_dir, repo_id)
        if existing is not None:
            return existing
        return worldbook_store.ensure_repo_snapshot(output_dir, repo_id, _worldbook_sources(ctx))
    sources = _worldbook_sources(ctx)
    if not sources:
        return None
    entries: list[dict] = []
    for source in sources:
        raw = source.get("entries")
        values = raw.values() if isinstance(raw, dict) else raw
        entries.extend(item for item in (values or []) if isinstance(item, dict))
    return {"entries": entries}


# 机制层评论前缀（与 worldbook_store._MECHANISM_TITLE_PREFIXES 同义；此处只读，
# 不反向依赖那个模块的私有常量，避免 lint-imports 同层违规）。
_MECHANISM_COMMENT_PREFIXES = ("系统判定机制", "全局机制", "局部机制")


def _curator_writable_indices(ctx: CtxLike, repo_id: str) -> frozenset[int]:
    """curator 的**可写条目集**＝本轮召回集 **剔除机制层** ＋ **补上在场角色的角色卡**。

    2026-09-23 根因修复。原先直接用 `_selected_worldbook_indices`，而 `constant=True` 的条目
    「全程恒开、全文注入」⇒ **永远落在可写集里**；角色卡（constant=False）只有被召回时才在。
    ⇒ curator 要记录「谢若冰的最新状态」时，谢若冰角色卡不可写、而伪机制条目永远可写
    ⇒ 状态只能灌进「全局机制·{{user}}(少宗主)」。真机实锤：那条 175 字符的正文**通篇是
    谢若冰的身体状态**（「谢若冰数日夜被洛渊以龟头碾磨宫口，身体渐次贪欢上瘾…」），
    标题却叫「全局机制」；另一条 39 字符的「龙阳决与双修」写的是「星织恋…往返抚弄其经脉」
    ⇒ 「经脉」于是**每轮无条件注入**。curator prompt 本就写着「机制条目默认只读／角色条目
    是最主要的 worldbook_update 对象」，是**可写集与 prompt 不一致**才逼它写错地方。

    与 `_curator_worldbook_context_fn`（展示视图）共用，保证「看得到＝写得进」。
    取不到世界书时退回旧口径（不改变行为）。
    """
    selected = list(ctx.get("_selected_worldbook_indices") or [])
    try:
        from app.services import worldbook_store

        book = worldbook_store.read_repo_snapshot(ctx.get("output_dir") or "", repo_id) or {}
        entries = book.get("entries") or []
    except Exception:  # noqa: BLE001 取不到就退回旧口径
        return frozenset(selected)
    if not entries:
        return frozenset(selected)
    out: set[int] = set()
    for i in selected:
        e = entries[i] if 0 <= i < len(entries) else None
        cm = str((e or {}).get("comment") or "")
        if cm.split("·", 1)[0].strip() in _MECHANISM_COMMENT_PREFIXES:
            continue                      # 机制层默认只读（与 curator prompt 一致）
        out.add(i)
    names = {
        str(n).strip() for n in (ctx.get("_worldbook_character_names") or ())
        if str(n).strip()
    }
    for i, e in enumerate(entries):
        cm = str(e.get("comment") or "")
        if cm.startswith("角色卡·") and cm.split("·", 1)[1].strip() in names:
            out.add(i)
    return frozenset(out)


def _curator_worldbook_context(ctx: dict, repo_id: str) -> str:
    from app.services import worldbook_store
    if not _repo_worldbook(ctx):
        return ""
    return worldbook_store.repo_snapshot_context(ctx.get("output_dir") or "", repo_id)


_CURATOR_WORLDBOOK_SHARE = 0.3


def _curator_worldbook_max_chars(ctx: CtxLike) -> int:
    """Curator 世界书视图上限：用户上下文预算的 30%（默认 20k → 6k）。

    2026-11-12：旧实现写死 6000 字符，调大 contextMaxTokens 不生效。返回 0 时
    由 `repo_snapshot_context` 的默认上限兜底（预算未配置/无限）。
    """
    from app.services import agent_context
    setting = ctx.get("context_max_tokens")
    budget = agent_context.resolve_history_budget(
        setting if isinstance(setting, int) else 0,
        ctx.get("preset_sampling"),
    )
    return max(1, int(budget * _CURATOR_WORLDBOOK_SHARE)) if budget > 0 else 0


def _curator_worldbook_context_fn(ctx: CtxLike, repo_id: str):
    from app.services import worldbook_store
    base = ctx.get("output_dir") or ""
    if not (base and repo_id and _repo_worldbook(ctx)):
        return None
    allowed = _curator_writable_indices(ctx, repo_id)

    def context(window_text: str) -> str:
        # 2026-08-30 成本实锤：整本世界书快照 ≈2万字符/轮（JSON 转义后实测 4.4 万字符）。
        # curator 的世界书改写范围本就限定在本轮相关条目（allowed），视图只给这些条目、
        # 按与正文的命中排序并截断到片段预算——改写能力保留，全书参照撤销。
        # 2026-11-12：上限改为按用户上下文预算派生（30%），不再写死 6000。
        max_chars = _curator_worldbook_max_chars(ctx)
        kwargs = {"max_chars": max_chars} if max_chars > 0 else {}
        return worldbook_store.repo_snapshot_context(
            base, repo_id, query=window_text or "",
            allowed_indices=allowed, **kwargs,
        )

    return context


def _curator_worldbook_fn(ctx: CtxLike, repo_id: str):
    from app.services import worldbook_store
    base = ctx.get("output_dir") or ""
    if not (base and repo_id and _repo_worldbook(ctx)):
        return None
    allowed = _curator_writable_indices(ctx, repo_id)

    def apply(ops):
        rejected = []
        for op in ops:
            if not isinstance(op, dict) or str(op.get("op") or "").strip() != "worldbook_update":
                continue
            raw_index = op.get("index")
            if raw_index is None:  # 原 int(None)→TypeError→None，显式化
                index = None
            else:
                try:
                    index = int(raw_index)
                except ValueError:
                    index = None
            if index not in allowed:
                rejected.append(index)
        run_trace.emit(
            ctx, "worldbook.update_scope", allowed_indices=sorted(allowed),
            rejected_indices=rejected,
        )
        rejections: list[dict[str, object]] = []
        applied = worldbook_store.apply_repo_ops(
            base, repo_id, ops, allowed_update_indices=allowed,
            rejections=rejections,
        )
        if rejections:
            run_trace.emit(
                ctx, "worldbook.ops_rejected", repo_id=repo_id, rejections=rejections,
            )
        return applied

    return apply


def _resolve_regex_scripts(ctx: CtxLike) -> list:
    """合并全局正则 + 本作品卡内嵌正则 → RegexScript 列表。读一次缓存到 ctx。

    全局跨作品生效在前，卡内嵌在后（ST 顺序：GLOBAL→SCOPED）。读不到任一侧不影响另一侧。
    """
    cached = ctx.get("_regex_scripts")
    if cached is not None:
        return cached
    scripts: list = []
    try:
        from app.services import regex_engine, regex_store
        # ① 全局正则（跨作品，存 data/regex_scripts.json）
        for raw in regex_store.load_scripts():
            scripts.append(regex_engine.from_st_dict(raw))
        # ② 预设级正则（仅当前激活预设生效，存预设 JSON 的 regexScripts 键）
        preset_dir = ctx.get("preset_dir") or ""
        preset_name = ctx.get("preset_name") or ""
        if preset_dir and preset_name:
            from app.services import preset_store
            for raw in preset_store.read_regex(preset_dir, preset_name):
                scripts.append(regex_engine.from_st_dict(raw))
        # ③ 卡内嵌正则（随卡、仅该卡，快照优先回退源库）
        from app.services import character_store
        for name in _bound_card_names(ctx):
            character_dir, card_name = _card_source(ctx, name)
            if not (character_dir and card_name):
                continue
            for raw in character_store.read_regex(character_dir, card_name):
                scripts.append(regex_engine.from_st_dict(raw))
    except Exception:  # noqa: BLE001
        scripts = []
    ctx["_regex_scripts"] = scripts
    return scripts


def _apply_regex(ctx: CtxLike, text: str, placement: int, *,
                 is_prompt: bool = False, depth: int | None = 0,
                 skip_depth_gated: bool = False) -> str:
    """在指定 placement 上跑后端侧正则（存储/发送档，不含 markdownOnly 显示档——那在前端）。

    skip_depth_gated：处理本轮实时输入时置真，跳过深度门控（历史楼层）脚本，避免刚输入的当前轮被
    「删 history 最后一条用户消息」等历史级删除正则误擦成空（本架构 live 输入尚未入历史）。
    """
    if not text:
        return text
    scripts = _resolve_regex_scripts(ctx)
    if not scripts:
        return text
    try:
        from app.services import regex_engine
        return regex_engine.run_scripts(
            text, placement, scripts,
            is_markdown=False, is_prompt=is_prompt, depth=depth,
            skip_depth_gated=skip_depth_gated,
        )
    except Exception:  # noqa: BLE001
        return text


def _history_messages(ctx: CtxLike) -> list[dict]:
    """把 ctx.history 转成真实的多轮消息（保留 user/assistant role），供 chat_messages 用。
    替代旧的 history_text 折叠——历史作真实对话轮出现，模型更好衔接、role 不被抹平。"""
    out: list[dict] = []
    for h in (ctx.get("history") or []):
        content = (h.get("content") or "").strip()
        if content:
            out.append({"role": h.get("role") or "user", "content": content})
    return out


def _resolve_preset(
    ctx: CtxLike, worldbook_text: str, *, scene: str = "", affinity: float | None = None, turn: int = 0,
    history: list[dict] | None = None,
) -> tuple[list[dict], float | None, bool, list[str], list[str]]:
    """有激活偏置预设 → 组装带 role 的多条消息 + 采样温度 + 是否含历史 marker + 命中的思维链(尾/头)。
    无预设/读不到 → ([], None, False, [], [])。

    保留每片段自身 role（system/user/assistant 少样本片段不再被折叠），chatHistory marker 处原位
    插入历史（ST 深度注入语义）。marker 填充：卡字段 + 世界书 + 用户人设。
    history=None 读 ctx 全量历史；剧情模式传入瘦身后的上一次剧情轮（story_history.last_story_round）。
    思维链按 scene/affinity/turn 真状态条件选（select_chains），尾部注入遵守最严、头部随 system。
    """
    ctx["_preset_sampling"] = {}
    preset_dir = ctx.get("preset_dir") or ""
    preset_name = ctx.get("preset_name") or ""
    if not (preset_dir and preset_name):
        return [], None, False, [], []
    try:
        from app.services import preset_store
        preset = preset_store.read_preset(preset_dir, preset_name)
        if not preset:
            return [], None, False, [], []
        selected_names = [
            str(name).strip() for name in (ctx.get("_selected_persona_names") or [])
            if str(name).strip()
        ]
        history = (ctx.get("history") or []) if history is None else history
        # ST 深度重注入范式：{{lastUserMessage}}=本轮实时输入（未入历史），{{lastCharMessage}}=历史里
        # 最后一条 AI 消息。配套「擦除历史最后一条用户消息 + 在指定深度重注入 {{lastUserMessage}}」越甲。
        last_char = ""
        for h in reversed(history):
            if (h.get("role") or "") == "assistant" and (h.get("content") or "").strip():
                last_char = (h.get("content") or "").strip()
                break
        markers = {
            "char_name": "、".join(selected_names),
            "char_description": (ctx.get("persona") or "").strip(),
            "char_personality": str(ctx.get("_selected_persona_personality") or "").strip(),
            "scenario": str(ctx.get("_selected_persona_scenario") or "").strip(),
            "dialogue_examples": str(ctx.get("_selected_persona_examples") or "").strip(),
            "worldbook": worldbook_text or "",
            "persona": (ctx.get("user_persona") or "").strip(),
            "user_name": (ctx.get("user_name") or "").strip(),
            "last_user_message": (ctx.get("message") or "").strip(),
            "last_char_message": last_char,
        }
        messages = preset_store.assemble_messages(preset, markers, history)
        has_hist = preset_store.has_history_marker(preset)
        chains_tail, chains_head = preset_store.select_chains(
            preset, scene=scene, affinity=affinity, turn=turn)
        # 思维链（含状态栏模板）与其它预设内容一致做宏替换，避免 {{user}}/{{char}} 字面漏进提示词→被模型照抄进正文
        chains_tail = [preset_store.substitute_macros(c, markers) for c in chains_tail]
        chains_head = [preset_store.substitute_macros(c, markers) for c in chains_head]
        params = preset_store.sampling_params(preset)
        ctx["_preset_sampling"] = params
        # 2026-09-04 设置整合：trace 里的 temperature 取 settings 全局（权威源），
        # preset 顶层 sampling 字段保留但仅作旧 settings 迁移期兼容——新链路已迁移完毕。
        # 若 settings 缺该字段，回退 preset 字段。
        _ps_raw = ctx.get("preset_sampling")
        _ps = _ps_raw if isinstance(_ps_raw, dict) else {}
        _t = _ps.get("temperature")
        if not isinstance(_t, (int, float)) or isinstance(_t, bool):
            _t = params.get("temperature")
        temp = _t
        return (messages, (float(temp) if isinstance(temp, (int, float)) else None),
                has_hist, chains_tail, chains_head)
    except Exception:  # noqa: BLE001
        return [], None, False, [], []


def _tool_on(agent_cfg: dict | None, key: str) -> bool:
    """工具开关：无预设全开（原行为）；有预设按其 tools 配置，缺省 True。"""
    if agent_cfg is None:
        return True
    return ((agent_cfg.get("tools") or {}).get(key, True))


def _has_mcp(agent_cfg: dict | None) -> bool:
    """本轮是否有可用 MCP 外部工具：有预设看其 mcpServerIds 非空；无预设看全局已启用服务器。
    为真才在 supervisor 里放出 tool_agent 分派（无 MCP 时该 route 不激活，与原多 Agent 行为一致）。"""
    try:
        if agent_cfg is not None:
            return bool(agent_cfg.get("mcpServerIds"))
        from app.services import mcp_store
        return bool(mcp_store.enabled_servers())
    except Exception:  # noqa: BLE001
        return False


def _agent_system(ctx: CtxLike, base: str) -> str:
    """按预设/风格/技能拼 system_prompt（与单 agent _build 对齐）：
    自定义预设的 systemPrompt 完全替换人设，memory 作长期记忆，风格模板+技能追加。"""
    cfg = ctx.get("agent_cfg")
    sp = (cfg.get("systemPrompt").strip() if cfg and (cfg.get("systemPrompt") or "").strip() else base)
    if cfg and (cfg.get("memory") or "").strip():
        sp += "\n\n【长期记忆（关于用户/偏好）】\n" + cfg["memory"].strip()
    st = (ctx.get("style_template") or "").strip()
    if st:
        try:
            from app.services.image_prompt_style import guidance_for
            sp += "\n\n【生图提示词写法】" + guidance_for("", ctx.get("gen_model", ""), st)
        except Exception as exc:  # noqa: BLE001 [EXC-留痕] 附加失败不阻断，但 system 缺该段
            _LOG.warning("生图提示词写法指导附加失败（system 缺少该段，写法约束弱化）: %s", exc)
    frags = ctx.get("skill_frags") or []
    if frags:
        sp += "\n\n【用户自定义技能】\n" + "\n".join(f"- {f}" for f in frags)
    return sp


def _temperature(ctx: CtxLike, default: float) -> float:
    cfg = ctx.get("agent_cfg")
    if cfg and isinstance(cfg.get("temperature"), (int, float)):
        return cfg["temperature"]
    return default


_CHARACTER_DEPARTURE = re.compile(
    r"离开|离场|退出|告辞|走远|远去|消失|不在|已经走了|已走|返回(?:自己的|原来的)?(?:房间|住处|领地)",
)


_CHARACTER_RETURN = re.compile(r"回来|回到|返回现场|重新出现|进入|走进|来到|抵达|仍在|还在|留下")


_NEGATED_DEPARTURE = re.compile(r"没有离开|并未离开|未离开|不曾离开|没有走|并未走")
