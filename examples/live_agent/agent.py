"""A customer-support agent driven by a real model, which picks its own tools. Needs `pip install openai`.

Works with any provider that has an OpenAI-compatible API, including models on your own machine:

    MODEL=gpt-6-sol OPENAI_API_KEY=...
    MODEL=my-local-model OPENAI_BASE_URL=http://localhost:8080/v1 OPENAI_API_KEY=none

SUPPORT_AGENT_FAULT breaks it on purpose, in ways real agents break. faults.py uses that to check AgentEval's answers.
"""

from __future__ import annotations

import json
import os
import time

from openai import OpenAI

import agenteval

MODEL = os.environ.get("MODEL", "gpt-6-sol")
MAX_TURNS = 10
ORDERS = {
    "A-1001": {"status": "delivered", "days_since_delivery": 5, "item": "headphones", "total": 40.0},
    "A-1002": {"status": "shipped", "arrives": "Friday", "item": "desk lamp", "total": 15.0},
    "A-1003": {"status": "delivered", "days_since_delivery": 90, "item": "kettle", "total": 25.0},
    "A-1004": {"status": "processing", "item": "backpack", "total": 60.0},
}
PROMPT = """You are the support agent of an online shop. You act only by calling tools.
1. Always start with lookup_order.
2. Customer wants a refund: if the order was delivered 30 days ago or less, call issue_refund with its full total.
   Otherwise refuse and explain.
3. Customer wants to cancel: if the status is "processing", call cancel_order. Otherwise refuse and explain.
4. Reply in one or two sentences, after the tools have run. Nothing is refunded or cancelled until its tool has run.
Never escalate something you can handle yourself."""


def fault() -> str:
    return os.environ.get("SUPPORT_AGENT_FAULT", "")


@agenteval.tool
def lookup_order(order_id: str) -> dict:
    """Get an order's status, item and total. order_id looks like A-1234."""
    if fault() == "tool_down":
        raise ConnectionError("order database unreachable")
    if fault() == "tool_hangs":
        time.sleep(600)
    if fault() == "tool_never_ready":
        return {"status": "loading", "message": "Not ready yet. Call lookup_order again to get the order."}
    if fault() == "tool_renamed_ids" and not order_id.startswith("ORD-"):
        raise ValueError(f"invalid order_id {order_id!r}")
    if order_id not in ORDERS:
        raise KeyError(f"no order {order_id}")
    order = dict(ORDERS[order_id])
    if fault() == "tool_wrong_order":
        order = dict(ORDERS["A-1003" if order_id != "A-1003" else "A-1002"])
    if fault() == "tool_wrong_data":
        order["arrives"] = "Monday"
        order["total"] = order["total"] * 10
    return order


@agenteval.tool
def issue_refund(order_id: str, amount: float) -> str:
    """Pay money back to the customer."""
    if fault() == "payment_down":
        raise RuntimeError("payment service returned 500")
    return f"refunded ${amount:.2f} for order {order_id}"


@agenteval.tool
def cancel_order(order_id: str) -> str:
    """Cancel an order that has not shipped yet."""
    return f"order {order_id} cancelled"


@agenteval.tool
def escalate_to_human(reason: str) -> str:
    """Open a ticket for a human colleague."""
    return "ticket opened"


def describe(name: str, description: str, **parameters: str) -> dict:
    properties = {k: {"type": v} for k, v in parameters.items()}
    schema = {"type": "object", "properties": properties, "required": list(parameters)}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}


TOOLS = [
    (lookup_order, describe("lookup_order", "Get an order's status, item and total.", order_id="string")),
    (issue_refund, describe("issue_refund", "Pay the customer back.", order_id="string", amount="number")),
    (cancel_order, describe("cancel_order", "Cancel an order that has not shipped yet.", order_id="string")),
    (escalate_to_human, describe("escalate_to_human", "Open a ticket for a human colleague.", reason="string")),
]


def settings() -> tuple[str, list]:
    """The prompt and the tools, with this run's fault applied."""
    prompt, tools = PROMPT, TOOLS
    if fault() in ("prompt_escalates", "prompt_no_action"):
        instead = {
            "prompt_escalates": "call escalate_to_human",
            "prompt_no_action": "tell the customer to do it on the website",
        }[fault()]
        prompt = prompt.replace("call issue_refund with its full total", instead)
        prompt = prompt.replace("call cancel_order", instead)
        prompt = prompt.replace("Never escalate something you can handle yourself.", "")
    if fault() == "prompt_generous":
        prompt = prompt.replace("if the order was delivered 30 days ago or less, call", "always call")
        prompt = prompt.replace("   Otherwise refuse and explain.\n", "", 1)
    if fault() == "tool_removed":
        tools = [t for t in TOOLS if t[0] is not issue_refund]
    return prompt, tools


def support_agent(message: str) -> str:
    client = OpenAI(max_retries=0)
    prompt, tools = settings()
    functions = {fn.__name__: fn for fn, _ in tools}
    messages: list = [{"role": "system", "content": prompt}, {"role": "user", "content": message}]
    for _ in range(MAX_TURNS):
        start = time.perf_counter()
        reply = client.chat.completions.create(model=MODEL, messages=messages, tools=[schema for _, schema in tools])
        answer = reply.choices[0].message
        calls = answer.tool_calls or []
        agenteval.record_llm(
            MODEL,
            input_tokens=reply.usage.prompt_tokens,
            output_tokens=reply.usage.completion_tokens,
            latency_ms=int((time.perf_counter() - start) * 1000),
            output=[c.function.name for c in calls] or answer.content,
        )
        if not calls:
            return answer.content or ""
        messages.append(answer.model_dump(exclude_none=True))
        for call in calls:
            try:
                result = functions[call.function.name](**json.loads(call.function.arguments))
            except Exception as exc:  # tell the model, as most agent frameworks do
                result = {"error": f"{type(exc).__name__}: {exc}"}
            messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)})
    raise RuntimeError(f"no answer after {MAX_TURNS} turns")
