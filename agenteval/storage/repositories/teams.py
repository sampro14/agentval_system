"""Accounts and customer data. `TeamStore` is bound to one team, and is the only way routes reach that data."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from agenteval.storage.models import ApiKey, EvalRun, Invite, LoginSession, PasswordReset, Team, TraceSpan, Usage, User

SESSION_DAYS = 14
INVITE_DAYS = 7
RESET_HOURS = 1


def hash_token(token: str) -> str:
    """Tokens are long and random, so a plain fast hash is enough. Passwords are not: see auth.py."""
    return hashlib.sha256(token.encode()).hexdigest()


def this_month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def _in_days(days: int) -> datetime:
    return datetime.now(UTC) + timedelta(days=days)


class AccountRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def user_by_email(self, email: str) -> User | None:
        user: User | None = await self.session.scalar(select(User).where(User.email == email))
        return user

    async def use_invite(self, token: str) -> str | None:
        """The team an invite is for. Deletes it in the same statement, so two people can't both use it."""
        team_id: str | None = await self.session.scalar(
            delete(Invite)
            .where(Invite.token_hash == hash_token(token), Invite.expires_at > datetime.now(UTC))
            .returning(Invite.team_id)
        )
        return team_id

    async def add_user(self, email: str, password_hash: str, *, team_id: str | None, team_name: str = "") -> User:
        """Create a member of an existing team, or the owner of a new one if team_id is None. Commits."""
        role = "owner" if team_id is None else "member"
        if team_id is None:
            team = Team(name=team_name)
            self.session.add(team)
            await self.session.flush()
            team_id = team.id
        user = User(email=email, password_hash=password_hash, team_id=team_id, role=role)
        self.session.add(user)
        await self.session.commit()
        return user

    async def start_session(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        self.session.add(LoginSession(token_hash=hash_token(token), user_id=user.id, expires_at=_in_days(SESSION_DAYS)))
        await self.session.commit()
        return token

    async def end_session(self, token: str) -> None:
        await self.session.execute(delete(LoginSession).where(LoginSession.token_hash == hash_token(token)))
        await self.session.commit()

    async def user_by_session(self, token: str) -> User | None:
        user: User | None = await self.session.scalar(
            select(User)
            .join(LoginSession, LoginSession.user_id == User.id)
            .where(LoginSession.token_hash == hash_token(token), LoginSession.expires_at > datetime.now(UTC))
        )
        return user

    async def add_reset(self, user_id: str) -> str:
        """A token that lets its holder choose a new password, once. Replaces any earlier one."""
        token = secrets.token_urlsafe(32)
        await self.session.execute(delete(PasswordReset).where(PasswordReset.user_id == user_id))
        expires = datetime.now(UTC) + timedelta(hours=RESET_HOURS)
        self.session.add(PasswordReset(token_hash=hash_token(token), user_id=user_id, expires_at=expires))
        await self.session.commit()
        return token

    async def use_reset(self, token: str, password_hash: str) -> User | None:
        user_id = await self.session.scalar(
            delete(PasswordReset)
            .where(PasswordReset.token_hash == hash_token(token), PasswordReset.expires_at > datetime.now(UTC))
            .returning(PasswordReset.user_id)
        )
        user = await self.session.get(User, user_id) if user_id else None
        if user:
            await self.set_password(user, password_hash)
        return user

    async def set_password(self, user: User, password_hash: str) -> None:
        """Also logs the user out everywhere, in case the old password was stolen."""
        user.password_hash = password_hash
        await self.session.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        await self.session.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
        await self.session.commit()

    async def clean_up(self, trace_retention_days: int) -> int:
        """Delete expired tokens and old traces. Returns how many spans were deleted."""
        now = datetime.now(UTC)
        for table in (LoginSession, Invite, PasswordReset):
            await self.session.execute(delete(table).where(table.expires_at <= now))
        deleted = 0
        if trace_retention_days:
            cutoff = int((now - timedelta(days=trace_retention_days)).timestamp() * 1e9)
            done: Any = await self.session.execute(delete(TraceSpan).where(TraceSpan.start_ns < cutoff))
            deleted = done.rowcount
        await self.session.commit()
        return deleted

    async def team_by_key(self, key: str) -> str | None:
        team_id: str | None = await self.session.scalar(
            select(ApiKey.team_id).where(ApiKey.key_hash == hash_token(key), ApiKey.revoked_at.is_(None))
        )
        return team_id


class TeamStore:
    def __init__(self, session: AsyncSession, team_id: str):
        self.session, self.team_id = session, team_id

    # --- the team itself ---

    async def team(self) -> Team:
        return await self.session.get_one(Team, self.team_id)

    async def members(self) -> list[User]:
        query = select(User).where(User.team_id == self.team_id).order_by(User.created_at)
        return list(await self.session.scalars(query))

    async def member(self, user_id: str) -> User | None:
        user: User | None = await self.session.scalar(
            select(User).where(User.id == user_id, User.team_id == self.team_id)
        )
        return user

    async def _owners(self) -> set[str]:
        """Locks the team first, so two owners can't remove each other at the same moment and leave none."""
        await self.session.execute(select(Team.id).where(Team.id == self.team_id).with_for_update())
        query = select(User.id).where(User.team_id == self.team_id, User.role == "owner")
        return set(await self.session.scalars(query))

    async def set_role(self, user: User, role: str) -> bool:
        """False if that would leave the team without an owner."""
        allowed = role == "owner" or bool(await self._owners() - {user.id})
        if allowed:
            user.role = role
        await self.session.commit()
        return allowed

    async def remove_member(self, user: User) -> bool:
        """False if that would leave the team without an owner."""
        allowed = bool(await self._owners() - {user.id})
        if allowed:
            await self._delete_users(User.id == user.id)
        await self.session.commit()
        return allowed

    async def _delete_users(self, which: ColumnElement[bool]) -> None:
        ids = select(User.id).where(which)
        await self.session.execute(delete(LoginSession).where(LoginSession.user_id.in_(ids)))
        await self.session.execute(delete(PasswordReset).where(PasswordReset.user_id.in_(ids)))
        await self.session.execute(delete(User).where(which))

    async def delete_team(self) -> None:
        """Everything this team ever sent, its people, and the team."""
        for table in (TraceSpan, EvalRun, ApiKey, Invite, Usage):
            await self.session.execute(delete(table).where(table.team_id == self.team_id))
        await self._delete_users(User.team_id == self.team_id)
        await self.session.execute(delete(Team).where(Team.id == self.team_id))
        await self.session.commit()

    # --- usage ---

    async def usage(self) -> Usage:
        """What the team sent this month."""
        month = this_month()
        found = await self.session.get(Usage, (self.team_id, month))
        return found or Usage(team_id=self.team_id, month=month, spans=0, evals=0)

    async def _count(self, *, spans: int = 0, evals: int = 0) -> None:
        """Adds to this month's usage in one statement, so parallel uploads can't lose each other's counts."""
        row = {"team_id": self.team_id, "month": this_month(), "spans": spans, "evals": evals}
        statement = self._insert(Usage).values(row)
        await self.session.execute(
            statement.on_conflict_do_update(
                index_elements=[Usage.team_id, Usage.month],
                set_={"spans": Usage.spans + spans, "evals": Usage.evals + evals},
            )
        )

    def _insert(self, table: Any) -> Any:
        dialect = postgresql if self.session.get_bind().dialect.name == "postgresql" else sqlite
        return dialect.insert(table)

    async def keys(self) -> list[ApiKey]:
        query = select(ApiKey).where(ApiKey.team_id == self.team_id, ApiKey.revoked_at.is_(None))
        return list(await self.session.scalars(query.order_by(ApiKey.created_at)))

    async def add_key(self, name: str) -> tuple[ApiKey, str]:
        """The stored row and the key itself, which can't be read back later."""
        key = f"aek_{secrets.token_urlsafe(32)}"
        row = ApiKey(team_id=self.team_id, name=name, prefix=key[:10], key_hash=hash_token(key))
        self.session.add(row)
        await self.session.commit()
        return row, key

    async def revoke_key(self, key_id: str) -> bool:
        found = await self.session.scalar(
            update(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.team_id == self.team_id, ApiKey.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
            .returning(ApiKey.id)
        )
        await self.session.commit()
        return found is not None

    async def add_invite(self) -> str:
        token = secrets.token_urlsafe(32)
        self.session.add(Invite(token_hash=hash_token(token), team_id=self.team_id, expires_at=_in_days(INVITE_DAYS)))
        await self.session.commit()
        return token

    async def set_alert_url(self, url: str | None) -> None:
        (await self.team()).alert_webhook_url = url
        await self.session.commit()

    # --- evaluations ---

    async def baseline(self, suite: str) -> EvalRun | None:
        run: EvalRun | None = await self.session.scalar(
            select(EvalRun)
            .where(EvalRun.team_id == self.team_id, EvalRun.suite == suite, EvalRun.is_baseline)
            .order_by(EvalRun.created_at)
            .limit(1)
        )
        return run

    async def add_eval(self, **values: Any) -> EvalRun:
        run = EvalRun(team_id=self.team_id, **values)
        self.session.add(run)
        await self._count(evals=1)
        await self.session.commit()
        return run

    async def evals(self, limit: int) -> list[EvalRun]:
        """Newest first, without their (large) results."""
        query = (
            select(EvalRun)
            .options(defer(EvalRun.results), defer(EvalRun.comparison))
            .where(EvalRun.team_id == self.team_id)
            .order_by(EvalRun.created_at.desc())
            .limit(limit)
        )
        return list(await self.session.scalars(query))

    async def eval(self, eval_id: str) -> EvalRun | None:
        run: EvalRun | None = await self.session.scalar(
            select(EvalRun).where(EvalRun.id == eval_id, EvalRun.team_id == self.team_id)
        )
        return run

    async def make_baseline(self, run: EvalRun) -> None:
        await self.session.execute(
            update(EvalRun)
            .where(EvalRun.team_id == self.team_id, EvalRun.suite == run.suite)
            .values(is_baseline=EvalRun.id == run.id)
        )
        await self.session.commit()

    # --- traces ---

    async def add_spans(self, spans: list[dict[str, Any]]) -> None:
        """Exporters resend a batch when a reply gets lost, so a span that is already stored is skipped."""
        rows = [{"team_id": self.team_id, **s} for s in spans]
        added = 0
        for i in range(0, len(rows), 500):  # databases limit the number of values in one statement
            insert = self._insert(TraceSpan).values(rows[i : i + 500]).on_conflict_do_nothing()
            done: Any = await self.session.execute(insert)
            added += done.rowcount
        await self._count(spans=added)
        await self.session.commit()

    async def recent_traces(self, since_ns: int, limit: int) -> dict[str, list[TraceSpan]]:
        """The newest traces with their spans, newest first."""
        started = func.min(TraceSpan.start_ns)
        recent = (
            select(TraceSpan.trace_id)
            .where(TraceSpan.team_id == self.team_id, TraceSpan.start_ns >= since_ns)
            .group_by(TraceSpan.trace_id)
            .order_by(started.desc())
            .limit(limit)
        )
        traces: dict[str, list[TraceSpan]] = {t: [] for t in await self.session.scalars(recent)}
        spans = select(TraceSpan).where(TraceSpan.team_id == self.team_id, TraceSpan.trace_id.in_(traces))
        for span in await self.session.scalars(spans):
            traces[span.trace_id].append(span)
        return traces

    async def trace(self, trace_id: str) -> list[TraceSpan]:
        query = select(TraceSpan).where(TraceSpan.team_id == self.team_id, TraceSpan.trace_id == trace_id)
        return list(await self.session.scalars(query))
