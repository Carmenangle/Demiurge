"""号池纯逻辑测试：轮换 / 故障转移 / 冷却 / 凭据分级。

每条都对准一个真实失败模式：拿错 key 打错模型、限流被当坏号、一个号被打爆其它闲置。
"""
from __future__ import annotations

import pool


def _acct(name: str, models: list[str], *, priority: int = 100, channel: str = "ch") -> pool.Account:
    return pool.new_account(
        channel=channel, name=name, base_url="http://up/v1",
        api_key=f"key-{name}", models=models, priority=priority,
    )


# ── 目录 ──────────────────────────────────────────────────────────────────

def test_catalog是模型并集且去重保序():
    accounts = [_acct("a", ["m1", "m2"]), _acct("b", ["m2", "m3"])]
    assert pool.catalog(accounts) == ["m1", "m2", "m3"]


def test_空号池目录为空():
    assert pool.catalog([]) == []


# ── 挑选：只许"声明过该模型"的账号接 ──────────────────────────────────────

def test_只挑声明了该模型的账号():
    """拿 A 家 key 打 B 家模型只会得到看不懂的 404，所以压根不该被选中。"""
    a = _acct("a", ["m1"])
    b = _acct("b", ["m2"])
    picked = pool.pick([a, b], "m2")
    assert picked is not None and picked.name == "b"


def test_没有账号声明该模型时返回None():
    assert pool.pick([_acct("a", ["m1"])], "m9") is None


def test_同优先级按最久未用轮换_避免一个号被打爆():
    a = _acct("a", ["m"])
    b = _acct("b", ["m"])
    now = 1000.0
    a.last_used = now - 10
    b.last_used = now - 100
    # b 更久没用 ⇒ 先给它
    assert pool.pick([a, b], "m", now).name == "b"
    pool.mark_used(b, now)
    # 用过之后轮到 a
    assert pool.pick([a, b], "m", now + 1).name == "a"


def test_优先级小的先上():
    low = _acct("low", ["m"], priority=1)
    high = _acct("high", ["m"], priority=9)
    high.last_used = 0  # 就算更久没用，优先级仍压过它
    assert pool.pick([low, high], "m", 1000.0).name == "low"


def test_停用账号不参与挑选():
    a = _acct("a", ["m"])
    a.enabled = False
    assert pool.pick([a], "m") is None


# ── 故障转移：失败不等于坏 ────────────────────────────────────────────────

def test_限流只是临时冷却不拉黑():
    """🔴 把 429 当坏号停掉，用户会莫名少一半容量。"""
    a = _acct("a", ["m"])
    now = 1000.0
    pool.mark_failure(a, status=429, now=now)

    assert a.blocked is False
    assert a.cooldown_until == now + pool.COOLDOWN_RATE_LIMIT
    assert "限流" in a.cooldown_reason
    # 冷却期内不可用，冷却后自动恢复
    assert a.available(now + 1) is False
    assert a.available(now + pool.COOLDOWN_RATE_LIMIT + 1) is True


def test_5xx走中等冷却():
    a = _acct("a", ["m"])
    now = 1000.0
    pool.mark_failure(a, status=502, now=now)
    assert a.blocked is False
    assert a.cooldown_until == now + pool.COOLDOWN_SERVER


def test_请求级4xx不冷却账号():
    """上游 400（如 11115 prompt too long）换号也一样失败，冷却只会放大成整池 503。

    2026-12-07 实测：3.3 MB 模板清单触发 400 后两个号各冷却 60 s，后续重试全撞
    「账号都在冷却」，真正原因被埋掉。请求级错误只记失败数，账号必须保持可用。
    """
    a = _acct("a", ["m"])
    now = 1000.0
    pool.mark_failure(a, status=400, now=now)
    assert a.blocked is False
    assert a.cooldown_until == 0.0
    assert a.available(now) is True
    assert a.fail_count == 1
    assert "拒绝请求" in a.cooldown_reason


def test_网络错误也算可恢复失败():
    a = _acct("a", ["m"])
    pool.mark_failure(a, status=None, now=1000.0)
    assert a.blocked is False
    assert "network" in a.cooldown_reason


def test_凭据失败累计到阈值才拉黑():
    a = _acct("a", ["m"])
    for _ in range(pool.AUTH_FAILURES_TO_BLOCK - 1):
        pool.mark_failure(a, status=401, now=1000.0)
    assert a.blocked is False  # 前几次只冷却，还有救
    pool.mark_failure(a, status=401, now=1000.0)
    assert a.blocked is True
    assert "更换 key" in a.cooldown_reason


def test_成功后清空冷却与失败计数():
    a = _acct("a", ["m"])
    pool.mark_failure(a, status=401, now=1000.0)
    assert a.cooldown_until > 0
    pool.mark_success(a, now=2000.0)
    assert a.cooldown_until == 0.0
    assert a.cooldown_reason == ""
    assert a.auth_failures == 0
    assert a.last_used == 2000.0


def test_一个号冷却后自动降级到下一个():
    a = _acct("a", ["m"], priority=1)
    b = _acct("b", ["m"], priority=2)
    now = 1000.0
    assert pool.pick([a, b], "m", now).name == "a"
    pool.mark_failure(a, status=429, now=now)
    # a 冷却中 ⇒ 自动切 b
    assert pool.pick([a, b], "m", now + 1).name == "b"
    # 冷却结束后又能用 a（优先级更高）
    assert pool.pick([a, b], "m", now + pool.COOLDOWN_RATE_LIMIT + 1).name == "a"


def test_全部不可用时pick返回None_调用方据此回503():
    a = _acct("a", ["m"])
    b = _acct("b", ["m"])
    now = 1000.0
    pool.mark_failure(a, status=429, now=now)
    pool.mark_failure(b, status=429, now=now)
    assert pool.pick([a, b], "m", now + 1) is None


# ── 脱敏 ──────────────────────────────────────────────────────────────────

def test_对外视图抹掉key只给has_key():
    a = _acct("a", ["m"])
    view = a.public_view()
    assert "api_key" not in view
    assert view["has_key"] is True
    assert "key-a" not in str(view)


def test_未配key的账号has_key为假():
    a = pool.new_account(channel="c", name="n", base_url="http://u/v1", api_key="", models=["m"])
    assert a.public_view()["has_key"] is False


# ── 持久化容错 ────────────────────────────────────────────────────────────

def test_序列化往返保持关键字段():
    a = _acct("a", ["m1"], priority=5)
    a.ok_count = 3
    restored = pool.from_dict(pool.to_dict([a]))[0]
    assert restored.name == "a" and restored.models == ["m1"]
    assert restored.priority == 5 and restored.ok_count == 3
    assert restored.api_key == "key-a"


def test_单条坏数据被跳过而不是整体失败():
    """一次手改就让插件起不来是不可接受的。"""
    rows = [
        {"id": "x", "channel": "c", "name": "ok", "base_url": "http://u/v1",
         "api_key": "k", "models": ["m"]},
        {"id": "bad", "priority": "not-a-number"},  # 坏：priority 非数字
        "完全不是对象",
    ]
    restored = pool.from_dict(rows)
    assert [a.name for a in restored] == ["ok"]


def test_从空数据恢复得到空列表():
    assert pool.from_dict([]) == []
    assert pool.from_dict(None) == []


def test_优先级0是合法值不被当成缺省():
    """🔴 `int(row.get("priority") or 100)` 会把 0 吃成 100，顺序就错了（2026-11-29 踩到）。"""
    restored = pool.from_dict([{
        "id": "a", "channel": "c", "name": "n", "base_url": "http://u/v1",
        "api_key": "k", "models": ["m"], "priority": 0,
    }])[0]
    assert restored.priority == 0

    high = _acct("high", ["m"], priority=0)
    low = _acct("low", ["m"], priority=5)
    assert pool.pick([low, high], "m", 1000.0).name == "high"


# ── v0.6：上游发现的全量模型 ──────────────────────────────────────────────

def test_发现到的模型也能接():
    """🔴 用户加号时往往只给 base_url+key，让他手抄几十个模型名不现实；
    刷新把目录拉回来后必须能直接选，否则就是"拉到了但选不了"。"""
    a = _acct("a", [])
    assert a.supports("m") is False        # 没声明也没发现 -> 拒绝
    pool.mark_discovered(a, ["m", "n"])
    assert a.supports("m") is True         # 发现过 -> 可用
    assert pool.pick([a], "n", 1000.0) is not None


def test_拉空不清空已有目录():
    """上游偶发返回空不该让用户丢掉整个目录。"""
    a = _acct("a", [])
    pool.mark_discovered(a, ["m1", "m2"])
    pool.mark_discovered(a, [])
    assert a.discovered == ["m1", "m2"]


def test_all_models是声明加发现的并集():
    a = _acct("a", ["declared"])
    pool.mark_discovered(a, ["found1", "found2"])
    assert pool.all_models([a]) == ["declared", "found1", "found2"]


def test_catalog只管声明过的模型():
    """`/v1/models` 与路由用 `catalog`，它不该被发现的全量撑大。"""
    a = _acct("a", ["declared"])
    pool.mark_discovered(a, ["found1", "found2"])
    assert pool.catalog([a]) == ["declared"]
    assert len(pool.all_models([a])) == 3


def test_按渠道分组模型():
    # 注意 `_acct` 第一个参数是 name；渠道用它内部的缺省 channel，
    # 所以这里直接构造带 channel 的账号，避免测到辅助函数而非被测行为。
    a = pool.new_account(channel="codearts", name="a", base_url="http://u/v1",
                         api_key="k", models=["m1"])
    b = pool.new_account(channel="qoder", name="b", base_url="http://u/v1",
                         api_key="k", models=["m2"])
    pool.mark_discovered(a, ["m3"])
    grouped = pool.models_by_channel([a, b])
    assert grouped["codearts"] == ["m1", "m3"]
    assert grouped["qoder"] == ["m2"]


# ── v0.7：模型开关 ────────────────────────────────────────────────────────

def test_停用的模型不参与路由():
    """用户关掉的模型不该再被选中。"""
    a = _acct("a", ["m1", "m2"])
    assert pool.pick([a], "m1", 1000.0) is not None
    pool.set_model_enabled(a, "m1", False)
    assert pool.pick([a], "m1", 1000.0) is None
    assert pool.pick([a], "m2", 1000.0) is not None


def test_重新启用后恢复可用():
    a = _acct("a", ["m"])
    pool.set_model_enabled(a, "m", False)
    assert a.supports("m") is False
    pool.set_model_enabled(a, "m", True)
    assert a.supports("m") is True
    assert a.disabled_models == []


def test_停用不影响已发现的目录():
    """关掉一个模型只是不路由，不该把它从目录里删掉——否则用户看不到、也开不回来。"""
    a = _acct("a", [])
    pool.mark_discovered(a, ["m1", "m2"])
    pool.set_model_enabled(a, "m1", False)
    assert "m1" in pool.all_models([a])
    assert pool.enabled_models(a) == ["m2"]


def test_存禁用而非启用_新模型默认可用():
    """上游目录天天变：存启用列表会让新模型因不在列表里而失效。"""
    a = _acct("a", [])
    pool.mark_discovered(a, ["old"])
    pool.set_model_enabled(a, "old", False)
    pool.mark_discovered(a, ["new"])  # 上游新增
    assert a.supports("new") is True   # 默认就用，不需要用户去开
    assert a.supports("old") is False


def test_停用状态能持久化往返():
    a = _acct("a", ["m"])
    pool.set_model_enabled(a, "m", False)
    restored = pool.from_dict(pool.to_dict([a]))[0]
    assert restored.disabled_models == ["m"]
    assert restored.supports("m") is False
