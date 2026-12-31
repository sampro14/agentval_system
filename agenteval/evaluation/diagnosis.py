"""Why did this run of an agent fail? Works on any agent, from the steps it took. Standard library only.

The rules look at the run itself (errors, loops, timeouts) and then at how it differs from runs of the same case that
passed. They name the most likely cause and quote the evidence. They do not claim a confidence, because none has been
measured, and WRONG_ANSWER says plainly that the steps don't explain the failure.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, NamedTuple

from agenteval.observability.steps import Step, clip


class Call(NamedTuple):
    """One tool call, without its contents: what a saved baseline keeps."""

    name: str
    input_hash: str
    output_hash: str = ""  # empty if the result wasn't recorded

    @property
    def request(self) -> tuple[str, str]:
        return self.name, self.input_hash


LOOP_AT = 3  # the same call this many times is a loop, unless passing runs do it too
_BAD_ARGUMENTS = re.compile(
    r"TypeError|ValueError|KeyError|ValidationError|InvalidArgument|JSONDecodeError|BadRequest"
    r"|\b(400|422)\b|invalid|missing \d+ required|required (field|parameter|argument)",
    re.IGNORECASE,
)
# The model's provider turned the request down: a rate limit, quota, outage or bad key. Not something the agent did.
_PROVIDER = re.compile(
    r"RateLimit|Overloaded|ServiceUnavailable|InternalServerError|APIConnectionError|APITimeoutError|AuthenticationError"
    r"|ResourceExhausted|RESOURCE_EXHAUSTED|insufficient_quota|exceeded your current quota|\brate.limit"
    r"|(^|Error: |Error code: |status code:? )(401|429|5\d\d)\b"
)
PROVIDER_ERROR = "PROVIDER_ERROR"


@dataclass
class Diagnosis:
    category: str
    cause: str
    step: int | None = None  # 1-based position in the run's steps

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def tool_calls(steps: Sequence[Step]) -> list[Call]:
    return [Call(s.name, s.input_hash, s.output_hash) for s in steps if s.kind == "tool"]


def _find_loop(steps: Sequence[Step], passing: Sequence[Sequence[Call]]) -> Diagnosis | None:
    allowed = Counter[tuple[str, str]]()
    for calls in passing:
        allowed |= Counter(c.request for c in calls)
    seen = Counter[tuple[str, str]]()
    for i, s in enumerate(steps, start=1):
        if s.kind != "tool":
            continue
        call = (s.name, s.input_hash)
        seen[call] += 1
        if seen[call] >= LOOP_AT and seen[call] > allowed[call]:
            total = [c.request for c in tool_calls(steps)].count(call)
            return Diagnosis("LOOP", f"called {s.name} {total} times with the same arguments: {clip(s.input, 200)}", i)
    return None


def _unrecovered_tool_error(steps: Sequence[Step]) -> Diagnosis | None:
    """The first tool error that no later call to the same tool made up for."""
    for i, s in enumerate(steps, start=1):
        if s.kind != "tool" or s.error is None:
            continue
        if any(later.kind == "tool" and later.name == s.name and later.error is None for later in steps[i:]):
            continue
        if _BAD_ARGUMENTS.search(s.error):
            return Diagnosis(
                "BAD_ARGUMENTS", f"{s.name} rejected {clip(s.input, 200) or 'its arguments'}: {clip(s.error, 300)}", i
            )
        return Diagnosis("TOOL_ERROR", f"{s.name} failed: {clip(s.error, 300)}", i)
    return None


def _provider_error(steps: Sequence[Step], error: str | None) -> Diagnosis | None:
    """Only if the model call itself failed. A tool can hit a rate limit too, and that is for the agent to handle."""
    last = steps[-1] if steps else None
    if last and last.kind == "tool" and last.error and error and (last.error in error or error in last.error):
        return None
    said = last.error if last and last.kind == "llm" and last.error else error
    if said is None or not _PROVIDER.search(said):
        return None
    return Diagnosis(PROVIDER_ERROR, f"the model provider refused the request: {clip(said, 300)}", len(steps) or None)


def _changed_result(steps: Sequence[Step], passing: Sequence[Sequence[Call]]) -> Diagnosis | None:
    """The first tool that answered the same request differently than in every passing run.

    Only for tools whose answer never varied over at least two passing runs: a ticket number or a clock always does.
    """
    answers: dict[tuple[str, str], list[set[str]]] = {}
    for calls in passing:
        for request in {c.request for c in calls}:
            answers.setdefault(request, []).append({c.output_hash for c in calls if c.request == request})
    for i, s in enumerate(steps, start=1):
        if s.kind != "tool" or s.error is not None or not s.output_hash:
            continue
        runs = answers.get((s.name, s.input_hash), [])
        usual = set().union(*runs)
        if len(runs) >= 2 and len(usual) == 1 and "" not in usual and s.output_hash not in usual:
            return Diagnosis(
                "CHANGED_RESULT",
                f"{s.name} returned something no passing run got for the same request: {clip(s.output, 200)}",
                i,
            )
    return None


def divergence(steps: Sequence[Step], passing: Sequence[Sequence[Call]]) -> Diagnosis | None:
    """Where this run first differs from the passing runs: in what a tool returned, or in what the agent did.

    A changed result comes first if it happened first, since what the agent did next may only be a reaction to it.
    """
    result, action = _changed_result(steps, passing), _different_action(steps, passing)
    if result and action:
        # A run that stopped early differs only after its last step.
        return result if action.category == "MISSING_TOOL" or (result.step or 0) < (action.step or 0) else action
    return result or action


def _different_action(steps: Sequence[Step], passing: Sequence[Sequence[Call]]) -> Diagnosis | None:
    """Where this run's tool calls first differ from the passing run it most resembles."""
    if not passing:
        return None
    calls = tool_calls(steps)
    names = [c.name for c in calls]
    position = [i for i, s in enumerate(steps, start=1) if s.kind == "tool"]
    references = [[c.name for c in p] for p in passing]

    def shared(reference: list[str]) -> int:
        return next(
            (i for i, (a, b) in enumerate(zip(names, reference, strict=False)) if a != b),
            min(len(names), len(reference)),
        )

    if names not in references:
        reference = max(references, key=shared)
        at = shared(reference)
        if at == len(names):
            after = f"after {names[-1]}" if names else "without calling any tool"
            return Diagnosis(
                "MISSING_TOOL", f"stopped {after}; passing runs go on to call {reference[at]}", len(steps) or None
            )
        if at == len(reference):
            return Diagnosis("WRONG_TOOL", f"called {names[at]}, which passing runs don't at this point", position[at])
        return Diagnosis("WRONG_TOOL", f"called {names[at]} where passing runs call {reference[at]}", position[at])

    # Same tools: compare arguments, but only where the passing runs all agree. Free text differs every time.
    same = [p for p, reference in zip(passing, references, strict=True) if reference == names]
    for i, call in enumerate(calls):
        expected = {p[i].request for p in same}
        if len(same) >= 2 and len(expected) == 1 and call.request not in expected:
            step = steps[position[i] - 1]
            return Diagnosis(
                "BAD_ARGUMENTS",
                f"called {call.name} with arguments no passing run used: {clip(step.input, 200) or '(not recorded)'}",
                position[i],
            )
    return None


def inspect_trace(steps: Sequence[Step], error: str | None) -> Diagnosis | None:
    """For a trace with no check: only problems visible in the trace itself. None if there are none.

    A trace can't show that an answer was wrong, so None means "nothing went visibly wrong", not "correct".
    """
    if error is not None:
        return diagnose(steps, error=error)
    return _find_loop(steps, []) or _unrecovered_tool_error(steps)


def diagnose(
    steps: Sequence[Step],
    *,
    error: str | None = None,
    timed_out: bool = False,
    in_flight: Sequence[str] = (),
    no_output: bool = False,
    message: str = "",
    must_call: Sequence[str] = (),
    must_not_call: Sequence[str] = (),
    passing: Sequence[Sequence[Call]] = (),
) -> Diagnosis:
    """The likely cause of a failed run.

    `error` is what the agent raised, `in_flight` the tools still running at a timeout, `message` what the check
    said, and `passing` the tool calls of runs of the same case that passed.
    """
    if not timed_out and (refused := _provider_error(steps, error)):
        return refused
    for i, s in enumerate(steps, start=1):
        if s.kind == "tool" and s.name in must_not_call:
            return Diagnosis("FORBIDDEN_TOOL", f"called {s.name}, which this case must not do: {clip(s.input, 200)}", i)
    if loop := _find_loop(steps, passing):
        return loop
    if timed_out:
        waiting = (
            f"while waiting for {', '.join(in_flight)}"
            if in_flight
            else "and no recorded tool was running, so it was waiting for the model or in its own code"
        )
        return Diagnosis("TIMEOUT", f"did not finish in time, {waiting}", len(steps) or None)
    if steps and steps[-1].kind == "llm" and steps[-1].error is not None:
        return Diagnosis("MODEL_ERROR", f"the LLM call failed: {clip(steps[-1].error, 300)}", len(steps))
    if found := _unrecovered_tool_error(steps):
        return found
    if error is not None:
        return Diagnosis("AGENT_ERROR", f"the agent raised {clip(error, 300)}", len(steps) or None)
    if found := divergence(steps, passing):
        return found
    called = {c.name for c in tool_calls(steps)}
    if missing := [name for name in must_call if name not in called]:
        return Diagnosis("MISSING_TOOL", f"never called {', '.join(missing)}", None)
    if no_output:
        return Diagnosis("NO_OUTPUT", "the agent returned nothing", len(steps) or None)
    detail = f" ({clip(message, 300)})" if message else ""
    return Diagnosis("WRONG_ANSWER", f"the result failed its check and the recorded steps don't show why{detail}", None)
