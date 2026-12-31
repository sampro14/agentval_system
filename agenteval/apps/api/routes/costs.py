"""Cost monitoring: LLM spend over a window of days."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from agenteval.apps.api.routes.runs import get_session
from agenteval.evaluation.costs import summarize_costs
from agenteval.storage.repositories.runs import RunRepository, TrajectoryRepository

router = APIRouter(prefix="/api/v1/costs", tags=["costs"])


class BucketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    cost_usd: float
    tokens: int
    count: int
    unpriced: int


class CostsOut(BaseModel):
    days: int
    total_cost_usd: float
    runs: int
    unpriced_runs: int
    solved_runs: int
    cost_per_solved_usd: float | None
    by_day: list[BucketOut]
    by_model: list[BucketOut]
    by_task: list[BucketOut]
    by_agent: list[BucketOut]


@router.get("", response_model=CostsOut)
async def get_costs(
    days: int = Query(30, ge=1, le=365), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    """Estimated spend on finished runs created in the last `days` days, at list price."""
    since = datetime.now(UTC) - timedelta(days=days)
    trajectory = TrajectoryRepository(session)
    runs = await RunRepository(session).created_since(since)
    acceptance = await trajectory.metric_by_run([r.id for r in runs], "acceptance_passed")
    return {"days": days, **summarize_costs(runs, await trajectory.events_since(since), acceptance)}
