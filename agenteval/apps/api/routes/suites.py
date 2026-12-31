"""Regression testing: run a named suite of tasks, then compare two suites."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from agenteval.apps.api.routes.runs import CreateRun, create_run, get_queue, get_session
from agenteval.config import ProviderName
from agenteval.datasets import load_tasks
from agenteval.evaluation.costs import FINISHED, is_solved
from agenteval.evaluation.regression import Verdict, compare
from agenteval.storage.models import Run
from agenteval.storage.repositories.runs import RunRepository, TrajectoryRepository
from agenteval.workers.queue import RunQueue

router = APIRouter(prefix="/api/v1/suites", tags=["suites"])

MAX_SUITE_RUNS = 100  # each run spends LLM money


class CreateSuite(BaseModel):
    name: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    task_ids: list[str] | None = Field(default=None, min_length=1)  # None -> every benchmark task
    repeat: int = Field(default=3, ge=1, le=20)
    provider: ProviderName | None = None
    model: str | None = None
    max_repair_iterations: int = Field(default=3, ge=0, le=10)


class SuiteOut(BaseModel):
    name: str
    provider: str | None
    model: str | None
    created_at: datetime
    tasks: list[str]
    runs: int
    finished: int
    passed: int
    total_cost_usd: float | None  # None if any finished run has no known cost


class TaskComparison(BaseModel):
    task_id: str
    baseline_passed: int
    baseline_runs: int
    candidate_passed: int
    candidate_runs: int
    p_value: float
    status: str


class SideOut(BaseModel):
    runs: int
    passed: int
    errors: int
    mean_cost_usd: float | None
    mean_tokens: float | None
    mean_latency_ms: float | None
    failures: dict[str, int]


class ComparisonOut(BaseModel):
    verdict: Verdict
    p_value: float
    tasks: list[TaskComparison]
    baseline: SideOut
    candidate: SideOut
    only_in_baseline: list[str]
    only_in_candidate: list[str]
    unfinished_runs: list[str]


def _summary(name: str, runs: list[Run], acceptance: dict[str, float]) -> SuiteOut:
    finished = [r for r in runs if r.status in FINISHED]
    costs = [r.total_cost for r in finished]
    return SuiteOut(
        name=name,
        provider=runs[0].provider,
        model=runs[0].model,
        created_at=min(r.created_at for r in runs),
        tasks=sorted({r.task_id or "" for r in runs}),
        runs=len(runs),
        finished=len(finished),
        passed=sum(is_solved(r, acceptance.get(r.id)) for r in finished),
        total_cost_usd=None if None in costs else sum(c or 0.0 for c in costs),
    )


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=SuiteOut)
async def create_suite(
    body: CreateSuite, session: AsyncSession = Depends(get_session), queue: RunQueue = Depends(get_queue)
) -> SuiteOut:
    """Queue `repeat` runs of each task under one name."""
    known = [t.id for t in load_tasks()]
    task_ids = list(dict.fromkeys(body.task_ids or known))
    if unknown := [t for t in task_ids if t not in known]:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown task_id: {', '.join(unknown)}")
    if len(task_ids) * body.repeat > MAX_SUITE_RUNS:
        raise HTTPException(422, f"{len(task_ids)} tasks x {body.repeat} is over the {MAX_SUITE_RUNS}-run limit")
    if await RunRepository(session).suite_runs(body.name):
        raise HTTPException(status.HTTP_409_CONFLICT, f"suite {body.name!r} already exists; pick a new name")
    runs = [
        await create_run(
            CreateRun(
                task_id=task_id,
                provider=body.provider,
                model=body.model,
                max_repair_iterations=body.max_repair_iterations,
            ),
            session,
            queue,
            suite=body.name,
        )
        for _ in range(body.repeat)
        for task_id in task_ids
    ]
    return _summary(body.name, runs, {})


@router.get("", response_model=list[SuiteOut])
async def list_suites(session: AsyncSession = Depends(get_session)) -> list[SuiteOut]:
    """Newest suites first."""
    runs = await RunRepository(session).suite_runs()
    acceptance = await TrajectoryRepository(session).metric_by_run([r.id for r in runs], "acceptance_passed")
    grouped: dict[str, list[Run]] = {}
    for run in runs:
        grouped.setdefault(run.suite or "", []).append(run)
    suites = [_summary(name, group, acceptance) for name, group in grouped.items()]
    return sorted(suites, key=lambda s: s.created_at, reverse=True)


@router.get("/compare", response_model=ComparisonOut)
async def compare_suites(
    baseline: str = Query(min_length=1),
    candidate: str = Query(min_length=1),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    runs = RunRepository(session)
    before, after = await runs.suite_runs(baseline), await runs.suite_runs(candidate)
    for name, found in ((baseline, before), (candidate, after)):
        if not found:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no suite named {name!r}")
    ids = [r.id for r in (*before, *after)]
    trajectory = TrajectoryRepository(session)
    acceptance = await trajectory.metric_by_run(ids, "acceptance_passed")
    try:
        return compare(before, after, acceptance, await trajectory.failures_of(ids))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
