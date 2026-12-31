"""Compares two suites of AgentEval's own runs. The statistics live in comparison.py."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agenteval.evaluation.comparison import Counts, Outcome, Verdict, compare_outcomes, p_worse
from agenteval.evaluation.costs import FINISHED, is_solved
from agenteval.storage.models import Failure, Run

__all__ = ["Counts", "Verdict", "compare", "p_worse"]


def compare(
    baseline: list[Run], candidate: list[Run], acceptance: Mapping[str, float], failures: Sequence[Failure] = ()
) -> dict[str, Any]:
    """The regression report. Raises ValueError if the suites have no task in common."""

    def outcome(run: Run) -> Outcome:
        return Outcome(
            task=run.task_id or "",
            passed=is_solved(run, acceptance.get(run.id)),
            cost_usd=run.total_cost,
            tokens=run.total_tokens,
            latency_ms=run.total_latency_ms,
            errored=run.status == "error",
            finished=run.status in FINISHED,
            id=run.id,
            causes=tuple(f"{f.category} → {f.stage}" for f in failures if f.run_id == run.id),
        )

    return compare_outcomes([outcome(r) for r in baseline], [outcome(r) for r in candidate])
