"""`/health` (liveness) and `/ready` (readiness). Liveness answers "is the
process up"; it must never depend on anything external. Readiness answers
"can this process serve traffic" and must actually reach Postgres and
Redis — a readiness probe that returns a constant is worse than none
(Phase 0 spec, hard constraint)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import asyncpg
import redis.asyncio as redis_asyncio
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from enterprise_support_agent.api.config import Settings, get_settings

router = APIRouter()


class ReadinessCheck(Protocol):
    """One dependency a readiness probe verifies. `name` identifies it in
    the failure details; `check` raises on failure, returns on success."""

    name: str

    async def check(self) -> None: ...


@dataclass
class PostgresReadinessCheck:
    settings: Settings
    name: str = "postgres"

    async def check(self) -> None:
        connection = await asyncpg.connect(self.settings.database_url, timeout=2)
        try:
            await connection.fetchval("SELECT 1")
        finally:
            await connection.close()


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


def get_readiness_checks(settings: Settings = Depends(get_settings)) -> list[ReadinessCheck]:
    return [PostgresReadinessCheck(settings), RedisReadinessCheck(settings)]


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(checks: list[ReadinessCheck] = Depends(get_readiness_checks)) -> JSONResponse:
    failures: dict[str, str] = {}
    for check in checks:
        try:
            await check.check()
        except Exception as exc:  # noqa: BLE001 - readiness must classify by name, not exception type
            failures[check.name] = str(exc)

    if failures:
        return JSONResponse(status_code=503, content={"status": "not_ready", "failures": failures})
    return JSONResponse(status_code=200, content={"status": "ready"})
