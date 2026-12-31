from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from agenteval.storage.models import AgentEvent, Evaluation, Failure, Repair, Run


class RunRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, task: str, workflow: str, model_config: dict[str, Any]) -> Run:
        run = Run(task=task, workflow=workflow, model_config_=model_config)
        self.session.add(run)
        await self.session.commit()
        return run

    async def get(self, run_id: str) -> Run | None:
        return await self.session.get(Run, run_id)

    async def list_runs(self, limit: int = 50) -> list[Run]:
        result = await self.session.scalars(select(Run).order_by(Run.created_at.desc()).limit(limit))
        return list(result)

    async def created_since(self, since: datetime) -> list[Run]:
        return list(await self.session.scalars(select(Run).where(Run.created_at >= since)))

    async def suite_runs(self, name: str | None = None) -> list[Run]:
        """The runs of one regression suite, or of every suite, oldest first."""
        suite = Run.model_config_["suite"].as_string()
        query = select(Run).where(suite.is_not(None) if name is None else suite == name).order_by(Run.created_at)
        return list(await self.session.scalars(query))

    async def mark_running(self, run: Run) -> None:
        run.status = "running"
        run.started_at = datetime.now(UTC)
        await self.session.commit()

    async def finish(
        self, run: Run, status: str, metrics: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        run.status = status
        run.error = error
        run.completed_at = datetime.now(UTC)
        if metrics:
            run.total_tokens = metrics.get("total_tokens")
            run.total_latency_ms = metrics.get("total_latency_ms")
            run.total_cost = metrics.get("cost_usd")
            if "task_success" in metrics:  # a run that errored has usage but was never scored
                run.final_score = 1.0 if metrics["task_success"] else 0.0
        await self.session.commit()


class TrajectoryRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def add_events(self, run_id: str, events: list[dict[str, Any]]) -> None:
        seq = (
            await self.session.scalar(
                select(func.coalesce(func.max(AgentEvent.seq), 0)).where(AgentEvent.run_id == run_id)
            )
            or 0
        )
        for offset, event in enumerate(events, start=1):
            self.session.add(
                AgentEvent(
                    id=event["event_id"],
                    run_id=run_id,
                    seq=seq + offset,
                    agent_name=event["agent"],
                    event_type=event["event_type"],
                    output=event["output"],
                    status=event["status"],
                    latency_ms=event["latency_ms"],
                    token_usage=event["token_usage"],
                    created_at=datetime.fromisoformat(event["timestamp"]),
                )
            )
        await self.session.commit()

    async def add_failure(self, run_id: str, failure: dict[str, Any]) -> Failure:
        row = Failure(
            run_id=run_id,
            stage=failure["stage"],
            category=failure["category"],
            root_cause=failure["root_cause"],
            confidence=failure["confidence"],
            evidence=failure["evidence"],
            recommended_action=failure.get("recommended_action"),
            attribution_method=failure.get("attribution_method"),
        )
        self.session.add(row)
        await self.session.commit()
        return row

    async def add_repair(self, run_id: str, failure_id: str | None, repair: dict[str, Any]) -> None:
        self.session.add(
            Repair(
                run_id=run_id,
                failure_id=failure_id,
                iteration=repair["iteration"],
                action=repair["action"],
                result={"files_modified": repair["files_modified"]},
                status="applied",
            )
        )
        await self.session.commit()

    async def resolve_failures(self, run_id: str) -> None:
        for failure in await self.failures(run_id):
            failure.resolved = True
        await self.session.commit()

    async def add_evaluations(self, run_id: str, metrics: dict[str, Any], evaluator: str) -> None:
        for metric, value in metrics.items():
            self.session.add(Evaluation(run_id=run_id, metric=metric, score=float(value), evaluator=evaluator))
        await self.session.commit()

    async def events(self, run_id: str, after_seq: int = 0) -> list[AgentEvent]:
        """Events in order; with after_seq, only those newer than it (for cheap polling)."""
        result = await self.session.scalars(
            select(AgentEvent).where(AgentEvent.run_id == run_id, AgentEvent.seq > after_seq).order_by(AgentEvent.seq)
        )
        return list(result)

    async def events_since(self, since: datetime) -> list[AgentEvent]:
        """Events of every run created since then, without their (large) outputs."""
        query = (
            select(AgentEvent)
            .options(load_only(AgentEvent.run_id, AgentEvent.agent_name, AgentEvent.token_usage))
            .join(Run, Run.id == AgentEvent.run_id)
            .where(Run.created_at >= since)
        )
        return list(await self.session.scalars(query))

    async def failures_of(self, run_ids: list[str]) -> list[Failure]:
        return list(await self.session.scalars(select(Failure).where(Failure.run_id.in_(run_ids))))

    async def metric_by_run(self, run_ids: list[str], metric: str) -> dict[str, float]:
        """The value of one evaluation metric for each run that has it."""
        if not run_ids:
            return {}
        rows = await self.session.execute(
            select(Evaluation.run_id, Evaluation.score).where(
                Evaluation.run_id.in_(run_ids), Evaluation.metric == metric
            )
        )
        return {run_id: score for run_id, score in rows}

    async def failures(self, run_id: str) -> list[Failure]:
        return list(await self.session.scalars(select(Failure).where(Failure.run_id == run_id)))

    async def evaluations(self, run_id: str) -> list[Evaluation]:
        return list(await self.session.scalars(select(Evaluation).where(Evaluation.run_id == run_id)))
