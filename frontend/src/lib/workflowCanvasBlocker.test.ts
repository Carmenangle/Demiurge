// 画布写入阻塞的归因（2026-11-30 用户实锤）。
//
// 用户报：「工作流怎么样然后无法应用到画布，但是我上面的工作流模版都加载出来了」。
//
// 症状之所以让人困惑，是因为旧代码把两种完全不同的故障说成同一句话：
//   `fullWorkflow`（模板 JSON，来自后端）与 `canvasLoaded`（iframe 里的 ComfyUI 画布）
//   被 `&&` 在一起，一失败就统一回「画布还没载入完成」。
// 于是"ComfyUI 挂了"这个最常见的原因，被包装成"模板没加载好"——用户看着满屏节点
// 只会怀疑自己。
//
// 本测试锁的是**归因顺序**：ComfyUI 没连上必须优先于"画布载入中"报出来。
import { describe, expect, it } from "vitest";
import {
  canvasBlockerMessage, canvasBlockerShortLabel, diagnoseCanvasBlocker, type CanvasState,
} from "./workflowCanvasBlocker";

const base: CanvasState = {
  hasTemplate: true, nodeCount: 3, comfyReady: true, canvasLoaded: true,
};

describe("diagnoseCanvasBlocker 归因", () => {
  it("一切就绪 → null（可以写入）", () => {
    expect(diagnoseCanvasBlocker(base)).toBeNull();
  });

  it("★ ComfyUI 没连上 → comfy-offline，而不是「画布载入中」", () => {
    // 这正是用户遇到的场景：模板读到了（hasTemplate=true），但画布永远起不来
    expect(diagnoseCanvasBlocker({ ...base, comfyReady: false, canvasLoaded: false }))
      .toBe("comfy-offline");
  });

  it("★ 优先级：即使 canvasLoaded 意外为 true，ComfyUI 掉线也要先报掉线", () => {
    // 防回归：万一某次 loaded 事件迟到把 canvasLoaded 置真，也不能盖掉真正的根因
    expect(diagnoseCanvasBlocker({ ...base, comfyReady: false, canvasLoaded: true }))
      .toBe("comfy-offline");
  });

  it("ComfyUI 活着但画布还没 ready → canvas-loading（这才是真的「在载入」）", () => {
    expect(diagnoseCanvasBlocker({ ...base, canvasLoaded: false })).toBe("canvas-loading");
  });

  it("模板没读到 → template-missing（优先于一切画布问题）", () => {
    expect(diagnoseCanvasBlocker({ ...base, hasTemplate: false, comfyReady: false }))
      .toBe("template-missing");
  });

  it("模板没选节点 → no-nodes（配置问题，不是环境问题）", () => {
    expect(diagnoseCanvasBlocker({ ...base, nodeCount: 0 })).toBe("no-nodes");
  });

  it("画布已判定失败 → canvas-failed，优先于「载入中」", () => {
    expect(diagnoseCanvasBlocker({ ...base, canvasLoaded: false, canvasFailed: true }))
      .toBe("canvas-failed");
  });

  it("手机端不渲染画布 → 直接放行", () => {
    expect(diagnoseCanvasBlocker({ ...base, comfyReady: false, mobile: true })).toBeNull();
  });
});

describe("canvasBlockerMessage 文案", () => {
  it("★ comfy-offline 必须明确排除「模板没加载好」这个误判", () => {
    const msg = canvasBlockerMessage("comfy-offline", "http://127.0.0.1:8188");
    // 用户第一反应就是"我模板明明加载出来了"，所以必须正面回答这一点
    expect(msg).toContain("读到了模板");
    expect(msg).toContain("连不上 ComfyUI");
    expect(msg).toContain("不是");
    // 必须带可执行动作
    expect(msg).toContain("启动 ComfyUI");
    // 必须说明不用重来
    expect(msg).toContain("无需重新发送编排");
  });

  it("comfy-offline 带上当前地址，便于用户核对端口/地址填错", () => {
    expect(canvasBlockerMessage("comfy-offline", "http://10.0.0.5:8188"))
      .toContain("http://10.0.0.5:8188");
  });

  it("无地址时不出现空括号", () => {
    const msg = canvasBlockerMessage("comfy-offline");
    expect(msg).not.toContain("（）");
    expect(msg).not.toContain("当前地址");
  });

  it("canvas-loading 明确是「等一会儿」而非「出错了」", () => {
    const msg = canvasBlockerMessage("canvas-loading");
    expect(msg).toContain("正在载入");
    expect(msg).toContain("重新载入");
  });

  it("canvas-failed 指向重载与自定义节点，不是让用户干等", () => {
    const msg = canvasBlockerMessage("canvas-failed");
    expect(msg).toContain("重新载入");
    expect(msg).toContain("自定义节点");
  });

  it("每种原因都有非空文案（不许有静默分支）", () => {
    for (const b of ["template-missing", "no-nodes", "comfy-offline", "canvas-loading", "canvas-failed"] as const) {
      expect(canvasBlockerMessage(b).length).toBeGreaterThan(10);
      expect(canvasBlockerShortLabel(b).length).toBeGreaterThan(0);
    }
  });
});
