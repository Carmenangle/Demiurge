"""网关逻辑测试：故障转移 / 无可用账号的可读原因 / SSE 收尾。

用假 sender 直接驱动 gateway.chat，不联网——测的是决策，不是 requests。
"""
from __future__ import annotations

import pytest

import gateway
import pool
from adapters import UpstreamError


def _acct(name: str, models: list[str], *, priority: int = 100) -> pool.Account:
    return pool.new_account(
        channel="c", name=name, base_url="http://up/v1",
        api_key=f"key-{name}", models=models, priority=priority,
    )


class _Resp:
    def __init__(self, payload=None, lines=None):
        self._payload = payload
        self._lines = lines or []
        self.closed = False

    def json(self):
        return self._payload

    def iter_lines(self, decode_unicode=False):
        yield from self._lines

    def close(self):
        self.closed = True


def _sender(behaviour):
    """behaviour: {api_key: (exception | payload)}。

    返回的 sender 记录每次调用；成功时**复用**同一个 `_Resp`，便于断言"拿到的是哪个响应"。
    """
    calls: list[dict] = []
    responses: dict[str, _Resp] = {}

    def send(*, base_url, api_key, payload, stream):
        calls.append({"api_key": api_key, "payload": payload, "stream": stream})
        outcome = behaviour[api_key]
        if isinstance(outcome, Exception):
            raise outcome
        if api_key not in responses:
            responses[api_key] = _Resp(outcome)
        return responses[api_key]

    send.calls = calls  # type: ignore[attr-defined]
    return send


# ── 故障转移 ──────────────────────────────────────────────────────────────

def test_首选账号401后自动换下一个():
    send = _sender({
        "key-bad": UpstreamError(401, "invalid key"),
        "key-good": {"ok": True},
    })
    bad = _acct("bad", ["m"], priority=0)
    good = _acct("good", ["m"], priority=1)

    response = gateway.chat([good, bad], {"model": "m", "messages": []},
                            senders={"openai": send})

    assert response.json() == {"ok": True}
    # 真的先打了坏号，再换好号（顺序由优先级决定）
    assert [c["api_key"] for c in send.calls] == ["key-bad", "key-good"]
    assert bad.blocked is False and bad.cooldown_until > 0  # 401 只冷却，未拉黑
    assert good.ok_count == 1


def test_换号不超过尝试上限():
    accounts = [_acct(f"a{index}", ["m"], priority=index) for index in range(6)]
    calls: list[str] = []

    def counting(*, base_url, api_key, payload, stream):
        calls.append(api_key)
        raise UpstreamError(500, "boom")

    with pytest.raises(UpstreamError):
        gateway.chat(accounts, {"model": "m"}, senders={"openai": counting})

    assert len(calls) == gateway.MAX_ATTEMPTS


def test_不改调用方的payload也带不上内部字段():
    """`_protocol` 是内部标记，不能出现在发往上游的 body 里，也不能污染原 dict。"""
    send = _sender({"key-a": _Resp({"ok": True})})
    original = {"model": "m", "_protocol": "openai", "messages": []}

    gateway.chat([_acct("a", ["m"])], original, senders={"openai": send})

    assert send.calls[0]["payload"] == {"model": "m", "messages": []}
    assert original["_protocol"] == "openai"  # 原 dict 未被 pop


def test_全部账号失败时抛最后一次的原因为准():
    def boom(*, base_url, api_key, payload, stream):
        raise UpstreamError(429, "rate limited")

    with pytest.raises(UpstreamError) as info:
        gateway.chat([_acct("a", ["m"])], {"model": "m"}, senders={"openai": boom})
    assert info.value.status == 429


# ── 无可用账号：原因要能指导下一步 ────────────────────────────────────────

def test_没有账号声明该模型时说明号池里有什么():
    accounts = [_acct("a", ["m1"])]
    with pytest.raises(gateway.NoAccount) as info:
        gateway.chat(accounts, {"model": "m9"}, senders={"openai": _sender({})})
    assert "没有账号声明模型 m9" in info.value.reason
    assert "m1" in info.value.reason


def test_全部冷却时告知最快多久恢复():
    account = _acct("a", ["m"])
    pool.mark_failure(account, status=429)
    reason = gateway.explain_no_account([account], "m")
    assert "冷却" in reason and "秒后恢复" in reason


def test_全部拉黑时提示更换key():
    account = _acct("a", ["m"])
    for _ in range(pool.AUTH_FAILURES_TO_BLOCK):
        pool.mark_failure(account, status=401)
    reason = gateway.explain_no_account([account], "m")
    assert "凭据失效" in reason and "key" in reason


# ── /v1/models 只列真能用的 ───────────────────────────────────────────────

def test_models只列至少有一个可用账号的模型():
    a = _acct("a", ["m1", "m2"])
    b = _acct("b", ["m3"])
    pool.mark_failure(b, status=429)  # m3 唯一账号在冷却

    payload = gateway.models_payload([a, b], ["m1", "m2", "m3"])

    ids = [row["id"] for row in payload["data"]]
    assert ids == ["m1", "m2"]


# ── SSE 收尾 ──────────────────────────────────────────────────────────────

def test_上游已发DONE时不再补第二个():
    """🔴 上游自己会发 [DONE]，再补一个就是两个（2026-11-29 实测踩到）。"""
    response = _Resp(lines=[b'data: {"a":1}', b"", b"data: [DONE]"])

    out = b"".join(gateway.sse_relay(response))

    assert out.count(b"[DONE]") == 1
    assert response.closed is True


def test_上游没发DONE时补一个收尾():
    response = _Resp(lines=[b'data: {"a":1}'])

    out = b"".join(gateway.sse_relay(response))

    assert out.count(b"[DONE]") == 1


def test_上游中断时已发内容保留并补DONE():
    class _Broken:
        def __init__(self):
            self.closed = False

        def iter_lines(self, decode_unicode=False):
            yield b'data: {"a":1}'
            raise ConnectionError("upstream died")

        def close(self):
            self.closed = True

    broken = _Broken()
    out = b"".join(gateway.sse_relay(broken))

    assert b'"a":1' in out
    assert out.count(b"[DONE]") == 1
    assert broken.closed is True
