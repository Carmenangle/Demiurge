import { describe, expect, it } from "vitest";

import { channelLookup, syncPluginGateways } from "./pluginGatewaySync";

describe("channelLookup — 模型 → 渠道名", () => {
  it("命中返回渠道名", () => {
    const lookup = channelLookup([
      { id: "trae", name: "TRAE", models: ["glm-5.3", "deepseek"] },
    ]);
    expect(lookup("glm-5.3")).toBe("TRAE");
  });

  it("没有的返回空串", () => {
    expect(channelLookup([])("x")).toBe("");
    expect(channelLookup(undefined)("x")).toBe("");
  });

  it("🔴 同模型多渠道时保留先到的", () => {
    // 号池里 TRAE 和 WorkBuddy 都有 deepseek-v4.1-flash。
    const lookup = channelLookup([
      { id: "trae", name: "TRAE", models: ["deepseek"] },
      { id: "workbuddy", name: "WorkBuddy 国际版", models: ["deepseek"] },
    ]);
    expect(lookup("deepseek")).toBe("TRAE");
  });

  it("name 缺失时退回 id", () => {
    expect(channelLookup([{ id: "trae", name: "", models: ["m"] }])("m")).toBe("trae");
  });
});

describe("syncPluginGateways — 把渠道写进模型目录", () => {
  const gateway = { id: "freepool", plugin_label: "FreePool 账号池",
                    base_url: "http://127.0.0.1:18326/v1" };
  const channels = [{
    id: "trae", name: "TRAE", models: ["glm-5.3", "deepseek"],
  }, {
    id: "workbuddy", name: "WorkBuddy 国际版", models: ["hy4flash", "deepseek"],
  }];

  it("🔴 新建的卡里每个模型带渠道（用户要的分组依据）", () => {
    const result = syncPluginGateways({
      chatModels: [],
      gateways: [gateway],
      modelsByGateway: { freepool: ["glm-5.3", "deepseek", "hy4flash"] },
      channelsByGateway: { freepool: channels },
    });
    const models = result.chatModels[0].models || [];
    const byId = new Map(models.map((one) => [one.id, (one as { channel?: string }).channel]));
    expect(byId.get("glm-5.3")).toBe("TRAE");
    expect(byId.get("hy4flash")).toBe("WorkBuddy 国际版");
    // 同模型跨渠道：保留先到的（TRAE）。
    expect(byId.get("deepseek")).toBe("TRAE");
  });

  it("没有渠道清单时不带 channel（退回按地址分组）", () => {
    const result = syncPluginGateways({
      chatModels: [],
      gateways: [gateway],
      modelsByGateway: { freepool: ["m1"] },
    });
    expect((result.chatModels[0].models || [])[0]).toEqual({ id: "m1" });
  });

  it("渠道首次到位时要重写目录（否则界面不会变）", () => {
    const first = syncPluginGateways({
      chatModels: [],
      gateways: [gateway],
      modelsByGateway: { freepool: ["m1"] },
    });
    const second = syncPluginGateways({
      chatModels: first.chatModels,
      gateways: [gateway],
      modelsByGateway: { freepool: ["m1"] },
      channelsByGateway: { freepool: [{ id: "trae", name: "TRAE", models: ["m1"] }] },
    });
    // ⚠️ 这条原本断言 `updated === 0`（"模型集合没变就不重写"）—— **那是错的**。
    // 模型 id 没变但**渠道是新增信息**，不重写的话 `channel` 永远写不进去，
    // 用户看到的就是「并未看到变化」（2026-12-01 实锤）。
    expect(second.updated).toBe(1);
    expect((second.chatModels[0].models || [])[0]).toMatchObject({ channel: "TRAE" });
  });

  it("渠道与模型都没变 → 不重写（避免每次启动都改设置）", () => {
    const first = syncPluginGateways({
      chatModels: [],
      gateways: [gateway],
      modelsByGateway: { freepool: ["m1"] },
      channelsByGateway: { freepool: [{ id: "trae", name: "TRAE", models: ["m1"] }] },
    });
    const second = syncPluginGateways({
      chatModels: first.chatModels,
      gateways: [gateway],
      modelsByGateway: { freepool: ["m1"] },
      channelsByGateway: { freepool: [{ id: "trae", name: "TRAE", models: ["m1"] }] },
    });
    expect(second.updated).toBe(0);
  });
});
