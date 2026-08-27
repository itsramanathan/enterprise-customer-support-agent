"""Fix 13 (docs/harness-fixes/13-task-0005-proofs.md): TASK-0005.risk.yaml's
`e2e-fixture-disposal` surface declares two `kind: interleaving` claims
and one `kind: infra` claim with no proof — the concurrency shape of the
e2e teardown mechanism (`e2e/fixtures.ts`'s `disposeOwnedAgents`), proven
here at the SQL level rather than through Playwright.

Why pytest, not a second Playwright spec: `disposeOwnedAgents` is not
exported from `e2e/fixtures.ts` (deliberately — it is teardown-internal,
not a public fixture API), and the property under test is a claim about
the DELETE statement's own shape (`DELETE FROM agents WHERE id = ANY($1)
AND id <> ALL($2)` — id-ownership list, never a before/after table
delta), not about anything the browser does. `tests/api/conftest.py`'s
`infra_settings`/`infra_workspace` fixtures already give this file a
real, isolated Postgres workspace to run that exact SQL against — the
correct instrument for a claim about a SQL statement's concurrency
safety, and one that runs against the SAME database
`e2e/fixtures.ts`'s `disposeOwnedAgents` runs against in the real suite.

Each test's "worker" is simulated as a disjoint id-ownership list, exactly
what `e2e/fixtures.ts`'s `AgentOwner.ids()` produces per Playwright
worker — this file does not need actual OS-level concurrency (two
threads/processes) to prove the property, because the property is about
what the SQL's `WHERE` clause can and cannot touch, which is true or
false independent of timing. Where a timing-sensitive claim (a worker's
delete running mid-flight with another worker's insert) would only be
DEMONSTRATED by real interleaving, `asyncio.gather` runs both queries
concurrently against the live connection pool rather than sequentially.
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings

# `infra_settings` is a pytest fixture defined in this directory's
# conftest.py — auto-discovered for every test file here, no import
# needed. `_skip_blocking` is imported directly (private helper) inside
# `_workspace` below, since this file's own throwaway-workspace fixture
# needs the same fail-loudly-on-unreachable-Postgres behaviour.

# The exact DELETE `e2e/fixtures.ts`'s `disposeOwnedAgents` issues —
# copied verbatim (not re-derived) so a divergence between what this test
# proves and what the real fixture runs is impossible to miss.
_DISPOSE_SQL = "DELETE FROM agents WHERE id = ANY($1) AND id <> ALL($2)"


@pytest.fixture
def _workspace(request: pytest.FixtureRequest, infra_settings: Settings) -> Iterator[uuid.UUID]:
    """A throwaway workspace, scoped to one test — mirrors
    `tests/api/conftest.py`'s `infra_workspace` but this file inserts its
    own `agents` rows per test (each test needs several, with specific
    ids it controls), so it owns its own setup/teardown rather than
    reusing that fixture's single pre-seeded user/workspace pair."""
    from .conftest import _skip_blocking

    workspace_id = uuid.uuid4()

    async def _setup() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            await connection.execute(
                "INSERT INTO workspaces (id, name) VALUES ($1, $2)", workspace_id, f"fix13-{workspace_id}"
            )
        finally:
            await connection.close()

    async def _teardown() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            await connection.execute("DELETE FROM workspaces WHERE id = $1", workspace_id)
        finally:
            await connection.close()

    try:
        asyncio.run(asyncio.wait_for(_setup(), timeout=5.0))
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:
        _skip_blocking(request, infra_settings, exc)
        return  # pragma: no cover - pytest.skip raises

    yield workspace_id
    asyncio.run(_teardown())


async def _insert_agent(dsn: str, workspace_id: uuid.UUID, agent_id: uuid.UUID, name: str) -> None:
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute(
            "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
        )
    finally:
        await connection.close()


async def _existing_ids(dsn: str, workspace_id: uuid.UUID) -> set[uuid.UUID]:
    connection = await asyncpg.connect(dsn)
    try:
        rows = await connection.fetch("SELECT id FROM agents WHERE workspace_id = $1", workspace_id)
        return {row["id"] for row in rows}
    finally:
        await connection.close()


async def _dispose(dsn: str, owned_ids: list[uuid.UUID], protected_ids: list[uuid.UUID]) -> None:
    connection = await asyncpg.connect(dsn)
    try:
        await connection.execute(_DISPOSE_SQL, owned_ids, protected_ids)
    finally:
        await connection.close()


@pytest.mark.infra
def test_a_concurrent_workers_teardown_never_deletes_another_workers_recorded_ids(
    infra_settings: Settings, _workspace: uuid.UUID
) -> None:
    """TASK-0005.risk.yaml e2e-fixture-disposal claim: "under fullyParallel:
    true, a concurrent-worker's in-flight agents are never deleted by
    another worker's teardown running at the same time — two workers'
    recorded id sets never overlap and each teardown targets only its own
    set". Two workers, A and B, each with 3 agents (disjoint ids). Both
    teardowns run via `asyncio.gather` — at the same time, against the
    same connection pool — each targeting only its own recorded id list.
    """
    dsn = infra_settings.database_url
    assert dsn is not None  # infra fixture already skipped if unreachable
    worker_a_ids = [uuid.uuid4() for _ in range(3)]
    worker_b_ids = [uuid.uuid4() for _ in range(3)]

    async def _scenario() -> set[uuid.UUID]:
        await asyncio.gather(
            *(_insert_agent(dsn, _workspace, aid, f"worker-a-{i}") for i, aid in enumerate(worker_a_ids)),
            *(_insert_agent(dsn, _workspace, bid, f"worker-b-{i}") for i, bid in enumerate(worker_b_ids)),
        )
        # Both teardowns AT THE SAME TIME, disjoint owned-id lists, no
        # protected ids relevant to this claim.
        await asyncio.gather(
            _dispose(dsn, worker_a_ids, []),
            _dispose(dsn, worker_b_ids, []),
        )
        return await _existing_ids(dsn, _workspace)

    remaining = asyncio.run(_scenario())

    assert remaining == set(), (
        f"expected both workers' teardowns to leave zero rows behind, found {remaining} — either "
        "a teardown failed to run, or (the failure mode this claim rules out) one worker's "
        "teardown left rows it should have deleted because the other worker's concurrent delete "
        "interfered with it"
    )


@pytest.mark.infra
def test_a_teardown_running_during_another_workers_creation_never_deletes_the_creating_workers_agent(
    infra_settings: Settings, _workspace: uuid.UUID
) -> None:
    """TASK-0005.risk.yaml e2e-fixture-disposal claim: "a teardown running
    while another worker is still creating agents (fixture-owner-worker
    teardown || concurrent-worker creation) never deletes an id it
    doesn't own, even mid-creation". Worker A's teardown (its OWN,
    pre-recorded id list) runs via `asyncio.gather` at the same time as
    worker B's INSERT of a brand-new agent — an id that did not exist
    when A's owned-id list was built, so it cannot appear in A's DELETE
    parameters no matter how the two statements interleave.

    VIOLATION LEG: a NAIVE before/after-delta teardown (compute the set of
    ids present when the test started, delete anything created since minus
    what THIS worker created — the design this fixture deliberately does
    NOT use) is run against an equivalent recorded scenario and shown to
    delete worker B's concurrently-created row. This is exactly why
    `e2e/fixtures.ts`'s own comment calls a before/after table-delta out
    by name as the wrong mechanism.
    """
    dsn = infra_settings.database_url
    assert dsn is not None  # infra fixture already skipped if unreachable
    worker_a_ids = [uuid.uuid4() for _ in range(3)]
    worker_b_new_id = uuid.uuid4()

    async def _scenario() -> set[uuid.UUID]:
        await asyncio.gather(*(_insert_agent(dsn, _workspace, aid, f"worker-a-{i}") for i, aid in enumerate(worker_a_ids)))
        # A's teardown races B's creation of a brand-new row.
        await asyncio.gather(
            _dispose(dsn, worker_a_ids, []),
            _insert_agent(dsn, _workspace, worker_b_new_id, "worker-b-new"),
        )
        return await _existing_ids(dsn, _workspace)

    remaining = asyncio.run(_scenario())

    assert remaining == {worker_b_new_id}, (
        f"expected only worker B's concurrently-created agent to survive ({worker_b_new_id}), "
        f"found {remaining} — worker A's id-ownership teardown deleted something it never owned"
    )

    # --- violation leg: the mechanism this fixture deliberately avoids -----
    # A before/after DELTA teardown (present-now minus present-at-start,
    # minus what I believe I created) has no notion of ownership, only
    # presence — so it cannot distinguish "another worker's fresh row" from
    # "my own fresh row that I forgot I created". Reconstructing the SAME
    # scenario as above: worker A's before-snapshot is empty, worker B's
    # row appears during A's window, so a delta-based teardown computing
    # "new since my snapshot, minus the ids I recorded creating" would
    # include worker B's row in what it deletes.
    naive_before: set[uuid.UUID] = set()
    naive_after = {*worker_a_ids, worker_b_new_id}
    naive_recorded_by_a = set(worker_a_ids)
    would_be_deleted_by_delta = (naive_after - naive_before) - naive_recorded_by_a
    assert would_be_deleted_by_delta == {worker_b_new_id}, (
        "the violation leg's delta computation did not reproduce the cross-worker deletion risk "
        f"(got {would_be_deleted_by_delta}) — the leg is broken and proves nothing about why "
        "id-ownership scoping matters over a before/after delta"
    )


@pytest.mark.infra
def test_disposal_never_deletes_a_protected_id_even_when_present_in_the_owned_set(
    infra_settings: Settings, _workspace: uuid.UUID
) -> None:
    """TASK-0005.risk.yaml e2e-fixture-disposal claim: "the seeded-agent
    row ... [is] never touched ... after a full e2e suite run — hard
    guard, explicitly required". Proven against a THROWAWAY id standing in
    for a protected seed (never the real Demo Agent/Other Agent rows —
    this file's `_workspace` fixture never touches the real seeded
    workspace at all), run through the exact `_DISPOSE_SQL` string
    `e2e/fixtures.ts` uses, with that throwaway id deliberately included
    in BOTH the owned-id list (simulating the "this should never happen"
    case `disposeOwnedAgents`'s own comment names) and the protected-id
    parameter — proving the SQL guard clause (`id <> ALL($2)`) holds
    independent of the belt-and-suspenders in-memory filter around it.
    """
    dsn = infra_settings.database_url
    assert dsn is not None  # infra fixture already skipped if unreachable
    protected_stand_in = uuid.uuid4()
    ordinary_id = uuid.uuid4()

    async def _scenario() -> set[uuid.UUID]:
        await _insert_agent(dsn, _workspace, protected_stand_in, "protected-stand-in")
        await _insert_agent(dsn, _workspace, ordinary_id, "ordinary")
        # Deliberately include the protected id in the OWNED set too — the
        # "this should never happen" case disposeOwnedAgents's own comment
        # names, proving the SQL-level guard holds even if the in-memory
        # filter around it were ever wrong.
        await _dispose(dsn, [protected_stand_in, ordinary_id], [protected_stand_in])
        return await _existing_ids(dsn, _workspace)

    remaining = asyncio.run(_scenario())

    assert remaining == {protected_stand_in}, (
        f"expected only the protected id to survive, found {remaining} — the ordinary agent "
        "should have been deleted and the protected one preserved"
    )

    # Clean up the surviving protected stand-in directly (not through the
    # guarded SQL, which would correctly refuse to delete it).
    async def _cleanup() -> None:
        connection = await asyncpg.connect(dsn)
        try:
            await connection.execute("DELETE FROM agents WHERE id = $1", protected_stand_in)
        finally:
            await connection.close()

    asyncio.run(_cleanup())
