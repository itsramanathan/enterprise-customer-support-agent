"""`python -m enterprise_support_agent.knowledge.sync_due` — TASK-0010
group (c) (`docs/specs/phase2-contracts.md` §11.4, ADR 0038). Enqueues one
`kind='source_sync'` queued `ingestion_jobs` row per due
`knowledge_sources` row and exits. Imports NO stage code
(`ingestion_pipeline`, `ingestion_runner`, any `embedding_*`/`chunking_*`
module) — a bug anywhere in the pipeline's actual execution can never
affect whether a due source gets enqueued, since this module never
imports the code that would run it.

`enqueue_due(...)` is the one enqueue call site both this CLI and the
compose `scheduler` service (`sync_scheduler.py`) use — imported there
rather than duplicated, so there is exactly one place that decides how a
scheduler process turns "what's due" into a queued row.

TASK-0015 (§15.7) changed WHICH rows are due, and changed nothing here.
The due set is `next_sync_at <= now AND schedule_enabled AND source_type
= 'url' AND disabled_at IS NULL`, and all four predicates live in
`repository.enqueue_due_source_syncs`' single statement. In particular
`source_type = 'url'` — the mechanism that makes §15.7's "files are never
re-synced" true — is deliberately NOT a filter this module applies to the
repository's answer: a caller-side filter would leave the rows enqueued
for anything that called the repository directly, and would put the same
rule in two places. `rescan` (§13.5) remains the only scheduled file job.
Proof: `tests/api/test_sync_backoff_and_due_set.py::
test_due_set_excludes_file_sources`.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import asyncpg

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.logging_config import configure_logging
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository
from enterprise_support_agent.api.seed import SYSTEM_USER_ID

__all__ = ["enqueue_due", "main"]


async def enqueue_due(settings: Settings, *, now: datetime) -> int:
    """Opens its own short-lived pool (this process runs once and exits —
    there is no lifespan to hold a long-lived pool open, same reasoning as
    `ingestion_worker.py`'s `_amain`), enqueues the due set into
    `settings.knowledge_job_queue` with `requested_by=SYSTEM_USER_ID`
    (§11.1's "System actor for scheduler-enqueued rows" — the seeded,
    zero-membership system user, never `NULL`), and returns the number of
    rows actually inserted."""
    pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=settings.database_pool_min_size,
        max_size=settings.database_pool_max_size,
    )
    try:
        repository = AsyncpgWorkspaceAgentRepository(pool=pool)
        return await repository.enqueue_due_source_syncs(
            now=now,
            max_attempts=settings.knowledge_job_max_attempts,
            queue=settings.knowledge_job_queue,
            requested_by=SYSTEM_USER_ID,
        )
    finally:
        await pool.close()


def main(argv: list[str] | None = None) -> int:
    """`argv` is accepted (and ignored) only so tests can call this
    in-process the same shape a CLI entry point normally takes; this
    command has no flags of its own."""
    configure_logging()
    settings = Settings()
    count = asyncio.run(enqueue_due(settings, now=datetime.now(timezone.utc)))
    print(f"enqueued {count} source_sync job(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
