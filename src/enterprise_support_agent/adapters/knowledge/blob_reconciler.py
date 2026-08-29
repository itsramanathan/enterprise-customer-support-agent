"""Reconciler stages (TASK-0011, `docs/specs/phase2-contracts.md` §12.4,
ADR 0039 decision 4). `run_blob_reconcile` is the pure stage logic
dispatched by `adapters/knowledge/ingestion_pipeline.py::run_claimed_job`
for `kind='blob_reconcile'` — this module never touches `ingestion_jobs`
itself (the job-success/failure write is the pipeline's job, same
separation `run_claimed_job` already keeps between "run the stage" and
"record the outcome").

Two idempotent, per-row-transactional stages, run in order:

1. **Release stale reservations.** For every `reserved`/`written`
   `knowledge_blobs` row older than `orphan_age_seconds`
   (`list_stale_unfinalized_blobs` already applies the age filter, so a
   row younger than that is never even a candidate — an in-flight
   upload's reservation and temp object are untouched by construction,
   not by a second check here): delete the temp object AND the final-key
   object (a crash between a finalize's rename and its commit can leave
   the object under either key), then transition the row via
   `mark_blob_deleted_and_release`, which RE-CHECKS state under its own
   row lock before writing — the object deletes happen first specifically
   so a re-run after a lost lease/crash treats an already-missing object
   as already-deleted (`delete` of a missing key is success), converging
   either way.
2. **Orphan missing finalized objects.** For every `finalized` row,
   keyset-paginated: `stat` the final key; if absent, mark it `orphaned`.
   A `finalized` object is never deleted by this stage (ADR 0039 decision
   1: "no transition out of `orphaned` or `deleted` in this phase" and
   "the reconciler never deletes a finalized object").

Both stages tolerate a row that already changed state between the list
read and the mark write (a concurrent finalize, a second reconciler run)
by treating the repository's `False` return as "already handled", never
an error — the counts below only increment on an ACTUAL transition.

Counts are tracked PER WORKSPACE (contracts §12.4, in-task revision
2026-08-28: "one row per touched workspace ... `audit_events.workspace_id`
is `NOT NULL`; a reconcile spans workspaces"), since a single reconcile
run's stale/finalized candidate sets are never scoped to one workspace —
`run_claimed_job`'s dispatch writes one `knowledge.blob_reconcile` audit
event per workspace with a nonzero count, none for a workspace nothing
touched.
"""
from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from enterprise_support_agent.domain.knowledge import BlobRow
from enterprise_support_agent.ports.blob_store import BlobStore, temp_key_for

__all__ = ["ReconcileCounts", "RepositoryForReconciler", "run_blob_reconcile"]

logger = logging.getLogger("enterprise_support_agent.adapters.knowledge")


@dataclass(frozen=True)
class ReconcileCounts:
    """One workspace's slice of `knowledge.blob_reconcile`'s audit
    `after` (contracts §12.4/§12.9). `released`/`deleted` are always
    equal in this implementation — `mark_blob_deleted_and_release`
    performs both the reservation release and the state-to-`deleted`
    transition as ONE atomic write per row (there is no repository path
    that releases a reservation without also marking the row `deleted`,
    or vice versa) — kept as two separate fields anyway because that is
    the literal shape §12.4/the risk surface's evidence claims specify
    for the audit event, not because they can diverge."""

    released: int
    deleted: int
    orphaned: int

    def as_dict(self) -> dict[str, object]:
        return {"released": self.released, "deleted": self.deleted, "orphaned": self.orphaned}

    def is_empty(self) -> bool:
        return self.released == 0 and self.deleted == 0 and self.orphaned == 0


class RepositoryForReconciler(Protocol):
    """The narrow, structural subset of `api.repository.
    WorkspaceAgentRepository` this module depends on — same discipline
    `ingestion_pipeline.py`'s own `_RepositoryForPipeline` already uses."""

    async def list_stale_unfinalized_blobs(
        self, *, older_than_seconds: int, limit: int, now: datetime, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]: ...

    async def list_finalized_blobs(
        self, *, limit: int, after_id: uuid.UUID | None, workspace_id: uuid.UUID | None
    ) -> list[BlobRow]: ...

    async def mark_blob_deleted_and_release(self, blob_id: uuid.UUID) -> bool: ...

    async def mark_blob_orphaned(self, blob_id: uuid.UUID) -> bool: ...


async def run_blob_reconcile(
    repository: RepositoryForReconciler,
    store: BlobStore,
    *,
    orphan_age_seconds: int,
    batch_limit: int,
    now: datetime,
    workspace_id: uuid.UUID | None,
) -> dict[uuid.UUID, ReconcileCounts]:
    """Runs both reconciler stages once and returns the counts of rows
    actually transitioned, keyed by `workspace_id` — the returned mapping
    can still hold more than one entry (§12.4's in-task revision,
    2026-08-28, makes the audit event per-workspace rather than one
    aggregate), but `workspace_id` (REQUIRED, no default — same "no
    literal limits" discipline as `orphan_age_seconds`/`batch_limit`/
    `now`) now bounds WHICH workspaces' rows this run is even allowed to
    look at: `None` sweeps every workspace (the pipeline dispatch's own
    case, `ingestion_pipeline.py` — a reconcile job genuinely spans
    workspaces in production), a concrete id scopes both stages to just
    that workspace's rows.

    TASK-0011 (g) fix (EXP-0012 class): before this parameter existed, a
    scan-every-workspace run driven by a test's own `tmp_path`-backed
    `BlobStore` (which has no view of any OTHER workspace's REAL objects
    on disk) would mark a completely unrelated, genuine finalized row in
    a SHARED dev database `orphaned` just because that row's real object
    was never written to THIS run's local store — destructive and
    cross-tenant, purely as a side effect of two processes (a test, and
    whatever actually owns that other workspace's data) sharing a
    database. Only workspaces with at least one actual transition appear
    in the returned mapping (`ReconcileCounts.is_empty()` is never a
    value here).

    `now` (TASK-0011 (c) fix, 2026-08-29, EXP-0012 class): threaded
    straight through to `list_stale_unfinalized_blobs` rather than left
    for that method's SQL to read via Postgres's own `now()` — a test
    exercising "stale after `orphan_age_seconds`" now creates a FRESH row
    and passes `now = created_at + orphan_age_seconds + 1` instead of
    backdating the row's `created_at` itself. A backdated row was
    indistinguishable from a genuinely stale row to any OTHER process
    reading real wall-clock time against the same table — including a
    live compose reconciler worker sharing the dev database, which would
    race the test's own fixture row and reconcile it out from under the
    test (the flakiness class this fix closes, not a timing coincidence)."""
    released: dict[uuid.UUID, int] = defaultdict(int)
    deleted: dict[uuid.UUID, int] = defaultdict(int)
    orphaned: dict[uuid.UUID, int] = defaultdict(int)

    stale = await repository.list_stale_unfinalized_blobs(
        older_than_seconds=orphan_age_seconds, limit=batch_limit, now=now, workspace_id=workspace_id
    )
    for blob in stale:
        # Delete the objects BEFORE flipping the row's state: a crash or
        # lost lease between here and the write below leaves the row
        # still reserved|written with no object, which the next run's
        # `delete` calls treat as already-gone (idempotent) and whose
        # `mark_blob_deleted_and_release` re-check still transitions it.
        await store.delete(temp_key_for(blob.key))
        await store.delete(blob.key)
        transitioned = await repository.mark_blob_deleted_and_release(blob.id)
        if transitioned:
            released[blob.workspace_id] += 1
            deleted[blob.workspace_id] += 1
        else:
            logger.info(
                "blob_reconcile: blob %s no longer reserved|written at write time (already handled)",
                blob.id,
            )

    after_id: uuid.UUID | None = None
    while True:
        page = await repository.list_finalized_blobs(
            limit=batch_limit, after_id=after_id, workspace_id=workspace_id
        )
        if not page:
            break
        for blob in page:
            blob_stat = await store.stat(blob.key)
            if blob_stat is None:
                transitioned = await repository.mark_blob_orphaned(blob.id)
                if transitioned:
                    orphaned[blob.workspace_id] += 1
                else:
                    logger.info(
                        "blob_reconcile: blob %s no longer finalized at write time (already handled)",
                        blob.id,
                    )
        after_id = page[-1].id
        if len(page) < batch_limit:
            break

    workspace_ids = set(released) | set(deleted) | set(orphaned)
    return {
        workspace_id: ReconcileCounts(
            released=released[workspace_id], deleted=deleted[workspace_id], orphaned=orphaned[workspace_id]
        )
        for workspace_id in workspace_ids
    }
