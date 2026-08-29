"""`run_claimed_job` — the ONE ingestion-pipeline stage implementation
(TASK-0010, `docs/specs/phase2-contracts.md` §11.2 step 3, ADR 0038 §2.3:
"One stage implementation, two hosts"). Both `InlineIngestionRunner`
(`adapters/knowledge/ingestion_runner.py`, the dev/test fast path) and
the worker (`knowledge/ingestion_worker.py`, the compose `worker`
service) call this module and host no stage logic of their own — see
`tests/adapters/test_ingestion_runner.py`'s static AST check.

Pipeline, in order (§2/§11.2): actor guard -> unsupported-kind guard ->
[inject_failure -> chunk -> embed -> stage chunks, OR the ADR 0003 rule 2
hash short-circuit -> copy chunks] -> activate. Any exception in that
span is caught ONCE and converted to `mark_job_failed` with a
user-visible message (never a traceback) via
`adapters/knowledge/errors.py`'s closed translation table — identical
discipline to the pre-TASK-0010 `InlineIngestionRunner.run()` this was
extracted from (see git history).

The actor/correlation id are read off the CLAIMED JOB ROW
(`job.job.requested_by`/`job.job.request_id`), not from a per-caller
constructor argument: durable jobs carry their own audit identity
(§11.1), since the worker that eventually executes a row is a different
process, possibly a different run, from whatever enqueued it.

Decision, not a gap left open (TASK-0010 group (b)): `mark_job_failed`
requires a real `actor_user_id` (not `Optional`) because it writes an
audited `knowledge.train_failed` event — there is no "system" actor to
substitute (inventing one would misattribute the audit trail, which is
worse than not writing one). A claimed row with `requested_by IS NULL`
is therefore refused up front, before any repository write: the pipeline
logs and returns, leaving the row's lease to expire on its own.
`claim_next_job`'s own attempts-exhaustion branch (`_finalize_claim` in
`api/repository.py`) then fails the row with `failure_kind='lease_expired'`
via a raw `UPDATE`, with NO audit write required — the only path that
exists today for an actor-less row to ever reach a terminal state.

TASK-0010 group (b2) update (contracts §11.1's "System actor for
scheduler-enqueued rows"): the deviation described in the paragraph
below, as originally written by group (b), no longer applies.
`enqueue_due_source_syncs` (`api/repository.py`) now takes a REQUIRED
`requested_by` and `sync_due` (group (c)) passes `api/seed.py`'s seeded
`SYSTEM_USER_ID` — every scheduler-enqueued row therefore carries a real
(if privilege-less, zero-membership) actor. The actor-null guard just
below stays as written (a claimed row can still reach it defensively, and
removing a fail-closed guard because a caller currently always satisfies
it is exactly the kind of "trust the caller" reasoning this codebase
avoids elsewhere), but it is UNREACHABLE BY CONSTRUCTION for any row
`enqueue_due_source_syncs` inserts: such a row now hits the kind guard
next and is failed with `unsupported_job_kind`, audited as the system
actor, exactly as §11.4 originally specified — never left to burn
`max_attempts` into `lease_expired`. The original paragraph is kept below
for the historical record of why the deviation existed between groups
(b) and (b2):

This was a real, intentional deviation from contracts §11.4's "a worker
that claims a `source_sync`/`agent_sync` row before TASK-0015/0016 land
fails it with `unsupported_job_kind`": `enqueue_due_source_syncs`
(`api/repository.py`) inserted every `source_sync` row with `requested_by`
left NULL (no enqueuing actor — the nightly scheduler had none), so ALL
such rows hit the actor guard first and never reached the kind guard to
receive that specific, audited failure. They still terminated, just via
`lease_expired` after `max_attempts` rather than immediately via
`unsupported_job_kind` — recorded here, not silently patched around,
because fixing it required either giving `mark_job_failed` an optional
actor or giving the scheduler a system-actor identity, and
`api/repository.py` was outside group (b)'s scope fence. Group (b2)
above is where that got revisited.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Protocol, cast

from enterprise_support_agent.adapters.knowledge.blob_reconciler import (
    RepositoryForReconciler,
    run_blob_reconcile,
)
from enterprise_support_agent.adapters.knowledge.errors import (
    IngestionFailureInjected,
    IngestionFailureKind,
    classify,
    translate,
)
from enterprise_support_agent.api.repository import (
    ClaimedJob,
    IngestionJobRow,
    KnowledgeSourceRow,
    SourceVersionRow,
)
from enterprise_support_agent.domain.knowledge import AuditEventSpec, BlobRow, ChunkingOptions
from enterprise_support_agent.ports.blob_store import BlobStore
from enterprise_support_agent.ports.knowledge_ingestion import ChunkingStrategy, EmbeddingProvider

__all__ = ["SUPPORTED_JOB_KINDS", "run_claimed_job"]

logger = logging.getLogger("enterprise_support_agent.adapters.knowledge")

# TASK-0015/0016 add "source_sync"/"agent_sync" here once they implement
# real execution for those kinds.
# TASK-0011 (§12.4): "blob_reconcile" added — dispatched BEFORE the
# source/version loading below (a blob_reconcile row's source_id is
# NULL), through its own repository/blob-store/Settings-bound stage
# module (adapters/knowledge/blob_reconciler.py), never the
# train-shaped get_source/get_source_version/activate_version path.
SUPPORTED_JOB_KINDS = ("train", "blob_reconcile")


class _RepositoryForPipeline(Protocol):
    """The exact subset of `api.repository.WorkspaceAgentRepository` this
    module depends on — narrow, structural, mirrors the discipline
    `ingestion_runner.py`'s own `_RepositoryForIngestion` already used
    pre-TASK-0010 (see that module's docstring for the reasoning)."""

    async def get_source(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID
    ) -> KnowledgeSourceRow | None: ...

    async def get_source_version(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID, source_id: uuid.UUID, version_id: uuid.UUID
    ) -> SourceVersionRow | None: ...

    async def mark_job_failed(
        self,
        job_id: uuid.UUID,
        *,
        error: str,
        failure_kind: str,
        actor_user_id: uuid.UUID,
        request_id: str,
        lease_owner: str,
    ) -> bool: ...

    async def stage_chunks(
        self,
        source_version_id: uuid.UUID,
        chunks: list[tuple[int, str, list[float]]],
        *,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
    ) -> None: ...

    async def copy_chunks(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        source_id: uuid.UUID,
        *,
        from_version_id: uuid.UUID,
        to_version_id: uuid.UUID,
    ) -> None: ...

    async def activate_version(
        self,
        workspace_id: uuid.UUID,
        source_id: uuid.UUID,
        version_id: uuid.UUID,
        *,
        expected_previous: uuid.UUID | None,
        actor_user_id: uuid.UUID,
        request_id: str,
        job_id: uuid.UUID,
        lease_owner: str,
    ) -> bool: ...

    # Deliberately NOT extended with blob_reconciler.py's
    # `_RepositoryForReconciler` methods (list_stale_unfinalized_blobs /
    # list_finalized_blobs / mark_blob_deleted_and_release /
    # mark_blob_orphaned) or with `mark_job_succeeded` below: widening
    # THIS Protocol's structural surface would also widen what
    # `ingestion_runner.py`'s own narrower `_RepositoryForIngestion` (out
    # of this task's scope fence) must satisfy to keep passing its
    # repository to `run_claimed_job` — every 'train' call site would
    # need those methods added too, purely for a kind ('blob_reconcile')
    # it never claims. The dispatch below casts `repository` directly to
    # `RepositoryForReconciler` (from `blob_reconciler.py`) and to
    # `_RepositoryForReconcileJobSuccess` below instead — both are safe
    # because the real `AsyncpgWorkspaceAgentRepository` now implements
    # every method either one names.


class _RepositoryForReconcileJobSuccess(Protocol):
    """The lease-guarded job-success write `blob_reconcile` needs
    (contracts §12.4, in-task revision 2026-08-28): `mark_job_succeeded`
    writes `status -> 'succeeded'` guarded by `id = job_id AND
    lease_owner = lease_owner AND status = 'running'` (same shape
    `activate_version`'s own job-success UPDATE uses), and, in the SAME
    transaction, one `audit_events` row per entry in `audit_events`
    (contracts: "one row per touched workspace" — `audit_events.
    workspace_id` is `NOT NULL`; a single reconcile run spans
    workspaces). Returns whether it actually wrote (a lost lease returns
    `False`, writing nothing further) — the dispatch below then falls
    through to the same `mark_job_failed` path any other stage failure
    uses, since "the job's success write lost the race" is not a
    reconciler-logic failure. Implemented on `AsyncpgWorkspaceAgentRepository`
    (`api/repository.py`).

    Deliberately kept OUT of `_RepositoryForPipeline` above, same reason
    as `RepositoryForReconciler`'s cast just below: `ingestion_runner.py`'s
    narrower `_RepositoryForIngestion` Protocol (out of this task's scope
    fence) is checked structurally against `_RepositoryForPipeline` at
    its own call site and has nothing to do with `blob_reconcile`; adding
    this method there would force every 'train' call site to satisfy it
    too. `cast` at the one call site below is the narrow, visible way to
    depend on this without widening `_RepositoryForPipeline`'s own
    contract."""

    async def mark_job_succeeded(
        self,
        job_id: uuid.UUID,
        *,
        lease_owner: str,
        actor_user_id: uuid.UUID,
        request_id: str,
        audit_events: list[AuditEventSpec],
    ) -> bool: ...


async def run_claimed_job(
    job: ClaimedJob,
    *,
    repository: _RepositoryForPipeline,
    embedding_provider: EmbeddingProvider,
    chunker: ChunkingStrategy,
    chunk_options: ChunkingOptions,
    lease_owner: str,
    # TASK-0011 (§12.4). Optional (default `None`), NOT because the
    # reconciler stage is allowed a baked-in literal for any of these —
    # it never uses one; each is required at the point it is actually
    # read, just below the dispatch branch — but because widening these
    # three params to non-optional would break `ingestion_runner.py`'s
    # existing inline-host call site (out of this task's scope fence,
    # §12.4's own "train worker never sees it" queue-partition also means
    # the inline dev/test host is never legitimately handed a
    # blob_reconcile row either). A caller that DOES dispatch a
    # blob_reconcile row without supplying all three gets an immediate,
    # explicit `RuntimeError` below — never a silently substituted
    # default.
    blob_store: BlobStore | None = None,
    blob_reconcile_orphan_age_seconds: int | None = None,
    blob_reconcile_batch_limit: int | None = None,
    # TASK-0011 (c) fix (2026-08-29, EXP-0012 class): threaded through to
    # `run_blob_reconcile`'s own required `now`. Optional here (unlike
    # `run_blob_reconcile`'s own param) for the same reason the three
    # params above are optional — widening this to required would break
    # every 'train' call site, which has no reconcile-shaped `now` to
    # supply and does not need one. `None` (every real worker/inline host
    # call for a 'train' row, and the default for anyone who forgets it
    # on a 'blob_reconcile' row) means "real wall clock", resolved HERE
    # rather than defaulted inside `run_blob_reconcile` itself — that
    # method's own "no literal limits" discipline is for callers that
    # HAVE a `now` to supply, not an excuse to smuggle a hidden default
    # back in one layer up.
    now: datetime | None = None,
) -> None:
    row: IngestionJobRow = job.job
    workspace_id = job.workspace_id
    agent_id = job.agent_id
    job_id = row.id
    actor_user_id = row.requested_by
    # `request_id` is nullable at the row level (module docstring above);
    # `translate`/logging still need a support code, so this falls back
    # to the job id — same fallback `_finalize_claim` uses in
    # api/repository.py for the identical reason.
    request_id = row.request_id or str(job_id)

    if actor_user_id is None:
        logger.error(
            "ingestion job %s has no requested_by (kind=%s) — refusing to run; leaving the lease "
            "to expire so claim_next_job's own attempts-exhaustion path fails it without an audit actor",
            job_id,
            row.kind,
            extra={"request_id": request_id},
        )
        return

    if row.kind not in SUPPORTED_JOB_KINDS:
        logger.error(
            "ingestion job %s has unsupported kind %r for this deployment", job_id, row.kind,
            extra={"request_id": request_id},
        )
        await repository.mark_job_failed(
            job_id,
            error=translate(IngestionFailureKind.UNSUPPORTED_JOB_KIND, request_id),
            failure_kind=IngestionFailureKind.UNSUPPORTED_JOB_KIND,
            actor_user_id=actor_user_id,
            request_id=request_id,
            lease_owner=lease_owner,
        )
        return

    if row.kind == "blob_reconcile":
        # §12.4: dispatched BEFORE any source/version loading below — a
        # blob_reconcile row's source_id is NULL (migration 0009's CHECK),
        # so get_source/get_source_version would raise on it. Every
        # exception in this branch (including the RuntimeError below for
        # a mis-wired host) is caught by the SAME single `except
        # Exception` this function already uses for every other stage
        # failure, so a mis-wired host fails the job with a translated
        # message rather than a bare traceback.
        try:
            if blob_store is None or blob_reconcile_orphan_age_seconds is None or blob_reconcile_batch_limit is None:
                raise RuntimeError(
                    "blob_reconcile job claimed but run_claimed_job was not given blob_store/"
                    "blob_reconcile_orphan_age_seconds/blob_reconcile_batch_limit — the host "
                    "(worker deps) must thread these through from Settings for this kind"
                )
            # TASK-0011 (g) fix (EXP-0012 class): the job's own scope, read back off
            # `progress` (the only place a `blob_reconcile` row — source_id always NULL
            # — can carry one; see `enqueue_blob_reconcile`'s docstring in
            # api/repository.py). `{}` (the compose scheduler's own production enqueue,
            # or any pre-fix row) means "every workspace", matching prior behavior
            # exactly; a concrete id scopes this dispatch to just that workspace.
            reconcile_workspace_id_raw = row.progress.get("workspace_id")
            reconcile_workspace_id = (
                uuid.UUID(reconcile_workspace_id_raw) if isinstance(reconcile_workspace_id_raw, str) else None
            )
            counts_by_workspace = await run_blob_reconcile(
                cast(RepositoryForReconciler, repository),
                blob_store,
                orphan_age_seconds=blob_reconcile_orphan_age_seconds,
                batch_limit=blob_reconcile_batch_limit,
                now=now if now is not None else datetime.now(timezone.utc),
                workspace_id=reconcile_workspace_id,
            )
            # `cast`, not a structural Protocol member — see
            # `_RepositoryForReconcileJobSuccess`'s docstring above for
            # why (isolating `ingestion_runner.py`'s narrower Protocol
            # from a method 'train' jobs never call).
            reconcile_repo = cast(_RepositoryForReconcileJobSuccess, repository)
            succeeded = await reconcile_repo.mark_job_succeeded(
                job_id,
                lease_owner=lease_owner,
                actor_user_id=actor_user_id,
                request_id=request_id,
                audit_events=[
                    AuditEventSpec(workspace_id=workspace_id, action="knowledge.blob_reconcile", after=counts.as_dict())
                    for workspace_id, counts in counts_by_workspace.items()
                ],
            )
            if not succeeded:
                logger.warning(
                    "blob_reconcile job %s lost its lease before the success write — leaving it "
                    "for a recovering claimant, writing nothing further",
                    job_id,
                    extra={"request_id": request_id},
                )
        except Exception as exc:  # noqa: BLE001 - identical discipline to the outer catch below
            logger.exception(
                "blob_reconcile job %s failed (%s)", job_id, type(exc).__name__,
                extra={"request_id": request_id},
            )
            await repository.mark_job_failed(
                job_id,
                error=translate(exc, request_id),
                failure_kind=classify(exc),
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
            )
        return

    # TASK-0011 (`docs/specs/phase2-contracts.md` §12.4): ClaimedJob.
    # workspace_id/agent_id widened to `| None` because the claim query's
    # join to knowledge_sources became a LEFT JOIN — needed for a
    # blob_reconcile row (source_id NULL), which is NOT one of
    # SUPPORTED_JOB_KINDS above and so never reaches this point. Every
    # kind this function actually runs always names a source (0006/0008's
    # CHECKs), so workspace_id/agent_id are never actually None here — no
    # behaviour change from before the widening, only the type-narrowing
    # `cast` mypy now needs. If a future kind ever reached this point with
    # a genuinely missing source, the None would surface immediately as a
    # 404-shaped `ValueError` from `get_source` below, not silently.
    workspace_id = cast(uuid.UUID, workspace_id)
    agent_id = cast(uuid.UUID, agent_id)

    source_id = row.source_id
    source_version_id = row.source_version_id

    try:
        # §11.2 step 4 / §10: the persisted flag (arms via a job the
        # enqueuing caller inserted with inject_failure=True) — caught the
        # same as any other pipeline-stage failure below.
        if row.inject_failure:
            raise IngestionFailureInjected("KNOWLEDGE_INGESTION_FAILURE_INJECTION=true")

        if source_version_id is None:
            # A 'train' job always carries one (migration 0008's CHECK);
            # defensive only — SUPPORTED_JOB_KINDS already excludes the
            # kinds that can legitimately have none.
            raise ValueError(f"ingestion job {job_id} has no source_version_id (kind={row.kind!r})")

        source = await repository.get_source(workspace_id, agent_id, source_id)
        if source is None:
            raise ValueError(f"no such source {source_id}")
        # Read BEFORE any mutation — this is exactly the CAS's
        # `expected_previous` (§2): the version that was active when this
        # run started, not whatever's active by the time
        # activate_version's own transaction runs.
        expected_previous = source.active_version_id
        active_summary = source.active_version

        version = await repository.get_source_version(workspace_id, agent_id, source_id, source_version_id)
        if version is None:
            raise ValueError(f"no such source version {source_version_id}")

        # ADR 0003 rule 2 hash short-circuit: identical sanitized content
        # as the currently-active version skips straight to activation
        # without re-chunking/re-embedding.
        already_current = (
            active_summary is not None and version.content_sha256 == active_summary.content_sha256
        )
        if already_current:
            # "skip re-embedding", never "serve nothing": retrieval (§4)
            # joins knowledge_chunks on the ACTIVE version id, so the new
            # version needs its own chunk rows even when their content is
            # byte-identical to the version it's replacing.
            assert expected_previous is not None  # already_current implies active_summary is not None
            await repository.copy_chunks(
                workspace_id,
                agent_id,
                source_id,
                from_version_id=expected_previous,
                to_version_id=source_version_id,
            )
        else:
            chunk_texts = chunker.chunk(version.content, chunk_options)
            if chunk_texts:
                embeddings = await embedding_provider.embed(chunk_texts)
                await repository.stage_chunks(
                    source_version_id,
                    [
                        (ordinal, text, embedding)
                        for ordinal, (text, embedding) in enumerate(zip(chunk_texts, embeddings))
                    ],
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    source_id=source_id,
                )

        activated = await repository.activate_version(
            workspace_id,
            source_id,
            source_version_id,
            expected_previous=expected_previous,
            actor_user_id=actor_user_id,
            request_id=request_id,
            job_id=job_id,
            lease_owner=lease_owner,
        )
        if not activated:
            await repository.mark_job_failed(
                job_id,
                error=translate(IngestionFailureKind.ACTIVATION_LOST, request_id),
                failure_kind=IngestionFailureKind.ACTIVATION_LOST,
                actor_user_id=actor_user_id,
                request_id=request_id,
                lease_owner=lease_owner,
            )
    except Exception as exc:  # noqa: BLE001 - every pipeline-stage failure marks the job failed
        # Deliberately `Exception`, not `BaseException`: `asyncio.CancelledError`
        # (raised into this coroutine by the worker when its heartbeat
        # detects a lost lease, §11.2 step 2) must propagate PAST this
        # catch so nothing here writes anything further — "the worker
        # abandons the job without writing anything further" falls out of
        # ordinary cancellation semantics rather than a special case.
        logger.exception(
            "ingestion job %s failed (%s)",
            job_id,
            type(exc).__name__,
            extra={"request_id": request_id},
        )
        await repository.mark_job_failed(
            job_id,
            error=translate(exc, request_id),
            failure_kind=classify(exc),
            actor_user_id=actor_user_id,
            request_id=request_id,
            lease_owner=lease_owner,
        )
