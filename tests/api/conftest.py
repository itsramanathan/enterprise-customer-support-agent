"""Shared fixtures for `tests/api/`.

`tests/api/test_repository_asyncpg.py` and friends stay offline (fake
`asyncpg.connect`, per that file's own docstring) — those are logic
tests and fakes are the right substrate for them.

This file adds exactly one thing: real-Postgres fixtures (`infra_settings`,
`infra_workspace`) for the small set of claims a fake structurally cannot
demonstrate — FK/tenant constraint enforcement, transaction rollback
atomicity, `SELECT ... FOR UPDATE` row locking, and concurrent-write
behavior against the partial unique index. Those live in
`tests/api/test_infra_semantics.py`, marked `@pytest.mark.infra`.

Deliberately does NOT hand tests a live `asyncpg.Connection` object: every
test in this project runs as plain `def test_...()` with `asyncio.run(...)`
inside (see `test_seed.py`'s docstring — no pytest-asyncio dependency), and
an asyncpg connection is bound to the event loop it was opened on. A
connection opened by a fixture's own `asyncio.run()` call cannot be reused
inside a test's separate `asyncio.run()` call — it belongs to a loop that
is already closed. So fixtures here open+close their own short-lived
connections for setup/teardown/readiness only; each test opens its own
connection(s) inside its own `asyncio.run()`, exactly like the rest of the
suite.

When the compose Postgres is unavailable, `infra_workspace` must SKIP
LOUDLY — never silently, never via `@pytest.mark.skip` (which reads as
green in a summary). It raises `pytest.skip` at runtime with a message
prefixed "SKIPPED-BLOCKING:", and `pytest_terminal_summary` below prints an
unmissable banner listing every test that took that path, so a run against
a missing database cannot be mistaken for a passing run.
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager

import asyncpg
import pytest
from _pytest.terminal import TerminalReporter

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository

_SKIPPED_BLOCKING: list[str] = []


@asynccontextmanager
async def infra_repository(settings: Settings) -> AsyncIterator[AsyncpgWorkspaceAgentRepository]:
    """A real `AsyncpgWorkspaceAgentRepository` backed by its OWN
    short-lived pool, scoped to the caller's single `asyncio.run()` call —
    TASK-0004's test seam for `tests/api/test_infra_semantics.py`, which
    needs a real repository against real compose Postgres. Pools are bound
    to the event loop that created them exactly like a bare connection is
    (module docstring above), so this must be entered and exited inside
    the SAME `asyncio.run()` as its caller, never held across two — never
    a fixture-scoped/module-scoped pool shared between tests.

    `min_size=4`, not the offline-safe `min_size=0` `api/main.py`'s app
    pool uses: this pool exists to run real concurrent-caller tests
    (`test_concurrent_draft_creation_hits_one_draft_per_agent_index`), and
    `min_size=1` broke that once already — the first of two racers to
    `acquire()` got the one pre-warmed idle connection instantly while the
    second paid full TCP-handshake latency to grow the pool, turning an
    intended race into a foregone conclusion (both calls "succeeded": one
    legitimately inserted, the other's later SELECT then saw that row and
    updated it, instead of racing an INSERT against a still-empty table).
    Pre-warming enough connections for the largest concurrent caller count
    any infra test needs removes the asymmetry instead of chasing it per
    test."""
    pool = await asyncpg.create_pool(settings.database_url, min_size=4, max_size=8)
    try:
        yield AsyncpgWorkspaceAgentRepository(pool=pool)
    finally:
        await pool.close()


@pytest.fixture(scope="session")
def infra_settings() -> Settings:
    """Real DSN, matching docker-compose.yml's postgres service default
    (see `api/config.py`'s module docstring) — override via DATABASE_URL
    for a non-default local stack."""
    return Settings(session_secret="a" * 32)


def _skip_blocking(request: pytest.FixtureRequest, settings: Settings, exc: BaseException) -> None:
    # database_fingerprint, not database_url: this message is printed to the
    # terminal and can end up in CI logs / evidence — never the DSN, which
    # carries a password (fix 08 §5, redaction).
    message = (
        f"SKIPPED-BLOCKING: compose Postgres unavailable at {settings.database_fingerprint} "
        f"({exc.__class__.__name__}: {exc}). Run `docker compose up -d --build` and retry — "
        "this is not a pass, it is an unproven infra claim."
    )
    _SKIPPED_BLOCKING.append(f"{request.node.nodeid}: {message}")
    pytest.skip(message)


@pytest.fixture
def infra_workspace(
    request: pytest.FixtureRequest, infra_settings: Settings
) -> Iterator[dict[str, uuid.UUID]]:
    """A throwaway workspace + user, scoped to one test, cleaned up on
    teardown. Every infra test gets its OWN rows with fresh UUIDs — never
    the seeded demo workspace/agent — so this suite cannot reintroduce the
    shared-mutable-fixture defect class Problem 1 exists to close
    (`docs/harness-fix-plan.md` M8). Skips loudly (see module docstring)
    rather than failing when Postgres is down — a missing dev database is
    an environment fact, not a code defect."""
    workspace_id = uuid.uuid4()
    user_id = uuid.uuid4()

    async def _setup() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            await connection.execute(
                "INSERT INTO workspaces (id, name) VALUES ($1, $2)",
                workspace_id,
                f"infra-test-{workspace_id}",
            )
            await connection.execute(
                "INSERT INTO users (id, email) VALUES ($1, $2)",
                user_id,
                f"infra-test-{user_id}@example.invalid",
            )
        finally:
            await connection.close()

    async def _teardown() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            # Cascades to agents / agent_config_versions / workspace_memberships
            # (all ON DELETE CASCADE from workspaces/agents — see
            # migrations/versions/0002-0004, and
            # test_migration_leaves_cascade_foreign_keys_on_disk which pins
            # exactly this fact). audit_events carries no FK and is left
            # alone, matching production: audit trails are never deleted.
            await connection.execute("DELETE FROM workspaces WHERE id = $1", workspace_id)
            await connection.execute("DELETE FROM users WHERE id = $1", user_id)
        finally:
            await connection.close()

    try:
        asyncio.run(asyncio.wait_for(_setup(), timeout=5.0))
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:
        _skip_blocking(request, infra_settings, exc)
        return  # pragma: no cover - pytest.skip raises

    yield {"workspace_id": workspace_id, "user_id": user_id}
    asyncio.run(_teardown())


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "infra: exercises real compose Postgres, not a fake (see conftest.py)")


def pytest_terminal_summary(terminalreporter: TerminalReporter, exitstatus: int, config: pytest.Config) -> None:
    if not _SKIPPED_BLOCKING:
        return
    terminalreporter.section("SKIPPED-BLOCKING: infra claims unproven this run")
    for line in _SKIPPED_BLOCKING:
        terminalreporter.line(line, red=True)
    terminalreporter.line(
        f"{len(_SKIPPED_BLOCKING)} infra test(s) skipped for a missing database — "
        "this run does NOT demonstrate the real-Postgres claims in tests/api/test_infra_semantics.py.",
        red=True,
    )
