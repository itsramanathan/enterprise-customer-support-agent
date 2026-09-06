"""Live-Postgres proofs of TASK-0010's durable job execution (`docs/specs/
phase2-contracts.md` §11.2/§11.4, ADR 0038) — claims a fake repository
cannot demonstrate: real `FOR UPDATE SKIP LOCKED` claiming, real
concurrent claimants, real lease expiry/recovery, and the actual
postconditions supersession/idempotent-staging/guarded-activation leave
on disk. Same conventions as `test_ingestion_activation.py`:
`@pytest.mark.infra`, plain `def test_...(): asyncio.run(...)`,
`infra_workspace` for readiness + throwaway rows, a test-local
`_insert_agent` helper, fresh UUID rows per test (never seeded rows).
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge.errors import USER_MESSAGES, IngestionFailureKind
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import (
    AsyncpgWorkspaceAgentRepository,
    IngestionJobConflictError,
)
from enterprise_support_agent.api.seed import SYSTEM_USER_ID

from .conftest import infra_repository

pytestmark = pytest.mark.infra


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


async def _create_source(
    repo: AsyncpgWorkspaceAgentRepository,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    user_id: uuid.UUID,
    title: str,
    request_id: str,
) -> uuid.UUID:
    source = await repo.create_source(
        workspace_id,
        agent_id,
        source_type="text",
        title=title,
        content=f"content for {title}",
        qa=None,
        actor_user_id=user_id,
        reason=None,
        request_id=request_id,
    )
    return source.id


# ---------------------------------------------------------------------------
# claim_next_job: basic claim, concurrent claimants, expired-lease recovery
# ---------------------------------------------------------------------------


def test_claim_next_job_claims_the_oldest_queued_job_and_sets_lease_fields(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "claim-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Doc", request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source_id, request_id="r-job", actor_user_id=user_id, max_attempts=3, queue=queue
            )
            assert job.attempt == 1

            claimed = await repo.claim_next_job(lease_owner="worker-1", lease_seconds=60, queue=queue)
            assert claimed is not None
            assert claimed.job.id == job.id
            assert claimed.job.status == "running"
            assert claimed.job.lease_owner == "worker-1"
            assert claimed.job.lease_expires_at is not None
            assert claimed.job.heartbeat_at is not None
            assert claimed.job.started_at is not None
            assert claimed.job.attempt == 1, "a freshly-claimed queued row's attempt is unchanged"
            assert claimed.workspace_id == workspace_id
            assert claimed.agent_id == agent_id

            # A second claim while the first lease is live returns None —
            # nothing else claimable exists.
            second = await repo.claim_next_job(lease_owner="worker-2", lease_seconds=60, queue=queue)
            assert second is None

    asyncio.run(_run())


def test_claim_next_job_concurrent_claimants_each_claim_exactly_one_job(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Two queued jobs, two claimants racing via `asyncio.gather` on two
    separate repository instances/connections — `FOR UPDATE SKIP LOCKED`
    guarantees each job is claimed exactly once, never by both."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "claim-race-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as shared:
            source_a = await _create_source(
                shared, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Doc A", request_id="r-a",
            )
            source_b = await _create_source(
                shared, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Doc B", request_id="r-b",
            )
            job_a = await shared.create_ingestion_job(
                workspace_id, agent_id, source_a, request_id="r-job-a", actor_user_id=user_id, max_attempts=3, queue=queue
            )
            job_b = await shared.create_ingestion_job(
                workspace_id, agent_id, source_b, request_id="r-job-b", actor_user_id=user_id, max_attempts=3, queue=queue
            )

        async with infra_repository(infra_settings) as repo_x, infra_repository(infra_settings) as repo_y:
            results = await asyncio.gather(
                repo_x.claim_next_job(lease_owner="worker-x", lease_seconds=60, queue=queue),
                repo_y.claim_next_job(lease_owner="worker-y", lease_seconds=60, queue=queue),
            )
            claimed_ids = {r.job.id for r in results if r is not None}
            assert None not in results, "SKIP LOCKED must give each claimant a distinct row, never None for both"
            assert claimed_ids == {job_a.id, job_b.id}, "each job must be claimed exactly once, by exactly one caller"

    asyncio.run(_run())


def test_claim_next_job_recovers_an_expired_lease_with_a_new_owner_and_incremented_attempt(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "lease-expiry-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Doc", request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source_id, request_id="r-job", actor_user_id=user_id, max_attempts=3, queue=queue
            )

            first = await repo.claim_next_job(lease_owner="worker-1", lease_seconds=1, queue=queue)
            assert first is not None
            assert first.job.attempt == 1

            await asyncio.sleep(1.2)

            second = await repo.claim_next_job(lease_owner="worker-2", lease_seconds=60, queue=queue)
            assert second is not None
            assert second.job.id == job.id
            assert second.job.lease_owner == "worker-2"
            assert second.job.attempt == 2, "re-claiming a running row increments attempt"

    asyncio.run(_run())


def test_heartbeat_keeps_a_lease_alive_and_a_recovering_claimant_gets_none(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Owner A heartbeats within the lease -> a recovering claimant B's
    claim returns None. After A stops heartbeating and the lease expires,
    B claims it; A's subsequent `heartbeat_job` returns False and A's
    `mark_job_failed` writes nothing (lease already lost)."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "heartbeat-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Doc", request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source_id, request_id="r-job", actor_user_id=user_id, max_attempts=3, queue=queue
            )
            claimed = await repo.claim_next_job(lease_owner="worker-a", lease_seconds=1, queue=queue)
            assert claimed is not None

            renewed = await repo.heartbeat_job(job.id, lease_owner="worker-a", lease_seconds=1)
            assert renewed is True

            # The lease is fresh again (renewed just now) — a recovering
            # claimant sees nothing claimable.
            no_claim = await repo.claim_next_job(lease_owner="worker-b", lease_seconds=60, queue=queue)
            assert no_claim is None

            await asyncio.sleep(1.2)

            recovered = await repo.claim_next_job(lease_owner="worker-b", lease_seconds=60, queue=queue)
            assert recovered is not None
            assert recovered.job.id == job.id
            assert recovered.job.lease_owner == "worker-b"

            # A's lease is gone — its heartbeat and failure write are both no-ops.
            stale_heartbeat = await repo.heartbeat_job(job.id, lease_owner="worker-a", lease_seconds=60)
            assert stale_heartbeat is False

            wrote = await repo.mark_job_failed(
                job.id,
                error="should never be written",
                failure_kind=IngestionFailureKind.INTERNAL,
                actor_user_id=user_id,
                request_id="r-stale",
                lease_owner="worker-a",
            )
            assert wrote is False

            after = await repo.get_job(workspace_id, agent_id, job.id)
            assert after is not None
            assert after.status == "running", "A's stale write must not have touched the job B now owns"
            assert after.lease_owner == "worker-b"

    asyncio.run(_run())


def test_attempts_exhausted_job_is_failed_with_lease_expired_and_claim_returns_none(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "exhausted-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Doc", request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source_id, request_id="r-job-exhausted",
                actor_user_id=user_id, max_attempts=1, queue=queue
            )
            first = await repo.claim_next_job(lease_owner="worker-1", lease_seconds=1, queue=queue)
            assert first is not None
            assert first.job.attempt == 1

            await asyncio.sleep(1.2)

            # Re-claiming increments attempt to 2, which exceeds
            # max_attempts=1 — nothing else is queued, so this must
            # return None (not a claimed row) with the job marked failed.
            result = await repo.claim_next_job(lease_owner="worker-2", lease_seconds=60, queue=queue)
            assert result is None

            after = await repo.get_job(workspace_id, agent_id, job.id)
            assert after is not None
            assert after.status == "failed"
            assert after.failure_kind == "lease_expired"
            assert after.lease_owner is None
            expected_error = f"{USER_MESSAGES[IngestionFailureKind.LEASE_EXPIRED]} Support code: r-job-exhausted"
            assert after.error == expected_error

    asyncio.run(_run())


def test_claim_next_job_never_claims_a_job_from_another_queue(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """TASK-0010 group (b3) risk claim: "worker: claims only from its
    configured KNOWLEDGE_JOB_QUEUE — a queued job in another queue is
    never claimed by a worker on a different queue, and the
    one-open-job-per-source index still holds across queues." The index
    half is already covered by
    `test_knowledge_migration_infra.py::test_ingestion_jobs_one_open_per_source_index_is_queue_agnostic`
    — this proves the claim-path half: `claim_next_job` and `claim_job`
    both never cross a queue boundary."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue_a = f"test-A-{uuid.uuid4().hex[:10]}"
        queue_b = f"test-B-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "queue-isolation-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source_a = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Queue A Doc", request_id="r-queue-a",
            )
            source_b = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Queue B Doc", request_id="r-queue-b",
            )
            job_a = await repo.create_ingestion_job(
                workspace_id, agent_id, source_a, request_id="r-job-a",
                actor_user_id=user_id, max_attempts=3, queue=queue_a,
            )
            job_b = await repo.create_ingestion_job(
                workspace_id, agent_id, source_b, request_id="r-job-b",
                actor_user_id=user_id, max_attempts=3, queue=queue_b,
            )

            # claim_next_job(queue=A) claims A's job, never B's.
            claimed_a = await repo.claim_next_job(lease_owner="worker-a", lease_seconds=60, queue=queue_a)
            assert claimed_a is not None
            assert claimed_a.job.id == job_a.id

            # A second claim on queue A returns None — B's row, though
            # queued, is invisible to a worker on a different queue.
            second_a = await repo.claim_next_job(lease_owner="worker-a2", lease_seconds=60, queue=queue_a)
            assert second_a is None

            b_after = await repo.get_job(workspace_id, agent_id, job_b.id)
            assert b_after is not None
            assert b_after.status == "queued", "B's row must be untouched by any queue-A claim attempt"

            # claim_job(id_B, queue=A) — targeted claim by id must also
            # respect the queue boundary and return None without touching B.
            targeted_wrong_queue = await repo.claim_job(job_b.id, lease_owner="worker-a3", lease_seconds=60, queue=queue_a)
            assert targeted_wrong_queue is None

            b_still = await repo.get_job(workspace_id, agent_id, job_b.id)
            assert b_still is not None
            assert b_still.status == "queued", "a claim_job call scoped to the wrong queue must not claim B"

            # Finally, claim_next_job(queue=B) claims B's job.
            claimed_b = await repo.claim_next_job(lease_owner="worker-b", lease_seconds=60, queue=queue_b)
            assert claimed_b is not None
            assert claimed_b.job.id == job_b.id

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# create_ingestion_job: supersession
# ---------------------------------------------------------------------------


def test_create_ingestion_job_supersedes_a_queued_job_and_conflicts_on_running(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "supersede-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Doc", request_id="r-create",
            )
            first = await repo.create_ingestion_job(
                workspace_id, agent_id, source_id, request_id="r-first", actor_user_id=user_id, max_attempts=3, queue=queue
            )
            assert first.status == "queued"

            second = await repo.create_ingestion_job(
                workspace_id, agent_id, source_id, request_id="r-second", actor_user_id=user_id, max_attempts=3, queue=queue
            )
            assert second.status == "queued"

            superseded_first = await repo.get_job(workspace_id, agent_id, first.id)
            assert superseded_first is not None
            assert superseded_first.status == "superseded"
            assert superseded_first.superseded_by == second.id
            assert superseded_first.finished_at is not None

            claimed = await repo.claim_next_job(lease_owner="worker-1", lease_seconds=60, queue=queue)
            assert claimed is not None
            assert claimed.job.id == second.id, "the superseded row must never be claimable"

            with pytest.raises(IngestionJobConflictError):
                await repo.create_ingestion_job(
                    workspace_id, agent_id, source_id, request_id="r-third", actor_user_id=user_id, max_attempts=3, queue=queue
                )

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# enqueue_due_source_syncs
# ---------------------------------------------------------------------------


def test_enqueue_due_source_syncs_selects_exactly_the_due_set(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "sync-due-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            now = datetime.now(timezone.utc)

            due_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Due", request_id="r-due",
            )
            due_open_job_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Due but open job", request_id="r-due-open",
            )
            not_due_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Not due", request_id="r-not-due",
            )
            disabled_schedule_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Schedule disabled", request_id="r-schedule-off",
            )
            disabled_source_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Disabled source", request_id="r-disabled",
            )

            conn = await asyncpg.connect(infra_settings.database_url)
            try:
                await conn.execute(
                    "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                    now - timedelta(hours=1),
                    due_id,
                )
                await conn.execute(
                    "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                    now - timedelta(hours=1),
                    due_open_job_id,
                )
                await conn.execute(
                    "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                    now + timedelta(hours=1),
                    not_due_id,
                )
                await conn.execute(
                    "UPDATE knowledge_sources SET schedule_enabled = false, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                    now - timedelta(hours=1),
                    disabled_schedule_id,
                )
                await conn.execute(
                    "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1, disabled_at = now() "
                    "WHERE id = $2",
                    now - timedelta(hours=1),
                    disabled_source_id,
                )
            finally:
                await conn.close()

            await repo.create_ingestion_job(
                workspace_id, agent_id, due_open_job_id, request_id="r-open-job",
                actor_user_id=user_id, max_attempts=3, queue=queue
            )
            # Claim it so it is 'running' (still "open") rather than
            # 'queued' — the ON CONFLICT predicate covers both.
            await repo.claim_next_job(lease_owner="worker-preexisting", lease_seconds=60, queue=queue)

            inserted = await repo.enqueue_due_source_syncs(now=now, max_attempts=3, queue=queue, requested_by=SYSTEM_USER_ID)
            assert inserted == 1

            due_job = await asyncpg.connect(infra_settings.database_url)
            try:
                rows = await due_job.fetch(
                    "SELECT source_id, kind, status, source_version_id FROM ingestion_jobs "
                    "WHERE source_id = $1 AND kind = 'source_sync'",
                    due_id,
                )
            finally:
                await due_job.close()
            assert len(rows) == 1
            assert rows[0]["status"] == "queued"
            assert rows[0]["source_version_id"] is None

            # Re-run: nothing new is due (the one due source already has
            # an open job now).
            again = await repo.enqueue_due_source_syncs(now=now, max_attempts=3, queue=queue, requested_by=SYSTEM_USER_ID)
            assert again == 0

            # Concurrent double-run inserts exactly one row total for a
            # freshly-due source, never two.
            fresh_due_id = await _create_source(
                repo, workspace_id=workspace_id, agent_id=agent_id, user_id=user_id,
                title="Fresh due", request_id="r-fresh-due",
            )
            conn2 = await asyncpg.connect(infra_settings.database_url)
            try:
                await conn2.execute(
                    "UPDATE knowledge_sources SET schedule_enabled = true, source_type = 'url', crawl_config = jsonb_build_object('seed_urls', jsonb_build_array('https://example.invalid/')), next_sync_at = $1 WHERE id = $2",
                    now - timedelta(hours=1),
                    fresh_due_id,
                )
            finally:
                await conn2.close()

            async with infra_repository(infra_settings) as repo_a, infra_repository(infra_settings) as repo_b:
                results = await asyncio.gather(
                    repo_a.enqueue_due_source_syncs(now=now, max_attempts=3, queue=queue, requested_by=SYSTEM_USER_ID),
                    repo_b.enqueue_due_source_syncs(now=now, max_attempts=3, queue=queue, requested_by=SYSTEM_USER_ID),
                )
            assert sum(results) == 1, "a concurrent double-run must insert exactly one row, never two"

            chunk_count = await asyncpg.connect(infra_settings.database_url)
            try:
                count = await chunk_count.fetchval(
                    "SELECT count(*) FROM knowledge_chunks WHERE source_id IN ($1, $2)", due_id, fresh_due_id
                )
            finally:
                await chunk_count.close()
            assert count == 0, "enqueue_due_source_syncs must never execute anything"

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# idempotent staging
# ---------------------------------------------------------------------------


def test_stage_chunks_and_copy_chunks_are_idempotent(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "idempotent-stage-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="five chunks worth of content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            version_id = source.latest_version.id  # type: ignore[union-attr]

            all_five = [(i, f"chunk-{i}", [0.1 * i] * 64) for i in range(5)]

            # stage_chunks twice with the same rows -> one set.
            await repo.stage_chunks(
                version_id, all_five, workspace_id=workspace_id, agent_id=agent_id, source_id=source.id
            )
            await repo.stage_chunks(
                version_id, all_five, workspace_id=workspace_id, agent_id=agent_id, source_id=source.id
            )
            conn = await asyncpg.connect(infra_settings.database_url)
            try:
                count = await conn.fetchval(
                    "SELECT count(*) FROM knowledge_chunks WHERE source_version_id = $1", version_id
                )
            finally:
                await conn.close()
            assert count == 5

            # copy_chunks twice -> one set on the destination version.
            other_version_id = uuid.uuid4()
            insert_conn = await asyncpg.connect(infra_settings.database_url)
            try:
                await insert_conn.execute(
                    "INSERT INTO knowledge_source_versions "
                    "(id, source_id, version, content_sha256, content, status, created_by) "
                    "VALUES ($1, $2, 2, $3, $4, 'staged', $5)",
                    other_version_id,
                    source.id,
                    "0" * 64,
                    "same content",
                    user_id,
                )
            finally:
                await insert_conn.close()

            await repo.copy_chunks(
                workspace_id, agent_id, source.id, from_version_id=version_id, to_version_id=other_version_id
            )
            await repo.copy_chunks(
                workspace_id, agent_id, source.id, from_version_id=version_id, to_version_id=other_version_id
            )
            conn2 = await asyncpg.connect(infra_settings.database_url)
            try:
                copy_count = await conn2.fetchval(
                    "SELECT count(*) FROM knowledge_chunks WHERE source_version_id = $1", other_version_id
                )
            finally:
                await conn2.close()
            assert copy_count == 5

            # A partial stage (first 2 of 5 ordinals) then a full stage ->
            # exactly 5, identical to a clean run.
            partial_version_id = uuid.uuid4()
            insert_conn2 = await asyncpg.connect(infra_settings.database_url)
            try:
                await insert_conn2.execute(
                    "INSERT INTO knowledge_source_versions "
                    "(id, source_id, version, content_sha256, content, status, created_by) "
                    "VALUES ($1, $2, 3, $3, $4, 'staged', $5)",
                    partial_version_id,
                    source.id,
                    "1" * 64,
                    "partial content",
                    user_id,
                )
            finally:
                await insert_conn2.close()

            await repo.stage_chunks(
                partial_version_id, all_five[:2], workspace_id=workspace_id, agent_id=agent_id, source_id=source.id
            )
            await repo.stage_chunks(
                partial_version_id, all_five, workspace_id=workspace_id, agent_id=agent_id, source_id=source.id
            )
            conn3 = await asyncpg.connect(infra_settings.database_url)
            try:
                partial_count = await conn3.fetchval(
                    "SELECT count(*) FROM knowledge_chunks WHERE source_version_id = $1", partial_version_id
                )
            finally:
                await conn3.close()
            assert partial_count == 5

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# guarded activation
# ---------------------------------------------------------------------------


def test_activate_version_with_wrong_lease_owner_leaves_state_untouched(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "guarded-activation-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc", content="v1", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            version_id = source.latest_version.id  # type: ignore[union-attr]

            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job", actor_user_id=user_id, max_attempts=3, queue=queue
            )
            claimed = await repo.claim_next_job(lease_owner="worker-real", lease_seconds=60, queue=queue)
            assert claimed is not None

            activated = await repo.activate_version(
                workspace_id,
                source.id,
                version_id,
                expected_previous=None,
                actor_user_id=user_id,
                request_id="r-wrong-lease",
                job_id=job.id,
                lease_owner="worker-imposter",
            )
            assert activated is False

            after_source = await repo.get_source(workspace_id, agent_id, source.id)
            assert after_source is not None
            assert after_source.active_version_id is None, "the CAS pointer must be untouched"

            versions = await repo.list_source_versions(workspace_id, agent_id, source.id)
            [only_version] = versions
            assert only_version.status == "staged", "version status must be untouched"

            after_job = await repo.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "running", "the job row must be untouched"
            assert after_job.lease_owner == "worker-real"

            # The real owner can still activate afterward — nothing was
            # left in a half-applied state by the failed attempt.
            activated_for_real = await repo.activate_version(
                workspace_id,
                source.id,
                version_id,
                expected_previous=None,
                actor_user_id=user_id,
                request_id="r-real-lease",
                job_id=job.id,
                lease_owner="worker-real",
            )
            assert activated_for_real is True

    asyncio.run(_run())
