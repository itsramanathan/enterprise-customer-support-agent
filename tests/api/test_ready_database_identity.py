"""TASK-0006 (P2-033), risk claim 1: `GET /ready` carries a non-secret
database instance identity, and that value never leaks the DSN, host,
port, user or password (INV-SEC-0001 shape — same discipline as
`Settings.database_fingerprint`'s redaction, `tests/harness/
test_gate_uses_settings.py`).

Two layers, same shape `tests/api/test_infra_semantics.py` already uses:
offline unit tests against a fake `DatabaseIdentityProvider` (route
wiring, error handling), and one `@pytest.mark.infra` test against the
real compose Postgres proving the actual `pg_control_system()` +
`current_database()` query, and stability across two calls.
"""
from __future__ import annotations

import asyncio
import re

import asyncpg
import pytest
from fastapi.testclient import TestClient

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.database_identity import compute_database_identity
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.routes.health import (
    DatabaseIdentityProvider,
    get_database_identity_provider,
    get_readiness_checks,
)

from .conftest import _skip_blocking, infra_settings  # noqa: F401 - infra_settings is a fixture

_IDENTITY_SHAPE = re.compile(r"^[0-9a-f]{16}$")


class _FakeReadyCheck:
    def __init__(self, name: str, *, healthy: bool = True) -> None:
        self.name = name
        self._healthy = healthy

    async def check(self) -> None:
        if not self._healthy:
            raise ConnectionError(f"{self.name} is unreachable")


class _FakeIdentityProvider:
    def __init__(self, value: str) -> None:
        self._value = value

    async def identity(self) -> str:
        return self._value


class _RaisingIdentityProvider:
    async def identity(self) -> str:
        raise PermissionError("permission denied for function pg_control_system")


def _client(identity_provider: DatabaseIdentityProvider) -> TestClient:
    app = create_app(Settings())
    app.dependency_overrides[get_readiness_checks] = lambda: [
        _FakeReadyCheck("postgres"),
        _FakeReadyCheck("redis"),
    ]
    app.dependency_overrides[get_database_identity_provider] = lambda: identity_provider
    return TestClient(app)


# --- offline: shape, wiring, never a secret --------------------------------


def test_ready_payload_carries_database_identity() -> None:
    client = _client(_FakeIdentityProvider("abcdef0123456789"))

    body = client.get("/ready").json()

    assert body["status"] == "ready"
    assert body["database_identity"] == "abcdef0123456789"


def test_ready_payload_never_contains_a_dsn_shaped_value() -> None:
    """The identity is a bare hex digest — it must never contain `://`,
    `@`, or any of the compose credentials/host/port, however the
    provider is implemented."""
    real_dsn = Settings().database_url
    assert real_dsn is not None
    client = _client(_FakeIdentityProvider(compute_database_identity("fake-instance", "fake-db")))

    body = client.get("/ready").json()
    payload_text = str(body)

    assert "://" not in payload_text
    assert "@" not in payload_text
    assert real_dsn not in payload_text
    assert "support_agent_dev_only" not in payload_text  # the compose password, if it ever leaked in


def test_ready_identity_is_stable_across_two_calls() -> None:
    client = _client(_FakeIdentityProvider(compute_database_identity("same-instance", "same-db")))

    first = client.get("/ready").json()["database_identity"]
    second = client.get("/ready").json()["database_identity"]

    assert first == second


def test_ready_returns_500_and_never_falls_back_when_identity_check_fails() -> None:
    """A role lacking permission on pg_control_system() (or any other
    identity-query failure) must fail legibly, not silently substitute a
    DSN-derived guess — that guess is exactly the kind of independently-
    re-derived value the class of defect (TASK-0006 analysis `why`) is
    about."""
    client = _client(_RaisingIdentityProvider())

    response = client.get("/ready")
    body = response.json()

    assert response.status_code == 500
    assert body["status"] == "error"
    assert "database_identity" not in body


def test_compute_database_identity_matches_shape_and_is_deterministic() -> None:
    first = compute_database_identity(1234567890123456789, "support_agent")
    second = compute_database_identity(1234567890123456789, "support_agent")
    different_db = compute_database_identity(1234567890123456789, "some_other_db")

    assert _IDENTITY_SHAPE.match(first), f"{first!r} is not a 16-char lowercase hex digest"
    assert first == second
    assert first != different_db


# --- infra: the real query, against real compose Postgres ------------------

@pytest.mark.infra
def test_ready_identity_against_real_postgres_is_a_hex_digest_and_stable(
    infra_settings: Settings,
) -> None:
    from enterprise_support_agent.api.routes.health import PostgresIdentityProvider

    # Pool creation, use, and close all inside ONE asyncio.run() call — a
    # pool is bound to the loop that created it (tests/api/conftest.py's
    # module docstring), and this test's own asyncio.run() would open a
    # SEPARATE loop from any fixture-scoped one.
    async def _identities() -> tuple[str, str]:
        pool = await asyncio.wait_for(
            asyncpg.create_pool(infra_settings.database_url, min_size=1, max_size=2), timeout=5.0
        )
        try:
            provider = PostgresIdentityProvider(pool=pool)
            return await provider.identity(), await provider.identity()
        finally:
            await pool.close()

    try:
        first, second = asyncio.run(_identities())
    except (OSError, asyncio.TimeoutError, asyncpg.PostgresError) as exc:
        _skip_blocking(_FakeRequestForSkip(), infra_settings, exc)  # type: ignore[arg-type]
        return  # pragma: no cover

    assert _IDENTITY_SHAPE.match(first), f"{first!r} is not a 16-char lowercase hex digest"
    assert first == second, "the same instance must report the same identity across two calls"


class _FakeRequestForSkip:
    class _Node:
        nodeid = "test_ready_database_identity::infra"

    node = _Node()
