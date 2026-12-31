"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { AgentSteps, Cause } from "@/components/AgentSteps";
import { ComparisonReport } from "@/components/ComparisonReport";
import { TeamState } from "@/components/TeamState";
import { Banner, Card, Metric, Tick } from "@/components/ui";
import { API_URL, teamApi, type Eval, type EvalResult } from "@/lib/api";
import { fmtMs, fmtNumber, fmtUsd, timeAgo } from "@/lib/format";
import { useTeam } from "@/lib/useTeam";

const VERDICT_BADGE: Record<NonNullable<Eval["verdict"]>, [string, string]> = {
  ok: ["ok", "no regression"],
  regressed: ["bad", "regressed"],
  possible_regression: ["warn", "possible regression"],
  provider_errors: ["warn", "provider refused"],
  no_signal: ["warn", "nothing passed"],
  incomplete: ["neutral", "incomplete"],
};

function Verdict({ run }: { run: Eval }) {
  if (run.is_baseline) return <span className="badge info">baseline</span>;
  if (!run.verdict) return <span className="muted">not compared</span>;
  const [tone, text] = VERDICT_BADGE[run.verdict];
  return <span className={`badge ${tone}`}>{text}</span>;
}

function History() {
  const { data: evals, error } = useTeam("evals", teamApi.evals);
  if (!evals) return <TeamState error={error} />;
  if (!evals.length) {
    return (
      <Card title="Send your first evaluation">
        <p style={{ marginTop: 0 }}>
          Create an API key on the <Link href="/team">Team</Link> page, then run your evaluation file with these set:
        </p>
        <pre>{`export AGENTEVAL_URL=${API_URL}\nexport AGENTEVAL_API_KEY=aek_...\nagenteval run evals.py`}</pre>
      </Card>
    );
  }
  return (
    <Card>
      <table>
        <thead>
          <tr>
            <th>Evaluation</th>
            <th>Result</th>
            <th className="num">Passed</th>
            <th className="num">Cost</th>
            <th>Commit</th>
            <th className="num">When</th>
          </tr>
        </thead>
        <tbody>
          {evals.map((run) => (
            <tr key={run.id}>
              <td>
                <Link href={`/evals?id=${run.id}`}>{run.suite}</Link>
              </td>
              <td>
                <Verdict run={run} />
              </td>
              <td className="num">
                {run.passed}/{run.runs}
              </td>
              <td className="num">{fmtUsd(run.cost_usd)}</td>
              <td className="mono">{run.git_sha?.slice(0, 7) ?? "–"}</td>
              <td className="num muted">{timeAgo(run.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function Attempt({ result }: { result: EvalResult }) {
  return (
    <details>
      <summary>
        <Tick ok={result.passed} /> Run {result.attempt}{" "}
        <span className="muted">
          {fmtMs(result.latency_ms)} · {fmtUsd(result.cost_usd)}
        </span>{" "}
        {result.failure ? <Cause failure={result.failure} /> : null}
      </summary>
      <div className="stack" style={{ margin: "10px 0 16px" }}>
        {result.message || result.error ? <Banner tone="bad">{result.error ?? result.message}</Banner> : null}
        <div>
          <div className="muted">Output</div>
          <pre>{result.output || "(nothing)"}</pre>
        </div>
        <AgentSteps steps={result.steps} failure={result.failure} />
      </div>
    </details>
  );
}

function Detail({ id }: { id: string }) {
  const { data: run, error, reload } = useTeam(id, () => teamApi.eval(id));
  const [saveError, setSaveError] = useState("");
  if (!run) return <TeamState error={error} />;
  const cases = new Map<string, EvalResult[]>();
  for (const r of run.results) cases.set(r.case, [...(cases.get(r.case) ?? []), r]);
  const makeBaseline = () =>
    teamApi
      .setBaseline(id)
      .then(reload)
      .catch((e) => setSaveError((e as Error).message));
  return (
    <div className="stack">
      <Link href="/evals">← All evaluations</Link>
      <div className="row">
        <h1 style={{ margin: 0 }}>{run.suite}</h1>
        <Verdict run={run} />
        {run.is_baseline ? null : (
          <button type="button" onClick={makeBaseline}>
            Compare later runs with this one
          </button>
        )}
      </div>
      {saveError ? <Banner tone="bad">{saveError}</Banner> : null}
      <Card>
        <div className="metrics">
          <Metric label="runs passed" value={`${fmtNumber(run.passed)}/${fmtNumber(run.runs)}`} />
          <Metric label="total cost (list price)" value={fmtUsd(run.cost_usd)} />
          <Metric label="commit" value={run.git_sha?.slice(0, 7) ?? "–"} />
        </div>
      </Card>
      {run.comparison ? <ComparisonReport report={run.comparison} /> : null}
      {[...cases].map(([name, results]) => (
        <Card key={name} title={`${name} (${results.filter((r) => r.passed).length}/${results.length} passed)`}>
          <div className="stack">
            {results.map((r) => (
              <Attempt key={r.attempt} result={r} />
            ))}
          </div>
        </Card>
      ))}
    </div>
  );
}

function Evals() {
  const id = useSearchParams().get("id");
  if (id) return <Detail id={id} />;
  return (
    <>
      <h1>Evaluations</h1>
      <p className="subtitle">Every evaluation your team has run, compared with its baseline.</p>
      <History />
    </>
  );
}

export default function EvalsPage() {
  return (
    <Suspense>
      <Evals />
    </Suspense>
  );
}
