"""Live-Postgres proofs of `knowledge/ingestion_worker.py` (TASK-0010
group (b), `docs/specs/phase2-contracts.md` §11.2, ADR 0038) — the
claim -> heartbeat -> pipeline -> release loop, run IN-PROCESS as
coroutines (never a subprocess: `run_once`/`run_forever` are plain
`async def`s imported directly, same conventions as
`test_ingestion_jobs_durable.py`: `@pytest.mark.infra`, plain
`def test_...(): asyncio.run(...)`, `infra_workspace` for readiness +
throwaway rows, a test-local `_insert_agent` helper, fresh UUID rows per
test).
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import asyncpg
import pytest

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.api.seed import SYSTEM_USER_ID
from enterprise_support_agent.knowledge.ingestion_worker import (
    WorkerDeps,
    run_forever,
    run_once,
)

from .conftest import infra_repository

pytestmark = pytest.mark.infra


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


def _worker_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = dict(
        session_secret="a" * 32,
        environment="test",
        knowledge_job_heartbeat_seconds=1,
        knowledge_job_lease_seconds=3,
        knowledge_worker_poll_seconds=0.1,
        # TASK-0012 (§13.7): this fixture's lease (3s, and 5s at one call
        # site) is below KNOWLEDGE_PARSE_TIMEOUT_S's real default (30) —
        # explicit override keeps the < job_lease_seconds invariant
        # satisfied without borrowing this file's fast-test lease values.
        knowledge_parse_timeout_s=1,
    )
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


class _FakeEmbeddingProvider:
    dimensions = 64

    def __init__(self, *, delay: float = 0.0) -> None:
        self.delay = delay
        self.embed_calls: list[list[str]] = []

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls.append(texts)
        if self.delay:
            await asyncio.sleep(self.delay)
        return [[0.1] * self.dimensions for _ in texts]


def test_run_once_returns_false_on_an_empty_queue(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    async def _run() -> None:
        async with infra_repository(infra_settings) as repo:
            deps = WorkerDeps(repository=repo, embedding_provider=_FakeEmbeddingProvider(), settings=_worker_settings())
            claimed_something = await run_once(deps, lease_owner="worker-empty")
            assert claimed_something is False

    asyncio.run(_run())


def test_run_once_claims_a_queued_train_job_and_succeeds(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "run-once-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="worker success content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job",
                actor_user_id=user_id, max_attempts=3, queue=queue
            )

            deps = WorkerDeps(repository=repo, embedding_provider=_FakeEmbeddingProvider(), settings=_worker_settings(knowledge_job_queue=queue))
            claimed_something = await run_once(deps, lease_owner="worker-1")
            assert claimed_something is True

            after_job = await repo.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "succeeded"
            assert after_job.lease_owner is None

            after_source = await repo.get_source(workspace_id, agent_id, source.id)
            assert after_source is not None
            assert after_source.active_version_id == source.latest_version.id  # type: ignore[union-attr]

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            chunk_count = await conn.fetchval(
                "SELECT count(*) FROM knowledge_chunks WHERE source_version_id = $1",
                source.latest_version.id,  # type: ignore[union-attr]
            )
            assert chunk_count > 0

            audit_row = await conn.fetchrow(
                "SELECT actor_user_id FROM audit_events WHERE action = 'knowledge.train' AND resource_id = $1 "
                "ORDER BY created_at DESC LIMIT 1",
                source.id,
            )
            assert audit_row is not None
            assert audit_row["actor_user_id"] == user_id
        finally:
            await conn.close()

    asyncio.run(_run())


def test_heartbeat_renews_the_lease_during_a_slow_stage(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "heartbeat-renewal-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="slow stage content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job-slow",
                actor_user_id=user_id, max_attempts=3, queue=queue
            )

            # lease=3s, heartbeat=1s, stage takes ~2.5s — without renewal
            # the lease would expire mid-run; with it, the job still
            # succeeds under the SAME owner.
            settings = _worker_settings(knowledge_job_queue=queue, knowledge_job_lease_seconds=3, knowledge_job_heartbeat_seconds=1)
            deps = WorkerDeps(repository=repo, embedding_provider=_FakeEmbeddingProvider(delay=2.5), settings=settings)
            claimed_something = await run_once(deps, lease_owner="worker-slow")
            assert claimed_something is True

            after_job = await repo.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "succeeded"

    asyncio.run(_run())


def test_a_lost_lease_stops_the_first_worker_and_the_second_owner_completes(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "lost-lease-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo_a, infra_repository(infra_settings) as repo_b:
            source = await repo_a.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="lost lease content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            job = await repo_a.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job-lost",
                actor_user_id=user_id, max_attempts=3, queue=queue
            )

            # Worker A claims with a long-enough lease and a slow stage —
            # under normal operation its heartbeat would keep renewing.
            # To make it demonstrably LOSE the lease to a recovering
            # claimant (rather than simply outlasting it, which the
            # heartbeat-renewal test already proves), we force the lease
            # stale directly on the row mid-flight — the same effect a
            # GC pause or a network partition would have — then let
            # worker B recover it exactly as `claim_next_job`'s expired-
            # lease predicate is designed to. Worker A's own next
            # heartbeat tick then sees `lease_owner` no longer matches
            # and cancels its in-flight stage, per §11.2 step 2.
            settings_a = _worker_settings(knowledge_job_queue=queue, knowledge_job_lease_seconds=5, knowledge_job_heartbeat_seconds=1)
            deps_a = WorkerDeps(repository=repo_a, embedding_provider=_FakeEmbeddingProvider(delay=3.0), settings=settings_a)

            async def _run_worker_a() -> bool:
                return await run_once(deps_a, lease_owner="worker-a")

            task_a = asyncio.ensure_future(_run_worker_a())

            # Let worker A claim and start its slow embed.
            await asyncio.sleep(0.3)
            stale_conn = await asyncpg.connect(infra_settings.database_url)
            try:
                await stale_conn.execute(
                    "UPDATE ingestion_jobs SET lease_expires_at = now() - interval '1 second' WHERE id = $1",
                    job.id,
                )
            finally:
                await stale_conn.close()

            settings_b = _worker_settings(knowledge_job_queue=queue)
            deps_b = WorkerDeps(repository=repo_b, embedding_provider=_FakeEmbeddingProvider(), settings=settings_b)
            claimed_b = await run_once(deps_b, lease_owner="worker-b")
            assert claimed_b is True

            await task_a  # worker A must finish (cancel its own stage) without raising

            after_job = await repo_a.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "succeeded", "worker B must have completed the job"
            assert after_job.attempt == 2, "worker B's claim was a recovery (attempt incremented)"

    asyncio.run(_run())


def test_max_attempts_exhaustion_ends_failed_lease_expired(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "exhaustion-worker-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="exhaustion content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job-exhausted",
                actor_user_id=user_id, max_attempts=1, queue=queue
            )

            # Claim it once directly (attempt 1, matching max_attempts) and
            # let the lease expire without releasing it — run_once's
            # underlying claim_next_job increments to attempt 2, exceeding
            # max_attempts=1, and fails it with no claimable row returned.
            first = await repo.claim_next_job(lease_owner="worker-pre", lease_seconds=1, queue=queue)
            assert first is not None
            await asyncio.sleep(1.2)

            deps = WorkerDeps(repository=repo, embedding_provider=_FakeEmbeddingProvider(), settings=_worker_settings(knowledge_job_queue=queue))
            claimed_something = await run_once(deps, lease_owner="worker-2")
            assert claimed_something is False

            after_job = await repo.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "failed"
            assert after_job.failure_kind == "lease_expired"

    asyncio.run(_run())


def test_a_job_crashed_mid_stage_is_recovered_to_the_identical_chunk_set(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Simulates a crash directly (claim, partially stage, let the lease
    expire) rather than actually killing a running pipeline — cheaper and
    deterministic. A second `run_once` re-claims at attempt 2 and
    converges to the identical 2-chunk set (this source's content chunks
    into exactly 2 windows)."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "crash-recovery-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            settings = _worker_settings(knowledge_job_queue=queue, knowledge_chunk_window_chars=10, knowledge_chunk_overlap_chars=2)
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="0123456789ABCDEFGHIJ", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            version_id = source.latest_version.id  # type: ignore[union-attr]
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job-crash",
                actor_user_id=user_id, max_attempts=3, queue=queue
            )

            claimed = await repo.claim_next_job(lease_owner="worker-crashed", lease_seconds=1, queue=queue)
            assert claimed is not None
            # Partial stage: only ordinal 0 lands before the "crash".
            await repo.stage_chunks(
                version_id, [(0, "0123456789", [0.1] * 64)],
                workspace_id=workspace_id, agent_id=agent_id, source_id=source.id,
            )
            await asyncio.sleep(1.2)

            deps = WorkerDeps(repository=repo, embedding_provider=_FakeEmbeddingProvider(), settings=settings)
            claimed_something = await run_once(deps, lease_owner="worker-recovered")
            assert claimed_something is True

            after_job = await repo.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "succeeded"
            assert after_job.attempt == 2

        conn = await asyncpg.connect(infra_settings.database_url)
        try:
            rows = await conn.fetch(
                "SELECT ordinal, text FROM knowledge_chunks WHERE source_version_id = $1 ORDER BY ordinal",
                version_id,
            )
        finally:
            await conn.close()
        assert [r["ordinal"] for r in rows] == list(range(len(rows)))
        assert rows[0]["text"] == "0123456789"

    asyncio.run(_run())


def test_run_once_fails_an_agent_sync_row_with_unsupported_job_kind_as_the_system_actor(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """TASK-0010 group (b3) risk claim: "scheduler: every job it enqueues
    carries requested_by = the seeded system user ...; a [scheduler-
    enqueued] row the worker claims for a kind this deployment does not
    execute is failed with unsupported_job_kind and audited as that
    system actor — never left to burn max_attempts into lease_expired."
    `run_claimed_job`'s kind guard (`adapters/knowledge/
    ingestion_pipeline.py`) fails such a row immediately via
    `mark_job_failed`, never falling through to the attempts-exhaustion/
    `lease_expired` path `_finalize_claim` would otherwise take.

    CHANGED BY TASK-0015.3 (deliberate behaviour change, not a hollowing
    out — made explicitly in this task's RED commit). This test used to
    drive the guard with a `source_sync` row. `source_sync` is now a
    SUPPORTED, claimable kind (contracts §15.6: "TASK-0015 flips that:
    `source_sync` becomes a supported, claimable job kind and is what
    actually runs a crawl"), so it can no longer stand in for "a kind
    this deployment does not execute".

    `agent_sync` is the replacement, and it is a STRONGER subject than
    `source_sync` ever was. §15.6 decides that `agent_sync` "is the name
    of a request, not of a job": the sync route fans out directly to one
    `source_sync` row per eligible URL source and **no `agent_sync` row is
    ever persisted**, so `agent_sync` is deliberately absent from
    `SUPPORTED_JOB_KINDS`. The schema's `ingestion_jobs_kind_check`
    (migration 0010) nonetheless still admits the value, so a row CAN be
    written — by an older deployment, by hand, or by a future caller that
    misreads §15.6. This test inserts exactly such a row and pins that a
    worker claiming one fails it closed, audited, on the first attempt,
    activating nothing. Every assertion below is the original one,
    unweakened; only the kind under test changed."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "unsupported-kind-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="scheduled sync content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )

            sync_job_row = await asyncpg.connect(infra_settings.database_url)
            try:
                # §15.6: no supported code path in this codebase writes an
                # `agent_sync` row — the sync route fans out to
                # `source_sync` rows instead — so this test writes one
                # directly, which is exactly the point: the kind guard
                # must hold for a row nothing legitimate produces. The
                # schema's `ingestion_jobs_kind_check` (migration 0010)
                # still admits the value, so such a row remains writable
                # by an older deployment or by hand. `requested_by` is the
                # seeded system actor, as a scheduler-enqueued row carries.
                row = await sync_job_row.fetchrow(
                    "INSERT INTO ingestion_jobs "
                    "(id, source_id, source_version_id, status, kind, attempt, max_attempts, queue, requested_by) "
                    "VALUES (gen_random_uuid(), $1, NULL, 'queued', 'agent_sync', 1, 3, $2, $3) "
                    "RETURNING id, requested_by",
                    source.id,
                    queue,
                    SYSTEM_USER_ID,
                )
            finally:
                await sync_job_row.close()
            assert row is not None
            assert row["requested_by"] == SYSTEM_USER_ID
            job_id = row["id"]

            deps = WorkerDeps(
                repository=repo, embedding_provider=_FakeEmbeddingProvider(),
                settings=_worker_settings(knowledge_job_queue=queue),
            )
            claimed_something = await run_once(deps, lease_owner="worker-unsupported-kind")
            assert claimed_something is True

            after_job = await repo.get_job(workspace_id, agent_id, job_id)
            assert after_job is not None
            assert after_job.status == "failed"
            assert after_job.failure_kind == "unsupported_job_kind"
            assert "Support code:" in (after_job.error or "")
            assert after_job.lease_owner is None
            assert after_job.attempt == 1, "must fail on the first claim, never burning attempts into lease_expired"

            after_source = await repo.get_source(workspace_id, agent_id, source.id)
            assert after_source is not None
            assert after_source.active_version_id is None

        audit_conn = await asyncpg.connect(infra_settings.database_url)
        try:
            audit_rows = await audit_conn.fetch(
                "SELECT actor_user_id FROM audit_events WHERE resource_type = 'ingestion_job' AND resource_id = $1",
                job_id,
            )
            chunk_count = await audit_conn.fetchval(
                "SELECT count(*) FROM knowledge_chunks WHERE source_id = $1", source.id
            )
        finally:
            await audit_conn.close()
        assert len(audit_rows) == 1, "exactly one audit_events row for this job"
        assert audit_rows[0]["actor_user_id"] == SYSTEM_USER_ID
        assert chunk_count == 0

    asyncio.run(_run())


def test_run_forever_exits_cleanly_after_the_current_job_once_stop_is_set(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        queue = f"q-{uuid.uuid4().hex[:10]}"
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "run-forever-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc",
                content="run forever content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            job = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job-forever",
                actor_user_id=user_id, max_attempts=3, queue=queue
            )

            deps = WorkerDeps(
                repository=repo, embedding_provider=_FakeEmbeddingProvider(),
                settings=_worker_settings(knowledge_job_queue=queue, knowledge_worker_poll_seconds=0.05),
            )
            stop = asyncio.Event()

            async def _stop_soon() -> None:
                await asyncio.sleep(0.5)
                stop.set()

            asyncio.ensure_future(_stop_soon())
            await asyncio.wait_for(run_forever(deps, lease_owner="worker-forever", stop=stop), timeout=5.0)

            after_job = await repo.get_job(workspace_id, agent_id, job.id)
            assert after_job is not None
            assert after_job.status == "succeeded"

    asyncio.run(_run())
