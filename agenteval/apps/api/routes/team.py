"""Accounts, team members, API keys and alerts."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agenteval.apps.api import alerts, mail
from agenteval.apps.api.auth import COOKIE, Throttle, check_password, current_user, hash_password, owner, reader
from agenteval.apps.api.routes.runs import get_session
from agenteval.config import get_settings
from agenteval.storage.models import Team, User
from agenteval.storage.repositories.teams import RESET_HOURS, SESSION_DAYS, AccountRepository, TeamStore

router = APIRouter(prefix="/api/v1", tags=["team"])


NewPassword = Annotated[str, Field(min_length=12, max_length=200)]


class Email(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    @field_validator("email", mode="after")
    @classmethod
    def _lowercase(cls, value: str) -> str:
        return value.lower()


class Credentials(Email):
    password: str = Field(min_length=1, max_length=200)


class SignUp(Credentials):
    password: NewPassword
    team_name: str = Field(default="", max_length=100)
    invite: str | None = Field(default=None, max_length=100)


class Reset(BaseModel):
    token: str = Field(max_length=100)
    password: NewPassword


class PasswordChange(BaseModel):
    current: str = Field(max_length=200)
    password: NewPassword


class Password(BaseModel):
    password: str = Field(max_length=200)


class Role(BaseModel):
    role: Literal["owner", "member"]


class Me(BaseModel):
    email: str
    team: str
    role: str


class Member(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    role: str
    created_at: datetime


class UsageOut(BaseModel):
    """This calendar month, in UTC. A limit of 0 means there is none."""

    spans: int
    span_limit: int
    evals: int
    eval_limit: int


class KeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    prefix: str
    created_at: datetime


class NewKey(KeyOut):
    key: str  # shown once


class TeamOut(BaseModel):
    name: str
    members: list[Member]
    keys: list[KeyOut]
    alerts_on: bool  # the webhook URL itself is a secret, so it isn't sent back
    alert_hosts: list[str]
    usage: UsageOut
    trace_retention_days: int


class Name(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class AlertUrl(BaseModel):
    url: str | None = Field(default=None, max_length=2000)


def limits(team: Team) -> tuple[int, int]:
    """Spans and evaluations this team may send per month. 0 means no limit."""
    settings = get_settings()
    return (
        settings.monthly_spans if team.span_limit is None else team.span_limit,
        settings.monthly_evals if team.eval_limit is None else team.eval_limit,
    )


async def within_limits(store: TeamStore, kind: Literal["spans", "evals"]) -> None:
    """Refuses more data once this month's limit is reached. The upload that crosses it is still accepted."""
    limit = limits(await store.team())[kind == "evals"]
    if limit and getattr(await store.usage(), kind) >= limit:
        raise HTTPException(429, f"your team has used its {limit:,} {kind} for this month")


async def _log_in(user: User, response: Response, session: AsyncSession) -> Me:
    token = await AccountRepository(session).start_session(user)
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        secure=get_settings().cookie_secure,
        samesite="lax",
    )
    return Me(email=user.email, team=(await TeamStore(session, user.team_id).team()).name, role=user.role)


def _address(request: Request) -> str:
    return request.client.host if request.client else ""


def _limit(request: Request, action: str) -> None:
    """These endpoints are open to anyone and do slow work, so each address gets a limited number of tries."""
    throttle: Throttle = request.app.state.open_throttle
    throttle.check((action, _address(request)))
    throttle.failed((action, _address(request)))


@router.post("/auth/signup", response_model=Me, status_code=status.HTTP_201_CREATED)
async def sign_up(
    body: SignUp, request: Request, response: Response, session: AsyncSession = Depends(get_session)
) -> Me:
    """Join a team with an invite, or create a new team where the server allows it."""
    _limit(request, "signup")
    accounts = AccountRepository(session)
    team_id = None
    if body.invite is None:
        if not get_settings().allow_signup:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "this server needs an invite to sign up")
        if not body.team_name.strip():
            raise HTTPException(422, "a new team needs a name")
    password_hash = await hash_password(body.password)
    if body.invite is not None:
        team_id = await accounts.use_invite(body.invite)
        if team_id is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "this invite has expired or was already used")
    try:
        user = await accounts.add_user(body.email, password_hash, team_id=team_id, team_name=body.team_name.strip())
    except IntegrityError:
        await session.rollback()  # also puts the invite back
        raise HTTPException(status.HTTP_409_CONFLICT, "this email already has an account") from None
    return await _log_in(user, response, session)


@router.post("/auth/login", response_model=Me)
async def log_in(
    body: Credentials, request: Request, response: Response, session: AsyncSession = Depends(get_session)
) -> Me:
    throttle: Throttle = request.app.state.throttle
    caller = (body.email, _address(request))
    throttle.check(caller)
    user = await AccountRepository(session).user_by_email(body.email)
    if not await check_password(body.password, user.password_hash if user else None) or user is None:
        throttle.failed(caller)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong email or password")
    throttle.succeeded(caller)
    return await _log_in(user, response, session)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def log_out(request: Request, response: Response, session: AsyncSession = Depends(get_session)) -> None:
    if token := request.cookies.get(COOKIE):
        await AccountRepository(session).end_session(token)
    response.delete_cookie(COOKIE)


def reset_url(token: str) -> str:
    return f"{get_settings().dashboard_url.rstrip('/')}/login?reset={token}"


async def _email_reset_link(sessions: async_sessionmaker[AsyncSession], email: str) -> None:
    async with sessions() as session:
        accounts = AccountRepository(session)
        user = await accounts.user_by_email(email)
        if user is None:
            return
        url = reset_url(await accounts.add_reset(user.id))
    text = (
        f"Choose a new AgentEval password here. The link works once, for {RESET_HOURS} hour:\n\n{url}\n\n"
        "If you didn't ask for this, ignore this email. Your password stays the same."
    )
    await mail.send(get_settings(), user.email, "Reset your AgentEval password", text)


@router.post("/auth/forgot", status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(body: Email, request: Request, background: BackgroundTasks) -> dict[str, str]:
    """Emails a link for choosing a new password.

    The account is looked up after the reply has gone out, so neither the reply nor its timing shows whether it exists.
    """
    if not get_settings().smtp_host:
        raise HTTPException(409, "this server can't send email; ask a team owner for a reset link")
    _limit(request, "forgot")
    background.add_task(_email_reset_link, request.app.state.sessions, body.email)
    return {"detail": "if this email has an account, a link is on its way"}


@router.post("/auth/reset", response_model=Me)
async def reset_password(
    body: Reset, request: Request, response: Response, session: AsyncSession = Depends(get_session)
) -> Me:
    _limit(request, "reset")
    user = await AccountRepository(session).use_reset(body.token, await hash_password(body.password))
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this link has expired or was already used")
    return await _log_in(user, response, session)


async def _confirm(request: Request, user: User, password: str) -> None:
    """Ask for the password again, with the same limit on wrong guesses as logging in."""
    throttle: Throttle = request.app.state.throttle
    caller = (user.email, _address(request))
    throttle.check(caller)
    if not await check_password(password, user.password_hash):
        throttle.failed(caller)
        raise HTTPException(status.HTTP_403_FORBIDDEN, "wrong password")


@router.post("/auth/password", response_model=Me)
async def change_password(
    body: PasswordChange,
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> Me:
    """Logs out every other device."""
    await _confirm(request, user, body.current)
    await AccountRepository(session).set_password(user, await hash_password(body.password))
    return await _log_in(user, response, session)


@router.get("/auth/me", response_model=Me)
async def me(user: User = Depends(current_user), store: TeamStore = Depends(reader)) -> Me:
    return Me(email=user.email, team=(await store.team()).name, role=user.role)


@router.get("/team", response_model=TeamOut)
async def get_team(store: TeamStore = Depends(reader)) -> TeamOut:
    team, usage, settings = await store.team(), await store.usage(), get_settings()
    span_limit, eval_limit = limits(team)
    return TeamOut(
        name=team.name,
        members=[Member.model_validate(m) for m in await store.members()],
        keys=[KeyOut.model_validate(k) for k in await store.keys()],
        alerts_on=team.alert_webhook_url is not None,
        alert_hosts=settings.alert_hosts,
        usage=UsageOut(spans=usage.spans, span_limit=span_limit, evals=usage.evals, eval_limit=eval_limit),
        trace_retention_days=settings.trace_retention_days,
    )


@router.post("/team/keys", response_model=NewKey, status_code=status.HTTP_201_CREATED)
async def create_key(body: Name, store: TeamStore = Depends(owner)) -> NewKey:
    row, key = await store.add_key(body.name)
    return NewKey(id=row.id, name=row.name, prefix=row.prefix, created_at=row.created_at, key=key)


@router.post("/team/keys/{key_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_key(key_id: str, store: TeamStore = Depends(owner)) -> None:
    if not await store.revoke_key(key_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such key")


@router.post("/team/invites", status_code=status.HTTP_201_CREATED)
async def create_invite(store: TeamStore = Depends(owner)) -> dict[str, str]:
    """A link that lets one person join the team. It works once, for a week."""
    return {"url": f"{get_settings().dashboard_url.rstrip('/')}/login?invite={await store.add_invite()}"}


@router.post("/team/alerts", status_code=status.HTTP_204_NO_CONTENT)
async def set_alerts(body: AlertUrl, store: TeamStore = Depends(owner)) -> None:
    """Send regressions to this Slack webhook, or stop with null. Sends a test message first."""
    if body.url:
        hosts = get_settings().alert_hosts
        if not alerts.allowed(body.url, hosts):
            raise HTTPException(422, f"alerts can only go to an https address on: {', '.join(hosts)}")
        if not await alerts.send(body.url, hosts, "AgentEval will post regressions here."):
            raise HTTPException(422, "the test message was not accepted; check the webhook URL")
    await store.set_alert_url(body.url or None)


async def _member(user_id: str, store: TeamStore) -> User:
    user = await store.member(user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such member")
    return user


LAST_OWNER = "a team needs at least one owner; make someone else an owner first"


@router.post("/team/members/{user_id}/role", status_code=status.HTTP_204_NO_CONTENT)
async def set_role(user_id: str, body: Role, store: TeamStore = Depends(owner)) -> None:
    if not await store.set_role(await _member(user_id, store), body.role):
        raise HTTPException(status.HTTP_409_CONFLICT, LAST_OWNER)


@router.post("/team/members/{user_id}/remove", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(user_id: str, store: TeamStore = Depends(owner)) -> None:
    """Deletes their account. API keys belong to the team and keep working."""
    if not await store.remove_member(await _member(user_id, store)):
        raise HTTPException(status.HTTP_409_CONFLICT, LAST_OWNER)


@router.post("/team/members/{user_id}/reset", status_code=status.HTTP_201_CREATED)
async def create_reset_link(user_id: str, store: TeamStore = Depends(owner)) -> dict[str, str]:
    """For a member who forgot their password. Not for owners: one owner must not be able to take over another."""
    user = await _member(user_id, store)
    if user.role == "owner":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "an owner's password can't be reset by a teammate")
    return {"url": reset_url(await AccountRepository(store.session).add_reset(user.id))}


@router.post("/team/delete", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(
    body: Password,
    request: Request,
    response: Response,
    user: User = Depends(current_user),
    store: TeamStore = Depends(owner),
) -> None:
    """Deletes the team, its people and everything it ever sent. Can't be undone."""
    await _confirm(request, user, body.password)
    await store.delete_team()
    response.delete_cookie(COOKIE)
