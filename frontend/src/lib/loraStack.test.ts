import { describe, expect, it } from "vitest";

import {
  enabledLoras, formatLoraTags, formatLoraWeight, illustrationStyleLoras,
  parseLoraTags, presetStyleLoraStack,
} from "./loraStack";

const USER_SAMPLE = [
  "<lora:Krea2/wlop_c1-st4000:0.40>",
  "<lora:Krea2/light_c1-st7000:0.40>",
  "<lora:Krea2/Krea2Rella_c1-st8000:0.40>",
  "<lora:Krea2/KREA_MIDJ_1:0.50>",
  "<lora:Krea2/z3zz4-k2-5_c1-st6000:0.28>",
  "<lora:Krea2/si_(wooupp)_000001000:0.85>",
  "<lora:Krea2/krea2_example_char:1.00>",
].join(" ");

describe("风格 LoRA 标签串", () => {
  it("权重固定两位小数，空名/停用行不进标签", () => {
    expect(formatLoraWeight(0.4)).toBe("0.40");
    expect(formatLoraWeight(1)).toBe("1.00");
    expect(formatLoraTags([
      { name: "a.safetensors", weight: 0.4 },
      { name: "b.safetensors", weight: 1 },
      { name: "off.safetensors", weight: 0.5, enabled: false },
      { name: "  ", weight: 0.5 },
    ])).toBe("<lora:a.safetensors:0.40> <lora:b.safetensors:1.00>");
  });

  it("解析用户粘贴的整组标签，保序且权重逐字还原", () => {
    expect(parseLoraTags(USER_SAMPLE)).toEqual([
      { name: "Krea2/wlop_c1-st4000", weight: 0.4 },
      { name: "Krea2/light_c1-st7000", weight: 0.4 },
      { name: "Krea2/Krea2Rella_c1-st8000", weight: 0.4 },
      { name: "Krea2/KREA_MIDJ_1", weight: 0.5 },
      { name: "Krea2/z3zz4-k2-5_c1-st6000", weight: 0.28 },
      { name: "Krea2/si_(wooupp)_000001000", weight: 0.85 },
      { name: "Krea2/krea2_example_char", weight: 1 },
    ]);
  });

  it("缺权重回退目录建议权重，非法权重按 0.8，权重收敛到 0~2", () => {
    expect(parseLoraTags("<lora:a>", () => 1.15)).toEqual([{ name: "a", weight: 1.15 }]);
    expect(parseLoraTags("<lora:a:oops>")).toEqual([{ name: "a", weight: 0.8 }]);
    expect(parseLoraTags("<lora:a:9>")).toEqual([{ name: "a", weight: 2 }]);
  });

  it("格式化与解析往返一致；同名只留第一枚", () => {
    const stack = parseLoraTags(USER_SAMPLE);
    expect(parseLoraTags(formatLoraTags(stack))).toEqual(stack);
    expect(parseLoraTags("<lora:a:0.3> <lora:a:0.9>")).toEqual([{ name: "a", weight: 0.3 }]);
  });
});

describe("预设里的风格栈", () => {
  it("旧预设单枚字段回退成一行栈", () => {
    expect(presetStyleLoraStack({ styleLora: "style.safetensors", styleLoraWeight: 0.7 }))
      .toEqual([{ name: "style.safetensors", weight: 0.7 }]);
    expect(illustrationStyleLoras({ loraName: "legacy.safetensors", loraWeight: 1 }))
      .toEqual([{ name: "legacy.safetensors", weight: 1 }]);
  });

  it("新预设优先用栈；显式空数组不回落旧字段（用户主动清空）", () => {
    expect(presetStyleLoraStack({
      styleLoras: [{ name: "a", weight: 0.4 }, { name: "b", weight: 0.5 }],
      styleLora: "legacy.safetensors",
    })).toEqual([{ name: "a", weight: 0.4 }, { name: "b", weight: 0.5 }]);
    expect(presetStyleLoraStack({
      styleLoras: [], styleLora: "legacy.safetensors",
    })).toEqual([]);
  });

  it("停用行保留在面板栈里，但不参与出图", () => {
    const stack = [
      { name: "a", weight: 0.4 },
      { name: "off", weight: 0.5, enabled: false },
    ];
    expect(presetStyleLoraStack({ styleLoras: stack })).toEqual(stack);
    expect(illustrationStyleLoras({ styleLoras: stack })).toEqual([{ name: "a", weight: 0.4 }]);
    expect(enabledLoras(stack)).toEqual([{ name: "a", weight: 0.4 }]);
  });
});
