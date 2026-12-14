"""对话流事件协议 v1：把内部领域事件编码成稳定的 SSE wire 结构。"""
from __future__ import annotations

from typing import Literal, Mapping, TypedDict


PROTOCOL: Literal["laf-chat-stream"] = "laf-chat-stream"
VERSION: Literal[1] = 1


class ChatStreamEvent(TypedDict):
    protocol: Literal["laf-chat-stream"]
    version: Literal[1]
    type: str
    data: dict


def _wire(event_type: str, data: dict) -> ChatStreamEvent:
    return {
        "protocol": PROTOCOL,
        "version": VERSION,
        "type": event_type,
        "data": data,
    }


def error_event(message: str) -> ChatStreamEvent:
    return _wire("error", {"message": message})


def encode_event(event: Mapping[str, object]) -> ChatStreamEvent | None:
    """编码一个内部事件；完成信号由 SSE 传输层收尾，不重复进入 payload。"""
    signals: list[str] = []
    for key in ("trace", "delta", "thinking", "replace", "route", "image", "video",
                "illustrate_request", "audio_request", "chat_messages", "media_request",
                "insp", "rag_status", "approval", "route_choice", "artifacts", "error"):
        if key in event and event[key] is not None:
            signals.append(key)
    if event.get("interrupted") is True:
        signals.append("interrupted")
    if event.get("done") is True:
        signals.append("done")

    if signals == ["done"]:
        return None
    if len(signals) != 1:
        raise ValueError(f"对话流内部事件必须且只能包含一种事件类型：{signals or list(event)}")

    kind = signals[0]
    if kind in ("delta", "thinking", "replace"):
        return _wire(kind, {"text": str(event[kind])})
    if kind == "trace":
        data: dict[str, object] = {"text": str(event["trace"])}
        # 2026-09-06：trace 可携带执行详情（思考文本/工具参数/结果摘要），
        # 前端执行过程面板点开「思考/工具」面板查看；无 detail 不携带（旧前端宽松兼容）。
        detail = event.get("detail")
        if isinstance(detail, str) and detail:
            data["detail"] = detail
        return _wire("trace", data)
    if kind == "route":
        return _wire("route", {"route": str(event["route"])})
    if kind == "artifacts":
        items = event["artifacts"]
        if not isinstance(items, list):
            raise ValueError("artifacts 事件必须是列表")
        clean: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            clean.append({
                "kind": str(item.get("kind") or "file"),
                "name": str(item.get("name") or ""),
                "path": str(item.get("path") or ""),
                "size": int(item.get("size") or 0),
                "mtime": float(item.get("mtime") or 0),
            })
        return _wire("artifacts", {"items": clean})
    if kind in ("image", "video"):
        data = {"url": str(event[kind])}
        event_id = event.get("id") or event.get("image_id")
        if event_id:
            data["id"] = str(event_id)
        if kind == "image" and event.get("regeneration") is not None:
            data["regeneration"] = event["regeneration"]
        return _wire(kind, data)
    if kind == "illustrate_request":
        req = event["illustrate_request"]
        prompt = req.get("prompt", "") if isinstance(req, Mapping) else ""
        motion = req.get("motion", 0) if isinstance(req, Mapping) else 0
        actors = req.get("actors", []) if isinstance(req, Mapping) else []
        req_data: dict = {"prompt": str(prompt), "motion": int(motion) if isinstance(motion, (int, float)) else 0,
                      "actors": [str(a) for a in actors] if isinstance(actors, list) else []}
        if isinstance(req, Mapping) and isinstance(req.get("scene_spec"), Mapping):
            req_data["scene_spec"] = dict(req["scene_spec"])
        if isinstance(req, Mapping) and isinstance(req.get("offset"), (int, float)):
            req_data["offset"] = max(0, int(req["offset"]))
        if isinstance(req, Mapping) and req.get("turn_id"):
            req_data["turn_id"] = str(req["turn_id"])
        # V1.5/B1：透传视频协议可选字段（字符串且非空才带，旧数据/旧前端宽松忽略）
        if isinstance(req, Mapping):
            for _field in ("video_mode", "first_frame_desc", "last_frame_desc",
                           "prev_tail_desc", "last_frame_url", "video_prompt",
                           "transition", "transition_video_prompt", "shot_reference_form",
                           "shot_reference_form_source"):
                _value = req.get(_field)
                if isinstance(_value, str) and _value:
                    req_data[_field] = _value
            for _field in (
                "shot_sequence_id", "shot_type", "image_key", "incoming_shot_type",
                "image_channel", "video_channel", "bridge_prev_slot",
            ):
                _value = req.get(_field)
                if isinstance(_value, str) and _value:
                    req_data[_field] = _value
            for _field in (
                "shot_index", "shot_total", "shot_duration_s", "incoming_shot_index", "batch_index",
            ):
                _value = req.get(_field)
                if isinstance(_value, (int, float)):
                    req_data[_field] = _value
        if isinstance(req, Mapping) and isinstance(req.get("shot_scene_reference"), Mapping):
            req_data["shot_scene_reference"] = dict(req["shot_scene_reference"])
        if isinstance(req, Mapping):
            for _field in ("shot_image_references", "shot_character_references",
                           "shot_character_refs", "shot_missing_character_refs"):
                _value = req.get(_field)
                if isinstance(_value, list) and _value:
                    req_data[_field] = _value
        # V1.5 默认开放：透传结构化视频参数（dry-run 组装结果，供测试核对参数是否上传）
        if isinstance(req, Mapping) and isinstance(req.get("video_params"), Mapping):
            req_data["video_params"] = dict(req["video_params"])
        # W3 转场视频参数随事件透传（结构同 video_params，供前端转场任务提交）
        if isinstance(req, Mapping) and isinstance(req.get("transition_video_params"), Mapping):
            req_data["transition_video_params"] = dict(req["transition_video_params"])
        if event.get("id"):
            req_data["id"] = str(event["id"])
        return _wire("illustrate_request", req_data)
    if kind == "audio_request":
        req = event["audio_request"]
        lines: list[dict] = []
        if isinstance(req, Mapping) and isinstance(req.get("lines"), list):
            for item in req["lines"]:
                if not isinstance(item, Mapping):
                    continue
                speaker = str(item.get("speaker") or "").strip()
                text = str(item.get("text") or "").strip()
                if not speaker or not text:
                    continue
                emotion = item.get("emotion")
                line: dict = {"speaker": speaker, "text": text}
                if isinstance(emotion, Mapping):
                    line["emotion"] = {
                        key: max(0.0, min(1.0, float(emotion[key])))
                        for key in ("happy", "angry", "sad", "fear", "hate", "low", "surprise", "neutral")
                        if isinstance(emotion.get(key), (int, float))
                    }
                lines.append(line)
        audio_data: dict = {"lines": lines}
        if event.get("id"):
            audio_data["id"] = str(event["id"])
        return _wire("audio_request", audio_data)
    if kind == "chat_messages":
        # 2026-11-09 聊天室：逐角色回复一次性下发。空文本/空 speaker 丢弃（不产空气泡），
        # speaker 缺省时用「助手」兜底，保证消息仍可展示。
        items = event["chat_messages"]
        if not isinstance(items, list):
            raise ValueError("chat_messages 事件必须是列表")
        clean_messages: list[dict] = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            entry: dict = {
                "speaker": str(item.get("speaker") or "助手").strip() or "助手",
                "text": text,
            }
            if item.get("id"):
                entry["id"] = str(item["id"])
            # ts：聊天室气泡时间标签与「最近消息」排序；非法值直接丢弃。
            ts = item.get("ts")
            if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts > 0:
                entry["ts"] = int(ts)
            # QQ 式「戳了戳你」：只传标记，文本仍可能是空/占位；前端按居中动作渲染。
            if item.get("poke") is True:
                entry["poke"] = True
            media = item.get("media_request")
            if isinstance(media, Mapping):
                media_kind = str(media.get("kind") or "").strip()
                media_prompt = str(media.get("prompt") or "").strip()
                if media_kind in ("image", "video") and media_prompt:
                    entry["media_request"] = {
                        "kind": media_kind, "prompt": media_prompt,
                    }
                    if media.get("avatar") is True:
                        # 非常规装扮自拍：前端生成成功后自动替换聊天头像。
                        entry["media_request"]["avatar"] = True
                    appearance = str(media.get("appearance") or "").strip()
                    if appearance:
                        # 角色固定外貌：前端 Profile 编译锁发色/瞳色/身高。
                        entry["media_request"]["appearance"] = appearance
            clean_messages.append(entry)
        return _wire("chat_messages", {"messages": clean_messages})
    if kind == "media_request":
        media = event["media_request"]
        if not isinstance(media, Mapping):
            return None
        media_kind = str(media.get("kind") or "").strip()
        media_prompt = str(media.get("prompt") or "").strip()
        if media_kind not in ("image", "video") or not media_prompt:
            return None
        payload: dict[str, object] = {"kind": media_kind, "prompt": media_prompt}
        if media.get("avatar") is True:
            payload["avatar"] = True
        appearance = str(media.get("appearance") or "").strip()
        if appearance:
            payload["appearance"] = appearance
        return _wire("media_request", payload)
    if kind == "insp":
        return _wire("inspiration", {"card": event["insp"]})
    if kind == "rag_status":
        rs = event["rag_status"]
        rs = rs if isinstance(rs, Mapping) else {}
        rag_data: dict[str, object] = {"state": str(rs.get("state", "")), "kind": str(rs.get("kind", ""))}
        if rs.get("count") is not None:
            rag_data["count"] = int(rs["count"]) if isinstance(rs["count"], (int, float)) else 0
        return _wire("rag_status", rag_data)
    if kind == "approval":
        return _wire("approval", {"approval": event["approval"]})
    if kind == "route_choice":
        return _wire("route_choice", {"choice": event["route_choice"]})
    if kind == "interrupted":
        return _wire("interrupted", {})
    return error_event(str(event["error"]))
