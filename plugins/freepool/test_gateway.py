"""网关逻辑测试：故障转移 / 无可用账号的可读原因 / SSE 收尾。

用假 sender 直接驱动 gateway.chat，不联网——测的是决策，不是 requests。
"""
from __future__ import annotations

import time

import gateway
import pool
import pytest
from adapters import UpstreamError
from routing import RoutingPolicy, Scheduler


def test_缺失模型用结构化404并列出发现的模型():
    account = _acct("发现", [])
    account.discovered = ["live"]
    with pytest.raises(gateway.NoAccount) as info:
        gateway.chat([account], {"model": "removed"}, senders={})
    assert (info.value.status, info.value.code) == (404, "model_not_found")
    assert "live" in info.value.reason


def test_模型级限流不影响同一个账号的其他模型():
    account = _acct("限流", ["limited", "healthy"])

    def rate_limited(**_):
        raise UpstreamError(429, "limit")

    with pytest.raises(UpstreamError):
        gateway.chat([account], {"model": "limited"}, senders={"openai": rate_limited})
    with pytest.raises(gateway.NoAccount) as info:
        gateway.chat([account], {"model": "limited"}, senders={})
    assert (info.value.status, info.value.code) == (429, "model_rate_limited")
    assert pool.candidates([account], "healthy") == [account]
    data = gateway.models_payload([account], ["limited", "healthy"])["data"]
    assert [row["id"] for row in data] == ["healthy"]
    assert pool.from_dict(pool.to_dict([account]))[0].model_cooldowns == account.model_cooldowns


def test_确定性400不换号():
    accounts = [_acct("a", ["m"]), _acct("b", ["m"])]
    calls = []

    def reject(**kw):
        calls.append(kw["account"].id)
        raise UpstreamError(400, "11115 prompt too long")

    with pytest.raises(UpstreamError) as info:
        gateway.chat(accounts, {"model": "m"}, senders={"openai": reject})
    assert info.value.status == 400
    assert len(calls) == 1
    assert all(a.cooldown_until == 0 for a in accounts)


def test_明确的账号级额度不足仍冷却整账号():
    account = _acct("余额耗尽", ["m1", "m2"])

    def reject(**_):
        raise UpstreamError(429, "no credits", account_wide=True)

    with pytest.raises(UpstreamError) as info:
        gateway.chat([account], {"model": "m1"}, senders={"openai": reject})
    assert gateway.upstream_error_response(info.value) == (429, "account_rate_limited")
    assert not pool.candidates([account], "m2")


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


class _StreamResp:
    """可被 `_peek_stream_error` 探测的假流式响应（`content` 可整包读）。"""

    def __init__(self, body: bytes):
        self._body = body
        self._content = b""
        self._content_consumed = False
        self.raw = object()
        self.closed = False

    @property
    def content(self) -> bytes:
        return self._body

    def iter_lines(self, decode_unicode=False, **_kwargs):
        yield from self._body.splitlines()

    def close(self):
        self.closed = True


def test_trae_returns_first_output_without_waiting_for_end_and_replays_same_iterator():
    entered_tail = []

    class TraeResponse:
        raw = object()

        @property
        def content(self):
            entered_tail.append("whole-body read")
            raise AssertionError("TRAE must not buffer the entire response")

        def iter_lines(self, **kwargs):
            yield from (b"event:metadata", b'data:{"session_id":"test"}', b"",
                        b"event:output", b'data:{"response":"OK"}', b"")
            entered_tail.append("tail")
            yield from (b"event:done", b'data:{"finish_reason":"stop"}')

    account = _acct("trae", ["m"])
    account.channel = "trae"
    response = gateway.chat([account], {"model": "m", "stream": True},
                            senders={"trae": lambda **_: TraeResponse()})
    assert entered_tail == []
    lines = list(response.iter_lines())
    assert lines[4] == b'data:{"response":"OK"}' and lines[-2] == b"event:done"
    assert entered_tail == ["tail"]


def test_trae_invalid_param_does_not_switch_accounts_or_report_upstream_unavailable():
    calls = []
    accounts = [_acct("one", ["m"]), _acct("two", ["m"])]
    for account in accounts:
        account.channel = "trae"

    def reject(**kwargs):
        calls.append(kwargs["account"])
        return _StreamResp(b'event:error\ndata:{"code":4001,"message":"the param is invalid"}\n\n')

    with pytest.raises(UpstreamError) as error:
        gateway.chat(accounts, {"model": "m", "stream": False}, senders={"trae": reject})
    assert gateway.upstream_error_response(error.value) == (400, "request_rejected")
    assert len(calls) == 1
    assert all(account.cooldown_until == 0 for account in accounts)


def test_trae_4011_is_a_model_rate_limit():
    account = _acct("trae", ["limited", "other"])
    account.channel = "trae"
    upstream = _StreamResp(
        b'event:error\ndata:{"code":4011,"message":"Your requests have exceeded the rate limit."}\n\n'
    )

    with pytest.raises(UpstreamError) as error:
        gateway.chat([account], {"model": "limited", "stream": True},
                     senders={"trae": lambda **_: upstream})

    assert gateway.upstream_error_response(error.value) == (429, "model_rate_limited")
    assert upstream.closed
    assert account.available(time.time(), "other")
    assert not account.available(time.time(), "limited")


@pytest.mark.parametrize("requested_model", ["m", "freepool/trae/m"])
def test_trae_new_authorization_gets_a_turn_before_the_old_accounts_exhaust_retries(requested_model):
    legacy = [_acct(f"legacy-{index}", ["m"]) for index in range(gateway.MAX_ATTEMPTS)]
    legacy[0].credential_meta = {"device_id": "f" * 32, "machine_id": "a" * 32}
    authorized = _acct("authorized", ["m"])
    authorized.credential_meta = {"device_id": "123456789012345", "machine_id": "a" * 64}
    authorized.last_used = time.time()
    for account in [*legacy, authorized]:
        account.channel = "trae"

    calls = []

    def sender(**kwargs):
        current = kwargs["account"]
        calls.append(current)
        if current is authorized:
            return _StreamResp(b'event:output\ndata:{"response":"OK"}\n\n')
        return _StreamResp(b'event:error\ndata:{"code":4011,"message":"rate limit"}\n\n')

    gateway.chat([*legacy, authorized], {"model": requested_model}, senders={"trae": sender})
    assert calls == [authorized]
    assert all(account.fail_count == 0 for account in legacy)


def test_trae_device_preference_preserves_explicit_account_priority():
    preferred = _acct("preferred", ["m"], priority=0)
    authorized = _acct("authorized", ["m"])
    preferred.channel = authorized.channel = "trae"
    authorized.credential_meta = {"device_id": "123456789012345", "machine_id": "a" * 64}
    calls = []

    def sender(**kwargs):
        calls.append(kwargs["account"])
        return _StreamResp(b'event:output\ndata:{"response":"OK"}\n\n')

    gateway.chat([authorized, preferred], {"model": "m"}, senders={"trae": sender})
    assert calls == [preferred]


@pytest.mark.parametrize(("strategy", "expected"), [
    ("round_robin", ["a", "b", "a", "b"]),
    ("fill_first", ["a", "a", "a", "a"]),
])
def test_routing_strategy_selects_before_an_upstream_request_finishes(strategy, expected):
    scheduler = Scheduler()
    policy = RoutingPolicy(strategy=strategy)
    accounts = [_acct("a", ["m"]), _acct("b", ["m"])]
    accounts[0].id, accounts[1].id = "a", "b"
    attempts = []

    def sender(**kwargs):
        attempts.append(kwargs["account"].id)
        if len(attempts) == 1:
            # A second request starts while the first sender is still waiting.
            gateway.chat(accounts, {"model": "m"}, **options)
        return _Resp({"ok": True})

    options = dict(policy=policy, scheduler=scheduler, senders={"openai": sender})
    for _ in range(3):
        gateway.chat(accounts, {"model": "m"}, **options)
    assert attempts == expected


def test_sticky_session_migrates_on_failure_and_expires(monkeypatch):
    scheduler = Scheduler()
    policy = RoutingPolicy(strategy="fill_first", sticky=True, session_ttl=60)
    accounts = [_acct("a", ["m", "other"]), _acct("b", ["m", "other"])]
    accounts[0].id, accounts[1].id = "a", "b"
    attempts = []
    stamp = 100.0
    fail_a = False

    def sender(**kwargs):
        attempts.append(kwargs["account"].id)
        if fail_a and kwargs["account"] is accounts[0]:
            raise UpstreamError(429, "model rate limit")
        return _Resp({"ok": True})

    monkeypatch.setattr(gateway.time, "time", lambda: stamp)
    monkeypatch.setattr(gateway.time, "monotonic", lambda: stamp)
    options = dict(policy=policy, scheduler=scheduler, senders={"openai": sender}, session="thread")
    gateway.chat(accounts, {"model": "m"}, **options)
    fail_a = True
    gateway.chat(accounts, {"model": "m"}, **options)
    fail_a = False
    accounts[0].model_cooldowns.clear()
    gateway.chat(accounts, {"model": "m"}, **options)
    gateway.chat(accounts, {"model": "other"}, **options)
    stamp += 61
    gateway.chat(accounts, {"model": "m"}, **options)
    assert attempts == ["a", "a", "b", "b", "a", "a"]


@pytest.mark.parametrize(("status", "cooldown", "limit", "expected"), [
    (503, -1, 0, ["a", "b", "a", "b", "a", "b"]),
    (503, 2, 2, ["a", "b", "a", "b", "a", "b"]),
    (503, 2, 1, ["a", "b"]),
    (429, -1, 0, ["a", "b"]),
    (401, -1, 0, ["a", "b"]),
    (400, -1, 0, ["a"]),
])
def test_retry_bounds_cooldown_and_credential_limit(monkeypatch, status, cooldown, limit, expected):
    attempts = []
    stamp = 100.0
    accounts = [_acct(ref, ["m"]) for ref in ("a", "b", "c")]
    for account in accounts:
        account.id = account.name

    def sleep(seconds):
        nonlocal stamp
        assert 0 < seconds <= limit
        stamp += seconds

    def sender(**kwargs):
        attempts.append(kwargs["account"].id)
        raise UpstreamError(status, "upstream error")

    monkeypatch.setattr(gateway.time, "time", lambda: stamp)
    monkeypatch.setattr(gateway.time, "sleep", sleep)
    policy = RoutingPolicy(retries=2, max_credentials=2, max_retry_wait=limit, transient_cooldown=cooldown)
    with pytest.raises(UpstreamError):
        gateway.chat(accounts, {"model": "m"}, policy=policy, senders={"openai": sender})
    assert len(attempts) == len(expected)
    for start in range(0, len(attempts), 2):
        assert sorted(attempts[start:start + 2]) == expected[start:start + 2]


def test_same_model_from_different_channels_can_be_routed_explicitly():
    model = "deepseek-v4.1-flash"
    workbuddy = _acct("workbuddy", [model])
    workbuddy.channel = "workbuddy"
    trae = _acct("trae", [model])
    trae.channel = "trae"
    accounts = [workbuddy, trae]
    rows = gateway.models_payload(accounts, [model])["data"]
    assert [(row["id"], row["channel"]) for row in rows] == [
        ("freepool/workbuddy/deepseek-v4.1-flash", "workbuddy"),
        ("freepool/trae/deepseek-v4.1-flash", "trae"),
    ]
    calls = []

    def send_trae(**kwargs):
        calls.append((kwargs["account"].channel, kwargs["payload"]["model"]))
        return _StreamResp(b'event:output\ndata:{"response":"OK"}\n\n')

    senders = {"trae": send_trae}
    gateway.chat(accounts, {"model": rows[1]["id"], "_protocol": "buddy"}, senders=senders)
    assert calls == [("trae", model)]

    trae.disabled_models = [model]
    assert [row["id"] for row in gateway.models_payload(accounts, [model])["data"]] == [rows[0]["id"]]
    with pytest.raises(gateway.NoAccount) as error:
        gateway.chat(accounts, {"model": rows[1]["id"]}, senders=senders)
    assert error.value.code == "model_disabled"
    assert len(calls) == 1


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


# ── SSE 回放：`_peek_stream_error` 探测后必须保留事件分隔 ────────────────
#
# 🔴 2026-12-04 真实缺陷：探测为了判断 200 是不是业务错误，会整包读一遍再
# 把字节"回放"给下游。回放时过滤掉空行 ⇒ 下游收到 `data:…\ndata:…` 的粘连
# 流；裸 requests 能忍，但标准 OpenAI 客户端（SDK / LangChain）按空行分帧，
# 结果是零事件。下面三条锁住这个行为，别再把空行吞掉。

def _events(out: bytes) -> list[list[bytes]]:
    """按 SSE 的空行分帧（空块丢掉）。"""
    return [block.splitlines() for block in out.split(b"\n\n") if block.strip()]


def _stream_via_chat(body: bytes):
    return gateway.chat(
        [_acct("a", ["m"])],
        {"model": "m", "stream": True},
        senders={"openai": lambda **_: _StreamResp(body)},
    )


def test_探测后回放的流仍是合法SSE():
    body = (
        b'event:metadata\ndata:{"session_id":"x"}\n\n'
        b'event:message\ndata:{"response":"TONG"}\n\n'
        b'event:done\ndata:{"finish_reason":"stop"}\n\n'
    )

    out = b"".join(gateway.sse_relay(_stream_via_chat(body)))
    events = _events(out)

    assert b"\n\n" in out, f"没有任何事件分隔：{out[:200]!r}"
    assert b"}\ndata:" not in out, f"事件被粘成一条：{out[:200]!r}"
    assert [block[0] for block in events] == [
        b"event:metadata", b"event:message", b"event:done", b"data: [DONE]",
    ]
    assert out.count(b"[DONE]") == 1


def test_探测后回放不重复上游的DONE():
    body = (
        b'event:message\ndata:{"response":"Hi"}\n\n'
        b'event:done\ndata:{"finish_reason":"stop"}\n\n'
        b'data: [DONE]\n\n'
    )

    out = b"".join(gateway.sse_relay(_stream_via_chat(body)))

    assert out.count(b"[DONE]") == 1
    assert (
        b'data:{"response":"Hi"}\n\n'
        b'event:done\ndata:{"finish_reason":"stop"}\n\n'
        b'data: [DONE]'
    ) in out


def test_探测后回放把CRLF归一成合法分帧():
    body = b'event:message\r\ndata:{"response":"Hi"}\r\n\r\ndata: [DONE]\r\n\r\n'

    out = b"".join(gateway.sse_relay(_stream_via_chat(body)))

    assert b"\r" not in out, f"CRLF 没有被归一：{out[:200]!r}"
    assert b'data:{"response":"Hi"}\n\ndata: [DONE]' in out
