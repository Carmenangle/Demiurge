import { describe, expect, it } from "vitest";

import {
  KIND_ALIASES,
  KIND_LABELS,
  detectModelKind,
  normalizeKind,
  switcherForKind,
} from "./modelKind";

describe("detectModelKind — 对话", () => {
  it("普通对话模型", () => {
    for (const name of ["gpt-5.6-terra", "claude-opus-4-8", "deepseek-v4-pro",
      "glm-5.1", "kimi-k2", "qwen3.5", "gemini-2.5-pro"]) {
      expect(detectModelKind(name)).toBe("chat");
    }
  });
});

describe("detectModelKind — 生图", () => {
  it("常见生图模型", () => {
    for (const name of ["dall-e-3", "dalle-3", "flux-1.1-pro", "sdxl",
      "stable-diffusion-xl", "midjourney-v6", "seedream-3", "qwen-image"]) {
      expect(detectModelKind(name)).toBe("image");
    }
  });

  it("带 image 后缀的", () => {
    expect(detectModelKind("grok-image")).toBe("image");
    expect(detectModelKind("some-image")).toBe("image");
  });

  it("中文关键词", () => {
    expect(detectModelKind("某某生图模型")).toBe("image");
  });
});

describe("detectModelKind — 视频", () => {
  it("常见视频模型", () => {
    for (const name of ["sora-2", "veo-3", "kling-2.0", "runway-gen3",
      "hunyuan-video", "wan-2.1", "seedance-1.0", "vidu-q2"]) {
      expect(detectModelKind(name)).toBe("video");
    }
  });

  it("🔴 图生视频是视频不是生图", () => {
    // `sora-2-image-to-video` 同时含 image 和 video，必须判成 video。
    expect(detectModelKind("sora-2-image-to-video")).toBe("video");
    expect(detectModelKind("kling-i2v")).toBe("video");
    expect(detectModelKind("wan-t2v")).toBe("video");
  });
});

describe("detectModelKind — 音频", () => {
  it("常见音频/音乐模型", () => {
    for (const name of ["suno-v4", "tts-1", "whisper-1", "elevenlabs-v3",
      "musicgen-large", "stable-audio-open"]) {
      expect(detectModelKind(name)).toBe("audio");
    }
  });

  it("🔴 gpt-4o-audio-preview 是音频不是对话", () => {
    // 名字里含 `gpt-4o`（对话），但它是音频模型 —— 具体类别必须先判。
    expect(detectModelKind("gpt-4o-audio-preview")).toBe("audio");
  });

  it("中文关键词", () => {
    expect(detectModelKind("某某音乐生成")).toBe("audio");
  });
});

describe("detectModelKind — 视觉", () => {
  it("视觉理解模型", () => {
    for (const name of ["qwen-vl-max", "llava-1.6", "internvl2", "pixtral-12b"]) {
      expect(detectModelKind(name)).toBe("vision");
    }
  });

  it("视觉不等于生图", () => {
    // `qwen-vl-max` 能读图但不出图。
    expect(detectModelKind("qwen-vl-max")).toBe("vision");
    expect(detectModelKind("qwen-image")).toBe("image");
  });
});

describe("detectModelKind — 其他", () => {
  it("嵌入模型", () => {
    for (const name of ["text-embedding-3-large", "bge-m3", "bge-large-zh"]) {
      expect(detectModelKind(name)).toBe("embedding");
    }
  });

  it("PPT 模型", () => {
    expect(detectModelKind("gamma-presentation")).toBe("ppt");
  });

  it("空名退回对话", () => {
    expect(detectModelKind("")).toBe("chat");
    expect(detectModelKind("   ")).toBe("chat");
  });
});

describe("显式类别优先于推断", () => {
  it("hint 合法时直接用它", () => {
    // 名字像对话，但用户/配置明确说是生图。
    expect(detectModelKind("my-model", "image")).toBe("image");
    expect(detectModelKind("flux-1.1", "chat")).toBe("chat");
  });

  it("hint 不合法时忽略它", () => {
    expect(detectModelKind("flux-1.1", "莫名其妙")).toBe("image");
  });
});

describe("normalizeKind", () => {
  it("认中文标签", () => {
    expect(normalizeKind("生图")).toBe("image");
    expect(normalizeKind("音频")).toBe("audio");
  });

  it("认用户嘴里的英文名", () => {
    expect(normalizeKind("conversations")).toBe("chat");
    expect(normalizeKind("drawing")).toBe("image");
    expect(normalizeKind("music")).toBe("audio");
  });

  it("认常见别名", () => {
    expect(normalizeKind("llm")).toBe("chat");
    expect(normalizeKind("tts")).toBe("audio");
    expect(normalizeKind("vlm")).toBe("vision");
  });

  it("不认识返回 undefined", () => {
    expect(normalizeKind("nonsense")).toBeUndefined();
    expect(normalizeKind("")).toBeUndefined();
    expect(normalizeKind(null)).toBeUndefined();
  });
});

describe("switcherForKind", () => {
  it("五类各有位置", () => {
    expect(switcherForKind("chat")).toBe("chat");
    expect(switcherForKind("image")).toBe("image");
    expect(switcherForKind("video")).toBe("video");
    expect(switcherForKind("audio")).toBe("audio");
  });

  it("ppt 归到对话", () => {
    // 用户要的是**标出来**，不是再造一个按钮。
    expect(switcherForKind("ppt")).toBe("chat");
  });

  it("视觉归到 vision", () => {
    expect(switcherForKind("vision")).toBe("vision");
  });

  it("嵌入在对话框没有位置", () => {
    expect(switcherForKind("embedding")).toBeNull();
  });
});

describe("标签表完整", () => {
  it("每个 kind 都有中文名和英文别名", () => {
    for (const kind of Object.keys(KIND_LABELS) as (keyof typeof KIND_LABELS)[]) {
      expect(KIND_LABELS[kind]).toBeTruthy();
      expect(KIND_ALIASES[kind]).toBeTruthy();
    }
  });

  it("用户点名的五个英文名都在", () => {
    const all = Object.values(KIND_ALIASES);
    for (const wanted of ["conversations", "video", "drawing", "music", "ppt"]) {
      expect(all).toContain(wanted);
    }
  });
});
