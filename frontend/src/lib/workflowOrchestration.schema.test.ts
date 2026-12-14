import { describe, expect, it } from "vitest";
import { schemaFromCapturedGraph, schemaFromRawWorkflow } from "./workflowOrchestration";

interface SchemaNode {
  id: string;
  type: string;
  mode?: number;
  inputs: unknown[];
  widgets: Array<{ name: string; value: unknown }>;
}

// rgthree 组节点在 UI 格式里的 widgets_values：空对象 + header + 槽对象
const groupWidgets = [
  {},
  { type: "PowerLoraLoaderHeaderWidget" },
  { on: true, lora: "a.safetensors", strength: 1, strengthTwo: null },
  { on: false, lora: "off.safetensors", strength: 1, strengthTwo: null },
];

describe("编排 schema：UI 格式模板", () => {
  it("组节点只保留真槽对象，空对象与 header 不塞给模型", () => {
    const workflow = {
      nodes: [{
        id: 1446, type: "Power Lora Loader (rgthree)", mode: 0,
        inputs: [{ name: "model", link: null }], widgets_values: groupWidgets,
      }],
      links: [],
    };

    const [node] = schemaFromRawWorkflow(workflow, ["1446"]) as SchemaNode[];

    expect(node.type).toBe("Power Lora Loader (rgthree)");
    expect(node.widgets.map((w) => w.value)).toEqual([
      { on: true, lora: "a.safetensors", strength: 1, strengthTwo: null },
      { on: false, lora: "off.safetensors", strength: 1, strengthTwo: null },
    ]);
    // mode 0 不带：每个节点多一个无意义字段只会干扰模型
    expect(node.mode).toBeUndefined();
  });

  it("bypass 的 LoRA 节点带上 mode，后端据此跳过触发词", () => {
    const workflow = {
      nodes: [{
        id: 3, type: "LoraLoader", mode: 4,
        inputs: [], widgets_values: ["a.safetensors", 1, 1],
      }],
      links: [],
    };

    const [node] = schemaFromRawWorkflow(workflow, ["3"]) as SchemaNode[];

    expect(node.mode).toBe(4);
    expect(node.widgets[0]).toEqual({ name: "lora_name", type: "string", value: "a.safetensors" });
  });

  it("非 LoRA 节点的对象参数不外泄", () => {
    const workflow = {
      nodes: [{
        id: 9, type: "SomePromptNode", mode: 0,
        inputs: [], widgets_values: [{ on: true, lora: "x.safetensors" }],
      }],
      links: [],
    };

    const [node] = schemaFromRawWorkflow(workflow, ["9"]) as SchemaNode[];

    expect(node.widgets).toEqual([]);
  });
});

describe("编排 schema：capturedGraph（API 格式）", () => {
  it("组节点的 lora_N 对象按 widget 透传，连线仍进 inputs", () => {
    const graph = {
      "1446": { class_type: "Power Lora Loader (rgthree)", inputs: {
        model: ["1504", 0],
        lora_1: { on: true, lora: "a.safetensors", strength: 1 },
      } },
    };

    const [node] = schemaFromCapturedGraph(graph, ["1446"]) as SchemaNode[];

    expect(node.widgets).toEqual([
      { name: "lora_1", type: "object", value: { on: true, lora: "a.safetensors", strength: 1 } },
    ]);
    expect(node.inputs).toHaveLength(1);
  });
});
