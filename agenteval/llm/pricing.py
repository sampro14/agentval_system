"""What an LLM call costs, at the provider's list price on the day it was made.

Prices are USD per million tokens, copied from the vendors' pricing pages on 30 Dec 2026. They are estimates of
the bill, not the bill: cached-input discounts, batch rates and negotiated prices are not applied. Set
AGENTEVAL_PRICES to use your own rates or to price a model that is missing here.

A model with no known price costs None, never 0, so missing prices show up instead of looking free.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    # Some models charge a higher rate for the whole request once the prompt passes a size.
    long_over: int | None = None
    long_input: float = 0.0
    long_output: float = 0.0

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        is_long = self.long_over is not None and input_tokens > self.long_over
        rate_in, rate_out = (self.long_input, self.long_output) if is_long else (self.input, self.output)
        return (input_tokens * rate_in + output_tokens * rate_out) / 1_000_000


GEMINI_38_FLASH_INTRO_ENDS = datetime(2027, 1, 1, tzinfo=timezone.utc)  # Google gives the date but no timezone


def _gemini_38_flash(at: datetime) -> Price:
    return Price(0.75, 3.75) if at < GEMINI_38_FLASH_INTRO_ENDS else Price(1.50, 7.50)


def _deepseek_v4_pro(at: datetime) -> Price:
    """Peak is 01:00-04:00 and 06:00-10:00 UTC on weekdays. Chinese holidays are off-peak but not modelled."""
    peak = at.weekday() < 5 and (1 <= at.hour < 4 or 6 <= at.hour < 10)
    return Price(1.32, 3.96) if peak else Price(0.66, 1.98)


PRICES: dict[str, Price | Callable[[datetime], Price]] = {
    # https://platform.claude.com/docs/en/about-claude/pricing
    "claude-fable-5-2": Price(8, 40),
    "claude-fable-5-1": Price(10, 50),
    "claude-fable-5": Price(10, 50),
    "claude-opus-5-6": Price(4, 20),
    "claude-opus-5-5": Price(4, 20),
    "claude-opus-5": Price(5, 25),
    "claude-opus-4-8": Price(5, 25),
    "claude-opus-4-7": Price(5, 25),
    "claude-opus-4-6": Price(5, 25),
    "claude-sonnet-5-6": Price(2, 10),
    "claude-sonnet-5-5": Price(2, 10),
    "claude-sonnet-5": Price(2, 10),
    "claude-sonnet-4-6": Price(3, 15),
    "claude-haiku-5-5": Price(0.10, 0.50, long_over=100_000, long_input=0.50, long_output=2.50),
    "claude-haiku-4-5": Price(1, 5),
    # https://developers.openai.com/api/docs/pricing
    "gpt-6-sol": Price(2, 10, long_over=272_000, long_input=4, long_output=15),
    # https://aistudio.google.com/docs/pricing
    "gemini-3.8-flash": _gemini_38_flash,
    # https://api-docs.deepseek.com/quick_start/pricing
    "deepseek-v4-pro": _deepseek_v4_pro,
    "fake": Price(0, 0),
}

_SNAPSHOT = re.compile(r"-(\d{8}|\d{4}-\d{2}-\d{2})$")


def call_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    at: datetime | None = None,
    overrides: Mapping[str, tuple[float, float]] | None = None,
) -> float | None:
    """USD for one call, or None if the model has no known price. A dated snapshot uses its base model's price."""
    base = _SNAPSHOT.sub("", model)
    for name in (model, base):
        if overrides and name in overrides:
            return Price(*overrides[name]).cost(input_tokens, output_tokens)
    entry = PRICES.get(model) or PRICES.get(base)
    if entry is None:
        return None
    price = entry if isinstance(entry, Price) else entry((at or datetime.now(timezone.utc)).astimezone(timezone.utc))
    return price.cost(input_tokens, output_tokens)
