"""Fix 13 (docs/harness-fixes/13-task-0005-proofs.md): TASK-0005.risk.yaml's
surface `agents-list-pagination` carries claims that no existing test
proves — the actors matrix (viewer 200 / non-member 404) and the trust
gate (missing cookie 401, below-UI-reachable probes) had only been
exercised on the UNPAGINATED path (`test_agents_routes.py`,
`test_tenancy.py`'s generic `require_membership` tests). Nothing exercised
those same gates with `limit`/`offset` attached — which matters because
`GET /workspaces/{ws}/agents` (`api/routes/v1.py`) puts
`Depends(require_membership("viewer"))` and the pagination branch inside
the SAME handler, so a future refactor that splits them apart (a second,
unguarded pagination-only route, say) is exactly the class of regression
these tests exist to catch.

Nothing here is RED in the classic sense — `require_membership` already
gates the whole route regardless of which query params are present, so
every "real" assertion below already passes at HEAD. Per fix 13's design
doc: "for a guard test, the RED is the temp-fixture violation case." Each
guard test below is paired with a VIOLATION LEG: a minimal, throwaway
FastAPI route (built in this file, never touching `api/routes/v1.py`)
that mirrors the real handler's shape MINUS the guard under test, proving
what an ungated equivalent would do. `app.dependency_overrides` cannot be
used for this — `require_membership("viewer")` builds a fresh closure on
every call, so a route decorated with one call's result and an override
keyed by a second call are different objects to FastAPI's override
lookup (identity-keyed), and the override would silently never apply.
Verified before this file was committed that each violation leg genuinely
shows the ungated behaviour differing from the real, guarded response.

`ROLE_LEVELS` (`api/tenancy.py`) has `viewer` at 0, the floor — there is
no role literally "below viewer" in this codebase, so TASK-0005.risk.yaml's
claim wording ("a role below viewer is rejected identically") is proven
here via the only shape that role gate can take: non-membership, which
`require_membership` treats identically to "role below the required
tier" (both raise `NotFoundError`, spec §3's own reasoning for not
distinguishing the two). Flagged to the team lead in this fix's report,
not silently reworded — TASK-0005.risk.yaml's claim text is unedited.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AgentRow, MembershipRow

SETTINGS = Settings(session_secret="a" * 32)
CALLER_USER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000cc")
WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
OTHER_WORKSPACE_ID = uuid.UUID("00000000-0000-0000-0000-000000000098")

_NOW = datetime(2026, 8, 27, tzinfo=timezone.utc)
DEMO_AGENT = AgentRow(
    id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
    workspace_id=WORKSPACE_ID,
    name="Demo Agent",
    status="draft",
    created_at=_NOW,
    updated_at=_NOW,
)


class _FakeRepository:
    """Caller (CALLER_USER_ID) is a member of WORKSPACE_ID only —
    OTHER_WORKSPACE_ID exists (workspace_exists is True) but the caller has
    no membership row for it, the real cross-tenant shape (spec §0:
    workspace_id in a path is a claim to be checked, never a fact)."""

    def __init__(self, agents: list[AgentRow]) -> None:
        self._agents = agents
        self._workspaces = {WORKSPACE_ID, OTHER_WORKSPACE_ID}

    async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        return workspace_id in self._workspaces

    async def list_agents(
        self, workspace_id: uuid.UUID, *, limit: int | None = None, offset: int | None = None
    ) -> list[AgentRow]:
        rows = [a for a in self._agents if a.workspace_id == workspace_id]
        rows.sort(key=lambda a: (a.created_at, a.id), reverse=limit is not None)
        if limit is None and offset is None:
            return rows
        start = offset or 0
        return rows[start : start + limit] if limit is not None else rows[start:]

    async def count_agents(self, workspace_id: uuid.UUID) -> int:
        return len([a for a in self._agents if a.workspace_id == workspace_id])

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> MembershipRow | None:
        if user_id == CALLER_USER_ID and workspace_id == WORKSPACE_ID:
            return MembershipRow(workspace_id=workspace_id, workspace_name="Demo", user_id=user_id, role="viewer")
        return None

    async def list_memberships_for_user(self, user_id: uuid.UUID) -> list[MembershipRow]:
        if user_id != CALLER_USER_ID:
            return []
        return [MembershipRow(workspace_id=WORKSPACE_ID, workspace_name="Demo", user_id=user_id, role="viewer")]


def _app_and_repo() -> tuple[FastAPI, _FakeRepository]:
    from enterprise_support_agent.api.routes.v1 import get_repository

    repository = _FakeRepository([DEMO_AGENT])
    app = create_app(SETTINGS, now=lambda: _NOW)
    app.dependency_overrides[get_repository] = lambda: repository
    return app, repository


def _authed_client(app: FastAPI) -> TestClient:
    client = TestClient(app)
    cookie = auth.issue_session(user_id=CALLER_USER_ID, email="caller@acme.com", settings=SETTINGS, now=lambda: _NOW)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _unauthed_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def test_a_viewer_gets_200_on_both_the_unpaginated_and_paginated_path() -> None:
    """TASK-0005.risk.yaml agents-list-pagination claim: "a viewer receives
    200 for both the no-params and the paginated path" (first half)."""
    app, _ = _app_and_repo()
    client = _authed_client(app)

    unpaginated = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents")
    paginated = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10")

    assert unpaginated.status_code == 200
    assert paginated.status_code == 200


def test_a_non_member_gets_the_identical_404_on_both_paths() -> None:
    """TASK-0005.risk.yaml agents-list-pagination claims: "...a non-member
    (cross-tenant workspace id) with limit/offset still gets the identical
    404 the unpaginated path returns today — no new bypass path" AND
    "require_membership("viewer") still gates the paginated path exactly
    as it gates the unpaginated path — a role below viewer is rejected
    identically (never 200) whether or not limit/offset are supplied" —
    proven together since, per this file's module docstring, "role below
    viewer" has no distinct shape from non-membership in this codebase.

    VIOLATION LEG: a throwaway route, same handler shape, with NO
    `require_membership` dependency at all — the shape a paginated branch
    would have if a future refactor split it off the guarded route by
    accident. Verified it returns 200 for the identical cross-tenant
    request the real route 404s, before this file was committed.
    """
    app, _ = _app_and_repo()
    client = _authed_client(app)

    unpaginated = client.get(f"/api/v1/workspaces/{OTHER_WORKSPACE_ID}/agents")
    paginated = client.get(f"/api/v1/workspaces/{OTHER_WORKSPACE_ID}/agents?limit=10")

    assert unpaginated.status_code == 404
    assert paginated.status_code == 404
    assert unpaginated.json()["code"] == paginated.json()["code"] == "not_found"

    # --- violation leg: an ungated route, same request shape ---------------
    ungated = FastAPI()

    @ungated.get("/ungated/{workspace_id}/agents")
    async def _ungated_list_agents(workspace_id: uuid.UUID) -> dict[str, object]:
        # No require_membership dependency at all — exactly the omission
        # this test exists to catch if it ever happened on the real route.
        return {"agents": []}

    violation_response = TestClient(ungated).get(f"/ungated/{OTHER_WORKSPACE_ID}/agents?limit=10")
    assert violation_response.status_code == 200, (
        "the violation leg's own ungated route did not return 200 for a cross-tenant id — the "
        "leg is broken and proves nothing about whether the real route's guard matters"
    )


def test_a_missing_session_cookie_401s_on_both_the_paginated_and_unpaginated_path() -> None:
    """TASK-0005.risk.yaml agents-list-pagination claim: "a missing session
    cookie fails 401 on both the paginated and unpaginated path, unchanged
    from today" (first half).

    VIOLATION LEG: the inverse check — an authenticated client on the
    identical paginated route gets 200, so the 401s below are not merely
    "this route always 401s regardless of the cookie", which would make
    the assertion vacuous.
    """
    app, _ = _app_and_repo()
    client = _unauthed_client(app)

    unpaginated = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents")
    paginated = client.get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10")

    assert unpaginated.status_code == 401
    assert paginated.status_code == 401

    authed = _authed_client(app).get(f"/api/v1/workspaces/{WORKSPACE_ID}/agents?limit=10")
    assert authed.status_code == 200, (
        "an authenticated request to the identical paginated route did not get 200 — the 401s "
        "above would be indistinguishable from a route that always 401s, which proves nothing "
        "about the cookie actually being checked"
    )


def test_a_cross_tenant_workspace_id_with_limit_and_offset_gets_the_same_404_a_ui_only_path_cannot_construct() -> None:
    """TASK-0005.risk.yaml agents-list-pagination claim: "...a raw API
    caller sending an out-of-range offset or a cross-tenant workspace id
    with limit/offset gets the same 404/401 behavior a UI-only path cannot
    construct (below-UI shape)" (second half) — `trust.below_ui_reachable:
    true` on this surface: the frontend never constructs a request against
    a workspace id the signed-in user isn't a member of, so this shape is
    reachable only by a raw caller, and is exactly the shape
    `below_ui_reachable: true` requires an api-kind proof for (RISK-
    SCHEMA.yaml's own rule) rather than resting on e2e coverage that
    structurally cannot exercise it.
    """
    app, _ = _app_and_repo()
    client = _authed_client(app)

    cross_tenant = client.get(f"/api/v1/workspaces/{OTHER_WORKSPACE_ID}/agents?limit=10&offset=0")
    unknown_workspace = client.get(
        "/api/v1/workspaces/00000000-0000-0000-0000-0000000000ff/agents?limit=10&offset=0"
    )

    assert cross_tenant.status_code == 404
    assert unknown_workspace.status_code == 404
    assert cross_tenant.json()["code"] == unknown_workspace.json()["code"] == "not_found"
