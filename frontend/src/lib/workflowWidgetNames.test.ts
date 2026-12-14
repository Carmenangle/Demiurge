// schemaFromRawWorkflow 的 widget 真名还原（2026-11-30 用户实锤）。
//
// ## 用户报的现象
//
// 用 `krea2 全能流`（input_node_ids=[168,76,72]，配置完好）点编排，写入时
// 「AI 已写入 0/1 个输入口」——计划对，但画布一个字都没写进去。
//
// ## 根因
//
// UI 工作流的 `widgets_values` 是**无名数组**，必须还原成 ComfyUI 的真实 widget 名，
// 写入时才能按名匹配。旧实现只查一张手工 `WIDGET_NAMES` 表，表里没有的节点一律
// 退化成 `widget_0`/`widget_1`。而 `krea2 全能流` 的提示词口是：
//
//   节点 168 = PrimitiveStringMultiline，widgets_values=["Preserve her ..."]
//   模板 exposed 里配的字段名 = "value"
//
// 于是 AI 拿到 `widget_0`、被要求写 `widget_0`，而画布上那个输入口叫 `value` ⇒ 0/N。
//
// ComfyUI 自己其实在 `inputs[].widget.name` 里给出了真名，旧代码没用它。
// 本套件锁的就是"用元数据真名，手工表只兜底"。
import { describe, expect, it } from "vitest";
import { schemaFromRawWorkflow } from "./workflowOrchestration";

/** 构造一个最小 UI 格式工作流节点。 */
const node = (id: string, type: string, inputs: any[], widgets_values: any[]) =>
  ({ id, type, inputs, widgets_values });

/** 取指定节点 schema 的 widget 名列表。 */
function widgetNames(schema: unknown[], nodeId: string): string[] {
  const s = (schema as any[]).find((x) => String(x.id) === nodeId);
  return (s?.widgets || []).map((w: any) => w.name);
}

describe("widget 真名还原", () => {
  it("★ PrimitiveStringMultiline 的提示词口必须是 value，不是 widget_0", () => {
    // 真实结构：inputs 里带 {name:"value", widget:{name:"value"}}，link 为 null
    const wf = {
      nodes: [node("168", "PrimitiveStringMultiline",
        [{ name: "value", type: "STRING", widget: { name: "value" }, link: null }],
        ["Preserve her distinct identity: grey eyes"])],
      links: [],
    };
    const schema = schemaFromRawWorkflow(wf, ["168"]);

    expect(widgetNames(schema, "168")).toEqual(["value"]);
  });

  it("★ 手工表里没有的自定义节点也能拿到真名（原先是 widget_N）", () => {
    // 用户流里的 167 号节点是 UUID 类型的自定义节点
    const wf = {
      nodes: [node("167", "126258df-7ece-40a2-9f83-7668e9e90fc1",
        [
          { name: "unet_name", type: "COMBO", widget: { name: "unet_name" }, link: null },
          { name: "clip_name", type: "COMBO", widget: { name: "clip_name" }, link: null },
        ],
        ["Krea2\\Krea2-x.safetensors", "qwen3vl_4b.safetensors"])],
      links: [],
    };
    const schema = schemaFromRawWorkflow(wf, ["167"]);

    expect(widgetNames(schema, "167")).toEqual(["unet_name", "clip_name"]);
  });

  it("★ LoRA 管理器的字符串槽是 text，不能被标成 loras", () => {
    // 真实结构：widgets_values = [对象, 字符串, 列表]；元数据只给了 text/loras 两个名。
    // 对象与列表被过滤掉，剩下的字符串对应的是第一个名字 text。
    const wf = {
      nodes: [node("72", "Lora Loader (LoraManager)",
        [
          { name: "model", type: "MODEL", link: 244 },
          { name: "text", type: "TEXT", widget: { name: "text" }, link: null },
          { name: "loras", type: "LORAS", widget: { name: "loras" }, link: null },
        ],
        [{ version: 1, textWidgetName: "text" }, "<lora:wlop:0.4>", [{ name: "wlop" }]])],
      links: [],
    };
    const schema = schemaFromRawWorkflow(wf, ["72"]);

    expect(widgetNames(schema, "72")).toEqual(["text"]);
  });

  it("没有 widget 元数据时回落手工表（老工作流兼容）", () => {
    const wf = {
      nodes: [node("18", "CLIPTextEncode", [{ name: "text", type: "STRING", link: null }],
        ["a cat"])],
      links: [],
    };
    const schema = schemaFromRawWorkflow(wf, ["18"]);

    expect(widgetNames(schema, "18")).toEqual(["text"]);
  });

  it("既无元数据也不在手工表 ⇒ 回落 widget_N（保持旧兜底，不崩）", () => {
    const wf = {
      nodes: [node("76", "ResolutionPreset", [], [""])],
      links: [],
    };
    const schema = schemaFromRawWorkflow(wf, ["76"]);

    expect(widgetNames(schema, "76")).toEqual(["widget_0"]);
  });

  it("★ 元数据比 widgets_values 多 ⇒ 不硬配，保持 widget_N（防写错口）", () => {
    // 真实结构：ResolutionSelector 的 inputs 有 4 个 widget 名
    // （aspect_ratio/megapixels/multiple/preview），但 widgets_values 只有 3 个值。
    // 若按顺序硬配，aspect_ratio 的值会被标成 megapixels —— **写错口比写不进去更糟**。
    // 数量不等时宁可不猜，走 widget_N 兜底（手工表也没有这个类型）。
    const wf = {
      nodes: [node("109", "ResolutionSelector",
        [
          { name: "aspect_ratio", widget: { name: "aspect_ratio" }, link: null },
          { name: "megapixels", widget: { name: "megapixels" }, link: null },
          { name: "multiple", widget: { name: "multiple" }, link: null },
          { name: "preview", widget: { name: "preview" }, link: null },
        ],
        ["16:9 (Widescreen)", 1, 16])],
      links: [],
    };
    const schema = schemaFromRawWorkflow(wf, ["109"]);

    expect(widgetNames(schema, "109")).toEqual(["widget_0", "widget_1", "widget_2"]);
  });

  it("★ KSamplerAdvanced 的值数比元数据少时也不能错位", () => {
    // 手工表里有 control_after_generate，但真实 widgets_values 不含它 → 长度不等。
    // 旧行为会整体错位一格（denoise 写成 scheduler 之类），这里宁可不配。
    const wf = {
      nodes: [node("15", "KSamplerAdvanced",
        [
          { name: "add_noise", widget: { name: "add_noise" }, link: null },
          { name: "noise_seed", widget: { name: "noise_seed" }, link: null },
          { name: "steps", widget: { name: "steps" }, link: null },
          { name: "cfg", widget: { name: "cfg" }, link: null },
          { name: "sampler_name", widget: { name: "sampler_name" }, link: null },
          { name: "scheduler", widget: { name: "scheduler" }, link: null },
          { name: "start_at_step", widget: { name: "start_at_step" }, link: null },
          { name: "end_at_step", widget: { name: "end_at_step" }, link: null },
          { name: "return_with_leftover_noise", widget: { name: "return_with_leftover_noise" }, link: null },
        ],
        ["enable", 1, 8, 1, "euler", "normal", 0, 10000, "disable"])],
      links: [],
    };
    const schema = schemaFromRawWorkflow(wf, ["15"]);
    const names = widgetNames(schema, "15");

    // 元数据名(9) <= 值(9)，数量相等 ⇒ 采用元数据，逐位正确
    expect(names[0]).toBe("add_noise");
    expect(names[names.length - 1]).toBe("return_with_leftover_noise");
    expect(names.length).toBe(9);
  });

  it("★ 端到端对齐：模板 exposed 配的字段名必须能在 schema 里找到", () => {
    // 这是真正决定能否写入的不变式：模板说"这个节点的可替换字段叫 X"，
    // AI 就只能往 X 写。schema 里的 widget 名必须与之同源，否则写了也落不下去。
    const wf = {
      nodes: [
        node("168", "PrimitiveStringMultiline",
          [{ name: "value", type: "STRING", widget: { name: "value" }, link: null }],
          ["prompt text"]),
      ],
      links: [],
    };
    const exposedField = "value";   // 模板 exposed[].field
    const schema = schemaFromRawWorkflow(wf, ["168"]);

    expect(widgetNames(schema, "168")).toContain(exposedField);
  });
});
