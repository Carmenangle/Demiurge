"""TRAE 凭据续期回归测试（2026-12-03）。

## 锁住什么

用户原话：「所有的登录渠道的刷新凭证也没有做好」。

我先前把 TRAE 判成"没有公开续期端点"，那**是错的**：
续期在 OAuth 域 `api.trae.com.cn` 的 `ExchangeToken`，
而不是对话域 `trae-api-cn.mchost.guru`。真机实测 HTTP 200 换来新令牌。

本文件锁住四件事：

1. **端点与请求体**：`ClientID` / `RefreshToken` / `ClientSecret:"-"` / `UserID:""`；
2. **字段口径**：`TokenExpireAt` 是毫秒；`RefreshToken` 没回传时沿用旧的；
3. **验证头**：GetUserInfo 用 `X-Cloudide-Token`，**不是** `Authorization`
   （带错会回 401，看起来像"令牌无效"，实际只是协议用错字段）；
4. **失败分类**：401 表示续期令牌被拒，403 保留访问受拒，空 Token 是失败。

不发真实网络：HTTP 用替身。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool  # noqa: E402
import trae_sender  # noqa: E402


def _account(**meta):
    base = {
        "id": "trae-x", "channel": "trae", "name": "号A",
        "base_url": "", "api_key": "TOK", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK", "uid": "U1", **meta},
    }
    return pool.from_dict([base])[0]


class _Resp:
    def __init__(self, status: int, body):
        self.status_code = status
        self._body = body
        self.text = str(body) if not isinstance(body, str) else body

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class _Session:
    """拦掉 requests.Session，按预设返回，并记录请求。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.trust_env = True

    def post(self, url, headers=None, json=None, data=None, timeout=None):
        self.calls.append({"url": url, "headers": headers or {},
                           "json": json, "data": data})
        return self.responses.pop(0)

    def close(self):
        pass


class _Raise:
    """模拟网络异常。"""

    def post(self, *args, **kwargs):
        import requests

        raise requests.ConnectionError("boom")

    def close(self):
        pass


def _patch_session(monkeypatch, responses):
    session = _Session(responses)
    monkeypatch.setattr(trae_sender.requests, "Session", lambda: session)
    return session


# ── 端点与请求体 ──────────────────────────────────────────────────────────

def test_续期打到OAuth域不是对话域(monkeypatch):
    """🔴 这是原来的判断错误所在：对话域上没有 refresh 端点。"""
    session = _patch_session(monkeypatch, [_Resp(200, {"Result": {"Token": "NEW"}})])
    trae_sender.refresh_trae(_account(refresh_token="RT"))

    url = session.calls[0]["url"]
    assert url.startswith(trae_sender.OAUTH_HOST)
    assert "api.trae.com.cn" in url
    assert "mchost.guru" not in url
    assert trae_sender.EXCHANGE_PATH in url


def test_请求体四个字段(monkeypatch):
    session = _patch_session(monkeypatch, [_Resp(200, {"Result": {"Token": "NEW"}})])
    trae_sender.refresh_trae(_account(refresh_token="RT"))

    body = session.calls[0]["json"]
    assert body["ClientID"] == trae_sender.CLIENT_ID
    assert body["RefreshToken"] == "RT"
    # 上游要求这两个字段存在（ClientSecret 字面量是 "-"）。
    assert body["ClientSecret"] == "-"
    assert body["UserID"] == ""


def test_没有refresh_token就说要重登():
    outcome = trae_sender.refresh_trae(_account())
    assert outcome["ok"] is False
    assert outcome["kind"] == "no-refresh-token"
    assert "重新登录" in outcome["message"]


# ── 成功解析 ──────────────────────────────────────────────────────────────

def test_成功时给出新token与毫秒过期时间(monkeypatch):
    _patch_session(monkeypatch, [_Resp(200, {"Result": {
        "Token": "NEW", "RefreshToken": "RT2",
        "TokenExpireAt": 1797128087726,
    }})])
    outcome = trae_sender.refresh_trae(_account(refresh_token="RT"))

    assert outcome["ok"] is True
    assert outcome["kind"] == "refreshed"
    updates = outcome["updates"]
    assert updates["access_token"] == "NEW"
    assert updates["refresh_token"] == "RT2"
    # 毫秒原样保留（不是秒）。
    assert updates["expires_at"] == "1797128087726"


def test_秒级时间戳会被归一成毫秒(monkeypatch):
    _patch_session(monkeypatch, [_Resp(200, {"Result": {
        "Token": "NEW", "TokenExpireAt": 1797128087,
    }})])
    updates = trae_sender.refresh_trae(_account(refresh_token="RT"))["updates"]
    assert updates["expires_at"] == "1797128087000"


def test_refresh_token没回传时沿用旧的(monkeypatch):
    """🔴 覆盖成空串 = 把账号的续期能力删掉。"""
    _patch_session(monkeypatch, [_Resp(200, {"Result": {"Token": "NEW"}})])
    updates = trae_sender.refresh_trae(_account(refresh_token="OLD"))["updates"]
    assert updates["refresh_token"] == "OLD"


def test_响应也认小写result(monkeypatch):
    _patch_session(monkeypatch, [_Resp(200, {"result": {"token": "NEW"}})])
    outcome = trae_sender.refresh_trae(_account(refresh_token="RT"))
    assert outcome["updates"]["access_token"] == "NEW"


# ── 失败分类 ──────────────────────────────────────────────────────────────

def test_401是终态要重登(monkeypatch):
    _patch_session(monkeypatch, [_Resp(401, {"x": 1})])
    outcome = trae_sender.refresh_trae(_account(refresh_token="RT"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "expired"
    assert "重新登录" in outcome["message"]


def test_403不判定续期令牌已经失效(monkeypatch):
    _patch_session(monkeypatch, [_Resp(403, {"x": 1})])
    assert trae_sender.refresh_trae(_account(refresh_token="RT"))["kind"] == "failed"


def test_500是失败但可重试(monkeypatch):
    _patch_session(monkeypatch, [_Resp(500, "server error")])
    outcome = trae_sender.refresh_trae(_account(refresh_token="RT"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"
    assert "登录" not in outcome["message"]


def test_200但没有Token是失败不能谎报(monkeypatch):
    """🔴 有 HTTP 200 不等于续期成功。"""
    _patch_session(monkeypatch, [_Resp(200, {"Result": {"RefreshToken": "RT2"}})])
    outcome = trae_sender.refresh_trae(_account(refresh_token="RT"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "failed"


def test_网络异常给可读原因(monkeypatch):
    monkeypatch.setattr(trae_sender.requests, "Session", lambda: _Raise())
    outcome = trae_sender.refresh_trae(_account(refresh_token="RT"))
    assert outcome["ok"] is False
    assert "网络错误" in outcome["message"]


# ── GetUserInfo：验证新令牌真可用 ─────────────────────────────────────────

def test_GetUserInfo用X_Cloudide_Token而不是Authorization(monkeypatch):
    """🔴 带错头会回 401，看起来像"令牌无效"，实际只是协议用错字段。"""
    session = _patch_session(monkeypatch, [_Resp(200, {"Result": {
        "UserID": "U9", "ScreenName": "小明",
        "NonPlainTextMobile": "153******84",
    }})])
    outcome = trae_sender.fetch_trae_userinfo("NEWTOK")

    headers = session.calls[0]["headers"]
    assert headers["X-Cloudide-Token"] == "NEWTOK"
    assert "Authorization" not in headers
    assert outcome["ok"] is True
    assert outcome["uid"] == "U9"
    # 实测字段名是 NonPlainTextMobile（不是 Mobile/Phone）。
    assert outcome["phone"] == "153******84"


def test_GetUserInfo没有uid算失败(monkeypatch):
    _patch_session(monkeypatch, [_Resp(200, {"Result": {"ScreenName": "x"}})])
    assert trae_sender.fetch_trae_userinfo("NEWTOK")["ok"] is False


def test_GetUserInfo空令牌不发请求(monkeypatch):
    session = _patch_session(monkeypatch, [])
    assert trae_sender.fetch_trae_userinfo("")["ok"] is False
    assert session.calls == []


# ── 能力表接线 ────────────────────────────────────────────────────────────

def test_credential_health认得TRAE能续期():
    import credential_health as ch

    assert ch.can_refresh("trae") is True
    assert ch.REFRESH_SUPPORT["trae"] == "trae"
    result = ch.refresh_credential(_account())
    # 没有 refresh_token → 是材料问题，不是"渠道不支持"。
    assert result["kind"] == "no-refresh-token"
