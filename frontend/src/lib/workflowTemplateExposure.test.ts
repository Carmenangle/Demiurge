import { describe, expect, it } from "vitest";
import {
  exposeWorkflowNodeFields, inferWorkflowFieldBinding, replaceWorkflowNodeExposure,
} from "./workflowTemplateExposure";
import type { ParsedField, ParsedNode } from "../api/workflows";

describe("ComfyUI node selection exposure", () => {
  it("matches parameter-list defaults and preserves original widget names and values", () => {
    expect(exposeWorkflowNodeFields({
      id: "40",
      class_type: "LoraLoaderModelOnly",
      title: "LoRA",
      bypassed: false,
      fields: [
        { name: "model", value: null, linked: true, required: true },
        { name: "lora_name", value: "style.safetensors", linked: false, required: true },
        { name: "strength_model", value: 0.85, linked: false, required: true },
      ],
    })).toEqual([
      {
        node_id: "40", field: "lora_name", label: "lora_name", control: "text",
        semantic: "lora_name", binding: "lora_name", default: "style.safetensors",
      },
      {
        node_id: "40", field: "strength_model", label: "strength_model", control: "number",
        semantic: "strength_model", binding: "lora_weight", default: 0.85,
      },
    ]);
  });

  it("重选节点刷新 label/control/default，但保留用户语义与绑定（第 139 刀）", () => {
    const result = replaceWorkflowNodeExposure([
      {
        node_id: "40", field: "strength_model", label: "LoRA 权重", control: "number",
        semantic: "lora_weight", binding: "lora_weight", default: 1,
      },
      {
        node_id: "40", field: "lora_name", label: "风格 LoRA", control: "text",
        semantic: "prompt", binding: "prompt", default: "style.safetensors",
      },
      {
        node_id: "39", field: "text", label: "提示词", control: "textarea",
        semantic: "prompt", default: "keep",
      },
    ], {
      id: "40",
      class_type: "LoraLoaderModelOnly",
      title: "LoRA",
      bypassed: false,
      fields: [
        { name: "lora_name", value: "new.safetensors", linked: false, required: true },
        { name: "strength_model", value: 0.7, linked: false, required: true },
      ],
    });

    // 语义/绑定是用户决定 ⇒ 保留（第 139 刀：画布重载不再静默重置提示词绑定）
    expect(result).toContainEqual(expect.objectContaining({
      node_id: "40", field: "lora_name", semantic: "prompt", binding: "prompt",
    }));
    expect(result).toContainEqual(expect.objectContaining({
      node_id: "40", field: "strength_model", semantic: "lora_weight", binding: "lora_weight",
      label: "LoRA 权重",
    }));
    // default（节点定义侧）照常刷新为原节点现值
    expect(result).toContainEqual(expect.objectContaining({
      node_id: "40", field: "strength_model", default: 0.7,
    }));
    // 未重选的节点不受影响
    expect(result).toContainEqual(expect.objectContaining({ node_id: "39", semantic: "prompt" }));
  });

  it("节点定义里消失的字段不复活，新字段按推断默认（第 139 刀）", () => {
    const result = replaceWorkflowNodeExposure([
      {
        node_id: "41", field: "old_widget", label: "旧字段", control: "text",
        semantic: "prompt", binding: "prompt", default: "x",
      },
    ], {
      id: "41",
      class_type: "PrimitiveStringMultiline",
      title: "文本",
      bypassed: false,
      fields: [
        { name: "value", value: "hello", linked: false, required: true },
      ],
    });
    expect(result.some((f) => f.field === "old_widget")).toBe(false);
    expect(result).toContainEqual(expect.objectContaining({
      node_id: "41", field: "value", semantic: "value",
    }));
  });

  it("LoadAudio 节点暴露识别参考音轨绑定（voice_reference）", () => {
    expect(exposeWorkflowNodeFields({
      id: "1",
      class_type: "LoadAudio",
      title: "LoadAudio",
      bypassed: false,
      fields: [{ name: "audio", value: null, linked: false, required: true }],
    })).toContainEqual(expect.objectContaining({
      node_id: "1", field: "audio", semantic: "audio", binding: "voice_reference",
    }));
  });

  it("IndexTTS 节点暴露识别台词与情感向量绑定（大小写归一）", () => {
    const fields = exposeWorkflowNodeFields({
      id: "3",
      class_type: "IndexTTS25EmotionVectorNode",
      title: "IndexTTS25EmotionVectorNode",
      bypassed: false,
      fields: [
        { name: "text", value: null, linked: false, required: true },
        { name: "lang", value: "ZH", linked: false, required: true },
        { name: "Happy", value: 0, linked: false, required: true },
        { name: "Neutral", value: 1, linked: false, required: true },
      ],
    });
    expect(fields).toContainEqual(expect.objectContaining({
      node_id: "3", field: "text", binding: "voice_text",
    }));
    expect(fields).toContainEqual(expect.objectContaining({
      node_id: "3", field: "Happy", binding: "voice_emotion_happy",
    }));
    expect(fields).toContainEqual(expect.objectContaining({
      node_id: "3", field: "Neutral", binding: "voice_emotion_neutral",
    }));
    // 非音频字段（lang 等）不误判为音频语义
    expect(fields).toContainEqual(expect.objectContaining({
      node_id: "3", field: "lang", binding: undefined,
    }));
  });

  it("H3 视频节点的两个类型都绑上输出宽高（2026-11-01 首帧链换型后不失配）", () => {
    // 问题3：首帧底图原先走 ref2va（无帧锁定入口），换型为 MiniMaxH3ImageToVideo 之后
    // 若这张表还只认旧类型，2026-10-31 定案的「图片宽高＝视频宽高」会静默失效。
    const width: ParsedField = { name: "width", value: 1344, linked: false, required: true };
    const height: ParsedField = { name: "height", value: 768, linked: false, required: true };
    for (const classType of ["MiniMaxH3ReferenceToVideo", "MiniMaxH3ImageToVideo"]) {
      const node: ParsedNode = {
        id: "329", class_type: classType, title: classType, bypassed: false,
        fields: [width, height],
      };
      expect(inferWorkflowFieldBinding(node, width), classType).toBe("video_width");
      expect(inferWorkflowFieldBinding(node, height), classType).toBe("video_height");
    }
  });

  it("字符串载体节点按节点标题声明 binding（Anima AIO 流没有 CLIPTextEncode）", () => {
    const fields = exposeWorkflowNodeFields({
      id: "1610",
      class_type: "String",
      title: "POS Prompt",
      bypassed: false,
      fields: [{ name: "String", value: "1girl", linked: false, required: true }],
    });
    expect(fields).toContainEqual(expect.objectContaining({
      node_id: "1610", field: "String", binding: "prompt",
    }));
  });

  it("标题声明负面提示词的载体节点绑定 negative_prompt，未声明的绝不猜", () => {
    const titles = ["NEG Prompt", "负面", "词条临时工作区", "画师串", "Anima首选质量词条"];
    const bindings = titles.map((title, i) => exposeWorkflowNodeFields({
      id: String(i), class_type: "String", title,
      bypassed: false,
      fields: [{ name: "String", value: "x", linked: false, required: true }],
    })[0].binding);
    expect(bindings).toEqual([
      "negative_prompt", "negative_prompt", undefined, undefined, undefined,
    ]);
  });
});

// 第 94 刀：首尾帧参考生成的角色参考图槽（图片3、4、5…）
describe("参考图槽识别", () => {
  const field = (name: string): ParsedField => ({ name, value: "", linked: false, required: true });
  const node = (classType: string, title: string, name: string): ParsedNode => ({
    id: "1", class_type: classType, title, bypassed: false, fields: [field(name)],
  });

  it("参考视频节点的 ref_image_files 单控件 → reference_image_files", () => {
    expect(inferWorkflowFieldBinding(
      node("PainterMiniMaxRefToVideo6", "Ref2VA", "ref_image_files"),
      field("ref_image_files"),
    )).toBe("reference_image_files");
  });

  it("LoadImage 标题「参考图N」→ 显式编号；「参考图」→ 无编号槽", () => {
    expect(inferWorkflowFieldBinding(node("LoadImage", "参考图2", "image"), field("image")))
      .toBe("reference_image_2");
    expect(inferWorkflowFieldBinding(node("LoadImage", "角色参考图", "image"), field("image")))
      .toBe("reference_image");
  });

  it("主底图 LoadImage（标题未声明参考图）仍是 base_image，不被标题规则抢走", () => {
    expect(inferWorkflowFieldBinding(node("LoadImage", "", "image"), field("image")))
      .toBe("base_image");
    // 「参考底图」是图生图输入，不是角色参考图，不能误判
    expect(inferWorkflowFieldBinding(node("LoadImage", "参考底图", "image"), field("image")))
      .toBe("base_image");
  });
});
