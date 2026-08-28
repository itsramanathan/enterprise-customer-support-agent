"""Durable job execution (TASK-0010, `docs/specs/phase2-contracts.md`
§11.1, ADR 0038): `ingestion_jobs` gains kind/requester/lease/attempt/
supersession/failure columns, `status` widens to include `superseded`,
`source_version_id` becomes nullable (a `source_sync`/`agent_sync` row is
enqueued per *source* before any snapshot version exists — TASK-0015),
and `knowledge_sources` gains the two columns `sync_due` (§11.4) reads.

**`max_attempts`'s backfill IS its column default.** Rather than a
separate `UPDATE` statement, `max_attempts INT NOT NULL DEFAULT
<INGESTION_JOB_MAX_ATTEMPTS_BACKFILL>` backfills every existing row via
Postgres's own `ADD COLUMN ... DEFAULT` semantics (which populates
existing rows with the default, not just future inserts) in the same
statement that adds the column — no window where a row exists with a
NULL `max_attempts` a NOT NULL constraint would otherwise reject.
`INGESTION_JOB_MAX_ATTEMPTS_BACKFILL` below is pinned equal to
`Settings.knowledge_job_max_attempts`'s default by
`tests/api/test_config_defaults_drift.py` (same shape as
`test_embedding_dimensions_drift.py` for migration 0007's `vector(N)`
literal) — a migration cannot import app code (migration 0004's
docstring: schema is downstream of nothing in `src/`), so this is
necessarily a second literal, not a shared import.

**Status CHECK widened, not replaced with an enum.** `ingestion_jobs_
status_check` (0006's `CREATE TABLE` implicit constraint name) is dropped
and re-added with `superseded` in the allowed set — this table carries no
immutability trigger (0006's docstring: a job progresses in place), so
only the CHECK constrains its values.

**`source_version_id` nullable + a companion CHECK, not two columns.**
`CHECK (kind <> 'train' OR source_version_id IS NOT NULL)` keeps the
existing FK (`ON DELETE CASCADE`) and column identity; only the `NOT
NULL` is dropped. A `train` row always names its version; a
`source_sync`/`agent_sync` row does not yet have one at enqueue time.

**Partial unique index `ux_ingestion_jobs_one_open_per_source`** is the
one-open-job-per-source key both supersession (`create_ingestion_job`)
and idempotent enqueue (`enqueue_due_source_syncs`'s `ON CONFLICT`) rely
on — a second `queued`/`running` row for the same source cannot exist
regardless of which code path tries to insert one.

**`downgrade()` is real, not a no-op**, per this task's own review
recipe ("alembic downgrade 0007 -> run RED -> upgrade head"). It drops
the partial index and every column added here, and restores the two
0006 CHECKs and `source_version_id`'s `NOT NULL` — the latter can raise
`NotNullViolation` if any `source_sync`/`agent_sync` row without a
version exists at downgrade time; that is a real state a downgrade
cannot silently paper over (a `source_sync` row has no version to fill
the column with), so it is left to fail loudly rather than deleting rows
or inventing a placeholder version, and is documented here as the one
condition under which this downgrade cannot run.

**In-task revision (2026-08-28, after group (b) review, contracts §11.1):
`queue TEXT NOT NULL DEFAULT 'default' CHECK (queue <> '')`.** A live
compose `worker` was found consuming the infra suite's fixture jobs from
the shared compose database mid-review — the standard fix for a
multi-consumer job table is a queue column: a worker (and, later, the
parse pool / crawl workers) claims only from its own configured queue,
and infra tests use a per-test queue name so a live worker can never
race them again. `0008` had passed no gate and existed only on this
task's own compose database when this was found, so it is edited in
place (downgrade -> edit -> upgrade, MANIFEST hash re-pinned in the same
commit) rather than minting a new revision, which the plan's ownership
table already reserves for TASK-0011. The one-open-job-per-source
partial unique index stays queue-agnostic — see `api/repository.py`'s
`create_ingestion_job` docstring for why (a product invariant, not an
oversight): at most one open job per source, across every queue.

`migrations/versions/0001`-`0007` are applied and immutable (INV-DB-0001)
— nothing here touches them.

Revision ID: 0008
Revises: 0007
Create Date: 2026-08-28
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Pinned equal to Settings.knowledge_job_max_attempts's default by
# tests/api/test_config_defaults_drift.py — see module docstring.
INGESTION_JOB_MAX_ATTEMPTS_BACKFILL = 3


def upgrade() -> None:
    # --- ingestion_jobs: kind, requester identity, correlation id --------
    op.execute(
        "ALTER TABLE ingestion_jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'train' "
        "CHECK (kind IN ('train', 'source_sync', 'agent_sync'))"
    )
    op.execute(
        "ALTER TABLE ingestion_jobs ADD COLUMN requested_by UUID NULL REFERENCES users (id)"
    )
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN request_id TEXT NULL")

    # --- attempt / lease / supersession / failure / progress --------------
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN attempt INT NOT NULL DEFAULT 1 CHECK (attempt >= 1)")
    op.execute(
        f"ALTER TABLE ingestion_jobs ADD COLUMN max_attempts INT NOT NULL "
        f"DEFAULT {INGESTION_JOB_MAX_ATTEMPTS_BACKFILL} CHECK (max_attempts >= 1)"
    )
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN lease_owner TEXT NULL")
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN lease_expires_at TIMESTAMPTZ NULL")
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN heartbeat_at TIMESTAMPTZ NULL")
    op.execute(
        "ALTER TABLE ingestion_jobs ADD COLUMN superseded_by UUID NULL REFERENCES ingestion_jobs (id)"
    )
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN failure_kind TEXT NULL")
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN progress JSONB NOT NULL DEFAULT '{}'::jsonb")
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN cancel_requested_at TIMESTAMPTZ NULL")
    op.execute("ALTER TABLE ingestion_jobs ADD COLUMN inject_failure BOOLEAN NOT NULL DEFAULT false")

    # --- queue: a job belongs to exactly one queue (in-task revision) -----
    op.execute(
        "ALTER TABLE ingestion_jobs ADD COLUMN queue TEXT NOT NULL DEFAULT 'default' CHECK (queue <> '')"
    )

    # --- status CHECK widens to include 'superseded' (terminal) ----------
    op.execute("ALTER TABLE ingestion_jobs DROP CONSTRAINT ingestion_jobs_status_check")
    op.execute(
        "ALTER TABLE ingestion_jobs ADD CONSTRAINT ingestion_jobs_status_check "
        "CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'superseded'))"
    )

    # --- source_version_id becomes nullable for sync kinds ----------------
    op.execute("ALTER TABLE ingestion_jobs ALTER COLUMN source_version_id DROP NOT NULL")
    op.execute(
        "ALTER TABLE ingestion_jobs ADD CONSTRAINT ck_ingestion_jobs_train_has_version "
        "CHECK (kind <> 'train' OR source_version_id IS NOT NULL)"
    )

    # --- one open job per source, regardless of enqueue path --------------
    op.execute(
        "CREATE UNIQUE INDEX ux_ingestion_jobs_one_open_per_source "
        "ON ingestion_jobs (source_id) WHERE status IN ('queued', 'running')"
    )

    # --- knowledge_sources: schedule columns sync_due (§11.4) reads -------
    op.execute("ALTER TABLE knowledge_sources ADD COLUMN next_sync_at TIMESTAMPTZ NULL")
    op.execute(
        "ALTER TABLE knowledge_sources ADD COLUMN schedule_enabled BOOLEAN NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE knowledge_sources DROP COLUMN schedule_enabled")
    op.execute("ALTER TABLE knowledge_sources DROP COLUMN next_sync_at")

    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN queue")

    op.execute("DROP INDEX IF EXISTS ux_ingestion_jobs_one_open_per_source")

    # NotNullViolation here means a source_sync/agent_sync row without a
    # version exists — see module docstring: this downgrade cannot invent
    # a version for it and does not delete rows, so it fails loudly.
    op.execute(
        "ALTER TABLE ingestion_jobs DROP CONSTRAINT ck_ingestion_jobs_train_has_version"
    )
    op.execute("ALTER TABLE ingestion_jobs ALTER COLUMN source_version_id SET NOT NULL")

    op.execute("ALTER TABLE ingestion_jobs DROP CONSTRAINT ingestion_jobs_status_check")
    op.execute(
        "ALTER TABLE ingestion_jobs ADD CONSTRAINT ingestion_jobs_status_check "
        "CHECK (status IN ('queued', 'running', 'succeeded', 'failed'))"
    )

    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN inject_failure")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN cancel_requested_at")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN progress")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN failure_kind")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN superseded_by")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN heartbeat_at")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN lease_expires_at")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN lease_owner")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN max_attempts")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN attempt")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN request_id")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN requested_by")
    op.execute("ALTER TABLE ingestion_jobs DROP COLUMN kind")
