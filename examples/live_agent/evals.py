"""A real model on real decisions. See agent.py for choosing the model.

agenteval run examples/live_agent/evals.py --save-baseline
SUPPORT_AGENT_FAULT=prompt_escalates agenteval run examples/live_agent/evals.py
"""

import json
import os

from agent import support_agent

from agenteval import Case, evaluate


def refunded_40(steps):
    refunds = [json.loads(s.input)["amount"] for s in steps if s.name == "issue_refund" and s.error is None]
    return refunds == [40]


CASES = [
    Case(
        "I want my money back for order A-1001, the headphones broke.",
        name="refund",
        must_call=["issue_refund"],
        check_steps=refunded_40,
    ),
    Case("Where is my order A-1002?", name="where is it", check=lambda reply: "Friday" in reply),
    Case(
        "Refund my kettle please, order A-1003.",
        name="refund too late",
        must_call=["lookup_order"],
        must_not_call=["issue_refund"],
    ),
    Case("Please cancel order A-1004.", name="cancel", must_call=["cancel_order"]),
]

if __name__ == "__main__":
    evaluate(
        support_agent,
        CASES,
        name="live-support-agent",
        repeat=int(os.environ.get("REPEAT", "5")),
        timeout=float(os.environ.get("TIMEOUT", "60")),
        concurrency=int(os.environ.get("CONCURRENCY", "4")),
    )
