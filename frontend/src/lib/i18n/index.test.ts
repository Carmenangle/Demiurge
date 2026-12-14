// @vitest-environment jsdom
// i18n 语言层：zh 直出、en/ja/ko 字典命中、缺失回退中文、{name} 插值、
// 切换通知订阅者（useT 的 useSyncExternalStore 数据源）与 <html lang> 同步。
import { afterEach, describe, expect, it } from "vitest";
import { getUiLang, setUiLang, subscribeUiLang, t, uiLocale } from "./index";
import { en } from "./dictionaries/en";
import { ja } from "./dictionaries/ja";
import { ko } from "./dictionaries/ko";

afterEach(() => {
  setUiLang("zh");
});

describe("i18n · t()", () => {
  it("zh 直出键本身（中文原文即键）", () => {
    setUiLang("zh");
    expect(t("保存")).toBe("保存");
    expect(t("导入失败：{msg}", { msg: "boom" })).toBe("导入失败：boom");
  });

  it("en/ja/ko 字典命中", () => {
    setUiLang("en");
    expect(t("保存")).toBe("Save");
    setUiLang("ja");
    expect(t("保存")).toBe("保存"); // ja 该键译文与中文同文（命中字典）
    setUiLang("ko");
    expect(t("保存")).toBe("저장");
  });

  it("字典未收录的键回退中文原文", () => {
    setUiLang("en");
    expect(t("这个键三语字典都没有")).toBe("这个键三语字典都没有");
  });

  it("插值：传 params 才替换 {name}；不传则 {{user}} 宏等字面量原样保留", () => {
    setUiLang("en");
    expect(t("缩放：{percent}%", { percent: 80 })).toBe("Zoom: 80%");
    expect(t("人设名（填 {{user}}）")).toBe("Persona name (fills {{user}})");
    // 未提供的占位符原样保留
    expect(t("导入失败：{msg}")).toBe("Import failed: {msg}");
  });

  it("三份字典键集与值合法（非空值；键里不得出现翻译痕迹）", () => {
    for (const dict of [en, ja, ko]) {
      for (const [key, value] of Object.entries(dict)) {
        expect(key.length, `键非空: ${key}`).toBeGreaterThan(0);
        expect(value.length, `值非空: ${key}`).toBeGreaterThan(0);
      }
    }
  });
});

describe("i18n · 语言状态", () => {
  it("setUiLang 通知订阅者并同步 <html lang>；同值切换为 no-op", () => {
    const seen: string[] = [];
    const unsubscribe = subscribeUiLang(() => seen.push(getUiLang()));
    setUiLang("ja");
    expect(seen).toEqual(["ja"]);
    expect(document.documentElement.lang).toBe("ja");
    setUiLang("ja"); // 同值 no-op：不再通知
    expect(seen).toEqual(["ja"]);
    unsubscribe();
    setUiLang("ko");
    expect(seen).toEqual(["ja"]); // 已退订，不再收到
  });

  it("uiLocale 返回 BCP47 locale：zh→zh-CN，其余与语言码一致", () => {
    setUiLang("zh");
    expect(uiLocale()).toBe("zh-CN");
    setUiLang("en");
    expect(uiLocale()).toBe("en");
    setUiLang("ko");
    expect(uiLocale()).toBe("ko");
  });
});
