import { describe, expect, it } from "vitest";
import { filterByCapability, filterModelNames, modelCapabilityConflict } from "./modelSearch";

describe("model list search", () => {
  const models = ["gpt-4o", "GPT-4.1-mini", "claude-3-7-sonnet", "text-embedding-3-large"];

  it("filters model names without case sensitivity", () => {
    expect(filterModelNames(models, "gpt")).toEqual(["gpt-4o", "GPT-4.1-mini"]);
  });

  it("matches every space-separated term", () => {
    expect(filterModelNames(models, "4.1 MINI")).toEqual(["GPT-4.1-mini"]);
  });

  it("returns the full list for an empty query", () => {
    expect(filterModelNames(models, "   ")).toBe(models);
  });
});

// 2026-11-19 用户实锤：嵌入槽选到聊天模型 ⇒ Ollama /v1/embeddings 恒 501，237 条全失败。
describe("model capability filter", () => {
  const installed = ["chat-a:latest", "vision-b:3b", "embed-c:latest"];
  const caps = {
    "chat-a:latest": ["completion", "tools"],
    "vision-b:3b": ["completion", "vision"],
    "embed-c:latest": ["tools", "embedding"],
  };

  it("嵌入槽只留具备 embedding 的模型", () => {
    expect(filterByCapability(installed, caps, "embedding")).toEqual(["embed-c:latest"]);
  });

  it("视觉槽只留具备 vision 的模型", () => {
    expect(filterByCapability(installed, caps, "vision")).toEqual(["vision-b:3b"]);
  });

  it("对话槽留具备 completion 的模型（嵌入模型被排除）", () => {
    expect(filterByCapability(installed, caps, "completion")).toEqual(["chat-a:latest", "vision-b:3b"]);
  });

  it("能力表缺席或为空时原样返回，绝不清空列表", () => {
    expect(filterByCapability(installed, undefined, "embedding")).toBe(installed);
    expect(filterByCapability(installed, {}, "embedding")).toEqual(installed);
  });

  it("未指定能力的槽位不筛", () => {
    expect(filterByCapability(installed, caps, undefined)).toBe(installed);
  });

  it("能力表里查不到的名字一律保留（版本错配不误杀）", () => {
    const mixed = [...installed, "未知模型:latest"];
    expect(filterByCapability(mixed, caps, "embedding"))
      .toEqual(["embed-c:latest", "未知模型:latest"]);
  });

  it("能力列表为空数组按未知处理", () => {
    expect(filterByCapability(["x"], { x: [] }, "embedding")).toEqual(["x"]);
  });

  it("已填模型明确不支持该能力时判冲突", () => {
    expect(modelCapabilityConflict("chat-a:latest", caps, "embedding")).toBe(true);
    expect(modelCapabilityConflict(" embed-c:latest ", caps, "embedding")).toBe(false);
  });

  it("能力未知时不报冲突（云端服务/旧后端不误报）", () => {
    expect(modelCapabilityConflict("gpt-4o", undefined, "embedding")).toBe(false);
    expect(modelCapabilityConflict("gpt-4o", {}, "embedding")).toBe(false);
    expect(modelCapabilityConflict("别的名字:latest", caps, "embedding")).toBe(false);
    expect(modelCapabilityConflict("chat-a:latest", caps, undefined)).toBe(false);
  });
});
