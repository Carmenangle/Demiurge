import { describe, expect, it } from "vitest";

import {
  findMergeCandidates,
  mergeProviders,
  normalizeEndpoint,
  sameEndpoint,
  type ProviderGroup,
  type ProviderModelRef,
} from "./providerGroups";
import { groupByProvider } from "./providerGroups";

const chat = (over: Partial<ProviderModelRef>): ProviderModelRef => ({
  id: "c1", slot: "chat", modelName: "m", baseUrl: "https://a.com/v1",
  apiKey: "K1", ...over,
});

// ── 🔴 slot 必须真的被赋上（这是「URL 无法编辑」的根因） ────────────────

describe("slot 赋值", () => {
  it("每套数组的模型带上自己的 slot", () => {
    const groups = groupByProvider({
      chatModels: [chat({ id: "c1" })],
      imageModels: [chat({ id: "i1", modelName: "dall-e-3" })],
      videoModels: [chat({ id: "v1", modelName: "sora-2" })],
      audioModels: [chat({ id: "a1", modelName: "suno" })],
    });
    const slots = groups[0].models.map((m) => m.slot).sort();
    expect(slots).toEqual(["audio", "chat", "image", "video"]);
  });

  it("🔴 slot 不能是 undefined（那会让 URL 编辑的分派全部落空）", () => {
    const groups = groupByProvider({ chatModels: [chat({})] });
    for (const model of groups[0].models) {
      expect(model.slot).toBeDefined();
      expect(["chat", "image", "video", "audio"]).toContain(model.slot);
    }
  });

  it("不信任传入对象上的 slot 字段", () => {
    // settings 里的模型对象本来就没有 slot；即使有也不该覆盖真实来源。
    const groups = groupByProvider({
      imageModels: [chat({ id: "i1", slot: "chat" })],
    });
    expect(groups[0].models[0].slot).toBe("image");
  });
});

// ── 端点归一化 ────────────────────────────────────────────────────────────

describe("normalizeEndpoint", () => {
  it("🔴 用户举的例子：裸域与 /v1 等价", () => {
    expect(normalizeEndpoint("https://gateway.example.com"))
      .toBe(normalizeEndpoint("https://gateway.example.com/v1"));
  });

  it("末尾斜杠无关", () => {
    expect(normalizeEndpoint("https://x.com/v1/")).toBe(normalizeEndpoint("https://x.com/v1"));
  });

  it("主机名大小写无关", () => {
    expect(normalizeEndpoint("https://X.COM/v1")).toBe(normalizeEndpoint("https://x.com/v1"));
  });

  it("不同子路径不等价", () => {
    expect(normalizeEndpoint("https://x.com/v1"))
      .not.toBe(normalizeEndpoint("https://x.com/anthropic"));
  });

  it("端口保留", () => {
    expect(normalizeEndpoint("http://127.0.0.1:8080")).toContain(":8080");
  });

  it("非法值也能处理", () => {
    expect(normalizeEndpoint("ollama")).toBe("ollama");
    expect(normalizeEndpoint("")).toBe("");
  });
});

// ── 🔴 合并判定：Key 必须相同（用户定案） ────────────────────────────────

describe("sameEndpoint", () => {
  it("地址等价且 Key 相同 → 可合并", () => {
    expect(sameEndpoint(
      { baseUrl: "https://x.com", apiKey: "K" },
      { baseUrl: "https://x.com/v1", apiKey: "K" },
    )).toBe(true);
  });

  it("🔴 Key 不同 → 绝不合并", () => {
    // 用户原话：「key 不同不能判定为 1 家，因为有的 key 有限制无法调用部分模型」。
    expect(sameEndpoint(
      { baseUrl: "https://x.com", apiKey: "K1" },
      { baseUrl: "https://x.com/v1", apiKey: "K2" },
    )).toBe(false);
  });

  it("Key 相同但地址不同 → 不合并", () => {
    expect(sameEndpoint(
      { baseUrl: "https://a.com", apiKey: "K" },
      { baseUrl: "https://b.com", apiKey: "K" },
    )).toBe(false);
  });
});

describe("findMergeCandidates", () => {
  const build = (over: {
    aUrl: string; bUrl: string; aKey?: string; bKey?: string;
  }): ProviderGroup[] => groupByProvider({
    chatModels: [
      chat({ id: "c1", baseUrl: over.aUrl, apiKey: over.aKey ?? "K" }),
      chat({ id: "c2", baseUrl: over.bUrl, apiKey: over.bKey ?? "K" }),
    ],
  });

  it("地址等价且 Key 相同 → 找到候选", () => {
    const groups = build({ aUrl: "https://x.com", bUrl: "https://x.com/v1" });
    const edited = groups.find((g) => g.baseUrl === "https://x.com/v1")!;
    const candidates = findMergeCandidates(groups, edited.key);
    expect(candidates).toHaveLength(1);
    expect(candidates[0].source.baseUrl).toBe("https://x.com");
  });

  it("🔴 Key 不同 → 没有候选", () => {
    const groups = build({
      aUrl: "https://x.com", bUrl: "https://x.com/v1", aKey: "K1", bKey: "K2",
    });
    const edited = groups.find((g) => g.baseUrl === "https://x.com/v1")!;
    expect(findMergeCandidates(groups, edited.key)).toEqual([]);
  });

  it("地址不同 → 没有候选", () => {
    const groups = build({ aUrl: "https://a.com", bUrl: "https://b.com" });
    const edited = groups[0];
    expect(findMergeCandidates(groups, edited.key)).toEqual([]);
  });

  it("找不到 editedKey → 返回空", () => {
    const groups = build({ aUrl: "https://x.com", bUrl: "https://x.com/v1" });
    expect(findMergeCandidates(groups, "不存在")).toEqual([]);
  });
});

// ── 合并本身 ──────────────────────────────────────────────────────────────

describe("mergeProviders", () => {
  type M = { id: string; modelName: string; baseUrl: string; apiKey: string };
  const groups = groupByProvider({
    chatModels: [
      chat({ id: "a1", modelName: "gpt-5.6-terra", baseUrl: "https://x.com" }),
    ],
    imageModels: [
      chat({ id: "b1", slot: "image", modelName: "dall-e-3", baseUrl: "https://x.com" }),
      chat({ id: "b2", slot: "image", modelName: "gpt-image-2", baseUrl: "https://x.com/v1" }),
    ],
  });
  const sourceGroup = groups.find((g) => g.baseUrl === "https://x.com")!;
  const targetGroup = groups.find((g) => g.baseUrl === "https://x.com/v1")!;

  const input = {
    chatModels: [{ id: "a1", modelName: "gpt-5.6-terra", baseUrl: "https://x.com", apiKey: "K1" }] as M[],
    imageModels: [
      { id: "b1", modelName: "dall-e-3", baseUrl: "https://x.com", apiKey: "K1" },
      { id: "b2", modelName: "gpt-image-2", baseUrl: "https://x.com/v1", apiKey: "K1" },
    ] as M[],
    videoModels: [] as M[],
    audioModels: [] as M[],
  };

  it("把源家的模型改到目标地址并保留", () => {
    const merged = mergeProviders(input, sourceGroup, targetGroup);
    const moved = merged.chatModels.find((m) => m.id === "a1")!;
    expect(moved.baseUrl).toBe("https://x.com/v1");
  });

  it("目标家的条目不受影响", () => {
    const merged = mergeProviders(input, sourceGroup, targetGroup);
    expect(merged.imageModels.find((m) => m.id === "b2")!.baseUrl).toBe("https://x.com/v1");
  });

  it("不产生重复", () => {
    // 源家加一个与目标家同名的模型 → 合并时应被丢弃。
    const withDup = {
      ...input,
      imageModels: [
        ...input.imageModels,
        { id: "b3", modelName: "gpt-image-2", baseUrl: "https://x.com", apiKey: "K1" } as M,
      ],
    };
    const src = groupByProvider({
      imageModels: [chat({ id: "b3", slot: "image", modelName: "gpt-image-2", baseUrl: "https://x.com" })],
    })[0];
    const merged = mergeProviders(withDup, src, targetGroup);
    const same = merged.imageModels.filter((m) => m.modelName === "gpt-image-2");
    expect(same).toHaveLength(1);
  });

  it("源家的模型全部移走后源家自然消失", () => {
    const merged = mergeProviders(input, sourceGroup, targetGroup);
    const stillAtSource = merged.chatModels.filter((m) => m.baseUrl === "https://x.com");
    expect(stillAtSource).toHaveLength(0);
  });

  it("不改动入参（纯函数）", () => {
    const snapshot = JSON.stringify(input);
    mergeProviders(input, sourceGroup, targetGroup);
    expect(JSON.stringify(input)).toBe(snapshot);
  });
});
