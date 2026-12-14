"""生产判据入口真机探针（第 113 刀）：直接调生产 `_illustration_anchor_intent`。

与 probe_shot_plan 的区别：不走探针自己的判据装配，走**生产函数本体**
（shots 模式：编剧序言 + 编号正文 + 截断续写 + 有界补段 + 覆盖留痕），
验证 GitHub 用户实际跑的那条链。默认接本机 Ollama（0 费用）；
不提交 ComfyUI、不出图、不写运行态。

用法（backend 目录）：
  .venv/Scripts/python scripts/probe_storyboard_production.py \
      --chat <chat.json> --message <id> --json-out ../_tmp/production_anchor_local.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from app.services import agency_illustration_actors as aa  # noqa: E402
from app.services import run_trace  # noqa: E402
import probe_shot_plan as probe  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生产 shots 判据入口真机探针")
    parser.add_argument("--chat", required=True, help="作品 chat.json 路径")
    parser.add_argument("--message", default="", help="指定消息 id（缺省取最长可见正文）")
    parser.add_argument("--model", default="gemma4-12b-uncensored:latest")
    parser.add_argument("--viewpoint", default="first_person",
                        choices=["", "first_person", "third_person"])
    parser.add_argument("--json-out",
                        default=str(BACKEND.parent / "_tmp" / "production_anchor_local.json"))
    args = parser.parse_args()

    text, chat_meta = probe.load_chat_text(args.chat, args.message, 0)
    spec = probe.spec_from_status(chat_meta.get("status") or {}, probe.BASE_SPEC)
    actors = list(spec.get("actors") or [])
    ctx = {
        "chat_base": "http://127.0.0.1:11434/v1",
        "chat_key": "ollama",
        "chat_model": args.model,
        "video_mode": "shots",
        "illustration_viewpoint": args.viewpoint,
    }
    print(f"本机 Ollama：{args.model}；正文 {len(text)} 字；在场 {actors}", flush=True)

    events: list[dict] = []
    original_emit = run_trace.emit

    def capture(_ctx, event, **data):
        events.append({"event": event, **data})

    run_trace.emit = capture
    started = time.monotonic()
    try:
        anchor, detail = aa._illustration_anchor_intent(ctx, text, {"present": actors})
    finally:
        run_trace.emit = original_emit
    elapsed = round(time.monotonic() - started, 1)

    items = ctx.get("illustration_anchor_intents") or []
    coverage = next(
        (e for e in reversed(events) if e["event"] == "illustration.coverage"), {},
    )
    out = {
        "anchor": anchor,
        "detail": detail,
        "anchors": items,
        "coverage_gaps": ctx.get("illustration_coverage_gaps"),
        "events": events,
        "meta": {
            "message_id": chat_meta.get("message_id"), "chars": len(text),
            "model": args.model, "viewpoint": args.viewpoint,
            "elapsed_seconds": elapsed,
        },
    }
    json_out = Path(args.json_out)
    json_out.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"anchor={'有' if anchor else '无'} anchors={len(items)} "
        f"coverage={coverage.get('covered')}/{coverage.get('total')} "
        f"gaps={ctx.get('illustration_coverage_gaps')} elapsed={elapsed}s",
        flush=True,
    )
    print(f"JSON：{json_out}", flush=True)
    return 0 if items else 2


if __name__ == "__main__":
    raise SystemExit(main())