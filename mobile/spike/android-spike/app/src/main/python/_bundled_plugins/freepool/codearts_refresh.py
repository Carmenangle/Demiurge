"""CodeArts 的 STS 续期（华为云 OAuth2 + DPoP）。

## 为什么必须单独一个模块

CodeArts 的凭据不是 Bearer，而是 **两小时一换的临时 AK/SK/ST 三件套**：
`credential_health` 里原先把它标成「STS 临时凭据，过期后需要重新登录」，
于是两个账号在 `2026-12-02T13:28` 过期后**彻底不可用**——
而它们的 `refresh_token` 明明还有几个月寿命。

用户原话：

> 所有的登录渠道的刷新凭证也没有做好

这就是其中之一。xdpool 的 `oauth.ts` 早就实现了刷新，此处照协议复刻。

## 协议（逐项对照 xdpool `vendor/channel-pack/src/oauth.ts`）

```
POST https://sts.cn-north-4.myhuaweicloud.com/v1/oauth2/tokens
DPoP: <ES256 JWS>
Content-Type: application/x-www-form-urlencoded

client_id=codearts-agent
&grant_type=refresh_token
&refresh_token=<旧的>
&code_verifier=<登录时的 PKCE verifier>
```

### 🔴 DPoP 是硬门槛，不是可选装饰

华为 STS 要求每个换 token 请求都带一个 **DPoP proof**：

```
header  = {"alg":"ES256","typ":"dpop+jwt","jwk":<公钥 JWK>}
payload = {"htm":"POST","htu":<token 端点完整 URL>,
           "iat":<秒级时间戳>,"jti":<32 字节随机 hex>}
签名     = ECDSA P-256，用登录时存下来的私钥
```

`htu` 必须是**端点原样**（含 `https://`），`htm` 必须大写方法名——
这两项进签名，写错只会得到一句 `invalid DPoP proof`，看不出是哪个字段。

私钥来自凭据里的 `dpop_private_key_jwk`（登录时由客户端生成并留存）。
所以**没有这个字段就不能续期**：那是登录链路的数据缺失，只能重登。

### refresh_token 是**单次使用**的

华为 STS 的 refresh_token 呈现一次就作废，响应里给新的。
所以"续期成功但没落盘"等价于把账号烧掉——因此 `_apply` 必须原子写回，
失败绝不吞掉新值。

`STS5.1806` / `refresh token has been used` / `invalid_grant` 是**终态**：
再试只会一直失败，要如实告诉用户"只能重新登录"。
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any

import requests

#: STS 换 token 端点（华为云 cn-north-4）。
TOKEN_ENDPOINT = "https://sts.cn-north-4.myhuaweicloud.com/v1/oauth2/tokens"
#: xdpool 里写死的 client_id，CodeArts 的 OAuth 客户端。
CLIENT_ID = "codearts-agent"
GRANT_REFRESH = "refresh_token"
TIMEOUT = 60

#: 这些错误码表示 refresh_token 已经彻底凉了，重试没有意义。
_TERMINAL_MARKERS = (
    "invalid_grant",
    "ExpiredRefreshToken",
    "STS5.1806",
    "refresh token has been used",
    "InvalidRefreshToken",
)


class DpopError(Exception):
    """DPoP proof 造不出来（缺私钥 / 私钥形状不对）。"""


def _b64url(data: bytes) -> str:
    """base64url 无填充（JWS 要求）。"""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _canonical_json(payload: dict[str, Any]) -> bytes:
    """JWS 的签名输入要求**紧凑且键序稳定**。

    用 `sort_keys=True` + 无空格分隔符：同一份 payload 每次要算出同样的字节，
    否则签名与服务端验签用的字节序列不一致。
    """
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")


def _load_private_key(jwk: dict[str, Any]):
    """从 JWK 载入 P-256 私钥。形状不对就抛 `DpopError`（不猜）。"""
    if not isinstance(jwk, dict) or jwk.get("kty") != "EC":
        raise DpopError("凭据里没有可用的 DPoP 私钥（dpop_private_key_jwk 缺失或类型不对）")
    if jwk.get("crv") != "P-256":
        raise DpopError(f"DPoP 私钥曲线不受支持：{jwk.get('crv')!r}（只支持 P-256）")
    missing = [k for k in ("x", "y", "d") if not jwk.get(k)]
    if missing:
        raise DpopError(f"DPoP 私钥缺字段：{', '.join(missing)}")
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError as exc:  # pragma: no cover - 依赖缺失时给可读原因
        raise DpopError("缺少 cryptography 依赖，无法生成 DPoP 签名") from exc

    def _int(name: str) -> int:
        raw = str(jwk[name])
        padded = raw + "=" * (-len(raw) % 4)
        return int.from_bytes(base64.urlsafe_b64decode(padded), "big")

    # 🔴 `from_private_numbers` 是 **`ec.derive_private_key`** 之外的另一个入口，
    # 但它挂在 `EllipticCurvePrivateNumbers.private_key()` 上，不在类上
    # （我第一次写成 `ec.EllipticCurvePrivateKey.from_private_numbers` 直接炸）。
    numbers = ec.EllipticCurvePrivateNumbers(
        private_value=_int("d"),
        public_numbers=ec.EllipticCurvePublicNumbers(
            _int("x"), _int("y"), ec.SECP256R1(),
        ),
    )
    return numbers.private_key()


def _public_jwk(private_key: Any) -> dict[str, str]:
    """导出**公钥** JWK（私钥的 `d` 绝不能进 header）。"""
    numbers = private_key.public_key().public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "x": _b64url(numbers.x.to_bytes(32, "big")),
        "y": _b64url(numbers.y.to_bytes(32, "big")),
    }


def build_dpop_proof(jwk: dict[str, Any], method: str, url: str,
                     *, now: int | None = None, jti: str | None = None) -> str:
    """按 RFC 9449 造一个 DPoP proof。

    参数化 `now` / `jti` 只为了测试能钉住输出（生产路径用默认值）。
    """
    private_key = _load_private_key(jwk)
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    import time as _time

    header = {"alg": "ES256", "typ": "dpop+jwt", "jwk": _public_jwk(private_key)}
    payload = {
        "htm": method.upper(),
        "htu": url,
        "iat": int(now if now is not None else _time.time()),
        "jti": jti or secrets.token_hex(32),
    }
    signing_input = (
        _b64url(_canonical_json(header)) + "." + _b64url(_canonical_json(payload))
    )
    der_sig = private_key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    # DER → (r, s) 定长 32 字节拼接（JWS 要的就是这个形状，不是 DER）。
    r, s = _decode_dss_signature(der_sig)
    return signing_input + "." + _b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


def _decode_dss_signature(der: bytes) -> tuple[int, int]:
    from cryptography.hazmat.primitives.asymmetric.utils import (
        decode_dss_signature,
    )

    return decode_dss_signature(der)


def _is_terminal(payload: Any, http_status: int) -> bool:
    """判断这次失败是不是"refresh_token 已死"。"""
    if http_status in (401, 403):
        return True
    if not isinstance(payload, dict):
        return False
    haystack = " ".join(
        str(payload.get(key) or "") for key in ("error", "error_code", "error_msg", "message")
    )
    return any(marker.lower() in haystack.lower() for marker in _TERMINAL_MARKERS)


def _parse_token_response(payload: Any, previous: dict[str, Any]) -> dict[str, Any] | None:
    """从 STS 响应里取新凭据。取不到返回 None。

    实测响应形状（xdpool `credentialFromTokenResponse`）：

    ```json
    {"credentials": {"access_key_id": "...", "secret_access_key": "...",
                     "security_token": "...", "expiration": "2026-..."},
     "refresh_token": "..."}
    ```

    🔴 `refresh_token` 只在**成功换到**时出现。响应里没有它时必须
    **沿用旧的**（华为有的分支不回传），覆盖成空串会把账号彻底烧掉。
    """
    if not isinstance(payload, dict):
        return None
    credentials = payload.get("credentials")
    if not isinstance(credentials, dict):
        return None
    access = str(credentials.get("access_key_id") or "")
    secret = str(credentials.get("secret_access_key") or "")
    token = str(credentials.get("security_token") or "")
    if not (access and secret and token):
        return None
    new_refresh = str(payload.get("refresh_token") or "")
    return {
        "access_key_id": access,
        "secret_access_key": secret,
        "security_token": token,
        "expires_at": str(credentials.get("expiration") or ""),
        # 没回传就沿用旧的 —— 见上面那段注释。
        "refresh_token": new_refresh or str(previous.get("refresh_token") or ""),
    }


def refresh_codearts(meta: dict[str, Any]) -> dict[str, Any]:
    """用 refresh_token 换一套新的 AK/SK/ST。

    返回 `{ok, kind, message, updates}`，与 `credential_health` 的约定一致：
    - `kind="refreshed"`：`updates` 是要合并回 `credential_meta` 的字段；
    - `kind="expired"`：refresh_token 已失效，只能重新登录；
    - `kind="no-refresh-token"` / `kind="unsupported"`：材料不全；
    - `kind="failed"`：网络或响应异常，可以稍后重试。
    """
    refresh_token = str(meta.get("refresh_token") or "").strip()
    if not refresh_token:
        return {"ok": False, "kind": "no-refresh-token",
                "message": "CodeArts 凭据里没有 refresh_token，需要重新登录该账号"}
    verifier = str(meta.get("code_verifier") or "").strip()
    if not verifier:
        return {"ok": False, "kind": "no-refresh-token",
                "message": "CodeArts 凭据缺少登录时的 code_verifier，无法续期，请重新登录"}
    jwk = meta.get("dpop_private_key_jwk")
    if not isinstance(jwk, dict) or not jwk:
        return {"ok": False, "kind": "no-refresh-token",
                "message": "CodeArts 凭据缺少 DPoP 私钥，无法续期，请重新登录"}

    try:
        proof = build_dpop_proof(jwk, "POST", TOKEN_ENDPOINT)
    except DpopError as exc:
        return {"ok": False, "kind": "no-refresh-token", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 [EXC-留痕] 签名失败也要给可读原因
        return {"ok": False, "kind": "failed",
                "message": f"DPoP 签名失败：{type(exc).__name__}: {exc}"[:200]}

    session = requests.Session()
    session.trust_env = True
    try:
        response = session.post(
            TOKEN_ENDPOINT,
            headers={
                "DPoP": proof,
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            data={
                "client_id": CLIENT_ID,
                "grant_type": GRANT_REFRESH,
                "refresh_token": refresh_token,
                "code_verifier": verifier,
            },
            timeout=TIMEOUT,
        )
        text = response.text or ""
        try:
            payload: Any = response.json()
        except ValueError:
            payload = None
    except requests.RequestException as exc:
        return {"ok": False, "kind": "failed", "message": f"网络错误：{exc}"[:200]}
    finally:
        session.close()

    if response.status_code >= 400 or not isinstance(payload, dict):
        if _is_terminal(payload, response.status_code):
            return {"ok": False, "kind": "expired",
                    "message": "CodeArts 的 refresh_token 已失效（单次使用或已过期），请重新登录"}
        detail = text.strip()[:200] or "响应不是 JSON"
        return {"ok": False, "kind": "failed",
                "message": f"续期失败（HTTP {response.status_code}）：{detail}"}

    updates = _parse_token_response(payload, meta)
    if updates is None:
        # 200 但没有 credentials：可能是重复使用已作废的 refresh_token。
        if _is_terminal(payload, response.status_code):
            return {"ok": False, "kind": "expired",
                    "message": "CodeArts 的 refresh_token 已失效，请重新登录"}
        return {"ok": False, "kind": "failed",
                "message": f"续期响应里没有新凭据：{text.strip()[:160]}"}
    return {"ok": True, "kind": "refreshed", "message": "续期成功", "updates": updates}


def fingerprint(jwk: Any) -> str:
    """给私钥算个短指纹（只为**比对是否轮换**，不可逆、不可还原）。

    用途：验证"续期后私钥没变"。UI / 日志绝不打印私钥本体。
    """
    if not isinstance(jwk, dict):
        return ""
    body = _canonical_json({k: jwk.get(k) for k in ("kty", "crv", "x", "y", "d")})
    return hashlib.sha256(body).hexdigest()[:12]


__all__ = [
    "CLIENT_ID",
    "DpopError",
    "TOKEN_ENDPOINT",
    "build_dpop_proof",
    "fingerprint",
    "refresh_codearts",
]
