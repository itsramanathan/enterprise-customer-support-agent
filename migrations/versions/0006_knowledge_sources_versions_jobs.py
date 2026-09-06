"""Knowledge slice 1 (TASK-0004, `docs/specs/phase2-contracts.md` §1/§7,
ADR 0037): `knowledge_sources`, `knowledge_source_versions`,
`ingestion_jobs`.

**Circular FK, resolved in two steps.** `knowledge_sources.active_version_id`
points at `knowledge_source_versions.id`, and every
`knowledge_source_versions` row points back at its `knowledge_sources` row
via `source_id`. `knowledge_sources` is created first with
`active_version_id` as a plain nullable column (no FK yet — the target
table doesn't exist), then `knowledge_source_versions` is created, then the
FK constraint is added with a separate `ALTER TABLE`. Downgrade drops the
constraint before dropping either table, in the reverse order.

**`knowledge_source_versions` immutability trigger** (§1 "Edit = new
version. ... no existing version row is ever updated", same enforcement
shape as migration 0005's published-config guard, level 1 > level 2 per
AMENDMENT 1): every non-status column is frozen from the moment a row is
written. `status` alone may change, and only along the three transitions
§1/§2 name: `staged -> active`, `active -> superseded`, `staged -> failed`.
This is what makes the §2 activation compare-and-set safe — the trigger
cannot be talked out of the invariant by a future write path that forgets
a `WHERE status = ...` filter.

**`ingestion_jobs`** carries no immutability trigger: §2 describes a job
progressing `queued -> running -> succeeded|failed` in place (the same row
gets `started_at`/`finished_at`/`error` filled in as it runs), so freezing
its columns the way version rows are frozen would contradict the pipeline
this table exists to record.

Tenancy: `knowledge_sources` is directly workspace-scoped
(`workspace_id`, `agent_id`, both FK'd — §5's tenancy convention).
`knowledge_source_versions` and `ingestion_jobs` are NOT directly
workspace-scoped; both carry a `source_id` FK to `knowledge_sources`,
which is (see `tests/invariants/test_persistent_entities_workspace_scoped.py`'s
FK-chain resolution, extended in this same task group to recognize this
indirection rather than exempting these two tables from the invariant).

`migrations/versions/0001`-`0005` are applied and immutable (INV-DB-0001)
— nothing here touches them.

Revision ID: 0006
Revises: 0005
Create Date: 2026-08-27
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_sources (
            id UUID PRIMARY KEY,
            workspace_id UUID NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
            agent_id UUID NOT NULL REFERENCES agents (id) ON DELETE CASCADE,
            source_type TEXT NOT NULL CHECK (source_type IN ('text', 'qa')),
            title TEXT NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200),
            active_version_id UUID NULL,
            disabled_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_knowledge_sources_workspace_id ON knowledge_sources (workspace_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_knowledge_sources_agent_id ON knowledge_sources (agent_id)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_source_versions (
            id UUID PRIMARY KEY,
            source_id UUID NOT NULL REFERENCES knowledge_sources (id) ON DELETE CASCADE,
            version INT NOT NULL CHECK (version >= 1),
            content_sha256 TEXT NOT NULL,
            content TEXT NOT NULL,
            qa JSONB NULL,
            status TEXT NOT NULL CHECK (status IN ('staged', 'active', 'superseded', 'failed')),
            created_by UUID NOT NULL REFERENCES users (id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (source_id, version)
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_knowledge_source_versions_source_id ON knowledge_source_versions (source_id)"
    )

    # Now that knowledge_source_versions exists, close the circular FK.
    op.execute(
        """
        ALTER TABLE knowledge_sources
        ADD CONSTRAINT fk_knowledge_sources_active_version_id
        FOREIGN KEY (active_version_id) REFERENCES knowledge_source_versions (id)
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ingestion_jobs (
            id UUID PRIMARY KEY,
            source_id UUID NOT NULL REFERENCES knowledge_sources (id) ON DELETE CASCADE,
            source_version_id UUID NOT NULL REFERENCES knowledge_source_versions (id) ON DELETE CASCADE,
            status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
            error TEXT NULL,
            started_at TIMESTAMPTZ NULL,
            finished_at TIMESTAMPTZ NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ingestion_jobs_source_id ON ingestion_jobs (source_id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ingestion_jobs_source_version_id ON ingestion_jobs (source_version_id)"
    )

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
            THEN
                RAISE EXCEPTION
                    'knowledge_source_versions: non-status columns are immutable (id=%, spec phase2-contracts.md §1)',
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
    op.execute(
        """
        CREATE TRIGGER trg_knowledge_source_versions_guard
        BEFORE UPDATE ON knowledge_source_versions
        FOR EACH ROW
        EXECUTE FUNCTION knowledge_source_versions_guard()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_knowledge_source_versions_guard ON knowledge_source_versions")
    op.execute("DROP FUNCTION IF EXISTS knowledge_source_versions_guard()")
    op.execute("DROP TABLE IF EXISTS ingestion_jobs")
    op.execute(
        "ALTER TABLE knowledge_sources DROP CONSTRAINT IF EXISTS fk_knowledge_sources_active_version_id"
    )
    op.execute("DROP TABLE IF EXISTS knowledge_source_versions")
    op.execute("DROP TABLE IF EXISTS knowledge_sources")
