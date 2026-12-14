// @vitest-environment jsdom
// 2026-11-19 用户实锤：嵌入槽的「读取本机模型」列的是全部已装模型，选到聊天模型后
// Ollama /v1/embeddings 恒回 501，237 条语义索引整批失败，而界面一路显示「已配置」。
// 这里钉住三个槽各按能力筛下拉，且**已填错模型要出声**；能力未知时一律不筛不误报。
import { afterEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";

import { OllamaModelPicker } from "./OllamaModelPicker";
import { discoverProviderModels } from "../api/aiProviders";
import type { ModelCapability } from "../lib/modelSearch";

vi.mock("../api/aiProviders", () => ({ discoverProviderModels: vi.fn() }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const MODELS = ["chat-a:latest", "vision-b:3b", "embed-c:latest"];
const CAPS = {
  "chat-a:latest": ["completion", "tools"],
  "vision-b:3b": ["completion", "vision"],
  "embed-c:latest": ["tools", "embedding"],
};

let container: HTMLDivElement | null = null;
let root: Root | null = null;

function mockDiscovery(capabilities?: Record<string, string[]>) {
  vi.mocked(discoverProviderModels).mockResolvedValue({
    ok: true, models: MODELS, source: "http://localhost:11434/v1/models", error: "",
    ...(capabilities ? { capabilities } : {}),
  });
}

async function mount(capability: ModelCapability | undefined, modelName = "") {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const onPatch = vi.fn();
  await act(async () => {
    root?.render(<OllamaModelPicker
      baseUrl="http://localhost:11434/v1"
      modelName={modelName}
      capability={capability}
      onPatch={onPatch}
    />);
  });
  return onPatch;
}

function text() {
  return container?.textContent ?? "";
}

function button(label: string) {
  const found = Array.from(container?.querySelectorAll("button") ?? [])
    .find((b) => (b.textContent ?? "").includes(label));
  if (!found) throw new Error(`button not found: ${label}`);
  return found as HTMLButtonElement;
}

/** 下拉里的模型名（去掉占位项）。 */
function options() {
  const select = container?.querySelector(".model-list-picker select") as HTMLSelectElement | null;
  return Array.from(select?.options ?? []).map((o) => o.value).filter(Boolean);
}

/** 条件等待（不用固定 tick 数：满负载下固定 tick 会假红）。 */
async function waitFor(predicate: () => boolean, label: string) {
  for (let i = 0; i < 200; i += 1) {
    if (predicate()) return;
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  }
  throw new Error(`timeout waiting: ${label}`);
}

async function discover(capability: ModelCapability | undefined, modelName = "") {
  const onPatch = await mount(capability, modelName);
  await act(async () => { button("读取本机模型").click(); });
  await waitFor(() => options().length > 0, "模型列表渲染");
  return onPatch;
}

afterEach(() => {
  act(() => { root?.unmount(); });
  root = null;
  container?.remove();
  container = null;
  vi.clearAllMocks();
});

describe("OllamaModelPicker · 按槽位能力筛下拉", () => {
  it("嵌入槽只列嵌入模型，并说明隐藏了几个", async () => {
    mockDiscovery(CAPS);
    await discover("embedding");

    expect(options()).toEqual(["embed-c:latest"]);
    expect(text()).toContain("已隐藏 2 个不支持嵌入的模型。");
  });

  it("视觉槽只列带视觉能力的模型", async () => {
    mockDiscovery(CAPS);
    await discover("vision");

    expect(options()).toEqual(["vision-b:3b"]);
    expect(text()).toContain("已隐藏 2 个不支持视觉理解的模型。");
  });

  it("对话槽排除嵌入模型", async () => {
    mockDiscovery(CAPS);
    await discover("completion");

    expect(options()).toEqual(["chat-a:latest", "vision-b:3b"]);
    expect(text()).toContain("已隐藏 1 个不支持对话的模型。");
  });

  it("已填的聊天模型在嵌入槽里出警示（存档名对了也不算配好）", async () => {
    mockDiscovery(CAPS);
    await discover("embedding", "chat-a:latest");

    expect(text()).toContain("当前模型");
    expect(text()).toContain("chat-a:latest");
    expect(text()).toContain("不支持嵌入，请从下面换一个。");
  });

  it("已填模型具备该能力时不出警示", async () => {
    mockDiscovery(CAPS);
    await discover("embedding", "embed-c:latest");

    expect(text()).not.toContain("请从下面换一个");
  });

  it("后端不报能力时全部模型照列，不隐藏也不警示", async () => {
    mockDiscovery();
    await discover("embedding", "chat-a:latest");

    expect(options()).toEqual(MODELS);
    expect(text()).not.toContain("已隐藏");
    expect(text()).not.toContain("请从下面换一个");
  });

  it("选中下拉项只回传模型名", async () => {
    mockDiscovery(CAPS);
    const onPatch = await discover("embedding");
    const select = container!.querySelector(".model-list-picker select") as HTMLSelectElement;

    await act(async () => {
      select.value = "embed-c:latest";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });

    expect(onPatch).toHaveBeenCalledWith({ modelName: "embed-c:latest" });
  });
});