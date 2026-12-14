"""百度翻译开放平台高级通道：大模型文本 / 图片 / 语音 / 文档。

全部通道复用调用方传入的开放平台 AppID + 密钥；文本/图片走 MD5 签名，
语音/文档走 HMAC-SHA256 请求头。密钥不落盘、不写日志，网络客户端显式
`trust_env=False`，代理只认调用方传入的地址。所有失败收成 `TranslationError`。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from app.services import audio_merge
from app.services.translation import BAIDU_LANG, TranslationError

LLM_TEXT_URL = "https://fanyi-api.baidu.com/ait/api/aiTextTranslate"
IMAGE_URL = "https://fanyi-api.baidu.com/api/trans/sdk/picture"
SPEECH_URL = "https://fanyi-api.baidu.com/api/trans/v2/voicetrans"
DOC_CREATE_URL = "https://fanyi-api.baidu.com/transapi/doctrans/createjob/trans"
DOC_QUERY_URL = "https://fanyi-api.baidu.com/transapi/doctrans/query/trans"

TEXT_MAX_CHARS = 6000
IMAGE_MAX_BYTES = 4 * 1024 * 1024
SPEECH_MAX_BASE64 = 4 * 1024 * 1024
DOC_MAX_BYTES = 50 * 1024 * 1024
DOC_POLL_SECONDS = 2.0
DOC_TIMEOUT = 180.0

IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
IMAGE_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
IMAGE_MIME_EXT = {"image/jpeg": "jpg", "image/png": "png"}
DOC_FORMATS = {
    "doc", "docx", "pdf", "xls", "xlsx", "html", "htm", "ppt", "pptx", "txt", "xml",
}
DOC_OUTPUTS = {
    "doc": {"docx", "pdf"}, "docx": {"docx", "pdf"}, "pdf": {"docx", "pdf"},
    "xls": {"xlsx"}, "xlsx": {"xlsx"}, "html": {"html"}, "htm": {"html"},
    "ppt": {"pptx"}, "pptx": {"pptx"}, "txt": {"txt"}, "xml": {"xml"},
}
DOC_DEFAULT_OUTPUT = {
    "doc": "docx", "docx": "docx", "pdf": "docx", "xls": "xlsx", "xlsx": "xlsx",
    "html": "html", "htm": "html", "ppt": "pptx", "pptx": "pptx", "txt": "txt",
    "xml": "xml",
}

_ERRORS = {
    "1": "百度翻译开放平台服务开小差，请稍后重试。",
    "2": "百度翻译开放平台服务处理超时，请稍后重试。",
    "4": "百度翻译开放平台集群超限额，请稍后重试。",
    "6": "百度翻译开放平台未授权：请确认已开通对应服务。",
    "18": "百度翻译开放平台调用频率超限，请稍后重试。",
    "19": "百度翻译开放平台用量超限：请检查字符/次数包额度。",
    "100": "百度翻译开放平台请求参数不合法。",
    "110": "百度翻译开放平台 access_token 已失效，请重试。",
    "111": "百度翻译开放平台 access_token 已过期，请重试。",
    "20000": "百度翻译开放平台不支持该语言方向。",
    "20003": "请求内容存在安全风险，已被百度拦截。",
    "20200": "语音翻译请求失败，请重试。",
    "20201": "语音数据超过 4MB 限制，请缩短后重试。",
    "20202": "音频格式不支持，请转换为 PCM / WAV。",
    "216100": "百度翻译开放平台请求参数不合法。",
    "216110": "百度翻译开放平台鉴权失败：请检查 AppID 与密钥。",
    "216202": "请求体过大：文档翻译单次不超过 50MB。",
    "282000": "百度翻译开放平台内部错误，请稍后重试。",
    "282003": "百度翻译开放平台缺少必填参数。",
    "282004": "百度翻译开放平台请求体无法解析。",
    "31001": "百度翻译开放平台鉴权错误，请重试。",
    "31005": "百度翻译开放平台用量已超限。",
    "31006": "百度翻译开放平台鉴权流控异常，请重试。",
    "31101": "大模型翻译请求超时，请稍后重试。",
    "31102": "大模型翻译系统错误，请稍后重试。",
    "31103": "大模型翻译参数为空或格式有误。",
    "31104": "大模型翻译访问频率受限，请稍后重试。",
    "31105": "大模型翻译不支持该目标语言方向。",
    "31106": "翻译原文超过最大长度（6000 字符），请缩短后重试。",
    "31201": "翻译原文太长（最长 6000 字符），请缩短后重试。",
    "31202": "翻译原文为空。",
    "31203": "翻译参数不合法。",
    "54000": "百度翻译开放平台缺少必填参数。",
    "54001": "百度翻译开放平台签名错误：请检查 AppID 与密钥。",
    "54003": "百度翻译开放平台访问频率受限，请稍后重试。",
    "54004": "百度翻译账户余额不足。",
    "54005": "长文本请求过于频繁，请稍后重试。",
    "58001": "百度翻译开放平台不支持该语言方向。",
    "58002": "百度翻译开放平台服务已关闭。",
    "69001": "上传图片数据有误，请换一张图片重试。",
    "69002": "图片识别超时，请稍后重试。",
    "69003": "图片内容识别失败，请换一张图片重试。",
    "69004": "图片中没有识别到文字。",
    "69005": "图片超过 4MB 限制，请压缩后重试。",
    "69006": "图片尺寸不符合要求（最短边 ≥30px、最长边 ≤4096px、长宽比 ≤3:1）。",
    "69007": "图片格式不支持，请使用 JPG / PNG。",
    "69012": "图片贴合参数异常。",
}


def _client(proxy: str = "", timeout: float = 60.0) -> httpx.Client:
    client_kw: dict[str, Any] = {"timeout": timeout, "trust_env": False}
    if proxy.strip():
        client_kw["proxy"] = proxy.strip()
    return httpx.Client(**client_kw)


def _post(url: str, *, proxy: str, timeout: float = 60.0, **kwargs: Any) -> dict[str, Any]:
    try:
        with _client(proxy, timeout) as client:
            response = client.post(url, **kwargs)
    except httpx.HTTPError as exc:
        raise TranslationError("百度翻译开放平台连接失败，请检查网络或代理设置。") from exc
    if response.status_code >= 400:
        raise TranslationError(f"百度翻译开放平台返回 HTTP {response.status_code}。")
    try:
        payload = response.json()
    except ValueError as exc:
        raise TranslationError("百度翻译开放平台返回了无法解析的内容。") from exc
    if not isinstance(payload, dict):
        raise TranslationError("百度翻译开放平台返回格式异常。")
    return payload


def _credentials(appid: str, key: str) -> tuple[str, str]:
    appid = appid.strip()
    key = key.strip()
    if not appid or not key:
        raise TranslationError("请先填写百度翻译开放平台 AppID 与密钥。")
    return appid, key


def _code(payload: dict[str, Any]) -> str:
    raw = payload.get("error_code")
    if raw is None:
        raw = payload.get("code")
    if raw is None:
        return ""
    code = str(raw).strip()
    return "0" if code == "0.0" else code


def _raise_error(payload: dict[str, Any]) -> None:
    code = _code(payload)
    if code in ("", "0"):
        return
    raise TranslationError(_ERRORS.get(code) or f"百度翻译开放平台错误（{code}）。")


def _md5_sign(appid: str, text: str, salt: str, key: str) -> str:
    return hashlib.md5(f"{appid}{text}{salt}{key}".encode("utf-8")).hexdigest()


def _hmac_sign(appid: str, key: str, timestamp: str, payload: str) -> str:
    message = f"{appid}{timestamp}{payload}".encode("utf-8")
    digest = hmac.new(key.encode("utf-8"), message, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _signed_headers(appid: str, key: str, timestamp: str, payload: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-Appid": appid,
        "X-Timestamp": timestamp,
        "X-Sign": _hmac_sign(appid, key, timestamp, payload),
    }


def _lang(value: str, fallback: str) -> str:
    return BAIDU_LANG.get((value or "").strip().lower(), fallback)


def _target_lang(target: str) -> str:
    code = _lang(target, "zh")
    if code == "auto":
        raise TranslationError("目标语言不能是自动检测。")
    return code


def _basename(value: str, fallback: str) -> str:
    name = (value or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name or fallback


def translate_text(
    text: str, source: str, target: str, *,
    appid: str, key: str, reference: str = "", proxy: str = "",
) -> str:
    """大模型文本翻译；单次最多 6000 字符。"""
    value = (text or "").strip()
    if not value:
        raise TranslationError("请输入要翻译的文本。")
    if len(value) > TEXT_MAX_CHARS:
        raise TranslationError(f"大模型翻译单次最多 {TEXT_MAX_CHARS} 字符，请分段。")
    appid, key = _credentials(appid, key)
    salt = str(int(time.time() * 1000))
    form: dict[str, str] = {
        "appid": appid,
        "q": value,
        "from": _lang(source, "auto"),
        "to": _target_lang(target),
        "salt": salt,
        "sign": _md5_sign(appid, value, salt, key),
    }
    if reference.strip():
        form["reference"] = reference.strip()
    payload = _post(LLM_TEXT_URL, data=form, proxy=proxy)
    _raise_error(payload)
    items = payload.get("trans_result")
    if not isinstance(items, list) or not items:
        raise TranslationError("大模型翻译没有返回译文。")
    lines = [str(item.get("dst") or "") for item in items if isinstance(item, dict)]
    if not any(line.strip() for line in lines):
        raise TranslationError("大模型翻译没有返回译文。")
    return "\n".join(lines)


def _image_mime(payload: bytes) -> str:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return "image/jpeg"


def translate_image(
    content: bytes, filename: str, content_type: str, source: str, target: str, *,
    appid: str, key: str, paste: int = 1, proxy: str = "",
) -> dict[str, Any]:
    """整图 OCR + 翻译；paste=1 返回整图贴合，2 返回分块贴合。"""
    if not content:
        raise TranslationError("请上传要翻译的图片。")
    if len(content) > IMAGE_MAX_BYTES:
        raise TranslationError("图片不能超过 4MB，请压缩后重试。")
    appid, key = _credentials(appid, key)
    name = _basename(filename, "image.png")
    ext = Path(name).suffix.lower()
    if ext not in IMAGE_EXTS:
        mime_ext = IMAGE_MIME_EXT.get((content_type or "").strip().lower())
        if not mime_ext:
            raise TranslationError("图片格式不支持，请使用 JPG / PNG。")
        name = f"image.{mime_ext}"
        ext = f".{mime_ext}"
    if paste not in (0, 1, 2):
        raise TranslationError("图片贴合参数只能是 0、1 或 2。")
    salt = str(int(time.time() * 1000))
    image_md5 = hashlib.md5(content).hexdigest()
    sign = hashlib.md5(
        f"{appid}{image_md5}{salt}APICUIDmac{key}".encode("utf-8")
    ).hexdigest()
    payload = _post(
        IMAGE_URL,
        data={
            "from": _lang(source, "auto"),
            "to": _target_lang(target),
            "appid": appid,
            "salt": salt,
            "cuid": "APICUID",
            "mac": "mac",
            "version": "3",
            "paste": str(paste),
            "sign": sign,
        },
        files={"image": (name, content, IMAGE_MIME[ext])},
        proxy=proxy,
    )
    _raise_error(payload)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise TranslationError("图片翻译没有返回结果。")
    segments: list[dict[str, str]] = []
    raw_content = data.get("content")
    if isinstance(raw_content, list):
        for item in raw_content:
            if not isinstance(item, dict):
                continue
            src = str(item.get("src") or "")
            dst = str(item.get("dst") or "")
            if src or dst:
                segments.append({"src": src, "dst": dst})
    source_text = str(data.get("sumSrc") or "")
    target_text = str(data.get("sumDst") or "")
    if not source_text:
        source_text = "\n".join(item["src"] for item in segments if item["src"])
    if not target_text:
        target_text = "\n".join(item["dst"] for item in segments if item["dst"])
    if not target_text.strip():
        raise TranslationError("图片翻译没有识别到可翻译的文字。")

    paste_img = str(data.get("pasteImg") or "").strip()
    image_url = ""
    if paste_img.startswith(("http://", "https://")):
        image_url = paste_img
    elif paste_img:
        if paste_img.startswith("data:"):
            paste_img = paste_img.split(",", 1)[-1]
        raw_head = b""
        try:
            raw_head = base64.b64decode(paste_img[:128], validate=False)
        except (ValueError, TypeError):
            raw_head = b""
        image_url = f"data:{_image_mime(raw_head)};base64,{paste_img}"
    return {
        "image": image_url,
        "sourceText": source_text,
        "targetText": target_text,
        "segments": segments,
    }


def _prepare_audio(content: bytes, filename: str, *, allow_wav: bool) -> tuple[bytes, str]:
    if not content:
        raise TranslationError("请上传要翻译的语音。")
    suffix = Path(_basename(filename, "voice.bin")).suffix.lower() or ".bin"
    exe = audio_merge.find_ffmpeg()
    if not exe:
        if suffix == ".pcm":
            return content, "pcm"
        if suffix == ".wav" and allow_wav:
            return content, "wav"
        raise TranslationError(
            "未找到 ffmpeg：该语种的语音翻译需要先转成 16kHz/16bit/单声道 PCM。"
            "请安装 ffmpeg 或配置 ComfyUI 路径。"
        )
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"input{suffix}"
        src.write_bytes(content)
        duration = audio_merge.probe_duration(src, exe)
        if duration is not None and duration > 60:
            raise TranslationError(f"语音时长 {duration:.1f}s 超过 60s 限制，请截短后重试。")
        out = Path(tmp) / "voice.pcm"
        try:
            proc = subprocess.run(
                [exe, "-y", "-i", str(src), "-f", "s16le", "-acodec", "pcm_s16le",
                 "-ar", "16000", "-ac", "1", str(out)],
                capture_output=True, text=True, timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise TranslationError("音频转码失败，请检查 ffmpeg 是否可用。") from exc
        if proc.returncode != 0 or not out.is_file():
            raise TranslationError("音频转码失败：请确认输入是有效的音频文件。")
        pcm = out.read_bytes()
    if not pcm:
        raise TranslationError("音频转码结果为空。")
    return pcm, "pcm"


def _speech_languages(source: str, target: str) -> tuple[str, str]:
    src = _lang(source, "")
    tgt = _target_lang(target)
    if not src or src == "auto":
        raise TranslationError("语音翻译需要指定源语言（不支持自动检测）。")
    if src == tgt:
        raise TranslationError("源语言与目标语言不能相同。")
    src_major = src in {"zh", "en"}
    tgt_major = tgt in {"zh", "en"}
    if not src_major and not tgt_major:
        raise TranslationError("语音翻译仅支持中/英 ↔ 其他语言，不支持其他语言之间互译。")
    return src, tgt


def translate_speech(
    content: bytes, filename: str, source: str, target: str, *,
    appid: str, key: str, proxy: str = "",
) -> dict[str, Any]:
    """语音识别 + 翻译 + 译文 TTS；音频需 ≤60s，base64 后 ≤4MB。"""
    src, tgt = _speech_languages(source, target)
    appid, key = _credentials(appid, key)
    audio, audio_format = _prepare_audio(content, filename, allow_wav=src == "zh")
    voice = base64.b64encode(audio).decode("ascii")
    if len(voice) > SPEECH_MAX_BASE64:
        raise TranslationError("音频 base64 编码后超过 4MB 限制，请缩短后重试。")
    timestamp = str(int(time.time()))
    payload = _post(
        SPEECH_URL,
        headers=_signed_headers(appid, key, timestamp, voice),
        json={"from": src, "to": tgt, "format": audio_format, "voice": voice},
        proxy=proxy,
        timeout=120.0,
    )
    _raise_error(payload)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise TranslationError("语音翻译没有返回结果。")
    source_text = str(data.get("source") or "")
    target_text = str(data.get("target") or "")
    if not target_text.strip():
        raise TranslationError("语音翻译没有返回译文。")
    return {
        "source": source_text,
        "target": target_text,
        "tts": str(data.get("target_tts") or ""),
    }


def translate_document(
    content: bytes, filename: str, source: str, target: str, *,
    appid: str, key: str, output_format: str = "",
    translate_images: bool = False, proxy: str = "",
    poll_seconds: float = DOC_POLL_SECONDS, timeout: float = DOC_TIMEOUT,
) -> dict[str, Any]:
    """提交大模型文档翻译任务并轮询到成功；返回译文文件下载地址。"""
    if not content:
        raise TranslationError("请上传要翻译的文档。")
    if len(content) > DOC_MAX_BYTES:
        raise TranslationError("文档不能超过 50MB，请压缩后重试。")
    appid, key = _credentials(appid, key)
    name = _basename(filename, "document.txt")
    ext = Path(name).suffix.lower().lstrip(".")
    if ext not in DOC_FORMATS:
        raise TranslationError(
            "文档格式不支持，请使用 Word / PDF / Excel / PPT / HTML / TXT / XML。"
        )
    out = (output_format or DOC_DEFAULT_OUTPUT[ext]).strip().lower()
    if out not in DOC_OUTPUTS[ext]:
        allowed = " / ".join(sorted(DOC_OUTPUTS[ext]))
        raise TranslationError(f"该文档只能输出为 {allowed}，请重新选择。")
    prefix = Path(name).stem[:50] or "translated"
    body = {
        "from": _lang(source, "auto"),
        "to": _target_lang(target),
        "input": {
            "content": base64.b64encode(content).decode("ascii"),
            "format": ext,
            "filename": name,
            "transImage": 1 if translate_images else 0,
            "modelType": "llm",
        },
        "output": {"format": out, "mode": 1},
    }
    raw_body = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(time.time()))
    created = _post(
        DOC_CREATE_URL,
        headers=_signed_headers(appid, key, timestamp, raw_body.decode("utf-8")),
        content=raw_body,
        proxy=proxy,
        timeout=120.0,
    )
    _raise_error(created)
    result = created.get("data")
    request_id = str(result.get("requestId") or "") if isinstance(result, dict) else ""
    if not request_id:
        raise TranslationError("文档翻译没有返回任务 ID。")

    deadline = time.monotonic() + max(timeout, 0)
    while time.monotonic() < deadline:
        if poll_seconds > 0:
            time.sleep(poll_seconds)
        query = json.dumps({"requestId": request_id}, separators=(",", ":"))
        timestamp = str(int(time.time()))
        payload = _post(
            DOC_QUERY_URL,
            headers=_signed_headers(appid, key, timestamp, query),
            content=query.encode("utf-8"),
            proxy=proxy,
            timeout=30.0,
        )
        _raise_error(payload)
        data = payload.get("data")
        if not isinstance(data, dict):
            continue
        raw_status = data.get("status")
        try:
            status = -1 if raw_status is None else int(raw_status)
        except (TypeError, ValueError) as exc:
            raise TranslationError(f"文档翻译返回了未知状态：{raw_status}") from exc
        if status == 1:
            url = str(data.get("fileSrcUrl") or "").strip()
            if not url.startswith(("http://", "https://")):
                raise TranslationError("文档翻译成功，但没有返回下载地址。")
            doc_format = str(data.get("outPutDocType") or out)
            return {
                "id": request_id,
                "status": "Succeeded",
                "url": url,
                "filename": str(data.get("name") or f"{prefix}.{doc_format}"),
                "format": doc_format,
                "size": 0,
                "source": str(data.get("from") or ""),
                "target": str(data.get("to") or ""),
            }
        if status == 2:
            reason = str(data.get("reason") or "百度侧任务失败").strip()
            raise TranslationError(f"文档翻译失败：{reason}")
        if status != 0:
            raise TranslationError(f"文档翻译返回了未知状态：{raw_status}")
    raise TranslationError(
        "文档翻译超过 3 分钟仍未完成，请稍后重试；任务可能已在百度侧继续处理。"
    )
