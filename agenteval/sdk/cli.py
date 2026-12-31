"""The `agenteval` command.

    agenteval run evals.py                    run every evaluate() in the file and compare with the baselines
    agenteval run evals.py --save-baseline    the same, then make these results the new baselines

Exits 0 if nothing regressed, 1 if something did, and 2 if it can't tell (the file failed, or a baseline is
required and missing).
"""

from __future__ import annotations

import argparse
import runpy
import sys
import traceback
from pathlib import Path

from agenteval.evaluation.comparison import CANNOT_TELL, OK, REGRESSED, exit_code
from agenteval.sdk import evaluate as runner
from agenteval.sdk.evaluate import Report


def _fraction(text: str) -> float:
    value = float(text)
    if value < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="agenteval", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run an evaluation file")
    run.add_argument("file", type=Path)
    run.add_argument("--save-baseline", action="store_true", help="save these results as the baseline to compare with")
    run.add_argument("--require-baseline", action="store_true", help="exit 2 if there is no baseline (for CI)")
    run.add_argument("--strict", action="store_true", help="fail on any drop, even one that could be chance")
    run.add_argument("--max-cost-increase", type=_fraction, metavar="FRACTION", help="fail above this: 0.2 = +20%%")
    run.add_argument("--min-pass-rate", type=_fraction, metavar="FRACTION", help="fail if fewer runs pass: 0.9 = 90%%")
    run.add_argument("--markdown", type=Path, metavar="FILE", help="append the report to this file as Markdown")
    return parser.parse_args(argv)


def gate(report: Report, args: argparse.Namespace) -> int:
    if report.unjudged and not report.comparison:
        print(f"{report.name}: the model provider refused most runs of {', '.join(report.unjudged)}")
        return CANNOT_TELL
    if args.min_pass_rate is not None and report.pass_rate < args.min_pass_rate:
        print(f"{report.name}: {report.pass_rate:.0%} of runs passed, below the {args.min_pass_rate:.0%} minimum")
        return REGRESSED
    if report.comparison:
        code = exit_code(report.comparison, args.strict, args.max_cost_increase)
        if code and args.max_cost_increase is not None and exit_code(report.comparison, args.strict) == OK:
            reason = "is unknown" if code == CANNOT_TELL else "rose by more than the limit"
            print(f"{report.name}: the cost per run {reason}")
        return code
    if args.require_baseline:
        print(f"{report.name}: no usable baseline. Run with --save-baseline and commit {runner.home()}/baselines.")
        return CANNOT_TELL
    return OK


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.file.is_file():
        print(f"no such file: {args.file}", file=sys.stderr)
        return CANNOT_TELL
    runner.finished_reports.clear()
    # Like `python evals.py`, plus the current folder, so the file can import the project's own modules.
    sys.path[:0] = [str(args.file.resolve().parent), str(Path.cwd())]
    try:
        runpy.run_path(str(args.file), run_name="__main__")
    except SystemExit as exc:
        if exc.code not in (None, 0):
            print(f"{args.file} exited with {exc.code}", file=sys.stderr)
            return CANNOT_TELL
    except Exception:
        traceback.print_exc()
        return CANNOT_TELL
    reports = list(runner.finished_reports)
    if not reports:
        print(f"{args.file} never called agenteval.evaluate()", file=sys.stderr)
        return CANNOT_TELL
    if args.markdown:
        with args.markdown.open("a", encoding="utf-8") as out:
            out.write("\n".join(r.markdown() for r in reports))
    if args.save_baseline:
        code = OK
        for report in reports:
            if problem := runner.baseline_problem(report):
                print(f"{report.name}: baseline not saved, because {problem}")
                code = CANNOT_TELL
                continue
            print(f"Saved baseline {runner.save_baseline(report)}")
            if never := [name for name, runs in report.cases().items() if not any(r.passed for r in runs)]:
                print(f"  Never passed, so it can't show a regression yet: {', '.join(never)}")
        return code
    codes = [gate(r, args) for r in reports]
    return REGRESSED if REGRESSED in codes else max(codes)


if __name__ == "__main__":
    sys.exit(main())
