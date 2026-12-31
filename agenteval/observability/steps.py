"""The steps an agent took: LLM calls and tool calls, in one shape whatever recorded them.

Steps come from the SDK's own `@tool` and `record_llm`, or from OpenTelemetry spans that follow the GenAI
conventions (gen_ai.*) or OpenInference (llm.*, tool.*). Standard library only.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from typing import Any, Literal

from agenteval.llm.pricing import call_cost

Kind = Literal["llm", "tool", "other"]
MAX_TEXT = 2000  # inputs and outputs are kept for reading, not for replaying

LLM_OPERATIONS = {"chat", "text_completion", "generate_content", "realtime_inference", "embeddings"}


@dataclass
class Step:
    kind: Kind
    name: str
    start_ns: int = 0
    latency_ms: int = 0
    error: str | None = None  # None means the step worked
    input: str = ""
    input_hash: str = ""  # of the full input, since `input` may be cut short
    output: str = ""
    output_hash: str = ""
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    span_id: str | None = None
    parent_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Step:
        return cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})


def as_text(value: Any) -> str:
    """A stable, readable form of any value. Dict order doesn't matter, so equal arguments give equal text."""
    if value is None:
        return ""
    if isinstance(value, str):
        try:  # arguments often arrive as JSON text; normalise it so spacing and key order don't matter
            value = json.loads(value)
        except ValueError:
            return str(value)
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=repr)
    except (TypeError, ValueError):
        return repr(value)


def clip(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else f"{text[:limit]}… ({len(text):,} characters)"


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]


def _first(attributes: Mapping[str, Any], *names: str) -> Any:
    return next((attributes[n] for n in names if attributes.get(n) is not None), None)


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def step_from_span(
    name: str,
    attributes: Mapping[str, Any],
    *,
    start_ns: int,
    end_ns: int,
    error: str | None = None,
    span_id: str | None = None,
    parent_id: str | None = None,
    prices: Mapping[str, tuple[float, float]] | None = None,
) -> Step:
    """Read one OpenTelemetry span. Spans that are neither an LLM nor a tool call come back as kind "other"."""
    operation = str(_first(attributes, "gen_ai.operation.name") or "")
    span_kind = str(_first(attributes, "openinference.span.kind") or "").upper()
    model = _first(attributes, "gen_ai.response.model", "gen_ai.request.model", "llm.model_name")
    kind: Kind = "other"
    if operation == "execute_tool" or span_kind == "TOOL":
        kind = "tool"
    elif operation in LLM_OPERATIONS or span_kind in ("LLM", "EMBEDDING"):
        kind = "llm"
    step = Step(kind, name, start_ns=start_ns, latency_ms=max(0, (end_ns - start_ns) // 1_000_000), error=error)
    step.span_id, step.parent_id = span_id, parent_id
    if kind == "tool":
        step.name = str(_first(attributes, "gen_ai.tool.name", "tool.name") or name)
        given = as_text(_first(attributes, "gen_ai.tool.call.arguments", "input.value", "tool.parameters"))
        result = as_text(_first(attributes, "gen_ai.tool.call.result", "output.value"))
        step.output, step.output_hash = clip(result), text_hash(result) if result else ""
    else:
        given = as_text(_first(attributes, "gen_ai.input.messages", "input.value"))
        step.output = clip(as_text(_first(attributes, "gen_ai.output.messages", "output.value")))
    step.input, step.input_hash = clip(given), text_hash(given)
    if kind == "llm":
        step.model = str(model) if model else None
        step.input_tokens = _count(
            _first(attributes, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens", "llm.token_count.prompt")
        )
        step.output_tokens = _count(
            _first(
                attributes,
                "gen_ai.usage.output_tokens",
                "gen_ai.usage.completion_tokens",
                "llm.token_count.completion",
            )
        )
        if step.model:
            at = datetime.fromtimestamp(start_ns / 1e9, timezone.utc)
            step.cost_usd = call_cost(step.model, step.input_tokens, step.output_tokens, at, prices)
    return step


def arrange(steps: Sequence[Step]) -> list[Step]:
    """LLM and tool steps in the order they started, without duplicates.

    A framework and the provider library it calls are often both instrumented, so one LLM call shows up as an LLM
    span inside another. Counting both would double the tokens and cost; only the outer one is kept.
    """
    by_id = {s.span_id: s for s in steps if s.span_id}

    def nested(step: Step) -> bool:
        seen, parent = set(), step.parent_id
        while parent in by_id and parent not in seen:
            seen.add(parent)
            above = by_id[parent]
            if above.kind == step.kind and (step.kind == "llm" or above.name == step.name):
                return True
            if above.kind == "tool":  # a tool may call an LLM of its own; that is a separate call
                return False
            parent = above.parent_id
        return False

    return sorted((s for s in steps if s.kind != "other" and not nested(s)), key=lambda s: s.start_ns)


def total_cost(steps: Sequence[Step]) -> float | None:
    """None if no LLM call was seen, or if any of them has no known price: unknown must not look like free."""
    costs = [s.cost_usd for s in steps if s.kind == "llm"]
    return sum(c or 0.0 for c in costs) if costs and None not in costs else None


def total_tokens(steps: Sequence[Step]) -> int | None:
    calls = [s for s in steps if s.kind == "llm"]
    return sum(s.input_tokens + s.output_tokens for s in calls) if calls else None
