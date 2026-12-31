from __future__ import annotations

import gzip
import json
import socketserver
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from agenteval import Case, evaluate
from agenteval.apps import admin
from agenteval.apps.api import alerts
from agenteval.apps.api.main import create_app
from agenteval.config import get_settings
from agenteval.storage.models import ApiKey, Base, EvalRun, Invite, LoginSession, PasswordReset, Team, TraceSpan, User
from agenteval.storage.repositories.teams import AccountRepository

PASSWORD = "correct horse battery"
SLACK = "https://hooks.slack.com/services/x"
Client = Callable[[], AsyncClient]


class SmtpStub(socketserver.ThreadingTCPServer):
    """Just enough of a mail server to accept a message over a real connection."""

    daemon_threads = True

    def __init__(self) -> None:
        self.received: list[tuple[list[str], bytes]] = []
        super().__init__(("127.0.0.1", 0), _SmtpHandler)
        self.port = self.server_address[1]


class _SmtpHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.wfile.write(b"220 stub\r\n")
        recipients: list[str] = []
        while line := self.rfile.readline().strip():
            command = line[:4].upper()
            if command == b"RCPT":
                recipients.append(line.split(b"<")[1].split(b">")[0].decode())
            if command == b"DATA":
                self.wfile.write(b"354 go\r\n")
                body = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    body += part
                self.server.received.append((recipients, body))  # type: ignore[attr-defined]
            self.wfile.write(b"221 bye\r\n" if command == b"QUIT" else b"250 ok\r\n")


@pytest.fixture
def smtp() -> Iterator[SmtpStub]:
    with SmtpStub() as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


@pytest.fixture
def make_app(sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch) -> Callable[..., Client]:
    def make(**env: str) -> Client:
        for name, value in {"ALLOW_SIGNUP": "true", **env}.items():
            monkeypatch.setenv(f"AGENTEVAL_{name}", value)
        get_settings.cache_clear()
        app = create_app(use_lifespan=False)
        app.state.sessions = sessions
        return lambda: AsyncClient(transport=ASGITransport(app=app), base_url="https://test")

    return make


@pytest.fixture
async def client(make_app: Callable[..., Client]) -> AsyncIterator[Client]:
    yield make_app()


async def sign_up(client: Client, email: str, **body: str) -> AsyncClient:
    c = client()
    reply = await c.post("/api/v1/auth/signup", json={"email": email, "password": PASSWORD, "team_name": "T", **body})
    assert reply.status_code == 201, reply.text
    return c


async def bearer(c: AsyncClient) -> dict[str, str]:
    key = (await c.post("/api/v1/team/keys", json={"name": "ci"})).json()["key"]
    return {"authorization": f"Bearer {key}"}


def payload(passed: int, total: int = 5, name: str = "support") -> dict[str, Any]:
    def result(i: int) -> dict[str, Any]:
        failure = None if i < passed else {"category": "WRONG_TOOL", "cause": "called <!channel>", "step": 2}
        return {
            "case": "refund",
            "attempt": i,
            "passed": i < passed,
            "latency_ms": 5,
            "cost_usd": 0.01,
            "failure": failure,
        }

    return {"name": name, "git_sha": "abc", "results": [result(i) for i in range(total)]}


# --- accounts ------------------------------------------------------------------------------------


async def test_login_logout_and_wrong_password(client: Client) -> None:
    c = await sign_up(client, "Ann@Example.com")
    assert (await c.get("/api/v1/auth/me")).json() == {"email": "ann@example.com", "team": "T", "role": "owner"}
    old_cookie = dict(c.cookies)
    assert (await c.post("/api/v1/auth/logout")).status_code == 204
    replay = client()
    replay.cookies.update(old_cookie)
    assert (await replay.get("/api/v1/auth/me")).status_code == 401  # ended on the server, not just forgotten

    wrong = await c.post("/api/v1/auth/login", json={"email": "ann@example.com", "password": "nope"})
    nobody = await c.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": "nope"})
    assert (wrong.status_code, wrong.json()) == (nobody.status_code, nobody.json()) == (401, wrong.json())
    right = await c.post("/api/v1/auth/login", json={"email": "ann@example.com", "password": PASSWORD})
    cookie = right.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("httponly", "secure", "samesite=lax"))


async def test_repeated_wrong_passwords_are_slowed_down(client: Client) -> None:
    c = await sign_up(client, "ann@example.com")
    for _ in range(10):
        await c.post("/api/v1/auth/login", json={"email": "ann@example.com", "password": "nope"})
    blocked = await c.post("/api/v1/auth/login", json={"email": "ann@example.com", "password": PASSWORD})
    assert blocked.status_code == 429


async def test_nothing_secret_is_stored_readable(client: Client, sessions: async_sessionmaker[AsyncSession]) -> None:
    c = await sign_up(client, "ann@example.com")
    key = (await bearer(c))["authorization"].split()[1]
    invite = (await c.post("/api/v1/team/invites")).json()["url"].split("invite=")[1]
    async with sessions() as session:
        stored = [
            (await session.scalars(select(column))).one()
            for column in (User.password_hash, ApiKey.key_hash, Invite.token_hash, LoginSession.token_hash)
        ]
    for secret in (PASSWORD, key, invite, c.cookies["agenteval_session"]):
        assert not any(secret in s for s in stored)


async def test_signup_is_closed_by_default_but_an_invite_works_once(make_app: Callable[..., Client]) -> None:
    ann = await sign_up(make_app(), "ann@example.com")
    invite = (await ann.post("/api/v1/team/invites")).json()["url"].split("invite=")[1]
    closed = make_app(ALLOW_SIGNUP="false")

    def body(email: str, **extra: str) -> dict[str, str]:
        return {"email": email, "password": PASSWORD, "team_name": "X", **extra}

    async with closed() as c:
        assert (await c.post("/api/v1/auth/signup", json=body("eve@example.com"))).status_code == 403
        # A failed attempt must not use the invite up.
        taken = await c.post("/api/v1/auth/signup", json=body("ann@example.com", invite=invite))
        assert taken.status_code == 409
    await sign_up(closed, "bob@example.com", invite=invite)
    async with closed() as c:
        again = await c.post("/api/v1/auth/signup", json=body("eve@example.com", invite=invite))
        assert again.status_code == 403
    assert [m["email"] for m in (await ann.get("/api/v1/team")).json()["members"]] == [
        "ann@example.com",
        "bob@example.com",
    ]


# --- who can see what ----------------------------------------------------------------------------


async def test_one_team_cannot_reach_anothers_data(client: Client) -> None:
    ann, eve = await sign_up(client, "ann@example.com"), await sign_up(client, "eve@example.com")
    key = await bearer(ann)
    eval_id = (await ann.post("/api/v1/evals", json=payload(5), headers=key)).json()["id"]
    trace_id = await send_trace(ann, key)
    key_id = (await ann.get("/api/v1/team")).json()["keys"][0]["id"]

    assert (await eve.get("/api/v1/evals")).json() == []
    assert (await eve.get("/api/v1/traces")).json() == []
    assert (await eve.get(f"/api/v1/evals/{eval_id}")).status_code == 404
    assert (await eve.get(f"/api/v1/traces/{trace_id}")).status_code == 404
    assert (await eve.post(f"/api/v1/evals/{eval_id}/baseline")).status_code == 404
    assert (await eve.post(f"/api/v1/team/keys/{key_id}/revoke")).status_code == 404
    team = (await eve.get("/api/v1/team")).json()
    assert team["keys"] == [] and [m["email"] for m in team["members"]] == ["eve@example.com"]
    # Same suite name, other team: not compared with Ann's baseline.
    theirs = await eve.post("/api/v1/evals", json=payload(0), headers=await bearer(eve))
    assert theirs.json()["verdict"] is None and theirs.json()["is_baseline"]
    # Same trace id, other team: stored apart.
    assert (await ann.get(f"/api/v1/evals/{eval_id}")).status_code == 200


async def test_keys_only_write_cookies_only_read_and_revoking_works(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    key = await bearer(ann)
    async with client() as ci:
        for path in ("evals", "traces", "team", "auth/me"):
            assert (await ci.get(f"/api/v1/{path}", headers=key)).status_code == 401
        assert (await ci.post("/api/v1/evals", json=payload(5), headers=key)).status_code == 201
        assert (await ann.post("/api/v1/evals", json=payload(5))).status_code == 401
        key_id = (await ann.get("/api/v1/team")).json()["keys"][0]["id"]
        assert (await ann.post(f"/api/v1/team/keys/{key_id}/revoke")).status_code == 204
        assert (await ci.post("/api/v1/evals", json=payload(5), headers=key)).status_code == 401


async def test_a_hosted_server_has_no_benchmark_endpoints(make_app: Callable[..., Client]) -> None:
    async with make_app(HOSTED="true")() as c:
        assert (await c.get("/health")).status_code == 200
        for path in ("runs", "suites", "costs", "dev/stages/change-password"):
            assert (await c.get(f"/api/v1/{path}")).status_code == 404


async def test_every_team_endpoint_asks_who_is_calling(client: Client) -> None:
    open_paths = {f"/api/v1/auth/{p}" for p in ("signup", "login", "logout", "forgot", "reset")}
    async with client() as c:
        paths = (await c.get("/openapi.json")).json()["paths"]
        checked = 0
        for path, methods in paths.items():
            if not path.startswith(("/api/v1/team", "/api/v1/evals", "/api/v1/traces", "/v1/", "/api/v1/auth")):
                continue
            if path in open_paths:
                continue
            for method in methods:
                reply = await c.request(method, path.replace("{", "").replace("}", ""), json={"name": "x"})
                assert reply.status_code == 401, (method, path)
                checked += 1
    assert checked >= 16


async def join(owner: AsyncClient, client: Client, email: str) -> AsyncClient:
    url = (await owner.post("/api/v1/team/invites")).json()["url"]
    return await sign_up(client, email, invite=url.split("invite=")[1])


async def member_id(c: AsyncClient, email: str) -> str:
    members = (await c.get("/api/v1/team")).json()["members"]
    return next(m["id"] for m in members if m["email"] == email)


async def test_members_can_look_but_only_owners_can_change_the_team(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    bob = await join(ann, client, "bob@example.com")
    ann_id, bob_id = await member_id(ann, "ann@example.com"), await member_id(ann, "bob@example.com")
    assert (await bob.get("/api/v1/auth/me")).json()["role"] == "member"
    assert (await bob.get("/api/v1/team")).status_code == (await bob.get("/api/v1/evals")).status_code == 200
    for path, body in {
        "keys": {"name": "x"},
        "keys/1/revoke": {},
        "invites": {},
        "alerts": {"url": None},
        f"members/{bob_id}/role": {"role": "owner"},
        f"members/{ann_id}/remove": {},
        f"members/{ann_id}/reset": {},
        "delete": {"password": PASSWORD},
    }.items():
        assert (await bob.post(f"/api/v1/team/{path}", json=body)).status_code == 403, path

    # The last owner can't leave, but can once someone else is an owner.
    assert (await ann.post(f"/api/v1/team/members/{ann_id}/role", json={"role": "member"})).status_code == 409
    assert (await ann.post(f"/api/v1/team/members/{ann_id}/remove")).status_code == 409
    assert (await ann.post(f"/api/v1/team/members/{bob_id}/role", json={"role": "owner"})).status_code == 204
    assert (await bob.post(f"/api/v1/team/members/{ann_id}/remove")).status_code == 204
    assert (await ann.get("/api/v1/auth/me")).status_code == 401


async def test_an_owner_cannot_touch_another_teams_members(client: Client) -> None:
    ann, eve = await sign_up(client, "ann@example.com"), await sign_up(client, "eve@example.com")
    ann_id = await member_id(ann, "ann@example.com")
    for action, body in {"role": {"role": "member"}, "remove": {}, "reset": {}}.items():
        assert (await eve.post(f"/api/v1/team/members/{ann_id}/{action}", json=body)).status_code == 404


async def test_a_reset_link_works_once_and_logs_out_everywhere(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    bob = await join(ann, client, "bob@example.com")
    link = await ann.post(f"/api/v1/team/members/{await member_id(ann, 'bob@example.com')}/reset")
    token = link.json()["url"].split("reset=")[1]
    async with client() as c:
        body = {"token": token, "password": "a brand new password"}
        assert (await c.post("/api/v1/auth/reset", json={**body, "password": "short"})).status_code == 422
        assert (await c.post("/api/v1/auth/reset", json=body)).json()["email"] == "bob@example.com"
        assert (await c.get("/api/v1/auth/me")).status_code == 200
        assert (await bob.get("/api/v1/auth/me")).status_code == 401
        assert (await c.post("/api/v1/auth/reset", json=body)).status_code == 403
        old = await c.post("/api/v1/auth/login", json={"email": "bob@example.com", "password": PASSWORD})
        assert old.status_code == 401
    # An owner must not be able to take over another owner's account.
    itself = await member_id(ann, "ann@example.com")
    assert (await ann.post(f"/api/v1/team/members/{itself}/reset")).status_code == 403


async def test_an_expired_reset_link_is_refused(client: Client, sessions: async_sessionmaker[AsyncSession]) -> None:
    await sign_up(client, "ann@example.com")
    async with sessions() as session:
        accounts = AccountRepository(session)
        user = await accounts.user_by_email("ann@example.com")
        assert user
        token = await accounts.add_reset(user.id)
        await session.execute(update(PasswordReset).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        await session.commit()
    reply = await client().post("/api/v1/auth/reset", json={"token": token, "password": PASSWORD})
    assert reply.status_code == 403


async def test_forgot_password_sends_a_real_email(make_app: Callable[..., Client], smtp: SmtpStub) -> None:
    client = make_app(SMTP_HOST="127.0.0.1", SMTP_PORT=str(smtp.port), SMTP_STARTTLS="false", SMTP_FROM="us@x.com")
    await sign_up(client, "ann@example.com")
    c = client()
    known = await c.post("/api/v1/auth/forgot", json={"email": "Ann@example.com"})
    unknown = await c.post("/api/v1/auth/forgot", json={"email": "nobody@example.com"})
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json()) == (202, known.json())
    [(recipients, raw)] = smtp.received
    assert recipients == ["ann@example.com"]
    text = message_from_bytes(raw, policy=policy.default).get_content()
    token = text.split("reset=")[1].split()[0]
    assert (await c.post("/api/v1/auth/reset", json={"token": token, "password": PASSWORD})).status_code == 200


async def test_forgot_password_without_email_says_what_to_do(client: Client) -> None:
    reply = await client().post("/api/v1/auth/forgot", json={"email": "ann@example.com"})
    assert reply.status_code == 409 and "owner" in reply.json()["detail"]


async def test_open_endpoints_are_limited_per_address(make_app: Callable[..., Client]) -> None:
    c = make_app()()
    replies = [
        (await c.post("/api/v1/auth/reset", json={"token": "x", "password": PASSWORD})).status_code for _ in range(21)
    ]
    assert replies == [403] * 20 + [429]


async def test_changing_a_password_needs_the_old_one(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    phone = client()
    await phone.post("/api/v1/auth/login", json={"email": "ann@example.com", "password": PASSWORD})
    new = {"password": "a brand new password"}
    assert (await ann.post("/api/v1/auth/password", json={"current": "nope", **new})).status_code == 403
    assert (await ann.post("/api/v1/auth/password", json={"current": PASSWORD, **new})).status_code == 200
    assert (await ann.get("/api/v1/auth/me")).status_code == 200
    assert (await phone.get("/api/v1/auth/me")).status_code == 401


async def test_deleting_a_team_leaves_nothing_of_it_and_everything_of_others(
    client: Client, sessions: async_sessionmaker[AsyncSession]
) -> None:
    ann, eve = await sign_up(client, "ann@example.com"), await sign_up(client, "eve@example.com")
    for c in (ann, eve):
        key = await bearer(c)
        await c.post("/api/v1/evals", json=payload(5), headers=key)
        await send_trace(c, key)
        await c.post("/api/v1/team/invites")
    assert (await ann.post("/api/v1/team/delete", json={"password": "nope"})).status_code == 403
    assert (await ann.post("/api/v1/team/delete", json={"password": PASSWORD})).status_code == 204
    async with sessions() as session:
        [survivor] = await session.scalars(select(Team.id))
        for mapper in Base.registry.mappers:
            if hasattr(mapper.class_, "team_id"):
                assert set(await session.scalars(select(mapper.class_.team_id))) == {survivor}, mapper
        assert len(list(await session.scalars(select(LoginSession)))) == 1
    assert (await eve.get("/api/v1/evals")).json()


# --- limits and clean-up -------------------------------------------------------------------------


async def test_monthly_limits_stop_new_data_for_that_team_only(make_app: Callable[..., Client]) -> None:
    client = make_app(MONTHLY_SPANS="1", MONTHLY_EVALS="2")
    ann, eve = await sign_up(client, "ann@example.com"), await sign_up(client, "eve@example.com")
    key = await bearer(ann)
    await send_trace(ann, key)
    await send_trace(ann, await bearer(eve))
    over = await ann.post("/v1/traces", content=b"", headers={**key, "content-type": "application/x-protobuf"})
    assert over.status_code == 429
    codes = [(await ann.post("/api/v1/evals", json=payload(5), headers=key)).status_code for _ in range(3)]
    assert codes == [201, 201, 429]
    usage = (await ann.get("/api/v1/team")).json()["usage"]
    assert usage["evals"] == usage["eval_limit"] == 2 and usage["span_limit"] == 1 and usage["spans"] >= 1
    assert (await ann.post("/api/v1/evals", json=payload(5), headers=await bearer(eve))).status_code == 201


async def test_a_resent_batch_is_not_counted_twice(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    key = await bearer(ann)
    recorded = spans()
    for _ in range(2):
        body = encode_spans(recorded).SerializeToString()
        await ann.post("/v1/traces", content=body, headers={**key, "content-type": "application/x-protobuf"})
    assert (await ann.get("/api/v1/team")).json()["usage"]["spans"] == len(recorded)


async def test_the_admin_command_changes_one_teams_limits(
    client: Client, sessions: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    ann = await sign_up(client, "ann@example.com")
    async with sessions() as session:

        async def run(*argv: str) -> int:
            return await admin.run(admin.parse_args(list(argv)), session)

        assert await run("limits", "Ann@example.com", "--evals", "1") == 0
        key = await bearer(ann)
        codes = [(await ann.post("/api/v1/evals", json=payload(5), headers=key)).status_code for _ in range(2)]
        assert codes == [201, 429]
        session.expire_all()
        assert await run("limits", "ann@example.com", "--evals", "default") == 0
        assert (await ann.post("/api/v1/evals", json=payload(5), headers=key)).status_code == 201
        assert await run("limits", "nobody@example.com", "--evals", "1") == 1
        assert await run("teams") == 0
        assert "unlimited" in capsys.readouterr().out
        assert await run("reset-link", "ann@example.com") == 0
    token = capsys.readouterr().out.split("reset=")[1].strip()
    assert (await ann.post("/api/v1/auth/reset", json={"token": token, "password": PASSWORD})).status_code == 200


async def test_clean_up_deletes_old_traces_and_expired_tokens_only(
    client: Client, sessions: async_sessionmaker[AsyncSession]
) -> None:
    ann = await sign_up(client, "ann@example.com")
    key = await bearer(ann)
    await send_trace(ann, key)
    await ann.post("/api/v1/evals", json=payload(5), headers=key)
    await ann.post("/api/v1/team/invites")
    async with sessions() as session:
        accounts = AccountRepository(session)
        assert await accounts.clean_up(0) == 0
        assert await accounts.clean_up(30) == 0
        await session.execute(update(TraceSpan).values(start_ns=time.time_ns() - 31 * 86_400 * 10**9))
        await session.execute(update(Invite).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        assert await accounts.clean_up(0) == 0
        assert await accounts.clean_up(30) > 0
        assert not list(await session.scalars(select(TraceSpan))) and not list(await session.scalars(select(Invite)))
        assert list(await session.scalars(select(EvalRun)))
    assert (await ann.get("/api/v1/auth/me")).status_code == 200


# --- evaluations and alerts ----------------------------------------------------------------------


async def test_a_regression_is_flagged_and_posted_to_slack(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(alerts, "post", lambda url, text: sent.append((url, text)))
    ann = await sign_up(client, "ann@example.com")
    key = await bearer(ann)
    assert (await ann.post("/api/v1/team/alerts", json={"url": SLACK})).status_code == 204
    sent.clear()  # the test message

    first = (await ann.post("/api/v1/evals", json=payload(5), headers=key)).json()
    fine = (await ann.post("/api/v1/evals", json=payload(5), headers=key)).json()
    assert (first["is_baseline"], fine["verdict"], sent) == (True, "ok", [])
    bad = (await ann.post("/api/v1/evals", json=payload(0), headers=key)).json()
    assert bad["verdict"] == "regressed"
    [(url, text)] = sent
    assert url == SLACK and "5/5 → 0/5" in text and bad["id"] in text
    assert "<!channel>" not in text  # agent output can't ping people

    assert (await ann.post(f"/api/v1/evals/{bad['id']}/baseline")).status_code == 204
    assert (await ann.post("/api/v1/evals", json=payload(5), headers=key)).json()["verdict"] == "ok"
    assert [e["is_baseline"] for e in (await ann.get("/api/v1/evals")).json()] == [False, True, False, False]
    detail = (await ann.get(f"/api/v1/evals/{bad['id']}")).json()
    assert (
        detail["results"][0]["failure"]["category"] == "WRONG_TOOL" and detail["comparison"]["verdict"] == "regressed"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.slack.com/x",
        "https://169.254.169.254/latest",
        "https://hooks.slack.com.evil.com/x",
        "https://hooks.slack.com@evil.com/x",
        "https://hooks.slack.com:8443/x",
        "file:///etc/passwd",
    ],
)
async def test_alerts_cannot_be_aimed_at_other_hosts(client: Client, url: str) -> None:
    ann = await sign_up(client, "ann@example.com")
    assert (await ann.post("/api/v1/team/alerts", json={"url": url})).status_code == 422
    assert not alerts.allowed(url, ["hooks.slack.com"])


async def test_what_the_sdk_writes_is_what_the_server_accepts(client: Client) -> None:
    report = evaluate(lambda m: m, [Case("a", expected="a"), Case("b", expected="x")], name="sdk", repeat=2)
    ann = await sign_up(client, "ann@example.com")
    reply = await ann.post(
        "/api/v1/evals",
        content=json.dumps(report.to_dict()),
        headers={**await bearer(ann), "content-type": "application/json"},
    )
    assert reply.status_code == 201, reply.text
    assert (reply.json()["passed"], reply.json()["runs"]) == (2, 4)


async def test_the_server_uses_its_baseline_to_find_the_step_that_went_wrong(client: Client) -> None:
    from agenteval import record_llm, tool

    @tool
    def refund() -> str:
        return "done"

    @tool
    def escalate() -> str:
        return "done"

    def agent(message: str, then: Callable[[], str]) -> str:
        record_llm("m", 1, 1)
        return then()

    ann = await sign_up(client, "ann@example.com")
    key = await bearer(ann)
    case = [Case("refund me", must_call="refund")]
    for then in (refund, escalate):  # no baseline file is saved, as on a fresh CI machine
        report = evaluate(lambda m, then=then: agent(m, then), case, name="ci", repeat=5)
        reply = await ann.post("/api/v1/evals", json=report.to_dict(), headers=key)
    assert report.results[0].failure and report.results[0].failure["cause"] == "never called refund"
    failure = (await ann.get(f"/api/v1/evals/{reply.json()['id']}")).json()["results"][0]["failure"]
    assert (failure["category"], failure["step"]) == ("WRONG_TOOL", 2)
    assert failure["cause"] == "called escalate where passing runs call refund"


async def test_oversized_and_invalid_uploads_are_refused(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    headers = {**await bearer(ann), "content-type": "application/json"}
    assert (await ann.post("/api/v1/evals", content=b" " * 20_000_001, headers=headers)).status_code == 413
    assert (await ann.post("/api/v1/evals", json={"name": "x", "results": []}, headers=headers)).status_code == 422


# --- traces --------------------------------------------------------------------------------------


def spans() -> Any:
    """A failed agent run, recorded by the real OpenTelemetry SDK."""
    memory = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource.create({"service.name": "shop-bot"}))
    provider.add_span_processor(SimpleSpanProcessor(memory))
    tracer = provider.get_tracer("t")
    llm = {
        "gen_ai.operation.name": "chat",
        "gen_ai.response.model": "claude-opus-5",
        "gen_ai.usage.input_tokens": 1000,
        "gen_ai.usage.output_tokens": 100,
    }
    tool = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "pay",
        "gen_ai.tool.call.arguments": '{"n": 1}\0',
    }
    try:
        with tracer.start_as_current_span("handle message"):
            with tracer.start_as_current_span("chat", attributes=llm):
                pass
            with tracer.start_as_current_span("tool", attributes=tool):
                raise ConnectionError("bank is down")
    except ConnectionError:
        pass
    return memory.get_finished_spans()


async def send_trace(c: AsyncClient, key: dict[str, str]) -> str:
    recorded = spans()
    body = encode_spans(recorded).SerializeToString()
    reply = await c.post("/v1/traces", content=body, headers={**key, "content-type": "application/x-protobuf"})
    assert reply.status_code == 200, reply.text
    return format(recorded[0].context.trace_id, "032x")


async def test_a_trace_sent_in_parts_and_twice_is_put_back_together(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    headers = {**await bearer(ann), "content-type": "application/x-protobuf", "content-encoding": "gzip"}
    recorded = spans()
    for part in (recorded[:1], recorded[1:], recorded):
        body = gzip.compress(encode_spans(part).SerializeToString())
        assert (await ann.post("/v1/traces", content=body, headers=headers)).status_code == 200

    [trace] = (await ann.get("/api/v1/traces")).json()
    assert (trace["name"], trace["service"], trace["llm_calls"], trace["tool_calls"]) == (
        "handle message",
        "shop-bot",
        1,
        1,
    )
    assert trace["cost_usd"] == pytest.approx(0.0075)
    assert trace["problem"]["category"] == "TOOL_ERROR" and trace["problem"]["step"] == 2
    assert "bank is down" in trace["problem"]["cause"]
    detail = (await ann.get(f"/api/v1/traces/{trace['trace_id']}")).json()
    assert [s["name"] for s in detail["steps"]] == ["chat", "pay"]


async def test_otlp_json(client: Client) -> None:
    ann = await sign_up(client, "ann@example.com")
    now = time.time_ns()
    span = {
        "traceId": "5B8EFFF798038103D269B633813FC60C",
        "spanId": "EEE19B7EC3C1B174",
        "name": "agent",
        "startTimeUnixNano": str(now),
        "endTimeUnixNano": str(now + 5_000_000),
        "status": {"code": 2, "message": "no credit"},
    }
    body = {"resourceSpans": [{"scopeSpans": [{"spans": [span, {**span, "traceId": "00"}]}]}]}  # the second is invalid
    reply = await ann.post("/v1/traces", json=body, headers=await bearer(ann))
    assert (reply.status_code, reply.json()) == (200, {})
    [trace] = (await ann.get("/api/v1/traces")).json()
    assert (trace["trace_id"], trace["error"], trace["latency_ms"]) == (span["traceId"].lower(), "no credit", 5)  # type: ignore[attr-defined]
    assert trace["cost_usd"] is None


@pytest.mark.parametrize(
    ("body", "content_type", "encoding", "status"),
    [
        (b"\xff\xff", "application/x-protobuf", "", 400),
        (b"{", "application/json", "", 400),
        (b"[]", "application/json", "", 400),
        (b'{"resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": "zz"}]}]}]}', "application/json", "", 400),
        (b"plain", "application/json", "gzip", 400),
        (gzip.compress(b"0" * 50_000_001), "application/x-protobuf", "gzip", 413),
        (b"", "text/plain", "", 415),
    ],
)
async def test_bad_trace_requests(client: Client, body: bytes, content_type: str, encoding: str, status: int) -> None:
    ann = await sign_up(client, "ann@example.com")
    headers = {**await bearer(ann), "content-type": content_type, "content-encoding": encoding}
    assert (await ann.post("/v1/traces", content=body, headers=headers)).status_code == status


def test_the_migrations_create_every_table() -> None:
    folder = Path(__file__).parents[1] / "agenteval/storage/migrations/versions"
    source = "".join(p.read_text() for p in folder.glob("*.py"))
    assert all(f"create_table('{name}'" in source for name in Base.metadata.tables)
