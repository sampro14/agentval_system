"""Records what an agent does while `evaluate` runs it. Outside an evaluation everything here does nothing."""

from __future__ import annotations

import functools
import inspect
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

from agenteval.llm.pricing import call_cost
from agenteval.observability.steps import Step, arrange, as_text, clip, step_from_span, text_hash


def configured_prices() -> dict[str, tuple[float, float]]:
    """AGENTEVAL_PRICES, the same setting the server reads: {"model": [input, output]} in USD per million tokens."""
    raw = os.environ.get("AGENTEVAL_PRICES")
    if not raw:
        return {}
    try:
        return {str(model): (float(rate[0]), float(rate[1])) for model, rate in json.loads(raw).items()}
    except (ValueError, TypeError, AttributeError, IndexError, KeyError) as exc:
        raise ValueError(f'AGENTEVAL_PRICES must look like {{"model": [1.0, 5.0]}}: {exc}') from None


class Recorder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._steps: list[Step] = []
        self._open: list[str] = []
        self.prices = configured_prices()

    def add(self, step: Step) -> None:
        with self._lock:
            self._steps.append(step)

    def opened(self, name: str) -> None:
        with self._lock:
            self._open.append(name)

    def closed(self, name: str) -> None:
        with self._lock:
            self._open.remove(name)

    def snapshot(self) -> tuple[list[Step], list[str]]:
        """The steps so far, and the tools still running."""
        with self._lock:
            return arrange(self._steps), list(self._open)


current: ContextVar[Recorder | None] = ContextVar("agenteval_recorder", default=None)


@contextmanager
def _recording(name: str, given: str) -> Iterator[Callable[[Any], None]]:
    recorder = current.get()
    if recorder is None:
        yield lambda _result: None
        return
    step = Step("tool", name, start_ns=time.time_ns(), input=clip(given), input_hash=text_hash(given))
    start = time.perf_counter()

    def finished(result: Any) -> None:
        text = as_text(result)
        step.output, step.output_hash = clip(text), text_hash(text)

    recorder.opened(name)
    try:
        yield finished
    except BaseException as exc:
        step.error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        step.latency_ms = int((time.perf_counter() - start) * 1000)
        recorder.closed(name)
        recorder.add(step)


F = TypeVar("F", bound=Callable[..., Any])


def tool(fn: F) -> F:
    """Decorator: record each call to this function, sync or async, as a tool call the agent made."""
    signature = inspect.signature(fn)
    name = fn.__name__

    def arguments(args: tuple[Any, ...], kwargs: dict[str, Any]) -> str:
        try:
            bound = signature.bind(*args, **kwargs)
        except TypeError:  # the call itself is about to fail; still show what was passed
            return as_text({"args": args, **kwargs})
        return as_text({k: v for k, v in bound.arguments.items() if k != "self"})

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            with _recording(name, arguments(args, kwargs)) as finished:
                result = await fn(*args, **kwargs)
                finished(result)
                return result

        return async_wrapper  # type: ignore[return-value]

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with _recording(name, arguments(args, kwargs)) as finished:
            result = fn(*args, **kwargs)
            finished(result)
            return result

    return wrapper  # type: ignore[return-value]


def record_llm(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    input: Any = None,
    output: Any = None,
    latency_ms: int = 0,
    error: str | None = None,
) -> None:
    """Record one LLM call. Call it right after the response arrives. Not needed if OpenTelemetry already does."""
    recorder = current.get()
    if recorder is None:
        return
    given = as_text(input)
    recorder.add(
        Step(
            "llm",
            model,
            start_ns=time.time_ns() - latency_ms * 1_000_000,
            latency_ms=latency_ms,
            error=error,
            input=clip(given),
            input_hash=text_hash(given),
            output=clip(as_text(output)),
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=call_cost(model, input_tokens, output_tokens, overrides=recorder.prices),
        )
    )


# --- OpenTelemetry -------------------------------------------------------------------------------
# If the agent already sends OpenTelemetry traces, read the same spans in-process. Each run gets a root span, and
# spans find their recorder by trace id, so this works across threads wherever OpenTelemetry's own context does.

_by_trace: dict[int, Recorder] = {}
_installed_on: list[Any] = []


class _Processor:
    """An OpenTelemetry SpanProcessor, without importing opentelemetry unless the agent uses it."""

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        pass

    def _on_ending(self, span: Any) -> None:
        pass

    def on_end(self, span: Any) -> None:
        recorder = _by_trace.get(span.context.trace_id)
        if recorder is None or span.name == ROOT_SPAN:
            return
        attributes = dict(span.attributes or {})
        recorder.add(
            step_from_span(
                span.name,
                attributes,
                start_ns=span.start_time or 0,
                end_ns=span.end_time or 0,
                error=_span_error(span, attributes),
                span_id=format(span.context.span_id, "016x"),
                parent_id=format(span.parent.span_id, "016x") if span.parent else None,
                prices=recorder.prices,
            )
        )

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


ROOT_SPAN = "agenteval.case"


def _span_error(span: Any, attributes: dict[str, Any]) -> str | None:
    if span.status.status_code.name != "ERROR":
        return None
    for event in span.events:
        if event.name == "exception":
            kind = str(event.attributes.get("exception.type", "")).rsplit(".", 1)[-1]
            return f"{kind}: {event.attributes.get('exception.message', '')}"
    return str(span.status.description or attributes.get("error.type") or "error")


@contextmanager
def otel_root(recorder: Recorder) -> Iterator[None]:
    """Route this run's OpenTelemetry spans to `recorder`, if the agent has set OpenTelemetry up."""
    try:
        from opentelemetry import trace
        from opentelemetry.context import Context
    except ImportError:
        yield
        return
    provider: Any = trace.get_tracer_provider()
    if not hasattr(provider, "add_span_processor"):
        yield
        return
    if not any(p is provider for p in _installed_on):
        provider.add_span_processor(_Processor())
        _installed_on.append(provider)
    # An empty context makes every run its own trace, even if the caller is inside a span.
    with trace.get_tracer("agenteval").start_as_current_span(ROOT_SPAN, context=Context()) as root:
        trace_id = root.get_span_context().trace_id
        _by_trace[trace_id] = recorder
        try:
            yield
        finally:
            _by_trace.pop(trace_id, None)
