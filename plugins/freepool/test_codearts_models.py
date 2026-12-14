"""CodeArts 凭据导入 + 华为云签名（2026-12-01 用户要求）。

## 背景

用户问「CodeArts 该怎么办」。查下来：

| 文件 | 实测 | 内容 |
|---|---|---|
| `.xdpool/accounts.json` | 4 条 | 旧产物，只有 workbuddy/buddy |
| `channel-pack/state.json` | 13 条 | 元信息，含 codearts 2 个，但**无凭据** |
| `.credentials.yaml` | 16 refs | **真正的凭据** |

CodeArts 的凭据是华为云 **AK/SK + security_token**，不是 bearer。

## 🔴 签名踩的坑

第一版把 `Content-Type` / `Agent-Type` / `X-Language` 也塞进了签名计算，
snap 接口回 `APIG.0301 verify ak sk signature fail`。

对照 dsh 的 `fetchSignedGet` 才明白：那三个是 `extraUnsignedHeaders`，
**在签名之后**才加上，不参与 canonicalRequest。
去掉之后 `builtin` 接口 HTTP 200 拿到 9 个模型。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codearts_models as cm  # noqa: E402


# ── 签名 ──────────────────────────────────────────────────────────────────

def test_签名只含四个固定头():
    """🔴 核心回归：extra 头不能进 SignedHeaders。"""
    headers = cm.sign_headers(
        "AK", "SK", "TOKEN", "GET",
        "https://example.com/api/v1/x",
        b"",
        {"Agent-Type": "PromptCenter", "X-Language": "zh-cn"},
    )
    auth = headers["Authorization"]
    signed_part = auth.split("SignedHeaders=")[1].split(",")[0]
    names = signed_part.split(";")
    assert names == sorted(names), "SignedHeaders 必须有序"
    assert "host" in names
    assert "x-sdk-date" in names
    assert "x-sdk-content-sha256" in names
    assert "x-security-token" in names
    # 这三个**不该**出现在签名里。
    assert "agent-type" not in [n.lower() for n in names]
    assert "x-language" not in [n.lower() for n in names]


def test_extra头仍然会发给服务端():
    """不参与签名 ≠ 不发送。"""
    headers = cm.sign_headers(
        "AK", "SK", "T", "GET", "https://e.com/x", b"",
        {"Agent-Type": "PromptCenter"},
    )
    assert headers.get("Agent-Type") == "PromptCenter"


def test_授权头格式():
    headers = cm.sign_headers("AKID", "SK", "TOK", "GET", "https://e.com/x")
    auth = headers["Authorization"]
    assert auth.startswith("SDK-HMAC-SHA256 ")
    assert "Access=AKID" in auth
    assert "Signature=" in auth


def test_path末尾补斜杠():
    """华为云要求 URI 以 `/` 结尾，影响签名结果。"""
    with_slash = cm.sign_headers("AK", "SK", "T", "GET", "https://e.com/api/x/")
    without = cm.sign_headers("AK", "SK", "T", "GET", "https://e.com/api/x")
    # 两者签名应当一致（都按补斜杠后的路径算）。
    assert with_slash["Authorization"] == without["Authorization"]


def test_非GET带content_type():
    headers = cm.sign_headers("AK", "SK", "T", "POST", "https://e.com/x", b"{}")
    assert headers.get("content-type") == "application/json"


def test_规范请求结构():
    canonical = cm.build_canonical_request(
        "GET", "/api/x/", "", {"host": "e.com", "x-sdk-date": "D"}, "HASH",
    )
    parts = canonical.split("\n")
    assert parts[0] == "GET"
    assert parts[1] == "/api/x/"
    assert parts[-1] == "HASH"
    # 倒数第二行是 signedHeaders，有序、分号连接
    assert parts[-2] == "host;x-sdk-date"


# ── 模型解析 ──────────────────────────────────────────────────────────────

def test_解析模型条目():
    seen: set[str] = set()
    parsed = cm._parse_model({"model_id": "glm-5.3", "model_name": "GLM-5.3"}, seen)
    assert parsed == {"id": "glm-5.3", "name": "GLM-5.3"}


def test_去掉版本号后缀():
    """`glm-5.3-1234` → `glm-5.3`（4 位数字后缀是版本号）。"""
    assert cm._normalize_model_id("glm-5.3-1234") == "glm-5.3"
    assert cm._normalize_model_id("glm-5.3") == "glm-5.3"
    # 5 位以上数字不当后缀
    assert cm._normalize_model_id("glm-5.3-12345") == "glm-5.3-12345"


def test_剔除视觉模型():
    """带 `-VL-` 或结尾 `-VL` 的在这个通道不可用。"""
    assert cm._parse_model({"model_id": "xx-VL-v1"}, set()) is None
    assert cm._parse_model({"model_id": "xx-VL"}, set()) is None


def test_重复模型只留一条():
    seen: set[str] = set()
    assert cm._parse_model({"model_id": "a"}, seen) is not None
    assert cm._parse_model({"model_id": "a"}, seen) is None


def test_没有AK时返回空不炸():
    class Account:
        credential_meta = {}

    assert cm.fetch_models(Account()) == []


def test_描述不泄露凭据():
    class Account:
        credential_meta = {"access_key_id": "SECRET-AK", "secret_access_key": "SECRET-SK"}

    text = cm.describe(Account())
    assert "SECRET" not in text
