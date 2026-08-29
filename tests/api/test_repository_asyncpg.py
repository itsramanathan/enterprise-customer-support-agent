"""Direct tests of `AsyncpgWorkspaceAgentRepository` against a fake
`asyncpg` connection — offline, no network, no live database.
`_FakeRepository` in `tests/api/test_agent_config_and_lifecycle.py`
never reproduces the bug this file exists for: it stores
`AgentConfigVersionRow` objects with `guardrails` as an actual Python
dict, so it can't exhibit the JSON-string-vs-dict asymmetry a real
asyncpg connection produces (jsonb columns come back as `str` without a
custom codec, which `_config_row` already accounts for on read — the
gap was that `upsert_draft_config`'s audit `before` snapshot skipped
that same parsing).

TASK-0004: the fake seam sits at the POOL boundary now (`_FakePool`
below), not `asyncpg.connect` — `AsyncpgWorkspaceAgentRepository` takes a
`pool` (`api/main.py`'s lifespan-managed `asyncpg.Pool` in production),
and a fake pool handing back the same fake connection on every
`acquire()` is the correct double for it, no monkeypatching needed.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository

WORKSPACE_ID = uuid.uuid4()
AGENT_ID = uuid.uuid4()
DRAFT_ID = uuid.uuid4()
ACTOR_ID = uuid.uuid4()
NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)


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

    def __init__(
        self,
        fetchrow_results: list[dict[str, object] | None],
        execute_results: list[str] | None = None,
    ) -> None:
        self._fetchrow_results = list(fetchrow_results)
        # TASK-0012 (a): `record_parse_result`/`record_scan_result` are
        # lease-guarded CAS writes that branch on asyncpg's `execute()`
        # status string ("UPDATE 1" / "UPDATE 0"), exactly like
        # `activate_version`'s existing `job_result == "UPDATE 0"` check
        # (api/repository.py). Defaulted to `None` (-> every `execute()`
        # keeps returning `None`, unchanged for every pre-existing test in
        # this file) so only the new tests that need a specific status
        # string opt in.
        self._execute_results = list(execute_results) if execute_results is not None else None
        self.executed: list[tuple[str, tuple[object, ...]]] = []

    def transaction(self) -> _NullTransaction:
        return _NullTransaction()

    async def fetchrow(self, query: str, *args: object) -> dict[str, object] | None:
        return self._fetchrow_results.pop(0)

    async def fetchval(self, query: str, *args: object) -> object:
        return 1

    async def execute(self, query: str, *args: object) -> str | None:
        self.executed.append((" ".join(query.split()), args))
        if self._execute_results is not None:
            return self._execute_results.pop(0)
        return None

    async def close(self) -> None:
        return None


class _FakePool:
    """TASK-0004: the fake seam moved to the pool boundary — a fake
    `acquire()`/`release()` pair standing in for `self.pool`, instead of
    monkeypatching `asyncpg.connect`. Always hands back the SAME
    `_FakeAsyncpgConnection`, matching a real pool serving one logical
    caller across acquire/release within a single method call."""

    def __init__(self, connection: _FakeAsyncpgConnection) -> None:
        self._connection = connection

    async def acquire(self) -> _FakeAsyncpgConnection:
        return self._connection

    async def release(self, connection: object) -> None:
        return None


def test_upsert_draft_config_audit_before_guardrails_is_a_dict_not_double_encoded() -> None:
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

    repository = AsyncpgWorkspaceAgentRepository(pool=_FakePool(connection))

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


def test_publish_draft_config_refuses_when_agent_is_archived_at_lock_time() -> None:
    # Round-3 review finding (FIX A): admin A's route reads the agent as
    # status='draft' on one connection; admin B archives it before A's
    # publish call acquires the row lock on a second connection. The old
    # code trusted the caller and repointed active_version_id
    # unconditionally, silently un-archiving the agent. publish_draft_config
    # must re-read and lock the agent row itself and refuse when that
    # fresh read shows 'archived' — proven here by giving the fake
    # connection only ONE queued result (the agent lock read): if the
    # method tried to go any further (fetch the draft, update anything),
    # it would either IndexError or show up in `executed`.
    connection = _FakeAsyncpgConnection([{"status": "archived"}])

    repository = AsyncpgWorkspaceAgentRepository(pool=_FakePool(connection))

    result = asyncio.run(
        repository.publish_draft_config(
            WORKSPACE_ID, AGENT_ID, actor_user_id=ACTOR_ID, reason=None, request_id="req-2"
        )
    )

    assert result is None
    assert connection.executed == []


def test_set_agent_status_refuses_when_agent_status_changed_concurrently() -> None:
    # The route validated an archive/restore transition against a status
    # it read earlier, which can be stale by the time this transaction
    # acquires the row lock. Only ONE fetchrow result is queued (the lock
    # read, showing a status the caller did not expect); if the method
    # proceeded to write anyway it would either IndexError fetching a
    # second row or show up in `executed`.
    connection = _FakeAsyncpgConnection([{"status": "archived"}])

    repository = AsyncpgWorkspaceAgentRepository(pool=_FakePool(connection))

    result = asyncio.run(
        repository.set_agent_status(
            WORKSPACE_ID,
            AGENT_ID,
            expected_current_status="published",
            new_status="archived",
            action="agent.archive",
            actor_user_id=ACTOR_ID,
            reason=None,
            request_id="req-3",
        )
    )

    assert result is None
    assert connection.executed == []


# --- TASK-0012 (a), contracts §13.2: the one-shot content write ------------
# Real lease-guard/CAS row-count behavior against live Postgres is proven in
# tests/api/test_knowledge_file_processing.py (@pytest.mark.infra). These
# two are the SQL-shape sanity checks a fake connection can demonstrate
# offline: the exact predicate clauses are present in the statement text,
# and the method's return value tracks asyncpg's status string exactly like
# `activate_version`'s existing `job_result == "UPDATE 0"` branch does.

VERSION_ID = uuid.uuid4()
JOB_ID = uuid.uuid4()


def test_record_parse_result_issues_the_cas_with_every_guard_clause_and_reports_one_row_updated() -> None:
    connection = _FakeAsyncpgConnection([], execute_results=["UPDATE 1"])
    repository = AsyncpgWorkspaceAgentRepository(pool=_FakePool(connection))

    result = asyncio.run(
        repository.record_parse_result(
            VERSION_ID,
            content="extracted, sanitized text",
            content_sha256="a" * 64,
            job_id=JOB_ID,
            lease_owner="worker-1",
            now=NOW,
        )
    )

    assert result is True
    assert len(connection.executed) == 1
    query, args = connection.executed[0]
    assert "UPDATE knowledge_source_versions" in query
    assert "content = '' " in query or "content = ''" in query
    assert "status = 'staged'" in query
    assert "blob_id IS NOT NULL" in query
    assert "lease_owner" in query
    assert "status = 'running'" in query
    assert args == ("extracted, sanitized text", "a" * 64, VERSION_ID, JOB_ID, "worker-1")


def test_record_parse_result_reports_zero_rows_updated_as_false() -> None:
    connection = _FakeAsyncpgConnection([], execute_results=["UPDATE 0"])
    repository = AsyncpgWorkspaceAgentRepository(pool=_FakePool(connection))

    result = asyncio.run(
        repository.record_parse_result(
            VERSION_ID,
            content="x",
            content_sha256="b" * 64,
            job_id=JOB_ID,
            lease_owner="worker-1",
            now=NOW,
        )
    )

    assert result is False


def test_record_scan_result_writes_exactly_the_four_scan_columns_under_the_lease_guard() -> None:
    connection = _FakeAsyncpgConnection([], execute_results=["UPDATE 1"])
    repository = AsyncpgWorkspaceAgentRepository(pool=_FakePool(connection))

    result = asyncio.run(
        repository.record_scan_result(
            VERSION_ID,
            scan_status="clean",
            scan_engine="clamd",
            scan_signature_version="27000",
            scanned_at=NOW,
            job_id=JOB_ID,
            lease_owner="worker-1",
        )
    )

    assert result is True
    query, args = connection.executed[0]
    assert "scan_status" in query and "scan_engine" in query
    assert "scan_signature_version" in query and "scanned_at" in query
    # Never the content columns — this is not the one-shot CAS.
    assert "SET content" not in query
    assert "lease_owner" in query and "status = 'running'" in query
    assert args == ("clean", "clamd", "27000", NOW, VERSION_ID, JOB_ID, "worker-1")


def test_record_scan_result_reports_zero_rows_updated_as_false() -> None:
    connection = _FakeAsyncpgConnection([], execute_results=["UPDATE 0"])
    repository = AsyncpgWorkspaceAgentRepository(pool=_FakePool(connection))

    result = asyncio.run(
        repository.record_scan_result(
            VERSION_ID,
            scan_status="flagged",
            scan_engine="clamd",
            scan_signature_version="27000",
            scanned_at=NOW,
            job_id=JOB_ID,
            lease_owner="a-lease-that-was-lost",
        )
    )

    assert result is False
