"""Did the agents get worse? Compares two sets of runs of the same tasks, before and after a change.

Agents are random, so one lost run proves little. The verdict uses an exact permutation test, stratified by task:
if the change made no difference, how often would shuffling the runs between the two sets leave the candidate
with this few passes? For a single task this is Fisher's one-sided exact test.

Standard library only: the SDK uses this module without the server's dependencies.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from math import comb
from typing import Any, Literal

ALPHA = 0.05
Verdict = Literal["incomplete", "provider_errors", "no_signal", "regressed", "possible_regression", "ok"]


@dataclass(frozen=True)
class Counts:
    baseline_passed: int
    baseline_runs: int
    candidate_passed: int
    candidate_runs: int

    @property
    def delta(self) -> float:
        return self.candidate_passed / self.candidate_runs - self.baseline_passed / self.baseline_runs

    @property
    def informative(self) -> bool:
        """If every run passed, or every run failed, on both sides, no shuffle can change the counts."""
        return 0 < self.baseline_passed + self.candidate_passed < self.baseline_runs + self.candidate_runs


def p_worse(tasks: Sequence[Counts]) -> float:
    """Chance of the candidate passing this few runs or fewer if the change made no difference."""
    distribution = {0: 1.0}  # candidate passes over the tasks so far -> probability
    for t in tasks:
        passed, runs = t.baseline_passed + t.candidate_passed, t.baseline_runs + t.candidate_runs
        ways = comb(runs, t.candidate_runs)
        combined: dict[int, float] = {}
        for k in range(max(0, t.candidate_runs - (runs - passed)), min(passed, t.candidate_runs) + 1):
            p = comb(passed, k) * comb(runs - passed, t.candidate_runs - k) / ways
            for so_far, q in distribution.items():
                combined[so_far + k] = combined.get(so_far + k, 0.0) + p * q
        distribution = combined
    observed = sum(t.candidate_passed for t in tasks)
    return min(1.0, sum(p for k, p in distribution.items() if k <= observed))


def mean(values: Sequence[float | int | None]) -> float | None:
    """The mean, or None if any value is missing: a partial mean would compare unlike things."""
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known and len(known) == len(values) else None


@dataclass(frozen=True)
class Outcome:
    """One run of one task, whatever system it came from."""

    task: str
    passed: bool
    cost_usd: float | None = None
    tokens: int | None = None
    latency_ms: int | None = None
    errored: bool = False
    finished: bool = True
    id: str = ""
    causes: tuple[str, ...] = ()  # failure labels
    blocked: bool = False  # the model provider refused, so this run says nothing about the agent


def too_many_blocked(outcomes: Sequence[Outcome]) -> bool:
    """With more than half of a task's runs refused by the provider, what is left is too little to judge it by."""
    return sum(o.blocked for o in outcomes) * 2 > len(outcomes)


def _by_task(outcomes: Sequence[Outcome]) -> dict[str, list[Outcome]]:
    grouped: dict[str, list[Outcome]] = {}
    for o in outcomes:
        grouped.setdefault(o.task, []).append(o)
    return grouped


def _balanced(groups: Sequence[Sequence[float | int | None]]) -> float | None:
    """Mean of the per-task means, so sets with different repeat counts per task stay comparable."""
    return mean([mean(g) for g in groups])


def _side(outcomes: Sequence[Outcome]) -> dict[str, Any]:
    groups = list(_by_task(outcomes).values())
    return {
        "runs": len(outcomes),
        "passed": sum(o.passed for o in outcomes),
        "errors": sum(o.errored for o in outcomes),
        "mean_cost_usd": _balanced([[o.cost_usd for o in g] for g in groups]),
        "mean_tokens": _balanced([[o.tokens for o in g] for g in groups]),
        "mean_latency_ms": _balanced([[o.latency_ms for o in g] for g in groups]),
        "failures": dict(Counter(c for o in outcomes for c in o.causes).most_common()),
    }


def compare_outcomes(baseline: Sequence[Outcome], candidate: Sequence[Outcome]) -> dict[str, Any]:
    """The regression report. Raises ValueError if the two sets have no task in common.

    Runs the model provider refused are left out: counting them as failures would blame the agent for an outage.
    """
    before, after = _by_task(baseline), _by_task(candidate)
    in_both = before.keys() & after.keys()
    if not in_both:
        raise ValueError("the two suites have no task in common")
    unjudged = sorted(t for t in in_both if too_many_blocked(before[t]) or too_many_blocked(after[t]))
    blocked = [sum(o.blocked for t in in_both for o in side[t]) for side in (before, after)]
    before = {t: [o for o in before[t] if not o.blocked] for t in before}
    after = {t: [o for o in after[t] if not o.blocked] for t in after}
    shared = sorted(t for t in in_both if before[t] and after[t])

    def passes(outcomes: list[Outcome]) -> int:
        return sum(o.passed for o in outcomes)

    counts = {t: Counts(passes(before[t]), len(before[t]), passes(after[t]), len(after[t])) for t in shared}
    # Testing several tasks separately gives several chances of a false alarm, so split alpha between them.
    task_alpha = ALPHA / max(1, sum(c.informative for c in counts.values()))
    tasks = []
    for name, c in counts.items():
        p = p_worse([c])
        status = (
            "regressed" if p <= task_alpha + 1e-9 else "worse" if c.delta < 0 else "better" if c.delta > 0 else "same"
        )
        tasks.append(
            {
                "task_id": name,
                "baseline_passed": c.baseline_passed,
                "baseline_runs": c.baseline_runs,
                "candidate_passed": c.candidate_passed,
                "candidate_runs": c.candidate_runs,
                "p_value": p,
                "status": status,
            }
        )
    p_overall = p_worse(list(counts.values()))
    unfinished = [o.id for o in (*baseline, *candidate) if not o.finished]
    verdict: Verdict
    if unfinished:
        verdict = "incomplete"
    elif shared and (p_overall <= ALPHA + 1e-9 or any(t["status"] == "regressed" for t in tasks)):
        verdict = "regressed"
    elif unjudged:
        verdict = "provider_errors"
    elif not any(c.baseline_passed or c.candidate_passed for c in counts.values()):
        verdict = "no_signal"  # nothing passed before either, so nothing could have got worse
    elif any(t["status"] == "worse" for t in tasks):
        verdict = "possible_regression"
    else:
        verdict = "ok"
    return {
        "verdict": verdict,
        "p_value": p_overall,
        "tasks": tasks,
        # Totals cover shared tasks only, so an extra task on one side can't shift them.
        "baseline": _side([o for t in shared for o in before[t]]),
        "candidate": _side([o for t in shared for o in after[t]]),
        "only_in_baseline": sorted(before.keys() - after.keys()),
        "only_in_candidate": sorted(after.keys() - before.keys()),
        "unfinished_runs": unfinished,
        "blocked_runs": {"baseline": blocked[0], "candidate": blocked[1]},
        "unjudged_tasks": unjudged,
    }


OK, REGRESSED, CANNOT_TELL = 0, 1, 2

VERDICTS = {
    "ok": "No regression: no task passes less often than before.",
    "possible_regression": "Possible regression: some tasks pass less often, but it could be chance. "
    "Run both suites with a higher --repeat to find out.",
    "regressed": "Regression: the drop is larger than chance would explain.",
    "provider_errors": "No verdict: the model provider refused too many runs (rate limit, quota, outage or bad key).",
    "no_signal": "No verdict: no run passed in either suite, so a regression could not show up.",
    "incomplete": "Not finished: some runs are still queued or running.",
}


def usd(value: float | None) -> str:
    return "unknown" if value is None else f"${value:.4f}"


def cost_increase(report: dict[str, Any]) -> float | None:
    """Relative change in mean cost per run (0.25 = 25% dearer), or None if either side's cost is unknown."""
    before, after = report["baseline"]["mean_cost_usd"], report["candidate"]["mean_cost_usd"]
    if before is None or after is None:
        return None
    if before == 0:
        return 0.0 if after == 0 else float("inf")
    return float(after / before - 1)


def render(report: dict[str, Any]) -> str:
    width = max([26, *(len(t["task_id"]) + 2 for t in report["tasks"])])
    lines = [f"{'task':{width}}{'baseline':>10}{'candidate':>11}{'p':>8}  status"]
    for t in report["tasks"]:
        before = f"{t['baseline_passed']}/{t['baseline_runs']}"
        after = f"{t['candidate_passed']}/{t['candidate_runs']}"
        lines.append(f"{t['task_id']:{width}}{before:>10}{after:>11}{t['p_value']:>8.3f}  {t['status']}")
    old, new = report["baseline"], report["candidate"]
    lines += [
        "",
        f"passed         {old['passed']}/{old['runs']} -> {new['passed']}/{new['runs']}  (p = {report['p_value']:.3f})",
        f"cost per run   {usd(old['mean_cost_usd'])} -> {usd(new['mean_cost_usd'])}",
    ]
    if old["errors"] or new["errors"]:
        lines.append(f"errored runs   {old['errors']} -> {new['errors']}  (counted as not passed)")
    skipped = report.get("blocked_runs", {})  # reports stored by older versions don't have it
    if any(skipped.values()):
        lines.append(
            f"not counted    {skipped['baseline']} -> {skipped['candidate']} runs refused by the model provider"
        )
    if report.get("unjudged_tasks"):
        lines.append(f"not judged     {', '.join(report['unjudged_tasks'])}")
    for cause in sorted(old["failures"].keys() | new["failures"].keys()):
        lines.append(f"failures       {cause}: {old['failures'].get(cause, 0)} -> {new['failures'].get(cause, 0)}")
    for side in ("baseline", "candidate"):
        if report[f"only_in_{side}"]:
            lines.append(f"not compared   only in {side}: {', '.join(report[f'only_in_{side}'])}")
    return "\n".join([*lines, "", VERDICTS[report["verdict"]]])


def exit_code(report: dict[str, Any], strict: bool = False, max_cost_increase: float | None = None) -> int:
    if report["verdict"] in ("incomplete", "provider_errors", "no_signal"):
        return CANNOT_TELL
    if report["verdict"] == "regressed" or (strict and report["verdict"] == "possible_regression"):
        return REGRESSED
    if max_cost_increase is not None:
        increase = cost_increase(report)
        if increase is None:
            return CANNOT_TELL
        if increase > max_cost_increase:
            return REGRESSED
    return OK
