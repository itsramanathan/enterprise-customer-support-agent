"""`require_membership` (spec §3): non-membership is 404 with a body
byte-identical to an unknown workspace, never 403 — a 403 would tell an
attacker the workspace exists. No session at all is 401. A member whose
role is below the route's `role_at_least` is refused (spec gap: §3 does
not name a status for this case; we use 403/`forbidden` since the caller
already knows the workspace exists from a successful GET). Offline: a
fake repository stands in for Postgres, no network, no live database."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.errors import install_error_handlers
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow
from enterprise_support_agent.api.request_context import RequestIdMiddleware
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy, require_membership

SETTINGS = Settings(session_secret="a" * 32)
WORKSPACE_A = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
WORKSPACE_B = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
UNKNOWN_WORKSPACE = uuid.UUID("00000000-0000-0000-0000-000000000fff")
AGENT_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
MEMBER_USER = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
VIEWER_USER = uuid.UUID("00000000-0000-0000-0000-0000000000bb")
NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)

_NOW = datetime(2026, 8, 22, tzinfo=timezone.utc)
DEMO_AGENT = AgentRow(
    id=AGENT_ID,
    workspace_id=WORKSPACE_A,
    name="Demo Agent",
    status="draft",
    created_at=_NOW,
    updated_at=_NOW,
)


class _FakeRepository:
    def __init__(self, *, memberships: list[MembershipRow], agents: list[AgentRow]) -> None:
        self._memberships = memberships
        self._agents = agents

    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return any(m.workspace_id == workspace_id for m in self._memberships)

    async def list_agents(self, workspace_id: uuid.UUID) -> list[AgentRow]:
        return [a for a in self._agents if a.workspace_id == workspace_id]

    async def get_agent(self, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> AgentRow | None:
        for a in self._agents:
            if a.workspace_id == workspace_id and a.id == agent_id:
                return a
        return None

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        for m in self._memberships:
            if m.workspace_id == workspace_id and m.user_id == user_id:
                return m
        return None

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        return [m for m in self._memberships if m.user_id == user_id]


def _cookie_for(user_id: uuid.UUID) -> str:
    return auth.issue_session(user_id=user_id, email="u@acme.com", settings=SETTINGS, now=lambda: NOW)


def _client_for_v1(repository: _FakeRepository) -> TestClient:
    from enterprise_support_agent.api.routes.v1 import get_repository

    app = create_app(SETTINGS, now=lambda: NOW)
    app.dependency_overrides[get_repository] = lambda: repository
    return TestClient(app)


def test_no_session_at_all_is_401() -> None:
    repository = _FakeRepository(memberships=[], agents=[])
    client = _client_for_v1(repository)

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_A}/agents")

    assert response.status_code == 401
    assert response.json()["code"] == "unauthenticated"


def test_member_of_workspace_a_requesting_workspace_b_gets_404_identical_to_unknown_workspace() -> None:
    # Same target workspace_id in both requests, so the response bodies can
    # be compared byte-for-byte: one repository has that workspace_id owned
    # by someone else (it genuinely exists), the other has never heard of
    # it. `require_membership` must not distinguish the two.
    other_user = uuid.uuid4()
    workspace_exists_elsewhere = _FakeRepository(
        memberships=[
            MembershipRow(workspace_id=WORKSPACE_A, workspace_name="A", user_id=MEMBER_USER, role="viewer"),
            MembershipRow(workspace_id=WORKSPACE_B, workspace_name="B", user_id=other_user, role="owner"),
        ],
        agents=[],
    )
    workspace_truly_unknown = _FakeRepository(
        memberships=[MembershipRow(workspace_id=WORKSPACE_A, workspace_name="A", user_id=MEMBER_USER, role="viewer")],
        agents=[],
    )
    cookie = _cookie_for(MEMBER_USER)
    request_id = "req-fixed-1"

    client_a = _client_for_v1(workspace_exists_elsewhere)
    client_a.cookies.set(auth.SESSION_COOKIE, cookie)
    response_exists_elsewhere = client_a.get(
        f"/api/v1/workspaces/{WORKSPACE_B}/agents", headers={"X-Request-ID": request_id}
    )

    client_b = _client_for_v1(workspace_truly_unknown)
    client_b.cookies.set(auth.SESSION_COOKIE, cookie)
    response_truly_unknown = client_b.get(
        f"/api/v1/workspaces/{WORKSPACE_B}/agents", headers={"X-Request-ID": request_id}
    )

    assert response_exists_elsewhere.status_code == 404
    assert response_truly_unknown.status_code == 404
    assert response_exists_elsewhere.text == response_truly_unknown.text


def test_member_can_read_their_own_workspace() -> None:
    repository = _FakeRepository(
        memberships=[MembershipRow(workspace_id=WORKSPACE_A, workspace_name="A", user_id=MEMBER_USER, role="viewer")],
        agents=[DEMO_AGENT],
    )
    client = _client_for_v1(repository)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(MEMBER_USER))

    response = client.get(f"/api/v1/workspaces/{WORKSPACE_A}/agents")

    assert response.status_code == 200
    assert [a["id"] for a in response.json()["agents"]] == [str(AGENT_ID)]


def test_viewer_is_refused_a_mutation() -> None:
    # Slice 1's frozen surface (§6) ships no mutation route yet; test the
    # dependency directly against a throwaway route mounted the same way
    # a real mutating route would use it.
    repository = _FakeRepository(
        memberships=[MembershipRow(workspace_id=WORKSPACE_A, workspace_name="A", user_id=VIEWER_USER, role="viewer")],
        agents=[],
    )
    app = FastAPI()
    app.state.settings = SETTINGS
    app.state.now = lambda: NOW
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository

    @app.post("/workspaces/{workspace_id}/mutate")
    async def mutate(membership: MembershipRow = Depends(require_membership(role_at_least="editor"))) -> dict[str, str]:
        return {"ok": "true"}

    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(VIEWER_USER))

    response = client.post(f"/workspaces/{WORKSPACE_A}/mutate")

    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


def test_editor_passes_an_editor_gated_route() -> None:
    editor_user = uuid.uuid4()
    repository = _FakeRepository(
        memberships=[MembershipRow(workspace_id=WORKSPACE_A, workspace_name="A", user_id=editor_user, role="editor")],
        agents=[],
    )
    app = FastAPI()
    app.state.settings = SETTINGS
    app.state.now = lambda: NOW
    app.add_middleware(RequestIdMiddleware)
    install_error_handlers(app)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: repository

    @app.post("/workspaces/{workspace_id}/mutate")
    async def mutate(membership: MembershipRow = Depends(require_membership(role_at_least="editor"))) -> dict[str, str]:
        return {"ok": "true"}

    client = TestClient(app)
    client.cookies.set(auth.SESSION_COOKIE, _cookie_for(editor_user))

    response = client.post(f"/workspaces/{WORKSPACE_A}/mutate")

    assert response.status_code == 200


# --- clock seam regression (TASK-0011 (c) fix, 2026-08-29) -----------------


def test_a_pinned_session_expires_once_the_apps_shared_clock_advances_past_the_ttl() -> None:
    """Proves the seam is real, not just quiet: a cookie issued at a
    pinned `NOW` is valid against an app whose clock is pinned to that
    SAME `NOW` (issuer and verifier agree), and correctly 401s once the
    app's clock (still injected, never real wall-clock) is advanced past
    `SESSION_TTL_SECONDS` — proving `create_app`'s `now=` parameter
    actually reaches `require_session`'s verification path, not merely
    that nothing crashes."""
    repository = _FakeRepository(
        memberships=[MembershipRow(workspace_id=WORKSPACE_A, workspace_name="A", user_id=MEMBER_USER, role="viewer")],
        agents=[DEMO_AGENT],
    )
    cookie = auth.issue_session(user_id=MEMBER_USER, email="u@acme.com", settings=SETTINGS, now=lambda: NOW)

    from enterprise_support_agent.api.routes.v1 import get_repository

    # Same clock for issuance and verification -> still valid.
    fresh_app = create_app(SETTINGS, now=lambda: NOW)
    fresh_app.dependency_overrides[get_repository] = lambda: repository
    fresh_client = TestClient(fresh_app)
    fresh_client.cookies.set(auth.SESSION_COOKIE, cookie)
    fresh_response = fresh_client.get(f"/api/v1/workspaces/{WORKSPACE_A}/agents")
    assert fresh_response.status_code == 200, fresh_response.text

    # The SAME cookie, but the app's shared clock has moved past the TTL
    # -- this is what actually happened in real wall-clock time to every
    # fixture that pinned NOW and let verification default to real time;
    # reproduced here deterministically, with no dependency on what day
    # this test happens to run.
    later = NOW + timedelta(seconds=auth.SESSION_TTL_SECONDS + 1)
    expired_app = create_app(SETTINGS, now=lambda: later)
    expired_app.dependency_overrides[get_repository] = lambda: repository
    expired_client = TestClient(expired_app)
    expired_client.cookies.set(auth.SESSION_COOKIE, cookie)
    expired_response = expired_client.get(f"/api/v1/workspaces/{WORKSPACE_A}/agents")
    assert expired_response.status_code == 401, expired_response.text
    assert expired_response.json()["code"] == "unauthenticated"
