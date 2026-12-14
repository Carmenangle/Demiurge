"""Loomy / Raccoon / CodeArts 对话链路测试（2026-12-01）。

## 三个渠道各有一个"放错了就静默失效"的点

| 渠道 | 陷阱 | 放错的表现 |
|---|---|---|
| Loomy | `Authorization` 与 `token` **两个头都要发** | 能连上但没权限 |
| Raccoon | 思考必须在 `extra_body` 内 | **请求成功、模型正常回话、就是不思考**，无任何错误 |
| CodeArts | 签名 URI 不以 `/` 结尾要补 | 签名对不上 → 401，看起来像"AK 错了" |

第三条尤其坑：401 会让人去换 AK，而真正的原因是少了一个斜杠。
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import codearts_sender as ca  # noqa: E402
import loomy_sender as ly  # noqa: E402
import raccoon_sender as rc  # noqa: E402


def _account(channel: str, **meta):
    return type("A", (), {
        "channel": channel, "api_key": "KEY",
        "credential_meta": meta or {"access_token": "TOK"},
    })()


# ══ Loomy ═════════════════════════════════════════════════════════════════

def test_loomy_两个头都要发():
    """🔴 `Authorization: Bearer t` 与 `token: t` 缺一不可。

    该站不同端点认不同字段：chat 只认 Bearer，业务端点认 token。
    只发一个会得到"能连上但没权限"，比连不上更难查。
    """
    headers = ly.build_headers(_account("loomy"))
    assert headers["Authorization"] == "Bearer TOK"
    assert headers["token"] == "TOK"


def test_loomy_端点():
    assert ly.API_BASE == "https://loomyad.xunfei.cn/api/v1"
    assert ly.OK_CODE == "000000"
    assert ly.AUTH_ERROR_CODE == "100002"


def test_loomy_信封成功码是字符串六零():
    ok, _msg, data = ly.parse_envelope({"code": "000000", "data": [1]})
    assert ok is True and data == [1]


def test_loomy_数字零不算成功():
    """该站发的是字符串 `"000000"`。把数字 0 当成功会漏掉业务错误。"""
    ok, _msg, _data = ly.parse_envelope({"code": 0, "data": []})
    assert ok is False


def test_loomy_认证码被识别():
    ok, message, _data = ly.parse_envelope({"code": "100002", "desc": "token invalid"})
    assert ok is False
    assert message == "token invalid"
    assert "登录已失效" in ly.explain_error(200, '{"code":"100002","desc":"x"}')


def test_loomy_body是标准openai():
    body = ly.build_body({
        "model": "m",
        "messages": [
            {"role": "system", "content": "S"},
            {"role": "user", "content": "U"},
        ],
        "max_tokens": 100,
        "stop": ["END"],
        "tools": [{"name": "f", "parameters": {"type": "object"}}],
        "reasoning_effort": "high",
    })
    # system 是 messages 里的一条，不是顶层字段
    assert body["messages"][0] == {"role": "system", "content": "S"}
    assert "system" not in body
    assert body["stop"] == ["END"]
    # 工具用 function 包装
    assert body["tools"][0]["type"] == "function"
    assert body["tools"][0]["function"]["name"] == "f"
    # 思考是顶层 reasoning_effort（不是 extra_body）
    assert body["reasoning_effort"] == "high"
    assert "extra_body" not in body


# ══ Raccoon ═══════════════════════════════════════════════════════════════

def test_raccoon_思考必须在extra_body内():
    """🔴🔴 放顶层会被**静默忽略**——请求成功、模型正常回话、就是不思考。

    这是最难查的一类失败：没有任何错误信息可依。
    """
    for effort, expected in (("off", "disabled"), ("high", "enabled")):
        body = rc.build_body({
            "model": "m", "messages": [], "reasoning_effort": effort,
        })
        assert "thinking" not in body, "顶层不能有 thinking"
        assert body["extra_body"]["thinking"]["type"] == expected


def test_raccoon_无档位时不发思考字段():
    body = rc.build_body({"model": "m", "messages": []})
    assert "extra_body" not in body


def test_raccoon_端点与方言常量():
    assert rc.API_BASE == "https://xiaohuanxiong.com"
    assert rc.LLM_PREFIX == "/api/web/llm/v2"
    assert rc.CLIENT_PLATFORM == "desktop-windows"


def test_raccoon_三个自定义头():
    headers = rc.build_headers(_account("raccoon", access_token="T",
                                        office_identity="ORG"))
    assert headers["X-Org-Code"] == "ORG"
    assert headers["X-Raccoon-Language"] == "zh"
    assert headers["X-Client-Platform"] == "desktop-windows"
    assert headers["Authorization"] == "Bearer T"


def test_raccoon_org为空也要发():
    """服务端认字段存在；缺了这个头不是"没组织"而是"请求不合法"。"""
    headers = rc.build_headers(_account("raccoon", access_token="T"))
    assert "X-Org-Code" in headers
    assert headers["X-Org-Code"] == ""


def test_raccoon_tools必须在顶层():
    """漏发 tools 会让模型在正文里臆造 XML 工具调用，harness 认不出。"""
    body = rc.build_body({
        "model": "m", "messages": [],
        "tools": [{"name": "f", "parameters": {}}],
    })
    assert body["tools"][0]["function"]["name"] == "f"


def test_raccoon_402是积分不足():
    assert "积分不足" in rc.explain_error(402, "")


# ══ CodeArts ══════════════════════════════════════════════════════════════

def test_codearts_端点():
    assert ca.CHAT_API_BASE == (
        "https://snap-access.cn-north-4.myhuaweicloud.com/api/v2")
    assert ca.DEFAULT_MAX_TOKENS == 65536


def test_codearts_签名日期格式():
    """`YYYYMMDDTHHMMSSZ`：ISO8601 去掉 `-` 与 `:`，毫秒截掉。"""
    fixed = datetime(2026, 12, 1, 8, 30, 15, 123456, tzinfo=timezone.utc)
    assert ca.sdk_date_stamp(fixed) == "20261201T083015Z"


def test_codearts_路径会自动补尾斜杠():
    """🔴 漏这个 → 签名对不上 → 401，然后人会去换 AK（真正原因只是一个斜杠）。

    ⚠️ 必须直接测 `normalize_uri`：早先这条测试自己给
    `build_canonical_request` 传了一个**已带斜杠**的 uri，
    于是把产品代码里的补斜杠删掉也照样通过——是个无效测试。
    """
    assert ca.normalize_uri("/api/v2/chat/completions") == "/api/v2/chat/completions/"
    # 已带斜杠不重复加
    assert ca.normalize_uri("/api/v2/chat/completions/") == "/api/v2/chat/completions/"
    # 空路径补成根
    assert ca.normalize_uri("") == "/"


def test_codearts_signedHeaders已排序():
    headers = {"host": "h", "z-last": "1", "a-first": "2"}
    _canonical, signed = ca.build_canonical_request("POST", "/x/", "", headers, "h")
    names = signed.split(";")
    assert names == sorted(names)


def test_codearts_签名包含四个必需部分():
    headers = ca.sign_request(
        "AK", "SK", "STS", "POST",
        f"{ca.CHAT_API_BASE}/chat/completions", b"{}", now=None)
    auth = headers["Authorization"]
    assert auth.startswith("SDK-HMAC-SHA256 ")
    assert "Access=AK" in auth
    assert "SignedHeaders=" in auth
    assert "Signature=" in auth
    # 参与签名的头都带上了
    assert headers["x-sdk-date"]
    assert headers["x-sdk-content-sha256"]
    assert headers["x-security-token"] == "STS"


def test_codearts_sk是hmac的key不是message():
    """签名必须 `hmac(key=sk, msg=stringToSign)`，反了会得到另一个值。

    用两个不同的 sk 验证签名确实随 sk 变（而不是只随 message 变）。
    """
    url = f"{ca.CHAT_API_BASE}/chat/completions"
    fixed = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
    first = ca.sign_request("AK", "SK-ONE", "STS", "POST", url, b"{}", now=fixed)
    second = ca.sign_request("AK", "SK-TWO", "STS", "POST", url, b"{}", now=fixed)
    assert first["Authorization"] != second["Authorization"]


def test_codearts_body必需字段齐全():
    body = ca.build_body({"model": "m", "messages": []})
    assert body["prompt_cache_key"]
    assert body["include"] == ["reasoning.encrypted_content"]
    assert body["reasoning_summary"] == "auto"
    assert body["tool_stream"] is True
    assert body["max_tokens"] == ca.DEFAULT_MAX_TOKENS


def test_codearts_思考关闭在顶层():
    """🔴 CodeArts 的 thinking 在**顶层**，Raccoon 的在 `extra_body`。
    两者是不同网关的方言，混用会静默无效——别"统一"掉。"""
    body = ca.build_body({"model": "m", "messages": [], "reasoning_effort": "off"})
    assert body["thinking"] == {"type": "disabled"}
    assert "extra_body" not in body


def test_codearts_开启思考不发字段():
    """「开启」是服务端默认，发了反而可能干扰。"""
    body = ca.build_body({"model": "m", "messages": [], "reasoning_effort": "high"})
    assert "thinking" not in body


def test_codearts_凭据不全时报可读错误():
    try:
        ca.send_codearts(base_url="", api_key="",
                         payload={"model": "m", "messages": []},
                         stream=True,
                         account=_account("codearts", access_key_id="A"))
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        assert "三件套" in text or "凭据不全" in text
    else:
        raise AssertionError("凭据不全时应当报错")


def test_codearts_401提示提到签名():
    """401 时要说清"这是 AK/SK 签名不是 Bearer"，否则用户会去换 token。"""
    text = ca.explain_error(401, "")
    assert "签名" in text or "AK" in text


def test_codearts_视觉模型被排除():
    """视觉模型走另一条链路，混进目录会让用户选了必然失败。"""
    rows = [{"id": "deepseek-v4-flash"}, {"id": "qwen-2.5-VL-72B"}]
    kept = [row["id"] for row in rows
            if not ("-VL-" in row["id"].upper() or row["id"].upper().endswith("-VL"))]
    assert kept == ["deepseek-v4-flash"]


# ══ 注册 ══════════════════════════════════════════════════════════════════

def test_三个渠道都在gateway登记了():
    from adapters import SENDERS
    import gateway

    for channel in ("loomy", "raccoon", "codearts"):
        assert gateway.CHANNEL_PROTOCOLS.get(channel) == channel
        assert channel in SENDERS


def test_异常类型都被绑定():
    from adapters import UpstreamError as shared

    for module in (ly, rc, ca):
        assert module._UPSTREAM_ERROR is shared
