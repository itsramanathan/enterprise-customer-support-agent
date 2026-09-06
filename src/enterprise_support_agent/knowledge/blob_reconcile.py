"""`python -m enterprise_support_agent.knowledge.blob_reconcile` —
TASK-0011 (`docs/specs/phase2-contracts.md` §12.4, ADR 0039 decision 4).
Enqueues one `kind='blob_reconcile'` queued `ingestion_jobs` row (or
no-ops if one is already open) and exits. Imports NO stage code
(`ingestion_pipeline`, `ingestion_runner`, `ingestion_worker`,
`blob_reconciler`, any `embedding_*`/`chunking_*` module) — same
discipline `knowledge/sync_due.py` already follows for the identical
reason: a bug anywhere in the reconciler's actual execution can never
affect whether a reconcile gets enqueued, since this module never
imports the code that would run it.

`enqueue_blob_reconcile(...)` is the ONE enqueue call site both this CLI
and the compose `scheduler` service (`sync_scheduler.py`) use — mirrors
`sync_due.py::enqueue_due`'s own "imported rather than duplicated"
shape.
"""
from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import datetime, timezone

import asyncpg

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.api.seed import SYSTEM_USER_ID

__all__ = ["enqueue_blob_reconcile", "main"]


async def enqueue_blob_reconcile(
    settings: Settings, *, now: datetime, workspace_id: uuid.UUID | None
) -> uuid.UUID | None:
    """Opens its own short-lived pool (this process runs once and exits —
    same reasoning as `sync_due.py::enqueue_due`'s own docstring),
    enqueues at most one open `blob_reconcile` row into
    `settings.knowledge_blob_reconcile_queue` with
    `requested_by=SYSTEM_USER_ID` (the seeded, zero-membership system
    user — §12.4's "as the seeded system user"), and returns the new
    job's id, or `None` when one was already open. `now` is accepted for
    parity with `enqueue_due`'s own signature (this call has no due-time
    predicate of its own — the reconcile job's "is it time yet" gate is
    entirely the caller's interval, §12.4/§12.8's
    `KNOWLEDGE_BLOB_RECONCILE_INTERVAL_SECONDS`), and is otherwise
    unused.

    `workspace_id` is REQUIRED, no default (TASK-0011 (g) fix, EXP-0012
    class): threaded straight through to
    `WorkspaceAgentRepository.enqueue_blob_reconcile`'s own required
    keyword — `None` means a genuine every-workspace sweep (the compose
    `scheduler` service's own production call, `sync_scheduler.py`), a
    concrete id scopes the enqueued job so a claiming worker's dispatch
    only ever reconciles that one workspace. A caller that forgot to
    decide gets an immediate `TypeError`, never a silently-unscoped
    sweep."""
    del now  # no due-time predicate of its own; kept for signature parity
    pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
    )
    try:
        repository = AsyncpgWorkspaceAgentRepository(pool=pool)
        return await repository.enqueue_blob_reconcile(
            requested_by=SYSTEM_USER_ID,
            queue=settings.knowledge_blob_reconcile_queue,
            max_attempts=settings.knowledge_job_max_attempts,
            workspace_id=workspace_id,
        )
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    """Accepts one optional flag, `--workspace <uuid>` (TASK-0011 (g)
    fix): omitted (the compose `scheduler` service's own invocation, and
    every prior call to this CLI) means a genuine every-workspace sweep,
    same as passing `workspace_id=None` directly. An operator can pass a
    concrete workspace id to enqueue a job scoped to just that workspace
    — e.g. to reconcile one workspace's blobs without ever touching any
    other workspace's rows, the exact isolation this fix exists for."""
    parser = argparse.ArgumentParser(prog="blob_reconcile")
    parser.add_argument(
        "--workspace",
        type=uuid.UUID,
        default=None,
        help="Scope the enqueued reconcile job to this workspace only (default: every workspace).",
    )
    args = parser.parse_args(argv)

    configure_logging()
    settings = Settings()
    job_id = asyncio.run(
        enqueue_blob_reconcile(settings, now=datetime.now(timezone.utc), workspace_id=args.workspace)
    )
    if job_id is None:
        print("already queued")
    else:
        print(str(job_id))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
