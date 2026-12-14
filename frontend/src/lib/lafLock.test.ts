import { describe, it, expect } from "vitest";
import { lockUrl, workflowNodeTypes, isLafMessage, isLafMessageFrom } from "./lafLock";

describe("lockUrl", () => {
  it("去尾斜杠后拼 ?laf_lock=1", () => {
    expect(lockUrl("http://127.0.0.1:8188")).toBe("http://127.0.0.1:8188/?laf_lock=1");
    expect(lockUrl("http://127.0.0.1:8188/")).toBe("http://127.0.0.1:8188/?laf_lock=1");
  });

  it("把本图节点类型编码成独立查询参数，供子帧按需取 schema", () => {
    expect(lockUrl("http://127.0.0.1:8188", ["EmptyLatentImage", "Power Lora Loader (rgthree)", "EmptyLatentImage"]))
      .toBe("http://127.0.0.1:8188/?laf_lock=1&laf_type=EmptyLatentImage&laf_type=Power%20Lora%20Loader%20(rgthree)");
  });
});

describe("workflowNodeTypes", () => {
  it("同时支持 UI 图与 API prompt，并去重", () => {
    expect(workflowNodeTypes({ nodes: [{ type: "EmptyLatentImage" }, { type: "EmptyLatentImage" }, { type: "" }] }))
      .toEqual(["EmptyLatentImage"]);
    expect(workflowNodeTypes({
      1: { class_type: "KSampler" },
      2: { class_type: "EmptyLatentImage" },
      3: { class_type: "KSampler" },
    })).toEqual(["KSampler", "EmptyLatentImage"]);
  });

  it("收集子图内部节点定义", () => {
    expect(workflowNodeTypes({
      nodes: [{ type: "Subgraph" }, { type: "SaveImage" }],
      definitions: { subgraphs: [{ nodes: [{ type: "KSampler" }, { type: "SaveImage" }] }] },
    })).toEqual(["Subgraph", "SaveImage", "KSampler"]);
  });
});

describe("isLafMessage", () => {
  it("仅认 source==laf_lock", () => {
    expect(isLafMessage({ source: "laf_lock", type: "ready" })).toBe(true);
    expect(isLafMessage({ source: "other", type: "ready" })).toBe(false);
    expect(isLafMessage(null)).toBe(false);
    expect(isLafMessage(undefined)).toBe(false);
  });
  it("给 type 时同时校验类型", () => {
    expect(isLafMessage({ source: "laf_lock", type: "loaded" }, "loaded")).toBe(true);
    expect(isLafMessage({ source: "laf_lock", type: "ready" }, "loaded")).toBe(false);
  });
});

describe("isLafMessageFrom", () => {
  it("同时校验目标 frame 来源", () => {
    const frame = {} as Window;
    const other = {} as Window;
    const data = { source: "laf_lock", type: "ready" };
    expect(isLafMessageFrom({ source: frame, data } as MessageEvent, frame, "ready")).toBe(true);
    expect(isLafMessageFrom({ source: other, data } as MessageEvent, frame, "ready")).toBe(false);
  });
});
