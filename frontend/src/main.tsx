import React from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { bootstrapPluginViews } from "./lib/pluginViews";
import "./styles.css";
import "./styles/quick-tools.css";

/**
 * 首屏前拉一次插件视图声明（M3）。
 *
 * 为什么在这里而不是组件 effect 里：导航表是模块级活引用，注入晚于首次渲染会让
 * 左侧栏目在用户眼前"多出来一格"。`bootstrapPluginViews()` **永不抛错**——后端没起来、
 * 没有插件、声明非法都只是让导航留在内置基线，绝不让应用起不来。
 */
async function boot() {
  await bootstrapPluginViews();
  createRoot(document.getElementById("root") as HTMLElement).render(
    <React.StrictMode>
      <ErrorBoundary>
        <App />
      </ErrorBoundary>
    </React.StrictMode>,
  );
}

void boot();