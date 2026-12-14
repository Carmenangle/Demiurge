"""翻译服务回归：双通道请求形状、错误透出与密钥校验（不真连外网）。"""

import hashlib

import pytest

from app.services import translation


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


def fake_client(monkeypatch, response):
    calls: list[dict] = []

    class Client:
        def __init__(self, **kwargs):
            calls.append({"init": kwargs})

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            calls.append({"url": url, **kwargs})
            return response

    monkeypatch.setattr(translation.httpx, "Client", Client)
    return calls


def _post(calls):
    return next(call for call in calls if "url" in call)


def test_baidu_signs_and_joins_lines(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        "trans_result": [{"dst": "你好"}, {"dst": "世界"}],
    }))
    result = translation.translate(
        "hello\nworld", "baidu", "en", "zh",
        baidu_appid="app-1", baidu_key="secret", proxy="http://127.0.0.1:7897",
    )
    assert result == "你好\n世界"
    init = calls[0]["init"]
    assert init["trust_env"] is False
    assert init["proxy"] == "http://127.0.0.1:7897"
    post = _post(calls)
    form = post["data"]
    assert post["url"] == translation.BAIDU_URL
    assert form["q"] == "hello\nworld"
    assert form["from"] == "en"
    assert form["to"] == "zh"
    assert form["appid"] == "app-1"
    expected = hashlib.md5(
        ("app-1" + "hello\nworld" + form["salt"] + "secret").encode("utf-8")
    ).hexdigest()
    assert form["sign"] == expected


def test_baidu_error_code_is_readable(monkeypatch):
    fake_client(monkeypatch, FakeResponse({"error_code": "54001", "error_msg": "Invalid Sign"}))
    with pytest.raises(translation.TranslationError) as exc:
        translation.translate("hi", "baidu", baidu_appid="a", baidu_key="b")
    assert "签名错误" in str(exc.value)


def test_baidu_field_signs_domain(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        "trans_result": [{"dst": "肌萎缩侧索硬化"}],
    }))
    result = translation.translate(
        "ALS", "baidu", "en", "zh",
        baidu_appid="app-1", baidu_key="secret", domain="medicine",
    )
    assert result == "肌萎缩侧索硬化"
    post = _post(calls)
    assert post["url"] == translation.BAIDU_FIELD_URL
    form = post["data"]
    assert form["domain"] == "medicine"
    expected = hashlib.md5(
        ("app-1" + "ALS" + form["salt"] + "medicine" + "secret").encode("utf-8")
    ).hexdigest()
    assert form["sign"] == expected


def test_unknown_baidu_domain_rejected():
    with pytest.raises(translation.TranslationError) as exc:
        translation.translate(
            "hi", "baidu", baidu_appid="a", baidu_key="b", domain="unknown",
        )
    assert "不支持的百度翻译领域" in str(exc.value)


def test_baidu_language_detection(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        "error_code": "0", "data": {"src": "en"},
    }))
    assert translation.detect_language(
        "hello", "baidu", baidu_appid="app-1", baidu_key="secret",
    ) == "en"
    post = _post(calls)
    assert post["url"] == translation.BAIDU_LANGUAGE_URL
    assert post["data"]["q"] == "hello"
    assert post["data"]["appid"] == "app-1"


def test_google_language_detection(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        "data": {"detections": [[{"language": "en", "confidence": 0.99}]]},
    }))
    assert translation.detect_language("hello", "google", google_key="g-key") == "en"
    post = _post(calls)
    assert post["url"] == translation.GOOGLE_DETECT_URL
    assert post["headers"] == {"X-Goog-Api-Key": "g-key"}
    assert post["json"] == {"q": "hello"}


def test_detect_rejects_too_long_text():
    with pytest.raises(translation.TranslationError):
        translation.detect_language("字" * 700, "google", google_key="k")


def test_baidu_http_error_does_not_leak_url(monkeypatch):
    fake_client(monkeypatch, FakeResponse({}, status_code=502))
    with pytest.raises(translation.TranslationError) as exc:
        translation.translate("hi", "baidu", baidu_appid="a", baidu_key="b")
    assert "HTTP 502" in str(exc.value)
    assert "secret" not in str(exc.value)


def test_baidu_requires_both_credentials():
    with pytest.raises(translation.TranslationError) as exc:
        translation.translate("hi", "baidu", baidu_appid="a")
    assert "AppID" in str(exc.value)


def test_google_auto_source_and_unescape(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        "data": {"translations": [{"translatedText": "你好 &amp; 世界"}]},
    }))
    result = translation.translate(
        "hello & world", "google", "auto", "zh",
        google_key="g-key", proxy="",
    )
    assert result == "你好 & 世界"
    assert calls[0]["init"]["trust_env"] is False
    assert "proxy" not in calls[0]["init"]
    post = _post(calls)
    assert post["url"] == translation.GOOGLE_URL
    assert post["headers"] == {"X-Goog-Api-Key": "g-key"}
    assert post["json"] == {"q": "hello & world", "target": "zh-CN", "format": "text"}


def test_google_source_is_sent_when_not_auto(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        "data": {"translations": [{"translatedText": "Hello"}]},
    }))
    translation.translate("你好", "google", "zh", "en", google_key="k")
    assert _post(calls)["json"]["source"] == "zh-CN"


def test_google_error_message(monkeypatch):
    fake_client(monkeypatch, FakeResponse({
        "error": {"message": "API key not valid. Please pass a valid API key."},
    }))
    with pytest.raises(translation.TranslationError) as exc:
        translation.translate("hi", "google", google_key="bad")
    assert "API key not valid" in str(exc.value)


def test_google_requires_key():
    with pytest.raises(translation.TranslationError) as exc:
        translation.translate("hi", "google")
    assert "API Key" in str(exc.value)


@pytest.mark.parametrize("text", ["", "   "])
def test_empty_text_rejected(text):
    with pytest.raises(translation.TranslationError):
        translation.translate(text, "baidu", baidu_appid="a", baidu_key="b")


def test_too_long_text_rejected():
    with pytest.raises(translation.TranslationError):
        translation.translate("x" * (translation.MAX_CHARS + 1), "google", google_key="k")


def test_unknown_provider_rejected():
    with pytest.raises(translation.TranslationError) as exc:
        translation.translate("hi", "deepl")
    assert "仅支持百度 / Google" in str(exc.value)
