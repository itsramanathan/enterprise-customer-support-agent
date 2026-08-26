"""Probe: does I2 catch a REAL workspace-existence oracle added to the real app?

Add a route to the real app that leaks existence via repository.workspace_exists()
(the exact bug class I2's docstring claims to catch), then run I2's own
find_distinguishable_routes with I2's own _real_app_client_factory.
"""
import sys, uuid
sys.path.insert(0, "/Users/Ramanathan_1/Projects/AI-Career/Antern/enterprise-customer-support-agent/tests")
sys.path.insert(0, "/Users/Ramanathan_1/Projects/AI-Career/Antern/enterprise-customer-support-agent/src")

from invariants.test_route_indistinguishability import (
    _real_app_client_factory, find_distinguishable_routes, _APP_SETTINGS,
)
from invariants._discovery import iter_api_routes, is_workspace_scoped
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.tenancy import get_repository_for_tenancy
from enterprise_support_agent.api import auth
from fastapi import Depends
from fastapi.testclient import TestClient

# Build the real app and graft on a leaky route that does its own existence
# check through the repository — the workspace-enumeration oracle.
app = create_app(_APP_SETTINGS)

@app.get("/workspaces/{workspace_id}/oracle")
async def oracle(workspace_id: uuid.UUID, repository=Depends(get_repository_for_tenancy)):
    exists = await repository.workspace_exists(workspace_id)  # bug: pre-gate existence probe
    return {"status": "forbidden"} if exists else {"status": "not-found"}

def client_factory(scenario):
    # identical to I2's _real_app_client_factory but for our grafted app
    from invariants.test_route_indistinguishability import _RefusesEverythingRepository, _REQUESTING_USER
    app2 = create_app(_APP_SETTINGS)
    @app2.get("/workspaces/{workspace_id}/oracle")
    async def oracle2(workspace_id: uuid.UUID, repository=Depends(get_repository_for_tenancy)):
        exists = await repository.workspace_exists(workspace_id)
        return {"status": "forbidden"} if exists else {"status": "not-found"}
    app2.dependency_overrides[get_repository_for_tenancy] = lambda: _RefusesEverythingRepository(scenario=scenario)
    client = TestClient(app2, raise_server_exceptions=False)
    cookie = auth.issue_session(user_id=_REQUESTING_USER, email="u@acme.com", settings=_APP_SETTINGS)
    client.cookies.set(auth.SESSION_COOKIE, cookie)
    return client

routes = [r for r in iter_api_routes(app) if is_workspace_scoped(r)]
oracle_routes = [r for r in routes if "oracle" in r.path]
print(f"oracle route registered: {len(oracle_routes) == 1}")

mismatches = find_distinguishable_routes(oracle_routes, client_factory)
print(f"I2 mismatches on the oracle route: {mismatches}")

# Show what actually came back in each scenario
c1, c2 = client_factory("membership_row_exists_for_someone_else"), client_factory("workspace_never_existed")
path = f"/workspaces/{uuid.uuid4()}/oracle"
r1, r2 = c1.get(path), c2.get(path)
print(f"ELSEWHERE: {r1.status_code} {r1.text[:80]!r}")
print(f"UNKNOWN:   {r2.status_code} {r2.text[:80]!r}")
print("VERDICT:", "I2 CAUGHT the oracle" if mismatches else "I2 MISSED the oracle (vacuous on real app)")
