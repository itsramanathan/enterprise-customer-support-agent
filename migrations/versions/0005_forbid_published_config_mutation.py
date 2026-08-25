"""I5 (docs/harness-redesign-plan.md AMENDMENT 1, line 147): published
config versions are never mutated. `docs/specs/phase1-contracts.md` §4
states it in prose ("Published rows are immutable") but until now nothing
in the schema enforced it — every write path merely happens to filter
`WHERE status = 'draft'`. A method that forgot that filter was not
prevented by anything.

Per AMENDMENT 1's enforcement-strength hierarchy, level 1 (impossible by
construction) beats level 2 (universally checked): a database that
REFUSES the write cannot be talked out of it by a future code path, and
needs no test to stay true.

Derived from the actual write paths (api/repository.py), not assumed:
the only UPDATEs against `agent_config_versions` today are
`publish_draft_config`'s `UPDATE ... SET status = 'published', ...
WHERE id = $1 AND status = 'draft'` and `upsert_draft_config`'s
`UPDATE ... WHERE id = $5` (reached only when the existing row's
`status = 'draft'`, per its preceding `SELECT ... FOR UPDATE ... AND
status = 'draft'`). Both only ever touch a row whose CURRENT
(pre-update) status is `'draft'`. No code path updates a row that is
already `'published'`, and nothing sets an `agent_config_versions.status`
to `'archived'` today either (only `agents.status` gets archived — see
spec §4's "Production serves the active version only while the agent is
published" note). So the trigger below needs no carved-out exception: it
rejects every UPDATE whose OLD row has `status = 'published'`, full stop,
and that blocks nothing the current write paths do.

`migrations/versions/0001`-`0004` are applied and immutable (INV-DB-0001,
enforced by `tests/harness/test_migration_immutability.py`) — nothing here
touches them.

Revision ID: 0005
Revises: 0004
Create Date: 2026-08-25
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION agent_config_versions_forbid_published_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            IF OLD.status = 'published' THEN
                RAISE EXCEPTION
                    'agent_config_versions: published rows are immutable (id=%, spec phase1-contracts.md §4)',
                    OLD.id
                    USING ERRCODE = 'integrity_constraint_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_agent_config_versions_forbid_published_mutation
        BEFORE UPDATE ON agent_config_versions
        FOR EACH ROW
        EXECUTE FUNCTION agent_config_versions_forbid_published_mutation()
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_agent_config_versions_forbid_published_mutation ON agent_config_versions"
    )
    op.execute("DROP FUNCTION IF EXISTS agent_config_versions_forbid_published_mutation()")
