"""Read-only access to the workspaces/agents tables the Phase 0
migrations established (§5 tenancy convention). Phase 1 owns the real
lifecycle, RBAC, and `AgentConfigVersion` persistence; this only backs
the three read-only dashboard endpoints the frontend calls today
(`routes/v1.py`). Nothing writes through this module except the
dev-only seed, which talks to the database directly and does not import
it.

Extended (slice 1, spec §3) with membership reads backing
`api/tenancy.py`'s `require_membership` dependency and the
`GET /api/v1/workspaces` endpoint. Still read-only: writes to
`workspace_memberships` are Phase 1's membership-management surface,
which is out of this slice's frozen §6 API.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import asyncpg

from enterprise_support_agent.api.config import Settings


@dataclass(frozen=True)
class AgentRow:
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    status: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class MembershipRow:
    workspace_id: uuid.UUID
    workspace_name: str
    user_id: uuid.UUID
    role: str


class WorkspaceAgentRepository(Protocol):
    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool: ...

    async def list_agents(self, workspace_id: uuid.UUID) -> list[AgentRow]: ...

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None: ...

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None: ...

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]: ...


@dataclass
class AsyncpgWorkspaceAgentRepository:
    settings: Settings

    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        connection = await asyncpg.connect(self.settings.database_url)
        try:
            found = await connection.fetchval("SELECT 1 FROM workspaces WHERE id = $1", workspace_id)
            return found is not None
        finally:
            await connection.close()

    async def list_agents(self, workspace_id: uuid.UUID) -> list[AgentRow]:
        connection = await asyncpg.connect(self.settings.database_url)
        try:
            rows = await connection.fetch(
                """
                SELECT id, workspace_id, name, status, created_at, updated_at
                FROM agents WHERE workspace_id = $1 ORDER BY created_at
                """,
                workspace_id,
            )
            return [AgentRow(**row) for row in rows]
        finally:
            await connection.close()

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        connection = await asyncpg.connect(self.settings.database_url)
        try:
            row = await connection.fetchrow(
                """
                SELECT id, workspace_id, name, status, created_at, updated_at
                FROM agents WHERE workspace_id = $1 AND id = $2
                """,
                workspace_id,
                agent_id,
            )
            return AgentRow(**row) if row is not None else None
        finally:
            await connection.close()

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        connection = await asyncpg.connect(self.settings.database_url)
        try:
            row = await connection.fetchrow(
                """
                SELECT m.workspace_id, w.name AS workspace_name, m.user_id, m.role
                FROM workspace_memberships m
                JOIN workspaces w ON w.id = m.workspace_id
                WHERE m.workspace_id = $1 AND m.user_id = $2
                """,
                workspace_id,
                user_id,
            )
            return MembershipRow(**row) if row is not None else None
        finally:
            await connection.close()

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        connection = await asyncpg.connect(self.settings.database_url)
        try:
            rows = await connection.fetch(
                """
                SELECT m.workspace_id, w.name AS workspace_name, m.user_id, m.role
                FROM workspace_memberships m
                JOIN workspaces w ON w.id = m.workspace_id
                WHERE m.user_id = $1
                ORDER BY w.name
                """,
                user_id,
            )
            return [MembershipRow(**row) for row in rows]
        finally:
            await connection.close()
