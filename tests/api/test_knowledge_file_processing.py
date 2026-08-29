"""TASK-0012 group (a) — `docs/specs/phase2-contracts.md` §13.1/§13.2,
migration `0010_knowledge_scan_metadata`, ADR 0041 §2.1.

Same conventions as `test_knowledge_migration_infra.py`: `@pytest.mark.infra`
where real trigger/CHECK/CAS behavior is under test (no fake can
demonstrate a live Postgres trigger or a real lease-guarded row-count
UPDATE), plain `def test_...()` with `asyncio.run(...)` inside (asyncpg
connections are loop-bound — see `conftest.py`'s module docstring), one
throwaway `infra_workspace`/agent/queue per test, skips loudly rather than
failing when compose Postgres is unreachable. The serializer test at the
bottom is a plain offline unit test — no database involved.

EXP-0013 discipline: every job row this file inserts uses its OWN
`infra_workspace` (never the seeded demo workspace) and its own per-test
`queue` string, and no timestamp is ever backdated — the one place a
clock value is injected (`scanned_at`) is passed explicitly by the test,
never read from `now()` inside application code under test.
"""
from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import datetime, timezone

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import FileSourceSummary, IngestionJobConflictError
from enterprise_support_agent.api.routes.knowledge import _serialize_file

# Not a module-wide `pytestmark`: the serializer test at the bottom of this
# file is a plain offline unit test (no database) — every OTHER test here
# is individually decorated `@pytest.mark.infra` instead.


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)",
        agent_id,
        workspace_id,
        f"infra-test-agent-{agent_id}",
    )
    return agent_id


async def _insert_source_and_staged_text_version(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    user_id: uuid.UUID,
    content: str = "hello world",
) -> tuple[uuid.UUID, uuid.UUID]:
    """A `text`-typed source/version (`blob_id IS NULL`) — used to prove
    the one-shot allowance never applies off a `file` version."""
    source_id = uuid.uuid4()
    version_id = uuid.uuid4()
    content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
    await connection.execute(
        "INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title) "
        "VALUES ($1, $2, $3, 'text', 'infra test text source')",
        source_id,
        workspace_id,
        agent_id,
    )
    await connection.execute(
        "INSERT INTO knowledge_source_versions "
        "(id, source_id, version, content_sha256, content, status, created_by) "
        "VALUES ($1, $2, 1, $3, $4, 'staged', $5)",
        version_id,
        source_id,
        content_sha256,
        content,
        user_id,
    )
    return source_id, version_id


async def _insert_file_source_version(
    connection: asyncpg.Connection,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    user_id: uuid.UUID,
    file_name: str = "report.pdf",
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """A `file`-typed source with one `staged` version, `content = ''`,
    naming a `finalized` blob — the exact shape TASK-0011's
    `finalize_file_source` leaves behind (§12.3 step 5). Raw SQL, not the
    repository, matching `test_knowledge_migration_infra.py`'s own
    `_insert_file_source_version` (schema/CHECK proofs, not
    repository-layer proofs)."""
    source_id = uuid.uuid4()
    version_id = uuid.uuid4()
    blob_id = uuid.uuid4()
    empty_sha = hashlib.sha256(b"").hexdigest()
    await connection.execute(
        "INSERT INTO knowledge_sources (id, workspace_id, agent_id, source_type, title) "
        "VALUES ($1, $2, $3, 'file', 'infra test file source')",
        source_id,
        workspace_id,
        agent_id,
    )
    await connection.execute(
        "INSERT INTO knowledge_blobs "
        "(id, workspace_id, agent_id, source_version_id, key, expected_bytes, actual_bytes, sha256, "
        " content_type, state, finalized_at) "
        "VALUES ($1, $2, $3, NULL, $4, 10, 10, $5, 'application/pdf', 'finalized', now())",
        blob_id,
        workspace_id,
        agent_id,
        f"{blob_id.hex[:2]}/{blob_id}",
        "0" * 64,
    )
    await connection.execute(
        "INSERT INTO knowledge_source_versions "
        "(id, source_id, version, content_sha256, content, status, created_by, "
        " file_name, mime_type, byte_size, blob_id, blob_sha256, scan_status, scan_engine) "
        "VALUES ($1, $2, 1, $3, '', 'staged', $4, $5, 'application/pdf', 10, $6, $7, 'pending', NULL)",
        version_id,
        source_id,
        empty_sha,
        user_id,
        file_name,
        blob_id,
        "0" * 64,
    )
    await connection.execute(
        "UPDATE knowledge_blobs SET source_version_id = $1 WHERE id = $2", version_id, blob_id
    )
    return source_id, version_id, blob_id


async def _insert_running_train_job(
    connection: asyncpg.Connection,
    *,
    source_id: uuid.UUID,
    source_version_id: uuid.UUID,
    queue: str,
    lease_owner: str,
) -> uuid.UUID:
    job_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO ingestion_jobs "
        "(id, source_id, source_version_id, status, kind, attempt, max_attempts, queue, lease_owner) "
        "VALUES ($1, $2, $3, 'running', 'train', 1, 3, $4, $5)",
        job_id,
        source_id,
        source_version_id,
        queue,
        lease_owner,
    )
    return job_id


def _queue() -> str:
    return f"q-{uuid.uuid4().hex[:10]}"


# ---------------------------------------------------------------------------
# §13.1: the one-shot content/content_sha256 allowance (migration 0010's
# replaced trigger).
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_trigger_allows_content_to_be_filled_exactly_once_from_empty_on_a_staged_file_version(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id, _blob_id = await _insert_file_source_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            new_sha = hashlib.sha256(b"extracted, sanitized text").hexdigest()
            await connection.execute(
                "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 WHERE id = $3",
                "extracted, sanitized text",
                new_sha,
                version_id,
            )
            row = await connection.fetchrow(
                "SELECT content, content_sha256, status FROM knowledge_source_versions WHERE id = $1", version_id
            )
            assert row is not None
            assert row["content"] == "extracted, sanitized text"
            assert row["content_sha256"] == new_sha
            assert row["status"] == "staged"  # the one-shot is not a status transition
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_trigger_rejects_a_second_content_change_a_change_on_a_text_version_and_a_change_on_an_active_version(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])

            # (a) a SECOND content change after the one-shot has fired is rejected.
            _source1, version1, _blob1 = await _insert_file_source_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            first_sha = hashlib.sha256(b"first parse").hexdigest()
            await connection.execute(
                "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 WHERE id = $3",
                "first parse",
                first_sha,
                version1,
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 WHERE id = $3",
                    "second parse",
                    hashlib.sha256(b"second parse").hexdigest(),
                    version1,
                )

            # (b) a change on a TEXT version (blob_id IS NULL) is rejected —
            # the one-shot's OLD.blob_id IS NOT NULL clause never matches.
            _text_source, text_version = await _insert_source_and_staged_text_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 WHERE id = $3",
                    "tampered",
                    hashlib.sha256(b"tampered").hexdigest(),
                    text_version,
                )

            # (c) a change on an ACTIVE file version is rejected — the
            # one-shot's OLD.status = 'staged' clause never matches.
            _source2, version2, _blob2 = await _insert_file_source_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            sha2 = hashlib.sha256(b"parsed once").hexdigest()
            await connection.execute(
                "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 WHERE id = $3",
                "parsed once",
                sha2,
                version2,
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'active' WHERE id = $1", version2
            )
            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 WHERE id = $3",
                    "rewritten after activation",
                    hashlib.sha256(b"rewritten after activation").hexdigest(),
                    version2,
                )
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_trigger_still_allows_scan_columns_to_change_freely_on_any_file_version(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            _source_id, version_id, _blob_id = await _insert_file_source_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            scanned_at = datetime(2026, 8, 29, 10, 0, tzinfo=timezone.utc)
            await connection.execute(
                "UPDATE knowledge_source_versions SET scan_status = $1, scan_engine = $2, "
                "scan_signature_version = $3, scanned_at = $4 WHERE id = $5",
                "clean",
                "clamd",
                "27000",
                scanned_at,
                version_id,
            )
            row = await connection.fetchrow(
                "SELECT scan_status, scan_engine, scan_signature_version, scanned_at "
                "FROM knowledge_source_versions WHERE id = $1",
                version_id,
            )
            assert row is not None
            assert row["scan_status"] == "clean"
            assert row["scan_engine"] == "clamd"
            assert row["scan_signature_version"] == "27000"
            assert row["scanned_at"] == scanned_at

            # Also freely mutable on an ACTIVE version (a rescan's whole
            # point, §13.5) — unlike content, which is frozen once active.
            sha = hashlib.sha256(b"activated content").hexdigest()
            await connection.execute(
                "UPDATE knowledge_source_versions SET content = $1, content_sha256 = $2 WHERE id = $3",
                "activated content",
                sha,
                version_id,
            )
            await connection.execute(
                "UPDATE knowledge_source_versions SET status = 'active' WHERE id = $1", version_id
            )
            rescanned_at = datetime(2026, 8, 30, 9, 0, tzinfo=timezone.utc)
            await connection.execute(
                "UPDATE knowledge_source_versions SET scan_status = $1, scanned_at = $2 WHERE id = $3",
                "flagged",
                rescanned_at,
                version_id,
            )
            row2 = await connection.fetchrow(
                "SELECT scan_status, scanned_at FROM knowledge_source_versions WHERE id = $1", version_id
            )
            assert row2 is not None
            assert row2["scan_status"] == "flagged"
            assert row2["scanned_at"] == rescanned_at
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §13.1: ingestion_jobs.kind widens to 'rescan';
# ck_ingestion_jobs_rescan_has_version.
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_ingestion_jobs_accepts_kind_rescan_only_with_a_source_version_id(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        job_id = uuid.uuid4()
        try:
            agent_id = await _insert_agent(connection, infra_workspace["workspace_id"])
            source_id, version_id, _blob_id = await _insert_file_source_version(
                connection,
                workspace_id=infra_workspace["workspace_id"],
                agent_id=agent_id,
                user_id=infra_workspace["user_id"],
            )
            await connection.execute(
                "INSERT INTO ingestion_jobs "
                "(id, source_id, source_version_id, status, kind, attempt, max_attempts, queue) "
                "VALUES ($1, $2, $3, 'queued', 'rescan', 1, 3, $4)",
                job_id,
                source_id,
                version_id,
                _queue(),
            )
            row = await connection.fetchrow(
                "SELECT kind, source_version_id FROM ingestion_jobs WHERE id = $1", job_id
            )
            assert row is not None
            assert row["kind"] == "rescan"
            assert row["source_version_id"] == version_id

            with pytest.raises(asyncpg.IntegrityConstraintViolationError):
                await connection.execute(
                    "INSERT INTO ingestion_jobs "
                    "(id, source_id, source_version_id, status, kind, attempt, max_attempts, queue) "
                    "VALUES ($1, $2, NULL, 'queued', 'rescan', 1, 3, $3)",
                    uuid.uuid4(),
                    source_id,
                    _queue(),
                )
        finally:
            await connection.execute("DELETE FROM ingestion_jobs WHERE id = $1", job_id)
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §13.2: record_parse_result (the one-shot CAS) and record_scan_result
# (lease-guarded, no CAS), against the real repository + real Postgres.
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_record_parse_result_writes_once_and_returns_false_on_a_second_call_or_a_lost_lease(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    from .conftest import infra_repository

    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id, version_id, _blob_id = await _insert_file_source_version(
                connection, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id
            )
            queue = _queue()
            lease_owner = f"worker-{uuid.uuid4().hex[:8]}"
            job_id = await _insert_running_train_job(
                connection, source_id=source_id, source_version_id=version_id, queue=queue, lease_owner=lease_owner
            )

            async with infra_repository(infra_settings) as repo:
                new_sha = hashlib.sha256(b"extracted text").hexdigest()
                ok = await repo.record_parse_result(
                    version_id,
                    content="extracted text",
                    content_sha256=new_sha,
                    job_id=job_id,
                    lease_owner=lease_owner,
                    now=datetime.now(timezone.utc),
                )
                assert ok is True
                row = await connection.fetchrow(
                    "SELECT content, content_sha256 FROM knowledge_source_versions WHERE id = $1", version_id
                )
                assert row is not None
                assert row["content"] == "extracted text"
                assert row["content_sha256"] == new_sha

                # Second call: the CAS predicate (`content = ''`) no longer
                # matches — an earlier claimant already parsed this version.
                again = await repo.record_parse_result(
                    version_id,
                    content="a different claimant's text",
                    content_sha256=hashlib.sha256(b"a different claimant's text").hexdigest(),
                    job_id=job_id,
                    lease_owner=lease_owner,
                    now=datetime.now(timezone.utc),
                )
                assert again is False
                unchanged = await connection.fetchrow(
                    "SELECT content FROM knowledge_source_versions WHERE id = $1", version_id
                )
                assert unchanged is not None
                assert unchanged["content"] == "extracted text"

                # Lost lease: a FRESH staged version + running job, but the
                # caller no longer holds the lease (wrong lease_owner) ->
                # False, content stays untouched at ''.
                _source2, version2, _blob2 = await _insert_file_source_version(
                    connection, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id
                )
                job2_id = await _insert_running_train_job(
                    connection,
                    source_id=_source2,
                    source_version_id=version2,
                    queue=queue,
                    lease_owner=lease_owner,
                )
                lost = await repo.record_parse_result(
                    version2,
                    content="x",
                    content_sha256=hashlib.sha256(b"x").hexdigest(),
                    job_id=job2_id,
                    lease_owner="a-different-owner-that-never-held-this-lease",
                    now=datetime.now(timezone.utc),
                )
                assert lost is False
                still_empty = await connection.fetchrow(
                    "SELECT content FROM knowledge_source_versions WHERE id = $1", version2
                )
                assert still_empty is not None
                assert still_empty["content"] == ""
        finally:
            await connection.close()

    asyncio.run(_run())


@pytest.mark.infra
def test_record_scan_result_rewrites_only_the_four_scan_columns_under_the_lease_guard(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    from .conftest import infra_repository

    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id, version_id, _blob_id = await _insert_file_source_version(
                connection, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id
            )
            queue = _queue()
            lease_owner = f"worker-{uuid.uuid4().hex[:8]}"
            job_id = await _insert_running_train_job(
                connection, source_id=source_id, source_version_id=version_id, queue=queue, lease_owner=lease_owner
            )

            async with infra_repository(infra_settings) as repo:
                scanned_at = datetime.now(timezone.utc)
                ok = await repo.record_scan_result(
                    version_id,
                    scan_status="clean",
                    scan_engine="clamd",
                    scan_signature_version="27000",
                    scanned_at=scanned_at,
                    job_id=job_id,
                    lease_owner=lease_owner,
                )
                assert ok is True
                row = await connection.fetchrow(
                    "SELECT content, content_sha256, status, scan_status, scan_engine, "
                    "scan_signature_version, scanned_at FROM knowledge_source_versions WHERE id = $1",
                    version_id,
                )
                assert row is not None
                assert row["scan_status"] == "clean"
                assert row["scan_engine"] == "clamd"
                assert row["scan_signature_version"] == "27000"
                assert row["scanned_at"] == scanned_at
                # No CAS here — but the four scan columns are ALL this
                # method ever writes; content/status are untouched.
                assert row["content"] == ""
                assert row["status"] == "staged"

                lost = await repo.record_scan_result(
                    version_id,
                    scan_status="flagged",
                    scan_engine="clamd",
                    scan_signature_version="27001",
                    scanned_at=datetime.now(timezone.utc),
                    job_id=job_id,
                    lease_owner="a-different-owner-that-never-held-this-lease",
                )
                assert lost is False
                unchanged = await connection.fetchrow(
                    "SELECT scan_status FROM knowledge_source_versions WHERE id = $1", version_id
                )
                assert unchanged is not None
                assert unchanged["scan_status"] == "clean"
        finally:
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# §13.5 (kind-aware supersession, the repository half — the route is
# group (d)): train and rescan enqueues never supersede each other.
# ---------------------------------------------------------------------------


@pytest.mark.infra
def test_train_and_rescan_enqueues_never_supersede_each_other_and_signal_conflict(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    from .conftest import infra_repository

    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        connection = await asyncpg.connect(infra_settings.database_url)
        created_rescan_ids: list[uuid.UUID] = []
        try:
            agent_id = await _insert_agent(connection, workspace_id)
            source_id, version_id, _blob_id = await _insert_file_source_version(
                connection, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id
            )
            queue = _queue()

            async with infra_repository(infra_settings) as repo:
                # A queued train row IS superseded by a second train
                # enqueue — existing §11.4 behavior, unaffected by this task.
                train1 = await repo.create_ingestion_job(
                    workspace_id, agent_id, source_id, request_id="r1", actor_user_id=user_id,
                    max_attempts=3, queue=queue,
                )
                train2 = await repo.create_ingestion_job(
                    workspace_id, agent_id, source_id, request_id="r2", actor_user_id=user_id,
                    max_attempts=3, queue=queue,
                )
                superseded = await connection.fetchrow(
                    "SELECT status, superseded_by FROM ingestion_jobs WHERE id = $1", train1.id
                )
                assert superseded is not None
                assert superseded["status"] == "superseded"
                assert superseded["superseded_by"] == train2.id

                # A rescan enqueue while a queued TRAIN row is open: no
                # supersession, no row — a conflict signal instead.
                with pytest.raises(IngestionJobConflictError):
                    await repo.enqueue_rescan_job(
                        workspace_id, agent_id, source_id, version_id,
                        request_id="r3", actor_user_id=user_id, max_attempts=3, queue=queue,
                    )
                still_queued = await connection.fetchrow(
                    "SELECT status FROM ingestion_jobs WHERE id = $1", train2.id
                )
                assert still_queued is not None
                assert still_queued["status"] == "queued"

                # Clear the open train row, then a rescan enqueue succeeds.
                await connection.execute(
                    "UPDATE ingestion_jobs SET status = 'succeeded', finished_at = now() WHERE id = $1",
                    train2.id,
                )
                rescan1 = await repo.enqueue_rescan_job(
                    workspace_id, agent_id, source_id, version_id,
                    request_id="r4", actor_user_id=user_id, max_attempts=3, queue=queue,
                )
                created_rescan_ids.append(rescan1.id)
                assert rescan1.kind == "rescan"

                # Symmetric: while the RESCAN row is open, a train enqueue
                # is a conflict too — never a supersession, no new row.
                with pytest.raises(IngestionJobConflictError):
                    await repo.create_ingestion_job(
                        workspace_id, agent_id, source_id, request_id="r5", actor_user_id=user_id,
                        max_attempts=3, queue=queue,
                    )
                rescan_row = await connection.fetchrow(
                    "SELECT status, superseded_by FROM ingestion_jobs WHERE id = $1", rescan1.id
                )
                assert rescan_row is not None
                assert rescan_row["status"] == "queued"
                assert rescan_row["superseded_by"] is None
        finally:
            # Ordering trap (this task's dispatch): a `rescan` row left
            # committed would make 0009's kind CHECK restoration raise at
            # `alembic downgrade 0009` — delete every one this test
            # created before the round-trip proof runs.
            for rescan_id in created_rescan_ids:
                await connection.execute("DELETE FROM ingestion_jobs WHERE id = $1", rescan_id)
            await connection.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Serializer: `Source.file`'s new keys. Offline — no database.
# ---------------------------------------------------------------------------


def test_source_file_block_carries_scan_engine_signature_version_and_scanned_at() -> None:
    scanned_at = datetime(2026, 8, 29, 12, 0, tzinfo=timezone.utc)
    scanned = FileSourceSummary(
        name="report.pdf",
        mime_type="application/pdf",
        byte_size=1024,
        scan_status="clean",
        blob_state="finalized",
        scan_engine="clamd",
        scan_signature_version="27000",
        scanned_at=scanned_at,
    )
    payload = _serialize_file(scanned)
    assert payload is not None
    assert payload["scan_engine"] == "clamd"
    assert payload["scan_signature_version"] == "27000"
    assert payload["scanned_at"] == scanned_at.isoformat()

    pending = FileSourceSummary(
        name="report.pdf",
        mime_type="application/pdf",
        byte_size=1024,
        scan_status="pending",
        blob_state="finalized",
    )
    pending_payload = _serialize_file(pending)
    assert pending_payload is not None
    assert pending_payload["scan_engine"] is None
    assert pending_payload["scan_signature_version"] is None
    assert pending_payload["scanned_at"] is None
