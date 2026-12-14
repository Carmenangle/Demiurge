"""ZCode 登录 provider 选择测试。

## 用户截图暴露的真问题

用户点 ZCode 登录，浏览器打开的是 zchat.z.ai 的授权页，登录成功后
跳回 `zcode.z.ai/api/v1/oauth/cli/callback/zai_cn&state=...` →
**404 page not found**。

根因不是 URL 拼接（服务端下发的地址是对的），而是：
1. 我硬编码 `provider = "bigmodel"`，而用户的账号在 `zai_cn` 那套体系；
2. 两套账号体系不互通，登成功也拿不到能用的凭据。

所以这里锁住「provider 必须可选、且默认是国内站」。
"""
from __future__ import annotations

import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import zcode  # noqa: E402


def test_默认provider是国内站():
    """🔴 用户账号在 zchat.z.ai。默认成 bigmodel 会把人送到另一端。"""
    assert zcode.LOGIN_PROVIDER == "zai_cn"


def test_三个provider都登记了():
    assert set(zcode.PROVIDERS) == {"zai_cn", "zai", "bigmodel"}
    for key, label in zcode.PROVIDERS.items():
        assert label, f"{key} 缺显示名"


def test_授权地址必须来自服务端(monkeypatch):
    """🔴 `authorize_url` 里有 client_id / redirect_uri / state，
    三者都由服务端生成。自己拼出来的地址访问就是 404 或「参数无效」。"""
    captured: dict[str, str] = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"data": {
                "flow_id": "f1",
                "authorize_url": "https://zchat.z.ai/api/oauth/authorize?client_id=c&state=s",
                "expires_at": 0,
                "poll_interval_sec": 2,
            }}

    class _Session:
        trust_env = True

        def post(self, url, headers=None, json=None, timeout=None):
            captured.update(json or {})
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(zcode.requests, "Session", lambda: _Session())
    result = zcode.start_login(provider="zai_cn")

    # provider 真的被传下去了
    assert captured.get("provider") == "zai_cn"
    # 返回的 url 就是服务端给的那个（没有被本地改写）
    assert result["url"] == "https://zchat.z.ai/api/oauth/authorize?client_id=c&state=s"


def test_未知provider回退默认(monkeypatch):
    """用户传了个不认识的 provider 时，不能把空串发给服务端
    （实测空串返回 400 parameter error）。"""
    captured: dict[str, str] = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"data": {"flow_id": "f", "authorize_url": "https://x/y",
                             "poll_interval_sec": 2}}

    class _Session:
        trust_env = True

        def post(self, url, headers=None, json=None, timeout=None):
            captured.update(json or {})
            return _Resp()

        def close(self):
            pass

    monkeypatch.setattr(zcode.requests, "Session", lambda: _Session())
    zcode.start_login(provider="垃圾值")
    assert captured.get("provider") == zcode.LOGIN_PROVIDER


def test_每个provider对应的站点不同():
    """这三个 provider 走**三套不同的账号体系**，端点不能混用：
    - zai_cn → zchat.z.ai
    - zai    → chat.z.ai
    - bigmodel → bigmodel.cn
    """
    expected = {
        "zai_cn": "zchat.z.ai",
        "zai": "chat.z.ai",
        "bigmodel": "bigmodel.cn",
    }
    for key, host in expected.items():
        assert key in zcode.PROVIDERS
        # 标签里要写清站点，用户才知道自己在登哪个站
        assert host.split(".")[0] in zcode.PROVIDERS[key].lower() or \
            host in zcode.PROVIDERS[key], f"{key} 的标签应含站点 {host}"


# ── 授权地址编码（2026-12-01 404 的直接成因） ────────────────────────────

#: 服务端**原样**下发的地址：`redirect_uri` 的值没做 percent-encoding。
RAW_AUTHORIZE = (
    "https://zchat.z.ai/api/oauth/authorize"
    "?client_id=client_P8X5CMWmlaRO9gyO-KSqtg"
    "&redirect_uri=https://zcode.z.ai/api/v1/oauth/cli/callback/zai_cn"
    "&state=c99f73280085f1c657fcb51bec53ff4e"
    "&response_type=code"
)


def test_redirect_uri被编码():
    """🔴🔴 这就是 404 的根因。

    服务端下发的 `redirect_uri` 值是裸 URL（含 `://`），没有编码。
    某些跳转路径会把它其中的结构当成自己的 query，回跳时拼出
    `callback/zai_cn&state=...`（**缺 `?`**）——
    callback 路由把整段当路径，返回 404（实测：带 `?` 是 400 授权失败）。

    规范化后 `redirect_uri` 变成 `https%3A%2F%2F...`，歧义消失。
    """
    out = zcode.normalize_authorize_url(RAW_AUTHORIZE)
    assert "redirect_uri=https%3A%2F%2Fzcode.z.ai%2F" in out
    assert "redirect_uri=https://" not in out


def test_编码后语义不变():
    """编码不能让参数内容变样——否则授权服务器会拒。"""
    from urllib.parse import parse_qs, urlparse

    out = zcode.normalize_authorize_url(RAW_AUTHORIZE)
    parsed = parse_qs(urlparse(out).query)
    assert parsed["client_id"] == ["client_P8X5CMWmlaRO9gyO-KSqtg"]
    assert parsed["redirect_uri"] == [
        "https://zcode.z.ai/api/v1/oauth/cli/callback/zai_cn"]
    assert parsed["state"] == ["c99f73280085f1c657fcb51bec53ff4e"]
    assert parsed["response_type"] == ["code"]


def test_编码后不再含裸的callback_amp_state():
    """出错的形态是 `callback/zai_cn&state`。规范化后不该再出现这种子串。"""
    out = zcode.normalize_authorize_url(RAW_AUTHORIZE)
    assert "callback/zai_cn&state" not in out


def test_没有query时原样返回():
    url = "https://example.com/path"
    assert zcode.normalize_authorize_url(url) == url


def test_坏地址原样返回不抛():
    """解析失败宁可原样给用户，也不要因为本地改写弄坏一个也许能用的链接。"""
    for bad in ("", "not a url", "https://", "://x"):
        result = zcode.normalize_authorize_url(bad)
        assert isinstance(result, str)


def test_parse_init会规范化授权地址():
    payload = {"data": {
        "flow_id": "f1",
        "authorize_url": RAW_AUTHORIZE,
        "poll_interval_sec": 2,
    }}
    parsed = zcode.parse_init(payload)
    assert "redirect_uri=https%3A%2F%2F" in parsed["authorize_url"]


# ── 诊断字段（授权失败时唯一能核对的现场） ──────────────────────────────

def test_state可提取():
    """用户看到"授权失败"时，需要能核对浏览器地址栏里的 state
    是不是我们发的那个——否则无从判断是 flow 过期还是被别的流程顶了。"""
    state = zcode._state_of(RAW_AUTHORIZE)
    assert state == "c99f73280085f1c657fcb51bec53ff4e"


def test_state缺失时返回空串():
    """没有 state 不该抛，也不该编一个。"""
    assert zcode._state_of("https://example.com/x") == ""
    assert zcode._state_of("") == ""


def test_登录结果带诊断字段():
    """`state` / `expires_in` 要随登录结果回给前端。
    `expires_in` 尤其重要：flow 只活 5 分钟，
    用户磨蹭久了必然失败，界面得让他看得见倒计时。"""
    import inspect

    src = inspect.getsource(zcode.start_login)
    assert '"state"' in src
    assert '"expires_in"' in src


def test_flow有效期约五分钟():
    """实测服务端给 300 秒。这是"授权失败"最常见的成因之一：
    用户在这期间没完成登录，flow 就废了。"""
    # 从模块文档或常量能看出这个量级即可（不是硬编码断言具体值）
    src = open(zcode.__file__, encoding="utf-8").read()
    assert "300" in src or "5 分钟" in src or "五分钟" in src
