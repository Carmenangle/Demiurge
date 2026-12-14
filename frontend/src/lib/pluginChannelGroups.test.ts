// 渠道卡目录按渠道分段（M3 第二段）：同模型不同渠道时分组必须清楚。
import { describe, expect, it } from "vitest";
import { groupCatalogEntries } from "./pluginChannelGroups";
import type { ChatModelEntry } from "../stores/settings";

const e = (id: string, channel?: string): ChatModelEntry => (channel ? { id, channel } : { id });

describe("groupCatalogEntries", () => {
  it("无渠道的条目单独成段并置顶", () => {
    const segments = groupCatalogEntries([e("plain"), e("a", "渠道A")]);
    expect(segments.map((s) => s.key)).toEqual(["", "渠道A"]);
    expect(segments[0].entries.map((x) => x.id)).toEqual(["plain"]);
  });

  it("同渠道的模型归到一段", () => {
    const segments = groupCatalogEntries([
      e("deepseek-v4-pro", "Baidu Qianfan"),
      e("glm-5.2", "Baidu Qianfan"),
      e("claude-opus-4", "Anthropic"),
    ]);
    const byKey = Object.fromEntries(segments.map((s) => [s.key, s.entries.map((x) => x.id)]));
    expect(byKey["Baidu Qianfan"]).toEqual(["deepseek-v4-pro", "glm-5.2"]);
    expect(byKey["Anthropic"]).toEqual(["claude-opus-4"]);
  });

  it("同模型不同渠道各归各段（这正是要解决的糊在一起）", () => {
    const segments = groupCatalogEntries([
      e("deepseek-v4-pro", "Baidu Qianfan"),
      e("deepseek-v4-pro", "其他渠道"),
    ]);
    expect(segments).toHaveLength(2);
    expect(segments.flatMap((s) => s.entries.map((x) => x.id))).toEqual(["deepseek-v4-pro", "deepseek-v4-pro"]);
  });

  it("同段内重复条目去重", () => {
    const segments = groupCatalogEntries([e("a", "X"), e("a", "X")]);
    expect(segments[0].entries).toHaveLength(1);
  });

  it("空目录返回空数组", () => {
    expect(groupCatalogEntries([])).toEqual([]);
  });

  it("保持加入顺序，不重排", () => {
    const segments = groupCatalogEntries([e("z", "A"), e("y", "B"), e("x", "A")]);
    expect(segments.map((s) => s.key)).toEqual(["A", "B"]);
    expect(segments[0].entries.map((x) => x.id)).toEqual(["z", "x"]);
  });
});