"""serve 层入池回归（P0-1 / P0-2 / P0-3）：登录结果必须真的落到 state.json。

## 为什么要做 HTTP 级测试而不是只测纯函数

P0-1 的缺陷链跨了三层：适配器 `done` → `_login_status` 取渠道 → `upsert_pool_account`
写盘。只测 `credentials.build_account_fields` 覆盖不到"渠道没登记"和"写盘失败仍报成功"
这两处，而它们正是当初丢数据的地方。

这里直接起一个真的 `ThreadingHTTPServer`（随机端口）跑 `serve.Handler`，用
`STORE` 指向临时目录，于是"重启后账号还在"这件事是真的读盘验证，不是内存假象。

## 三条纪律

1. **不联网**：适配器被 monkeypatch 掉，登录结果由测试构造。
2. **不落真凭据**：所有 token 都是 `TEST-` 前缀的假值。
3. **每条断言都对应一个"用户会受损"的失败**：掉了就是数据丢失或虚报成功。
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import serve  # noqa: E402
from trae_sender import build_headers  # noqa: E402


# ── 起服务 ────────────────────────────────────────────────────────────────

class _Client:
    """最小 HTTP 客户端（只走回环，不走系统代理）。"""

    def __init__(self, base: str):
        self.base = base

    def _open(self, path: str, body: dict | None = None, token: str = "") -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            f"{self.base}{path}", data=data,
            headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})},
            method="POST" if data is not None else "GET",
        )
        # 回环探测：显式禁用代理，否则 Clash 会把 127.0.0.1 也带走。
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def post(self, path: str, body: dict) -> tuple[int, dict]:
        return self._open(path, body, "test-admin")

    def get(self, path: str) -> tuple[int, dict]:
        return self._open(path, token="test-admin")


@pytest.fixture()
def server(tmp_path, monkeypatch):
    """临时 state.json + 真 HTTP 服务；退出时关服务、恢复全局。"""
    state_path = tmp_path / "state.json"
    store = serve.Store(state_path)
    # `STORE` 在 serve 里只有类型注解、由 `main()` 赋值，所以这里必须 raising=False
    # 才能把它注进去（并让 monkeypatch 在测试结束时把它删掉，不污染别的测试）。
    monkeypatch.setattr(serve, "STORE", store, raising=False)
    monkeypatch.setattr(serve, "ADMIN_KEY", "test-admin", raising=False)
    serve.LOGIN_CHANNEL.clear()
    serve._LOGIN_RECEIPTS.clear()
    serve._LOGIN_DEADLINES.clear()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    client = _Client(f"http://127.0.0.1:{httpd.server_address[1]}")
    try:
        yield client, state_path
    finally:
        httpd.shutdown()
        httpd.server_close()
        serve.LOGIN_CHANNEL.clear()
        serve._LOGIN_RECEIPTS.clear()
        serve._LOGIN_DEADLINES.clear()


def test_loopback_without_admin_key_cannot_read_or_manage_pool(server):
    client, _ = server
    assert client._open("/ready")[0] == 200
    assert client._open("/admin/gateway-key")[0] == 401
    assert client._open("/admin/panel-data")[0] == 401
    assert client._open("/admin/toggle-model", {"model": "test", "enabled": False})[0] == 401
    assert client.get("/admin/panel-data")[0] == 200
    assert client.get("/admin/gateway-key")[1]["key"] == serve.STORE.gw_key


def test_routing_policy_is_persisted_and_used_by_chat_http(server, monkeypatch):
    client, state_path = server
    state = json.loads(state_path.read_text(encoding="utf-8"))
    del state["routing_policy"]
    state_path.write_text(json.dumps(state), encoding="utf-8")
    store = serve.Store(state_path)
    monkeypatch.setattr(serve, "STORE", store)
    for ref in ("a", "b"):
        store.upsert(serve.pool.Account(
            ref, "openai", ref, "http://upstream.local", f"TEST-secret-{ref}", ["m"],
        ))

    path = "/admin/routing-policy"
    assert client.post(path, {})[1]["policy"]["strategy"] == "round_robin"
    status, body = client.post(path, {"policy": {"strategy": "weighted_round_robin", "weights": {"a": 3}}})
    assert status == 200 and body["ok"]
    assert "TEST-secret" not in json.dumps(body)
    assert serve.Store(state_path).routing_settings() == body
    assert not client.post(path, {"policy": {"max_credentials": True}})[1]["ok"]
    assert client.post(path, {})[1] == body

    class Response:
        def json(self):
            return {"choices": [{"message": {"content": "OK"}}]}

    attempts = []

    def sender(**kwargs):
        attempts.append(kwargs["account"].id)
        return Response()

    monkeypatch.setitem(serve.gateway.SENDERS, "openai", sender)
    for _ in range(8):
        assert client._open("/v1/chat/completions", {"model": "m"}, store.gw_key)[0] == 200
    assert attempts.count("a") == 6
    assert attempts.count("b") == 2

    def cannot_save():
        raise PermissionError("read-only")

    monkeypatch.setattr(store, "_save", cannot_save)
    assert client.post(path, {"policy": {"strategy": "fill_first"}})[0] == 500
    assert client.post(path, {})[1] == body


@pytest.mark.parametrize("automatic_starts", [True, False])
def test_manual_and_automatic_renewal_share_one_in_flight_per_account(server, monkeypatch, automatic_starts):
    client, state_path = server
    entered = threading.Event()
    release = threading.Event()
    seen = []
    now = time.time()
    account = serve.pool.Account("renew-race", "trae", "测试号", "http://upstream.local", "TEST-old")
    account.credential_meta = {"refresh_token": "TEST-old-refresh", "expires_at": now + 3600}
    serve.STORE.upsert(account)
    serve.credential_auto_refresh.reset_cooldown()

    def upstream(working):
        seen.append(working.credential_meta["refresh_token"])
        entered.set()
        assert release.wait(6)
        return {"ok": True, "kind": "refreshed", "updates": {
            "access_token": "TEST-new", "refresh_token": "TEST-new-refresh", "expires_at": now + 14 * 86400,
        }}

    monkeypatch.setattr(serve.credential_health, "refresh_credential", upstream)

    def manual():
        return client.post("/admin/refresh-credentials", {"account_id": account.id})[1]

    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(serve._auto_credential_refresh_once if automatic_starts else manual)
        try:
            assert entered.wait(4)
            if automatic_starts:
                busy = manual()
                assert (busy["refreshed"], busy["skipped"], busy["failed"]) == (0, 1, 0)
                assert busy["results"][0]["kind"] == "refresh-in-progress"
            else:
                assert serve._auto_credential_refresh_once()["checked"] == 0
        finally:
            release.set()
        winning_result = first.result(timeout=6)
    assert winning_result["renewed" if automatic_starts else "refreshed"] == 1
    assert seen == ["TEST-old-refresh"]
    assert serve.Store(state_path).snapshot()[0].api_key == "TEST-new"


def test_imported_trae_without_dsh_is_skipped_in_http_and_scheduled_refresh(server, monkeypatch):
    client, _ = server
    account = serve.pool.Account("dsh-missing", "trae", "测试托管号", "http://upstream.local", "TEST-local")
    account.credential_meta = {
        "xdpool_ref": "TRAE_ACCOUNT_TEST", "refresh_token": "TEST-owner-refresh", "expires_at": time.time() - 3600,
    }
    serve.STORE.upsert(account)
    monkeypatch.setattr(serve.credential_store, "read_refs", dict)
    monkeypatch.setattr(serve.credential_health, "_refresh_trae",
                        lambda _a: pytest.fail("共享凭据不能由手机或电脑本地轮换"))

    for selection in ({"account_id": account.id}, {}):
        status, result = client.post("/admin/refresh-credentials", selection)
        assert status == 200 and result["skipped"] == 1 and result["refreshed"] == 0
        assert result["results"][0]["kind"] == "owner-unavailable"
        assert "等待同步" in result["reason"]
    assert serve._auto_credential_refresh_once()["checked"] == 0
    assert account.api_key == "TEST-local"
    _, panel = client.get("/admin/panel-data")
    group = next(row for row in panel["channel_groups"] if row["channel"] == "trae")
    assert "等待同步" in group["items"][0]["hint"]


def _fake_adapter(monkeypatch, *, session: str, credential: dict, status: str = "done"):
    """把某个适配器替换成"一开始就 done 且带着凭据"的假实现。

    真实适配器要开浏览器/轮询上游，这里只关心 serve 拿到 done 之后的入池行为。
    """

    class Fake:
        @staticmethod
        def start_login(channel: str = "") -> dict:
            return {"session": session, "url": "", "status": "pending", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            if session_id != session:
                return {"status": "unknown", "error": "没有这个登录会话"}
            return {"status": status, "error": "", "account": credential, "url": ""}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "qoder", Fake)


def test_immediate_login_failure_preserves_real_provider_error(server, monkeypatch):
    client, _ = server

    class Failed:
        @staticmethod
        def start_login():
            return {"session": "failed-initially", "status": "failed", "url": "",
                    "error": "provider-error"}

        @staticmethod
        def drop_session(_):
            pass

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "trae", Failed)
    assert client.post("/admin/login/start", {"channel": "trae"})[1] == {
        "ok": False, "reason": "provider-error",
    }
    assert not serve.has_pending_login()


def test_android_refresh_claim_and_readback(server, monkeypatch):
    client, state = server
    monkeypatch.setattr(serve, "_EMBEDDED", True)
    a = serve.pool.new_account(channel="trae", name="可续期", base_url="", api_key="old-test", models=["test"])
    a.credential_meta = {"access_token": "old-test", "refresh_token": "refresh-test",
                         "device_id": "original-device", "machine_id": "original-machine"}
    a.cooldown_reason = "凭据无效（HTTP 401）"
    a.cooldown_until = 1e12
    serve.STORE.upsert(a)
    b = serve.pool.new_account(channel="trae", name="仅访问凭据", base_url="", api_key="test", models=["test"])
    serve.STORE.upsert(b)
    assert not any(x["action"] == "channel.refresh" for x in
                   serve._account_group("trae", [b], 0)["groupActions"])
    calls = []
    monkeypatch.setattr(serve.credential_health, "refresh_credential", lambda account: (
        calls.append(account.id) or {"ok": True, "kind": "refreshed", "updates": {"access_token": "new-test"}}))
    _, refresh = client.post("/admin/refresh-credentials", {"channel": "trae"})
    assert refresh["refreshed"] == 1 and refresh["skipped"] == 1 and calls == [a.id]
    assert any(row["kind"] == "no-refresh-token" and row["message"] for row in refresh["results"])
    assert "new-test" not in json.dumps(refresh)
    stored = next(x for x in serve.Store(state).snapshot() if x.id == a.id)
    assert stored.api_key == stored.credential_meta["access_token"] == "new-test"
    headers = build_headers(stored)
    assert headers["X-Device-Id"] == "original-device"
    assert headers["X-Machine-Id"] == "original-machine"
    assert not stored.cooldown_until
    monkeypatch.setattr(serve.quota, "claim_quota", lambda account: {"ok": True, "kind": "already"}
                        if account.id == b.id else {"ok": True, "kind": "claimed"})
    monkeypatch.setattr(serve.quota, "query_quota", lambda _: {"ok": True, "label": "100 积分"})
    _, claim = client.post("/admin/claim-quota", {"channel": "trae"})
    assert (claim["claimed"], claim["skipped"], claim["failed"]) == (1, 1, 0)
    assert next(x for x in serve.Store(state).snapshot() if x.id == a.id).quota_label == "100 积分"
    monkeypatch.setattr(serve.quota, "query_quota", lambda _: {"ok": True, "label": "120 积分"})
    _, single = client.post("/admin/account-claim", {"account_id": a.id})
    assert single["kind"] == "claimed"
    stored = next(x for x in serve.Store(state).snapshot() if x.id == a.id)
    assert stored.quota_label == "120 积分" and stored.quota_at > 0


def test_android_trae_login_requires_its_own_callback_then_can_claim(server, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    client, state = server
    monkeypatch.setattr(serve, "_EMBEDDED", True)
    foreground = threading.Event()
    monkeypatch.setattr(serve, "_mobile_login_network_ready", foreground.is_set)
    monkeypatch.setattr(serve.buddy_sender, "load_proxy_config", lambda: {"mode": "direct", "url": ""})
    writes = []
    upsert = serve.upsert_pool_account

    def record_write(channel, credential):
        writes.append(channel)
        return upsert(channel, credential)

    monkeypatch.setattr(serve, "upsert_pool_account", record_write)
    actions = {row["id"]: row.get("action") for group in serve.panel_data([])["login_channels"] for row in group["items"]}
    assert all(actions[channel] == "channel.login" for channel in ("workbuddy", "trae", "qoder", "qodercn", "raccoon"))
    monkeypatch.setattr(serve.quota, "claim_quota", lambda account: {"ok": account.channel == "trae", "kind": "already"})
    _status, started = client.post("/admin/login/start", {"channel": "trae"})
    assert started["ok"] is True
    login = urlsplit(started["url"])
    assert (login.scheme, login.hostname, login.path) == ("https", "www.trae.cn", "/login")
    login_params = parse_qs(login.query)
    assert login_params["login_platform"] == ["solo"]
    authorization_url = urlsplit(login_params["redirect_url"][0])
    assert (authorization_url.scheme, authorization_url.hostname, authorization_url.path) == (
        "https", "www.trae.cn", "/authorization",
    )
    authorization = parse_qs(authorization_url.query)
    device_id = authorization["device_id"][0]
    machine_id = authorization["machine_id"][0]
    assert re.fullmatch(r"[1-9][0-9]{14}", device_id)
    assert re.fullmatch(r"[0-9a-f]{64}", machine_id)
    assert authorization["x_device_id"] == [device_id]
    assert authorization["x_machine_id"] == [machine_id]
    assert authorization["login_trace_id"] == [(machine_id + device_id)[-16:]]
    callback = urlsplit(authorization["auth_callback_url"][0])
    assert (callback.scheme, callback.hostname, callback.path, callback.query) == (
        "http", "127.0.0.1", "/authorize", "",
    )
    params = {"userInfo": json.dumps({"UserID": "test-phone-id"}),
              "userJwt": json.dumps({"Token": "test-phone-account"})}
    callback_url = callback.geturl()
    trace = authorization["login_trace_id"][0]
    with requests.Session() as loopback:
        loopback.trust_env = False
        assert loopback.get(f"{callback_url}/extra", timeout=2).status_code == 404
        assert loopback.get(callback_url, params=params, timeout=2).status_code == 400
        assert loopback.get(callback_url, params={**params, "loginTraceID": "wrong"}, timeout=2).status_code == 400
        assert loopback.get(callback_url, params={"loginTraceID": trace}, timeout=2).status_code == 400
        _status, poll = client.get(f"/admin/login/status?session={started['session']}")
        assert poll["status"] == "pending"
        assert serve.Store(state).snapshot() == []
        reply = loopback.get(callback_url, params={**params, "loginTraceID": trace}, timeout=2)
    assert reply.status_code == 202
    assert "返回 Demiurge" in reply.text
    assert "test-phone-account" not in reply.text
    assert serve.Store(state).snapshot() == []
    assert client.get(f"/admin/login/status?session={started['session']}")[1]["status"] == "pending"
    foreground.set()
    for _ in range(40):
        rows = serve.Store(state).snapshot()  # No WebView polling required for persistence.
        if rows:
            break
        time.sleep(0.02)
    assert [row.channel for row in rows] == ["trae"]
    for _ in range(30):
        _status, poll = client.get(f"/admin/login/status?session={started['session']}")
        if poll["status"] != "pending":
            break
        time.sleep(0.02)
    assert poll["persisted"] is True
    assert "test-phone-account" not in json.dumps(poll)
    assert writes == ["trae"]
    headers = build_headers(rows[0])
    assert headers["X-Device-Id"] == authorization["device_id"][0]
    assert headers["X-Machine-Id"] == authorization["machine_id"][0]
    assert authorization["device_id"][0] not in json.dumps(poll)
    assert client.post("/admin/account-claim", {"account_id": rows[0].id})[1]["kind"] == "already"


def test_desktop_trae_reauthorization_updates_existing_uid(server, monkeypatch):
    from urllib.parse import parse_qs, urlencode, urlsplit

    client, state = server
    monkeypatch.setattr(serve, "_EMBEDDED", False)
    account = serve.pool.new_account(channel="trae", name="手机尾号账号", base_url="",
                                     api_key="TEST-OLD", models=["kept-model"], priority=7)
    account.credential_meta = {"uid": "test-uid", "access_token": "TEST-OLD"}
    serve.STORE.upsert(account)
    calls = []
    def exchange(_session, _url, *, json, **_kwargs):
        calls.append(json)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"Result":{"Token":"TEST-NEW","RefreshToken":"TEST-RT","ScreenName":"New Name"}}'
        return response

    monkeypatch.setattr(requests.Session, "post", exchange)
    _, started = client.post("/admin/login/start", {"channel": "trae"})
    authorization = parse_qs(urlsplit(started["url"]).query)
    monkeypatch.setattr("trae_sender.fetch_trae_userinfo", lambda _token: {"ok": True, "uid": "test-uid"})
    payload = urlencode({"isRedirect": "true", "scope": "solo", "refreshToken": "TEST-RT",
                         "loginTraceID": authorization["login_trace_id"][0]})
    with requests.Session() as loopback:
        loopback.trust_env = False
        reply = loopback.get(f"{authorization['auth_callback_url'][0]}?{payload}", timeout=2)
    assert calls[0]["UserID"] == ""
    assert reply.status_code == 200
    assert "已加入账号池" in reply.text
    assert "TEST-RT" not in reply.text and "test-uid" not in reply.text
    for _ in range(30):
        _, poll = client.get(f"/admin/login/status?session={started['session']}")
        if poll["status"] != "pending":
            break
        time.sleep(0.02)

    assert poll["persisted"] is True
    saved, = serve.Store(state).snapshot()
    assert (saved.id, saved.name, saved.models, saved.priority) == (account.id, account.name, ["kept-model"], 7)
    assert saved.credential_meta["uid"] == "test-uid"
    assert saved.api_key == "TEST-NEW"
    headers = build_headers(saved)
    assert headers["X-Device-Id"] == authorization["device_id"][0]
    assert headers["X-Machine-Id"] == authorization["machine_id"][0]


def test_trae_callback_reports_failed_token_exchange_to_browser_and_panel(server, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    client, state = server
    monkeypatch.setattr(serve, "_EMBEDDED", False)

    def reject(*_args, **_kwargs):
        response = requests.Response()
        response.status_code = 401
        response._content = b'{"detail":"TEST-RT rejected"}'
        return response

    monkeypatch.setattr(requests.Session, "post", reject)
    _, started = client.post("/admin/login/start", {"channel": "trae"})
    authorization = parse_qs(urlsplit(started["url"]).query)
    with requests.Session() as loopback:
        loopback.trust_env = False
        reply = loopback.get(authorization["auth_callback_url"][0], params={
            "refreshToken": "TEST-RT", "loginTraceID": authorization["login_trace_id"][0],
        }, timeout=2)
    assert reply.status_code == 502
    assert "ExchangeToken 失败（HTTP 401）" in reply.text
    assert "TEST-RT" not in reply.text
    _, poll = client.get(f"/admin/login/status?session={started['session']}")
    assert poll["status"] == "failed"
    assert "TEST-RT" not in json.dumps(poll)
    assert serve.Store(state).snapshot() == []


def test_trae_same_display_name_keeps_distinct_uid_credentials(server):
    _, state = server
    for uid in ("first-uid", "second-uid"):
        assert serve.upsert_pool_account("trae", {
            "access_token": f"TEST-{uid}", "uid": uid, "user_name": "同一个昵称",
        })["persisted"]

    saved = serve.Store(state).snapshot()
    assert {row.credential_meta["uid"]: row.api_key for row in saved} == {
        "first-uid": "TEST-first-uid", "second-uid": "TEST-second-uid",
    }


def test_android_claim_all_uses_the_desktop_quota_matrix(server, monkeypatch):
    client, _state = server
    monkeypatch.setattr(serve, "_EMBEDDED", True)
    channels = ("lobsterai", "loomy", "raccoon", "codearts", "zcode")
    for channel in channels:
        serve.STORE.upsert(serve.pool.new_account(channel=channel, name=channel, base_url="", api_key="test", models=[]))
    for name in ("claim_lobsterai", "claim_loomy", "claim_raccoon", "claim_codearts"):
        monkeypatch.setattr("checkin." + name, lambda _account: {"ok": True, "kind": "already"})
    _, report = client.post("/admin/claim-quota", {})
    assert report["failed"] == 0 and report["skipped"] == 5
    assert {r["channel"]: r["kind"] for r in report["results"]} == {
        "lobsterai": "already", "loomy": "already", "raccoon": "already", "codearts": "already", "zcode": "unsupported",
    }


@pytest.mark.parametrize("android", [False, True])
def test_disable_then_enable_one_updates_both_public_model_lists(server, monkeypatch, android):
    client, _ = server
    monkeypatch.setattr(serve, "_EMBEDDED", android)
    serve.STORE.upsert(serve.pool.new_account(channel="trae", name="test", base_url="", api_key="fixture",
                                             models=["keep", "hide"]))
    key = serve.STORE.gw_key
    assert client.post("/admin/models/disable-all", {"channel": "trae"})[1]["ok"]
    assert client._open("/v1/models", token=key)[1]["data"] == []
    assert client._open("/channels", token=key)[1]["channels"] == []
    assert client.post("/admin/toggle-model", {"model": "keep", "enabled": True})[1]["ok"]
    assert [row["id"] for row in client._open("/v1/models", token=key)[1]["data"]] == ["keep"]
    assert client._open("/channels", token=key)[1]["channels"][0]["models"] == ["keep"]


def test_same_model_is_listed_under_both_channels_with_distinct_ids(server, monkeypatch):
    client, _ = server
    monkeypatch.setattr(serve, "_EMBEDDED", True)
    for channel in ("trae", "workbuddy"):
        serve.STORE.upsert(serve.pool.new_account(channel=channel, name=channel, base_url="",
                                                 api_key="fixture", models=["shared"]))
    key = serve.STORE.gw_key
    flat = client._open("/v1/models", token=key)[1]["data"]
    grouped = client._open("/channels", token=key)[1]["channels"]
    expected = {"trae": "freepool/trae/shared", "workbuddy": "freepool/workbuddy/shared"}
    assert {row["channel"]: row["id"] for row in flat} == expected
    assert {row["id"]: row["models"][0] for row in grouped} == expected
    assert all(row["model_labels"] == ["shared"] for row in grouped)


@pytest.mark.parametrize("channel", ["buddy", "workbuddy", "minimax", "qoder", "qodercn"])
def test_android_login_persists_then_claims_without_exposing_credentials(server, monkeypatch, channel):
    client, state = server
    monkeypatch.setattr(serve, "_EMBEDDED", True)
    _fake_adapter(monkeypatch, session="mobile-session", credential={
        "access_token": "test-local-provider-token", "user_name": "本机测试号", "models": ["mobile-model"],
    })
    monkeypatch.setitem(serve.LOGIN_ADAPTERS, channel, serve.LOGIN_ADAPTERS["qoder"])
    calls = []
    monkeypatch.setattr(serve.quota, "claim_quota",
                        lambda account: calls.append(account.channel) or {"ok": True, "kind": "already"})

    assert client.post("/admin/login/start", {"channel": "doubao"})[1]["ok"] is False
    assert client.post("/admin/login/start", {"channel": channel})[1]["ok"] is True
    assert serve.has_pending_login()
    _, login = client.get("/admin/login/status?session=mobile-session")
    assert login["persisted"] is True
    assert client.get("/admin/login/status?session=mobile-session")[1] == login
    assert not serve.has_pending_login()
    supports_chat = channel not in ("qoder", "qodercn")
    assert login["account"]["chat_ready"] == supports_chat
    assert "test-local-provider-token" not in json.dumps(login)
    assert serve.Store(state).snapshot()[0].channel == channel
    assert client.post("/admin/claim-quota", {"channel": channel})[1]["skipped"] == 1
    assert calls == [channel]
    _, models = client._open("/v1/models", token=serve.STORE.gw_key)
    ids = [model["id"] for model in models["data"]]
    assert ("mobile-model" in ids) == supports_chat

    if not supports_chat:
        # An old saved model ID must not bypass the native-wasm exclusion.
        code, _ = client._open("/v1/chat/completions", {"model": "mobile-model"}, token=serve.STORE.gw_key)
        assert code in (404, 503)
    else:
        class Response:
            def iter_lines(self, **_kwargs):
                if channel == "minimax":
                    return iter([
                        b'event: content_block_delta',
                        b'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"mobile ok"}}',
                        b'event: message_stop', b'data: {"type":"message_stop"}',
                    ])
                return iter([
                    b'data: {"choices":[{"delta":{"content":"mobile ok"},"index":0}]}',
                    b'data: [DONE]',
                ])

            def close(self):
                pass

        monkeypatch.setitem(serve.gateway.SENDERS, serve.gateway.CHANNEL_PROTOCOLS[channel],
                            lambda **kwargs: Response())
        code, reply = client._open("/v1/chat/completions",
                                  {"model": "mobile-model", "messages": [{"role": "user", "content": "test"}]},
                                  token=serve.STORE.gw_key)
        assert code == 200, reply
        assert reply["choices"][0]["message"]["content"] == "mobile ok"


# ── P0-1：登录必须真的入池 ────────────────────────────────────────────────

def test_bearer登录结果落盘并可重读(server, monkeypatch):
    """🔴 P0-1 主回归：Qoder（bearer）done 后账号必须在 state.json 里。"""
    client, state_path = server
    credential = {"access_token": "TEST-AT", "refresh_token": "TEST-RT", "user_name": "测试号"}
    _fake_adapter(monkeypatch, session="sess-q", credential=credential)

    status, started = client.post("/admin/login/start", {"channel": "qoder"})
    assert status == 200 and started["ok"] is True
    # 启动时必须登记渠道，否则 done 时不知道该写进哪个池子（P0-1 的根因）。
    assert serve.LOGIN_CHANNEL[started["session"]] == "qoder"

    status, done = client.get(f"/admin/login/status?session={started['session']}")
    assert status == 200
    assert done["status"] == "done"
    assert done["persisted"] is True, "只有真写进 STORE 才允许报 done"

    # 重新读盘：模拟插件重启（这才是"账号真的存下来了"的证据）。
    reopened = serve.Store(state_path)
    saved = [a for a in reopened.snapshot() if a.channel == "qoder"]
    assert len(saved) == 1, f"非 CodeArts 登录结果必须入池，实际号池：{reopened.snapshot()}"
    assert saved[0].api_key == "TEST-AT"
    assert saved[0].credential_kind == "bearer"
    # refresh_token 不能因为只存主 key 就蒸发（过期就废号）。
    assert saved[0].credential_meta["refresh_token"] == "TEST-RT"


def test_done响应不回显凭据(server, monkeypatch):
    client, _ = server
    _fake_adapter(monkeypatch, session="sess-secret", credential={
        "access_token": "TEST-SECRET-AT", "refresh_token": "TEST-SECRET-RT",
        "user_name": "谁",
    })
    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    _, done = client.get(f"/admin/login/status?session={started['session']}")
    blob = json.dumps(done, ensure_ascii=False)
    assert "TEST-SECRET-AT" not in blob
    assert "TEST-SECRET-RT" not in blob


def test_入池成功后面板立刻能看到(server, monkeypatch):
    """用户看到"登录成功"的同时，面板统计也必须已经变了——不能延迟到下次启动。"""
    client, _ = server
    _fake_adapter(monkeypatch, session="sess-p", credential={
        "access_token": "TEST-AT", "user_name": "面板号",
    })
    _, before = client.get("/admin/panel-data")
    assert before["summary"]["accounts"] == 0

    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    client.get(f"/admin/login/status?session={started['session']}")

    _, after = client.get("/admin/panel-data")
    assert after["summary"]["accounts"] == 1


def test_凭据不可用时拒绝报成功(server, monkeypatch):
    """🔴 "登录失败"要好过"假成功"：拿不到可用凭据时必须报 failed。"""
    client, state_path = server
    # 适配器 done 但返回的凭据里没有任何可识别字段。
    _fake_adapter(monkeypatch, session="sess-bad", credential={"weird_field": "x"})

    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    _, done = client.get(f"/admin/login/status?session={started['session']}")

    assert done["ok"] is False
    assert done["status"] == "failed"
    assert "未入池" in done["reason"]
    assert serve.Store(state_path).snapshot() == []


def test_会话没登记渠道时拒绝报成功(server, monkeypatch):
    """渠道登记缺失属于内部错误，宁可报失败也不能"存了但不知道存哪"。"""
    client, state_path = server
    _fake_adapter(monkeypatch, session="sess-orphan", credential={"access_token": "TEST-AT"})
    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    # 模拟登记丢失（进程重启/被清）。
    serve.LOGIN_CHANNEL.pop(started["session"], None)

    _, done = client.get(f"/admin/login/status?session={started['session']}")
    assert done["ok"] is False and done["status"] == "failed"
    assert serve.Store(state_path).snapshot() == []


def test_重复登录同一账号是更新不是堆条目(server, monkeypatch):
    client, state_path = server
    for token in ("TEST-AT-1", "TEST-AT-2"):
        session = f"sess-{token}"
        _fake_adapter(monkeypatch, session=session,
                      credential={"access_token": token, "user_name": "同名号"})
        _, started = client.post("/admin/login/start", {"channel": "qoder"})
        client.get(f"/admin/login/status?session={started['session']}")

    saved = [a for a in serve.Store(state_path).snapshot() if a.channel == "qoder"]
    assert len(saved) == 1, "同渠道同名账号应更新凭据，不该堆成两条"
    assert saved[0].api_key == "TEST-AT-2"


# ── P0-2：Raccoon 两步短信 ────────────────────────────────────────────────

def test_短信两步必须能提交手机号(server, monkeypatch):
    """P0-2：need_phone 时插件必须有承接端点，否则前端只能轮询到超时。"""
    client, _ = server
    calls: list[tuple] = []

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-1", "status": "need_phone",
                    "url": "https://example.invalid", "error": ""}

        @staticmethod
        def submit_phone(session_id: str, phone: str, captcha_param: str = "") -> dict:
            calls.append(("phone", session_id, phone))
            return {"session": session_id, "status": "need_code", "url": "", "error": ""}

        @staticmethod
        def submit_code(session_id: str, sms_code: str) -> dict:
            calls.append(("code", session_id, sms_code))
            return {"session": session_id, "status": "done", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "need_code", "error": "", "account": None,
                    "url": "", "masked_phone": "138****5678"}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)

    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    assert started["status"] == "need_phone"

    status, sent = client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678",
    })
    assert status == 200 and sent["ok"] is True
    assert sent["status"] == "need_code"
    assert calls == [("phone", "sms-1", "13812345678")]
    # 打码手机号要能回给前端显示"已发送至 …"。
    assert sent["masked_phone"] == "138****5678"


def test_短信提交验证码后入池(server, monkeypatch):
    client, state_path = server
    monkeypatch.setattr(serve, "_EMBEDDED", True)

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-2", "status": "need_phone", "url": "", "error": ""}

        @staticmethod
        def submit_phone(session_id: str, phone: str, captcha_param: str = "") -> dict:
            return {"session": session_id, "status": "need_code", "url": "", "error": ""}

        @staticmethod
        def submit_code(session_id: str, sms_code: str) -> dict:
            return {"session": session_id, "status": "done", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "done", "error": "", "masked_phone": "",
                    "url": "", "account": {"access_token": "TEST-SMS-AT",
                                           "user_name": "Raccoon 5678"}}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)

    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678"})
    _, done = client.post("/admin/login/step", {
        "session": started["session"], "step": "code", "code": "123456"})

    assert done["ok"] is True and done["status"] == "done"
    saved = [a for a in serve.Store(state_path).snapshot() if a.channel == "raccoon"]
    assert len(saved) == 1 and saved[0].api_key == "TEST-SMS-AT"


def test_短信提交失败原话透出(server, monkeypatch):
    client, state_path = server

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-3", "status": "need_phone", "url": "", "error": ""}

        @staticmethod
        def submit_phone(session_id: str, phone: str, captcha_param: str = "") -> dict:
            return {"session": session_id, "status": "failed", "url": "",
                    "error": "验证码错误"}

        @staticmethod
        def submit_code(session_id: str, sms_code: str) -> dict:
            return {"session": session_id, "status": "failed", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "failed", "error": "验证码错误", "account": None, "url": ""}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)
    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    _, failed = client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678"})

    assert failed["ok"] is False
    assert "验证码错误" in failed["reason"]
    assert serve.Store(state_path).snapshot() == []


def test_非短信渠道拒绝手机号提交(server, monkeypatch):
    """其它渠道给了手机号也没处用，必须直接说清而不是假装受理。"""
    client, _ = server
    _fake_adapter(monkeypatch, session="sess-q", credential={"access_token": "TEST-AT"})
    _, started = client.post("/admin/login/start", {"channel": "qoder"})
    _, rejected = client.post("/admin/login/step", {
        "session": started["session"], "step": "phone", "phone": "13812345678"})
    assert rejected["ok"] is False
    assert "不需要手机号" in rejected["reason"]


def test_短信步骤缺参数报错(server, monkeypatch):
    client, _ = server

    class Fake:
        @staticmethod
        def start_login(channel: str = "raccoon", phone: str = "", captcha_param: str = "") -> dict:
            return {"session": "sms-4", "status": "need_phone", "url": "", "error": ""}

        @staticmethod
        def login_status(session_id: str) -> dict:
            return {"status": "need_phone", "error": "", "account": None, "url": ""}

        @staticmethod
        def drop_session(session_id: str) -> None:
            return None

    monkeypatch.setitem(serve.LOGIN_ADAPTERS, "raccoon", Fake)
    _, started = client.post("/admin/login/start", {"channel": "raccoon"})
    _, empty = client.post("/admin/login/step",
                           {"session": started["session"], "step": "phone", "phone": ""})
    assert empty["ok"] is False and "手机号" in empty["reason"]


# ── P0-3：粘贴渠道规格必须随面板下发 ──────────────────────────────────────

def test_面板数据带粘贴渠道规格(server):
    """P0-3：前端弹窗要的 kind/hint/login_page 必须能从面板数据里拿到。"""
    client, _ = server
    _, data = client.get("/admin/panel-data")
    specs = data.get("paste_channels")
    assert isinstance(specs, list) and len(specs) == 9
    by_id = {item["id"]: item for item in specs}
    assert by_id["baizhi"]["kind"] == "apikey"
    assert by_id["accio"]["kind"] == "cookie"
    for item in specs:
        # 弹窗靠这两个字段指引用户，缺了用户只能瞎猜。
        assert item["hint"] and item["login_page"].startswith("https://"), item["id"]
        # 规格本身不能带出任何凭据内容。
        assert "cookie_header" not in json.dumps(item)


def test_粘贴成功后如实说明不可聊天(server):
    """P1-2 口径：保存成功 ≠ 可聊天，响应必须带上 chat_ready=False 与原因。"""
    client, state_path = server
    _, result = client.post("/admin/login/paste", {
        "channel": "accio", "payload": "sid=TEST-SID; uid=1",
    })
    assert result["ok"] is True
    assert result["chat_ready"] is False
    assert result["note"], "不可聊天时必须给出原因"
    saved = [a for a in serve.Store(state_path).snapshot() if a.channel == "accio"]
    assert len(saved) == 1 and saved[0].credential_kind == "cookie"
