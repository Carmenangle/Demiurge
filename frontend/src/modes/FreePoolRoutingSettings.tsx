import { useState } from "react";
import type { FreePoolRoutingPolicy, pluginApi } from "../api/plugins";

const strategies = [
  { value: "round_robin", label: "轮询", help: "同优先级的可用账号轮流接收请求。" },
  { value: "weighted_round_robin", label: "加权轮询", help: "同优先级内，权重越高的账号分到的请求越多。" },
  { value: "fill_first", label: "优先填满", help: "持续使用同层的固定首选账号，首选不可用时换号。" },
] as const;

const retryFields = [
  { key: "retries", label: "额外重试轮数", min: 0, max: 5 },
  { key: "max_credentials", label: "每次请求尝试凭据数（0 为全部）", min: 0, max: 100 },
  { key: "max_retry_wait", label: "两轮之间最多等待（秒）", min: 0, max: 60 },
] as const;

type Props = {
  request: ReturnType<typeof pluginApi>["freePoolRoutingPolicy"];
  onSaving: (busy: boolean) => void;
};

function numberValue(value: number) {
  return Number.isNaN(value) ? "" : value;
}

export function FreePoolRoutingSettings({ request, onSaving }: Props) {
  const [policy, setPolicy] = useState<FreePoolRoutingPolicy>();
  const [accounts, setAccounts] = useState<NonNullable<Awaited<ReturnType<Props["request"]>>["accounts"]>>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  function update(patch: Partial<FreePoolRoutingPolicy>) {
    setPolicy((current) => current && { ...current, ...patch });
    setSaved(false);
  }

  async function loadOrSave(next?: FreePoolRoutingPolicy) {
    setBusy(true);
    setError("");
    setSaved(false);
    if (next) onSaving(true);
    try {
      const response = await request(next);
      if (!response.ok || !response.policy) throw new Error(response.reason || "读取网关策略失败");
      setPolicy(response.policy);
      setAccounts(response.accounts ?? []);
      setSaved(Boolean(next));
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
      if (next) onSaving(false);
    }
  }

  return (
    <details className="freepool-routing image-model-card" onToggle={(event) => {
      if (event.currentTarget.open && !policy && !busy && !error) void loadOrSave();
    }}>
      <summary>网关策略</summary>
      {!policy && busy && <p role="status">加载网关策略…</p>}
      {error && <p role="alert">{error}</p>}
      {!policy && error && <button type="button" className="btn" onClick={() => void loadOrSave()}>重新读取</button>}
      {policy && <form onSubmit={(event) => {
        event.preventDefault();
        if (!busy) void loadOrSave(policy);
      }}>
        <fieldset disabled={busy}>
          <div className="freepool-routing-choices" role="group" aria-label="选号策略">
            {strategies.map(({ value, label }) =>
              <button type="button" className="btn" key={value}
                aria-pressed={policy.strategy === value} onClick={() => update({ strategy: value })}>{label}</button>,
            )}
          </div>
          <p className="field-hint">{strategies.find(({ value }) => value === policy.strategy)?.help}</p>
          {policy.strategy === "weighted_round_robin" && accounts.map((account) => (
            <label className="freepool-routing-field" key={account.id}>
              <span>{account.name || account.id} · {account.channel}</span>
              <input type="number" min={1} max={100} required
                value={numberValue(policy.weights[account.id] ?? 1)}
                onChange={(event) => update({ weights: {
                  ...policy.weights, [account.id]: event.currentTarget.valueAsNumber,
                } })} />
            </label>
          ))}
          <label className="freepool-routing-field">
            <span>会话粘性</span>
            <input type="checkbox" checked={policy.sticky}
              onChange={(event) => update({ sticky: event.currentTarget.checked })} />
          </label>
          {policy.sticky && <label className="freepool-routing-field">
            <span>会话有效期（秒）</span>
            <input type="number" min={60} max={86400} required value={numberValue(policy.session_ttl)}
              onChange={(event) => update({ session_ttl: event.currentTarget.valueAsNumber })} />
          </label>}
          <details className="freepool-routing-failover">
            <summary>故障转移与冷却</summary>
            {retryFields.map(({ key, label, min, max }) => (
              <label className="freepool-routing-field" key={key}>
                <span>{label}</span>
                <input type="number" min={min} max={max} required value={numberValue(policy[key])}
                  onChange={(event) => update({ [key]: event.currentTarget.valueAsNumber })} />
              </label>
            ))}
            <label className="freepool-routing-field">
              <span>关闭瞬时错误冷却</span>
              <input type="checkbox" checked={policy.transient_cooldown === -1}
                onChange={(event) => update({ transient_cooldown: event.currentTarget.checked ? -1 : 0 })} />
            </label>
            {policy.transient_cooldown !== -1 && <label className="freepool-routing-field">
              <span>瞬时错误冷却（秒，0 为默认 60）</span>
              <input type="number" min={0} max={3600} required value={numberValue(policy.transient_cooldown)}
                onChange={(event) => update({ transient_cooldown: event.currentTarget.valueAsNumber })} />
            </label>}
            <p className="field-hint">凭据失效和上游限流仍按各自规则冷却。</p>
          </details>
          <button type="submit" className="btn">{busy ? "保存中…" : "保存网关策略"}</button>
          {saved && <span className="field-hint" role="status"> 已保存</span>}
        </fieldset>
      </form>}
    </details>
  );
}
