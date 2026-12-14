import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { TokensPanel } from "./TokensPanel";
import { importSettings } from "../../stores/settings";

describe("凭证 · 翻译接口鉴权（2026-11-25）", () => {
  it("设置页凭证面板提供百度 AppID/密钥与 Google API Key", () => {
    const html = renderToStaticMarkup(
      <TokensPanel draft={importSettings("{}")} setDraft={() => {}} />,
    );
    expect(html).toContain("翻译接口鉴权");
    expect(html).toContain("百度翻译 AppID");
    expect(html).toContain("百度翻译密钥");
    expect(html).toContain("Google 翻译 API Key");
    expect(html).not.toContain("百度智能云 API Key");
    expect(html).not.toContain("百度智能云 Secret Key");
    expect(html).toContain("大模型 / 图片 / 语音 / 文档");
    expect(html).toContain("默认翻译服务");
  });
});
