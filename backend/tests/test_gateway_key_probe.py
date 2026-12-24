"""核心代探网关模型时自动代取网关口令（2026-12-01 用户报障）。

## 用户问题

> 账号池的启用的模型并未在对话框的模型选项看到对应的

## 完整根因链

1. 面板「添加到对话模型」只取 `default_model`（号池没声明 → 空卡）；
2. 点「探测模型」想补全列表 → 核心代探 `GET {base}/models`；
3. **号池网关要求网关 key**，无 key 返回 401；
4. 前端不知道这把 key（插件生成、只存插件 state.json）→ 探测永远失败；
5. 结果：对话选项里只有一张空卡，号池模型一个都看不到。

修法：核心代探时，若目标是**本机回环**且调用方没给 key，
就去插件管理面 `/admin/gateway-key` 取。

🔴 红线不变：插件仍然拿不到**上游模型密钥**。这里取的是
"访问插件网关的口令"，方向是 核心→插件，不是 插件→上游。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import plugin_runtime  # noqa: E402


# ── 回环判定 ──────────────────────────────────────────────────────────────

def test_回环地址被认出():
    for url in ("http://127.0.0.1:18326/v1", "http://localhost:1/v1",
                "http://[::1]:8080/v1", "http://0.0.0.0:9000"):
        assert plugin_runtime._is_loopback_url(url), url


def test_外部地址不算回环():
    for url in ("https://api.openai.com/v1", "https://ai.t8star.org/v1",
                "http://192.168.1.5:8080/v1"):
        assert not plugin_runtime._is_loopback_url(url), url


def test_坏地址不炸():
    assert plugin_runtime._is_loopback_url("not-a-url") is False
    assert plugin_runtime._is_loopback_url("") is False


# ── 取 key 的优先级 ───────────────────────────────────────────────────────

def test_调用方给的key优先(monkeypatch):
    """用户在卡上填的 key 永远优先 —— 外部网关只走这条。"""
    provider = {"id": "x", "base_url": "https://api.example.com/v1"}

    def boom(*_args, **_kwargs):
        raise AssertionError("不该去取网关口令")

    monkeypatch.setattr(plugin_runtime, "_probe_get", boom)
    assert plugin_runtime._resolve_gateway_key(provider, provider["base_url"], "MY-KEY") == "MY-KEY"


def test_外部地址没给key就返回空():
    """外部网关不代取：核心没有也不该有它的 key。"""
    provider = {"id": "x", "base_url": "https://api.example.com/v1"}
    assert plugin_runtime._resolve_gateway_key(provider, provider["base_url"], "") == ""


def test_回环地址代取成功(monkeypatch):
    """🔴 用户报障的直接修复点。"""
    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"ok": True, "key": "abc123"}

    captured: list[str] = []

    def fake_get(url, _base, _headers):
        captured.append(url)
        return FakeResponse()

    monkeypatch.setattr(plugin_runtime, "_probe_get", fake_get)
    provider = {"id": "freepool", "base_url": "http://127.0.0.1:18326/v1"}
    key = plugin_runtime._resolve_gateway_key(provider, provider["base_url"], "")
    assert key == "abc123"
    # `/v1` 要去掉再拼管理面路径。
    assert captured == ["http://127.0.0.1:18326/admin/gateway-key"]


def test_管理面404时返回空(monkeypatch):
    """插件没实现该端点时不能挂，只是拿不到 key。"""
    class FakeResponse:
        status_code = 404

        @staticmethod
        def json():
            return {}

    monkeypatch.setattr(plugin_runtime, "_probe_get", lambda *a, **k: FakeResponse())
    provider = {"id": "x", "base_url": "http://127.0.0.1:1/v1"}
    assert plugin_runtime._resolve_gateway_key(provider, provider["base_url"], "") == ""


def test_网络异常返回空(monkeypatch):
    def boom(*_args, **_kwargs):
        raise plugin_runtime.requests.RequestException("连不上")

    monkeypatch.setattr(plugin_runtime, "_probe_get", boom)
    provider = {"id": "x", "base_url": "http://127.0.0.1:1/v1"}
    assert plugin_runtime._resolve_gateway_key(provider, provider["base_url"], "") == ""


# ── 🔴 真正咬住 bug 的那条：探测本身必须用上代取的口令 ────────────────────
#
# 前三版测试只直接调 `_resolve_gateway_key`，于是把
# `probe_provider_models` 里那句 `token = _resolve_gateway_key(...)`
# 改回 `token = api_key` 时，红测**照样全绿** —— 因为测试碰不到那个接缝。
# 下面这条走完整入口，才能证明口令真的被用上了。

def test_探测时真的带上代取的口令(monkeypatch):
    """端到端：没传 api_key，核心也要带着口令去请求 /models。"""
    sent: list[dict] = []

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"data": [{"id": "m1"}, {"id": "m2"}]}

    def fake_get(url, _base, headers):
        sent.append({"url": url, "headers": headers})
        # 第一次是取口令，第二次才是探测模型。
        if url.endswith("/admin/gateway-key"):
            return FakeResponse()  # 复用一个假响应，下面按 url 区分
        return FakeResponse()

    class KeyResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"ok": True, "key": "SECRET-GW"}

    def routed_get(url, base, headers):
        if url.endswith("/admin/gateway-key"):
            sent.append({"url": url, "headers": headers})
            return KeyResponse()
        sent.append({"url": url, "headers": headers})
        return FakeResponse()

    monkeypatch.setattr(plugin_runtime, "_probe_get", routed_get)
    monkeypatch.setattr(plugin_runtime, "_find_provider", lambda pid: {
        "id": pid, "base_url": "http://127.0.0.1:18326/v1",
    })

    result = plugin_runtime.probe_provider_models("freepool", "")
    assert result["ok"] is True
    assert result["models"] == ["m1", "m2"]

    # 探测那次请求必须带上口令
    model_calls = [call for call in sent if call["url"].endswith("/v1/models")]
    assert model_calls, "没有发出探测请求"
    assert model_calls[-1]["headers"].get("Authorization") == "Bearer SECRET-GW"


# ── 聊天缺 key：只代取「已声明的本地插件网关」口令（2026-12-16） ──────────

def test_聊天缺key只代取已声明的本地插件网关(monkeypatch):
    class KeyResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"ok": True, "key": "SECRET-GW"}

    calls: list[str] = []

    def fake_get(url, _base, _headers):
        calls.append(url)
        return KeyResponse()

    monkeypatch.setattr(plugin_runtime, "plugin_providers", lambda: [
        {"id": "freepool", "plugin_id": "freepool", "base_url": "http://127.0.0.1:18326/v1"},
        {"id": "ext", "plugin_id": "ext", "base_url": "https://api.example.com/v1"},
    ])
    monkeypatch.setattr(plugin_runtime, "_probe_get", fake_get)

    # 带 /v1、不带 /v1、尾斜杠都认同一张声明
    assert plugin_runtime.resolve_chat_gateway_key("http://127.0.0.1:18326/v1") == "SECRET-GW"
    assert plugin_runtime.resolve_chat_gateway_key("http://127.0.0.1:18326/v1/") == "SECRET-GW"
    assert plugin_runtime.resolve_chat_gateway_key("http://127.0.0.1:18326") == "SECRET-GW"
    assert calls == ["http://127.0.0.1:18326/admin/gateway-key"] * 3

    # 未声明的回环端点（如本机 Ollama）与外部网关都不代取、不发请求
    assert plugin_runtime.resolve_chat_gateway_key("http://127.0.0.1:11434/v1") == ""
    assert plugin_runtime.resolve_chat_gateway_key("http://localhost:18001/v1") == ""
    assert plugin_runtime.resolve_chat_gateway_key("https://api.example.com/v1") == ""
    assert len(calls) == 3
