from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agenteval.config import DEFAULT_MODELS, Settings, get_settings
from agenteval.llm.pricing import call_cost
from agenteval.llm.provider import FakeProvider, LLMResponse
from agenteval.observability.events import MeteredLLM
from agenteval.storage.repositories.runs import RunRepository
from agenteval.workers.run_worker import execute_run
from tests.conftest import FakeSandbox, scripted_llm
from tests.test_dashboard_api import build_app

M = 1_000_000


class NamedModel:
    """The scripted LLM, but answering as a given model."""

    def __init__(self, model: str, inner: FakeProvider | None = None):
        self.model, self.inner = model, inner or scripted_llm()

    async def complete(self, system: str, prompt: str) -> LLMResponse:
        response = await self.inner.complete(system, prompt)
        response.model = self.model
        return response


@pytest.fixture
async def client(
    sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[AsyncClient]:
    app = build_app(sessions, monkeypatch, tmp_path, dev=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    get_settings.cache_clear()


def test_every_default_model_has_a_price() -> None:
    assert all(call_cost(model, 1, 1) is not None for model in DEFAULT_MODELS.values())


def test_cost_uses_input_and_output_rates_and_ignores_the_snapshot_date() -> None:
    assert call_cost("claude-opus-5", M, M) == pytest.approx(30)
    assert call_cost("claude-haiku-4-5-20251001", M, M) == pytest.approx(6)
    assert call_cost("gpt-6-sol-2026-09-01", 100_000, 0) == pytest.approx(0.2)


def test_unknown_model_is_none_not_free_and_overrides_win() -> None:
    assert call_cost("mystery-model", 10, 10) is None
    assert call_cost("mystery-model", M, M, overrides={"mystery-model": (1, 2)}) == pytest.approx(3)
    assert call_cost("claude-opus-5", M, 0, overrides={"claude-opus-5": (4, 20)}) == pytest.approx(4)


def test_long_prompts_pay_the_long_rate_only_above_the_threshold() -> None:
    assert call_cost("gpt-6-sol", 272_000, 0) == pytest.approx(0.544)
    assert call_cost("gpt-6-sol", 272_001, 1000) == pytest.approx((272_001 * 4 + 1000 * 15) / M)


@pytest.mark.parametrize(
    ("model", "at", "expected"),
    [
        ("gemini-3.8-flash", datetime(2026, 12, 31, 23, 59, tzinfo=UTC), 4.5),
        ("gemini-3.8-flash", datetime(2027, 1, 1, tzinfo=UTC), 9.0),
        ("deepseek-v4-pro", datetime(2026, 12, 30, 6, tzinfo=UTC), 5.28),  # Wednesday, peak
        ("deepseek-v4-pro", datetime(2026, 12, 30, 4, tzinfo=UTC), 2.64),  # between the peaks
        ("deepseek-v4-pro", datetime(2026, 12, 27, 6, tzinfo=UTC), 2.64),  # Sunday
    ],
)
def test_prices_that_depend_on_when_the_call_was_made(model: str, at: datetime, expected: float) -> None:
    assert call_cost(model, M, M, at) == pytest.approx(expected)


async def test_one_unpriced_call_makes_the_step_cost_unknown() -> None:
    inner = NamedModel("claude-opus-5")
    llm = MeteredLLM(inner)
    await llm.complete("s", "p" * 400)
    assert llm.cost_usd is not None and llm.cost_usd > 0
    inner.model = "mystery-model"
    await llm.complete("s", "p")
    inner.model = "claude-opus-5"
    await llm.complete("s", "p")
    assert llm.cost_usd is None


async def _run(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, llm: NamedModel, sandbox: FakeSandbox
) -> str:
    async with sessions() as session:
        run = await RunRepository(session).create(
            "t", "software_engineering", {"llm_model": llm.model, "max_repair_iterations": 0}
        )
    await execute_run(run.id, sessions, settings, llm=llm, sandbox=sandbox)
    return run.id


async def test_run_cost_is_the_sum_of_its_steps_and_failed_runs_count_toward_cost_per_solved(
    client: AsyncClient,
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    sandbox_factory: Callable[[list[int]], FakeSandbox],
) -> None:
    solved = await _run(sessions, settings, NamedModel("claude-opus-5"), sandbox_factory([0]))
    failed = await _run(sessions, settings, NamedModel("claude-opus-5"), sandbox_factory([1]))
    await _run(sessions, settings, NamedModel("mystery-model"), sandbox_factory([0]))

    runs = {r["id"]: r for r in (await client.get("/api/v1/runs")).json()}
    events = (await client.get(f"/api/v1/runs/{solved}/trajectory")).json()
    assert runs[solved]["total_cost"] == pytest.approx(sum(e["token_usage"]["cost_usd"] for e in events))
    total = runs[solved]["total_cost"] + runs[failed]["total_cost"]

    costs = (await client.get("/api/v1/costs")).json()
    assert costs["total_cost_usd"] == pytest.approx(total)
    assert (costs["runs"], costs["unpriced_runs"], costs["solved_runs"]) == (3, 1, 1)
    assert costs["cost_per_solved_usd"] == pytest.approx(total)
    assert [(b["name"], b["count"], b["unpriced"]) for b in costs["by_model"]] == [
        ("claude-opus-5", 2, 0),
        ("mystery-model", 1, 1),
    ]
    assert sum(b["cost_usd"] for b in costs["by_agent"]) == pytest.approx(total)
    assert "execute" not in {b["name"] for b in costs["by_agent"]}  # makes no LLM calls


async def test_a_run_that_errors_still_records_what_it_spent(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, sandbox_factory: Callable[[list[int]], FakeSandbox]
) -> None:
    llm = NamedModel("claude-opus-5", FakeProvider(lambda s, p: "not json"))
    run_id = await _run(sessions, settings, llm, sandbox_factory([0]))
    async with sessions() as session:
        run = await RunRepository(session).get(run_id)
    assert run is not None and run.status == "error"
    assert run.total_cost and run.total_tokens
    assert run.final_score is None


async def test_costs_with_no_runs(client: AsyncClient) -> None:
    costs = (await client.get("/api/v1/costs?days=7")).json()
    assert (costs["runs"], costs["total_cost_usd"], costs["cost_per_solved_usd"]) == (0, 0, None)
    assert (await client.get("/api/v1/costs?days=0")).status_code == 422
