"""Audit event writer (spec §5, DEC-10's approval contract). Slice 2 will
call this for config mutations; this adapter-level test proves it writes
exactly one row carrying actor, action, resource, reason, and request_id,
using a fake connection so it runs offline (no live database)."""
from __future__ import annotations

import asyncio
import uuid

from enterprise_support_agent.adapters.governance.audit import write_audit_event

WORKSPACE_ID = uuid.uuid4()
ACTOR_ID = uuid.uuid4()
RESOURCE_ID = uuid.uuid4()


class _FakeConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def execute(self, query: str, *args: object) -> None:
        self.calls.append((query, args))


def test_writes_exactly_one_row_with_the_required_fields() -> None:
    connection = _FakeConnection()

    asyncio.run(
        write_audit_event(
            connection,
            workspace_id=WORKSPACE_ID,
            actor_user_id=ACTOR_ID,
            action="agent.create",
            resource_type="agent",
            resource_id=RESOURCE_ID,
            reason="onboarding",
            request_id="req-abc",
        )
    )

    assert len(connection.calls) == 1
    query, args = connection.calls[0]
    assert "INSERT INTO audit_events" in query
    assert WORKSPACE_ID in args
    assert ACTOR_ID in args
    assert "agent.create" in args
    assert "agent" in args
    assert RESOURCE_ID in args
    assert "onboarding" in args
    assert "req-abc" in args
