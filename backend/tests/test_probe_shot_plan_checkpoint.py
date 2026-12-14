"""probe_shot_plan 断点落盘与续跑接线（离线）。

锁三条：
① 判据跑批把锚点＋覆盖账本＋正文指纹写进 checkpoint 文件；
② 同正文重跑读 checkpoint ⇒ 跳过首遍大调用与补段（全覆盖时 0 次判据调用）；
③ checkpoint 格式兼容 `--anchors`（含 `anchors` 键），中断产物可直接编译。
全部离线：`probe.llm.chat` 由 monkeypatch 注入，不发网络请求。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend" / "scripts"))

import probe_shot_plan as probe  # noqa: E402

_TEXT = "她推门进来。\n\n他单膝跪下。\n\n她掀起头纱。"


def _offline(monkeypatch, calls: list[str]):
    from app.services import illustration_prompt_store

    monkeypatch.setattr(
        illustration_prompt_store, "effective_climax_anchor_rubric", lambda: "用户判据",
    )

    def fake_chat(base, key, model, system, user, **kw):
        calls.append(user)
        if "剧情正文（按自然段编号）" in user:  # 首遍只覆盖段 0。
            return json.dumps({"anchors": [
                {"anchor": "她推门进来。", "paragraphs": [0]},
            ]}, ensure_ascii=False)
        if "段号 1–2" in user:
            return json.dumps({"anchors": [
                {"anchor": "他单膝跪下。", "paragraphs": [1]},
            ]}, ensure_ascii=False)
        if "段号 2–2" in user:
            return json.dumps({"anchors": [
                {"anchor": "她掀起头纱。", "paragraphs": [2]},
            ]}, ensure_ascii=False)
        return "室内"  # locale 小调用。

    monkeypatch.setattr(probe.llm, "chat", fake_chat)


def test_探针_断点落盘且续跑跳过首遍与补段(monkeypatch, tmp_path):
    calls: list[str] = []
    _offline(monkeypatch, calls)
    cp = tmp_path / "run.checkpoint.json"

    anchors, judge = probe.judge_anchors(
        _TEXT, batch=0, actors=["她", "他"], llm_mode="ollama",
        ollama_model="x", checkpoint_path=str(cp),
    )

    assert cp.is_file()
    data = json.loads(cp.read_text(encoding="utf-8"))
    assert "anchors" in data and "text_sha1" in data  # 兼容 --anchors。
    assert data["coverage"]["gaps"] == []
    assert judge["resumed"] is False
    assert any("剧情正文（按自然段编号）" in u for u in calls)  # 首遍真跑过。

    calls.clear()
    anchors2, judge2 = probe.judge_anchors(
        _TEXT, batch=0, actors=["她", "他"], llm_mode="ollama",
        ollama_model="x", checkpoint_path=str(cp),
    )

    assert judge2["resumed"] is True
    # 续跑不再发首遍大调用与补段（locale 小调用允许重发）。
    assert not any("剧情正文（按自然段编号）" in u for u in calls)
    assert not any("段号" in u for u in calls)
    assert [a["anchor"] for a in anchors2] == [a["anchor"] for a in anchors]


def test_探针_fresh忽略已有断点全新生成(monkeypatch, tmp_path):
    calls: list[str] = []
    _offline(monkeypatch, calls)
    cp = tmp_path / "run.checkpoint.json"
    probe.judge_anchors(
        _TEXT, batch=0, actors=["她", "他"], llm_mode="ollama",
        ollama_model="x", checkpoint_path=str(cp),
    )
    calls.clear()
    _anchors, judge = probe.judge_anchors(
        _TEXT, batch=0, actors=["她", "他"], llm_mode="ollama",
        ollama_model="x", checkpoint_path=str(cp), fresh=True,
    )
    assert judge["resumed"] is False
    assert any("剧情正文（按自然段编号）" in u for u in calls)  # 首遍重跑。


def test_探针_正文不符的断点被忽略(monkeypatch, tmp_path):
    calls: list[str] = []
    _offline(monkeypatch, calls)
    cp = tmp_path / "run.checkpoint.json"
    cp.write_text(json.dumps({
        "text_sha1": "not-matching", "anchors": [{"anchor": "别文的锚点。", "paragraphs": [0]}],
    }, ensure_ascii=False), encoding="utf-8")
    _anchors, judge = probe.judge_anchors(
        _TEXT, batch=0, actors=["她", "他"], llm_mode="ollama",
        ollama_model="x", checkpoint_path=str(cp),
    )
    assert judge["resumed"] is False
    assert any("剧情正文（按自然段编号）" in u for u in calls)