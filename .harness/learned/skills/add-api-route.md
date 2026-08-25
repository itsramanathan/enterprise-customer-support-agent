# Skill: add an API route

Derived from `src/enterprise_support_agent/api/routes/v1.py` and
`src/enterprise_support_agent/api/repository.py` as they actually exist.

## Applicability

- **preconditions:** Phase 0/1 scope — see file docstrings. Item 8's
  connection-per-call rule below is a Phase 0 simplicity note, not a
  durable architectural stance; the "Scope discipline" section's
  read-only framing is already stale as of TASK-0002 (Phase 1 added six
  mutating repository methods) and is kept below only as history, not as
  current guidance.
- **not_applicable_when:** a route's writes require atomicity across more
  than one connection/statement (e.g. read-then-write, or two related
  writes that must commit or fail together). Opening and closing a
  connection per call, per method, is exactly the shape that produced a
  real publish TOCTOU defect (read on one connection, write on another) —
  see the note under item 8.
- **expires_when:** an atomicity mechanism other than `none` is declared
  for the route in its task's risk YAML (see `RISK-SCHEMA.yaml`'s
  atomicity block) — at that point item 8 no longer applies to that
  route and a pooled/scoped connection (or a single connection spanning
  the transaction) is required instead, per ADR.
- **last_verified_sha:** ddd0c2d3d3e79d68c6021bf9b15eaed12cc8df4a
- **risk_tags:** atomicity, concurrency, state-transition

## Pattern

1. **Router lives under `/api/v1`.** All new endpoints go in
   `routes/v1.py` (or a new module mounted the same way), prefixed
   `/api/v1`.
2. **Repository is a `Protocol`, not a class hierarchy.** Define the
   read/write contract as a `typing.Protocol` in `repository.py`
   (see `WorkspaceAgentRepository`), then implement it with a concrete
   `@dataclass` backend (see `AsyncpgWorkspaceAgentRepository`). Routes
   depend on the Protocol type, never the concrete class.
3. **DB rows are frozen dataclasses**, not dicts or ORM models
   (see `AgentRow`). Construct them with `RowClass(**row)` from an
   `asyncpg` record.
4. **Serialization is a private helper** (`_serialize_agent`), not
   inline in the handler — keeps the wire shape in one place.
5. **404s go through a local `AppError` subclass** (`NotFoundError`)
   with `status_code` and `code` class attributes, not a raw
   `HTTPException`.
6. **Existence checks are composed helpers**
   (`_require_workspace`, `_require_agent`) that raise `NotFoundError`,
   called at the top of each handler before touching data.
7. **Dependency injection via `Depends(get_repository)`**, where
   `get_repository` itself depends on `Depends(get_settings)`. Never
   construct the repository directly inside a handler.
8. **[Phase 0 note, not a durable rule — see Applicability above.]**
   Connections were opened and closed per call inside each repository
   method (`asyncpg.connect(...)` / `finally: await connection.close()`).
   This was correct simplicity for Phase 0 (no atomicity requirement had
   been declared) but generated a real defect once it stopped being
   true: TASK-0002's publish path needed a read-then-write to be
   atomic, and per-call connections meant the read and the write landed
   on different connections — a TOCTOU window with the suite green the
   whole time. Follow this pattern ONLY when `not_applicable_when` above
   doesn't hold for the route you're adding; otherwise use a connection
   (or transaction) that spans every statement the operation needs to be
   atomic with.

## Scope discipline (historical — Phase 0 only, do not follow as current)

This module was explicitly read-only for Phase 0 (see file docstrings
from that phase). It is no longer read-only: TASK-0002 (Phase 1) added
mutating endpoints and real `AgentConfigVersion` persistence
(`repository.py` now has six mutating methods — create_agent,
rename_agent, duplicate_agent, set_agent_status, upsert_draft_config,
publish_draft_config; see `.harness/learned/repo-model/index.yaml`).
Check the current phase's task ledger, not this section, before deciding
whether a mutating endpoint is in scope.

## Required check

New routes touching persisted data must satisfy `INV-QA-0001` — a
browser-level assertion, not just a passing unit test.
