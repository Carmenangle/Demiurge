"""xdpool 同步的回归测试（2026-12-03 用户报障）。

## 用户原话

> 我刚刚更新了 xdpool 这类插件的账号，如 trae 新登了个账号、
> codearts 重新登录了两个号，还是没有同步更新

## 根因不是"同步有 bug"，是**读错了文件**

对端有三份数据：

| 文件 | 实测条数 | 有什么 |
|---|---|---|
| `.credentials.yaml` 的 `refs:` | **9**（含凭据本体） | 全部渠道 |
| `channel-pack/state.json` | 9（只有 `credentialRef`） | 全部渠道元信息 |
| `.xdpool/accounts.json` | 5（残缺旧副本） | 只有 workbuddy/buddy |

早先**只读第三份**，所以 trae / codearts 的新号永远进不来。

## 以及一个更坑的次生问题：重复

同一账号在两处的名字空白不同（`Angel Carmen` vs `AngelCarmen`），
按等号比较必然匹配失败 —— 实测每个号都多出一条重复，
比"不同步"更糟（用户看到两套并行账号，额度统计全乱）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import credential_store as cs  # noqa: E402
import pool  # noqa: E402
import serve  # noqa: E402


# ── YAML refs 跨行解析 ────────────────────────────────────────────────────

def test_跨行JSON被正确拼回(tmp_path, monkeypatch):
    """真实文件里 JSON 带中文昵称时会断行，续行缩进更深。

    早先按行独立解析：第一行 `json.loads` 失败被丢，
    续行里的 `","expires_at":"…"` 又被当成新 ref 名 ——
    实测多出 5 条垃圾键（`Carmen","expires_at"` / `账号","source"` …）。
    """
    path = tmp_path / ".credentials.yaml"
    path.write_text(
        "version: 1\n"
        "refs:\n"
        "  QODER_ACCOUNT_AAAA: '{\"access_token\":\"dt-1\",\"nickname\":\"Angel\n"
        "    Carmen\",\"expires_at\":\"2027-01-01T00:00:00Z\"}'\n"
        "  TRAE_ACCOUNT_BBBB: '{\"access_token\":\"tk-2\",\"uid\":\"u2\"}'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cs, "credentials_path", lambda: path)
    refs = cs.read_refs()

    assert set(refs) == {"QODER_ACCOUNT_AAAA", "TRAE_ACCOUNT_BBBB"}, refs
    assert refs["QODER_ACCOUNT_AAAA"]["access_token"] == "dt-1"
    assert refs["QODER_ACCOUNT_AAAA"]["nickname"] == "AngelCarmen"
    assert refs["TRAE_ACCOUNT_BBBB"]["uid"] == "u2"


def test_垃圾键不再产生(tmp_path, monkeypatch):
    """续行里的 `"键":` 不该被当成新的 ref 名。"""
    path = tmp_path / ".credentials.yaml"
    path.write_text(
        "refs:\n"
        "  ZCODE_ACCOUNT_CCCC: '{\"zcode_jwt\":\"jwt\",\"account_label\":\"ZCode\n"
        "    账号\",\"account_name\":\"ZCode\n"
        "    账号\",\"source\":\"import\"}'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cs, "credentials_path", lambda: path)
    refs = cs.read_refs()
    assert set(refs) == {"ZCODE_ACCOUNT_CCCC"}, refs
    assert refs["ZCODE_ACCOUNT_CCCC"]["source"] == "import"


def test_refs段结束于顶格键(tmp_path, monkeypatch):
    path = tmp_path / ".credentials.yaml"
    path.write_text(
        "refs:\n"
        "  TRAE_ACCOUNT_DDDD: '{\"access_token\":\"a\"}'\n"
        "other_section:\n"
        "  NOT_A_REF: '{\"access_token\":\"b\"}'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cs, "credentials_path", lambda: path)
    assert set(cs.read_refs()) == {"TRAE_ACCOUNT_DDDD"}


def test_文件不存在返回空(tmp_path, monkeypatch):
    monkeypatch.setattr(cs, "credentials_path", lambda: tmp_path / "nope.yaml")
    assert cs.read_refs() == {}


# ── 字段映射（各渠道的令牌字段名不同） ────────────────────────────────────

def test_zcode的令牌字段是zcode_jwt():
    """早先只认 `access_token` → zcode 返回 None → 导入静默跳过。"""
    conv = cs.to_pool_credential(
        "ZCODE_ACCOUNT_X",
        {"zcode_jwt": "jwt-value", "user_id": "u1", "account_name": "ZCode 账号"},
    )
    assert conv is not None
    assert conv["credential_meta"]["access_token"] == "jwt-value"
    assert conv["credential_meta"]["uid"] == "u1"


def test_trae用脱敏手机号当显示名():
    """`nickname` 是一串数字（`用户9768372159676`），手机号才认得出是谁。"""
    conv = cs.to_pool_credential(
        "TRAE_ACCOUNT_X",
        {"access_token": "t", "phone": "153******84",
         "nickname": "用户9768372159676", "uid": "1079091963108554"},
    )
    assert conv["credential_meta"]["user_name"] == "153******84"
    assert conv["credential_meta"]["uid"] == "1079091963108554"


def test_trae_credential_import_preserves_authorized_device_fields(monkeypatch):
    ref = "TRAE_ACCOUNT_TEST"
    payload = {"access_token": "TEST-AT", "uid": "test-uid",
               "machine_id": "original-machine", "device_id": "original-device"}
    monkeypatch.setattr(cs, "read_refs", lambda: {ref: payload})
    for converted in (cs.to_pool_credential(ref, payload), cs.load_credential(ref)):
        meta = converted["credential_meta"]
        assert meta["machine_id"] == payload["machine_id"]
        assert meta["device_id"] == payload["device_id"]
    without_device = {key: value for key, value in payload.items() if key != "device_id"}
    assert "device_id" not in cs.to_pool_credential(ref, without_device)["credential_meta"]


def test_codearts映射成aksk():
    conv = cs.to_pool_credential(
        "CODEARTS_ACCOUNT_X",
        {"access_key_id": "AK", "secret_access_key": "SK",
         "security_token": "ST", "refresh_token": "RT"},
    )
    assert conv["kind"] == "aksk"
    meta = conv["credential_meta"]
    assert meta["access_key_id"] == "AK"
    assert meta["refresh_token"] == "RT"


def test_认不出渠道前缀返回None():
    """不猜渠道：认不出就是认不出，不能瞎归类。"""
    assert cs.to_pool_credential("WHATEVER_ACCOUNT_X", {"access_token": "t"}) is None


# ── 名字归一化（防重复） ──────────────────────────────────────────────────

def test_归一化消除空白与大小写():
    assert serve._normalize_account_name("Angel Carmen") == "angelcarmen"
    assert serve._normalize_account_name("AngelCarmen") == "angelcarmen"
    assert serve._normalize_account_name("ZCode 账号") == "zcode账号"
    assert serve._normalize_account_name("ZCode账号") == "zcode账号"


def test_归一化处理全角与不换行空格():
    assert serve._normalize_account_name("A\u3000B") == "ab"
    assert serve._normalize_account_name("A\u00a0B") == "ab"


def test_persist按归一化名字去重(tmp_path, monkeypatch):
    """空白不同的同名账号不该堆成两条。"""
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    store = serve.Store(target)
    monkeypatch.setattr(serve, "STORE", store, raising=False)

    first = serve._persist(
        "qoder", {"access_token": "T1", "user_name": "Angel Carmen"}, base_url="")
    assert first.get("persisted")
    count_after_first = len(store.snapshot())

    second = serve._persist(
        "qoder", {"access_token": "T2", "user_name": "AngelCarmen"}, base_url="")
    assert second.get("persisted")
    assert len(store.snapshot()) == count_after_first, "同一个号被堆成了两条"
    # 后写的凭据要生效（用户重新登录后的 token 是新的）。
    assert store.snapshot()[0].credential_meta["access_token"] == "T2"


# ── 已存在账号的凭据更新（按 uid 认身份） ─────────────────────────────────

def _seed_store(tmp_path, monkeypatch, accounts: list[dict]) -> serve.Store:
    target = tmp_path / "state.json"
    target.write_text("{}", encoding="utf-8")
    store = serve.Store(target)
    for row in accounts:
        store.accounts.append(pool.from_dict([{
            "id": row["id"], "channel": row["channel"], "name": row["name"],
            "base_url": "", "api_key": "OLD", "models": [], "discovered": [],
            "credential_kind": "bearer",
            "credential_meta": row.get("meta") or {},
        }])[0])
    # `STORE` 是模块级变量（不是类属性），`monkeypatch.setattr` 默认要求它
    # **已经存在**；这里用 `raising=False` 显式允许新增，并在用例结束时自动还原。
    monkeypatch.setattr(serve, "STORE", store, raising=False)
    return store


def test_按uid认出同一个号并更新凭据(tmp_path, monkeypatch):
    """🔴 用户重新登录后昵称会变（`153******84` → `用户9768372159676`），
    但 `uid` 不变。只按名字匹配会当成新号，堆出重复。
    """
    store = _seed_store(tmp_path, monkeypatch, [{
        "id": "trae-old", "channel": "trae", "name": "153******84",
        "meta": {"access_token": "OLD", "uid": "1079091963108554"},
    }])
    fields = {
        "kind": "bearer", "api_key": "NEW",
        "credential_meta": {
            "access_token": "NEW", "uid": "1079091963108554",
            "user_name": "用户9768372159676", "xdpool_ref": "TRAE_ACCOUNT_NEW",
        },
    }
    updated = serve._refresh_account_credential(
        "trae", "用户9768372159676", "TRAE_ACCOUNT_NEW", fields)

    assert updated == 1
    assert len(store.snapshot()) == 1, "按 uid 应认出同一个号，不该新增"
    assert store.snapshot()[0].credential_meta["access_token"] == "NEW"


def test_uid不同时不覆盖另一个真实账号(tmp_path, monkeypatch):
    """同一人登录了两个不同号 —— 绝不能因为名字像就覆盖掉一个。"""
    store = _seed_store(tmp_path, monkeypatch, [{
        "id": "trae-a", "channel": "trae", "name": "153******84",
        "meta": {"access_token": "OLD", "uid": "UID-A"},
    }])
    fields = {
        "kind": "bearer", "api_key": "NEW",
        "credential_meta": {"access_token": "NEW", "uid": "UID-B",
                            "xdpool_ref": "TRAE_ACCOUNT_B"},
    }
    updated = serve._refresh_account_credential(
        "trae", "153******84", "TRAE_ACCOUNT_B", fields)

    assert updated == 0, "uid 不同的账号被误覆盖了"
    assert store.snapshot()[0].credential_meta["access_token"] == "OLD"


def test_按ref认出同一个号(tmp_path, monkeypatch):
    _seed_store(tmp_path, monkeypatch, [{
        "id": "x", "channel": "qoder", "name": "A",
        "meta": {"access_token": "OLD", "xdpool_ref": "QODER_ACCOUNT_X"},
    }])
    fields = {
        "kind": "bearer", "api_key": "NEW",
        "credential_meta": {"access_token": "NEW", "xdpool_ref": "QODER_ACCOUNT_X"},
    }
    assert serve._refresh_account_credential(
        "qoder", "完全不同的名字", "QODER_ACCOUNT_X", fields) == 1


# ── 孤儿标记 ──────────────────────────────────────────────────────────────

def test_对端已没有的ref被标为孤儿(tmp_path, monkeypatch):
    """用户在对端重新登录后，旧账号的 ref 就不在凭据库里了 —— 该标出来。"""
    _seed_store(tmp_path, monkeypatch, [{
        "id": "old", "channel": "codearts", "name": "codearts-782d7316",
        "meta": {"xdpool_ref": "CODEARTS_ACCOUNT_GONE"},
    }])
    monkeypatch.setattr(
        serve, "_remote_refs",
        lambda: frozenset({"CODEARTS_ACCOUNT_NEW"}),
    )
    data = serve.panel_data(serve.STORE.snapshot())
    item = data["channel_groups"][0]["items"][0]
    assert item["orphaned"] is True
    assert item["orphanReason"]


def test_凭据库为空时不做孤儿判断(tmp_path, monkeypatch):
    """🔴 读不到凭据库时不能把所有号都标成孤儿 —— 那是误报。"""
    _seed_store(tmp_path, monkeypatch, [{
        "id": "a", "channel": "trae", "name": "A",
        "meta": {"xdpool_ref": "TRAE_ACCOUNT_X"},
    }])
    monkeypatch.setattr(serve, "_remote_refs", lambda: frozenset())
    data = serve.panel_data(serve.STORE.snapshot())
    assert data["channel_groups"][0]["items"][0]["orphaned"] is False


# ── DSH_HOME 发现（2026-12-16） ──────────────────────────────────────────────

def test_dsh_home自动发现EAC真实环境(tmp_path, monkeypatch):
    """插件进程没有 DSH_HOME 时，要能找到 EAC 的 `dpx/dsh-environments/*/dsh-home`；
    此前默认 `~/.dsh` 没有 `.credentials.yaml`，同步永远读空。"""
    monkeypatch.delenv("DSH_HOME", raising=False)
    local = tmp_path / "LocalAppData"
    home = local / "Deepseek Harness EAC" / "dpx" / "dsh-environments" / "eac-beta" / "dsh-home"
    home.mkdir(parents=True)
    (home / ".credentials.yaml").write_text("version: 1\nrefs: {}\n", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(cs.Path, "home", classmethod(lambda cls: tmp_path / "nohome"))
    assert cs.dsh_home() == home


def test_dsh_home环境变量优先(tmp_path, monkeypatch):
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "custom-home"))
    assert cs.dsh_home() == tmp_path / "custom-home"
