"""I2 (tenancy): for every workspace-scoped route, a request from a real
user who is simply not a member of the target workspace must be
byte-identical to a request against a workspace_id nobody has ever heard
of. tenancy.py's module docstring states the rule ("never 403 — that
would be a workspace-enumeration oracle") and Phase 1 shipped exactly one
hand-written test proving it on one route
(tests/api/test_tenancy.py::test_member_of_workspace_a_requesting_workspace_b_gets_404_identical_to_unknown_workspace).
This generalizes that single case to every route FastAPI has registered
with `{workspace_id}` in its path, discovered from the app itself — a
route added next phase that (by mistake) leaks a different body/status
for "exists but you're not in it" vs "doesn't exist" is caught with no
new test written.

Request ids are pinned (X-Request-ID header) so response bodies are
byte-comparable across two separate requests/repositories, matching the
existing hand-written test's technique.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from enterprise_support_agent.api import auth
from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy

from ._discovery import is_workspace_scoped, iter_api_routes, route_id, route_methods

_APP_SETTINGS = Settings(session_secret="x" * 40)
_REQUESTING_USER = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
_TARGET_WORKSPACE = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
_PATH_PARAM = re.compile(r"\{[^}]+\}")

# The two scenarios I2 compares. Both mean "the caller is not a member of
# _TARGET_WORKSPACE" — the only legitimate difference is whether some
# *other* row in the system happens to reference that workspace_id, which
# must never be observable in the HTTP response.
ELSEWHERE = "membership_row_exists_for_someone_else"
UNKNOWN = "workspace_never_existed"

ClientFactory = Callable[[str], TestClient]


class _RefusesEverythingRepository:
    """Any repository call other than `get_membership` means a route did
    real work (or leaked an error) before the membership gate ran."""

    def __init__(self, *, scenario: str) -> None:
        self._scenario = scenario

    async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
        return None

    def __getattr__(self, name: str) -> object:
        def _unexpected_call(*args: object, **kwargs: object) -> object:
            raise AssertionError(f"route called repository.{name}() before/without the membership gate refusing it")

        return _unexpected_call


def _real_app_client_factory(scenario: str) -> TestClient:
    app = create_app(_APP_SETTINGS)
    app.dependency_overrides[get_repository_for_tenancy] = lambda: _RefusesEverythingRepository(scenario=scenario)
    client = TestClient(app, raise_server_exceptions=False)
    cookie = auth.issue_session(user_id=_REQUESTING_USER, email="u@acme.com", settings=_APP_SETTINGS)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client


def _fill_path_params(path: str) -> str:
    # Every path param in this app is a UUID; a fixed one is fine since
    # the repositories under test never look at it.
    return _PATH_PARAM.sub(str(uuid.uuid4()), path.replace("{workspace_id}", str(_TARGET_WORKSPACE)))


@dataclass(frozen=True)
class Mismatch:
    route: str
    reason: str


def find_distinguishable_routes(routes: list[APIRoute], client_factory: ClientFactory) -> list[Mismatch]:
    """The check itself: same route, same target workspace_id, two
    scenarios that must be indistinguishable — factored out so the RED
    fixture and the real app run identical comparison logic."""
    mismatches: list[Mismatch] = []

    for route in routes:
        if not is_workspace_scoped(route):
            continue

        method = next(iter(route_methods(route) - {"HEAD", "OPTIONS"}))
        path = _fill_path_params(route.path)
        request_id = f"invariant-i2-{route.path}-{method}"
        headers = {"X-Request-ID": request_id}
        json_body: dict[str, object] | None = {} if method in {"POST", "PUT", "PATCH"} else None

        response_elsewhere = client_factory(ELSEWHERE).request(method, path, headers=headers, json=json_body)
        response_unknown = client_factory(UNKNOWN).request(method, path, headers=headers, json=json_body)

        if response_elsewhere.status_code != response_unknown.status_code:
            mismatches.append(
                Mismatch(
                    route_id(route),
                    f"status {response_elsewhere.status_code} ({ELSEWHERE}) != "
                    f"{response_unknown.status_code} ({UNKNOWN})",
                )
            )
        elif response_elsewhere.text != response_unknown.text:
            mismatches.append(
                Mismatch(
                    route_id(route),
                    f"body differs: {response_elsewhere.text!r} ({ELSEWHERE}) != {response_unknown.text!r} ({UNKNOWN})",
                )
            )

    return mismatches


def test_every_workspace_scoped_route_is_indistinguishable_at_head() -> None:
    app = create_app(_APP_SETTINGS)
    routes = [r for r in iter_api_routes(app) if is_workspace_scoped(r)]
    # TASK-0011 group (c) added 5 workspace-scoped routes (POST/PUT
    # .../sources/upload, GET .../sources/{sid}/versions/{vid}/download,
    # GET .../knowledge/storage, GET .../storage).
    # TASK-0012 (§13.5) added 1 more workspace-scoped route (POST
    # .../versions/{version_id}/rescan): 23 -> 24.
    # TASK-0015 (§15.6) adds one more (POST .../knowledge/sync): 25 -> 26.
    # TASK-0016.3 (§16.4/§16.5) adds two (POST .../sources/{source_id}/enable
    # and POST .../sources:bulk, both in routes/knowledge_bulk.py): 26 -> 28.
    assert len(routes) == 28, f"expected 28 workspace-scoped routes at HEAD (TASK-0016.3 added 2), found {len(routes)}"

    mismatches = find_distinguishable_routes(routes, _real_app_client_factory)

    assert not mismatches, (
        "Route(s) whose response for 'you are not a member of this real "
        "workspace' differs from 'this workspace_id does not exist' — this "
        "lets a caller enumerate real workspace ids by probing, which is "
        "exactly what the identical-404 rule in tenancy.py exists to "
        f"prevent: {mismatches}"
    )


def test_a_route_leaking_membership_existence_is_detected_red() -> None:
    """RED case, on a throwaway app — never the real one. A route with a
    (bug) custom check that answers differently depending on whether the
    workspace merely exists (regardless of membership) is exactly the
    workspace-enumeration oracle I2 exists to catch."""
    fixture_app = FastAPI()

    def leaky_repository_for(scenario: str) -> object:
        class _Leaky:
            async def get_membership(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
                return None

            async def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
                # The bug: an extra existence check the real app doesn't
                # have, whose answer depends on the scenario rather than
                # being routed through the identical-404 membership gate.
                return scenario == ELSEWHERE

        return _Leaky()

    def get_leaky_repository() -> object:  # pragma: no cover - overridden per scenario below
        raise NotImplementedError

    @fixture_app.get("/workspaces/{workspace_id}/leaky")
    async def leaky(workspace_id: uuid.UUID, repository: object = Depends(get_leaky_repository)) -> dict[str, str]:
        exists = await repository.workspace_exists(workspace_id)  # type: ignore[attr-defined]
        return {"status": "forbidden-because-it-exists"} if exists else {"status": "not-found"}

    def fixture_client_factory(scenario: str) -> TestClient:
        fixture_app.dependency_overrides[get_leaky_repository] = lambda: leaky_repository_for(scenario)
        client = TestClient(fixture_app, raise_server_exceptions=False)
        cookie = auth.issue_session(user_id=_REQUESTING_USER, email="u@acme.com", settings=_APP_SETTINGS)
        client.cookies.set(auth.SESSION_COOKIE, cookie)
        return client

    routes = list(iter_api_routes(fixture_app))
    assert len(routes) == 1  # fixture sanity: the handler actually registered

    mismatches = find_distinguishable_routes(routes, fixture_client_factory)

    assert [m.route for m in mismatches] == ["GET /workspaces/{workspace_id}/leaky"]
