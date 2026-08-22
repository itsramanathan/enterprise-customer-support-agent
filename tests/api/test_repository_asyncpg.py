"""Direct tests of `AsyncpgWorkspaceAgentRepository` against a fake
`asyncpg` connection (monkeypatching `asyncpg.connect`, mirroring
`tests/api/test_seed.py`'s style) — offline, no network, no live
database. `_FakeRepository` in `tests/api/test_agent_config_and_lifecycle.py`
never reproduces the bug this file exists for: it stores
`AgentConfigVersionRow` objects with `guardrails` as an actual Python
dict, so it can't exhibit the JSON-string-vs-dict asymmetry a real
asyncpg connection produces (jsonb columns come back as `str` without a
custom codec, which `_config_row` already accounts for on read — the
gap was that `upsert_draft_config`'s audit `before` snapshot skipped
that same parsing).
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository

WORKSPACE_ID = uuid.uuid4()
AGENT_ID = uuid.uuid4()
DRAFT_ID = uuid.uuid4()
ACTOR_ID = uuid.uuid4()
NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)

SETTINGS = Settings(session_secret="a" * 32)


class _NullTransaction:
    async def __aenter__(self) -> "_NullTransaction":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


class _FakeAsyncpgConnection:
    """Returns queued `fetchrow` results in order and records every
    `execute` call, close enough to asyncpg's interface for the repository
    methods under test — real asyncpg.Record supports `record["col"]`,
    which a plain dict does too."""

    def __init__(self, fetchrow_results: list[dict[str, object] | None]) -> None:
        self._fetchrow_results = list(fetchrow_results)
        self.executed: list[tuple[str, tuple[object, ...]]] = []

    def transaction(self) -> _NullTransaction:
        return _NullTransaction()

    async def fetchrow(self, query: str, *args: object) -> dict[str, object] | None:
        return self._fetchrow_results.pop(0)

    async def fetchval(self, query: str, *args: object) -> object:
        return 1

    async def execute(self, query: str, *args: object) -> None:
        self.executed.append((" ".join(query.split()), args))

    async def close(self) -> None:
        return None


def test_upsert_draft_config_audit_before_guardrails_is_a_dict_not_double_encoded(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # asyncpg returns a jsonb column as a raw JSON string when no custom
    # codec is registered — exactly what `_config_row` already parses on
    # read. `existing["guardrails"]` in upsert_draft_config's UPDATE branch
    # must go through the same parsing before landing in the audit
    # `before` snapshot, or `write_audit_event`'s `json.dumps(before)`
    # re-encodes an already-JSON string, and `before.guardrails` comes out
    # of the audit trail as a string while `after.guardrails` is an object.
    existing_row = {
        "id": DRAFT_ID,
        "instructions": "old instructions",
        "model_id": "old-model",
        "temperature": Decimal("0.10"),
        "guardrails": '{"pii": false}',
    }
    updated_row = {
        "id": DRAFT_ID,
        "agent_id": AGENT_ID,
        "workspace_id": WORKSPACE_ID,
        "version_number": 1,
        "instructions": "new instructions",
        "model_id": "new-model",
        "temperature": Decimal("0.30"),
        "guardrails": '{"pii": true}',
        "status": "draft",
        "created_by": ACTOR_ID,
        "created_at": NOW,
        "published_at": None,
    }
    connection = _FakeAsyncpgConnection([existing_row, updated_row])

    async def _fake_connect(dsn: str) -> _FakeAsyncpgConnection:
        return connection

    monkeypatch.setattr("enterprise_support_agent.api.repository.asyncpg.connect", _fake_connect)
    repository = AsyncpgWorkspaceAgentRepository(settings=SETTINGS)

    result = asyncio.run(
        repository.upsert_draft_config(
            WORKSPACE_ID,
            AGENT_ID,
            instructions="new instructions",
            model_id="new-model",
            temperature=0.30,
            guardrails={"pii": True},
            actor_user_id=ACTOR_ID,
            reason=None,
            request_id="req-1",
        )
    )

    assert result.guardrails == {"pii": True}

    audit_calls = [(q, a) for q, a in connection.executed if "INSERT INTO audit_events" in q]
    assert len(audit_calls) == 1
    _, args = audit_calls[0]
    # write_audit_event's positional order: id, workspace_id, actor_user_id,
    # action, resource_type, resource_id, reason, before, after, request_id.
    before = json.loads(str(args[7]))
    after = json.loads(str(args[8]))
    assert before["guardrails"] == {"pii": False}
    assert after["guardrails"] == {"pii": True}
