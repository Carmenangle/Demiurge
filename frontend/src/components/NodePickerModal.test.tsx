// @vitest-environment jsdom
// 第 139 刀回归（批量选节点）：长按消息必须按**当前分组**记账。
// 缺陷实况：消息监听 effect 只在挂载/重载画布时注册，闭包里的 activeKey 停在首组
// ⇒ 切到「主输出」再长按，节点被记进「替换输入节点」，主输出永远选不上。
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NodePickerModal } from "./NodePickerModal";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const COMFY = "http://127.0.0.1:8188";

let host: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  host.remove();
});

async function mountPicker() {
  await act(async () => {
    root.render(
      <NodePickerModal
        title="批量选择节点"
        comfyUrl={COMFY}
        sourcePath="D:\\workflows\\demo.json"
        groups={[
          { key: "input", label: "替换输入节点", multi: true },
          { key: "output", label: "替换输出节点", multi: true },
          { key: "primary", label: "主输出节点", multi: false },
        ]}
        onDone={() => {}}
        onCancel={() => {}}
      />,
    );
  });
}

function frameWindow(): Window {
  const win = host.querySelector("iframe")?.contentWindow;
  if (!win) throw new Error("iframe 未渲染");
  return win;
}

function button(label: string): HTMLButtonElement {
  const found = [...host.querySelectorAll("button")].find((b) => b.textContent === label);
  if (!found) throw new Error(`找不到按钮：${label}`);
  return found;
}

/** 模拟 laf_lock 扩展在长按后向父页发 node_selected。 */
async function longPress(id: string, title: string) {
  const ev = new MessageEvent("message", {
    data: { source: "laf_lock", type: "node_selected", payload: { id, title } },
    origin: COMFY,
    source: frameWindow(),
  });
  await act(async () => { window.dispatchEvent(ev); });
}

describe("NodePickerModal 批量选节点分组路由", () => {
  it("切到「主输出」后长按：记进主输出，不再落进替换输入节点", async () => {
    await mountPicker();
    await act(async () => { button("主输出节点").click(); });
    await longPress("23", "保存图像");

    expect(button("主输出节点（1）")).toBeTruthy();
    expect(host.textContent).toContain("主输出节点：");
    expect(host.textContent).toContain("保存图像 ✕");
    expect(host.textContent).not.toContain("替换输入节点：");
  });

  it("分组间来回切换各自记账：输入组与主输出互不串组", async () => {
    await mountPicker();
    await longPress("5", "CLIP文本编码");
    await act(async () => { button("主输出节点").click(); });
    await longPress("23", "保存图像");
    expect(button("替换输入节点（1）")).toBeTruthy();
    expect(button("主输出节点（1）")).toBeTruthy();

    await act(async () => { button("替换输入节点（1）").click(); });
    await longPress("7", "空Latent图像");
    expect(button("替换输入节点（2）")).toBeTruthy();
    expect(button("主输出节点（1）")).toBeTruthy();
    expect(host.textContent).toContain("CLIP文本编码 ✕");
    expect(host.textContent).toContain("空Latent图像 ✕");
    expect(host.textContent).toContain("保存图像 ✕");
  });

  it("主输出换人：旧节点从画布撤高亮（扩展 selectedIds 是全局集合）", async () => {
    await mountPicker();
    await act(async () => { button("主输出节点").click(); });
    await longPress("23", "保存图像");

    const post = vi.spyOn(frameWindow(), "postMessage");
    await longPress("99", "预览图像");
    const deselected = post.mock.calls.some(([msg]) => {
      const m = msg as { type?: string; payload?: { id?: unknown } };
      return m?.type === "deselect" && m?.payload?.id === "23";
    });
    expect(deselected).toBe(true);
    expect(button("主输出节点（1）")).toBeTruthy();
    expect(host.textContent).toContain("预览图像 ✕");
    expect(host.textContent).not.toContain("保存图像 ✕");
    post.mockRestore();
  });
});