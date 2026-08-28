"""`/health` (liveness) and `/ready` (readiness). Liveness answers "is the
process up"; it must never depend on anything external. Readiness answers
"can this process serve traffic" and must actually reach Postgres and
Redis — a readiness probe that returns a constant is worse than none
(Phase 0 spec, hard constraint).

TASK-0004 prerequisite: `PostgresReadinessCheck` acquires from the app's
lifespan-managed pool (`api/main.py`'s `_lifespan`, `request.app.state.pool`)
instead of opening its own per-call `asyncpg` connection, same as every
other DB-touching call in `api/` now does. It keeps its own explicit 2s
`acquire(timeout=...)` regardless — a slow/exhausted pool is exactly the
kind of "can this process serve traffic" fact readiness exists to
surface, and the pool being shared with request handlers must never let
one slow probe block behind unrelated request traffic for longer than
readiness's own budget."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import asyncpg
import redis.asyncio as redis_asyncio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from enterprise_support_agent.api.config import Settings, get_settings
from enterprise_support_agent.api.database_identity import fetch_database_identity

router = APIRouter()
logger = logging.getLogger(__name__)


class ReadinessCheck(Protocol):
    """One dependency a readiness probe verifies. `name` identifies it in
    the failure details; `check` raises on failure, returns on success."""

    name: str

    async def check(self) -> None: ...


@dataclass
class PostgresReadinessCheck:
    pool: asyncpg.Pool
    name: str = "postgres"

    async def check(self) -> None:
        connection = await self.pool.acquire(timeout=2)
        try:
            await connection.fetchval("SELECT 1")
        finally:
            await self.pool.release(connection)


@dataclass
class RedisReadinessCheck:
    settings: Settings
    name: str = "redis"

    async def check(self) -> None:
        client = redis_asyncio.from_url(self.settings.redis_url, socket_timeout=2)
        try:
            await client.ping()
        finally:
            await client.aclose()


class DatabaseIdentityProvider(Protocol):
    """TASK-0006 (P2-033) — computes the non-secret instance identity
    exposed on `/ready`. Kept separate from `ReadinessCheck` (rather than
    folded into `PostgresReadinessCheck`) because it answers a different
    question: not "is Postgres reachable" but "which Postgres instance +
    database is this, in a form comparable across processes/hosts" — a
    fact the e2e preflight (`e2e/global-setup.ts`) and `gate.py` both need
    to compare against their OWN connection's identity."""

    async def identity(self) -> str: ...


@dataclass
class PostgresIdentityProvider:
    pool: asyncpg.Pool

    async def identity(self) -> str:
        """Raises on any failure — including a role lacking permission on
        `pg_control_system()` — rather than falling back to a DSN-derived
        value. A fallback here would silently reintroduce exactly the bug
        this exists to close: two processes agreeing on an identity for
        the wrong reason (both computed it from ambient connection
        parameters) rather than the right one (both actually asked the
        same server)."""
        connection = await self.pool.acquire(timeout=2)
        try:
            return await fetch_database_identity(connection)
        finally:
            await self.pool.release(connection)


def get_readiness_checks(request: Request, settings: Settings = Depends(get_settings)) -> list[ReadinessCheck]:
    return [PostgresReadinessCheck(request.app.state.pool), RedisReadinessCheck(settings)]


def get_database_identity_provider(request: Request) -> DatabaseIdentityProvider:
    return PostgresIdentityProvider(pool=request.app.state.pool)


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(
    checks: list[ReadinessCheck] = Depends(get_readiness_checks),
    identity_provider: DatabaseIdentityProvider = Depends(get_database_identity_provider),
) -> JSONResponse:
    failures: dict[str, str] = {}
    for check in checks:
        try:
            await check.check()
        except Exception as exc:  # noqa: BLE001 - readiness must classify by name, not exception type
            failures[check.name] = str(exc)

    # Computed whenever postgres itself is reachable — including when
    # readiness is otherwise 503 for an unrelated dependency (redis) — so a
    # caller comparing identities does not also need postgres AND redis AND
    # everything else to be up. Never attempted when postgres itself
    # failed: there is nothing to ask an unreachable connection for an
    # identity.
    database_identity: str | None = None
    if "postgres" not in failures:
        try:
            database_identity = await identity_provider.identity()
        except Exception as exc:  # noqa: BLE001 - must fail legibly, never fall back to a guess
            logger.error(
                "GET /ready: database identity check failed (%s: %s) — refusing rather than "
                "falling back to a DSN-derived value",
                exc.__class__.__name__,
                exc,
            )
            return JSONResponse(
                status_code=500,
                content={"status": "error", "detail": "database identity check failed"},
            )

    if failures:
        content: dict[str, object] = {"status": "not_ready", "failures": failures}
        if database_identity is not None:
            content["database_identity"] = database_identity
        return JSONResponse(status_code=503, content=content)

    return JSONResponse(status_code=200, content={"status": "ready", "database_identity": database_identity})
