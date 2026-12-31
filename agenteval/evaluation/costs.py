"""Where the money went: LLM spend by day, model, task and agent, and what a solved task costs."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Any

from agenteval.storage.models import AgentEvent, Run

FINISHED = ("succeeded", "recovered", "failed", "error")


def is_solved(run: Run, acceptance: float | None) -> bool:
    """The hidden acceptance test decides when there is one; otherwise the run's own final score does."""
    return (run.final_score if acceptance is None else acceptance) == 1.0


@dataclass
class Bucket:
    name: str
    cost_usd: float = 0.0
    tokens: int = 0
    count: int = 0  # runs, or steps when grouped by agent
    unpriced: int = 0  # of those, how many have no known cost and so are missing from cost_usd

    def add(self, cost: float | None, tokens: int) -> None:
        self.count += 1
        self.tokens += tokens
        if cost is None:
            self.unpriced += 1
        else:
            self.cost_usd += cost


def _group(rows: Iterable[tuple[str, float | None, int]]) -> list[Bucket]:
    buckets: dict[str, Bucket] = {}
    for name, cost, tokens in rows:
        buckets.setdefault(name, Bucket(name)).add(cost, tokens)
    return sorted(buckets.values(), key=lambda b: (-b.cost_usd, b.name))


def summarize_costs(runs: list[Run], events: list[AgentEvent], acceptance: Mapping[str, float]) -> dict[str, Any]:
    runs = [r for r in runs if r.status in FINISHED]
    priced = [r for r in runs if r.total_cost is not None]
    total = sum(r.total_cost or 0.0 for r in priced)
    solved = sum(is_solved(r, acceptance.get(r.id)) for r in priced)

    def by(key: Callable[[Run], str]) -> list[Bucket]:
        return _group((key(r), r.total_cost, r.total_tokens or 0) for r in runs)

    run_ids = {r.id for r in runs}
    calls: dict[str, list[tuple[str, float | None, int]]] = defaultdict(list)
    for e in events:
        usage = e.token_usage
        if e.run_id in run_ids and usage.get("llm_calls"):
            calls[e.agent_name].append((e.agent_name, usage.get("cost_usd"), usage["input"] + usage["output"]))
    return {
        "total_cost_usd": total,
        "runs": len(runs),
        "unpriced_runs": len(runs) - len(priced),
        "solved_runs": solved,
        # Failed runs are paid for too, so they count toward what each solved task really cost.
        "cost_per_solved_usd": total / solved if solved else None,
        "by_day": sorted(
            by(lambda r: r.created_at.replace(tzinfo=r.created_at.tzinfo or UTC).astimezone(UTC).date().isoformat()),
            key=lambda b: b.name,
        ),
        "by_model": by(lambda r: r.model or "unknown"),
        "by_task": by(lambda r: r.task_id or "(free text)"),
        "by_agent": _group(row for rows in calls.values() for row in rows),
    }
