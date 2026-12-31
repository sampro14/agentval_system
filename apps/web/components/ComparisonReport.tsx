import { Banner, Card } from "@/components/ui";
import type { Comparison } from "@/lib/api";
import { fmtMs, fmtNumber, fmtUsd } from "@/lib/format";

const VERDICT: Record<Comparison["verdict"], { tone: "bad" | "warn" | "info"; text: string }> = {
  regressed: { tone: "bad", text: "Regression: the drop is larger than chance would explain." },
  possible_regression: {
    tone: "warn",
    text: "Possible regression: some tasks pass less often, but it could be chance. Run both suites with more repeats to find out.",
  },
  ok: { tone: "info", text: "No regression: no task passes less often than before." },
  provider_errors: { tone: "warn", text: "No verdict: the model provider refused too many runs (rate limit, quota, outage or bad key)." },
  no_signal: { tone: "warn", text: "No verdict: no run passed in either suite, so a regression could not show up." },
  incomplete: { tone: "info", text: "Some runs are still queued or running, so there is no verdict yet." },
};

const TASK_BADGE = { regressed: "bad", worse: "warn", same: "neutral", better: "ok" };

/** Pass rates per task before and after, the verdict, and what changed in cost and causes. */
export function ComparisonReport({ report }: { report: Comparison }) {
  const { baseline, candidate } = report;
  const causes = [...new Set([...Object.keys(baseline.failures), ...Object.keys(candidate.failures)])].sort();
  const rows: [string, string, string][] = [
    ["Runs passed", `${baseline.passed}/${baseline.runs}`, `${candidate.passed}/${candidate.runs}`],
    ["Runs that errored (counted as not passed)", fmtNumber(baseline.errors), fmtNumber(candidate.errors)],
    ["Cost per run", fmtUsd(baseline.mean_cost_usd), fmtUsd(candidate.mean_cost_usd)],
    ["Agent time per run", fmtMs(baseline.mean_latency_ms && Math.round(baseline.mean_latency_ms)), fmtMs(candidate.mean_latency_ms && Math.round(candidate.mean_latency_ms))],
    ...causes.map((c): [string, string, string] => [`Failures: ${c}`, fmtNumber(baseline.failures[c] ?? 0), fmtNumber(candidate.failures[c] ?? 0)]),
  ];
  const skipped = [...report.only_in_baseline, ...report.only_in_candidate];
  return (
    <div className="stack">
      <Banner tone={VERDICT[report.verdict].tone}>{VERDICT[report.verdict].text}</Banner>
      <Card title="Tasks">
        <table>
          <thead>
            <tr>
              <th>Task</th>
              <th className="num">Baseline</th>
              <th className="num">Candidate</th>
              <th className="num" title="Chance of a drop this large if nothing had changed">p</th>
              <th>Change</th>
            </tr>
          </thead>
          <tbody>
            {report.tasks.map((t) => (
              <tr key={t.task_id}>
                <td>{t.task_id}</td>
                <td className="num">{t.baseline_passed}/{t.baseline_runs}</td>
                <td className="num">{t.candidate_passed}/{t.candidate_runs}</td>
                <td className="num">{t.p_value.toFixed(3)}</td>
                <td><span className={`badge ${TASK_BADGE[t.status]}`}>{t.status}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
        {skipped.length ? <p className="muted">Not compared, because only one suite ran them: {skipped.join(", ")}</p> : null}
      </Card>
      <Card title="Overall">
        <table>
          <thead>
            <tr>
              <th />
              <th className="num">Baseline</th>
              <th className="num">Candidate</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([name, before, after]) => (
              <tr key={name}>
                <td>{name}</td>
                <td className="num">{before}</td>
                <td className="num">{after}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  );
}
