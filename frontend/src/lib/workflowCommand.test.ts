import { describe, expect, it } from "vitest";

import { isWorkflowRunRequest } from "./workflowCommand";

describe("isWorkflowRunRequest", () => {
  it.each([
    "帮我提交到工作流并运行工作流",
    "请运行工作流",
    "提交工作流",
    "现在启动这个工作流",
    "运转工作流",
    "submit workflow",
    "run the workflow",
  ])("识别明确执行命令：%s", (text) => {
    expect(isWorkflowRunRequest(text)).toBe(true);
  });

  it.each([
    "如何运行工作流",
    "为什么提交到工作流后没有运行",
    "能不能运行工作流",
    "不要运行工作流",
    "取消工作流",
    "帮我写一个夜景",
    "把工作流的提示词改成夜景",
    "生成一张夜景图片",
  ])("不接管问答、否定或编排请求：%s", (text) => {
    expect(isWorkflowRunRequest(text)).toBe(false);
  });
});
