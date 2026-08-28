"""I6 (audit completeness): every mutating workspace-scoped route must
write an audit event. `adapters/governance/audit.py`'s module docstring
states the contract ("Every mutating endpoint ... emits exactly one audit
event in the same transaction as the mutation"); `audit_events.action` is
`TEXT NOT NULL` with no fixed enum (migrations/versions/0003), so the
declared action set lives entirely in code, at each
`write_audit_event(...)` call site — there is nowhere else to look it up.

The route set is discovered from the running app (never named by hand);
the action set is discovered by AST-walking the concrete repository
methods each route actually calls, one hop deep (route handler ->
`repository.<method>(...)` -> does that method's own source call
`write_audit_event(...)`). A route that mutates through a repository
method with no audit write has no declared action and fails.
"""
from __future__ import annotations

import ast
import inspect
import textwrap
from dataclasses import dataclass

from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app
from enterprise_support_agent.api.repository import AsyncpgWorkspaceAgentRepository, WorkspaceAgentRepository

from ._discovery import is_mutating, is_workspace_scoped, iter_api_routes, route_id

_APP_SETTINGS = Settings(session_secret="x" * 40)

# TASK-0004 c2, stated extension (per this module's own "one hop deep"
# design, module docstring above): two knowledge routes are legitimate
# exceptions to the one-hop AST walk, not silent-mutation defects —
# named explicitly here, by route id, with a reason, rather than widening
# the walk's reach (which would blur the line between "provably audited"
# and "presumed audited" for every future route, not just these two).
#
#   - POST .../knowledge/sources/{source_id}/train constructs an
#     `InlineIngestionRunner` (adapters/knowledge/ingestion_runner.py)
#     and calls `.run(job_id)` on it; the audit writes
#     (`knowledge.train`/`knowledge.train_failed`) happen INSIDE that
#     port's own repository calls (`activate_version`/`mark_job_failed`),
#     two hops from the route handler, not one — the walk's `repository.
#     <method>(...)` pattern only sees `create_ingestion_job`/`get_job`,
#     which are correctly unaudited (c1: job creation/status reads are
#     not declared audit actions). The actual audit write is pinned by
#     `tests/api/test_ingestion_activation.py`'s infra suite
#     (`test_activate_version_writes_a_knowledge_train_audit_event` and
#     the failure-path equivalent), not by this one-hop walk.
#   - POST .../knowledge/retrieval-preview is genuinely side-effect free
#     by contract (phase2-contracts.md §4: "no rows written, no audit
#     event") — it is `is_mutating()`-positive only because that helper
#     keys off HTTP method, and POST is the correct verb for a
#     body-carrying read (a GET can't carry a JSON `query`/`limit` body).
_KNOWN_UNAUDITED_BY_DESIGN = {
    "POST /api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge/sources/{source_id}/train": (
        "audits two hops deep inside InlineIngestionRunner.run() — see the exemption's own "
        "comment in this file"
    ),
    "POST /api/v1/workspaces/{workspace_id}/agents/{agent_id}/knowledge/retrieval-preview": (
        "phase2-contracts.md §4: side-effect free by design, no audit event"
    ),
}


@dataclass(frozen=True)
class Violation:
    route: str
    reason: str


def _repository_param_name(endpoint: object) -> str | None:
    """The name of the endpoint's own parameter typed as
    `WorkspaceAgentRepository` (every mutating route's persistence
    handle), or None if it doesn't take one at all."""
    # `eval_str=True`: every module in this codebase uses `from __future__
    # import annotations` (PEP 563), so `inspect.signature` would
    # otherwise hand back the unevaluated string "WorkspaceAgentRepository"
    # instead of the class object, and the `is` check below would never
    # match anything.
    signature = inspect.signature(endpoint, eval_str=True)  # type: ignore[arg-type]
    for name, param in signature.parameters.items():
        if param.annotation is WorkspaceAgentRepository:
            return name
    return None


def _called_repository_methods(endpoint: object, repo_param_name: str) -> set[str]:
    source = textwrap.dedent(inspect.getsource(endpoint))  # type: ignore[arg-type]
    tree = ast.parse(source)
    return {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == repo_param_name
    }


def _method_writes_audit_event(repository_cls: type, method_name: str) -> bool:
    method = getattr(repository_cls, method_name, None)
    if method is None:
        return False
    source = textwrap.dedent(inspect.getsource(method))
    tree = ast.parse(source)
    return any(
        isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "write_audit_event")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "write_audit_event")
        )
        for node in ast.walk(tree)
    )


def mutating_scoped_routes_without_audit_action(
    routes: list[APIRoute], repository_cls: type = AsyncpgWorkspaceAgentRepository
) -> list[Violation]:
    """The check itself, factored out so the RED fixture and the real app
    run identical logic."""
    violations = []
    for route in routes:
        if not (is_mutating(route) and is_workspace_scoped(route)):
            continue
        if route_id(route) in _KNOWN_UNAUDITED_BY_DESIGN:
            continue

        repo_param = _repository_param_name(route.endpoint)
        if repo_param is None:
            violations.append(Violation(route_id(route), "takes no WorkspaceAgentRepository dependency to audit through"))
            continue

        called_methods = _called_repository_methods(route.endpoint, repo_param)
        if not any(_method_writes_audit_event(repository_cls, m) for m in called_methods):
            violations.append(
                Violation(
                    route_id(route),
                    f"none of its repository calls ({sorted(called_methods) or 'none'}) write an audit event",
                )
            )
    return violations


def test_every_mutating_scoped_route_writes_an_audit_event_at_head() -> None:
    app = create_app(_APP_SETTINGS)
    routes = list(iter_api_routes(app))
    mutating_scoped = [r for r in routes if is_mutating(r) and is_workspace_scoped(r)]
    assert mutating_scoped, "expected at least one mutating workspace-scoped route to exist at HEAD"

    violations = mutating_scoped_routes_without_audit_action(routes)

    assert not violations, (
        "Mutating workspace-scoped route(s) with no corresponding audit "
        "action — a change to workspace state with no audit trail, "
        f"violating adapters/governance/audit.py's contract: {violations}"
    )


def test_a_route_with_no_audit_write_is_detected_red() -> None:
    """RED case, on a throwaway app and a throwaway repository class —
    never the real ones. A repository method that mutates but never calls
    write_audit_event is exactly the silent-mutation gap I6 exists to
    catch."""

    class _FixtureRepository:
        async def mutate_silently(self, workspace_id: object) -> None:
            # No write_audit_event call anywhere in this method.
            return None

        async def mutate_and_audit(self, workspace_id: object) -> None:
            # Never actually invoked (only inspect.getsource'd) — the AST
            # check only needs a `write_audit_event(...)` call node to be
            # present in the source, not a runnable one.
            from enterprise_support_agent.adapters.governance.audit import write_audit_event

            await write_audit_event()  # type: ignore[call-arg]

    def get_fixture_repository() -> WorkspaceAgentRepository:
        return _FixtureRepository()  # type: ignore[return-value]

    fixture_app = FastAPI()

    @fixture_app.post("/workspaces/{workspace_id}/silent")
    async def silent_mutation(
        workspace_id: str, repository: WorkspaceAgentRepository = Depends(get_fixture_repository)
    ) -> None:
        await repository.mutate_silently(workspace_id)  # type: ignore[attr-defined]

    @fixture_app.post("/workspaces/{workspace_id}/audited")
    async def audited_mutation(
        workspace_id: str, repository: WorkspaceAgentRepository = Depends(get_fixture_repository)
    ) -> None:
        await repository.mutate_and_audit(workspace_id)  # type: ignore[attr-defined]

    routes = list(iter_api_routes(fixture_app))
    assert len(routes) == 2

    violations = mutating_scoped_routes_without_audit_action(routes, repository_cls=_FixtureRepository)

    assert [v.route for v in violations] == ["POST /workspaces/{workspace_id}/silent"]
