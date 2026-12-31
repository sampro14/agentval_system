import { Chip } from "@/components/ui";
import type { AgentStep, Diagnosis } from "@/lib/api";
import { fmtMs, fmtNumber, fmtUsd } from "@/lib/format";

/** An agent's LLM and tool calls in order. The step the diagnosis points at starts open. */
export function AgentSteps({ steps, failure }: { steps: AgentStep[]; failure: Diagnosis | null }) {
  if (!steps.length) return <p className="muted">No steps were recorded.</p>;
  return (
    <div className="stack">
      {steps.map((s, i) => {
        const blamed = failure?.step === i + 1;
        return (
          <details key={i} className="step" open={blamed}>
            <summary>
              <span className="seq">{i + 1}</span>
              <span className="title">{s.name}</span>
              <Chip>{s.kind === "llm" ? "LLM" : "tool"}</Chip>
              {s.error ? <span className="badge bad">error</span> : null}
              {blamed ? <span className="badge warn">likely cause</span> : null}
              <span className="facts">
                {fmtMs(s.latency_ms)}
                {s.kind === "llm" ? ` · ${fmtNumber(s.input_tokens + s.output_tokens)} tokens · ${fmtUsd(s.cost_usd)}` : ""}
              </span>
            </summary>
            <div className="step-body">
              {s.error ? <pre>{s.error}</pre> : null}
              <div className="muted">Input</div>
              <pre>{s.input || "(not recorded)"}</pre>
              <div className="muted">Output</div>
              <pre>{s.output || "(not recorded)"}</pre>
            </div>
          </details>
        );
      })}
    </div>
  );
}

export function Cause({ failure }: { failure: Diagnosis }) {
  return (
    <span>
      <span className="badge bad">{failure.category.toLowerCase().replaceAll("_", " ")}</span>{" "}
      {failure.step ? `Step ${failure.step}: ` : ""}
      {failure.cause}
    </span>
  );
}
