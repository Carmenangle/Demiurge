import { describe, expect, it, vi } from "vitest";
import type { Template } from "../api/workflows";
import {
  filterWorkflowTemplates,
  loadRecentTemplateIds,
  nextRecentTemplateIds,
  templateRefreshState,
} from "./workflowTemplatePicker";

const template = (id: string, name: string, description: string): Template => ({
  id,
  name,
  description,
  source_path: "",
  exposed: [],
  node_order: [],
  input_node_ids: [],
  output_node_ids: [],
  created_at: 0,
  updated_at: 0,
});

const templates = [
  template("a", "角色立绘", "人物"),
  template("b", "场景", "古典学院"),
  template("c", "头像", "角色特写"),
];

describe("workflow template picker", () => {
  it("按最近顺序分组并过滤搜索结果", () => {
    const result = filterWorkflowTemplates(templates, "角色", ["c", "a"]);
    expect(result.recent.map((item) => item.id)).toEqual(["c", "a"]);
    expect(result.normal).toEqual([]);
    expect(result.count).toBe(2);
  });

  it("最近模板去重并限制五条", () => {
    expect(nextRecentTemplateIds(["a", "b", "c", "d", "e"], "c"))
      .toEqual(["c", "a", "b", "d", "e"]);
  });

  it("损坏的持久化内容回退为空", () => {
    expect(loadRecentTemplateIds({ getItem: () => "{", setItem: () => {} })).toEqual([]);
  });

  it("刷新态：只在成功时收敛并返回新列表，失败保持旧列表可重试", async () => {
    const fetcher = vi.fn()
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValueOnce({ items: [template("d", "新模板", "刷新后新增")] });
    let list = [...templates];
    // 第一次失败：列表不变、刷新态解除、未收敛
    const s1 = await templateRefreshState(fetcher, list, (v) => { list = v; });
    expect(s1.ok).toBe(false);
    expect(list.map((t) => t.id)).toEqual(["a", "b", "c"]);
    // 第二次成功：换成新列表
    const s2 = await templateRefreshState(fetcher, list, (v) => { list = v; });
    expect(s2.ok).toBe(true);
    expect(list.map((t) => t.id)).toEqual(["d"]);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});
