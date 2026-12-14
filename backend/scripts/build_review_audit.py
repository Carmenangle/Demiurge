"""从 agent-trace 重建「全局模式」分镜审阅页，并把 L2 体检（`shot_audit`）接进输出。

背景（2026-11-23）：原来产出 `shot_plan_review_all.html` 的脚本**不在仓库里**
（全仓搜「本轮审核结论」零匹配）⇒ 审阅页无法复现、体检结果也无处落。本脚本是它的
可复现替代：数据全部来自 `agent-trace.jsonl` 的既有事件，不调 LLM、不写库。

数据源（按事件）：
  · `illustration.slot`       → 槽（slot_id / index / anchor / anchor_offset），13 条/轮
  · `illustration.anchor_intent` → 判据直出的锚点（含 pose_facts / framing / image_facts）
  · `illustration.submitted`  → 已提交提示词（按 slot_id 取最后一次）
  · `illustration.profile`    → 字段账本与 POV 覆盖率告警（按顺序配对槽）

用法：
  python backend/scripts/build_review_audit.py            # 默认读 backend/data/logs/agent-trace.jsonl
  python backend/scripts/build_review_audit.py --trace <路径> --out <html 路径>

⚠ 只读 trace；输出文件默认 `shot_plan_review_audit.html`（不覆盖旧审阅页）。
"""
from __future__ import annotations

import argparse
import html
import json
import pathlib
import re
import sys
from collections.abc import Iterable

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import shot_audit  # noqa: E402

DEFAULT_TRACE = ROOT / "backend" / "data" / "logs" / "agent-trace.jsonl"
DEFAULT_OUT = ROOT / "shot_plan_review_audit.html"

_ANCHOR_RE = re.compile(r"锚点：([^\n]+)")


def _anchor_of(narrative: str) -> str:
    match = _ANCHOR_RE.search(narrative or "")
    return (match.group(1) if match else (narrative or ""))[:240].strip()


def load_records(trace: pathlib.Path) -> list[dict]:
    records: list[dict] = []
    for line in trace.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def collect(records: Iterable[dict]) -> tuple[list[dict], dict[str, dict], dict[str, dict]]:
    """→ (槽列表, 锚点事实索引, 提示词索引)。"""
    slots: dict[str, dict] = {}
    poses: dict[str, dict] = {}
    prompts: dict[str, dict] = {}
    profiles: list[dict] = []
    for record in records:
        name = str(record.get("event"))
        data = record.get("data") or {}
        if name == "illustration.slot":
            slot_id = str(data.get("slot_id") or "")
            if slot_id:
                slots[slot_id] = {
                    "slot_id": slot_id,
                    "index": data.get("index"),
                    "anchor": str(data.get("anchor") or ""),
                }
        elif name == "illustration.anchor_intent":
            for anchor in data.get("anchors") or []:
                if isinstance(anchor, dict) and anchor.get("anchor"):
                    poses[str(anchor["anchor"])] = anchor
        elif name == "illustration.submitted":
            slot_id = str(data.get("slot_id") or "")
            if slot_id and data.get("prompt"):
                prompts[slot_id] = {
                    "prompt": str(data.get("prompt") or ""),
                    "chars": data.get("prompt_chars"),
                    "profile": str(data.get("prompt_profile") or ""),
                }
        elif name == "illustration.profile":
            profiles.append(data)
    ordered = sorted(slots.values(), key=lambda item: int(item.get("index") or 0))
    for slot, profile in zip(ordered, profiles):
        slot["profile"] = profile
    return ordered, poses, prompts


def build_items(slots: list[dict], poses: dict[str, dict]) -> list[dict]:
    """槽 → `shot_audit` 的输入视图（按锚点文本补 pose_facts/framing/主体）。"""
    items: list[dict] = []
    for slot in slots:
        anchor = str(slot.get("anchor") or "")
        fact = poses.get(anchor) or {}
        framing = str(fact.get("framing") or "")
        items.append({
            "shot_index": int(slot.get("index") or 0),
            "scene_key": "scene-0",          # 槽级没有 scene_key；同轮锚点同属一场
            "shot_type": str(fact.get("shot_type") or "cut"),
            "start_anchor": anchor,
            # 构图优先用判据给的 framing（锚点没有时回落到空）
            "framing": framing,
            "pose_facts": fact.get("pose_facts") or {},
            "_fact": fact,
        })
    return items


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""))


def _badge(severity: str) -> str:
    return {"blocker": "bad", "warn": "warn", "info": "info"}.get(severity, "info")


def render(
    slots: list[dict], items: list[dict], prompts: dict[str, dict], report: dict,
) -> str:
    summary = report["summary"]
    codes = summary.get("codes") or {}
    # 体检覆盖面：没有 pose_facts 的槽 = **盲区**（体检对它只能说"无法核对"）。
    # 必须显式列出来，否则「0 blocker」会被误读成「这一轮没问题」。
    blind = [
        index for index, item in enumerate(items)
        if not (item.get("pose_facts") or {})
    ]
    blind_txt = "、".join(f"#{index}" for index in blind) or "无"
    rows: list[str] = []
    cards: list[str] = []
    for index, slot in enumerate(slots):
        shot = report["shots"][index]
        item = items[index]
        slot_id = str(slot.get("slot_id") or "")
        prompt = prompts.get(slot_id) or {}
        fact = item.get("_fact") or {}
        pose = item.get("pose_facts") or {}
        hands = (pose.get("hands") or [{}])[0]
        hand_txt = "/".join(
            str(hands[key]) for key in ("relation", "action") if hands.get(key)) or "—"
        issues = shot["issues"]
        issue_txt = "；".join(
            f"{issue['code']}: {issue['detail']}" for issue in issues) or "—"
        pose_cell = "有" if item.get("pose_facts") else '<span class="warn">无</span>'
        rows.append(
            "<tr>"
            f"<td>{index}</td>"
            f"<td>{_esc(slot_id.rsplit('-', 1)[-1])}</td>"
            f"<td>{_esc(item['framing'] or '—')}</td>"
            f"<td>{pose_cell}</td>"
            f"<td>{_esc(shot['purpose'])}</td>"
            f"<td>{shot['info']} → {_esc(shot['framing_advice'])}</td>"
            f"<td>{_esc('/'.join(shot['free_dof']) or '—')}</td>"
            f"<td>{_esc('/'.join(shot['next_need']) or '—')}</td>"
            f"<td>{_esc(prompt.get('chars') or '—')}</td>"
            f"<td class=\"{'bad' if any(i['severity'] == 'blocker' for i in issues) else ''}\">"
            f"{_esc(issue_txt)}</td>"
            "</tr>"
        )
        issue_html = "".join(
            f"<li class=\"{_badge(issue['severity'])}\"><b>{_esc(issue['code'])}</b>"
            f"（{_esc(issue['severity'])}）：{_esc(issue['detail'])}</li>"
            for issue in issues
        ) or "<li>无</li>"
        image_facts = fact.get("image_facts") or []
        cards.append(
            "<div class=\"card\">"
            f"<h3>#{index} · {_esc(item['framing'] or '（无构图）')}</h3>"
            f"<div class=\"meta\">槽 {_esc(slot_id.rsplit('-', 1)[-1])}"
            f" · 目的 {_esc(shot['purpose'])}"
            f" · 视角 {_esc((pose.get('facing') or '—'))}"
            f" · 承重 {_esc((pose.get('support') or '—'))}"
            f" · 手 {_esc(hand_txt)}</div>"
            f"<div class=\"kv\">锚点：{_esc(item['start_anchor'])}</div>"
            f"<div class=\"kv\">自由度：{_esc('/'.join(shot['free_dof']))}"
            f" ｜ 下一拍需要：{_esc('/'.join(shot['next_need']) or '—')}</div>"
            f"<div class=\"kv\">画面事实：{_esc('；'.join(map(str, image_facts)) or '—')}</div>"
            f"<ul class=\"issues\">{issue_html}</ul>"
            + (
                f"<details><summary>提示词（{_esc(prompt.get('chars'))} 字）</summary>"
                f"<pre>{_esc(prompt.get('prompt'))}</pre></details>"
                if prompt.get("prompt") else "<div class=\"kv\">（未提交提示词）</div>"
            )
            + "</div>"
        )
    code_list = "".join(
        f"<li><b>{_esc(code)}</b> × {count}</li>" for code, count in sorted(codes.items())
    ) or "<li>无</li>"
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>全局模式分镜审阅（含 L2 体检）</title>
<style>
body{{font:14px/1.6 -apple-system,"Segoe UI",system-ui,sans-serif;margin:24px;color:#222;background:#fafafa}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:16px;margin:24px 0 8px}}
table{{border-collapse:collapse;width:100%;background:#fff}}
th,td{{border:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top;font-size:13px}}
th{{background:#f0f0f0}}
.card{{background:#fff;border:1px solid #ddd;border-radius:6px;padding:12px 14px;margin:12px 0}}
.card h3{{margin:0 0 6px;font-size:14px}}
.meta{{color:#666;font-size:12px;margin-bottom:6px}}
.kv{{margin:4px 0;font-size:13px}}
.bad{{color:#b00020;font-weight:600}} .warn{{color:#8a6d00}} .info{{color:#2a5d9f}}
ul.issues{{margin:6px 0 0 18px;padding:0}} ul.issues li{{margin:2px 0}}
pre{{white-space:pre-wrap;background:#f7f7f7;padding:10px;border-radius:4px;font-size:12px}}
</style></head><body>
<h1>全局模式分镜审阅（含 L2 体检）</h1>
<div class="meta">数据源：agent-trace 的 illustration.slot / anchor_intent / submitted / profile；
体检：shot_audit（只诊断，不改选镜）</div>
<h2>汇总</h2>
<ul>
<li>槽 <b>{summary['shots']}</b> 个 · 场景 <b>{summary['scenes']}</b> 个 ·
   有提示词 <b>{len(prompts)}</b> 个</li>
<li class="bad">blocker <b>{summary['blockers']}</b> · warn <b>{summary['warns']}</b></li>
<li class="warn">可体检（有 pose_facts）<b>{len(items) - len(blind)} / {len(items)}</b>
   · 盲区槽：<b>{blind_txt}</b>（这些槽的承重/朝向/手位无法机械核对，
   0 blocker 不等于它们没问题）</li>
<li>体检分布：<ul>{code_list}</ul></li>
</ul>
<h2>总览</h2>
<table><tr><th>#</th><th>槽</th><th>构图</th><th>姿势事实</th><th>目的</th>
<th>信息量→建议景别</th><th>自由度</th><th>下一拍需要</th><th>提示词长度</th><th>体检</th></tr>
{''.join(rows)}</table>
<h2>逐镜</h2>
{''.join(cards)}
</body></html>"""


def main() -> int:
    parser = argparse.ArgumentParser(description="从 trace 重建全局模式审阅页（含 L2 体检）")
    parser.add_argument("--trace", default=str(DEFAULT_TRACE))
    parser.add_argument(
        "--anchors", default="",
        help="改为读 probe_shot_plan 的 --json-out（含判据直出的 anchors/pose_facts）")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    if args.anchors:
        # 模式②：直接吃 probe 的判据产物（正文刚重跑完、还没有 trace 时用这条）。
        payload = json.loads(pathlib.Path(args.anchors).read_text(encoding="utf-8"))
        raw = payload.get("anchors") or (payload.get("result") or {}).get("anchors") or []
        if not raw:
            print(f"{args.anchors} 里没有 anchors")
            return 1
        slots = [
            {"slot_id": f"-{index}", "index": index,
             "anchor": str(anchor.get("anchor") or "")}
            for index, anchor in enumerate(raw)
        ]
        poses = {str(anchor.get("anchor") or ""): anchor for anchor in raw}
        prompts: dict[str, dict] = {}
    else:
        trace = pathlib.Path(args.trace)
        if not trace.exists():
            print(f"trace 不存在：{trace}")
            return 1
        slots, poses, prompts = collect(load_records(trace))
    if not slots:
        print("没有可审的槽")
        return 1
    items = build_items(slots, poses)
    report = shot_audit.audit_plan(items)
    out = pathlib.Path(args.out)
    out.write_text(render(slots, items, prompts, report), encoding="utf-8")
    print(f"槽 {len(slots)} 个 / 有提示词 {len(prompts)} 个 / "
          f"blocker {report['summary']['blockers']} / warn {report['summary']['warns']}")
    print(f"审阅页：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
