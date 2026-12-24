"""Pairing over a real, pinned TLS listener, plus local-only management boundaries."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from fastapi import FastAPI, Request

from app import config
from app.routers import lan_pairing as controls
from app.routers import mobile_remote as mobile_api
from app.routers import user_state
from app.services import lan_pairing, local_auth, mobile_pairing, mobile_remote, repo_meta


def test_unknown_qr_is_not_an_arbitrary_http_target() -> None:
    for url in ("http://192.168.1.2:38421", "https://127.0.0.1:38421",
                "https://example.com:38421", "https://192.168.1.2:38421/path",
                "https://192.168.1.2:443"):
        with pytest.raises(lan_pairing.PairingError):
            mobile_pairing.parse_invite(json.dumps({
                "v": 1, "url": url, "cert": "bad", "code": "A" * 32,
            }))


def test_default_address_prefers_lan_adapter_over_vpn_default_route(monkeypatch) -> None:
    class VpnRoute:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def connect(self, address):
            pass

        def getsockname(self):
            return ("10.14.0.2", 12345)

    monkeypatch.setattr(lan_pairing.socket, "getaddrinfo", lambda *args: [
        (None, None, None, "", ("192.168.1.22", 0)),
        (None, None, None, "", ("10.14.0.2", 0)),
        (None, None, None, "", ("127.0.0.1", 0)),
    ])
    monkeypatch.setattr(lan_pairing.socket, "socket", lambda *args: VpnRoute())
    assert lan_pairing.lan_addresses() == ["192.168.1.22", "10.14.0.2"]
    assert lan_pairing._lan_host() == "192.168.1.22"


def test_tls_pair_approval_revocation_and_remote_proxy(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(repo_meta, "DATA_DIR", tmp_path)
    monkeypatch.setattr(lan_pairing, "_lan_host", lambda: "127.0.0.1")
    monkeypatch.setattr(lan_pairing, "lan_addresses", lambda: ["127.0.0.1"])
    monkeypatch.setattr(lan_pairing, "allowed_ip", lambda host: host == "127.0.0.1")
    # Tests run both simulated devices on loopback; production denies loopback QR addresses.
    monkeypatch.setattr(mobile_remote, "normalize_base_url", lambda url: url)
    pc = FastAPI()
    pc.include_router(controls.router, prefix="/api/pairing")
    pc.include_router(user_state.router, prefix="/api/user-state")
    original_settings = {
        "theme": "dark", "outputDir": str(tmp_path / "works"), "agentAccessMode": "approval",
        "hfToken": "fixture-secret", "chatModels": [
            {"id": "model", "baseUrl": "https://example.test/v1", "apiKey": "fixture-key"},
        ],
    }
    assert repo_meta.save_settings(original_settings)
    manager = lan_pairing.LanPairing(pc)
    pc.state.lan_pairing = manager
    local_auth.install(pc, "pc-local-token")

    @pc.get("/api/health")
    def health(request: Request):
        return {"paired": lan_pairing.paired(request.scope)}

    @pc.post("/api/mcp/test")
    def local_only_probe():
        return {"ok": True}

    mobile = FastAPI()
    mobile.include_router(mobile_api.router, prefix="/api/mobile")
    mobile.add_middleware(mobile_remote.RemoteProxyMiddleware)
    local_auth.install(mobile, "mobile-local-token")

    async def run() -> None:
        async with (httpx.AsyncClient(transport=httpx.ASGITransport(app=pc),
                                      base_url="http://127.0.0.1",
                                      headers={local_auth.HEADER_NAME: "pc-local-token"}) as desk,
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=mobile),
                                      base_url="http://127.0.0.1",
                                      headers={local_auth.HEADER_NAME: "mobile-local-token"}) as phone):
            assert not manager.status()["listening"]
            try:
                invalid = await desk.post("/api/pairing/invite", json={"host": "192.168.1.99"})
                assert invalid.status_code == 409 and not manager.status()["listening"]
                res = await desk.post("/api/pairing/invite", json={"host": "127.0.0.1"})
                assert res.status_code == 200
                qr = res.json()["qr"]
                data = json.loads(qr)
                assert set(data) == {"url", "cert", "v", "code"} and "pc-local-token" not in qr
                while not manager.status()["listening"]:
                    await asyncio.sleep(0.01)
                async with httpx.AsyncClient(verify=mobile_remote.pinned_context(data["cert"]),
                                             trust_env=False, base_url=data["url"]) as lan:
                    assert (await lan.get("/api/health")).status_code == 401
                    fake_code = json.dumps({**data, "code": "A" * 32})
                    assert (await phone.post("/api/mobile/pairing/request", json={"qr": fake_code})).status_code == 400
                    post = await phone.post("/api/mobile/pairing/request", json={"qr": qr, "name": "验收手机"})
                    assert post.status_code == 200
                    ticket = post.json()
                    result = await phone.post("/api/mobile/pairing/collect", json={"qr": qr, **ticket})
                    assert result.json() == {"state": "pending"} and not mobile_remote.load_config()["enabled"]
                    info = (await desk.get("/api/pairing/status")).json()
                    assert info["requests"] == [{"id": ticket["id"], "name": "验收手机"}]
                    assert (await lan.post("/api/pairing/approve", json={"id": ticket["id"]})).status_code == 401
                    assert (await desk.post("/api/pairing/approve", json={"id": ticket["id"]})).status_code == 200
                    result = await phone.post("/api/mobile/pairing/collect", json={"qr": qr, **ticket})
                    assert result.status_code == 200 and result.json()["state"] == "approved"
                    assert "token" not in result.json() and "token" not in result.json()["config"]
                    cfg = mobile_remote.load_config()
                    assert cfg["tls_cert"] == data["cert"] and cfg["token"] not in (manager.root / "devices.json").read_text()
                    assert (await phone.get("/api/health")).status_code == 404  # local shell health never proxied
                    assert (await mobile_remote.probe(base_url=cfg["base_url"], token=cfg["token"],
                                                      tls_cert=cfg["tls_cert"]))["reachable"]
                    assert not (await mobile_remote.probe(base_url=cfg["base_url"], token=cfg["token"]))["reachable"]
                    auth = {local_auth.HEADER_NAME: cfg["token"]}
                    assert (await lan.get("/api/health", headers=auth)).json() == {"paired": True}
                    assert (await lan.post("/api/comfyui/start", headers=auth)).status_code == 403
                    assert (await lan.get("/api/config/export", headers=auth)).status_code == 403
                    assert (await lan.post("/api/mcp/test", headers=auth)).status_code == 403
                    assert (await desk.post("/api/mcp/test")).json() == {"ok": True}
                    settings = (await phone.get("/api/user-state")).json()["settings"]
                    assert settings["outputDir"] == original_settings["outputDir"]
                    assert "hfToken" not in settings
                    assert settings["chatModels"] == [{"id": "model", "baseUrl": "https://example.test/v1"}]
                    edited = await phone.post("/api/user-state", json={"settings": {
                        "theme": "bright", "outputDir": str(tmp_path / "external"),
                        "agentAccessMode": "full", "hfToken": "replaced", "chatModels": [],
                    }})
                    assert edited.json()["ok"]
                    assert (await desk.get("/api/user-state")).json()["settings"] == {
                        **original_settings, "theme": "bright",
                    }
                    assert (await lan.get("/api/pairing/status", headers=auth)).status_code == 401
                    assert (await phone.post("/api/mobile/pairing/request", json={"qr": qr})).status_code == 400
                    assert (await desk.post("/api/pairing/revoke", json={"id": ticket["id"]})).status_code == 200
                    assert (await lan.get("/api/health", headers=auth)).status_code == 401
            finally:
                manager.stop()
                if manager.task is not None:
                    await asyncio.wait_for(manager.task, 5)

    asyncio.run(run())


def test_expired_qr_requires_new_code(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    manager = lan_pairing.LanPairing(FastAPI())
    manager.invite = {"code": "code", "requests": {}, "expires": time.time() - 1}
    with pytest.raises(lan_pairing.PairingError, match="过期"):
        manager.request("code", "手机")
