from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agenteval.config import get_settings
from agenteval.dev.regression import main
from agenteval.evaluation.comparison import Counts, exit_code, p_worse
from agenteval.evaluation.regression import compare
from agenteval.storage.models import Failure, Run
from agenteval.storage.repositories.runs import RunRepository, TrajectoryRepository
from tests.test_dashboard_api import build_app


def runs(task: str, passed: int, total: int, status: str = "", cost: float | None = 0.01) -> list[Run]:
    return [
        Run(
            id=f"{task}-{passed}-{total}-{i}-{cost}",
            model_config_={"task_id": task},
            status=status or ("succeeded" if i < passed else "failed"),
            final_score=1.0 if i < passed else 0.0,
            total_cost=cost,
            total_tokens=100,
            total_latency_ms=1000,
        )
        for i in range(total)
    ]


# --- the statistics ------------------------------------------------------------------------------


def test_p_worse_is_fishers_exact_test_for_one_task() -> None:
    assert p_worse([Counts(3, 3, 0, 3)]) == pytest.approx(1 / 20)
    assert p_worse([Counts(3, 3, 2, 3)]) == pytest.approx(0.5)
    assert p_worse([Counts(5, 5, 1, 5)]) == pytest.approx(6 / 252)
    assert p_worse([Counts(3, 3, 3, 3)]) == 1.0
    assert p_worse([Counts(0, 3, 3, 3)]) == pytest.approx(1.0)


def test_small_drops_across_tasks_add_up() -> None:
    drop = Counts(5, 5, 3, 5)
    assert p_worse([drop]) > 0.05
    assert p_worse([drop] * 4) < 0.05
    # Tasks that always pass carry no information and must not water the result down.
    assert p_worse([drop, Counts(5, 5, 5, 5)]) == pytest.approx(p_worse([drop]))


# --- the verdict ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "verdict"),
    [(0, 0, "no_signal"), (0, 1, "ok"), (5, 5, "ok"), (2, 5, "ok"), (5, 4, "possible_regression"), (5, 0, "regressed")],
)
def test_verdict(before: int, after: int, verdict: str) -> None:
    assert compare(runs("a", before, 5), runs("a", after, 5), {})["verdict"] == verdict


def test_one_broken_task_is_not_hidden_by_gains_elsewhere() -> None:
    report = compare(runs("a", 5, 5) + runs("b", 0, 5), runs("a", 0, 5) + runs("b", 5, 5), {})
    assert report["p_value"] > 0.05 and report["verdict"] == "regressed"
    assert [t["status"] for t in report["tasks"]] == ["regressed", "better"]


def test_acceptance_test_overrides_the_runs_own_score() -> None:
    after = runs("a", 5, 5)
    assert compare(runs("a", 5, 5, cost=1), after, {r.id: 0.0 for r in after})["verdict"] == "regressed"


def test_unfinished_runs_give_no_verdict() -> None:
    report = compare(runs("a", 3, 3), runs("a", 0, 3, status="running"), {})
    assert report["verdict"] == "incomplete" and len(report["unfinished_runs"]) == 3


def test_only_shared_tasks_are_compared() -> None:
    report = compare(runs("a", 3, 3) + runs("b", 3, 3), runs("a", 3, 3) + runs("c", 0, 3), {})
    assert (report["verdict"], report["only_in_baseline"], report["only_in_candidate"]) == ("ok", ["b"], ["c"])
    assert report["candidate"]["runs"] == 3
    with pytest.raises(ValueError, match="no task in common"):
        compare(runs("a", 1, 1), runs("b", 1, 1), {})


def test_cost_and_blame_are_reported_per_side() -> None:
    before, after = runs("a", 5, 5, cost=0.01), runs("a", 5, 5, cost=0.02)
    blame = Failure(run_id=after[0].id, category="PLANNING", stage="planner")
    report = compare(before, after, {}, [blame])
    assert report["baseline"]["failures"] == {}
    assert report["candidate"]["failures"] == {"PLANNING → planner": 1}
    assert exit_code(report) == 0
    assert exit_code(report, max_cost_increase=0.5) == 1
    assert exit_code(report, max_cost_increase=1.5) == 0
    unpriced = compare(before, runs("a", 5, 5, cost=None), {})
    assert exit_code(unpriced, max_cost_increase=0.5) == 2


def test_mean_cost_does_not_depend_on_how_often_each_task_ran() -> None:
    before = runs("cheap", 3, 3, cost=1) + runs("dear", 3, 3, cost=3)
    after = runs("cheap", 1, 1, cost=1) + runs("dear", 9, 9, cost=3)
    report = compare(before, after, {})
    assert report["baseline"]["mean_cost_usd"] == report["candidate"]["mean_cost_usd"] == 2


# --- API and command line ------------------------------------------------------------------------


@pytest.fixture
async def api(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[Any]:
    app = build_app(sessions, monkeypatch, tmp_path, dev=False)
    # The CLI closes its client, so hand out a new one each time.
    yield lambda: AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    get_settings.cache_clear()


async def finish(sessions: async_sessionmaker[AsyncSession], suite: str, passed: bool) -> None:
    async with sessions() as session:
        repo = RunRepository(session)
        for run in await repo.suite_runs(suite):
            await repo.finish(run, "succeeded", {"task_success": True, "cost_usd": 0.01, "total_tokens": 10})
            await TrajectoryRepository(session).add_evaluations(run.id, {"acceptance_passed": passed}, "acceptance_v1")


async def test_suite_lifecycle_through_the_command_line(
    api: Any, sessions: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("before", "after"):
        assert await main(["run", name, "--task", "change-password", "--repeat", "4"], api()) == 0
    assert await main(["compare", "before", "after"], api()) == 2  # still queued
    await finish(sessions, "before", True)
    await finish(sessions, "after", False)

    assert await main(["compare", "before", "after"], api()) == 1
    assert "Regression: the drop is larger than chance" in capsys.readouterr().out
    assert await main(["compare", "after", "before"], api()) == 0
    assert await main(["compare", "before", "missing"], api()) == 2

    async with api() as client:
        suites = (await client.get("/api/v1/suites")).json()
        plain = await client.post("/api/v1/runs", json={"task_id": "change-password"})
    assert [(s["name"], s["finished"], s["runs"], s["passed"]) for s in suites] == [
        ("after", 4, 4, 0),
        ("before", 4, 4, 4),
    ]
    assert suites[0]["total_cost_usd"] == pytest.approx(0.04)
    assert plain.json()["suite"] is None


async def test_suite_requests_are_checked_before_anything_is_queued(api: Any) -> None:
    async with api() as client:

        async def post(**body: Any) -> int:
            return (await client.post("/api/v1/suites", json={"name": "s", **body})).status_code

        assert await post(task_ids=["nope"]) == 404
        assert await post(repeat=20) == 422  # 6 tasks x 20 is over the limit
        assert await post(name="has spaces") == 422
        assert (await client.get("/api/v1/suites")).json() == []
        assert await post(repeat=1) == 202
        assert await post(repeat=1) == 409
        assert len((await client.get("/api/v1/suites")).json()[0]["tasks"]) == 6
