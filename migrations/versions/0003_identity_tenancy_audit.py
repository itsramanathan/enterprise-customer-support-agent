"""Identity, tenancy, and audit tables (spec §5, §7 — slice 1 of TASK-0002).
`users` and `workspace_memberships` resolve membership from the database
per request (no `workspace_id` in the session token, spec §1), so revoking
access takes effect immediately instead of at cookie expiry. `audit_events`
is DEC-10's approval contract: every mutating endpoint writes exactly one
row in the same transaction as the mutation.

migrations/versions/0002_workspaces_and_agents.py is applied and immutable
(INV-DB-0001) — nothing here touches it.

Revision ID: 0003
Revises: 0002
Create Date: 2026-08-22
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id UUID PRIMARY KEY,
            email TEXT NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_memberships (
            id UUID PRIMARY KEY,
            workspace_id UUID NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('viewer', 'editor', 'admin', 'owner')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, user_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS audit_events (
            id UUID PRIMARY KEY,
            workspace_id UUID NOT NULL,
            actor_user_id UUID NOT NULL,
            action TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            resource_id UUID NOT NULL,
            reason TEXT NULL,
            before JSONB NULL,
            after JSONB NULL,
            request_id TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_audit_events_workspace_id ON audit_events (workspace_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS audit_events")
    op.execute("DROP TABLE IF EXISTS workspace_memberships")
    op.execute("DROP TABLE IF EXISTS users")
