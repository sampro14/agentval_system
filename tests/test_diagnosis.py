"""Planted faults: each test breaks a run in one known way and checks that the diagnosis names it."""

from __future__ import annotations

import pytest

from agenteval.evaluation.diagnosis import diagnose, inspect_trace, tool_calls
from agenteval.observability.steps import Step, arrange, step_from_span, text_hash, total_cost, total_tokens


def call(name: str, args: str = "{}", error: str | None = None) -> Step:
    return Step("tool", name, input=args, input_hash=text_hash(args), error=error)


LLM = Step("llm", "m")
GOOD = [LLM, call("lookup", '{"id": 1}'), LLM, call("refund", '{"id": 1}')]
PASSING = [tool_calls(GOOD), tool_calls(GOOD)]


@pytest.mark.parametrize(
    ("steps", "options", "category", "step", "says"),
    [
        (
            [LLM, call("lookup", '{"id": 1}'), LLM, call("escalate")],
            {},
            "WRONG_TOOL",
            4,
            "where passing runs call refund",
        ),
        ([LLM, call("lookup", '{"id": 1}'), LLM], {}, "MISSING_TOOL", 3, "go on to call refund"),
        ([LLM], {}, "MISSING_TOOL", 1, "without calling any tool"),
        ([*GOOD, call("escalate")], {}, "WRONG_TOOL", 5, "escalate"),
        ([LLM, call("lookup", '{"id": 9}'), LLM, call("refund", '{"id": 1}')], {}, "BAD_ARGUMENTS", 2, '{"id": 9}'),
        ([call("lookup", "{}", "TypeError: missing 1 required argument")], {}, "BAD_ARGUMENTS", 1, "rejected"),
        ([call("lookup", "{}", "ConnectionError: refused")], {}, "TOOL_ERROR", 1, "refused"),
        ([call("search")] * 5, {}, "LOOP", 3, "5 times"),
        ([call("search")] * 5, {"timed_out": True, "error": "x"}, "LOOP", 3, "5 times"),
        ([LLM], {"timed_out": True, "error": "x", "in_flight": ["search"]}, "TIMEOUT", 1, "waiting for search"),
        ([Step("llm", "m", error="429 rate limited")], {"error": "RateLimit"}, "PROVIDER_ERROR", 1, "429"),
        (GOOD, {"error": "IndexError: x"}, "AGENT_ERROR", 4, "IndexError"),
        (GOOD, {"no_output": True}, "NO_OUTPUT", 4, "nothing"),
        (GOOD, {"message": "wrong total"}, "WRONG_ANSWER", None, "wrong total"),
    ],
)
def test_planted_faults(steps: list[Step], options: dict, category: str, step: int | None, says: str) -> None:
    found = diagnose(steps, passing=PASSING, **options)
    assert (found.category, found.step) == (category, step)
    assert says in found.cause


def test_a_tool_error_the_agent_recovered_from_is_not_blamed() -> None:
    steps = [LLM, call("lookup", '{"id": 1}', "TimeoutError"), call("lookup", '{"id": 1}'), call("refund", '{"id": 1}')]
    assert diagnose(steps, passing=PASSING).category != "TOOL_ERROR"


def test_repeating_a_call_is_not_a_loop_if_passing_runs_do_it_too() -> None:
    polling = [call("poll")] * 4
    assert diagnose(polling, passing=[tool_calls(polling)]).category == "WRONG_ANSWER"


def test_arguments_are_not_blamed_when_passing_runs_differ_among_themselves() -> None:
    passing = [tool_calls([call("search", "a")]), tool_calls([call("search", "b")])]
    assert diagnose([call("search", "c")], passing=passing).category == "WRONG_ANSWER"


def test_a_missing_tool_is_reported_without_any_passing_run() -> None:
    assert diagnose([LLM], must_call=["refund"]).cause == "never called refund"


def test_a_clean_trace_has_no_problem() -> None:
    assert inspect_trace(GOOD, None) is None
    assert inspect_trace([call("search")] * 3, None).category == "LOOP"  # type: ignore[union-attr]


# --- reading spans -------------------------------------------------------------------------------

BOTH = [
    {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "claude-opus-5",
        "gen_ai.usage.input_tokens": 1000,
        "gen_ai.usage.output_tokens": 100,
    },
    {
        "openinference.span.kind": "LLM",
        "llm.model_name": "claude-opus-5",
        "llm.token_count.prompt": 1000,
        "llm.token_count.completion": 100,
    },
]


@pytest.mark.parametrize("attributes", BOTH)
def test_llm_spans_from_either_convention(attributes: dict) -> None:
    step = step_from_span("x", attributes, start_ns=1_000_000_000, end_ns=1_250_000_000)
    assert (step.kind, step.latency_ms, step.input_tokens, step.output_tokens) == ("llm", 250, 1000, 100)
    assert step.cost_usd == pytest.approx(0.0075)


def test_tool_arguments_compare_equal_whatever_their_format() -> None:
    def tool(attributes: dict) -> Step:
        return step_from_span("x", attributes, start_ns=1, end_ns=2)

    a = tool(
        {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "t",
            "gen_ai.tool.call.arguments": {"b": 1, "a": 2},
        }
    )
    b = tool({"openinference.span.kind": "TOOL", "tool.name": "t", "input.value": '{"a":2,  "b":1}'})
    assert tool_calls([a]) == tool_calls([b])


def test_an_llm_call_instrumented_twice_is_counted_once() -> None:
    def span(id: str, parent: str | None, attributes: dict) -> Step:
        return step_from_span("s", attributes, start_ns=int(id), end_ns=9, span_id=id, parent_id=parent)

    tool = {"gen_ai.operation.name": "execute_tool"}
    steps = arrange(
        [
            span("3", "2", BOTH[0]),  # the provider library, inside...
            span("2", "1", {}),
            span("1", None, BOTH[1]),  # ...the framework's own span for the same call
            span("4", None, tool),
            span("5", "4", BOTH[0]),  # but an LLM call made by a tool is a call of its own
        ]
    )
    assert [s.span_id for s in steps] == ["1", "4", "5"]
    assert total_tokens(steps) == 2200


def test_unknown_cost_is_not_free() -> None:
    assert total_cost([call("t")]) is None
    assert total_cost([Step("llm", "m", cost_usd=1.0), Step("llm", "mystery")]) is None


@pytest.mark.parametrize(
    "error",
    [
        "RateLimitError: Error code: 429 - {'error': {'message': 'Rate limit reached'}}",
        "ClientError: 429 RESOURCE_EXHAUSTED. {'error': {'code': 429}}",
        "ServerError: 503 UNAVAILABLE. This model is currently experiencing high demand",
        "OverloadedError: Error code: 529",
        "AuthenticationError: Error code: 401 - bad key",
        "APIConnectionError: Connection error.",
    ],
)
def test_the_providers_errors_are_not_the_agents(error: str) -> None:
    assert diagnose([], error=error).category == "PROVIDER_ERROR"
    assert diagnose([call("search", "a")], error=error).category == "PROVIDER_ERROR"


@pytest.mark.parametrize(
    "error", ["ValueError: order 429 not found", "NotFoundError: Error code: 404 - no such model", "KeyError: 'total'"]
)
def test_the_agents_own_errors_stay_its_own(error: str) -> None:
    assert diagnose([], error=error).category == "AGENT_ERROR"


def test_a_rate_limit_inside_a_tool_is_the_agents_to_handle() -> None:
    error = "RateLimitError: Error code: 429"
    assert diagnose([Step("tool", "search", error=error)], error=error).category == "TOOL_ERROR"


def test_a_forbidden_call_is_named() -> None:
    found = diagnose([call("lookup", "a"), call("refund", "b")], must_not_call=["refund"])
    assert (found.category, found.step) == ("FORBIDDEN_TOOL", 2)


def lookup(result: str, order: str = "1") -> Step:
    return Step("tool", "lookup", input_hash=order, output=result, output_hash=result)


def test_a_tool_that_answers_differently_is_blamed_before_the_agents_reaction() -> None:
    passing = [tool_calls([lookup("shipped"), call("refund", "a")])] * 2
    for reaction in ([], [call("escalate", "a")], [call("refund", "a")]):
        found = diagnose([lookup("loading"), *reaction], passing=passing)
        assert (found.category, found.step) == ("CHANGED_RESULT", 1)
        assert "loading" in found.cause
    # The agent went wrong first, and only then did a tool answer differently.
    assert diagnose([call("escalate", "a"), lookup("loading")], passing=passing).category == "WRONG_TOOL"


def test_a_result_that_always_varies_is_not_blamed() -> None:
    passing = [tool_calls([lookup("ticket 1")]), tool_calls([lookup("ticket 2")])]
    assert diagnose([lookup("ticket 3")], passing=passing).category == "WRONG_ANSWER"
    once = [tool_calls([lookup("shipped")])]
    assert diagnose([lookup("loading")], passing=once).category == "WRONG_ANSWER"
    other = [tool_calls([lookup("shipped", order="2")])] * 2
    assert diagnose([lookup("loading")], passing=other).category != "CHANGED_RESULT"
