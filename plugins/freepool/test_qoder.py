"""Qoder 登录适配器测试：PKCE / 授权 URL / 轮询解析。

Qoder 用自己的 nonce + PKCE：授权页带 challenge，轮询带 verifier。
这两处配错就永远拿不到 token，所以重点钉住。

2026-12-01 对照本机已安装的 `dsh-our-free-model`（`vendor/jet-hub/pack.js` 的
`qoder.ts` 段）逐条复核，修掉四处偏差，这里每条都有对应回归。
"""
from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import qoder  # noqa: E402


# ── PKCE ──────────────────────────────────────────────────────────────────

def test_challenge是verifier的sha256():
    verifier, challenge = qoder.create_pkce()
    # 与 xdpool 同口径：标准 base64 → 换 +/ 为 -_ → 去填充。
    expected = (
        base64.b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii").replace("+", "-").replace("/", "_").rstrip("=")
    )
    assert challenge == expected


def test_pkce每次都不一样():
    first = qoder.create_pkce()
    second = qoder.create_pkce()
    assert first[0] != second[0]


def test_challenge不用padding():
    _, challenge = qoder.create_pkce()
    assert "=" not in challenge
    # base64url 里不该出现 + 或 /
    assert "+" not in challenge and "/" not in challenge


def test_verifier长度在RFC允许区间():
    """🔴 回归：原来用 token_urlsafe(48) 固定 64 字符；xdpool 是 43..128 随机。

    ⚠️ 光断言"在区间内"抓不到回退——64 也在 43..128 里。所以必须同时断言
    **长度是变化的**：固定长度的实现会在这里报红。
    """
    lengths = set()
    for _ in range(40):
        verifier, _challenge = qoder.create_pkce()
        assert 43 <= len(verifier) <= 128, f"verifier 长度越界：{len(verifier)}"
        lengths.add(len(verifier))
    assert len(lengths) > 1, (
        f"verifier 长度应当随机变化（xdpool 是 43+floor(86*random)），"
        f"实际 40 次采样只有 {len(lengths)} 种长度：{lengths}"
    )


def test_verifier字符集是unreserved():
    """🔴 回归：token_urlsafe 的字符集缺 `.` 和 `~`，与 xdpool 不同源。"""
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    for _ in range(20):
        verifier, _challenge = qoder.create_pkce()
        assert set(verifier) <= allowed, f"出现非法字符：{set(verifier) - allowed}"


# ── 授权 / 轮询 URL ───────────────────────────────────────────────────────

def test_授权URL参数齐全():
    product = qoder.PRODUCTS["qoder"]
    url = qoder.build_auth_url(product, "CH", "N1", "M1")
    parsed = urlparse(url)
    assert parsed.netloc == "qoder.com"
    assert parsed.path == qoder.DEVICE_SELECT_PATH
    params = parse_qs(parsed.query)
    assert params["challenge"] == ["CH"]
    assert params["challenge_method"] == ["S256"]
    assert params["nonce"] == ["N1"]
    assert params["machine_id"] == ["M1"]
    assert params["client_id"] == [product["client_id"]]


def test_国内版用不同域名():
    url = qoder.build_auth_url(qoder.PRODUCTS["qodercn"], "CH", "N", "M")
    assert "qoder.cn" in url


def test_国内版轮询域名是qoder_com_cn():
    """🔴 回归：原来写 `openapi.qoder.cn`（不存在），轮询必然失败到超时。

    正确值是 xdpool 的 `QODER_CN.openApiBase = https://openapi.qoder.com.cn`。
    """
    url = qoder.build_poll_url(qoder.PRODUCTS["qodercn"], "N1", "V1")
    assert url.startswith("https://openapi.qoder.com.cn/"), f"国内版轮询域名错了：{url}"
    assert "openapi.qoder.cn/" not in url


def test_国内版client_id与国际版不同():
    """🔴🔴 回归（2026-12-01）：这是用户截图里那句「参数无效」的直接成因。

    xdpool 源码原话：国际版两个 client_id 在 CN asar 里**命中 0 次**，
    「用错的症状是授权页 302 正常、点击授权后报参数无效」。
    我们原来复用了国际版的 id，所以国内版授权页能打开、点授权就失败。
    """
    cn = qoder.PRODUCTS["qodercn"]["client_id"]
    intl = qoder.PRODUCTS["qoder"]["client_id"]
    assert cn != intl, "国内版必须用 CN 专属 client_id，不能复用国际版"
    assert cn == "732aef47-9cf2-46a2-95fe-4cebb5d0d1fa", f"CN client_id 不符：{cn}"
    # 国际版那个 id 也不该被 CN 用上
    assert cn != "e883ade2-e6e3-4d6d-adf7-f92ceff5fdcb"


def test_国际版client_id保持不变():
    assert qoder.PRODUCTS["qoder"]["client_id"] == "e883ade2-e6e3-4d6d-adf7-f92ceff5fdcb"


# ── 模型目录（2026-12-01：登录后界面显示"0 个模型"） ─────────────────────

def test_有内置模型目录():
    """🔴 回归：登录成功但号池 models 为空，界面显示"0 个模型"，用户以为账号废了。

    Qoder 没有公开的模型列表端点，目录来自官方 catalog（xdpool 同样是内置
    `QODER_FALLBACK_MODELS`）。所以登录成功就该把这份静态表写进号池。
    """
    ids = qoder.model_ids()
    assert len(ids) >= 10, f"模型目录太短：{len(ids)}"
    assert "auto" in ids
    # 抽查几个 xdpool 里逐条对照过的模型
    for expected in ("qmodel_38max", "kmodel_latest", "gmodel", "dmodel", "mmodel"):
        assert expected in ids, f"缺模型 {expected}"


def test_模型定义字段完整():
    for item in qoder.QODER_MODELS:
        assert item["id"] and item["name"], item
        assert item["context_window"] >= 200_000, item
        assert isinstance(item["supports_image"], bool)
        assert isinstance(item["supports_thinking"], bool)


def test_模型id不重复():
    ids = qoder.model_ids()
    assert len(ids) == len(set(ids)), "模型目录里有重复 id"


def test_取模型显示名():
    assert qoder.model_display("gmodel") == "GLM-5.3"
    assert qoder.model_display("dmodel") == "DeepSeek-V4-Pro"
    # 未知 id 原样返回，不要变成空串（否则界面上一片空白）
    assert qoder.model_display("nonexistent") == "nonexistent"


def test_轮询URL带verifier():
    product = qoder.PRODUCTS["qoder"]
    url = qoder.build_poll_url(product, "N1", "V1")
    parsed = urlparse(url)
    assert parsed.netloc == "openapi.qoder.sh"
    assert parsed.path == qoder.POLL_PATH
    params = parse_qs(parsed.query)
    assert params["nonce"] == ["N1"]
    assert params["verifier"] == ["V1"]


# ── 响应解析 ──────────────────────────────────────────────────────────────

def test_解析嵌套data里的token():
    got = qoder.parse_token({"data": {"accessToken": "AT", "refreshToken": "RT"}})
    assert got["access_token"] == "AT"
    assert got["refresh_token"] == "RT"


def test_解析顶层token():
    got = qoder.parse_token({"accessToken": "AT2"})
    assert got["access_token"] == "AT2"


def test_认xdpool的三组键名():
    """🔴 回归：xdpool 按序读 token / device_token / access_token（顶层）。

    我们原来只认 accessToken / access_token——上游返回 `token` 时会解析成空、
    白等到超时，用户看到的是"登录没反应"。
    """
    assert qoder.parse_token({"token": "T1"})["access_token"] == "T1"
    assert qoder.parse_token({"device_token": "T2"})["access_token"] == "T2"
    assert qoder.parse_token({"access_token": "T3"})["access_token"] == "T3"
    # 优先级：token 在前（与 xdpool 的键序一致）
    got = qoder.parse_token({"token": "A", "access_token": "B"})
    assert got["access_token"] == "A"


def test_没有token时返回None():
    """轮询期间"还没确认"是正常状态，不该当错误。"""
    assert qoder.parse_token({}) is None
    assert qoder.parse_token({"data": {}}) is None
    assert qoder.parse_token(None) is None
    assert qoder.parse_token("x") is None


def test_空字符串token也算没有():
    assert qoder.parse_token({"accessToken": ""}) is None


def test_用户名与过期时间被带出():
    got = qoder.parse_token({"token": "T", "name": "张三", "expire_time": 123})
    assert got["user_name"] == "张三"
    assert got["expires_at"] == 123


# ── 状态机 ────────────────────────────────────────────────────────────────

def test_不支持渠道直接失败():
    result = qoder.start_login("nope")
    assert result["status"] == "failed"


def test_启动返回可用URL():
    result = qoder.start_login("qoder")
    try:
        assert result["status"] == "pending"
        assert "qoder.com/device/selectAccounts" in result["url"]
        assert "challenge=" in result["url"]
        # 清理：后台线程还在轮询，清掉会话即可
    finally:
        qoder.drop_session(result["session"])


def test_未知会话返回unknown():
    assert qoder.login_status("nope")["status"] == "unknown"


def test_会话状态可读写():
    qoder._SESSIONS["s1"] = {"status": "pending", "error": "", "credential": None, "url": "u"}
    qoder._set("s1", "done", credential={"access_token": "T"})
    assert qoder.login_status("s1")["status"] == "done"
    qoder.drop_session("s1")
    assert qoder.login_status("s1")["status"] == "unknown"

