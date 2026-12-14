import { afterEach, describe, expect, it, vi } from "vitest";
import {
  illustrationLoraConfigurationError, illustrationRequestMedia, illustrationWorkflowMedia,
  resolveIllustrationImageMode,
  imageTemplateCapabilities, resolveIllustrationTemplateId, resolveVideoTemplateId,
  isSegmentBridgeEvent,
  resolveIllustrationActors, resolveVideoMode, resolveVideoTemplateChoice, resolveVideoDuration,
  resolveBaseImageSource, imagePixelSizeFromBlob, alignSizeForVideoNode,
  planFirstlastFrameTasks, firstlastFrameValues, firstlastSlotLayout, transitionVideoValues,
  planFirstlastReferenceImages, planShotReferenceImages, planShotImageReferenceInputs,
  trimShotRoleReferencePrompt,
  firstParagraphEnd, lastParagraphEnd, firstlastMainOffset,
  resolveComfyGates,
} from "./illustrationMedia";

const legacyBindings = {
  templateId: "tpl",
  appearanceSource: "character_card" as const,
  characterLoras: {
    露娜: { loraName: "role.safetensors", loraWeight: 1.1, baseImage: "role.png" },
  },
  styleLora: "style.safetensors",
  styleLoraWeight: 0.7,
  styleBaseImage: "fallback.png",
};

describe("character-card illustration media", () => {
  it("removes role and fallback images from request metadata", () => {
    expect(illustrationRequestMedia(legacyBindings, ["露娜"])).toEqual({
      characterBaseImages: {}, illustrationActorNames: ["露娜"], styleBaseImage: "",
    });
  });

  it("ignores role LoRA and images but keeps the optional global style LoRA", () => {
    expect(illustrationWorkflowMedia(legacyBindings, ["露娜"], ["露娜"])).toEqual({
      loras: [{ name: "style.safetensors", weight: 0.7, character: false }],
      loraName: "style.safetensors", loraWeight: 0.7, baseImage: "", referenceImages: [],
      characterLora: false,
    });
  });
});

describe("illustration LoRA modes", () => {
  const preset = {
    templateId: "tpl",
    characterLoras: {
      甲: { loraName: "a.safetensors", loraWeight: 0.9, baseImage: "a.png" },
      乙: { loraName: "b.safetensors", loraWeight: 1.1, baseImage: "b.png" },
      丙: { baseImage: "c.png" },
    },
    styleLora: "style.safetensors",
    styleLoraWeight: 0.7,
    styleBaseImage: "fallback.png",
  };

  it("世界书模式只上报角色 LoRA 绑定名，不把作品卡名当成角色", () => {
    expect(illustrationRequestMedia(
      { ...preset, appearanceSource: "worldbook" }, ["白露谷"],
    )).toMatchObject({ illustrationActorNames: ["甲", "乙", "丙"] });
  });

  it("只绑兜底风格 LoRA（角色 LoRA 映射为空）时回退到绑定角色卡名", () => {
    // 2026-10-20 实锤：演员池只取 characterLoras 的键 ⇒ 只绑风格 LoRA 时为空
    // ⇒ 后端 known=[] ⇒ actor_count=0 ⇒ 提示词没有角色条目 ⇒ 生图看不到角色面貌。
    // 「没有角色 LoRA」≠「没有角色」：外貌描述不该依赖 LoRA 绑定。
    expect(illustrationRequestMedia(
      { ...preset, characterLoras: {}, appearanceSource: "worldbook" }, ["腓特烈"],
    )).toMatchObject({ illustrationActorNames: ["腓特烈"] });
    // 无任何绑定卡时仍为空（不虚构角色）
    expect(illustrationRequestMedia(
      { ...preset, characterLoras: {}, appearanceSource: "worldbook" }, [],
    )).toMatchObject({ illustrationActorNames: [] });
  });

  it("单 LoRA 只匹配真实在场角色，不把全部绑定卡当作在场角色", () => {
    expect(illustrationWorkflowMedia({ ...preset, loraMode: "single" }, ["乙"], ["甲", "乙"]))
      .toMatchObject({
        loras: [{ name: "b.safetensors", weight: 1.1, character: true }],
        baseImage: "b.png",
      });
  });

  it("单 LoRA 在该角色没有 LoRA 时回退风格 LoRA", () => {
    expect(illustrationWorkflowMedia({ ...preset, loraMode: "single" }, ["丙"], ["甲", "丙"]))
      .toMatchObject({
        loras: [{ name: "style.safetensors", weight: 0.7, character: false }],
        baseImage: "c.png",
      });
  });

  it("单模式双人高潮串联两份角色 LoRA 且不加载兜底风格", () => {
    expect(illustrationWorkflowMedia(
      { ...preset, loraMode: "single" }, ["乙", "甲"], ["甲", "乙"],
    )).toMatchObject({
      loras: [
        { name: "b.safetensors", weight: 1.1, character: true },
        { name: "a.safetensors", weight: 0.9, character: true },
      ],
    });
  });

  it("多 LoRA 固定叠加默认风格与全部在场角色 LoRA", () => {
    expect(illustrationWorkflowMedia({ ...preset, loraMode: "multi" }, ["甲", "乙"], ["甲", "乙"]))
      .toMatchObject({
        loras: [
          { name: "style.safetensors", weight: 0.7, character: false },
          { name: "a.safetensors", weight: 0.9, character: true },
          { name: "b.safetensors", weight: 1.1, character: true },
        ],
      });
  });

  it("多 LoRA 的全部在场角色均无角色 LoRA 时才回退风格", () => {
    expect(illustrationWorkflowMedia({ ...preset, loraMode: "multi" }, ["丁"], ["甲", "乙"]))
      .toMatchObject({
        loras: [{ name: "style.safetensors", weight: 0.7, character: false }],
      });
  });

  it("顾凝霜与苏映晚同场加载默认风格、沈明澜与何舒野", () => {
    const result = illustrationWorkflowMedia({
      templateId: "tpl",
      loraMode: "multi",
      appearanceSource: "worldbook",
      characterLoras: {
        顾凝霜: { loraName: "krea2_沈明澜.safetensors", loraWeight: 1 },
        苏映晚: { loraName: "krea2_何舒野.safetensors", loraWeight: 1 },
      },
      styleLora: "Krea2-Ogipote style-手绘风.safetensors",
      styleLoraWeight: 1,
    }, ["顾凝霜", "苏映晚"], ["白露谷"]);

    expect(result.loras).toEqual([
      { name: "Krea2-Ogipote style-手绘风.safetensors", weight: 1, character: false },
      { name: "krea2_沈明澜.safetensors", weight: 1, character: true },
      { name: "krea2_何舒野.safetensors", weight: 1, character: true },
    ]);
  });

  it("顾凝霜单 LoRA 命中沈明澜且不加载 Ogipote", () => {
    const result = illustrationWorkflowMedia({
      templateId: "tpl",
      loraMode: "single",
      appearanceSource: "worldbook",
      characterLoras: {
        顾凝霜: { loraName: "krea2_沈明澜.safetensors", loraWeight: 1 },
      },
      styleLora: "Krea2-Ogipote style-手绘风.safetensors",
      styleLoraWeight: 1,
    }, ["顾凝霜"], ["白露谷"]);

    expect(result.loras).toEqual([
      { name: "krea2_沈明澜.safetensors", weight: 1, character: true },
    ]);
  });

  it("无 LoRA 模式只保留角色底图", () => {
    expect(illustrationWorkflowMedia({ ...preset, loraMode: "none" }, ["甲"], ["甲"]))
      .toMatchObject({ loras: [], loraName: "", baseImage: "a.png" });
  });

  it.each(["顾凝霜", "苏映晚", "任意角色"])(
    "事件角色丢失时从场景主体恢复任意角色绑定：%s",
    (actor) => {
      expect(resolveIllustrationActors(
        [], [{ name: actor, description: "adult woman" }], [actor, "另一角色"],
      )).toEqual([actor]);
    },
  );

  it.each([
    ["顾凝霜", "krea2_沈明澜.safetensors"],
    ["苏映晚", "krea2_何舒野.safetensors"],
    ["任意角色", "future-character.safetensors"],
  ])("从场景主体恢复后单 LoRA 精确选择绑定：%s", (actor, loraName) => {
    const config = {
      templateId: "tpl", loraMode: "single" as const, appearanceSource: "worldbook" as const,
      characterLoras: { [actor]: { loraName, loraWeight: 1 } },
    };
    const resolved = resolveIllustrationActors([], [{ name: actor }], [actor]);
    expect(illustrationWorkflowMedia(config, resolved, ["作品名"]).loras).toEqual([
      { name: loraName, weight: 1, character: true },
    ]);
  });

  it("世界书单 LoRA 无角色命中且无兜底时拒绝偷偷使用模板残留 LoRA", () => {
    const config = { ...preset, loraMode: "single" as const, styleLora: "" };
    const media = illustrationWorkflowMedia(config, ["丁"], ["白露谷"]);
    expect(illustrationLoraConfigurationError(config, media)).toContain("未命中角色 LoRA");
  });

  it("世界书多 LoRA 缺少默认风格时明确拒绝提交", () => {
    const config = { ...preset, loraMode: "multi" as const, styleLora: "" };
    const media = illustrationWorkflowMedia(config, ["甲"], ["白露谷"]);
    expect(illustrationLoraConfigurationError(config, media)).toContain("默认风格 LoRA");
  });

  it("多 LoRA 按顺序加载整组风格 LoRA（停用行跳过），再叠加角色", () => {
    const config = {
      ...preset,
      loraMode: "multi" as const,
      styleLoras: [
        { name: "s1.safetensors", weight: 0.4 },
        { name: "off.safetensors", weight: 0.5, enabled: false },
        { name: "s3.safetensors", weight: 0.6 },
      ],
    };
    expect(illustrationWorkflowMedia(config, ["甲"], ["甲"]).loras).toEqual([
      { name: "s1.safetensors", weight: 0.4, character: false },
      { name: "s3.safetensors", weight: 0.6, character: false },
      { name: "a.safetensors", weight: 0.9, character: true },
    ]);
  });

  it("单 LoRA 角色全部未命中时用整组风格 LoRA 兜底", () => {
    const config = {
      ...preset,
      loraMode: "single" as const,
      styleLoras: [
        { name: "s1.safetensors", weight: 0.4 },
        { name: "s2.safetensors", weight: 0.5 },
      ],
    };
    expect(illustrationWorkflowMedia(config, ["丙"], ["丙"]).loras).toEqual([
      { name: "s1.safetensors", weight: 0.4, character: false },
      { name: "s2.safetensors", weight: 0.5, character: false },
    ]);
  });

  it("显式清空的风格组不回落旧 styleLora（用户主动清空）", () => {
    const config = {
      ...preset, loraMode: "multi" as const, styleLoras: [],
    };
    const media = illustrationWorkflowMedia(config, ["甲"], ["甲"]);
    expect(media.loras).toEqual([{ name: "a.safetensors", weight: 0.9, character: true }]);
    expect(illustrationLoraConfigurationError(config, media)).toContain("默认风格 LoRA");
  });
});

describe("生图方式（文生图 / 图生图，2026-11-08）", () => {
  const preset = {
    templateId: "tpl",
    appearanceSource: "worldbook" as const,
    loraMode: "single" as const,
    characterLoras: {
      甲: { loraName: "a.safetensors", loraWeight: 0.9, baseImage: "a.png" },
    },
    styleLora: "style.safetensors",
    styleLoraWeight: 0.7,
    styleBaseImage: "fallback.png",
  };

  it("文生图：LoRA 照常，角色/风格底图在云端请求与 ComfyUI 工作流里都不参与", () => {
    const text2img = { ...preset, imageMode: "text2img" as const };
    expect(illustrationRequestMedia(text2img, ["甲"])).toEqual({
      characterBaseImages: {}, illustrationActorNames: ["甲"], styleBaseImage: "",
    });
    expect(illustrationWorkflowMedia(text2img, ["甲"], ["甲"])).toMatchObject({
      loras: [{ name: "a.safetensors", weight: 0.9, character: true }],
      baseImage: "",
    });
  });

  it("文生图请求可仅为 cloud 分镜视频保留角色身份底图", () => {
    expect(illustrationRequestMedia(
      { ...preset, imageMode: "text2img" as const }, ["甲"],
      { includeCharacterIdentity: true },
    )).toMatchObject({
      characterBaseImages: { 甲: "a.png" }, styleBaseImage: "",
    });
  });

  it("图生图：底图与 LoRA 同时参与（云端拿角色/风格底图，ComfyUI 拿 base_image）", () => {
    const img2img = { ...preset, imageMode: "img2img" as const };
    expect(illustrationRequestMedia(img2img, ["甲"])).toMatchObject({
      characterBaseImages: { 甲: "a.png" }, styleBaseImage: "fallback.png",
    });
    expect(illustrationWorkflowMedia(img2img, ["甲"], ["甲"])).toMatchObject({
      loras: [{ name: "a.safetensors", weight: 0.9, character: true }],
      baseImage: "a.png",
    });
  });

  it("旧预设按改动前的隐式口径回填：有条目底图=图生图，无底图/角色卡模式=文生图", () => {
    expect(resolveIllustrationImageMode(preset)).toBe("img2img");
    expect(resolveIllustrationImageMode({
      ...preset, characterLoras: { 甲: { loraName: "a.safetensors" } }, styleBaseImage: "",
    })).toBe("text2img");
    expect(resolveIllustrationImageMode({ ...preset, appearanceSource: "character_card" }))
      .toBe("text2img");
  });

  it("图生图但一张底图都没有时退回文生图，不凭空造参考图", () => {
    const empty = {
      ...preset, imageMode: "img2img" as const,
      characterLoras: { 甲: { loraName: "a.safetensors" } }, styleBaseImage: "",
    };
    expect(illustrationWorkflowMedia(empty, ["甲"], ["甲"])).toMatchObject({ baseImage: "" });
    expect(illustrationRequestMedia(empty, ["甲"])).toMatchObject({
      characterBaseImages: {}, styleBaseImage: "",
    });
  });
});

describe("resolveVideoMode（V1.5/B1 视频模式决策）", () => {
  it("事件 videoMode 优先于 preset", () => {
    expect(resolveVideoMode({ videoMode: "climax" }, "firstlast")).toBe("firstlast");
  });

  it("无事件字段时回退 preset.videoMode", () => {
    expect(resolveVideoMode({ videoMode: "firstlast" }, undefined)).toBe("firstlast");
  });

  it("两者都缺省 → climax（旧预设兼容）", () => {
    expect(resolveVideoMode(undefined, undefined)).toBe("climax");
    expect(resolveVideoMode({}, undefined)).toBe("climax");
  });

  it("非法事件值忽略，走 preset 回退", () => {
    expect(resolveVideoMode({ videoMode: "climax" }, "bogus")).toBe("climax");
  });
});

describe("resolveVideoTemplateChoice（触发闸门：climax 认后端视频成稿，不认 motion）", () => {
  const preset = (over: Record<string, unknown> = {}) => ({
    templateId: "img", videoTemplateId: "vid", smartVideo: true, ...over,
  });

  it("firstlast：配置了视频模板即触发，不看视频成稿/smartVideo（楼层触发）", () => {
    expect(resolveVideoTemplateChoice(preset(), "firstlast", "")).toBe(true);
    expect(resolveVideoTemplateChoice(preset({ smartVideo: false }), "firstlast", "")).toBe(true);
  });

  it("climax：后端编排出视频提示词即出槽", () => {
    expect(resolveVideoTemplateChoice(preset(), "climax", "[元信息]：8 seconds，9:16")).toBe(true);
    expect(resolveVideoTemplateChoice(preset(), "climax", "  [元信息]  ")).toBe(true);
  });

  it("climax：后端没编排视频提示词（静态画面）→ 只出图；空白串同样不算", () => {
    expect(resolveVideoTemplateChoice(preset(), "climax", "")).toBe(false);
    expect(resolveVideoTemplateChoice(preset(), "climax", "   \n ")).toBe(false);
  });

  it("climax：smartVideo 关是总闸，视频成稿也压不动", () => {
    expect(resolveVideoTemplateChoice(preset({ smartVideo: false }), "climax", "视频P")).toBe(false);
  });

  it("没配视频模板 → 永不触发视频（firstlast 也不例外）", () => {
    expect(resolveVideoTemplateChoice(preset({ videoTemplateId: undefined }), "firstlast", "视频P")).toBe(false);
    expect(resolveVideoTemplateChoice(preset({ videoTemplateId: undefined }), "climax", "视频P")).toBe(false);
  });
});

describe("transitionVideoValues（W3 转场视频 2 任务排队）", () => {
  const exposed = [
    { node_id: "3", field: "first", semantic: "first", binding: "first_frame_image" },
    { node_id: "7", field: "last", semantic: "last", binding: "last_frame_image" },
    { node_id: "9", field: "duration", semantic: "duration", binding: "video_duration" },
    { node_id: "10", field: "mode", semantic: "mode", binding: "video_mode" },
  ];
  const media = { negativePrompt: "bad", loraName: "style.safetensors", loraWeight: 0.7 };
  const latentSize = { width: 1024, height: 576 };

  it("图片1=上尾帧、图片2=当前首帧（转场起终点），videoMode 走 firstlast", () => {
    const values = transitionVideoValues(exposed, "转场提示词", media, latentSize, {
      prevTailDesc: "上一楼层尾帧", firstFrameDesc: "当前首帧",
      prevTailImage: "prev-tail.png", firstFrameImage: "curr-first.png",
    });
    expect(values["3.first"]).toBe("prev-tail.png");
    expect(values["7.last"]).toBe("curr-first.png");
    expect(values["10.mode"]).toBe("firstlast");
  });

  it("坑G：转场时长缺省 → 不注入 video_duration（交视频模型默认，不兑底正片时长）", () => {
    const values = transitionVideoValues(exposed, "转场", media, latentSize, {
      prevTailImage: "prev.png", firstFrameImage: "first.png",
    });
    expect("9.duration" in values).toBe(false);
  });

  it("坑G：transitionDurationHint 有值才写秒数", () => {
    const values = transitionVideoValues(exposed, "转场", media, latentSize, {
      transitionDurationHint: 3, prevTailImage: "prev.png", firstFrameImage: "first.png",
    });
    expect(values["9.duration"]).toBe(3);
  });

  it("第 94 刀：转场视频同样带角色参考图（图片 3+ 走同一套槽）", () => {
    const withRef = [
      ...exposed,
      { node_id: "81", field: "image", semantic: "image", binding: "reference_image" },
    ];
    const values = transitionVideoValues(withRef, "转场", media, latentSize, {
      prevTailImage: "prev.png", firstFrameImage: "first.png",
      referenceImages: ["up_甲.png"],
    });
    expect(values["81.image"]).toBe("up_甲.png");
  });
});

// ===== 第 94 刀：首尾帧参考生成——图片 3、4、5… = 在场角色底图 =====
describe("planFirstlastReferenceImages（参考图顺序与缺图清单）", () => {
  it("按在场角色顺序取底图；没底图的角色进 missing，不占参考图位", () => {
    const plan = planFirstlastReferenceImages(["甲", "乙", "丙"], {
      甲: "D:/out/甲.png", 丙: "D:/out/丙.png",
    });
    expect(plan.refs).toEqual([
      { name: "甲", source: "D:/out/甲.png" },
      { name: "丙", source: "D:/out/丙.png" },
    ]);
    expect(plan.missing).toEqual(["乙"]);
  });

  it("角色名去重去空；同一张底图只留一张参考图（别把同一人重复编号）", () => {
    const plan = planFirstlastReferenceImages(["甲", " 甲 ", "", "丁"], {
      甲: "D:/out/甲.png", 丁: "D:/out/甲.png",
    });
    expect(plan.refs).toEqual([{ name: "甲", source: "D:/out/甲.png" }]);
    expect(plan.missing).toEqual([]);
  });
});

describe("planShotImageReferenceInputs（T175 图片阶段）", () => {
  it("base_image 模板：场景图作底图，角色状态图作参考", () => {
    expect(planShotImageReferenceInputs("scene.png", ["a.png", "b.png"], true)).toEqual({
      baseImage: "scene.png", referenceImages: ["a.png", "b.png"],
    });
  });

  it("reference-only 模板：场景图在前、角色状态图在后，不占 base_image", () => {
    expect(planShotImageReferenceInputs("scene.png", ["a.png", "b.png"], false)).toEqual({
      baseImage: "", referenceImages: ["scene.png", "a.png", "b.png"],
    });
  });
});

describe("planShotReferenceImages（T175 单图分镜视频）", () => {
  it("图片1由本镜分镜图占用，角色底图从图片2连续编号", () => {
    expect(planShotReferenceImages([
      { name: "甲", image_index: 2, base_image: "a.png" },
      { name: "乙", image_index: 3, base_image: "b.png" },
    ])).toEqual({
      refs: [
        { name: "甲", image_index: 2, source: "a.png" },
        { name: "乙", image_index: 3, source: "b.png" },
      ],
      missing: [],
    });
  });

  it("共享底图复用同一编号，不挤占后续角色位", () => {
    expect(planShotReferenceImages([
      { name: "甲", image_index: 2, base_image: "shared.png", shared: true },
      { name: "乙", image_index: 2, base_image: "shared.png", shared: true },
      { name: "丙", image_index: 3, base_image: "c.png" },
    ])).toEqual({
      refs: [
        { name: "甲", image_index: 2, source: "shared.png" },
        { name: "丙", image_index: 3, source: "c.png" },
      ],
      missing: [],
    });
  });

  it("编号断口或底图缺失时从失败处截断，后续图片不前移", () => {
    expect(planShotReferenceImages([
      { name: "甲", image_index: 2, base_image: "a.png" },
      { name: "乙", image_index: 4, base_image: "b.png" },
      { name: "丙", image_index: 3, base_image: "c.png" },
    ])).toEqual({ refs: [{ name: "甲", image_index: 2, source: "a.png" }], missing: ["乙"] });
    expect(planShotReferenceImages([
      { name: "甲", image_index: 2, base_image: "a.png" },
      { name: "乙", image_index: 3, base_image: "", has_base_image: false },
      { name: "丙", image_index: 4, base_image: "c.png" },
    ])).toEqual({ refs: [{ name: "甲", image_index: 2, source: "a.png" }], missing: ["乙"] });
  });
});

describe("trimShotRoleReferencePrompt（T175 上传截断一致性）", () => {
  const prompt = [
    "镜头缓慢推进。",
    "视频角色参考：图片2=甲 的角色参考图；图片3=乙 的角色参考图；图片4=丙 的角色参考图",
    "只按角色参考图锁定外貌。",
  ].join("\n");

  it("全部角色上传成功时逐字节保留提示词", () => {
    expect(trimShotRoleReferencePrompt(prompt, [2, 3, 4])).toBe(prompt);
  });

  it("中间上传失败时删除失败位及后续角色声明", () => {
    const trimmed = trimShotRoleReferencePrompt(prompt, [2]);
    expect(trimmed).toContain("图片2=甲");
    expect(trimmed).not.toContain("图片3=乙");
    expect(trimmed).not.toContain("图片4=丙");
  });

  it("当前镜图也上传失败时移除整段和空图外貌声明", () => {
    const trimmed = trimShotRoleReferencePrompt(prompt, []);
    expect(trimmed).not.toContain("视频角色参考：");
    expect(trimmed).not.toContain("只按角色参考图锁定外貌");
    expect(trimmed).toContain("镜头缓慢推进。");
  });
});

describe("planFirstlastFrameTasks（V1.6/P5 首尾帧顺序链·图来源计划）", () => {
  it("reuse + 有上尾帧图 → 首帧复用（零生图），尾帧用 lastFrameDesc 生成", () => {
    const plan = planFirstlastFrameTasks({
      transition: "reuse",
      prevTailUrl: "local://tail.png",
      firstFrameDesc: "面馆暖光",
      lastFrameDesc: "她抿了口汤",
    });
    expect(plan.tasks).toEqual([
      { frame: "first", kind: "reuse", imageUrl: "local://tail.png" },
      { frame: "last", kind: "generate", desc: "她抿了口汤" },
    ]);
    expect(plan.canGenerateVideo).toBe(true);
  });

  it("regenerate → 首帧用 firstFrameDesc 生成，尾帧生成（两帧都生图）", () => {
    const plan = planFirstlastFrameTasks({
      transition: "regenerate",
      prevTailUrl: "local://tail.png",
      firstFrameDesc: "雨夜面馆门口",
      lastFrameDesc: "灯笼摇晃",
    });
    expect(plan.tasks).toEqual([
      { frame: "first", kind: "generate", desc: "雨夜面馆门口" },
      { frame: "last", kind: "generate", desc: "灯笼摇晃" },
    ]);
    expect(plan.canGenerateVideo).toBe(true);
  });

  it("ambiguous → 视为独立生成（与 regenerate 同路径）", () => {
    const plan = planFirstlastFrameTasks({
      transition: "ambiguous",
      firstFrameDesc: "清晨车站",
      lastFrameDesc: "列车远去",
    });
    expect(plan.tasks[0]).toEqual({ frame: "first", kind: "generate", desc: "清晨车站" });
    expect(plan.canGenerateVideo).toBe(true);
  });

  it("事件 lastFrameUrl 有值 → 尾帧直接复用现成图（不浪费生图）", () => {
    const plan = planFirstlastFrameTasks({
      transition: "regenerate",
      firstFrameDesc: "船头",
      lastFrameUrl: "local://event-last.png",
    });
    expect(plan.tasks).toEqual([
      { frame: "first", kind: "generate", desc: "船头" },
      { frame: "last", kind: "existing", imageUrl: "local://event-last.png" },
    ]);
  });

  it("首帧无来源（无 reuse 图且无描述）→ canGenerateVideo=false（视频不可成片）", () => {
    expect(planFirstlastFrameTasks({ transition: "regenerate", lastFrameDesc: "只有尾帧" }).canGenerateVideo).toBe(false);
    expect(planFirstlastFrameTasks({ transition: "reuse" }).canGenerateVideo).toBe(false);
  });

  it("尾帧无来源（无 lastFrameUrl 且无描述）→ 尾帧缺图但首帧在仍可成片（降级首帧单图）", () => {
    const plan = planFirstlastFrameTasks({ transition: "regenerate", firstFrameDesc: "首帧" });
    expect(plan.tasks).toEqual([{ frame: "first", kind: "generate", desc: "首帧" }]);
    expect(plan.canGenerateVideo).toBe(true);
  });

  it("空白描述不产生 generate 任务（避免提交空 prompt 生图）", () => {
    const plan = planFirstlastFrameTasks({ transition: "regenerate", firstFrameDesc: "  " });
    expect(plan.tasks).toEqual([]);
    expect(plan.canGenerateVideo).toBe(false);
  });
});

describe("firstlastSlotLayout（V1.6/P5+ 独立图片模式槽位布局）", () => {
  it("regenerate 双帧：主槽=首帧新图，尾帧新图进 :last 副槽", () => {
    const plan = planFirstlastFrameTasks({ transition: "regenerate", firstFrameDesc: "首帧", lastFrameDesc: "尾帧" });
    expect(firstlastSlotLayout(plan)).toEqual({ main: "first_prompt", lastSlot: true });
  });

  it("regenerate 仅首帧描述：主槽=首帧新图，无副槽", () => {
    const plan = planFirstlastFrameTasks({ transition: "regenerate", firstFrameDesc: "首帧" });
    expect(firstlastSlotLayout(plan)).toEqual({ main: "first_prompt", lastSlot: false });
  });

  it("reuse + 尾帧新图：主槽=尾帧新图（本楼层唯一新画面）", () => {
    const plan = planFirstlastFrameTasks({ transition: "reuse", prevTailUrl: "local://prev.png", lastFrameDesc: "尾帧" });
    expect(firstlastSlotLayout(plan)).toEqual({ main: "last_prompt", lastSlot: false });
  });

  it("reuse + 事件尾帧现成图：主槽直接显示事件图", () => {
    const plan = planFirstlastFrameTasks({ transition: "reuse", prevTailUrl: "local://prev.png", lastFrameUrl: "local://last.png" });
    expect(firstlastSlotLayout(plan)).toEqual({ main: "last_frame_url", lastSlot: false });
  });

  it("reuse 无尾帧素材：主槽显示上尾帧图（画面延续）", () => {
    const plan = planFirstlastFrameTasks({ transition: "reuse", prevTailUrl: "local://prev.png" });
    expect(firstlastSlotLayout(plan)).toEqual({ main: "prev_tail_url", lastSlot: false });
  });

  it("无首帧仅尾帧可生成（图片模式放宽）：主槽=尾帧新图", () => {
    const plan = planFirstlastFrameTasks({ lastFrameDesc: "尾帧" });
    expect(firstlastSlotLayout(plan)).toEqual({ main: "last_prompt", lastSlot: false });
  });

  it("无任何帧素材：null（调用方拦截）", () => {
    expect(firstlastSlotLayout(planFirstlastFrameTasks({}))).toBeNull();
  });
});

describe("第 34 刀 首尾帧固定落点（第一张图在第一段下方、最后一张图在最后一段下方）", () => {
  // 段落分隔＝空行（与后端 story_frames._PARAGRAPH_SPLIT 同口径）。
  const text = "第一段正文。\n\n第二段正文。";

  it("firstParagraphEnd 取第一个空行的起点；无空行则整段末尾", () => {
    expect(firstParagraphEnd(text)).toBe("第一段正文。".length);
    expect(firstParagraphEnd("只有一段。")).toBe("只有一段。".length);
    expect(firstParagraphEnd("甲\r\n\r\n乙")).toBe(1);     // CRLF 空行
    expect(firstParagraphEnd("甲\n   \n乙")).toBe(1);      // 只含空白的空行
    expect(firstParagraphEnd("")).toBe(0);
  });

  it("lastParagraphEnd 恒为正文末尾（最后一张图必然存在）", () => {
    expect(lastParagraphEnd(text)).toBe(text.length);
    expect(lastParagraphEnd("")).toBe(0);
  });

  it("视频模式：主槽装正片 ⇒ 落末段末", () => {
    // 视频模式下首帧图/尾帧图走 :first/:last 副槽，主槽是整楼层的成片 ⇒ 末段末。
    expect(firstlastMainOffset({
      video: true, text, transition: "regenerate", firstFrameDesc: "首帧",
    })).toBe(text.length);
  });

  it("独立图片模式 + 首帧新图（layout.main=first_prompt）：主槽落首段末", () => {
    expect(firstlastMainOffset({
      video: false, text, transition: "regenerate", firstFrameDesc: "首帧", lastFrameDesc: "尾帧",
    })).toBe("第一段正文。".length);
  });

  it("独立图片模式 + 尾帧新图（reuse）：主槽落末段末", () => {
    expect(firstlastMainOffset({
      video: false, text, transition: "reuse", prevTailUrl: "local://prev.png", lastFrameDesc: "尾帧",
    })).toBe(text.length);
  });

  it("独立图片模式 + 无任何帧素材：落末段末（不落空 offset）", () => {
    expect(firstlastMainOffset({ video: false, text })).toBe(text.length);
  });
});

describe("firstlastFrameValues（V1.6/P5 首尾帧生图模板 values）", () => {
  const exposed = [
    { node_id: "3", field: "text", semantic: "prompt", binding: "prompt" },
    { node_id: "4", field: "name", semantic: "lora", binding: "lora_name" },
    { node_id: "5", field: "weight", semantic: "lora_weight", binding: "lora_weight" },
    { node_id: "6", field: "image", semantic: "base_image", binding: "base_image" },
    { node_id: "7", field: "neg", semantic: "negative", binding: "negative_prompt" },
    { node_id: "8", field: "w", semantic: "latent_width", binding: "latent_width" },
    { node_id: "9", field: "h", semantic: "latent_height", binding: "latent_height" },
  ];

  it("prompt=帧画面描述，LoRA/底图/负面/latent 复用插画模板媒体", () => {
    expect(firstlastFrameValues(
      exposed, "雨夜面馆门口，灯笼摇晃",
      { negativePrompt: "nsfw", loraName: "role.safetensors", loraWeight: 1.1, baseImage: "role.png" },
      { width: 704, height: 1024 },
    )).toEqual({
      "3.text": "雨夜面馆门口，灯笼摇晃",
      "4.name": "role.safetensors",
      "5.weight": 1.1,
      "6.image": "role.png",
      "7.neg": "nsfw",
      "8.w": 704,
      "9.h": 1024,
    });
  });

  it("空媒体值不注入对应 binding（不覆盖模板原值）", () => {
    expect(firstlastFrameValues(exposed, "船头", {}, { width: 704, height: 1024 })).toEqual({
      "3.text": "船头",
      "8.w": 704,
      "9.h": 1024,
    });
  });
});


describe("第59刀 段桥判定 isSegmentBridgeEvent", () => {
  it("firstlast + 只下发转场提示词（无正片提示词）⇒ 段桥", () => {
    expect(isSegmentBridgeEvent({
      useVideo: true, videoMode: "firstlast",
      videoPrompt: "", transitionVideoPrompt: "bridge prompt",
    })).toBe(true);
  });

  it("主图（有正片提示词）/非 firstlast/视频未启用 ⇒ 非段桥", () => {
    expect(isSegmentBridgeEvent({
      useVideo: true, videoMode: "firstlast",
      videoPrompt: "main prompt", transitionVideoPrompt: "bridge",
    })).toBe(false);
    expect(isSegmentBridgeEvent({
      useVideo: true, videoMode: "climax",
      videoPrompt: "", transitionVideoPrompt: "bridge",
    })).toBe(false);
    expect(isSegmentBridgeEvent({
      useVideo: false, videoMode: "firstlast",
      videoPrompt: "", transitionVideoPrompt: "bridge",
    })).toBe(false);
  });
});

describe("视频时长解析 resolveVideoDuration（剧情判定 4–8s，兜底 5）", () => {
  it("后端剧情判定值生效（未设显式预设时）", () => {
    expect(resolveVideoDuration({}, { duration: 6 })).toBe(6);
    expect(resolveVideoDuration(undefined, { duration: 8 })).toBe(8);
  });

  it("用户显式预设覆盖剧情判定值", () => {
    expect(resolveVideoDuration({ videoDurationHint: 10 }, { duration: 6 })).toBe(10);
  });

  it("0/缺省/非法值不注入（保留模板默认）", () => {
    expect(resolveVideoDuration({}, { duration: 0 })).toBeUndefined();
    expect(resolveVideoDuration({}, undefined)).toBeUndefined();
    expect(resolveVideoDuration({ videoDurationHint: 0 }, {})).toBeUndefined();
    expect(resolveVideoDuration({}, { duration: Number.NaN })).toBeUndefined();
  });
});

describe("resolveBaseImageSource（底图引用归一，2026-10-31 LoadImage 实锤）", () => {
  const LOCAL_VIEW = "/api/comfyui/local-view?path=" + encodeURIComponent(
    "C:\\demo\\userdata\\pictures\\某作品\\SAVE02\\pictures\\workflow_03780d6582af1705874d8c4f.png",
  );

  it("已完成的 local-view 相对地址不再二次包装，文件名取 path 参数的真实图片名", () => {
    // 二次包装会取回 404 JSON（{"detail":"本地图片不存在"}）并被当图片上传，
    // ComfyUI 报 LoadImage (#61): cannot identify image file '/ComfyUI/input/local-view?path=…'。
    expect(resolveBaseImageSource(LOCAL_VIEW)).toEqual({
      needsWrap: false,
      source: LOCAL_VIEW,
      filename: "workflow_03780d6582af1705874d8c4f.png",
    });
  });

  it("绝对 http 地址同样不包装（含旧消息里的 127.0.0.1 写法）", () => {
    const absolute = `http://127.0.0.1:8010${LOCAL_VIEW}`;
    expect(resolveBaseImageSource(absolute)).toMatchObject({
      needsWrap: false, filename: "workflow_03780d6582af1705874d8c4f.png",
    });
  });

  it("view 地址按 filename 参数取文件名，query 里的斜杠不参与命名", () => {
    expect(resolveBaseImageSource(
      "/api/comfyui/view?filename=ComfyUI_00012_.png&subfolder=sub&type=output",
    )).toEqual({
      needsWrap: false,
      source: "/api/comfyui/view?filename=ComfyUI_00012_.png&subfolder=sub&type=output",
      filename: "ComfyUI_00012_.png",
    });
  });

  it("裸本地路径需要包装，文件名取末段", () => {
    expect(resolveBaseImageSource("D:\\out\\角色底图.png")).toEqual({
      needsWrap: true, source: "D:\\out\\角色底图.png", filename: "角色底图.png",
    });
  });

  it("data: 地址不包装且用占位文件名（无路径可解析）", () => {
    expect(resolveBaseImageSource("data:image/png;base64,AAAA")).toEqual({
      needsWrap: false, source: "data:image/png;base64,AAAA", filename: "base.png",
    });
  });
});

// ───────── 首帧真实像素尺寸 → 视频节点 width/height（2026-10-31 用户定案）─────────
// 用户原话：「图片的宽高要和视频的宽高一致」。量尺寸只为覆盖模板里的分辨率连线；
// 量不到（无 createImageBitmap / 解码失败）绝不能把整条出图链判死 ⇒ 一律退 undefined。
describe("首帧尺寸量取与视频节点对齐", () => {
  afterEach(() => vi.unstubAllGlobals());
  const blob = () => new Blob([new Uint8Array([0x89, 0x50])], { type: "image/png" });

  it("量到像素 ⇒ 返回真实宽高（视频与首帧逐像素对齐的数据源）", async () => {
    vi.stubGlobal("createImageBitmap", async () => ({ width: 864, height: 1536 }));
    await expect(imagePixelSizeFromBlob(blob())).resolves.toEqual({ width: 864, height: 1536 });
  });

  it("环境没有 createImageBitmap ⇒ undefined，不去调用、不抛（jsdom/老浏览器不卡链）", async () => {
    await expect(imagePixelSizeFromBlob(blob())).resolves.toBeUndefined();
  });

  it("解码出 0 尺寸（坏字节）⇒ undefined 而不是把 0 提交给视频节点", async () => {
    vi.stubGlobal("createImageBitmap", async () => ({ width: 0, height: 1536 }));
    await expect(imagePixelSizeFromBlob(blob())).resolves.toBeUndefined();
  });

  it("createImageBitmap 抛错 ⇒ undefined（解码失败上界，不冒泡成出图失败）", async () => {
    vi.stubGlobal("createImageBitmap", async () => { throw new Error("decode failed"); });
    await expect(imagePixelSizeFromBlob(blob())).resolves.toBeUndefined();
  });

  it("已在 32 网格的尺寸原样通过（标准成图口径 ⇒ 取整是恒等变换）", () => {
    expect(alignSizeForVideoNode({ width: 864, height: 1536 })).toEqual({ width: 864, height: 1536 });
  });

  it("不在网格上的尺寸就近取整到 32 的倍数（节点 step 32）", () => {
    expect(alignSizeForVideoNode({ width: 1000, height: 1500 })).toEqual({ width: 992, height: 1504 });
  });

  it("退化的小尺寸抬到下限 32（节点 min 32，出不了非法值）", () => {
    expect(alignSizeForVideoNode({ width: 10, height: 8 })).toEqual({ width: 32, height: 32 });
  });

  it("超上限 16384 ⇒ undefined，交回模板默认而不是提交非法尺寸", () => {
    expect(alignSizeForVideoNode({ width: 864, height: 20000 })).toBeUndefined();
    expect(alignSizeForVideoNode(undefined)).toBeUndefined();
  });
});

describe("模板能力分组与逐镜自动选择（2026-11-12）", () => {
  const field = (binding: string) => ({
    node_id: "1", field: binding, semantic: binding, binding,
  });

  it("纯提示词模板＝文生图；base_image＝图生图；base+mask＝重绘；reference_image＝参考生图", () => {
    expect(imageTemplateCapabilities({ exposed: [field("prompt")] })).toEqual(["text2img"]);
    expect(imageTemplateCapabilities({ exposed: [field("prompt"), field("base_image")] }))
      .toEqual(["img2img"]);
    expect(imageTemplateCapabilities({
      exposed: [field("prompt"), field("base_image"), field("mask")],
    })).toEqual(["img2img", "inpaint"]);
    expect(imageTemplateCapabilities({
      exposed: [field("prompt"), field("reference_image_1")],
    })).toEqual(["reference"]);
  });

  it("后端要求 img2img 且已配图生图模板 ⇒ 用该模板", () => {
    expect(resolveIllustrationTemplateId({
      templateId: "t-text", imageMode: "text2img",
      imageTemplates: { text2img: "t-text", img2img: "t-i2i" },
    }, { image_mode: "img2img" })).toEqual({
      id: "t-i2i", mode: "img2img", fallback: false,
    });
  });

  it("后端要求 img2img 但未配图生图模板 ⇒ 回落文生图并标记 fallback", () => {
    expect(resolveIllustrationTemplateId({
      templateId: "t-text", imageMode: "text2img",
    }, { image_mode: "img2img" })).toEqual({
      id: "t-text", mode: "img2img", fallback: true,
    });
    // 场景没写 image_mode 时沿用旧全局开关，旧预设逐字不变。
    expect(resolveIllustrationTemplateId({
      templateId: "t-text", imageMode: "img2img",
    }, undefined)).toMatchObject({ id: "t-text", mode: "img2img", fallback: true });
  });

  it("视频模板按首尾帧/图生视频分槽，未配回落 legacy", () => {
    expect(resolveVideoTemplateId({
      videoTemplateId: "v-legacy", firstlast: true,
      videoTemplates: { firstlast: "v-firstlast" },
    }, undefined)).toEqual({ id: "v-firstlast", mode: "firstlast", fallback: false });
    expect(resolveVideoTemplateId({
      videoTemplateId: "v-legacy", firstlast: false,
      videoTemplates: { image2video: "v-i2v" },
    }, undefined)).toEqual({ id: "v-i2v", mode: "image2video", fallback: false });
    expect(resolveVideoTemplateId({
      videoTemplateId: "v-legacy", firstlast: false,
    }, undefined)).toEqual({ id: "v-legacy", mode: "image2video", fallback: true });
  });
});

// 第 134 刀：三条异步媒体链的编译闸从视图下沉到本模块（视图只消费，不自己拼布尔）。
// 🔴 真实失败路径：把槽级开关 AND 进 comfyIllustrate/comfyVideo ⇒ 后端不编译分镜序列
//    ⇒ 全局模式整条 37 镜序列消失、退化成聊天单图。只有 audio 能这样闸。
describe("媒体链编译闸 resolveComfyGates（第 134 刀）", () => {
  const preset = {
    templateId: "t-img", enableAudio: true, audioTemplateId: "t-audio",
    videoTemplateId: "t-vid",
  };

  it("缺省（无槽级开关）⇒ 三闸与旧口径逐字一致", () => {
    expect(resolveComfyGates(true, preset)).toEqual({
      comfyIllustrate: true, comfyAudio: true, comfyVideo: true, videoTemplateId: "t-vid",
    });
    expect(resolveComfyGates(true, { ...preset, slotTemplates: {} })).toEqual({
      comfyIllustrate: true, comfyAudio: true, comfyVideo: true, videoTemplateId: "t-vid",
    });
  });

  it("audio 槽关闭 ⇒ 只闸音频（后端零 LLM 跳过并留痕）", () => {
    expect(resolveComfyGates(true, { ...preset, slotTemplates: { audio: false } })).toEqual({
      comfyIllustrate: true, comfyAudio: false, comfyVideo: true, videoTemplateId: "t-vid",
    });
  });

  it("图片/视频槽关闭 ⇒ 编译闸不动（通道由后端逐镜标记，前端提交出口分流）", () => {
    for (const slot of ["text2img", "img2img", "inpaint", "reference", "video"]) {
      expect(resolveComfyGates(true, { ...preset, slotTemplates: { [slot]: false } }), slot)
        .toEqual({
          comfyIllustrate: true, comfyAudio: true, comfyVideo: true, videoTemplateId: "t-vid",
        });
    }
  });

  it("剧情自动生成总开关关闭 ⇒ 三闸全灭（零 token）", () => {
    expect(resolveComfyGates(false, preset)).toEqual({
      comfyIllustrate: false, comfyAudio: false, comfyVideo: false, videoTemplateId: "t-vid",
    });
  });

  it("未配模板 ⇒ 对应闸灭；只有图片模板时视频闸也灭", () => {
    expect(resolveComfyGates(true, undefined)).toEqual({
      comfyIllustrate: false, comfyAudio: false, comfyVideo: false, videoTemplateId: "",
    });
    expect(resolveComfyGates(true, { templateId: "t-img" })).toEqual({
      comfyIllustrate: true, comfyAudio: false, comfyVideo: false, videoTemplateId: "",
    });
    // 旧预设只有 imageTemplates 分槽也算已配图（2026-11-12 口径不变）
    expect(resolveComfyGates(true, { templateId: "", imageTemplates: { img2img: "t-i2i" } })
      .comfyIllustrate).toBe(true);
  });
});
