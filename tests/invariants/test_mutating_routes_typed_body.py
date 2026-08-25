"""I3 (typed bodies): every mutating route (POST/PUT/PATCH/DELETE) that
consumes a request body must declare a Pydantic model for it — never a
raw `dict` body param, and never `await request.json()` / `await
request.body()` reached by hand from a `Request` parameter. A raw body
bypasses FastAPI's validation layer entirely: a malformed or
wrong-shaped payload reaches handler code as an untyped blob instead of
422ing at the boundary (see routes/v1.py's DraftConfigBody docstring for
the exact failure class this prevents — an unhandled type error
surfacing as a generic 500 instead of a 422).

A mutating route that consumes **no** body at all (e.g. `POST /logout`)
is not a violation — there is nothing to type. The check therefore has to
tell "no body" apart from "a body, parsed raw"; see
`_reads_body_off_a_raw_request` below.
"""
from __future__ import annotations

import ast
import inspect
import textwrap
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel

from enterprise_support_agent.api.config import Settings
from enterprise_support_agent.api.main import create_app

from ._discovery import is_mutating, iter_api_routes, route_id

_APP_SETTINGS = Settings(session_secret="x" * 40)
_RAW_BODY_METHOD_NAMES = frozenset({"json", "body", "form"})


@dataclass(frozen=True)
class Violation:
    route: str
    reason: str


def _is_pydantic_model(annotation: object) -> bool:
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def _declares_typed_body(route: APIRoute) -> bool:
    return any(_is_pydantic_model(getattr(p.field_info, "annotation", None)) for p in route.dependant.body_params)


def _request_param_names(endpoint: object) -> set[str]:
    """Names of the endpoint's own parameters annotated `Request` — the
    handles a raw-body read would have to go through."""
    signature = inspect.signature(endpoint)  # type: ignore[arg-type]
    return {
        name
        for name, param in signature.parameters.items()
        if param.annotation is Request or param.annotation == "Request"
    }


def _reads_body_off_a_raw_request(endpoint: object) -> bool:
    """AST-walks the handler's own source for `<request_param>.json(...)`
    / `.body(...)` / `.form(...)` — the manual-body-parsing escape hatch
    FastAPI's typed-body validation doesn't see. Source-level, not
    behavioral: it can't be fooled by aliasing through another function,
    but that is also true of a human reviewer skimming the same source,
    which is the bar this check replaces."""
    request_params = _request_param_names(endpoint)
    if not request_params:
        return False

    source = textwrap.dedent(inspect.getsource(endpoint))  # type: ignore[arg-type]
    tree = ast.parse(source)

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _RAW_BODY_METHOD_NAMES
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in request_params
        ):
            return True
    return False


def mutating_routes_with_untyped_body(routes: list[APIRoute]) -> list[Violation]:
    """The check itself, factored out so the RED fixture and the real app
    run identical logic."""
    violations = []
    for route in routes:
        if not is_mutating(route):
            continue
        if _declares_typed_body(route):
            continue
        if route.dependant.body_params:
            # Body param(s) present but none is a Pydantic model — e.g. a
            # raw `dict` annotation, which FastAPI happily accepts as a
            # body param without any field validation.
            violations.append(Violation(route_id(route), "declares a body parameter that is not a Pydantic model"))
        elif _reads_body_off_a_raw_request(route.endpoint):
            violations.append(Violation(route_id(route), "parses the request body manually via a raw Request object"))
        # else: no body declared and none read manually -> genuinely
        # bodyless (e.g. POST /logout) -> not a violation.
    return violations


def test_every_mutating_route_has_a_typed_body_at_head() -> None:
    app = create_app(_APP_SETTINGS)
    routes = list(iter_api_routes(app))
    mutating = [r for r in routes if is_mutating(r)]
    assert mutating, "expected at least one mutating route to exist at HEAD"

    violations = mutating_routes_with_untyped_body(routes)

    assert not violations, (
        "Mutating route(s) that don't parse their body through a Pydantic "
        "model — a malformed or wrong-shaped payload reaches handler code "
        f"unvalidated instead of 422ing at the boundary: {violations}"
    )


def test_a_raw_dict_body_is_detected_red() -> None:
    """RED case #1, on a throwaway app — never the real one: a route that
    accepts `body: dict` typed directly, bypassing field validation."""
    fixture_app = FastAPI()

    @fixture_app.post("/workspaces/{workspace_id}/raw-dict")
    async def raw_dict_body(workspace_id: str, body: dict) -> dict:  # type: ignore[type-arg]
        return body

    routes = list(iter_api_routes(fixture_app))
    assert len(routes) == 1

    violations = mutating_routes_with_untyped_body(routes)

    assert [v.route for v in violations] == ["POST /workspaces/{workspace_id}/raw-dict"]


def test_a_manually_parsed_request_body_is_detected_red() -> None:
    """RED case #2: a route that reaches `await request.json()` itself
    instead of declaring a Pydantic body param — the exact shape the real
    codebase's login handler used to have."""
    fixture_app = FastAPI()

    @fixture_app.post("/workspaces/{workspace_id}/raw-request")
    async def raw_request_body(workspace_id: str, request: Request) -> dict:
        payload = await request.json()
        return {"email": payload.get("email", "")}

    # A sibling mutating route with NO body at all, to prove the check
    # doesn't flag every Request-taking or bodyless mutating route.
    @fixture_app.post("/workspaces/{workspace_id}/no-body", status_code=204)
    async def no_body() -> None:
        return None

    routes = list(iter_api_routes(fixture_app))
    assert len(routes) == 2

    violations = mutating_routes_with_untyped_body(routes)

    assert [v.route for v in violations] == ["POST /workspaces/{workspace_id}/raw-request"]
