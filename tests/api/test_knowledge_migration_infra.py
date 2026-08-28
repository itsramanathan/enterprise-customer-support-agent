"""Claims migration `0006_knowledge_sources_versions_jobs.py`'s
`knowledge_source_versions_guard` trigger makes that a fake structurally
cannot demonstrate: real trigger enforcement of column immutability and
the status-transition state machine, proven against the real compose
Postgres.

`docs/specs/phase2-contracts.md` §1: "Edit = new version... no existing
version row is ever updated (DB trigger, same shape as migration 0005's
published-config guard)"; §2's activation is only safe because of exactly
this. There is no fake connection to assert a trigger against — this is
DB behavior, provable only live.

Same conventions as `test_infra_semantics.py`: `@pytest.mark.infra`, one
throwaway workspace/user/agent per test via `infra_workspace` (conftest.py)
plus a test-local `_insert_agent` helper, plain `def test_...` with
`asyncio.run(...)` inside (asyncpg connections are loop-bound — see
conftest.py's module docstring), skips loudly rather than failing when
compose Postgres is unreachable.
"""
from __future__ import annotations

import asyncio
import hashlib
import uuid

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings

pytestmark = pytest.mark.infra


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
        agent_id,
        workspace_id,
        f"infra-test-agent-{agent_id}",
    )
    return agent_id


async def _insert_source_and_staged_version(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    user_id: uuid.UUID,
    content: str = "hello world",
) -> tuple[uuid.UUID, uuid.UUID]:
    source_id = uuid.uuid4()
    version_id = uuid.uuid4()
    content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
    await connection.execute(
        """
        INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title)
        VALUES ($1, $2, $3, 'text', 'infra test source')
        """,
        source_id,
        workspace_id,
        agent_id,
    )
    await connection.execute(
        """
        INSERT INTO knowledge_source_versions
            (id, source_id, version, content_sha256, content, status, created_by)
        VALUES ($1, $2, 1, $3, $4, 'staged', $5)
        """,
        version_id,
        source_id,
        content_sha256,
        content,
        user_id,
    )
    return source_id, version_id


# ---------------------------------------------------------------------------
# Non-status column immutability
# ---------------------------------------------------------------------------


def test_updating_content_on_a_version_row_is_rejected(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET content = $1 WHERE id = $2",
                    "tampered content",
                    version_id,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_updating_content_sha256_on_a_version_row_is_rejected(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET content_sha256 = $1 WHERE id = $2",
                    "0" * 64,
                    version_id,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Allowed status transitions: staged -> active -> superseded, staged -> failed
# ---------------------------------------------------------------------------


def test_staged_to_active_transition_is_allowed(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'active' WHERE id = $1", version_id
            )
            status = await connection.fetchval(
                "SELECT status FROM knowledge_source_versions WHERE id = $1", version_id
            )
            assert status == "active"
        finally:
            await connection.close()

    asyncio.run(_run())


def test_active_to_superseded_transition_is_allowed(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'active' WHERE id = $1", version_id
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'superseded' WHERE id = $1", version_id
            )
            status = await connection.fetchval(
                "SELECT status FROM knowledge_source_versions WHERE id = $1", version_id
            )
            assert status == "superseded"
        finally:
            await connection.close()

    asyncio.run(_run())


def test_staged_to_failed_transition_is_allowed(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'failed' WHERE id = $1", version_id
            )
            status = await connection.fetchval(
                "SELECT status FROM knowledge_source_versions WHERE id = $1", version_id
            )
            assert status == "failed"
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Illegal status transitions
# ---------------------------------------------------------------------------


def test_staged_to_superseded_transition_is_rejected(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Only `active -> superseded` is legal; `staged` must go through
    `active` first."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET status = 'superseded' WHERE id = $1", version_id
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_active_to_staged_transition_is_rejected(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'active' WHERE id = $1", version_id
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET status = 'staged' WHERE id = $1", version_id
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_failed_to_active_transition_is_rejected(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """`failed` is terminal — no transition out of it is in the allowed
    set (`staged -> active|failed`, `active -> superseded` — `failed` is
    never an OLD.status in either clause)."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id = await _insert_source_and_staged_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'failed' WHERE id = $1", version_id
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET status = 'active' WHERE id = $1", version_id
                )
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# FK chain (invariants companion): a knowledge_source_versions/ingestion_jobs
# row with no matching knowledge_sources row is rejected by the FK, proving
# live what the offline invariant test only proves from the DDL text.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# TASK-0010 (contracts §11.1, migration 0008): durable-job columns, the
# widened status CHECK, source_version_id nullability, the partial unique
# index, and knowledge_sources' new schedule columns.
# ---------------------------------------------------------------------------


async def _insert_source_and_version(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    user_id: uuid.UUID,
) -> tuple[uuid.UUID, uuid.UUID]:
    return await _insert_source_and_staged_version(
        connection, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id
    )


def test_ingestion_jobs_has_every_durable_job_column_with_expected_type_and_nullability(
    infra_settings: Settings,
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await connection.fetch(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'ingestion_jobs'"
            )
            columns = {r["column_name"]: (r["data_type"], r["is_nullable"]) for r in rows}
            expected = {
                "kind": ("text", "NO"),
                "requested_by": ("uuid", "YES"),
                "request_id": ("text", "YES"),
                "attempt": ("integer", "NO"),
                "max_attempts": ("integer", "NO"),
                "lease_owner": ("text", "YES"),
                "lease_expires_at": ("timestamp with time zone", "YES"),
                "heartbeat_at": ("timestamp with time zone", "YES"),
                "superseded_by": ("uuid", "YES"),
                "failure_kind": ("text", "YES"),
                "progress": ("jsonb", "NO"),
                "cancel_requested_at": ("timestamp with time zone", "YES"),
                "inject_failure": ("boolean", "NO"),
                "queue": ("text", "NO"),
            }
            for name, (data_type, nullable) in expected.items():
                assert name in columns, f"ingestion_jobs is missing column {name!r}"
                assert columns[name] == (data_type, nullable), (
                    f"ingestion_jobs.{name}: expected {(data_type, nullable)}, got {columns[name]}"
                )
            # source_version_id: nullable now (was NOT NULL under 0006/0007).
            assert columns["source_version_id"] == ("uuid", "YES")
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_queue_defaults_to_default_and_backfills_existing_rows(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """TASK-0010 group (b2), in-task revision of migration 0008 (§11.1):
    `queue TEXT NOT NULL DEFAULT 'default'` — an INSERT that never
    mentions `queue` gets 'default', exactly the same `ADD COLUMN ...
    DEFAULT` backfill mechanism `max_attempts` already documents (module
    docstring of migration 0008)."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            job_id = uuid.uuid4()
            await connection.execute(
                "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts) "
                "VALUES ($1, $2, $3, 'queued', 3)",
                job_id,
                source_id,
                version_id,
            )
            queue = await connection.fetchval("SELECT queue FROM ingestion_jobs WHERE id = $1", job_id)
            assert queue == "default"
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_queue_check_rejects_empty_string(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts, queue) "
                    "VALUES ($1, $2, $3, 'queued', 3, '')",
                    uuid.uuid4(),
                    source_id,
                    version_id,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_kind_check_rejects_unknown_kind(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, kind, max_attempts) "
                    "VALUES ($1, $2, $3, 'queued', 'not_a_real_kind', 3)",
                    uuid.uuid4(),
                    source_id,
                    version_id,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_status_check_accepts_superseded(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            job_id = uuid.uuid4()
            await connection.execute(
                "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts) "
                "VALUES ($1, $2, $3, 'superseded', 3)",
                job_id,
                source_id,
                version_id,
            )
            status = await connection.fetchval("SELECT status FROM ingestion_jobs WHERE id = $1", job_id)
            assert status == "superseded"
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_train_kind_requires_a_source_version(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§11.1: `CHECK (kind <> 'train' OR source_version_id IS NOT NULL)` —
    a `train` row with a NULL version is rejected."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, _version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, kind, max_attempts) "
                    "VALUES ($1, $2, NULL, 'queued', 'train', 3)",
                    uuid.uuid4(),
                    source_id,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_source_sync_kind_allows_a_null_source_version(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, _version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            job_id = uuid.uuid4()
            await connection.execute(
                "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, kind, max_attempts) "
                "VALUES ($1, $2, NULL, 'queued', 'source_sync', 3)",
                job_id,
                source_id,
            )
            version_id = await connection.fetchval(
                "SELECT source_version_id FROM ingestion_jobs WHERE id = $1", job_id
            )
            assert version_id is None
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_one_open_per_source_partial_unique_index_rejects_a_second_open_row(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts) "
                "VALUES ($1, $2, $3, 'queued', 3)",
                uuid.uuid4(),
                source_id,
                version_id,
            )
            with pytest.raises(asyncpg.UniqueViolationError):
                await connection.execute(
                    "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts) "
                    "VALUES ($1, $2, $3, 'running', 3)",
                    uuid.uuid4(),
                    source_id,
                    version_id,
                )
            # A terminal row (failed/succeeded/superseded) does not count
            # as "open" — a second queued row for the same source is fine
            # once the first is terminal.
            await connection.execute(
                "UPDATE ingestion_jobs SET status = 'failed', finished_at = now() WHERE source_id = $1", source_id
            )
            await connection.execute(
                "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts) "
                "VALUES ($1, $2, $3, 'queued', 3)",
                uuid.uuid4(),
                source_id,
                version_id,
            )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_ingestion_jobs_one_open_per_source_index_is_queue_agnostic(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """TASK-0010 group (b2), contracts §11.1: "the one-open-job-per-source
    index stays queue-agnostic (a product invariant across queues)" — a
    second open row for the same source is rejected even when it names a
    DIFFERENT queue from the first."""

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, version_id = await _insert_source_and_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts, queue) "
                "VALUES ($1, $2, $3, 'queued', 3, 'queue-a')",
                uuid.uuid4(),
                source_id,
                version_id,
            )
            with pytest.raises(asyncpg.UniqueViolationError):
                await connection.execute(
                    "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts, queue) "
                    "VALUES ($1, $2, $3, 'queued', 3, 'queue-b')",
                    uuid.uuid4(),
                    source_id,
                    version_id,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


def test_knowledge_sources_has_next_sync_at_and_schedule_enabled_columns(
    infra_settings: Settings,
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await connection.fetch(
                "SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns "
                "WHERE table_name = 'knowledge_sources' AND column_name IN ('next_sync_at', 'schedule_enabled')"
            )
            columns = {r["column_name"]: (r["data_type"], r["is_nullable"]) for r in rows}
            assert columns["next_sync_at"] == ("timestamp with time zone", "YES")
            assert columns["schedule_enabled"] == ("boolean", "NO")
        finally:
            await connection.close()

    asyncio.run(_run())


def test_version_insert_rejected_for_nonexistent_source(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            with pytest.raises(asyncpg.ForeignKeyViolationError):
                await connection.execute(
                    """
                    INSERT INTO knowledge_source_versions
                        (id, source_id, version, content_sha256, content, status, created_by)
                    VALUES ($1, $2, 1, $3, 'x', 'staged', $4)
                    """,
                    uuid.uuid4(),
                    uuid.uuid4(),  # no such source
                    hashlib.sha256(b"x").hexdigest(),
                    infra_workspace["user_id"],
                )
        finally:
            await connection.close()

    asyncio.run(_run())
