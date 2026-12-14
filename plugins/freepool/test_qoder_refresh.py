"""Qoder 凭据续期（2026-12-01 用户纠正）。

## 用户原话

> 凭据失效就有问题,因为 xdpool 的凭证失效都是可以刷新的

## 我错在哪

早先实测 `POST https://qoder.com/api/v1/deviceToken/refresh` 得到：

    {"errorCode":"CSRFInvalid","errorMessage":"Invalid or missing CSRF token"}

据此我断言「Qoder 服务端新增了 CSRF 门槛，自动续期不可用」，
并把 qoder 从 `REFRESH_SUPPORT` 里拿掉了。

**真实原因是打错了域名**：`qoder.com` 是 **auth 域**（登录用），
续期在 **openapi 域** `openapi.qoder.sh`。改对之后：

    POST https://openapi.qoder.sh/api/v1/deviceToken/refresh → HTTP 200
    {"device_token":"dt-…","refresh_token":"drt-…",
     "expires_at":"2027-01-01T10:30:36Z", "refresh_token_expires_at":"2027-11-27…"}

**教训：`CSRFInvalid` 这类"看起来像服务端加了门槛"的错误，
先怀疑自己打错了主机。** 不同子域往往对应不同的鉴权策略。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import credential_health as ch  # noqa: E402


# ── 能力表 ────────────────────────────────────────────────────────────────

def test_qoder恢复到可续期清单():
    """🔴 用户报障的直接修复点：qoder 必须能刷，不能躺进"不支持"。"""
    assert ch.REFRESH_SUPPORT.get("qoder") == "qoder"
    assert ch.REFRESH_SUPPORT.get("qodercn") == "qoder"


def test_qoder不再出现在不能续期清单():
    assert "qoder" not in ch.NO_REFRESH_REASON
    assert "qodercn" not in ch.NO_REFRESH_REASON


def test_真正没有续期端点的仍在清单里():
    """恢复 qoder 不能顺手把真的不支持的也放开。

    ⚠️ 2026-12-03：`trae` 从这条清单里移出了 —— 它**确实有**续期端点
    （`api.trae.com.cn` 的 `ExchangeToken`），原先"没有公开续期端点"
    的结论是错的，真机已验通。现在真正不支持的是 zcode（JWT 无 exp）。
    """
    for channel in ("zcode", "gemini", "raccoon"):
        assert channel not in ch.REFRESH_SUPPORT


def test_can_refresh():
    assert ch.can_refresh("qoder") is True
    assert ch.can_refresh("qodercn") is True
    # trae 能刷（2026-12-03 真机纠正），codearts 也能刷（STS + DPoP）。
    assert ch.can_refresh("trae") is True
    assert ch.can_refresh("codearts") is True
    assert ch.can_refresh("zcode") is False


# ── 域名 ──────────────────────────────────────────────────────────────────

def test_续期域名是openapi不是auth(monkeypatch):
    """🔴 核心回归：请求必须打到 openapi 域。

    早先打 `qoder.com`（auth 域）→ 服务端回 CSRFInvalid，
    我误判成"服务端关上了门"。
    """
    captured: list[str] = []

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"device_token": "dt-new", "refresh_token": "drt-new",
                    "expires_at": "2027-01-01T00:00:00Z"}

    class FakeSession:
        trust_env = True

        def post(self, url, **_kwargs):
            captured.append(url)
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(ch.requests, "Session", FakeSession)
    monkeypatch.setattr(ch, "_meta", lambda _a: {
        "refresh_token": "drt-old", "machine_id": "mid",
    })

    class Account:
        channel = "qoder"

    result = ch._refresh_qoder(Account())
    assert captured == ["https://openapi.qoder.sh/api/v1/deviceToken/refresh"]
    assert result["ok"] is True


def test_国内版域名(monkeypatch):
    captured: list[str] = []

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"device_token": "dt", "refresh_token": "rt"}

    class FakeSession:
        trust_env = True

        def post(self, url, **_kwargs):
            captured.append(url)
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(ch.requests, "Session", FakeSession)
    monkeypatch.setattr(ch, "_meta", lambda _a: {"refresh_token": "r", "machine_id": "m"})

    class Account:
        channel = "qodercn"

    ch._refresh_qoder(Account())
    assert captured == ["https://openapi.qoder.com.cn/api/v1/deviceToken/refresh"]


# ── 响应字段 ──────────────────────────────────────────────────────────────

def test_读device_token字段(monkeypatch):
    """Qoder 返回的是 `device_token`，不是 `access_token`。"""

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"device_token": "dt-NEW", "refresh_token": "drt-NEW",
                    "expires_at": "2027-01-01T10:30:36Z"}

    class FakeSession:
        trust_env = True

        def post(self, *_a, **_k):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(ch.requests, "Session", FakeSession)
    monkeypatch.setattr(ch, "_meta", lambda _a: {"refresh_token": "r", "machine_id": "m"})

    class Account:
        channel = "qoder"

    result = ch._refresh_qoder(Account())
    assert result["ok"] is True
    assert result["updates"]["access_token"] == "dt-NEW"
    assert result["updates"]["refresh_token"] == "drt-NEW"
    assert result["updates"]["expires_at"] == "2027-01-01T10:30:36Z"


def test_401时报过期不报不支持(monkeypatch):
    class FakeResponse:
        status_code = 401

        @staticmethod
        def json():
            return {}

    class FakeSession:
        trust_env = True

        def post(self, *_a, **_k):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(ch.requests, "Session", FakeSession)
    monkeypatch.setattr(ch, "_meta", lambda _a: {"refresh_token": "r", "machine_id": "m"})

    class Account:
        channel = "qoder"

    result = ch._refresh_qoder(Account())
    assert result["ok"] is False
    assert result["kind"] == "expired"
