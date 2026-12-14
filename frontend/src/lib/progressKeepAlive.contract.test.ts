// released（5 分钟放掉忙碌）**不得**停掉进度条与 WS（2026-11-30 用户实锤）。
//
// ## 用户报的
//
// 「既然生成了 10 分钟，那为什么对话框下面正常来说有显示节点进度我怎么没看到，
//   二采生图就把后续的进度都抛弃了」
//
// ## 根因
//
// `workflowObserver.released` 在 `releaseTries = 150`（2s 间隔 ⇒ 第 300 秒）触发，
// 本意是「跑太久了，先把忙碌状态放掉，让用户能继续发消息」。这本身是对的。
// 但旧实现顺手 `stopProgress()`：
//
//     released: (pending) => {
//       ...
//       if (left.idle) { stopProgress(); dispatch({ t: "workflowDone", ... }); }
//
// 而 `stopProgress()` = `wsUnsubRef.current?.()` ⇒ **关掉进度 WS**。
// 用户的实际任务跑了 595s / 882s，于是第 5 分钟之后所有 progress/executing
// 事件全部收不到——二采（双采样器第二段）及之后十几个节点"消失"，
// 看起来就是进度被抛弃了。
//
// ## 不变式
//
// 「不再阻塞输入」与「不再显示进度」是两件事。released 只能做前者。
// 进度条与 WS 必须挂到真正的终态（completed / failed / timedOut / stalled）才收。
import { describe, expect, it } from "vitest";
// 用 ?raw 读源码：避免 node:fs 在当前 tsconfig 下没有类型声明（@types/node 未纳入）。
import SRC from "./useChatSession.ts?raw";

/** 取出 workflowObserver 里某个回调的函数体（从 `name: (` 到**同缩进**的收尾 `},`）。 */
function observerBody(name: string): string {
  const marker = `    ${name}: (`;
  const start = SRC.indexOf(marker);
  expect(start, `找不到 observer 回调 ${name}`).toBeGreaterThan(-1);
  const rest = SRC.slice(start);
  // 只认「4 空格缩进的 }」作为本回调结束——内部 `},` 是更深的缩进，不能当边界，
  // 否则会把后面的 timedOut / stalled 一起吞进来（断言就成了假阳性）。
  const end = rest.search(/\r?\n    \},?\r?\n/);
  return end < 0 ? rest : rest.slice(0, end);
}

describe("进度反馈：released 不许掐掉进度条", () => {
  it("★ released 回调里不得出现 stopProgress", () => {
    const body = observerBody("released");
    // 去掉注释行再判：注释里会引用旧写法作说明，不算违规
    const code = body
      .split("\n")
      .filter((line) => !line.trim().startsWith("//"))
      .join("\n");
    expect(code).not.toContain("stopProgress()");
  });

  it("★ released 仍要释放忙碌（放队 + 记慢任务 + 提示），别把该做的也删了", () => {
    const body = observerBody("released");
    expect(body).toContain("leaveForeground(");
    expect(body).toContain("setSlowWatchPromptId(");
  });

  it("★ 对照：completed 才是收进度条的地方", () => {
    const body = observerBody("completed");
    expect(body).toContain("stopProgress()");
  });

  it("stopProgress 确实会关掉 WS（证明上面那条断言有意义）", () => {
    const start = SRC.indexOf("const stopProgress = () => {");
    expect(start).toBeGreaterThan(-1);
    const body = SRC.slice(start, start + 260);
    expect(body).toContain("wsUnsubRef.current?.()");
  });
});
