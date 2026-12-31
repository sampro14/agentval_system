"""Try it from the repository root:

agenteval run examples/support_agent/evals.py --save-baseline
SUPPORT_AGENT_PROMPT=v2 agenteval run examples/support_agent/evals.py
"""

from agent import support_agent

from agenteval import Case, evaluate

evaluate(
    support_agent,
    [
        Case("refund order 123", check=lambda reply: "refunded $40.00" in reply, must_call=["issue_refund"]),
        Case("where is order 456 ?", expected="Order 456 is shipped."),
    ],
    name="support-agent",
    repeat=10,
)
