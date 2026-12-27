"use client";

import { useCallback, useEffect, useState } from "react";
import { apiJson } from "../lib/api";

type UsageSummary = {
  totals: { calls: number; input_tokens: number; output_tokens: number; total_tokens: number; cache_hit_tokens: number; cost_usd: number };
  by_model: Array<{ model: string; calls: number; input_tokens: number; output_tokens: number; total_tokens: number; cost_usd: number }>;
  by_day: Array<{ day: string; calls: number; input_tokens: number; output_tokens: number; total_tokens: number; cost_usd: number }>;
};

export default function UsagePanel() {
  const [usage, setUsage] = useState<UsageSummary | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      setUsage(await apiJson<UsageSummary>("/api/usage/summary"));
      setError("");
    } catch (e: any) {
      setError(e.message || String(e));
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  if (!usage) return <div className="panel">Loading usage… {error && <div className="error">{error}</div>}</div>;
  const t = usage.totals;

  return (
    <div>
      {error && <div className="panel error">{error}</div>}
      <div className="panel">
        <div className="row between">
          <h2>Token usage & cost</h2>
          <button className="btn small" onClick={load}>Refresh</button>
        </div>
        <div className="grid g3">
          <div className="card"><div className="muted">Total tokens</div><div className="stat">{t.total_tokens.toLocaleString()}</div></div>
          <div className="card"><div className="muted">Input / Output</div><div className="stat">{t.input_tokens.toLocaleString()} / {t.output_tokens.toLocaleString()}</div></div>
          <div className="card"><div className="muted">Cache hit tokens</div><div className="stat">{t.cache_hit_tokens.toLocaleString()}</div></div>
          <div className="card"><div className="muted">LLM calls</div><div className="stat">{t.calls}</div></div>
          <div className="card"><div className="muted">Estimated cost</div><div className="stat">${t.cost_usd.toFixed(4)}</div></div>
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>
          Metered at the Azure LLM proxy for every DeepSeek call (including tool-calling turns). Cost uses configurable
          per-million-token pricing (JOBHUNTER_LLM_PRICING).
        </p>
      </div>

      <div className="panel">
        <h2>By model</h2>
        {usage.by_model.length === 0 ? <p className="muted">No usage recorded yet.</p> : (
          <table>
            <thead><tr><th>Model</th><th>Calls</th><th>Input</th><th>Output</th><th>Total</th><th>Cost</th></tr></thead>
            <tbody>
              {usage.by_model.map((m) => (
                <tr key={m.model}><td className="mono">{m.model}</td><td>{m.calls}</td><td>{m.input_tokens.toLocaleString()}</td><td>{m.output_tokens.toLocaleString()}</td><td>{m.total_tokens.toLocaleString()}</td><td>${m.cost_usd.toFixed(4)}</td></tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="panel">
        <h2>By day</h2>
        {usage.by_day.length === 0 ? <p className="muted">No usage recorded yet.</p> : (
          <table>
            <thead><tr><th>Day</th><th>Calls</th><th>Input</th><th>Output</th><th>Total</th><th>Cost</th></tr></thead>
            <tbody>
              {usage.by_day.map((d) => (
                <tr key={d.day}><td>{d.day}</td><td>{d.calls}</td><td>{d.input_tokens.toLocaleString()}</td><td>{d.output_tokens.toLocaleString()}</td><td>{d.total_tokens.toLocaleString()}</td><td>${d.cost_usd.toFixed(4)}</td></tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
