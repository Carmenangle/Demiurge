import { describe, expect, it } from "vitest";

import {
  CORE_THEMES,
  LIQUID_GLASS_PLUGIN_ID,
  PLUGIN_THEMES,
  availableThemes,
  isPluginTheme,
  resolveTheme,
  themeAllowed,
} from "./themePlugins";

describe("主题由插件提供", () => {
  it("用户要求：插件没开时只有五个", () => {
    // 「原本设置主题只有五个，没有深空液态玻璃」。
    expect(availableThemes(false)).toHaveLength(5);
    expect(availableThemes(false)).not.toContain("liquid-glass");
  });

  it("插件开了才有深空液态玻璃", () => {
    expect(availableThemes(true)).toHaveLength(6);
    expect(availableThemes(true)).toContain("liquid-glass");
  });

  it("原生五主题两种状态都在", () => {
    for (const theme of CORE_THEMES) {
      expect(availableThemes(true)).toContain(theme);
      expect(availableThemes(false)).toContain(theme);
    }
  });

  it("插件主题集合唯一", () => {
    expect(PLUGIN_THEMES).toEqual(["liquid-glass"]);
    expect(LIQUID_GLASS_PLUGIN_ID).toBe("liquid-glass");
  });
});

describe("isPluginTheme", () => {
  it("认出液态玻璃", () => {
    expect(isPluginTheme("liquid-glass")).toBe(true);
  });

  it("原生主题不是插件主题", () => {
    for (const theme of CORE_THEMES) expect(isPluginTheme(theme)).toBe(false);
  });

  it("system 不是插件主题", () => {
    expect(isPluginTheme("system")).toBe(false);
  });
});

describe("themeAllowed", () => {
  it("插件开 → 液态玻璃可用", () => {
    expect(themeAllowed("liquid-glass", true)).toBe(true);
  });

  it("插件关 → 液态玻璃不可用", () => {
    expect(themeAllowed("liquid-glass", false)).toBe(false);
  });

  it("原生主题与插件无关", () => {
    expect(themeAllowed("night", false)).toBe(true);
    expect(themeAllowed("system", false)).toBe(true);
  });
});

describe("resolveTheme — 收敛选中的主题", () => {
  it("🔴 插件关了但选着液态玻璃 → 必须回退", () => {
    // 只过滤选项列表不够：值还停在 liquid-glass 会变成空白界面。
    const resolved = resolveTheme("liquid-glass", false);
    expect(resolved).not.toBe("liquid-glass");
    expect(CORE_THEMES).toContain(resolved);
  });

  it("优先回退到上次用的原生主题", () => {
    expect(resolveTheme("liquid-glass", false, "night", "eye-care")).toBe("eye-care");
  });

  it("没有上次记录就用 fallback", () => {
    expect(resolveTheme("liquid-glass", false, "night")).toBe("night");
  });

  it("插件开着就保持液态玻璃", () => {
    expect(resolveTheme("liquid-glass", true)).toBe("liquid-glass");
  });

  it("原生主题原样返回", () => {
    expect(resolveTheme("green", false)).toBe("green");
    expect(resolveTheme("system", false)).toBe("system");
  });

  it("上次记的也是插件主题 → 忽略它", () => {
    // 万一 lastCoreTheme 被错误写成 liquid-glass，也不能返回它。
    const resolved = resolveTheme("liquid-glass", false, "bright", "liquid-glass");
    expect(resolved).toBe("bright");
  });
});
