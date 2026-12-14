// @vitest-environment jsdom
// 第 139 刀回归（编写能力描述）：画布批量选择模式下，已选的输入/输出/主输出
// 必须仍然可见、可移除——之前该模式只渲染了主输出，用户从画布回来就「看不见之前选的」。
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import { DescribeModal } from "./DescribeModal";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

const NODES = [
  { id: "5", type: "CLIPTextEncode", title: "CLIP文本编码" },
  { id: "9", type: "VAEDecode", title: "VAE解码" },
  { id: "23", type: "SaveImage", title: "保存图像" },
];

async function mountDescribe(onConfirm: (v: unknown) => void) {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(
      <DescribeModal
        workflowName="demo"
        nodes={NODES}
        chat={{ baseUrl: "", apiKey: "", modelName: "" }}
        initial={{
          description: "",
          input_node_ids: ["5"],
          output_node_ids: ["9"],
          primary_output_node_id: "23",
        }}
        comfyUrl="http://127.0.0.1:8188"
        sourcePath="D:\\workflows\\demo.json"
        onConfirm={onConfirm}
        onCancel={() => {}}
      />,
    );
  });
  return {
    host,
    async unmount() {
      await act(async () => { root.unmount(); });
      host.remove();
    },
  };
}

function button(host: HTMLElement, label: string): HTMLButtonElement {
  const found = [...host.querySelectorAll("button")].find((b) => b.textContent === label);
  if (!found) throw new Error(`找不到按钮：${label}`);
  return found;
}

describe("DescribeModal 画布批量选择模式", () => {
  it("已选的输入/输出/主输出仍全部可见（含画布按钮）", async () => {
    const view = await mountDescribe(() => {});
    expect(view.host.textContent).toContain("+ 在画布批量选择节点");
    expect(view.host.textContent).toContain("#5 CLIP文本编码");
    expect(view.host.textContent).toContain("#9 VAE解码");
    expect(view.host.textContent).toContain("#23 保存图像");
    await view.unmount();
  });

  it("可见即可移除：点输入 chip 的 ✕ 后确定，不再提交该 id", async () => {
    const onConfirm = vi.fn();
    const view = await mountDescribe(onConfirm);
    await act(async () => { button(view.host, "#5 CLIP文本编码 ✕").click(); });
    await act(async () => { button(view.host, "确定").click(); });
    expect(onConfirm).toHaveBeenCalledWith(expect.objectContaining({
      input_node_ids: [],
      output_node_ids: ["9"],
      primary_output_node_id: "23",
    }));
    await view.unmount();
  });
});