"""URL snapshot model (TASK-0015, `docs/specs/phase2-contracts.md` §15.1/
§15.2, ADR 0042): three new tables — `knowledge_pages` (identity),
`knowledge_page_versions` (immutable content, with its OWN guard trigger)
and `knowledge_source_version_pages` (membership) — plus a nullable
`page_version_id` on `knowledge_chunks`, three sync-state columns and a
`crawl_config` column on `knowledge_sources`, and a widened
`source_type` CHECK that finally admits `'url'`.

**Three lifetimes, three tables.** Every knowledge source before this one
is written once and is then inert: text is pasted, a Q&A pair is typed, a
file is uploaded (§12) and parsed (§13). A website is the first source
that CHANGES underneath the system, and the three things that change at
different rates cannot share a row:

- a page's IDENTITY survives every crawl (`knowledge_pages`, `UNIQUE
  (source_id, canonical_url)`);
- a page's CONTENT is a dated, immutable fact
  (`knowledge_page_versions`);
- a crawl is a SET of those facts, not a body
  (`knowledge_source_version_pages`).

A URL `SourceVersion` therefore stores no concatenated content at all —
`knowledge_source_versions.content` stays `''` for a URL version, exactly
as it does for an unparsed file version. What makes a snapshot is
membership.

**`workspace_id`/`agent_id` are denormalised onto `knowledge_pages` on
purpose.** `tests/invariants/test_persistent_entities_workspace_scoped.py`
requires every persistent entity to be tenancy-scoped, and retrieval must
be able to scope a page without a three-table join back to
`knowledge_sources`. `knowledge_page_versions` and
`knowledge_source_version_pages` are scoped indirectly, through their FKs,
which is the same (b) arm of that invariant `knowledge_source_versions`
and `ingestion_jobs` already rely on.

**The membership PRIMARY KEY is a proof, not a nicety** (§15.1). It is the
mechanism that forbids the same page appearing twice in one snapshot;
drawn over `(source_version_id, page_version_id)` and NOT over
`page_version_id` alone, because the same page version appearing in many
snapshots is precisely §15.3's differential reuse — the thing this schema
exists to allow.

**`knowledge_chunks.page_version_id` is NULLABLE and the nullability is
load-bearing** (§15.1). Text, Q&A and file chunks have no page. It carries
no default and no CHECK constraint; a `NOT VALID` check naming it would
make `retrieve()`'s `page_version_id IS NULL` arm — the arm that keeps
every non-URL source retrievable — look optional when it is not.

**`knowledge_page_versions` gets its OWN guard function, not a branch in
`knowledge_source_versions_guard`.** `0009`'s docstring is explicit that
the existing trigger is extended for its own table by `CREATE OR REPLACE
FUNCTION` and never generalised over another table; a page version is not
a source version. It also has NO status column, so unlike
`knowledge_source_versions` there is no legal-transition half and no
`0010`-style one-shot content allowance: EVERY column is frozen after
insert, and a changed page produces a NEW ROW (§15.2).

**The guard fires on UPDATE only, not on DELETE — deliberately.** §15.2's
"a page version row is never deleted, never expired and never
garbage-collected" is a rule about SUPERSESSION: superseding a snapshot
deletes nothing, so a membership row can never dangle and a page version
reused into snapshot N+3 may safely have been created by snapshot N. It
is NOT a rule about tenancy teardown. Deleting a workspace must still
cascade to every row beneath it — `tests/api/conftest.py`'s
`infra_workspace` teardown deletes its throwaway workspace and relies on
that cascade, as does every other infra fixture in the suite — so a
DELETE-forbidding trigger here would break teardown repo-wide and leave
orphaned rows in the shared database. All four new FKs are `ON DELETE
CASCADE` for the same reason, matching `0006`/`0007` house style.

**`knowledge_sources`: three columns added, two deliberately NOT.**
`next_sync_at` and `schedule_enabled` already exist as of `0008` (they
back `sync_due`'s existing query) and re-adding either would be a
migration that cannot run. `0011` adds the three that do not exist:
`last_sync_error text NULL`, `consecutive_sync_failures int NOT NULL
DEFAULT 0` (defaulted rather than nullable so §15.9's backoff arithmetic
increments without a null guard) and `schedule_hours int NOT NULL DEFAULT
24`.

**Two changes §15.1 records as "without them TASK-0015 cannot run at
all"**, neither of which appears in the task's own subtask briefs — both
were found by reading the applied schema at `0010` rather than the plan's
prose:

1. `knowledge_sources_source_type_check` is `IN ('text', 'qa', 'file')`
   as of `0009` and does not admit `'url'`. It is widened here by the same
   DROP CONSTRAINT / ADD CONSTRAINT pattern `0009` itself used, and
   `downgrade()` restores the three-value form exactly. Without this no
   URL source can be inserted and §15.7's `source_type = 'url'` predicate
   can never match a row.
2. `knowledge_sources.crawl_config JSONB NULL` — PERSISTENCE ONLY. Its
   shape is §14.9's, frozen there. A crawl cannot start without its
   `seed_urls`, so the column must exist in this task; route validation
   and CRUD over it remain TASK-0016 (`docs/phase2-remaining-plan.md`
   §8.1). TASK-0015 reads this column and never writes it from a request.

**In-task revision (owner decision relayed 2026-08-30, before this
revision had passed any gate — the same in-place precedent `0008` and
`0009` record in their own docstrings).** `crawl_config` gains the pairing
constraint `ck_knowledge_sources_crawl_config_pairs_with_url`:

```
CHECK ((source_type = 'url') = (crawl_config IS NOT NULL))
```

An **equivalence**, deliberately, not the implication `source_type='url'
-> crawl_config IS NOT NULL`. Both halves earn their keep. Left to right:
"a crawl cannot start without its `seed_urls`" stops being a hope that
TASK-0016's route validates and becomes a fact the database enforces
against every writer, including a hand-run `UPDATE`. Right to left: a
`text` or `file` source carrying crawl settings is a contradiction, and
an unconstrained half would let those accumulate silently on sources that
can never crawl — then be read by whatever later feature decides
`crawl_config IS NOT NULL` is a cheap way to find crawlable sources.

The cost is real and is accepted: **no URL source can be inserted without
a `crawl_config`**, and TASK-0015 never writes that column from a request
(CRUD is TASK-0016's). So every URL source in this task's tests — and in
`.3`/`.4`/`.5`'s — must seed one explicitly. That is the intended shape:
the only writer of a URL source is the TASK-0016 route that validates
§14.9, and until it exists a URL source is a test fixture, which should
have to say what it would crawl.

`downgrade()` drops this constraint FIRST, before the `crawl_config`
column it names.

**`downgrade()` is real.** It drops in reverse, drops the new guard
function and trigger, restores `knowledge_chunks` and `knowledge_sources`
to their `0010` shape exactly, and restores `0009`'s three-value
`source_type` CHECK. `tests/api/test_knowledge_pages_migration.py::
test_downgrade_restores_the_0010_schema_exactly` proves it by comparing a
full catalog snapshot (columns, constraints, indexes, triggers, guard
functions) taken before `upgrade` against one taken after `downgrade`, in
a throwaway database. As with `0009`/`0010`, a `'url'` source committed in
the database at downgrade time WOULD make the CHECK restoration raise
`CheckViolationError` — the same "fail loudly rather than delete rows"
precedent those migrations record.

`migrations/versions/0001`-`0010` are applied and immutable (INV-DB-0001)
— nothing here touches them.

Revision ID: 0011
Revises: 0010
Create Date: 2026-08-30
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- knowledge_pages: IDENTITY, survives every crawl ------------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_pages (
            id UUID PRIMARY KEY,
            workspace_id UUID NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
            agent_id UUID NOT NULL REFERENCES agents (id) ON DELETE CASCADE,
            source_id UUID NOT NULL REFERENCES knowledge_sources (id) ON DELETE CASCADE,
            canonical_url TEXT NOT NULL,
            first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            tombstoned_at TIMESTAMPTZ NULL,
            UNIQUE (source_id, canonical_url)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_knowledge_pages_workspace_agent_source
        ON knowledge_pages (workspace_id, agent_id, source_id)
        """
    )

    # --- knowledge_page_versions: CONTENT, immutable (§15.2) --------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_page_versions (
            id UUID PRIMARY KEY,
            page_id UUID NOT NULL REFERENCES knowledge_pages (id) ON DELETE CASCADE,
            fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            http_status INT NOT NULL,
            content_sha256 TEXT NOT NULL,
            content TEXT NOT NULL,
            byte_size INT NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_knowledge_page_versions_page_content_sha256
        ON knowledge_page_versions (page_id, content_sha256)
        """
    )

    # Its OWN guard function — see the module docstring for why this is not
    # a branch in knowledge_source_versions_guard, and why it fires on
    # UPDATE only.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION knowledge_page_versions_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'knowledge_page_versions: rows are immutable (id=%, spec phase2-contracts.md §15.2)',
                OLD.id
                USING ERRCODE = 'integrity_constraint_violation';
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER knowledge_page_versions_guard
        BEFORE UPDATE ON knowledge_page_versions
        FOR EACH ROW EXECUTE FUNCTION knowledge_page_versions_guard()
        """
    )

    # --- knowledge_source_version_pages: MEMBERSHIP, one snapshot ---------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_source_version_pages (
            source_version_id UUID NOT NULL REFERENCES knowledge_source_versions (id) ON DELETE CASCADE,
            page_version_id UUID NOT NULL REFERENCES knowledge_page_versions (id) ON DELETE CASCADE,
            ordinal INT NOT NULL CHECK (ordinal >= 0),
            PRIMARY KEY (source_version_id, page_version_id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_knowledge_source_version_pages_page_version_id
        ON knowledge_source_version_pages (page_version_id)
        """
    )

    # --- knowledge_chunks.page_version_id: NULLABLE, no default, no check -
    op.execute(
        "ALTER TABLE knowledge_chunks ADD COLUMN page_version_id UUID NULL "
        "REFERENCES knowledge_page_versions (id) ON DELETE CASCADE"
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_source_version_page_version
        ON knowledge_chunks (source_version_id, page_version_id)
        """
    )

    # --- knowledge_sources: sync state, crawl config, widened source_type -
    op.execute("ALTER TABLE knowledge_sources ADD COLUMN last_sync_error TEXT NULL")
    op.execute(
        "ALTER TABLE knowledge_sources ADD COLUMN consecutive_sync_failures INT NOT NULL DEFAULT 0"
    )
    op.execute("ALTER TABLE knowledge_sources ADD COLUMN schedule_hours INT NOT NULL DEFAULT 24")
    op.execute("ALTER TABLE knowledge_sources ADD COLUMN crawl_config JSONB NULL")

    op.execute("ALTER TABLE knowledge_sources DROP CONSTRAINT knowledge_sources_source_type_check")
    op.execute(
        "ALTER TABLE knowledge_sources ADD CONSTRAINT knowledge_sources_source_type_check "
        "CHECK (source_type IN ('text', 'qa', 'file', 'url'))"
    )
    # The pairing is an EQUIVALENCE, not an implication: a url source
    # always has a crawl_config and a non-url source never does. Written
    # as its own named constraint rather than folded into the source_type
    # CHECK above, so downgrade() can restore 0009's three-value form
    # without having to reason about this clause.
    op.execute(
        "ALTER TABLE knowledge_sources ADD CONSTRAINT ck_knowledge_sources_crawl_config_pairs_with_url "
        "CHECK ((source_type = 'url') = (crawl_config IS NOT NULL))"
    )


def downgrade() -> None:
    # The pairing constraint goes first: it names crawl_config, which the
    # DROP COLUMN below would otherwise have to cascade away.
    op.execute(
        "ALTER TABLE knowledge_sources DROP CONSTRAINT ck_knowledge_sources_crawl_config_pairs_with_url"
    )
    # Restore 0009's three-value source_type CHECK (0010 did not touch it).
    op.execute("ALTER TABLE knowledge_sources DROP CONSTRAINT knowledge_sources_source_type_check")
    op.execute(
        "ALTER TABLE knowledge_sources ADD CONSTRAINT knowledge_sources_source_type_check "
        "CHECK (source_type IN ('text', 'qa', 'file'))"
    )

    op.execute("ALTER TABLE knowledge_sources DROP COLUMN crawl_config")
    op.execute("ALTER TABLE knowledge_sources DROP COLUMN schedule_hours")
    op.execute("ALTER TABLE knowledge_sources DROP COLUMN consecutive_sync_failures")
    op.execute("ALTER TABLE knowledge_sources DROP COLUMN last_sync_error")

    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_source_version_page_version")
    op.execute("ALTER TABLE knowledge_chunks DROP COLUMN page_version_id")

    op.execute("DROP TABLE IF EXISTS knowledge_source_version_pages")
    op.execute("DROP TRIGGER IF EXISTS knowledge_page_versions_guard ON knowledge_page_versions")
    op.execute("DROP TABLE IF EXISTS knowledge_page_versions")
    op.execute("DROP FUNCTION IF EXISTS knowledge_page_versions_guard()")
    op.execute("DROP TABLE IF EXISTS knowledge_pages")
