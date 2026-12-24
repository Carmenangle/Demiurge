// @vitest-environment jsdom
import { renderToStaticMarkup } from "react-dom/server";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { pluginApi, type FreePoolRoutingPolicy } from "../api/plugins";
import { FreePoolRoutingSettings } from "./FreePoolRoutingSettings";
import { LoginPopup } from "./LoginPopup";
import { poolActionReceipt } from "../lib/poolActionReceipt";

afterEach(() => vi.unstubAllGlobals());

describe("手机账号池来源", () => {
  it("全失败和已领都保留原始结果，不兜底成没有账号", () => {
    expect(poolActionReceipt({ refreshed: 0, failed: 1, results: [
      { kind: "failed", ok: false, message: "上游拒绝续期" },
    ] }, "refresh")).toBe("续期 0 · 跳过 0 · 失败 1（上游拒绝续期）");
    expect(poolActionReceipt({ claimed: 0, skipped: 1, results: [
      { kind: "already", ok: true, message: "今天已领取" },
    ] }, "claim")).toBe("领取 0 · 跳过 1 · 失败 0（今天已领取）");
  });

  it("同一领取按钮不会在手机和电脑间误发", async () => {
    const fetch = vi.fn(async () => Response.json({ ok: true }));
    vi.stubGlobal("fetch", fetch);
    await pluginApi("local").claimPluginQuota("freepool", "buddy");
    await pluginApi("pc").claimPluginQuota("freepool", "buddy");
    await pluginApi("local").refreshPluginCredential("freepool", "", "trae");
    expect(fetch.mock.calls.map((call: unknown[]) => call[0])).toEqual([
      expect.stringMatching(/\/api\/mobile\/local-freepool\/providers\/freepool\/claim-quota$/),
      expect.stringMatching(/\/api\/mobile\/pc-freepool\/providers\/freepool\/claim-quota$/),
      expect.stringMatching(/\/api\/mobile\/local-freepool\/providers\/freepool\/refresh-credentials$/),
    ]);
  });

  it.each([undefined, "local", "pc"] as const)("网关策略从当前来源载入并保存（%s）", async (source) => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    const policy: FreePoolRoutingPolicy = {
      strategy: "round_robin", sticky: false, session_ttl: 3600, retries: 0,
      max_credentials: 3, max_retry_wait: 15, transient_cooldown: 60, weights: {},
    };
    const fetch = vi.fn(async (_url: unknown, init?: RequestInit) => {
      const { policy: updated } = JSON.parse(String(init?.body));
      return Response.json({ ok: true, policy: updated || policy, accounts: [{ id: "a", name: "测试账号", channel: "TRAE" }] });
    });
    vi.stubGlobal("fetch", fetch);
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    try {
      await act(async () => root.render(<FreePoolRoutingSettings
        request={pluginApi(source).freePoolRoutingPolicy} onSaving={() => {}} />));
      const details = host.querySelector("details")!;
      await act(async () => {
        details.open = true;
        details.dispatchEvent(new Event("toggle"));
      });
      expect(host.querySelector('[aria-pressed="true"]')?.textContent).toBe("轮询");
      const weighted = Array.from(host.querySelectorAll("button")).find((button) => button.textContent === "加权轮询")!;
      act(() => weighted.click());
      expect(host.textContent).toContain("测试账号");
      await act(async () => host.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
      expect(host.querySelector('[role="status"]')?.textContent).toContain("已保存");
      const prefix = source ? `mobile/${source}-freepool` : "plugins";
      expect(fetch.mock.calls.map(([path]) => String(path))).toEqual(
        Array(2).fill(expect.stringContaining(`/api/${prefix}/providers/freepool/routing-policy`)),
      );
      expect(JSON.parse(String(fetch.mock.calls[1][1]?.body)).policy.strategy).toBe("weighted_round_robin");
    } finally {
      act(() => root.unmount());
      host.remove();
    }
  });

  it("手机登录用主动点击的同源入口，不直接把 WebView 导航到外站", () => {
    const markup = renderToStaticMarkup(<LoginPopup externalOnTap
      url="https://account.minimax.cn/device?code=example" state="pending"
      onClose={() => {}} onCopy={() => {}} />);
    const doc = document.createElement("div");
    doc.innerHTML = markup;
    const target = new URL(doc.querySelector("a")!.getAttribute("href")!, "http://localhost");
    expect(target.pathname).toBe("/open-pool-login");
    expect(target.searchParams.get("url")).toBe("https://account.minimax.cn/device?code=example");
  });
});
