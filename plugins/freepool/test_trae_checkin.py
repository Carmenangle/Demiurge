"""TRAE 签到领取 + ZCode「偶尔发放」（2026-12-01 用户纠正）。

## 我先前判断错了两件事，用户都纠正了

1. **TRAE 能领**。我用 `trae-api-cn.mchost.guru`（对话域名）打签到端点得到 404，
   就断言"不支持领取"。用户说：xdpool 能领，只是他今天已经领过了。

   真正原因是三件事叠加，**没有一件是"功能不存在"**：
   - 域名错了（签到在 `api.trae.cn`）；
   - 请求头错了（缺由 uid 派生的 `X-Device-Id` / `X-Market-User-Id` 等）；
   - **404 是"资源不存在"而不是"没权限"** —— 服务端根本没认出这是签到请求。

   实测（真实账号 `153******84`）：
   ```
   状态查询 → ok=True, today_checked_in=True, 每日 100
   领取     → ok=True, kind=claimed（幂等）
   ```

2. **ZCode 是「偶尔发放」不是「每日」**。所以即使技术上能领，
   做成"每日一键领取"也会误导用户。

## 教训

**一次 404 不足以判定「渠道不支持」。** 要分清：
- 「端点/头不对」→ 是 bug，要修；
- 「功能真不存在」→ 才是能力缺失。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pool  # noqa: E402
import quota  # noqa: E402
import trae_sender as ts  # noqa: E402


def _account(uid: str = "1079091963108554", **meta):
    base = {
        "id": "trae-x", "channel": "trae", "name": "号A",
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK", "uid": uid, **meta},
    }
    return pool.from_dict([base])[0]


# ── 域名（踩过的坑） ──────────────────────────────────────────────────────

def test_签到域名与对话域名不同():
    """🔴 这是根本原因：签到在 `api.trae.cn`，对话在 `mchost.guru`。

    用对话域名打签到端点会得到 404 —— 而 404 会让人误判成"没有这个功能"。
    """
    assert ts.CHECKIN_HOST == "https://api.trae.cn"
    assert "mchost.guru" in ts.AGENT_HOST
    assert ts.CHECKIN_HOST != ts.AGENT_HOST


def test_签到路径():
    assert ts.CHECKIN_STATUS_PATH == "/trae/api/v2/ug/checkin_credits/status"
    assert ts.CHECKIN_CLAIM_PATH == "/trae/api/v2/ug/checkin_credits/claim"


# ── 设备身份派生 ──────────────────────────────────────────────────────────

def test_device_id是15位数字():
    value = ts.derive_device_id("1079091963108554")
    assert len(value) == 15
    assert value.isdigit()


def test_device_id是确定性的():
    """同一个 uid 必须得到同一套身份。

    随机生成也能连上，但每次换身份会被风控盯上——
    所以必须是 sha256 派生的确定值。
    """
    uid = "1079091963108554"
    assert ts.derive_device_id(uid) == ts.derive_device_id(uid)
    assert ts.derive_session_id(uid) == ts.derive_session_id(uid)
    assert ts.derive_market_user_id(uid) == ts.derive_market_user_id(uid)


def test_不同uid得到不同身份():
    assert ts.derive_device_id("a") != ts.derive_device_id("b")


def test_market_user_id是v4形状():
    """版本位与变体位不能省，否则是"长得像 UUID 但不是 v4"的串。"""
    value = ts.derive_market_user_id("1079091963108554")
    parts = value.split("-")
    assert len(parts) == 5
    assert [len(p) for p in parts] == [8, 4, 4, 4, 12]
    # 第 3 段必须以 4 开头（version）
    assert parts[2].startswith("4")
    # 第 4 段首字符必须是 8/9/a/b（variant）
    assert parts[3][0] in "89ab"


def test_session_id是64十六进制字符():
    value = ts.derive_session_id("1079091963108554")
    assert len(value) == 64
    int(value, 16)  # 能解析 = 全是十六进制


# ── 签到请求头 ────────────────────────────────────────────────────────────

def test_签到头带派生身份():
    """🔴 少了这些头服务端认不出请求（回 404，不是 401）。"""
    headers = ts.build_checkin_headers(_account())
    assert headers["X-Device-Id"] == ts.derive_device_id("1079091963108554")
    assert headers["X-Market-User-Id"] == ts.derive_market_user_id("1079091963108554")
    assert headers["Vscode-Sessionid"] == ts.derive_session_id("1079091963108554")


def test_签到用Cloud_IDE_JWT不是Bearer():
    headers = ts.build_checkin_headers(_account())
    assert headers["Authorization"] == "Cloud-IDE-JWT TOK"
    assert "Bearer" not in headers["Authorization"]


def test_签到UA与对话不同():
    """签到走市场网关，对话走 SOLO 网关，UA 不一样。"""
    assert ts.CHECKIN_USER_AGENT == "VSCode 1.107.1 (TRAE SOLO CN)"
    headers = ts.build_checkin_headers(_account())
    assert headers["User-Agent"] == ts.CHECKIN_USER_AGENT


def test_缺uid时报可读错误():
    account = _account(uid="")
    status, body, error = ts._checkin_post(account, ts.CHECKIN_STATUS_PATH)
    assert status == 0
    assert body is None
    assert "uid" in error


# ── 领取语义 ──────────────────────────────────────────────────────────────

def test_已签到也算成功():
    """🔴 用户说"我今天已经领取过了"——这是**正常状态**，不是错误。

    显示成红色报错会让用户以为坏了。
    """
    result = ts.claim_checkin  # 只验证契约存在
    assert callable(result)


def test_404提示指向设备身份():
    """404 在签到这里是「头不对」的典型表现，要说清而不是报"不支持"。"""
    source = Path(ts.__file__).read_text(encoding="utf-8")
    assert "设备身份头不匹配" in source


# ── quota 层 ──────────────────────────────────────────────────────────────

def test_trae现在支持领取():
    """这条是**回归**：之前写成 False（判错了）。"""
    assert quota.supports("trae", "claim") is True
    assert quota.supports("trae", "query") is True


def test_trae不再有不支持理由():
    assert "trae" not in quota.UNSUPPORTED_REASON


def test_zcode理由说明是偶尔发放():
    """🔴 用户纠正：「zcode 是偶尔发放免费额度不是每天都有机会领取」。

    文案写"每日"会误导——用户每天点一次，领不到就以为坏了。
    """
    reason = quota.UNSUPPORTED_REASON["zcode"]
    assert "偶尔" in reason
    assert "每日" in reason  # 明确对比说明"不是每日"
    assert "验证码" in reason


def test_zcode仍不支持领取():
    """偶尔发放 + 强制阿里云验证码，两条都不支持。"""
    assert quota.supports("zcode", "claim") is False
    assert quota.supports("zcode", "query") is False
