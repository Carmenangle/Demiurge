"""Raccoon（商汤小浣熊）登录适配器：短信验证码登录（v0.13）。

**协议来源**：照 DSH 的 `dsh-xdpool`（`vendor/channel-pack/pack.js` 的 `raccoon.ts`：
`sendRaccoonSmsCode` / `loginRaccoonWithSmsCode` / `encryptRaccoonPhone`）。

## 流程（两段，中间要用户填验证码）

```
1. POST {apiBase}{authPrefix}/send_sms
     { captcha_param, nation_code: "86", phone: <加密串> }
   → 手机收到 6 位验证码

2. POST {apiBase}{authPrefix}/login_with_sms
     { nation_code: "86", phone: <加密串>, sms_code: "123456" }
   → { access_token, refresh_token, ... }
```

## 手机号是加密传输的

```
key   = "senseraccoon2023"（16 字节，AES-128）
iv    = 随机 16 字节
密文  = base64(iv || AES-128-CFB(key, iv, phone))
```

**`iv` 拼在密文前面**——这是格式的一部分，少拼或顺序错了服务端直接解不出号码。
必须用 `setAutoPadding(false)`，否则长度对不上。

## 为什么不做扫码

原实现另有微信扫码通道（`pollRaccoonQrLogin` + 本机 HTML 页），那条需要渲染页面、
在前端 JS 里轮询并换图。短信这条是纯 API，更适合本插件——**功能等价，路径更短**。

## 边界

- 短信验证码是**一次性**的，且有时效；插件只负责转发，不缓存。
- `captcha_param`（滑块验证）由官方页面产生，本适配器接受空值——若上游要求，
  失败原因会原样透给用户。
"""
from __future__ import annotations

import base64
import secrets
import threading
from typing import Any

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

#: CFB 在 cryptography 49 起从 `primitives` 挪到了 `decrepit`；两处都试，避免跟着版本坏。
try:  # pragma: no cover - 取决于安装的 cryptography 版本
    from cryptography.hazmat.decrepit.ciphers.modes import CFB
except ImportError:  # pragma: no cover
    from cryptography.hazmat.primitives.ciphers.modes import CFB

PRODUCT: dict[str, str] = {
    "api_base": "https://xiaohuanxiong.com",
    "auth_prefix": "/api/web/points/v1",
    "label": "Raccoon",
}

#: AES-128 密钥（16 字节）。原实现里是明文常量。
PHONE_CIPHER_SECRET = b"senseraccoon2023"
SEND_SMS_PATH = "/send_sms"
LOGIN_SMS_PATH = "/login_with_sms"

REQUEST_TIMEOUT = 30
NATION_CODE = "86"


class LoginError(Exception):
    """登录失败。`message` 直接给用户看。"""


def encrypt_phone(phone: str, iv: bytes | None = None) -> str:
    """`base64(iv || AES-128-CFB(phone))`。

    🔴 `setAutoPadding(False)`：手机号是 11 位，不是 16 的倍数，
    带 padding 会让密文多出字节，服务端解出来就多几个字符。
    """
    nonce = iv if iv is not None else secrets.token_bytes(16)
    cipher = Cipher(algorithms.AES(PHONE_CIPHER_SECRET), CFB(nonce))
    encryptor = cipher.encryptor()
    ciphertext = encryptor.update(phone.encode("utf-8")) + encryptor.finalize()
    return base64.b64encode(nonce + ciphertext).decode("ascii")


def decrypt_phone(blob: str) -> str:
    """反向解析（**只用于测试与自检**，产品路径不需要）。"""
    raw = base64.b64decode(blob)
    nonce, ciphertext = raw[:16], raw[16:]
    cipher = Cipher(algorithms.AES(PHONE_CIPHER_SECRET), CFB(nonce))
    decryptor = cipher.decryptor()
    return (decryptor.update(ciphertext) + decryptor.finalize()).decode("utf-8")


def validate_phone(phone: str) -> str:
    cleaned = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(cleaned) != 11 or not cleaned.startswith("1") or cleaned[1] not in "3456789":
        raise LoginError("请填写有效的 11 位手机号")
    return cleaned


def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
    """统一请求：Raccoon 的响应是 `{code, msg, data}` 信封。"""
    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            f"{PRODUCT['api_base']}{PRODUCT['auth_prefix']}{path}",
            json=body,
            headers={"Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise LoginError(f"连接 Raccoon 失败：{exc}") from exc
    finally:
        session.close()
    if response.status_code >= 400:
        raise LoginError(f"请求失败（HTTP {response.status_code}）：{response.text[:200]}")
    try:
        envelope = response.json()
    except ValueError as exc:
        raise LoginError(f"响应不是 JSON：{response.text[:200]}") from exc
    if not isinstance(envelope, dict):
        raise LoginError("响应格式不对")
    return envelope


def send_sms(phone: str, captcha_param: str = "") -> None:
    """发验证码。上游 code != 0 时把原话透给用户。"""
    cleaned = validate_phone(phone)
    envelope = _post(SEND_SMS_PATH, {
        "captcha_param": captcha_param,
        "nation_code": NATION_CODE,
        "phone": encrypt_phone(cleaned),
    })
    code = envelope.get("code")
    if code != 0:
        message = str(envelope.get("msg") or envelope.get("message") or "下发失败")
        if code == 100006:
            raise LoginError("图形验证码校验失败，请重新完成滑块验证后再试")
        raise LoginError(f"下发验证码失败：{message}")


def login_with_sms(phone: str, sms_code: str) -> dict[str, Any]:
    """用验证码换凭据。"""
    cleaned = validate_phone(phone)
    code = "".join(ch for ch in (sms_code or "") if ch.isdigit())
    if len(code) < 4:
        raise LoginError("请填写短信验证码")
    envelope = _post(LOGIN_SMS_PATH, {
        "nation_code": NATION_CODE,
        "phone": encrypt_phone(cleaned),
        "sms_code": code,
    })
    if envelope.get("code") != 0:
        raise LoginError(
            f"短信登录失败：{envelope.get('msg') or envelope.get('message') or '未知原因'}"
        )
    data = envelope.get("data") or {}
    if not isinstance(data, dict):
        raise LoginError("登录响应格式不对")
    access = str(data.get("access_token") or "")
    if not access:
        raise LoginError("登录响应缺少 access_token")
    return {
        "access_token": access,
        "refresh_token": str(data.get("refresh_token") or ""),
        "user_name": f"Raccoon {cleaned[-4:]}",
    }


# ── 两步式会话：发码 → 填码 ───────────────────────────────────────────────

_SESSIONS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _set(session_id: str, status: str, *, credential: dict | None = None,
         error: str = "") -> None:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["status"] = status
            entry["credential"] = credential
            entry["error"] = error


def start_login(channel: str = "raccoon", phone: str = "",
                captcha_param: str = "") -> dict[str, Any]:
    """第一步：发验证码。

    `phone` 为空时**只创建会话、不发送**——前端要先让用户看到手机号输入框，
    不能一上来就要求他提供号码。
    """
    session_id = secrets.token_hex(12)
    with _LOCK:
        _SESSIONS[session_id] = {
            "status": "need_phone", "error": "", "credential": None,
            "url": "https://xiaohuanxiong.com", "phone": "",
        }
    if not phone:
        return {"session": session_id, "status": "need_phone",
                "url": "https://xiaohuanxiong.com", "error": ""}
    return submit_phone(session_id, phone, captcha_param)


def submit_phone(session_id: str, phone: str, captcha_param: str = "") -> dict[str, Any]:
    """第一步续：真的把验证码发出去。"""
    try:
        cleaned = validate_phone(phone)
        send_sms(cleaned, captcha_param)
    except LoginError as exc:
        _set(session_id, "failed", error=str(exc)[:300])
        return {"session": session_id, "status": "failed", "url": "", "error": str(exc)[:300]}
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry["status"] = "need_code"
            entry["phone"] = cleaned
    return {"session": session_id, "status": "need_code", "url": "", "error": ""}


def submit_code(session_id: str, sms_code: str) -> dict[str, Any]:
    """第二步：填验证码换凭据。"""
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        phone = str(entry.get("phone") or "") if entry else ""
    if not phone:
        return {"session": session_id, "status": "failed", "url": "",
                "error": "这个会话还没有手机号，请先发送验证码"}
    try:
        credential = login_with_sms(phone, sms_code)
    except LoginError as exc:
        _set(session_id, "failed", error=str(exc)[:300])
        return {"session": session_id, "status": "failed", "url": "", "error": str(exc)[:300]}
    _set(session_id, "done", credential=credential)
    return {"session": session_id, "status": "done", "url": "", "error": ""}


def login_status(session_id: str) -> dict[str, Any]:
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is None:
            return {"status": "unknown", "error": "没有这个登录会话（可能已过期）"}
        return {
            "status": entry["status"],
            "error": entry["error"],
            "account": entry["credential"],
            "url": entry["url"],
            # 手机号打码返回：界面上要显示"已发送至 138****1234"
            "masked_phone": _mask(str(entry.get("phone") or "")),
        }


def _mask(phone: str) -> str:
    if len(phone) != 11:
        return ""
    return f"{phone[:3]}****{phone[-4:]}"


def drop_session(session_id: str) -> None:
    with _LOCK:
        _SESSIONS.pop(session_id, None)
