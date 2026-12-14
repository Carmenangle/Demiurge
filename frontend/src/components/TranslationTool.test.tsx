// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

vi.mock("../api/translate", () => ({
  translateText: vi.fn(async () => ({ text: "你好", provider: "baidu" })),
  detectLanguage: vi.fn(async () => ({ language: "en", provider: "baidu" })),
  translateLlmText: vi.fn(async () => ({ text: "大模型译文", provider: "baidu-llm" })),
  translateImage: vi.fn(async () => ({
    image: "data:image/png;base64,AAAA",
    sourceText: "你好",
    targetText: "Hello",
    segments: [{ src: "你好", dst: "Hello" }],
    provider: "baidu-image",
  })),
  translateSpeech: vi.fn(async () => ({
    source: "你好", target: "Hello", tts: "", provider: "baidu-speech",
  })),
  translateDocument: vi.fn(async () => ({
    id: "task-1", status: "Succeeded", url: "https://example.com/a.txt",
    filename: "a.txt", format: "txt", size: 12,
    source: "en", target: "zh", provider: "baidu-document",
  })),
}));

import { TranslationTool } from "./TranslationTool";
import {
  detectLanguage, translateDocument, translateImage, translateSpeech,
  translateLlmText, translateText,
} from "../api/translate";
import { importSettings, type Settings } from "../stores/settings";

if (!("createObjectURL" in URL)) {
  Object.defineProperty(URL, "createObjectURL", { value: vi.fn(() => "blob:preview") });
}
if (!("revokeObjectURL" in URL)) {
  Object.defineProperty(URL, "revokeObjectURL", { value: vi.fn() });
}

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

function mount(settings: Settings) {
  const update = vi.fn();
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root.render(<TranslationTool settings={settings} update={update} />);
  });
  return update;
}

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  vi.clearAllMocks();
});

function setValue(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto = el instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

function button(label: string): HTMLButtonElement {
  const found = Array.from(container.querySelectorAll("button"))
    .find((item) => (item.textContent || "").trim() === label);
  if (!found) throw new Error(`button not found: ${label}`);
  return found as HTMLButtonElement;
}

function input(aria: string): HTMLInputElement {
  return container.querySelector<HTMLInputElement>(`input[aria-label="${aria}"]`)!;
}

function textarea(aria: string): HTMLTextAreaElement {
  return container.querySelector<HTMLTextAreaElement>(`textarea[aria-label="${aria}"]`)!;
}

function chooseFile(aria: string, file: File) {
  const el = container.querySelector<HTMLInputElement>(`input[aria-label="${aria}"]`)!;
  Object.defineProperty(el, "files", { value: [file], configurable: true });
  act(() => {
    el.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

describe("翻译工具（百度 / Google）", () => {
  it("没填密钥时禁用翻译并给出入口；填好保存后能翻译", async () => {
    const settings = { ...importSettings("{}"), translateProvider: "baidu" as const };
    const update = mount(settings);
    expect(container.textContent).toContain("请先在「接口设置」填写百度翻译开放平台 AppID 与密钥");
    expect(button("翻译").disabled).toBe(true);

    act(() => button("接口设置").click());
    act(() => setValue(input("百度翻译 AppID"), "app-1"));
    act(() => setValue(input("百度翻译密钥"), "secret"));
    act(() => button("保存接口设置").click());
    expect(update).toHaveBeenCalledWith(expect.objectContaining({
      baiduTranslateAppId: "app-1", baiduTranslateKey: "secret",
    }));

    act(() => setValue(textarea("翻译原文"), "hello"));
    expect(button("翻译").disabled).toBe(false);
    await act(async () => {
      button("翻译").click();
      await Promise.resolve();
    });

    expect(vi.mocked(translateText)).toHaveBeenCalledWith(expect.objectContaining({
      text: "hello", provider: "baidu",
      baiduAppId: "app-1", baiduKey: "secret",
    }));
    expect(textarea("翻译结果").value).toBe("你好");
  });

  it("领域翻译把 domain 传给后端，并累计本应用字符用量", async () => {
    const settings = {
      ...importSettings("{}"),
      translateProvider: "baidu" as const,
      baiduTranslateAppId: "app-1",
      baiduTranslateKey: "secret",
    };
    const update = mount(settings);
    act(() => setValue(textarea("翻译原文"), "hello"));
    const domainSelect = container.querySelector<HTMLSelectElement>('select[aria-label="翻译领域"]')!;
    act(() => {
      domainSelect.value = "medicine";
      domainSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => {
      button("翻译").click();
      await Promise.resolve();
    });

    expect(update).toHaveBeenCalledWith({ translateDomain: "medicine" });
    expect(vi.mocked(translateText)).toHaveBeenCalledWith(expect.objectContaining({
      domain: "medicine",
    }));
    expect(update).toHaveBeenCalledWith({
      translateUsage: { baidu: 5, google: 0 },
    });
  });

  it("语种识别走 detectLanguage，结果显示语种名与代码", async () => {
    const settings = {
      ...importSettings("{}"),
      translateProvider: "baidu" as const,
      baiduTranslateAppId: "app-1",
      baiduTranslateKey: "secret",
    };
    mount(settings);
    act(() => button("语种识别").click());
    expect(container.querySelector('select[aria-label="目标语言"]')).toBeNull();

    act(() => setValue(textarea("翻译原文"), "hello"));
    await act(async () => {
      button("识别语种").click();
      await Promise.resolve();
    });

    expect(vi.mocked(detectLanguage)).toHaveBeenCalledWith(expect.objectContaining({
      text: "hello", provider: "baidu",
    }));
    expect(textarea("翻译结果").value).toBe("英语（en）");
  });

  it("Google 档用 API Key，请求按当前服务派发", async () => {
    const settings = {
      ...importSettings("{}"),
      translateProvider: "google" as const,
      googleTranslateKey: "g-key",
      translateSource: "en",
      translateTarget: "zh",
    };
    mount(settings);
    expect(container.textContent).not.toContain("百度翻译 AppID");

    act(() => setValue(textarea("翻译原文"), "hello"));
    await act(async () => {
      button("翻译").click();
      await Promise.resolve();
    });

    expect(vi.mocked(translateText)).toHaveBeenCalledWith(expect.objectContaining({
      text: "hello", provider: "google", googleKey: "g-key",
      source: "en", target: "zh",
    }));
  });

  it("切换服务/语言会写回设置，互换目标在自动检测时落到英语", () => {
    const settings = { ...importSettings("{}"), translateProvider: "baidu" as const };
    const update = mount(settings);
    const providerSelect = container.querySelector<HTMLSelectElement>('select[aria-label="翻译服务"]')!;
    act(() => {
      providerSelect.value = "google";
      providerSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(update).toHaveBeenCalledWith({ translateProvider: "google" });

    const sourceSelect = container.querySelector<HTMLSelectElement>('select[aria-label="源语言"]')!;
    act(() => {
      sourceSelect.value = "en";
      sourceSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(update).toHaveBeenCalledWith({ translateSource: "en" });
  });
});

describe("翻译工具（百度开放平台高级通道）", () => {
  const advancedSettings = {
    ...importSettings("{}"),
    baiduTranslateAppId: "app",
    baiduTranslateKey: "key",
  };

  it("大模型翻译复用开放平台凭据，且不显示文件动作", async () => {
    mount(advancedSettings);
    act(() => button("大模型").click());
    expect(container.textContent).toContain("大模型 / 图片 / 语音 / 文档翻译复用百度开放平台");

    act(() => setValue(textarea("翻译原文"), "hello"));
    act(() => setValue(textarea("参考译文"), "参考风格"));
    expect(button("清空原文").disabled).toBe(false);
    expect(() => button("移除文件")).toThrow("button not found");
    expect(container.textContent).toContain("5 字符");
    expect(button("大模型翻译").disabled).toBe(false);
    await act(async () => {
      button("大模型翻译").click();
      await Promise.resolve();
    });

    expect(vi.mocked(translateLlmText)).toHaveBeenCalledWith(expect.objectContaining({
      text: "hello", source: "auto", target: "zh", reference: "参考风格",
      baiduAppId: "app", baiduKey: "key",
    }));
    expect(textarea("翻译结果").value).toBe("大模型译文");
  });

  it("默认服务为 Google 时，高级页签仍要求并使用百度开放平台凭据", async () => {
    mount({ ...advancedSettings, translateProvider: "google" as const, googleTranslateKey: "g-key" });
    act(() => button("图片翻译").click());
    expect(container.querySelector('select[aria-label="翻译服务"]')).toBeNull();
    chooseFile("图片文件", new File([new Uint8Array([1, 2, 3])], "a.png", { type: "image/png" }));
    await act(async () => {
      button("翻译图片").click();
      await Promise.resolve();
    });
    expect(vi.mocked(translateImage)).toHaveBeenCalledWith(expect.objectContaining({
      baiduAppId: "app", baiduKey: "key",
    }));
  });

  it("没填开放平台凭据时禁用高级翻译并给出提示", () => {
    mount(importSettings("{}"));
    act(() => button("图片翻译").click());
    expect(container.textContent).toContain("请先在「接口设置」填写百度翻译开放平台 AppID 与密钥");
    expect(button("翻译图片").disabled).toBe(true);
  });

  it("图片翻译上传文件并显示贴合图、原文与译文", async () => {
    mount(advancedSettings);
    act(() => button("图片翻译").click());
    chooseFile("图片文件", new File([new Uint8Array([1, 2, 3])], "a.png", { type: "image/png" }));
    expect(button("移除文件").disabled).toBe(false);
    expect(container.textContent).toContain("a.png · 3 B");
    expect(button("翻译图片").disabled).toBe(false);

    await act(async () => {
      button("翻译图片").click();
      await Promise.resolve();
    });

    expect(vi.mocked(translateImage)).toHaveBeenCalledWith(expect.objectContaining({
      file: expect.any(File), source: "auto", target: "zh", paste: 1,
      baiduAppId: "app", baiduKey: "key",
    }));
    expect(container.querySelector<HTMLImageElement>('img[alt="图片翻译结果"]')?.src)
      .toContain("data:image/png;base64,AAAA");
    expect(textarea("图片识别原文").value).toBe("你好");
    expect(textarea("图片翻译结果文本").value).toBe("Hello");
  });

  it("语音翻译默认避开同语种，请求带 zh→en", async () => {
    mount(advancedSettings);
    act(() => button("语音翻译").click());
    const source = container.querySelector<HTMLSelectElement>('select[aria-label="源语言"]')!;
    const target = container.querySelector<HTMLSelectElement>('select[aria-label="目标语言"]')!;
    expect(source.value).toBe("zh");
    expect(target.value).toBe("en");
    expect(Array.from(target.options).map((item) => item.value)).not.toContain("zh");

    chooseFile("音频文件", new File([new Uint8Array([1])], "a.wav", { type: "audio/wav" }));
    await act(async () => {
      button("翻译语音").click();
      await Promise.resolve();
    });

    expect(vi.mocked(translateSpeech)).toHaveBeenCalledWith(expect.objectContaining({
      source: "zh", target: "en", baiduAppId: "app", baiduKey: "key",
    }));
  });

  it("文档翻译提交所选输出格式并给出下载入口", async () => {
    mount(advancedSettings);
    act(() => button("文档翻译").click());
    chooseFile("文档文件", new File([new Uint8Array([1])], "a.txt", { type: "text/plain" }));

    const output = container.querySelector<HTMLSelectElement>('select[aria-label="文档输出格式"]')!;
    act(() => {
      output.value = "txt";
      output.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => {
      button("翻译文档").click();
      await Promise.resolve();
    });

    expect(vi.mocked(translateDocument)).toHaveBeenCalledWith(expect.objectContaining({
      file: expect.any(File), outputFormat: "txt", translateImages: false,
      baiduAppId: "app", baiduKey: "key",
    }));
    const link = Array.from(container.querySelectorAll("a"))
      .find((item) => item.textContent === "下载译文文档") as HTMLAnchorElement;
    expect(link.href).toBe("https://example.com/a.txt");
  });
});
