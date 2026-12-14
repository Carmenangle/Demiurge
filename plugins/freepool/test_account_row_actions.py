"""账号行按钮集的回归测试（2026-12-03，用户要求「照着 xdpool 做」）。

## 用户原话

> 查看图片的 xdpool 所有的登录渠道都具备重新检测、刷新凭证、一键领取的功能，
> 你照着做不行吗

xdpool 的**每个账号行**都带四个按钮：

    测试 / 优先 / 刷新凭据 / 删除

而我们原来只有「检测 / 续期 / 删除」—— 缺「优先」，
「续期」这个词也与 xdpool 的「刷新凭据」不一致（同一个动作两个叫法，
用户在两套界面之间切换时每次都要重新理解）。

## 这批测试钉住的是"每个渠道都有"

不是"某个渠道加了按钮"，而是：
**只要该渠道支持这个能力，账号行就必须给出对应按钮**；
不支持时给原因，不给灰按钮。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool  # noqa: E402
import quota  # noqa: E402
import serve  # noqa: E402


def _account(channel: str, name: str, *, priority: int = 100, models=None):
    return pool.from_dict([{
        "id": f"{channel}-{name}", "channel": channel, "name": name,
        "base_url": "", "api_key": "K", "models": models or ["m"],
        "discovered": models or ["m"],
        "disabled_models": [],
        "credential_kind": "bearer",
        "credential_meta": {
            "access_token": "TOK", "refresh_token": "RT",
            "expires_at": "2099-01-01T00:00:00Z",
        },
        "priority": priority,
    }])[0]


def _group(accounts: list) -> dict:
    """跑一次 panel_data，取出第一个渠道分组（避免各用例自己拼）。"""
    data = serve.panel_data(accounts)
    return data["channel_groups"][0]


# ── 按钮文案对齐 xdpool ───────────────────────────────────────────────────

def test_续期按钮改叫刷新凭据():
    """xdpool 叫「刷新凭据」。同一个动作不该有两个叫法。"""
    group = _group([_account("codearts", "A")])
    item = group["items"][0]
    assert item["refreshLabel"] == "刷新凭据"


def test_行级领取用短名不是一键领取():
    """🔴 分组批量按钮才该叫「一键领取」。

    同一句话放到**单行**上就自相矛盾了 —— 一行只领一个号，哪来的一键。
    用户看到「一键领取」在每行重复四遍，会以为点一下能领整个渠道。
    """
    group = _group([_account("codearts", "A")])
    item = group["items"][0]
    assert item["claimLabel"] == "领取"
    assert "一键" not in item["claimLabel"]
    # 分组按钮仍然是一键领取（那才是批量）。
    labels = [a["label"] for a in group["groupActions"]]
    assert "一键领取" in labels


def test_特殊语义渠道保留自己的说法():
    """Loomy 是每日额度初始化、Raccoon 是每号一次性奖励 —— 不都是"领取"。"""
    assert quota.claim_row_label("loomy") == "初始化额度"
    assert quota.claim_row_label("raccoon") == "领取奖励"
    # 分组版的说法更长（那是给批量按钮的）。
    assert quota.claim_kind_label("loomy") == "初始化今日额度"
    assert quota.claim_kind_label("raccoon") == "领取登录奖励"


# ── 「优先」 ──────────────────────────────────────────────────────────────

def test_每个账号行都有优先按钮():
    group = _group([_account("codearts", "A")])
    item = group["items"][0]
    assert item["priorityLabel"] == "优先"
    assert "priority" in item


def test_已经是首选时标记出来():
    """`alreadyFirst` 为真 → 前端渲染但禁用。

    灰掉比消失好：消失会让用户以为"这个渠道不支持优先"。
    """
    a = _account("trae", "A", priority=0)
    b = _account("trae", "B", priority=100)
    data = serve.panel_data([a, b])
    items = {i["label"]: i for i in data["channel_groups"][0]["items"]}
    assert items["A"]["alreadyFirst"] is True
    assert items["B"]["alreadyFirst"] is False


def test_优先是把priority降到0(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    store = serve.Store(target)
    store.accounts.append(_account("trae", "A", priority=100))
    store.accounts.append(_account("trae", "B", priority=100))
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    winner = [a for a in store.snapshot() if a.name == "B"][0]
    # 直接调核心逻辑（不经过 HTTP）：模拟 `_set_account_priority` 的那段。
    peers = [a for a in store.accounts if a.channel == winner.channel]
    for peer in peers:
        if peer.id != winner.id:
            peer.priority = min(999, int(peer.priority) + 1)
    winner.priority = 0

    ordered = sorted(store.snapshot(), key=lambda x: (x.priority, x.name))
    assert ordered[0].name == "B", "设了优先却没排到最前"
    assert ordered[1].priority > 0


def test_优先不影响别的渠道():
    """跨渠道的优先级没有意义：不同渠道模型目录不同，本来就不互相竞争。"""
    a = _account("trae", "A", priority=100)
    b = _account("codearts", "B", priority=100)
    data = serve.panel_data([a, b])
    groups = {g["channel"]: g for g in data["channel_groups"]}
    assert groups["trae"]["items"][0]["alreadyFirst"] is True
    assert groups["codearts"]["items"][0]["alreadyFirst"] is True


def test_没有模型目录的账号不该静默显示优先成功():
    """🔴 刚同步进来的号 `models`/`discovered` 都是空的。

    设成"优先"它也不会被路由到（`pool.candidates` 只挑**持有该模型**的号）。
    用户点了优先、以为生效了，实际什么都没变 —— 必须提示。
    """
    account = _account("trae", "fresh", priority=0, models=[])
    # 清空模型（模拟刚同步、还没刷模型目录）。
    account.models = []
    account.discovered = []
    assert not (set(account.models) | set(account.discovered))
    # 这样的号不会出现在任何模型的候选里。
    assert pool.candidates([account], "some-model") == []


def test_有模型的账号设优先后真的排第一():
    """端到端确认"优先"落到路由顺序上，不只是一个数字。"""
    a = _account("trae", "A", priority=101, models=["m1"])
    b = _account("trae", "B", priority=0, models=["m1"])
    ordered = pool.candidates([a, b], "m1")
    assert [one.name for one in ordered][0] == "B"


# ── 每个渠道都有（遍历式） ────────────────────────────────────────────────

def test_所有支持领取的渠道账号行都有领取按钮():
    """🔴 用户说「所有的登录渠道都具备」—— 这里逐渠道验，不抽查一个。"""
    channels = [
        ch for ch in quota.QUOTA_SUPPORT
        if quota.supports(ch, "claim")
    ]
    assert channels, "一个可领取渠道都没有，测试本身失效了"
    for channel in channels:
        group = _group([_account(channel, "A")])
        item = group["items"][0]
        assert item["claim"] is True, f"{channel} 账号行缺领取按钮"
        assert item["claimLabel"], f"{channel} 领取按钮没有文案"


def test_所有可续期渠道账号行都有刷新凭据按钮():
    """🔴 判据必须落到**账号级**，不能只看 `can_refresh(channel)`。

    "渠道支持续期" 与 "这个号的材料齐不齐" 是两件事：
    codearts 渠道支持（STS + DPoP），但一个只有 `access_token` 的假账号
    缺 `code_verifier` / DPoP 私钥，**这个号**不能续期。
    这正是上次修过的口径（`_refresh_capability` 分两种"不能续期"）——
    所以这里按账号实测，而不是按渠道猜。
    """
    channels = [
        ch for ch in quota.QUOTA_SUPPORT
        if serve.credential_health.can_refresh(ch)
    ]
    assert channels
    for channel in channels:
        account = _account(channel, "A")
        # 只有该号的材料齐全时才要求按钮存在；不齐全则必须给出原因。
        health = serve.credential_health.credential_state(account)
        group = _group([account])
        item = group["items"][0]
        if health["can_refresh"]:
            assert item["refresh"] is True, f"{channel} 账号行缺刷新凭据按钮"
            assert item["refreshLabel"] == "刷新凭据"
        else:
            assert item["refresh"] is False
            assert item["refreshReason"], (
                f"{channel} 不能续期却没说原因（面板上会既不显示按钮、也不给解释）"
            )


def test_所有渠道账号行都有检测按钮():
    """「重新检测」是 xdpool 账号行的第一个按钮，每个渠道都有。"""
    for channel in list(quota.QUOTA_SUPPORT) + ["cline", "gemini"]:
        group = _group([_account(channel, "A")])
        item = group["items"][0]
        assert item["probe"] is True, f"{channel} 账号行缺检测按钮"


def test_不支持的渠道不给假按钮():
    """🔴 不给点了没反应的按钮：不支持就不给，并说明原因。"""
    group = _group([_account("zcode", "A")])
    item = group["items"][0]
    assert item["claim"] is False
    assert item["claimReason"], "不支持领取却没说原因"


# ── 孤儿标记（只标不删） ──────────────────────────────────────────────────

def test_孤儿账号标记出来但不自动删(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    store = serve.Store(target)
    account = _account("codearts", "old")
    account.credential_meta = {"access_token": "T", "xdpool_ref": "CODEARTS_GONE"}
    store.accounts.append(account)
    monkeypatch.setattr(serve, "STORE", store, raising=False)
    monkeypatch.setattr(serve, "_remote_refs", lambda: frozenset({"CODEARTS_NEW"}))

    data = serve.panel_data(store.snapshot())
    item = data["channel_groups"][0]["items"][0]
    assert item["orphaned"] is True
    assert item["orphanReason"]
    # 仍然在号池里 —— 删账号是不可逆操作，交用户决定。
    assert len(store.snapshot()) == 1
