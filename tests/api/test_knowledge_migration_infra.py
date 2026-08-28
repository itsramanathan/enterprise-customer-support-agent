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
