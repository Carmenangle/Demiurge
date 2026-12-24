// 手机键盘探测：Android WebView / Chrome 弹键盘时 visualViewport 高度塌陷，
// 给 <html> 打 data-kb-open，CSS 据此收起底栏与会话头，让输入框贴住键盘。
// 阈值 120px 排除浏览器地址栏伸缩与横竖屏切换的小幅变化。
export function watchMobileKeyboard(): () => void {
  const viewport = window.visualViewport;
  if (!viewport) return () => {};
  const root = document.documentElement;
  let width = window.innerWidth;
  let fullHeight = window.innerHeight;
  const sync = () => {
    if (width !== window.innerWidth) {
      width = window.innerWidth;
      fullHeight = window.innerHeight;
    }
    const editing = document.activeElement?.matches("textarea, input, [contenteditable='true']");
    // Some WebViews resize both viewports, so keep the last unobstructed layout height.
    if (!editing || window.innerHeight > fullHeight) fullHeight = window.innerHeight;
    root.toggleAttribute("data-kb-open", !!editing && viewport.scale === 1 && fullHeight - viewport.height > 120);
  };
  viewport.addEventListener("resize", sync);
  viewport.addEventListener("scroll", sync);
  window.addEventListener("resize", sync);
  document.addEventListener("focusin", sync);
  document.addEventListener("focusout", sync);
  sync();
  return () => {
    viewport.removeEventListener("resize", sync);
    viewport.removeEventListener("scroll", sync);
    window.removeEventListener("resize", sync);
    document.removeEventListener("focusin", sync);
    document.removeEventListener("focusout", sync);
    root.removeAttribute("data-kb-open");
  };
}
