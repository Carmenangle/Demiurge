// 提交路径的图必须是「写入后」的那份（2026-11-30 用户实锤）。
//
// ## 用户报的
//
// 「写入的提示词还是原工作流的提示词，而不是 AI 编排产出的内容覆盖对应的参数」
//
// ## 实锤证据
//
// ComfyUI history 里那条任务的 prompt，节点 168 的 value 仍是模板原值
// （`Preserve her distinct identity...`），不是 AI 计划里的银发少女描述。
// 说明「写进图」和「提交图」用的不是同一份数据。
//
// ## 根因
//
// runWorkflow 里：
//   setMessages(ms => ... 写入 bound.graph ...)        // React 异步
//   currentCard = messagesRef.current.find(...)         // 同步立刻读 ref ⇒ 旧对象
//   submitGraph(wf.capturedGraph, ...)                  // 提交的是写入前的图
//
// setMessages 不会同步刷新 messagesRef，紧跟其后的 ref 读取必然是旧值。
// 这个错误极其隐蔽：计划卡显示「已应用」、Toast 说「已更新 1/1 项」，
// 一切看起来都成功，唯独最终出图用的是旧参数。
//
// 本文件用源码契约锁住两件事：
//   ① 写入之后**不许**再从 messagesRef 重读该 card（必须就地构造本地对象）；
//   ② 提交入口确实用的是 currentCard.workflow.capturedGraph（防止将来改成别的字段）。
import { describe, expect, it } from "vitest";
// 用 ?raw 读源码：避免 node:fs 在当前 tsconfig 下没有类型声明（@types/node 未纳入）。
import SRC from "./useChatSession.ts?raw";
import VIEW from "../views/ChatView.tsx?raw";

/** 取 runWorkflow 的函数体（从声明到下一个顶层 const）。 */
function runWorkflowBody(): string {
  const start = SRC.indexOf("const runWorkflow = async");
  expect(start, "找不到 runWorkflow").toBeGreaterThan(0);
  const rest = SRC.slice(start);
  // 到下一个顶层声明为止（缩进 2 空格的 const/async 定义）
  const nextTop = rest.slice(1).search(/\n  (?:const|async function|function) /);
  return nextTop < 0 ? rest : rest.slice(0, nextTop + 1);
}

describe("runWorkflow：写入的图必须被提交", () => {
  it("★ 写入 bound.graph 之后不得再从 messagesRef 重读该 card", () => {
    const body = runWorkflowBody();

    // 确认写入确实存在（否则这条测试就失去意义了）
    expect(body).toContain("applyCompiledPromptToGraph");
    expect(body).toContain("capturedGraph: bound.graph");

    // 关键断言：写入后紧跟的那句重读，是 bug 的来源。
    // 正确做法是就地 `currentCard = { ...currentCard, workflow: {...bound } }`。
    const afterWrite = body.slice(body.indexOf("capturedGraph: bound.graph"));
    // 只看**代码**，不看注释：注释里会引用旧写法作说明，不能算违规
    const codeOnly = afterWrite
      .split("\n")
      .filter((line) => !line.trim().startsWith("//"))
      .join("\n");
    const staleReread = /currentCard\s*=\s*messagesRef\.current\.find/.test(codeOnly);
    expect(staleReread, "写入后又从 messagesRef 重读 card ⇒ 提交的是旧图").toBe(false);

    // 并且必须确实把新图挂到了本地对象上
    expect(codeOnly).toContain("capturedGraph: bound.graph");
  });

  it("★ 提交入口用的是 currentCard.workflow.capturedGraph", () => {
    const body = runWorkflowBody();
    expect(body).toContain("submitGraph(wf.capturedGraph");
  });

  it("/s 固定执行地址到预检、提交和历史快照；剧情不消费创作栏地址", () => {
    const body = runWorkflowBody();
    expect(body).toContain('deps.workflowExecutionUrl ?? settings.comfyuiUrl');
    expect(VIEW).toContain('canChooseExecution ? executionMachine.url : undefined');
    expect(body).toContain("comfyStatus(executionUrl)");
    expect(body).toContain("submitGraph(wf.capturedGraph, executionUrl)");
    expect(body).toMatch(/workflowRegenerationSnapshot\(\s*wf\.capturedGraph, executionUrl/);
    expect(body.indexOf("executionUrl = deps.workflowExecutionUrl")).toBeGreaterThanOrEqual(0);
    expect(body.indexOf("executionUrl = deps.workflowExecutionUrl")).toBeLessThan(body.indexOf("await applyWorkflowOps"));
    expect(body).toContain("{ submitAfterApply: false, executionUrl }");
    expect(body).toContain("if (executionUrl !== settings.comfyuiUrl)");
  });

  it("有注释说明为什么不能重读 ref（防止将来被「简化」回去）", () => {
    const body = runWorkflowBody();
    expect(body).toMatch(/setMessages[^]*?异步/);
  });
});
