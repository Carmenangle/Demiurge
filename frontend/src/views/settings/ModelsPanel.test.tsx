// @vitest-environment jsdom
// 用户实锤（2026-10-30）：设置里的对话模型缺「本地模型 / Ollama」入口，
// 视觉与 Embedding 又把 API 和 Ollama 挤在同一页——这里钉住三个来源必须各自独立可达。
import { afterEach, describe, expect, it } from "vitest";
import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { importSettings, type Settings } from "../../stores/settings";
import { ModelsPanel } from "./ModelsPanel";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

function mount(extra: Record<string, unknown> = {}) {
  const initial = importSettings(JSON.stringify({
    chatModels: [],
    proxyUrl: "http://127.0.0.1:7897",
    proxyEnabled: true,
    ...extra,
  }));
  function Harness() {
    const [draft, setDraft] = useState<Settings>(initial);
    return <ModelsPanel draft={draft} setDraft={setDraft} />;
  }
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root?.render(<Harness />); });
}

function text() {
  return container?.textContent ?? "";
}

function buttonIn(scope: ParentNode | null, label: string) {
  return Array.from(scope?.querySelectorAll("button") ?? [])
    .find((b) => (b.textContent ?? "").trim() === label) as HTMLButtonElement | undefined;
}

function group(label: string) {
  return container?.querySelector(`[aria-label="${label}"]`) ?? null;
}

function click(el: HTMLElement | undefined) {
  expect(el).toBeTruthy();
  act(() => { el!.click(); });
}

afterEach(() => {
  act(() => { root?.unmount(); });
  root = null;
  container?.remove();
  container = null;
});

describe("ModelsPanel · 模型存档（多个配置选一个为主）", () => {
  it("视觉 / 嵌入各有存档条：可新增、切换、删除，最后一档禁止删除", () => {
    mount();
    for (const label of ["视觉大模型存档", "嵌入模型存档"]) {
      const bar = () => container!.querySelector(`[aria-label="${label}"]`);
      expect(bar(), label).toBeTruthy();
      // 迁移保证至少一档（当前配置就是第一档），不会出现空存档
      expect(bar()!.querySelectorAll("option"), label).toHaveLength(1);
      click(buttonIn(bar(), "+ 新增存档"));
      expect(bar()!.querySelectorAll("option"), label).toHaveLength(2);

      const select = bar()!.querySelector("select") as HTMLSelectElement;
      const firstId = select.options[0].value;
      act(() => {
        select.value = firstId;
        select.dispatchEvent(new Event("change", { bubbles: true }));
      });
      expect((bar()!.querySelector("select") as HTMLSelectElement).value, label).toBe(firstId);

      click(buttonIn(bar(), "删除"));
      expect(bar()!.querySelectorAll("option"), label).toHaveLength(1);
      expect(buttonIn(bar(), "删除")?.disabled, label).toBe(true);
    }
  });
});

it("视频导演只列可用对话卡，保留指向已移除卡片的设置", () => {
  const card = { source: "api", apiKey: "", baseUrl: "https://example.test/v1", modelName: "chat" };
  mount({ videoDirectorModel: "removed", chatModels: [
    { ...card, id: "active", displayName: "导演模型候选" },
    { ...card, id: "disabled", enabled: false },
    { ...card, id: "duplicate" }, { ...card, id: "duplicate", enabled: false },
  ] });
  const model = container!.querySelector<HTMLSelectElement>('select[aria-label="视频导演模型"]')!;
  expect(model.value).toBe("removed");
  expect([...model.options].map((option) => option.value)).toEqual(["", "removed", "active"]);
  expect(model.selectedOptions[0].disabled).toBe(true);
  const profile = container!.querySelector<HTMLSelectElement>('select[aria-label="视频导演执行格式"]')!;
  expect(profile.value).toBe("");
  expect([...profile.options].map((option) => option.value)).toEqual(["", "kling_4_5"]);
});

describe("ModelsPanel · 来源三分（云端 API / 本机 Ollama / 本地模型）", () => {
  it("API 模型从服务商添加，Ollama 与 GGUF 从本地模型添加", () => {
    mount();
    const addGroup = container!.querySelector(".model-add-group");

    expect(buttonIn(addGroup, "Ollama")).toBeTruthy();
    expect(buttonIn(addGroup, "本地 GGUF")).toBeTruthy();

    click(buttonIn(addGroup, "本地 GGUF"));
    const chip = container!.querySelector(".model-source-chip.local");
    expect(chip?.textContent).toBe("本地 GGUF");
    expect(text()).toContain("本地对话模型文件（GGUF）");
    expect(text()).toContain("导入到 Ollama");

    click(buttonIn(container!.querySelector(".model-add-group"), "Ollama"));
    expect(container!.querySelectorAll(".model-source-chip.ollama")).toHaveLength(1);
    expect(text()).toContain("读取本机模型");

    const count = container!.querySelectorAll('[aria-label="服务商 API URL"]').length;
    click(buttonIn(container, "添加服务商"));
    expect(container!.querySelectorAll('[aria-label="服务商 API URL"]')).toHaveLength(count + 1);
    const editors = container!.querySelectorAll<HTMLElement>('[title="展开编辑这个模型"]');
    click(editors[editors.length - 1]);
    expect(text()).toContain("Provider Profile");
  });

  it("视觉大模型把 API / Ollama / 本地模型拆成三档，本地档走 GGUF 导入", () => {
    mount();
    const tabs = group("视觉大模型来源");
    expect(tabs).toBeTruthy();
    expect(buttonIn(tabs, "API")).toBeTruthy();
    expect(buttonIn(tabs, "Ollama")).toBeTruthy();

    click(buttonIn(tabs, "本地模型"));
    expect(buttonIn(group("视觉大模型来源"), "本地模型")?.getAttribute("aria-pressed")).toBe("true");
    expect(text()).toContain("本地视觉模型文件（GGUF）");
    expect(text()).toContain("视觉模型需带视觉编码器");

    click(buttonIn(group("视觉大模型来源"), "Ollama"));
    expect(text()).toContain("Ollama 服务地址");
    expect(buttonIn(group("视觉大模型来源"), "Ollama")?.getAttribute("aria-pressed")).toBe("true");
  });

  it("Embedding 同样三档：API 预设与 Ollama 读取本机模型各自独立", () => {
    mount();
    const tabs = group("嵌入模型来源");
    expect(tabs).toBeTruthy();
    expect(buttonIn(tabs, "本地模型")).toBeTruthy();

    click(buttonIn(tabs, "API"));
    expect(text()).toContain("智谱 云端");
    expect(text()).toContain("OpenAI 云端");
    expect(buttonIn(group("嵌入模型来源"), "API")?.getAttribute("aria-pressed")).toBe("true");

    click(buttonIn(group("嵌入模型来源"), "Ollama"));
    expect(text()).toContain("读取本机模型");
    expect(text()).toContain("qwen3-embedding:latest");

    click(buttonIn(group("嵌入模型来源"), "本地模型"));
    expect(text()).toContain("本地嵌入模型文件夹");
    expect(text()).toContain("Reranker 模型文件夹（可选）");
  });
});

// 渠道卡（2026-11-29 用户定案 A）：一个 key+url 下挂多个模型，卡内切换，不产生散卡。
describe("ModelsPanel · 对话模型的卡内模型目录", () => {
  const CHANNEL = {
    id: "c1",
    source: "api",
    apiKey: "k",
    baseUrl: "http://127.0.0.1:18326/v1",
    modelName: "buddy:deepseek-v4.1-flash",
    proxyMode: "off",
    providerProfile: "openai_compatible",
    models: [
      { id: "buddy:deepseek-v4.1-flash" },
      { id: "hy4flash-free" },
      { id: "glm-5.4" },
    ],
  };

  function openCatalog() {
    mount({ chatModels: [CHANNEL] });
    click(container?.querySelector<HTMLElement>('[title="展开编辑这个模型"]') ?? undefined);
  }

  it("一张卡把同渠道的多个模型都渲染成目录项", () => {
    openCatalog();
    expect(text()).toContain("buddy:deepseek-v4.1-flash");
    expect(text()).toContain("hy4flash-free");
    expect(text()).toContain("glm-5.4");
  });

  it("目录有 3 个模型，但卡片区仍只有一张卡（同一 baseUrl 只出现一次）", () => {
    mount({ chatModels: [CHANNEL] });
    const inputs = Array.from(container?.querySelectorAll("input") ?? [])
      .filter((i) => (i as HTMLInputElement).value === "http://127.0.0.1:18326/v1");
    expect(inputs.length).toBe(1);
  });

  it("点目录里的另一个模型即切换当前模型", () => {
    openCatalog();
    const entry = Array.from(container?.querySelectorAll("button") ?? [])
      .find((b) => (b.textContent ?? "").trim() === "hy4flash-free");
    click(entry);
    const input = container?.querySelector<HTMLInputElement>('input[aria-label="模型名"]');
    expect(input?.value).toBe("hy4flash-free");
  });

  it("从目录移除模型后该条消失", () => {
    openCatalog();
    const remove = container?.querySelector('[aria-label="从目录移除 glm-5.4"]') as HTMLElement | null;
    click(remove ?? undefined);
    expect(text()).not.toContain("glm-5.4");
  });

  it("移除当前模型后自动选择剩余目录项", () => {
    openCatalog();
    click(container?.querySelector<HTMLElement>('[aria-label="从目录移除 buddy:deepseek-v4.1-flash"]') ?? undefined);
    expect(container?.querySelector<HTMLInputElement>('input[aria-label="模型名"]')?.value).toBe("hy4flash-free");
  });
});
