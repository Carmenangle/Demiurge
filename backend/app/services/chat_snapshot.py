"""前端消息流快照：按 thread_id 落盘成 JSON 文件，作为对话流的可靠真源。

与 chat_memory（langgraph checkpoint）分工不同：
  - chat_snapshot：前端显示与模型历史的真源，含工作流卡等非对话消息，入模前再筛文本。
  - chat_memory  ：仅在快照文件尚不存在时兼容旧会话，不得复活快照中已删除的消息。
前端 localStorage 仅作快取，关浏览器/清端口/换 origin 都不丢，因真源在磁盘。
"""
import hashlib
import json
import math
import os
import re
import threading
import time

from app.config import DATA_DIR
from app.services.pathnames import safe_seg

import logging

_LOG = logging.getLogger("uvicorn.error")

SNAP_DIR = DATA_DIR / "chat_snapshots"   # 旧位置/未配置仓库文件夹时的回退
# 中断半成品落盘后缀（唯一属主，三处消费方对齐）：
#   - generation_store.persist_text(interrupted=True)    → 快照文本拼该后缀（刷新后仍可识别）
#   - chat_memory.append_turn(interrupted=True)          → checkpoint 文本拼该后缀
#   - agent_graph._resume_interrupted_messages           → 下一轮靠「尾部是它」触发断点续写
# 改动标记必须三处同步，否则跨轮续写识别静默失效（2026-09-04 收口实锤）。
INTERRUPT_MARKER = "（已打断）"
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_REVISIONS: dict[str, int] = {}
_REVISIONS_PATH = DATA_DIR / "chat_revisions.json"


def _load_revisions() -> dict[str, int]:
    try:
        raw = json.loads(_REVISIONS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(k): int(v) for k, v in raw.items() if isinstance(v, (int, float))}


_REVISIONS.update(_load_revisions())  # 重启后恢复各 thread 最新 revision（防旧保存覆盖压缩结果）


def _persist_revisions(revisions: dict[str, int]) -> None:
    try:
        _REVISIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _REVISIONS_PATH.write_text(
            json.dumps(revisions, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # 持久化失败不阻断保存，仅退回内存闸


def _thread_lock(thread_id: str) -> threading.Lock:
    key = _safe(thread_id)
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _safe(thread_id: str) -> str:
    """thread_id 一般是 uuid 或 'home'，仍兜底过滤非法文件名字符（不去两端，空则 home）。"""
    return safe_seg(thread_id or "home", "home", strip=False)


def _legacy_path(thread_id: str):
    """旧落点：backend/data/chat_snapshots/<id>.json。"""
    return SNAP_DIR / f"{_safe(thread_id)}.json"


def _path(thread_id: str):
    """会话记录落点：配了"仓库文件夹"则随图片同落 <仓库文件夹>/<作品名>/chat.json，
    否则回退旧位置。thread_id == repo_id，复用 repo_meta 的作品文件夹命名（保中文）。

    惰性迁移：新位置无文件但旧位置有 → 搬过去（一次性，静默失败回退旧位置），
    让存量会话在下次打开时平滑归位，无需用户手动操作。
    """
    from app.services import repo_meta
    output_dir = repo_meta.output_dir_from_state()
    if not output_dir:
        return _legacy_path(thread_id)
    # 子仓库先从旧扁平/UUID 文件夹惰性搬到嵌套位置 <父名>/<子名>/（幂等），再取其下 chat.json
    folder = repo_meta.migrate_legacy_folder(output_dir, thread_id)
    new_path = folder / "chat.json"
    if not new_path.exists():
        legacy = _legacy_path(thread_id)
        if legacy.is_file():
            try:
                new_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(legacy, new_path)
            except OSError:
                return legacy  # 搬迁失败 → 继续用旧位置，不丢数据
    return new_path


def last_write_at(thread_id: str) -> float:
    """快照文件最近写入时间（epoch 秒）；不存在/读不到返回 0。

    供聊天主动发起判定「用户刚聊过就别打扰」——快照是聊天历史的真源，mtime 比前端
    自报时间可靠（换端/刷新后仍然成立）。
    """
    try:
        return _path(thread_id).stat().st_mtime
    except OSError:
        return 0.0


def _save_unlocked(thread_id: str, messages: list) -> None:
    p = _path(thread_id)
    p.parent.mkdir(parents=True, exist_ok=True)  # 仓库文件夹或旧 SNAP_DIR，按解析结果建
    tmp = p.with_suffix(".json.tmp")
    clean = [
        _without_dialogue(item)
        if isinstance(item, dict) and "dialogue" in item and not _verified_dialogue(thread_id, item)
        else item
        for item in messages
    ]
    tmp.write_text(json.dumps(clean, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _without_dialogue(item: dict) -> dict:
    return {key: value for key, value in item.items() if key != "dialogue"}


def _dialogue_fingerprint(item: dict) -> str:
    text = item.get("text")
    parts = item.get("parts")
    if isinstance(parts, list):
        part_text = "".join(str(part.get("text") or "") for part in parts
                            if isinstance(part, dict) and part.get("type") == "text")
        if part_text and part_text != text:
            return ""
    if not isinstance(text, str) or not text.strip():
        return ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _verified_dialogue(thread_id: str, item: dict) -> dict | None:
    dialogue = item.get("dialogue")
    fingerprint = _dialogue_fingerprint(item) if isinstance(dialogue, dict) else ""
    if not fingerprint or not isinstance(dialogue, dict):
        return None
    delta = dialogue.get("relation_delta")
    memory = dialogue.get("memory_candidate")
    if (
        item.get("role") != "assistant" or item.get("route") != "chat"
        or item.get("system") or item.get("poke") or item.get("interrupted")
        or dialogue.get("thread_id") != thread_id or not isinstance(item.get("id"), str) or not item["id"]
        or dialogue.get("message_id") != item.get("id") or not item.get("speaker")
        or dialogue.get("speaker") != item.get("speaker")
        or dialogue.get("reply_fingerprint") != fingerprint
        or not isinstance(delta, (float, int)) or isinstance(delta, bool)
        or not -5 <= delta <= 5 or not math.isfinite(delta)
        or not isinstance(memory, str) or len(memory) > 96 or (memory and memory not in item["text"])
        or not isinstance(dialogue.get("recipient"), str) or (not delta and not memory)
    ):
        return None
    return dialogue


def _preserve_dialogue(thread_id: str, current: list, incoming: list) -> list:
    previous = {item.get("id"): dialogue for item in current if isinstance(item, dict)
                if (dialogue := _verified_dialogue(thread_id, item))}
    merged = []
    for item in incoming:
        if not isinstance(item, dict):
            merged.append(item)
            continue
        clean = _without_dialogue(item) if "dialogue" in item else item
        mid = clean.get("id")
        dialogue = previous.get(mid) if isinstance(mid, str) else None
        if dialogue:
            # 聊天视图保存可见气泡时省略 route；只有同一条已验证气泡可恢复该字段。
            candidate = {"route": "chat", **clean, "dialogue": dialogue}
            if _verified_dialogue(thread_id, candidate):
                clean = candidate
        merged.append(clean)
    return merged


def load_dialogue(thread_id: str, speaker: str, *, limit: int = 8) -> list[dict]:
    """读取同一线程中此角色仍可见的互动记录。"""
    if not thread_id or not speaker or limit <= 0:
        return []
    records: list[dict] = []
    seen: set[str] = set()
    for item in reversed(load(thread_id)):
        if not isinstance(item, dict) or item.get("speaker") != speaker:
            continue
        dialogue = _verified_dialogue(thread_id, item)
        if dialogue and dialogue["message_id"] not in seen:
            records.append(dialogue)
            seen.add(dialogue["message_id"])
            if len(records) >= limit:
                break
    return records[::-1]


def _preserve_server_text(current: list, incoming: list) -> list:
    """防止前端旧快照用「流式 trace 占位」覆盖服务端已落盘的完整正文。

    2026-09-01 用户实锤：发送后切到工作流/画布页再回来，前端消息状态停留在
    「🧭 主管分派 → 剧情扮演」这类 trace 占位；随后前端全量快照保存把服务端
    已写好的完整剧情正文覆盖掉。只保护明确占位（短 + 含 🧭 或空白），
    不拦截用户主动编辑。
    """
    current_messages = {
        item.get("id"): item for item in current
        if isinstance(item, dict) and item.get("id")
    }
    merged: list = []
    for item in incoming:
        if not isinstance(item, dict):
            merged.append(item)
            continue
        current_item = current_messages.get(item.get("id"))
        if not isinstance(current_item, dict):
            merged.append(item)
            continue
        current_text = str(current_item.get("text") or "")
        incoming_text = str(item.get("text") or "")
        if (len(current_text) > 200 and len(incoming_text) <= 60
                and ("🧭" in incoming_text or not incoming_text.strip())):
            item = {**item, "text": current_text}
        merged.append(item)
    return merged


def _is_ready_part(part: object) -> bool:
    if not isinstance(part, dict):
        return False
    return part.get("status") == "ready" and part.get("type") in (
        "image", "video", "audio", "media-slot",
    )


def _dedupe_slot_parts(parts: list) -> list:
    """同一 slotId 只留一条（2026-11-23 用户实锤）。

    真机：试跑失败的 media-slot 与上一轮 ready image 同 slotId 并存 ⇒ 楼层出现
    「图片 + 同一锚点的试跑失败槽」两个连续槽，且失败槽没有 retryArgs，
    「编辑提示词」消失、「重新生成」点了没反应。
    合并方向：成品优先；两边都不是成品时，保留带 retryArgs/error 的那一份。
    """
    out: list = []
    index_by_slot: dict[str, int] = {}
    for part in parts:
        slot_id = part.get("slotId") if isinstance(part, dict) else None
        if not slot_id:
            out.append(part)
            continue
        if slot_id not in index_by_slot:
            index_by_slot[slot_id] = len(out)
            out.append(part)
            continue
        previous = out[index_by_slot[slot_id]]
        if _is_ready_part(part) and not _is_ready_part(previous):
            out[index_by_slot[slot_id]] = part
            continue
        if _is_ready_part(previous) or _is_ready_part(part):
            continue
        merged = {**previous}
        if part.get("retryArgs") and not previous.get("retryArgs"):
            merged["retryArgs"] = part["retryArgs"]
        if part.get("error") and not previous.get("error"):
            merged["error"] = part["error"]
        out[index_by_slot[slot_id]] = merged
    return out


def _merge_slot_state(client_parts: list, server_parts: list) -> tuple[list, bool]:
    """客户端仍提到的槽：以服务端已落定的状态为准，防旧快照把结果回滚成 pending。"""
    server_by_slot = {
        part.get("slotId"): part for part in server_parts if part.get("slotId")
    }
    next_parts: list = []
    changed = False
    for part in client_parts:
        server_part = (
            server_by_slot.get(part.get("slotId")) if isinstance(part, dict) else None
        )
        if not isinstance(server_part, dict) or not isinstance(part, dict):
            next_parts.append(part)
            continue
        if (server_part.get("type") in ("image", "video", "audio")
                and server_part.get("status") == "ready"):
            next_parts.append(server_part)
            changed = True
            continue
        if part.get("type") == "media-slot" and server_part.get("type") == "media-slot":
            protected = {
                key: server_part[key] for key in ("submissionClaim", "promptId")
                if server_part.get(key)
            }
            if protected:
                next_parts.append({**part, **protected})
                changed = True
                continue
        next_parts.append(part)
    deduped = _dedupe_slot_parts(next_parts)
    if len(deduped) != len(next_parts):
        changed = True
    return deduped, changed


def _is_settled_server_media(part: dict) -> bool:
    """服务端这条槽已经「有东西」：成品媒体，或已提交给 ComfyUI 的在途槽。

    未提交的 pending 槽不在内——前端恢复时的 pruneUnsubmittedMediaSlots 清它们是设计内的。
    """
    if not part.get("slotId"):
        return False
    if part.get("type") in ("image", "video", "audio"):
        return part.get("status") == "ready"
    if part.get("type") == "media-slot":
        return bool(part.get("promptId") or part.get("submissionClaim"))
    return False


def _server_media_to_reattach(server_parts: list, known_slots: set) -> list:
    """服务端该留、这次客户端却没提的槽：[(前面有几句正文, part)]，保持服务端顺序。"""
    out: list = []
    text_seen = 0
    for part in server_parts:
        if part.get("type") == "text":
            text_seen += 1
            continue
        if _is_settled_server_media(part) and part.get("slotId") not in known_slots:
            out.append((text_seen, part))
    return out


def _reattach_missing_media(parts: list, missing: list) -> list:
    """把漏掉的媒体按「前面有几句正文」插回客户端布局，段数对不齐的落最后一段之后。

    客户端编辑过正文时文本段数可能少于服务端，此时宁可让图退到尾部也不能丢图：
    位置退看得到，静默消失看不到（2026-10-29 事故正是后者）。
    """
    cut_after_text: dict[int, int] = {}
    text_seen = 0
    for index, part in enumerate(parts):
        if isinstance(part, dict) and part.get("type") == "text":
            text_seen += 1
            cut_after_text[text_seen] = index + 1
    buckets: dict[int, list] = {}
    for rank, part in missing:
        target = 0 if rank == 0 else cut_after_text.get(min(rank, text_seen), len(parts))
        buckets.setdefault(target, []).append(part)
    merged: list = []
    for index, part in enumerate(parts):
        for extra in buckets.get(index, []):
            merged.append(extra)
        merged.append(part)
    for extra in buckets.get(len(parts), []):
        merged.append(extra)
    return merged


def _preserve_server_media_request(current: list, incoming: list) -> list:
    """防止前端快照保存把服务端还没消费的 media_request 抹掉。

    前端消息用 camelCase `mediaRequest`，后端 `_persist` 用 snake_case
    `media_request`；两边都可能带「已处理」标记。这里只做一件事：
    前端没带媒体字段时保留服务端那份；两边都带时合并，前端字段优先。
    """
    def media_of(item: object) -> dict | None:
        if not isinstance(item, dict):
            return None
        value = item.get("media_request") or item.get("mediaRequest")
        return value if isinstance(value, dict) else None

    current_by_id = {
        item.get("id"): item
        for item in current
        if isinstance(item, dict) and item.get("id")
    }
    merged: list = []
    for item in incoming:
        if not isinstance(item, dict):
            merged.append(item)
            continue
        current_media = media_of(current_by_id.get(item.get("id")))
        incoming_media = media_of(item)
        if current_media and not incoming_media:
            item = {**item, "media_request": current_media}
        elif current_media and incoming_media:
            combined = {**current_media, **incoming_media}
            item = {
                key: value for key, value in item.items()
                if key not in ("media_request", "mediaRequest")
            }
            item["media_request"] = combined
        merged.append(item)
    return merged


def _preserve_server_media_state(current: list, incoming: list) -> list:
    """合并服务端媒体状态，防止前端旧快照把插画回滚成 pending 或整张抹掉。

    两层保护各对应一起实锤事故：
      - 客户端仍提到的槽：服务端已落定的状态优先（旧行为，防结果回滚成 pending）。
      - 客户端漏掉的槽：成品媒体与已提交在途槽不得消失（2026-10-29 用户实锤
        「某作品/SAVE01 是有生成几批插画的」——10-26 离线包里还有 3 个 ready 图片
        part + 5 个槽，10-29 的 chat.json 只剩纯文本 parts）。前后端都没有「删单张
        插画」的入口（dropMediaSlot 只清未提交 pending 槽），所以客户端少写一条媒体
        只能解释为旧状态，不能解释为用户删除。
    删除真源仍然成立：整条消息不在客户端列表里就不复活。
    """
    current_messages = {
        item.get("id"): item for item in current
        if isinstance(item, dict) and item.get("id")
    }
    merged: list = []
    for item in incoming:
        if not isinstance(item, dict):
            merged.append(item)
            continue
        current_item = current_messages.get(item.get("id"))
        if not isinstance(current_item, dict):
            merged.append(item)
            continue
        server_parts = [p for p in (current_item.get("parts") or []) if isinstance(p, dict)]
        has_client_parts = isinstance(item.get("parts"), list)
        client_parts = item["parts"] if has_client_parts else []
        next_parts, changed = _merge_slot_state(client_parts, server_parts)
        missing = _server_media_to_reattach(
            server_parts,
            {p.get("slotId") for p in client_parts
             if isinstance(p, dict) and p.get("slotId")},
        )
        if missing:
            # 客户端没交出任何布局（无 parts 键，或显式空数组）：正文逐字等于服务端文本段
            # 拼接时整条布局按服务端原样还原（图在段落之间，不是堆到尾部）。
            adopted = False
            if not next_parts:
                text = str(item.get("text") or "")
                server_text = "".join(str(p.get("text") or "") for p in server_parts
                                      if p.get("type") == "text")
                if text == server_text:
                    next_parts, adopted = list(server_parts), True
                else:
                    next_parts = [{"type": "text", "text": text}] if text else []
            if not adopted:
                next_parts = _reattach_missing_media(next_parts, missing)
            changed = True
        merged.append({**item, "parts": next_parts} if changed else item)
    return merged


def save(thread_id: str, messages: list) -> None:
    """覆盖写入该 thread 的完整消息流，并与增量写串行化。"""
    with _thread_lock(thread_id):
        _save_unlocked(thread_id, _preserve_dialogue(thread_id, load(thread_id), messages))


def _is_wholesale_replacement(previous: list, messages: list) -> bool:
    """新旧都非空、消息 id 却零交集 ⇒ 传入的不是「同一条会话的新状态」，而是重建列表。

    2026-10-29 某作品/SAVE01 实锤：快照这次读出来是空的（或读失败被当成空），前端
    useSessionLoad 就退回 langgraph 历史重建消息流——id 用 crypto.randomUUID() 现造，
    形状只剩 {id, role, text, parts:[文本段]}。这份列表再走全量快照保存，就把整条真源
    （插画 parts、route、agentTrace）抹平了：包里的 27 个 id 与现文件 39 个 id 零交集。
    真实用户操作不会长这样：删消息是「少一批 id」（仍有交集），清空是「传空列表」。
    """
    old_ids = {item.get("id") for item in previous if isinstance(item, dict) and item.get("id")}
    new_ids = {
        item.get("id") for item in messages if isinstance(item, dict) and item.get("id")
    }
    return bool(old_ids) and bool(new_ids) and not (old_ids & new_ids)


def _slot_census(items: list) -> dict:
    """槽位普查（纯观测）：按楼层列出 `slotId:status`，供对账「客户端交出了几条槽」。

    第 137 刀加的观测缝：真机 15 槽只剩 13，而 `_merge_slot_state` 从不丢客户端 part
    ⇒ 必须能分清「客户端本来就少交」与「服务端合并弄丢」。此前这一环完全无观测。
    """
    out: dict = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        slots = [
            f"{p.get('slotId')}:{p.get('status') or p.get('type')}"
            for p in (item.get("parts") or [])
            if isinstance(p, dict) and p.get("slotId")
        ]
        if slots:
            out[str(item.get("id"))] = slots[:60]
    return out


def save_if_newer(thread_id: str, messages: list, revision: int) -> bool:
    """仅接受同一前端会话中更新的完整快照，阻止较早异步请求晚到后覆盖删除结果。"""
    from app.services import run_trace
    key = _safe(thread_id)
    with _thread_lock(thread_id):
        previous = _REVISIONS.get(key)
        if previous is not None and revision <= previous:
            run_trace.emit(
                {"thread_id": thread_id}, "chat_snapshot.save",
                outcome="stale_revision", revision=revision, previous=previous,
                client_slots=_slot_census(messages),
            )
            return False
        try:
            # 严格读：损坏/读失败不能当成「还没有历史」——否则这份空 current 参与合并后
            # 回写，等于把读不动的真源直接覆盖掉。
            current = load_strict(thread_id)
        except Exception as exc:
            _LOG.error("chat_snapshot::save_if_newer 现有快照读不动，拒绝写入 thread=%s: %s",
                       thread_id, exc)
            return False
        if _is_wholesale_replacement(current, messages):
            _LOG.warning(
                "chat_snapshot::save_if_newer 拒绝整条替换 thread=%s 现有=%d 传入=%d id 无交集",
                thread_id, len(current), len(messages),
            )
            return False
        merged = _preserve_server_media_state(
            current,
            _preserve_server_media_request(
                current, _preserve_server_text(current, messages),
            ),
        )
        _save_unlocked(thread_id, _preserve_dialogue(thread_id, current, merged))
        _REVISIONS[key] = revision
        _persist_revisions(_REVISIONS)
        run_trace.emit(
            {"thread_id": thread_id}, "chat_snapshot.save",
            outcome="accepted", revision=revision,
            client_slots=_slot_census(messages),
            server_slots=_slot_census(current),
            merged_slots=_slot_census(merged),
        )
        return True


def load_strict(thread_id: str) -> list:
    """严格读取快照；文件损坏或 I/O 失败直接抛出，供维护事务判断失败。"""
    p = _path(thread_id)
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def load(thread_id: str) -> list:
    """读取该 thread 的消息流，无则返回空列表。"""
    try:
        return load_strict(thread_id)
    except Exception as exc:
        _LOG.debug("chat_snapshot::load 兜底异常: %s", exc)
        return []


def to_prompt_history(messages: list) -> list[dict]:
    """把前端完整消息快照转成只供模型上下文使用的对话历史。

    快照是用户当前所见对话的真源；被删除的消息已不在列表中，不得从 checkpoint 复活。
    工作流卡、空流式占位等非对话结构不进 prompt；parts 仅抽文本块。
    与前端 promptHistory 对齐：状态/Toast（system）、顶层媒体气泡（工作流/Agent 产出
    的图/视频/音频）、非剧情路由（generate/video/…）的助手消息都不进剧情上下文。
    """
    history: list[dict] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        if message.get("system"):
            continue  # 状态/Toast（如「已提交到 ComfyUI…」）不进上下文
        text = (message.get("text") or "").strip()
        if not text:
            text = "\n".join(
                (part.get("text") or "").strip()
                for part in (message.get("parts") or [])
                if isinstance(part, dict) and part.get("type") == "text"
                and (part.get("text") or "").strip()
            ).strip()
        if not text:
            continue
        if role == "assistant":
            # 顶层媒体气泡（工作流/Agent 产出的图/视频/音频，带提示词文本）不进剧情上下文
            if message.get("image") or message.get("video") or message.get("audio"):
                continue
            route = message.get("route")
            if route and route not in ("roleplay", "answer", "chat"):
                continue  # 生图/视频/反推/灵感/工具等非剧情路由
            # 2026-11-09 聊天/群聊：快照里的 speaker 必须带回 prompt，否则群聊历史里
            # 所有角色回复都退化成无名的 assistant，下一轮 model 分不清谁说过什么。
            speaker = str(message.get("speaker") or "").strip()
            if speaker:
                text = f"【{speaker}】{text}"
        history.append({"role": role, "content": text})
    return history


def load_prompt_history(thread_id: str) -> list[dict] | None:
    """读可见快照并转成 prompt 历史；仅快照文件不存在时返回 None。

    已存在但为空的快照表示用户已删空对话，必须返回 [] 阻止 checkpoint 回退。
    已存在但损坏时也安全地返回 []，宁可不上传历史也不复活用户已删内容。
    """
    path = _path(thread_id)
    if not path.exists():
        return None
    try:
        return to_prompt_history(json.loads(path.read_text(encoding="utf-8")))
    except Exception as exc:
        _LOG.debug("chat_snapshot::load_prompt_history 兜底异常: %s", exc)
        return []


# 一次性迁移：旧快照（route/system 字段引入前）里没有标签的助手消息，
# 无法再靠运行时启发式判断是否剧情——按「剧情专家标签」原则回填标签：
#   - 文本像状态/Toast（含 ComfyUI/prompt_id/命令/运行状态词）→ system:true（非剧情）
#   - 文本像生成提示词（danbooru 质量标签词汇，叙事正文不会出现）→ route:"generate"（非剧情）
#   - 其余纯正文 → route:"roleplay"（剧情专家产出）
# 有媒体/卡字段或已有 route 的消息不动（天然排除或已标签化）。
# 仅对历史数据跑一次（backend/scripts/backfill_story_route_0824.py），
# 之后新消息全部走标签判定，不再依赖任何文本猜测。
_STATUS_HINTS = re.compile(
    r"ComfyUI|prompt_id|重新生图|生成完成，但没有输出|生成失败|生成较复杂|已提交到 ComfyUI|"
    r"启动失败|扮演失败|ComfyUI 未启动|正在尝试自动拉起|请先启动|请稍候 20|请等待完成|"
    r"无法保证准确重生成|选择完毕|没有已确认|没抓到画布内容|没找到名为|当前已有生成任务|"
    r"原始消息已不存在|已应用 LoRA|已生成图片|/w |/s |/find "
)
# 生成提示词强特征：danbooru 质量标签/画面词汇（剧情叙事不会用这些词）
_PROMPT_HINTS = re.compile(
    r"masterpiece|best quality|score_9|score_8|absurdres|high resolution|refined details|"
    r"nsfw|1girl|1boy|solo|ultra detailed|high contrast|amazing quality|"
    r"anime coloring|sharp focus|good anatomy|good shading|@\w+ \w+"
)


def backfill_story_tags(messages: list) -> tuple[list, dict]:
    """给无标签的旧助手文本消息回填剧情/状态/生成标签；返回 (新列表, 统计)。纯函数无 IO。"""
    changed = story = status = generate = 0
    out: list = []
    for item in messages:
        if not isinstance(item, dict):
            out.append(item)
            continue
        if item.get("route"):
            out.append(item)  # 已标签化，跳过
            continue
        role = item.get("role")
        text = str(item.get("text") or "").strip()
        if role != "assistant" or not text:
            out.append(item)
            continue
        if (item.get("system") or item.get("workflow") or item.get("inspiration")
                or item.get("portsPlan") or item.get("promptApproval") or item.get("routeChoice")
                or item.get("image") or item.get("video") or item.get("audio")):
            out.append(item)  # 有显式非剧情标记，不动
            continue
        if _STATUS_HINTS.search(text):
            out.append({**item, "system": True})
            status += 1
        elif _PROMPT_HINTS.search(text):
            out.append({**item, "route": "generate"})
            generate += 1
        else:
            out.append({**item, "route": "roleplay"})
            story += 1
        changed += 1
    return out, {"changed": changed, "story": story, "status": status, "generate": generate}


def assistant_message(mid: str, text: str, **fields) -> dict:
    """前后端共用的 assistant 消息形状唯一构造入口。

    键序固定 id/role/text/...，额外字段(image/interrupted/inspiration 等)按传入顺序附加。
    generation_store 等其它模块也应经此构造，避免各处手拼 dict 导致形状漂移。
    """
    return {"id": mid, "role": "assistant", "text": text, **fields}


def user_message(mid: str, text: str, images: list[str] | None = None,
                 attachments: list[dict] | None = None) -> dict:
    """构造可由前端直接恢复的用户消息；图片仍走 ChatMessage.parts。

    附件（A1/B1/D1）：只落 file_id 元信息，字节仍在 attachment_store。
    """
    parts: list[dict] = []
    if text:
        parts.append({"type": "text", "text": text})
    parts.extend({"type": "image", "url": url} for url in (images or []) if url)
    for item in (attachments or []):
        if isinstance(item, dict) and item.get("file_id"):
            parts.append({
                "type": "file",
                "fileId": item.get("file_id"),
                "name": item.get("name", ""),
                "mime": item.get("mime", ""),
                "size": item.get("size", 0),
            })
    # ts：聊天室气泡的「名称 + 日期 + 时刻」与头像条最近消息排序都用它；
    # 旧快照没有该字段时不伪造（前端只显示名称）。
    message: dict[str, object] = {
        "id": mid, "role": "user", "text": text, "ts": int(time.time()),
    }
    if parts:
        message["parts"] = parts
    return message


def ensure_user_message(
    thread_id: str, mid: str, text: str, images: list[str] | None = None,
    attachments: list[dict] | None = None,
    *, before_id: str = "",
) -> bool:
    """模型启动前确保用户输入已进入权威快照；已有前端富消息时保持原样。"""
    if not mid or (not text and not images and not attachments):
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        if any(isinstance(item, dict) and item.get("id") == mid for item in items):
            return True
        message = user_message(mid, text, images, attachments)
        before_index = next((
            index for index, item in enumerate(items)
            if isinstance(item, dict) and item.get("id") == before_id
        ), -1)
        if before_index >= 0:
            items.insert(before_index, message)
        else:
            items.append(message)
        _save_unlocked(thread_id, items)
        return True


_assistant_message = assistant_message  # 兼容内部旧调用名


def upsert(thread_id: str, msg: dict, *, dialogue: dict | None = None) -> None:
    """按 msg["id"] 写入快照：已存在则替换该条，否则追加。

    前后端用同一消息 id（前端生成 botId/后端生成图片 mid 回传前端），无论谁后写
    都幂等去重——避免「前端保存半截文本 + 后端追加完整文本」产生重复气泡。
    读-改-写非原子，本场景单写者足够。
    """
    mid = msg.get("id")
    with _thread_lock(thread_id):
        items = load(thread_id)
        for i, it in enumerate(items):
            if isinstance(it, dict) and it.get("id") == mid:
                items[i] = _preserve_dialogue(thread_id, [it], [msg])[0]
                _save_unlocked(thread_id, items)
                return
        item = _without_dialogue(msg)
        if dialogue:
            item["dialogue"] = {
                "thread_id": thread_id, "message_id": mid, "speaker": item.get("speaker"),
                "recipient": dialogue["recipient"], "relation_delta": dialogue["relation_delta"],
                "memory_candidate": dialogue["memory_candidate"],
                "reply_fingerprint": _dialogue_fingerprint(item),
            }
        items.append(item)
        _save_unlocked(thread_id, items)


def edit_message(thread_id: str, message: dict) -> bool:
    """按 id 原子替换**既有**消息正文（用户编辑落库唯一通道）；目标不存在不写入。

    与 upsert（生成链追加用）分离：编辑永远不该制造幽灵消息。返回是否命中。
    2026-09-13 实锤：编辑只靠全量快照保存（防抖可静默失败），失败后下一轮生成
    从旧快照取历史把编辑打回——用户删掉的「（正文到此…）」在新生成后重新出现。
    """
    mid = message.get("id")
    if not mid:
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        for i, item in enumerate(items):
            if isinstance(item, dict) and item.get("id") == mid:
                items[i] = _preserve_dialogue(thread_id, [item], [message])[0]
                _save_unlocked(thread_id, items)
                return True
        return False


def merge_fields(thread_id: str, mid: str, **fields) -> None:
    """合并更新一条消息的结构化字段，不覆盖已有正文和媒体。

    若 message_id 在快照中不存在则静默返回（不追加幽灵消息）。
    """
    if not mid:
        return
    with _thread_lock(thread_id):
        items = load(thread_id)
        for i, item in enumerate(items):
            if isinstance(item, dict) and item.get("id") == mid:
                items[i] = {**item, **fields}
                _save_unlocked(thread_id, items)
                return
        # 未知 message_id → 静默返回，不追加不可见消息


def select_inspiration(thread_id: str, message_id: str, urls: list[str]) -> dict[str, object]:
    """在快照中更新灵感卡选中项：只记录选中 URL 列表，不存全量搜索结果。

    校验：只接受 http(s) URL；过滤非法协议。
    若 message_id 在快照中不存在则静默返回（不追加幽灵消息）。
    返回 {"ok": True, "selected": urls}。
    """
    safe = [u.strip() for u in urls if (u or "").strip().startswith(("http://", "https://"))]
    inspiration: dict = {}
    for item in load(thread_id):
        if isinstance(item, dict) and item.get("id") == message_id \
                and isinstance(item.get("inspiration"), dict):
            inspiration = dict(item["inspiration"])
            break
    else:
        # 未找到目标消息 → 不追加幽灵消息，静默返回
        return {"ok": True, "selected": safe}
    inspiration["selected"] = safe
    merge_fields(thread_id, message_id, inspiration=inspiration)
    return {"ok": True, "selected": safe}


def resolve_media_slot(thread_id: str, message_id: str, slot_id: str, url: str,
                       *, media_type: str = "image",
                       regeneration: dict | None = None,
                       derived_from: list | None = None) -> bool:
    """把指定消息的异步媒体槽原位替换为图片/视频；目标不存在时绝不追加新消息。
    derived_from 为派生链弱引用（M2.1 视频槽记首帧底图槽），随 ready part 落盘。"""
    if not message_id or not slot_id or not url:
        return False
    kind = "video" if media_type == "video" else ("audio" if media_type == "audio" else "image")
    with _thread_lock(thread_id):
        items = load(thread_id)
        for item_index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            parts = item.get("parts") or []
            for part_index, part in enumerate(parts):
                if (isinstance(part, dict) and part.get("type") in ("media-slot", "image", "video", "audio")
                        and part.get("slotId") == slot_id):
                    ready: dict[str, object] = {"type": kind, "url": url, "slotId": slot_id, "status": "ready"}
                    # 音频分条元数据（角色名/序号/媒体类型提示）随槽位保留：刷新恢复后
                    # 气泡与画布楼层仍能按角色分条展示，不因服务端回填而丢失标签。
                    if isinstance(part, dict) and part.get("kind") == "audio":
                        for key in ("kind", "speaker", "seq", "total"):
                            if part.get(key) is not None:
                                ready[key] = part[key]
                    if regeneration:
                        ready["regeneration"] = regeneration
                    if derived_from:
                        ready["derivedFrom"] = derived_from
                    next_parts = list(parts)
                    next_parts[part_index] = ready
                    items[item_index] = {**item, "parts": next_parts}
                    _save_unlocked(thread_id, items)
                    return True
            # 槽丢失兜底（2026-09-01 用户实锤：ComfyUI 早已生成完，不刷新就永远不插入）：
            # 消息存在但槽没了——与前端 resolveMediaSlot 兜底对齐，直接把媒体补进 parts。
            base = list(parts)
            if not base and str(item.get("text") or "").strip():
                base.append({"type": "text", "text": str(item["text"])})
            ready = {"type": kind, "url": url, "slotId": slot_id, "status": "ready"}
            if regeneration:
                ready["regeneration"] = regeneration
            if derived_from:
                ready["derivedFrom"] = derived_from
            items[item_index] = {**item, "parts": [*base, ready]}
            _save_unlocked(thread_id, items)
            return True
    return False


def bind_media_slot_prompt(thread_id: str, message_id: str, slot_id: str,
                           prompt_id: str) -> bool:
    """ComfyUI 接受任务后立刻把 prompt_id 写入快照，供刷新恢复继续轮询。"""
    if not message_id or not slot_id or not prompt_id:
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        for item_index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            parts = item.get("parts") or []
            for part_index, part in enumerate(parts):
                if (isinstance(part, dict) and part.get("type") == "media-slot"
                        and part.get("slotId") == slot_id):
                    next_parts = list(parts)
                    submitted = {**part, "promptId": prompt_id}
                    submitted.pop("submissionClaim", None)
                    next_parts[part_index] = submitted
                    items[item_index] = {**item, "parts": next_parts}
                    _save_unlocked(thread_id, items)
                    return True
            # 消息存在但没有该槽位：登记补齐并直接落 promptId（正文转 text part 保留）。
            # 与 claim 的「认领即登记」同构——claim→bind 之间前端全量快照保存可能把
            # 服务端单侧登记的槽覆盖掉（_preserve_server_media_state 只保护两端都有的槽），
            # 2026-08-31 实锤：bind False → prompt_id 无处落 → 生成图孤身在 ComfyUI 输出目录。
            text = str(item.get("text") or "")
            base_parts = list(parts)
            if not base_parts and text.strip():
                base_parts.append({"type": "text", "text": text})
            slot = {"type": "media-slot", "slotId": slot_id, "status": "pending",
                    "kind": "image", "promptId": prompt_id}
            items[item_index] = {**item, "parts": [*base_parts, slot]}
            _save_unlocked(thread_id, items)
            return True
    return False


def claim_media_slot_submission(thread_id: str, message_id: str, slot_id: str) -> bool:
    """ComfyUI 提交前原子认领 pending 槽；已认领/已提交/已完成目标拒绝。"""
    if not message_id or not slot_id:
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        for item_index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            parts = item.get("parts") or []
            for part_index, part in enumerate(parts):
                if not (isinstance(part, dict) and part.get("type") == "media-slot"
                        and part.get("slotId") == slot_id):
                    continue
                if part.get("promptId") or part.get("submissionClaim"):
                    return False
                next_parts = list(parts)
                next_parts[part_index] = {**part, "submissionClaim": True}
                items[item_index] = {**item, "parts": next_parts}
                _save_unlocked(thread_id, items)
                return True
            # 本消息存在但没有该槽位：认领即登记（与前端 appendMediaSlot 同构，正文转
            # text part 保留）——前端防抖快照可能尚未写入 pending 槽，缺槽拒领会造成
            # 「请求已发出却无人提交」（2026-08-30 实锤：Anima 轮无任务到 ComfyUI 且无报错）。
            text = str(item.get("text") or "")
            base_parts = list(parts)
            if not base_parts and text.strip():
                base_parts.append({"type": "text", "text": text})
            slot = {"type": "media-slot", "slotId": slot_id, "status": "pending",
                    "kind": "image", "submissionClaim": True}
            items[item_index] = {**item, "parts": [*base_parts, slot]}
            _save_unlocked(thread_id, items)
            return True
    return False


def mark_media_slot_failed(thread_id: str, message_id: str, slot_id: str,
                           *, stage: str, error: str,
                           retry_args: object | None = None) -> bool:
    """把失败槽落定为 failed 并释放认领；**不删槽、不动正文布局**。

    第 137 刀：此前走 remove_media_slot（删槽＋合并相邻正文），与前端「失败槽保留为
    failed + 错误原因 + 重试参数快照」的口径相反——真机 15 槽只剩 13、文本切段被合并
    回整段。布局属主是前端，服务端只落定状态。清认领仍必须发生：不清则服务端把认领槽
    当「已提交在途」回位进会话，楼层永久画「插画生成中…」，且同槽无法被真提交重新认领。
    目标不存在时不改快照（不尾插登记——那会把服务端变成第二个布局属主）。

    retry_args（2026-11-23 用户实锤）：失败上报与前端防抖快照存在竞态，服务端先落
    failed 时槽上可能还没有重试快照 ⇒ 刷新后「编辑提示词」消失、「重新生成」点了没反应。
    失败请求里带上快照时一并写入，重试依据不再依赖防抖时序。
    """
    if not message_id or not slot_id:
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        for item_index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            parts = item.get("parts") or []
            for part_index, part in enumerate(parts):
                if not (isinstance(part, dict) and part.get("type") == "media-slot"
                        and part.get("slotId") == slot_id):
                    continue
                failed = {**part, "status": "failed", "error": f"[{stage}] {error}"}
                failed.setdefault("kind", "image")
                if retry_args:
                    failed["retryArgs"] = retry_args
                failed.pop("submissionClaim", None)
                failed.pop("promptId", None)
                next_parts = list(parts)
                next_parts[part_index] = failed
                items[item_index] = {**item, "parts": next_parts}
                _save_unlocked(thread_id, items)
                return True
            return False
    return False


def append_image(thread_id: str, mid: str, image_url: str, text: str = "") -> None:
    """按 mid upsert 一条带图 assistant 消息（mid 同时回传前端，重开不重复）。"""
    upsert(thread_id, _assistant_message(mid, text or "", image=image_url))


def append_text(thread_id: str, mid: str, text: str) -> None:
    """按 mid 更新正文并保留已有媒体槽/审批等结构化字段。"""
    if not (text or "").strip():
        return
    with _thread_lock(thread_id):
        items = load(thread_id)
        for i, item in enumerate(items):
            if isinstance(item, dict) and item.get("id") == mid:
                items[i] = {**item, "role": "assistant", "text": text}
                _save_unlocked(thread_id, items)
                return
        items.append(_assistant_message(mid, text))
        _save_unlocked(thread_id, items)


def ensure_media_slot(thread_id: str, message_id: str, slot_id: str,
                      *, offset: int | None = None) -> bool:
    """确保指定正文含稳定媒体槽；重复事件幂等，消息不存在时失败关闭。"""
    if not message_id or not slot_id:
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        for index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            existing = item.get("parts") or []
            if any(isinstance(part, dict) and part.get("type") == "media-slot"
                   and part.get("slotId") == slot_id for part in existing):
                return True
            text = str(item.get("text") or "")
            position = len(text) if offset is None else max(0, min(len(text), int(offset)))
            parts: list[dict] = []
            if position:
                parts.append({"type": "text", "text": text[:position]})
            parts.append({"type": "media-slot", "slotId": slot_id, "status": "pending"})
            if position < len(text):
                parts.append({"type": "text", "text": text[position:]})
            items[index] = {**item, "parts": parts}
            _save_unlocked(thread_id, items)
            return True
    return False


def append_media_slot(thread_id: str, message_id: str, slot_id: str, *,
                      kind: str = "audio", speaker: str | None = None,
                      seq: int | None = None, total: int | None = None) -> bool:
    """向指定消息末尾追加一个 pending 媒体槽，保留已有 parts（不覆盖图片/视频槽）。

    与 ensure_media_slot 的差异：音频对白槽在正文最终化之后才由前端逐角色补写，
    消息可能已含图片槽（同轮先出图），必须幂等追加而非按 offset 重建 parts。
    kind/speaker/seq/total 随槽位落盘，供刷新恢复后气泡与画布楼层按角色分条展示。
    """
    if not message_id or not slot_id:
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        for index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            parts = list(item.get("parts") or [])
            if any(isinstance(part, dict) and part.get("type") == "media-slot"
                   and part.get("slotId") == slot_id for part in parts):
                return True
            # 纯文本消息还没有 parts：先补一条完整正文 text part，避免只渲染音频槽丢失正文
            if not parts and item.get("text"):
                parts = [{"type": "text", "text": item["text"]}]
            slot: dict = {"type": "media-slot", "slotId": slot_id, "status": "pending"}
            if kind:
                slot["kind"] = kind
            if speaker is not None:
                slot["speaker"] = speaker
            if seq is not None:
                slot["seq"] = seq
            if total is not None:
                slot["total"] = total
            parts.append(slot)
            items[index] = {**item, "parts": parts}
            _save_unlocked(thread_id, items)
            return True
    return False


def append_ready_part(thread_id: str, message_id: str, part: dict) -> bool:
    """向指定消息末尾追加一个 ready 媒体 part（如合并音频结果），保留已有 parts。

    幂等：同 slotId 的 part 已存在时直接返回 True（合并结果落盘不重复追加）。
    """
    if not message_id or not isinstance(part, dict) or not part.get("slotId"):
        return False
    slot_id = str(part["slotId"])
    with _thread_lock(thread_id):
        items = load(thread_id)
        for index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            parts = list(item.get("parts") or [])
            if any(isinstance(p, dict) and p.get("slotId") == slot_id for p in parts):
                return True
            # 纯文本消息还没有 parts：先补一条完整正文 text part，避免媒体 part 顶掉正文
            if not parts and item.get("text"):
                parts = [{"type": "text", "text": item["text"]}]
            parts.append(part)
            items[index] = {**item, "parts": parts}
            _save_unlocked(thread_id, items)
            return True
    return False


def remove_parts_matching(thread_id: str, message_id: str,
                          predicate) -> bool:
    """删除消息中满足条件的 part（如合并后移除分条音频），保留其余 part 与正文。

    predicate 只作用于 dict part；返回是否实际删除过。删除后若 parts 为空则清空字段。
    """
    if not message_id:
        return False
    with _thread_lock(thread_id):
        items = load(thread_id)
        for index, item in enumerate(items):
            if not isinstance(item, dict) or item.get("id") != message_id:
                continue
            original = item.get("parts") or []
            next_parts = [p for p in original
                          if not (isinstance(p, dict) and predicate(p))]
            if len(next_parts) == len(original):
                return False
            updated = {**item}
            if next_parts:
                updated["parts"] = next_parts
            else:
                updated.pop("parts", None)
            items[index] = updated
            _save_unlocked(thread_id, items)
            return True
    return False
