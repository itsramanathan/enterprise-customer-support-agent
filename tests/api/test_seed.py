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

import pytest

from enterprise_support_agent.adapters.platform.identity import DEFAULT_SEEDED_USERS
from enterprise_support_agent.api.config import Environment, Settings
from enterprise_support_agent.api.seed import (
    DEMO_WORKSPACE_ID,
    OTHER_AGENT_ID,
    OTHER_WORKSPACE_ID,
    SeedRefusedError,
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
    settings = Settings(environment=environment)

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
