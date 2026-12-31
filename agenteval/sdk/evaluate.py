"""Run an agent on your cases, several times each, and find out what broke, why, and what it costs."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agenteval.evaluation.comparison import Outcome, compare_outcomes, render, too_many_blocked, usd
from agenteval.evaluation.diagnosis import PROVIDER_ERROR, Call, diagnose, tool_calls
from agenteval.observability.steps import Step, as_text, clip, total_cost, total_tokens
from agenteval.sdk.recorder import Recorder, current, otel_root

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
UNSET: Any = object()


@dataclass(frozen=True)
class Case:
    """One thing the agent must get right. Give at least one of: expected, check, check_steps, must_call, must_not_call.

    `check` gets the agent's output; `check_steps` gets the list of steps it took. Either passes by returning
    something truthy, and fails by returning something falsy or raising (an `assert` message is kept).
    """

    input: Any
    check: Callable[[Any], Any] | None = None
    expected: Any = UNSET
    check_steps: Callable[[list[Step]], Any] | None = None
    must_call: Sequence[str] = ()  # names of tools that must be called, and work, at least once
    must_not_call: Sequence[str] = ()  # not even a failed attempt
    name: str = ""

    def __post_init__(self) -> None:
        for names in ("must_call", "must_not_call"):
            if isinstance(getattr(self, names), str):
                object.__setattr__(self, names, (getattr(self, names),))
        if not self.name:
            object.__setattr__(self, "name", " ".join(as_text(self.input).split())[:60] or "(empty input)")
        if not (self.check or self.check_steps or self.must_call or self.must_not_call or self.expected is not UNSET):
            raise ValueError(
                f"case {self.name!r} checks nothing: give it expected, check, check_steps, must_call or must_not_call"
            )


@dataclass
class Result:
    case: str
    attempt: int
    passed: bool
    message: str  # why the check failed
    error: str | None  # what the agent raised, or that it timed out
    output: str
    latency_ms: int
    steps: list[Step]
    timed_out: bool = False
    in_flight: list[str] = field(default_factory=list)
    no_output: bool = False
    failure: dict[str, Any] | None = None

    @property
    def blocked(self) -> bool:
        """The model provider refused, so this run says nothing about the agent."""
        return bool(self.failure and self.failure["category"] == PROVIDER_ERROR)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case": self.case,
            "attempt": self.attempt,
            "passed": self.passed,
            "message": self.message,
            "error": self.error,
            "output": self.output,
            "latency_ms": self.latency_ms,
            "cost_usd": total_cost(self.steps),
            "tokens": total_tokens(self.steps),
            "failure": self.failure,
            "steps": [s.to_dict() for s in self.steps],
        }

    def slim(self) -> dict[str, Any]:
        """What a saved baseline needs. Leaves out inputs, outputs and arguments, since baselines get committed."""
        full = self.to_dict()
        kept = {k: full[k] for k in ("case", "attempt", "passed", "latency_ms", "cost_usd", "tokens")}
        label = {"category": self.failure["category"]} if self.failure else None
        return {**kept, "errored": self.error is not None, "failure": label, "calls": tool_calls(self.steps)}


def outcome_of(result: dict[str, Any]) -> Outcome:
    failure = result.get("failure")
    return Outcome(
        task=result["case"],
        passed=result["passed"],
        cost_usd=result.get("cost_usd"),
        tokens=result.get("tokens"),
        latency_ms=result.get("latency_ms"),
        errored=bool(result.get("errored") or result.get("error")),
        causes=(failure["category"],) if failure else (),
        blocked=bool(failure and failure["category"] == PROVIDER_ERROR),
    )


@dataclass
class Report:
    name: str
    results: list[Result]
    created_at: str
    git_sha: str | None = None
    comparison: dict[str, Any] | None = None  # against the saved baseline; None if there isn't one
    baseline_problem: str = ""  # why a saved baseline could not be compared

    @property
    def pass_rate(self) -> float:
        """Of the runs the model provider didn't refuse."""
        counted = [r for r in self.results if not r.blocked]
        return sum(r.passed for r in counted) / len(counted) if counted else 0.0

    @property
    def unjudged(self) -> list[str]:
        """Cases where the model provider refused most of the runs."""
        return [n for n, runs in self.cases().items() if too_many_blocked([outcome_of(r.to_dict()) for r in runs])]

    def cases(self) -> dict[str, list[Result]]:
        grouped: dict[str, list[Result]] = {}
        for r in self.results:
            grouped.setdefault(r.case, []).append(r)
        return grouped

    def causes(self) -> list[tuple[str, int, int, dict[str, Any]]]:
        """For each case that failed: its name, failed runs, how many share the top cause, and that cause."""
        rows = []
        for name, runs in self.cases().items():
            failed = [r.failure for r in runs if r.failure]
            if failed:
                category, count = Counter(f["category"] for f in failed).most_common(1)[0]
                rows.append((name, len(failed), count, next(f for f in failed if f["category"] == category)))
        return rows

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "created_at": self.created_at,
            "git_sha": self.git_sha,
            "results": [r.to_dict() for r in self.results],
        }

    def text(self) -> str:
        if self.comparison:
            body = render(self.comparison)
        else:
            width = max(26, *(len(c) + 2 for c in self.cases()))
            body = "\n".join(
                f"{name:{width}}{sum(r.passed for r in runs)}/{len(runs)} passed"
                + (f", {blocked} refused by the model provider" if (blocked := sum(r.blocked for r in runs)) else "")
                for name, runs in self.cases().items()
            )
            costs = [total_cost(r.steps) for r in self.results]
            known = [c for c in costs if c is not None]
            if len(known) == len(costs):
                body += f"\n\ncost per run   {usd(sum(known) / len(known))}"
            body += "\n\n" + (self.baseline_problem or "No baseline to compare with yet.")
        lines = [f"== {self.name} ==", body]
        if causes := self.causes():
            lines += ["", "Why runs failed:"]
            for name, failed, count, cause in causes:
                where = f"step {cause['step']}: " if cause["step"] else ""
                lines.append(f"  {name}: {cause['category']} ({count} of {failed} failed runs)")
                lines.append(f"      {where}{' '.join(cause['cause'].split())}")
        return "\n".join(lines)

    def markdown(self) -> str:
        """The report for a pull request or a job summary."""
        verdicts = {
            "ok": "✅ No regression",
            "regressed": "❌ Regression",
            "possible_regression": "⚠️ Possible regression, could be chance",
            "provider_errors": "⚠️ No verdict: the model provider refused too many runs",
            "incomplete": "⚠️ Not finished",
            "no_signal": "⚠️ No verdict: nothing passed before or after",
            None: "ℹ️ No baseline to compare with",
        }
        c = self.comparison
        lines = [f"### AgentEval: {_md(self.name)}", "", f"**{verdicts[c['verdict'] if c else None]}**", ""]
        if c:
            lines += ["| Case | Baseline | Now | Change |", "|---|---:|---:|---|"]
            lines += [
                f"| {_md(t['task_id'])} | {t['baseline_passed']}/{t['baseline_runs']} "
                f"| {t['candidate_passed']}/{t['candidate_runs']} | {t['status']} |"
                for t in c["tasks"]
            ]
            lines += [
                "",
                f"Cost per run: {usd(c['baseline']['mean_cost_usd'])} → {usd(c['candidate']['mean_cost_usd'])}",
            ]
            if c["blocked_runs"]["candidate"]:
                lines += ["", f"Not counted: {c['blocked_runs']['candidate']} runs the model provider refused"]
            for side, label in (("only_in_baseline", "baseline"), ("only_in_candidate", "this run")):
                if c[side]:
                    lines += ["", f"Not compared, only in the {label}: {', '.join(_md(n) for n in c[side])}"]
        else:
            lines += ["| Case | Passed |", "|---|---:|"]
            lines += [f"| {_md(n)} | {sum(r.passed for r in runs)}/{len(runs)} |" for n, runs in self.cases().items()]
            if self.baseline_problem:
                lines += ["", _md(self.baseline_problem)]
        if causes := self.causes():
            lines += ["", "**Why runs failed**", ""]
            for name, failed, count, cause in causes:
                where = f"step {cause['step']}: " if cause["step"] else ""
                lines.append(
                    f"- **{_md(name)}**: `{cause['category']}` in {count} of {failed} failed runs. "
                    f"{_md(where + cause['cause'])}"
                )
        return "\n".join(lines) + "\n"


def _md(text: str) -> str:
    """Agent output ends up in this text, so it must not break the table, add markup or ping anyone."""
    flat = " ".join(text.split())
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", flat).replace("@", "@\u200b")


# --- running -------------------------------------------------------------------------------------


def _check(case: Case, output: Any, steps: list[Step]) -> str | None:
    """None if the output passes, else what was wrong."""
    called = {s.name for s in steps if s.kind == "tool"}
    worked = {s.name for s in steps if s.kind == "tool" and s.error is None}
    if missing := [name for name in case.must_call if name not in called]:
        return f"never called {', '.join(missing)}"
    if failed := [name for name in case.must_call if name not in worked]:  # trying to pay is not paying
        return f"called {', '.join(failed)}, but it never worked"
    if forbidden := [name for name in case.must_not_call if name in called]:
        return f"called {', '.join(forbidden)}, which it must not"

    def equals_expected(value: Any) -> bool:
        assert value == case.expected, (
            f"expected {clip(as_text(case.expected), 200)}, got {clip(as_text(value), 200) or 'nothing'}"
        )
        return True

    checks: list[tuple[str, Callable[[Any], Any] | None, Any]] = [
        ("expected", None if case.expected is UNSET else equals_expected, output),
        ("check", case.check, output),
        ("check_steps", case.check_steps, steps),
    ]
    for label, fn, value in checks:
        if fn is None:
            continue
        try:
            if not fn(value):
                return f"{label} returned a falsy value"
        except AssertionError as exc:
            return str(exc) or f"{label} assertion failed"
        except Exception as exc:
            return f"{label} raised {type(exc).__name__}: {exc}"
    return None


def _run_once(agent: Callable[[Any], Any], case: Case, attempt: int, timeout: float) -> Result:
    recorder = Recorder()
    box: dict[str, Any] = {}

    def work() -> None:
        current.set(recorder)
        try:
            with otel_root(recorder):
                output = agent(case.input)
                if inspect.isawaitable(output):

                    async def wait() -> Any:
                        return await output

                    output = asyncio.run(wait())
                box["output"] = output
        except BaseException as exc:  # including SystemExit: an agent must not be able to end the evaluation
            box["error"] = f"{type(exc).__name__}: {exc}"

    # Its own thread, because a stuck agent can't be stopped, only left behind. Daemon, so it can't block exit.
    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True)
    start = time.perf_counter()
    thread.start()
    thread.join(timeout)
    latency = int((time.perf_counter() - start) * 1000)
    timed_out = thread.is_alive()
    steps, in_flight = recorder.snapshot()
    error = f"no result after {timeout:g} s" if timed_out else box.get("error")
    output = None if timed_out else box.get("output")
    message = "" if error else _check(case, output, steps)
    return Result(
        case=case.name,
        attempt=attempt,
        passed=error is None and message is None,
        message=message or "",
        error=error,
        output=clip(as_text(output)),
        latency_ms=latency,
        steps=steps,
        timed_out=timed_out,
        in_flight=in_flight,
        no_output=output is None or output == "",
    )


def _explain(results: list[Result], cases: Sequence[Case], baseline: dict[str, Any] | None) -> None:
    by_name = {c.name: c for c in cases}
    passing: dict[str, list[list[Call]]] = {}
    for r in results:
        if r.passed:
            passing.setdefault(r.case, []).append(tool_calls(r.steps))
    for old in (baseline or {}).get("results", []):
        if old["passed"]:
            passing.setdefault(old["case"], []).append([Call(*c) for c in old.get("calls", [])])
    for r in results:
        if not r.passed:
            r.failure = diagnose(
                r.steps,
                error=r.error,
                timed_out=r.timed_out,
                in_flight=r.in_flight,
                no_output=r.no_output,
                message=r.message,
                must_call=by_name[r.case].must_call,
                must_not_call=by_name[r.case].must_not_call,
                passing=passing.get(r.case, []),
            ).to_dict()


# --- files ---------------------------------------------------------------------------------------


def home() -> Path:
    return Path(os.environ.get("AGENTEVAL_DIR", ".agenteval"))


def baseline_path(name: str) -> Path:
    return home() / "baselines" / f"{name}.json"


def _write(path: Path, data: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def baseline_problem(report: Report) -> str:
    """Why these results can't serve as a baseline, or an empty string if they can."""
    if report.unjudged:
        return f"the model provider refused most runs of {', '.join(report.unjudged)}"
    if not any(r.passed for r in report.results):
        return "no run passed, so a baseline could never show a regression"
    return ""


def save_baseline(report: Report) -> Path:
    data = {**report.to_dict(), "results": [r.slim() for r in report.results]}
    return _write(baseline_path(report.name), data)


def _save_run(report: Report) -> None:
    _write(home() / "runs" / f"{report.name}.json", report.to_dict())
    ignore = home() / ".gitignore"
    if not ignore.exists():  # full runs hold agent inputs and outputs; baselines don't and are meant to be committed
        ignore.write_text("runs/\n", encoding="utf-8")


def _load_baseline(name: str) -> dict[str, Any] | None:
    path = baseline_path(name)
    if not path.exists():
        return None
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        for r in data["results"]:
            outcome_of(r)
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{path} is not a valid baseline ({exc!r}). Delete it and save a new one.") from None
    return data


def _git_sha() -> str | None:
    if sha := os.environ.get("GITHUB_SHA"):
        return sha
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip()


def upload(report: Report, url: str, key: str) -> str:
    """Send the full report to an AgentEval server. Returns the new evaluation's id."""
    request = urllib.request.Request(
        f"{url.rstrip('/')}/api/v1/evals",
        data=json.dumps(report.to_dict()).encode(),
        headers={"content-type": "application/json", "authorization": f"Bearer {key}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return str(json.load(response)["id"])


# --- the entry point -----------------------------------------------------------------------------

finished_reports: list[Report] = []  # what `agenteval run` reads after running a file


def evaluate(
    agent: Callable[[Any], Any],
    cases: Sequence[Case],
    *,
    name: str = "agent",
    repeat: int = 3,
    timeout: float = 120,
    concurrency: int = 1,
) -> Report:
    """Run `agent` on every case `repeat` times, print a report, and compare it with the saved baseline.

    `agent` takes a case's input and returns its output; it can be async. `name` identifies this evaluation from one
    run to the next. Raise `concurrency` only if the agent can safely run several times at once.

    The full result is written to .agenteval/runs/. It is also sent to an AgentEval server, but only if both
    AGENTEVAL_URL and AGENTEVAL_API_KEY are set.
    """
    if not NAME.fullmatch(name):
        raise ValueError(f"name {name!r} may only use letters, digits, '.', '_' and '-' (64 at most)")
    if not cases:
        raise ValueError("there are no cases to run")
    if repeat < 1 or concurrency < 1 or timeout <= 0:
        raise ValueError("repeat, concurrency and timeout must be positive")
    if twice := [n for n, count in Counter(c.name for c in cases).items() if count > 1]:
        raise ValueError(f"two cases are called {twice[0]!r}: give them different names")
    baseline = _load_baseline(name)

    # Round by round, so a provider slowing down mid-way affects every case alike.
    jobs = [(case, attempt) for attempt in range(1, repeat + 1) for case in cases]
    with ThreadPoolExecutor(concurrency) as pool:
        results = list(pool.map(lambda job: _run_once(agent, job[0], job[1], timeout), jobs))
    _explain(results, cases, baseline)

    report = Report(name, results, datetime.now(timezone.utc).isoformat(timespec="seconds"), _git_sha())
    if baseline:
        try:
            report.comparison = compare_outcomes(
                [outcome_of(r) for r in baseline["results"]], [outcome_of(r.to_dict()) for r in results]
            )
        except ValueError:
            report.baseline_problem = "The saved baseline has none of these cases, so there is nothing to compare."
    _save_run(report)
    finished_reports.append(report)
    print(report.text(), flush=True)

    url, key = os.environ.get("AGENTEVAL_URL"), os.environ.get("AGENTEVAL_API_KEY")
    if url and key:
        try:
            print(f"Uploaded to {url} as {upload(report, url, key)}")
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            print(f"Could not upload to {url}: {exc}", file=sys.stderr)  # the local result still stands
    return report
