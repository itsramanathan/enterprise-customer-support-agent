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

Extended again (slice 2, spec §4/§6/§7) with the agent lifecycle
mutations and `agent_config_versions` persistence. Every mutating method
here acquires one connection from the pool, runs its SQL and exactly one
`write_audit_event` call inside a single `connection.transaction()`
block, and commits together — "same transaction as the mutation" (spec
§5) means the audit row and the mutation succeed or fail as one unit.

TASK-0004 prerequisite (phase2-contracts.md §9): every method used to
open and close its own `asyncpg`'s per-call `.connect()` per call — correct Phase 0
simplicity (`.harness/learned/skills/add-api-route.md` item 8) until
`publish_draft_config` needed a read-then-write atomic across statements,
which per-call connections structurally can't span. `AsyncpgWorkspaceAgentRepository`
now takes a lifespan-managed `asyncpg.Pool` (see `api/main.py`'s lifespan)
instead of `Settings`; every method acquires from it and releases back in
its `finally`, and `async with connection.transaction():` blocks are
otherwise unchanged — the read-then-write locking this module's docstrings
describe (`publish_draft_config`, `set_agent_status`, `rename_agent`,
`duplicate_agent`) still holds, since it was always about the transaction
span, never about how the connection reached the method.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import asyncpg

from enterprise_support_agent.adapters.governance.audit import write_audit_event


@dataclass(frozen=True)
class AgentRow:
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    status: str
    created_at: datetime
    updated_at: datetime
    active_version_id: uuid.UUID | None = None
    active_version_number: int | None = None


@dataclass(frozen=True)
class MembershipRow:
    workspace_id: uuid.UUID
    workspace_name: str
    user_id: uuid.UUID
    role: str


@dataclass(frozen=True)
class AgentConfigVersionRow:
    id: uuid.UUID
    agent_id: uuid.UUID
    workspace_id: uuid.UUID
    version_number: int
    instructions: str
    model_id: str
    temperature: float
    guardrails: dict[str, Any]
    status: str
    created_by: uuid.UUID
    created_at: datetime
    published_at: datetime | None


class DefaultModelIdMissingError(Exception):
    """Raised when a draft/defaults computation needs
    `DEFAULT_AGENT_MODEL_ID` and it is unset (spec §6) — same fail-closed
    discipline as `auth.SessionSecretMissingError`. Never caught by a
    route: it surfaces as the generic 500 `internal_error` envelope,
    since §6's error-code list is frozen and has no dedicated code for a
    misconfigured deployment."""


class WorkspaceAgentRepository(Protocol):
    async def list_agents(
        self, workspace_id: uuid.UUID, *, limit: int | None = None, offset: int | None = None
    ) -> list[AgentRow]: ...

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        """Full row count for `workspace_id`, independent of `limit`/`offset` —
        backs the paginated list response's `total` (spec §6 amendment,
        TASK pagination fix). Kept as a separate method rather than piggy-
        backing a window function onto `list_agents`'s SELECT so the
        no-params byte-identical path (which never needs a count) stays
        exactly the query it always was."""
        ...

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None: ...

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None: ...

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]: ...

    async def create_agent(
        self, workspace_id: uuid.UUID, *, name: str, actor_user_id: uuid.UUID, reason: str | None, request_id: str
    ) -> AgentRow: ...

    async def rename_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow: ...

    async def duplicate_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow: ...

    async def set_agent_status(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        expected_current_status: str,
        new_status: str,
        action: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow | None:
        """Persists an already-decided `new_status` (the route validated the
        transition via `domain.agents.apply_transition`/`derive_status`
        before calling this) and writes one audit event with the given
        `action` ('agent.archive' | 'agent.restore').

        `expected_current_status` is the status the route's OWN read saw —
        on a separate, earlier connection, so it can be stale by the time
        this method's transaction acquires the row lock. This method
        re-reads and locks the agent row itself and compares; a mismatch
        (a concurrent mutation landed in between) returns `None` rather
        than blindly overwriting whatever that concurrent mutation wrote
        (agentic_loop review round 3, FIX A). The route surfaces `None`
        as 409."""
        ...

    async def get_draft_config(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID
    ) -> AgentConfigVersionRow | None: ...

    async def get_active_config(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID
    ) -> AgentConfigVersionRow | None:
        """The version production serves — spec §4 (amended 2b887c6):
        this is `active_version_id` gated on the agent actually being
        `published`, not the pointer alone. Archiving leaves the pointer
        in place (restore needs it) but must stop serving it; this method
        is the one place that "archived == out of production" is
        enforced, so every caller (GET .../config today) gets it for
        free."""
        ...

    async def list_config_versions(
        self, workspace_id: uuid.UUID, agent_id: uuid.UUID
    ) -> list[AgentConfigVersionRow]: ...

    async def upsert_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        instructions: str,
        model_id: str,
        temperature: float,
        guardrails: dict[str, Any],
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow: ...

    async def publish_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow | None:
        """Looks up and publishes the current draft ATOMICALLY, inside its
        own transaction: draft -> published, `published_at` stamped,
        `agents.active_version_id` repointed, `agents.status` set to
        'published' — one transaction, one audit event, even though it
        touches two tables (spec §4).

        Deliberately does NOT take a pre-fetched `draft_id`. An earlier
        version had the route call `get_draft_config` and pass its id
        here on a second connection — a read-then-write pair with a
        window in between where an editor's concurrent PUT could commit,
        so an admin's publish would stamp content they never reviewed
        (agentic_loop review finding). Looking the draft up inside this
        method's own transaction (`SELECT ... FOR UPDATE`) closes that
        window instead of merely narrowing it. Returns `None` when there
        is no draft to publish; the route surfaces 409.

        Also re-reads and locks the AGENT row itself before touching
        anything, for the same reason: the route's own `_require_agent`
        read happened on a separate, earlier connection and can be stale.
        Trusting it would let a concurrently-archived agent be silently
        un-archived and repointed to a new active version — breaking the
        "archived means out of production" invariant `get_active_config`
        establishes (agentic_loop review round 3, FIX A). Returns `None`
        for this case too; the route's 409 message covers both."""
        ...


_AGENT_SELECT_SQL = """
    SELECT a.id, a.workspace_id, a.name, a.status, a.created_at, a.updated_at,
           a.active_version_id, v.version_number AS active_version_number
    FROM agents a
    LEFT JOIN agent_config_versions v ON v.id = a.active_version_id
"""


# Suffixes, not whole statements, and PURE LITERALS rather than constants built
# from `_AGENT_SELECT_SQL`. `tests/invariants/test_read_then_write_atomicity.py`
# resolves module constants with an EMPTY constant table
# (`_module_string_constants` passes `{}` into `_resolve_sql_expr`), so a
# constant defined in terms of another constant resolves to None and is not
# registered — the call site then reads as unresolvable and the invariant fails
# closed. Concatenating `constant + constant` at the call site IS resolvable,
# because that resolution runs with the table populated.

# The unpaginated list: exactly the clause this route has always issued —
# oldest-first, no window. This is the byte-identical path (spec §6.1).
_AGENT_LIST_CLAUSE = " WHERE a.workspace_id = $1 ORDER BY a.created_at, a.id"

# The paginated window: NEWEST-first, so page 1 holds what someone most recently
# created. `a.id` tie-breaks — `created_at` alone is not unique enough to page
# against, and two agents created in the same instant could otherwise be
# reordered between the page-1 and page-2 queries, dropping or repeating a row.
# `LIMIT NULL` means "no limit" and `OFFSET 0` means "from the start" in
# Postgres, so an offset-only request still works through this statement.
_AGENT_PAGE_CLAUSE = (
    " WHERE a.workspace_id = $1 ORDER BY a.created_at DESC, a.id DESC LIMIT $2 OFFSET $3"
)

_CONFIG_VERSION_COLUMNS = """
    id, agent_id, workspace_id, version_number, instructions, model_id, temperature,
    guardrails, status, created_by, created_at, published_at
"""


def _config_row(record: asyncpg.Record) -> AgentConfigVersionRow:
    guardrails = record["guardrails"]
    if isinstance(guardrails, str):
        guardrails = json.loads(guardrails)
    return AgentConfigVersionRow(
        id=record["id"],
        agent_id=record["agent_id"],
        workspace_id=record["workspace_id"],
        version_number=record["version_number"],
        instructions=record["instructions"],
        model_id=record["model_id"],
        temperature=float(record["temperature"]),
        guardrails=guardrails,
        status=record["status"],
        created_by=record["created_by"],
        created_at=record["created_at"],
        published_at=record["published_at"],
    )


@dataclass
class AsyncpgWorkspaceAgentRepository:
    # Lifespan-managed pool (created in main.py's app lifespan; a short-lived
    # pool for scripts/tests, per api/seed.py and tests/api/conftest.py's
    # `infra_repository`). Every method acquires from it and releases back
    # rather than opening/closing its own connection per call (TASK-0004
    # prerequisite; the 13 asyncpg per-call .connect() call sites this class used
    # to have generated a real publish TOCTOU once atomicity required a
    # transaction spanning more than one statement — see the module
    # docstring and .harness/learned/skills/add-api-route.md's item 8).
    pool: asyncpg.Pool

    async def list_agents(
        self, workspace_id: uuid.UUID, *, limit: int | None = None, offset: int | None = None
    ) -> list[AgentRow]:
        """Two statements, deliberately, and they order differently.

        Unpaginated is the statement this route always had — oldest-first,
        unchanged, which is what keeps the no-params response byte-identical
        for every caller that exists today (spec §6.1).

        Paginated orders NEWEST-first. Oldest-first plus a page window puts a
        just-created agent on the LAST page, invisible on the page the
        dashboard lands on — a regression pagination itself introduced, since
        before it every row rendered and the newest was always on screen. It
        broke 8 of 12 browser specs and leaked a row per failure. Page 1 =
        newest makes "the newest agent is reachable" true by construction
        instead of by luck (DEC-0005-F).

        The asymmetry is real and documented in §6.1 rather than left to be
        discovered. It is available only because nothing paginated before this
        change, so the paginated surface's order was still ours to define.

        Both statements are module-level literals rather than one string built
        through control flow: `tests/invariants/test_read_then_write_atomicity.py`'s
        static SQL resolver follows literal/module-constant/`+`/f-string shapes
        only, so a conditional expression inside `fetch(...)` would make this
        call site uncertifiable — and would hand three parameters to a
        one-parameter statement.
        """
        connection = await self.pool.acquire()
        try:
            # `offset is None`, NOT `not offset`: 0 is falsy, so `not offset`
            # reads an explicit `offset=0` as "no pagination requested" and
            # serves the whole table. The route rejects offset-without-limit
            # before reaching here, and this branch matches that definition of
            # "truly unpaginated" rather than a looser one.
            if limit is None and offset is None:
                rows = await connection.fetch(
                    _AGENT_SELECT_SQL + _AGENT_LIST_CLAUSE, workspace_id
                )
            else:
                rows = await connection.fetch(
                    _AGENT_SELECT_SQL + _AGENT_PAGE_CLAUSE, workspace_id, limit, offset or 0
                )
            return [AgentRow(**row) for row in rows]
        finally:
            await self.pool.release(connection)

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        connection = await self.pool.acquire()
        try:
            total = await connection.fetchval(
                "SELECT COUNT(*) FROM agents WHERE workspace_id = $1", workspace_id
            )
            return int(total)
        finally:
            await self.pool.release(connection)

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2",
                workspace_id,
                agent_id,
            )
            return AgentRow(**row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def create_agent(
        self, workspace_id: uuid.UUID, *, name: str, actor_user_id: uuid.UUID, reason: str | None, request_id: str
    ) -> AgentRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                agent_id = uuid.uuid4()
                await connection.execute(
                    "INSERT INTO agents (id, workspace_id, name, status) VALUES ($1, $2, $3, 'draft')",
                    agent_id,
                    workspace_id,
                    name,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, agent_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent.create",
                    resource_type="agent",
                    resource_id=agent_id,
                    request_id=request_id,
                    reason=reason,
                    after={"name": name, "status": "draft"},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

    async def rename_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # FOR UPDATE (agentic_loop review round 3, FIX A): rename
                # has no invariant a stale read could violate the way
                # publish/archive do, but the class fix is "read the row
                # you're about to mutate inside your own transaction, and
                # lock it" — applied here too rather than leaving this as
                # the next place the same pattern goes missing.
                before = await connection.fetchrow(
                    "SELECT name FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE", workspace_id, agent_id
                )
                await connection.execute(
                    "UPDATE agents SET name = $1, updated_at = now() WHERE workspace_id = $2 AND id = $3",
                    name,
                    workspace_id,
                    agent_id,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, agent_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent.rename",
                    resource_type="agent",
                    resource_id=agent_id,
                    request_id=request_id,
                    reason=reason,
                    before={"name": before["name"]} if before is not None else None,
                    after={"name": name},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

    async def duplicate_agent(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        name: str | None,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # FOR UPDATE (I4, docs/harness-redesign-plan.md AMENDMENT
                # 1 — same class as "agentic_loop review round 3, FIX A"
                # elsewhere in this class): reads the source row and then
                # INSERTs a copy built from it, so an unlocked read lets a
                # concurrent rename land in between and the duplicate
                # copies a name nobody ever committed to see duplicated.
                original = await connection.fetchrow(
                    "SELECT name FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE", workspace_id, agent_id
                )
                new_id = uuid.uuid4()
                new_name = name or f"{original['name']} (copy)" if original is not None else name or "Untitled (copy)"
                await connection.execute(
                    "INSERT INTO agents (id, workspace_id, name, status) VALUES ($1, $2, $3, 'draft')",
                    new_id,
                    workspace_id,
                    new_name,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, new_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent.duplicate",
                    resource_type="agent",
                    resource_id=new_id,
                    request_id=request_id,
                    reason=reason,
                    before={"source_agent_id": str(agent_id)},
                    after={"name": new_name},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

    async def set_agent_status(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        expected_current_status: str,
        new_status: str,
        action: str,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentRow | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # Lock and re-read the agent row fresh (agentic_loop
                # review round 3, FIX A) rather than trusting the status
                # the route saw on an earlier, separate connection.
                current = await connection.fetchrow(
                    "SELECT status FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                if current is None or current["status"] != expected_current_status:
                    return None
                await connection.execute(
                    "UPDATE agents SET status = $1, updated_at = now() WHERE workspace_id = $2 AND id = $3",
                    new_status,
                    workspace_id,
                    agent_id,
                )
                row = await connection.fetchrow(
                    _AGENT_SELECT_SQL + " WHERE a.workspace_id = $1 AND a.id = $2", workspace_id, agent_id
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action=action,
                    resource_type="agent",
                    resource_id=agent_id,
                    request_id=request_id,
                    reason=reason,
                    before={"status": expected_current_status},
                    after={"status": new_status},
                )
            assert row is not None
            return AgentRow(**row)
        finally:
            await self.pool.release(connection)

    async def get_draft_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                f"SELECT {_CONFIG_VERSION_COLUMNS} FROM agent_config_versions "
                "WHERE workspace_id = $1 AND agent_id = $2 AND status = 'draft'",
                workspace_id,
                agent_id,
            )
            return _config_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def get_active_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentConfigVersionRow | None:
        connection = await self.pool.acquire()
        try:
            row = await connection.fetchrow(
                f"""
                SELECT {", ".join(f"v.{c.strip()}" for c in _CONFIG_VERSION_COLUMNS.split(","))}
                FROM agents a
                JOIN agent_config_versions v ON v.id = a.active_version_id
                WHERE a.workspace_id = $1 AND a.id = $2 AND a.status = 'published'
                """,
                workspace_id,
                agent_id,
            )
            return _config_row(row) if row is not None else None
        finally:
            await self.pool.release(connection)

    async def list_config_versions(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> list[AgentConfigVersionRow]:
        connection = await self.pool.acquire()
        try:
            rows = await connection.fetch(
                f"SELECT {_CONFIG_VERSION_COLUMNS} FROM agent_config_versions "
                "WHERE workspace_id = $1 AND agent_id = $2 ORDER BY version_number",
                workspace_id,
                agent_id,
            )
            return [_config_row(r) for r in rows]
        finally:
            await self.pool.release(connection)

    async def upsert_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        instructions: str,
        model_id: str,
        temperature: float,
        guardrails: dict[str, Any],
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                existing = await connection.fetchrow(
                    "SELECT id, instructions, model_id, temperature, guardrails FROM agent_config_versions "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND status = 'draft' FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                guardrails_json = json.dumps(guardrails)
                if existing is not None:
                    existing_guardrails = existing["guardrails"]
                    if isinstance(existing_guardrails, str):
                        # asyncpg returns jsonb as a raw string with no
                        # custom codec registered, same as `_config_row`
                        # already accounts for on read. Skipping this
                        # here (agentic_loop review finding) meant the
                        # audit `before` snapshot passed the string
                        # straight to write_audit_event, which then
                        # json.dumps()d an already-JSON string —
                        # `before.guardrails` came out double-encoded
                        # while `after.guardrails` was a plain object.
                        existing_guardrails = json.loads(existing_guardrails)
                    before: dict[str, Any] | None = {
                        "instructions": existing["instructions"],
                        "model_id": existing["model_id"],
                        "temperature": float(existing["temperature"]),
                        "guardrails": existing_guardrails,
                    }
                    row = await connection.fetchrow(
                        f"""
                        UPDATE agent_config_versions
                        SET instructions = $1, model_id = $2, temperature = $3, guardrails = $4::jsonb
                        WHERE id = $5
                        RETURNING {_CONFIG_VERSION_COLUMNS}
                        """,
                        instructions,
                        model_id,
                        temperature,
                        guardrails_json,
                        existing["id"],
                    )
                else:
                    before = None
                    next_version = await connection.fetchval(
                        "SELECT COALESCE(MAX(version_number), 0) + 1 FROM agent_config_versions "
                        "WHERE workspace_id = $1 AND agent_id = $2",
                        workspace_id,
                        agent_id,
                    )
                    new_id = uuid.uuid4()
                    row = await connection.fetchrow(
                        f"""
                        INSERT INTO agent_config_versions
                            (id, agent_id, workspace_id, version_number, instructions, model_id, temperature,
                             guardrails, status, created_by)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, 'draft', $9)
                        RETURNING {_CONFIG_VERSION_COLUMNS}
                        """,
                        new_id,
                        agent_id,
                        workspace_id,
                        next_version,
                        instructions,
                        model_id,
                        temperature,
                        guardrails_json,
                        actor_user_id,
                    )
                assert row is not None
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent_config.draft_update",
                    resource_type="agent_config_version",
                    resource_id=row["id"],
                    request_id=request_id,
                    reason=reason,
                    before=before,
                    after={
                        "instructions": instructions,
                        "model_id": model_id,
                        "temperature": temperature,
                        "guardrails": guardrails,
                    },
                )
            return _config_row(row)
        finally:
            await self.pool.release(connection)

    async def publish_draft_config(
        self,
        workspace_id: uuid.UUID,
        agent_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID,
        reason: str | None,
        request_id: str,
    ) -> AgentConfigVersionRow | None:
        connection = await self.pool.acquire()
        try:
            async with connection.transaction():
                # Lock and re-read the AGENT row fresh, first — before
                # touching the draft at all (agentic_loop review round 3,
                # FIX A). The route's own agent read happened on a
                # separate, earlier connection: trusting it would let a
                # concurrently-archived agent be silently un-archived and
                # repointed to a new active version by the UPDATE below.
                agent_row = await connection.fetchrow(
                    "SELECT status FROM agents WHERE workspace_id = $1 AND id = $2 FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                if agent_row is None or agent_row["status"] == "archived":
                    return None

                # Look the draft up and lock it inside THIS transaction
                # rather than accepting a pre-fetched id from the caller
                # (agentic_loop review finding — see the Protocol
                # docstring): that closes the race where an editor's
                # concurrent PUT lands between a separate read and write.
                draft = await connection.fetchrow(
                    "SELECT id FROM agent_config_versions "
                    "WHERE workspace_id = $1 AND agent_id = $2 AND status = 'draft' FOR UPDATE",
                    workspace_id,
                    agent_id,
                )
                if draft is None:
                    return None
                draft_id = draft["id"]
                row = await connection.fetchrow(
                    f"""
                    UPDATE agent_config_versions SET status = 'published', published_at = now()
                    WHERE id = $1 AND status = 'draft'
                    RETURNING {_CONFIG_VERSION_COLUMNS}
                    """,
                    draft_id,
                )
                if row is None:
                    # Belt-and-suspenders: the row lock above should make
                    # this unreachable, but a failed guard here is "no
                    # draft to publish", never a 500 from an unmet assert.
                    return None
                await connection.execute(
                    "UPDATE agents SET active_version_id = $1, status = 'published', updated_at = now() "
                    "WHERE workspace_id = $2 AND id = $3 AND status <> 'archived'",
                    draft_id,
                    workspace_id,
                    agent_id,
                )
                await write_audit_event(
                    connection,
                    workspace_id=workspace_id,
                    actor_user_id=actor_user_id,
                    action="agent_config.publish",
                    resource_type="agent_config_version",
                    resource_id=draft_id,
                    request_id=request_id,
                    reason=reason,
                    after={"version_number": row["version_number"]},
                )
            return _config_row(row)
        finally:
            await self.pool.release(connection)

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        connection = await self.pool.acquire()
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
            await self.pool.release(connection)

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        connection = await self.pool.acquire()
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
            await self.pool.release(connection)
