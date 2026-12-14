import { afterEach, describe, expect, it, vi } from "vitest";

import {
  translateDocument, translateImage, translateLlmText, translateSpeech,
} from "./translate";

afterEach(() => {
  vi.unstubAllGlobals();
});

function ok(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200, headers: { "Content-Type": "application/json" },
  });
}

describe("百度翻译开放平台高级通道 wire", () => {
  it("大模型文本走 /translate/llm/text，复用开放平台凭据", async () => {
    const fetchMock = vi.fn(async () => ok({ text: "你好", provider: "baidu-llm" }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await translateLlmText({
      text: "hello", source: "en", target: "zh", reference: "学术",
      baiduAppId: "app", baiduKey: "key", proxy: "",
    });

    expect(result.text).toBe("你好");
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(String(url)).toMatch(/\/api\/translate\/llm\/text$/);
    expect(JSON.parse(String(init.body))).toEqual({
      text: "hello", source: "en", target: "zh", reference: "学术",
      baidu_appid: "app", baidu_key: "key", proxy: "",
    });
  });

  it("图片/语音/文档走 multipart，字段名与后端 Form 对齐", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(ok({
        image: "data:image/png;base64,AA", sourceText: "你好",
        targetText: "Hello", segments: [], provider: "baidu-image",
      }))
      .mockResolvedValueOnce(ok({
        source: "你好", target: "Hello", tts: "", provider: "baidu-speech",
      }))
      .mockResolvedValueOnce(ok({
        id: "req-1", status: "Succeeded", url: "https://example.com/a.txt",
        filename: "a.txt", format: "txt", size: 0,
        source: "en", target: "zh", provider: "baidu-document",
      }));
    vi.stubGlobal("fetch", fetchMock);

    await translateImage({
      file: new File(["png"], "a.png", { type: "image/png" }),
      source: "zh", target: "en", paste: 2,
      baiduAppId: "app", baiduKey: "key", proxy: "",
    });
    await translateSpeech({
      file: new File(["wav"], "a.wav", { type: "audio/wav" }),
      source: "zh", target: "en", baiduAppId: "app", baiduKey: "key", proxy: "",
    });
    await translateDocument({
      file: new File(["txt"], "a.txt", { type: "text/plain" }),
      source: "en", target: "zh", outputFormat: "txt", translateImages: true,
      baiduAppId: "app", baiduKey: "key", proxy: "",
    });

    const calls = fetchMock.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([url]) => String(url))).toEqual([
      expect.stringMatching(/\/translate\/image$/),
      expect.stringMatching(/\/translate\/speech$/),
      expect.stringMatching(/\/translate\/document$/),
    ]);
    const image = calls[0][1].body as FormData;
    expect((image.get("file") as File).name).toBe("a.png");
    expect(image.get("paste")).toBe("2");
    expect(image.get("baidu_appid")).toBe("app");
    expect(image.get("baidu_key")).toBe("key");

    const speech = calls[1][1].body as FormData;
    expect((speech.get("file") as File).name).toBe("a.wav");
    expect(speech.get("source")).toBe("zh");
    expect(speech.get("target")).toBe("en");

    const doc = calls[2][1].body as FormData;
    expect(doc.get("output_format")).toBe("txt");
    expect(doc.get("translate_images")).toBe("true");
  });
});
