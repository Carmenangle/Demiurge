"""翻译入口：业务在 services/translation（通用）与 translation_advanced（开放平台高级通道）。

本层只做入参校验、上传限流与错误转译；AppID/密钥随请求传入，后端不落盘。
"""

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.services import translation, translation_advanced

router = APIRouter()


class TranslateRequest(BaseModel):
    text: str = ""
    provider: str = "baidu"       # baidu | google
    source: str = "auto"          # auto/zh/en/ja/ko/fr/de/ru/es/pt
    target: str = "zh"
    domain: str = ""              # medicine/finance/electronics/mechanics/novel
    baidu_appid: str = ""
    baidu_key: str = ""
    google_key: str = ""
    proxy: str = ""               # 显式代理；空＝直连（不读系统 env）


class DetectRequest(BaseModel):
    text: str = ""
    provider: str = "baidu"
    baidu_appid: str = ""
    baidu_key: str = ""
    google_key: str = ""
    proxy: str = ""


class LlmTextRequest(BaseModel):
    text: str = ""
    source: str = "auto"
    target: str = "zh"
    reference: str = ""
    baidu_appid: str = ""
    baidu_key: str = ""
    proxy: str = ""


def _read_upload(file: UploadFile, limit: int, label: str) -> bytes:
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(
            status_code=400,
            detail=f"{label}不能超过 {limit // (1024 * 1024)}MB。",
        )
    if not data:
        raise HTTPException(status_code=400, detail=f"请上传{label}。")
    return data


@router.post("/text")
def translate_text(req: TranslateRequest) -> dict[str, object]:
    """翻译文本；密钥随请求传入，后端不落盘。"""
    try:
        text = translation.translate(
            req.text, req.provider, req.source, req.target,
            baidu_appid=req.baidu_appid,
            baidu_key=req.baidu_key,
            google_key=req.google_key,
            proxy=req.proxy,
            domain=req.domain,
        )
    except translation.TranslationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"text": text, "provider": (req.provider or "").strip().lower()}


@router.post("/detect")
def detect_language(req: DetectRequest) -> dict[str, object]:
    """识别文本语种；与翻译共用同一组凭据。"""
    try:
        language = translation.detect_language(
            req.text, req.provider,
            baidu_appid=req.baidu_appid,
            baidu_key=req.baidu_key,
            google_key=req.google_key,
            proxy=req.proxy,
        )
    except translation.TranslationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"language": language, "provider": (req.provider or "").strip().lower()}


@router.post("/llm/text")
def llm_text(req: LlmTextRequest) -> dict[str, object]:
    """百度翻译开放平台大模型文本翻译。"""
    try:
        text = translation_advanced.translate_text(
            req.text, req.source, req.target,
            appid=req.baidu_appid,
            key=req.baidu_key,
            reference=req.reference,
            proxy=req.proxy,
        )
    except translation_advanced.TranslationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"text": text, "provider": "baidu-llm"}


@router.post("/image")
def image(
    file: UploadFile = File(...),
    source: str = Form("auto"),
    target: str = Form("zh"),
    paste: int = Form(1),
    baidu_appid: str = Form(""),
    baidu_key: str = Form(""),
    proxy: str = Form(""),
) -> dict[str, object]:
    """百度翻译开放平台图片翻译；上传上限 4MB。"""
    content = _read_upload(file, 4 * 1024 * 1024, "图片")
    try:
        result = translation_advanced.translate_image(
            content, file.filename or "", file.content_type or "",
            source, target,
            appid=baidu_appid,
            key=baidu_key,
            paste=paste,
            proxy=proxy,
        )
    except translation_advanced.TranslationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**result, "provider": "baidu-image"}


@router.post("/speech")
def speech(
    file: UploadFile = File(...),
    source: str = Form("zh"),
    target: str = Form("en"),
    baidu_appid: str = Form(""),
    baidu_key: str = Form(""),
    proxy: str = Form(""),
) -> dict[str, object]:
    """百度翻译开放平台语音翻译；原始音频上限 25MB，转码后受 60s/4MB 限制。"""
    content = _read_upload(file, 25 * 1024 * 1024, "音频")
    try:
        result = translation_advanced.translate_speech(
            content, file.filename or "", source, target,
            appid=baidu_appid,
            key=baidu_key,
            proxy=proxy,
        )
    except translation_advanced.TranslationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**result, "provider": "baidu-speech"}


@router.post("/document")
def document(
    file: UploadFile = File(...),
    source: str = Form("auto"),
    target: str = Form("zh"),
    output_format: str = Form(""),
    translate_images: bool = Form(False),
    baidu_appid: str = Form(""),
    baidu_key: str = Form(""),
    proxy: str = Form(""),
) -> dict[str, object]:
    """百度翻译开放平台大模型文档翻译；同步轮询到完成或 3 分钟超时。"""
    content = _read_upload(file, 50 * 1024 * 1024, "文档")
    try:
        result = translation_advanced.translate_document(
            content, file.filename or "", source, target,
            appid=baidu_appid,
            key=baidu_key,
            output_format=output_format,
            translate_images=translate_images,
            proxy=proxy,
        )
    except translation_advanced.TranslationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**result, "provider": "baidu-document"}
