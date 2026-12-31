"""Regression-test the agents from the command line or CI, through a running AgentEval API and worker.

    uv run python -m agenteval.dev.regression run before --repeat 5 --wait       # every task, 5 times each
    uv run python -m agenteval.dev.regression run after --repeat 5 --wait        # again, after your change
    uv run python -m agenteval.dev.regression compare before after

`compare` exits 0 if there is no regression, 1 if there is one, and 2 if it can't tell (runs still going, no run
passed in either suite, unknown suite, API down). A drop too small to tell from chance is reported but exits 0,
unless you pass --strict.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

import httpx

from agenteval.evaluation.comparison import CANNOT_TELL, OK, cost_increase, exit_code, render, usd


async def _json(response: httpx.Response) -> Any:
    if response.is_error:
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = response.text
        raise ValueError(f"API said {response.status_code}: {detail}")
    return response.json()


async def run_suite(client: httpx.AsyncClient, args: argparse.Namespace) -> int:
    body = {"name": args.name, "repeat": args.repeat, "provider": args.provider, "model": args.model}
    if args.task:
        body["task_ids"] = args.task
    suite = await _json(await client.post("/api/v1/suites", json=body))
    print(f"queued {suite['runs']} run(s) as {suite['name']!r} on {suite['model']}")
    while args.wait and suite["finished"] < suite["runs"]:
        await asyncio.sleep(args.poll)
        suites = await _json(await client.get("/api/v1/suites"))
        suite = next(s for s in suites if s["name"] == args.name)
        print(f"  {suite['finished']}/{suite['runs']} finished, {suite['passed']} passed", flush=True)
    if args.wait:
        print(f"cost {usd(suite['total_cost_usd'])}")
    return OK


async def compare_suites(client: httpx.AsyncClient, args: argparse.Namespace) -> int:
    params = {"baseline": args.baseline, "candidate": args.candidate}
    report = await _json(await client.get("/api/v1/suites/compare", params=params))
    print(render(report))
    code = exit_code(report, args.strict, args.max_cost_increase)
    if args.max_cost_increase is not None:
        increase = cost_increase(report)
        change = "unknown" if increase is None else f"{increase:+.0%}"
        print(f"Cost per run changed by {change} (limit +{args.max_cost_increase:.0%}).")
    return code


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://localhost:8001", help="base URL of the running API")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="queue a named suite of runs (spends LLM money)")
    run.add_argument("name")
    run.add_argument("--task", action="append", default=[], help="only this task id (repeatable)")
    run.add_argument("--repeat", type=int, default=3, help="runs per task")
    run.add_argument("--provider")
    run.add_argument("--model")
    run.add_argument("--wait", action="store_true", help="wait until every run has finished")
    run.add_argument("--poll", type=float, default=5, help="seconds between checks while waiting")
    comp = commands.add_parser("compare", help="compare two finished suites")
    comp.add_argument("baseline")
    comp.add_argument("candidate")
    comp.add_argument("--strict", action="store_true", help="fail on any drop, even one that could be chance")
    comp.add_argument("--max-cost-increase", type=float, metavar="FRACTION", help="fail above this, e.g. 0.2 = +20%%")
    return parser.parse_args(argv)


async def main(argv: list[str] | None = None, client: httpx.AsyncClient | None = None) -> int:
    args = parse_args(argv)
    action = run_suite if args.command == "run" else compare_suites
    try:
        async with client or httpx.AsyncClient(base_url=args.api, timeout=30) as c:
            return await action(c, args)
    except httpx.HTTPError as e:
        print(f"could not reach the API at {args.api}: {e}", file=sys.stderr)
    except ValueError as e:
        print(str(e), file=sys.stderr)
    return CANNOT_TELL


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
