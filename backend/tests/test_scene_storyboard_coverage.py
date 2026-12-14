"""全文覆盖分镜的服务层属主测试（第 113 刀 · 属主下沉）。

覆盖：`numbered_paragraphs` / `infer_anchor_paragraphs` / `coverage_gap_batches` /
`fill_storyboard_gaps`（scene_illustration）与 `chat_json`（shot_reliability）。
全部离线：chat 由调用方注入，不发网络请求。
"""

from __future__ import annotations

import json

from app.services import scene_illustration as si
from app.services import shot_reliability as sr


def test_编号正文_每段带段号且原文逐字保留():
    text = "第一段动作。\n\n第二段对白。\n\n第三段动作。"
    numbered = si.numbered_paragraphs(text)
    assert numbered == (
        "[段 0]\n第一段动作。\n\n[段 1]\n第二段对白。\n\n[段 2]\n第三段动作。"
    )


def test_编号正文_空文本与单段():
    assert si.numbered_paragraphs("") == ""
    assert si.numbered_paragraphs("只有一段。") == "[段 0]\n只有一段。"


def test_生成序言_存在且点名不得跳过性描写():
    preamble = si.STORYBOARD_GENERATION_PREAMBLE
    assert "分镜" in preamble
    assert "性描写" in preamble
    assert "video_beats" in preamble


def test_落段兜底_只认逐字命中且不覆盖已有账本():
    text = "第一段动作。\n\n第二段对白。\n\n第三段动作。"
    item = {"anchor": "第二段对白。"}
    si.infer_anchor_paragraphs(text, item)
    assert item["paragraphs"] == [1]
    # 已有账本不动；正文找不到的 anchor 不硬塞。
    kept = {"anchor": "第一段动作。", "paragraphs": [2]}
    si.infer_anchor_paragraphs(text, kept)
    assert kept["paragraphs"] == [2]
    missing = {"anchor": "正文里没有这句。"}
    si.infer_anchor_paragraphs(text, missing)
    assert not missing.get("paragraphs")


def test_缺口批次_连续段切批且限量():
    text = "\n\n".join(f"第{i}段。" for i in range(12))
    items = [{"anchor": "第0段。", "paragraphs": [0]}]
    batches, coverage = si.coverage_gap_batches(text, items, size=4, limit=2)
    assert coverage["gaps"] == list(range(1, 12))
    assert batches == [[1, 2, 3, 4], [5, 6, 7, 8]]
    # 无缺口 ⇒ 无批次。
    full = [{"anchor": f"第{i}段。", "paragraphs": [i]} for i in range(12)]
    assert si.coverage_gap_batches(text, full)[0] == []


def _wedding_text() -> str:
    return "她推门进来。\n\n他单膝跪下。\n\n她掀起头纱。\n\n两人交换戒指。"


def test_补段循环_缺口逐轮补齐且按正文位置排序():
    text = _wedding_text()
    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0], "score": 90}]}'
    )
    calls: list[str] = []

    def chat(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"anchors": [
                {"anchor": "两人交换戒指。", "paragraphs": [3], "score": 80},
                {"anchor": "他单膝跪下。", "paragraphs": [1], "score": 70},
            ]}, ensure_ascii=False)
        return json.dumps({"anchors": [
            {"anchor": "她掀起头纱。", "paragraphs": [2], "score": 60},
        ]}, ensure_ascii=False)

    filled, diag = si.fill_storyboard_gaps(
        text, items, chat=chat, viewpoint_hint="镜头角色：她。",
    )

    assert [item["anchor"] for item in filled] == [
        "她推门进来。", "他单膝跪下。", "她掀起头纱。", "两人交换戒指。",
    ]
    assert [item["original_index"] for item in filled] == [0, 1, 2, 3]
    assert diag["coverage"]["gaps"] == []
    assert diag["gap_passes"] == 2
    # 补段提示只带缺口段（小编号正文），并带人称提示；与探针同一口径。
    assert "段号 1–3" in calls[0]
    assert "[段 1]\n他单膝跪下。" in calls[0]
    assert "镜头角色：她。" in calls[0]
    assert "她推门进来。" not in calls[0]  # 已覆盖段不重复塞进补段提示。
    assert "段号 2–2" in calls[1]


def test_补段循环_补不出新锚点即停且残余缺口如实上报():
    text = _wedding_text()
    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0]}]}'
    )
    calls: list[str] = []

    def chat(prompt: str) -> str:
        calls.append(prompt)
        return '{"anchors": []}'

    filled, diag = si.fill_storyboard_gaps(text, items, chat=chat)

    assert len(calls) == 1  # 一轮无进展 ⇒ 立即停，不空烧 6 轮。
    assert len(filled) == 1
    assert diag["gap_passes"] == 1
    assert diag["coverage"]["gaps"] == [1, 2, 3]


def test_补段循环_墙钟预算超限即停且diag如实(monkeypatch):
    """2026-11-18：批间超总墙钟预算即停——已产出批次保留、残余缺口如实上告、
    `diag["budget_stop"]` 记录停点（轮×批×单判据超时叠出来最坏 ~2h 的总闸；
    每批只补一批首段构造「永远有缺口」的输入，验证预算先于轮次上界生效）。"""
    class _FakeClock:
        def __init__(self) -> None:
            self.t = 1000.0

        def monotonic(self) -> float:
            return self.t

    clock = _FakeClock()
    monkeypatch.setattr(si.time, "monotonic", clock.monotonic)
    text = "\n\n".join(f"第{i}段。" for i in range(12))
    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "第0段。", "paragraphs": [0], "score": 90}]}'
    )
    calls = {"n": 0}

    def chat(_prompt: str) -> str:
        calls["n"] += 1
        clock.t += 400.0                # 每批「耗时」400s ⇒ 预算 300s 挡在第二批前
        idx = 4 * (calls["n"] - 1) + 1
        return json.dumps({"anchors": [
            {"anchor": f"第{idx}段。", "paragraphs": [idx], "score": 80},
        ]}, ensure_ascii=False)

    filled, diag = si.fill_storyboard_gaps(
        text, items, chat=chat, batch_size=4, batch_limit=1, budget_seconds=300.0,
    )

    assert calls["n"] == 1                       # 第一批跑完，第二批前被预算拦下
    assert diag["budget_stop"]["gap_passes"] == 1
    assert diag["budget_stop"]["elapsed_seconds"] == 400.0
    assert diag["coverage"]["gaps"]              # 残余缺口不藏
    assert [it["paragraphs"] for it in filled] == [[0], [1]]   # 已产出批次保留


def test_补段循环_轮数上界():
    text = _wedding_text()
    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0]}]}'
    )
    calls: list[str] = []

    def chat(prompt: str) -> str:
        calls.append(prompt)
        # 每轮只补一段且总是重复补同一段 ⇒ 有进展但永远补不完。
        return json.dumps({"anchors": [
            {"anchor": "他单膝跪下。", "paragraphs": [1]},
        ]}, ensure_ascii=False)

    _filled, diag = si.fill_storyboard_gaps(
        text, items, chat=chat, max_rounds=2,
    )

    assert len(calls) == 2
    assert diag["gap_passes"] == 2
    assert diag["coverage"]["gaps"]  # 残余缺口如实保留。


def test_补段循环_新锚点漏写账本时逐字落段兜底():
    text = _wedding_text()
    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0]}]}'
    )

    def chat(_prompt: str) -> str:
        # 模型没写 paragraphs ⇒ 用 anchor 逐字落段。
        return json.dumps({"anchors": [
            {"anchor": "他单膝跪下。"}, {"anchor": "她掀起头纱。"},
            {"anchor": "两人交换戒指。"},
        ]}, ensure_ascii=False)

    filled, diag = si.fill_storyboard_gaps(text, items, chat=chat)

    assert diag["coverage"]["gaps"] == []
    assert [item["paragraphs"] for item in filled] == [[0], [1], [2], [3]]


def test_chat_json_截断续写拼到闭合():
    payload = json.dumps({"anchors": [
        {"anchor": "她推门进来。", "paragraphs": [0]},
        {"anchor": "他单膝跪下。", "paragraphs": [1]},
    ]}, ensure_ascii=False)
    calls: list[str] = []
    partial = payload[: len(payload) // 2]

    def chat(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return partial
        assert "继续" in prompt  # 续写提示必须明确要求接着输出。
        return payload[len(partial):]

    raw = sr.chat_json(chat, "出分镜")

    assert json.loads(raw) == json.loads(payload)
    assert len(calls) == 2


def test_chat_json_完整回复不多花调用():
    calls: list[str] = []

    def chat(prompt: str) -> str:
        calls.append(prompt)
        return '{"anchors": []}'

    assert sr.chat_json(chat, "u") == '{"anchors": []}'
    assert len(calls) == 1


def test_chat_json_续写无进展即停且有次数上界():
    calls: list[str] = []

    def chat(prompt: str) -> str:
        calls.append(prompt)
        return '{"anchors": [{"anchor": "永远补不完'  # 永远截断。

    raw = sr.chat_json(chat, "u", max_attempts=2)

    assert len(calls) == 3  # 首发 + 2 次续写，绝不无限续。
    assert raw.startswith('{"anchors"')


# ── 断点落盘与续跑（中断有产出、重跑跳过已完成批次）─────────────────────────


def test_断点_入口与每批落盘且终态重编号():
    text = _wedding_text()
    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0]}]}'
    )
    states: list[dict] = []
    calls: list[str] = []

    def chat(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"anchors": [
                {"anchor": "他单膝跪下。", "paragraphs": [1]},
                {"anchor": "两人交换戒指。", "paragraphs": [3]},
            ]}, ensure_ascii=False)
        return json.dumps({"anchors": [
            {"anchor": "她掀起头纱。", "paragraphs": [2]},
        ]}, ensure_ascii=False)

    _filled, diag = si.fill_storyboard_gaps(text, items, chat=chat, checkpoint=states.append)

    # 入口 + 第一批 + 第二批 + 终态 = 4 次落盘。
    assert len(states) == 4
    assert [a["anchor"] for a in states[0]["anchors"]] == ["她推门进来。"]
    assert states[0]["coverage"]["gaps"] == [1, 2, 3]
    assert states[0]["text_sha1"]
    counts = [len(s["anchors"]) for s in states]
    assert counts == sorted(counts)  # 锚点只增不减。
    assert [a["anchor"] for a in states[-1]["anchors"]] == [
        "她推门进来。", "他单膝跪下。", "她掀起头纱。", "两人交换戒指。",
    ]
    assert [a["original_index"] for a in states[-1]["anchors"]] == [0, 1, 2, 3]
    assert states[-1]["coverage"]["gaps"] == []
    assert states[-1]["gap_passes"] == diag["gap_passes"] == 2


def test_断点_续跑只补缺口段且轮次继续计数():
    text = _wedding_text()
    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0]}]}'
    )
    first: list[str] = []

    def chat1(prompt: str) -> str:
        first.append(prompt)
        if len(first) == 1:
            return json.dumps({"anchors": [
                {"anchor": "他单膝跪下。", "paragraphs": [1]},
            ]}, ensure_ascii=False)
        return '{"anchors": []}'

    filled1, diag1 = si.fill_storyboard_gaps(text, items, chat=chat1)
    assert diag1["gap_passes"] == 2  # 一轮补一段、二轮无进展即停。
    state = si.storyboard_checkpoint(
        text, filled1, gap_passes=diag1["gap_passes"], added=diag1["added"],
    )
    assert state["coverage"]["gaps"] == [2, 3]

    second: list[str] = []

    def chat2(prompt: str) -> str:
        second.append(prompt)
        assert "段号 2–3" in prompt
        assert "[段 0]" not in prompt and "[段 1]" not in prompt  # 已覆盖段不重发。
        return json.dumps({"anchors": [
            {"anchor": "她掀起头纱。", "paragraphs": [2]},
            {"anchor": "两人交换戒指。", "paragraphs": [3]},
        ]}, ensure_ascii=False)

    filled2, diag2 = si.fill_storyboard_gaps(text, [], chat=chat2, resume=state)

    assert diag2["resumed"] is True
    assert len(second) == 1
    assert diag2["coverage"]["gaps"] == []
    assert diag2["gap_passes"] == 3  # 上界继续计数：2 + 1。
    assert [a["anchor"] for a in filled2] == [
        "她推门进来。", "他单膝跪下。", "她掀起头纱。", "两人交换戒指。",
    ]


def test_断点_正文指纹不符走全新生成():
    text = _wedding_text()
    foreign = si.storyboard_checkpoint(
        "完全不同的正文。", [{"anchor": "x", "paragraphs": [0]}],
    )
    calls: list[str] = []

    def chat(prompt: str) -> str:
        calls.append(prompt)
        return '{"anchors": []}'

    items = si.parse_anchor_intents(
        '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0]}]}'
    )
    _filled, diag = si.fill_storyboard_gaps(text, items, chat=chat, resume=foreign)

    assert diag["resumed"] is False
    assert "段号 1–3" in calls[0]  # 指纹不符 ⇒ 当全新，补全部缺口。


def test_断点_无回调与有回调结果一致():
    text = _wedding_text()

    def make_items():
        return si.parse_anchor_intents(
            '{"anchors": [{"anchor": "她推门进来。", "paragraphs": [0]}]}'
        )

    def chat_factory():
        calls: list[str] = []

        def chat(prompt: str) -> str:
            calls.append(prompt)
            if len(calls) == 1:
                return json.dumps({"anchors": [
                    {"anchor": "他单膝跪下。", "paragraphs": [1]},
                ]}, ensure_ascii=False)
            return '{"anchors": []}'
        return chat

    a, da = si.fill_storyboard_gaps(text, make_items(), chat=chat_factory())
    b, db = si.fill_storyboard_gaps(
        text, make_items(), chat=chat_factory(), checkpoint=lambda _s: None,
    )
    assert [x["anchor"] for x in a] == [x["anchor"] for x in b]
    assert da["gap_passes"] == db["gap_passes"]
    assert da["coverage"] == db["coverage"]


def test_断点_快照校验与anchors格式兼容():
    text = _wedding_text()
    items = [{"anchor": "她推门进来。", "paragraphs": [0]}]
    state = si.storyboard_checkpoint(text, items, gap_passes=1, added=1)
    assert "anchors" in state and "text_sha1" in state and "coverage" in state
    restored = si.load_storyboard_checkpoint(
        text, json.loads(json.dumps(state, ensure_ascii=False)),
    )
    assert restored is not None and restored["anchors"] == items
    assert si.load_storyboard_checkpoint("别的正文", state) is None
    assert si.load_storyboard_checkpoint(text, None) is None
    assert si.load_storyboard_checkpoint(text, {"anchors": []}) is None  # 无指纹。