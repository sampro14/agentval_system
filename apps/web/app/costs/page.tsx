"use client";

import { useEffect, useState } from "react";
import { Banner, Card, Metric } from "@/components/ui";
import { api, type CostBucket, type Costs } from "@/lib/api";
import { fmtNumber, fmtUsd, label } from "@/lib/format";

const WINDOWS = [7, 30, 90];

function Breakdown({ title, unit, rows }: { title: string; unit: string; rows: CostBucket[] }) {
  return (
    <Card title={title}>
      <table>
        <thead>
          <tr>
            <th />
            <th className="num">{unit}</th>
            <th className="num">Tokens</th>
            <th className="num">Cost</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.name}>
              <td>{row.name}</td>
              <td className="num">{fmtNumber(row.count)}</td>
              <td className="num">{fmtNumber(row.tokens)}</td>
              <td className="num">
                {row.unpriced === row.count ? "unknown" : fmtUsd(row.cost_usd)}
                {row.unpriced > 0 && row.unpriced < row.count ? (
                  <div className="muted">{row.unpriced} not priced</div>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

export default function CostsPage() {
  const [days, setDays] = useState(30);
  const [costs, setCosts] = useState<Costs>();
  const [error, setError] = useState<Error>();

  useEffect(() => {
    let cancelled = false;
    api
      .costs(days)
      .then((next) => {
        if (cancelled) return;
        setCosts(next);
        setError(undefined);
      })
      .catch((e) => !cancelled && setError(e as Error));
    return () => {
      cancelled = true;
    };
  }, [days]);

  return (
    <>
      <h1>Costs</h1>
      <p className="subtitle">
        Estimated LLM spend on finished runs, at list price. Cached-input discounts and calls that failed or timed out
        are not counted.
      </p>
      <div className="row" style={{ marginBottom: 16 }}>
        {WINDOWS.map((n) => (
          <button key={n} type="button" className={n === days ? "primary" : ""} aria-pressed={n === days} onClick={() => setDays(n)}>
            Last {n} days
          </button>
        ))}
      </div>
      {error ? <Banner tone="bad">{error.message}</Banner> : null}
      {!costs ? (
        error ? null : <span className="muted">Loading…</span>
      ) : costs.runs === 0 ? (
        <span className="muted">No finished runs in this period.</span>
      ) : (
        <div className="stack">
          {costs.unpriced_runs ? (
            <Banner tone="warn">
              {costs.unpriced_runs} of {costs.runs} runs have no known cost and are left out of the totals. They finished
              before costs were tracked, or used a model with no price (set one with AGENTEVAL_PRICES).
            </Banner>
          ) : null}
          <Card>
            <div className="metrics">
              <Metric label="total spend" value={costs.unpriced_runs === costs.runs ? "unknown" : fmtUsd(costs.total_cost_usd)} />
              <Metric label="per solved task, failed runs included" value={fmtUsd(costs.cost_per_solved_usd)} />
              <Metric label="finished runs" value={fmtNumber(costs.runs)} />
            </div>
          </Card>
          <Breakdown title="By agent" unit="Steps" rows={costs.by_agent.map((r) => ({ ...r, name: label(r.name) }))} />
          <Breakdown title="By model" unit="Runs" rows={costs.by_model} />
          <Breakdown title="By task" unit="Runs" rows={costs.by_task} />
          <Breakdown title="By day (UTC)" unit="Runs" rows={costs.by_day} />
        </div>
      )}
    </>
  );
}
