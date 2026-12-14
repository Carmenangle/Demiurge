"""百度翻译开放平台高级通道：签名、请求形状、响应归一与路由接线。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

import pytest

from app.services import translation_advanced
from app.services.translation import TranslationError


class _Response:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def json(self) -> dict[str, Any]:
        return self.payload


class _Client:
    responses: list[_Response] = []
    calls: list[dict[str, Any]] = []
    init: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        type(self).init.append(kwargs)

    def __enter__(self) -> "_Client":
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def post(self, url: str, **kwargs: Any) -> _Response:
        type(self).calls.append({"url": url, **kwargs})
        if not type(self).responses:
            raise AssertionError(f"unexpected request: {url}")
        return type(self).responses.pop(0)


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Any:
    _Client.responses = []
    _Client.calls = []
    _Client.init = []
    monkeypatch.setattr(translation_advanced.httpx, "Client", _Client)
    monkeypatch.setattr(translation_advanced.time, "time", lambda: 1700000000.0)
    yield
    _Client.responses = []
    _Client.calls = []
    _Client.init = []


def _install(*payloads: dict[str, Any]) -> None:
    _Client.responses = [_Response(item) for item in payloads]
    _Client.calls = []
    _Client.init = []


def _hmac(appid: str, key: str, timestamp: str, payload: str) -> str:
    digest = hmac.new(
        key.encode("utf-8"),
        f"{appid}{timestamp}{payload}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def test_llm_text_uses_open_platform_form_signature() -> None:
    _install({"from": "en", "to": "zh", "trans_result": [{"src": "hello", "dst": "你好"}]})

    result = translation_advanced.translate_text(
        "hello", "en", "zh", appid="ak", key="sk", reference="学术风格",
        proxy="http://127.0.0.1:7890",
    )

    assert result == "你好"
    call = _Client.calls[0]
    assert call["url"] == translation_advanced.LLM_TEXT_URL
    assert call["data"] == {
        "appid": "ak", "q": "hello", "from": "en", "to": "zh",
        "salt": "1700000000000",
        "sign": hashlib.md5(b"akhello1700000000000sk").hexdigest(),
        "reference": "学术风格",
    }
    assert _Client.init[0] == {
        "timeout": 60.0, "trust_env": False, "proxy": "http://127.0.0.1:7890",
    }


def test_llm_text_length_and_credentials_checked_before_network() -> None:
    with pytest.raises(TranslationError, match="6000"):
        translation_advanced.translate_text(
            "x" * (translation_advanced.TEXT_MAX_CHARS + 1), "en", "zh",
            appid="ak", key="sk",
        )
    with pytest.raises(TranslationError, match="AppID"):
        translation_advanced.translate_text(
            "hello", "en", "zh", appid="", key="",
        )
    assert _Client.calls == []


def test_llm_error_does_not_echo_credentials() -> None:
    _install({"error_code": 54001, "error_msg": "secret=sk-should-not-leak"})

    with pytest.raises(TranslationError) as exc:
        translation_advanced.translate_text(
            "hello", "en", "zh", appid="ak", key="sk-should-not-leak",
        )

    assert "sk-should-not-leak" not in str(exc.value)


def test_image_multipart_signature_and_result() -> None:
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
    encoded = base64.b64encode(png).decode("ascii")
    image_md5 = hashlib.md5(png).hexdigest()
    _install({"data": {
        "from": "zh", "to": "en",
        "content": [{"src": "你好", "dst": "Hello"}],
        "sumSrc": "你好", "sumDst": "Hello", "pasteImg": encoded,
    }})

    result = translation_advanced.translate_image(
        png, "photo.png", "image/png", "zh", "en",
        appid="ak", key="sk", paste=1,
    )

    assert result["image"] == f"data:image/png;base64,{encoded}"
    assert result["targetText"] == "Hello"
    assert result["segments"] == [{"src": "你好", "dst": "Hello"}]
    call = _Client.calls[0]
    assert call["url"] == translation_advanced.IMAGE_URL
    assert call["data"] == {
        "from": "zh", "to": "en", "appid": "ak", "salt": "1700000000000",
        "cuid": "APICUID", "mac": "mac", "version": "3", "paste": "1",
        "sign": hashlib.md5(
            f"ak{image_md5}1700000000000APICUIDmacsk".encode("utf-8")
        ).hexdigest(),
    }
    name, content, mime = call["files"]["image"]
    assert (name, content, mime) == ("photo.png", png, "image/png")


def test_image_rejects_bad_format_and_size_before_network() -> None:
    with pytest.raises(TranslationError, match="JPG / PNG"):
        translation_advanced.translate_image(
            b"x", "a.webp", "image/webp", "zh", "en", appid="ak", key="sk",
        )
    with pytest.raises(TranslationError, match="4MB"):
        translation_advanced.translate_image(
            b"x" * (translation_advanced.IMAGE_MAX_BYTES + 1), "a.png", "image/png",
            "zh", "en", appid="ak", key="sk",
        )
    assert _Client.calls == []


def test_speech_uses_hmac_headers_and_data_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install({"code": 0, "msg": "Success", "data": {
        "source": "你好", "target": "Hello", "target_tts": "TTS",
    }})
    monkeypatch.setattr(translation_advanced.audio_merge, "find_ffmpeg", lambda: None)

    result = translation_advanced.translate_speech(
        b"RIFF0000WAVE", "voice.wav", "zh", "en", appid="ak", key="sk",
    )

    assert result == {"source": "你好", "target": "Hello", "tts": "TTS"}
    call = _Client.calls[0]
    voice = base64.b64encode(b"RIFF0000WAVE").decode("ascii")
    assert call["url"] == translation_advanced.SPEECH_URL
    assert call["json"] == {"from": "zh", "to": "en", "format": "wav", "voice": voice}
    assert call["headers"] == {
        "Content-Type": "application/json", "X-Appid": "ak",
        "X-Timestamp": "1700000000", "X-Sign": _hmac("ak", "sk", "1700000000", voice),
    }


def test_speech_requires_pcm_for_non_chinese_without_ffmpeg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(translation_advanced.audio_merge, "find_ffmpeg", lambda: None)
    with pytest.raises(TranslationError, match="PCM"):
        translation_advanced.translate_speech(
            b"RIFF0000WAVE", "voice.wav", "en", "zh", appid="ak", key="sk",
        )
    assert _Client.calls == []


def test_speech_rejects_unsupported_direction_and_long_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(TranslationError, match="其他语言之间"):
        translation_advanced.translate_speech(
            b"x", "a.wav", "ja", "fr", appid="ak", key="sk",
        )
    with pytest.raises(TranslationError, match="指定源语言"):
        translation_advanced.translate_speech(
            b"x", "a.wav", "auto", "en", appid="ak", key="sk",
        )

    monkeypatch.setattr(translation_advanced.audio_merge, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(
        translation_advanced.audio_merge, "probe_duration", lambda path, exe: 61.0,
    )
    with pytest.raises(TranslationError, match="超过 60s"):
        translation_advanced.translate_speech(
            b"x", "a.wav", "zh", "en", appid="ak", key="sk",
        )


def test_document_signs_exact_json_and_polls_request_id() -> None:
    _install(
        {"code": 0, "data": {"requestId": "req-1"}},
        {"code": 0, "data": {
            "status": 1, "from": "en", "to": "zh", "name": "a.txt",
            "outPutDocType": "txt", "fileSrcUrl": "https://example.com/a.txt",
        }},
    )

    result = translation_advanced.translate_document(
        b"hello", "a.txt", "en", "zh", appid="ak", key="sk",
        translate_images=True, poll_seconds=0, timeout=5,
    )

    assert result["id"] == "req-1"
    assert result["url"] == "https://example.com/a.txt"
    assert result["filename"] == "a.txt"
    create = _Client.calls[0]
    assert create["url"] == translation_advanced.DOC_CREATE_URL
    raw = create["content"].decode("utf-8")
    body = json.loads(raw)
    assert body == {
        "from": "en", "to": "zh",
        "input": {
            "content": base64.b64encode(b"hello").decode("ascii"),
            "format": "txt", "filename": "a.txt", "transImage": 1,
            "modelType": "llm",
        },
        "output": {"format": "txt", "mode": 1},
    }
    assert create["headers"]["X-Sign"] == _hmac("ak", "sk", "1700000000", raw)
    query = _Client.calls[1]
    assert query["url"] == translation_advanced.DOC_QUERY_URL
    assert query["content"] == b'{"requestId":"req-1"}'
    assert query["headers"]["X-Sign"] == _hmac(
        "ak", "sk", "1700000000", '{"requestId":"req-1"}',
    )


def test_document_rejects_bad_output_and_reports_failure() -> None:
    with pytest.raises(TranslationError, match="只能输出为"):
        translation_advanced.translate_document(
            b"x", "a.txt", "en", "zh", appid="ak", key="sk", output_format="pdf",
        )

    _install(
        {"code": 0, "data": {"requestId": "req-1"}},
        {"code": 0, "data": {"status": 2, "reason": "文档解析失败"}},
    )
    with pytest.raises(TranslationError, match="文档解析失败"):
        translation_advanced.translate_document(
            b"x", "a.txt", "en", "zh", appid="ak", key="sk",
            poll_seconds=0, timeout=5,
        )


def test_document_reports_timeout() -> None:
    _install({"code": 0, "data": {"requestId": "req-1"}})

    with pytest.raises(TranslationError, match="超过 3 分钟"):
        translation_advanced.translate_document(
            b"x", "a.txt", "en", "zh", appid="ak", key="sk",
            poll_seconds=0, timeout=0,
        )


def test_llm_text_route_wires_open_platform_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers import translate as translate_router

    monkeypatch.setattr(
        translation_advanced, "translate_text", lambda *args, **kwargs: "你好",
    )
    app = FastAPI()
    app.include_router(translate_router.router, prefix="/api/translate")
    client = TestClient(app)

    resp = client.post("/api/translate/llm/text", json={
        "text": "hello", "source": "en", "target": "zh",
        "baidu_appid": "ak", "baidu_key": "sk",
    })

    assert resp.status_code == 200
    assert resp.json() == {"text": "你好", "provider": "baidu-llm"}


def test_upload_route_rejects_oversize_image() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers import translate as translate_router

    app = FastAPI()
    app.include_router(translate_router.router, prefix="/api/translate")
    client = TestClient(app)

    resp = client.post(
        "/api/translate/image",
        files={"file": ("a.png", b"x" * (4 * 1024 * 1024 + 1), "image/png")},
        data={"baidu_appid": "ak", "baidu_key": "sk"},
    )

    assert resp.status_code == 400
    assert "4MB" in resp.json()["detail"]


def test_speech_route_wires_form_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers import translate as translate_router

    captured: dict[str, Any] = {}

    def fake_speech(content: bytes, filename: str, source: str, target: str, **kwargs: Any):
        captured.update({
            "content": content, "filename": filename,
            "source": source, "target": target, **kwargs,
        })
        return {"source": "你好", "target": "Hello", "tts": ""}

    monkeypatch.setattr(translation_advanced, "translate_speech", fake_speech)
    app = FastAPI()
    app.include_router(translate_router.router, prefix="/api/translate")
    client = TestClient(app)

    resp = client.post(
        "/api/translate/speech",
        files={"file": ("voice.wav", b"RIFF", "audio/wav")},
        data={
            "source": "zh", "target": "en",
            "baidu_appid": "ak", "baidu_key": "sk",
        },
    )

    assert resp.status_code == 200
    assert resp.json()["target"] == "Hello"
    assert resp.json()["provider"] == "baidu-speech"
    assert captured["content"] == b"RIFF"
    assert captured["filename"] == "voice.wav"
    assert captured["source"] == "zh"
    assert captured["target"] == "en"
    assert captured["appid"] == "ak"
    assert captured["key"] == "sk"


def test_document_route_wires_form_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routers import translate as translate_router

    captured: dict[str, Any] = {}

    def fake_document(content: bytes, filename: str, source: str, target: str, **kwargs: Any):
        captured.update({
            "content": content, "filename": filename,
            "source": source, "target": target, **kwargs,
        })
        return {
            "id": "req-1", "status": "Succeeded", "url": "https://example.com/a.txt",
            "filename": "a.txt", "format": "txt", "size": 0,
            "source": "en", "target": "zh",
        }

    monkeypatch.setattr(translation_advanced, "translate_document", fake_document)
    app = FastAPI()
    app.include_router(translate_router.router, prefix="/api/translate")
    client = TestClient(app)

    resp = client.post(
        "/api/translate/document",
        files={"file": ("a.txt", b"hello", "text/plain")},
        data={
            "source": "en", "target": "zh", "output_format": "txt",
            "translate_images": "true", "baidu_appid": "ak", "baidu_key": "sk",
        },
    )

    assert resp.status_code == 200
    assert resp.json()["provider"] == "baidu-document"
    assert captured["content"] == b"hello"
    assert captured["output_format"] == "txt"
    assert captured["translate_images"] is True
    assert captured["appid"] == "ak"
    assert captured["key"] == "sk"
