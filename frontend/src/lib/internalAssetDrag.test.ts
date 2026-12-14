// @vitest-environment jsdom
import { describe, expect, it } from "vitest";

import {
  INTERNAL_ASSET_DRAG_TYPE, installInternalAssetDragStamp, isInternalAssetDrag,
  localViewUrl, stampInternalAssetDrag,
} from "./internalAssetDrag";

// 库内图片原生拖拽的内部标记协议(2026-11-18):WebView2 会为图片拖拽合成 File,
// 资产库整页投放区(types 含 "Files")把它当外部文件 → 自己导入自己。
// 协议:dragstart 给 local-view 图盖 application/x-demiurge-asset,投放区看 types 拒收;
// 只 addData 不 preventDefault,拖到资源管理器照常复制导出。

const LOCAL_URL = "/api/comfyui/local-view?path=%2FD%3A%2Frepo%2Fpictures%2F0009.png";
const ABS_URL = `http://127.0.0.1:8010${LOCAL_URL}`;

/** 手造 DragEvent 形状(够 stamp/isInternalAssetDrag 用,不依赖 DragEvent 构造器)。 */
const fakeDrag = (opts: { target?: EventTarget | null; types?: string[] } = {}) => {
  const data = new Map<string, string>();
  return {
    target: opts.target ?? null,
    dataTransfer: {
      types: opts.types ?? [],
      setData: (t: string, v: string) => { data.set(t, v); },
      getData: (t: string) => data.get(t) ?? "",
    },
  } as unknown as DragEvent;
};

const img = (src: string) => Object.assign(document.createElement("img"), { src });

describe("localViewUrl:从 img src 提取根相对 local-view URL", () => {
  it("根相对 / 绝对回环地址都归一成根相对(wire 不烧 origin,对齐 view_urls)", () => {
    expect(localViewUrl(LOCAL_URL)).toBe(LOCAL_URL);
    expect(localViewUrl(ABS_URL)).toBe(LOCAL_URL);
  });
  it("外部图 / 其他端点 / 空串一律不误判", () => {
    expect(localViewUrl("https://cdn.example.com/a.png")).toBeNull();
    expect(localViewUrl("/api/comfyui/view?filename=x.png")).toBeNull();
    expect(localViewUrl("")).toBeNull();
  });
});

describe("stampInternalAssetDrag:dragstart 给库内图盖内部标记", () => {
  it("local-view 图:setData 自定义 MIME,值为根相对 URL", () => {
    const e = fakeDrag({ target: img(ABS_URL) });
    stampInternalAssetDrag(e);
    expect((e.dataTransfer as DataTransfer).getData(INTERNAL_ASSET_DRAG_TYPE)).toBe(LOCAL_URL);
  });
  it("外部图 / 非图片目标 no-op,不碰原生拖拽", () => {
    const external = fakeDrag({ target: img("https://cdn.example.com/a.png") });
    stampInternalAssetDrag(external);
    expect((external.dataTransfer as DataTransfer).types).toEqual([]);
    const text = fakeDrag({ target: document.createElement("div") });
    stampInternalAssetDrag(text);
    expect((text.dataTransfer as DataTransfer).types).toEqual([]);
  });
});

describe("isInternalAssetDrag:投放区只看 types 判定", () => {
  it("带标记 = 自家图;纯 Files(Explorer 拖入)与空 = 外部", () => {
    expect(isInternalAssetDrag(fakeDrag({ types: ["Files", INTERNAL_ASSET_DRAG_TYPE] }))).toBe(true);
    expect(isInternalAssetDrag(fakeDrag({ types: ["Files"] }))).toBe(false);
    expect(isInternalAssetDrag(fakeDrag())).toBe(false);
  });
});

describe("installInternalAssetDragStamp:document 捕获阶段盖章", () => {
  it("dispatch dragstart 后标记已写入 dataTransfer;卸载后不再盖章", () => {
    const seen: Array<[string, string]> = [];
    const cleanup = installInternalAssetDragStamp();
    const fire = () => {
      const el = img(ABS_URL);
      document.body.appendChild(el);
      const e = new Event("dragstart", { bubbles: true, cancelable: true });
      (e as unknown as { dataTransfer: DataTransfer }).dataTransfer = {
        setData: (t: string, v: string) => { seen.push([t, v]); },
      } as unknown as DataTransfer;
      el.dispatchEvent(e);
      el.remove();
    };
    try {
      fire();
      expect(seen).toEqual([[INTERNAL_ASSET_DRAG_TYPE, LOCAL_URL]]);
      seen.length = 0;
      cleanup();
      fire();
      expect(seen).toEqual([]);
    } finally {
      document.body.innerHTML = "";
    }
  });
});
