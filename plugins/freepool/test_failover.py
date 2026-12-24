"""验证「一个号没额度时会不会自动换下一个号」（2026-12-04 用户提问）。

## 用户的问题

> 这种多个账号的如果一个没号那不应该可以轮换吗

## 真实缺陷

`gateway.chat` 里本来就有 `for account in ordered[:MAX_ATTEMPTS]` 的换号循环，
但 **TRAE 拒绝时返回的是 HTTP 200 + `event:error`（额度用尽 code 4008）**，
不是 4xx/5xx。早先只看状态码 ⇒ 200 就 `mark_success` + `return` ⇒
**换号从来不触发**，"多号轮换"这个核心价值等于没实现。

修法：`_peek_stream_error()` 在写响应头之前偷看首个事件，
确认是业务错误就记失败 + 换号；正常流把字节塞回去，零影响。

## 这个测试的边界

**只用假 sender，不打真实上游**（用户明确要求：测试不许消耗真实模型积分）。
被测的是**轮换逻辑本身**，与具体渠道无关。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway  # noqa: E402
import pool  # noqa: E402


class _FakeResponse:
    """够用的流式 Response 替身。

    🔴 `content` 必须实现：现在的探测**对流式也整包读**（回卷不可靠，
    见 `gateway._peek_stream_error` 的注释），探测完再把缓存交给下游。
    """

    def __init__(self, lines: list[bytes]) -> None:
        self.status_code = 200
        self._lines = list(lines)
        self._raw_bytes = b"\n".join(self._lines)
        self._content = b""
        self._content_consumed = False
        self.raw = object()
        self.closed = False

    @property
    def content(self) -> bytes:
        """模拟 requests：`content` 总是返回完整字节。"""
        return self._raw_bytes

    def iter_lines(self, chunk_size: int = 512, **kwargs):  # noqa: ARG002
        body = self._content if self._content_consumed else self._raw_bytes
        for line in body.splitlines():
            yield line

    def iter_content(self, chunk_size: int = 512, **kwargs):  # noqa: ARG002
        body = self._content if self._content_consumed else self._raw_bytes
        yield body

    def close(self) -> None:
        self.closed = True

    def body_text(self) -> str:
        """把"已读回缓存 + 剩余未读"拼成完整文本（模拟下游消费）。"""
        head = (self._content or b"").decode("utf-8", errors="replace")
        rest = "\n".join(
            (x if isinstance(x, bytes) else str(x).encode()).decode("utf-8", "replace")
            for x in self.iter_lines()
        )
        return head + rest


def _account(name: str, priority: int) -> pool.Account:
    return pool.from_dict([{
        "id": f"t-{name}", "channel": "trae", "name": name,
        "base_url": "http://fake", "api_key": "K",
        "models": ["m1"], "discovered": ["m1"], "disabled_models": [],
        "priority": priority,
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "T"},
    }])[0]


#: 额度用尽：HTTP 200，错误在流里（真实 TRAE 形态，第一帧之后就到）。
EXHAUSTED = [
    b'event:notify_usage',
    b'data:{"usage_type":7,"remain_usage":{"cn_credits":0}}',
    b'',
    b'event:error',
    b'data:{"code":4008,"message":"Your requests have exceeded the quota."}',
    b'',
    b'event:done',
    b'data:{"finish_reason":"stop"}',
]

#: 正常生成（ASCII 内容，避免 bytes 字面量装不下非 ASCII）。
HEALTHY = [
    b'event:metadata',
    b'data:{"session_id":"x"}',
    b'',
    b'event:message',
    b'data:{"response":"TONG","reasoning_content":null}',
    b'',
    b'event:done',
    b'data:{"finish_reason":"stop"}',
]


def _run(accounts, plan: dict[str, list[bytes]]):
    """走真实 `gateway.chat`，只把 sender 换成假响应。"""
    def fake_sender(*, base_url, api_key, payload, stream, account=None):  # noqa: ARG001
        return _FakeResponse(plan[account.name])

    return gateway.chat(
        accounts, {"model": "m1", "stream": True},
        senders={"trae": fake_sender},
    )


def test_流内错误会触发换号():
    """🔴 用户问题的正面回答：会换。"""
    bad = _account("exhausted", priority=1)   # 优先，但额度用尽
    good = _account("healthy", priority=2)
    response = _run([bad, good], {"exhausted": EXHAUSTED, "healthy": HEALTHY})
    text = response.body_text()
    assert "TONG" in text, f"没有换到健康号，拿到的是：{text[:200]}"
    assert "exceeded the quota" not in text, "把失败号的内容透出去了"


def test_没额度的号被记为失败():
    """换号之外还要记失败、记冷却 —— 否则下次还被优先选中。"""
    bad = _account("exhausted", priority=1)
    good = _account("healthy", priority=2)
    _run([bad, good], {"exhausted": EXHAUSTED, "healthy": HEALTHY})
    assert bad.fail_count >= 1, "没额度的号没被记失败，下次还会被优先选中"
    assert bad.cooldown_until, "没记冷却时间，请求会立刻再打同一个号"


def test_健康号不被误记失败():
    bad = _account("exhausted", priority=1)
    good = _account("healthy", priority=2)
    _run([bad, good], {"exhausted": EXHAUSTED, "healthy": HEALTHY})
    assert good.fail_count == 0, "健康号被误记失败"


def test_正常流不会被误判成错误():
    """🔴 探针读掉首几行后必须还回去，且不能误杀正常响应。"""
    good = _account("healthy", priority=1)
    response = _run([good], {"healthy": HEALTHY})
    assert good.fail_count == 0, "正常响应被误判成失败"
    assert "TONG" in response.body_text(), "正常流的内容丢了"


def test_全部没额度时抛出可读原因():
    """都失败要如实报，不能假装成功。"""
    a = _account("ex1", priority=1)
    b = _account("ex2", priority=2)
    try:
        _run([a, b], {"ex1": EXHAUSTED, "ex2": EXHAUSTED})
    except gateway.UpstreamError as exc:
        text = str(exc)
        assert ("exceeded" in text) or ("额度" in text) or ("4008" in text), \
            f"错误原因不可读：{text[:120]}"
    else:
        raise AssertionError("全部失败却没有抛异常")


def test_只试MAX_ATTEMPTS个账号():
    """号再多也只试前 MAX_ATTEMPTS 个，不能让一个请求打穿整个池子。"""
    accounts = [_account(f"bad{i}", priority=i) for i in range(1, 6)]
    try:
        _run(accounts, {a.name: EXHAUSTED for a in accounts})
    except gateway.UpstreamError:
        pass
    tried = sum(1 for a in accounts if a.fail_count > 0)
    assert tried == gateway.MAX_ATTEMPTS, (
        f"试了 {tried} 个号，应为 {gateway.MAX_ATTEMPTS}"
    )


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
