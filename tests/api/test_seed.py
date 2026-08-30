"""The dev seed must refuse to run outside development, and must refuse
before ever touching a database connection. Offline: no network.

Run with `asyncio.run` rather than an async test function: the project
takes no dependency on a pytest-asyncio plugin for this one coroutine.

Addendum (slice 2 gap): the seed predates slice 1 and left the demo user
`SeededIdentityProvider` authenticates (`adapters/platform/identity.py`'s
`DEFAULT_SEEDED_USERS["demo@acme.com"]`) with no `users` row and no
`workspace_memberships` row — login succeeded but every workspace-scoped
route then 404'd, since `require_membership` correctly found no
membership. The seed now also inserts that user (id imported from
`identity.py`, never retyped) as `owner` of the demo workspace, plus a
SECOND workspace/agent the demo user is deliberately NOT a member of, so
e2e has a real cross-tenant target for the 404 fail-closed path
(INV-QA-0001)."""
from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest
from fastapi.testclient import TestClient

from enterprise_support_agent.adapters.platform.identity import DEFAULT_SEEDED_USERS
from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import MembershipRow
from enterprise_support_agent.api.seed import (
    DEMO_WORKSPACE_ID,
    OTHER_AGENT_ID,
    OTHER_WORKSPACE_ID,
    SeedRefusedError,
    SYSTEM_USER_EMAIL,
    SYSTEM_USER_ID,
    VIEWER_USER_EMAIL,
    run_seed,
)


@pytest.mark.parametrize("environment", [Environment.test, Environment.staging, Environment.production])
def test_seed_refuses_outside_development(monkeypatch: pytest.MonkeyPatch, environment: Environment) -> None:
    def _fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("seed must not attempt a database connection when refused")

    # TASK-0004: the seed opens its own short-lived pool via
    # asyncpg.create_pool now, not asyncpg.connect — the fake seam moves
    # with it.
    monkeypatch.setattr("enterprise_support_agent.api.seed.asyncpg.create_pool", _fail_if_called)
    # TASK-0010 group (c): knowledge_job_execution="worker" is accepted in
    # every environment, so it never interferes with what this test
    # actually claims (seed refusal outside development) — "inline" would
    # be refused at construction for staging/production before this test
    # ever got to exercise run_seed.
    # TASK-0012 (§13.5/§13.7): same reasoning for knowledge_malware_scanner
    # — "none" (the default) is refused outside development|test unless
    # the unavailable policy is "skip", so it too would pre-empt
    # construction for staging/production before run_seed ever ran.
    settings = Settings(
        environment=environment,
        knowledge_job_execution="worker",
        knowledge_malware_scanner="clamd",
        # TASK-0015 (§15.11, DEC-04): 'deterministic' (the default) is refused
        # outside development|test, so an explicit provider with its complete
        # base-URL/model/key triple is what licenses this construction --
        # same precedent as knowledge_job_execution="worker" and
        # knowledge_malware_scanner="clamd".
        knowledge_embedding_provider="openai_compatible",
        knowledge_embedding_base_url="https://embeddings.invalid/v1",
        knowledge_embedding_model="fixture-embed-model",
        knowledge_embedding_api_key="sk-fixture-key",
    )

    with pytest.raises(SeedRefusedError):
        asyncio.run(run_seed(settings))


class _FakeConnection:
    """Records every statement the seed runs, offline — no network, no
    live database, matching tests/api/test_audit.py's fake-connection
    style."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, query: str, *args: object) -> None:
        self.calls.append((" ".join(query.split()), args))

    async def close(self) -> None:
        return None


class _FakePool:
    """TASK-0004: stands in for the short-lived pool `run_seed` now opens
    via `asyncpg.create_pool`, handing back the one fake connection on
    `acquire()` and recording `close()` — `run_seed` closes the pool in
    its `finally`, and a test that never observed `closed` becoming True
    would miss a pool that leaked."""

    def __init__(self, connection: _FakeConnection) -> None:
        self._connection = connection
        self.closed = False

    async def acquire(self) -> _FakeConnection:
        return self._connection

    async def release(self, connection: object) -> None:
        return None

    async def close(self) -> None:
        self.closed = True


def test_seed_inserts_the_demo_user_their_membership_and_a_second_non_member_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _FakeConnection()
    pool = _FakePool(connection)

    async def _fake_create_pool(dsn: str, **kwargs: object) -> _FakePool:
        return pool

    monkeypatch.setattr("enterprise_support_agent.api.seed.asyncpg.create_pool", _fake_create_pool)
    settings = Settings(environment=Environment.development)

    asyncio.run(run_seed(settings))

    assert pool.closed, "run_seed must close its own short-lived pool when it's done"

    demo_user_id = DEFAULT_SEEDED_USERS["demo@acme.com"]

    user_inserts = [(q, a) for q, a in connection.calls if "INSERT INTO users" in q]
    assert any(demo_user_id in args for _, args in user_inserts)

    membership_inserts = [(q, a) for q, a in connection.calls if "INSERT INTO workspace_memberships" in q]
    assert any(
        demo_user_id in args and DEMO_WORKSPACE_ID in args and "owner" in args for _, args in membership_inserts
    )
    # The demo user must NOT be seeded into the second workspace — that
    # workspace exists precisely to prove the cross-tenant 404 path.
    assert not any(OTHER_WORKSPACE_ID in args for _, args in membership_inserts)

    workspace_ids = {a[0] for q, a in connection.calls if "INSERT INTO workspaces" in q}
    assert workspace_ids == {DEMO_WORKSPACE_ID, OTHER_WORKSPACE_ID}

    agent_ids = {a[0] for q, a in connection.calls if "INSERT INTO agents" in q}
    assert OTHER_AGENT_ID in agent_ids

    # Nothing published: no agent_config_versions row, matching what the
    # config endpoint already returns for a fresh agent.
    assert not any("agent_config_versions" in q for q, _ in connection.calls)


def test_seed_inserts_a_viewer_member_of_the_demo_workspace(monkeypatch: pytest.MonkeyPatch) -> None:
    """TASK-0004 group (f): F1's role-variant browser journey (a viewer on
    the data-sources page cannot see mutating controls, and a direct POST
    from a viewer session is refused 403) needs a real, seeded VIEWER
    member of the demo workspace to sign in as — every user the seed
    produced before this was `owner`. Offline, same fake-connection
    pattern as the test above: asserts the INSERT statements themselves,
    not a live database."""
    connection = _FakeConnection()
    pool = _FakePool(connection)

    async def _fake_create_pool(dsn: str, **kwargs: object) -> _FakePool:
        return pool

    monkeypatch.setattr("enterprise_support_agent.api.seed.asyncpg.create_pool", _fake_create_pool)
    settings = Settings(environment=Environment.development)

    asyncio.run(run_seed(settings))

    viewer_user_id = DEFAULT_SEEDED_USERS[VIEWER_USER_EMAIL]

    user_inserts = [(q, a) for q, a in connection.calls if "INSERT INTO users" in q]
    assert any(viewer_user_id in args for _, args in user_inserts), (
        f"expected an INSERT INTO users row for the seeded viewer {VIEWER_USER_EMAIL!r} "
        f"({viewer_user_id}); calls were: {user_inserts}"
    )

    membership_inserts = [(q, a) for q, a in connection.calls if "INSERT INTO workspace_memberships" in q]
    assert any(
        viewer_user_id in args and DEMO_WORKSPACE_ID in args and "viewer" in args
        for _, args in membership_inserts
    ), (
        f"expected a 'viewer' membership row for {viewer_user_id} in the demo workspace "
        f"{DEMO_WORKSPACE_ID}; membership inserts were: {membership_inserts}"
    )
    # The viewer must never be seeded into the second (cross-tenant) workspace.
    assert not any(
        viewer_user_id in args and OTHER_WORKSPACE_ID in args for _, args in membership_inserts
    )


# ---------------------------------------------------------------------------
# TASK-0010 group (b2), contracts §11.1's "System actor for scheduler-
# enqueued rows": the seeded system user is a `users` row and NOTHING
# else — no membership, so it cannot act as a human even with a validly
# signed session.
# ---------------------------------------------------------------------------


def test_seed_inserts_the_system_user_with_zero_memberships(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offline (module docstring): asserts the INSERT statements the seed
    issues, same fake-connection pattern as the tests above."""
    connection = _FakeConnection()
    pool = _FakePool(connection)

    async def _fake_create_pool(dsn: str, **kwargs: object) -> _FakePool:
        return pool

    monkeypatch.setattr("enterprise_support_agent.api.seed.asyncpg.create_pool", _fake_create_pool)
    settings = Settings(environment=Environment.development)

    asyncio.run(run_seed(settings))

    user_inserts = [(q, a) for q, a in connection.calls if "INSERT INTO users" in q]
    assert any(
        SYSTEM_USER_ID in args and SYSTEM_USER_EMAIL in args for _, args in user_inserts
    ), f"expected an INSERT INTO users row for {SYSTEM_USER_ID}/{SYSTEM_USER_EMAIL!r}; calls were: {user_inserts}"

    membership_inserts = [(q, a) for q, a in connection.calls if "INSERT INTO workspace_memberships" in q]
    assert not any(
        SYSTEM_USER_ID in args for _, args in membership_inserts
    ), "the system user must never be given a workspace_memberships row"


def test_system_user_id_email_are_never_seeded_into_identity_provider_defaults() -> None:
    """The system user must never be able to log in interactively —
    `SeededIdentityProvider` authenticates only the emails in
    `DEFAULT_SEEDED_USERS`; a real session for it (below) is built
    directly with `auth.issue_session`, never through that provider."""
    assert SYSTEM_USER_EMAIL not in DEFAULT_SEEDED_USERS
    assert SYSTEM_USER_ID not in DEFAULT_SEEDED_USERS.values()


def test_a_session_for_the_system_user_gets_404_on_a_workspace_scoped_route() -> None:
    """Offline/api: a validly-signed session for `SYSTEM_USER_ID` still
    404s on a workspace-scoped route, because it has no membership row —
    the tenancy fail-closed path (`require_membership`,
    `tests/api/test_tenancy.py`'s own pattern), proven here for the
    specific identity `enqueue_due_source_syncs` stamps onto
    scheduler-enqueued rows."""
    from enterprise_support_agent.api.routes.v1 import get_repository

    workspace_id = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
    settings = Settings(session_secret="a" * 32)

    class _NoMembershipRepository:
        async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
            return None

    app = create_app(settings)
    app.dependency_overrides[get_repository] = lambda: _NoMembershipRepository()
    client = TestClient(app)

    cookie = auth.issue_session(user_id=SYSTEM_USER_ID, email=SYSTEM_USER_EMAIL, settings=settings)
    client.cookies.set(auth.SESSION_COOKIE, cookie)

    response = client.get(f"/api/v1/workspaces/{workspace_id}/agents")

    assert response.status_code == 404


@pytest.mark.infra
def test_system_user_exists_with_zero_memberships_after_seeding(infra_settings: Settings) -> None:
    """Infra: the live-Postgres counterpart of the offline INSERT-shape
    test above — requires the compose `migrate` service to have already
    run `python -m enterprise_support_agent.api.seed` against the shared
    database (this task's own review recipe does exactly that)."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            row = await connection.fetchrow("SELECT email FROM users WHERE id = $1", SYSTEM_USER_ID)
            assert row is not None, (
                f"system user {SYSTEM_USER_ID} was not found — run "
                "`docker compose run --rm migrate sh -c "
                "'alembic upgrade head && python -m enterprise_support_agent.api.seed'` first"
            )
            assert row["email"] == SYSTEM_USER_EMAIL

            membership_count = await connection.fetchval(
                "SELECT count(*) FROM workspace_memberships WHERE user_id = $1", SYSTEM_USER_ID
            )
            assert membership_count == 0
        finally:
            await connection.close()

    try:
        asyncio.run(asyncio.wait_for(_run(), timeout=5.0))
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:
        pytest.skip(f"SKIPPED-BLOCKING: compose Postgres unavailable ({exc.__class__.__name__}: {exc}).")
