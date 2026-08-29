"""The three read-only endpoints the frontend dashboard calls
(`frontend/src/lib/api-client.ts`): agent list, agent detail, agent
config. A fake repository stands in for Postgres so this runs offline —
no network, no live database.

Slice 1 (spec §3) put these behind `require_membership`: `_client` now
issues a real signed session and seeds the fake repository with a
membership so the caller is a member of `WORKSPACE_ID`, matching what a
real request would need to reach these handlers at all."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow

SETTINGS = Settings(session_secret="a" * 32)
CALLER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000cc")
WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000099")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
UNKNOWN_AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000099")

_NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)
DEMO_AGENT = AgentRow(
    id=AGENT_ID,
    workspace_id=WORKSPACE_ID,
    name="Demo Agent",
    status="draft",
    created_at=_NOW,
    updated_at=_NOW,
)


class _FakeRepository:
    def __init__(self, *, workspaces: set[uuid.UUID], agents: list[AgentRow]) -> None:
        self._workspaces = workspaces
        self._agents = agents

    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return workspace_id in self._workspaces

    async def list_agents(self, workspace_id: uuid.UUID) -> list[AgentRow]:
        return [agent for agent in self._agents if agent.workspace_id == workspace_id]

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        for agent in self._agents:
            if agent.workspace_id == workspace_id and agent.id == agent_id:
                return agent
        return None

    async def get_active_config(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> None:
        # None of this file's fixtures ever publish a version (Phase 1
        # ships no persistence for that yet at the time these tests were
        # written) — slice 2's own tests in test_agent_config_and_lifecycle.py
        # cover the populated case.
        return None

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        if user_id == CALLER_USER_ID and workspace_id in self._workspaces:
            return MembershipRow(workspace_id=workspace_id, workspace_name="Demo", user_id=user_id, role="owner")
        return None

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        if user_id != CALLER_USER_ID:
            return []
        return [
            MembershipRow(workspace_id=ws, workspace_name="Demo", user_id=user_id, role="owner")
            for ws in self._workspaces
        ]


def _client(repository: _FakeRepository) -> TestClient:
    from enterprise_support_agent.api.routes.v1 import get_repository

    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository] = lambda: repository
    client = TestClient(app)
    cookie = auth.issue_session(user_id=CALLER_USER_ID, email="caller@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def test_list_agents_returns_the_seeded_agent() -> None:
    client = _client(_FakeRepository(workspaces={WORKSPACE_ID}, agents=[DEMO_AGENT]))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents")

    assert response.status_code == 200
    body = response.json()
    assert [agent["id"] for agent in body["agents"]] == [str(AGENT_ID)]


def test_list_agents_is_200_empty_list_for_a_workspace_with_no_agents() -> None:
    client = _client(_FakeRepository(workspaces={WORKSPACE_ID}, agents=[]))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents")

    assert response.status_code == 200
    assert response.json() == {"agents": []}


def test_list_agents_404s_for_an_unknown_workspace() -> None:
    client = _client(_FakeRepository(workspaces={WORKSPACE_ID}, agents=[DEMO_AGENT]))

    response = client.get(f"/api/v1/workspaces/{OTHER_WORKSPACE_ID}/agents")

    body = response.json()
    assert response.status_code == 404
    assert set(body.keys()) == {"code", "message", "request_id"}


def test_get_agent_returns_the_agent() -> None:
    client = _client(_FakeRepository(workspaces={WORKSPACE_ID}, agents=[DEMO_AGENT]))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}")

    assert response.status_code == 200
    assert response.json()["agent"]["id"] == str(AGENT_ID)


def test_get_agent_404s_for_an_unknown_agent() -> None:
    client = _client(_FakeRepository(workspaces={WORKSPACE_ID}, agents=[DEMO_AGENT]))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{UNKNOWN_AGENT_ID}")

    assert response.status_code == 404


def test_get_agent_config_is_null_when_nothing_is_published() -> None:
    client = _client(_FakeRepository(workspaces={WORKSPACE_ID}, agents=[DEMO_AGENT]))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{AGENT_ID}/config")

    assert response.status_code == 200
    assert response.json() == {"config": None}


def test_get_agent_config_404s_when_the_agent_itself_is_missing() -> None:
    client = _client(_FakeRepository(workspaces={WORKSPACE_ID}, agents=[DEMO_AGENT]))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents/{UNKNOWN_AGENT_ID}/config")

    assert response.status_code == 404
