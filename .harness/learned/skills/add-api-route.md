# Skill: add an API route

Derived from `src/enterprise_support_agent/api/routes/v1.py` and
`src/enterprise_support_agent/api/repository.py` as they actually exist.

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
8. **Connections are opened and closed per call** inside each repository
   method (`asyncpg.connect(...)` / `finally: await connection.close()`).
   Do not introduce a pooled/global connection without an explicit ADR —
   this project's current phase intentionally keeps it simple.

## Scope discipline

This module is explicitly read-only for Phase 0 (see file docstrings).
Do not add mutating endpoints (create/rename/archive) or real
`AgentConfigVersion` persistence without checking whether that's still
Phase 1-owned — grep the docstrings in `v1.py` and `repository.py`
first; they say what's out of scope and why.

## Required check

New routes touching persisted data must satisfy `INV-QA-0001` — a
browser-level assertion, not just a passing unit test.
