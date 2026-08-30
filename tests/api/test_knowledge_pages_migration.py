"""Migration `0011_knowledge_pages`'s schema claims, proven against the
real compose Postgres (TASK-0015, `docs/specs/phase2-contracts.md` §15.1/
§15.2, ADR 0042).

Four claims no fake can make, because every one of them is a *database*
fact:

1. **A page version is immutable in every column** (§15.2). Unlike
   `knowledge_source_versions` — which has a status column and therefore a
   legal-transition half, plus migration 0010's one-shot content
   allowance — `knowledge_page_versions` has no status and no update path
   at all. The `knowledge_page_versions_guard` trigger is the mechanism;
   only a real `UPDATE` against a real trigger proves it.
2. **`downgrade()` restores the `0010` schema exactly.** Proven by
   snapshotting the catalog (columns, types, nullability, defaults,
   constraints, indexes) for every affected table before `upgrade` and
   after `downgrade` and comparing the two snapshots — not by observing
   that `downgrade()` did not raise, which is true of a downgrade that
   silently leaves a column behind.
3. **`knowledge_chunks.page_version_id` is nullable** and stays that way
   for text, Q&A and file chunks (§15.1: "the nullability is
   load-bearing").
4. **The membership primary key forbids a duplicate page in one
   snapshot** (§15.1: "It is a proof, not a nicety").

Plus this task's own two schema-parity claims, which the subtask brief did
not carry but §15.1 requires and without which TASK-0015 cannot run at
all: `knowledge_sources.source_type`'s CHECK admits `'url'` (it was
`text|qa|file` as of `0009`), and `knowledge_sources.crawl_config` exists
as a nullable JSONB column.

**Claim 2 runs against a throwaway database, never the shared stack.**
`alembic downgrade` on the compose database would take the schema out from
under every other test and every running container for the length of the
round trip; a `CREATE DATABASE`d scratch database costs one migration run
and is destroyed in a `finally`.

Same conventions as `test_knowledge_migration_infra.py`: `infra` marker,
one throwaway workspace/user/agent per test via `infra_workspace`, plain
`def test_...` with `asyncio.run(...)` inside (asyncpg connections are
loop-bound), skips loudly rather than failing when Postgres is down.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings

pytestmark = pytest.mark.infra

REPO_ROOT = Path(__file__).resolve().parents[2]

# The minimum §14.9 shape. A url source cannot exist without one once 0011's
# pairing CHECK lands — "a crawl cannot start without its seed_urls" becomes a
# schema fact rather than a hope (§15.1 item 2).
CRAWL_CONFIG = '{"seed_urls": ["https://example.invalid/"]}'

# The tables migration 0011 creates or alters. `downgrade()` must restore
# every one of them to the shape 0010 left behind — the two ALTERed tables
# just as strictly as the three new ones, since a forgotten
# `DROP COLUMN` there is exactly the silent-drift failure this proof
# exists to catch.
AFFECTED_TABLES = (
    "knowledge_pages",
    "knowledge_page_versions",
    "knowledge_source_version_pages",
    "knowledge_chunks",
    "knowledge_sources",
)


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
        agent_id,
        workspace_id,
        f"infra-test-agent-{agent_id}",
    )
    return agent_id


async def _insert_url_source(
    connection: asyncpg.Connection, *, workspace_id: uuid.UUID, agent_id: uuid.UUID
) -> uuid.UUID:
    source_id = uuid.uuid4()
    await connection.execute(
        """
        INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title, crawl_config)
        VALUES ($1, $2, $3, 'url', 'infra test url source', $4::jsonb)
        """,
        source_id,
        workspace_id,
        agent_id,
        CRAWL_CONFIG,
    )
    return source_id


async def _insert_version(
    connection: asyncpg.Connection,
    *,
    source_id: uuid.UUID,
    user_id: uuid.UUID,
    version: int = 1,
    status: str = "staged",
) -> uuid.UUID:
    version_id = uuid.uuid4()
    await connection.execute(
        """
        INSERT INTO knowledge_source_versions
            (id, source_id, version, content_sha256, content, status, created_by)
        VALUES ($1, $2, $3, $4, '', $5, $6)
        """,
        version_id,
        source_id,
        version,
        hashlib.sha256(f"{source_id}:{version}".encode("utf-8")).hexdigest(),
        status,
        user_id,
    )
    return version_id


async def _insert_page_and_version(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    canonical_url: str = "https://example.invalid/a",
    content: str = "page body",
) -> tuple[uuid.UUID, uuid.UUID]:
    page_id = uuid.uuid4()
    page_version_id = uuid.uuid4()
    await connection.execute(
        """
        INSERT INTO knowledge_pages
            (id, workspace_id, agent_id, source_id, canonical_url, first_seen_at)
        VALUES ($1, $2, $3, $4, $5, now())
        """,
        page_id,
        workspace_id,
        agent_id,
        source_id,
        canonical_url,
    )
    await connection.execute(
        """
        INSERT INTO knowledge_page_versions
            (id, page_id, fetched_at, http_status, content_sha256, content, byte_size)
        VALUES ($1, $2, now(), 200, $3, $4, $5)
        """,
        page_version_id,
        page_id,
        hashlib.sha256(content.encode("utf-8")).hexdigest(),
        content,
        len(content.encode("utf-8")),
    )
    return page_id, page_version_id


# ---------------------------------------------------------------------------
# §15.2 — a page version is immutable in EVERY column
# ---------------------------------------------------------------------------


def test_page_version_non_status_columns_are_immutable(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """`knowledge_page_versions` has no status column, so "non-status
    columns" is every column it has: `page_id`, `fetched_at`,
    `http_status`, `content_sha256`, `content` and `byte_size` are all
    frozen after insert (§15.2 "There is no update path — a changed page
    produces a *new row*"). Each is attempted separately: a trigger that
    froze only `content` would pass a test that tried `content` alone."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id = await _insert_url_source(
                connection, workspace_id=infra_workspace["workspace_id"], agent_id=agent_id
            )
            page_id, page_version_id = await _insert_page_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                source_id=source_id,
            )
            other_page_id, _ = await _insert_page_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                source_id=source_id,
                canonical_url="https://example.invalid/b",
            )

            attempts: list[tuple[str, object]] = [
                ("page_id", other_page_id),
                ("fetched_at", None),  # replaced below with a real timestamp
                ("http_status", 404),
                ("content_sha256", "0" * 64),
                ("content", "tampered"),
                ("byte_size", 999),
            ]
            for column, value in attempts:
                if column == "fetched_at":
                    statement = (
                        "UPDATE knowledge_page_versions SET fetched_at = now() + interval '1 day' WHERE id = $1"
                    )
                    args: tuple[object, ...] = (page_version_id,)
                else:
                    statement = f"UPDATE knowledge_page_versions SET {column} = $1 WHERE id = $2"
                    args = (value, page_version_id)
                with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                    await connection.execute(statement, *args)

            # The row is untouched by the six rejected writes.
            row = await connection.fetchrow(
                "SELECT page_id, http_status, content, byte_size FROM knowledge_page_versions WHERE id = $1",
                page_version_id,
            )
            assert row is not None
            assert row["page_id"] == page_id
            assert row["http_status"] == 200
            assert row["content"] == "page body"
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §15.1 — downgrade() restores the 0010 schema exactly
# ---------------------------------------------------------------------------


def _scratch_dsn(base_dsn: str, database: str) -> str:
    parts = urlsplit(base_dsn)
    return urlunsplit((parts.scheme, parts.netloc, f"/{database}", parts.query, parts.fragment))


def _run_alembic(dsn: str, *args: str) -> None:
    env = dict(os.environ)
    env["DATABASE_URL"] = dsn
    env["PYTHONPATH"] = "src"
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        # The DSN carries a password; never echo it (fix 08 §5, redaction).
        raise AssertionError(f"alembic {' '.join(args)} failed:\n{result.stdout[-4000:]}\n{result.stderr[-4000:]}")


async def _catalog_snapshot(connection: asyncpg.Connection) -> dict[str, list[tuple[object, ...]]]:
    """Columns, constraints and indexes for `AFFECTED_TABLES`, in a stable
    order — the comparable shape `test_knowledge_migration_infra.py`'s
    `information_schema.columns` reads use, widened to constraints and
    indexes so a forgotten CHECK or index is caught too."""
    columns = await connection.fetch(
        """
        SELECT table_name, column_name, data_type, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = ANY($1::text[])
        ORDER BY table_name, column_name
        """,
        list(AFFECTED_TABLES),
    )
    constraints = await connection.fetch(
        """
        SELECT rel.relname AS table_name, con.conname, pg_get_constraintdef(con.oid) AS definition
        FROM pg_constraint con
        JOIN pg_class rel ON rel.oid = con.conrelid
        JOIN pg_namespace ns ON ns.oid = rel.relnamespace
        WHERE ns.nspname = 'public' AND rel.relname = ANY($1::text[])
        ORDER BY rel.relname, con.conname
        """,
        list(AFFECTED_TABLES),
    )
    indexes = await connection.fetch(
        """
        SELECT tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public' AND tablename = ANY($1::text[])
        ORDER BY tablename, indexname
        """,
        list(AFFECTED_TABLES),
    )
    triggers = await connection.fetch(
        """
        SELECT rel.relname AS table_name, tg.tgname
        FROM pg_trigger tg
        JOIN pg_class rel ON rel.oid = tg.tgrelid
        JOIN pg_namespace ns ON ns.oid = rel.relnamespace
        WHERE ns.nspname = 'public' AND NOT tg.tgisinternal AND rel.relname = ANY($1::text[])
        ORDER BY rel.relname, tg.tgname
        """,
        list(AFFECTED_TABLES),
    )
    functions = await connection.fetch(
        """
        SELECT p.proname
        FROM pg_proc p
        JOIN pg_namespace ns ON ns.oid = p.pronamespace
        WHERE ns.nspname = 'public' AND p.proname LIKE 'knowledge%guard'
        ORDER BY p.proname
        """
    )
    return {
        "columns": [tuple(r) for r in columns],
        "constraints": [tuple(r) for r in constraints],
        "indexes": [tuple(r) for r in indexes],
        "triggers": [tuple(r) for r in triggers],
        "functions": [tuple(r) for r in functions],
    }


def test_downgrade_restores_the_0010_schema_exactly(infra_settings: Settings) -> None:
    """Round trip `0010 -> 0011 -> 0010` in a throwaway database and
    compare a full catalog snapshot before and after. Asserting only that
    `downgrade()` ran without raising would pass for a downgrade that left
    `knowledge_chunks.page_version_id` behind, which is precisely the drift
    this proof exists to forbid.

    A scratch database, never the shared compose one: an `alembic
    downgrade` against the stack's database would take the schema away
    from every concurrently-running container and test for the length of
    the round trip."""

    scratch = f"t0015_roundtrip_{uuid.uuid4().hex[:16]}"
    base_dsn = infra_settings.database_url
    # Optional only so pydantic-settings can leave it for
    # `_fill_database_url` to fill; always a string by the time a fixture
    # hands the Settings over (see `api/config.py`'s own assertion).
    assert base_dsn is not None

    async def _create() -> None:
        connection = await asyncpg.connect(base_dsn)
        try:
            await connection.execute(f'CREATE DATABASE "{scratch}"')
        finally:
            await connection.close()
        # Same one line `docker/postgres/init.sql` runs against a fresh
        # compose volume — migration 0001 refuses to run without it, and a
        # `CREATE DATABASE`d scratch database inherits no extensions.
        connection = await asyncpg.connect(_scratch_dsn(base_dsn, scratch))
        try:
            await connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        finally:
            await connection.close()

    async def _drop() -> None:
        connection = await asyncpg.connect(base_dsn)
        try:
            await connection.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1", scratch
            )
            await connection.execute(f'DROP DATABASE IF EXISTS "{scratch}"')
        finally:
            await connection.close()

    async def _snapshot(dsn: str) -> dict[str, list[tuple[object, ...]]]:
        connection = await asyncpg.connect(dsn)
        try:
            return await _catalog_snapshot(connection)
        finally:
            await connection.close()

    try:
        asyncio.run(asyncio.wait_for(_create(), timeout=10.0))
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:  # pragma: no cover
        pytest.skip(
            f"SKIPPED-BLOCKING: compose Postgres unavailable at {infra_settings.database_fingerprint} "
            f"({exc.__class__.__name__}) — this is not a pass, it is an unproven infra claim."
        )
        return

    scratch_dsn = _scratch_dsn(base_dsn, scratch)
    try:
        _run_alembic(scratch_dsn, "upgrade", "0010")
        before = asyncio.run(_snapshot(scratch_dsn))
        assert before["columns"], "0010 snapshot is empty — the round trip would compare nothing to nothing"

        _run_alembic(scratch_dsn, "upgrade", "0011")
        at_head = asyncio.run(_snapshot(scratch_dsn))
        assert at_head != before, "upgrade to 0011 changed nothing about the affected tables"

        _run_alembic(scratch_dsn, "downgrade", "0010")
        after = asyncio.run(_snapshot(scratch_dsn))

        for key in ("columns", "constraints", "indexes", "triggers", "functions"):
            assert after[key] == before[key], (
                f"downgrade did not restore the 0010 {key} exactly.\n"
                f"only at 0010-before: {[r for r in before[key] if r not in after[key]]}\n"
                f"only at 0010-after:  {[r for r in after[key] if r not in before[key]]}"
            )
    finally:
        asyncio.run(_drop())


# ---------------------------------------------------------------------------
# §15.1 — chunks.page_version_id is nullable, and the nullability is used
# ---------------------------------------------------------------------------


def test_chunks_page_version_id_is_nullable_for_file_and_text_sources(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Both halves: the catalog says the column is nullable with no
    default and no CHECK naming it, and a real text-source chunk inserts
    with it left `NULL`. Omitting the second half would pass against a
    column made nullable and then constrained by a `NOT VALID` check."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            column = await connection.fetchrow(
                "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
                "WHERE table_name = 'knowledge_chunks' AND column_name = 'page_version_id'"
            )
            assert column is not None, "knowledge_chunks.page_version_id does not exist"
            assert column["is_nullable"] == "YES"
            assert column["column_default"] is None, "the column must carry no default (§15.1)"

            checks = await connection.fetch(
                """
                SELECT pg_get_constraintdef(con.oid) AS definition
                FROM pg_constraint con
                JOIN pg_class rel ON rel.oid = con.conrelid
                WHERE rel.relname = 'knowledge_chunks' AND con.contype = 'c'
                """
            )
            assert not [c for c in checks if "page_version_id" in c["definition"]], (
                "§15.1: page_version_id carries no check constraint"
            )

            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id = uuid.uuid4()
            await connection.execute(
                "INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title) "
                "VALUES ($1, $2, $3, 'text', 'text source')",
                source_id,
                infra_workspace["workspace_id"],
                agent_id,
            )
            version_id = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"]
            )
            chunk_id = uuid.uuid4()
            await connection.execute(
                """
                INSERT INTO knowledge_chunks
                    (id, workspace_id, agent_id, source_id, source_version_id, ordinal, text, embedding)
                VALUES ($1, $2, $3, $4, $5, 0, 'text chunk', $6::vector)
                """,
                chunk_id,
                infra_workspace["workspace_id"],
                agent_id,
                source_id,
                version_id,
                "[" + ",".join(["0.1"] * 64) + "]",
            )
            stored = await connection.fetchval(
                "SELECT page_version_id FROM knowledge_chunks WHERE id = $1", chunk_id
            )
            assert stored is None
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §15.1 — the membership primary key is the duplicate-page mechanism
# ---------------------------------------------------------------------------


def test_membership_primary_key_forbids_a_duplicate_page_in_one_snapshot(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """The same `page_version_id` twice in one `source_version_id` is a
    unique violation. The same page version in a DIFFERENT snapshot is
    fine — that is reuse (§15.3), and a primary key drawn over
    `page_version_id` alone would forbid the very mechanism this schema
    exists to allow, so both directions are asserted."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id = await _insert_url_source(
                connection, workspace_id=infra_workspace["workspace_id"], agent_id=agent_id
            )
            snapshot_a = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=1
            )
            snapshot_b = await _insert_version(
                connection, source_id=source_id, user_id=infra_workspace["user_id"], version=2
            )
            _page_id, page_version_id = await _insert_page_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                source_id=source_id,
            )

            await connection.execute(
                "INSERT INTO knowledge_source_version_pages (source_version_id, page_version_id, ordinal) "
                "VALUES ($1, $2, 0)",
                snapshot_a,
                page_version_id,
            )
            with pytest.raises(asyncpg.UniqueViolationError):
                await connection.execute(
                    "INSERT INTO knowledge_source_version_pages (source_version_id, page_version_id, ordinal) "
                    "VALUES ($1, $2, 1)",
                    snapshot_a,
                    page_version_id,
                )
            # Reuse across snapshots is exactly what §15.3 requires.
            await connection.execute(
                "INSERT INTO knowledge_source_version_pages (source_version_id, page_version_id, ordinal) "
                "VALUES ($1, $2, 0)",
                snapshot_b,
                page_version_id,
            )
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §15.1's two "without them TASK-0015 cannot run at all" schema parity
# claims. Neither appears in the subtask brief; both were found by reading
# the applied schema at 0010 rather than the plan's prose.
# ---------------------------------------------------------------------------


def test_source_type_check_admits_url(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """`knowledge_sources_source_type_check` was `IN ('text','qa','file')`
    as of `0009`. `0011` widens it to admit `'url'` — without which no URL
    source can be inserted and §15.7's `source_type = 'url'` predicate can
    never match a row. Asserted behaviourally (a `'url'` row inserts, a
    junk value still does not) rather than by string-matching the
    constraint definition."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id = await _insert_url_source(
                connection, workspace_id=infra_workspace["workspace_id"], agent_id=agent_id
            )
            stored = await connection.fetchval(
                "SELECT source_type FROM knowledge_sources WHERE id = $1", source_id
            )
            assert stored == "url"

            with pytest.raises(asyncpg.CheckViolationError):
                await connection.execute(
                    "INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title) "
                    "VALUES ($1, $2, $3, 'website', 'not a member of the closed set')",
                    uuid.uuid4(),
                    infra_workspace["workspace_id"],
                    agent_id,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_crawl_config_is_a_nullable_jsonb_column(infra_settings: Settings) -> None:
    """§15.1 item 2: `knowledge_sources.crawl_config JSONB NULL` — storage
    only. Route validation and CRUD over it are TASK-0016's; this task
    reads the column and never writes it from a request, so all that is
    proven here is that the column exists in the shape TASK-0016 will
    write into."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            column = await connection.fetchrow(
                "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
                "WHERE table_name = 'knowledge_sources' AND column_name = 'crawl_config'"
            )
            assert column is not None, "knowledge_sources.crawl_config does not exist"
            assert column["data_type"] == "jsonb"
            assert column["is_nullable"] == "YES"
            assert column["column_default"] is None
        finally:
            await connection.close()

    asyncio.run(_run())


def test_crawl_config_is_paired_with_the_url_source_type(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """`(source_type = 'url') = (crawl_config IS NOT NULL)` — an
    equivalence, so it is proven in BOTH directions and in both failing
    directions:

    - a `url` source WITHOUT a `crawl_config` is refused (§15.1: "a crawl
      cannot start without its `seed_urls`", made a schema fact rather
      than a hope that TASK-0016's route validates);
    - a NON-`url` source WITH a `crawl_config` is refused — a text or file
      source carrying crawl settings is a contradiction, and leaving that
      half unconstrained would let one accumulate silently;
    - the two legal combinations both insert.

    It is also proven that the pairing survives an UPDATE, not only an
    INSERT: flipping a text source to `'url'` without supplying a config
    must fail, which is exactly the shape a careless data fix takes."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])

            async def _insert(source_type: str, crawl_config: str | None) -> uuid.UUID:
                source_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO knowledge_sources "
                    "(id, workspace_id, agent_id, source_type, title, crawl_config) "
                    "VALUES ($1, $2, $3, $4, 'pairing test', $5::jsonb)",
                    source_id,
                    infra_workspace["workspace_id"],
                    agent_id,
                    source_type,
                    crawl_config,
                )
                return source_id

            # Legal: url with a config, text without one.
            url_source = await _insert("url", CRAWL_CONFIG)
            text_source = await _insert("text", None)

            # Illegal, both directions.
            with pytest.raises(asyncpg.CheckViolationError):
                await _insert("url", None)
            with pytest.raises(asyncpg.CheckViolationError):
                await _insert("text", CRAWL_CONFIG)

            # And the pairing binds UPDATEs, not only INSERTs.
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.execute(
                    "UPDATE knowledge_sources SET source_type = 'url' WHERE id = $1", text_source
                )
            with pytest.raises(asyncpg.CheckViolationError):
                await connection.execute(
                    "UPDATE knowledge_sources SET crawl_config = NULL WHERE id = $1", url_source
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_sync_state_columns_0008_already_provided_are_not_re_added(infra_settings: Settings) -> None:
    """§15.1: `next_sync_at` and `schedule_enabled` already exist as of
    `0008` and MUST NOT be re-added; `0011` adds only `last_sync_error`,
    `consecutive_sync_failures` and `schedule_hours`. A migration that
    re-added an existing column would not run at all, so the real content
    of this test is the defaults and nullability of the three new ones —
    `consecutive_sync_failures` defaulting to `0` rather than `NULL` is
    what lets §15.9's backoff arithmetic increment without a null
    guard."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await connection.fetch(
                "SELECT column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_name = 'knowledge_sources'"
            )
            by_name = {r["column_name"]: r for r in rows}
            for expected in ("next_sync_at", "schedule_enabled"):
                assert expected in by_name, f"{expected} should have existed since 0008"

            assert by_name["last_sync_error"]["data_type"] == "text"
            assert by_name["last_sync_error"]["is_nullable"] == "YES"

            failures = by_name["consecutive_sync_failures"]
            assert failures["is_nullable"] == "NO"
            assert failures["column_default"] is not None and "0" in failures["column_default"]

            hours = by_name["schedule_hours"]
            assert hours["is_nullable"] == "NO"
            assert hours["column_default"] is not None and "24" in hours["column_default"]
        finally:
            await connection.close()

    asyncio.run(_run())
