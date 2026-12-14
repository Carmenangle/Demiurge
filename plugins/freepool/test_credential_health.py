"""凭据健康检查与续期（2026-12-01 用户要求）。

## 用户两条诉求

> 加个自动检测标记，把失效的号在面板上标红
> 然后针对凭证过期的还能够刷新凭证

## 🔴 三态必须分开

- `invalid`（失效）：上游 401/403 拒绝，`refresh_token` 也废了 → **必须重登**；
- `expired`（过期）：本地时间已过，**可以续期**；
- `unknown`（未验证）：凭据里没有 `expires_at`，只能靠实测。

混成一个"错误"会让用户对着可修复的过期去做无用的重新登录。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import credential_health as ch  # noqa: E402
import pool  # noqa: E402


def _account(channel: str, **meta):
    base = {
        "id": f"{channel}-x", "channel": channel, "name": "号A",
        "base_url": "", "api_key": "K", "models": [], "discovered": [],
        "credential_kind": "bearer",
        "credential_meta": {"access_token": "TOK", **meta},
    }
    return pool.from_dict([base])[0]


# ── 🔴 expires_at 三种格式（真 bug） ──────────────────────────────────────

def test_ISO时间被解析():
    """qoder 存的是 ISO 字符串。"""
    seconds = ch.parse_expiry("2026-12-31T13:25:45Z")
    assert seconds > 1_700_000_000
    assert seconds < 2_000_000_000


def test_毫秒整数被识别():
    """🔴🔴 workbuddy 存的是**毫秒整数**。

    第一版只按秒处理 → 显示「凭据有效（剩 21130370 天）」。
    这种错不报错，只给一个荒谬的数字，比崩溃更难发现。
    """
    seconds = ch.parse_expiry(1827460185000)
    # 归一化后应该是合理的秒级时间戳（约 2027 年）
    assert 1_700_000_000 < seconds < 2_000_000_000
    assert ch._human(seconds - time.time()).endswith("天")


def test_毫秒字符串被识别():
    """trae 存的是**毫秒的字符串**，不是数字。"""
    seconds = ch.parse_expiry("1797128074530")
    assert 1_700_000_000 < seconds < 2_000_000_000


def test_秒整数不被误当毫秒():
    """已经小于 1e11，应当按秒处理，不能再除 1000。"""
    assert ch.parse_expiry(1797128074) == 1797128074.0


def test_毫秒与秒得到同一时刻():
    """同一个时刻的两种表示必须归一化到同一个值。"""
    millis = 1797128074530
    assert abs(ch.parse_expiry(millis) - ch.parse_expiry(millis // 1000)) < 1


def test_无效值返回零():
    for bad in (None, "", "not-a-date", 0, -1):
        assert ch.parse_expiry(bad) == 0.0, bad


# ── 三态判定 ──────────────────────────────────────────────────────────────

def test_未来时间判为ok():
    account = _account("qoder", expires_at=int(time.time() * 1000) + 3_600_000)
    state = ch.credential_state(account)
    assert state["state"] == "ok"
    assert "剩" in state["detail"]


def test_过去时间判为expired():
    account = _account("qoder", expires_at=int(time.time() * 1000) - 3_600_000)
    state = ch.credential_state(account)
    assert state["state"] == "expired"
    assert "已过期" in state["detail"]


def test_即将过期算过期():
    """60 秒内到期按过期处理——正好卡边界上续期容易失败。"""
    account = _account("qoder", expires_at=int(time.time() * 1000) + 30_000)
    assert ch.credential_state(account)["state"] == "expired"


def test_无过期时间判为unknown():
    """🔴 不能猜成 ok：没有 expires_at 就是不知道。"""
    state = ch.credential_state(_account("zcode"))
    assert state["state"] == "unknown"
    assert "需实测" in state["detail"]


# ── 续期能力矩阵 ──────────────────────────────────────────────────────────

def test_有续期的渠道():
    for channel in ("workbuddy", "buddy", "lobsterai", "minimax", "cline"):
        assert ch.can_refresh(channel), channel


def test_qoder可以续期():
    """🔴 Qoder **能**续期（2026-12-01 用户纠正后实测确认）。

    这条测试原本断言 `can_refresh("qoder") is False`、理由是
    「实测 400 CSRFInvalid，说明服务端新增了门槛」。

    **那个结论是错的。** 真实原因是我们把续期请求打到了
    auth 域 `qoder.com`，而续期在 **openapi 域** `openapi.qoder.sh`。
    改对域名后实测：

        POST https://openapi.qoder.sh/api/v1/deviceToken/refresh → HTTP 200
        {"device_token":"dt-…","refresh_token":"drt-…","expires_at":"2027-01-01…"}

    用户原话：「xdpool 的凭证失效都是可以刷新的」——他是对的，
    而这条测试当时在替错误结论背书。

    教训：一次看起来"服务端加了门槛"的失败，先怀疑自己打错了主机。
    """
    assert ch.can_refresh("qoder") is True
    assert ch.can_refresh("qodercn") is True
    # 原因文案不该再说"不支持"。
    assert "CSRF" not in ch.refresh_reason("qoder")


def test_trae能续期():
    """TRAE **有**续期端点（2026-12-03 真机纠正）。

    早先这里断言 `can_refresh("trae") is False`，理由是「对话通道的
    refresh 端点不存在」。**那个结论是错的**：续期不在对话域
    （`trae-api-cn.mchost.guru`），而在 OAuth 域 `api.trae.com.cn`：

        POST https://api.trae.com.cn/cloudide/api/v3/trae/oauth/ExchangeToken
        {"ClientID":"en1oxy7wnw8j9n","RefreshToken":"…","ClientSecret":"-","UserID":""}
        → HTTP 200 {"Result":{"Token":"…","RefreshToken":"…","TokenExpireAt":…}}

    真机用 `X-Cloudide-Token` 打 GetUserInfo 回 200 并拿到 uid，
    证明新令牌真能用。**这是「拿一次失败去下能力结论」的重演。**
    """
    assert ch.can_refresh("trae") is True
    assert ch.refresh_reason("trae") == ""


def test_codearts能续期():
    """CodeArts 用 STS 临时凭据（两小时），必须能续期。"""
    assert ch.can_refresh("codearts") is True
    assert ch.refresh_reason("codearts") == ""


def test_codearts材料不齐时不给续期按钮():
    """有 refresh_token 但缺 DPoP 私钥 → 不该显示"可续期"。

    🔴 「有 refresh_token」不等于「能续期」：CodeArts 还要
    `code_verifier` 与 DPoP 私钥，三缺一都换不到新凭据。
    只看 refresh_token 会给一个点了必然失败的按钮。
    """
    account = _account("codearts", refresh_token="RT")
    assert ch.credential_state(account)["can_refresh"] is False

    full = _account("codearts", refresh_token="RT", code_verifier="V",
                    dpop_private_key_jwk={"kty": "EC"})
    assert ch.credential_state(full)["can_refresh"] is True


def test_zcode不需要续期():
    """ZCode 的 JWT 没有 exp 字段（实测解出来只有 user_id/iat）。"""
    assert ch.can_refresh("zcode") is False
    assert "没有过期时间" in ch.refresh_reason("zcode")


def test_未实现的说未实现():
    """「渠道没有」和「我们没做」要分清。"""
    assert "尚未实现" in ch.refresh_reason("gemini")
    assert "尚未实现" in ch.refresh_reason("raccoon")


def test_没有refresh_token就不能续期():
    """光有端点不够，凭据里得有 refresh_token。"""
    account = _account("buddy")  # 没有 refresh_token 字段
    state = ch.credential_state(account)
    assert state["can_refresh"] is False


def test_有refresh_token才能续期():
    account = _account("buddy", refresh_token="RT")
    assert ch.credential_state(account)["can_refresh"] is True


def test_不支持续期的渠道直接拒绝():
    outcome = ch.refresh_credential(_account("zcode"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "unsupported"


def test_缺refresh_token时给明确原因():
    outcome = ch.refresh_credential(_account("buddy"))
    assert outcome["ok"] is False
    assert outcome["kind"] == "no-refresh-token"
    assert "重新登录" in outcome["message"]


# ── 人话格式化 ────────────────────────────────────────────────────────────

def test_时长说人话():
    assert "分钟" in ch._human(120)
    assert "小时" in ch._human(7200)
    assert "天" in ch._human(86400 * 3)
    assert "已过期" in ch._human(-120)


# ── 面板输出 ──────────────────────────────────────────────────────────────

def test_面板标出失效与过期():
    import serve

    good = _account("buddy", refresh_token="RT",
                    expires_at=int(time.time() * 1000) + 3_600_000)
    group = serve._account_group("buddy", [good], time.time())
    item = group["items"][0]
    assert item["health"] == "ok"
    assert item["refresh"] is True
    assert item["tone"] == "ok"


def test_过期账号在面板上是警告色():
    import serve

    stale = _account("buddy", refresh_token="RT",
                     expires_at=int(time.time() * 1000) - 3_600_000)
    item = serve._account_group("buddy", [stale], time.time())["items"][0]
    assert item["health"] == "expired"
    assert item["tone"] == "warn"
    assert item["refresh"] is True


def test_失效账号在面板上是红色():
    """`blocked` 才是真正的"失效"——上游拒绝过。"""
    import serve

    bad = _account("buddy", refresh_token="RT")
    bad.blocked = True
    item = serve._account_group("buddy", [bad], time.time())["items"][0]
    assert item["health"] == "invalid"
    assert item["tone"] == "danger"


def test_不能续期的账号不给续期按钮():
    """没有续期材料的账号：不给按钮，但**要给原因**。

    ⚠️ 2026-12-03：原先这条用的是 `trae`，断言 `refresh is False` 且
    原因是"重新登录"。`trae` 现在**能续期**（真机验通），所以改用
    仍然真的不能续期的 `zcode`，并顺带换成一个"有渠道但缺材料"的
    真实场景：`trae` 账号没有 refresh_token。
    """
    import serve

    # 1) 渠道本身不支持续期（zcode：JWT 无 exp）。
    zcode_item = serve._account_group("zcode", [_account("zcode")], time.time())["items"][0]
    assert zcode_item["refresh"] is False
    assert zcode_item["refreshReason"]

    # 2) 渠道支持但该账号缺 refresh_token —— 同样不给按钮，且要说清。
    no_token = serve._account_group("trae", [_account("trae")], time.time())["items"][0]
    assert no_token["refresh"] is False
    assert "重新登录" in no_token["refreshReason"]
