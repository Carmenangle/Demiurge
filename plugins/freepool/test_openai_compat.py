"""Cline / LobsterAI 对话链路测试。

## 验证边界（必须写清）

号池里**没有**这两个渠道的账号，所以：
- ✅ 可以确定：端点、请求头、令牌前缀、错误分类——这些是从源码逐字段抄的；
- ❌ 不能声称：真实对话可用（没跑过带有效凭据的请求）。

端点可达性实测过：两者都返回 401 而不是 404/连接失败，
说明**地址是对的、请求被接受了**，只是缺有效凭据。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cline_sender as cs  # noqa: E402
import lobsterai_sender as ls  # noqa: E402


def _account(channel: str, **meta):
    return type("A", (), {
        "channel": channel, "api_key": "KEY",
        "credential_meta": meta or {"access_token": "TOKEN"},
    })()


# ── Cline ────────────────────────────────────────────────────────────────

def test_cline端点():
    assert cs.API_BASE == "https://api.cline.bot"
    assert cs.CHAT_PATH == "/api/v1/chat/completions"
    assert cs.MODELS_PATH == "/api/v1/models"


def test_cline令牌必须带workos前缀():
    """🔴 Cline 的 bearer 是 `workos:<token>`。送裸 token 会 401，
    而错误信息**不会告诉你**是少了前缀。"""
    assert cs.resolve_token(_account("cline", access_token="abc")) == "workos:abc"
    assert cs.build_headers(_account("cline", access_token="abc"))["Authorization"] == \
        "Bearer workos:abc"


def test_cline已有前缀不重复加():
    """官方 token 有时已带前缀，再拼一次就变成 `workos:workos:x`。"""
    assert cs.resolve_token(_account("cline", access_token="workos:xyz")) == "workos:xyz"


def test_cline空令牌不炸():
    assert cs.resolve_token(_account("cline", access_token="")) == ""


def test_cline客户端指纹头齐():
    headers = cs.build_headers(_account("cline"))
    assert headers["HTTP-Referer"] == "https://cline.bot"
    assert headers["X-Title"] == "Cline"
    assert headers["X-IS-MULTIROOT"] == "false"
    assert headers["X-CLIENT-TYPE"] == "cline-sdk"
    assert headers["Accept"] == "text/event-stream"


def test_cline模型目录解析(monkeypatch):
    payload = {"data": [{"id": "a/b", "name": "Model A"}, "c/d", {"no_id": 1}]}

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Session:
        trust_env = True

        def get(self, *a, **k):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(cs.requests, "Session", lambda: _Session())
    rows = cs.fetch_models(_account("cline"))
    ids = [r["id"] for r in rows]
    assert ids == ["a/b", "c/d"]


def test_cline模型目录失败返回空表(monkeypatch):
    class _Session:
        trust_env = True

        def get(self, *a, **k):
            raise cs.requests.RequestException("boom")

        def close(self):
            pass

    monkeypatch.setattr(cs.requests, "Session", lambda: _Session())
    assert cs.fetch_models(_account("cline")) == []


# ── LobsterAI ────────────────────────────────────────────────────────────

def test_lobsterai端点是有道server子域():
    """🔴 `lobsterai.youdao.com` 是门户页，不是 API。API 在 `-server` 子域上。
    这个区别我实测过：用错域名会拿到一个看起来像"服务不存在"的响应。"""
    assert ls.API_BASE == "https://lobsterai-server.youdao.com"
    assert ls.PORTAL_BASE == "https://lobsterai.youdao.com"
    assert ls.API_BASE != ls.PORTAL_BASE
    assert ls.CHAT_PATH == "/api/proxy/v1/chat/completions"


def test_lobsterai客户端头齐():
    headers = ls.build_headers(_account("lobsterai", access_token="T"))
    assert headers["Authorization"] == "Bearer T"
    assert headers["X-LobsterAI-Client-Capabilities"] == ls.CLIENT_CAPABILITIES
    assert headers["X-LobsterAI-Client-Version"] == ls.CLIENT_VERSION
    assert headers["User-Agent"] == "LobsterAI/0.1.0"
    # 必须同时声明两种 Accept：只写 json 会拿到整包而不是流。
    assert "text/event-stream" in headers["Accept"]
    assert "application/json" in headers["Accept"]


def test_lobsterai用兜底版本号():
    """官方会去 api-overmind 拉最新版本号；这里固定兜底值——
    多一次网络往返换一个版本号不值得（而且失败还得走兜底）。"""
    assert ls.CLIENT_VERSION == "2026.9.4"


# ── 共用基类 ──────────────────────────────────────────────────────────────

def test_openai兼容基类绑定共享异常():
    """🔴 与 buddy 同源的要求：基类抛的异常必须能被网关的
    `except UpstreamError` 捕获，否则不换号不冷却。"""
    import openai_compat
    from adapters import UpstreamError as shared

    assert openai_compat._UPSTREAM_ERROR is shared


def test_错误分类可读():
    import openai_compat

    assert "凭据无效" in openai_compat.explain_error(401, "", "X")
    assert "地区限制" in openai_compat.explain_error(403, "", "X")
    assert "积分不足" in openai_compat.explain_error(402, "", "X")
    assert "限流" in openai_compat.explain_error(429, "", "X")
    assert "服务异常" in openai_compat.explain_error(503, "", "X")


def test_build_bearer():
    import openai_compat

    assert openai_compat.build_bearer("abc", "workos:") == "workos:abc"
    assert openai_compat.build_bearer("workos:abc", "workos:") == "workos:abc"
    assert openai_compat.build_bearer("abc") == "abc"
    assert openai_compat.build_bearer("", "workos:") == ""
