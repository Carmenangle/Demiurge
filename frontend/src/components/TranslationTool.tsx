import { useEffect, useRef, useState } from "react";
import {
  ArrowLeftRight, Clipboard, FileText, Image as ImageIcon, Languages, Mic, Settings2,
} from "lucide-react";
import {
  detectLanguage, translateDocument, translateImage, translateLlmText, translateSpeech,
  translateText,
  type DocumentTranslationResult, type ImageTranslationResult, type SpeechTranslationResult,
  type DetectResult, type TranslateProvider,
} from "../api/translate";
import { effectiveGlobalProxyUrl } from "../lib/modelProxy";
import type { Settings } from "../stores/settings";

const LANGS = [
  { code: "zh", label: "中文" },
  { code: "en", label: "英语" },
  { code: "ja", label: "日语" },
  { code: "ko", label: "韩语" },
  { code: "fr", label: "法语" },
  { code: "de", label: "德语" },
  { code: "ru", label: "俄语" },
  { code: "es", label: "西班牙语" },
  { code: "pt", label: "葡萄牙语" },
];

const PROVIDERS: { value: TranslateProvider; label: string }[] = [
  { value: "baidu", label: "百度翻译" },
  { value: "google", label: "Google 翻译" },
];

// 百度开放平台垂直领域；空=通用接口。方向限制由百度侧处理（不支持时回落通用）。
const DOMAINS = [
  { value: "", label: "通用文本" },
  { value: "medicine", label: "生物医药" },
  { value: "finance", label: "金融财经" },
  { value: "electronics", label: "电子科技" },
  { value: "mechanics", label: "水利机械" },
  { value: "novel", label: "网络文学" },
];

const DOC_OUTPUTS: Record<string, { value: string; label: string }[]> = {
  doc: [{ value: "docx", label: "Word（docx）" }, { value: "pdf", label: "PDF" }],
  docx: [{ value: "docx", label: "Word（docx）" }, { value: "pdf", label: "PDF" }],
  pdf: [{ value: "docx", label: "Word（docx）" }, { value: "pdf", label: "PDF" }],
  xls: [{ value: "xlsx", label: "Excel（xlsx）" }],
  xlsx: [{ value: "xlsx", label: "Excel（xlsx）" }],
  html: [{ value: "html", label: "HTML" }],
  htm: [{ value: "html", label: "HTML" }],
  ppt: [{ value: "pptx", label: "PowerPoint（pptx）" }],
  pptx: [{ value: "pptx", label: "PowerPoint（pptx）" }],
  txt: [{ value: "txt", label: "纯文本（txt）" }],
  xml: [{ value: "xml", label: "XML" }],
};
const DOC_DEFAULT_OUTPUT: Record<string, string> = {
  doc: "docx", docx: "docx", pdf: "docx",
  xls: "xlsx", xlsx: "xlsx", html: "html", htm: "html",
  ppt: "pptx", pptx: "pptx", txt: "txt", xml: "xml",
};

const BAIDU_CONSOLE_URL = "https://api.fanyi.baidu.com/api/trans/product/desktop";
const LANG_NAMES: Record<string, string> = {
  zh: "中文", en: "英语", jp: "日语", ja: "日语", kor: "韩语", ko: "韩语",
  fra: "法语", fr: "法语", de: "德语", ru: "俄语", spa: "西班牙语",
  es: "西班牙语", pt: "葡萄牙语", auto: "自动检测",
};

type Mode = "translate" | "detect" | "llm" | "image" | "speech" | "document";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`;
}

function fileExt(name: string): string {
  return name.replace(/\\/g, "/").split("/").pop()?.split(".").pop()?.toLowerCase() || "";
}

/**
 * 翻译工具（多功能工具页 + 右侧快捷工具共用）。
 *
 * 通用文本 / 领域文本 / 语种识别走百度开放平台或 Google；大模型 / 图片 / 语音 / 文档
 * 复用同一组百度开放平台 AppID + 密钥。凭据在请求时随 body/form 发给本机后端，后端不落盘。
 * 翻译是显式动作，不在输入时自动请求（避免按字计费的服务被误触发）。
 */
export function TranslationTool({ settings, update, compact = false }: {
  settings?: Settings;
  update?: (patch: Partial<Settings>) => void;
  compact?: boolean;
}) {
  const provider: TranslateProvider = settings?.translateProvider === "google" ? "google" : "baidu";
  const source = settings?.translateSource || "auto";
  const target = settings?.translateTarget || "zh";
  const usage = settings?.translateUsage || { baidu: 0, google: 0 };

  const [mode, setMode] = useState<Mode>("translate");
  const [domain, setDomain] = useState(settings?.translateDomain || "");
  const [text, setText] = useState("");
  const [reference, setReference] = useState("");
  const [result, setResult] = useState("");
  const [detected, setDetected] = useState<DetectResult | null>(null);
  const [imageResult, setImageResult] = useState<ImageTranslationResult | null>(null);
  const [speechResult, setSpeechResult] = useState<SpeechTranslationResult | null>(null);
  const [documentResult, setDocumentResult] = useState<DocumentTranslationResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [saved, setSaved] = useState(false);
  const [baiduAppId, setBaiduAppId] = useState(settings?.baiduTranslateAppId || "");
  const [baiduKey, setBaiduKey] = useState(settings?.baiduTranslateKey || "");
  const [googleKey, setGoogleKey] = useState(settings?.googleTranslateKey || "");
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [imagePreview, setImagePreview] = useState("");
  const [pasteMode, setPasteMode] = useState<0 | 1 | 2>(1);
  const [speechFile, setSpeechFile] = useState<File | null>(null);
  const [documentFile, setDocumentFile] = useState<File | null>(null);
  const [documentOutput, setDocumentOutput] = useState("");
  const [documentTranslateImages, setDocumentTranslateImages] = useState(false);
  const imageInputRef = useRef<HTMLInputElement>(null);
  const speechInputRef = useRef<HTMLInputElement>(null);
  const documentInputRef = useRef<HTMLInputElement>(null);

  // 水合/外部设置回填时同步草稿；用户正在输入时 settings 不变，不会被覆盖。
  useEffect(() => {
    setBaiduAppId(settings?.baiduTranslateAppId || "");
    setBaiduKey(settings?.baiduTranslateKey || "");
    setGoogleKey(settings?.googleTranslateKey || "");
    setDomain(settings?.translateDomain || "");
  }, [
    settings?.baiduTranslateAppId, settings?.baiduTranslateKey, settings?.googleTranslateKey,
    settings?.translateDomain,
  ]);

  useEffect(() => {
    if (!imageFile) {
      setImagePreview("");
      return;
    }
    const url = URL.createObjectURL(imageFile);
    setImagePreview(url);
    return () => URL.revokeObjectURL(url);
  }, [imageFile]);

  const setPatch = (patch: Partial<Settings>) => update?.(patch);
  const advancedMode = mode === "llm" || mode === "image" || mode === "speech" || mode === "document";
  const baiduKeyReady = !!(baiduAppId.trim() && baiduKey.trim());
  const fileMode = mode === "image" || mode === "speech" || mode === "document";
  const keyReady = advancedMode
    ? baiduKeyReady
    : provider === "baidu" ? baiduKeyReady : !!googleKey.trim();
  const keyHint = advancedMode || provider === "baidu"
    ? "请先在「接口设置」填写百度翻译开放平台 AppID 与密钥"
    : "请先在「接口设置」填写 Google 翻译 API Key";

  const effectiveSource = mode === "speech" && source === "auto" ? "zh" : source;
  // 语音通道不允许同语种互译；默认源/目标撞车时自动落到另一端，且目标下拉不再给同语种选项。
  const effectiveTarget = mode === "speech" && target === effectiveSource
    ? (effectiveSource === "zh" ? "en" : "zh")
    : target;
  const docExt = documentFile ? fileExt(documentFile.name) : "";
  const docOutputs = DOC_OUTPUTS[docExt] || [];
  const docDefaultOutput = DOC_DEFAULT_OUTPUT[docExt] || "";
  const docDefaultLabel = docOutputs.find((item) => item.value === docDefaultOutput)?.label || docDefaultOutput;

  const swap = () => {
    if (source === "auto") {
      setPatch({ translateSource: target, translateTarget: "en" });
      return;
    }
    setPatch({ translateSource: target, translateTarget: source });
  };

  const saveKeys = () => {
    setPatch({
      baiduTranslateAppId: baiduAppId.trim(),
      baiduTranslateKey: baiduKey.trim(),
      googleTranslateKey: googleKey.trim(),
    });
    setSaved(true);
    window.setTimeout(() => setSaved(false), 1500);
  };

  const resetResults = () => {
    setResult("");
    setDetected(null);
    setImageResult(null);
    setSpeechResult(null);
    setDocumentResult(null);
  };

  const run = async () => {
    if (busy || !keyReady) return;
    if (!advancedMode && mode !== "detect" && !text.trim()) return;
    if (mode === "llm" && !text.trim()) return;
    if (mode === "image" && !imageFile) return;
    if (mode === "speech" && !speechFile) return;
    if (mode === "document" && !documentFile) return;
    setBusy(true);
    setError("");
    resetResults();
    try {
      const proxy = settings ? effectiveGlobalProxyUrl(settings) : "";
      if (mode === "detect") {
        const res = await detectLanguage({
          text,
          provider,
          baiduAppId: baiduAppId.trim(),
          baiduKey: baiduKey.trim(),
          googleKey: googleKey.trim(),
          proxy,
        });
        setDetected(res);
      } else if (mode === "translate") {
        const res = await translateText({
          text,
          provider,
          source,
          target,
          domain,
          baiduAppId: baiduAppId.trim(),
          baiduKey: baiduKey.trim(),
          googleKey: googleKey.trim(),
          proxy,
        });
        setResult(res.text);
      } else if (mode === "llm") {
        const res = await translateLlmText({
          text,
          source,
          target,
          reference,
          baiduAppId: baiduAppId.trim(),
          baiduKey: baiduKey.trim(),
          proxy,
        });
        setResult(res.text);
      } else if (mode === "image" && imageFile) {
        const res = await translateImage({
          file: imageFile,
          source,
          target,
          paste: pasteMode,
          baiduAppId: baiduAppId.trim(),
          baiduKey: baiduKey.trim(),
          proxy,
        });
        setImageResult(res);
      } else if (mode === "speech" && speechFile) {
        const res = await translateSpeech({
          file: speechFile,
          source: effectiveSource,
          target: effectiveTarget,
          baiduAppId: baiduAppId.trim(),
          baiduKey: baiduKey.trim(),
          proxy,
        });
        setSpeechResult(res);
      } else if (mode === "document" && documentFile) {
        const res = await translateDocument({
          file: documentFile,
          source,
          target,
          outputFormat: documentOutput,
          translateImages: documentTranslateImages,
          baiduAppId: baiduAppId.trim(),
          baiduKey: baiduKey.trim(),
          proxy,
        });
        setDocumentResult(res);
      }
      if (!advancedMode) {
        // 本应用字符统计（百度没有公开的剩余额度 API；真实余额仍以控制台为准）。
        setPatch({
          translateUsage: {
            ...usage,
            [provider]: (usage[provider] || 0) + text.length,
          },
        });
      }
      // 刚填的密钥顺手保存，下次打开不用再点一次「保存接口设置」。
      setPatch({
        baiduTranslateAppId: baiduAppId.trim(),
        baiduTranslateKey: baiduKey.trim(),
        googleTranslateKey: googleKey.trim(),
      });
    } catch (err) {
      resetResults();
      const fallback = mode === "detect" ? "语种识别失败" : "翻译失败";
      setError(err instanceof Error ? err.message : fallback);
    } finally {
      setBusy(false);
    }
  };

  const shownResult = mode === "detect" && detected
    ? `${LANG_NAMES[detected.language] || detected.language}（${detected.language}）`
    : result;

  const copyValue = async (value: string) => {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch { /* 剪贴板无权限时保持原样 */ }
  };
  const copyResult = () => { void copyValue(shownResult); };

  const clearInput = () => {
    if (mode === "image") {
      setImageFile(null);
      if (imageInputRef.current) imageInputRef.current.value = "";
      return;
    }
    if (mode === "speech") {
      setSpeechFile(null);
      if (speechInputRef.current) speechInputRef.current.value = "";
      return;
    }
    if (mode === "document") {
      setDocumentFile(null);
      setDocumentOutput("");
      setDocumentTranslateImages(false);
      if (documentInputRef.current) documentInputRef.current.value = "";
      return;
    }
    setText("");
  };

  const hasInput = mode === "image"
    ? !!imageFile
    : mode === "speech"
      ? !!speechFile
      : mode === "document"
        ? !!documentFile
        : !!text.trim();
  const actionLabel = mode === "detect"
    ? "识别语种"
    : mode === "translate"
      ? "翻译"
      : mode === "llm"
        ? "大模型翻译"
        : mode === "image"
          ? "翻译图片"
          : mode === "speech"
            ? "翻译语音"
            : "翻译文档";
  const ttsUrl = speechResult?.tts
    ? (speechResult.tts.startsWith("data:") ? speechResult.tts : `data:audio/mpeg;base64,${speechResult.tts}`)
    : "";
  if (!settings || !update) {
    return <p className="translation-hint">翻译工具需要主界面的设置上下文，请从多功能工具或右侧快捷工具打开。</p>;
  }

  return (
    <div className={`translation-tool${compact ? " is-compact" : ""}`}>
      <div className="translation-mode" role="tablist" aria-label="翻译任务">
        <button
          type="button" role="tab" aria-selected={mode === "translate"}
          className={mode === "translate" ? "active" : ""}
          onClick={() => { setMode("translate"); setError(""); }}
        >翻译文本</button>
        <button
          type="button" role="tab" aria-selected={mode === "llm"}
          className={mode === "llm" ? "active" : ""}
          onClick={() => { setMode("llm"); setError(""); }}
        >大模型</button>
        <button
          type="button" role="tab" aria-selected={mode === "image"}
          className={mode === "image" ? "active" : ""}
          onClick={() => { setMode("image"); setError(""); }}
        >图片翻译</button>
        <button
          type="button" role="tab" aria-selected={mode === "speech"}
          className={mode === "speech" ? "active" : ""}
          onClick={() => { setMode("speech"); setError(""); }}
        >语音翻译</button>
        <button
          type="button" role="tab" aria-selected={mode === "document"}
          className={mode === "document" ? "active" : ""}
          onClick={() => { setMode("document"); setError(""); }}
        >文档翻译</button>
        <button
          type="button" role="tab" aria-selected={mode === "detect"}
          className={mode === "detect" ? "active" : ""}
          onClick={() => { setMode("detect"); setError(""); }}
        >语种识别</button>
      </div>
      <div className="translation-options">
        {!advancedMode && (
          <label>
            <span>服务</span>
            <select
              aria-label="翻译服务"
              value={provider}
              onChange={(e) => setPatch({ translateProvider: e.target.value as TranslateProvider })}
            >
              {PROVIDERS.map((item) => (
                <option key={item.value} value={item.value}>{item.label}</option>
              ))}
            </select>
          </label>
        )}
        {mode !== "detect" && (<>
        <label>
          <span>源语言</span>
          <select
            aria-label="源语言"
            value={effectiveSource}
            onChange={(e) => setPatch({ translateSource: e.target.value })}
          >
            {mode !== "speech" && <option value="auto">自动检测</option>}
            {LANGS.map((lang) => (
              <option key={lang.code} value={lang.code}>{lang.label}</option>
            ))}
          </select>
        </label>
        <button type="button" className="btn translation-swap" title="互换源/目标语言" onClick={swap}>
          <ArrowLeftRight size={14} />
        </button>
        <label>
          <span>目标语言</span>
          <select
            aria-label="目标语言"
            value={effectiveTarget}
            onChange={(e) => setPatch({ translateTarget: e.target.value })}
          >
            {LANGS.filter((lang) => mode !== "speech" || lang.code !== effectiveSource).map((lang) => (
              <option key={lang.code} value={lang.code}>{lang.label}</option>
            ))}
          </select>
        </label>
        {mode === "translate" && provider === "baidu" && (
          <label>
            <span>领域</span>
            <select
              aria-label="翻译领域"
              value={domain}
              onChange={(e) => {
                setDomain(e.target.value);
                setPatch({ translateDomain: e.target.value });
              }}
            >
              {DOMAINS.map((item) => (
                <option key={item.value || "general"} value={item.value}>{item.label}</option>
              ))}
            </select>
          </label>
        )}
        </>)}
        <button
          type="button"
          className="btn translation-setting-toggle"
          onClick={() => setSettingsOpen((open) => !open)}
          title="配置百度 / Google 翻译密钥"
        >
          <Settings2 size={14} />接口设置
        </button>
      </div>
      <div className="translation-usage">
        <span>
          本应用已用：百度 {usage.baidu.toLocaleString()} 字符 · Google {usage.google.toLocaleString()} 字符
        </span>
        <a href={BAIDU_CONSOLE_URL} target="_blank" rel="noreferrer">查看百度剩余额度</a>
      </div>
      {advancedMode && (
        <p className="translation-hint">
          大模型 / 图片 / 语音 / 文档翻译复用百度开放平台 AppID 与密钥，额度以控制台为准。
        </p>
      )}

      {settingsOpen && (
        <div className="translation-settings">
          <div className="translation-settings-head">
            <strong>
              <Languages size={14} />
              {advancedMode || provider === "baidu" ? "百度翻译开放平台接口" : "Google 翻译接口"}
            </strong>
            {saved && <span>已保存</span>}
          </div>
          {advancedMode || provider === "baidu" ? (
            <>
              <label>
                <span>AppID</span>
                <input
                  aria-label="百度翻译 AppID"
                  value={baiduAppId}
                  onChange={(e) => setBaiduAppId(e.target.value)}
                  placeholder="百度翻译开放平台 AppID"
                  spellCheck={false}
                />
              </label>
              <label>
                <span>密钥</span>
                <input
                  aria-label="百度翻译密钥"
                  type="password"
                  value={baiduKey}
                  onChange={(e) => setBaiduKey(e.target.value)}
                  placeholder="百度翻译开放平台密钥"
                  spellCheck={false}
                />
              </label>
              <p className="translation-hint">
                百度翻译开放平台 → 管理控制台 → 我的应用：AppID 与密钥成对使用；
                通用 / 领域 / 大模型 / 图片 / 语音 / 文档 / 语种识别共用这组凭据。
              </p>
            </>
          ) : (
            <>
              <label>
                <span>API Key</span>
                <input
                  aria-label="Google 翻译 API Key"
                  type="password"
                  value={googleKey}
                  onChange={(e) => setGoogleKey(e.target.value)}
                  placeholder="Google Cloud Translation API Key"
                  spellCheck={false}
                />
              </label>
              <p className="translation-hint">
                Google Cloud Console → Cloud Translation API → 创建 API 密钥；国内访问通常需要代理，翻译会沿用全局代理设置。
              </p>
            </>
          )}
          <button type="button" className="btn primary" onClick={saveKeys}>
            <Clipboard size={14} />保存接口设置
          </button>
        </div>
      )}

      {(mode === "translate" || mode === "detect" || mode === "llm") && (
        <label className="translation-field">
          <span>{mode === "llm" ? "原文（大模型翻译）" : "原文"}</span>
          <textarea
            aria-label="翻译原文"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="输入或粘贴要翻译的文本…"
          />
        </label>
      )}
      {mode === "llm" && (
        <label className="translation-field">
          <span>参考译文 / 术语风格（可选）</span>
          <textarea
            aria-label="参考译文"
            value={reference}
            onChange={(e) => setReference(e.target.value)}
            placeholder="可粘贴参考译文或术语表，帮助大模型保持风格…"
          />
        </label>
      )}

      {mode === "image" && (
        <div className="translation-upload">
          <div className="translation-file-row">
            <label className="btn translation-file-pick">
              <ImageIcon size={14} />选择图片
              <input
                ref={imageInputRef}
                type="file"
                aria-label="图片文件"
                accept=".jpg,.jpeg,.png,image/jpeg,image/png"
                onChange={(e) => setImageFile(e.target.files?.[0] || null)}
              />
            </label>
            <label>
              <span>贴合方式</span>
              <select
                aria-label="图片贴合方式"
                value={pasteMode}
                onChange={(e) => setPasteMode(Number(e.target.value) as 0 | 1 | 2)}
              >
                <option value={1}>整图贴合</option>
                <option value={2}>分块贴合</option>
                <option value={0}>仅返回文字</option>
              </select>
            </label>
            {imageFile && <span className="translation-count">{imageFile.name} · {formatSize(imageFile.size)}</span>}
          </div>
          {imagePreview && <img className="translation-preview" src={imagePreview} alt="待翻译图片" />}
          <p className="translation-hint">JPG / PNG，单张不超过 4MB；最短边 ≥30px、最长边 ≤4096px、长宽比 ≤3:1。</p>
        </div>
      )}

      {mode === "speech" && (
        <div className="translation-upload">
          <div className="translation-file-row">
            <label className="btn translation-file-pick">
              <Mic size={14} />选择音频
              <input
                ref={speechInputRef}
                type="file"
                aria-label="音频文件"
                accept="audio/*,.wav,.pcm,.mp3,.m4a,.aac,.flac,.ogg"
                onChange={(e) => setSpeechFile(e.target.files?.[0] || null)}
              />
            </label>
            {speechFile && <span className="translation-count">{speechFile.name} · {formatSize(speechFile.size)}</span>}
          </div>
          <p className="translation-hint">
            最长 60 秒；后端会自动转成 16kHz / 16bit / 单声道 PCM。源语言必须是中/英或其他语言之一，
            不支持自动检测；源/目标相同时目标会自动换到另一端，目标下拉不列同语种。
          </p>
        </div>
      )}

      {mode === "document" && (
        <div className="translation-upload">
          <div className="translation-file-row">
            <label className="btn translation-file-pick">
              <FileText size={14} />选择文档
              <input
                ref={documentInputRef}
                type="file"
                aria-label="文档文件"
                accept=".doc,.docx,.pdf,.xls,.xlsx,.html,.htm,.ppt,.pptx,.txt,.xml"
                onChange={(e) => {
                  setDocumentFile(e.target.files?.[0] || null);
                  setDocumentOutput("");
                }}
              />
            </label>
            {documentFile && <span className="translation-count">{documentFile.name} · {formatSize(documentFile.size)}</span>}
          </div>
          {documentFile && docOutputs.length > 0 && (
            <div className="translation-file-row">
              <label>
                <span>输出格式</span>
                <select
                  aria-label="文档输出格式"
                  value={documentOutput}
                  onChange={(e) => setDocumentOutput(e.target.value)}
                >
                  <option value="">默认（{docDefaultLabel}）</option>
                  {docOutputs.map((item) => (
                    <option key={item.value} value={item.value}>{item.label}</option>
                  ))}
                </select>
              </label>
              <label className="translation-check">
                <input
                  type="checkbox"
                  aria-label="翻译文档内图片"
                  checked={documentTranslateImages}
                  onChange={(e) => setDocumentTranslateImages(e.target.checked)}
                />
                翻译文档内图片
              </label>
            </div>
          )}
          <p className="translation-hint">
            Word / PDF / Excel / PPT / HTML / TXT / XML，单文件不超过 50MB；使用大模型文档翻译，提交后轮询到完成或 3 分钟超时。
          </p>
        </div>
      )}

      <div className="translation-actions">
        <button
          type="button"
          className="btn primary"
          disabled={!hasInput || busy || !keyReady}
          onClick={() => { void run(); }}
          title={keyReady ? actionLabel : keyHint}
        >
          <Languages size={14} />
          {busy ? `${actionLabel}中…` : actionLabel}
        </button>
        <button type="button" className="btn" disabled={!hasInput} onClick={clearInput}>
          {fileMode ? "移除文件" : "清空原文"}
        </button>
        <span className="translation-count">
          {fileMode
            ? (imageFile || speechFile || documentFile
              ? formatSize((imageFile || speechFile || documentFile)!.size)
              : "未选择文件")
            : `${text.length} 字符`}
        </span>
      </div>
      {!keyReady && <p className="translation-hint">{keyHint}</p>}
      {error && <p className="translation-error">{error}</p>}

      {(mode === "translate" || mode === "detect" || mode === "llm") && (<>
        <label className="translation-field">
          <span>{mode === "detect" ? "识别结果" : "译文"}</span>
          <textarea
            aria-label="翻译结果"
            value={shownResult}
            readOnly
            placeholder={mode === "detect" ? "识别出的语种会显示在这里" : "译文会显示在这里"}
          />
        </label>
        <div className="translation-actions">
          <button type="button" className="btn" disabled={!shownResult} onClick={copyResult}>
            <Clipboard size={14} />{copied ? "已复制" : (mode === "detect" ? "复制结果" : "复制译文")}
          </button>
          <span className="translation-count">{shownResult.length} 字符</span>
        </div>
      </>)}

      {mode === "image" && imageResult && (
        <div className="translation-result-card">
          <strong>图片翻译结果</strong>
          {imageResult.image && (
            <img className="translation-preview" src={imageResult.image} alt="图片翻译结果" />
          )}
          <label className="translation-field">
            <span>识别原文</span>
            <textarea aria-label="图片识别原文" value={imageResult.sourceText} readOnly />
          </label>
          <label className="translation-field">
            <span>译文</span>
            <textarea aria-label="图片翻译结果文本" value={imageResult.targetText} readOnly />
          </label>
          {imageResult.segments.length > 0 && (
            <details className="translation-segments">
              <summary>逐条对照（{imageResult.segments.length}）</summary>
              <ul>
                {imageResult.segments.map((item, index) => (
                  <li key={`${index}-${item.src}`}>
                    <span>{item.src}</span>
                    <strong>{item.dst}</strong>
                  </li>
                ))}
              </ul>
            </details>
          )}
          <div className="translation-actions">
            {imageResult.image && (
              <a
                className="btn"
                href={imageResult.image}
                download={`translated-${imageFile?.name || "image.png"}`}
                target="_blank"
                rel="noreferrer"
              >下载译图</a>
            )}
            <button type="button" className="btn" disabled={!imageResult.targetText} onClick={() => { void copyValue(imageResult.targetText); }}>
              <Clipboard size={14} />{copied ? "已复制" : "复制译文"}
            </button>
          </div>
        </div>
      )}

      {mode === "speech" && speechResult && (
        <div className="translation-result-card">
          <strong>语音翻译结果</strong>
          <label className="translation-field">
            <span>识别原文</span>
            <textarea aria-label="语音识别原文" value={speechResult.source} readOnly />
          </label>
          <label className="translation-field">
            <span>译文</span>
            <textarea aria-label="语音翻译结果" value={speechResult.target} readOnly />
          </label>
          {ttsUrl && <audio className="translation-audio" controls src={ttsUrl} aria-label="译文语音" />}
          <div className="translation-actions">
            <button type="button" className="btn" disabled={!speechResult.target} onClick={() => { void copyValue(speechResult.target); }}>
              <Clipboard size={14} />{copied ? "已复制" : "复制译文"}
            </button>
          </div>
        </div>
      )}

      {mode === "document" && documentResult && (
        <div className="translation-result-card">
          <strong>文档翻译完成</strong>
          <p className="translation-document-name">
            {documentResult.filename || "译文文档"}
            {documentResult.format ? ` · ${documentResult.format}` : ""}
            {documentResult.size ? ` · ${formatSize(documentResult.size)}` : ""}
          </p>
          <a
            className="btn primary"
            href={documentResult.url}
            download={documentResult.filename || undefined}
            target="_blank"
            rel="noreferrer"
          >下载译文文档</a>
        </div>
      )}
    </div>
  );
}