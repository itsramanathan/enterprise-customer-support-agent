"""Audit event writer — DEC-10's approval contract (spec §5). Every
mutating endpoint carries an actor and an optional reason and emits
exactly one audit event **in the same transaction as the mutation**, so an
approval layer can wrap these endpoints later without reshaping them.

`write_audit_event` takes an already-open connection/transaction handle
rather than opening its own — that's what "same transaction" requires.
Slice 2 (agent config versioning) calls this from inside its own
`agent_config_versions` transaction; slice 1 uses it for any membership
mutation it adds.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Protocol


class _ExecutesSQL(Protocol):
    async def execute(self, query: str, *args: object) -> object: ...


async def write_audit_event(
    connection: _ExecutesSQL,
    *,
    workspace_id: uuid.UUID,
    actor_user_id: uuid.UUID,
    action: str,
    resource_type: str,
    resource_id: uuid.UUID,
    request_id: str,
    reason: str | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    await connection.execute(
        """
        INSERT INTO audit_events
            (id, workspace_id, actor_user_id, action, resource_type, resource_id,
             reason, before, after, request_id)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
        """,
        uuid.uuid4(),
        workspace_id,
        actor_user_id,
        action,
        resource_type,
        resource_id,
        reason,
        json.dumps(before) if before is not None else None,
        json.dumps(after) if after is not None else None,
        request_id,
    )
