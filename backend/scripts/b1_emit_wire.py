"""B1 端到端验证：用真实后端链路生成 wire JSON（供前端真实代码消费）。

链路：agent_graph._streamed_illustration_events → chat_stream_protocol.encode_event → JSON。
"""
import json
import pathlib
import sys

BACKEND_ROOT = pathlib.Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT))

from app.services import agent_graph as ag
from app.services import chat_stream_protocol as protocol

rec = {
    "id": "slot-1",
    "prompt": "三人举杯同框，暖黄吊灯",
    "motion": 3,
    "actors": ["纪含章", "林屿", "苏绾"],
    "anchor_offset": 12,
    "video_mode": "firstlast",
    "first_frame_desc": "雨夜门口，纪含章收伞，暖黄灯笼倒影",
    "last_frame_desc": "三人举杯同框，温情对视",
    "prev_tail_desc": "上一楼层：林屿在门口抽烟回望",
    "last_frame_url": "data:image/png;base64,ZmFrZS10YWlsLWZyYW1l",
    # T15：分镜序列字段（12 个）。**故意带 `establish`**——那是「非 cut/move」的那一档，
    # 最容易在解码/派发里被漏掉；fixture 带它，前端契约测试才有意义。
    "shot_sequence_id": "shotseq-repo-b1-7",
    "shot_index": 0,
    "shot_total": 5,
    "shot_type": "establish",
    "shot_duration_s": 6,
    "image_key": "shot-00-establish",
    "incoming_shot_index": 1,
    "incoming_shot_type": "move",
    "image_channel": "cloud",
    "video_channel": "cloud",
    "bridge_prev_slot": "slot-0",
    "batch_index": 2,
    "scene_spec": {
        "narrative": "三人围坐举杯，气氛升温",
        "appearance": "纪含章米色针织开衫",
        "wardrobe": "全员日常私服",
        "locale": "温暖小面馆内景",
        "actors": ["纪含章", "林屿", "苏绾"],
        "rating": "sfw",
        "aspect_ratio": "16:9",
    },
}

# 流式插画事件：正文已流式，只发槽位 + 偏移
sink_events = ag._streamed_illustration_events([rec])
wire = [protocol.encode_event(ev) for ev in sink_events]

# T15-c 过期检测：把**送进白名单的那份 illustrate_request 的键集**写进 fixture。
# 前端契约测试会逐键断言「解码后拿得到」——后端加了字段而这里没重生成 ⇒ 前端立刻红。
_input_keys: list[str] = sorted({
    key
    for ev in sink_events
    if isinstance(ev, dict) and isinstance(ev.get("illustrate_request"), dict)
    for key in ev["illustrate_request"]
})

payload = json.dumps(
    {
        "_comment": "由 backend/scripts/b1_emit_wire.py 生成，勿手改；"
                    "_input_keys 是送进 SSE 白名单的 illustrate_request 键集。",
        "_input_keys": _input_keys,
        "events": [event for event in wire if event is not None],
    },
    ensure_ascii=False,
    indent=2,
)
print(payload)

out_path = REPO_ROOT / "frontend" / "src" / "api" / "__fixtures__" / "b1_illustrate_request.json"
out_path.write_text(payload, encoding="utf-8")
print(f"\n--- written to {out_path} ---")
