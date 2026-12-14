import { describe, expect, it } from "vitest";

import { flattenGroups, groupChatModels, normalizeBaseUrl } from "./modelGrouping";

const model = (over: Partial<Parameters<typeof groupChatModels>[0][number]>) => ({
  id: over.id ?? "id",
  modelName: over.modelName ?? "m",
  displayName: over.displayName,
  baseUrl: over.baseUrl,
  source: over.source,
  channel: over.channel,
  channelLabel: over.channelLabel,
});

describe("normalizeBaseUrl", () => {
  it("去掉末尾斜杠", () => {
    expect(normalizeBaseUrl("https://a.com/v1/")).toBe("https://a.com/v1");
    expect(normalizeBaseUrl("https://a.com/v1")).toBe("https://a.com/v1");
  });

  it("主机名大小写不敏感", () => {
    expect(normalizeBaseUrl("https://A.COM/v1")).toBe(normalizeBaseUrl("https://a.com/v1"));
  });

  it("端口保留", () => {
    expect(normalizeBaseUrl("http://127.0.0.1:11434/v1")).toContain(":11434");
  });

  it("查询串不参与身份", () => {
    // 同一个端点带不同查询串不应分成两组。
    expect(normalizeBaseUrl("https://a.com/v1?x=1")).toBe(normalizeBaseUrl("https://a.com/v1?x=2"));
  });

  it("非法值原样返回", () => {
    expect(normalizeBaseUrl("ollama")).toBe("ollama");
    expect(normalizeBaseUrl("")).toBe("");
  });
});

describe("groupChatModels", () => {
  it("有渠道就用渠道分组", () => {
    const groups = groupChatModels([
      model({ id: "1", channel: "qoder", channelLabel: "Qoder 国际版" }),
      model({ id: "2", channel: "trae", channelLabel: "TRAE" }),
    ]);
    expect(groups.map((g) => g.title)).toEqual(["Qoder 国际版", "TRAE"]);
  });

  it("同渠道多个模型归一组", () => {
    const groups = groupChatModels([
      model({ id: "1", channel: "qoder" }),
      model({ id: "2", channel: "qoder" }),
    ]);
    expect(groups).toHaveLength(1);
    expect(groups[0].items).toHaveLength(2);
  });

  it("🔴 地址一致但模型名不同要放在一起", () => {
    // 这是用户点名的需求：XD Pool 这类池子同一个端点挂十几个模型。
    const groups = groupChatModels([
      model({ id: "a", modelName: "glm-5.3", baseUrl: "https://pool.example/v1" }),
      model({ id: "b", modelName: "deepseek-v4", baseUrl: "https://pool.example/v1" }),
      model({ id: "c", modelName: "kimi-k2", baseUrl: "https://pool.example/v1/" }),
    ]);
    expect(groups).toHaveLength(1);
    expect(groups[0].items.map((m) => m.id)).toEqual(["a", "b", "c"]);
  });

  it("末尾斜杠不同也算同一组", () => {
    const groups = groupChatModels([
      model({ id: "a", baseUrl: "https://x.com/v1" }),
      model({ id: "b", baseUrl: "https://x.com/v1/" }),
    ]);
    expect(groups).toHaveLength(1);
  });

  it("不同地址分开", () => {
    const groups = groupChatModels([
      model({ id: "a", baseUrl: "https://x.com/v1" }),
      model({ id: "b", baseUrl: "https://y.com/v1" }),
    ]);
    expect(groups).toHaveLength(2);
  });

  it("渠道优先于地址", () => {
    // 两个渠道恰好用同一个地址时，仍应按渠道分开（它们的额度/上限不同）。
    const groups = groupChatModels([
      model({ id: "a", channel: "qoder", baseUrl: "https://same.example/v1" }),
      model({ id: "b", channel: "trae", baseUrl: "https://same.example/v1" }),
    ]);
    expect(groups).toHaveLength(2);
    expect(groups[0].key).toBe("channel:qoder");
  });

  it("没有渠道和地址时按来源兜底", () => {
    const groups = groupChatModels([
      model({ id: "a", source: "ollama" }),
      model({ id: "b", source: "ollama" }),
    ]);
    expect(groups).toHaveLength(1);
    expect(groups[0].title).toBe("Ollama（本地）");
  });

  it("顺序稳定（数字样式的 id 不会被重排）", () => {
    // 用 Map 而不是对象：对象会把 `"4"` 这类键提前，顺序会莫名变化。
    const groups = groupChatModels([
      model({ id: "4", baseUrl: "https://z.com/v1" }),
      model({ id: "2", baseUrl: "https://a.com/v1" }),
      model({ id: "9", baseUrl: "https://m.com/v1" }),
    ]);
    expect(groups.map((g) => g.items[0].id)).toEqual(["4", "2", "9"]);
  });

  it("空列表返回空分组", () => {
    expect(groupChatModels([])).toEqual([]);
  });

  it("标题取主机名（没渠道时）", () => {
    const groups = groupChatModels([
      model({ id: "a", baseUrl: "https://api.deepseek.com/anthropic" }),
    ]);
    expect(groups[0].title).toBe("api.deepseek.com");
    expect(groups[0].subtitle).toContain("api.deepseek.com");
  });
});

describe("flattenGroups", () => {
  it("单组不插标题", () => {
    const groups = groupChatModels([
      model({ id: "a", channel: "qoder" }),
      model({ id: "b", channel: "qoder" }),
    ]);
    const flat = flattenGroups(groups);
    expect(flat.every((entry) => entry.kind === "item")).toBe(true);
  });

  it("多组插标题行", () => {
    const groups = groupChatModels([
      model({ id: "a", channel: "qoder" }),
      model({ id: "b", channel: "trae" }),
    ]);
    const flat = flattenGroups(groups);
    const labels = flat.filter((e) => e.kind === "label");
    expect(labels).toHaveLength(2);
    expect(flat[0]).toMatchObject({ kind: "label", text: "qoder" });
  });
});
