// @vitest-environment jsdom
//
// useDragScroll 合同测试（2026-11-17 首页「继续创作」横滑条）：
// 真实失败路径 = ① 拖完横滑误触卡片 onClick 进作品；② 残留抑制标记吞掉下一次正常点击；
// ③ 触屏/滚轮的原生滚动链路被接管。逐条落为回归。
// jsdom 无 PointerEvent 构造器：用 MouseEvent + defineProperty 注入 pointerType/clientX，
// 与真实浏览器事件语义等价（浏览器里 PointerEvent 继承 MouseEvent）。
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDragScroll } from "./useDragScroll";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

/** jsdom 元素不实现 scrollLeft 读写，用记录型存取器捕获 hook 的写入 */
function trackScrollLeft(el: HTMLDivElement) {
  let value = 40;  // 预置非零起点，验证滚动跟随 = startLeft − dx
  const writes: number[] = [];
  Object.defineProperty(el, "scrollLeft", {
    configurable: true,
    get: () => value,
    set: (next: number) => { value = next; writes.push(next); },
  });
  return { writes };
}

/** jsdom 无 PointerEvent：MouseEvent 注入 pointerType/clientX 等价模拟 */
function pointerEvent(type: string, clientX: number, pointerType = "mouse", button = 0): MouseEvent {
  const e = new MouseEvent(type, { bubbles: true, cancelable: true, button });
  Object.defineProperty(e, "pointerType", { value: pointerType });
  Object.defineProperty(e, "clientX", { value: clientX });
  return e;
}

function mount(onCardClick: () => void): { row: HTMLDivElement; card: HTMLButtonElement; arrow: HTMLButtonElement } {
  let row: HTMLDivElement | null = null;
  const scrollBySpy = vi.fn();
  const Host = () => {
    const { attach, scrollByStep } = useDragScroll();
    return (
      <div
        ref={(el) => {
          if (el && !el.scrollBy) el.scrollBy = scrollBySpy as unknown as typeof el.scrollBy;
          attach(el);
          row = el;
        }}
      >
        <button type="button" onClick={onCardClick}>作品卡</button>
        <button type="button" onClick={() => scrollByStep(1)}>向右</button>
      </div>
    );
  };
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root!.render(<Host />); });
  const buttons = row!.querySelectorAll("button");
  return { row: row!, card: buttons[0], arrow: buttons[1] };
}

function clickCard(card: HTMLButtonElement) {
  act(() => { card.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true })); });
}

function dragFrom(row: HTMLDivElement, fromX: number, toX: number, pointerType = "mouse") {
  act(() => {
    row.dispatchEvent(pointerEvent("pointerdown", fromX, pointerType));
    window.dispatchEvent(pointerEvent("pointermove", toX, pointerType));
    window.dispatchEvent(pointerEvent("pointerup", toX, pointerType));
  });
}

afterEach(() => {
  act(() => { root?.unmount(); });
  container?.remove();
  container = null; root = null;
});

describe("useDragScroll 鼠标拖动", () => {
  it("拖动超阈值：scrollLeft 跟随指针（startLeft − dx），松手后的 click 被抑制", () => {
    const onCardClick = vi.fn();
    const { row, card } = mount(onCardClick);
    const { writes } = trackScrollLeft(row);

    dragFrom(row, 100, 130);  // dx = 30 ≥ 6px 阈值
    expect(writes).toEqual([10]);  // 40 − 30，滚动确实跟手

    clickCard(card);
    expect(onCardClick).not.toHaveBeenCalled();  // 拖完不误进作品
  });

  it("阈值内按下即松（dx < 6px）：不写 scrollLeft，click 照常触发", () => {
    const onCardClick = vi.fn();
    const { row, card } = mount(onCardClick);
    const { writes } = trackScrollLeft(row);

    dragFrom(row, 100, 104);  // dx = 4 < 6px
    expect(writes).toEqual([]);  // 阈值内不接管滚动
    clickCard(card);
    expect(onCardClick).toHaveBeenCalledTimes(1);
  });

  it("拖完未合成 click（松在行外）：残留抑制标记不吞下一次正常点击", () => {
    const onCardClick = vi.fn();
    const { row, card } = mount(onCardClick);
    trackScrollLeft(row);

    dragFrom(row, 100, 150);  // 拖动，松手在行外 → 不会有 click 合成
    // 下一次真实点击：pointerdown 清残留标记 → click 可用
    act(() => {
      row.dispatchEvent(pointerEvent("pointerdown", 100));
      window.dispatchEvent(pointerEvent("pointerup", 100));
    });
    clickCard(card);
    expect(onCardClick).toHaveBeenCalledTimes(1);
  });

  it("非鼠标左键/触屏 pointer 不接管：scrollLeft 不写、click 照常", () => {
    const onCardClick = vi.fn();
    const { row, card } = mount(onCardClick);
    const { writes } = trackScrollLeft(row);

    dragFrom(row, 100, 160, "touch");
    expect(writes).toEqual([]);
    clickCard(card);
    expect(onCardClick).toHaveBeenCalledTimes(1);
  });

  it("行内禁掉封面 img 的 HTML5 原生拖放（dragstart 被 preventDefault）", () => {
    const onCardClick = vi.fn();
    const { row } = mount(onCardClick);
    const e = new MouseEvent("dragstart", { bubbles: true, cancelable: true });
    act(() => { row.dispatchEvent(e); });
    expect(e.defaultPrevented).toBe(true);
  });
});

describe("useDragScroll 左右箭头", () => {
  it("一次滚动约 80% 视宽（800px 视宽 → 640px，behavior smooth）", () => {
    const onCardClick = vi.fn();
    const { row, arrow } = mount(onCardClick);
    const scrollBy = row.scrollBy as unknown as ReturnType<typeof vi.fn>;
    Object.defineProperty(row, "clientWidth", { configurable: true, value: 800 });

    act(() => { arrow.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true })); });
    expect(scrollBy).toHaveBeenCalledWith({ left: 640, behavior: "smooth" });
  });

  it("clientWidth 不可用（jsdom 默认 0）时退到 240px 下限", () => {
    const onCardClick = vi.fn();
    const { row, arrow } = mount(onCardClick);
    const scrollBy = row.scrollBy as unknown as ReturnType<typeof vi.fn>;

    act(() => { arrow.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true })); });
    expect(scrollBy).toHaveBeenCalledWith({ left: 240, behavior: "smooth" });
  });
});
