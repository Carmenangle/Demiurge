// @vitest-environment jsdom
/** 一键停用按钮是否真的可点（2026-12-01 用户报障）。
 *
 * 用户原话：「鼠标放在按钮上虽然有弹窗说明有什么作用，但是按钮本身
 * 也没有点击的变暗的质感之类的」——这意味着按钮处于 **disabled**。
 *
 * 而 disabled 的唯一条件是 `!onGroupAction`，所以要看 prop 有没有到底。
 */
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";

import { PluginPanelsView } from "./PluginPanelView";
import type { PluginPanel } from "../types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: Root | null = null;

afterEach(() => {
  if (root) act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
});

const PANEL = {
  id: "pool",
  title: "账号池",
  widgets: [
    {
      type: "list",
      groups: [
        {
          title: "Qoder 国际版",
          count: 1,
          channel: "qoder",
          bulkEnable: "group.enable_models",
          bulkDisable: "group.disable_models",
          collapsible: true,
          defaultOpen: true,
          items: [
            {
              id: "qoder:auto",
              label: "Auto",
              tone: "ok",
              checkbox: true,
              checkboxAction: "gateway.toggle_model",
            },
          ],
        },
      ],
    },
  ],
} as unknown as PluginPanel;

function mount(node: React.ReactNode) {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => { root?.render(node); });
  return container;
}

function buttonByText(host: HTMLElement, text: string): HTMLButtonElement {
  const found = Array.from(host.querySelectorAll("button"))
    .find((item) => item.textContent === text);
  if (!found) throw new Error(`找不到按钮：${text}`);
  return found as HTMLButtonElement;
}

describe("一键停用按钮", () => {
  it("TRAE 批量繁忙按渠道 ID 锁定，不能重复领取", () => {
    const panel = {
      ...PANEL,
      widgets: [{ type: "list", groups: [{
        title: "TRAE", channel: "trae", count: 7, items: [],
        groupActions: [{ action: "channel.claim", label: "一键领取" }],
      }] }],
    } as unknown as PluginPanel;
    const host = mount(<PluginPanelsView panels={[panel]} activeId="pool"
      onPick={() => {}} onGroupAction={() => {}} busyId="group:trae" />);
    expect(buttonByText(host, "进行中…").disabled).toBe(true);
    expect(host.querySelector(".plugin-list-group-header")).not.toBeNull();
  });
  it("给了 onGroupAction 时可点且回调渠道 id", () => {
    const calls: [string, string][] = [];
    const host = mount(
      <PluginPanelsView
        panels={[PANEL]}
        activeId="pool"
        onPick={() => {}}
        onGroupAction={(action, channel) => { calls.push([action, channel]); }}
      />,
    );
    const button = buttonByText(host, "一键停用");
    expect(button.disabled).toBe(false);
    act(() => { button.click(); });
    // 🔴 传的必须是**渠道 id**（`qoder`），不是显示名（`Qoder 国际版`）。
    expect(calls).toEqual([["group.disable_models", "qoder"]]);
  });

  it("一键启用同理", () => {
    const calls: [string, string][] = [];
    const host = mount(
      <PluginPanelsView
        panels={[PANEL]}
        activeId="pool"
        onPick={() => {}}
        onGroupAction={(action, channel) => { calls.push([action, channel]); }}
      />,
    );
    const button = buttonByText(host, "一键启用");
    expect(button.disabled).toBe(false);
    act(() => { button.click(); });
    expect(calls).toEqual([["group.enable_models", "qoder"]]);
  });

  it("没给 onGroupAction 时禁用（契约）", () => {
    const host = mount(
      <PluginPanelsView panels={[PANEL]} activeId="pool" onPick={() => {}} />,
    );
    expect(buttonByText(host, "一键停用").disabled).toBe(true);
  });

  it("按钮不是靠 opacity 装次要（会有禁用感）", () => {
    const host = mount(
      <PluginPanelsView
        panels={[PANEL]}
        activeId="pool"
        onPick={() => {}}
        onGroupAction={() => {}}
      />,
    );
    const button = buttonByText(host, "一键停用");
    // 0.82 的透明度在深色底上就是禁用态的样子。
    expect(button.style.opacity).not.toBe("0.82");
  });
});
