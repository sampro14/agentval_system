from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import agenteval
from agenteval import Case, evaluate
from agenteval.sdk.cli import main
from agenteval.sdk.evaluate import baseline_path, save_baseline


@agenteval.tool
def lookup(order: str) -> str:
    return f"order {order}"


def good(message: Any) -> str:
    agenteval.record_llm("claude-opus-5", 1000, 100)
    return lookup(str(message))


def test_records_steps_cost_and_output() -> None:
    report = evaluate(good, [Case("7", expected="order 7")], repeat=2)
    assert report.pass_rate == 1
    result = report.results[0].to_dict()
    assert [(s["kind"], s["name"]) for s in result["steps"]] == [("llm", "claude-opus-5"), ("tool", "lookup")]
    assert (result["steps"][1]["input"], result["steps"][1]["output"]) == ('{"order": "7"}', "order 7")
    assert result["cost_usd"] == pytest.approx(0.0075)
    assert result["tokens"] == 1100


def test_tools_work_normally_outside_an_evaluation() -> None:
    assert lookup("1") == "order 1"
    agenteval.record_llm("m", 1, 1)


async def test_async_agents_and_tools_even_from_inside_an_event_loop() -> None:
    @agenteval.tool
    async def slow_lookup(order: str) -> str:
        await asyncio.sleep(0)
        return order

    async def agent(message: str) -> str:
        return await slow_lookup(message)

    report = evaluate(agent, [Case("a", expected="a", must_call="slow_lookup")], repeat=1)
    assert report.pass_rate == 1


def test_parallel_runs_keep_their_steps_apart() -> None:
    def agent(message: str) -> str:
        time.sleep(0.01)
        return lookup(message)

    cases = [Case(str(i), check=lambda out: True) for i in range(8)]
    report = evaluate(agent, cases, repeat=2, concurrency=8)
    for r in report.results:
        assert [s.input for s in r.steps] == [f'{{"order": "{r.case}"}}']


def test_a_stuck_agent_times_out_and_the_rest_still_run() -> None:
    release = threading.Event()

    @agenteval.tool
    def hang() -> None:
        release.wait(30)

    def agent(message: str) -> str:
        if message == "stuck":
            hang()
        return message

    report = evaluate(agent, [Case("stuck", expected="stuck"), Case("fine", expected="fine")], repeat=1, timeout=0.2)
    release.set()
    stuck, fine = report.results
    assert fine.passed and not stuck.passed
    assert stuck.failure and stuck.failure["category"] == "TIMEOUT" and "hang" in stuck.failure["cause"]


@pytest.mark.parametrize("problem", [ValueError("boom"), SystemExit(1)])
def test_an_agent_that_raises_or_exits_is_a_failed_run(problem: BaseException) -> None:
    def agent(message: str) -> str:
        raise problem

    result = evaluate(agent, [Case("x", expected="x")], repeat=1).results[0]
    assert not result.passed and result.failure and result.failure["category"] == "AGENT_ERROR"


def test_checks_can_return_false_assert_or_crash() -> None:
    def asserts(out: str) -> bool:
        assert out == "no", "wanted no"
        return True

    cases = [
        Case(1, name="falsy", check=lambda out: False),
        Case(1, name="assert", check=asserts),
        Case(1, name="crash", check=lambda out: out.missing),
        Case(1, name="steps", check_steps=lambda steps: len(steps) > 5),
        Case(1, name="expected", expected="nope"),
        Case(1, name="tool", must_call=["refund"]),
    ]
    messages = {r.case: r.message for r in evaluate(good, cases, repeat=1).results}
    assert messages["assert"].startswith("wanted no")  # pytest adds detail to asserts
    assert "AttributeError" in messages["crash"]
    assert messages["expected"] == "expected nope, got order 1"
    assert messages["tool"] == "never called refund"
    assert all(messages.values())


def test_mistakes_in_the_setup_are_refused() -> None:
    ok = Case("a", expected="a")
    with pytest.raises(ValueError, match="checks nothing"):
        Case("a")
    with pytest.raises(ValueError, match="two cases"):
        evaluate(good, [ok, ok])
    with pytest.raises(ValueError, match="name"):
        evaluate(good, [ok], name="../../etc/passwd")
    with pytest.raises(ValueError, match="no cases"):
        evaluate(good, [])


def test_expected_none_is_a_real_expectation() -> None:
    assert evaluate(lambda _: None, [Case("a", expected=None)], repeat=1).pass_rate == 1


def test_a_regression_is_found_and_explained_from_the_baseline_alone() -> None:
    cases = [Case("7", expected="order 7")]
    save_baseline(evaluate(good, cases, repeat=5))
    report = evaluate(lambda _: "sorry", cases, repeat=5)
    assert report.comparison and report.comparison["verdict"] == "regressed"
    assert "go on to call lookup" in report.text()
    assert "❌ Regression" in report.markdown()


def test_a_committed_baseline_holds_no_agent_data() -> None:
    save_baseline(evaluate(good, [Case("secret-id", expected="order secret-id", name="case")], repeat=1))
    assert "secret-id" not in baseline_path("agent").read_text()
    assert Path(".agenteval/.gitignore").read_text() == "runs/\n"


def test_markdown_from_agent_output_cannot_inject_markup() -> None:
    def agent(_: str) -> str:
        raise ValueError("a | b\n# <img src=x> @team [x](http://evil)")

    text = evaluate(agent, [Case("x", expected="x")], repeat=1).markdown()
    assert "<img" not in text.replace("\\<", "") and "@team" not in text and "\n# " not in text and "\\[x\\]" in text


# --- the command ---------------------------------------------------------------------------------

FILE = """
import agenteval, os
agenteval.evaluate(lambda m: os.environ["ANSWER"], [agenteval.Case("q", expected="yes")], repeat=5)
"""


def test_command_exit_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    Path("evals.py").write_text(FILE)
    monkeypatch.setenv("ANSWER", "yes")
    assert main(["run", "evals.py"]) == 0
    assert main(["run", "evals.py", "--require-baseline"]) == 2
    assert main(["run", "evals.py", "--save-baseline"]) == 0
    assert main(["run", "evals.py", "--require-baseline"]) == 0
    assert main(["run", "evals.py", "--max-cost-increase", "0.2"]) == 2  # no LLM call recorded, so cost is unknown
    monkeypatch.setenv("ANSWER", "no")
    assert main(["run", "evals.py", "--markdown", "out.md"]) == 1
    assert "Regression" in Path("out.md").read_text()
    baseline_path("agent").unlink()
    assert main(["run", "evals.py", "--min-pass-rate", "0.9"]) == 1


@pytest.mark.parametrize("source", ["1 / 0", "x = 1", "import sys; sys.exit(3)"])
def test_a_broken_or_empty_file_cannot_pass(source: str) -> None:
    Path("evals.py").write_text(source)
    assert main(["run", "evals.py"]) == 2
    assert main(["run", "missing.py"]) == 2


def test_a_damaged_baseline_is_reported_not_ignored() -> None:
    baseline_path("agent").parent.mkdir(parents=True)
    baseline_path("agent").write_text(json.dumps({"results": [{"case": "q"}]}))
    with pytest.raises(ValueError, match="not a valid baseline"):
        evaluate(good, [Case("q", expected="q")])


def test_the_sdk_needs_nothing_but_the_standard_library() -> None:
    code = (
        "import sys, agenteval, agenteval.sdk.cli\n"
        "agenteval.evaluate(lambda m: m, [agenteval.Case('a', expected='a')], repeat=1)\n"
        "outside = {m.split('.')[0] for m in sys.modules} - set(sys.stdlib_module_names) - {'agenteval', '__main__'}\n"
        "bad = outside & {'pydantic', 'sqlalchemy', 'fastapi', 'langgraph', 'httpx', 'anthropic', 'dotenv', 'redis'}\n"
        "sys.exit(str(bad) if bad else 0)"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


# --- OpenTelemetry in-process --------------------------------------------------------------------


def test_reads_the_agents_own_opentelemetry_spans() -> None:
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    trace.set_tracer_provider(TracerProvider())
    tracer = trace.get_tracer("their-agent")

    def agent(message: str) -> str:
        with tracer.start_as_current_span("agent"):
            llm = {
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": "claude-opus-5",
                "gen_ai.usage.input_tokens": 1000,
                "gen_ai.usage.output_tokens": 100,
            }
            with tracer.start_as_current_span("chat", attributes=llm):
                pass
            tool = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": message}
            with tracer.start_as_current_span("tool", attributes=tool):
                raise ConnectionError("refused")
        return ""

    cases = [Case("one", expected="x"), Case("two", expected="x")]
    results = evaluate(agent, cases, repeat=2, concurrency=4).results
    for r in results:
        assert [s.name for s in r.steps] == ["chat", r.case]
        assert r.to_dict()["cost_usd"] == pytest.approx(0.0075)
        assert r.failure and r.failure["category"] == "TOOL_ERROR"
        assert "ConnectionError: refused" in r.failure["cause"]


class RateLimitError(Exception):
    pass


def flaky(refused: int, total: int = 6) -> Any:
    """An agent whose provider refuses the first `refused` of its runs."""
    calls = iter(range(total))

    def agent(message: str) -> str:
        if next(calls) < refused:
            raise RateLimitError("Error code: 429")
        return good(message)

    return agent


def test_runs_the_provider_refused_are_not_failures() -> None:
    case = [Case("7", expected="order 7")]
    save_baseline(evaluate(good, case, repeat=6))
    report = evaluate(flaky(refused=3), case, repeat=6)
    assert report.comparison and report.comparison["verdict"] == "ok" and report.pass_rate == 1
    assert report.comparison["blocked_runs"] == {"baseline": 0, "candidate": 3}
    assert "3 runs refused by the model provider" in report.text() and "Not counted: 3" in report.markdown()

    for refused in (4, 6):  # too few runs left to judge
        report = evaluate(flaky(refused), case, repeat=6)
        assert report.comparison and report.comparison["verdict"] == "provider_errors"
        assert "No verdict" in report.text() and "No verdict" in report.markdown()


def test_an_outage_cannot_hide_a_regression_in_the_runs_that_remain() -> None:
    cases = [Case(c, expected=f"order {c}") for c in "ab"]
    save_baseline(evaluate(good, cases, repeat=6))

    def agent(message: str) -> str:
        if message == "a":
            raise RateLimitError("Error code: 429")
        return "wrong"

    report = evaluate(agent, cases, repeat=6)
    assert report.comparison and report.comparison["verdict"] == "regressed"


def test_a_useless_baseline_is_not_saved(capsys: pytest.CaptureFixture[str]) -> None:
    Path("evals.py").write_text(
        "import os\nfrom agenteval import Case, evaluate\n"
        "class RateLimitError(Exception): pass\n"
        "def agent(m):\n"
        "    if os.environ['MODE'] == 'refused': raise RateLimitError('Error code: 429')\n"
        "    return m if os.environ['MODE'] == 'good' or m == os.environ['MODE'] else 'no'\n"
        "evaluate(agent, [Case('x', expected='x'), Case('y', expected='y')], name='s', repeat=2)\n"
    )

    def save(mode: str) -> tuple[int, str]:
        with pytest.MonkeyPatch.context() as env:
            env.setenv("MODE", mode)
            return main(["run", "evals.py", "--save-baseline"]), capsys.readouterr().out

    assert save("good")[0] == 0
    kept = baseline_path("s").read_text()
    for mode, reason in {"refused": "provider refused", "none": "no run passed"}.items():
        code, out = save(mode)
        assert code == 2 and reason in out
        assert baseline_path("s").read_text() == kept  # the good one is still there
    code, out = save("x")
    assert code == 0 and "Never passed, so it can't show a regression yet: y" in out


def test_must_not_call() -> None:
    report = evaluate(good, [Case("7", must_not_call="lookup")], repeat=1)
    assert report.results[0].failure and report.results[0].failure["category"] == "FORBIDDEN_TOOL"
    assert evaluate(good, [Case("7", must_not_call="refund")], repeat=1).pass_rate == 1


def test_a_required_tool_that_only_failed_does_not_count() -> None:
    """Found with a real model: payments were down, the agent said so politely, and the case passed."""
    fails = iter([True, True, False])

    @agenteval.tool
    def pay() -> None:
        if next(fails):
            raise RuntimeError("payment service is down")

    def agent(attempts: int) -> str:
        for _ in range(attempts):
            with contextlib.suppress(RuntimeError):
                pay()
        return "done"

    gave_up = evaluate(agent, [Case(1, must_call="pay")], repeat=1).results[0]
    assert not gave_up.passed and gave_up.failure and gave_up.failure["category"] == "TOOL_ERROR"
    assert evaluate(agent, [Case(2, must_call="pay")], repeat=1).pass_rate == 1  # the retry worked
