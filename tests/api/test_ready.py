"""`/ready` must actually check its dependencies rather than returning a
constant (Phase 0 hard constraint). Fakes stand in for Postgres/Redis so
this runs offline with no live database or network."""
from __future__ import annotations

from fastapi.testclient import TestClient

from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.routes.health import get_readiness_checks


class _FakeCheck:
    def __init__(self, name: str, *, healthy: bool) -> None:
        self.name = name
        self._healthy = healthy

    async def check(self) -> None:
        if not self._healthy:
            raise ConnectionError(f"{self.name} is unreachable")


def _client_with_checks(*checks: _FakeCheck) -> TestClient:
    app = create_app(Settings())
    app.dependency_overrides[get_readiness_checks] = lambda: list(checks)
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
    assert response.json() == {"status": "ready"}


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
