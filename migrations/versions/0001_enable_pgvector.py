"""Verify the pgvector extension is present.

`docker/postgres/init.sql` already runs `CREATE EXTENSION vector` against
a fresh volume, so migrations do not create it — creating it again here
would let a misconfigured non-compose Postgres (no init script) silently
proceed without pgvector until a later phase's vector column fails.
Fail loudly and specifically instead.

Revision ID: 0001
Revises:
Create Date: 2026-08-22
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    connection = op.get_bind()
    installed = connection.execute(
        sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
    ).scalar()
    if not installed:
        raise RuntimeError(
            "pgvector extension is not installed on this database. Enable it before running "
            "migrations (see docker/postgres/init.sql for the reference setup: "
            "CREATE EXTENSION vector;)."
        )


def downgrade() -> None:
    pass
