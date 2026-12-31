"""Who is calling: a person with a login cookie, or an agent with an API key.

API keys can only send data in. Reading it back needs a login, so a key leaked from CI exposes nothing.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import time
from collections import defaultdict

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from agenteval.apps.api.routes.runs import get_session
from agenteval.storage.models import User
from agenteval.storage.repositories.teams import AccountRepository, TeamStore

COOKIE = "agenteval_session"

# One of the scrypt settings OWASP recommends for passwords: about 32 MB of memory per attempt.
_SCRYPT = {"n": 2**15, "r": 8, "p": 3, "maxmem": 2**26}


def _derive(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)


async def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{(await asyncio.to_thread(_derive, password, salt)).hex()}"


_NOBODY = f"{'00' * 16}:{'00' * 32}"


async def check_password(password: str, stored: str | None) -> bool:
    """Does the same work when there is no such user, so timing doesn't reveal which emails have accounts."""
    salt, expected = (stored or _NOBODY).split(":")
    actual = await asyncio.to_thread(_derive, password, bytes.fromhex(salt))
    return hmac.compare_digest(actual, bytes.fromhex(expected)) and stored is not None


class Throttle:
    """A few attempts per key, then a wait. Slows down password guessing. Kept per API process."""

    def __init__(self, failures: int = 10, window_s: float = 900):
        self.failures, self.window_s = failures, window_s
        self._failed: dict[tuple[str, str], list[float]] = defaultdict(list)

    def check(self, key: tuple[str, str]) -> None:
        cutoff = time.monotonic() - self.window_s
        for known in [k for k, times in self._failed.items() if times[-1] < cutoff]:
            del self._failed[known]
        if len(self._failed.get(key, ())) >= self.failures:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "too many attempts; try again in 15 minutes")

    def failed(self, key: tuple[str, str]) -> None:
        self._failed[key].append(time.monotonic())

    def succeeded(self, key: tuple[str, str]) -> None:
        self._failed.pop(key, None)


async def current_user(request: Request, session: AsyncSession = Depends(get_session)) -> User:
    token = request.cookies.get(COOKIE)
    user = await AccountRepository(session).user_by_session(token) if token else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "log in first")
    return user


async def reader(user: User = Depends(current_user), session: AsyncSession = Depends(get_session)) -> TeamStore:
    """The logged-in person's team."""
    return TeamStore(session, user.team_id)


async def owner(user: User = Depends(current_user), session: AsyncSession = Depends(get_session)) -> TeamStore:
    """The logged-in person's team, if they may change it."""
    if user.role != "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only a team owner can do this")
    return TeamStore(session, user.team_id)


async def writer(request: Request, session: AsyncSession = Depends(get_session)) -> TeamStore:
    """The team whose API key was sent."""
    scheme, _, key = request.headers.get("authorization", "").partition(" ")
    team_id = await AccountRepository(session).team_by_key(key.strip()) if scheme.lower() == "bearer" else None
    if team_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "send a valid API key as 'Authorization: Bearer aek_...'")
    return TeamStore(session, team_id)
