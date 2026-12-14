// 插件模型档位推导（M2）：设置 → 已配置档位。
// 判据必须与 HomeLauncher 首跑门禁、ModelsPanel「已配置」同源：card 存在 **且 modelName 非空**。
import { describe, expect, it } from "vitest";
import { configuredModelTiers } from "./pluginTiers";

describe("configuredModelTiers", () => {
  it("什么都没配时返回空数组（不猜默认值）", () => {
    expect(configuredModelTiers({})).toEqual([]);
    expect(configuredModelTiers({ chatModels: [], imageModels: [] })).toEqual([]);
  });

  it("只填了地址没填模型名不算配好", () => {
    expect(configuredModelTiers({ chatModels: [{ modelName: "" }, { modelName: "   " }] })).toEqual([]);
  });

  it("对话模型配好即 chat 档可用", () => {
    expect(configuredModelTiers({ chatModels: [{ modelName: "deepseek-v4.1-flash" }] })).toEqual(["chat"]);
  });

  it("多档按固定顺序返回（chat→image→video→embed）", () => {
    const tiers = configuredModelTiers({
      videoModels: [{ modelName: "v" }],
      embedModel: { modelName: "e" },
      imageModels: [{ modelName: "i" }],
      chatModels: [{ modelName: "c" }],
    });
    expect(tiers).toEqual(["chat", "image", "video", "embed"]);
  });

  it("任意一张卡可用即该档可用（多卡里有空卡不影响）", () => {
    expect(configuredModelTiers({
      chatModels: [{ modelName: "" }, { modelName: "ok" }],
    })).toEqual(["chat"]);
  });

  it("视频与嵌入各自独立成档", () => {
    expect(configuredModelTiers({ videoModels: [{ modelName: "v" }] })).toEqual(["video"]);
    expect(configuredModelTiers({ embedModel: { modelName: "e" } })).toEqual(["embed"]);
  });
});