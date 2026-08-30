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
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
import asyncpg.connect_utils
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


# Marker every retried connect writes to stderr. A retry must never be
# silent: a run that only passed because it knocked twice has to be
# countable in gate evidence afterwards, exactly like SKIPPED_BLOCKING_MARKER
# makes an unproven infra claim countable.
INFRA_CONNECT_RETRY_MARKER = "INFRA-CONNECT-RETRY:"

# Attempts INCLUDING the first, and the backoff before each retry. Bounded
# and short on purpose: a genuinely-down database must still reach
# `_skip_blocking` promptly (it costs +0.7s per connect, not a hang), while a
# momentary refusal — the recorded LIM-live-stack-test-races shape, which
# lasts milliseconds — is absorbed.
_CONNECT_ATTEMPTS = 4
_CONNECT_BACKOFF_S = (0.1, 0.2, 0.4)


def _is_transient_connect_failure(exc: BaseException) -> bool:
    """True for the transport-level family that means "the endpoint refused
    or dropped THIS connection attempt", never for anything that means "the
    database answered and the answer was bad".

    Measured against the real failures in
    `.harness/evidence/regate-2026-08-30/` (TASK-0015.7): all three backend
    flakes were `ConnectionError: PostgreSQL server at "localhost:55432"
    rejected SSL upgrade`, raised from `asyncpg/connect_utils.py:977`.
    Per asyncpg's `TLSUpgradeProto.data_received`, that string means the
    server answered the SSLRequest with something that was neither `S` nor
    `N` — i.e. an ErrorResponse from a postmaster momentarily refusing new
    connections (starting up, shutting down, or failing to fork).

    Deliberately NOT retried:
      - `asyncpg.TooManyConnectionsError` — real saturation. Retrying hides
        a pool leak. (Measured: the compose stack holds 3 of 100 backends,
        so saturation was never this flake's cause; forcing it produces
        "sorry, too many clients already", a different string entirely.)
      - `InvalidPasswordError`, `InvalidCatalogNameError`, and every other
        `PostgresError` — a misconfigured DSN must fail on attempt 1.
    """
    if isinstance(exc, asyncpg.CannotConnectNowError):
        # "the database system is starting up / shutting down" — the same
        # momentary refusal, caught one layer later.
        return True
    if isinstance(exc, asyncpg.PostgresError):
        # Any other server-side error is an answer, not a refusal.
        return False
    if isinstance(exc, ConnectionError):
        # Covers `rejected SSL upgrade`, `unexpected connection_lost() call`
        # and ConnectionResetError (a ConnectionError subclass).
        return True
    if isinstance(exc, (OSError, asyncio.TimeoutError)):
        # ECONNREFUSED while the container is rebinding its port, and a
        # connect that never completed.
        return True
    return False


@pytest.fixture(autouse=True)
def _retry_transient_infra_connects(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absorb a momentary connection refusal by knocking again, for infra
    tests only.

    This is an ENVIRONMENT fix, not a test fix: it retries the act of
    opening a connection and nothing else. No assertion is retried, no test
    body is re-run, and a database that is genuinely down still exhausts the
    budget and lands in `_skip_blocking`'s loud SKIPPED-BLOCKING path. That
    boundary is the whole point — `docs/harness-fix-plan.md` M8's rule is
    that an unproven claim must never read as a pass, and a retry that could
    swallow a failing assertion would break it.

    Patched at `asyncpg.connect_utils._connect` because that is the single
    choke point both call shapes reach: `asyncpg.connect(...)` (which the
    infra tests and `infra_workspace` use directly) and
    `asyncpg.create_pool(...)` (which `infra_repository` uses) each land
    there. Patching `asyncpg.connect` alone would leave every pooled
    connection unprotected — and `test_enqueue_blob_reconcile...`'s recorded
    failure was in fixture TEARDOWN, which is the path a partial patch
    misses.
    """
    if request.node.get_closest_marker("infra") is None:
        return

    original = getattr(asyncpg.connect_utils, "_connect", None)
    assert original is not None, (
        "asyncpg.connect_utils._connect is gone — this fixture patches a "
        "private asyncpg symbol on purpose (it is the one choke point both "
        "asyncpg.connect and asyncpg.create_pool reach). Re-point it at the "
        "new choke point rather than dropping the retry."
    )

    async def _connect_with_retry(*args: Any, **kwargs: Any) -> Any:
        last: BaseException | None = None
        for attempt in range(1, _CONNECT_ATTEMPTS + 1):
            try:
                return await original(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                if attempt == _CONNECT_ATTEMPTS or not _is_transient_connect_failure(exc):
                    raise
                last = exc
                # Never the DSN (it carries a password — fix 08 §5); the
                # node id and the exception are enough to find this later.
                print(
                    f"{INFRA_CONNECT_RETRY_MARKER} {request.node.nodeid} "
                    f"attempt {attempt}/{_CONNECT_ATTEMPTS} "
                    f"({exc.__class__.__name__}: {exc}) — retrying",
                    file=sys.stderr,
                )
                await asyncio.sleep(_CONNECT_BACKOFF_S[attempt - 1])
        raise AssertionError("unreachable") from last

    # Expose the unwrapped callable so the retry's own regression test can
    # reproduce the RAW recorded shape (a refusal with no retry) without
    # having to dismantle the fixture. Nothing else may use this.
    _connect_with_retry.__wrapped__ = original  # type: ignore[attr-defined]
    monkeypatch.setattr(asyncpg.connect_utils, "_connect", _connect_with_retry)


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
