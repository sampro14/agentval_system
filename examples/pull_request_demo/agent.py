"""A small customer-support agent. It has a prompt (prompt.txt), a model and three tools.

The model is a stand-in, so the demo is free and needs no API key: `fake_model` looks for a few phrases in the prompt
and, like a real model, sometimes gets it wrong. To use a real model, replace `fake_model` with a call to your provider.
"""

import random
from pathlib import Path

import agenteval

PROMPT = (Path(__file__).parent / "prompt.txt").read_text()
ORDERS = {"123": {"status": "delivered", "total": 40.0}, "456": {"status": "shipped", "total": 15.0}}
MISTAKE_RATE = 0.02


@agenteval.tool
def lookup_order(order_id: str) -> dict:
    return ORDERS[order_id]


@agenteval.tool
def issue_refund(order_id: str, amount: float) -> str:
    return f"I have refunded ${amount:.2f} for order {order_id}."


@agenteval.tool
def escalate_to_human(reason: str) -> str:
    return "ticket opened"


def fake_model(prompt: str, message: str, order: dict | None) -> str:
    """Choose the next action. The model name and token counts are made up, to show cost tracking."""
    agenteval.record_llm("claude-haiku-5-5", input_tokens=900 + len(prompt + message) // 4, output_tokens=20)
    if random.random() < MISTAKE_RATE:
        return "escalate"
    if order is None:
        return "lookup"
    if "refund" in message.lower() and order["status"] == "delivered":
        return "escalate" if "pass refund requests to a colleague" in prompt.lower() else "refund"
    return "answer"


def support_agent(message: str) -> str:
    order_id = next(word for word in message.split() if word.isdigit())
    order = None
    while True:
        action = fake_model(PROMPT, message, order)
        if action == "lookup":
            order = lookup_order(order_id)
            continue
        if action == "escalate":
            escalate_to_human(message)
            return "A colleague will contact you."
        if action == "refund":
            reply = issue_refund(order_id, order["total"])
        else:
            reply = f"Order {order_id} is {order['status']}."
        return reply + (" Thank you for shopping with us!" if "thank the customer" in PROMPT.lower() else "")
