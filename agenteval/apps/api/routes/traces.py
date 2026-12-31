"""Takes OpenTelemetry traces from any agent (OTLP over HTTP) and shows what each run did, cost and tripped over."""

from __future__ import annotations

import base64
import binascii
import json
import time
import zlib
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from google.protobuf.json_format import ParseDict, ParseError
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import AnyValue
from pydantic import BaseModel

from agenteval.apps.api.auth import reader, writer
from agenteval.apps.api.routes.team import within_limits
from agenteval.config import get_settings
from agenteval.evaluation.diagnosis import inspect_trace
from agenteval.observability.steps import Step, arrange, step_from_span, total_cost, total_tokens
from agenteval.storage.models import TraceSpan
from agenteval.storage.repositories.teams import TeamStore

router = APIRouter(tags=["traces"])

MAX_UNZIPPED = 50_000_000
DAY_NS = 86_400 * 1_000_000_000
JSON = "application/json"


class TraceOut(BaseModel):
    trace_id: str
    name: str
    service: str
    started_at: datetime
    latency_ms: int
    llm_calls: int
    tool_calls: int
    tokens: int | None
    cost_usd: float | None
    error: str | None
    problem: dict[str, Any] | None  # what visibly went wrong; None does not mean the answer was right


class TraceDetail(TraceOut):
    steps: list[dict[str, Any]]


def _unzip(body: bytes) -> bytes:
    stream = zlib.decompressobj(wbits=31)
    try:
        data = stream.decompress(body, MAX_UNZIPPED)
    except zlib.error as exc:
        raise HTTPException(400, f"not valid gzip: {exc}") from None
    if stream.unconsumed_tail:
        raise HTTPException(413, "the unzipped request is too large")
    return data


def _parse(body: bytes, content_type: str) -> ExportTraceServiceRequest:
    if content_type != JSON:
        request = ExportTraceServiceRequest()
        request.ParseFromString(body)
        return request
    data = json.loads(body)
    # OTLP's JSON writes ids in hex, but protobuf's JSON parser expects base64 for bytes.
    for resource in data.get("resourceSpans", []):
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                span.pop("links", None)
                for field in ("traceId", "spanId", "parentSpanId"):
                    if span.get(field):
                        span[field] = base64.b64encode(binascii.unhexlify(span[field])).decode()
    return ParseDict(data, ExportTraceServiceRequest(), ignore_unknown_fields=True)


def _value(value: AnyValue) -> Any:
    kind = value.WhichOneof("value")
    if kind == "array_value":
        return [_value(v) for v in value.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _value(kv.value) for kv in value.kvlist_value.values}
    if kind == "bytes_value":
        return f"<{len(value.bytes_value)} bytes>"
    return getattr(value, kind) if kind else None


def _error(span: Any, attributes: dict[str, Any]) -> str | None:
    if span.status.code != span.status.STATUS_CODE_ERROR:
        return None
    for event in span.events:
        if event.name == "exception":
            details = {a.key: _value(a.value) for a in event.attributes}
            kind = str(details.get("exception.type", "")).rsplit(".", 1)[-1]
            return f"{kind}: {details.get('exception.message', '')}"
    return str(span.status.message or attributes.get("error.type") or "error")


def _clean(value: Any) -> Any:
    """Postgres can't store NUL characters or lone surrogates in text."""
    return value.replace("\0", "").encode("utf-8", "replace").decode() if isinstance(value, str) else value


def spans_of(request: ExportTraceServiceRequest) -> list[dict[str, Any]]:
    prices = get_settings().prices
    latest = time.time_ns() + DAY_NS  # a span from the future would never be old enough to delete
    rows = []
    for resource in request.resource_spans:
        about = {a.key: _value(a.value) for a in resource.resource.attributes}
        service = _clean(str(about.get("service.name") or "unknown"))[:200]
        for span in (s for scope in resource.scope_spans for s in scope.spans):
            if len(span.trace_id) != 16 or len(span.span_id) != 8 or not 0 < span.start_time_unix_nano <= latest:
                continue  # the OTLP spec says to drop spans with invalid ids
            attributes = {a.key: _value(a.value) for a in span.attributes}
            step = step_from_span(
                span.name[:200],
                attributes,
                start_ns=span.start_time_unix_nano,
                end_ns=span.end_time_unix_nano,
                error=_error(span, attributes),
                span_id=span.span_id.hex(),
                parent_id=span.parent_span_id.hex() or None,
                prices=prices,
            )
            rows.append(
                {
                    "trace_id": span.trace_id.hex(),
                    "span_id": span.span_id.hex(),
                    "service": service,
                    "start_ns": span.start_time_unix_nano,
                    "step": {k: _clean(v) for k, v in step.to_dict().items()},
                }
            )
    return rows


@router.post("/v1/traces")
async def ingest(request: Request, store: TeamStore = Depends(writer)) -> Response:
    """The standard OTLP/HTTP endpoint. Point OTEL_EXPORTER_OTLP_ENDPOINT at this server's address."""
    content_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type not in (JSON, "application/x-protobuf"):
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "send application/x-protobuf or application/json")
    await within_limits(store, "spans")
    body = await request.body()
    if request.headers.get("content-encoding", "").lower() == "gzip":
        body = _unzip(body)
    try:
        rows = spans_of(_parse(body, content_type))
    except (DecodeError, ParseError, ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(400, f"not a valid OTLP trace request: {type(exc).__name__}") from None
    if rows:
        await store.add_spans(rows)
    reply = b"{}" if content_type == JSON else ExportTraceServiceResponse().SerializeToString()
    return Response(reply, media_type=content_type)


def summarize(trace_id: str, spans: list[TraceSpan]) -> TraceDetail:
    everything = sorted((Step.from_dict(s.step) for s in spans), key=lambda s: s.start_ns)
    ids = {s.span_id for s in everything}
    # The root has no parent, or its parent was never sent to us (an upstream service, or not arrived yet).
    root = next((s for s in everything if s.parent_id not in ids), everything[0])
    steps = arrange(everything)
    end_ns = max(s.start_ns + s.latency_ms * 1_000_000 for s in everything)
    problem = inspect_trace(steps, root.error)
    return TraceDetail(
        trace_id=trace_id,
        name=root.name,
        service=next(s.service for s in spans if s.span_id == root.span_id),
        started_at=datetime.fromtimestamp(root.start_ns / 1e9, UTC),
        latency_ms=(end_ns - everything[0].start_ns) // 1_000_000,
        llm_calls=sum(s.kind == "llm" for s in steps),
        tool_calls=sum(s.kind == "tool" for s in steps),
        tokens=total_tokens(steps),
        cost_usd=total_cost(steps),
        error=root.error,
        problem=problem.to_dict() if problem else None,
        steps=[s.to_dict() for s in steps],
    )


@router.get("/api/v1/traces", response_model=list[TraceOut])
async def list_traces(
    days: int = Query(7, ge=1, le=90), limit: int = Query(50, ge=1, le=200), store: TeamStore = Depends(reader)
) -> list[TraceDetail]:
    """Newest first."""
    since_ns = time.time_ns() - days * DAY_NS
    return [summarize(t, spans) for t, spans in (await store.recent_traces(since_ns, limit)).items() if spans]


@router.get("/api/v1/traces/{trace_id}", response_model=TraceDetail)
async def get_trace(trace_id: str, store: TeamStore = Depends(reader)) -> TraceDetail:
    spans = await store.trace(trace_id)
    if not spans:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such trace")
    return summarize(trace_id, spans)
