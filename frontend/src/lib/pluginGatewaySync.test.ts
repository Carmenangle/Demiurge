import { describe, expect, it } from "vitest";

import {
  cardMatchesGateway,
  normalizeUrl,
  syncPluginGateways,
  type PluginGateway,
} from "./pluginGatewaySync";
import type { ChatModel } from "../stores/settings";

const gateway = (over: Partial<PluginGateway> = {}): PluginGateway => ({
  id: "freepool",
  plugin_label: "FreePool 账号池",
  base_url: "http://127.0.0.1:18326/v1",
  default_model: "",
  ...over,
});

const card = (over: Partial<ChatModel> = {}): ChatModel => ({
  id: "c1",
  source: "api",
  baseUrl: "http://127.0.0.1:18326/v1",
  apiKey: "",
  modelName: "most",
  models: [{ id: "most" }],
  ...over,
});

describe("normalizeUrl", () => {
  it("去尾斜杠与小写", () => {
    expect(normalizeUrl("HTTP://A.COM/v1/")).toBe("http://a.com/v1");
  });

  it("空值安全", () => {
    expect(normalizeUrl(undefined)).toBe("");
    expect(normalizeUrl("")).toBe("");
  });
});

describe("cardMatchesGateway", () => {
  it("同地址（含尾斜杠差异）算同一张卡", () => {
    expect(cardMatchesGateway(card({ baseUrl: "http://x/v1/" }), gateway({ base_url: "http://x/v1" }))).toBe(true);
  });

  it("不同地址不算", () => {
    expect(cardMatchesGateway(card({ baseUrl: "http://y/v1" }), gateway())).toBe(false);
  });
});

describe("syncPluginGateways — 首次同步建卡", () => {
  it("🔴 空列表 → 建一张卡（用户要的「自动出现」）", () => {
    const result = syncPluginGateways({
      chatModels: [],
      gateways: [gateway()],
      modelsByGateway: { freepool: ["m1", "m2", "m3"] },
    });
    expect(result.created).toBe(1);
    expect(result.chatModels).toHaveLength(1);

    const created = result.chatModels[0];
    expect(created.baseUrl).toBe("http://127.0.0.1:18326/v1");
    // 必须带上完整模型目录，否则用户还是只看到一个模型。
    expect((created.models || []).map((one) => one.id)).toEqual(["m1", "m2", "m3"]);
    // 名字取第一个，不然卡是"无名"的，发不出去。
    expect(created.modelName).toBe("m1");
  });

  it("声明了 default_model 就用它", () => {
    const result = syncPluginGateways({
      chatModels: [],
      gateways: [gateway({ default_model: "preferred" })],
      modelsByGateway: { freepool: ["m1", "preferred"] },
    });
    expect(result.chatModels[0].modelName).toBe("preferred");
  });

  it("显示名用插件标签", () => {
    const result = syncPluginGateways({
      chatModels: [],
      gateways: [gateway()],
      modelsByGateway: { freepool: ["m1"] },
    });
    expect(result.chatModels[0].displayName).toBe("FreePool 账号池");
  });
});

describe("syncPluginGateways — 已存在时更新目录", () => {
  it("拆分同名模型时保留此前显示的渠道和用户标签", () => {
    const old = "deepseek-v4.1-flash";
    const trae = `freepool/trae/${old}`;
    const buddy = `freepool/workbuddy/${old}`;
    const result = syncPluginGateways({
      chatModels: [card({ modelName: old, models: [{ id: old, channel: "TRAE", label: "我的 TRAE 模型" }] })],
      gateways: [gateway()],
      modelsByGateway: { freepool: [buddy, trae] },
      channelsByGateway: { freepool: [
        { id: "workbuddy", name: "WorkBuddy", models: [buddy] },
        { id: "trae", name: "TRAE", models: [trae] },
      ] },
    });
    expect(result.chatModels[0].modelName).toBe(trae);
    expect(result.chatModels[0].models).toEqual([
      { id: buddy, channel: "WorkBuddy" }, { id: trae, channel: "TRAE", label: "我的 TRAE 模型" },
    ]);
  });

  it("模型清单变了 → 更新，不新建", () => {
    const result = syncPluginGateways({
      chatModels: [card({ models: [{ id: "old" }] })],
      gateways: [gateway()],
      modelsByGateway: { freepool: ["new1", "new2"] },
    });
    expect(result.created).toBe(0);
    expect(result.updated).toBe(1);
    expect(result.chatModels).toHaveLength(1);
    expect((result.chatModels[0].models || []).map((one) => one.id)).toEqual(["new1", "new2"]);
  });

  it("停用的当前模型改选第一项，空目录清空当前模型", () => {
    const result = syncPluginGateways({
      chatModels: [card({ modelName: "old", models: [{ id: "old" }] })],
      gateways: [gateway()],
      modelsByGateway: { freepool: ["new1"] },
    });
    expect(result.chatModels[0].modelName).toBe("new1");
    const disabled = syncPluginGateways({
      chatModels: result.chatModels, gateways: [gateway()], modelsByGateway: { freepool: [] },
    });
    expect(disabled.chatModels[0]).toMatchObject({ models: [], modelName: "" });
    expect(disabled.updated).toBe(1);
  });

  it("清单没变 → 什么都不做（幂等）", () => {
    const unchanged = card({ modelName: "m1", models: [{ id: "m1" }, { id: "m2" }] });
    const result = syncPluginGateways({
      chatModels: [unchanged],
      gateways: [gateway()],
      modelsByGateway: { freepool: ["m1", "m2"] },
    });
    expect(result.created).toBe(0);
    expect(result.updated).toBe(0);
  });

  it("保留用户填的 key", () => {
    const result = syncPluginGateways({
      chatModels: [card({ apiKey: "USER-KEY" })],
      gateways: [gateway()],
      modelsByGateway: { freepool: ["m1", "m2"] },
    });
    expect(result.chatModels[0].apiKey).toBe("USER-KEY");
  });
});

describe("syncPluginGateways — 不破坏既有数据", () => {
  it("🔴 网关不在了也不删卡", () => {
    // 卡里可能有用户的 key，也可能正被会话引用。
    // 自动删除是破坏性行为 —— 禁用一个插件不该顺手删掉模型配置。
    const result = syncPluginGateways({
      chatModels: [card({ displayName: "我的号池" })],
      gateways: [],          // 插件被禁用了
      modelsByGateway: {},
    });
    expect(result.chatModels).toHaveLength(1);
    expect(result.chatModels[0].displayName).toBe("我的号池");
  });

  it("🔴 没探测到模型 → 不清空已有清单", () => {
    // 一次网络失败不该让用户的模型全消失。
    const result = syncPluginGateways({
      chatModels: [card({ models: [{ id: "keep" }] })],
      gateways: [gateway()],
      modelsByGateway: {},   // 探测失败/离线
    });
    expect((result.chatModels[0].models || []).map((one) => one.id)).toEqual(["keep"]);
    expect(result.updated).toBe(0);
  });

  it("不改入参（纯函数）", () => {
    const input = { chatModels: [card()], gateways: [gateway()], modelsByGateway: { freepool: ["x"] } };
    const snapshot = JSON.stringify(input);
    syncPluginGateways(input);
    expect(JSON.stringify(input)).toBe(snapshot);
  });

  it("多个网关各自建卡", () => {
    const result = syncPluginGateways({
      chatModels: [],
      gateways: [gateway(), gateway({ id: "other", base_url: "http://127.0.0.1:9999/v1", plugin_label: "别家" })],
      modelsByGateway: { freepool: ["a"], other: ["b"] },
    });
    expect(result.created).toBe(2);
    expect(result.chatModels).toHaveLength(2);
  });

  it("没有 base_url 的网关跳过", () => {
    const result = syncPluginGateways({
      chatModels: [],
      gateways: [gateway({ base_url: "  " })],
      modelsByGateway: { freepool: ["a"] },
    });
    expect(result.created).toBe(0);
  });
});
