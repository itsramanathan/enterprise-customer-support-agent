"""`/ready` must actually check its dependencies rather than returning a
constant (Phase 0 hard constraint). Fakes stand in for Postgres/Redis so
this runs offline with no live database or network."""
from __future__ import annotations

from fastapi.testclient import TestClient

from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.routes.health import get_database_identity_provider, get_readiness_checks

# TASK-0006: /ready now also depends on a DatabaseIdentityProvider. This
# file is about the pass/fail wiring of `checks`, not about the identity
# value itself (see tests/api/test_ready_database_identity.py for that) —
# a fixed fake here keeps these tests offline and focused.
_FAKE_IDENTITY = "0" * 16


class _FakeCheck:
    def __init__(self, name: str, *, healthy: bool) -> None:
        self.name = name
        self._healthy = healthy

    async def check(self) -> None:
        if not self._healthy:
            raise ConnectionError(f"{self.name} is unreachable")


class _FakeIdentityProvider:
    async def identity(self) -> str:
        return _FAKE_IDENTITY


def _client_with_checks(*checks: _FakeCheck) -> TestClient:
    app = create_app(Settings())
    app.dependency_overrides[get_readiness_checks] = lambda: list(checks)
    app.dependency_overrides[get_database_identity_provider] = lambda: _FakeIdentityProvider()
    return TestClient(app)


def test_health_never_touches_dependencies() -> None:
    client = create_app_client_without_ready_override()

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def create_app_client_without_ready_override() -> TestClient:
    return TestClient(create_app(Settings()))


def test_ready_is_200_when_all_dependencies_are_up() -> None:
    client = _client_with_checks(
        _FakeCheck("postgres", healthy=True),
        _FakeCheck("redis", healthy=True),
    )

    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database_identity": _FAKE_IDENTITY}


def test_ready_is_503_and_names_the_failing_dependency() -> None:
    client = _client_with_checks(
        _FakeCheck("postgres", healthy=True),
        _FakeCheck("redis", healthy=False),
    )

    response = client.get("/ready")

    body = response.json()
    assert response.status_code == 503
    assert body["status"] == "not_ready"
    assert "redis" in body["failures"]
    assert "postgres" not in body["failures"]
    # postgres itself passed, so the identity is still surfaced even though
    # overall readiness is 503 for an unrelated dependency (health.py).
    assert body["database_identity"] == _FAKE_IDENTITY


def test_ready_omits_identity_when_postgres_itself_is_down() -> None:
    client = _client_with_checks(
        _FakeCheck("postgres", healthy=False),
        _FakeCheck("redis", healthy=True),
    )

    response = client.get("/ready")

    body = response.json()
    assert response.status_code == 503
    assert "postgres" in body["failures"]
    assert "database_identity" not in body
