"""`/api/v1/auth/*` (spec §6): login sets the session cookie and returns
the same body as `/me`; logout clears it; `/me` reflects the caller's
memberships. Offline: fake identity provider + fake repository, no
network, no live database."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import MembershipRow
from enterprise_support_agent.ports.identity_provider import UserRecord

SETTINGS = Settings(session_secret="a" * 32)
USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)


class _FakeIdentityProvider:
    def authenticate(self, *, email: str, secret: str | None) -> UserRecord | None:
        if email == "demo@acme.com":
            return UserRecord(id=USER_ID, email=email)
        return None


class _FakeRepository:
    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return workspace_id == WORKSPACE_ID

    async def list_agents(self, workspace_id: uuid.UUID) -> list:  # type: ignore[type-arg]
        return []

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID):  # type: ignore[no-untyped-def]
        return None

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        if workspace_id == WORKSPACE_ID and user_id == USER_ID:
            return MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=USER_ID, role="owner")
        return None

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        if user_id == USER_ID:
            return [MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=USER_ID, role="owner")]
        return []


def _client() -> TestClient:
    from enterprise_support_agent.api.routes.auth import get_identity_provider
    from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

    app = create_app(SETTINGS)
    app.dependency_overrides[get_identity_provider] = lambda: _FakeIdentityProvider()
    app.dependency_overrides[get_repository_for_tenancy] = lambda: _FakeRepository()
    return TestClient(app)


def test_login_sets_cookie_and_returns_user_and_workspaces() -> None:
    client = _client()

    response = client.post("/api/v1/auth/login", json={"email": "demo@acme.com"})

    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "demo@acme.com"
    assert body["workspaces"] == [{"id": str(WORKSPACE_ID), "name": "Demo", "role": "owner"}]
    assert auth.SESSION_COOKIE in response.cookies


def test_login_with_unknown_email_is_rejected() -> None:
    client = _client()

    response = client.post("/api/v1/auth/login", json={"email": "nobody@acme.com"})

    assert response.status_code == 401


def test_me_reflects_the_logged_in_user() -> None:
    client = _client()
    client.post("/api/v1/auth/login", json={"email": "demo@acme.com"})

    response = client.get("/api/v1/auth/me")

    assert response.status_code == 200
    assert response.json()["user"]["email"] == "demo@acme.com"


def test_me_without_a_session_is_401() -> None:
    client = _client()

    response = client.get("/api/v1/auth/me")

    assert response.status_code == 401


def test_logout_clears_the_session() -> None:
    client = _client()
    client.post("/api/v1/auth/login", json={"email": "demo@acme.com"})

    logout_response = client.post("/api/v1/auth/logout")
    me_response = client.get("/api/v1/auth/me")

    assert logout_response.status_code == 204
    assert me_response.status_code == 401


def test_login_with_a_non_object_json_body_is_422_not_500() -> None:
    client = _client()

    bad_bodies: list[object] = [[], "x", 3]
    for bad_body in bad_bodies:
        response = client.post("/api/v1/auth/login", json=bad_body)
        assert response.status_code == 422, bad_body
        assert response.json()["code"] == "validation_error"


def test_login_with_missing_email_is_422() -> None:
    client = _client()

    response = client.post("/api/v1/auth/login", json={})

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_login_with_whitespace_only_email_is_422() -> None:
    client = _client()

    response = client.post("/api/v1/auth/login", json={"email": "   "})

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_login_with_non_string_email_is_422() -> None:
    client = _client()

    response = client.post("/api/v1/auth/login", json={"email": 123})

    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_list_workspaces_returns_only_the_callers_memberships() -> None:
    client = _client()
    client.post("/api/v1/auth/login", json={"email": "demo@acme.com"})

    response = client.get("/api/v1/workspaces")

    assert response.status_code == 200
    assert response.json() == {"workspaces": [{"id": str(WORKSPACE_ID), "name": "Demo", "role": "owner"}]}
