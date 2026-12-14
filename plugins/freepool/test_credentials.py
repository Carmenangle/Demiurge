"""凭据持久化测试（P0-1）：非 CodeArts 登录**必须真的进号池**。

## 这组测试钉住的缺陷

2026-12-01 交接实测：`upsert_pool_account()` 只接受 CodeArts 的
`{access_key_id, secret_access_key, security_token}`；其余 11 个渠道返回
`access_token` / `session` / `cookies`，一个字段都匹配不上 → 函数静默 return
→ 号池没有账号，**而前端显示"账号已加入号池"**。数据丢失，且用户无从发现。

所以这里的每条断言都对应一个"不能靠肉眼发现"的失败：

1. 不同形态的凭据都要能算出主 key（`bearer` / `cookie` / `session` / `aksk`）；
2. 认不出形态时必须**返回空**，让调用方拒绝报成功（而不是假装存了）；
3. `public_view` 不能把凭据快照带出去（refresh_token 也算秘密）；
4. 老数据（没有新字段）要能被 `from_dict` 读回来，不能因为加了字段就整体失效。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import credentials  # noqa: E402
import pool  # noqa: E402


# ── 形态识别 ──────────────────────────────────────────────────────────────

def test_codearts是aksk形态():
    """CodeArts 是华为云 AK/SK/ST，不是 Bearer——这条锁住"别再把它当通用合同"。"""
    spec = credentials.spec_for("codearts")
    assert spec.kind == "aksk"
    # AK/SK 需要 Signature V4 签名，不能直接当 Bearer 打 OpenAI 兼容口。
    assert spec.chat_capable is False


@pytest.mark.parametrize("channel", ["trae", "qoder", "qodercn", "minimax", "cline",
                                     "zcode", "lobsterai", "buddy", "workbuddy", "raccoon"])
def test_oauth类渠道是bearer形态(channel):
    assert credentials.spec_for(channel).kind == "bearer"


@pytest.mark.parametrize("channel", ["accio", "astudio", "autoclaw", "autoclaw-cn",
                                     "monkeycode", "monkeycode-intl",
                                     "magicrew", "magicrew-intl", "doubao"])
def test_cookie类渠道是cookie形态(channel):
    assert credentials.spec_for(channel).kind == "cookie"


def test_loomy是session形态():
    assert credentials.spec_for("loomy").kind == "session"


def test_百智云是apikey形态():
    assert credentials.spec_for("baizhi").kind == "apikey"


def test_未登记渠道按字段兜底推断():
    """没登记过的渠道不许乐观默认——按实际字段判断，判断不出就报未知。"""
    assert credentials.spec_for("mystery", {"access_token": "t"}).kind == "bearer"
    assert credentials.spec_for("mystery", {"cookie_header": "a=b"}).kind == "cookie"
    assert credentials.spec_for("mystery", {"session": "s"}).kind == "session"
    unknown = credentials.spec_for("mystery", {"weird": 1})
    assert unknown.kind == ""
    assert unknown.chat_capable is False


# ── 主 key 提取（P0-1 的核心） ───────────────────────────────────────────

def test_bearer取access_token():
    """🔴 这是 P0-1 的直接回归：这条以前恒为 ''（因为只认 access_key_id）。"""
    fields = credentials.build_account_fields("qoder", {
        "access_token": "AT-123", "refresh_token": "RT-456", "user_name": "我",
    })
    assert fields, "bearer 形态凭据必须能算出主 key，否则账号会静默丢失"
    assert fields["api_key"] == "AT-123"
    assert fields["credential_kind"] == "bearer"
    assert fields["name"] == "我"


def test_cookie取cookie_header():
    fields = credentials.build_account_fields("accio", {
        "kind": "cookie", "cookies": {"sid": "1"}, "cookie_header": "sid=1",
        "user_name": "Accio 账号",
    })
    assert fields["api_key"] == "sid=1"
    assert fields["credential_kind"] == "cookie"


def test_session取session不取userid():
    """Loomy 同时有 session 与 userid；主 key 必须是 session。"""
    fields = credentials.build_account_fields("loomy", {
        "session": "SESS", "userid": "u-1", "user_name": "谁",
    })
    assert fields["api_key"] == "SESS"


def test_aksk用换行拼三段():
    """老格式必须保持不变：AK/SK/ST 用换行拼，读取方按行解析。"""
    fields = credentials.build_account_fields("codearts", {
        "access_key_id": "AK", "secret_access_key": "SK",
        "security_token": "ST", "user_name": "CodeArts 主号",
    })
    assert fields["api_key"] == "AK\nSK\nST"


def test_aksk缺token时不给主key():
    """只有 AK 没有 ST 的凭据是不可用的，不能写进号池充数。"""
    assert credentials.build_account_fields("codearts", {"access_key_id": "AK"}) == {}


def test_空凭据返回空():
    assert credentials.build_account_fields("qoder", {}) == {}
    assert credentials.build_account_fields("qoder", None) == {}


def test_认不出形态时返回空而不是硬塞():
    """🔴 宁可报失败，也不能把一段不明内容当 key 存进去假装成功。"""
    assert credentials.build_account_fields("mystery", {"weird": 1}) == {}


def test_账号名不能用凭据形态兜底():
    """🔴 回归（2026-12-01 用户实锤）：界面上出现一个叫 "bearer" 的账号。

    原因：账号名兜底写成了 `spec.kind`（bearer/cookie 是**凭据形态**，
    不是账号名）。没有真实用户名时应该用渠道显示名。
    """
    fields = credentials.build_account_fields("qoder", {"access_token": "T"})
    assert fields["name"] == "Qoder 国际版", fields["name"]
    assert fields["name"] != "bearer"
    # 各种形态都不该泄漏成账号名
    for channel, cred in (
        ("accio", {"cookie_header": "a=b"}),
        ("loomy", {"session": "S"}),
        ("codearts", {"access_key_id": "AK", "security_token": "ST"}),
    ):
        got = credentials.build_account_fields(channel, cred)["name"]
        assert got not in ("bearer", "cookie", "session", "aksk"), f"{channel} -> {got}"


def test_有真实用户名时优先用它():
    fields = credentials.build_account_fields(
        "qoder", {"access_token": "T", "user_name": "我的号"})
    assert fields["name"] == "我的号"


# ── 能力口径（P1-2 红线） ────────────────────────────────────────────────

def test_所有渠道都不谎报可聊天():
    """没有任何渠道实现了上游对话协议，所以 chat_ready 必须全为 False。

    🔴 这条是"保存成功 ≠ 可聊天"的机器化门禁：等哪天真的实现了某个渠道的上游，
    改它对应的 spec 并把这条改成例外清单，而不是让它悄悄变成 True。
    """
    for channel in credentials.CHANNEL_SPECS:
        assert credentials.spec_for(channel).chat_capable is False, channel


def test_不可聊天时必须给出原因():
    for channel, spec in credentials.CHANNEL_SPECS.items():
        if not spec.chat_capable:
            assert spec.note, f"{channel} 标了不可聊天却没解释为什么"


def test_对外描述不含凭据内容():
    view = credentials.describe("qoder", {
        "access_token": "AT-SECRET", "refresh_token": "RT-SECRET", "user_name": "我",
    })
    blob = str(view)
    assert "AT-SECRET" not in blob
    assert "RT-SECRET" not in blob
    assert view["has_refresh"] is True   # 只给"有没有"
    assert view["persisted"] is False    # 描述本身不代表已落盘


# ── 账号视图（不能泄漏快照） ──────────────────────────────────────────────

def test_public_view抹掉凭据快照():
    """credential_meta 里含 refresh_token 等秘密，public_view 必须整块抹掉。"""
    account = pool.Account(
        id="a1", channel="qoder", name="n", base_url="", api_key="AT-SECRET",
        credential_kind="bearer",
        credential_meta={"access_token": "AT-SECRET", "refresh_token": "RT-SECRET"},
    )
    view = account.public_view()
    blob = str(view)
    assert "AT-SECRET" not in blob
    assert "RT-SECRET" not in blob
    assert "credential_meta" not in view
    assert view["has_key"] is True
    assert view["has_refresh"] is True
    assert view["credential_kind"] == "bearer"


def test_老数据没有新字段也能读回():
    """加字段不能让既有 state.json 整体失效（用户凭据在里面）。"""
    rows = [{
        "id": "x", "channel": "codearts", "name": "老号", "base_url": "",
        "api_key": "AK\nSK\nST", "models": [], "priority": 1,
    }]
    restored = pool.from_dict(rows)
    assert len(restored) == 1
    assert restored[0].api_key == "AK\nSK\nST"
    assert restored[0].credential_kind == ""      # 缺省空，不猜
    assert restored[0].credential_meta == {}


def test_新字段能往返():
    account = pool.Account(
        id="a1", channel="qoder", name="n", base_url="", api_key="AT",
        credential_kind="bearer", credential_meta={"refresh_token": "RT"},
    )
    restored = pool.from_dict(pool.to_dict([account]))[0]
    assert restored.credential_kind == "bearer"
    assert restored.credential_meta == {"refresh_token": "RT"}


def test_坏快照不炸整批():
    """credential_meta 被手改成字符串时，只丢这一条字段，不要让 by 号池起不来。"""
    rows = [{"id": "a", "channel": "c", "name": "n", "api_key": "k",
             "credential_meta": "not-a-dict"}]
    restored = pool.from_dict(rows)
    assert len(restored) == 1
    assert restored[0].credential_meta == {}
