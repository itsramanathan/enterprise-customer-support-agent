"""Secure file processing scan metadata (TASK-0012, `docs/specs/
phase2-contracts.md` §13, ADR 0041): `knowledge_source_versions` gains two
more NULLABLE columns (`scan_signature_version`, `scanned_at`) joining
`scan_status`/`scan_engine` (migration 0009) as the four mutable scan
columns of a version; `ingestion_jobs.kind` widens to include `'rescan'`
plus a new CHECK tying a `rescan` row to a named `source_version_id`, the
same shape `0008`'s `ck_ingestion_jobs_train_has_version` already uses for
`train`; and the immutability trigger gains a one-shot allowance so a
file version's `content`/`content_sha256` can be written exactly once by
the worker's parse stage.

**Why a one-shot, not a fifth frozen-column exemption (ADR 0041 §2.1).**
`0006`/`0009`'s trigger freezes `content`/`content_sha256` unconditionally
for every version — the right rule for `text`/`qa` sources (content is
supplied at creation, "edit = new version") and for a `file` version
BEFORE its train job has parsed it. But TASK-0011 left every `file`
version's `content` at `''` (upload never parses — §12.3 step 5), and
TASK-0012's train stage must write the extracted, sanitized text into
that SAME row once parsing succeeds (ADR 0041 §2.1: "a train job names
one `source_version_id` ... a re-claim after a lost lease must converge
on the same row"). Simply removing `content`/`content_sha256` from the
frozen list would let ANY caller rewrite them at any time, defeating the
"immutable once written" invariant `text`/`qa` versions still need. The
fix is a conditional exemption: the trigger allows a change to
`content`/`content_sha256` ONLY when both change together, AND
`OLD.content = ''` (nothing has been written yet), AND `NEW.content <>
''` (something real is being written), AND `OLD.blob_id IS NOT NULL`
(only a `file` version has a blob — `text`/`qa` versions have
`blob_id IS NULL` and can never satisfy this branch, so they stay frozen
exactly as before), AND `OLD.status = 'staged'` (a version past `staged`
is never eligible), with the status column itself unchanged across the
write (`NEW.status IS NOT DISTINCT FROM OLD.status` — this write is not a
status transition, it runs entirely inside the `staged` state; the
existing status-transition block below is untouched). Once `content` is
non-empty, `OLD.content = ''` is false forever after, so a second attempt
to change it (by any caller) falls through to the unconditional rejection
— genuinely "once". The one repository method that performs this write,
`record_parse_result` (`api/repository.py`), makes it a lease-guarded
compare-and-set on the SAME predicate (`content = '' AND status =
'staged' AND blob_id IS NOT NULL`) so the trigger's allowance and the
application-level CAS never disagree about when the one shot is spent.

**`scan_signature_version`/`scanned_at` join `scan_status`/`scan_engine`
outside the frozen list**, exactly as `0009`'s docstring already
anticipated ("TASK-0012's rescan job rewrites them on an existing
version") — a `rescan` job (13.5) rewrites all four together, and this
migration's replaced trigger function does not mention them in either the
frozen-column list or the one-shot branch, so they were never frozen and
need no special-casing here.

**`ingestion_jobs.kind` widens; `ck_ingestion_jobs_rescan_has_version`
mirrors `0008`'s `ck_ingestion_jobs_train_has_version`.** `0009`'s
`ingestion_jobs_kind_check` (`'train', 'source_sync', 'agent_sync',
'blob_reconcile'`) is dropped and re-added with `'rescan'`. A `rescan`
row always names both `source_id` (unaffected by this revision) AND
`source_version_id` (13.1: "a rescan row always names its source AND
version, like train") — `ck_ingestion_jobs_rescan_has_version CHECK
(kind <> 'rescan' OR source_version_id IS NOT NULL)` is an ADDITIONAL,
independent CHECK, not a replacement of `0008`'s own train-version CHECK
or `0009`'s reconcile-source CHECK.

**`0008`'s kind-blind `ux_ingestion_jobs_one_open_per_source` index is
left alone, on purpose (13.1).** It is `ON (source_id) WHERE status IN
('queued', 'running')` — no `kind` column in its predicate — so an open
`train` row and an open `rescan` row on the same source are mutually
exclusive BY CONSTRUCTION, with no new index needed here. 13.5's route
(group (d), out of this migration's scope) answers `409` rather than
superseding when the open row names the other kind; `create_ingestion_job`/
`enqueue_rescan_job` (`api/repository.py`) implement that kind-aware
supersession/conflict logic in Python, against this same index.

**`downgrade()` is real.** Review recipe: `alembic downgrade 0009 ->
RED -> upgrade head`. It restores `0009`'s trigger function body
VERBATIM (dropping the one-shot branch and the two new columns from the
frozen-column list — they don't exist post-downgrade anyway), drops the
two new columns and `ck_ingestion_jobs_rescan_has_version`, and restores
`0009`'s 4-value `kind` CHECK. Exactly like `0009`'s own downgrade of
`ingestion_jobs_kind_check` against `0008`, `NotNullViolation`-shaped
failure modes don't apply here (no column is going non-nullable), but a
`rescan` row committed in the database at downgrade time WOULD make the
`kind` CHECK restoration raise `CheckViolationError` — same "left to fail
loudly rather than deleting rows" precedent `0009`'s own docstring
records; this task's own tests delete every `rescan` row they create (in
a `finally`) before the round-trip proof runs, per the ordering trap this
task's dispatch names explicitly.

`migrations/versions/0001`-`0009` are applied and immutable
(INV-DB-0001) — nothing here touches them.

Revision ID: 0010
Revises: 0009
Create Date: 2026-08-29
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- knowledge_source_versions: two more scan columns ------------------
    op.execute("ALTER TABLE knowledge_source_versions ADD COLUMN scan_signature_version TEXT NULL")
    op.execute("ALTER TABLE knowledge_source_versions ADD COLUMN scanned_at TIMESTAMPTZ NULL")

    # --- ingestion_jobs: kind widens to include 'rescan' --------------------
    op.execute("ALTER TABLE ingestion_jobs DROP CONSTRAINT ingestion_jobs_kind_check")
    op.execute(
        "ALTER TABLE ingestion_jobs ADD CONSTRAINT ingestion_jobs_kind_check "
        "CHECK (kind IN ('train', 'source_sync', 'agent_sync', 'blob_reconcile', 'rescan'))"
    )
    op.execute(
        "ALTER TABLE ingestion_jobs ADD CONSTRAINT ck_ingestion_jobs_rescan_has_version "
        "CHECK (kind <> 'rescan' OR source_version_id IS NOT NULL)"
    )

    # --- immutability trigger: one-shot content/content_sha256 allowance ---
    # See module docstring for the full "why a one-shot" reasoning. The
    # frozen-column list and the status-transition block below are
    # UNCHANGED from 0009 except that content/content_sha256 move out of
    # the unconditional frozen-column IF and into their own conditional
    # check.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION knowledge_source_versions_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
                OR NEW.source_id IS DISTINCT FROM OLD.source_id
                OR NEW.version IS DISTINCT FROM OLD.version
                OR NEW.qa IS DISTINCT FROM OLD.qa
                OR NEW.created_by IS DISTINCT FROM OLD.created_by
                OR NEW.created_at IS DISTINCT FROM OLD.created_at
                OR NEW.file_name IS DISTINCT FROM OLD.file_name
                OR NEW.mime_type IS DISTINCT FROM OLD.mime_type
                OR NEW.byte_size IS DISTINCT FROM OLD.byte_size
                OR NEW.blob_id IS DISTINCT FROM OLD.blob_id
                OR NEW.blob_sha256 IS DISTINCT FROM OLD.blob_sha256
            THEN
                RAISE EXCEPTION
                    'knowledge_source_versions: non-status columns are immutable (id=%, spec phase2-contracts.md §1/§12)',
                    OLD.id
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;

            IF NEW.content IS DISTINCT FROM OLD.content
                OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
            THEN
                -- TASK-0012 (§13.1/§13.2, ADR 0041 §2.1): the ONE-SHOT
                -- allowance — content/content_sha256 may change together,
                -- exactly once, from empty to non-empty, only on a
                -- staged file version, with status held fixed across the
                -- write.
                IF NOT (
                    NEW.content IS DISTINCT FROM OLD.content
                    AND NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
                    AND OLD.content = ''
                    AND NEW.content <> ''
                    AND OLD.blob_id IS NOT NULL
                    AND OLD.status = 'staged'
                    AND NEW.status IS NOT DISTINCT FROM OLD.status
                ) THEN
                    RAISE EXCEPTION
                        'knowledge_source_versions: non-status columns are immutable (id=%, spec phase2-contracts.md §1/§12/§13)',
                        OLD.id
                        USING ERRCODE = 'integrity_constraint_violation';
                END IF;
            END IF;

            IF NEW.status IS DISTINCT FROM OLD.status THEN
                IF NOT (
                    (OLD.status = 'staged' AND NEW.status IN ('active', 'failed'))
                    OR (OLD.status = 'active' AND NEW.status = 'superseded')
                ) THEN
                    RAISE EXCEPTION
                        'knowledge_source_versions: illegal status transition % -> % (id=%, spec phase2-contracts.md §1/§2)',
                        OLD.status, NEW.status, OLD.id
                        USING ERRCODE = 'integrity_constraint_violation';
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )


def downgrade() -> None:
    # Restore the 0009 trigger function body verbatim (no one-shot branch).
    op.execute(
        """
        CREATE OR REPLACE FUNCTION knowledge_source_versions_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
                OR NEW.source_id IS DISTINCT FROM OLD.source_id
                OR NEW.version IS DISTINCT FROM OLD.version
                OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
                OR NEW.content IS DISTINCT FROM OLD.content
                OR NEW.qa IS DISTINCT FROM OLD.qa
                OR NEW.created_by IS DISTINCT FROM OLD.created_by
                OR NEW.created_at IS DISTINCT FROM OLD.created_at
                OR NEW.file_name IS DISTINCT FROM OLD.file_name
                OR NEW.mime_type IS DISTINCT FROM OLD.mime_type
                OR NEW.byte_size IS DISTINCT FROM OLD.byte_size
                OR NEW.blob_id IS DISTINCT FROM OLD.blob_id
                OR NEW.blob_sha256 IS DISTINCT FROM OLD.blob_sha256
            THEN
                RAISE EXCEPTION
                    'knowledge_source_versions: non-status columns are immutable (id=%, spec phase2-contracts.md §1/§12)',
                    OLD.id
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;

            IF NEW.status IS DISTINCT FROM OLD.status THEN
                IF NOT (
                    (OLD.status = 'staged' AND NEW.status IN ('active', 'failed'))
                    OR (OLD.status = 'active' AND NEW.status = 'superseded')
                ) THEN
                    RAISE EXCEPTION
                        'knowledge_source_versions: illegal status transition % -> % (id=%, spec phase2-contracts.md §1/§2)',
                        OLD.status, NEW.status, OLD.id
                        USING ERRCODE = 'integrity_constraint_violation';
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )

    op.execute("ALTER TABLE ingestion_jobs DROP CONSTRAINT ck_ingestion_jobs_rescan_has_version")
    op.execute("ALTER TABLE ingestion_jobs DROP CONSTRAINT ingestion_jobs_kind_check")
    # CheckViolationError here means a 'rescan' row exists — see module
    # docstring: this downgrade cannot invent a prior kind for it and does
    # not delete rows, so it fails loudly, same precedent as 0009's own
    # kind-check downgrade.
    op.execute(
        "ALTER TABLE ingestion_jobs ADD CONSTRAINT ingestion_jobs_kind_check "
        "CHECK (kind IN ('train', 'source_sync', 'agent_sync', 'blob_reconcile'))"
    )

    op.execute("ALTER TABLE knowledge_source_versions DROP COLUMN scanned_at")
    op.execute("ALTER TABLE knowledge_source_versions DROP COLUMN scan_signature_version")
