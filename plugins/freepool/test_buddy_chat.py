"""WorkBuddy / CodeBuddy **对话链路**测试（与 test_buddy.py 的登录测试分开）。

## 为什么这些断言值得写

这条链路跑通之前踩了三个**静默**坑，每个都不会让任何测试变红：

1. 异常类分裂（模块自定义 vs adapters 共享）→ 不换号、不冷却、只报一次错；
2. 错误体被截断后 `json.loads` 失败 → 账号级错误被误判成请求错误；
3. `mark_failure` 改了内存但不落盘 → 坏号每次都被优先选中。

它们的共同点是「看起来正常工作，实际一直在用错的方式」。所以这里专门锁住。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import buddy_sender as bs  # noqa: E402


# ── 协议常量 ──────────────────────────────────────────────────────────────

def test_双版本端点不同():
    """国内版必须用 codebuddy.cn：用 workbuddy.ai 会拿到 APISIX 的 401 网关页，
    看起来像凭据失效，其实是打错了站（实测过）。"""
    assert bs.PRODUCTS["workbuddy"]["endpoint"] == "https://www.workbuddy.ai"
    assert bs.PRODUCTS["buddy"]["endpoint"] == "https://www.codebuddy.cn"
    assert bs.PRODUCTS["workbuddy"]["endpoint"] != bs.PRODUCTS["buddy"]["endpoint"]


def test_按模型族切UA():
    """服务端按 UA 判产品形态：国内系模型必须用国内版 UA。"""
    assert bs.resolve_user_agent("gpt-5") == bs.UA_INTL
    assert bs.resolve_user_agent("claude-x") == bs.UA_INTL
    for model in ("glm-5.3", "hy4flash-free", "kimi-k3-1", "minimax-m2.5"):
        assert bs.resolve_user_agent(model) == bs.UA_CN, model


def test_未知模型族回退国际版UA():
    assert bs.resolve_user_agent("something-new") == bs.UA_INTL


# ── credits 解析：绝不能把付费模型误判成免费 ─────────────────────────────

def test_解析credits额度():
    assert bs.parse_credits("x0.51 credits") == 0.51
    assert bs.parse_credits("x2.00 credits") == 2.0
    assert bs.parse_credits("x0.00 credits") == 0.0
    assert bs.parse_credits(0.3) == 0.3


def test_解析不出来的credits返回None():
    """🔴 返回 None 而不是 0：把付费模型当免费会让用户在不知情下烧积分。"""
    assert bs.parse_credits("") is None
    assert bs.parse_credits(None) is None
    assert bs.parse_credits("free") is None


def test_只有确定免费才算免费():
    assert bs.is_free_model("x0.00 credits") is True
    assert bs.is_free_model("x0.03 credits") is False
    assert bs.is_free_model("") is False
    assert bs.is_free_model(None) is False


# ── 错误码：对截断免疫 ────────────────────────────────────────────────────

def test_错误码从完整错误体提取():
    raw = '{"code":11128,"msg":"request illegal","requestId":"x"}'
    assert bs._error_code(raw) == "11128"
    nested = '{"error":{"data":{"code":14018,"msg":"Credits exhausted"}}}'
    assert bs._error_code(nested) == "14018"


def test_错误码对截断错误体也有效():
    """🔴 回归：调用方为了不刷屏会截断错误体（`response.text[:300]`），
    截断后的 JSON 无效，`json.loads` 必然失败——

    早先用 json 解析，于是账号级错误（11128 = 渠道校验失败）被误判成
    「普通请求错误」，**不换号也不冷却**，坏号被反复选中。
    """
    truncated = '{"code":11128,"msg":"request illegal","requestId":"x","displayM'
    assert bs._error_code(truncated) == "11128"


def test_账号级错误码集合():
    assert "14018" in bs._BUDDY_ACCOUNT_LEVEL_CODES  # 积分耗尽
    assert "11140" in bs._BUDDY_ACCOUNT_LEVEL_CODES  # 账号被限制
    assert "11128" in bs._BUDDY_ACCOUNT_LEVEL_CODES  # 渠道校验失败


def test_上下文超限是请求级错误不触发冷却换号():
    """11115（prompt is too long）换号也没用：只能由调用方缩小请求。"""
    raw = '{"code":11115,"msg":"prompt is too long: 100001 tokens > 100000 maximum"}'
    assert bs._error_code(raw) == "11115"
    assert "11115" not in bs._BUDDY_ACCOUNT_LEVEL_CODES
    text = bs._explain(400, raw, "WorkBuddy")
    assert "11115" in text
    assert "上下文" in text


def test_错误解释是可读中文():
    text = bs._explain(429, '{"code":14018,"msg":"Credits exhausted"}', "WorkBuddy")
    assert "积分" in text
    assert "14018" in text


def test_截断错误体也能给出可读解释():
    truncated = '{"code":11128,"msg":"request illegal","displayM'
    text = bs._explain(400, truncated, "WorkBuddy")
    assert "11128" in text
    # 不能只回一坨原始 JSON 片段
    assert "上游 HTTP 400" not in text


# ── 异常类型必须与 adapters 共享（否则网关捕获不到） ──────────────────────

def test_异常类型被adapters绑定():
    """🔴🔴 最关键的回归：本模块抛的异常必须能被网关的
    `except UpstreamError` 捕获到。

    早先本模块自己定义了同名 `UpstreamError`，于是异常穿出重试循环，
    表现为「不换号、不冷却、只报一次错」——而且**没有任何测试变红**。
    """
    from adapters import UpstreamError as shared

    assert bs._UPSTREAM_ERROR is shared, (
        "buddy_sender 的上游异常类必须与 adapters 的同一个对象；"
        "各自定义同名类会让网关的 except 捕获不到"
    )


def test_err构造的是共享类型():
    from adapters import UpstreamError as shared

    exc = bs._err(429, "test")
    assert isinstance(exc, shared)
    assert exc.status == 429
    assert exc.message == "test"


# ── 模型目录字段映射 ──────────────────────────────────────────────────────

def test_模型目录解析保留免费标记(monkeypatch):
    """`fetch_models` 要把 `credits` 和 `is_free` 都带出来，
    否则面板无法告诉用户「哪个是免费的」。"""
    payload = {
        "data": {
            "models": [
                {"id": "hy4flash-free", "name": "HY4 Flash Free",
                 "credits": "x0.00 credits", "maxInputTokens": 200000,
                 "maxOutputTokens": 24000, "supportsImages": False,
                 "supportsToolCall": True},
                {"id": "glm-5.3", "credits": "x0.69 credits",
                 "maxInputTokens": 1000000},
                {"id": ""},  # 无 id 的条目要被跳过
            ]
        }
    }

    class _Resp:
        status_code = 200

        def json(self):
            return payload

    class _Session:
        trust_env = True

        def get(self, *args, **kwargs):
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(bs.requests, "Session", lambda: _Session())

    rows = bs.fetch_models(type("A", (), {
        "channel": "buddy", "api_key": "T", "credential_meta": {}})())
    assert len(rows) == 2
    free = next(r for r in rows if r["id"] == "hy4flash-free")
    assert free["is_free"] is True
    assert free["credits"] == 0.0
    assert free["credits_raw"] == "x0.00 credits"
    paid = next(r for r in rows if r["id"] == "glm-5.3")
    assert paid["is_free"] is False
    assert paid["context_window"] == 1000000


def test_模型目录拉取失败返回空表(monkeypatch):
    class _Session:
        trust_env = True

        def get(self, *args, **kwargs):
            raise bs.requests.RequestException("boom")

        def close(self):
            pass

    monkeypatch.setattr(bs.requests, "Session", lambda: _Session())
    rows = bs.fetch_models(type("A", (), {
        "channel": "buddy", "api_key": "T", "credential_meta": {}})())
    assert rows == []


# ── 请求头 ────────────────────────────────────────────────────────────────

def test_请求头带齐必填项():
    account = type("A", (), {
        "channel": "buddy", "api_key": "TOKEN",
        "credential_meta": {"access_token": "TOKEN2", "domain": "www.codebuddy.cn"},
    })()
    headers = bs.build_headers(account, "hy4flash-free")
    assert headers["Authorization"] == "Bearer TOKEN2"
    assert headers["X-Domain"] == "www.codebuddy.cn"
    assert headers["X-Product-Code"] == "codebuddy"
    assert headers["X-IDE-Version"] == "5.5.2"
    # 🔴 2026-12-05 修正：UA 必须是**官方 CLI** 的拼法。
    #
    # 早先这里断言 `UA_CN`（`WorkBuddy/5.5.2 ...`），而实测该拼法会被上游
    # 判成"非官方客户端" ⇒ `11128 request illegal`。
    # 真实可用的是 `CLI/2.63.2 CodeBuddy/2.63.2`（xdpool 在同一上游验证过）。
    # 换句话说：**这条测试原先锁住的是错误行为**，改成锁正确行为。
    assert headers["User-Agent"] == bs.CLI_UA
    assert "CodeBuddy" in headers["User-Agent"]


def test_凭据里的domain优先于产品默认():
    """同一条凭据可能来自不同站点，`X-Domain` 要跟着凭据走。"""
    account = type("A", (), {
        "channel": "workbuddy", "api_key": "T",
        "credential_meta": {"access_token": "T", "domain": "custom.example.com"},
    })()
    assert bs.build_headers(account, "glm-5.3")["X-Domain"] == "custom.example.com"
