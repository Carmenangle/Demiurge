// @vitest-environment jsdom
// 粘贴渠道规格取值（P0-3）：从面板数据源的原始返回值里收出"哪个渠道要粘什么"。
//
// 这条链路断过一次：插件侧的 `channel_specs()` 早就实现了，但规格从来没有进过前端，
// 于是粘贴按钮点开的是空弹窗（或压根不弹）。这里把取值规则钉住。
import { describe, expect, it } from "vitest";
import { collectPasteSpecs } from "./pluginPasteSpecs";
import type { PluginPanels } from "../types";

function entry(data: unknown): PluginPanels {
  return { plugin_id: "freepool", plugin_label: "FreePool", panels: [], data: data as Record<string, unknown> };
}

describe("粘贴渠道规格取值", () => {
  it("从 pool.paste_channels 收成 id → 规格", () => {
    const specs = collectPasteSpecs(entry({
      pool: {
        paste_channels: [
          { id: "accio", label: "Accio", kind: "cookie", login_page: "https://a", hint: "复制 Cookie" },
          { id: "baizhi", label: "百智云", kind: "apikey", login_page: "https://b", hint: "粘 key" },
        ],
      },
    }));
    expect(Object.keys(specs).sort()).toEqual(["accio", "baizhi"]);
    expect(specs.accio.kind).toBe("cookie");
    expect(specs.baizhi.kind).toBe("apikey");
    expect(specs.baizhi.login_page).toBe("https://b");
    expect(specs.accio.hint).toBe("复制 Cookie");
  });

  it("没有数据源时返回空表（不让调用方拿到半成品）", () => {
    expect(collectPasteSpecs(undefined)).toEqual({});
    expect(collectPasteSpecs(entry(undefined))).toEqual({});
  });

  it("数据源没取到（pool 为 null）返回空表", () => {
    // 插件进程没起时核心代取会失败，data.pool 就是 null —— 不能因此抛。
    expect(collectPasteSpecs(entry({ pool: null }))).toEqual({});
  });

  it("paste_channels 不是数组时返回空表", () => {
    expect(collectPasteSpecs(entry({ pool: { paste_channels: "oops" } }))).toEqual({});
  });

  it("缺 id 的条目被跳过（没 id 就没法把按钮对上）", () => {
    const specs = collectPasteSpecs(entry({
      pool: {
        paste_channels: [
          { label: "无 id", kind: "cookie" },
          { id: "ok", label: "有 id", kind: "cookie" },
        ],
      },
    }));
    expect(Object.keys(specs)).toEqual(["ok"]);
  });

  it("字段缺失降级成空串而不是 undefined", () => {
    const specs = collectPasteSpecs(entry({ pool: { paste_channels: [{ id: "x" }] } }));
    expect(specs.x).toEqual({
      id: "x", label: "x", kind: "cookie", login_page: "", hint: "",
    });
  });

  it("脏数据不至于让整个表丢失", () => {
    const specs = collectPasteSpecs(entry({
      pool: {
        paste_channels: [
          null, 42, "string",
          { id: "good", label: "好", kind: "cookie", login_page: "https://g", hint: "h" },
        ],
      },
    }));
    expect(Object.keys(specs)).toEqual(["good"]);
  });

  it("规格里不含凭据字段（这份数据是展示用的只读 JSON）", () => {
    const specs = collectPasteSpecs(entry({
      pool: {
        paste_channels: [{
          id: "a", label: "A", kind: "cookie", login_page: "https://a", hint: "h",
          // 即使插件多写了这些字段，也不该被收进来。
          cookie_header: "sid=SECRET", api_key: "sk-SECRET",
        }],
      },
    }));
    const blob = JSON.stringify(specs);
    expect(blob).not.toContain("SECRET");
    expect(specs.a).not.toHaveProperty("cookie_header");
    expect(specs.a).not.toHaveProperty("api_key");
  });
});
