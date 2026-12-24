"""验证 `_aggregate_stream` 能把 OpenAI SSE 片段拼成完整 chat.completion。

对应缺陷（2026-12-05 用户实测）：
非流式请求 trae，早先无条件 `response.json()`，而 trae 回的是事件流 ⇒
`Expecting value: line 1 column 1` ⇒ **上游明明能用，网关一律报错**。

修法：非流式也走按协议选好的转换器，再把片段聚合成整条 JSON。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import serve  # noqa: E402


def _chunks(lines: list[dict]) -> list[bytes]:
    """把若干 OpenAI chunk 编成 SSE 字节块。"""
    out = []
    for item in lines:
        out.append(
            ("data: " + json.dumps(item, ensure_ascii=False) + "\n\n").encode("utf-8")
        )
    return out


def _chunk(delta: dict, finish=None) -> dict:
    return {
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def test_纯文本内容被拼起来():
    body = serve._aggregate_stream(_chunks([
        _chunk({"content": "1"}),
        _chunk({"content": "+"}),
        _chunk({"content": "1"}),
        _chunk({}, "stop"),
    ]))
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "1+1"
    assert body["choices"][0]["finish_reason"] == "stop"


def test_只有reasoning时content为空但不是错误():
    """TRAE 的思考过程在 reasoning_content；没正文就该是空串。"""
    body = serve._aggregate_stream(_chunks([
        _chunk({"reasoning_content": "想"}),
        _chunk({"reasoning_content": "一想"}),
        _chunk({}, "stop"),
    ]))
    message = body["choices"][0]["message"]
    assert message["content"] == ""
    assert message["reasoning_content"] == "想一想"


def test_同时有思考和正文时都保留():
    body = serve._aggregate_stream(_chunks([
        _chunk({"reasoning_content": "计算"}),
        _chunk({"content": "2"}),
        _chunk({}, "stop"),
    ]))
    message = body["choices"][0]["message"]
    assert message["content"] == "2"
    assert message["reasoning_content"] == "计算"


def test_tool_calls按index合并():
    body = serve._aggregate_stream(_chunks([
        _chunk({"tool_calls": [{"index": 0, "id": "call_1",
                                "function": {"name": "f", "arguments": '{"a"'}}]}),
        _chunk({"tool_calls": [{"index": 0,
                                "function": {"arguments": ":1}"}}]}),
        _chunk({}, "tool_calls"),
    ]))
    calls = body["choices"][0]["message"]["tool_calls"]
    assert len(calls) == 1
    assert calls[0]["function"]["arguments"] == '{"a":1}'
    assert calls[0]["id"] == "call_1"


def test_没有finish_reason时兜底为stop():
    body = serve._aggregate_stream(_chunks([_chunk({"content": "x"})]))
    assert body["choices"][0]["finish_reason"] == "stop"


def test_流内错误要抛出来而不是伪装成空回答():
    """错误必须上抛，让调用方按失败处理（进而触发换号）。"""
    raw = [('data: ' + json.dumps({"error": {"message": "quota"}}) + "\n\n").encode()]
    try:
        serve._aggregate_stream(raw)
    except ValueError as exc:
        assert "quota" in str(exc)
    else:
        raise AssertionError("流内错误没有抛异常，会被当成空回答")


def test_DONE标记被忽略():
    raw = _chunks([_chunk({"content": "ok"})])
    raw.append(b"data: [DONE]\n\n")
    body = serve._aggregate_stream(raw)
    assert body["choices"][0]["message"]["content"] == "ok"


def test_哪些协议需要解包():
    """trae/qoder/zcode 的响应不是 OpenAI JSON，必须先解包。"""
    assert serve._needs_stream_unwrap("trae") is True
    assert serve._needs_stream_unwrap("qoder") is True
    # 标准 OpenAI 兼容上游不需要（直接 json() 就行）。
    assert serve._needs_stream_unwrap("openai") is False


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print()
    print("全部通过" if not failures else f"{failures} 条失败")
