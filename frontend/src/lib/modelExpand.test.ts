import { describe, expect, it } from "vitest";

import {
  entryValue,
  expandChatModelCards,
  parseEntryValue,
} from "./modelGrouping";

const card = (over: Record<string, unknown> = {}) => ({
  id: "c1",
  modelName: "m1",
  displayName: "FreePool 账号池",
  baseUrl: "http://127.0.0.1:18326/v1",
  models: undefined as { id: string }[] | undefined,
  ...over,
});

describe("expandChatModelCards — 把渠道卡摊开成每模型一项", () => {
  it("🔴 一张卡挂 3 个模型 → 摊成 3 项（用户报障的核心）", () => {
    // 「你这只有一个 freepool 的账号池也不告诉我有哪些模型」
    const expanded = expandChatModelCards([
      card({ models: [{ id: "auto" }, { id: "ultimate" }, { id: "smodel" }] }),
    ]);
    expect(expanded).toHaveLength(3);
    expect(expanded.map((one) => one.modelName)).toEqual(["auto", "ultimate", "smodel"]);
  });

  it("每项带上卡名前缀，知道是哪家", () => {
    const expanded = expandChatModelCards([
      card({ models: [{ id: "auto" }, { id: "ultimate" }] }),
    ]);
    expect(expanded[0].name).toBe("FreePool 账号池 · auto");
    expect(expanded[1].name).toBe("FreePool 账号池 · ultimate");
  });

  it("单模型卡原样返回、不加前缀", () => {
    // 普通直连卡摊开加前缀是纯噪声。
    const expanded = expandChatModelCards([
      card({ displayName: "我的 OpenAI", modelName: "gpt-5", models: [{ id: "gpt-5" }] }),
    ]);
    expect(expanded).toHaveLength(1);
    expect(expanded[0].name).toBe("gpt-5");
  });

  it("没有目录的卡原样返回", () => {
    const expanded = expandChatModelCards([card({ models: [] })]);
    expect(expanded).toHaveLength(1);
    expect(expanded[0].modelName).toBe("m1");
  });

  it("没有 displayName 时不加前缀", () => {
    const expanded = expandChatModelCards([
      card({ displayName: "", models: [{ id: "a" }, { id: "b" }] }),
    ]);
    expect(expanded[0].name).toBe("a");
  });

  it("用 label 优先于 id", () => {
    const expanded = expandChatModelCards([
      card({ models: [{ id: "smodel", label: "Sonus" }, { id: "x" }] }),
    ]);
    expect(expanded[0].name).toContain("Sonus");
  });

  it("多个卡各自摊开", () => {
    const expanded = expandChatModelCards([
      card({ id: "c1", displayName: "A", models: [{ id: "a1" }, { id: "a2" }] }),
      card({ id: "c2", displayName: "B", models: [{ id: "b1" }, { id: "b2" }] }),
    ]);
    expect(expanded).toHaveLength(4);
    expect(expanded.map((one) => one.id)).toEqual(["c1", "c1", "c2", "c2"]);
  });
});

describe("entryValue / parseEntryValue", () => {
  it("往返一致", () => {
    const value = entryValue("c1", "deepseek-v4.1-flash");
    expect(parseEntryValue(value)).toEqual({
      cardId: "c1", modelName: "deepseek-v4.1-flash",
    });
  });

  it("🔴 两张卡的同名模型取值不同（不能撞）", () => {
    // 号池和某家直连都有 deepseek-v4.1-flash。
    expect(entryValue("pool", "deepseek")).not.toBe(entryValue("direct", "deepseek"));
  });

  it("纯卡 id 能还原（单模型卡）", () => {
    expect(parseEntryValue("c1")).toEqual({ cardId: "c1", modelName: "" });
  });

  it("模型名里带冒号也能还原", () => {
    expect(parseEntryValue(entryValue("c1", "qwen:7b"))).toEqual({
      cardId: "c1", modelName: "qwen:7b",
    });
  });

  it("模型名里带 :: 时从左切（卡片 id 不含它）", () => {
    const value = entryValue("c1", "weird::name");
    expect(parseEntryValue(value).cardId).toBe("c1");
    expect(parseEntryValue(value).modelName).toBe("weird::name");
  });
});
