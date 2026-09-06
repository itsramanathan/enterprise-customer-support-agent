"""Live-Postgres proofs of §2's ingestion/activation semantics (TASK-0004
c1-6, `docs/specs/phase2-contracts.md` §2) — claims a fake repository
cannot demonstrate: real `FOR UPDATE`/CAS locking, real concurrent-write
contention, and the actual postconditions `activate_version`'s
compare-and-set leaves on disk. Same conventions as
`tests/api/test_infra_semantics.py` (`@pytest.mark.infra`, plain
`def test_...(): asyncio.run(...)`, `infra_workspace` for readiness +
throwaway rows).

`infra_workspace` provides a workspace + user but no agent
(`knowledge_sources.agent_id` FKs `agents`), so every test here inserts
its own throwaway agent inline — same pattern
`test_infra_semantics.py`'s tests already use for agent rows.
"""
from __future__ import annotations

import asyncio
import uuid

import asyncpg
import pytest

from enterprise_support_agent.adapters.knowledge.chunking_fixed_window import (
    FixedWindowChunkingStrategy,
)
from enterprise_support_agent.adapters.knowledge.embedding_deterministic import (
    DeterministicEmbeddingProvider,
)
from enterprise_support_agent.adapters.knowledge.errors import USER_MESSAGES, IngestionFailureKind
from enterprise_support_agent.adapters.knowledge.ingestion_runner import InlineIngestionRunner
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.domain.knowledge import ChunkingOptions

from .conftest import infra_repository

pytestmark = pytest.mark.infra

_CHUNK_OPTIONS = ChunkingOptions(strategy_name="fixed_window", window_size=800, overlap=100)


async def _claimed_job_for(
    repository: AsyncpgWorkspaceAgentRepository,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    source_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    request_id: str,
) -> tuple[uuid.UUID, str]:
    """TASK-0010: `activate_version` now guards its job-success write by
    `job_id`/`lease_owner`, exactly like every other post-claim write
    (§11.2). Tests below that call `activate_version` directly (proving
    the CAS in isolation, no runner) need a REAL claimed job to satisfy
    that guard — this enqueues and claims one the same way
    `InlineIngestionRunner` would."""
    job = await repository.create_ingestion_job(
        workspace_id, agent_id, source_id, request_id=request_id, actor_user_id=actor_user_id, max_attempts=3, queue="default"
    )
    lease_owner = f"inline:{request_id}"
    claimed = await repository.claim_job(job.id, lease_owner=lease_owner, lease_seconds=60, queue="default")
    assert claimed is not None
    return claimed.job.id, lease_owner


async def _insert_agent(connection: asyncpg.Connection, workspace_id: uuid.UUID, name: str) -> uuid.UUID:
    agent_id = uuid.uuid4()
    await connection.execute(
        "INSERT INTO agents (id, workspace_id, name) VALUES ($1, $2, $3)", agent_id, workspace_id, name
    )
    return agent_id


def _runner(
    repository: AsyncpgWorkspaceAgentRepository,
    *,
    workspace_id: uuid.UUID,
    agent_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    request_id: str,
    dimensions: int = 64,
) -> InlineIngestionRunner:
    return InlineIngestionRunner(
        repository=repository,  # type: ignore[arg-type]
        embedding_provider=DeterministicEmbeddingProvider(dimensions=dimensions),
        chunker=FixedWindowChunkingStrategy(trace_id="t", session_id="s"),
        chunk_options=_CHUNK_OPTIONS,
        workspace_id=workspace_id,
        agent_id=agent_id,
        actor_user_id=actor_user_id,
        request_id=request_id,
        lease_seconds=60, queue="default",
    )


def test_train_succeeds_and_chunks_retrievable_only_after_activation(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "train-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id,
                agent_id,
                source_type="text",
                title="Doc 1",
                content="The quarterly revenue grew twelve percent year over year.",
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-create",
            )

            # Before training: no chunks exist, retrieve returns nothing.
            pre = await repo.retrieve(workspace_id, agent_id, [0.0] * 64, limit=10)
            assert pre == []

            job = await repo.create_ingestion_job(workspace_id, agent_id, source.id, request_id="r-job", actor_user_id=user_id, max_attempts=3, queue="default")
            assert job.status == "queued"

            runner = _runner(
                repo, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-run"
            )
            final_job = await runner.run(job.id)
            assert final_job.status == "succeeded", final_job.error

            after = await repo.get_source(workspace_id, agent_id, source.id)
            assert after is not None
            assert after.active_version_id is not None
            assert after.active_version is not None
            assert after.active_version.status == "active"

            embedding = (await DeterministicEmbeddingProvider(dimensions=64).embed(["revenue"]))[0]
            hits = await repo.retrieve(workspace_id, agent_id, embedding, limit=10)
            assert hits, "chunks must be retrievable once the version is active"
            assert all(h.source_version_id == after.active_version_id for h in hits)

    asyncio.run(_run())


def test_concurrent_trains_on_racing_versions_yield_exactly_one_winner(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§2: "two concurrent trains on one source yield exactly one
    succeeded and one failed — never two actives, never a half-flip."

    TASK-0010 (§11.1) changes WHERE this guarantee is enforced. Before
    this amendment, `create_ingestion_job`'s own `FOR UPDATE` + status
    check only serialized concurrent `train` REQUESTS — a genuinely
    simultaneous DB-level race (e.g. two jobs enqueued moments apart,
    both still `queued`) could still reach the CAS with two open rows for
    one source, and `activate_version`'s compare-and-set was the ONLY
    thing standing between that and two actives. This test used to
    manufacture exactly that state directly (bypassing the request-level
    guard) and prove the CAS resolved it.

    `ux_ingestion_jobs_one_open_per_source` (migration 0008) now makes
    that intermediate state impossible to create AT ALL — at most one
    `queued`/`running` row can exist per source, full stop, enforced by
    the database itself rather than by winning a race at activation time.
    The first half below proves that directly: the same manufacturing
    attempt this test used to perform now fails at INSERT time. The
    second half proves the CAS still holds as the second line of defense
    for the one case that remains legitimately racy — two callers
    claiming/activating the SAME already-queued job concurrently (a
    duplicate-dispatch scenario, not two distinct queued rows) — exactly
    one activates, the loser's `activate_version` call returns `False`
    with the version pointer and job untouched. `test_claim_next_job_
    concurrent_claimants_each_claim_exactly_one_job` (test_ingestion_jobs_
    durable.py) is the companion proof that claiming itself is race-free
    across DIFFERENT sources' jobs."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "race-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as shared:
            repo_a = AsyncpgWorkspaceAgentRepository(pool=shared.pool)
            repo_b = AsyncpgWorkspaceAgentRepository(pool=shared.pool)

            source = await repo_a.create_source(
                workspace_id,
                agent_id,
                source_type="text",
                title="Racer",
                content="baseline content",
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-create",
            )
            base_job = await repo_a.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-base", actor_user_id=user_id, max_attempts=3, queue="default"
            )
            base_runner = _runner(
                repo_a, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-base-run"
            )
            base_final = await base_runner.run(base_job.id)
            assert base_final.status == "succeeded"

            version_x = await repo_a.append_source_version(
                workspace_id,
                agent_id,
                source.id,
                content="racer content X",
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-vx",
            )
            version_y = await repo_a.append_source_version(
                workspace_id,
                agent_id,
                source.id,
                content="racer content Y",
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-vy",
            )
            assert version_x is not None and version_y is not None

            # Part 1: manufacturing TWO concurrently-open jobs for the
            # same source (what this test used to do, bypassing
            # create_ingestion_job) is now rejected at the database level.
            job_x_id = uuid.uuid4()
            job_y_id = uuid.uuid4()
            direct = await asyncpg.connect(infra_settings.database_url)
            try:
                await direct.execute(
                    "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts) "
                    "VALUES ($1, $2, $3, 'queued', 3)",
                    job_x_id,
                    source.id,
                    version_x.id,
                )
                with pytest.raises(asyncpg.UniqueViolationError):
                    await direct.execute(
                        "INSERT INTO ingestion_jobs (id, source_id, source_version_id, status, max_attempts) "
                        "VALUES ($1, $2, $3, 'queued', 3)",
                        job_y_id,
                        source.id,
                        version_y.id,
                    )
            finally:
                await direct.close()

            # Part 2: the CAS still resolves the one race that remains
            # legitimately possible — two callers claiming/activating the
            # SAME already-queued job concurrently (duplicate dispatch).
            claimed = await repo_a.claim_job(job_x_id, lease_owner="worker-x", lease_seconds=60, queue="default")
            assert claimed is not None
            runner_x = _runner(
                repo_a, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-x"
            )
            runner_y = _runner(
                repo_b, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-y"
            )
            results = await asyncio.gather(
                repo_a.activate_version(
                    workspace_id,
                    source.id,
                    version_x.id,
                    expected_previous=base_final.source_version_id,
                    actor_user_id=user_id,
                    request_id="r-x",
                    job_id=job_x_id,
                    lease_owner="worker-x",
                ),
                repo_b.activate_version(
                    workspace_id,
                    source.id,
                    version_x.id,
                    expected_previous=base_final.source_version_id,
                    actor_user_id=user_id,
                    request_id="r-y",
                    job_id=job_x_id,
                    lease_owner="worker-x",
                ),
            )
            assert sorted(results) == [False, True], f"expected one winner one loser, got {results!r}"

            verify = await asyncpg.connect(infra_settings.database_url)
            try:
                active_count = await verify.fetchval(
                    "SELECT COUNT(*) FROM knowledge_source_versions WHERE source_id = $1 AND status = 'active'",
                    source.id,
                )
                assert active_count == 1, "never two actives"
                current_active = await verify.fetchval(
                    "SELECT active_version_id FROM knowledge_sources WHERE id = $1", source.id
                )
                assert current_active == version_x.id
            finally:
                await verify.close()

    asyncio.run(_run())


def test_activate_version_cas_loses_when_pointer_already_moved(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§2's compare-and-set proven directly (no runner, no manufactured
    concurrency needed): a stale `expected_previous` deterministically
    loses, and 0 rows means "nothing else changed" — the version stays
    `staged` and the job (if any) stays whatever it was."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "cas-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id,
                agent_id,
                source_type="text",
                title="CAS",
                content="v1 content",
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-create",
            )
            v1_id = source.latest_version.id  # type: ignore[union-attr]
            job1_id, lease_owner1 = await _claimed_job_for(
                repo,
                workspace_id=workspace_id,
                agent_id=agent_id,
                source_id=source.id,
                actor_user_id=user_id,
                request_id="r-a1",
            )
            activated_v1 = await repo.activate_version(
                workspace_id,
                source.id,
                v1_id,
                expected_previous=None,
                actor_user_id=user_id,
                request_id="r-a1",
                job_id=job1_id,
                lease_owner=lease_owner1,
            )
            assert activated_v1 is True

            v2 = await repo.append_source_version(
                workspace_id, agent_id, source.id, content="v2 content", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-v2",
            )
            assert v2 is not None

            # Stale: the true current active_version_id is v1, not None.
            # The CAS itself fails first (0 rows), so no real job/lease is
            # needed here — the job guard is never reached.
            lost = await repo.activate_version(
                workspace_id,
                source.id,
                v2.id,
                expected_previous=None,
                actor_user_id=user_id,
                request_id="r-stale",
                job_id=uuid.uuid4(),
                lease_owner="inline:r-stale",
            )
            assert lost is False

            after = await repo.get_source(workspace_id, agent_id, source.id)
            assert after is not None
            assert after.active_version_id == v1_id, "a lost CAS must not move the pointer"

            versions = await repo.list_source_versions(workspace_id, agent_id, source.id)
            v2_row = next(v for v in versions if v.id == v2.id)
            assert v2_row.status == "staged", "a lost CAS must leave the challenger version untouched"

    asyncio.run(_run())


def test_failed_train_leaves_previous_version_serving_and_staged_chunks_unretrievable(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "failed-train-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id,
                agent_id,
                source_type="text",
                title="Doc",
                content="original serving content",
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-create",
            )
            job1 = await repo.create_ingestion_job(workspace_id, agent_id, source.id, request_id="r-job1", actor_user_id=user_id, max_attempts=3, queue="default")
            runner1 = _runner(
                repo, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-run1"
            )
            final1 = await runner1.run(job1.id)
            assert final1.status == "succeeded"

            before = await repo.get_source(workspace_id, agent_id, source.id)
            assert before is not None
            active_version_id = before.active_version_id

            # A second train, deliberately failed via the injection seam
            # (config.py's KNOWLEDGE_INGESTION_FAILURE_INJECTION) rather
            # than a manufactured CAS loss — this exercises the "any
            # exception" catch-all path end to end.
            await repo.append_source_version(
                workspace_id, agent_id, source.id, content="new content that should never go live", qa=None,
                actor_user_id=user_id, reason=None, request_id="r-v2",
            )
            job2 = await repo.create_ingestion_job(
                workspace_id, agent_id, source.id, request_id="r-job2", actor_user_id=user_id, max_attempts=3, queue="default"
            )
            failing_runner = InlineIngestionRunner(
                repository=repo,  # type: ignore[arg-type]
                embedding_provider=DeterministicEmbeddingProvider(dimensions=64),
                chunker=FixedWindowChunkingStrategy(trace_id="t", session_id="s"),
                chunk_options=_CHUNK_OPTIONS,
                workspace_id=workspace_id,
                agent_id=agent_id,
                actor_user_id=user_id,
                request_id="r-run2",
                lease_seconds=60,
                fail_injected=True, queue="default",
            )
            final2 = await failing_runner.run(job2.id)
            assert final2.status == "failed"

            after = await repo.get_source(workspace_id, agent_id, source.id)
            assert after is not None
            assert after.active_version_id == active_version_id, "previous version must keep serving"

            embedding = (await DeterministicEmbeddingProvider(dimensions=64).embed(["original"]))[0]
            hits = await repo.retrieve(workspace_id, agent_id, embedding, limit=10)
            assert all(h.source_version_id == active_version_id for h in hits)

    asyncio.run(_run())


def test_train_and_disable_race_activation_loses(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """§2: "a tombstone racing a job wins (the `disabled_at IS NULL`
    predicate is re-checked under the activation transaction, not at
    enqueue)." Ordering (job created, THEN source disabled, THEN job
    runs) is deterministic and exercises the exact predicate the CAS SQL
    re-checks — a true concurrent race would prove the same predicate
    less deterministically."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "disable-race-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            source = await repo.create_source(
                workspace_id,
                agent_id,
                source_type="text",
                title="Doc",
                content="will be disabled mid-flight",
                qa=None,
                actor_user_id=user_id,
                reason=None,
                request_id="r-create",
            )
            job = await repo.create_ingestion_job(workspace_id, agent_id, source.id, request_id="r-job", actor_user_id=user_id, max_attempts=3, queue="default")

            disabled = await repo.disable_source(
                workspace_id, agent_id, source.id, actor_user_id=user_id, reason=None, request_id="r-disable"
            )
            assert disabled is not None
            assert disabled.disabled_at is not None

            runner = _runner(
                repo, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-run"
            )
            final = await runner.run(job.id)
            assert final.status == "failed"
            # TASK-0010 group (b): the pipeline's translated error uses the
            # CLAIMED JOB's own persisted `request_id` (set at enqueue,
            # "r-job" here) as its Support code, not the runner
            # constructor's own `request_id` ("r-run") — durable jobs
            # carry their own audit/correlation identity (contracts
            # §11.1/§11.2) because the process that eventually executes a
            # row may be a different one from whatever enqueued it.
            assert final.error == f"{USER_MESSAGES[IngestionFailureKind.ACTIVATION_LOST]} Support code: r-job"

            after = await repo.get_source(workspace_id, agent_id, source.id)
            assert after is not None
            assert after.active_version_id is None, "disable must win the race — never activated"

    asyncio.run(_run())


def test_hash_short_circuit_retrain_still_serves_chunks_on_the_new_version(
    infra_workspace: dict[str, uuid.UUID], infra_settings: Settings
) -> None:
    """Defect found in c1 review: `InlineIngestionRunner`'s ADR 0003
    rule-2 hash short-circuit (§2 "identical `content_sha256` as the
    currently-active version skips embed and activate") was skipping
    STAGING entirely, then activating the new version anyway. §4's
    retrieval joins `knowledge_chunks.source_version_id =
    knowledge_sources.active_version_id` — so a version with zero staged
    chunk rows serves nothing, even though its content is byte-identical
    to a version that DID have chunks. Sequence: create source (content
    X), train, preview returns chunks; append a version with the SAME
    content X (same `content_sha256`), train again — the job must still
    succeed AND retrieval must still return chunks, now attributed to
    the NEW active version id, with the SAME chunk count as before (ADR
    0003 rule 2 is "skip re-embedding", never "serve nothing")."""
    workspace_id = infra_workspace["workspace_id"]
    user_id = infra_workspace["user_id"]

    async def _run() -> None:
        setup = await asyncpg.connect(infra_settings.database_url)
        try:
            agent_id = await _insert_agent(setup, workspace_id, "hash-short-circuit-target")
        finally:
            await setup.close()

        async with infra_repository(infra_settings) as repo:
            content = "The same exact content, byte for byte, twice over."
            source = await repo.create_source(
                workspace_id, agent_id, source_type="text", title="Doc", content=content, qa=None,
                actor_user_id=user_id, reason=None, request_id="r-create",
            )
            job1 = await repo.create_ingestion_job(workspace_id, agent_id, source.id, request_id="r-job1", actor_user_id=user_id, max_attempts=3, queue="default")
            runner1 = _runner(
                repo, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-run1"
            )
            final1 = await runner1.run(job1.id)
            assert final1.status == "succeeded", final1.error

            first_active = await repo.get_source(workspace_id, agent_id, source.id)
            assert first_active is not None
            first_active_version_id = first_active.active_version_id
            assert first_active_version_id is not None

            embedding = (await DeterministicEmbeddingProvider(dimensions=64).embed([content]))[0]
            hits_before = await repo.retrieve(workspace_id, agent_id, embedding, limit=10)
            assert hits_before, "expected chunks after the first train"
            chunk_count_before = len(hits_before)

            v2 = await repo.append_source_version(
                workspace_id, agent_id, source.id, content=content, qa=None,
                actor_user_id=user_id, reason=None, request_id="r-v2",
            )
            assert v2 is not None
            assert v2.content_sha256 == first_active.active_version.content_sha256  # type: ignore[union-attr]

            job2 = await repo.create_ingestion_job(workspace_id, agent_id, source.id, request_id="r-job2", actor_user_id=user_id, max_attempts=3, queue="default")
            runner2 = _runner(
                repo, workspace_id=workspace_id, agent_id=agent_id, actor_user_id=user_id, request_id="r-run2"
            )
            final2 = await runner2.run(job2.id)
            assert final2.status == "succeeded", final2.error

            second_active = await repo.get_source(workspace_id, agent_id, source.id)
            assert second_active is not None
            assert second_active.active_version_id == v2.id
            assert second_active.active_version_id != first_active_version_id

            hits_after = await repo.retrieve(workspace_id, agent_id, embedding, limit=10)
            assert hits_after, "the hash short-circuit must not leave the new version chunkless"
            assert all(h.source_version_id == v2.id for h in hits_after)
            assert len(hits_after) == chunk_count_before, "chunk count must carry over, not just existence"

    asyncio.run(_run())
