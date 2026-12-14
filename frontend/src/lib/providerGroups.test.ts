import { describe, expect, it } from "vitest";

import {
  groupByProvider,
  kindTag,
  kindsOf,
  providerDisplayName,
  providerKey,
  providerPatch,
  type ProviderModelRef,
} from "./providerGroups";

const chat = (over: Partial<ProviderModelRef>): ProviderModelRef => ({
  id: "c1", slot: "chat", modelName: "m", baseUrl: "https://a.com/v1",
  apiKey: "K1", ...over,
});

describe("providerKey", () => {
  it("地址+key 相同才是同一家", () => {
    expect(providerKey("https://a.com/v1", "K")).toBe(providerKey("https://a.com/v1", "K"));
  });

  it("🔴 同地址不同 key 是两家", () => {
    // 多账号场景：合并了会把改 key 变成改所有账号。
    expect(providerKey("https://a.com/v1", "K1")).not.toBe(providerKey("https://a.com/v1", "K2"));
  });

  it("忽略首尾空白", () => {
    expect(providerKey(" https://a.com/v1 ", " K ")).toBe(providerKey("https://a.com/v1", "K"));
  });
});

describe("providerDisplayName", () => {
  it("用户起的名字优先", () => {
    expect(providerDisplayName("https://a.com/v1", "我的服务商")).toBe("我的服务商");
  });

  it("退回主机名", () => {
    expect(providerDisplayName("https://api.deepseek.com/v1")).toBe("api.deepseek.com");
  });

  it("保留能区分网关的子路径", () => {
    expect(providerDisplayName("https://x.com/anthropic")).toBe("x.com/anthropic");
  });

  it("空地址给占位名", () => {
    expect(providerDisplayName("")).toBe("未命名服务商");
  });
});

describe("groupByProvider", () => {
  it("同一家的四类模型聚到一个组", () => {
    const groups = groupByProvider({
      chatModels: [chat({ id: "c1", modelName: "gpt-5.6-terra" })],
      imageModels: [chat({ id: "i1", slot: "image", modelName: "dall-e-3" })],
      videoModels: [chat({ id: "v1", slot: "video", modelName: "sora-2" })],
      audioModels: [chat({ id: "a1", slot: "audio", modelName: "suno-v4" })],
    });
    expect(groups).toHaveLength(1);
    expect(groups[0].models).toHaveLength(4);
  });

  it("不同地址分成两家", () => {
    const groups = groupByProvider({
      chatModels: [
        chat({ id: "c1", baseUrl: "https://a.com/v1" }),
        chat({ id: "c2", baseUrl: "https://b.com/v1" }),
      ],
    });
    expect(groups).toHaveLength(2);
  });

  it("同地址不同 key 分成两家", () => {
    const groups = groupByProvider({
      chatModels: [
        chat({ id: "c1", apiKey: "K1" }),
        chat({ id: "c2", apiKey: "K2" }),
      ],
    });
    expect(groups).toHaveLength(2);
  });

  it("记下用户给这家起的名字", () => {
    const groups = groupByProvider({
      chatModels: [chat({})],
      providerNames: { [providerKey("https://a.com/v1", "K1")]: "我的池子" },
    });
    expect(groups[0].name).toBe("我的池子");
    expect(groups[0].customName).toBe("我的池子");
  });

  it("顺序稳定（按首次出现）", () => {
    const groups = groupByProvider({
      imageModels: [chat({ id: "i1", slot: "image", baseUrl: "https://img.com/v1" })],
      chatModels: [chat({ id: "c1", baseUrl: "https://chat.com/v1" })],
    });
    // 对话先于生图（slots 顺序固定），所以 chat.com 在前。
    expect(groups[0].baseUrl).toBe("https://chat.com/v1");
  });

  it("空输入返回空", () => {
    expect(groupByProvider({})).toEqual([]);
  });
});

describe("类别标注", () => {
  it("每家模型带推断出的类别", () => {
    const groups = groupByProvider({
      chatModels: [chat({ id: "c1", modelName: "gpt-5.6-terra" })],
      imageModels: [chat({ id: "i1", slot: "image", modelName: "dall-e-3" })],
    });
    const kinds = groups[0].models.map((m) => m.kind);
    expect(kinds).toEqual(["chat", "image"]);
  });

  it("kindsOf 去重并保序", () => {
    const groups = groupByProvider({
      chatModels: [
        chat({ id: "c1", modelName: "gpt-5.6-terra" }),
        chat({ id: "c2", modelName: "claude-opus-4-8" }),
      ],
      imageModels: [chat({ id: "i1", slot: "image", modelName: "dall-e-3" })],
    });
    expect(kindsOf(groups[0])).toEqual(["chat", "image"]);
  });

  it("kindTag 同时给中文名和英文别名", () => {
    // 用户点名要 conversations/video/drawing/music/ppt 这些标识。
    expect(kindTag("chat").alias).toBe("conversations");
    expect(kindTag("image").alias).toBe("drawing");
    expect(kindTag("audio").alias).toBe("music");
    expect(kindTag("chat").label).toBe("对话");
  });

  it("用户显式类别优先于名字推断", () => {
    const groups = groupByProvider({
      chatModels: [chat({ id: "c1", modelName: "my-thing", kind: "image" })],
    });
    expect(groups[0].models[0].kind).toBe("image");
  });

  it("显式类别会被标出来", () => {
    const groups = groupByProvider({
      chatModels: [chat({ id: "c1", modelName: "flux-1.1", kind: "chat" })],
    });
    // 名字像生图，但用户说是对话 → 算显式
    expect(groups[0].models[0].kindExplicit).toBe(true);
  });

  it("纯推断不算显式", () => {
    const groups = groupByProvider({
      chatModels: [chat({ id: "c1", modelName: "dall-e-3" })],
    });
    expect(groups[0].models[0].kindExplicit).toBe(false);
  });
});

describe("providerPatch — 改一家同步到名下所有模型", () => {
  const groups = groupByProvider({
    chatModels: [chat({ id: "c1", modelName: "gpt-5.6-terra" })],
    imageModels: [chat({ id: "i1", slot: "image", modelName: "dall-e-3" })],
    videoModels: [chat({ id: "v1", slot: "video", modelName: "sora-2" })],
  });

  it("改 baseUrl 同步全部", () => {
    const patches = providerPatch(groups[0], { baseUrl: "https://new.com/v1" });
    expect(patches).toHaveLength(3);
    for (const item of patches) {
      expect(item.patch.baseUrl).toBe("https://new.com/v1");
    }
    // slot 要正确，调用方才能分派回各自的数组
    expect(patches.map((p) => p.slot).sort()).toEqual(["chat", "image", "video"]);
  });

  it("改 apiKey 同步全部", () => {
    const patches = providerPatch(groups[0], { apiKey: "NEWKEY" });
    expect(patches.every((p) => p.patch.apiKey === "NEWKEY")).toBe(true);
  });

  it("改名同步成 displayName", () => {
    const patches = providerPatch(groups[0], { customName: "我的池子" });
    expect(patches.every((p) => p.patch.displayName === "我的池子")).toBe(true);
  });

  it("清空名字写 undefined（跟随 URL）", () => {
    const patches = providerPatch(groups[0], { customName: "" });
    expect(patches.every((p) => p.patch.displayName === undefined)).toBe(true);
  });

  it("没给字段就不产生 patch", () => {
    expect(providerPatch(groups[0], {})).toEqual([]);
  });
});
