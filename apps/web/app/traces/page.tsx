"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { AgentSteps, Cause } from "@/components/AgentSteps";
import { TeamState } from "@/components/TeamState";
import { Banner, Card, Metric } from "@/components/ui";
import { API_URL, teamApi } from "@/lib/api";
import { fmtMs, fmtNumber, fmtUsd, timeAgo } from "@/lib/format";
import { useTeam } from "@/lib/useTeam";

function List() {
  const { data: traces, error } = useTeam("traces", teamApi.traces);
  if (!traces) return <TeamState error={error} />;
  if (!traces.length) {
    return (
      <Card title="Send traces from your agent">
        <p style={{ marginTop: 0 }}>
          If your agent already uses OpenTelemetry, point it here with an API key from the <Link href="/team">Team</Link>{" "}
          page. Traces from the last 7 days show up on this page.
        </p>
        <pre>{`export OTEL_EXPORTER_OTLP_ENDPOINT=${API_URL}\nexport OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf\nexport OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20aek_..."`}</pre>
      </Card>
    );
  }
  return (
    <Card>
      <table>
        <thead>
          <tr>
            <th>Trace</th>
            <th>Problem</th>
            <th className="num">LLM / tool calls</th>
            <th className="num">Time</th>
            <th className="num">Cost</th>
            <th className="num">When</th>
          </tr>
        </thead>
        <tbody>
          {traces.map((t) => (
            <tr key={t.trace_id}>
              <td>
                <Link href={`/traces?id=${t.trace_id}`}>{t.name}</Link>
                <div className="muted">{t.service}</div>
              </td>
              <td>{t.problem ? <Cause failure={t.problem} /> : <span className="muted">none visible</span>}</td>
              <td className="num">
                {t.llm_calls} / {t.tool_calls}
              </td>
              <td className="num">{fmtMs(t.latency_ms)}</td>
              <td className="num">{fmtUsd(t.cost_usd)}</td>
              <td className="num muted">{timeAgo(t.started_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function Detail({ id }: { id: string }) {
  const { data: trace, error } = useTeam(id, () => teamApi.trace(id));
  if (!trace) return <TeamState error={error} />;
  return (
    <div className="stack">
      <Link href="/traces">← All traces</Link>
      <h1>{trace.name}</h1>
      {trace.problem ? (
        <Banner tone="bad">
          <Cause failure={trace.problem} />
        </Banner>
      ) : null}
      <Card>
        <div className="metrics">
          <Metric label="time" value={fmtMs(trace.latency_ms)} />
          <Metric label="tokens" value={fmtNumber(trace.tokens)} />
          <Metric label="cost (list price)" value={fmtUsd(trace.cost_usd)} />
          <Metric label="service" value={trace.service} />
        </div>
      </Card>
      <AgentSteps steps={trace.steps} failure={trace.problem} />
    </div>
  );
}

function Traces() {
  const id = useSearchParams().get("id");
  if (id) return <Detail id={id} />;
  return (
    <>
      <h1>Traces</h1>
      <p className="subtitle">
        What your agents did in production. A trace can show errors and loops, but not whether an answer was right: use an
        evaluation for that.
      </p>
      <List />
    </>
  );
}

export default function TracesPage() {
  return (
    <Suspense>
      <Traces />
    </Suspense>
  );
}
