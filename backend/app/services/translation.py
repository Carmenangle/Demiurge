"""文本翻译：百度 / Google 两个通道，本层只做请求与响应归一。

- 密钥由前端设置档随请求传入（与 LLM/生图同一条：后端不另存凭据）。
- 网络客户端显式 `trust_env=False`；代理只认调用方传入的那一个地址，
  没有就真直连（避免系统环境变量在用户不知情时改变出口）。
- 所有失败都收成 `TranslationError`（可读中文），路由层统一转 400。
"""

from __future__ import annotations

import hashlib
import html
import time
from typing import Any

import httpx

BAIDU_URL = "https://fanyi-api.baidu.com/api/trans/vip/translate"
BAIDU_FIELD_URL = "https://fanyi-api.baidu.com/api/trans/vip/fieldtranslate"
BAIDU_LANGUAGE_URL = "https://fanyi-api.baidu.com/api/trans/vip/language"
GOOGLE_URL = "https://translation.googleapis.com/language/translate/v2"
GOOGLE_DETECT_URL = "https://translation.googleapis.com/language/translate/v2/detect"
MAX_CHARS = 5000
MAX_DETECT_BYTES = 2000
# 开放平台垂直领域（fieldtranslate）：签名顺序多一个 domain；未传/未知值走通用接口。
BAIDU_DOMAINS = {"medicine", "finance", "electronics", "mechanics", "novel"}

# UI 语言码 → 百度语言码。开放平台通用与高级翻译共用这套代码；
# UI 只暴露这一小撮常用语言，未列出的值直接回落默认（源 auto / 目标 zh）。
BAIDU_LANG = {
    "auto": "auto", "zh": "zh", "en": "en", "ja": "jp", "ko": "kor",
    "fr": "fra", "de": "de", "ru": "ru", "es": "spa", "pt": "pt",
}
_GOOGLE_LANG = {
    "auto": "", "zh": "zh-CN", "en": "en", "ja": "ja", "ko": "ko",
    "fr": "fr", "de": "de", "ru": "ru", "es": "es", "pt": "pt",
}
_BAIDU_ERRORS = {
    "52001": "百度翻译请求超时，请稍后重试。",
    "52002": "百度翻译系统错误，请稍后重试。",
    "52003": "百度翻译未授权：请检查 AppID 与密钥是否匹配。",
    "54000": "百度翻译缺少必填参数（文本/语言）。",
    "54001": "百度翻译签名错误：请检查 AppID 与密钥。",
    "54003": "百度翻译调用频率超限，请稍后重试。",
    "54004": "百度翻译账户余额不足。",
    "54005": "百度翻译长文本请求过于频繁，请稍后重试。",
    "58000": "百度翻译客户端 IP 非法（检查网络/代理）。",
    "58001": "百度翻译不支持该语言方向。",
    "58002": "百度翻译服务已关闭。",
    "90107": "百度翻译认证未通过（请检查 AppID 与密钥）。",
}


class TranslationError(ValueError):
    """翻译服务返回的可读错误（路由转 400）。"""


def _client(proxy: str = "") -> httpx.Client:
    client_kw: dict[str, Any] = {"timeout": 20, "trust_env": False}
    if proxy.strip():
        client_kw["proxy"] = proxy.strip()
    return httpx.Client(**client_kw)


def _lang(value: str, mapping: dict[str, str], fallback: str) -> str:
    key = (value or "").strip().lower()
    return mapping.get(key, fallback)


def _json(response: httpx.Response, service: str) -> dict[str, Any]:
    if response.status_code >= 400:
        raise TranslationError(f"{service}返回 HTTP {response.status_code}。")
    try:
        payload = response.json()
    except ValueError as exc:
        raise TranslationError(f"{service}返回了无法解析的内容。") from exc
    if not isinstance(payload, dict):
        raise TranslationError(f"{service}返回格式异常。")
    return payload


def _baidu_error(payload: dict[str, Any]) -> None:
    code = str(payload.get("error_code") or "").strip()
    if not code or code == "0":
        return
    message = str(payload.get("error_msg") or "").strip()
    raise TranslationError(_BAIDU_ERRORS.get(code) or f"百度翻译错误（{code}）：{message}")


def _baidu(
    text: str, source: str, target: str, appid: str, key: str, proxy: str,
    domain: str = "",
) -> str:
    appid = appid.strip()
    key = key.strip()
    if not appid or not key:
        raise TranslationError("请先在翻译设置里填写百度翻译 AppID 和密钥。")
    domain = (domain or "").strip().lower()
    if domain and domain not in BAIDU_DOMAINS:
        raise TranslationError("不支持的百度翻译领域。")
    field = bool(domain)
    salt = str(int(time.time() * 1000))
    # 领域接口签名比通用接口多拼一个 domain：appid+q+salt+domain+key。
    sign = hashlib.md5(
        (appid + text + salt + (domain if field else "") + key).encode("utf-8")
    ).hexdigest()
    form = {
        "q": text,
        "from": _lang(source, BAIDU_LANG, "auto"),
        "to": _lang(target, BAIDU_LANG, "zh"),
        "appid": appid,
        "salt": salt,
        "sign": sign,
    }
    if field:
        form["domain"] = domain
    try:
        with _client(proxy) as client:
            response = client.post(BAIDU_FIELD_URL if field else BAIDU_URL, data=form)
    except httpx.HTTPError as exc:
        raise TranslationError("百度翻译连接失败，请检查网络或代理设置。") from exc
    payload = _json(response, "百度翻译")
    _baidu_error(payload)
    items = payload.get("trans_result") or []
    if not isinstance(items, list) or not items:
        raise TranslationError("百度翻译没有返回译文。")
    lines = [str(item.get("dst") or "") for item in items if isinstance(item, dict)]
    if not any(line.strip() for line in lines):
        raise TranslationError("百度翻译没有返回译文。")
    return "\n".join(lines)


def _baidu_language(text: str, appid: str, key: str, proxy: str) -> str:
    appid = appid.strip()
    key = key.strip()
    if not appid or not key:
        raise TranslationError("请先在翻译设置里填写百度翻译 AppID 和密钥。")
    salt = str(int(time.time() * 1000))
    sign = hashlib.md5((appid + text + salt + key).encode("utf-8")).hexdigest()
    form = {"q": text, "appid": appid, "salt": salt, "sign": sign}
    try:
        with _client(proxy) as client:
            response = client.post(BAIDU_LANGUAGE_URL, data=form)
    except httpx.HTTPError as exc:
        raise TranslationError("百度翻译连接失败，请检查网络或代理设置。") from exc
    payload = _json(response, "百度翻译")
    _baidu_error(payload)
    data = payload.get("data")
    src = data.get("src") if isinstance(data, dict) else ""
    if not src:
        raise TranslationError("百度翻译没有返回识别语种。")
    return str(src)


def _google(text: str, source: str, target: str, key: str, proxy: str) -> str:
    key = key.strip()
    if not key:
        raise TranslationError("请先在翻译设置里填写 Google 翻译 API Key。")
    body: dict[str, Any] = {
        "q": text,
        "target": _lang(target, _GOOGLE_LANG, "zh-CN"),
        "format": "text",
    }
    source_code = _lang(source, _GOOGLE_LANG, "")
    if source_code:
        body["source"] = source_code
    try:
        with _client(proxy) as client:
            # 密钥走 header 而不是 URL query：避免 uvicorn access log 把 key 记进日志。
            response = client.post(
                GOOGLE_URL,
                headers={"X-Goog-Api-Key": key},
                json=body,
            )
    except httpx.HTTPError as exc:
        raise TranslationError("Google 翻译连接失败，请检查网络或代理设置。") from exc
    payload = _json(response, "Google 翻译")
    error = payload.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
        raise TranslationError(f"Google 翻译错误：{message or '未知错误'}")
    data = payload.get("data")
    translations = data.get("translations") if isinstance(data, dict) else None
    if not isinstance(translations, list) or not translations:
        raise TranslationError("Google 翻译没有返回译文。")
    first = translations[0]
    text_out = str(first.get("translatedText") or "") if isinstance(first, dict) else ""
    if not text_out.strip():
        raise TranslationError("Google 翻译没有返回译文。")
    return html.unescape(text_out)


def _google_language(text: str, key: str, proxy: str) -> str:
    key = key.strip()
    if not key:
        raise TranslationError("请先在翻译设置里填写 Google 翻译 API Key。")
    try:
        with _client(proxy) as client:
            response = client.post(
                GOOGLE_DETECT_URL,
                headers={"X-Goog-Api-Key": key},
                json={"q": text},
            )
    except httpx.HTTPError as exc:
        raise TranslationError("Google 翻译连接失败，请检查网络或代理设置。") from exc
    payload = _json(response, "Google 翻译")
    error = payload.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
        raise TranslationError(f"Google 翻译错误：{message or '未知错误'}")
    data = payload.get("data")
    detections = data.get("detections") if isinstance(data, dict) else None
    if not isinstance(detections, list) or not detections or not detections[0]:
        raise TranslationError("Google 翻译没有返回识别语种。")
    first = detections[0][0]
    language = str(first.get("language") or "") if isinstance(first, dict) else ""
    if not language:
        raise TranslationError("Google 翻译没有返回识别语种。")
    return language


def detect_language(
    text: str,
    provider: str,
    *,
    baidu_appid: str = "",
    baidu_key: str = "",
    google_key: str = "",
    proxy: str = "",
) -> str:
    """识别文本语种；失败抛 `TranslationError`。"""
    value = (text or "").strip()
    if not value:
        raise TranslationError("请输入要识别的文本。")
    if len(value.encode("utf-8")) > MAX_DETECT_BYTES:
        raise TranslationError(f"语种识别单次最多 {MAX_DETECT_BYTES} 字节，请缩短文本。")
    name = (provider or "").strip().lower()
    if name == "baidu":
        return _baidu_language(value, baidu_appid, baidu_key, proxy)
    if name == "google":
        return _google_language(value, google_key, proxy)
    raise TranslationError("不支持的翻译服务，仅支持百度 / Google。")


def translate(
    text: str,
    provider: str,
    source: str = "auto",
    target: str = "zh",
    *,
    baidu_appid: str = "",
    baidu_key: str = "",
    google_key: str = "",
    proxy: str = "",
    domain: str = "",
) -> str:
    """翻译一段文本；失败抛 `TranslationError`。"""
    value = (text or "").strip()
    if not value:
        raise TranslationError("请输入要翻译的文本。")
    if len(value) > MAX_CHARS:
        raise TranslationError(f"单次最多翻译 {MAX_CHARS} 字符，请分段。")
    name = (provider or "").strip().lower()
    if name == "baidu":
        return _baidu(value, source, target, baidu_appid, baidu_key, proxy, domain)
    if name == "google":
        return _google(value, source, target, google_key, proxy)
    raise TranslationError("不支持的翻译服务，仅支持百度 / Google。")
