"""Agent 后台运行：独占 thread、协作取消、断线后继续并统一收尾。

线程准入(谁在跑/能否再开/如何取消)下沉到 thread_admission，本模块只负责
把生成跑在后台线程里并统一收尾。RunAlreadyActive/is_running/cancel 重导出，
对外 API 不变。"""
import logging
import hmac
import queue
import secrets
import threading
import time
from typing import Iterator

from app.services import agent_delegation, agent_graph, chat_snapshot, generation_store, run_trace, thread_admission
from app.services.agent_contracts import AgentEvent, RunContext
from app.services.agent_delegation_orchestrator import AGENT_ID as ORCHESTRATOR_AGENT_ID
from app.services.llm import freepool_session
from app.services.thread_admission import RunAlreadyActive  # noqa: F401  重导出，保调用方不变

_LOG = logging.getLogger("uvicorn.error")
_SESSION_KEY = secrets.token_bytes(32)

# 流式期间半成品落盘节流：刷新/换设备后能看到未完成正文（2026-08-31 用户实锤刷新丢正文）。
PARTIAL_PERSIST_INTERVAL_SECONDS = 2.0
PARTIAL_PERSIST_MIN_CHARS = 300


def is_running(thread_id: str) -> bool:
    return thread_admission.is_active(thread_id)


def cancel(thread_id: str) -> bool:
    return thread_admission.request_cancel(thread_id)


def run_multi_stream(context: RunContext) -> "queue.Queue":
    """启动对话或只读委派；同一 thread 只允许一个活动运行。"""
    delegated = context.forced_route == "delegate"
    if delegated:
        context = agent_delegation.isolate(context)
    automatic_delegate = delegated and context.agent_id == ORCHESTRATOR_AGENT_ID
    q: "queue.Queue" = queue.Queue()
    final_text: list[str] = []
    partial_thinking: list[str] = []
    approval_updates: list[dict] = []
    route_choice_updates: list[dict] = []
    last_partial_persist = 0.0
    last_partial_len = 0

    def persist_partial(now: float) -> None:
        """把当前半成品正文（与思考）节流写入快照：刷新后可恢复，且不重复建气泡。"""
        nonlocal last_partial_persist, last_partial_len
        text = "".join(final_text).strip()
        try:
            # 半成品落盘是尽力而为：失败不得把生成流打成 error（刷新最多退回旧快照）。
            if text:
                generation_store.persist_text(context.thread_id, context.message_id, text)
            if partial_thinking:
                chat_snapshot.merge_fields(
                    context.thread_id, context.message_id,
                    thinking="".join(partial_thinking),
                )
        except Exception as exc:  # noqa: BLE001 - 半成品落盘失败不阻断生成，但必须留痕
            _LOG.warning("半成品正文落盘失败 thread=%s mid=%s: %s",
                         context.thread_id, context.message_id, exc)
        last_partial_persist = now
        last_partial_len = len(text)
    admission = thread_admission.admit(context.thread_id, context.cancel_event)
    if not delegated:
        generation_store.persist_user_message(
            context.thread_id, context.user_message_id, context.message, context.input_images(),
            context.attachments,
        )
    run_trace.emit(
        context, "turn.started",
        raw_input="" if automatic_delegate else context.message,
        image_count=len(context.input_images()),
        message_id=context.message_id,
        user_message_id=context.user_message_id,
        model=context.chat.model,
        route_model=context.route_model or context.chat.model,
        illustrate=context.illustrate,
        comfy_illustrate=context.comfy_illustrate,
        comfy_audio=context.comfy_audio,
        comfy_video=context.comfy_video,
        stream_output=context.stream_output,
    )

    def emit(event: AgentEvent | dict) -> None:  # 上游两形态都喂（正文事件 dict / wire 事件 AgentEvent）
        if delegated:
            if event.get("replace") is not None:
                final_text[:] = [event["replace"]]
            q.put(event)
            return
        if event.get("replace") is not None:
            final_text[:] = [event["replace"]]
            generation_store.persist_text(
                context.thread_id, context.message_id, event["replace"],
            )
        elif event.get("delta"):
            final_text.append(event["delta"])
        if event.get("thinking"):
            partial_thinking.append(event["thinking"])
        if event.get("delta") or event.get("thinking"):
            text_len = len("".join(final_text))
            if text_len:
                now = time.monotonic()
                if (last_partial_persist == 0.0
                        or now - last_partial_persist >= PARTIAL_PERSIST_INTERVAL_SECONDS
                        or text_len - last_partial_len >= PARTIAL_PERSIST_MIN_CHARS):
                    persist_partial(now)
        if event.get("illustrate_request"):
            request = event["illustrate_request"]
            generation_store.persist_media_slot(
                context.thread_id,
                context.message_id,
                str(event.get("id") or ""),
                request.get("offset") if isinstance(request, dict) else None,
            )
        if event.get("approval"):
            approval_updates.append(event["approval"])
        if event.get("route_choice"):
            route_choice_updates.append(event["route_choice"])
        # 2026-11-09 聊天：图片/视频消息由 generate 等节点落盘，补 speaker/route，
        # 刷新后聊天室仍按角色标签展示（群聊由 chat_room 统一落盘的消息不带媒体）。
        if context.interaction_mode in ("chat", "group_chat") and (event.get("image") or event.get("video")):
            media_id = str(event.get("id") or event.get("image_id") or "")
            speaker = next((name for name in context.chat_members if name), "") or context.card_name
            if media_id and speaker:
                try:
                    chat_snapshot.merge_fields(
                        context.thread_id, media_id, speaker=speaker, route="chat",
                        ts=int(time.time()),
                    )
                except Exception as exc:  # noqa: BLE001 - 补标签失败不影响媒体交付
                    _LOG.warning("聊天媒体 speaker 落盘失败 thread=%s mid=%s: %s",
                                 context.thread_id, media_id, exc)
        q.put(event)

    # 即使正文关闭流式，也要允许 Roleplay 在最终正文就绪后立即发 replace/插画请求；
    # stream_output 只控制模型 delta，不控制后台媒体事件通道。
    context.stream_sink = emit

    def worker() -> None:
        interrupted = False
        token = freepool_session.set(hmac.digest(_SESSION_KEY, context.thread_id.encode("utf-8"), "sha256").hex())
        try:
            stream = agent_delegation.stream if delegated else agent_graph.stream_multi_agent
            for event in stream(context):
                if event.get("interrupted"):
                    interrupted = True
                emit(event)
        except Exception as exc:  # noqa: BLE001
            run_trace.emit(context, "turn.error", error=str(exc))
            q.put({"error": str(exc)})
        finally:
            try:
                text = "".join(final_text).strip()
                if not delegated:
                    generation_store.persist_text(
                        context.thread_id, context.message_id, text, interrupted=interrupted,
                    )
                # 2026-11-09 聊天：正文由 answer/tool/generate 等节点产生，补上 speaker/route，
                # 刷新后聊天室仍能按角色标签还原这条回复（群聊 chat 路由不产正文，自动跳过）。
                if context.interaction_mode in ("chat", "group_chat") and context.message_id and text:
                    speaker = next(
                        (name for name in context.chat_members if name), "",
                    ) or context.card_name
                    if speaker:
                        try:
                            chat_snapshot.merge_fields(
                                context.thread_id, context.message_id,
                                speaker=speaker, route="chat", ts=int(time.time()),
                            )
                        except Exception as exc:  # noqa: BLE001 - 补标签失败不影响回复交付
                            _LOG.warning("聊天回复 speaker 落盘失败 thread=%s mid=%s: %s",
                                         context.thread_id, context.message_id, exc)
                for approval in approval_updates:
                    generation_store.persist_prompt_approval(context.thread_id, approval)
                for route_choice in route_choice_updates:
                    generation_store.persist_route_choice(context.thread_id, route_choice)
                # 2026-11-12 P6-D：Agent 回合以 chat_snapshot 为唯一真源，不再写
                # checkpoint。checkpoint 只保留显式追加（/chat/append、工作流产物）、
                # legacy /ai/chat 与手动压缩/恢复；这样整段 state 不会每轮重复落库。
                run_trace.emit(
                    context, "turn.completed",
                    interrupted=interrupted,
                    assistant_output="" if automatic_delegate else text,
                    approval_count=len(approval_updates),
                    route_choice_count=len(route_choice_updates),
                )
            except Exception as exc:  # noqa: BLE001 - 收尾失败也必须释放 thread/SSE
                try:
                    run_trace.emit(context, "turn.finalize_error", error=str(exc))
                except Exception as trace_exc:  # noqa: BLE001 - 遥测双失败只能落本地日志
                    _LOG.warning("turn.finalize_error 遥测发送失败 thread=%s 原因=%s trace=%s",
                                 context.thread_id, exc, trace_exc)
            finally:
                freepool_session.reset(token)
                thread_admission.release(admission)
                q.put(None)

    threading.Thread(target=worker, daemon=True).start()
    return q


def drain(q: "queue.Queue") -> Iterator[AgentEvent]:
    while True:
        event = q.get()
        if event is None:
            return
        yield event
