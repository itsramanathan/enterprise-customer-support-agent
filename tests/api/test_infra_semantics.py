"""Claims a fake repository cannot demonstrate, proven against the real
compose Postgres (`docs/harness-fix-plan.md` M8 / U8, Problem 3).

`tests/api/test_repository_asyncpg.py` and the rest of `tests/api/` use a
fake `asyncpg` connection (or the `_FakeRepository` in
`test_agent_config_and_lifecycle.py`) — the right substrate for logic
tests, and this file is not a migration of that suite. It covers ONLY what
those fakes structurally cannot: real foreign-key/tenant enforcement, real
transaction rollback atomicity, real `FOR UPDATE` row locking, real
concurrent-write contention on the partial unique index, and the actual
postconditions the migrations leave on disk.

Every test here is marked `infra` and depends on `infra_workspace`
(conftest.py) for both its throwaway rows AND the database-readiness
check: when the compose Postgres is unreachable, that fixture
`pytest.skip`s with a "SKIPPED-BLOCKING:" message at runtime (never
`@pytest.mark.skip`), and `pytest_terminal_summary` prints an unmissable
banner so a green run against a missing database is never mistaken for a
passing one.

Convention: matches the rest of `tests/api/` (see `test_seed.py`'s
docstring) — plain `def test_...`, `asyncio.run(...)` inside, no
pytest-asyncio dependency. Each test opens and closes its own
connection(s) inside its own `asyncio.run()` call — an asyncpg connection
is bound to the loop it was created on, so nothing here is handed a
connection object that outlives one `asyncio.run()` (see conftest.py's
module docstring for why).
"""
from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository

from .conftest import infra_repository

pytestmark = pytest.mark.infra


# ---------------------------------------------------------------------------
# FK / tenant constraint enforcement
# ---------------------------------------------------------------------------


def test_agent_insert_rejected_for_nonexistent_workspace(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # `agents.workspace_id REFERENCES workspaces (id)` (migrations/versions/
    # 0002_workspaces_and_agents.py) — no fake repository has a foreign key
    # to violate, so this can only be shown against real Postgres.
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                await connection.execute(
                    "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                    uuid.uuid4(),
                    uuid.uuid4(),  # no such workspace
                    "orphan agent",
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_membership_insert_rejected_for_nonexistent_user(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # `workspace_memberships.user_id REFERENCES users (id)` — the tenancy
    # boundary INV-QA-0001 depends on (api/tenancy.py's require_membership)
    # is only real if the database, not just application code, refuses a
    # membership row for a user that doesn't exist.
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                await connection.execute(
                    "INSERT INTO workspace_memberships (id, workspace_id, user_id, role) "
                    "VALUES ($1, $2, $3, 'editor')",
                    uuid.uuid4(),
                    infra_workspace["workspace_id"],
                    uuid.uuid4(),  # no such user
                )
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Transaction rollback: no partial write
# ---------------------------------------------------------------------------


def test_transaction_rollback_leaves_no_partial_write(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # A fake connection can be scripted to "roll back" by simply not
    # persisting anything in the first place — it never actually proves
    # atomicity. Here, two INSERTs share one real transaction; the second
    # violates agents' UNIQUE (workspace_id, name) (migration 0002), which
    # must abort the WHOLE transaction, including the first INSERT that
    # succeeded on its own.
    workspace_id = infra_workspace["workspace_id"]
    first_id = uuid.uuid4()
    second_id = uuid.uuid4()

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            with pytest.raises(asyncpg.UniqueViolationError):
                async with connection.transaction():
                    await connection.execute(
                        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                        first_id,
                        workspace_id,
                        "duplicate-name",
                    )
                    await connection.execute(
                        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                        second_id,
                        workspace_id,
                        "duplicate-name",  # same (workspace_id, name) -> UNIQUE violation
                    )

            remaining = await connection.fetchval(
                "SELECT count(*) FROM agents WHERE id = ANY($1::uuid[])",
                [first_id, second_id],
            )
            assert remaining == 0, "the first INSERT must not survive the aborted transaction"
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Row locking under FOR UPDATE
# ---------------------------------------------------------------------------


def test_for_update_blocks_a_concurrent_reader_until_release(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # publish_draft_config and set_agent_status both open with
    # `SELECT ... FROM agents ... FOR UPDATE` specifically to serialize
    # concurrent mutators of the same agent row (api/repository.py, "FIX A"
    # comments). A fake connection has no lock manager, so it cannot show
    # that a second holder of the same query actually blocks — only real
    # Postgres can.
    agent_id = uuid.uuid4()

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            await setup.execute(
                "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                agent_id,
                infra_workspace["workspace_id"],
                "lock-target",
            )
        finally:
            await setup.close()

        holder = await asyncpg.connect(infra_settings.database_url)
        contender = await asyncpg.connect(infra_settings.database_url)
        try:
            holder_tx = holder.transaction()
            await holder_tx.start()
            await holder.fetchrow("SELECT status FROM agents WHERE id = $1 FOR UPDATE", agent_id)

            async def _contend() -> None:
                async with contender.transaction():
                    await contender.fetchrow(
                        "SELECT status FROM agents WHERE id = $1 FOR UPDATE", agent_id
                    )

            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(_contend(), timeout=1.0)

            await holder_tx.commit()

            # Lock released: the same query on the contending connection now
            # completes promptly.
            async with contender.transaction():
                row = await asyncio.wait_for(
                    contender.fetchrow("SELECT status FROM agents WHERE id = $1 FOR UPDATE", agent_id),
                    timeout=2.0,
                )
            assert row is not None
        finally:
            await holder.close()
            await contender.close()

    asyncio.run(_run())


def test_duplicate_agent_source_read_is_locked_against_concurrent_holder(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # I4 (docs/harness-redesign-plan.md AMENDMENT 1): duplicate_agent reads
    # the source agent's name and then INSERTs a copy built from that read
    # — a read-then-write on the same table, same shape as the TOCTOU FIX A
    # closed for publish/set_status/rename. The fix is `FOR UPDATE` on that
    # SELECT, inside the method's existing transaction() block. A fake
    # connection has no lock manager, so only real Postgres can show that
    # duplicate_agent's own read now actually blocks on a concurrent
    # holder of the same row's lock, rather than reading past it under
    # MVCC — which is exactly what a plain (unlocked) SELECT would do,
    # and exactly the gap this test is red against before the fix.
    agent_id = uuid.uuid4()

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            await setup.execute(
                "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                agent_id,
                infra_workspace["workspace_id"],
                "duplicate-lock-target",
            )
        finally:
            await setup.close()

        # TASK-0004: repository construction moved inside _run() — a real
        # asyncpg.Pool is bound to the event loop that created it, so
        # infra_repository's pool must be created (and closed) within THIS
        # asyncio.run() call, never held across two (conftest.py's
        # infra_repository docstring).
        async with infra_repository(infra_settings) as repository:
            holder = await asyncpg.connect(infra_settings.database_url)
            try:
                holder_tx = holder.transaction()
                await holder_tx.start()
                await holder.fetchrow("SELECT name FROM agents WHERE id = $1 FOR UPDATE", agent_id)

                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        repository.duplicate_agent(
                            infra_workspace["workspace_id"],
                            agent_id,
                            name=None,
                            actor_user_id=infra_workspace["user_id"],
                            reason=None,
                            request_id="r-duplicate-lock",
                        ),
                        timeout=1.0,
                    )

                await holder_tx.commit()

                # Lock released: duplicate_agent now completes promptly and
                # copies the name as read after the holder's lock was gone.
                copy = await asyncio.wait_for(
                    repository.duplicate_agent(
                        infra_workspace["workspace_id"],
                        agent_id,
                        name=None,
                        actor_user_id=infra_workspace["user_id"],
                        reason=None,
                        request_id="r-duplicate-unlocked",
                    ),
                    timeout=2.0,
                )
                assert copy.name == "duplicate-lock-target (copy)"
            finally:
                await holder.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Concurrent version allocation vs. the partial unique index
# ---------------------------------------------------------------------------


def test_concurrent_draft_creation_hits_one_draft_per_agent_index(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # ux_agent_config_versions_one_draft_per_agent (migration 0004) is a
    # PARTIAL unique index — nothing in the fake repository (a plain Python
    # dict/list) enforces it, so `_FakeRepository` cannot exhibit this race.
    # `upsert_draft_config`'s existing-draft lookup is `SELECT ... FOR UPDATE`,
    # but when NO row exists yet there is nothing to lock, so two callers
    # that both see "no draft" both attempt to INSERT — exactly the
    # concurrent-allocation race the index exists to catch at the database
    # level rather than in application logic.
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]
    agent_id = uuid.uuid4()

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            await setup.execute(
                "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
                agent_id,
                workspace_id,
                "concurrent-draft-target",
            )
        finally:
            await setup.close()

        # TASK-0004: ONE shared pool now backs both racers — a pool exists
        # precisely to serve concurrent callers (max_size=4 comfortably
        # covers two), so this is the same concurrency shape the old
        # two-separate-connections version proved, not a weaker one. Two
        # `AsyncpgWorkspaceAgentRepository` instances still wrap it (kept,
        # rather than sharing one, so this stays a proof about two
        # independent CALLERS racing, not an artifact of reusing one
        # object) — repository construction is cheap and stateless; the
        # pool underneath is what's actually shared and is bound to this
        # asyncio.run(), per infra_repository's docstring.
        async with infra_repository(infra_settings) as shared:
            repo_a = AsyncpgWorkspaceAgentRepository(pool=shared.pool)
            repo_b = AsyncpgWorkspaceAgentRepository(pool=shared.pool)

            async def _upsert(repo: AsyncpgWorkspaceAgentRepository, tag: str) -> object:
                return await repo.upsert_draft_config(
                    workspace_id,
                    agent_id,
                    instructions=f"racer-{tag}",
                    model_id=f"model-{tag}",
                    temperature=0.2,
                    guardrails={},
                    actor_user_id=user_id,
                    reason=None,
                    request_id=f"req-{uuid.uuid4()}",
                )

            results = await asyncio.gather(
                _upsert(repo_a, "a"), _upsert(repo_b, "b"), return_exceptions=True
            )
            successes = [r for r in results if not isinstance(r, BaseException)]
            failures = [r for r in results if isinstance(r, BaseException)]

            assert len(successes) == 1, f"exactly one racer should win the partial unique index, got {results!r}"
            assert len(failures) == 1
            assert isinstance(failures[0], asyncpg.UniqueViolationError)

            verify = await asyncpg.connect(infra_settings.database_url)
            try:
                draft_count = await verify.fetchval(
                    "SELECT count(*) FROM agent_config_versions WHERE agent_id = $1 AND status = 'draft'",
                    agent_id,
                )
                assert draft_count == 1
            finally:
                await verify.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Migration postconditions
# ---------------------------------------------------------------------------


def test_migration_leaves_partial_unique_index_on_disk(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # Proves the index migration 0004 defines actually exists in the live
    # schema, with its partial WHERE clause intact — a claim about what
    # `alembic upgrade` actually left behind, which no fake can check since
    # a fake has no schema at all.
    async def _run() -> str | None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            return await connection.fetchval(
                "SELECT indexdef FROM pg_indexes WHERE indexname = $1",
                "ux_agent_config_versions_one_draft_per_agent",
            )
        finally:
            await connection.close()

    indexdef = asyncio.run(_run())
    assert indexdef is not None, "migration 0004's partial unique index is missing from the live schema"
    assert "UNIQUE INDEX" in indexdef
    assert "WHERE" in indexdef and "draft" in indexdef


def test_migration_leaves_cascade_foreign_keys_on_disk(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # `agents.workspace_id ... ON DELETE CASCADE` and
    # `agent_config_versions.agent_id ... ON DELETE CASCADE` are what
    # `infra_workspace`'s own teardown (conftest.py) relies on — if a future
    # migration edit dropped CASCADE, every infra test's cleanup would
    # start leaking rows silently. confdeltype = 'c' is Postgres's own
    # encoding of ON DELETE CASCADE (pg_constraint).
    #
    # Keyed by (child table, referenced table): `agents` alone carries TWO
    # foreign keys (workspace_id -> workspaces, CASCADE; active_version_id
    # -> agent_config_versions, added by migration 0004 with no ON DELETE
    # clause, so NO ACTION) — keying by child table only collapses them and
    # silently checks whichever one the query happens to return last.
    async def _run() -> dict[tuple[str, str], str]:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await connection.fetch(
                """
                SELECT conrelid::regclass::text AS table_name,
                       confrelid::regclass::text AS ref_table_name,
                       confdeltype
                FROM pg_constraint
                WHERE contype = 'f'
                  AND conrelid::regclass::text IN ('agents', 'agent_config_versions', 'workspace_memberships')
                """
            )
            return {(row["table_name"], row["ref_table_name"]): row["confdeltype"].decode() for row in rows}
        finally:
            await connection.close()

    by_pair = asyncio.run(_run())
    assert by_pair.get(("agents", "workspaces")) == "c"
    assert by_pair.get(("agent_config_versions", "agents")) == "c"
    assert by_pair.get(("workspace_memberships", "workspaces")) == "c"


def test_migration_leaves_status_check_constraints_on_disk(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # The `draft|published|archived` enumeration (spec §4) is enforced as a
    # CHECK constraint on both `agents.status` and
    # `agent_config_versions.status` (migrations 0002, 0004) — a fake
    # repository just stores whatever string it's handed.
    async def _run() -> dict[str, list[str]]:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            defs = await connection.fetch(
                """
                SELECT conrelid::regclass::text AS table_name, pg_get_constraintdef(oid) AS def
                FROM pg_constraint
                WHERE contype = 'c'
                  AND conrelid::regclass::text IN ('agents', 'agent_config_versions')
                """
            )
            by_table: dict[str, list[str]] = {}
            for row in defs:
                by_table.setdefault(row["table_name"], []).append(row["def"])
            return by_table
        finally:
            await connection.close()

    by_table = asyncio.run(_run())
    assert any("draft" in d and "published" in d and "archived" in d for d in by_table.get("agents", []))
    assert any(
        "draft" in d and "published" in d and "archived" in d
        for d in by_table.get("agent_config_versions", [])
    )


# ---------------------------------------------------------------------------
# I5: published config versions are immutable, at the database level
# (migrations/versions/0005_forbid_published_config_mutation.py)
# ---------------------------------------------------------------------------


def test_direct_sql_update_of_a_published_config_version_is_rejected(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    # docs/specs/phase1-contracts.md §4: "Published rows are immutable."
    # Before migration 0005 this was convention only — every write path in
    # api/repository.py merely happens to filter `WHERE status = 'draft'`.
    # This bypasses application code entirely and mutates the row with raw
    # SQL, so the only thing that can refuse it is the database itself
    # (AMENDMENT 1's level-1 "impossible by construction" — no fake
    # repository, no application-layer check, has a trigger to bypass).
    agent_id = uuid.uuid4()
    version_id = uuid.uuid4()

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            await connection.execute(
                "INSERT INTO agents (id, workspace_id, name, status) VALUES ($1, $2, $3, 'published')",
                agent_id,
                infra_workspace["workspace_id"],
                "immutability-target",
            )
            await connection.execute(
                """
                INSERT INTO agent_config_versions
                    (id, agent_id, workspace_id, version_number, instructions, model_id,
                     temperature, guardrails, status, created_by, published_at)
                VALUES ($1, $2, $3, 1, 'be helpful', 'test-model', 0.20, '{}'::jsonb,
                        'published', $4, now())
                """,
                version_id,
                agent_id,
                infra_workspace["workspace_id"],
                infra_workspace["user_id"],
            )

            with pytest.raises(asyncpg.PostgresError, match="immutable"):
                await connection.execute(
                    "UPDATE agent_config_versions SET instructions = 'tampered' WHERE id = $1",
                    version_id,
                )

            # The row itself proves the rejection wasn't a no-op UPDATE
            # (e.g. a WHERE clause matching zero rows) — it still holds
            # the original instructions.
            row = await connection.fetchrow(
                "SELECT instructions FROM agent_config_versions WHERE id = $1", version_id
            )
            assert row is not None
            assert row["instructions"] == "be helpful"
        finally:
            await connection.close()

    asyncio.run(_run())
