import { apiPost, apiUpload } from "./client";

export type TranslateProvider = "baidu" | "google";

export interface TranslateInput {
  text: string;
  provider: TranslateProvider;
  source: string;   // auto/zh/en/ja/ko/fr/de/ru/es/pt
  target: string;   // zh/en/ja/ko/fr/de/ru/es/pt
  domain: string;   // 百度开放平台垂直领域；空=通用
  baiduAppId: string;
  baiduKey: string;
  googleKey: string;
  proxy: string;
}

export interface TranslateResult {
  text: string;
  provider: string;
}

export interface DetectInput {
  text: string;
  provider: TranslateProvider;
  baiduAppId: string;
  baiduKey: string;
  googleKey: string;
  proxy: string;
}

export interface DetectResult {
  language: string;
  provider: string;
}

/** 文本翻译：后端转发百度/Google，密钥随请求传入（不落后端盘）。 */
export function translateText(input: TranslateInput) {
  return apiPost<TranslateResult>("/translate/text", {
    text: input.text,
    provider: input.provider,
    source: input.source,
    target: input.target,
    domain: input.domain,
    baidu_appid: input.baiduAppId,
    baidu_key: input.baiduKey,
    google_key: input.googleKey,
    proxy: input.proxy,
  }, 30_000);
}

/** 语种识别：百度 / Google 各走各的识别端点。 */
export function detectLanguage(input: DetectInput) {
  return apiPost<DetectResult>("/translate/detect", {
    text: input.text,
    provider: input.provider,
    baidu_appid: input.baiduAppId,
    baidu_key: input.baiduKey,
    google_key: input.googleKey,
    proxy: input.proxy,
  }, 30_000);
}

// ---------------------------------------------------------------------------
// 百度翻译开放平台：大模型文本 / 图片 / 语音 / 文档，共用同一组 AppID + 密钥。
// ---------------------------------------------------------------------------

export interface BaiduAdvancedInput {
  baiduAppId: string;
  baiduKey: string;
  proxy: string;
}

export interface LlmTextInput extends BaiduAdvancedInput {
  text: string;
  source: string;
  target: string;
  reference: string;
}

export interface LlmTextResult {
  text: string;
  provider: string;
}

export interface ImageTranslationInput extends BaiduAdvancedInput {
  file: File;
  source: string;
  target: string;
  paste: 0 | 1 | 2;
}

export interface ImageTranslationSegment {
  src: string;
  dst: string;
}

export interface ImageTranslationResult {
  image: string;
  sourceText: string;
  targetText: string;
  segments: ImageTranslationSegment[];
  provider: string;
}

export interface SpeechTranslationInput extends BaiduAdvancedInput {
  file: File;
  source: string;
  target: string;
}

export interface SpeechTranslationResult {
  source: string;
  target: string;
  tts: string;
  provider: string;
}

export interface DocumentTranslationInput extends BaiduAdvancedInput {
  file: File;
  source: string;
  target: string;
  outputFormat: string;
  translateImages: boolean;
}

export interface DocumentTranslationResult {
  id: string;
  status: string;
  url: string;
  filename: string;
  format: string;
  size: number;
  source: string;
  target: string;
  provider: string;
}

export function translateLlmText(input: LlmTextInput) {
  return apiPost<LlmTextResult>("/translate/llm/text", {
    text: input.text,
    source: input.source,
    target: input.target,
    reference: input.reference,
    baidu_appid: input.baiduAppId,
    baidu_key: input.baiduKey,
    proxy: input.proxy,
  }, 120_000);
}

export function translateImage(input: ImageTranslationInput) {
  const form = new FormData();
  form.append("file", input.file, input.file.name);
  form.append("source", input.source);
  form.append("target", input.target);
  form.append("paste", String(input.paste));
  form.append("baidu_appid", input.baiduAppId);
  form.append("baidu_key", input.baiduKey);
  form.append("proxy", input.proxy);
  return apiUpload<ImageTranslationResult>("/translate/image", form, 60_000);
}

export function translateSpeech(input: SpeechTranslationInput) {
  const form = new FormData();
  form.append("file", input.file, input.file.name);
  form.append("source", input.source);
  form.append("target", input.target);
  form.append("baidu_appid", input.baiduAppId);
  form.append("baidu_key", input.baiduKey);
  form.append("proxy", input.proxy);
  return apiUpload<SpeechTranslationResult>("/translate/speech", form, 120_000);
}

export function translateDocument(input: DocumentTranslationInput) {
  const form = new FormData();
  form.append("file", input.file, input.file.name);
  form.append("source", input.source);
  form.append("target", input.target);
  form.append("output_format", input.outputFormat);
  form.append("translate_images", input.translateImages ? "true" : "false");
  form.append("baidu_appid", input.baiduAppId);
  form.append("baidu_key", input.baiduKey);
  form.append("proxy", input.proxy);
  return apiUpload<DocumentTranslationResult>("/translate/document", form, 300_000);
}
