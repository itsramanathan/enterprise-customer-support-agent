"""Agent config versioning (spec §4 — slice 2 of TASK-0002): production
never changes until a version is published. `agent_config_versions` holds
every draft/published/archived revision of an agent's config; the partial
unique index enforces at most one draft per agent, and
`agents.active_version_id` is the only thing a served request reads —
never the draft.

migrations/versions/0002_workspaces_and_agents.py and
0003_identity_tenancy_audit.py are applied and immutable (INV-DB-0001) —
nothing here touches them.

Revision ID: 0004
Revises: 0003
Create Date: 2026-08-22
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_config_versions (
            id UUID PRIMARY KEY,
            agent_id UUID NOT NULL REFERENCES agents (id) ON DELETE CASCADE,
            workspace_id UUID NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
            version_number INT NOT NULL,
            instructions TEXT NOT NULL DEFAULT '',
            model_id TEXT NOT NULL,
            temperature NUMERIC(3,2) NOT NULL DEFAULT 0.20,
            guardrails JSONB NOT NULL DEFAULT '{}'::jsonb,
            status TEXT NOT NULL CHECK (status IN ('draft', 'published', 'archived')),
            created_by UUID NOT NULL REFERENCES users (id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            published_at TIMESTAMPTZ NULL,
            UNIQUE (agent_id, version_number)
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_agent_config_versions_one_draft_per_agent
        ON agent_config_versions (agent_id) WHERE status = 'draft'
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_config_versions_workspace_id ON agent_config_versions (workspace_id)"
    )
    op.execute(
        """
        ALTER TABLE agents
        ADD COLUMN IF NOT EXISTS active_version_id UUID NULL REFERENCES agent_config_versions (id)
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE agents DROP COLUMN IF EXISTS active_version_id")
    op.execute("DROP TABLE IF EXISTS agent_config_versions")
