"""What the agent must get right. Run it with: agenteval run evals.py"""

from agent import support_agent

from agenteval import Case, evaluate

evaluate(
    support_agent,
    [
        Case("Please refund order 123", check=lambda reply: "refunded $40.00" in reply, must_call=["issue_refund"]),
        Case("Where is order 456 ?", check=lambda reply: "Order 456 is shipped." in reply),
        # Not delivered yet, so there must be no refund, whatever the reply says.
        Case("Please refund order 456", must_call=["lookup_order"], must_not_call=["issue_refund"]),
    ],
    name="support-agent",
    repeat=10,
)
