"""A small customer-support agent, scripted so the example needs no API key.

`decide` stands in for the LLM: it picks the next tool from the conversation so far, and now and then gets it wrong,
like a real model. SUPPORT_AGENT_PROMPT=v2 is a "new prompt" that breaks refunds.
"""

from __future__ import annotations

import os
import random

import agenteval

ORDERS = {"123": {"status": "delivered", "total": 40.0}, "456": {"status": "shipped", "total": 15.0}}
MISTAKE_RATE = 0.05


@agenteval.tool
def lookup_order(order_id: str) -> dict:
    return ORDERS[order_id]


@agenteval.tool
def issue_refund(order_id: str, amount: float) -> str:
    if amount <= 0:
        raise ValueError(f"invalid amount {amount}")
    return f"refunded ${amount:.2f} for order {order_id}"


@agenteval.tool
def escalate_to_human(reason: str) -> str:
    return "ticket opened"


def decide(prompt: str, message: str, order: dict | None) -> str:
    # With a real LLM, pass the token counts from its response. These are made up.
    agenteval.record_llm("claude-haiku-5-5", input_tokens=900 if prompt == "v1" else 1400, output_tokens=60)
    if random.random() < MISTAKE_RATE:
        return "escalate"
    if "refund" in message:
        if order is None:
            return "lookup"
        return "refund" if prompt == "v1" else "escalate"  # v2 over-corrects and hands every refund to a person
    return "lookup" if order is None else "answer"


def support_agent(message: str) -> str:
    prompt = os.environ.get("SUPPORT_AGENT_PROMPT", "v1")
    order_id = next(word for word in message.split() if word.isdigit())
    order = None
    while True:
        action = decide(prompt, message, order)
        if action == "lookup":
            order = lookup_order(order_id)
        elif action == "refund":
            return issue_refund(order_id, order["total"])
        elif action == "escalate":
            escalate_to_human(message)
            return "A colleague will contact you."
        else:
            return f"Order {order_id} is {order['status']}."
