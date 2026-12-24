/**
 * 「模型显示名」全链路回归（2026-12-04 用户第三次报障）。
 *
 * ## 用户原话
 *
 * > 这种不完全的名称缩写情况不知道出现多少次了，怎么总是修复不好呢
 *
 * 截图里选择器显示 `dfmodel`（内部代号），而不是用户勾选时看到的
 * `DeepSeek-Flash`。
 *
 * ## 真正的原因链（三个断点，缺一个就白修）
 *
 * 1. **服务层算出来了，schema 丢了**
 *    `discover_models()` 返回 `labels`，但路由 `response_model=DiscoverModelsResponse`
 *    没声明该字段 ⇒ pydantic **静默丢弃** ⇒ 前端根本收不到。
 *    这一条正是"改了三轮都没生效"的根源：单元测试直接调服务层、绕过了 schema，
 *    所以测试一直是绿的。
 *
 * 2. **新条目带上了，老条目没带**
 *    用户之前加的 `dfmodel` 条目里 `label` 是空的；`id` 从没变过，
 *    所以光修后端只让"新加的"变好，老的继续显示代号。
 *
 * 3. **渲染层是对的**
 *    `entry.label || entry.id` —— 这里没问题，所以早期排查一直没怀疑它。
 *
 * ## 这批测试钉住
 *
 * - 后端：`labels`/`channels` 必须能穿过 response_model（在 backend/tests 里）；
 * - 前端：`id` 永远是调用键，`label` 只影响显示；
 * - 前端：回填只补**缺**的，不覆盖用户自己设的名字、不改 `id`。
 */
import { describe, expect, it } from "vitest";

import { expandChatModelCards } from "./modelGrouping";
import { normalizeChatModelCatalog, type ChatModel } from "../stores/settings";
import { fillPluginModelLabels } from "./pluginProviderCard";

function card(overrides: Partial<ChatModel> = {}): ChatModel {
  return {
    id: "card-1",
    apiKey: "k",
    baseUrl: "http://127.0.0.1:18326/v1",
    modelName: "dfmodel",
    models: [{ id: "dfmodel", label: "DeepSeek-Flash", channel: "qoder" }],
    ...overrides,
  };
}

describe("模型显示名 · 代号不能露到界面上", () => {
  it("聊天选择器直接使用渠道目录原名，不依赖用户进设置手动探测", () => {
    const old = card({ models: [{ id: "dfmodel", label: "dfmodel" }] });
    const visible = fillPluginModelLabels(old, [
      { name: "Qoder 国际版", models: ["dfmodel"], model_labels: ["DeepSeek-Flash"] },
    ]);
    expect(expandChatModelCards([visible])[0]).toMatchObject({
      name: "DeepSeek-Flash", modelName: "dfmodel", channel: "Qoder 国际版",
    });
    expect(old.models?.[0].label).toBe("dfmodel");
    const custom = card({ models: [{ id: "dfmodel", label: "我自己的名字" }] });
    expect(fillPluginModelLabels(custom, [
      { name: "Qoder 国际版", models: ["dfmodel"], model_labels: ["DeepSeek-Flash"] },
    ]).models?.[0].label).toBe("我自己的名字");
  });
  it("有条目显示名时，选择器显示真名而不是代号", () => {
    const [expanded] = expandChatModelCards([card()]);
    expect(expanded.name).toBe("DeepSeek-Flash");
  });

  it("调用键永远是原始 id，不会被显示名替换", () => {
    const [expanded] = expandChatModelCards([card()]);
    // 🔴 换成显示名会让上游 404。
    expect(expanded.modelName).toBe("dfmodel");
  });

  it("没有显示名时退回 id（不能显示空白）", () => {
    const [expanded] = expandChatModelCards([
      card({ models: [{ id: "dfmodel", channel: "qoder" }] }),
    ]);
    expect(expanded.name).toBe("dfmodel");
  });
});

describe("normalizeChatModelCatalog · 旧数据自愈", () => {
  it("保留已有 label", () => {
    const out = normalizeChatModelCatalog(card());
    expect(out.models?.[0]).toEqual({
      id: "dfmodel",
      label: "DeepSeek-Flash",
      channel: "qoder",
    });
  });

  it("字符串形式的旧条目变成 {id}，且不会凭空造 label", () => {
    // 旧版本目录项可能是纯字符串。
    const out = normalizeChatModelCatalog(
      card({ models: ["dfmodel"] as unknown as ChatModel["models"] }),
    );
    expect(out.models?.[0]).toEqual({ id: "dfmodel" });
    expect(out.models?.[0].label).toBeUndefined();
  });

  it("重复 id 去重后仍保留第一次的 label", () => {
    const out = normalizeChatModelCatalog(
      card({
        models: [
          { id: "dfmodel", label: "DeepSeek-Flash" },
          { id: "dfmodel", label: "覆盖" },
        ],
      }),
    );
    expect(out.models).toHaveLength(1);
    expect(out.models?.[0].label).toBe("DeepSeek-Flash");
  });
});
