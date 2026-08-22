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
    run_seed,
)


@pytest.mark.parametrize("environment", [Environment.test, Environment.staging, Environment.production])
def test_seed_refuses_outside_development(monkeypatch: pytest.MonkeyPatch, environment: Environment) -> None:
    def _fail_if_called(*args: object, **kwargs: object) -> None:
        raise AssertionError("seed must not attempt a database connection when refused")

    monkeypatch.setattr("enterprise_support_agent.api.seed.asyncpg.connect", _fail_if_called)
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


def test_seed_inserts_the_demo_user_their_membership_and_a_second_non_member_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _FakeConnection()

    async def _fake_connect(dsn: str) -> _FakeConnection:
        return connection

    monkeypatch.setattr("enterprise_support_agent.api.seed.asyncpg.connect", _fake_connect)
    settings = Settings(environment=Environment.development)

    asyncio.run(run_seed(settings))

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
