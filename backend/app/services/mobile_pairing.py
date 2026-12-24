"""Exchange the scanned one-use invitation over pinned TLS, then save normal remote config."""
from __future__ import annotations

import json
import re
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.services import lan_pairing, mobile_remote


@dataclass(frozen=True)
class Invite:
    url: str
    cert: str
    code: str


def parse_invite(raw: str) -> Invite:
    if len(raw) > 2048:
        raise lan_pairing.PairingError("不是有效的 Demiurge 配对二维码")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("v") != 1:
            raise ValueError
        url, cert, code = (data.get(k) for k in ("url", "cert", "code"))
        if not all(isinstance(x, str) for x in (url, cert, code)):
            raise ValueError
        assert isinstance(url, str) and isinstance(cert, str) and isinstance(code, str)
        target = urlsplit(url)
        if (target.scheme != "https" or not lan_pairing.allowed_ip(target.hostname or "")
                or target.port != lan_pairing.PORT or target.username or target.password
                or target.path or target.fragment or target.query
                or not re.fullmatch(r"[\w-]{32}", code, re.ASCII)):
            raise ValueError
        mobile_remote.pinned_context(cert)
        return Invite(url=url, cert=cert, code=code)
    except (ValueError, ssl.SSLError) as exc:
        raise lan_pairing.PairingError("不是有效的 Demiurge 配对二维码") from exc


async def _exchange(invite: Invite, phase: str, payload: dict):
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False,
                                     verify=mobile_remote.pinned_context(invite.cert)) as client:
            response = await client.post(f"{invite.url}/pair/{phase}", json=payload)
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError
    except (httpx.HTTPError, ValueError) as exc:
        raise lan_pairing.PairingError("无法验证或连接电脑，请检查同一网络和电脑防火墙") from exc
    if not response.is_success:
        raise lan_pairing.PairingError(str(body.get("detail", "电脑拒绝了配对"))[:160])
    return body


async def apply(raw: str, name: str):
    invite = parse_invite(raw)
    return await _exchange(invite, "request", {"code": invite.code, "name": name[:48]})


async def collect(raw: str, ident: str, proof: str):
    invite = parse_invite(raw)
    result = await _exchange(invite, "collect", {"id": ident, "proof": proof})
    if result.get("state") != "approved":
        return {"state": "pending"}
    token = result.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[\w-]{43}", token, re.ASCII):
        raise lan_pairing.PairingError("电脑返回了无效设备令牌")
    cfg = mobile_remote.save_config(base_url=invite.url, token=token, enabled=True, tls_cert=invite.cert)
    return {"state": "approved", "config": mobile_remote.public_config(cfg)}
