// @vitest-environment jsdom
// @ts-expect-error The app intentionally does not ship Node typings; Vitest runs in Node.
import { readFileSync } from "node:fs";
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, type ReactElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { CardNodeComponent } from "./CardNodeComponent";
import type { CardNodeData, CardNodeProps } from "./CanvasTypes";
import type { CanvasNode, GenLike } from "../../lib/canvasRuntime";

// 视频节点展示比例回归网（2026-11-13 用户实锤：元信息写 2:3，卡片却画成 16:9 宽框）。
// 真源＝视频自身的 videoWidth/videoHeight（loadedmetadata），复用图片节点那条
// naturalSize/onImgLoaded 量测通道（键＝gens[0].image_url，与投影读取键同口径）。

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

// 应用代码不装 Node 类型（仓库惯例）；Vitest 跑在 Node 里，测试可用。
declare const process: { cwd(): string };

vi.mock("@xyflow/react", () => ({
  NodeResizer: () => null,
  Handle: () => null,
  Position: { Left: "left", Right: "right", Top: "top", Bottom: "bottom" },
}));
vi.mock("../AudioPlayer", () => ({
  AudioPlayer: (p: { src: string }) => <div data-testid="audio-stub" data-src={p.src} />,
}));

let container: HTMLDivElement;
let root: Root;

const VIDEO_URL = "/media/gen/v1.mp4";
const THUMB_URL = "/media/gen/v1.jpg";

function videoGen(): GenLike {
  return {
    id: "g1", prompt: "提示词P", image_url: VIDEO_URL, mediaType: "video",
    thumbUrl: THUMB_URL, templateName: "MiniMax H3 多参考视频（Ref2VA）", duration: "10",
  };
}

function buildData(over: Partial<CardNodeData> = {}): CardNodeData {
  return {
    node: { id: "n1", type: "video" } as unknown as CanvasNode,
    gens: [videoGen()],
    imageUrls: [VIDEO_URL],
    thumbUrls: [THUMB_URL],
    prompt: "提示词P",
    isSel: false,
    naturalSize: undefined,
    onSelect: vi.fn(),
    onOpen: vi.fn(),
    onResize: vi.fn(),
    onImgLoaded: vi.fn(),
    onNodeCtx: vi.fn(),
    ...over,
  };
}

async function mountCard(data: CardNodeData) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  const el = <CardNodeComponent {...({ id: "n1", data, selected: false } as unknown as CardNodeProps)} />;
  await act(async () => { root.render(el); });
  return container;
}

function setVideoDims(el: HTMLVideoElement, w: number, h: number, readyState = 1) {
  Object.defineProperty(el, "videoWidth", { value: w, configurable: true });
  Object.defineProperty(el, "videoHeight", { value: h, configurable: true });
  Object.defineProperty(el, "readyState", { value: readyState, configurable: true });
}

afterEach(async () => {
  await act(async () => { root?.unmount(); });
  container?.remove();
});

describe("视频节点展示比例＝视频自身宽高比", () => {
  it("loadedmetadata 量到 2:3 ⇒ 回填 naturalSize 通道（键＝image_url，不是缩略图键）", async () => {
    const data = buildData();
    const c = await mountCard(data);
    const video = c.querySelector("video") as HTMLVideoElement;
    expect(video).toBeTruthy();
    setVideoDims(video, 720, 1080);
    await act(async () => { video.dispatchEvent(new Event("loadedmetadata")); });
    expect(data.onImgLoaded).toHaveBeenCalledWith(VIDEO_URL, 720, 1080);
  });

  it("量到后卡片按 720/1080 展示，不再是 16:9 宽框", async () => {
    const c = await mountCard(buildData({ naturalSize: { w: 720, h: 1080 } }));
    const video = c.querySelector("video") as HTMLVideoElement;
    expect(video.style.aspectRatio).toBe("720 / 1080");
  });

  it("横版视频同样按自身比例（1920/1080），证明不是写死竖版", async () => {
    const c = await mountCard(buildData({ naturalSize: { w: 1920, h: 1080 } }));
    const video = c.querySelector("video") as HTMLVideoElement;
    expect(video.style.aspectRatio).toBe("1920 / 1080");
  });

  it("元数据已就绪的恢复路径（ref 兜底）同样回填，不依赖事件再发一次", async () => {
    const vproto = HTMLVideoElement.prototype;
    const mproto = HTMLMediaElement.prototype;
    const dw = Object.getOwnPropertyDescriptor(vproto, "videoWidth");
    const dh = Object.getOwnPropertyDescriptor(vproto, "videoHeight");
    const dr = Object.getOwnPropertyDescriptor(mproto, "readyState");
    Object.defineProperty(vproto, "videoWidth", { get: () => 720, configurable: true });
    Object.defineProperty(vproto, "videoHeight", { get: () => 1080, configurable: true });
    Object.defineProperty(mproto, "readyState", { get: () => 1, configurable: true });
    try {
      const data = buildData();
      await mountCard(data);
      expect(data.onImgLoaded).toHaveBeenCalledWith(VIDEO_URL, 720, 1080);
    } finally {
      for (const [proto, k, d] of [[vproto, "videoWidth", dw], [vproto, "videoHeight", dh], [mproto, "readyState", dr]] as const) {
        if (d) Object.defineProperty(proto, k, d);
        else delete (proto as unknown as Record<string, unknown>)[k];
      }
    }
  });

  it("未量到前保持旧占位比例；量到 0 宽（坏元数据）不回填", async () => {
    const data = buildData();
    const c = await mountCard(data);
    const video = c.querySelector("video") as HTMLVideoElement;
    expect(video.style.aspectRatio).toBe("16/9");
    setVideoDims(video, 0, 0);
    await act(async () => { video.dispatchEvent(new Event("loadedmetadata")); });
    expect(data.onImgLoaded).not.toHaveBeenCalled();
  });

  it("图片节点量测通道不受影响（800/600 仍按自然尺寸）", async () => {
    const c = await mountCard(buildData({
      node: { id: "n2", type: "image-group" } as unknown as CanvasNode,
      gens: [{ id: "g2", prompt: "P", image_url: "/media/gen/i1.png", mediaType: "image" }],
      imageUrls: ["/media/gen/i1.png"],
      thumbUrls: [""],
      naturalSize: { w: 800, h: 600 },
    }));
    const img = c.querySelector("img") as HTMLImageElement;
    expect(img.style.aspectRatio).toBe("800 / 600");
  });

  it("源码形态锁：视频分支的比例必须来自量测通道，不得再写死 16/9 成品框", () => {
    const candidates = [
      `${process.cwd()}/src/components/canvas/CardNodeComponent.tsx`,
      `${process.cwd()}/frontend/src/components/canvas/CardNodeComponent.tsx`,
    ];
    const path = candidates.find((p) => { try { readFileSync(p); return true; } catch { return false; } });
    expect(path).toBeTruthy();
    const src = readFileSync(path as string, "utf8").replace(/\r\n/g, "\n");
    const start = src.indexOf('d.node.type === "video" ? (');
    const end = src.indexOf('d.node.type === "audio" ? (');
    expect(start).toBeGreaterThan(-1);
    expect(end).toBeGreaterThan(start);
    const branch = src.slice(start, end);
    expect(branch).toContain("onLoadedMetadata");
    expect(branch).toContain("videoWidth");
    expect(branch).not.toContain('aspectRatio: "16/9",');
  });
});