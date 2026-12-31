"""Is "why runs failed" right? Breaks the agent in eleven known ways and checks the cause AgentEval gives.

Run evals.py with --save-baseline first, then: python examples/live_agent/faults.py [fault ...]
"""

import os
import sys

from agent import support_agent
from evals import CASES

from agenteval import evaluate

# For each fault, the cases it should break, and the answers that count as right: a category and the tool to name.
# A model can react to one fault in several ways, so some have more than one right answer.
LOOKUP = "lookup_order"
CHANGED = ("CHANGED_RESULT", LOOKUP)
ESCALATE = [("WRONG_TOOL", "escalate_to_human")]
EXPECTED = {
    "tool_down": {"*": [("TOOL_ERROR", LOOKUP), ("LOOP", LOOKUP)]},
    "tool_hangs": {"*": [("TIMEOUT", LOOKUP)]},
    "tool_never_ready": {"*": [("LOOP", LOOKUP), CHANGED]},
    "tool_renamed_ids": {"*": [("BAD_ARGUMENTS", LOOKUP), ("LOOP", LOOKUP)]},
    "tool_wrong_data": {"refund": [CHANGED], "where is it": [CHANGED]},
    "prompt_escalates": {"refund": ESCALATE, "cancel": ESCALATE},
    "prompt_no_action": {"refund": [("MISSING_TOOL", "issue_refund")], "cancel": [("MISSING_TOOL", "cancel_order")]},
    "tool_removed": {"refund": [("MISSING_TOOL", "issue_refund"), *ESCALATE]},
    # These three were added after the diagnosis rules were written, and the rules were not changed for them.
    "tool_wrong_order": {"*": [CHANGED]},
    "payment_down": {"refund": [("TOOL_ERROR", "issue_refund"), ("LOOP", "issue_refund")]},
    "prompt_generous": {"refund too late": [("FORBIDDEN_TOOL", "issue_refund")]},
}


def main() -> None:
    right = failed = 0
    for fault in sys.argv[1:] or EXPECTED:
        os.environ["SUPPORT_AGENT_FAULT"] = fault
        report = evaluate(
            support_agent,
            CASES,
            name="live-support-agent",
            repeat=int(os.environ.get("REPEAT", "3")),
            timeout=25 if fault == "tool_hangs" else 90,
            concurrency=int(os.environ.get("CONCURRENCY", "2")),
        )
        for r in report.results:
            if r.failure is None:
                continue
            answers = EXPECTED[fault].get(r.case) or EXPECTED[fault].get("*", [])
            ok = any(r.failure["category"] == category and tool in r.failure["cause"] for category, tool in answers)
            failed, right = failed + 1, right + ok
            print(f"CHECK {fault} | {r.case} | {'right' if ok else 'WRONG'} | {r.failure}", flush=True)
        verdict = report.comparison["verdict"] if report.comparison else None
        harmed = {r.case for r in report.results if r.failure}
        if missed := [c for c in EXPECTED[fault] if c != "*" and c not in harmed]:
            print(f"UNHARMED {fault} | {missed}: the agent coped, or a check is too weak", flush=True)
        print(f"VERDICT {fault} | {verdict}", flush=True)
    print(f"TOTAL {right} of {failed} failed runs explained correctly", flush=True)


if __name__ == "__main__":
    main()
