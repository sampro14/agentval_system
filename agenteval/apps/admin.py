"""For whoever runs the server. Works on the database directly, so it needs no login.

    python -m agenteval.apps.admin teams                                   every team, its usage and its limits
    python -m agenteval.apps.admin reset-link ann@example.com              a link for choosing a new password
    python -m agenteval.apps.admin limits ann@example.com --spans 500000   change the limits of Ann's team

A limit is per calendar month. 0 means no limit, and "default" goes back to the server's setting.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agenteval.apps.api.routes.team import limits, reset_url
from agenteval.config import get_settings
from agenteval.storage.db import make_engine, make_sessionmaker
from agenteval.storage.models import Team
from agenteval.storage.repositories.teams import RESET_HOURS, AccountRepository, TeamStore


def _limit(text: str) -> int | None:
    if text == "default":
        return None
    if not text.isdigit():
        raise argparse.ArgumentTypeError('give a number, or "default"')
    return int(text)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="agenteval.apps.admin", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("teams")
    commands.add_parser("reset-link").add_argument("email")
    change = commands.add_parser("limits")
    change.add_argument("email", help="anyone in the team")
    change.add_argument("--spans", type=_limit, default=argparse.SUPPRESS)
    change.add_argument("--evals", type=_limit, default=argparse.SUPPRESS)
    return parser.parse_args(argv)


async def _describe(session: AsyncSession, team: Team) -> str:
    store = TeamStore(session, team.id)
    usage, members = await store.usage(), await store.members()
    span_limit, eval_limit = limits(team)
    return (
        f"{team.name}  ({', '.join(m.email for m in members)})\n"
        f"    this month: {usage.spans:,} of {f'{span_limit:,}' if span_limit else 'unlimited'} spans, "
        f"{usage.evals:,} of {f'{eval_limit:,}' if eval_limit else 'unlimited'} evaluations"
    )


async def run(args: argparse.Namespace, session: AsyncSession) -> int:
    if args.command == "teams":
        for team in await session.scalars(select(Team).order_by(Team.created_at)):
            print(await _describe(session, team))
        return 0
    accounts = AccountRepository(session)
    user = await accounts.user_by_email(args.email.lower())
    if user is None:
        print(f"no account for {args.email}", file=sys.stderr)
        return 1
    if args.command == "reset-link":
        print(f"Works once, for {RESET_HOURS} hour: {reset_url(await accounts.add_reset(user.id))}")
        return 0
    team = await TeamStore(session, user.team_id).team()
    if "spans" in args:
        team.span_limit = args.spans
    if "evals" in args:
        team.eval_limit = args.evals
    await session.commit()
    print(await _describe(session, team))
    return 0


async def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    engine = make_engine(get_settings().database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            return await run(args, session)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
