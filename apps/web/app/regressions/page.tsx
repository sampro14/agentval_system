"use client";

import { useEffect, useState } from "react";
import { ComparisonReport } from "@/components/ComparisonReport";
import { Banner, Card } from "@/components/ui";
import { api, type Comparison, type Suite } from "@/lib/api";
import { fmtUsd, timeAgo } from "@/lib/format";
import { usePolling } from "@/lib/usePolling";

function SuitePicker({ id, text, value, suites, onChange }: { id: string; text: string; value: string; suites: Suite[]; onChange: (v: string) => void }) {
  return (
    <div style={{ flex: 1, minWidth: 200 }}>
      <label htmlFor={id}>{text}</label>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Choose a suite</option>
        {suites.map((s) => (
          <option key={s.name} value={s.name}>
            {s.name} ({s.model})
          </option>
        ))}
      </select>
    </div>
  );
}

export default function RegressionsPage() {
  const { data: suites, error } = usePolling(() => api.suites(), 5000);
  const [baseline, setBaseline] = useState("");
  const [candidate, setCandidate] = useState("");
  const [report, setReport] = useState<Comparison>();
  const [compareError, setCompareError] = useState<Error>();
  const finished = (name: string) => suites?.find((s) => s.name === name)?.finished;
  const before = finished(baseline);
  const after = finished(candidate);

  // Compares again as runs finish, so an open page moves from "no verdict yet" to the verdict.
  useEffect(() => {
    let cancelled = false;
    setCompareError(undefined);
    if (!baseline || !candidate || baseline === candidate) {
      setReport(undefined);
      return;
    }
    api
      .compareSuites(baseline, candidate)
      .then((next) => !cancelled && setReport(next))
      .catch((e) => {
        if (cancelled) return;
        setReport(undefined);
        setCompareError(e as Error);
      });
    return () => {
      cancelled = true;
    };
  }, [baseline, candidate, before, after]);

  return (
    <>
      <h1>Regressions</h1>
      <p className="subtitle">Run the same tasks before and after a change, then check whether the agents got worse.</p>
      {error ? <Banner tone="bad">{error.message}</Banner> : null}
      {!suites ? (
        error ? null : <span className="muted">Loading…</span>
      ) : suites.length === 0 ? (
        <Card title="No suites yet">
          <p style={{ marginTop: 0 }}>Queue one before your change and one after it. Every run spends LLM money.</p>
          <pre>
            uv run python -m agenteval.dev.regression run before --repeat 5{"\n"}
            uv run python -m agenteval.dev.regression run after --repeat 5
          </pre>
        </Card>
      ) : (
        <div className="stack">
          <Card title="Compare">
            <div className="row">
              <SuitePicker id="baseline" text="Baseline" value={baseline} suites={suites} onChange={setBaseline} />
              <SuitePicker id="candidate" text="Candidate" value={candidate} suites={suites} onChange={setCandidate} />
            </div>
            {baseline && baseline === candidate ? <p className="muted">Pick two different suites.</p> : null}
          </Card>
          {compareError ? <Banner tone="bad">{compareError.message}</Banner> : null}
          {report ? <ComparisonReport report={report} /> : null}
          <Card title="Suites">
            <table>
              <thead>
                <tr>
                  <th>Suite</th>
                  <th>Model</th>
                  <th className="num">Tasks</th>
                  <th className="num">Finished</th>
                  <th className="num">Passed</th>
                  <th className="num">Cost</th>
                  <th className="num">Started</th>
                </tr>
              </thead>
              <tbody>
                {suites.map((s) => (
                  <tr key={s.name}>
                    <td>{s.name}</td>
                    <td className="mono">{s.model}</td>
                    <td className="num">{s.tasks.length}</td>
                    <td className="num">{s.finished}/{s.runs}</td>
                    <td className="num">{s.passed}</td>
                    <td className="num">{fmtUsd(s.total_cost_usd)}</td>
                    <td className="num muted">{timeAgo(s.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
        </div>
      )}
    </>
  );
}
