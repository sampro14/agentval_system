"""Evaluations uploaded by the SDK: history, comparison with the baseline, and alerts."""

from __future__ import annotations

import contextlib
from datetime import datetime
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from agenteval.apps.api import alerts
from agenteval.apps.api.auth import reader, writer
from agenteval.apps.api.routes.team import within_limits
from agenteval.config import get_settings
from agenteval.evaluation.comparison import compare_outcomes
from agenteval.evaluation.diagnosis import Call, divergence, tool_calls
from agenteval.observability.steps import Step
from agenteval.sdk.evaluate import outcome_of
from agenteval.storage.models import EvalRun
from agenteval.storage.repositories.teams import TeamStore

router = APIRouter(prefix="/api/v1/evals", tags=["evals"])


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)  # a newer SDK may send more fields


class StepIn(_In):
    kind: str = Field(max_length=16)
    name: str = Field(max_length=500)
    start_ns: int = 0
    latency_ms: int = 0
    error: str | None = None
    input: str = ""
    input_hash: str = ""
    output: str = ""
    output_hash: str = ""
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None


class FailureIn(_In):
    category: str = Field(max_length=64)
    cause: str
    step: int | None = None


class ResultIn(_In):
    case: str = Field(min_length=1, max_length=500)
    attempt: int
    passed: bool
    message: str = ""
    error: str | None = None
    output: str = ""
    latency_ms: int = Field(ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    tokens: int | None = Field(default=None, ge=0)
    failure: FailureIn | None = None
    steps: list[StepIn] = Field(default=[], max_length=2000)


class EvalIn(_In):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    git_sha: str | None = Field(default=None, max_length=64)
    results: list[ResultIn] = Field(min_length=1, max_length=10_000)


def _explain_from_baseline(results: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> None:
    """Point at the step where a run left the path that worked.

    The SDK does this itself when it has passing runs to compare with. In CI, with every run of a case failing and no
    local baseline, only the server has them.
    """
    passing: dict[str, list[list[Call]]] = {}
    for old in baseline:
        if old["passed"]:
            passing.setdefault(old["case"], []).append(tool_calls([Step.from_dict(s) for s in old["steps"]]))
    for r in results:
        if r["failure"] and r["failure"]["category"] in ("MISSING_TOOL", "WRONG_ANSWER") and r["steps"]:
            found = divergence([Step.from_dict(s) for s in r["steps"]], passing.get(r["case"], []))
            if found:
                r["failure"] = found.to_dict()


class EvalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    suite: str
    git_sha: str | None
    is_baseline: bool
    runs: int
    passed: int
    cost_usd: float | None
    verdict: str | None
    created_at: datetime


class EvalDetail(EvalOut):
    comparison: dict[str, Any] | None
    results: list[Any]


@router.post("", response_model=EvalOut, status_code=status.HTTP_201_CREATED)
async def upload_eval(body: EvalIn, background: BackgroundTasks, store: TeamStore = Depends(writer)) -> EvalRun:
    """Store an evaluation and compare it with its baseline. The first one of each name becomes the baseline."""
    await within_limits(store, "evals")
    results = [r.model_dump() for r in body.results]
    baseline = await store.baseline(body.name)
    comparison = None
    if baseline:
        _explain_from_baseline(results, baseline.results)
        with contextlib.suppress(ValueError):  # no case in common any more, so there is nothing to compare
            comparison = compare_outcomes([outcome_of(r) for r in baseline.results], [outcome_of(r) for r in results])
    costs = [r.cost_usd for r in body.results]
    run = await store.add_eval(
        suite=body.name,
        git_sha=body.git_sha,
        is_baseline=baseline is None,
        runs=len(results),
        passed=sum(r.passed for r in body.results),
        cost_usd=None if None in costs else sum(c or 0.0 for c in costs),
        verdict=comparison["verdict"] if comparison else None,
        comparison=comparison,
        results=results,
    )
    if comparison and comparison["verdict"] == "regressed":
        settings = get_settings()
        if url := (await store.team()).alert_webhook_url:
            link = f"{settings.dashboard_url.rstrip('/')}/evals?id={run.id}"
            text = alerts.regression_text(body.name, comparison, results, link)
            background.add_task(alerts.send, url, settings.alert_hosts, text)
    return run


@router.get("", response_model=list[EvalOut])
async def list_evals(limit: int = Query(100, ge=1, le=500), store: TeamStore = Depends(reader)) -> list[EvalRun]:
    """Newest first."""
    return await store.evals(limit)


async def _find(eval_id: str, store: TeamStore) -> EvalRun:
    run = await store.eval(eval_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such evaluation")
    return run


@router.get("/{eval_id}", response_model=EvalDetail)
async def get_eval(eval_id: str, store: TeamStore = Depends(reader)) -> EvalRun:
    return await _find(eval_id, store)


@router.post("/{eval_id}/baseline", status_code=status.HTTP_204_NO_CONTENT)
async def set_baseline(eval_id: str, store: TeamStore = Depends(reader)) -> None:
    """Compare later uploads of this name with this one. Verdicts already given don't change."""
    await store.make_baseline(await _find(eval_id, store))
