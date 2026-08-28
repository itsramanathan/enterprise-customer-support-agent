"""Knowledge slice 1 (TASK-0004, `docs/specs/phase2-contracts.md` §1/§7,
ADR 0037): `knowledge_chunks`, the pgvector-backed reference retrieval
store.

**Dimension is a literal, deliberately.** A migration cannot import app
code (migration 0004's docstring states the dependency direction: schema
is downstream of nothing in `src/`), so `vector(64)` below is a hardcoded
literal, not `Settings.embedding_dimensions`. 64 is the contract's stated
default (§3: "`EMBEDDING_DIMENSIONS`, default 64"). The single offline
seam that keeps this literal from drifting from `Settings`' own default is
`tests/api/test_embedding_dimensions_drift.py`, which parses this file's
DDL and compares it against `Settings.model_fields["embedding_dimensions"]
.default` — same shape as `test_config_defaults_drift.py` for migration
0004's column defaults. A future change to the dimension is a NEW
migration (never an edit to this one, INV-DB-0001) plus a `Settings`
default change in the same PR, and the drift test is what would fail if
only one side moved.

**Index choice: `hnsw` with `vector_cosine_ops`, not `ivfflat`.**
`ivfflat` needs a representative sample of data present at `CREATE INDEX`
time to build useful clustering (`lists`) — this table starts empty and
grows by incremental single-row inserts from ingestion, which is exactly
the case `ivfflat`'s own docs call out as producing poor recall until a
`REINDEX` after enough data exists. `hnsw` builds incrementally with no
such bulk-load precondition, at the cost of slower index writes and more
memory at build time — acceptable at slice-1 volume (ADR 0037 §3 accepts
"pgvector's ANN quality/scale ceiling is lower than a managed platform's"
generally, and revisiting the index choice at volume is called out there
as a possible future need). `vector_cosine_ops` specifically because §4
orders retrieval by cosine distance ascending — any other opclass would
build an index the query in that section could never actually use.

**Composite index**: `(workspace_id, agent_id, source_version_id)` — the
exact tuple §4's retrieval-preview query filters/joins on (workspace +
agent scope, then the source's *active* version), ahead of the vector
distance operation.

**Provenance columns**: `workspace_id, agent_id, source_id,
source_version_id` per §1's `KnowledgeChunk` schema — directly
workspace-scoped (unlike `knowledge_source_versions`/`ingestion_jobs` in
migration 0006, which scope indirectly via FK).

`migrations/versions/0001`-`0006` are applied and immutable (INV-DB-0001)
— nothing here touches them.

Revision ID: 0007
Revises: 0006
Create Date: 2026-08-27
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0007"
down_revision: Union[str, None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_chunks (
            id UUID PRIMARY KEY,
            workspace_id UUID NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
            agent_id UUID NOT NULL REFERENCES agents (id) ON DELETE CASCADE,
            source_id UUID NOT NULL REFERENCES knowledge_sources (id) ON DELETE CASCADE,
            source_version_id UUID NOT NULL REFERENCES knowledge_source_versions (id) ON DELETE CASCADE,
            ordinal INT NOT NULL CHECK (ordinal >= 0),
            text TEXT NOT NULL,
            embedding vector(64) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (source_version_id, ordinal)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_workspace_agent_source_version
        ON knowledge_chunks (workspace_id, agent_id, source_version_id)
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_embedding_hnsw_cosine
        ON knowledge_chunks USING hnsw (embedding vector_cosine_ops)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_chunks")
