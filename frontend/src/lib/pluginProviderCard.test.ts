// 插件网关 → 标准对话模型卡（M2 第二段）。
// 三条写死取值（providerProfile / proxyMode / apiKey）各自对应一个真实失败，别随手改。
import { describe, expect, it } from "vitest";
import { isProviderAlreadyAdded, mergeProviderModels, pluginProviderToChatModel } from "./pluginProviderCard";

const RELAY = {
  id: "xdpool-relay",
  plugin_label: "XD Pool 网关接入",
  base_url: "http://127.0.0.1:18326/v1",
  default_model: "buddy:deepseek-v4.1-flash",
};

describe("pluginProviderToChatModel", () => {
  it("转成一张标准 api 卡：地址/模型名/来源都对", () => {
    const card = pluginProviderToChatModel(RELAY, "id-1");

    expect(card.id).toBe("id-1");
    expect(card.source).toBe("api");
    expect(card.baseUrl).toBe("http://127.0.0.1:18326/v1");
    expect(card.modelName).toBe("buddy:deepseek-v4.1-flash");
    expect(card.displayName).toBe("XD Pool 网关接入");
  });

  it("providerProfile 必须是 openai_compatible（claude 档会挂 cache_control 让 relay 400）", () => {
    expect(pluginProviderToChatModel(RELAY, "id").providerProfile).toBe("openai_compatible");
  });

  it("proxyMode 必须 off（回环网关不能被系统代理接管）", () => {
    expect(pluginProviderToChatModel(RELAY, "id").proxyMode).toBe("off");
  });

  it("apiKey 必须留空——插件拿不到密钥，也不替用户搬", () => {
    expect(pluginProviderToChatModel(RELAY, "id").apiKey).toBe("");
  });

  it("没有 default_model 时模型名留空（让用户自己填），不编一个", () => {
    const card = pluginProviderToChatModel({ ...RELAY, default_model: "" }, "id");
    expect(card.modelName).toBe("");
  });

  it("地址两端空白被裁掉", () => {
    const card = pluginProviderToChatModel({ ...RELAY, base_url: "  http://x/v1  " }, "id");
    expect(card.baseUrl).toBe("http://x/v1");
  });
});

describe("isProviderAlreadyAdded", () => {  it("同一地址（忽略尾斜杠与大小写）判为已添加", () => {
    expect(isProviderAlreadyAdded([{ baseUrl: "http://127.0.0.1:18326/v1/" }], "http://127.0.0.1:18326/v1")).toBe(true);
    expect(isProviderAlreadyAdded([{ baseUrl: "HTTP://127.0.0.1:18326/V1" }], "http://127.0.0.1:18326/v1")).toBe(true);
  });

  it("不同地址不算已添加", () => {
    expect(isProviderAlreadyAdded([{ baseUrl: "http://127.0.0.1:11434/v1" }], "http://127.0.0.1:18326/v1")).toBe(false);
  });

  it("空地址永远算未添加（不拿空串误判成重复）", () => {
    expect(isProviderAlreadyAdded([{ baseUrl: "" }], "")).toBe(false);
  });
});

describe("mergeProviderModels（探测结果灌进目录）", () => {
  const card = pluginProviderToChatModel(RELAY, "id");

  it("把探测到的模型全部收进目录", () => {
    const merged = mergeProviderModels(card, ["buddy:deepseek-v4.1-flash", "hy4flash-free", "glm-5.4"]);
    expect(merged.models?.map((m) => m.id)).toEqual([
      "buddy:deepseek-v4.1-flash", "hy4flash-free", "glm-5.4",
    ]);
  });

  it("不动当前选中——拉一次列表不该把用户正在用的模型切走", () => {
    const merged = mergeProviderModels(card, ["hy4flash-free", "glm-5.4"]);
    expect(merged.modelName).toBe("buddy:deepseek-v4.1-flash");
  });

  it("重复合并幂等（同样的列表合并两次结果一致）", () => {
    const once = mergeProviderModels(card, ["a", "b"]);
    const twice = mergeProviderModels(once, ["a", "b"]);
    expect(twice.models).toEqual(once.models);
  });

  it("空列表不改目录", () => {
    expect(mergeProviderModels(card, []).models).toEqual(card.models);
  });

  it("没有默认模型的卡合并后目录就是探测结果", () => {
    const empty = pluginProviderToChatModel({ ...RELAY, default_model: "" }, "id2");
    const merged = mergeProviderModels(empty, ["x", "y"]);
    expect(merged.models?.map((m) => m.id)).toEqual(["x", "y"]);
  });

  it("带渠道表时给模型写上渠道归属（同 id 只保留先到的渠道）", () => {
    const empty = pluginProviderToChatModel({ ...RELAY, default_model: "" }, "id3");
    const merged = mergeProviderModels(
      empty,
      ["deepseek-v4-pro", "claude-opus-4"],
      [
        { name: "Baidu Qianfan", models: ["deepseek-v4-pro"] },
        { name: "Anthropic", models: ["deepseek-v4-pro", "claude-opus-4"] },
      ],
    );

    expect(merged.models).toEqual([
      { id: "deepseek-v4-pro", channel: "Baidu Qianfan" },
      { id: "claude-opus-4", channel: "Anthropic" },
    ]);
  });

  it("先有模型、后拿到渠道表时补上归属", () => {
    const first = mergeProviderModels(pluginProviderToChatModel({ ...RELAY, default_model: "" }, "id4"), ["m1"]);
    const second = mergeProviderModels(first, ["m1"], [{ name: "渠道A", models: ["m1"] }]);
    expect(second.models).toEqual([{ id: "m1", channel: "渠道A" }]);
  });
});