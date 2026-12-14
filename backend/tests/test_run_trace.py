from __future__ import annotations

import json

from app.services import run_trace
from app.services.agent_contracts import RunContext


def test_emit写utf8_jsonl并脱敏(tmp_path, monkeypatch):
    target = tmp_path / "logs" / "agent-trace.jsonl"
    monkeypatch.setattr(run_trace, "TRACE_FILE", target)
    monkeypatch.setattr(run_trace, "ENABLED", True)
    monkeypatch.setattr(run_trace, "MAX_BYTES", 10_000)
    ctx = RunContext(thread_id="线一", message="你好", repo_id="作品一")
    ctx.turn_id = "turn-fixed"

    run_trace.emit(ctx, "model.request", agent="剧情", api_key="secret", messages=[{"role": "user", "content": "中文输入"}])

    item = json.loads(target.read_text(encoding="utf-8"))
    assert item["turn_id"] == "turn-fixed"
    assert item["repo_id"] == "作品一"
    assert item["data"]["api_key"] == "***"
    assert item["data"]["messages"][0]["content"] == "中文输入"


def test_emit达到上限时轮转(tmp_path, monkeypatch):
    target = tmp_path / "agent-trace.jsonl"
    target.write_text("x" * 20, encoding="utf-8")
    monkeypatch.setattr(run_trace, "TRACE_FILE", target)
    monkeypatch.setattr(run_trace, "ENABLED", True)
    monkeypatch.setattr(run_trace, "MAX_BYTES", 10)
    monkeypatch.setattr(run_trace, "BACKUPS", 2)
    ctx = RunContext(thread_id="t", message="m")

    run_trace.emit(ctx, "turn.started", raw_input="m")

    assert target.with_name("agent-trace.jsonl.1").read_text(encoding="utf-8") == "x" * 20
    assert json.loads(target.read_text(encoding="utf-8"))["event"] == "turn.started"


def test_脱敏覆盖camelCase密钥键与hf令牌(tmp_path, monkeypatch):
    """P3-4（2026-11-29 审计 R4）：旧黑名单是全小写 snake_case，camelCase 键一律漏网。

    这里按「落盘行**不含明文**」判，而不是只看字段值等于 "***"——前者才是安全断言
    （键名换了写法、值混进别的字段都逃不掉这条）。
    """
    target = tmp_path / "agent-trace.jsonl"
    monkeypatch.setattr(run_trace, "TRACE_FILE", target)
    monkeypatch.setattr(run_trace, "ENABLED", True)
    ctx = RunContext(thread_id="t", message="m")

    # 🔴 `hf_` 后必须恰好 16–19 个字符：`run_trace._HF_RE` 是 `{16,}`（要被盖掉），
    # 而 `scripts/release_preflight.py` 的密钥闸是 `{20,}`（长得像真 key 就会被判红）。
    # 加长到 20+ 会让本文件永久卡住发布前检查——这不是"更像真令牌"，是自伤。
    secrets = {
        "hfToken": "hf_abcdefghijklmnop",
        "civitaiToken": "civitai-plain-1",
        "smitheryKey": "smithery-plain-2",
        "pixivRefreshToken": "pixiv-plain-3",
        "danbooruApiKey": "danbooru-plain-4",
        "someNewVendorAuthToken": "vendor-plain-5",  # 未登记的新字段，靠词尾通配兜住
        "nested": {"baiduTranslateKey": "baidu-plain-6"},
    }
    # 值里混入字符串形态令牌：没有键名可依，只能按取值特征盖
    inline = "key=hf_abcdefghijklmnop and sk-1234567890abcdefgh done"

    run_trace.emit(ctx, "model.request", **secrets, note=inline)

    line = target.read_text(encoding="utf-8")
    for plain in ("civitai-plain-1", "smithery-plain-2", "pixiv-plain-3",
                  "danbooru-plain-4", "vendor-plain-5", "baidu-plain-6",
                  "hf_abcdefghijklmnop", "sk-1234567890abcdefgh"):
        assert plain not in line, f"明文 {plain!r} 落盘了"

    item = json.loads(line)
    assert item["data"]["hfToken"] == "***"
    assert item["data"]["nested"]["baiduTranslateKey"] == "***"
    assert "[hf-redacted]" in item["data"]["note"]


def test_脱敏不误伤普通字段(tmp_path, monkeypatch):
    """词尾通配的边界：token/key/secret 出现在**词中**的普通字段必须原样保留。"""
    target = tmp_path / "agent-trace.jsonl"
    monkeypatch.setattr(run_trace, "TRACE_FILE", target)
    monkeypatch.setattr(run_trace, "ENABLED", True)
    ctx = RunContext(thread_id="t", message="m")

    run_trace.emit(ctx, "model.request", prompt="正常内容", token_budget=4096,
                   key_points=["a"], keyframes=3, secret_santa="x")

    item = json.loads(target.read_text(encoding="utf-8"))
    # tokenBudget/keyPoints 归一后不以 token/apiKey 结尾；keyframes/secretSanta 同理
    assert item["data"]["token_budget"] == 4096
    assert item["data"]["key_points"] == ["a"]
    assert item["data"]["keyframes"] == 3
    assert item["data"]["prompt"] == "正常内容"


def test_测试期TRACE必须已重定向出真实日志目录():
    """契约守卫（2026-09-15 P2）：**本测试不自己 monkeypatch**。

    全量测试的 trace 隔离靠 `tests/conftest.py::_isolate_run_trace`（autouse）。一旦有人删掉
    那个 fixture，或新写的生产路径绕开 `run_trace` 模块属性直写真实文件，本用例立刻失败——
    它守的是「跑测试不得写真实 `backend/data/logs/`」：真实 trace 被反复写/轮转时会触发
    `_rotate` 的 `unlink`，撞沙箱 safe-delete 守卫抛 `SystemExit(1)`（`emit` 的
    `except Exception` 兜不住），表现为整批假失败。
    """
    from app.config import DATA_DIR

    real_dir = (DATA_DIR / "logs").resolve()
    assert run_trace.TRACE_DIR.resolve() != real_dir, "TRACE_DIR 仍指向真实 logs 目录"
    assert real_dir not in run_trace.TRACE_DIR.resolve().parents
    assert run_trace.TRACE_FILE.resolve() != (real_dir / "agent-trace.jsonl").resolve()
    assert real_dir not in run_trace.TRACE_FILE.resolve().parents
