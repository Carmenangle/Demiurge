import { describe, expect, it } from "vitest";

import { syncPluginGateways } from "./pluginGatewaySync";

const gateway = {
  id: "freepool", plugin_label: "FreePool 账号池",
  base_url: "http://127.0.0.1:18326/v1",
};

/**
 * 🔴 复现用户报障：渠道分组数据拿回来了，但界面没变化。
 *
 * 根因：变更检测只比**模型 id 列表**。
 *
 * 场景：卡里已经有 `[{id: "dfmodel"}]`（上一轮同步建的，没有 channel），
 * 这一轮拿到了渠道清单，`buildCatalog()` 会产出
 * `[{id: "dfmodel", channel: "Qoder 国际版"}]`。
 *
 * 但 `before = "dfmodel"`、`after = "dfmodel"` —— **相等**，
 * 于是不重写，`channel` 永远写不进去。
 *
 * 用户看到的就是「并未看到变化」。
 */
describe("渠道信息首次到位时必须写进已有卡", () => {
  it("🔴 模型 id 不变但多了渠道 → 必须更新", () => {
    const result = syncPluginGateways({
      chatModels: [{
        id: "card1",
        source: "api",
        baseUrl: "http://127.0.0.1:18326/v1",
        apiKey: "",
        modelName: "dfmodel",
        // 上一轮同步的结果：**没有 channel**。
        models: [{ id: "dfmodel" }],
      }],
      gateways: [gateway],
      modelsByGateway: { freepool: ["dfmodel"] },
      channelsByGateway: {
        freepool: [{ id: "qoder", name: "Qoder 国际版", models: ["dfmodel"] }],
      },
    });

    expect(result.updated).toBe(1);
    const models = result.chatModels[0].models || [];
    expect((models[0] as { channel?: string }).channel).toBe("Qoder 国际版");
  });

  it("渠道变了 → 也要更新", () => {
    const result = syncPluginGateways({
      chatModels: [{
        id: "card1", source: "api",
        baseUrl: "http://127.0.0.1:18326/v1", apiKey: "",
        modelName: "m1",
        models: [{ id: "m1", channel: "旧渠道" }] as { id: string; channel?: string }[],
      }],
      gateways: [gateway],
      modelsByGateway: { freepool: ["m1"] },
      channelsByGateway: {
        freepool: [{ id: "new", name: "新渠道", models: ["m1"] }],
      },
    });
    expect(result.updated).toBe(1);
    expect((result.chatModels[0].models || [])[0]).toMatchObject({ channel: "新渠道" });
  });

  it("完全没变 → 不更新（避免每次启动都改设置）", () => {
    const result = syncPluginGateways({
      chatModels: [{
        id: "card1", source: "api",
        baseUrl: "http://127.0.0.1:18326/v1", apiKey: "",
        modelName: "m1",
        models: [{ id: "m1", channel: "TRAE" }] as { id: string; channel?: string }[],
      }],
      gateways: [gateway],
      modelsByGateway: { freepool: ["m1"] },
      channelsByGateway: {
        freepool: [{ id: "trae", name: "TRAE", models: ["m1"] }],
      },
    });
    expect(result.updated).toBe(0);
  });
});
