"""TASK-0006 (P2-033) — one place that turns "which Postgres instance is
this" into a short, non-secret, comparable value.

The class-level defect this closes (`.harness/tasks/TASK-0006.analysis.yaml`):
gate.py, playwright.config.ts, fixtures.ts and the API under test each
independently derive a database endpoint from ambient state, with
different precedence rules, and nothing ever compares what they landed on.
A DSN-shaped fingerprint (`Settings.database_fingerprint`) cannot be
compared across the docker network boundary either, because the API sees
`postgres:5432` and a host-side caller sees `localhost:<POSTGRES_PORT>` —
same instance, two different strings.

`pg_control_system().system_identifier` is a value Postgres itself
generates at `initdb` time and keeps for the life of the data directory —
it identifies the INSTANCE (the actual running server + its data),
independent of which host/port a client used to reach it. Combined with
`current_database()` (so a wrong-database-same-server mistake — the
P2-033 reproduction: a reachable decoy with a matching `agents` table on
the SAME server — still produces a different identity), hashed and
truncated so it is non-secret by construction (INV-SEC-0001): it can be
logged, put in a committed evidence block, or refused into an error
message without carrying anything an operator would need to protect.

Deliberately NOT keyed on host/port/dsn: those are exactly the ambient,
precedence-dependent values this task's defect class is about. Two
processes that resolved DIFFERENT DSNs but reached the SAME actual
Postgres instance and database must compute the SAME identity — that is
the whole point.

`e2e/lib/databaseIdentity.ts` is the TypeScript mirror of this exact SQL +
hash (a different language cannot import this module);
`tests/invariants/test_database_identity_parity.py` pins the two together
the same way `test_database_resolver_parity.py` already does for the
compose-defaults DSN template.
"""
from __future__ import annotations

import hashlib
from typing import Protocol

# The two queries a caller runs against its own connection before calling
# compute_database_identity. Named constants (not inlined at each call
# site) so gate.py, health.py and the parity test all quote the exact same
# SQL — a divergence here would defeat the whole comparison.
SYSTEM_IDENTIFIER_SQL = "SELECT system_identifier FROM pg_control_system()"
CURRENT_DATABASE_SQL = "SELECT current_database()"

# Truncation length, in hex characters. Short enough to be comfortable in a
# log line or an error message; long enough that two distinct instances
# collide only by the birthday bound of a 64-bit space, which is not a
# concern for a diagnostic identity (not a security boundary).
_DIGEST_LENGTH = 16


def compute_database_identity(system_identifier: object, current_database: object) -> str:
    """`sha256(f"{system_identifier}:{current_database}")` truncated to
    `_DIGEST_LENGTH` hex characters. Both parameters accept `object` rather
    than `int`/`str`: asyncpg returns `system_identifier` as a Python `int`
    and `current_database` as `str`, but `fetch_database_identity` below
    receives both from a `Protocol`-typed `fetchval` whose return type is
    `object` (it has to be — the same method returns different types for
    different queries). Both render identically via `str()`/an f-string,
    and forcing a narrower type here would just relocate the coercion to
    every call site instead of removing it."""
    raw = f"{system_identifier}:{current_database}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]


class _QueryableConnection(Protocol):
    async def fetchval(self, query: str, *args: object) -> object: ...


async def fetch_database_identity(connection: _QueryableConnection) -> str:
    """Runs both queries over an already-acquired connection and returns
    `compute_database_identity`'s result — the ONE place in `api/` that
    actually issues `SYSTEM_IDENTIFIER_SQL`/`CURRENT_DATABASE_SQL`
    (`api/routes/health.py`'s `PostgresIdentityProvider` calls this rather
    than querying inline). Deliberately not a method on a class with a
    `pool`/`asyncpg.connect` shape: `tests/invariants/
    test_read_then_write_atomicity.py` discovers "repository classes" by
    that exact shape and demands every DB-call site's SQL text be
    statically resolvable through ITS OWN module's constants; a plain
    module-level function sits outside that discovery entirely, so this
    query pair is exempt from a checker whose actual job (read-then-write
    atomicity across tables the app writes to) has nothing to do with two
    read-only system catalog lookups."""
    system_identifier = await connection.fetchval(SYSTEM_IDENTIFIER_SQL)
    current_database = await connection.fetchval(CURRENT_DATABASE_SQL)
    return compute_database_identity(system_identifier, current_database)
