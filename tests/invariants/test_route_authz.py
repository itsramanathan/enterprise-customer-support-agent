"""I1 (tenancy): every route whose path carries `{workspace_id}` must
resolve membership through `require_membership` before its handler runs.
`workspace_id` in a path is a claim, never a fact (tenancy.py's module
docstring) — a route that forgets the dependency lets any authenticated
user read or mutate any workspace by guessing/enumerating a UUID.

This is a level-2 check (docs/harness-redesign-plan.md AMENDMENT 1): it
does not name routes. It walks every `APIRoute` FastAPI actually
registered and asserts the property for all of them. A route added next
phase is covered the moment it exists, with no edit to this file.
"""
from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.tenancy import require_membership

from ._discovery import is_workspace_scoped, iter_api_routes, iter_dependants, route_id

_APP_SETTINGS = Settings(session_secret="x" * 40)

# `require_membership(...)` returns a fresh closure per call, so routes
# can't be matched against the factory by identity — only by the closure's
# qualname, which every closure it produces shares.
_MEMBERSHIP_DEPENDENCY_QUALNAME = require_membership.__qualname__ + ".<locals>.dependency"


def _has_membership_dependency(dependant: Dependant) -> bool:
    return any(
        d.call is not None and getattr(d.call, "__qualname__", "") == _MEMBERSHIP_DEPENDENCY_QUALNAME
        for d in iter_dependants(dependant)
    )


def scoped_routes_missing_membership_dependency(routes: list[APIRoute]) -> list[APIRoute]:
    """The check itself, factored out so both the RED fixture and the real
    app run the identical logic — proving the fixture actually exercises
    what GREEN relies on, not a look-alike."""
    return [
        route
        for route in routes
        if is_workspace_scoped(route) and not _has_membership_dependency(route.dependant)
    ]


def test_every_workspace_scoped_route_at_head_has_a_membership_dependency() -> None:
    app = create_app(_APP_SETTINGS)
    routes = list(iter_api_routes(app))
    scoped = [r for r in routes if is_workspace_scoped(r)]

    violations = scoped_routes_missing_membership_dependency(routes)

    # Sanity floor so this can't silently degrade to "0 scoped routes found
    # -> vacuously passes": the plan's verified-feasibility count (V11) is
    # 17 routes total, 10 workspace-scoped. If either count drifts, the
    # enumeration mechanism itself needs eyes before trusting the result.
    # TASK-0011 group (c) added 5 workspace-scoped routes (POST/PUT
    # .../sources/upload, GET .../sources/{sid}/versions/{vid}/download,
    # GET .../knowledge/storage, GET .../storage): 25 -> 30 total,
    # 18 -> 23 workspace-scoped.
    # TASK-0012 (§13.5) added 1 more workspace-scoped route (POST
    # .../versions/{version_id}/rescan): 30 -> 31 total, 23 -> 24
    # workspace-scoped. TASK-0013 adds one more (GET .../knowledge/sources/
    # {source_id}/preview): 31 -> 32 total, 24 -> 25 workspace-scoped.
    # TASK-0015 (§15.6) adds one more (POST .../knowledge/sync, the ADR
    # 0003 rule-4 endpoint): 32 -> 33 total, 25 -> 26 workspace-scoped.
    # TASK-0016.3 (§16.4/§16.5) adds two, both in the new module
    # `routes/knowledge_bulk.py` (POST .../sources/{source_id}/enable and
    # POST .../sources:bulk): 33 -> 35 total, 26 -> 28 workspace-scoped.
    assert len(routes) == 35, f"expected 35 total APIRoutes at HEAD (TASK-0016.3 added 2), found {len(routes)}: {[route_id(r) for r in routes]}"
    assert len(scoped) == 28, f"expected 28 workspace-scoped routes at HEAD (TASK-0016.3 added 2), found {len(scoped)}: {[route_id(r) for r in scoped]}"

    assert not violations, (
        "Route(s) with {workspace_id} in their path but no require_membership "
        "dependency in their dependency tree: "
        f"{[route_id(r) for r in violations]}. Any authenticated user (not just "
        "a member of that workspace) can currently reach these — add "
        "`membership: MembershipRow = Depends(require_membership(...))` as a "
        "handler parameter."
    )


def test_a_scoped_route_missing_the_dependency_is_detected_red() -> None:
    """RED case, proved on a throwaway app — never on the real one. A
    route that reads {workspace_id} out of the path but never calls
    require_membership must be caught, or this whole invariant is
    decorative."""
    fixture_app = FastAPI()

    @fixture_app.get("/workspaces/{workspace_id}/leak")
    async def unprotected_leak(workspace_id: str) -> dict[str, str]:
        return {"workspace_id": workspace_id}

    # A sibling route in the same fixture app that DOES use the dependency,
    # to prove the check discriminates rather than flagging everything.
    @fixture_app.get("/workspaces/{workspace_id}/safe")
    async def protected_ok(membership: object = Depends(require_membership("viewer"))) -> dict[str, str]:
        return {"ok": "true"}

    routes = list(iter_api_routes(fixture_app))
    assert len(routes) == 2  # fixture sanity: both handlers actually registered

    violations = scoped_routes_missing_membership_dependency(routes)

    assert [route_id(r) for r in violations] == ["GET /workspaces/{workspace_id}/leak"]
