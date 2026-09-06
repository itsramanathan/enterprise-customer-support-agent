"""Live-Postgres proofs of TASK-0011's file storage foundation (`docs/specs/
phase2-contracts.md` §12, ADR 0039) — claims a fake repository cannot
demonstrate: real `FOR UPDATE` row-lock quota metering, real concurrent
reserves, a real finalize transaction's all-or-nothing commit, and the
real partial-expression index that keeps at most one open
`blob_reconcile` row. Same conventions as `test_ingestion_jobs_durable.py`:
`@pytest.mark.infra`, plain `def test_...(): asyncio.run(...)`,
`infra_workspace` for readiness + throwaway rows, a test-local
`_insert_agent` helper, fresh UUID rows per test, per-test queue names (a
live compose worker claims anything on the shared `default` queue).
"""
from __future__ import annotations

import asyncio
import json
import uuid

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import (
    BlobNotAvailableError,
    StorageQuotaExceededError,
)

from .conftest import infra_repository

pytestmark = pytest.mark.infra


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


async def _noop_rename() -> None:
    return None


# ---------------------------------------------------------------------------
# reserve_blob: quota metering under the row lock
# ---------------------------------------------------------------------------


def test_reserve_refuses_over_quota_under_the_row_lock_and_two_uploads_cannot_both_pass(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "reserve-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo_x, infra_repository(infra_settings) as repo_y:
            results = await asyncio.gather(
                repo_x.reserve_blob(
                    workspace_id, agent_id, expected_bytes=60, content_type="application/pdf", quota_bytes=100
                ),
                repo_y.reserve_blob(
                    workspace_id, agent_id, expected_bytes=60, content_type="application/pdf", quota_bytes=100
                ),
                return_exceptions=True,
            )

        successes = [r for r in results if not isinstance(r, BaseException)]
        failures = [r for r in results if isinstance(r, BaseException)]
        assert len(successes) == 1, f"exactly one reserve must pass under the row lock, got {results}"
        assert len(failures) == 1
        assert isinstance(failures[0], StorageQuotaExceededError)
        assert successes[0].state == "reserved"
        assert successes[0].expected_bytes == 60

    asyncio.run(_run())


def test_reserve_creates_the_workspace_storage_row_on_first_use_with_the_given_quota(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "reserve-first-use")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            blob = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=10, content_type="text/plain", quota_bytes=500
            )
            assert blob.state == "reserved"
            assert blob.expected_bytes == 10
            assert blob.key  # opaque, non-empty

            summary = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[agent_id])
            assert summary.quota_bytes == 500
            assert summary.used_bytes == 10

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# finalize: one transaction, rename issued last, blob-not-available refusal
# ---------------------------------------------------------------------------


def test_finalize_is_one_transaction_and_a_failure_before_it_leaves_written_with_no_version_row(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "finalize-rollback")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            blob = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=10, content_type="application/pdf", quota_bytes=1_000_000
            )
            written = await repo.mark_blob_written(blob.id, actual_bytes=12, sha256="a" * 64)
            assert written.state == "written"

            async def _boom() -> None:
                raise RuntimeError("rename failed")

            with pytest.raises(RuntimeError, match="rename failed"):
                await repo.finalize_file_source(
                    workspace_id,
                    agent_id,
                    blob_id=blob.id,
                    title="Doc",
                    file_name="doc.pdf",
                    mime_type="application/pdf",
                    actor_user_id=user_id,
                    reason=None,
                    request_id="r-finalize-rollback",
                    rename=_boom,
                )

            reread = await repo.get_blob(workspace_id, agent_id, blob.id)
            assert reread is not None
            assert reread.state == "written", "the failed finalize must leave the blob written, not finalized"
            assert reread.source_version_id is None

            summary = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[agent_id])
            assert summary.used_bytes == 10, "used_bytes must be unchanged — the delta adjustment rolled back too"

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            version_count = await conn.fetchval(
                "SELECT COUNT(*) FROM knowledge_source_versions WHERE blob_id = $1", blob.id
            )
            assert version_count == 0, "no version row may exist after a rename failure"
            source_count = await conn.fetchval("SELECT COUNT(*) FROM knowledge_sources WHERE agent_id = $1", agent_id)
            assert source_count == 0, "no source row may exist after a rename failure"
        finally:
            await conn.close()

    asyncio.run(_run())


def test_finalize_refuses_a_blob_that_is_not_written_with_blob_not_available(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "finalize-not-written")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            # Still 'reserved' — mark_blob_written was never called.
            blob = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=10, content_type="application/pdf", quota_bytes=1_000_000
            )

            with pytest.raises(BlobNotAvailableError):
                await repo.finalize_file_source(
                    workspace_id,
                    agent_id,
                    blob_id=blob.id,
                    title="Doc",
                    file_name="doc.pdf",
                    mime_type="application/pdf",
                    actor_user_id=user_id,
                    reason=None,
                    request_id="r-not-written",
                    rename=_noop_rename,
                )

            reread = await repo.get_blob(workspace_id, agent_id, blob.id)
            assert reread is not None
            assert reread.state == "reserved", "a refused finalize must not touch the blob's state"

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            version_count = await conn.fetchval(
                "SELECT COUNT(*) FROM knowledge_source_versions WHERE blob_id = $1", blob.id
            )
            assert version_count == 0
        finally:
            await conn.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# release_blob: the upload_refused audit shape
# ---------------------------------------------------------------------------


def test_release_writes_upload_refused_with_only_reason_kind_byte_size_and_mime_declared(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "release-audit")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            blob = await repo.reserve_blob(
                workspace_id, agent_id, expected_bytes=25_000_000, content_type="application/zip", quota_bytes=1_000_000_000
            )
            await repo.release_blob(
                blob.id,
                reason_kind="upload_too_large",
                byte_size=25_000_000,
                mime_declared="application/zip",
                actor_user_id=user_id,
                request_id="r-release",
            )

            reread = await repo.get_blob(workspace_id, agent_id, blob.id)
            assert reread is not None
            assert reread.state == "deleted"

            summary = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[agent_id])
            assert summary.used_bytes == 0, "the reservation must be released"

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            row = await conn.fetchrow(
                "SELECT reason, before, after FROM audit_events "
                "WHERE action = 'knowledge_source.upload_refused' AND resource_id = $1 "
                "ORDER BY created_at DESC LIMIT 1",
                blob.id,
            )
            assert row is not None
            after = json.loads(row["after"]) if isinstance(row["after"], str) else row["after"]
            assert set(after.keys()) == {"reason_kind", "byte_size", "mime_declared"}, (
                f"upload_refused's after must carry EXACTLY {{reason_kind, byte_size, mime_declared}}, got {after}"
            )
            assert after["reason_kind"] == "upload_too_large"
            assert after["byte_size"] == 25_000_000
            assert after["mime_declared"] == "application/zip"
            # No filename anywhere in the row — reason/before/after.
            serialized = json.dumps(
                {"reason": row["reason"], "before": row["before"], "after": row["after"]}
            )
            assert "filename" not in serialized.lower()
            assert ".zip" not in serialized or "mime_declared" in serialized  # mime carries "zip" legitimately
        finally:
            await conn.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# blob_reconcile: claimable with source_id NULL, only from its own queue,
# at most one open row
# ---------------------------------------------------------------------------


def test_a_blob_reconcile_row_is_claimable_with_null_source_id_only_from_its_own_queue_and_at_most_one_is_open(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        reconcile_queue = f"reconcile-{uuid.uuid4().hex[:10]}"
        default_queue = f"default-{uuid.uuid4().hex[:10]}"

        # `blob_reconcile` rows carry source_id NULL, so they are NOT
        # cascade-deleted by infra_workspace's own teardown (that cascade
        # runs off knowledge_sources -> ingestion_jobs via source_id) —
        # the at-most-one-open-row partial index is GLOBAL, not scoped to
        # this test's workspace, so this test must clean up its own row
        # or it starves every other blob_reconcile test that runs after
        # it in the same database.
        job_ids: list[uuid.UUID] = []
        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            async with infra_repository(infra_settings) as repo:
                job_id = await repo.enqueue_blob_reconcile(
                    requested_by=user_id, queue=reconcile_queue, max_attempts=3, workspace_id=None
                )
                assert job_id is not None
                job_ids.append(job_id)

                # A second enqueue while one is open is a no-op.
                second = await repo.enqueue_blob_reconcile(
                    requested_by=user_id, queue=reconcile_queue, max_attempts=3, workspace_id=None
                )
                assert second is None

                # The default-named per-test queue never sees it.
                claimed_wrong_queue = await repo.claim_next_job(
                    lease_owner="worker-default", lease_seconds=60, queue=default_queue
                )
                assert claimed_wrong_queue is None

                # Its own queue claims it, with workspace_id/agent_id None
                # (the LEFT JOIN finds no knowledge_sources row for
                # source_id NULL).
                claimed = await repo.claim_next_job(
                    lease_owner="worker-reconcile", lease_seconds=60, queue=reconcile_queue
                )
                assert claimed is not None
                assert claimed.job.id == job_id
                assert claimed.job.kind == "blob_reconcile"
                assert claimed.job.source_id is None
                assert claimed.workspace_id is None
                assert claimed.agent_id is None
        finally:
            if job_ids:
                await conn.execute("DELETE FROM ingestion_jobs WHERE id = ANY($1::uuid[])", job_ids)
            await conn.close()

    asyncio.run(_run())


def test_two_open_reconcile_rows_on_different_queues_coexist_but_not_on_the_same_queue(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Contracts §12.1's dated revision (2026-08-29): the partial unique
    index guarding "at most one open `blob_reconcile` row" must be scoped
    PER QUEUE (`ON ingestion_jobs (kind, queue) WHERE ...`), not kind-alone
    (`ON ingestion_jobs ((kind)) WHERE ...`). A per-test queue (§11.1) must
    own its own partition so it can never collide with the live deployed
    scheduler's row on the production queue (EXP-0012). Proves BOTH halves:
    two different queues each get an open row; a second enqueue on the SAME
    queue is still refused (a no-op, not an error — `enqueue_blob_reconcile`
    returns `None`)."""
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue_a = f"reconcile-a-{uuid.uuid4().hex[:10]}"
        queue_b = f"reconcile-b-{uuid.uuid4().hex[:10]}"

        job_ids: list[uuid.UUID] = []
        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            async with infra_repository(infra_settings) as repo:
                job_a = await repo.enqueue_blob_reconcile(
                    requested_by=user_id, queue=queue_a, max_attempts=3, workspace_id=None
                )
                assert job_a is not None
                job_ids.append(job_a)

                # A DIFFERENT queue's open row coexists with queue_a's —
                # this is the behaviour the kind-only index refused.
                job_b = await repo.enqueue_blob_reconcile(
                    requested_by=user_id, queue=queue_b, max_attempts=3, workspace_id=None
                )
                assert job_b is not None
                job_ids.append(job_b)
                assert job_b != job_a

                # A second row on queue_a while its own row is still open
                # is refused (unchanged behaviour, now scoped by queue).
                repeat_a = await repo.enqueue_blob_reconcile(
                    requested_by=user_id, queue=queue_a, max_attempts=3, workspace_id=None
                )
                assert repeat_a is None

                repeat_b = await repo.enqueue_blob_reconcile(
                    requested_by=user_id, queue=queue_b, max_attempts=3, workspace_id=None
                )
                assert repeat_b is None
        finally:
            if job_ids:
                await conn.execute("DELETE FROM ingestion_jobs WHERE id = ANY($1::uuid[])", job_ids)
            await conn.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# storage summaries: finalized bytes only, scoped by workspace/agent
# ---------------------------------------------------------------------------


def test_storage_summaries_count_finalized_bytes_only_and_scope_by_workspace_and_agent(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_a = await _insert_agent(setup, workspace_id, "storage-agent-a")
            agent_b = await _insert_agent(setup, workspace_id, "storage-agent-b")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            # Agent A: a fully finalized 100-byte file.
            blob_a = await repo.reserve_blob(
                workspace_id, agent_a, expected_bytes=100, content_type="text/plain", quota_bytes=1_000_000
            )
            await repo.mark_blob_written(blob_a.id, actual_bytes=100, sha256="a" * 64)
            await repo.finalize_file_source(
                workspace_id,
                agent_a,
                blob_id=blob_a.id,
                title="Finalized Doc",
                file_name="doc.txt",
                mime_type="text/plain",
                actor_user_id=user_id,
                reason=None,
                request_id="r-storage-a",
                rename=_noop_rename,
            )

            # Agent B: a live reservation, never finalized — must NOT
            # count as "stored files" (finalized_bytes).
            await repo.reserve_blob(
                workspace_id, agent_b, expected_bytes=50, content_type="text/plain", quota_bytes=1_000_000
            )

            agent_a_summary = await repo.agent_storage_summary(workspace_id, agent_a)
            assert agent_a_summary.finalized_bytes == 100
            assert agent_a_summary.version_count == 1

            agent_b_summary = await repo.agent_storage_summary(workspace_id, agent_b)
            assert agent_b_summary.finalized_bytes == 0
            assert agent_b_summary.version_count == 0

            workspace_summary = await repo.workspace_storage_summary(
                workspace_id, readable_agent_ids=[agent_a, agent_b]
            )
            assert workspace_summary.finalized_bytes == 100, "only agent A's finalized bytes count"
            assert workspace_summary.used_bytes == 150, "used_bytes includes agent B's live reservation too"
            by_agent_a = next((e for e in workspace_summary.by_agent if e.agent_id == agent_a), None)
            assert by_agent_a is not None
            assert by_agent_a.finalized_bytes == 100
            assert by_agent_a.version_count == 1
            # Agent B has no finalized rows, so it is absent from
            # by_agent (a GROUP BY over finalized rows produces no row
            # for it) rather than present with a zero.
            assert all(e.agent_id != agent_b for e in workspace_summary.by_agent)

            # readable_agent_ids restricts by_agent — agent B excluded
            # from the caller's visibility entirely, agent A still shows.
            restricted = await repo.workspace_storage_summary(workspace_id, readable_agent_ids=[agent_a])
            assert {e.agent_id for e in restricted.by_agent} == {agent_a}
            # The workspace totals (used_bytes/finalized_bytes) are NOT
            # restricted by readable_agent_ids — only by_agent is.
            assert restricted.finalized_bytes == 100
            assert restricted.used_bytes == 150

    asyncio.run(_run())
