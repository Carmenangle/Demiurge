// @vitest-environment jsdom
// 2026-12-04：素材详情「打开文件夹地址」按钮回归。
// 约束：按钮调 openWebMaterialFolder(outputDir, filename)，只传文件名不传绝对路径
//（后端 jail 到 _web_materials/）；无仓库根/后端失败要有明确降级，不静默失败。
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WebMaterialDetailModal } from "./WebMaterialDetailModal";

(globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../lib/overlayRoute", () => ({ useOverlayRoute: () => {} }));
vi.mock("./Lightbox", () => ({ openLightbox: vi.fn() }));
vi.mock("../api/ai", () => ({
  openWebMaterialFolder: vi.fn(async () => ({ ok: true, path: "D:/w/_web_materials/a.jpeg" })),
}));

import { openWebMaterialFolder } from "../api/ai";

const ITEM = {
  path: "D:/w/_web_materials/a.jpeg",
  url: "http://127.0.0.1:8010/api/comfyui/view?path=a.jpeg",
  source_url: "https://www.pixiv.net/artworks/1",
  title: "测试素材",
  filename: "a.jpeg",
  provider: "pixiv",
  size: 2048,
};

let host: HTMLDivElement;
let root: Root;
async function mount(outputDir?: string, onNotify = vi.fn()) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => {
    root.render(
      <WebMaterialDetailModal item={ITEM} outputDir={outputDir} onNotify={onNotify} onClose={vi.fn()} />,
    );
  });
  return onNotify;
}
async function unmount() {
  await act(async () => { root.unmount(); });
  host.remove();
}
function btn(label: string): HTMLButtonElement {
  const found = [...host.querySelectorAll("button")].find((b) => b.textContent?.includes(label));
  if (!found) throw new Error(`找不到按钮：${label}`);
  return found;
}

afterEach(async () => { vi.clearAllMocks(); await unmount(); });

describe("WebMaterialDetailModal 打开文件夹地址", () => {
  it("按钮存在，点击只传 outputDir + filename（不传绝对路径）", async () => {
    const spy = await mount("D:/w");
    expect(btn("打开文件夹地址")).toBeTruthy();
    await act(async () => { btn("打开文件夹地址").click(); });
    expect(openWebMaterialFolder).toHaveBeenCalledWith("D:/w", "a.jpeg");
    expect(spy).toHaveBeenCalledWith("已在资源管理器中定位：a.jpeg", "success");
  });

  it("无仓库根时不发请求，给明确降级提示", async () => {
    const notify = await mount(undefined);
    await act(async () => { btn("打开文件夹地址").click(); });
    expect(openWebMaterialFolder).not.toHaveBeenCalled();
    expect(notify).toHaveBeenCalledWith(
      "尚未配置仓库文件夹，无法定位（设置 → 路径与代理）", "error",
    );
  });

  it("后端 ok=false 时提示文件已删，不误报成功", async () => {
    vi.mocked(openWebMaterialFolder).mockResolvedValueOnce({ ok: false, path: "" });
    const notify = await mount("D:/w");
    await act(async () => { btn("打开文件夹地址").click(); });
    expect(notify).toHaveBeenCalledWith(
      "打开文件夹失败：文件可能已被移动或删除", "error",
    );
  });
});
