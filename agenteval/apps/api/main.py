import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agenteval.apps.api.auth import Throttle
from agenteval.apps.api.routes import costs, dev, evals, meta, runs, suites, team, traces
from agenteval.config import get_settings
from agenteval.dev.stage import DEV_DIR
from agenteval.storage.db import make_engine, make_sessionmaker
from agenteval.storage.repositories.teams import AccountRepository
from agenteval.workers.queue import RedisRunQueue

log = logging.getLogger("agenteval.api")


async def clean_up_hourly(sessions: async_sessionmaker[AsyncSession], retention_days: int) -> None:
    while True:
        try:
            async with sessions() as session:
                if deleted := await AccountRepository(session).clean_up(retention_days):
                    log.info("deleted %d spans older than %d days", deleted, retention_days)
        except (SQLAlchemyError, OSError) as exc:  # the database may be away for a moment; the next round retries
            log.warning("clean-up failed: %s", type(exc).__name__)
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    redis = Redis.from_url(settings.redis_url)
    app.state.sessions = make_sessionmaker(engine)
    app.state.queue = RedisRunQueue(redis, settings.run_queue)
    clean_up = asyncio.create_task(clean_up_hourly(app.state.sessions, settings.trace_retention_days))
    yield
    clean_up.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await clean_up
    await redis.aclose()
    await engine.dispose()


class BodyLimit:
    """Refuses request bodies over the limit, counting bytes as they arrive rather than trusting Content-Length."""

    def __init__(self, app: ASGIApp, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        seen = 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > self.limit:
                raise HTTPException(413, f"the request is over the {self.limit // 1_000_000} MB limit")
            return message

        await self.app(scope, counted if scope["type"] == "http" else receive, send)


MAX_BODY = 20_000_000


def create_app(use_lifespan: bool = True) -> FastAPI:
    app = FastAPI(title="AgentEval", version="0.1.0", lifespan=lifespan if use_lifespan else None)
    settings = get_settings()
    app.add_middleware(BodyLimit, limit=MAX_BODY)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        # Login cookies. Never together with "*", which would let any website act as the logged-in user.
        allow_credentials="*" not in settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    # Used by the one-agent-at-a-time endpoints; tests replace these with fakes.
    app.state.stage_deps = dev.default_stage_deps
    app.state.dev_dir = DEV_DIR
    app.state.stage_running = set()
    app.state.throttle = Throttle()  # wrong passwords
    app.state.open_throttle = Throttle(failures=20)  # every use of the endpoints that need no login
    for router in (team.router, evals.router, traces.router):
        app.include_router(router)
    if not settings.hosted:
        for router in (runs.router, suites.router, costs.router, meta.router, dev.router):
            app.include_router(router)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
