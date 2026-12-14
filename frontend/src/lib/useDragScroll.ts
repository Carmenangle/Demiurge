// useDragScroll.ts — 横向滚动容器的鼠标拖动滚动（2026-11-17 首页「继续创作」横滑条）。
// 分工：触屏横滑/滚动条走浏览器原生 overflow-x 行为，本 hook 只接管鼠标按住拖动。
// 合同（HomeLauncher 交互口径）：
// - 约 6px 拖动阈值：未超阈值不算拖动，pointerup 后照常合成 click（点卡片正常进作品）；
// - 超阈值即拖动，滚动跟随指针；此时抑制本次 click（capture 阶段拦截），拖完不误进作品；
// - 不用 setPointerCapture：捕获会把 click 合成到容器上，未拖动的正常点击会丢。
import { useCallback, useEffect, useRef } from "react";

const DEFAULT_DRAG_THRESHOLD_PX = 6;

export function useDragScroll(thresholdPx = DEFAULT_DRAG_THRESHOLD_PX) {
  const ref = useRef<HTMLDivElement | null>(null);
  // 拖动状态放 ref：pointermove 高频触发，不能走 setState。
  const drag = useRef({ down: false, dragged: false, startX: 0, startLeft: 0, suppressClick: false });

  // 用 callback ref 而不是 effect+ref.current：横滑条在分支里条件渲染，
  // 元素随分支切换挂载/卸载，callback ref 保证每次挂上就绑定、卸下就解绑。
  const attach = useCallback((el: HTMLDivElement | null) => {
    ref.current = el;
    if (!el) return;
    const state = drag.current;

    const onPointerDown = (e: PointerEvent) => {
      // 只接管鼠标左键；触屏/笔交给原生滚动。pointerdown 同时清掉残留的抑制标记，
      // 否则「拖完松在别处没合成 click」的死标记会吞掉下一次正常点击。
      if (e.pointerType !== "mouse" || e.button !== 0) return;
      state.down = true;
      state.dragged = false;
      state.suppressClick = false;
      state.startX = e.clientX;
      state.startLeft = el.scrollLeft;
    };
    const onPointerMove = (e: PointerEvent) => {
      if (!state.down) return;
      const dx = e.clientX - state.startX;
      // 阈值内不动：保证「按下即松」的点击链路完全不被触碰
      if (!state.dragged && Math.abs(dx) < thresholdPx) return;
      state.dragged = true;
      el.scrollLeft = state.startLeft - dx;
    };
    const onPointerEnd = () => {
      if (!state.down) return;
      state.down = false;
      if (state.dragged) state.suppressClick = true;
    };
    // React 的 onClick 委托在根节点冒泡阶段；祖先 capture 拦截 + stopPropagation
    // 可让事件到不了卡片按钮，React 合成回调自然不触发。
    const onClickCapture = (e: MouseEvent) => {
      if (!state.suppressClick) return;
      state.suppressClick = false;
      e.preventDefault();
      e.stopPropagation();
    };
    // 封面 img 的 HTML5 原生拖放会抢走后续 pointermove，统一禁掉（行内不需要拖放资源）
    const onDragStart = (e: Event) => { e.preventDefault(); };

    el.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", onPointerEnd);
    window.addEventListener("pointercancel", onPointerEnd);
    el.addEventListener("click", onClickCapture, true);
    el.addEventListener("dragstart", onDragStart);
    return () => {
      el.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", onPointerEnd);
      window.removeEventListener("pointercancel", onPointerEnd);
      el.removeEventListener("click", onClickCapture, true);
      el.removeEventListener("dragstart", onDragStart);
    };
  }, [thresholdPx]);

  // 左右箭头：一次滚约 80% 视宽，保证大步进也能看清停在哪
  const scrollByStep = useCallback((dir: -1 | 1) => {
    const el = ref.current;
    if (!el) return;
    el.scrollBy({ left: dir * Math.max(240, el.clientWidth * 0.8), behavior: "smooth" });
  }, []);

  return { ref, attach, scrollByStep };
}
