"""CodeArts STS 续期（DPoP）回归测试。

## 这批测试锁住什么

`codearts_refresh` 里每一条都有对应的真实失败模式：

1. **DPoP proof 的三段结构**：header 必须是 `typ=dpop+jwt` 且**只带公钥**；
   payload 的 `htm` 大写、`htu` 是端点原样。写错只得到
   `invalid DPoP proof`，看不出是哪个字段。
2. **私钥绝不进日志/界面**：`fingerprint()` 只给 12 位摘要，
   DPoP header 里的 `jwk` 不能含 `d`。
3. **refresh_token 单次使用**：`STS5.1806` / `invalid_grant` 是终态，
   不能当"可重试的网络错误"。
4. **没回传 refresh_token 时沿用旧的**：覆盖成空串等于把账号烧掉。

不发真实网络：`refresh_codearts` 只测到"材料校验"这一段，
HTTP 分支用假响应替身。
"""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import codearts_refresh as cr  # noqa: E402

#: 生成一份真实的 P-256 密钥对（测试内现算，不落盘、不复用生产密钥）。
def _make_jwk() -> dict[str, str]:
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    numbers = key.private_numbers()
    pub = numbers.public_numbers

    def _b64(value: int) -> str:
        raw = value.to_bytes(32, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    return {
        "kty": "EC", "crv": "P-256",
        "x": _b64(pub.x), "y": _b64(pub.y), "d": _b64(numbers.private_value),
    }


def _decode(segment: str) -> dict:
    padded = segment + "=" * (-len(segment) % 4)
    return json.loads(base64.urlsafe_b64decode(padded))


# ── DPoP proof 结构 ───────────────────────────────────────────────────────

def test_proof是三段JWS():
    proof = cr.build_dpop_proof(_make_jwk(), "POST", cr.TOKEN_ENDPOINT)
    assert proof.count(".") == 2


def test_header必须是dpop_jwt且只带公钥():
    """🔴 header 里的 jwk 不能含私钥 `d` —— 那等于把钥匙贴在请求上。"""
    proof = cr.build_dpop_proof(_make_jwk(), "POST", cr.TOKEN_ENDPOINT)
    header = _decode(proof.split(".")[0])
    assert header["alg"] == "ES256"
    assert header["typ"] == "dpop+jwt"
    assert header["jwk"]["kty"] == "EC"
    assert header["jwk"]["crv"] == "P-256"
    assert "d" not in header["jwk"], "DPoP header 泄漏了私钥"


def test_payload的方法名大写且htu是端点原样():
    """`htm` 小写或 `htu` 少个 `https://` 都只会得到一句看不懂的 proof 错误。"""
    proof = cr.build_dpop_proof(_make_jwk(), "post", cr.TOKEN_ENDPOINT)
    payload = _decode(proof.split(".")[1])
    assert payload["htm"] == "POST"
    assert payload["htu"] == cr.TOKEN_ENDPOINT
    assert payload["htu"].startswith("https://")
    assert isinstance(payload["iat"], int)
    assert len(payload["jti"]) == 64


def test_同一份私钥每次的jti不同():
    """jti 是重放保护；固定值等于关掉它。"""
    jwk = _make_jwk()
    a = _decode(cr.build_dpop_proof(jwk, "POST", cr.TOKEN_ENDPOINT).split(".")[1])
    b = _decode(cr.build_dpop_proof(jwk, "POST", cr.TOKEN_ENDPOINT).split(".")[1])
    assert a["jti"] != b["jti"]


def test_私钥形状不对时给可读原因():
    # kty 不是 EC：说"类型不对"，而不是抛一个 KeyError 栈回溯。
    with pytest.raises(cr.DpopError) as exc:
        cr.build_dpop_proof({"kty": "RSA"}, "POST", cr.TOKEN_ENDPOINT)
    assert "DPoP 私钥" in str(exc.value)

    # 曲线不对：要把不支持的曲线**具体**说出来，否则无从修。
    with pytest.raises(cr.DpopError) as exc:
        cr.build_dpop_proof({"kty": "EC", "crv": "P-384"}, "POST", cr.TOKEN_ENDPOINT)
    assert "P-256" in str(exc.value)


def test_缺d字段时明确说缺哪个():
    jwk = _make_jwk()
    jwk.pop("d")
    with pytest.raises(cr.DpopError) as exc:
        cr.build_dpop_proof(jwk, "POST", cr.TOKEN_ENDPOINT)
    assert "d" in str(exc.value)


# ── 指纹：能比对轮换，但不泄漏私钥 ────────────────────────────────────────

def test_指纹是短摘要且不含私钥片段():
    jwk = _make_jwk()
    fp = cr.fingerprint(jwk)
    assert len(fp) == 12
    assert fp.isalnum()
    assert jwk["d"][:8] not in fp


def test_不同私钥指纹不同():
    assert cr.fingerprint(_make_jwk()) != cr.fingerprint(_make_jwk())


def test_指纹对非对象返回空串():
    assert cr.fingerprint(None) == ""
    assert cr.fingerprint("x") == ""


# ── 续期入口：材料校验（不发网络） ────────────────────────────────────────

def test_没有refresh_token就明确说重登():
    outcome = cr.refresh_codearts({})
    assert outcome["ok"] is False
    assert outcome["kind"] == "no-refresh-token"
    assert "refresh_token" in outcome["message"]


def test_没有code_verifier就说缺它():
    """CodeArts 的续期要三件套，缺 verifier 时不能笼统说"没有 refresh_token"。"""
    outcome = cr.refresh_codearts({
        "refresh_token": "RT",
        "dpop_private_key_jwk": _make_jwk(),
    })
    assert outcome["ok"] is False
    assert outcome["kind"] == "no-refresh-token"
    assert "code_verifier" in outcome["message"]


def test_没有DPoP私钥就说缺它():
    outcome = cr.refresh_codearts({"refresh_token": "RT", "code_verifier": "V"})
    assert outcome["ok"] is False
    assert outcome["kind"] == "no-refresh-token"
    assert "DPoP" in outcome["message"]


# ── 响应解析：单次使用与字段沿用 ──────────────────────────────────────────

def test_成功响应解析出新三件套():
    previous = {"refresh_token": "OLD"}
    payload = {
        "credentials": {
            "access_key_id": "AK2", "secret_access_key": "SK2",
            "security_token": "ST2", "expiration": "2026-12-03T15:00:00Z",
        },
        "refresh_token": "NEW",
    }
    updates = cr._parse_token_response(payload, previous)
    assert updates == {
        "access_key_id": "AK2", "secret_access_key": "SK2",
        "security_token": "ST2", "expires_at": "2026-12-03T15:00:00Z",
        "refresh_token": "NEW",
    }


def test_没回传refresh_token时沿用旧的():
    """🔴 覆盖成空串 = 把账号的续期能力删掉。"""
    previous = {"refresh_token": "OLD"}
    payload = {"credentials": {
        "access_key_id": "AK2", "secret_access_key": "SK2",
        "security_token": "ST2", "expiration": "x",
    }}
    updates = cr._parse_token_response(payload, previous)
    assert updates["refresh_token"] == "OLD"


def test_三件套不全时返回None():
    """只给一半凭据时不能当成功——那会让账号半死不活。"""
    previous = {"refresh_token": "OLD"}
    assert cr._parse_token_response({"credentials": {"access_key_id": "AK"}}, previous) is None
    assert cr._parse_token_response({}, previous) is None
    assert cr._parse_token_response("nope", previous) is None


def test_已用过的refresh_token被判为终态():
    """实测响应：`{"error_code":"STS5.1806","error_msg":"...has been used"}`。"""
    payload = {"error_code": "STS5.1806",
               "error_msg": "invalid refresh token: 'the refresh token has been used'"}
    assert cr._is_terminal(payload, 400) is True


def test_invalid_grant是终态():
    assert cr._is_terminal({"error": "invalid_grant"}, 400) is True


def test_401403一律视为终态():
    """上游说"你没权限"时，重试只会得到又一个 401。"""
    assert cr._is_terminal({}, 401) is True
    assert cr._is_terminal({}, 403) is True


def test_普通业务错误不是终态():
    """`APIG.0602`（STS 过期）这类是"再换一次就好"，不该判定账号报废。"""
    payload = {"error_code": "APIG.0602",
               "error_msg": "Bad request: the security token has expired"}
    assert cr._is_terminal(payload, 400) is False


def test_500不是终态():
    assert cr._is_terminal({}, 500) is False
