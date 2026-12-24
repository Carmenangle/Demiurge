"""Opt-in, TLS-pinned LAN listener for the existing PC-side application."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app import config
from app.services import remote_gate

PORT = 38421
TTL = 180
STATE_KEY = "demiurge_lan_paired"
_INVITE_LIMIT = 4
_LANDING_PATHS = frozenset({"/pair/request", "/pair/collect"})


class PairingError(ValueError):
    pass


def paired(scope: Scope) -> bool:
    return bool(scope.get("state", {}).get(STATE_KEY))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _lan_host() -> str:
    addresses = lan_addresses()
    if not addresses:
        raise PairingError("没有找到可用的局域网 IPv4 地址")
    return addresses[0]


def lan_addresses() -> list[str]:
    # Resolve the machine's own addresses first. A full-tunnel VPN can own the
    # default route without owning the LAN where a phone will scan the QR.
    addresses: dict[str, None] = {}
    try:
        for entry in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            host = str(entry[4][0])
            if allowed_ip(host):
                addresses[host] = None
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))  # kernel route selection only, sends no packets
            host = str(probe.getsockname()[0])
        if allowed_ip(host):
            addresses[host] = None
    except OSError:
        pass
    return list(addresses)


def allowed_ip(host: str) -> bool:
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return any(address in ipaddress.IPv4Network(net) for net in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
    ))


class LanPairing:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.lock = threading.RLock()
        self.invite: dict[str, Any] = {}
        self.server: Any = None
        self.task: asyncio.Task[None] | None = None
        self.host = ""
        self.cert = ""

    @property
    def root(self) -> Path:
        return Path(config.DATA_DIR) / "lan_pairing"

    def _read(self) -> dict[str, Any]:
        try:
            state = json.loads((self.root / "devices.json").read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, state: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f".devices-{uuid4().hex}.tmp"
        try:
            tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.root / "devices.json")
        finally:
            tmp.unlink(missing_ok=True)

    def _certificate(self, host: str) -> tuple[Path, Path, str]:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        self.root.mkdir(parents=True, exist_ok=True)
        crt, key = self.root / f"{host}.pem", self.root / f"{host}.key"
        if crt.is_file() and key.is_file():
            cert = x509.load_pem_x509_certificate(crt.read_bytes())
            if cert.not_valid_after_utc > datetime.now(timezone.utc):
                return crt, key, base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()
        priv = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Demiurge LAN")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(priv.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address(host))]), False)
                .sign(priv, hashes.SHA256()))
        key.write_bytes(priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
        crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return crt, key, base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()

    def start(self, preferred_host: str = "") -> None:
        import uvicorn

        class SecondaryServer(uvicorn.Server):
            @contextmanager
            def capture_signals(self):
                yield

        with self.lock:
            if self.task and not self.task.done() and not self.server.should_exit:
                return
            if self.task and not self.task.done():
                raise PairingError("局域网服务正在停止，请稍后重试")
            host = preferred_host or _lan_host()
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                listener.bind((host, PORT))
                crt, key, cert = self._certificate(host)
                server = SecondaryServer(uvicorn.Config(
                    self, host=host, port=PORT, lifespan="off", access_log=False, log_config=None,
                    proxy_headers=False, ssl_certfile=str(crt), ssl_keyfile=str(key),
                    timeout_graceful_shutdown=2,
                ))
            except (ValueError, OSError) as exc:
                listener.close()
                raise PairingError("无法启动局域网服务，请检查网络和端口占用") from exc
            self.host, self.cert, self.server = host, cert, server
            # Same event loop: the app's existing async workers are not initialized twice.
            self.task = asyncio.create_task(server.serve(sockets=[listener]), name="demiurge-lan")

    def restore(self) -> None:
        state = self._read()
        if state.get("enabled"):
            host = state.get("host", "")
            if host and host not in lan_addresses():
                raise PairingError("已保存的局域网地址已变更，请重新配对")
            self.start(host)

    def stop(self, *, remember: bool = False) -> None:
        with self.lock:
            if self.server is not None:
                self.server.should_exit = True
            self.invite = {}
            if remember:
                self._write({**self._read(), "enabled": False})

    async def begin(self, host: str = "") -> dict[str, Any]:
        if host and host not in lan_addresses():
            raise PairingError("只能选择此电脑当前的局域网地址")
        with self.lock:
            task = self.task if host and host != self.host else None
            if task is not None and not task.done():
                self.stop()
        if task is not None:
            await asyncio.shield(task)
        self.start(host)
        with self.lock:
            self._write({**self._read(), "enabled": True, "host": self.host})
            code = secrets.token_urlsafe(24)
            expires = int(time.time()) + TTL
            self.invite = {"code": code, "expires": expires, "requests": {}}
            return {"qr": json.dumps({"v": 1, "url": f"https://{self.host}:{PORT}", "cert": self.cert, "code": code}, separators=(",", ":")),
                    "expires": expires}

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {"listening": bool(self.server and self.server.started and not self.server.should_exit),
                    "host": self.host,
                    "addresses": lan_addresses(),
                    "requests": [{"id": k, "name": v["name"]} for k, v in self.invite.get("requests", {}).items()
                                 if self.invite.get("expires", 0) > time.time() and not v.get("token")],
                    "devices": [{"id": k, "name": v["name"]} for k, v in self._read().get("devices", {}).items()]}

    def _live_invite(self) -> dict[str, Any]:
        if self.invite.get("expires", 0) <= time.time():
            raise PairingError("配对码已过期，请在电脑上重新生成")
        return self.invite["requests"]

    def request(self, code: str, name: str) -> dict[str, str]:
        with self.lock:
            pending = self._live_invite()
            if not hmac.compare_digest(_digest(code), _digest(self.invite["code"])):
                raise PairingError("配对码无效")
            if len(pending) >= _INVITE_LIMIT:
                raise PairingError("本轮配对申请已满，请重新生成二维码")
            ident, proof = uuid4().hex, secrets.token_urlsafe(32)
            pending[ident] = {"name": name.strip()[:48] or "Android 手机", "proof": _digest(proof)}
            return {"id": ident, "proof": proof}

    def approve(self, ident: str) -> None:
        with self.lock:
            pending = self._live_invite()
            item = pending.get(ident)
            if item is None or item.get("token"):
                raise PairingError("找不到这条待确认申请")
            token = secrets.token_urlsafe(32)
            self.invite["code"] = secrets.token_urlsafe(32)
            self.invite["requests"] = {ident: {**item, "token": token}}

    def collect(self, ident: str, proof: str) -> dict[str, str]:
        with self.lock:
            pending = self._live_invite()
            item = pending.get(ident)
            if not item or not hmac.compare_digest(item["proof"], _digest(proof)):
                raise PairingError("配对请求无效")
            token = item.get("token")
            if not token:
                return {"state": "pending"}
            if not item.get("delivered"):
                state = self._read()
                devices = state.setdefault("devices", {})
                devices[ident] = {"name": item["name"], "hash": _digest(token)}
                self._write(state)
                item["delivered"] = True
            return {"state": "approved", "token": token}

    def revoke(self, ident: str) -> None:
        with self.lock:
            state = self._read()
            state.get("devices", {}).pop(ident, None)
            self._write(state)
            self.invite.get("requests", {}).pop(ident, None)

    def _authorized(self, token: str) -> bool:
        if not token or len(token) > 128:
            return False
        digest = _digest(token)
        return any(hmac.compare_digest(row["hash"], digest)
                   for row in self._read().get("devices", {}).values())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        kind = scope["type"]
        if kind == "http" and path in _LANDING_PATHS and scope.get("method") == "POST":
            try:
                raw = bytearray()
                async for chunk in Request(scope, receive).stream():
                    raw.extend(chunk)
                    if len(raw) > 2048:
                        raise PairingError("配对数据过长")
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise PairingError("配对数据无效")
                data = (self.request(str(body.get("code", "")), str(body.get("name", "")))
                        if path == "/pair/request" else self.collect(str(body.get("id", "")), str(body.get("proof", ""))))
                response = JSONResponse(data, headers={"Cache-Control": "no-store"})
            except PairingError as exc:
                response = JSONResponse({"detail": str(exc)}, status_code=403)
            except (ValueError, UnicodeError):
                response = JSONResponse({"detail": "配对数据无效"}, status_code=400)
            await response(scope, receive, send)
            return
        allowed = path.startswith("/api/") and not path.startswith(("/api/pairing", "/api/mobile"))
        token = dict(scope.get("headers", [])).get(b"x-demiurge-token", b"").decode("latin-1")
        if allowed and self._authorized(token):
            # Keep the same gate for a paired caller even if the listener receives an unusual scope.
            if kind == "http":
                denied = remote_gate.verdict(
                    path, Request(scope).query_params.get("path"), token_enabled=True)
                if denied:
                    await JSONResponse({"detail": denied}, status_code=403)(scope, receive, send)
                    return
            state = dict(scope.get("state", {}))
            state[STATE_KEY] = True
            await self.app({**scope, "state": state}, receive, send)
        elif kind == "websocket":
            await send({"type": "websocket.close", "code": 4401})
        elif kind == "http":
            await JSONResponse({"detail": "设备未配对或授权已撤销"}, status_code=401)(scope, receive, send)
